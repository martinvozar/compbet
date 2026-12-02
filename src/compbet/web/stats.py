from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from compbet.db.models import Alert, AlertEval, Bookmaker, BookmakerEvent, Event
from compbet.domain import MarketKey, MarketType
from compbet.web.queries import market_label, sport_label

# Lower bound inclusive, upper bound exclusive.
EDGE_BUCKETS = (
    ("< 5 %", None, 0.05),
    ("5–10 %", 0.05, 0.10),
    ("10–20 %", 0.10, 0.20),
    ("≥ 20 %", 0.20, None),
)
SETTLED = ("win", "loss", "void")


@dataclass
class EvalGroup:
    label: str
    bets: int
    settled: int
    unresolved: int
    clv_avg: float | None
    clv_pos: float | None
    profit: float
    roi: float | None
    verdicts: dict[str, float]
    reaction_min: float | None


@dataclass
class EvalPage:
    summary: EvalGroup
    by_bookmaker: list[EvalGroup]
    by_sport: list[EvalGroup]
    by_league: list[EvalGroup]
    by_market: list[EvalGroup]
    by_edge: list[EvalGroup]


@dataclass
class _Bet:
    bookmaker: str
    sport: str
    league: str
    market: str
    edge_bucket: str
    clv: float | None
    verdict: str | None
    result: str | None
    profit: float | None
    reaction_min: float | None


def _market_text(market_type: str, line: Decimal | None) -> str:
    try:
        return market_label(MarketKey(MarketType(market_type), line))
    except ValueError:
        return market_type


def _edge_bucket(edge: float) -> str:
    for label, lo, hi in EDGE_BUCKETS:
        if (lo is None or edge >= lo) and (hi is None or edge < hi):
            return label
    return EDGE_BUCKETS[-1][0]


def _group(label: str, bets: list[_Bet]) -> EvalGroup:
    settled = sum(1 for b in bets if b.result in SETTLED)
    clvs = [b.clv for b in bets if b.clv is not None]
    verdicts = [b.verdict for b in bets if b.verdict is not None]
    reactions = [b.reaction_min for b in bets if b.reaction_min is not None]
    profit = sum(b.profit for b in bets if b.profit is not None)
    return EvalGroup(
        label=label,
        bets=len(bets),
        settled=settled,
        unresolved=len(bets) - settled,
        clv_avg=sum(clvs) / len(clvs) if clvs else None,
        clv_pos=sum(1 for c in clvs if c > 0) / len(clvs) if clvs else None,
        profit=profit,
        roi=profit / settled if settled else None,
        verdicts={v: verdicts.count(v) / len(verdicts) for v in dict.fromkeys(verdicts)},
        reaction_min=median(reactions) if reactions else None,
    )


def _groups(bets: list[_Bet], key, order=None) -> list[EvalGroup]:
    buckets: dict[str, list[_Bet]] = {}
    for b in bets:
        buckets.setdefault(key(b), []).append(b)
    groups = [_group(label, items) for label, items in buckets.items()]
    if order is not None:
        groups.sort(key=lambda g: order.index(g.label))
    else:
        groups.sort(key=lambda g: (-g.bets, g.label))
    return groups


def evaluation(session: Session, now: datetime, days: int, sport: str | None,
               show_muted: bool, bookmaker: str | None = None) -> EvalPage:
    """Virtual-bet aggregates: first alert per key within the filter, unpaired excluded."""
    stmt = (
        select(Alert, Event, AlertEval, Bookmaker.name)
        .join(Event, Event.id == Alert.event_id)
        .outerjoin(BookmakerEvent, BookmakerEvent.id == Alert.bookmaker_event_id)
        .outerjoin(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .outerjoin(AlertEval, AlertEval.alert_id == Alert.id)
        .order_by(Alert.id)
    )
    if days:
        stmt = stmt.where(Alert.created_at >= now - timedelta(days=days))
    if sport:
        stmt = stmt.where(Event.sport == sport)
    if bookmaker:
        stmt = stmt.where(Bookmaker.code == bookmaker)
    if not show_muted:
        stmt = stmt.where(Alert.muted.is_(False))
    seen: set[tuple] = set()
    bets: list[_Bet] = []
    for alert, event, ev, bm_name in session.execute(stmt):
        key = (alert.bookmaker_event_id, alert.market_type, alert.line, alert.outcome)
        if key in seen:
            continue
        seen.add(key)
        if ev is not None and ev.status == "unpaired":
            continue
        reaction = None
        if ev is not None and ev.sk_first_move_at is not None:
            reaction = (ev.sk_first_move_at - alert.created_at).total_seconds() / 60
        bets.append(_Bet(
            bookmaker=bm_name or "?",
            sport=sport_label(event.sport),
            league=event.league,
            market=_market_text(alert.market_type, alert.line),
            edge_bucket=_edge_bucket(alert.edge),
            clv=ev.clv if ev else None,
            verdict=ev.verdict if ev else None,
            result=ev.result if ev else None,
            profit=ev.profit if ev else None,
            reaction_min=reaction,
        ))
    return EvalPage(
        summary=_group("Spolu", bets),
        by_bookmaker=_groups(bets, lambda b: b.bookmaker),
        by_sport=_groups(bets, lambda b: b.sport),
        by_league=_groups(bets, lambda b: b.league),
        by_market=_groups(bets, lambda b: b.market),
        by_edge=_groups(bets, lambda b: b.edge_bucket, [b[0] for b in EDGE_BUCKETS]),
    )
