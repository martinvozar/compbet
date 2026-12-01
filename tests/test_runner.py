import logging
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
from compbet.runner import configure_logging, next_backoff, pipeline_once, run_collector_once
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
