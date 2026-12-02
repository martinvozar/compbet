from datetime import timedelta
from decimal import Decimal as D

import pytest

from compbet.db.models import (
    FORTUNA_SK,
    NIKE_SK,
    Alert,
    AlertEval,
    BookmakerEvent,
    Event,
    Team,
    ensure_bookmaker,
)
from compbet.web.stats import evaluation
from tests.web.conftest import NOW


def make_event(s, league="Liga Alfa", sport="football"):
    h = Team(sport=sport, name=f"H{league}")
    a = Team(sport=sport, name=f"A{league}")
    s.add_all([h, a])
    s.flush()
    ev = Event(sport=sport, league=league, home_team_id=h.id, away_team_id=a.id,
               start_time=NOW - timedelta(hours=3))
    s.add(ev)
    s.flush()
    return ev


def add_alert(s, ev, *, be=1, market="1x2", line=None, outcome="home", odds="2.0", edge=0.07,
              age_days=1, muted=False, minutes_old=0, status="closed", with_eval=True, **ev_kw):
    created = NOW - timedelta(days=age_days)
    al = Alert(bookmaker_event_id=be, event_id=ev.id, market_type=market, line=line,
               outcome=outcome, sk_odds=D(odds), fair_odds=D("1.9"), edge=edge,
               created_at=created, sent=True, muted=muted)
    s.add(al)
    s.flush()
    if with_eval:
        kw = dict(ev_kw)
        if "reaction" in kw:
            kw["sk_first_move_at"] = created + timedelta(minutes=kw.pop("reaction"))
        s.add(AlertEval(alert_id=al.id, status=status, closed_at=NOW, **kw))
    s.flush()
    return al


def test_first_alert_per_key_only(session):
    ev = make_event(session)
    add_alert(session, ev, odds="2.5", clv=0.10, result="win", profit=1.5)
    add_alert(session, ev, odds="2.2", clv=0.20, result="loss", profit=-1.0)
    session.commit()
    g = evaluation(session, NOW, 0, None, False).summary
    assert g.bets == 1
    assert g.clv_avg == pytest.approx(0.10)
    assert g.profit == pytest.approx(1.5)


def test_muted_filter_changes_first(session):
    ev = make_event(session)
    add_alert(session, ev, muted=True, clv=0.30)
    add_alert(session, ev, clv=0.10)
    session.commit()
    assert evaluation(session, NOW, 0, None, False).summary.clv_avg == pytest.approx(0.10)
    g = evaluation(session, NOW, 0, None, True).summary
    assert g.bets == 1
    assert g.clv_avg == pytest.approx(0.30)


def test_unpaired_excluded_and_missing_eval_unresolved(session):
    ev = make_event(session)
    add_alert(session, ev, outcome="home", status="unpaired")
    add_alert(session, ev, outcome="away", with_eval=False)
    session.commit()
    g = evaluation(session, NOW, 0, None, False).summary
    assert g.bets == 1
    assert g.unresolved == 1
    assert g.settled == 0
    assert g.clv_avg is None
    assert g.roi is None


def test_roi_and_unresolved(session):
    ev = make_event(session)
    add_alert(session, ev, be=1, odds="2.0", result="win", profit=1.0)
    add_alert(session, ev, be=2, result="loss", profit=-1.0)
    add_alert(session, ev, be=3, result="void", profit=0.0)
    add_alert(session, ev, be=4, result="unknown")
    add_alert(session, ev, be=5)
    session.commit()
    g = evaluation(session, NOW, 0, None, False).summary
    assert g.bets == 5
    assert g.settled == 3
    assert g.unresolved == 2
    assert g.profit == pytest.approx(0.0)
    assert g.roi == pytest.approx(0.0)


def test_verdict_shares_and_reaction_median(session):
    ev = make_event(session)
    add_alert(session, ev, be=1, verdict="nike", reaction=2)
    add_alert(session, ev, be=2, verdict="nike", reaction=4)
    add_alert(session, ev, be=3, verdict="pinnacle", reaction=10)
    add_alert(session, ev, be=4, verdict=None)
    session.commit()
    g = evaluation(session, NOW, 0, None, False).summary
    assert g.verdicts == {"nike": pytest.approx(2 / 3), "pinnacle": pytest.approx(1 / 3)}
    assert g.reaction_min == pytest.approx(4)


def test_edge_buckets(session):
    ev = make_event(session)
    for i, e in enumerate((0.049, 0.05, 0.10, 0.25)):
        add_alert(session, ev, be=i + 1, edge=e)
    session.commit()
    labels = [g.label for g in evaluation(session, NOW, 0, None, False).by_edge]
    assert labels == ["< 5 %", "5–10 %", "10–20 %", "≥ 20 %"]
    assert all(g.bets == 1 for g in evaluation(session, NOW, 0, None, False).by_edge)


def test_period_sport_and_groups(session):
    ev1 = make_event(session, "Liga Alfa", "football")
    ev2 = make_event(session, "NHL", "hockey")
    add_alert(session, ev1, be=1, age_days=1)
    add_alert(session, ev1, be=2, age_days=1)
    add_alert(session, ev2, be=3, market="moneyline", age_days=1)
    add_alert(session, ev1, be=4, age_days=45)
    session.commit()
    p = evaluation(session, NOW, 30, None, False)
    assert p.summary.bets == 3
    assert [(g.label, g.bets) for g in p.by_league] == [("Liga Alfa", 2), ("NHL", 1)]
    assert [(g.label, g.bets) for g in p.by_sport] == [("futbal", 2), ("hokej", 1)]
    assert {g.label for g in p.by_market} == {"1X2", "Víťaz zápasu"}
    assert evaluation(session, NOW, 30, "hockey", False).summary.bets == 1
    assert evaluation(session, NOW, 0, None, False).summary.bets == 4


def test_stats_page_renders(client, session_factory):
    with session_factory() as s:
        ev = make_event(s)
        add_alert(s, ev, clv=0.05, verdict="nike", result="win", profit=1.0, reaction=3)
        s.commit()
    r = client.get("/stats?days=0")
    assert r.status_code == 200
    for text in ("Priem. CLV", "Kto koriguje", "SK 100,0 %", "SK = stávkovka", "bez výsledku", "Liga Alfa"):
        assert text in r.text
    assert "<script" not in r.text


def test_stats_page_empty(client):
    r = client.get("/stats?days=0")
    assert "V tomto období nie sú žiadne upozornenia." in r.text
    assert "<script" not in r.text


def test_stats_page_filters(client, session_factory):
    with session_factory() as s:
        add_alert(s, make_event(s, "Liga Alfa"), muted=True)
        s.commit()
    assert "Liga Alfa" not in client.get("/stats?days=0").text
    assert "Liga Alfa" in client.get("/stats?days=0&muted=1").text
    assert "Liga Alfa" not in client.get("/stats?days=0&sport=hockey").text
    assert client.get("/stats?days=0&sport=").status_code == 200


def test_stats_page_invalid_days(client):
    assert client.get("/stats?days=5").status_code == 400
    assert client.get("/stats?days=abc").status_code == 400
    assert client.get("/stats?days=0").status_code == 200


def _bm_be(s, ev, code, name):
    bm = ensure_bookmaker(s, code, name)
    s.flush()
    bev = BookmakerEvent(
        bookmaker_id=bm.id, external_id=code + str(ev.id), sport="football", league_raw="L",
        home_raw="H", away_raw="A", start_time=ev.start_time, url="https://x", first_seen_at=NOW,
        last_seen_at=NOW, event_id=ev.id, match_status="auto")
    s.add(bev)
    s.flush()
    return bev.id


def _two_bookmakers(s):
    ev = make_event(s)
    nike = _bm_be(s, ev, NIKE_SK, "Niké")
    fort = _bm_be(s, ev, FORTUNA_SK, "Fortuna")
    add_alert(s, ev, be=nike, outcome="home", clv=0.1, result="win", profit=1.0)
    add_alert(s, ev, be=nike, outcome="away", clv=0.1, result="loss", profit=-1.0)
    add_alert(s, ev, be=fort, outcome="home", clv=0.2, result="win", profit=2.0)
    s.commit()


def test_stats_by_bookmaker(session, client, session_factory):
    _two_bookmakers(session)
    p = evaluation(session, NOW, 0, None, False)
    assert [(g.label, g.bets) for g in p.by_bookmaker] == [("Niké", 2), ("Fortuna", 1)]
    assert p.summary.bets == 3


def test_stats_by_bookmaker_page(client, session_factory):
    with session_factory() as s:
        _two_bookmakers(s)
    body = client.get("/stats?days=0").text
    assert "Podľa stávkovky" in body and "Fortuna" in body
    assert 'value="fortuna_sk"' in body


def test_stats_bookmaker_filter(session):
    _two_bookmakers(session)
    p = evaluation(session, NOW, 0, None, False, bookmaker="fortuna_sk")
    assert p.summary.bets == 1
    assert p.summary.profit == pytest.approx(2.0)
    assert [g.label for g in p.by_bookmaker] == ["Fortuna"]
