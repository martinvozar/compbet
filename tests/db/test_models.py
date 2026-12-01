from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, StatementError

from compbet.db.models import (
    PINNACLE,
    Bookmaker,
    BookmakerEvent,
    CollectorRun,
    ensure_bookmaker,
)


def test_naive_datetime_rejected(session):
    bm = ensure_bookmaker(session, PINNACLE, "Pinnacle")
    session.add(CollectorRun(bookmaker_id=bm.id, started_at=datetime(2026, 12, 1, 18, 0),
                             ok=True, events_count=0))
    with pytest.raises((ValueError, StatementError)) as ei:
        session.flush()
    assert isinstance(ei.value, ValueError) or isinstance(ei.value.orig, ValueError)


def test_datetime_roundtrip_is_utc(session):
    bm = ensure_bookmaker(session, PINNACLE, "Pinnacle")
    t = datetime(2026, 12, 1, 18, 0, tzinfo=timezone(timedelta(hours=1)))
    run = CollectorRun(bookmaker_id=bm.id, started_at=t, ok=True, events_count=1)
    session.add(run)
    session.commit()
    session.expire_all()
    got = session.get(CollectorRun, run.id).started_at
    assert got == datetime(2026, 12, 1, 17, 0, tzinfo=UTC)
    assert got.tzinfo is UTC


def _be(bm_id):
    now = datetime(2026, 12, 1, tzinfo=UTC)
    return BookmakerEvent(bookmaker_id=bm_id, external_id="1", sport="football",
                          league_raw="L", home_raw="A", away_raw="B", start_time=now,
                          url="u", first_seen_at=now, last_seen_at=now)


def test_bookmaker_event_unique(session):
    bm = ensure_bookmaker(session, PINNACLE, "Pinnacle")
    session.add(_be(bm.id))
    session.commit()
    session.add(_be(bm.id))
    with pytest.raises(IntegrityError):
        session.flush()


def test_ensure_bookmaker_idempotent(session):
    a = ensure_bookmaker(session, PINNACLE, "Pinnacle")
    b = ensure_bookmaker(session, PINNACLE, "Pinnacle")
    assert a.id == b.id
    assert session.scalar(select(func.count()).select_from(Bookmaker)) == 1


def test_engine_pre_ping_enabled():
    from compbet.db.session import make_engine

    assert make_engine("sqlite://").pool._pre_ping is True


def test_alert_muted_defaults_false(session):
    from decimal import Decimal

    from compbet.db.models import Alert, Event, Team

    bm = ensure_bookmaker(session, PINNACLE, "Pinnacle")
    t1 = Team(sport="football", name="A")
    t2 = Team(sport="football", name="B")
    session.add_all([t1, t2])
    session.flush()
    now = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    ev = Event(sport="football", league="L", home_team_id=t1.id, away_team_id=t2.id,
               start_time=now)
    be = BookmakerEvent(bookmaker_id=bm.id, external_id="x", sport="football",
                        league_raw="L", home_raw="A", away_raw="B", start_time=now,
                        url="u", first_seen_at=now, last_seen_at=now)
    session.add_all([ev, be])
    session.flush()
    a = Alert(bookmaker_event_id=be.id, event_id=ev.id, market_type="1x2",
              outcome="HOME", sk_odds=Decimal("2.0"), fair_odds=Decimal("1.9"),
              edge=0.05, created_at=now)
    session.add(a)
    session.commit()
    session.refresh(a)
    assert a.muted is False
    assert a.pin_overround is None
