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


def find_edges(session: Session, now: datetime, settings: Settings) -> list[Edge]:
    fresh_after = now - timedelta(seconds=settings.freshness_seconds)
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
            BookmakerEvent.last_seen_at >= fresh_after,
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
            BookmakerEvent.last_seen_at >= fresh_after,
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
            if overround(pin_odds) > settings.max_overround:
                continue
            fair = fair_odds(pin_odds, settings.margin_method)
            for outcome, fair_o in zip(required, fair, strict=True):
                sk_outcome = _SWAP.get(outcome, outcome) if be.swapped else outcome
                sk_odds = sk_q.get((mt, line, sk_outcome), (None, None))[0]
                if sk_odds is None:
                    continue
                value = edge(sk_odds, fair_o)
                if value < threshold - 1e-9:  # epsilon: exact-threshold edges alert
                    continue
                market = MarketKey(mt, line)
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
        if last is not None and e.edge < last.edge + realert_step - 1e-9:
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
        )
        session.add(alert)
        created.append((e, alert))
    session.commit()
    return created
