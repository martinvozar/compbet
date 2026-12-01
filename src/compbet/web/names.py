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
