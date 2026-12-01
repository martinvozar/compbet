from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from compbet.db.models import Alert, Event


@dataclass
class StatRow:
    sport: str
    league: str
    alerts: int
    muted: int
    avg_edge: float | None


def alert_stats(session: Session, now: datetime, days: int) -> list[StatRow]:
    """Alert counts per (sport, league); days=0 means all time."""
    stmt = select(Event.sport, Event.league, Alert.muted, Alert.edge).join(
        Event, Event.id == Alert.event_id
    )
    if days:
        stmt = stmt.where(Alert.created_at >= now - timedelta(days=days))
    groups: dict[tuple[str, str], list[float]] = {}
    muted: dict[tuple[str, str], int] = {}
    for sport, league, is_muted, edge in session.execute(stmt):
        key = (sport, league)
        groups.setdefault(key, [])
        muted.setdefault(key, 0)
        if is_muted:
            muted[key] += 1
        else:
            groups[key].append(edge)
    rows = [
        StatRow(sport, league, len(edges), muted[(sport, league)],
                sum(edges) / len(edges) if edges else None)
        for (sport, league), edges in groups.items()
    ]
    rows.sort(key=lambda r: (-r.alerts, r.sport, r.league))
    return rows
