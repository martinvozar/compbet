from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from compbet.db.models import NIKE_SK, PINNACLE, BookmakerEvent, Event, Team, TeamAlias
from compbet.domain import ScrapedEvent, Sport
from compbet.matching.matcher import (
    _todo_query,
    candidates,
    confirm_match,
    ensure_canonical_events,
    match_unmatched,
    reject_match,
    score_candidate,
)
from compbet.storage import persist_snapshot

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
START = NOW + timedelta(days=1)


def ev(ext, home, away, start=START, sport=Sport.FOOTBALL, league="L"):
    return ScrapedEvent(ext, sport, league, home, away, start, (), "u")


def put(session, code, events, minute=0):
    t = NOW + timedelta(minutes=minute)
    persist_snapshot(session, code, events, started_at=t, finished_at=t)


def be(session, ext):
    return session.scalars(
        select(BookmakerEvent).where(BookmakerEvent.external_id == ext)
    ).one()


def setup(session, pin, nike):
    put(session, PINNACLE, pin)
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, nike, 1)


def test_canonical_event_created_from_pinnacle(session):
    put(session, PINNACLE, [ev("p1", "Slovan Bratislava", "Spartak Trnava")])
    assert ensure_canonical_events(session, NOW) == 1
    b = be(session, "p1")
    assert b.match_status == "auto" and b.match_confidence == 1.0
    e = session.get(Event, b.event_id)
    assert e.start_time == START and e.league == "L"
    assert {t.name for t in session.scalars(select(Team))} == {
        "Slovan Bratislava", "Spartak Trnava",
    }
    assert ensure_canonical_events(session, NOW) == 0


def test_sync_skips_old_events(session):
    put(session, PINNACLE, [ev("p1", "A Team", "B Team")])
    ensure_canonical_events(session, NOW)
    put(session, PINNACLE, [ev("p1", "A Team", "B Team", start=START + timedelta(hours=1))], 5)
    ensure_canonical_events(session, now=START + timedelta(days=3))
    assert session.scalars(select(Event)).one().start_time == START


def test_pinnacle_start_change_updates_event_no_duplicate(session):
    put(session, PINNACLE, [ev("p1", "A Team", "B Team")])
    ensure_canonical_events(session, NOW)
    new_start = START + timedelta(hours=2)
    put(session, PINNACLE, [ev("p1", "A Team", "B Team", start=new_start)], 5)
    assert ensure_canonical_events(session, NOW) == 0
    events = session.scalars(select(Event)).all()
    assert len(events) == 1 and events[0].start_time == new_start


def test_exact_names_auto_match(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
          [ev("n1", "ŠK Slovan Bratislava", "FC Spartak Trnava")])
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert (stats.auto, stats.pending, stats.unmatched) == (1, 0, 0)
    n, p = be(session, "n1"), be(session, "p1")
    assert n.match_status == "auto" and n.event_id == p.event_id
    assert n.match_confidence >= 0.9 and n.swapped is False
    assert session.scalars(select(TeamAlias)).all() == []  # auto never learns


def test_close_names_pending(session):
    setup(session, [ev("p1", "Spartak Trnava", "Slovan Bratislava")],
          [ev("n1", "Sp. Trnava", "Slovan Bratislava")])
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert (stats.auto, stats.pending) == (0, 1)
    n = be(session, "n1")
    assert n.match_status == "pending" and n.event_id == be(session, "p1").event_id
    # pending is re-scored each run and stays put while it is still the best candidate
    assert match_unmatched(session, NIKE_SK, NOW).pending == 1
    assert be(session, "n1").event_id == be(session, "p1").event_id


def test_different_sport_never_matched(session):
    setup(session, [ev("p1", "Slovan", "Trnava", sport=Sport.FOOTBALL)],
          [ev("n1", "Slovan", "Trnava", sport=Sport.HOCKEY)])
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert stats.unmatched == 1
    n = be(session, "n1")
    assert n.match_status == "unmatched" and n.event_id is None


def test_start_time_outside_tolerance_unmatched(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava", start=START + timedelta(minutes=30))])
    assert match_unmatched(session, NIKE_SK, NOW).unmatched == 1
    assert be(session, "n1").match_status == "unmatched"


def test_start_time_within_tolerance_matches(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava", start=START + timedelta(minutes=10))])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 1


def test_past_events_skipped(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava")])
    stats = match_unmatched(session, NIKE_SK, START + timedelta(minutes=1))
    assert (stats.auto, stats.pending, stats.unmatched) == (0, 0, 0)


def test_tennis_swapped_order(session):
    t = Sport.TENNIS
    setup(session, [ev("p1", "Ivan Petrov", "Karel Novak", sport=t)],
          [ev("n1", "Karel Novak", "Ivan Petrov", sport=t)])
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert stats.auto == 1
    n = be(session, "n1")
    assert n.swapped is True and n.event_id == be(session, "p1").event_id


def test_tennis_abbreviated_names_auto(session):
    t = Sport.TENNIS
    setup(session, [ev("p1", "Novak Djokovic", "Rafael Nadal", sport=t)],
          [ev("n1", "Djokovič N.", "Nadal R.", sport=t)])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 1


def test_tennis_wrong_initial_not_matched(session):
    t = Sport.TENNIS
    setup(session, [ev("p1", "Novak Djokovic", "Rafael Nadal", sport=t)],
          [ev("n1", "Djokovič M.", "Nadal R.", sport=t)])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 0


def test_tennis_doubles(session):
    t = Sport.TENNIS
    score, _ = score_candidate(
        "Jamji A./Shah K.S.", "Echeverria J./Lagutin P.",
        "Aamir Jamji/Karan Shah", "Juan Echeverria/Pavel Lagutin", t,
    )
    assert score >= 90


def test_real_fixture_style_names_football(session):
    # names as seen in Nike / Pinnacle fixtures
    setup(session, [ev("p1", "Newcastle United", "Manchester United")],
          [ev("n1", "Newcastle Utd.", "Manchester Utd.")])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 1


def test_real_fixture_style_names_hockey_not_confused(session):
    h = Sport.HOCKEY
    setup(session, [ev("p1", "HC Vitkovice", "Bili Tygri Liberec", sport=h),
                    ev("p2", "HC Barys", "Avtomobilist Yekaterinburg", sport=h)],
          [ev("n1", "Vitkovice", "Liberec", sport=h)])
    # shortened names, same time, no rival candidate: auto to the right event
    assert match_unmatched(session, NIKE_SK, NOW).auto == 1
    assert be(session, "n1").event_id == be(session, "p1").event_id


def test_confirm_learns_alias_next_event_auto(session):
    setup(session, [ev("p1", "Spartak Trnava", "Slovan Bratislava")],
          [ev("n1", "Sp. Trnava", "Slovan Bratislava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "pending"
    confirm_match(session, n.id, n.event_id)
    assert be(session, "n1").match_status == "manual"
    next_week = START + timedelta(days=7)
    put(session, PINNACLE, [ev("p2", "Spartak Trnava", "Slovan Bratislava", start=next_week)], 10)
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [ev("n2", "Sp. Trnava", "Slovan Bratislava", start=next_week)], 11)
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert stats.auto == 1
    assert be(session, "n2").match_confidence == 1.0
    assert be(session, "n2").event_id == be(session, "p2").event_id


def test_ambiguous_two_candidates_not_auto(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava"),
                    ev("p2", "Slovan Bratislav", "Spartak Trnava")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava")])
    # make both candidates score >= 90 and close
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert stats.auto == 0 and stats.pending == 1
    assert be(session, "n1").match_status == "pending"


def test_reject_stays_rejected(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    reject_match(session, n.id)
    assert match_unmatched(session, NIKE_SK, NOW).auto == 0
    n = be(session, "n1")
    assert n.match_status == "rejected" and n.event_id is None


def test_candidates_ranked(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava"),
                    ev("p2", "Dukla Praha", "Sparta Praha")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava")])
    n = be(session, "n1")
    res = candidates(session, n.id)
    assert res[0][0].id == be(session, "p1").event_id and res[0][1] >= 90
    assert len(res) == 2 and res[0][1] > res[1][1]


import pytest  # noqa: E402


@pytest.mark.parametrize(
    "pin,nike",
    [
        ("Manchester United", "Manchester United W"),
        ("Spartak Trnava", "Spartak Trnava B"),
        ("Real Madrid", "Real Madrid B"),
        ("Slovan Bratislava", "Slovan Bratislava U21"),
        ("Slovan Bratislava", "Slovan Bratislava ženy"),
        ("Slovan Bratislava", "Slovan Bratislava (W)"),
        ("Slovan Bratislava", "Slovan Bratislava II"),
        ("Slovan Bratislava", "Slovan Bratislava U19"),
    ],
)
def test_category_variants_never_auto(session, pin, nike):
    setup(session, [ev("p1", pin, "Other Club")], [ev("n1", nike, "Other Club")])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 0
    assert be(session, "n1").match_status != "auto"


def test_same_category_still_auto(session):
    setup(session, [ev("p1", "Slovan Bratislava W", "Spartak Trnava W")],
          [ev("n1", "ŠK Slovan Bratislava ženy", "Spartak Trnava (W)")])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 1


def test_confirm_then_reject_removes_aliases(session):
    setup(session, [ev("p1", "Spartak Trnava", "Slovan Bratislava")],
          [ev("n1", "Sp. Trnava", "Slovan Bratislava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    confirm_match(session, n.id, n.event_id)
    assert {a.alias for a in session.scalars(select(TeamAlias))} == {"Sp. Trnava"}
    reject_match(session, n.id)
    assert session.scalars(select(TeamAlias)).all() == []
    put(session, NIKE_SK, [ev("n2", "Sp. Trnava", "Slovan Bratislava")], 20)
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert stats.auto == 0 and stats.pending == 1


def test_confirm_sport_mismatch_raises(session):
    setup(session, [ev("p1", "Slovan", "Trnava", sport=Sport.HOCKEY)],
          [ev("n1", "Slovan", "Trnava", sport=Sport.FOOTBALL)])
    n, p = be(session, "n1"), be(session, "p1")
    with pytest.raises(ValueError):
        confirm_match(session, n.id, p.event_id)


def test_nike_youth_number_matches_pinnacle_u_category(session):
    setup(session, [ev("p1", "Lecce U20", "Cremonese U19")],
          [ev("n1", "Lecce 20", "Cremonese 19")])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 1


def test_nike_youth_number_does_not_match_senior_team(session):
    setup(session, [ev("p1", "Lecce", "Cremonese")], [ev("n1", "Lecce 20", "Cremonese 19")])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 0


def test_reject_back_to_pending_unpairs_and_rematches(session):
    setup(session, [ev("p1", "Spartak Trnava", "Slovan Bratislava")],
          [ev("n1", "Sp. Trnava", "Slovan Bratislava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    confirm_match(session, n.id, n.event_id)
    reject_match(session, n.id, back_to_pending=True)
    n = be(session, "n1")
    assert n.match_status == "pending" and n.event_id is None
    assert n.match_confidence is None and n.swapped is False
    assert session.scalars(select(TeamAlias)).all() == []


H = Sport.HOCKEY


# NB: "HC" is a stop token in normalize, so "HC X" scores 100 vs "X" but is not an exact name.
def _learn_cerepovec(session):
    put(session, PINNACLE, [ev("p0", "Severstal Cherepovets", "Ak Bars Kazan", sport=H)])
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [ev("n0", "Čerepovec", "Ak Bars Kazan", sport=H)], 1)
    n0 = be(session, "n0")
    n0.match_status = "pending"
    n0.event_id = be(session, "p0").event_id
    session.commit()
    confirm_match(session, n0.id, n0.event_id)


def test_one_known_side_auto(session):
    _learn_cerepovec(session)
    week = START + timedelta(days=7)
    put(session, PINNACLE, [ev("p1", "Severstal Cherepovets", "Metallurg Magnitogorsk",
                               start=week, sport=H)], 2)
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [ev("n1", "Čerepovec", "HC Metallurg Magnitogorsk", start=week, sport=H)], 3)
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "auto" and n.event_id == be(session, "p1").event_id


def test_one_known_side_other_fuzzy_pending(session):
    _learn_cerepovec(session)
    week = START + timedelta(days=7)
    put(session, PINNACLE, [ev("p1", "Severstal Cherepovets", "Metallurg Magnitogorsk",
                               start=week, sport=H)], 2)
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [ev("n1", "Čerepovec", "Metallurg Magnit.", start=week, sport=H)], 3)
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "pending" and 0.70 <= n.match_confidence < 0.90


def test_known_side_category_still_capped(session):
    _learn_cerepovec(session)
    week = START + timedelta(days=7)
    put(session, PINNACLE, [ev("p1", "Severstal Cherepovets", "Metallurg Magnitogorsk",
                               start=week, sport=H)], 2)
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [ev("n1", "Čerepovec", "Metallurg Magnitogorsk W",
                              start=week, sport=H)], 3)
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status != "auto" and (n.match_confidence or 0) <= 0.75
    assert n.match_status == "pending"


def test_alias_on_wrong_side_not_used(session):
    _learn_cerepovec(session)
    week = START + timedelta(days=7)
    put(session, PINNACLE, [ev("p1", "Ak Bars Kazan", "Severstal Cherepovets",
                               start=week, sport=H)], 2)
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [ev("n1", "Čerepovec", "Ak Bars Kazan", start=week, sport=H)], 3)
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status != "auto"


def test_pending_rescored_to_auto_after_confirm(session):
    put(session, PINNACLE, [
        ev("p1", "Severstal Cherepovets", "Ak Bars Kazan", sport=H),
        ev("p2", "Severstal Cherepovets", "Metallurg Magnitogorsk",
           start=START + timedelta(hours=3), sport=H),
    ])
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [
        ev("n1", "Čerepovec", "Ak Bars Kazan", sport=H),
        ev("n2", "Čerepovec", "HC Metallurg Magnitogorsk",
           start=START + timedelta(hours=3), sport=H),
    ], 1)
    # pair both as pending (as a previous run with weaker rules would have done)
    for n, p in (("n1", "p1"), ("n2", "p2")):
        b = be(session, n)
        b.match_status, b.event_id, b.match_confidence = "pending", be(session, p).event_id, 0.8
    session.commit()
    confirm_match(session, be(session, "n1").id, be(session, "n1").event_id)
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n2").match_status == "auto" and stats.auto == 1


def _pending_row(session):
    setup(session, [ev("p1", "Metallurg Magnitogorsk", "Ak Bars Kazan", sport=H)],
          [ev("n1", "Metallurg Magnitogorsk W", "Ak Bars Kazan", sport=H)])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status == "pending"


def test_pending_dropped_to_unmatched(session):
    _pending_row(session)
    put(session, PINNACLE, [ev("p1", "Metallurg Magnitogorsk", "Ak Bars Kazan",
                               start=START + timedelta(hours=2), sport=H)], 5)
    ensure_canonical_events(session, NOW)
    stats = match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "unmatched" and n.event_id is None
    assert n.match_confidence is None and n.swapped is False
    assert stats.unmatched == 1


def test_pending_candidate_updated(session):
    _pending_row(session)
    put(session, PINNACLE, [ev("p2", "Metallurg Magnitogorsk W", "Ak Bars Kazan", sport=H)], 5)
    ensure_canonical_events(session, NOW)
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "auto" and n.event_id == be(session, "p2").event_id


def test_past_pending_untouched(session):
    _pending_row(session)
    n = be(session, "n1")
    old_event = n.event_id
    n.start_time = NOW - timedelta(hours=1)
    session.commit()
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "pending" and n.event_id == old_event


def test_rejected_and_manual_untouched(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava"),
                    ev("p2", "Sparta Praha", "Slavia Praha")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava"),
           ev("n2", "Sparta Praha", "Slavia Praha")])
    n1, n2 = be(session, "n1"), be(session, "n2")
    reject_match(session, n1.id)
    confirm_match(session, n2.id, be(session, "p2").event_id)
    manual_event = n2.event_id
    match_unmatched(session, NIKE_SK, NOW)
    n1, n2 = be(session, "n1"), be(session, "n2")
    assert n1.match_status == "rejected" and n1.event_id is None
    assert n2.match_status == "manual" and n2.event_id == manual_event


def test_user_unpaired_pending_stays_untouched(session):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "auto"
    reject_match(session, n.id, back_to_pending=True)
    stats = match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "pending" and n.event_id is None
    assert stats.auto == 0
    assert candidates(session, n.id)[0][1] == 100.0


def test_todo_query_locks_rows_on_postgres():
    from sqlalchemy.dialects import postgresql

    sql = str(_todo_query(1, NOW).compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in sql


def test_confirm_and_reject_read_row_with_lock(session, monkeypatch):
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava")],
          [ev("n1", "Slovan Bratislava", "Spartak Trnava")])
    n, p = be(session, "n1"), be(session, "p1")
    calls = []
    orig = session.get

    def spy(*a, **kw):
        calls.append((a[0], kw.get("with_for_update")))
        return orig(*a, **kw)

    monkeypatch.setattr(session, "get", spy)
    confirm_match(session, n.id, p.event_id)
    reject_match(session, n.id)
    assert (BookmakerEvent, True) in calls
    assert [c for c in calls if c[0] is BookmakerEvent and c[1] is not True] == []


def test_national_team_auto(session):
    setup(session, [ev("p1", "Slovenia", "Netherlands")],
          [ev("n1", "Slovinsko", "Holandsko")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status == "auto"


def test_youth_national_team_not_auto(session):
    setup(session, [ev("p1", "Sweden", "Finland")],
          [ev("n1", "Švédsko 19", "Fínsko 19")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status != "auto"
    assert n.match_confidence is None or n.match_confidence <= 0.75


def test_reject_unpaired_row_keeps_aliases(session):
    setup(session, [ev("p1", "Spartak Trnava", "Slovan Bratislava")],
          [ev("n1", "Sp. Trnava", "Slovan Bratislava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    confirm_match(session, n.id, n.event_id)
    put(session, NIKE_SK, [ev("n2", "Sp. Trnava", "Xyz")], 20)
    n2 = be(session, "n2")
    n2.match_status = "unmatched"
    n2.event_id = None
    session.commit()
    reject_match(session, n2.id)
    assert be(session, "n2").match_status == "rejected"
    assert {a.alias for a in session.scalars(select(TeamAlias))} == {"Sp. Trnava"}


def test_nike_women_not_auto_with_men(session):
    # Pinnacle marks women only in the league, Niké with "ž." on each team
    setup(session, [ev("p1", "Montenegro", "Moldova", league="International - Friendlies")],
          [ev("n1", "Čierna Hora ž.", "Moldavsko ž.", league="Medzištátny ženy")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status != "auto"
    assert n.match_confidence is None or n.match_confidence <= 0.75


def test_nike_women_auto_with_pinnacle_women_league(session):
    setup(session, [ev("p1", "Valerenga", "Lillehammer IK", league="Norway - Eliteserien Women")],
          [ev("n1", "Valerenga ž.", "Lillehammer IK ž.", league="Nórsko ženy")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status == "auto"


def test_alias_does_not_override_category(session):
    # the women's team learned an alias to Pinnacle's shared team row; a men's match must not auto-pair
    setup(session, [ev("p1", "Valerenga", "Lillehammer IK", league="Norway - Eliteserien Women")],
          [ev("n1", "Valerenga ž.", "Lillehammer ž.", league="Nórsko ženy")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    confirm_match(session, n.id, be(session, "p1").event_id)
    week = START + timedelta(days=7)
    put(session, PINNACLE, [ev("p2", "Valerenga", "Lillehammer IK", start=week, league="Norway - Eliteserien")], 5)
    ensure_canonical_events(session, NOW)
    put(session, NIKE_SK, [ev("n2", "Valerenga ž.", "Lillehammer ž.", start=week, league="Nórsko ženy")], 6)
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n2").match_status != "auto"


def test_youth_league_pairs_despite_unreliable_nike_ages(session):
    setup(session, [ev("p1", "AC Milan U20", "Como U20", league="Italy - Primavera Cup")],
          [ev("n1", "AC Milan 20", "Como 19", league="Taliansko Primavera pohár")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status == "auto"


def test_youth_league_without_team_age_on_pinnacle(session):
    setup(session, [ev("p1", "Portugal", "Turkiye", league="UEFA - U19 Euro Championship Women Qualifiers")],
          [ev("n1", "Portugalsko 19", "Turecko 19", league="Kvalifikácia ME 19 ženy sk. A4")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status == "auto"


def test_sheffield_wednesday_initial_not_women(session):
    setup(session, [ev("p1", "Oxford United", "Sheffield Wednesday")],
          [ev("n1", "Oxford Utd.", "Sheffield W.")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "auto" and n.match_confidence > 0.75


def test_tennis_initial_b_not_reserve(session):
    t = Sport.TENNIS
    setup(session, [ev("p1", "Briana Szabo", "Juliette Mazzoni", sport=t, league="ITF Women Heraklion - R1")],
          [ev("n1", "Szabo B.", "Mazzoni J.", sport=t, league="ITF ženy Heraklion")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status == "auto"


def test_candidates_bulk_equals_single(session):
    from compbet.matching.matcher import candidates_bulk
    setup(session, [ev("p1", "Slovan Bratislava", "Spartak Trnava"),
                    ev("p2", "Dukla Praha", "Sparta Praha", start=START + timedelta(hours=3)),
                    ev("p3", "Ivan Petrov", "Karel Novak", sport=Sport.TENNIS)],
          [ev("n1", "Slovan BA", "Spartak T."),
           ev("n2", "Dukla", "Sparta Praha", start=START + timedelta(hours=3)),
           ev("n3", "Novak K.", "Petrov I.", sport=Sport.TENNIS)])
    rows = [be(session, x) for x in ("n1", "n2", "n3")]
    bulk = candidates_bulk(session, rows, limit=3)
    for r in rows:
        single = candidates(session, r.id, limit=3)
        assert [(e.id, s, sw) for e, s, sw in bulk[r.id]] == [(e.id, s, sw) for e, s, sw in single]


@pytest.mark.parametrize(
    "pin, sk",
    [
        (("Leeds United", "Ipswich Town"), ("Leeds", "Ipswich")),
        (("Aldershot Town", "Forest Green Rovers"), ("Aldershot", "Forest Green")),
        (("Hampton and Richmond Borough", "Farnham Town"), ("Hampton Richmond", "Farnham Town")),
        (("Spartak Trnava", "Slovan Bratislava"), ("Trnava", "Slovan Bratislava")),
    ],
)
def test_shortened_names_auto(session, pin, sk):
    setup(session, [ev("p1", *pin)], [ev("n1", *sk)])
    assert match_unmatched(session, NIKE_SK, NOW).auto == 1
    assert be(session, "n1").event_id == be(session, "p1").event_id


@pytest.mark.parametrize(
    "pins, sk",
    [
        # a youth match at the same time could be what the SK bookmaker lists unmarked
        ([("Leeds United", "Ipswich Town"), ("Leeds United U21", "Ipswich Town U21")],
         ("Leeds", "Ipswich")),
        ([("Sheffield United", "Hull City"), ("Sheffield Wednesday", "Hull City")],
         ("Sheffield", "Hull")),
    ],
)
def test_shortened_names_pending_with_rival_candidate(session, pins, sk):
    setup(session, [ev(f"p{i}", *p) for i, p in enumerate(pins)], [ev("n1", *sk)])
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert (stats.auto, stats.pending) == (0, 1)


def test_shortened_wrong_initial_not_auto(session):
    setup(session, [ev("p1", "Sheffield Wednesday", "Hull City")],
          [ev("n1", "Sheffield U.", "Hull")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status != "auto"


def test_shortened_one_side_only_not_auto(session):
    # the other team does not hold: different club
    setup(session, [ev("p1", "Leeds United", "Ipswich Town")], [ev("n1", "Leeds", "Norwich")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status != "auto"


def test_shortened_short_words_not_auto(session):
    setup(session, [ev("p1", "AEK Larnaca", "Omonia Nicosia")], [ev("n1", "AEK", "Omonia")])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status != "auto"


def test_shortened_tennis_not_auto(session):
    t = Sport.TENNIS
    setup(session, [ev("p1", "Novak Djokovic", "Rafael Nadal", sport=t)],
          [ev("n1", "Djokovic", "Nadal", sport=t)])
    match_unmatched(session, NIKE_SK, NOW)
    assert be(session, "n1").match_status == "pending"
