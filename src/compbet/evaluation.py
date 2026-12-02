"""Evaluation of alerts: CLV, Niké/Pinnacle moves, "who corrected" verdict, profit."""

import asyncio
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from compbet.collectors.base import CollectorError
from compbet.collectors.nike import RESULT_MARKETS, find_result, result_tip
from compbet.config import Settings
from compbet.db.models import (
    NIKE_SK,
    PINNACLE,
    Alert,
    AlertEval,
    Bookmaker,
    BookmakerEvent,
    CollectorRun,
    Event,
    OddsChange,
)
from compbet.detector import key_clause, sk_outcome
from compbet.domain import MarketKey, MarketType, Outcome, Sport
from compbet.fairodds import REQUIRED_OUTCOMES, fair_odds

log = logging.getLogger(__name__)

_EPS = 1e-9


@dataclass(frozen=True)
class Moves:
    clv: float | None
    sk_move: float | None
    pin_move: float | None
    gap_close: float | None
    verdict: str | None


def moves(
    sk_odds: Decimal,
    fair_odds: Decimal,
    sk_close: Decimal | None,
    pin_fair_close: Decimal | None,
    *,
    none_below: float = 0.25,
    share: float = 0.6,
    diverged_above: float = 1.25,
) -> Moves:
    """Compute CLV, the moves of both sides and the verdict for one bet.

    clv needs only pin_fair_close, sk_move only sk_close, pin_move only
    pin_fair_close; gap_close and verdict need both.
    """
    clv = None
    if pin_fair_close is not None:
        clv = float(sk_odds / pin_fair_close) - 1

    sk_move = None
    if sk_close is not None:
        sk_move = math.log(float(sk_close / sk_odds))

    pin_move = None
    if pin_fair_close is not None:
        pin_move = math.log(float(pin_fair_close / fair_odds))

    gap_close = None
    result = None
    if sk_close is not None and pin_fair_close is not None:
        gap_close = math.log(float(sk_close / pin_fair_close))
        gap0 = math.log(float(sk_odds / fair_odds))
        result = verdict(
            gap0, sk_move, pin_move, gap_close,
            none_below=none_below, share=share, diverged_above=diverged_above,
        )

    return Moves(clv=clv, sk_move=sk_move, pin_move=pin_move, gap_close=gap_close, verdict=result)


def verdict(
    gap0: float,
    sk_move: float,
    pin_move: float,
    gap_close: float,
    *,
    none_below: float = 0.25,
    share: float = 0.6,
    diverged_above: float = 1.25,
) -> str | None:
    """Classify which side corrected the gap between Niké and Pinnacle fair odds.

    Returns "diverged", "none", "nike", "pinnacle", "both", or None when there
    is no positive initial gap to explain.
    """
    if gap0 <= 0:
        return None
    if gap_close > gap0 * diverged_above + _EPS:
        return "diverged"
    closed = gap0 - gap_close
    if closed < gap0 * none_below - _EPS:
        return "none"
    n = -sk_move / closed
    p = pin_move / closed
    if n >= share - _EPS:
        return "nike"
    if p >= share - _EPS:
        return "pinnacle"
    return "both"


def profit(result: str, sk_odds: Decimal) -> float | None:
    """Profit of one unit stake at the Niké odds; None for unknown results."""
    if result == "win":
        return float(sk_odds) - 1
    if result == "loss":
        return -1.0
    if result == "void":
        return 0.0
    return None


def result_from_win_state(win_state: object) -> str:
    """Map a Niké winState to win, loss, void or unknown (logs unknown states)."""
    if win_state == "Win":
        return "win"
    if win_state == "Losing":
        return "loss"
    if win_state is None:
        return "void"
    log.warning("unknown Niké winState: %r", win_state)
    return "unknown"


# --- close part (from the database) ----------------------------------------------

PAIRED = ("auto", "manual")
_ODDS_PLACES = Decimal("0.001")  # alert.fair_odds / alert_eval.pin_fair_close precision
_RUN_MAX = timedelta(hours=1)  # a collector run never takes this long


def pinnacle_event(session: Session, event_id: int | None) -> BookmakerEvent | None:
    """Pinnacle bookmaker event of a canonical event: newest last_seen_at, then highest id."""
    if event_id is None:
        return None
    return session.scalar(
        select(BookmakerEvent)
        .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .where(
            Bookmaker.code == PINNACLE,
            BookmakerEvent.event_id == event_id,
            BookmakerEvent.match_status.in_(PAIRED),
        )
        .order_by(BookmakerEvent.last_seen_at.desc(), BookmakerEvent.id.desc())
        .limit(1)
    )


def closing_value(
    session: Session,
    be_id: int,
    market: MarketKey,
    outcome: Outcome,
    start: datetime,
    *,
    close_at: timedelta = timedelta(minutes=1),
    null_fallback: timedelta = timedelta(minutes=60),
) -> Decimal | None:
    """Odds in force at start - close_at (latest row at or before it; ties: highest id).

    If that row is NULL (outcome withdrawn), the last non-NULL value is used, but only
    when the row that ended its validity is at or after start - null_fallback.
    """
    rows = session.scalars(
        select(OddsChange)
        .where(*key_clause(be_id, market, outcome), OddsChange.observed_at <= start - close_at)
        .order_by(OddsChange.observed_at.desc(), OddsChange.id.desc())
    )
    limit = start - null_fallback
    for row in rows:
        if row.odds is not None:
            return row.odds  # every NULL row after it is >= limit, else we returned None
        if row.observed_at < limit:  # any older value ended before the fallback limit
            return None
    return None


def fresh_at_start(
    session: Session,
    bookmaker_id: int,
    start: datetime,
    *,
    before: timedelta = timedelta(minutes=15),
    after: timedelta = timedelta(minutes=5),
) -> bool:
    """The bookmaker had an ok collector run finished in [start - before, start + after]."""
    run = session.scalar(
        select(CollectorRun.id)
        .where(
            CollectorRun.bookmaker_id == bookmaker_id,
            # started_at range only lets ix_collector_run_bm_started serve the query
            CollectorRun.started_at >= start - before - _RUN_MAX,
            CollectorRun.started_at <= start + after,
            CollectorRun.ok.is_(True),
            CollectorRun.finished_at >= start - before,
            CollectorRun.finished_at <= start + after,
        )
        .limit(1)
    )
    return run is not None


def pinnacle_fair_close(
    session: Session,
    pin_be: BookmakerEvent,
    market: MarketKey,
    outcome: Outcome,
    start: datetime,
    method: str,
    *,
    close_at: timedelta = timedelta(minutes=1),
    null_fallback: timedelta = timedelta(minutes=60),
) -> Decimal | None:
    """Fair closing odds of one outcome from the closing values of all market outcomes.

    Freshness is not checked here; the caller applies fresh_at_start.
    """
    required = REQUIRED_OUTCOMES.get(market.type)
    if required is None or outcome not in required:
        return None
    odds = [
        closing_value(
            session, pin_be.id, market, o, start, close_at=close_at, null_fallback=null_fallback
        )
        for o in required
    ]
    if any(v is None or v <= 1 for v in odds):
        return None
    return fair_odds(odds, method)[required.index(outcome)]


def sk_first_move_at(
    session: Session,
    sk_be_id: int,
    market: MarketKey,
    sk_out: Outcome,
    after: datetime,
    start: datetime,
    *,
    bounce: timedelta = timedelta(minutes=2),
    ignore_last: timedelta = timedelta(minutes=5),
) -> datetime | None:
    """First Niké reaction after the alert, ignoring the last ignore_last before start.

    A row counts when its odds differ from the odds in force at `after`. A NULL row
    counts only if the next row is not a return to those odds within `bounce`.
    """
    key = key_clause(sk_be_id, market, sk_out)
    base_row = session.scalar(
        select(OddsChange)
        .where(*key, OddsChange.observed_at <= after)
        .order_by(OddsChange.observed_at.desc(), OddsChange.id.desc())
        .limit(1)
    )
    base = base_row.odds if base_row is not None else None
    cutoff = start - ignore_last
    # rows up to cutoff + bounce so a return right after the cutoff still cancels a NULL
    rows = list(
        session.scalars(
            select(OddsChange)
            .where(
                *key,
                OddsChange.observed_at > after,
                OddsChange.observed_at < cutoff + bounce,
            )
            .order_by(OddsChange.observed_at, OddsChange.id)
        )
    )
    for i, row in enumerate(rows):
        if row.observed_at >= cutoff:
            break
        if row.odds == base:
            continue
        if row.odds is None:
            nxt = rows[i + 1] if i + 1 < len(rows) else None
            bounced = (
                nxt is not None and nxt.observed_at - row.observed_at <= bounce and nxt.odds == base
            )
            if bounced:
                continue
        return row.observed_at
    return None


def _usable(value: Decimal | None) -> Decimal | None:
    return value if value is not None and value > 1 else None


def close_alerts(session: Session, now: datetime, settings: Settings) -> int:
    """Create the close part (AlertEval) for alerts whose event started >= eval_close_delay_minutes ago.

    Alerts that already have an AlertEval are skipped. An alert whose computation fails is
    logged and skipped (retried next cycle). Commits once; returns the number created.
    """
    todo = session.execute(
        select(Alert, Event)
        .join(Event, Event.id == Alert.event_id)
        .outerjoin(AlertEval, AlertEval.alert_id == Alert.id)
        .where(AlertEval.alert_id.is_(None), Event.start_time <= now - timedelta(minutes=settings.eval_close_delay_minutes))
        .order_by(Alert.id)
    ).all()
    rows: list[AlertEval] = []
    for alert, event in todo:
        alert_id = alert.id
        try:
            rows.append(_close_one(session, alert, event, now, settings))
        except Exception:
            log.exception("close part failed for alert %s", alert_id)
            # nothing is pending yet (rows are added below); clears an aborted transaction
            session.rollback()
    if rows:
        session.add_all(rows)
        session.commit()
    return len(rows)


def _close_one(
    session: Session, alert: Alert, event: Event, now: datetime, settings: Settings
) -> AlertEval:
    be = session.get(BookmakerEvent, alert.bookmaker_event_id)
    if be is None or be.event_id != alert.event_id:
        return AlertEval(alert_id=alert.id, status="unpaired", closed_at=now)
    start = event.start_time
    market = MarketKey(MarketType(alert.market_type), alert.line)
    outcome = Outcome(alert.outcome)
    sk_out = sk_outcome(outcome, be.swapped)
    close_at = timedelta(minutes=settings.eval_close_at_minutes)
    null_fallback = timedelta(minutes=settings.eval_null_fallback_minutes)
    fresh_before = timedelta(minutes=settings.eval_fresh_before_minutes)
    fresh_after = timedelta(minutes=settings.eval_fresh_after_minutes)

    sk_close = None
    if fresh_at_start(session, be.bookmaker_id, start, before=fresh_before, after=fresh_after):
        sk_close = _usable(
            closing_value(
                session, be.id, market, sk_out, start,
                close_at=close_at, null_fallback=null_fallback,
            )
        )
    first_move = sk_first_move_at(
        session, be.id, market, sk_out, alert.created_at, start,
        bounce=timedelta(minutes=settings.eval_bounce_minutes),
        ignore_last=timedelta(minutes=settings.eval_ignore_last_minutes),
    )

    pin_be = pinnacle_event(session, alert.event_id)
    pin_close = None
    if pin_be is not None and fresh_at_start(
        session, pin_be.bookmaker_id, start, before=fresh_before, after=fresh_after
    ):
        fair = pinnacle_fair_close(
            session, pin_be, market, outcome, start, settings.margin_method,
            close_at=close_at, null_fallback=null_fallback,
        )
        if fair is not None:
            pin_close = _usable(fair.quantize(_ODDS_PLACES))

    m = moves(
        alert.sk_odds, alert.fair_odds, sk_close, pin_close,
        none_below=settings.verdict_none_below,
        share=settings.verdict_share,
        diverged_above=settings.verdict_diverged_above,
    )
    return AlertEval(
        alert_id=alert.id,
        status="no_data" if pin_be is None else "closed",
        sk_outcome=sk_out.value,
        pin_fair_close=pin_close,
        sk_close=sk_close,
        clv=m.clv,
        sk_move=m.sk_move,
        pin_move=m.pin_move,
        gap_close=m.gap_close,
        verdict=m.verdict,
        sk_first_move_at=first_move,
        closed_at=now,
    )


# --- result part (per-bookmaker result sources) -------------------------------------


@dataclass(frozen=True)
class PendingResult:
    """One alert waiting for its result, as plain values (no ORM access while fetching)."""

    alert_id: int
    be_id: int
    external_id: str
    sport: Sport
    market_type: MarketType
    line: Decimal | None
    sk_outcome: Outcome
    league: str
    start: datetime  # max(event.start_time, be.start_time)
    tries: int = 0  # result lookups already made for this alert


class ResultSource(Protocol):
    """Result lookup of one bookmaker: alert_id -> win|loss|void|unknown, None = not known yet."""

    bookmaker_code: str

    async def results(self, pending: list[PendingResult]) -> dict[int, str | None]: ...


class NikeResultBets(Protocol):
    async def fetch_result_bets(
        self, client: httpx.AsyncClient, sport_event_id: str, needed: set[str]
    ) -> list[dict]: ...


def _lookup(p: PendingResult) -> tuple[str, str] | None:
    """(market id, tip) that settles this eval, or None when Niké has no such market."""
    market_id = RESULT_MARKETS.get((p.sport, p.market_type))
    if market_id is None:
        return None
    try:
        return market_id, result_tip(p.sk_outcome)
    except ValueError:
        return None


class NikeResultSource:
    """Niké results from the event's result bets (one request per bookmaker event)."""

    bookmaker_code = NIKE_SK

    def __init__(
        self, collector: NikeResultBets, client: httpx.AsyncClient, lock: asyncio.Lock
    ) -> None:
        self._collector = collector
        self._client = client
        self._lock = lock

    async def results(self, pending: list[PendingResult]) -> dict[int, str | None]:
        out: dict[int, str | None] = {}
        todo: list[tuple[PendingResult, str, str]] = []
        for p in pending:
            found = _lookup(p)
            if found is None:
                log.warning(
                    "no Niké result market for %s %s %s",
                    p.sport.value, p.market_type.value, p.sk_outcome.value,
                )
                out[p.alert_id] = "unknown"
            else:
                todo.append((p, *found))
        if not todo:
            return out
        external_id = todo[0][0].external_id
        bets: list[dict] | None
        try:
            async with self._lock:  # shares the Niké rate limit with the collector loops
                bets = await self._collector.fetch_result_bets(
                    self._client, external_id, {m for _, m, _ in todo}
                )
        except CollectorError as exc:
            log.warning("Niké result fetch failed for %s: %s", external_id, exc)
            bets = None
        for p, market_id, tip in todo:
            found_result = None
            if bets is not None:
                try:
                    found_result = find_result(bets, market_id, p.line, tip)
                except (KeyError, IndexError, TypeError):
                    log.warning("malformed Niké result bet %s for %s", market_id, external_id)
            out[p.alert_id] = (
                None if found_result is None else result_from_win_state(found_result[1])
            )
        return out


@dataclass
class _Pending:
    row: AlertEval
    alert: Alert
    code: str  # bookmaker code
    result: PendingResult


def _settle(row: AlertEval, result: str, sk_odds: Decimal, now: datetime) -> None:
    row.result = result
    row.profit = profit(result, sk_odds)
    row.settled_at = now


def _pending_results(session: Session) -> tuple[list[_Pending], list[tuple[AlertEval, Alert]]]:
    """Pending evals of all bookmakers, plus rows whose frozen sk_outcome is unusable."""
    rows = session.execute(
        select(AlertEval, Alert, Event, BookmakerEvent, Bookmaker.code)
        .join(Alert, Alert.id == AlertEval.alert_id)
        .join(Event, Event.id == Alert.event_id)
        .join(BookmakerEvent, BookmakerEvent.id == Alert.bookmaker_event_id)
        .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .where(
            AlertEval.status.in_(("closed", "no_data")),
            AlertEval.result.is_(None),
        )
        .order_by(AlertEval.alert_id)
    ).all()
    pending: list[_Pending] = []
    broken: list[tuple[AlertEval, Alert]] = []
    for row, alert, event, be, code in rows:
        try:
            sk_out = Outcome(row.sk_outcome)
            sport = Sport(event.sport)
            market_type = MarketType(alert.market_type)
        except ValueError:
            broken.append((row, alert))
            continue
        result = PendingResult(
            alert_id=alert.id,
            be_id=be.id,
            external_id=be.external_id,
            sport=sport,
            market_type=market_type,
            line=alert.line,
            sk_outcome=sk_out,
            league=be.league_raw,
            start=max(event.start_time, be.start_time),
            tries=row.result_tries,
        )
        pending.append(_Pending(row, alert, code, result))
    return pending, broken


async def settle_results(
    session: Session, sources: dict[str, ResultSource], now: datetime, settings: Settings
) -> int:
    """Settle pending alerts through the result source of their bookmaker.

    Pending evals older than eval_result_give_up_days become 'unknown' without a fetch (also
    for bookmakers without a source); the others are looked up per bookmaker event (oldest
    first, at most eval_results_per_run events), not before eval_result_after_hours and at
    most every eval_result_retry_minutes. Commits per event; returns the number of evals that
    got a result.
    """
    give_up = timedelta(days=settings.eval_result_give_up_days)
    result_after = timedelta(hours=settings.eval_result_after_hours)
    retry = timedelta(minutes=settings.eval_result_retry_minutes)
    settled = 0
    pending, broken = _pending_results(session)

    for row, alert in broken:
        log.warning(
            "alert %s has unusable sport/market/outcome (%r, %r, %r)",
            alert.id, row.sk_outcome, alert.market_type, alert.event_id,
        )
        _settle(row, "unknown", alert.sk_odds, now)
        settled += 1
    live: list[_Pending] = []
    for p in pending:
        if now >= p.result.start + give_up:
            _settle(p.row, "unknown", p.alert.sk_odds, now)
            settled += 1
        else:
            live.append(p)
    if settled:
        session.commit()

    session.commit()  # end the read transaction before any awaited fetch

    groups: dict[int, list[_Pending]] = {}
    for p in live:
        if p.code not in sources:
            continue  # waits without a lookup; reaches the give-up path above
        if now < p.result.start + result_after:
            continue
        if p.row.result_checked_at is not None and p.row.result_checked_at > now - retry:
            continue
        groups.setdefault(p.result.be_id, []).append(p)
    batch = sorted(groups.values(), key=lambda g: (g[0].result.start, g[0].result.be_id))[
        : settings.eval_results_per_run
    ]

    for group in batch:
        try:
            settled += await _settle_event(session, group, sources[group[0].code], now)
        except Exception:
            log.exception("settling results failed for bookmaker event %s", group[0].result.be_id)
            session.rollback()
            _record_try(session, group, now)
    return settled


def _record_try(session: Session, group: list[_Pending], now: datetime) -> None:
    """After a failed event, still count the attempt (never raises)."""
    try:
        for p in group:
            if p.row.result is None:
                p.row.result_checked_at = now
                p.row.result_tries += 1
        session.commit()
    except Exception:
        log.exception(
            "recording result try failed for bookmaker event %s", group[0].result.be_id
        )
        session.rollback()


_RESULTS = ("win", "loss", "void", "unknown")


async def _settle_event(
    session: Session, group: list[_Pending], source: ResultSource, now: datetime
) -> int:
    session.commit()  # end the read transaction: no DB connection held during the fetch
    found = await source.results([p.result for p in group])
    settled = 0
    for p in group:
        result = found.get(p.result.alert_id)
        if result is not None and result not in _RESULTS:
            log.warning("result source %s returned %r", source.bookmaker_code, result)
            result = "unknown"
        p.row.result_checked_at = now
        if result is None:
            p.row.result_tries += 1
        else:
            _settle(p.row, result, p.alert.sk_odds, now)
            settled += 1
    session.commit()
    return settled
