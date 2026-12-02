from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from compbet.db.models import PINNACLE, Bookmaker, BookmakerEvent, Event, Team
from compbet.matching.matcher import candidates_bulk

TOP_CANDIDATES = 3
UNMATCHED_DAYS = 7
UNMATCHED_MIN_SCORE = 40.0


@dataclass
class PairingCandidate:
    event_id: int
    name: str  # "Home – Away"
    start: datetime
    score: float  # 0-100
    swapped: bool
    league: str
    home: str = ""  # Pinnacle home team
    away: str = ""  # Pinnacle away team


@dataclass
class PairingRow:
    be_id: int
    bookmaker: str
    sport: str
    league: str
    home: str
    away: str
    start: datetime
    confidence: float | None
    candidates: list[PairingCandidate] = field(default_factory=list)


def _team_names(session: Session, events: list[Event]) -> dict[int, str]:
    ids = {e.home_team_id for e in events} | {e.away_team_id for e in events}
    if not ids:
        return {}
    return dict(session.execute(select(Team.id, Team.name).where(Team.id.in_(ids))).all())


def _rows(session: Session, status: str, now: datetime, limit: int | None, order,
          until: datetime | None = None) -> list[tuple]:
    stmt = (
        select(BookmakerEvent, Bookmaker.name)
        .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .where(BookmakerEvent.match_status == status,
            BookmakerEvent.start_time >= now,
            Bookmaker.code != PINNACLE,  # Pinnacle's own rows are canonical, not pairings
            *([BookmakerEvent.start_time <= until] if until is not None else []),
        )
        .order_by(*order)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return session.execute(stmt).all()


def _row(be: BookmakerEvent, bookmaker: str, cands: list[PairingCandidate]) -> PairingRow:
    return PairingRow(
        be.id, bookmaker, be.sport, be.league_raw, be.home_raw, be.away_raw,
        be.start_time, be.match_confidence, cands,
    )


def _with_candidates(session: Session, rows: list[tuple]) -> list[PairingRow]:
    found = candidates_bulk(session, [be for be, _ in rows], limit=TOP_CANDIDATES)
    names = _team_names(session, [e for c in found.values() for e, _s, _w in c])
    return [
        _row(be, bm, [
            PairingCandidate(
                e.id, f"{names[e.home_team_id]} – {names[e.away_team_id]}",
                e.start_time, score, swapped, e.league,
                names[e.home_team_id], names[e.away_team_id],
            )
            for e, score, swapped in found[be.id]
        ])
        for be, bm in rows
    ]


def pending_pairings(session: Session, now: datetime, limit: int = 300) -> list[PairingRow]:
    rows = _rows(session, "pending", now, limit, (BookmakerEvent.start_time, BookmakerEvent.id))
    return _with_candidates(session, rows)


def unmatched_pairings(session: Session, now: datetime, limit: int = 300) -> list[PairingRow]:
    # every unmatched row in the window is scored, the limit applies to the filtered result
    rows = _rows(
        session, "unmatched", now, None, (BookmakerEvent.start_time, BookmakerEvent.id),
        until=now + timedelta(days=UNMATCHED_DAYS),
    )
    out = [
        r for r in _with_candidates(session, rows)
        if r.candidates and max(c.score for c in r.candidates) >= UNMATCHED_MIN_SCORE
    ]
    out.sort(key=lambda r: max(c.score for c in r.candidates), reverse=True)
    return out[:limit]


def auto_pairings(session: Session, now: datetime, limit: int = 300) -> list[PairingRow]:
    rows = _rows(
        session, "auto", now, limit,
        (BookmakerEvent.match_confidence, BookmakerEvent.start_time, BookmakerEvent.id),
    )
    events = {
        e.id: e
        for e in session.scalars(
            select(Event).where(Event.id.in_({be.event_id for be, _ in rows if be.event_id}))
        )
    }
    names = _team_names(session, list(events.values()))
    out = []
    for be, bm in rows:
        e = events.get(be.event_id)
        cands = []
        if e is not None:
            cands.append(PairingCandidate(
                e.id, f"{names[e.home_team_id]} – {names[e.away_team_id]}", e.start_time,
                (be.match_confidence or 0.0) * 100, be.swapped, e.league,
                names[e.home_team_id], names[e.away_team_id],
            ))
        out.append(_row(be, bm, cands))
    return out


def counts(session: Session, now: datetime) -> tuple[int, int]:
    def n(status: str) -> int:
        return session.scalar(
            select(func.count())
            .select_from(BookmakerEvent)
            .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
            .where(
                BookmakerEvent.match_status == status,
                BookmakerEvent.start_time >= now,
                Bookmaker.code != PINNACLE,
            )
        ) or 0

    return n("pending"), n("auto")
