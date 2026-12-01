from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from compbet.db.models import NIKE_SK, PINNACLE, BookmakerEvent, Event, Team, TeamAlias
from compbet.domain import ScrapedEvent, Sport
from compbet.matching.matcher import (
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
    ensure_canonical_events(session)
    put(session, NIKE_SK, nike, 1)


def test_canonical_event_created_from_pinnacle(session):
    put(session, PINNACLE, [ev("p1", "Slovan Bratislava", "Spartak Trnava")])
    assert ensure_canonical_events(session) == 1
    b = be(session, "p1")
    assert b.match_status == "auto" and b.match_confidence == 1.0
    e = session.get(Event, b.event_id)
    assert e.start_time == START and e.league == "L"
    assert {t.name for t in session.scalars(select(Team))} == {
        "Slovan Bratislava", "Spartak Trnava",
    }
    assert ensure_canonical_events(session) == 0


def test_sync_skips_old_events(session):
    put(session, PINNACLE, [ev("p1", "A Team", "B Team")])
    ensure_canonical_events(session)
    put(session, PINNACLE, [ev("p1", "A Team", "B Team", start=START + timedelta(hours=1))], 5)
    ensure_canonical_events(session, now=START + timedelta(days=3))
    assert session.scalars(select(Event)).one().start_time == START


def test_pinnacle_start_change_updates_event_no_duplicate(session):
    put(session, PINNACLE, [ev("p1", "A Team", "B Team")])
    ensure_canonical_events(session)
    new_start = START + timedelta(hours=2)
    put(session, PINNACLE, [ev("p1", "A Team", "B Team", start=new_start)], 5)
    assert ensure_canonical_events(session) == 0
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
          [ev("n1", "Trnava", "Slovan Bratislava")])
    stats = match_unmatched(session, NIKE_SK, NOW)
    assert (stats.auto, stats.pending) == (0, 1)
    n = be(session, "n1")
    assert n.match_status == "pending" and n.event_id == be(session, "p1").event_id
    # pending is not retried
    assert match_unmatched(session, NIKE_SK, NOW).pending == 0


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
    # subset names: never auto
    assert match_unmatched(session, NIKE_SK, NOW).auto == 0


def test_confirm_learns_alias_next_event_auto(session):
    setup(session, [ev("p1", "Spartak Trnava", "Slovan Bratislava")],
          [ev("n1", "Trnava", "Slovan Bratislava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    assert n.match_status == "pending"
    confirm_match(session, n.id, n.event_id)
    assert be(session, "n1").match_status == "manual"
    next_week = START + timedelta(days=7)
    put(session, PINNACLE, [ev("p2", "Spartak Trnava", "Slovan Bratislava", start=next_week)], 10)
    ensure_canonical_events(session)
    put(session, NIKE_SK, [ev("n2", "Trnava", "Slovan Bratislava", start=next_week)], 11)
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
          [ev("n1", "Trnava", "Slovan Bratislava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    confirm_match(session, n.id, n.event_id)
    assert {a.alias for a in session.scalars(select(TeamAlias))} == {"Trnava"}
    reject_match(session, n.id)
    assert session.scalars(select(TeamAlias)).all() == []
    put(session, NIKE_SK, [ev("n2", "Trnava", "Slovan Bratislava")], 20)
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
          [ev("n1", "Trnava", "Slovan Bratislava")])
    match_unmatched(session, NIKE_SK, NOW)
    n = be(session, "n1")
    confirm_match(session, n.id, n.event_id)
    reject_match(session, n.id, back_to_pending=True)
    n = be(session, "n1")
    assert n.match_status == "pending" and n.event_id is None
    assert n.match_confidence is None and n.swapped is False
    assert session.scalars(select(TeamAlias)).all() == []
