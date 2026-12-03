from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from itertools import permutations

from rapidfuzz import fuzz
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, aliased

from compbet.db.models import (
    PINNACLE,
    Bookmaker,
    BookmakerEvent,
    Event,
    Team,
    TeamAlias,
)
from compbet.domain import Sport
from compbet.matching.normalize import (
    category_tokens,
    event_categories,
    is_category_word,
    normalize_name,
    split_initials,
)

AUTO_MIN = 90.0
AUTO_MARGIN = 10.0
PENDING_MIN = 70.0
# Subset names ("Trnava" vs "Spartak Trnava") may reach "pending" but never "auto".
SUBSET_FACTOR = 0.8
# Women / reserve / youth variants of a team may be pending at most, never auto.
CATEGORY_CAP = 75.0
# A shortened name ("Leeds" vs "Leeds United") is auto only when the shorter name has a word
# at least this long, every side holds and no other candidate reaches PENDING_MIN.
SUBSET_MIN_WORD = 4


@dataclass
class MatchStats:
    """pending counts all pending rows after re-score, not only newly created ones."""

    auto: int = 0
    pending: int = 0
    unmatched: int = 0


def _tolerance(sport: str) -> timedelta:
    return timedelta(hours=6) if sport == Sport.TENNIS else timedelta(minutes=15)


def _core(name: str) -> list[str]:
    n = normalize_name(name)
    return [w for w in n.split() if not is_category_word(w)] or n.split()


def _is_shortened(a: str, b: str) -> bool:
    """One name is the other without some words: "Leeds" / "Leeds United"."""
    ca, cb = _core(a), _core(b)
    (short, short_raw), (long_, _) = sorted(((ca, a), (cb, b)), key=lambda t: len(t[0]))
    if not (
        short
        and set(short) <= set(long_)
        and any(len(w) >= SUBSET_MIN_WORD for w in short)
    ):
        return False
    # a dropped initial must fit a missing word: "Sheffield W." is Wednesday, not United
    extra = {w[0] for w in long_ if w not in short}
    return all(i in extra for i in split_initials(short_raw)[1])


def _text_score(a: str, b: str) -> float:
    """Name similarity of the cores; a reserve team ("B", "II") vs the first team is capped.

    Women / youth are checked per match (``event_categories``), not per team name.
    """
    reserve_differs = ("reserve" in category_tokens(a)) != ("reserve" in category_tokens(b))
    na, nb = normalize_name(a), normalize_name(b)
    na = " ".join(w for w in na.split() if not is_category_word(w)) or na
    nb = " ".join(w for w in nb.split() if not is_category_word(w)) or nb
    if not na or not nb:
        return 0.0
    score = max(fuzz.token_sort_ratio(na, nb), SUBSET_FACTOR * fuzz.token_set_ratio(na, nb))
    if reserve_differs:
        score = min(score, CATEGORY_CAP)
    return score


def _category_cap(score: float, a: frozenset[str], b: frozenset[str]) -> float:
    return score if a == b else min(score, CATEGORY_CAP)


def _single_player_score(a: str, b: str) -> float:
    ta, ia = split_initials(a)
    tb, ib = split_initials(b)
    if ia and ib:
        return _text_score(a, b) if ia[0] == ib[0] else 0.0
    if not ia and not ib:
        return _text_score(a, b)
    # one side abbreviated ("Djokovic N."), the other full ("Novak Djokovic")
    abbr, initial, full = (ta, ia[0], tb) if ia else (tb, ib[0], ta)
    if not abbr or not full:
        return 0.0
    if len(full) > 1 and full[0][0] != initial:
        return 0.0
    surname = " ".join(abbr)
    cands = {full[-1], " ".join(full[1:]) or full[0]}
    return max(fuzz.token_sort_ratio(surname, c) for c in cands)


def _player_score(a: str, b: str) -> float:
    pa, pb = a.split("/"), b.split("/")
    if len(pa) != len(pb):
        return 0.0
    return max(
        min(_single_player_score(x, y) for x, y in zip(pa, perm, strict=True))
        for perm in permutations(pb)
    )


@lru_cache(maxsize=65536)
def _name_score(a: str, b: str, sport: str) -> float:
    return _player_score(a, b) if sport == Sport.TENNIS else _text_score(a, b)


def score_candidate(
    home: str, away: str, ev_home: str, ev_away: str, sport: Sport,
    league: str = "", ev_league: str = "",
) -> tuple[float, bool]:
    cats = event_categories(home, away, league, sport)
    ev_cats = event_categories(ev_home, ev_away, ev_league, sport)
    direct = min(_name_score(home, ev_home, sport), _name_score(away, ev_away, sport))
    if sport != Sport.TENNIS:
        return _category_cap(direct, cats, ev_cats), False
    swapped = min(_name_score(home, ev_away, sport), _name_score(away, ev_home, sport))
    if swapped > direct:
        return _category_cap(swapped, cats, ev_cats), True
    return _category_cap(direct, cats, ev_cats), False


def ensure_canonical_events(session: Session, now: datetime | None = None) -> int:
    pin = session.scalar(select(Bookmaker.id).where(Bookmaker.code == PINNACLE))
    if pin is None:
        return 0
    now = now or datetime.now(UTC)
    teams: dict[tuple[str, str], Team] = {}

    def team(sport: str, name: str) -> Team:
        t = teams.get((sport, name))
        if t is None:
            t = session.scalar(select(Team).where(Team.sport == sport, Team.name == name))
            if t is None:
                t = Team(sport=sport, name=name)
                session.add(t)
                session.flush()
            teams[(sport, name)] = t
        return t

    created = 0
    rows = session.scalars(
        select(BookmakerEvent).where(
            BookmakerEvent.bookmaker_id == pin, BookmakerEvent.event_id.is_(None)
        )
    ).all()
    for be in rows:
        ev = Event(
            sport=be.sport,
            league=be.league_raw,
            home_team_id=team(be.sport, be.home_raw).id,
            away_team_id=team(be.sport, be.away_raw).id,
            start_time=be.start_time,
            status="scheduled",
        )
        session.add(ev)
        session.flush()
        be.event_id = ev.id
        be.match_status = "auto"
        be.match_confidence = 1.0
        created += 1

    synced = session.execute(
        select(BookmakerEvent, Event)
        .join(Event, Event.id == BookmakerEvent.event_id)
        .where(
            BookmakerEvent.bookmaker_id == pin,
            BookmakerEvent.start_time > now - timedelta(days=1),
        )
    )
    for be, ev in synced:
        if ev.start_time != be.start_time:
            ev.start_time = be.start_time
    session.commit()
    return created


@dataclass
class _Cand:
    event: Event
    home: str
    away: str


def _load_candidates(session: Session, sport: str, lo: datetime, hi: datetime) -> list[_Cand]:
    th, ta = aliased(Team), aliased(Team)
    rows = session.execute(
        select(Event, th.name, ta.name)
        .join(th, th.id == Event.home_team_id)
        .join(ta, ta.id == Event.away_team_id)
        .where(Event.sport == sport, Event.start_time >= lo, Event.start_time <= hi)
    )
    return [_Cand(e, h, a) for e, h, a in rows]


def _alias_map(session: Session, bookmaker_id: int, sport: str) -> dict[str, int]:
    return {
        a.alias: a.team_id
        for a in session.scalars(
            select(TeamAlias).where(
                TeamAlias.bookmaker_id == bookmaker_id, TeamAlias.sport == sport
            )
        )
    }


def _is_team(raw: str, team_id: int, team_name: str, aliases: dict[str, int]) -> bool:
    return raw == team_name or aliases.get(raw) == team_id


def _score(be: BookmakerEvent, c: _Cand, aliases: dict[str, int]) -> tuple[float, bool]:
    ev = c.event
    sport = be.sport

    def side(raw: str, team_id: int, name: str) -> float:
        return 100.0 if _is_team(raw, team_id, name, aliases) else _name_score(raw, name, sport)

    # women / youth must agree even when a learned alias says "same team" (Pinnacle uses one
    # team row for a club's men and women)
    cats = event_categories(be.home_raw, be.away_raw, be.league_raw, sport)
    ev_cats = event_categories(c.home, c.away, ev.league, sport)
    direct = min(
        side(be.home_raw, ev.home_team_id, c.home), side(be.away_raw, ev.away_team_id, c.away)
    )
    if sport != Sport.TENNIS:
        return _category_cap(direct, cats, ev_cats), False
    swapped = min(
        side(be.home_raw, ev.away_team_id, c.away), side(be.away_raw, ev.home_team_id, c.home)
    )
    if swapped > direct:
        return _category_cap(swapped, cats, ev_cats), True
    return _category_cap(direct, cats, ev_cats), False


def _sides_hold(be: BookmakerEvent, c: _Cand, aliases: dict[str, int]) -> bool:
    """Each team is the same name, a learned alias, or a shortened form of the other."""

    def holds(raw: str, team_id: int, name: str) -> bool:
        return (
            _is_team(raw, team_id, name, aliases)
            or _name_score(raw, name, be.sport) >= AUTO_MIN
            or _is_shortened(raw, name)
        )

    return holds(be.home_raw, c.event.home_team_id, c.home) and holds(
        be.away_raw, c.event.away_team_id, c.away
    )


def _shortened_auto(
    be: BookmakerEvent, best: _Cand, score: float, second: float | None,
    aliases: dict[str, int],
) -> bool:
    """Shortened names are auto when both teams hold and nothing else comes close."""
    return (
        be.sport != Sport.TENNIS
        and score >= SUBSET_FACTOR * 100
        and (second is None or second < PENDING_MIN)
        and _sides_hold(be, best, aliases)
    )


def _ranked(
    be: BookmakerEvent, pool: list[_Cand], aliases: dict[str, int]
) -> list[tuple[_Cand, float, bool]]:
    tol = _tolerance(be.sport)
    out = []
    for c in pool:
        if abs(c.event.start_time - be.start_time) <= tol:
            s, sw = _score(be, c, aliases)
            out.append((c, s, sw))
    out.sort(key=lambda t: -t[1])
    return out


def _learn(session: Session, be: BookmakerEvent, event: Event, swapped: bool) -> None:
    home_id, away_id = event.home_team_id, event.away_team_id
    if swapped:
        home_id, away_id = away_id, home_id
    for raw, team_id in ((be.home_raw, home_id), (be.away_raw, away_id)):
        exists = session.scalar(
            select(TeamAlias.id).where(
                TeamAlias.bookmaker_id == be.bookmaker_id,
                TeamAlias.sport == be.sport,
                TeamAlias.alias == raw,
            )
        )
        if exists is not None:
            continue  # never overwrite an existing alias
        team = session.get(Team, team_id)
        if team is not None and team.name != raw:
            session.add(
                TeamAlias(
                    bookmaker_id=be.bookmaker_id, sport=be.sport, alias=raw, team_id=team_id
                )
            )
            session.flush()


def _drop(be: BookmakerEvent) -> None:
    """Return a stale pending pairing to unmatched (no-op for rows already unmatched)."""
    if be.match_status == "pending":
        be.match_status = "unmatched"
        be.event_id = None
        be.match_confidence = None
        be.swapped = False


def _todo_query(bookmaker_id: int, now: datetime):
    """Rows to (re)score: unmatched, plus matcher-made pending (event set).

    Pending rows without an event are user "unpair" results and are left alone.
    Rows are locked (PostgreSQL); confirm_match/reject_match re-read the row with FOR UPDATE,
    so a concurrent manual confirm or reject waits for the matcher and sees its final state.
    """
    return (
        select(BookmakerEvent)
        .where(
            BookmakerEvent.bookmaker_id == bookmaker_id,
            or_(
                BookmakerEvent.match_status == "unmatched",
                and_(
                    BookmakerEvent.match_status == "pending",
                    BookmakerEvent.event_id.is_not(None),
                ),
            ),
            BookmakerEvent.start_time > now,
        )
        .with_for_update(skip_locked=True)
    )


def match_unmatched(session: Session, bookmaker_code: str, now: datetime) -> MatchStats:
    stats = MatchStats()
    bm = session.scalar(select(Bookmaker).where(Bookmaker.code == bookmaker_code))
    if bm is None:
        return stats
    todo = session.scalars(_todo_query(bm.id, now)).all()
    by_sport: dict[str, list[BookmakerEvent]] = {}
    for be in todo:
        by_sport.setdefault(be.sport, []).append(be)
    for sport, bes in by_sport.items():
        tol = _tolerance(sport)
        pool = _load_candidates(
            session,
            sport,
            min(b.start_time for b in bes) - tol,
            max(b.start_time for b in bes) + tol,
        )
        aliases = _alias_map(session, bm.id, sport)
        for be in bes:
            ranked = _ranked(be, pool, aliases)
            if not ranked or ranked[0][1] < PENDING_MIN:
                _drop(be)
                stats.unmatched += 1
                continue
            best, score, swapped = ranked[0]
            second = ranked[1][1] if len(ranked) > 1 else None
            if (
                score >= AUTO_MIN and (second is None or score - second >= AUTO_MARGIN)
            ) or _shortened_auto(be, best, score, second, aliases):
                be.match_status = "auto"
                stats.auto += 1
            else:
                be.match_status = "pending"
                stats.pending += 1
            be.event_id = best.event.id
            be.match_confidence = score / 100.0
            be.swapped = swapped
    session.commit()
    return stats


def candidates(
    session: Session, bookmaker_event_id: int, limit: int = 5
) -> list[tuple[Event, float, bool]]:
    be = session.get(BookmakerEvent, bookmaker_event_id)
    if be is None:
        return []
    tol = _tolerance(be.sport)
    pool = _load_candidates(session, be.sport, be.start_time - tol, be.start_time + tol)
    aliases = _alias_map(session, be.bookmaker_id, be.sport)
    return [(c.event, s, sw) for c, s, sw in _ranked(be, pool, aliases)[:limit]]


def candidates_bulk(
    session: Session, rows: list[BookmakerEvent], limit: int = 5
) -> dict[int, list[tuple[Event, float, bool]]]:
    """``candidates`` for many rows: one pool and alias query per (bookmaker, sport)."""
    groups: dict[tuple[int, str], list[BookmakerEvent]] = {}
    for be in rows:
        groups.setdefault((be.bookmaker_id, be.sport), []).append(be)
    out: dict[int, list[tuple[Event, float, bool]]] = {}
    for (bookmaker_id, sport), bes in groups.items():
        tol = _tolerance(sport)
        pool = _load_candidates(
            session, sport,
            min(b.start_time for b in bes) - tol, max(b.start_time for b in bes) + tol,
        )
        aliases = _alias_map(session, bookmaker_id, sport)
        for be in bes:
            out[be.id] = [(c.event, s, sw) for c, s, sw in _ranked(be, pool, aliases)[:limit]]
    return out


def confirm_match(
    session: Session, bookmaker_event_id: int, event_id: int, swapped: bool = False
) -> None:
    be = session.get(BookmakerEvent, bookmaker_event_id, with_for_update=True)
    event = session.get(Event, event_id)
    if be is None or event is None:
        raise ValueError("unknown bookmaker event or event")
    if event.sport != be.sport:
        raise ValueError("sport mismatch between bookmaker event and event")
    be.event_id = event_id
    be.match_status = "manual"
    be.match_confidence = 1.0
    be.swapped = swapped
    _learn(session, be, event, swapped)
    session.commit()


def reject_match(
    session: Session, bookmaker_event_id: int, back_to_pending: bool = False
) -> None:
    be = session.get(BookmakerEvent, bookmaker_event_id, with_for_update=True)
    if be is None:
        raise ValueError("unknown bookmaker event")
    if be.event_id is not None:  # only a paired row learned aliases from its pairing
        for alias in session.scalars(
            select(TeamAlias).where(
                TeamAlias.bookmaker_id == be.bookmaker_id,
                TeamAlias.sport == be.sport,
                TeamAlias.alias.in_([be.home_raw, be.away_raw]),
            )
        ):
            session.delete(alias)
    be.match_status = "pending" if back_to_pending else "rejected"
    be.event_id = None
    be.match_confidence = None
    be.swapped = False
    session.commit()
