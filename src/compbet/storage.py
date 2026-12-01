from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from compbet.db.models import BookmakerEvent, CollectorRun, OddsChange, ensure_bookmaker
from compbet.domain import MarketType, Outcome, ScrapedEvent

QuoteKey = tuple[MarketType, Decimal | None, Outcome]
LatestValue = tuple[Decimal | None, datetime]


@dataclass
class PersistStats:
    events: int
    new_events: int
    odds_changes: int


def latest_quotes_many(session: Session, event_ids: list[int]) -> dict[int, dict[QuoteKey, LatestValue]]:
    """Latest row per (event, market, line, outcome); portable (no DISTINCT ON)."""
    result: dict[int, dict[QuoteKey, LatestValue]] = {i: {} for i in event_ids}
    if not event_ids:
        return result
    # max(id) is monotonic with insertion, so it is tie-safe vs. max(observed_at)
    latest_ids = (
        select(func.max(OddsChange.id))
        .where(OddsChange.bookmaker_event_id.in_(event_ids))
        .group_by(
            OddsChange.bookmaker_event_id,
            OddsChange.market_type,
            OddsChange.line,
            OddsChange.outcome,
        )
    )
    rows = session.execute(select(OddsChange).where(OddsChange.id.in_(latest_ids)))
    for oc in rows.scalars():
        key = (MarketType(oc.market_type), oc.line, Outcome(oc.outcome))
        result[oc.bookmaker_event_id][key] = (oc.odds, oc.observed_at)
    return result


def latest_quotes(session: Session, bookmaker_event_id: int) -> dict[QuoteKey, LatestValue]:
    return latest_quotes_many(session, [bookmaker_event_id])[bookmaker_event_id]


def _persist(
    session: Session,
    bookmaker_code: str,
    events: list[ScrapedEvent],
    *,
    started_at: datetime,
    finished_at: datetime,
) -> PersistStats:
    events = list({e.external_id: e for e in events}.values())  # last wins
    bm = ensure_bookmaker(session, bookmaker_code, bookmaker_code)
    existing = {
        be.external_id: be
        for be in session.scalars(
            select(BookmakerEvent).where(
                BookmakerEvent.bookmaker_id == bm.id,
                BookmakerEvent.external_id.in_([e.external_id for e in events]),
            )
        )
    }
    new_events = 0
    pairs: list[tuple[BookmakerEvent, ScrapedEvent]] = []
    for ev in events:
        be = existing.get(ev.external_id)
        if be is None:
            be = BookmakerEvent(
                bookmaker_id=bm.id,
                external_id=ev.external_id,
                sport=ev.sport.value,
                league_raw=ev.league,
                home_raw=ev.home,
                away_raw=ev.away,
                start_time=ev.start_time,
                url=ev.url or "",
                first_seen_at=finished_at,
                last_seen_at=finished_at,
            )
            session.add(be)
            existing[ev.external_id] = be
            new_events += 1
        else:
            be.sport = ev.sport.value
            be.league_raw = ev.league
            be.home_raw = ev.home
            be.away_raw = ev.away
            be.start_time = ev.start_time
            be.url = ev.url or ""
            be.last_seen_at = finished_at
        pairs.append((be, ev))
    session.flush()

    latest = latest_quotes_many(session, [be.id for be, _ in pairs])
    changes = 0
    for be, ev in pairs:
        current = latest[be.id]
        wanted: dict[QuoteKey, Decimal] = {}
        for q in ev.quotes:  # last wins on duplicate keys
            key = (q.market.type, _q(q.market.line, "0.01"), q.outcome)
            wanted[key] = _q(q.odds, "0.001")
        seen = set(wanted)
        for key, odds in wanted.items():
            prev = current.get(key)
            if prev is None or prev[0] is None or prev[0] != odds:
                session.add(_row(be.id, key, odds, finished_at))
                changes += 1
        for key, (value, _) in current.items():
            if key not in seen and value is not None:
                session.add(_row(be.id, key, None, finished_at))
                changes += 1

    session.add(
        CollectorRun(
            bookmaker_id=bm.id,
            started_at=started_at,
            finished_at=finished_at,
            ok=True,
            events_count=len(events),
        )
    )
    session.commit()
    return PersistStats(events=len(events), new_events=new_events, odds_changes=changes)


def _q(value: Decimal | None, exp: str) -> Decimal | None:
    return None if value is None else value.quantize(Decimal(exp), rounding=ROUND_HALF_UP)


def persist_snapshot(
    session: Session,
    bookmaker_code: str,
    events: list[ScrapedEvent],
    *,
    started_at: datetime,
    finished_at: datetime,
) -> PersistStats:
    try:
        return _persist(
            session, bookmaker_code, events, started_at=started_at, finished_at=finished_at
        )
    except BaseException:
        session.rollback()
        raise


def _row(be_id: int, key: QuoteKey, odds: Decimal | None, at: datetime) -> OddsChange:
    mt, line, outcome = key
    return OddsChange(
        bookmaker_event_id=be_id,
        market_type=mt.value,
        line=line,
        outcome=outcome.value,
        odds=odds,
        observed_at=at,
    )


def record_failed_run(
    session: Session,
    bookmaker_code: str,
    *,
    started_at: datetime,
    finished_at: datetime,
    error: str,
) -> None:
    session.rollback()
    bm = ensure_bookmaker(session, bookmaker_code, bookmaker_code)
    session.add(
        CollectorRun(
            bookmaker_id=bm.id,
            started_at=started_at,
            finished_at=finished_at,
            ok=False,
            events_count=0,
            error=error[:2000],
        )
    )
    session.commit()
