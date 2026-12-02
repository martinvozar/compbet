from datetime import UTC, datetime

from compbet.db.models import (
    NIKE_SK,
    Alert,
    AlertEval,
    BookmakerEvent,
    Event,
    Team,
    ensure_bookmaker,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def test_alert_eval_roundtrip(session):
    bm = ensure_bookmaker(session, NIKE_SK, "Nike")
    h = Team(sport="football", name="A")
    w = Team(sport="football", name="B")
    session.add_all([h, w])
    session.flush()
    ev = Event(sport="football", league="L", home_team_id=h.id, away_team_id=w.id, start_time=NOW)
    session.add(ev)
    session.flush()
    be = BookmakerEvent(bookmaker_id=bm.id, external_id="1", sport="football", league_raw="L",
                        home_raw="A", away_raw="B", start_time=NOW, url="u",
                        first_seen_at=NOW, last_seen_at=NOW, event_id=ev.id)
    session.add(be)
    session.flush()
    a = Alert(bookmaker_event_id=be.id, event_id=ev.id, market_type="1x2", outcome="home",
              sk_odds=2.2, fair_odds=2.0, edge=0.1, created_at=NOW)
    session.add(a)
    session.flush()
    session.add(AlertEval(alert_id=a.id, status="closed", closed_at=NOW))
    session.commit()
    session.expire_all()
    got = session.get(AlertEval, a.id)
    assert got.result_tries == 0
    assert got.result is None
    assert got.closed_at == NOW
    assert got.closed_at.tzinfo is UTC
