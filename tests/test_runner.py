import logging
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import httpx
import pytest
from sqlalchemy import select

from compbet.collectors.base import CollectorError
from compbet.config import Settings
from compbet.db.models import NIKE_SK, PINNACLE, Alert, CollectorRun, OddsChange, ensure_bookmaker
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
from compbet.notify.telegram import TelegramNotifier
from compbet.runner import compute_delay, configure_logging, next_backoff, pipeline_once, run_collector_once
from compbet.storage import persist_snapshot

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
START = NOW + timedelta(hours=5)
X12 = MarketKey(MarketType.ONE_X_TWO)


class Boom:
    code, name = "boom", "Boom"

    def __init__(self, exc):
        self.exc = exc

    async def fetch(self, client, now, window_hours):
        raise self.exc


class Good:
    code, name = NIKE_SK, "Niké"

    async def fetch(self, client, now, window_hours):
        return [event("n1", 2.60)]


def event(ext, home_odds):
    quotes = tuple(
        Quote(X12, o, D(str(v)))
        for o, v in zip((Outcome.HOME, Outcome.DRAW, Outcome.AWAY), (home_odds, 3.40, 3.30))
    )
    return ScrapedEvent(ext, Sport.FOOTBALL, "L", "Slovan Bratislava", "Spartak Trnava",
                        START, quotes, f"https://sk/{ext}")


def runs(sf):
    with sf() as s:
        return list(s.scalars(select(CollectorRun)))


@pytest.mark.parametrize("exc", [CollectorError("bad"), httpx.ConnectError("down"),
                                 RuntimeError("unexpected")])
async def test_run_collector_once_failure_records_run(session_factory, exc):
    async with httpx.AsyncClient() as client:
        ok = await run_collector_once(Boom(exc), 6, session_factory, client, NOW)
    assert ok is False
    (run,) = runs(session_factory)
    assert run.ok is False and run.events_count == 0 and run.error
    with session_factory() as s:
        assert s.scalar(select(OddsChange)) is None


async def test_run_collector_once_success(session_factory):
    async with httpx.AsyncClient() as client:
        assert await run_collector_once(Good(), 6, session_factory, client, NOW) is True
    (run,) = runs(session_factory)
    assert run.ok and run.events_count == 1


def test_backoff():
    assert [next_backoff(x) for x in (0, 60, 120, 480, 600)] == [60, 120, 240, 600, 600]


def test_configure_logging_silences_httpx():
    logging.getLogger("httpx").setLevel(logging.INFO)
    configure_logging()
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


async def test_pipeline_end_to_end(session_factory, respx_mock):
    settings = Settings(database_url="sqlite://", telegram_bot_token="TOK",
                        telegram_chat_id="42")
    with session_factory() as s:
        persist_snapshot(s, PINNACLE, [event("p1", 2.20)],
                         started_at=NOW - timedelta(seconds=10),
                         finished_at=NOW - timedelta(seconds=10))
        ensure_bookmaker(s, NIKE_SK, "Niké")
        persist_snapshot(s, NIKE_SK, [event("n1", 2.60)],
                         started_at=NOW - timedelta(seconds=5),
                         finished_at=NOW - timedelta(seconds=5))
    route = respx_mock.post("https://api.telegram.org/botTOK/sendMessage").respond(
        200, json={"ok": True})
    async with httpx.AsyncClient() as client:
        notifier = TelegramNotifier("TOK", "42", client)
        assert await pipeline_once(session_factory, notifier, settings, NOW) == 1
        assert await pipeline_once(session_factory, notifier, settings, NOW) == 0
    assert route.call_count == 1
    with session_factory() as s:
        (alert,) = s.scalars(select(Alert))
        assert alert.sent is True


async def test_pipeline_send_failure_leaves_unsent_and_does_not_leak_token(
    session_factory, respx_mock, caplog
):
    settings = Settings(database_url="sqlite://", telegram_bot_token="TOK",
                        telegram_chat_id="42")
    with session_factory() as s:
        persist_snapshot(s, PINNACLE, [event("p1", 2.20)],
                         started_at=NOW - timedelta(seconds=10),
                         finished_at=NOW - timedelta(seconds=10))
        ensure_bookmaker(s, NIKE_SK, "Niké")
        persist_snapshot(s, NIKE_SK, [event("n1", 2.60)],
                         started_at=NOW - timedelta(seconds=5),
                         finished_at=NOW - timedelta(seconds=5))
    respx_mock.post("https://api.telegram.org/botTOK/sendMessage").respond(500)
    async with httpx.AsyncClient() as client:
        with caplog.at_level(logging.ERROR):
            n = await pipeline_once(session_factory, TelegramNotifier("TOK", "42", client),
                                    settings, NOW)
    assert n == 0
    with session_factory() as s:
        assert s.scalar(select(Alert)).sent is False
    assert caplog.records


def seed(session_factory):
    with session_factory() as s:
        persist_snapshot(s, PINNACLE, [event("p1", 2.20)],
                         started_at=NOW - timedelta(seconds=10),
                         finished_at=NOW - timedelta(seconds=10))
        ensure_bookmaker(s, NIKE_SK, "Niké")
        persist_snapshot(s, NIKE_SK, [event("n1", 2.60)],
                         started_at=NOW - timedelta(seconds=5),
                         finished_at=NOW - timedelta(seconds=5))


SETTINGS = Settings(database_url="sqlite://", telegram_bot_token="TOK", telegram_chat_id="42")
URL = "https://api.telegram.org/botTOK/sendMessage"


async def test_disabled_notifier_leaves_alert_unsent_no_http(session_factory, respx_mock):
    seed(session_factory)
    async with httpx.AsyncClient() as client:
        n = await pipeline_once(session_factory, TelegramNotifier("", "", client), SETTINGS, NOW)
    assert n == 0
    assert len(respx_mock.calls) == 0
    with session_factory() as s:
        assert s.scalar(select(Alert)).sent is False


async def test_failed_alert_is_resent_once(session_factory, respx_mock):
    seed(session_factory)
    route = respx_mock.post(URL).respond(500)
    async with httpx.AsyncClient() as client:
        notifier = TelegramNotifier("TOK", "42", client)
        assert await pipeline_once(session_factory, notifier, SETTINGS, NOW) == 0
        route.respond(200, json={"ok": True})
        later = NOW + timedelta(seconds=15)
        assert await pipeline_once(session_factory, notifier, SETTINGS, later) == 1
        assert await pipeline_once(session_factory, notifier, SETTINGS, later) == 0
    assert route.call_count == 2
    with session_factory() as s:
        assert s.scalar(select(Alert)).sent is True


async def test_old_unsent_alert_not_resent(session_factory, respx_mock):
    seed(session_factory)
    route = respx_mock.post(URL).respond(500)
    async with httpx.AsyncClient() as client:
        notifier = TelegramNotifier("TOK", "42", client)
        await pipeline_once(session_factory, notifier, SETTINGS, NOW)
        route.respond(200, json={"ok": True})
        assert await pipeline_once(
            session_factory, notifier, SETTINGS, NOW + timedelta(minutes=6)
        ) == 0
    assert route.call_count == 1


def test_compute_delay_bounds():
    class Rng:
        def __init__(self, v):
            self.v = v

        def uniform(self, a, b):
            return a if self.v == "lo" else b

    assert compute_delay(45, 10, Rng("lo")) == 35
    assert compute_delay(420, 60, Rng("hi")) == 480
    rng = random.Random(1)
    assert all(35 <= compute_delay(45, 10, rng) <= 55 for _ in range(200))


async def test_unsent_alert_not_resent_when_edge_disappeared(session_factory, respx_mock):
    seed(session_factory)
    route = respx_mock.post(URL).respond(500)
    async with httpx.AsyncClient() as client:
        notifier = TelegramNotifier("TOK", "42", client)
        assert await pipeline_once(session_factory, notifier, SETTINGS, NOW) == 0
        route.respond(200, json={"ok": True})
        later = NOW + timedelta(seconds=15)
        with session_factory() as s:  # Niké odds dropped: the edge is gone
            persist_snapshot(s, NIKE_SK, [event("n1", 2.20)],
                             started_at=later - timedelta(seconds=2),
                             finished_at=later - timedelta(seconds=2))
        assert await pipeline_once(session_factory, notifier, SETTINGS, later) == 0
    assert route.call_count == 1
    with session_factory() as s:
        assert s.scalar(select(Alert)).sent is False


def seed_muted(session_factory):
    def ev3(ext, odds):
        quotes = tuple(Quote(X12, o, D(str(v)))
                       for o, v in zip((Outcome.HOME, Outcome.DRAW, Outcome.AWAY), odds))
        return ScrapedEvent(ext, Sport.FOOTBALL, "L", "Slovan Bratislava", "Spartak Trnava",
                            START, quotes, f"https://sk/{ext}")

    with session_factory() as s:
        persist_snapshot(s, PINNACLE, [ev3("p1", (1.149, 8.86, 12.41))],
                         started_at=NOW - timedelta(seconds=10),
                         finished_at=NOW - timedelta(seconds=10))
        ensure_bookmaker(s, NIKE_SK, "Niké")
        persist_snapshot(s, NIKE_SK, [ev3("n1", (1.10, 8.80, 18.00))],
                         started_at=NOW - timedelta(seconds=5),
                         finished_at=NOW - timedelta(seconds=5))


async def test_muted_alert_not_sent(session_factory, respx_mock):
    seed_muted(session_factory)
    route = respx_mock.post(URL).respond(200, json={"ok": True})
    async with httpx.AsyncClient() as client:
        notifier = TelegramNotifier("TOK", "42", client)
        assert await pipeline_once(session_factory, notifier, SETTINGS, NOW) == 0
        assert await pipeline_once(session_factory, notifier, SETTINGS, NOW) == 0
    assert route.call_count == 0
    with session_factory() as s:
        alert = s.scalar(select(Alert))
        assert alert.muted is True and alert.sent is False


async def test_evaluate_once_runs_close_and_settle(monkeypatch):
    import asyncio
    import contextlib

    from compbet import runner
    from compbet.collectors.fortuna import FortunaResultSource
    from compbet.evaluation import NikeResultSource, PendingResult

    calls = []
    seen = []
    monkeypatch.setattr(runner, "close_alerts", lambda s, n, st: calls.append("close") or 0)

    async def fake_settle(session, sources, now, settings):
        calls.append("settle")
        seen.append(sources)
        if "nike_sk" in sources:
            p = PendingResult(1, 2, "x", Sport.HOCKEY, MarketType.MONEYLINE, None,
                              Outcome.HOME, "L", NOW)
            await sources["nike_sk"].results([p])
        return 0

    monkeypatch.setattr(runner, "settle_results", fake_settle)

    class Fake:
        fetched = []

        async def fetch_result_bets(self, client, ext, needed):
            self.fetched.append((client, ext, needed))
            return []

    def sf():
        return contextlib.nullcontext(object())

    collector = Fake()
    collectors = {"nike_sk": collector, "fortuna_sk": object(), PINNACLE: object()}
    locks = {code: asyncio.Lock() for code in collectors}
    await runner.evaluate_once(sf, collectors, "client", locks, SETTINGS, NOW)
    assert calls == ["close", "settle"]
    assert set(seen[0]) == {"nike_sk", "fortuna_sk"}
    assert isinstance(seen[0]["nike_sk"], NikeResultSource)
    assert isinstance(seen[0]["fortuna_sk"], FortunaResultSource)
    assert collector.fetched == [("client", "x", {"324"})]

    no_fortuna = SETTINGS.model_copy(update={"fortuna_enabled": False})
    await runner.evaluate_once(sf, collectors, "client", locks, no_fortuna, NOW)
    assert set(seen[1]) == {"nike_sk"}

    def boom(s, n, st):
        raise RuntimeError("x")

    monkeypatch.setattr(runner, "close_alerts", boom)
    with pytest.raises(RuntimeError):
        await runner.evaluate_once(sf, collectors, "client", locks, SETTINGS, NOW)


class _Stop(Exception):
    pass


def _sleeper(after, on_sleep=None):
    """sleep replacement: records delays, raises _Stop on call number `after`."""
    calls = []

    async def sleep(delay):
        calls.append(delay)
        if on_sleep:
            on_sleep(len(calls))
        if len(calls) >= after:
            raise _Stop

    sleep.calls = calls
    return sleep


class Recorder:
    def __init__(self, code="fortuna_sk"):
        self.code, self.name = code, code
        self.windows = []

    async def fetch(self, client, now, window_hours):
        self.windows.append(window_hours)
        return []


async def test_collector_loop_reads_window_each_cycle(session_factory):
    import asyncio

    from compbet import runner
    from compbet.config import SettingsProvider

    provider = SettingsProvider(Settings(_env_file=None, database_url="sqlite://",
                                         near_window_hours=6))
    rec = Recorder()
    # sleep 1 = initial jitter, 2 = after cycle 1 (change window), 3 = after cycle 2 -> stop
    sleep = _sleeper(3, lambda n: provider.apply({"near_window_hours": 3}) if n == 2 else None)
    with pytest.raises(_Stop):
        await runner._collector_loop(rec, "near", asyncio.Lock(), session_factory, None,
                                     provider, sleep)
    assert rec.windows == [6, 3]


async def test_disabled_collector_skipped(session_factory):
    import asyncio

    from compbet import runner
    from compbet.config import SettingsProvider

    provider = SettingsProvider(Settings(_env_file=None, database_url="sqlite://",
                                         fortuna_enabled=False, near_interval_seconds=77))
    rec = Recorder()
    sleep = _sleeper(3, lambda n: provider.apply({"fortuna_enabled": True}) if n == 2 else None)
    with pytest.raises(_Stop):
        await runner._collector_loop(rec, "near", asyncio.Lock(), session_factory, None,
                                     provider, sleep)
    # sleep 1 jitter, cycle 1 disabled (sleeps 77), enabled, cycle 2 fetch
    assert sleep.calls[1] == 77
    assert rec.windows == [Settings(_env_file=None, database_url="sqlite://").near_window_hours]


async def test_pinnacle_has_no_enable_flag(session_factory):
    import asyncio

    from compbet import runner
    from compbet.config import SettingsProvider

    provider = SettingsProvider(Settings(_env_file=None, database_url="sqlite://"))
    rec = Recorder("pinnacle")
    with pytest.raises(_Stop):
        await runner._collector_loop(rec, "far", asyncio.Lock(), session_factory, None,
                                     provider, _sleeper(2))
    assert len(rec.windows) == 1


async def test_fortuna_failure_does_not_stop_nike(session_factory):
    import asyncio

    from compbet import runner
    from compbet.collectors.base import CollectorError
    from compbet.config import SettingsProvider

    class Failing(Recorder):
        async def fetch(self, client, now, window_hours):
            self.windows.append(window_hours)
            raise CollectorError("fortuna down")

    provider = SettingsProvider(Settings(_env_file=None, database_url="sqlite://"))
    fortuna, nike = Failing("fortuna_sk"), Recorder("nike_sk")
    results = await asyncio.gather(
        runner._collector_loop(fortuna, "near", asyncio.Lock(), session_factory, None,
                               provider, _sleeper(4)),
        runner._collector_loop(nike, "near", asyncio.Lock(), session_factory, None,
                               provider, _sleeper(4)),
        return_exceptions=True,
    )
    assert all(isinstance(r, _Stop) for r in results)
    assert len(fortuna.windows) == 3  # retried after backoff, never raised out of the loop
    assert len(nike.windows) == 3


async def test_health_loop_skips_disabled_collector(session_factory):
    from compbet import runner
    from compbet.config import SettingsProvider
    from compbet.db.models import Bookmaker, CollectorRun

    old = datetime.now(UTC) - timedelta(hours=2)
    with session_factory() as s:
        for code in ("nike_sk", "fortuna_sk"):
            bm = Bookmaker(code=code, name=code)
            s.add(bm)
            s.flush()
            s.add(CollectorRun(bookmaker_id=bm.id, started_at=old, finished_at=old,
                               ok=False, events_count=0, error="x"))
        s.commit()

    class Notifier:
        enabled = True

        def __init__(self):
            self.sent = []

        async def send(self, text):
            self.sent.append(text)

    provider = SettingsProvider(Settings(_env_file=None, database_url="sqlite://",
                                         fortuna_enabled=False))
    notifier = Notifier()
    collectors = [Recorder("nike_sk"), Recorder("fortuna_sk")]
    with pytest.raises(_Stop):
        await runner._health_loop(session_factory, notifier, provider, collectors, _sleeper(2))
    assert len(notifier.sent) == 1 and "nike_sk" in notifier.sent[0]


async def test_result_sources_skip_disabled_collectors():
    import asyncio

    from compbet import runner
    from compbet.db.models import FORTUNA_SK, NIKE_SK

    collectors = {NIKE_SK: Recorder(NIKE_SK), FORTUNA_SK: Recorder(FORTUNA_SK)}
    locks = {c: asyncio.Lock() for c in collectors}
    off = Settings(_env_file=None, database_url="sqlite://", fortuna_enabled=False)
    assert set(runner.result_sources(collectors, None, locks, off)) == {NIKE_SK}
    on = Settings(_env_file=None, database_url="sqlite://")
    assert set(runner.result_sources(collectors, None, locks, on)) == {NIKE_SK, FORTUNA_SK}
