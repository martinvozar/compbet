import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from compbet.db.models import PINNACLE, Bookmaker, BookmakerEvent, Event, Team, TeamAlias
from compbet.matching.normalize import fold

OTHER = "Medzinárodné / ostatné"
_NOT_COUNTRY = re.compile(r"\d|\b(ITF|ATP|WTA|Challenger|International|FIFA|UEFA|AFC|CAF|CONCACAF|CONMEBOL|OFC|Europe)\b", re.IGNORECASE)


@dataclass
class NameRow:
    country: str
    league: str
    pin_name: str
    sk_name: str
    bookmaker: str
    how: str  # "rovnaký" | "alias" | "podobnosť"


def country_of(league: str) -> str:
    prefix, sep, _ = league.partition(" - ")
    prefix = prefix.strip()
    if not sep or not prefix or _NOT_COUNTRY.search(prefix):
        return OTHER
    return prefix


_TENNIS_TOURS = (
    ("ATP Challenger", "Challenger"),
    ("ATP", "ATP"),
    ("WTA", "WTA"),
    ("ITF Men", "ITF muži"),
    ("ITF Women", "ITF ženy"),
)
TENNIS_OTHER = "Ostatné"


def tennis_tour(league: str) -> str:
    for prefix, label in _TENNIS_TOURS:
        if league.startswith(prefix):
            return label
    return TENNIS_OTHER


def _group_and_league(league: str, sport: str) -> tuple[str, str]:
    """Country (tennis: tour) and the league shown under it (tennis: tournament without round)."""
    if sport == "tennis":
        return tennis_tour(league), league.rsplit(" - ", 1)[0]
    return country_of(league), league


@dataclass
class SkName:
    name: str
    how: str


@dataclass
class TeamRow:
    group: str
    league: str
    pin_name: str
    sk: dict[str, list[SkName]]  # bookmaker name -> its names for this team

    def matches(self, needle: str) -> bool:
        return needle in fold(self.pin_name) or any(
            needle in fold(n.name) for names in self.sk.values() for n in names
        )


@dataclass
class NamesView:
    bookmakers: list[str]
    groups: list[tuple[str, int]]  # (group, team count), for the index
    rows: list[TeamRow]


def _goes_last(group: str) -> bool:
    return group in (OTHER, TENNIS_OTHER)


def names_view(
    session: Session, sport: str, q: str | None = None, group: str | None = None
) -> NamesView:
    """One row per Pinnacle team and league, a column of names per SK bookmaker.

    With ``q`` the rows of every group where any name contains it; else the rows of
    ``group``; else no rows, only the group index.
    """
    pivot: dict[tuple[str, str], TeamRow] = {}
    for r in team_names(session, sport):
        grp, league = _group_and_league(r.league, sport)
        row = pivot.setdefault((league, r.pin_name), TeamRow(grp, league, r.pin_name, {}))
        names = row.sk.setdefault(r.bookmaker, [])
        if all(n.name != r.sk_name for n in names):
            names.append(SkName(r.sk_name, r.how))
    rows = sorted(
        pivot.values(),
        key=lambda t: (_goes_last(t.group), t.group, t.league, fold(t.pin_name)),
    )
    counts: dict[str, int] = {}
    for t in rows:
        counts[t.group] = counts.get(t.group, 0) + 1
    order = {
        name: i
        for i, name in enumerate(session.scalars(
            select(Bookmaker.name).where(Bookmaker.code != PINNACLE).order_by(Bookmaker.id)
        ))
    }
    present = {b for t in rows for b in t.sk}
    bookmakers = sorted(present, key=lambda b: order.get(b, len(order)))
    if q:
        needle = fold(q.strip())
        shown = [t for t in rows if t.matches(needle)]
    elif group:
        shown = [t for t in rows if t.group == group]
    else:
        shown = []
    return NamesView(bookmakers, list(counts.items()), shown)


def team_names(session: Session, sport: str, q: str | None = None) -> list[NameRow]:
    rows = session.execute(
        select(BookmakerEvent, Event, Bookmaker)
        .join(Event, Event.id == BookmakerEvent.event_id)
        .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .where(
            BookmakerEvent.sport == sport,
            BookmakerEvent.match_status.in_(("auto", "manual")),
            Bookmaker.code != PINNACLE,
        )
    ).all()
    teams = dict(session.execute(select(Team.id, Team.name)).all())
    aliases = {
        (a.bookmaker_id, a.alias): a.team_id
        for a in session.scalars(select(TeamAlias).where(TeamAlias.sport == sport))
    }
    needle = fold(q.strip()) if q else ""
    seen: set[tuple] = set()
    out: list[NameRow] = []
    for be, event, bm in rows:
        home_id, away_id = event.home_team_id, event.away_team_id
        if be.swapped:
            home_id, away_id = away_id, home_id
        for raw, team_id in ((be.home_raw, home_id), (be.away_raw, away_id)):
            key = (event.league, team_id, raw, bm.id)
            if key in seen:
                continue
            seen.add(key)
            pin = teams.get(team_id, "")
            if needle and needle not in fold(pin) and needle not in fold(raw):
                continue
            if raw == pin:
                how = "rovnaký"
            elif aliases.get((bm.id, raw)) == team_id:
                how = "alias"
            else:
                how = "podobnosť"
            out.append(NameRow(country_of(event.league), event.league, pin, raw, bm.name, how))
    out.sort(key=lambda r: (r.country == OTHER, r.country, r.league, r.pin_name))
    return out
