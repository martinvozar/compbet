from datetime import timedelta

from sqlalchemy import select

from compbet.db.models import NIKE_SK, PINNACLE, BookmakerEvent, Event, ensure_bookmaker
from compbet.domain import Sport
from compbet.matching.matcher import candidates, ensure_canonical_events
from compbet.web.pairings import UNMATCHED_MIN_SCORE
from tests.web.conftest import NOW
from tests.web.test_alerts import X12, be, ev, put, q

START = NOW + timedelta(hours=5)
ODDS = q((X12, 2.20, 3.40, 3.30))


def seed_pending(s, *, sport=Sport.FOOTBALL, start=START, home="Slovan Bratislava",
                 away="Spartak Trnava", ext="n1", status="pending"):
    put(s, PINNACLE, [ev("p1", ODDS, "Slovan Bratislava", "Spartak Trnava", sport, start)], NOW)
    ensure_canonical_events(s, now=NOW)
    ensure_bookmaker(s, NIKE_SK, "Niké")
    put(s, NIKE_SK, [ev(ext, ODDS, home, away, sport, start)], NOW)
    row = be(s, ext)
    row.match_status = status
    s.commit()
    return row.id


def test_pending_lists_candidates(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
        event_id = s.scalars(select(Event.id)).one()
    body = client.get("/matching").text
    assert "Slovan BA" in body and "Spartak T." in body
    assert "<span>Slovan Bratislava</span>" in body and "<span>Spartak Trnava</span>" in body
    assert "%" in body
    assert f'action="/be/{be_id}/confirm"' in body
    assert f'name="event_id" value="{event_id}"' in body
    assert f'action="/be/{be_id}/reject"' in body
    assert "<script" not in body


def test_pending_shows_candidate_league(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.")
        league = s.scalars(select(Event.league)).one()
    assert league
    # candidate meta line starts with the Pinnacle league
    assert f'<div class="muted small">{league} · ' in client.get("/matching").text


def test_confirm_sets_manual(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
        event_id = s.scalars(select(Event.id)).one()
    r = client.post(f"/be/{be_id}/confirm", data={"event_id": event_id, "next": "/matching"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/matching"
    with session_factory() as s:
        row = s.get(BookmakerEvent, be_id)
        assert row.match_status == "manual" and row.event_id == event_id and not row.swapped
    assert "Slovan BA" not in client.get("/matching").text


def test_confirm_swapped_flag(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
        event_id = s.scalars(select(Event.id)).one()
    client.post(f"/be/{be_id}/confirm", data={"event_id": event_id, "swapped": "1"})
    with session_factory() as s:
        assert s.get(BookmakerEvent, be_id).swapped


def test_confirm_sport_mismatch_400(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
        put(s, PINNACLE, [ev("p2", q((X12, 2.0, 3.0, 3.0)), "Kosice", "Zilina",
                             Sport.HOCKEY, START)], NOW)
        ensure_canonical_events(s, now=NOW)
        hockey_id = s.scalars(select(Event.id).where(Event.sport == "hockey")).one()
    r = client.post(f"/be/{be_id}/confirm", data={"event_id": hockey_id})
    assert r.status_code == 400 and "Chyba 400" in r.text
    with session_factory() as s:
        assert s.get(BookmakerEvent, be_id).match_status == "pending"


def test_confirm_unknown_and_bad_next(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
        event_id = s.scalars(select(Event.id)).one()
    assert client.post("/be/999/confirm", data={"event_id": event_id}).status_code == 400
    r = client.post(f"/be/{be_id}/confirm", data={"event_id": event_id, "next": "//evil.example"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/matching"


def test_auto_view_lists_low_confidence_first(client, session_factory):
    with session_factory() as s:
        a = seed_pending(s, ext="n1", status="auto", home="Slovan BA", away="Spartak T.")
        put(s, NIKE_SK, [ev("n2", ODDS, "Slovan Bratislava", "Spartak Trnava", start=START)], NOW)
        b = be(s, "n2")
        event_id = s.scalars(select(Event.id)).one()
        for row, conf in ((s.get(BookmakerEvent, a), 0.91), (b, 1.0)):
            row.match_status, row.match_confidence, row.event_id = "auto", conf, event_id
        s.commit()
    body = client.get("/matching?view=auto").text
    assert body.index("<b>Slovan BA") < body.index("<b>Slovan Bratislava")
    assert f'action="/be/{a}/reject"' in body
    assert "91 %" in body


def test_tab_counts(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.")
    body = client.get("/matching").text
    assert "Čakajúce (1)" in body and "Automatické (0)" in body


def test_past_events_hidden(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.", start=NOW - timedelta(hours=1))
    assert "Slovan BA" not in client.get("/matching").text


def _paired(session_factory, status="auto"):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.", status=status)
        event_id = s.scalars(select(Event.id)).one()
        row = s.get(BookmakerEvent, be_id)
        row.event_id, row.match_confidence = event_id, 0.9
        s.commit()
    return be_id


def test_unpair_from_detail_returns_to_pending(client, session_factory):
    from compbet.db.models import Alert, TeamAlias
    from tests.web.test_alerts import treffers
    alert_id, be_id = treffers(session_factory)
    with session_factory() as s:
        row = s.get(BookmakerEvent, be_id)
        s.add(TeamAlias(bookmaker_id=row.bookmaker_id, sport=row.sport,
                        alias=row.home_raw, team_id=1))
        s.commit()
    r = client.post(f"/be/{be_id}/reject", data={"next": f"/a/{alert_id}", "mode": "unpair"},
                    follow_redirects=False)
    assert r.status_code == 303
    with session_factory() as s:
        row = s.get(BookmakerEvent, be_id)
        assert row.match_status == "pending" and row.event_id is None
        assert s.scalars(select(TeamAlias)).all() == []
        assert len(s.scalars(select(Alert)).all()) == 1
    body = client.get("/matching").text
    assert f'action="/be/{be_id}/confirm"' in body


def test_pending_tab_reject_is_terminal(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
    client.post(f"/be/{be_id}/reject", data={"mode": "reject"})
    with session_factory() as s:
        assert s.get(BookmakerEvent, be_id).match_status == "rejected"
    assert "Slovan BA" not in client.get("/matching").text


def test_auto_tab_uses_unpair_pending_tab_uses_reject(client, session_factory):
    _paired(session_factory)
    assert 'name="mode" value="unpair"' in client.get("/matching?view=auto").text


def test_pending_tab_form_mode_reject(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.")
    assert 'name="mode" value="reject"' in client.get("/matching").text


def test_matching_has_no_auto_refresh(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.")
    assert 'http-equiv="refresh"' not in client.get("/matching").text


def test_no_swap_button_outside_tennis(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.")
    body = client.get("/matching").text
    assert "To je ono" in body
    assert "hráči naopak" not in body and 'name="swapped" value="1"' not in body


def test_swap_button_in_tennis(client, session_factory):
    with session_factory() as s:
        seed_pending(s, sport=Sport.TENNIS, home="Slovan BA", away="Spartak T.")
    body = client.get("/matching").text
    assert "hráči naopak" in body
    # detected not swapped -> the "naopak" button posts swapped=1
    assert 'name="swapped" value="1"' in body


def test_candidate_names_aligned_and_extra_collapsed(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.")
    body = client.get("/matching").text
    assert "<span>Slovan Bratislava</span>" in body and "<span>Slovan BA</span>" in body
    assert "Pinnacle ho nemá – skryť" in body and "futbal" in body


def test_confirm_errors_slovak(client, session_factory):
    r = client.post("/be/999/confirm", data={"event_id": 1})
    assert r.status_code == 400 and "Zápas alebo udalosť neexistuje." in r.text
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
        put(s, PINNACLE, [ev("p2", q((X12, 2.0, 3.0, 3.0)), "Kosice", "Zilina",
                             Sport.HOCKEY, START)], NOW)
        ensure_canonical_events(s, now=NOW)
        hockey_id = s.scalars(select(Event.id).where(Event.sport == "hockey")).one()
    r = client.post(f"/be/{be_id}/confirm", data={"event_id": hockey_id})
    assert "Iný šport – párovanie nie je možné." in r.text


def test_confirm_integrity_error_409(client, session_factory, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    import compbet.web.app as webapp
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan BA", away="Spartak T.")
        event_id = s.scalars(select(Event.id)).one()

    def boom(*a, **k):
        raise IntegrityError("x", {}, Exception("dup"))
    monkeypatch.setattr(webapp, "confirm_match", boom)
    r = client.post(f"/be/{be_id}/confirm", data={"event_id": event_id})
    assert r.status_code == 409 and "Skúste to znova" in r.text


def test_unmatched_tab_lists_candidates(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, status="unmatched")
    body = client.get("/matching?view=unmatched").text
    assert "Slovan Bratislava – Spartak Trnava" in body
    assert "To je ono" in body
    assert 'name="mode" value="reject"' in body
    assert f'action="/be/{be_id}/reject"' in body


def test_unmatched_low_score_hidden(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, home="Slovan Bratislava", away="Ghi Jkl", status="unmatched")
        found = candidates(s, be_id)
        assert found and 0 < found[0][1] < UNMATCHED_MIN_SCORE
    assert "Ghi Jkl" not in client.get("/matching?view=unmatched").text


def test_unmatched_sorted_by_best_score(client, session_factory):
    with session_factory() as s:
        seed_pending(s, home="Slovan BA", away="Spartak T.", ext="n1", status="unmatched",
                     start=START)
        put(s, NIKE_SK, [ev("n2", ODDS, "Slovan Bratislava", "Spartak Trnava", Sport.FOOTBALL,
                            START)], NOW)
        be(s, "n2").match_status = "unmatched"
        s.commit()
    body = client.get("/matching?view=unmatched").text
    assert "Slovan BA" in body
    assert body.index("<b>Slovan Bratislava – Spartak Trnava</b>") < body.index("Slovan BA –")


def test_unmatched_window(client, session_factory):
    near, far = NOW + timedelta(days=6), NOW + timedelta(days=8)
    with session_factory() as s:
        put(s, PINNACLE, [
            ev("pn", ODDS, "Nearteam One", "Nearteam Two", Sport.FOOTBALL, near),
            ev("pf", ODDS, "Farteam One", "Farteam Two", Sport.FOOTBALL, far),
        ], NOW)
        ensure_canonical_events(s, now=NOW)
        ensure_bookmaker(s, NIKE_SK, "Niké")
        put(s, NIKE_SK, [
            ev("nn", ODDS, "Nearteam One", "Nearteam Two", Sport.FOOTBALL, near),
            ev("nf", ODDS, "Farteam One", "Farteam Two", Sport.FOOTBALL, far),
        ], NOW)
        for ext in ("nn", "nf"):
            row = be(s, ext)
            row.match_status = "unmatched"
            row.event_id = None
        s.commit()
        far_id = be(s, "nf").id
        assert candidates(s, far_id)  # candidate exists, so only the window can hide it
    body = client.get("/matching?view=unmatched").text
    assert "Nearteam One" in body
    assert "Farteam One" not in body


def test_unmatched_confirm_sets_manual(client, session_factory):
    with session_factory() as s:
        be_id = seed_pending(s, status="unmatched")
        event_id = s.scalars(select(Event.id)).one()
    r = client.post(f"/be/{be_id}/confirm",
                    data={"event_id": event_id, "next": "/matching?view=unmatched"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/matching?view=unmatched"
    with session_factory() as s:
        assert s.get(BookmakerEvent, be_id).match_status == "manual"


def test_pending_view_skips_unmatched_work(client, monkeypatch):
    from compbet.web import pairings

    def boom(*a, **k):
        raise AssertionError("unmatched computed")

    monkeypatch.setattr(pairings, "unmatched_pairings", boom)
    assert client.get("/matching").status_code == 200
    assert client.get("/matching?view=auto").status_code == 200


def test_unmatched_limit_applies_after_score_filter(session_factory):
    # an early low-score row must not push a later good row out of the limit
    from compbet.web.pairings import unmatched_pairings
    with session_factory() as s:
        seed_pending(s, home="Slovan Bratislava", away="Ghi Jkl", ext="n0", status="unmatched",
                     start=START)
        put(s, NIKE_SK, [ev("n1", ODDS, "Slovan BA", "Spartak T.", Sport.FOOTBALL,
                            START + timedelta(minutes=5))], NOW)
        be(s, "n1").match_status = "unmatched"
        s.commit()
        rows = unmatched_pairings(s, NOW, limit=1)
    assert [r.home for r in rows] == ["Slovan BA"]
