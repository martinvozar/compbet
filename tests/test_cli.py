from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from compbet import cli
from compbet.db.models import NIKE_SK, PINNACLE, BookmakerEvent, TeamAlias
from compbet.domain import ScrapedEvent, Sport
from compbet.matching.matcher import ensure_canonical_events, match_unmatched
from compbet.storage import persist_snapshot

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
START = NOW + timedelta(days=1)


def ev(ext, home, away):
    return ScrapedEvent(ext, Sport.FOOTBALL, "L", home, away, START, (), "u")


@pytest.fixture
def pending(session_factory):
    with session_factory() as s:
        persist_snapshot(
            s, PINNACLE, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
            started_at=NOW, finished_at=NOW,
        )
        ensure_canonical_events(s)
        t = NOW + timedelta(minutes=1)
        persist_snapshot(
            s, NIKE_SK, [ev("n1", "Slovan Bratislava B", "Spartak Trnava B")],
            started_at=t, finished_at=t,
        )
        match_unmatched(s, NIKE_SK, NOW)
        be = s.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "n1")).one()
        be.match_status = "pending"
        s.commit()
        ids = (be.id, be.event_id)
    cli.set_session_factory(session_factory)
    yield ids
    cli.set_session_factory(None)


def test_pending_lists_event(capsys, session_factory, pending):
    be_id, event_id = pending
    assert cli.main(["pending"]) == 0
    out = capsys.readouterr().out
    assert "Slovan Bratislava B" in out and "Spartak Trnava B" in out
    assert "Slovan Bratislava" in out
    assert str(be_id) in out and str(event_id) in out
    assert "02.12. 11:00" in out  # Europe/Bratislava (CET)


def test_candidates_lists_event(capsys, pending):
    be_id, event_id = pending
    assert cli.main(["candidates", str(be_id)]) == 0
    assert "Slovan Bratislava" in capsys.readouterr().out


def test_confirm_sets_manual(session_factory, pending):
    be_id, event_id = pending
    assert cli.main(["confirm", str(be_id), str(event_id)]) == 0
    with session_factory() as s:
        be = s.get(BookmakerEvent, be_id)
        assert be.match_status == "manual" and be.event_id == event_id
        aliases = {a.alias for a in s.scalars(select(TeamAlias))}
    assert {"Slovan Bratislava B", "Spartak Trnava B"} <= aliases


def test_reject(session_factory, pending):
    be_id, _ = pending
    assert cli.main(["reject", str(be_id)]) == 0
    with session_factory() as s:
        be = s.get(BookmakerEvent, be_id)
        assert be.match_status == "rejected" and be.event_id is None


def test_confirm_unknown_is_error_not_traceback(capsys, pending):
    assert cli.main(["confirm", "9999", "9999"]) == 1
    assert "unknown" in capsys.readouterr().err
