import asyncio
import logging
import random
import signal
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from compbet.collectors.base import Collector, CollectorError
from compbet.collectors.fortuna import FortunaCollector, FortunaResultSource
from compbet.collectors.nike import NikeCollector
from compbet.collectors.pinnacle import PinnacleCollector
from compbet.config import Settings, SettingsProvider, collector_enabled, load_settings
from compbet.db.models import (
    FORTUNA_SK,
    NIKE_SK,
    PINNACLE,
    Alert,
    Bookmaker,
    BookmakerEvent,
    Event,
    Team,
    ensure_bookmaker,
)
from compbet.db.session import make_engine, make_session_factory
from compbet.detector import Edge, find_edges, record_new_alerts
from compbet.domain import MarketKey, MarketType, Outcome, Sport
from compbet.evaluation import NikeResultSource, ResultSource, close_alerts, settle_results
from compbet.health import HealthTracker, stale_collectors
from compbet.matching.matcher import ensure_canonical_events, match_unmatched
from compbet.notify.telegram import NotifyError, TelegramNotifier, format_alert
from compbet.storage import persist_snapshot, record_failed_run

log = logging.getLogger(__name__)

BACKOFF_START = 60
BACKOFF_MAX = 600
PIPELINE_INTERVAL = 15
HEALTH_INTERVAL = 60
RESEND_WINDOW = timedelta(minutes=5)
NEAR_JITTER = 10
FAR_JITTER = 60

_warned_disabled = False

SessionFactory = sessionmaker[Session]
Sleep = Callable[[float], Awaitable[None]]


def configure_logging() -> None:
    logging.basicConfig(
        stream=sys.stdout,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx logs full request URLs at INFO; the Telegram URL contains the bot token
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def next_backoff(current: int) -> int:
    return BACKOFF_START if current <= 0 else min(current * 2, BACKOFF_MAX)


async def run_collector_once(
    collector: Collector,
    window_hours: int,
    session_factory: SessionFactory,
    client: httpx.AsyncClient,
    now: datetime,
) -> bool:
    started = datetime.now(UTC)
    try:
        events = await collector.fetch(client, now, window_hours)
        with session_factory() as session:
            persist_snapshot(
                session,
                collector.code,
                events,
                started_at=started,
                finished_at=datetime.now(UTC),
            )
        return True
    except (CollectorError, httpx.HTTPError) as exc:
        log.warning("%s: fetch failed: %s", collector.code, exc)
        error = f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # a 24/7 loop must not die, but never fail silently
        log.exception("%s: unexpected error", collector.code)
        error = f"unexpected {type(exc).__name__}: {exc}"
    try:
        with session_factory() as session:
            record_failed_run(
                session,
                collector.code,
                started_at=started,
                finished_at=datetime.now(UTC),
                error=error,
            )
    except Exception:
        log.exception("%s: could not record failed run", collector.code)
    return False


def _edge_from_alert(session: Session, alert: Alert) -> Edge | None:
    be = session.get(BookmakerEvent, alert.bookmaker_event_id)
    event = session.get(Event, alert.event_id)
    if be is None or event is None:
        return None
    bm = session.get(Bookmaker, be.bookmaker_id)
    home = session.get(Team, event.home_team_id)
    away = session.get(Team, event.away_team_id)
    return Edge(
        bookmaker_event_id=be.id,
        event_id=event.id,
        bookmaker_name=bm.name,
        sport=Sport(event.sport),
        league=event.league,
        home=home.name,
        away=away.name,
        start_time=event.start_time,
        url=be.url or None,
        market=MarketKey(MarketType(alert.market_type), alert.line),
        outcome=Outcome(alert.outcome),
        sk_odds=alert.sk_odds,
        fair_odds=alert.fair_odds,
        edge=alert.edge,
        pinnacle_move=None,
        muted=alert.muted,
        pin_overround=alert.pin_overround or 0.0,
    )


async def pipeline_once(
    session_factory: SessionFactory,
    notifier: TelegramNotifier,
    settings: Settings,
    now: datetime,
) -> int:
    global _warned_disabled
    sent = 0
    with session_factory() as session:
        ensure_canonical_events(session, now=now)
        codes = session.scalars(select(Bookmaker.code).where(Bookmaker.code != PINNACLE)).all()
        for code in codes:
            match_unmatched(session, code, now)
        edges = find_edges(session, now, settings)
        new_edges = {
            alert.id: edge
            for edge, alert in record_new_alerts(session, edges, now, settings.realert_step)
        }
        if not notifier.enabled:
            if not _warned_disabled:
                log.warning("Telegram not configured; alerts are recorded but not sent")
                _warned_disabled = True
            return 0
        # new alerts plus recent unsent ones (failed earlier) for events not yet started
        pending = session.scalars(
            select(Alert)
            .join(Event, Event.id == Alert.event_id)
            .where(
                Alert.sent.is_(False),
                Alert.muted.is_(False),
                Alert.created_at >= now - RESEND_WINDOW,
                Event.start_time > now,
            )
            .order_by(Alert.id)
        ).all()
        current = {
            (e.bookmaker_event_id, e.market.type.value, e.market.line, e.outcome.value)
            for e in edges
            if not e.muted
        }
        for alert in pending:
            alert_id = alert.id
            if (alert.bookmaker_event_id, alert.market_type, alert.line, alert.outcome) not in current:
                continue  # edge no longer exists: do not send a stale alert
            edge = new_edges.get(alert_id) or _edge_from_alert(session, alert)
            if edge is None:
                continue
            try:
                text = format_alert(
                    edge,
                    now,
                    alert_id=alert_id,
                    web_base_url=settings.web_base_url,
                    max_overround=settings.max_overround,
                )
                await notifier.send(text)
            except NotifyError as exc:
                log.error("alert %s not sent: %s", alert_id, exc)
                continue
            session.get(Alert, alert_id).sent = True
            session.commit()
            sent += 1
    return sent


def compute_delay(interval: int, jitter: int, rng: random.Random | None = None) -> float:
    return interval + (rng or random).uniform(-jitter, jitter)


async def _collector_loop(
    collector: Collector,
    kind: Literal["near", "far"],
    lock: asyncio.Lock,
    session_factory: SessionFactory,
    client: httpx.AsyncClient,
    provider: SettingsProvider,
    sleep: Sleep = asyncio.sleep,
) -> None:
    jitter = NEAR_JITTER if kind == "near" else FAR_JITTER
    await sleep(random.uniform(0, jitter))
    backoff = 0
    while True:
        settings = provider.current()  # re-read each cycle so admin changes apply live
        window_hours = getattr(settings, f"{kind}_window_hours")
        interval = getattr(settings, f"{kind}_interval_seconds")
        if not collector_enabled(settings, collector.code):
            await sleep(interval)
            continue
        async with lock:  # near and far loops of one collector never overlap
            ok = await run_collector_once(
                collector, window_hours, session_factory, client, datetime.now(UTC)
            )
        if ok:
            backoff = 0
            delay = compute_delay(interval, jitter)
        else:
            backoff = next_backoff(backoff)
            delay = backoff
        await sleep(delay)


async def _pipeline_loop(
    session_factory: SessionFactory,
    notifier: TelegramNotifier,
    provider: SettingsProvider,
    sleep: Sleep = asyncio.sleep,
) -> None:
    while True:
        try:
            await pipeline_once(session_factory, notifier, provider.current(), datetime.now(UTC))
        except Exception:
            log.exception("pipeline failed")
        await sleep(PIPELINE_INTERVAL)


RESULT_SOURCES: dict[str, Callable[..., ResultSource]] = {
    NIKE_SK: NikeResultSource,
    FORTUNA_SK: FortunaResultSource,
}


def result_sources(
    collectors: dict[str, Collector],
    client: httpx.AsyncClient,
    locks: dict[str, asyncio.Lock],
    settings: Settings,
) -> dict[str, ResultSource]:
    """Result sources of the enabled collectors; each shares its collector's lock."""
    sources: dict[str, ResultSource] = {}
    for code, factory in RESULT_SOURCES.items():
        collector = collectors.get(code)
        if collector is None or not collector_enabled(settings, code):
            continue
        sources[code] = factory(collector, client, locks[code])
    return sources


async def evaluate_once(
    session_factory: SessionFactory,
    collectors: dict[str, Collector],
    client: httpx.AsyncClient,
    locks: dict[str, asyncio.Lock],
    settings: Settings,
    now: datetime,
) -> None:
    sources = result_sources(collectors, client, locks, settings)
    with session_factory() as session:
        close_alerts(session, now, settings)
        await settle_results(session, sources, now, settings)


async def _evaluation_loop(
    session_factory: SessionFactory,
    collectors: dict[str, Collector],
    client: httpx.AsyncClient,
    locks: dict[str, asyncio.Lock],
    provider: SettingsProvider,
    sleep: Sleep = asyncio.sleep,
) -> None:
    while True:
        settings = provider.current()
        try:
            await evaluate_once(
                session_factory, collectors, client, locks, settings, datetime.now(UTC)
            )
        except Exception:
            log.exception("evaluation failed")
        await sleep(settings.eval_interval_seconds)


async def _health_loop(
    session_factory: SessionFactory,
    notifier: TelegramNotifier,
    provider: SettingsProvider,
    collectors: list[Collector],
    sleep: Sleep = asyncio.sleep,
) -> None:
    tracker = HealthTracker({c.code: c.name for c in collectors})
    codes = [c.code for c in collectors]
    while True:
        await sleep(HEALTH_INTERVAL)
        try:
            current = provider.current()
            minutes = current.stale_minutes
            enabled = [c for c in codes if collector_enabled(current, c)]
            for code in codes:
                if code not in enabled:
                    tracker.forget(code)  # no "recovered" message when merely switched off
            with session_factory() as session:
                stale = stale_collectors(session, enabled, datetime.now(UTC), minutes)
            for message in tracker.transitions(stale, minutes):
                log.warning(message)
                if not notifier.enabled:
                    continue
                try:
                    await notifier.send(message)
                except NotifyError as exc:
                    log.error("health message not sent: %s", exc)
        except Exception:
            log.exception("health check failed")


async def main() -> None:
    configure_logging()
    provider = SettingsProvider(load_settings())
    settings = provider.current()  # startup-only values: database_url, tokens
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    nike = NikeCollector()
    fortuna = FortunaCollector(provider)
    collectors: list[Collector] = [
        PinnacleCollector(api_key=settings.pinnacle_api_key),
        nike,
        fortuna,
    ]
    with session_factory() as session:
        for c in collectors:
            ensure_bookmaker(session, c.code, c.name)
        session.commit()
    async with httpx.AsyncClient(timeout=20) as client:
        notifier = TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id, client)
        tasks = []
        locks = {c.code: asyncio.Lock() for c in collectors}
        for c in collectors:
            lock = locks[c.code]
            for kind in ("near", "far"):
                tasks.append(_collector_loop(c, kind, lock, session_factory, client, provider))
        tasks.append(_pipeline_loop(session_factory, notifier, provider))
        by_code = {c.code: c for c in collectors}
        tasks.append(_evaluation_loop(session_factory, by_code, client, locks, provider))
        tasks.append(_health_loop(session_factory, notifier, provider, collectors))
        runner = asyncio.gather(*tasks)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, runner.cancel)
            except NotImplementedError:  # Windows event loops
                pass
        try:
            await runner
        except asyncio.CancelledError:
            log.info("shutting down")
        finally:
            runner.cancel()
            engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
