from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from compbet.config import Settings
from compbet.db.models import (
    PINNACLE,
    Alert,
    Bookmaker,
    BookmakerEvent,
    Event,
    OddsChange,
    Team,
)
from compbet.domain import MarketKey, MarketType, Outcome, Sport
from compbet.fairodds import REQUIRED_OUTCOMES, edge, fair_odds, overround
from compbet.storage import latest_quotes_many

MOVE_WINDOW = timedelta(minutes=15)
_SWAP = {Outcome.HOME: Outcome.AWAY, Outcome.AWAY: Outcome.HOME}


@dataclass(frozen=True)
class PinnacleMove:
    old: Decimal
    new: Decimal
    at: datetime


@dataclass(frozen=True)
class Edge:
    bookmaker_event_id: int
    event_id: int
    bookmaker_name: str
    sport: Sport
    league: str
    home: str
    away: str
    start_time: datetime
    url: str | None
    market: MarketKey
    outcome: Outcome  # canonical (Pinnacle) orientation
    sk_odds: Decimal
    fair_odds: Decimal
    edge: float
    pinnacle_move: PinnacleMove | None
    sharp: PinnacleMove | None = None
    pin_overround: float = 0.0
    muted: bool = False


def sk_outcome(outcome: Outcome, swapped: bool) -> Outcome:
    """Outcome on the SK side for a canonical (Pinnacle) outcome."""
    return _SWAP.get(outcome, outcome) if swapped else outcome


def _key_clause(be_id: int, market: MarketKey, outcome: Outcome):
    return (
        OddsChange.bookmaker_event_id == be_id,
        OddsChange.market_type == market.type.value,
        OddsChange.line.is_(None) if market.line is None else OddsChange.line == market.line,
        OddsChange.outcome == outcome.value,
    )


def sharp_move(
    session: Session,
    pin_be_id: int,
    market: MarketKey,
    outcome: Outcome,
    now: datetime,
    settings: Settings,
) -> PinnacleMove | None:
    """Pinnacle odds fell by >= move_drop from the highest value seen in the window.

    The reference considers rows inside the window plus the last row before it
    (the value in force at window start). `at` is the first row after the reference.
    """
    key = _key_clause(pin_be_id, market, outcome)
    start = now - timedelta(minutes=settings.move_window_minutes)
    before = session.scalar(
        select(OddsChange)
        .where(*key, OddsChange.observed_at < start)
        .order_by(OddsChange.observed_at.desc(), OddsChange.id.desc())
        .limit(1)
    )
    rows = list(
        session.scalars(
            select(OddsChange)
            .where(*key, OddsChange.observed_at >= start)
            .order_by(OddsChange.observed_at, OddsChange.id)
        )
    )
    if before is not None:
        rows.insert(0, before)
    if len(rows) < 2 or rows[-1].odds is None:
        return None
    latest = rows[-1]
    ref_idx: int | None = None
    for i, r in enumerate(rows):  # ties: the latest row holding the maximum
        if r.odds is not None and (ref_idx is None or r.odds >= rows[ref_idx].odds):
            ref_idx = i
    if ref_idx is None or ref_idx == len(rows) - 1:
        return None
    reference = rows[ref_idx].odds
    if latest.odds > reference * (1 - Decimal(str(settings.move_drop))):
        return None
    return PinnacleMove(old=reference, new=latest.odds, at=rows[ref_idx + 1].observed_at)


def sk_unchanged_since(
    session: Session, sk_be_id: int, market: MarketKey, sk_outcome: Outcome, since: datetime
) -> bool:
    changed = session.scalar(
        select(OddsChange.id)
        .where(*_key_clause(sk_be_id, market, sk_outcome), OddsChange.observed_at > since)
        .limit(1)
    )
    return changed is None


def _pinnacle_move(
    session: Session, pin_be_id: int, market: MarketKey, outcome: Outcome, now: datetime
) -> PinnacleMove | None:
    rows = session.scalars(
        select(OddsChange)
        .where(
            OddsChange.bookmaker_event_id == pin_be_id,
            OddsChange.market_type == market.type.value,
            OddsChange.line.is_(None) if market.line is None else OddsChange.line == market.line,
            OddsChange.outcome == outcome.value,
        )
        .order_by(OddsChange.id.desc())
        .limit(2)
    ).all()
    if len(rows) < 2:
        return None
    latest, prev = rows
    if latest.odds is None or prev.odds is None or latest.observed_at < now - MOVE_WINDOW:
        return None
    return PinnacleMove(old=prev.odds, new=latest.odds, at=latest.observed_at)


def fresh_after(now: datetime, settings: Settings) -> datetime:
    """Bookmaker events last seen before this instant carry stale odds."""
    return now - timedelta(seconds=settings.freshness_seconds)


@dataclass(frozen=True)
class OutcomeEval:
    # "unreliable" (Pinnacle margin over the applicable cap) | "below" (edge under threshold)
    # | "muted" (high-odds rule) | "loud"
    status: str
    edge: float
    sharp: PinnacleMove | None


def evaluate_outcome(
    session: Session,
    *,
    sk_be_id: int,
    pin_be_id: int,
    market: MarketKey,
    outcome: Outcome,
    sk_out: Outcome,
    sk_odds: Decimal,
    fair: Decimal,
    pin_overround: float,
    threshold: float,
    now: datetime,
    settings: Settings,
) -> OutcomeEval:
    """The alert rules for one outcome with fresh, complete quotes (shared with the web)."""
    value = edge(sk_odds, fair)
    if pin_overround > settings.max_overround_move:
        return OutcomeEval("unreliable", value, None)
    if value < threshold - 1e-9:  # epsilon: exact-threshold edges alert
        return OutcomeEval("below", value, None)
    # a Pinnacle drop counts only while the SK price has not reacted since
    sharp = sharp_move(session, pin_be_id, market, outcome, now, settings)
    if sharp is not None and not sk_unchanged_since(session, sk_be_id, market, sk_out, sharp.at):
        sharp = None
    if pin_overround > settings.max_overround and sharp is None:
        return OutcomeEval("unreliable", value, None)
    muted = False
    if float(sk_odds) > settings.high_odds_cutoff:
        muted = not (value >= settings.high_odds_edge - 1e-9 or sharp is not None)
    return OutcomeEval("muted" if muted else "loud", value, sharp)


def find_edges(session: Session, now: datetime, settings: Settings) -> list[Edge]:
    cutoff = fresh_after(now, settings)
    pin_bm = session.scalar(select(Bookmaker).where(Bookmaker.code == PINNACLE))
    if pin_bm is None:
        return []

    sk_rows = session.execute(
        select(BookmakerEvent, Bookmaker.name)
        .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .where(
            BookmakerEvent.bookmaker_id != pin_bm.id,
            BookmakerEvent.match_status.in_(("auto", "manual")),
            BookmakerEvent.event_id.is_not(None),
            BookmakerEvent.start_time > now,
            BookmakerEvent.last_seen_at >= cutoff,
        )
    ).all()
    if not sk_rows:
        return []

    event_ids = {be.event_id for be, _ in sk_rows}
    pin_by_event: dict[int, BookmakerEvent] = {}
    # several Pinnacle events may map to one canonical event: newest last_seen_at, then id, wins
    for p in session.scalars(
        select(BookmakerEvent)
        .where(
            BookmakerEvent.bookmaker_id == pin_bm.id,
            BookmakerEvent.event_id.in_(event_ids),
            BookmakerEvent.match_status.in_(("auto", "manual")),
            BookmakerEvent.last_seen_at >= cutoff,
        )
        .order_by(BookmakerEvent.last_seen_at, BookmakerEvent.id)
    ):
        pin_by_event[p.event_id] = p  # later rows overwrite earlier ones

    pairs = [(be, name) for be, name in sk_rows if be.event_id in pin_by_event]
    if not pairs:
        return []
    quotes = latest_quotes_many(
        session,
        [be.id for be, _ in pairs] + [pin_by_event[be.event_id].id for be, _ in pairs],
    )
    events = {e.id: e for e in session.scalars(select(Event).where(Event.id.in_(event_ids)))}
    team_ids = {t for e in events.values() for t in (e.home_team_id, e.away_team_id)}
    teams = {t.id: t.name for t in session.scalars(select(Team).where(Team.id.in_(team_ids)))}

    found: list[Edge] = []
    for be, bm_name in pairs:
        event = events[be.event_id]
        if event.start_time <= now:
            continue
        sport = Sport(event.sport)
        threshold = settings.threshold_for(sport)
        pin_be = pin_by_event[be.event_id]
        pin_q = quotes[pin_be.id]
        sk_q = quotes[be.id]

        markets = {(mt, line) for (mt, line, _o) in pin_q}
        for mt, line in sorted(markets, key=lambda m: (m[0].value, m[1] or Decimal(0))):
            required = REQUIRED_OUTCOMES.get(mt)
            if required is None:
                continue
            pin_odds = [pin_q.get((mt, line, o), (None, None))[0] for o in required]
            if any(v is None or v <= 1 for v in pin_odds):
                continue
            ov = overround(pin_odds)
            fair = fair_odds(pin_odds, settings.margin_method)
            market = MarketKey(mt, line)
            for outcome, fair_o in zip(required, fair, strict=True):
                sk_out = sk_outcome(outcome, be.swapped)
                sk_odds = sk_q.get((mt, line, sk_out), (None, None))[0]
                if sk_odds is None:
                    continue
                ev = evaluate_outcome(
                    session,
                    sk_be_id=be.id,
                    pin_be_id=pin_be.id,
                    market=market,
                    outcome=outcome,
                    sk_out=sk_out,
                    sk_odds=sk_odds,
                    fair=fair_o,
                    pin_overround=ov,
                    threshold=threshold,
                    now=now,
                    settings=settings,
                )
                if ev.status not in ("loud", "muted"):
                    continue
                value, sharp, muted = ev.edge, ev.sharp, ev.status == "muted"
                found.append(
                    Edge(
                        bookmaker_event_id=be.id,
                        event_id=event.id,
                        bookmaker_name=bm_name,
                        sport=sport,
                        league=event.league,
                        home=teams[event.home_team_id],
                        away=teams[event.away_team_id],
                        start_time=event.start_time,
                        url=be.url or None,
                        market=market,
                        outcome=outcome,
                        sk_odds=sk_odds,
                        fair_odds=fair_o,
                        edge=value,
                        pinnacle_move=_pinnacle_move(session, pin_be.id, market, outcome, now),
                        sharp=sharp,
                        pin_overround=ov,
                        muted=muted,
                    )
                )
    return found


def record_new_alerts(
    session: Session, edges: list[Edge], now: datetime, realert_step: float
) -> list[tuple[Edge, Alert]]:
    created: list[tuple[Edge, Alert]] = []
    for e in edges:
        line_clause = Alert.line.is_(None) if e.market.line is None else Alert.line == e.market.line
        last = session.scalar(
            select(Alert)
            .where(
                Alert.bookmaker_event_id == e.bookmaker_event_id,
                Alert.market_type == e.market.type.value,
                line_clause,
                Alert.outcome == e.outcome.value,
            )
            .order_by(Alert.id.desc())
            .limit(1)
        )
        # epsilon: float edges like 0.045-0.025 must not miss the step by rounding
        # muted -> loud always alerts, otherwise the edge must grow by realert_step
        if (
            last is not None
            and e.edge < last.edge + realert_step - 1e-9
            and not (last.muted and not e.muted)
        ):
            continue
        alert = Alert(
            bookmaker_event_id=e.bookmaker_event_id,
            event_id=e.event_id,
            market_type=e.market.type.value,
            line=e.market.line,
            outcome=e.outcome.value,
            sk_odds=e.sk_odds,
            fair_odds=e.fair_odds,
            edge=e.edge,
            created_at=now,
            muted=e.muted,
            pin_overround=e.pin_overround,
        )
        session.add(alert)
        created.append((e, alert))
    session.commit()
    return created
