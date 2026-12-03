from compbet.db.models import NIKE_SK, PINNACLE, ensure_bookmaker
from compbet.domain import Sport
from compbet.matching.matcher import confirm_match, ensure_canonical_events
from compbet.db.models import FORTUNA_SK
from compbet.web.names import country_of, names_view, team_names, tennis_tour
from tests.web.conftest import NOW
from tests.web.test_alerts import ML, X12, be, ev, put, q

FOOT = q((X12, 2.20, 3.40, 3.30))
HOCK = q((ML, 1.80, 2.00))
OTHER = "Medzinárodné / ostatné"


def seed_names(s):
    put(s, PINNACLE, [
        ev("p1", FOOT, "Slovan Bratislava", "Spartak Trnava"),
        ev("p2", HOCK, "Severstal Cherepovets", "Ak Bars Kazan", Sport.HOCKEY),
    ], NOW)
    ensure_canonical_events(s, now=NOW)
    ensure_bookmaker(s, NIKE_SK, "Niké")
    put(s, NIKE_SK, [
        ev("n1", FOOT, "Slovan Bratislava", "Spartak Trnava"),
        ev("n2", HOCK, "Čerepovec", "Ak Bars Kazan", Sport.HOCKEY),
    ], NOW)
    n1, n2 = be(s, "n1"), be(s, "n2")
    n1.match_status = "auto"
    n1.event_id = be(s, "p1").event_id
    s.commit()
    confirm_match(s, n2.id, be(s, "p2").event_id)


def test_country_of():
    assert country_of("Germany - Cup") == "Germany"
    assert country_of("Russia - Junior Hockey League (MHL)") == "Russia"
    assert country_of("NHL") == OTHER
    assert country_of("ITF Men Madrid - R1") == OTHER
    assert country_of("UEFA - Champions League") == OTHER
    assert country_of("Europe - Friendlies") == OTHER


def test_names_from_paired_events(session_factory):
    with session_factory() as s:
        seed_names(s)
        foot = team_names(s, "football")
        hock = team_names(s, "hockey")
    assert {(r.pin_name, r.sk_name, r.how) for r in foot} == {
        ("Slovan Bratislava", "Slovan Bratislava", "rovnaký"),
        ("Spartak Trnava", "Spartak Trnava", "rovnaký"),
    }
    by_pin = {r.pin_name: r for r in hock}
    assert by_pin["Severstal Cherepovets"].sk_name == "Čerepovec"
    assert by_pin["Severstal Cherepovets"].how == "alias"
    assert by_pin["Ak Bars Kazan"].how == "rovnaký"
    assert by_pin["Ak Bars Kazan"].bookmaker == "Niké"


def test_names_swapped(session_factory):
    with session_factory() as s:
        put(s, PINNACLE, [ev("p1", FOOT, "Slovan Bratislava", "Spartak Trnava")], NOW)
        ensure_canonical_events(s, now=NOW)
        ensure_bookmaker(s, NIKE_SK, "Niké")
        put(s, NIKE_SK, [ev("n1", FOOT, "Trnava SP", "Bratislava SL")], NOW)
        confirm_match(s, be(s, "n1").id, be(s, "p1").event_id, swapped=True)
        rows = {r.pin_name: r.sk_name for r in team_names(s, "football")}
    assert rows == {"Spartak Trnava": "Trnava SP", "Slovan Bratislava": "Bratislava SL"}


def test_names_dedup_and_excludes_unpaired(session_factory):
    with session_factory() as s:
        seed_names(s)
        put(s, NIKE_SK, [
            ev("n3", FOOT, "Slovan Bratislava", "Spartak Trnava"),
            ev("n4", FOOT, "Pending A", "Pending B"),
            ev("n5", FOOT, "Unm A", "Unm B"),
            ev("n6", FOOT, "Rej A", "Rej B"),
        ], NOW)
        ev_id = be(s, "p1").event_id
        be(s, "n3").match_status, be(s, "n3").event_id = "auto", ev_id
        for ext, st in (("n4", "pending"), ("n5", "unmatched"), ("n6", "rejected")):
            row = be(s, ext)
            row.match_status = st
            row.event_id = ev_id if st != "unmatched" else None
        s.commit()
        rows = team_names(s, "football")
    assert len(rows) == 2


def test_names_search(session_factory):
    with session_factory() as s:
        seed_names(s)
        rows = team_names(s, "hockey", q="CHEREP")
        assert [r.sk_name for r in rows] == ["Čerepovec"]
        assert len(team_names(s, "hockey")) == 2


def test_names_search_diacritic_insensitive(session_factory):
    with session_factory() as s:
        seed_names(s)
        rows = team_names(s, "hockey", q="cerepovec")
        assert [r.sk_name for r in rows] == ["Čerepovec"]


def test_names_page(client, session_factory):
    with session_factory() as s:
        seed_names(s)
    r = client.get("/names?sport=hockey")
    assert r.status_code == 200
    # index only: groups with counts, no team table until a group or search is chosen
    assert "Medzinárodné / ostatné" in r.text and "Severstal Cherepovets" not in r.text
    assert "<script" not in r.text and 'http-equiv="refresh"' not in r.text
    r = client.get("/names?sport=hockey&c=Medzin%C3%A1rodn%C3%A9%20/%20ostatn%C3%A9")
    assert "Severstal Cherepovets" in r.text and "Čerepovec" in r.text
    assert "<th>Niké</th>" in r.text
    r = client.get("/names?sport=hockey&q=cerep")
    assert "Čerepovec" in r.text and "Nájdené: 1" in r.text and "Ak Bars Kazan" not in r.text
    assert "Spartak Trnava" in client.get("/names?sport=bogus&q=trnava").text


def _add_fortuna(s, home, away, ext="f1"):
    ensure_bookmaker(s, FORTUNA_SK, "Fortuna")
    put(s, FORTUNA_SK, [ev(ext, FOOT, home, away)], NOW)
    f = be(s, ext)
    f.match_status, f.event_id = "manual", be(s, "p1").event_id
    s.commit()


def test_names_view_one_row_per_team_column_per_bookmaker(session_factory):
    with session_factory() as s:
        seed_names(s)
        _add_fortuna(s, "Slovan BA", "Spartak Trnava")
        v = names_view(s, "football", group=OTHER)
    assert v.bookmakers == ["Niké", "Fortuna"]  # creation order, not alphabetical
    assert v.groups == [(OTHER, 2)]
    by_pin = {t.pin_name: t for t in v.rows}
    assert len(v.rows) == 2
    slovan = by_pin["Slovan Bratislava"].sk
    assert [n.name for n in slovan["Niké"]] == ["Slovan Bratislava"]
    assert [(n.name, n.how) for n in slovan["Fortuna"]] == [("Slovan BA", "podobnosť")]


def test_names_view_several_names_in_one_cell(session_factory):
    with session_factory() as s:
        seed_names(s)
        put(s, NIKE_SK, [ev("n3", FOOT, "Slovan", "Spartak Trnava")], NOW)
        n3 = be(s, "n3")
        n3.match_status, n3.event_id = "manual", be(s, "p1").event_id
        s.commit()
        v = names_view(s, "football", group=OTHER)
    slovan = next(t for t in v.rows if t.pin_name == "Slovan Bratislava")
    assert sorted(n.name for n in slovan.sk["Niké"]) == ["Slovan", "Slovan Bratislava"]


def test_names_view_search_any_bookmaker_name_returns_whole_row(session_factory):
    with session_factory() as s:
        seed_names(s)
        _add_fortuna(s, "Slovan BA", "Spartak Trnava")
        v = names_view(s, "football", q="slovan ba")
        assert [t.pin_name for t in v.rows] == ["Slovan Bratislava"]
        assert set(v.rows[0].sk) == {"Niké", "Fortuna"}
        assert names_view(s, "football").rows == []  # no search, no group: index only
        assert names_view(s, "football", group="Nowhere").rows == []


def test_tennis_tour():
    assert tennis_tour("ATP Challenger Trnava - R1") == "Challenger"
    assert tennis_tour("ATP Paris - QF") == "ATP"
    assert tennis_tour("WTA Linz - R1") == "WTA"
    assert tennis_tour("ITF Men Monastir 2 - R16") == "ITF muži"
    assert tennis_tour("ITF Women Lima - R1") == "ITF ženy"
    assert tennis_tour("Davis Cup") == "Ostatné"
