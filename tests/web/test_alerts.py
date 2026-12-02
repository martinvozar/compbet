import re
from datetime import timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from compbet.config import Settings
from compbet.db.models import (
    FORTUNA_SK,
    NIKE_SK,
    PINNACLE,
    Alert,
    AlertEval,
    Bookmaker,
    BookmakerEvent,
    Event,
    Team,
    ensure_bookmaker,
)
from compbet.detector import find_edges, record_new_alerts
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
from compbet.matching.matcher import ensure_canonical_events, match_unmatched
from compbet.storage import persist_snapshot
from compbet.web.app import create_app
from tests.web.conftest import NOW

SETTINGS = Settings(database_url="sqlite://")
START = NOW + timedelta(hours=5)
MIN = timedelta(minutes=1)
SEC = timedelta(seconds=1)
X12 = MarketKey(MarketType.ONE_X_TWO)
ML = MarketKey(MarketType.MONEYLINE)
T25 = MarketKey(MarketType.TOTAL, D("2.5"))
T35 = MarketKey(MarketType.TOTAL, D("3.5"))

PIN_BEFORE = (X12, 1.149, 8.86, 12.41)  # margin 6.4 %
PIN_AFTER = (X12, 1.13, 7.53, 9.94)  # margin 11.8 %
SK_TREFFERS = (X12, 1.10, 8.80, 18.00)  # margin 7.8 %
HOME, AWAY = "Heerenveen", "De Treffers"


def q(*specs):
    out = []
    for market, *odds in specs:
        if market.type == MarketType.TOTAL:
            outs = (Outcome.OVER, Outcome.UNDER)
        elif len(odds) == 3:
            outs = (Outcome.HOME, Outcome.DRAW, Outcome.AWAY)
        else:
            outs = (Outcome.HOME, Outcome.AWAY)
        out += [Quote(market, o, D(str(v))) for o, v in zip(outs, odds, strict=True)]
    return tuple(out)


def ev(ext, quotes, home=HOME, away=AWAY, sport=Sport.FOOTBALL, start=START):
    return ScrapedEvent(ext, sport, "Eredivisie", home, away, start, quotes, f"https://sk/{ext}")


def put(s, code, events, at):
    persist_snapshot(s, code, events, started_at=at, finished_at=at)


def seed(s, pin_events, sk_events, *, pin_at=NOW - 10 * SEC, sk_at=NOW - 5 * SEC):
    put(s, PINNACLE, pin_events, pin_at)
    ensure_canonical_events(s, now=NOW)
    ensure_bookmaker(s, NIKE_SK, "Niké")
    put(s, NIKE_SK, sk_events, sk_at)
    match_unmatched(s, NIKE_SK, NOW)


def make_alerts(s):
    return [a for _e, a in record_new_alerts(s, find_edges(s, NOW, SETTINGS), NOW, 0.02)]


def be(s, ext):
    return s.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == ext)).one()


def treffers(session_factory):
    """Pinnacle 12.41 -> 9.94 at NOW-1 min; Niké unchanged since NOW-20 min (R1)."""
    with session_factory() as s:
        seed(s, [ev("p1", q(PIN_BEFORE))], [ev("n1", q(SK_TREFFERS))],
             pin_at=NOW - 14 * MIN, sk_at=NOW - 20 * MIN)
        put(s, NIKE_SK, [ev("n1", q(SK_TREFFERS))], NOW - 5 * SEC)
        put(s, PINNACLE, [ev("p1", q(PIN_AFTER))], NOW - MIN)
        (alert,) = make_alerts(s)
        assert alert.outcome == "away" and not alert.muted
        return alert.id, be(s, "n1").id


def sk_row(body):
    return re.search(r'<tr class="sk">(.*?)</tr>', body, re.S).group(1)


def test_detail_de_treffers(client, session_factory):
    alert_id, be_id = treffers(session_factory)
    r = client.get(f"/a/{alert_id}")
    assert r.status_code == 200
    body = r.text
    assert "18,00" in body
    assert "Výhoda +" in body
    assert "Pinnacle sa hýbe: 12,41 → 9,94" in body
    assert "Niké nezmenené 20 min" in body
    assert "⚠ Marža Pinnacle 11,8 %" in body
    assert 'http-equiv="refresh"' in body
    assert "7,8 %" in body and "11,8 %" in body
    assert "Otvoriť na Niké" in body and 'href="https://sk/n1"' in body
    assert f'href="/e/{be_id}/markets"' in body
    assert "Zlé párovanie – zrušiť" in body
    assert "<script" not in body
    assert "<svg" in body and "<polyline" in body


def test_detail_missing_quote(client, session_factory):
    alert_id, _ = treffers(session_factory)
    with session_factory() as s:
        put(s, PINNACLE, [ev("p1", (Quote(X12, Outcome.HOME, D("1.13")),
                                    Quote(X12, Outcome.DRAW, D("7.53"))))], NOW - 30 * SEC)
    r = client.get(f"/a/{alert_id}")
    assert r.status_code == 200
    assert "kurz nedostupný" in r.text
    assert "Výhoda +" not in r.text


def test_detail_rejected_pairing(client, session_factory):
    alert_id, be_id = treffers(session_factory)
    r = client.post(f"/be/{be_id}/reject", data={"next": f"/a/{alert_id}"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/a/{alert_id}"
    body = client.get(f"/a/{alert_id}").text
    assert "Párovanie zrušené – údaje z času upozornenia" in body
    assert "18,00" in body
    assert '<tr class="pin">' not in body
    assert "Výhoda +" not in body
    with session_factory() as s:
        assert len(s.scalars(select(Alert)).all()) == 1  # alerts stay


def test_detail_swapped(client, session_factory):
    names = dict(sport=Sport.TENNIS)
    with session_factory() as s:
        seed(s, [ev("p1", q((ML, 2.00, 1.85)), "Alpha Player", "Beta Player", **names)],
             [ev("n1", q((ML, 1.50, 2.40)), "Beta Player", "Alpha Player", **names)])
        assert be(s, "n1").swapped
        (alert,) = make_alerts(s)
        assert alert.outcome == "home"
        alert_id = alert.id
    body = client.get(f"/a/{alert_id}").text
    row = sk_row(body)
    assert row.index("2,40") < row.index("1,50")  # Alpha column first, Niké's away odds
    assert body.index("Alpha Player") < body.index("Beta Player")


def test_detail_started(session_factory):
    alert_id, _ = treffers(session_factory)
    client = TestClient(create_app(session_factory, SETTINGS, clock=lambda: START + MIN))
    r = client.get(f"/a/{alert_id}")
    assert r.status_code == 200
    assert "Zápas už začal" in r.text
    assert "Výhoda +" not in r.text


def test_detail_edge_gone(client, session_factory):
    alert_id, _ = treffers(session_factory)
    with session_factory() as s:  # Niké reacts 18.00 -> 16.00, still fresh
        put(s, NIKE_SK, [ev("n1", q((X12, 1.10, 8.80, 16.00)))], NOW - 2 * SEC)
    body = client.get(f"/a/{alert_id}").text
    assert "Výhoda zanikla" in body
    assert "Výhoda +" not in body


def test_detail_stale_sk(session_factory):
    alert_id, _ = treffers(session_factory)
    later = NOW + 2 * MIN
    with session_factory() as s:  # Pinnacle still fresh, Niké last seen NOW-5 s
        put(s, PINNACLE, [ev("p1", q(PIN_AFTER))], later - 5 * SEC)
    client = TestClient(create_app(session_factory, SETTINGS, clock=lambda: later))
    body = client.get(f"/a/{alert_id}").text
    assert "Kurzy neaktuálne" in body
    assert "Výhoda +" not in body and 'class="verdict good"' not in body


def test_detail_far_event_freshness_follows_polling(session_factory):
    far = NOW + timedelta(hours=28)  # outside near_window_hours: polled every 420 s
    with session_factory() as s:
        seed(s, [ev("p1", q((X12, 2.20, 3.40, 3.30)), start=far)],
             [ev("n1", q((X12, 2.60, 3.40, 3.30)), start=far)])
        (alert,) = make_alerts(s)
        alert_id = alert.id

    def page(at):
        return TestClient(create_app(session_factory, SETTINGS, clock=lambda: at)).get(
            f"/a/{alert_id}").text

    body = page(NOW + 4 * MIN)  # both sides last seen ~4 min ago, limit 420+60+90 s
    assert "Kurzy neaktuálne" not in body and "Výhoda +" in body
    body = page(NOW + 12 * MIN)
    assert "Kurzy neaktuálne" in body and "Výhoda +" not in body


def test_detail_pinnacle_margin_over_move_cap(client, session_factory):
    alert_id, _ = treffers(session_factory)
    with session_factory() as s:  # margin 14.2 % > max_overround_move 12 %
        put(s, PINNACLE, [ev("p1", q((X12, 1.10, 7.53, 9.94)))], NOW - 30 * SEC)
    body = client.get(f"/a/{alert_id}").text
    assert "Referencia Pinnacle nespoľahlivá" in body
    assert "Výhoda +" not in body


def test_detail_muted_high_odds(client, session_factory):
    with session_factory() as s:
        seed(s, [ev("p1", q(PIN_BEFORE))], [ev("n1", q(SK_TREFFERS))])
        (alert,) = make_alerts(s)
        assert alert.muted
        alert_id = alert.id
    body = client.get(f"/a/{alert_id}").text
    assert "Tiché – kurz nad 10, výhoda pod 10 %" in body
    assert 'class="verdict amber"' in body
    assert "Výhoda +" not in body


def test_detail_unknown_404(client):
    r = client.get("/a/999")
    assert r.status_code == 404 and "Chyba 404" in r.text
    r = client.post("/be/999/reject", data={"next": "/alerts"}, follow_redirects=False)
    assert r.status_code == 404 and "Chyba 404" in r.text


def test_invalid_id_is_400_page(client):
    r = client.get("/a/abc")
    assert r.status_code == 400 and "Chyba 400" in r.text


def test_reject_next_must_be_relative(client, session_factory):
    _, be_id = treffers(session_factory)
    for bad in ("https://evil.example", "//evil.example", "/\\evil.example"):
        r = client.post(f"/be/{be_id}/reject", data={"next": bad}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/matching"
    r = client.post(f"/be/{be_id}/reject", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/matching"


def test_alert_list_filters(client, session_factory):
    with session_factory() as s:
        seed(s,
             [ev("p1", q((X12, 2.20, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava"),
              ev("p2", q(PIN_BEFORE))],
             [ev("n1", q((X12, 2.60, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava"),
              ev("n2", q(SK_TREFFERS))])
        alerts = make_alerts(s)
        assert sorted(a.muted for a in alerts) == [False, True]
    body = client.get("/alerts").text
    assert "Slovan Bratislava" in body and "De Treffers" not in body
    assert "Platí teraz (1)" in body  # Slovan still has its edge -> live, not history
    assert "tiché" not in body.split("Posledných 24 h")[1]
    body = client.get("/alerts?muted=1").text
    assert "Slovan Bratislava" in body and "De Treffers" in body and "tiché" in body
    body = client.get("/alerts?sport=hockey&muted=1").text
    assert "Slovan Bratislava" not in body and "De Treffers" not in body
    body = client.get("/alerts?league=Eredivisie&muted=1").text
    assert "Slovan Bratislava" in body and "De Treffers" in body
    body = client.get("/alerts?league=Other&muted=1").text
    assert "Slovan Bratislava" not in body


def test_alert_list_edge_filter(client, session_factory):
    with session_factory() as s:
        seed(s,
             [ev("p1", q((X12, 2.20, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava"),
              ev("p2", q(PIN_BEFORE))],
             [ev("n1", q((X12, 2.60, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava"),
              ev("n2", q(SK_TREFFERS))])
        edges = sorted(a.edge for a in make_alerts(s))
        assert 0.05 <= edges[0] < 0.10 <= edges[1] < 0.20
    body = client.get("/alerts?muted=1&edge=5").text
    assert "Slovan Bratislava" in body and "De Treffers" in body
    body = client.get("/alerts?muted=1&edge=10").text  # Slovan 13.7 %, Treffers 5.8 %
    assert "Slovan Bratislava" in body and "De Treffers" not in body
    assert '<option value="10" selected>' in body
    body = client.get("/alerts?muted=1&edge=abc").text  # unknown value = no filter
    assert "Slovan Bratislava" in body and "De Treffers" in body


def test_alert_list_links_to_detail(client, session_factory):
    alert_id, _ = treffers(session_factory)
    body = client.get("/alerts").text
    assert f'href="/a/{alert_id}"' in body


def test_markets_page(client, session_factory):
    with session_factory() as s:
        seed(s, [ev("p1", q((X12, 2.20, 3.40, 3.30), (T25, 1.90, 1.90)))],
             [ev("n1", q((X12, 2.25, 3.40, 3.30), (T25, 2.00, 1.80), (T35, 2.50, 1.50)))])
        be_id = be(s, "n1").id
    r = client.get(f"/e/{be_id}/markets")
    assert r.status_code == 200
    assert "1X2" in r.text and "nad 2,5" in r.text and "nad 3,5" not in r.text
    assert client.get("/e/999/markets").status_code == 404


def test_non_http_url_has_no_button(client, session_factory):
    alert_id, be_id = treffers(session_factory)
    with session_factory() as s:
        s.get(BookmakerEvent, be_id).url = "javascript:alert(1)"
        s.commit()
    for path in (f"/a/{alert_id}", f"/e/{be_id}/markets"):
        body = client.get(path).text
        assert "javascript:" not in body and "Otvoriť na Niké" not in body


def _slovan_alert(session_factory):
    with session_factory() as s:
        seed(s, [ev("p1", q((X12, 2.20, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava")],
             [ev("n1", q((X12, 2.60, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava")])
        (alert,) = make_alerts(s)
        return alert.id


def live_part(body):
    return body.split("Posledných 24 h")[0]


def test_live_section_shows_current_edge(client, session_factory):
    _slovan_alert(session_factory)
    body = client.get("/alerts").text
    assert "Platí teraz (1)" in body and "Slovan Bratislava" in live_part(body)
    assert "Slovan Bratislava" not in body.split("Posledných 24 h")[1]


def test_gone_alert_moves_to_history_with_now_state(client, session_factory):
    _slovan_alert(session_factory)
    with session_factory() as s:  # Niké cut the price -> edge gone
        put(s, NIKE_SK, [ev("n1", q((X12, 2.10, 3.40, 3.30)), "Slovan Bratislava",
                            "Spartak Trnava")], NOW - 2 * SEC)
    body = client.get("/alerts").text
    assert "Platí teraz (0)" in body
    history = body.split("Posledných 24 h")[1]
    assert "Slovan Bratislava" in history and "zaniklo" in history
    assert "Telegram" in history


def test_started_event_state(client, session_factory):
    alert_id = _slovan_alert(session_factory)
    with session_factory() as s:
        a = s.get(Alert, alert_id)
        s.get(Event, a.event_id).start_time = NOW - MIN
        be(s, "n1").start_time = NOW - MIN
        s.commit()
    body = client.get("/alerts").text
    assert "Platí teraz (0)" in body and "zápas začal" in body


def test_recent_hides_old_archive_shows_all(client, session_factory):
    alert_id = _slovan_alert(session_factory)
    with session_factory() as s:
        a = s.get(Alert, alert_id)
        a.created_at = NOW - timedelta(hours=25)
        s.get(Event, a.event_id).start_time = NOW - timedelta(hours=20)
        be(s, "n1").start_time = NOW - timedelta(hours=20)
        s.commit()
    body = client.get("/alerts").text
    assert "Slovan Bratislava" not in body
    assert "Slovan Bratislava" in client.get("/alerts?view=archive").text


def test_archive_pagination(client, session_factory, monkeypatch):
    import compbet.web.app as webapp
    monkeypatch.setattr(webapp, "ALERTS_PAGE", 1)
    with session_factory() as s:
        seed(s,
             [ev("p1", q((X12, 2.20, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava"),
              ev("p2", q(PIN_BEFORE))],
             [ev("n1", q((X12, 2.60, 3.40, 3.30)), "Slovan Bratislava", "Spartak Trnava"),
              ev("n2", q(SK_TREFFERS))])
        make_alerts(s)
    p1 = client.get("/alerts?view=archive&muted=1").text
    p2 = client.get("/alerts?view=archive&muted=1&page=2").text
    assert "strana 1 / 2" in p1 and "staršie" in p1 and "strana 2 / 2" in p2
    assert ("Slovan Bratislava" in p1) != ("Slovan Bratislava" in p2)
    assert "strana 2 / 2" in client.get("/alerts?view=archive&muted=1&page=99").text


def _add_eval(session_factory, alert_id, **kw):
    with session_factory() as s:
        kw.setdefault("status", "closed")
        s.add(AlertEval(alert_id=alert_id, closed_at=NOW, **kw))
        s.commit()


def _result_cells(body):
    row = next(r for r in body.split("<tr>") if "Slovan Bratislava" in r)
    cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
    return [re.sub(r"<[^>]+>", "", c) for c in cells[-2:]]


def test_alert_list_shows_clv_and_result(client, session_factory):
    alert_id = _slovan_alert(session_factory)
    _add_eval(session_factory, alert_id, clv=0.132, result="win", profit=1.4)
    body = client.get("/alerts?view=archive").text
    assert "<th>CLV</th>" in body and "<th>Výsledok</th>" in body
    assert "+13,2 %" in body and "výhra +1,40" in body


def test_alert_list_without_eval_shows_dash(client, session_factory):
    _slovan_alert(session_factory)
    body = client.get("/alerts?view=archive").text
    assert [c.strip() for c in _result_cells(body)] == ["–", "–"]


@pytest.mark.parametrize("result,profit,label", [
    ("loss", -1.0, "prehra -1,00"),
    ("void", 0.0, "vrátené"),
    ("unknown", None, "–"),
])
def test_alert_list_result_labels(client, session_factory, result, profit, label):
    alert_id = _slovan_alert(session_factory)
    _add_eval(session_factory, alert_id, clv=0.05, result=result, profit=profit)
    body = client.get("/alerts?view=archive").text
    assert _result_cells(body)[1].strip() == label


def test_alert_list_unpaired_shows_dash(client, session_factory):
    alert_id = _slovan_alert(session_factory)
    _add_eval(session_factory, alert_id, status="unpaired", clv=0.05, result="win", profit=1.4)
    body = client.get("/alerts?view=archive").text
    assert [c.strip() for c in _result_cells(body)] == ["–", "–"]


def _add_full_eval(session_factory, alert_id, **kw):
    base = dict(alert_id=alert_id, status="closed", sk_outcome="away", sk_close=D("2.15"),
                pin_fair_close=D("2.12"), clv=0.132, sk_move=-0.11, pin_move=-0.02,
                gap_close=0.014, verdict="nike", sk_first_move_at=NOW + 4 * MIN,
                closed_at=START, result="win", profit=1.4)
    base.update(kw)
    with session_factory() as s:
        s.add(AlertEval(**base))
        s.commit()


def test_detail_breakdown_rendered(session_factory):
    alert_id, _ = treffers(session_factory)
    _add_full_eval(session_factory, alert_id)
    client = TestClient(create_app(session_factory, SETTINGS, clock=lambda: START + MIN))
    body = client.get(f"/a/{alert_id}").text
    for text in ("Niké dobehla", "Pred začiatkom", "Pri upozornení", "+13,2 %", "výhra +1,40",
                 "začiatok", "upozornenie", "Pinnacle férový", "prvá zmena po 4 min",
                 "stroke-dasharray"):
        assert text in body, text
    assert "(2 h)" not in body


def test_detail_unpaired_eval(session_factory):
    alert_id, _ = treffers(session_factory)
    _add_full_eval(session_factory, alert_id, status="unpaired", verdict=None, clv=None,
              sk_close=None, pin_fair_close=None, result=None, profit=None)
    client = TestClient(create_app(session_factory, SETTINGS, clock=lambda: START + MIN))
    body = client.get(f"/a/{alert_id}").text
    assert "Párovanie sa zmenilo" in body and "Pred začiatkom" not in body


@pytest.mark.parametrize("share", [None, 5.0])
def test_detail_hides_closed_share_when_missing_or_negative(session_factory, share):
    alert_id, _ = treffers(session_factory)
    _add_full_eval(session_factory, alert_id)
    with session_factory() as s:
        from sqlalchemy import select
        row = s.scalar(select(AlertEval).where(AlertEval.alert_id == alert_id))
        row.gap_close = share  # None, or 5.0 (> gap0 -> negative closed share)
        s.commit()
    client = TestClient(create_app(session_factory, SETTINGS, clock=lambda: START + MIN))
    body = client.get(f"/a/{alert_id}").text
    assert "uzavrelo" not in body and "prvá zmena po 4 min" in body


def _two_bookmaker_alerts(session_factory):
    with session_factory() as s:
        h = Team(sport="football", name="Domaci")
        a = Team(sport="football", name="Hostia")
        s.add_all([h, a])
        s.flush()
        event = Event(sport="football", league="Liga", home_team_id=h.id, away_team_id=a.id,
                      start_time=START)
        s.add(event)
        for code, name, ext in ((NIKE_SK, "Niké", "n1"), (FORTUNA_SK, "Fortuna", "f1")):
            bm = ensure_bookmaker(s, code, name)
            s.flush()
            bev = BookmakerEvent(
                bookmaker_id=bm.id, external_id=ext, sport="football", league_raw="Liga",
                home_raw="Domaci", away_raw="Hostia", start_time=START, url="https://x/" + ext,
                first_seen_at=NOW, last_seen_at=NOW, event_id=event.id, match_status="auto")
            s.add(bev)
            s.flush()
            s.add(Alert(bookmaker_event_id=bev.id, event_id=event.id, market_type="1x2",
                        line=None, outcome="home", sk_odds=D("2.5"), fair_odds=D("2.2"),
                        edge=0.07, created_at=NOW - MIN, sent=True, muted=False))
        s.commit()


def test_alert_list_shows_bookmaker_and_filters(client, session_factory):
    _two_bookmaker_alerts(session_factory)
    body = client.get("/alerts?view=archive").text
    assert "Niké ·" in body and "Fortuna ·" in body
    assert 'value="fortuna_sk"' in body and 'value="nike_sk"' in body
    body = client.get("/alerts?view=archive&bookmaker=fortuna_sk").text
    assert "Fortuna ·" in body and "Niké ·" not in body
    assert '<option value="fortuna_sk" selected>' in body
    body = client.get("/alerts?view=archive&bookmaker=nonsense").text  # unknown = all
    assert "Niké ·" in body and "Fortuna ·" in body


def test_detail_verdict_label_uses_bookmaker(session_factory):
    alert_id, _ = treffers(session_factory)
    with session_factory() as s:
        s.scalars(select(Bookmaker).where(Bookmaker.code == NIKE_SK)).one().name = "Fortuna"
        s.commit()
    _add_full_eval(session_factory, alert_id)
    client = TestClient(create_app(session_factory, SETTINGS, clock=lambda: START + MIN))
    assert "Fortuna dobehla" in client.get(f"/a/{alert_id}").text


def _add_fortuna(session_factory, home=HOME, away=AWAY, odds=(X12, 1.12, 8.50, 17.25)):
    with session_factory() as s:
        ensure_bookmaker(s, FORTUNA_SK, "Fortuna")
        put(s, FORTUNA_SK, [ev("f1", q(odds), home, away)], NOW - 10 * SEC)
        match_unmatched(s, FORTUNA_SK, NOW)
        return be(s, "f1")


def test_detail_chart_includes_other_bookmakers(client, session_factory):
    from compbet.web import queries
    alert_id, _ = treffers(session_factory)
    fb = _add_fortuna(session_factory)
    assert fb.match_status in ("auto", "manual") and not fb.swapped
    with session_factory() as s:
        d = queries.alert_detail(s, alert_id, NOW, SETTINGS)
    assert list(d.history.series) == ["Niké", "Pinnacle férový", "Fortuna"]
    assert d.history.series["Fortuna"][-1][1] == D("17.25")  # same tip (away)
    body = client.get(f"/a/{alert_id}").text
    assert ">Fortuna</text>" in body


def test_detail_chart_other_bookmaker_swapped(session_factory):
    from compbet.web import queries
    names = dict(sport=Sport.TENNIS)
    with session_factory() as s:
        seed(s, [ev("p1", q((ML, 2.00, 1.85)), "Alpha Player", "Beta Player", **names)],
             [ev("n1", q((ML, 2.40, 1.50)), "Alpha Player", "Beta Player", **names)])
        (alert,) = make_alerts(s)
        assert alert.outcome == "home"
        ensure_bookmaker(s, FORTUNA_SK, "Fortuna")
        put(s, FORTUNA_SK, [ev("f1", q((ML, 1.55, 2.30)), "Beta Player", "Alpha Player",
                                **names)], NOW - 10 * SEC)
        match_unmatched(s, FORTUNA_SK, NOW)
        assert be(s, "f1").swapped
        d = queries.alert_detail(s, alert.id, NOW, SETTINGS)
    # Fortuna lists Alpha as away: its away price 2.30 is the Alpha (home) tip
    assert d.history.series["Fortuna"][-1][1] == D("2.30")


def test_detail_chart_skips_unpaired_other_bookmaker(session_factory):
    from compbet.web import queries
    alert_id, _ = treffers(session_factory)
    with session_factory() as s:
        ensure_bookmaker(s, FORTUNA_SK, "Fortuna")
        put(s, FORTUNA_SK, [ev("f1", q((X12, 1.12, 8.50, 17.25)), "Other FC", "Nobody FC")],
            NOW - 10 * SEC)
        match_unmatched(s, FORTUNA_SK, NOW)
        d = queries.alert_detail(s, alert_id, NOW, SETTINGS)
    assert "Fortuna" not in d.history.series
