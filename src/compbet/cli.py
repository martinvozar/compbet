"""Manual matching CLI: python -m compbet.cli {pending,candidates,confirm,reject}."""

import argparse
import sys
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from compbet.config import Settings
from compbet.db.models import Bookmaker, BookmakerEvent, Event, Team
from compbet.db.session import make_engine, make_session_factory
from compbet.matching.matcher import candidates, confirm_match, reject_match

TZ = ZoneInfo("Europe/Bratislava")

_factory: sessionmaker[Session] | None = None


def set_session_factory(factory: sessionmaker[Session] | None) -> None:
    global _factory
    _factory = factory


def _get_factory() -> sessionmaker[Session]:
    global _factory
    if _factory is None:
        _factory = make_session_factory(make_engine(Settings().database_url))
    return _factory


def _fmt_time(dt) -> str:
    return dt.astimezone(TZ).strftime("%d.%m. %H:%M")


def _names(session: Session, event: Event) -> str:
    home = session.get(Team, event.home_team_id)
    away = session.get(Team, event.away_team_id)
    return f"{home.name} - {away.name}"


def _cand_text(session: Session, event: Event, score: float, swapped: bool) -> str:
    sw = " (otočené)" if swapped else ""
    return f"event {event.id}: {_names(session, event)} [{score:.0f}%]{sw}"


def _pending(session: Session) -> int:
    rows = session.execute(
        select(BookmakerEvent, Bookmaker.code)
        .join(Bookmaker, Bookmaker.id == BookmakerEvent.bookmaker_id)
        .where(BookmakerEvent.match_status == "pending")
        .order_by(BookmakerEvent.start_time, BookmakerEvent.id)
    ).all()
    print(f"Čakajúce párovania: {len(rows)}")
    for be, code in rows:
        best = candidates(session, be.id, limit=1)
        cand = _cand_text(session, *best[0]) if best else "bez kandidáta"
        print(
            f"#{be.id} {code} {_fmt_time(be.start_time)} "
            f"{be.home_raw} - {be.away_raw} -> {cand}"
        )
    return 0


def _candidates(session: Session, be_id: int) -> int:
    be = session.get(BookmakerEvent, be_id)
    if be is None:
        raise ValueError(f"unknown bookmaker event {be_id}")
    print(f"#{be.id} {_fmt_time(be.start_time)} {be.home_raw} - {be.away_raw}")
    found = candidates(session, be_id, limit=5)
    if not found:
        print("Žiadni kandidáti.")
    for event, score, swapped in found:
        print(f"  {_cand_text(session, event, score, swapped)} {_fmt_time(event.start_time)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="compbet.cli", description="Manuálne párovanie udalostí")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pending", help="zoznam čakajúcich párovaní")
    p = sub.add_parser("candidates", help="top 5 kandidátov")
    p.add_argument("bookmaker_event_id", type=int)
    p = sub.add_parser("confirm", help="potvrdiť párovanie")
    p.add_argument("bookmaker_event_id", type=int)
    p.add_argument("event_id", type=int)
    p.add_argument("--swapped", action="store_true")
    p = sub.add_parser("reject", help="zamietnuť párovanie")
    p.add_argument("bookmaker_event_id", type=int)
    args = parser.parse_args(argv)

    try:
        with _get_factory()() as session:
            if args.cmd == "pending":
                return _pending(session)
            if args.cmd == "candidates":
                return _candidates(session, args.bookmaker_event_id)
            if args.cmd == "confirm":
                confirm_match(session, args.bookmaker_event_id, args.event_id, args.swapped)
                print(f"Potvrdené: #{args.bookmaker_event_id} -> event {args.event_id}")
            else:
                reject_match(session, args.bookmaker_event_id)
                print(f"Zamietnuté: #{args.bookmaker_event_id}")
            return 0
    except ValueError as exc:
        print(f"Chyba: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
