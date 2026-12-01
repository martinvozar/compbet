from datetime import timedelta
from decimal import Decimal as D

import pytest

from compbet.db.models import Alert, Event, Team
from compbet.web.stats import alert_stats
from tests.web.conftest import NOW


def seed_alerts(s):
    h = Team(sport="football", name="H")
    a = Team(sport="football", name="A")
    s.add_all([h, a])
    s.flush()
    ev = Event(sport="football", league="Liga Alfa", home_team_id=h.id, away_team_id=a.id,
               start_time=NOW + timedelta(hours=3))
    s.add(ev)
    s.flush()

    def add(edge, age_days, muted=False):
        s.add(Alert(bookmaker_event_id=1, event_id=ev.id, market_type="ONE_X_TWO",
                    outcome="HOME", sk_odds=D("2.0"), fair_odds=D("1.9"), edge=edge,
                    created_at=NOW - timedelta(days=age_days), sent=True, muted=muted))

    add(0.04, 1)
    add(0.06, 2)
    add(0.20, 3, muted=True)
    add(0.09, 45)
    s.commit()


def test_alert_stats_groups(session):
    seed_alerts(session)
    rows = alert_stats(session, NOW, 30)
    assert len(rows) == 1
    r = rows[0]
    assert (r.sport, r.league, r.alerts, r.muted) == ("football", "Liga Alfa", 2, 1)
    assert r.avg_edge == pytest.approx(0.05)
    all_rows = alert_stats(session, NOW, 0)
    assert all_rows[0].alerts == 3
    assert alert_stats(session, NOW, 7)[0].alerts == 2


def test_alert_stats_window_relative_to_now(session):
    seed_alerts(session)
    rows = alert_stats(session, NOW + timedelta(days=60), 0)
    assert rows[0].avg_edge is not None
    assert alert_stats(session, NOW + timedelta(days=60), 7) == []


def test_stats_page_renders(client, session_factory):
    with session_factory() as s:
        seed_alerts(s)
    r = client.get("/stats")
    assert r.status_code == 200
    assert "Štatistiky" in r.text
    assert "Liga Alfa" in r.text
    assert "5,0 %" in r.text


def test_stats_page_invalid_days(client):
    assert client.get("/stats?days=5").status_code == 400
    assert client.get("/stats?days=abc").status_code == 400
    assert client.get("/stats?days=0").status_code == 200
