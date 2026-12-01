import asyncio
import logging
import random
import sys
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from compbet.collectors.base import Collector, CollectorError
from compbet.collectors.nike import NikeCollector
from compbet.collectors.pinnacle import PinnacleCollector
from compbet.config import Settings
from compbet.db.models import PINNACLE, Alert, Bookmaker, ensure_bookmaker
from compbet.db.session import make_engine, make_session_factory
from compbet.detector import find_edges, record_new_alerts
from compbet.health import HealthTracker, stale_collectors
from compbet.matching.matcher import ensure_canonical_events, match_unmatched
from compbet.notify.telegram import NotifyError, TelegramNotifier, format_alert
from compbet.storage import persist_snapshot, record_failed_run

log = logging.getLogger(__name__)

BACKOFF_START = 60
BACKOFF_MAX = 600
PIPELINE_INTERVAL = 15
HEALTH_INTERVAL = 60

SessionFactory = sessionmaker[Session]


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


async def pipeline_once(
    session_factory: SessionFactory,
    notifier: TelegramNotifier,
    settings: Settings,
    now: datetime,
) -> int:
    sent = 0
    with session_factory() as session:
        ensure_canonical_events(session, now=now)
        codes = session.scalars(select(Bookmaker.code).where(Bookmaker.code != PINNACLE)).all()
        for code in codes:
            match_unmatched(session, code, now)
        edges = find_edges(session, now, settings)
        for edge, alert in record_new_alerts(session, edges, now, settings.realert_step):
            alert_id = alert.id
            try:
                await notifier.send(format_alert(edge, now))
            except NotifyError as exc:
                log.error("alert %s not sent: %s", alert_id, exc)
                continue
            session.get(Alert, alert_id).sent = True
            session.commit()
            sent += 1
    return sent


async def _collector_loop(
    collector: Collector,
    window_hours: int,
    interval: int,
    lock: asyncio.Lock,
    session_factory: SessionFactory,
    client: httpx.AsyncClient,
) -> None:
    await asyncio.sleep(random.uniform(0, min(interval, 10)))
    backoff = 0
    while True:
        async with lock:  # near and far loops of one collector never overlap
            ok = await run_collector_once(
                collector, window_hours, session_factory, client, datetime.now(UTC)
            )
        if ok:
            backoff = 0
            delay = interval * random.uniform(0.9, 1.1)
        else:
            backoff = next_backoff(backoff)
            delay = backoff
        await asyncio.sleep(delay)


async def _pipeline_loop(
    session_factory: SessionFactory, notifier: TelegramNotifier, settings: Settings
) -> None:
    while True:
        try:
            await pipeline_once(session_factory, notifier, settings, datetime.now(UTC))
        except Exception:
            log.exception("pipeline failed")
        await asyncio.sleep(PIPELINE_INTERVAL)


async def _health_loop(
    session_factory: SessionFactory,
    notifier: TelegramNotifier,
    settings: Settings,
    collectors: list[Collector],
) -> None:
    tracker = HealthTracker({c.code: c.name for c in collectors}, settings.stale_minutes)
    codes = [c.code for c in collectors]
    while True:
        await asyncio.sleep(HEALTH_INTERVAL)
        try:
            with session_factory() as session:
                stale = stale_collectors(session, codes, datetime.now(UTC), settings.stale_minutes)
            for message in tracker.transitions(stale):
                log.warning(message)
                try:
                    await notifier.send(message)
                except NotifyError as exc:
                    log.error("health message not sent: %s", exc)
        except Exception:
            log.exception("health check failed")


async def main() -> None:
    configure_logging()
    settings = Settings()
    engine = make_engine(settings.database_url)
    session_factory = make_session_factory(engine)
    collectors: list[Collector] = [
        PinnacleCollector(api_key=settings.pinnacle_api_key),
        NikeCollector(),
    ]
    with session_factory() as session:
        for c in collectors:
            ensure_bookmaker(session, c.code, c.name)
        session.commit()
    async with httpx.AsyncClient(timeout=20) as client:
        notifier = TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id, client)
        tasks = []
        for c in collectors:
            lock = asyncio.Lock()
            for hours, interval in (
                (settings.near_window_hours, settings.near_interval_seconds),
                (settings.far_window_hours, settings.far_interval_seconds),
            ):
                tasks.append(_collector_loop(c, hours, interval, lock, session_factory, client))
        tasks.append(_pipeline_loop(session_factory, notifier, settings))
        tasks.append(_health_loop(session_factory, notifier, settings, collectors))
        await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
