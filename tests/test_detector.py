from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from sqlalchemy import select

from compbet.config import Settings
from compbet.db.models import NIKE_SK, PINNACLE, Alert, BookmakerEvent, ensure_bookmaker
from compbet.detector import (
    PinnacleMove,
    find_edges,
    record_new_alerts,
    sharp_move,
    sk_outcome,
    sk_unchanged_since,
)
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
from compbet.matching.matcher import ensure_canonical_events, match_unmatched
from compbet.storage import persist_snapshot

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
START = NOW + timedelta(hours=5)
SETTINGS = Settings(database_url="sqlite://")
ML = MarketKey(MarketType.MONEYLINE)
X12 = MarketKey(MarketType.ONE_X_TWO)


def q(market, *odds):
    outs = {
        3: (Outcome.HOME, Outcome.DRAW, Outcome.AWAY),
        2: (Outcome.HOME, Outcome.AWAY) if market.type != MarketType.TOTAL
        else (Outcome.OVER, Outcome.UNDER),
    }[len(odds)]
    return tuple(Quote(market, o, D(str(v))) for o, v in zip(outs, odds, strict=True))


def ev(ext, quotes, home="Slovan Bratislava", away="Spartak Trnava", start=START,
       sport=Sport.FOOTBALL):
    return ScrapedEvent(ext, sport, "L", home, away, start, quotes, f"https://sk/{ext}")


def put(session, code, events, at):
    persist_snapshot(session, code, events, started_at=at, finished_at=at)


def setup(session, pin_quotes, sk_quotes, *, pin_at=NOW - timedelta(seconds=10), start=START,
          sport=Sport.FOOTBALL, sk_home="Slovan Bratislava", sk_away="Spartak Trnava",
          pin_home="Slovan Bratislava", pin_away="Spartak Trnava",
          sk_at=NOW - timedelta(seconds=5)):
    put(session, PINNACLE, [ev("p1", pin_quotes, pin_home, pin_away, start, sport)], pin_at)
    ensure_canonical_events(session, now=NOW)
    ensure_bookmaker(session, NIKE_SK, "Niké")
    put(session, NIKE_SK, [ev("n1", sk_quotes, sk_home, sk_away, start, sport)], sk_at)
    match_unmatched(session, NIKE_SK, NOW)


PIN_1X2 = q(X12, 2.20, 3.40, 3.30)


def test_edge_found(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    edges = find_edges(session, NOW, SETTINGS)
    assert len(edges) == 1
    e = edges[0]
    assert e.outcome == Outcome.HOME and e.market == X12
    assert e.sk_odds == D("2.600") and e.bookmaker_name == "Niké"
    assert e.edge >= 0.03 and abs(e.edge - (float(e.sk_odds / e.fair_odds) - 1)) < 1e-9
    assert (e.home, e.away, e.league) == ("Slovan Bratislava", "Spartak Trnava", "L")
    assert e.sport == Sport.FOOTBALL and e.url == "https://sk/n1" and e.pinnacle_move is None


def test_below_threshold_ignored(session):
    setup(session, PIN_1X2, q(X12, 2.25, 3.40, 3.30))
    assert find_edges(session, NOW, SETTINGS) == []


def test_stale_pinnacle_no_edge(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30), pin_at=NOW - timedelta(seconds=120))
    assert find_edges(session, NOW, SETTINGS) == []


def test_stale_sk_no_edge(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    later = NOW + timedelta(seconds=100)
    put(session, PINNACLE, [ev("p1", PIN_1X2)], NOW + timedelta(seconds=95))  # Pinnacle fresh
    assert find_edges(session, later, SETTINGS) == []


def test_pinnacle_null_outcome_no_edge(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    # draw suspended at Pinnacle: later snapshot omits it
    pin_be = session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "p1")).one()
    assert pin_be.match_status == "auto"
    put(session, PINNACLE, [ev("p1", (
        Quote(X12, Outcome.HOME, D("2.20")), Quote(X12, Outcome.AWAY, D("3.30"))))],
        NOW - timedelta(seconds=2))
    assert find_edges(session, NOW, SETTINGS) == []


def test_pending_match_no_edge(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    sk = session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "n1")).one()
    sk.match_status = "pending"
    session.commit()
    assert find_edges(session, NOW, SETTINGS) == []


def test_started_event_no_edge(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    assert find_edges(session, START + timedelta(minutes=1), SETTINGS) == []


def test_different_total_lines_not_compared(session):
    setup(session, q(MarketKey(MarketType.TOTAL, D("2.5")), 1.90, 1.90),
          q(MarketKey(MarketType.TOTAL, D("3.5")), 2.50, 1.60))
    assert find_edges(session, NOW, SETTINGS) == []


def test_same_total_line_compared(session):
    m = MarketKey(MarketType.TOTAL, D("2.5"))
    setup(session, q(m, 1.90, 1.90), q(m, 2.10, 1.60))
    (e,) = find_edges(session, NOW, SETTINGS)
    assert e.market == m and e.outcome == Outcome.OVER


def test_swapped_maps_outcomes(session):
    setup(session, q(ML, 2.00, 1.85), q(ML, 1.50, 2.40), sport=Sport.TENNIS,
          pin_home="Alpha Player", pin_away="Beta Player",
          sk_home="Beta Player", sk_away="Alpha Player")
    sk = session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "n1")).one()
    assert sk.swapped and sk.match_status == "auto"
    (e,) = find_edges(session, NOW, SETTINGS)
    assert e.outcome == Outcome.HOME and e.sk_odds == D("2.400")


def test_pinnacle_move_reported(session):
    setup(session, q(X12, 2.40, 3.40, 3.30), q(X12, 2.60, 3.40, 3.30),
          pin_at=NOW - timedelta(minutes=10))
    five = NOW - timedelta(minutes=5)
    put(session, PINNACLE, [ev("p1", q(X12, 2.15, 3.40, 3.30))], five)
    put(session, PINNACLE, [ev("p1", q(X12, 2.15, 3.40, 3.30))], NOW - timedelta(seconds=10))
    (e,) = [x for x in find_edges(session, NOW, SETTINGS) if x.outcome == Outcome.HOME]
    assert e.pinnacle_move == PinnacleMove(D("2.400"), D("2.150"), five)


def test_old_pinnacle_move_not_reported(session):
    setup(session, q(X12, 2.40, 3.40, 3.30), q(X12, 2.90, 3.40, 3.30),
          pin_at=NOW - timedelta(minutes=40))
    put(session, PINNACLE, [ev("p1", q(X12, 2.15, 3.40, 3.30))], NOW - timedelta(minutes=30))
    put(session, PINNACLE, [ev("p1", q(X12, 2.15, 3.40, 3.30))], NOW - timedelta(seconds=10))
    (e,) = find_edges(session, NOW, SETTINGS)
    assert e.pinnacle_move is None


def test_dedupe_and_realert(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    edges = find_edges(session, NOW, SETTINGS)
    assert len(record_new_alerts(session, edges, NOW, 0.02)) == 1
    assert record_new_alerts(session, find_edges(session, NOW, SETTINGS), NOW, 0.02) == []
    put(session, NIKE_SK, [ev("n1", q(X12, 2.63, 3.40, 3.30))], NOW - timedelta(seconds=3))
    assert record_new_alerts(session, find_edges(session, NOW, SETTINGS), NOW, 0.02) == []
    put(session, NIKE_SK, [ev("n1", q(X12, 2.68, 3.40, 3.30))], NOW - timedelta(seconds=2))
    out = record_new_alerts(session, find_edges(session, NOW, SETTINGS), NOW, 0.02)
    assert len(out) == 1 and out[0][1].id is not None
    assert len(session.scalars(select(Alert)).all()) == 2


def test_newest_pinnacle_event_wins(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    p1 = session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "p1")).one()
    put(session, PINNACLE, [ev("p2", q(X12, 2.60, 3.40, 3.30))], NOW - timedelta(seconds=60))
    p2 = session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "p2")).one()
    p2.event_id, p2.match_status = p1.event_id, "auto"
    session.commit()
    assert p2.id > p1.id and p2.last_seen_at < p1.last_seen_at
    (e,) = find_edges(session, NOW, SETTINGS)  # uses p1 (newest), not higher-id p2
    assert e.outcome == Outcome.HOME


def test_edge_exactly_at_threshold_alerts(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    value = find_edges(session, NOW, SETTINGS)[0].edge
    tight = Settings(database_url="sqlite://", edge_threshold=value + 1e-12)
    assert len(find_edges(session, NOW, tight)) == 1


def test_longshot_alerts_with_proportional_but_not_power(session):
    pin = q(X12, 1.25, 6.00, 11.00)
    sk = q(X12, 1.20, 5.00, 13.00)
    setup(session, pin, sk)
    prop = Settings(database_url="sqlite://", margin_method="proportional", max_overround=0.5)
    pwr = Settings(database_url="sqlite://", margin_method="power", max_overround=0.5)
    assert [e.outcome for e in find_edges(session, NOW, prop)] == [Outcome.AWAY]
    assert find_edges(session, NOW, pwr) == []


def test_overround_guard_skips_market(session):
    # overround ~ 10 %: 1/1.82 * 2 = 1.0989
    setup(session, q(ML, 1.82, 1.82), q(ML, 2.20, 1.50))
    assert find_edges(session, NOW, SETTINGS) == []
    loose = Settings(database_url="sqlite://", max_overround=0.2)
    assert len(find_edges(session, NOW, loose)) == 1


# --- sharp Pinnacle move, relaxed margin, high-odds rule, muted alerts ---

MIN = timedelta(minutes=1)
SEC = timedelta(seconds=1)
PIN_BEFORE = q(X12, 1.149, 8.86, 12.41)  # margin 6.4 %
PIN_AFTER = q(X12, 1.13, 7.53, 9.94)  # margin 11.8 %
SK_TREFFERS = q(X12, 1.10, 8.80, 18.00)


def pin_be(session):
    return session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "p1")).one()


def sk_be(session):
    return session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == "n1")).one()


def treffers(session, sk_quotes=SK_TREFFERS, pin_after=PIN_AFTER):
    """Pinnacle drops at NOW-1 min; Niké last changed NOW-20 min, re-seen at NOW-5 s (R1)."""
    setup(session, PIN_BEFORE, sk_quotes, pin_at=NOW - 14 * MIN, sk_at=NOW - 20 * MIN)
    put(session, NIKE_SK, [ev("n1", sk_quotes)], NOW - 5 * SEC)
    put(session, PINNACLE, [ev("p1", pin_after)], NOW - MIN)


def test_sk_outcome_swaps_only_home_away():
    assert sk_outcome(Outcome.HOME, True) == Outcome.AWAY
    assert sk_outcome(Outcome.AWAY, True) == Outcome.HOME
    assert sk_outcome(Outcome.DRAW, True) == Outcome.DRAW
    assert sk_outcome(Outcome.HOME, False) == Outcome.HOME


def test_sharp_move_detected(session):
    setup(session, PIN_BEFORE, SK_TREFFERS, pin_at=NOW - 14 * MIN)
    put(session, PINNACLE, [ev("p1", q(X12, 1.149, 8.86, 9.94))], NOW - 2 * MIN)
    move = sharp_move(session, pin_be(session).id, X12, Outcome.AWAY, NOW, SETTINGS)
    assert move == PinnacleMove(D("12.410"), D("9.940"), NOW - 2 * MIN)
    assert sharp_move(session, pin_be(session).id, X12, Outcome.HOME, NOW, SETTINGS) is None


def test_sharp_move_reference_is_window_max(session):
    setup(session, q(ML, 1.50, 2.00), q(ML, 1.50, 2.00), pin_at=NOW - 30 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 1.50, 2.10))], NOW - 10 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 1.50, 2.05))], NOW - 6 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 1.50, 1.90))], NOW - 2 * MIN)
    move = sharp_move(session, pin_be(session).id, ML, Outcome.AWAY, NOW, SETTINGS)
    assert move == PinnacleMove(D("2.100"), D("1.900"), NOW - 6 * MIN)


def test_sharp_move_pre_window_reference(session):
    setup(session, q(ML, 1.50, 2.20), q(ML, 1.50, 2.00), pin_at=NOW - 30 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 1.50, 2.00))], NOW - 5 * MIN)
    move = sharp_move(session, pin_be(session).id, ML, Outcome.AWAY, NOW, SETTINGS)
    assert move == PinnacleMove(D("2.200"), D("2.000"), NOW - 5 * MIN)


def test_sharp_move_below_drop_ignored(session):
    setup(session, q(ML, 1.80, 2.00), q(ML, 1.80, 2.00), pin_at=NOW - 10 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 1.80, 1.92))], NOW - 2 * MIN)
    assert sharp_move(session, pin_be(session).id, ML, Outcome.AWAY, NOW, SETTINGS) is None


def test_sharp_move_outside_window_ignored(session):
    setup(session, q(ML, 1.80, 2.00), q(ML, 1.80, 2.00), pin_at=NOW - 30 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 1.80, 1.80))], NOW - 20 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 1.80, 1.80))], NOW - 10 * SEC)
    assert sharp_move(session, pin_be(session).id, ML, Outcome.AWAY, NOW, SETTINGS) is None


def test_sk_unchanged_since(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30), sk_at=NOW - 20 * MIN)
    put(session, NIKE_SK, [ev("n1", q(X12, 2.60, 3.40, 3.40))], NOW - 30 * SEC)
    be_id = sk_be(session).id
    assert sk_unchanged_since(session, be_id, X12, Outcome.HOME, NOW - 10 * MIN)
    assert not sk_unchanged_since(session, be_id, X12, Outcome.AWAY, NOW - 10 * MIN)
    assert sk_unchanged_since(session, be_id, X12, Outcome.AWAY, NOW - 30 * SEC)


def test_relaxed_overround_with_sharp_move(session):
    treffers(session)
    (e,) = find_edges(session, NOW, SETTINGS)
    assert e.outcome == Outcome.AWAY and e.sk_odds == D("18.000")
    assert e.sharp == PinnacleMove(D("12.410"), D("9.940"), NOW - MIN)
    assert e.muted is False
    assert abs(e.pin_overround - 0.118) < 1e-3


def test_high_overround_without_move_skipped(session):
    setup(session, PIN_AFTER, SK_TREFFERS)
    assert find_edges(session, NOW, SETTINGS) == []


def test_sharp_ignored_when_sk_moved_after(session):
    treffers(session)
    # ruling R3: 18.00 -> 18.50 (still an edge), changed after the Pinnacle move
    put(session, NIKE_SK, [ev("n1", q(X12, 1.10, 8.80, 18.50))], NOW - 30 * SEC)
    assert find_edges(session, NOW, SETTINGS) == []


def test_overround_above_move_limit_skipped(session):
    sk = q(X12, 1.10, 8.80, 22.00)
    treffers(session, sk_quotes=sk, pin_after=q(X12, 1.10, 7.53, 9.94))  # margin 14.2 %
    assert find_edges(session, NOW, SETTINGS) == []
    loose = Settings(database_url="sqlite://", max_overround_move=0.2)
    (e,) = find_edges(session, NOW, loose)
    assert e.outcome == Outcome.AWAY and e.sharp is not None


def test_pin_overround_set_on_normal_edge(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    (e,) = find_edges(session, NOW, SETTINGS)
    assert abs(e.pin_overround - (1 / 2.2 + 1 / 3.4 + 1 / 3.3 - 1)) < 1e-9
    assert e.sharp is None and e.muted is False


def test_high_odds_small_edge_muted(session):
    setup(session, PIN_BEFORE, SK_TREFFERS)
    (e,) = find_edges(session, NOW, SETTINGS)
    assert e.outcome == Outcome.AWAY and 0.05 < e.edge < 0.10
    assert e.muted is True


def test_high_odds_big_edge_loud(session):
    setup(session, PIN_BEFORE, q(X12, 1.10, 8.80, 19.50))
    (e,) = find_edges(session, NOW, SETTINGS)
    assert e.outcome == Outcome.AWAY and e.edge >= 0.10
    assert e.muted is False


def test_odds_at_cutoff_not_high(session):
    setup(session, q(ML, 1.10, 7.15), q(ML, 1.05, 10.00))
    (e,) = find_edges(session, NOW, SETTINGS)
    assert e.sk_odds == D("10.000") and 0.03 < e.edge < 0.05
    assert e.muted is False


def _swapped_move(session, sk_change):
    # Niké lists the players reversed: its HOME is canonical AWAY
    names = ("Beta Player", "Alpha Player")
    setup(session, q(ML, 1.50, 2.80), q(ML, 3.20, 1.30), pin_at=NOW - 14 * MIN,
          sk_at=NOW - 20 * MIN, sport=Sport.TENNIS, pin_home="Alpha Player",
          pin_away="Beta Player", sk_home=names[0], sk_away=names[1])
    assert sk_be(session).swapped
    for at in (NOW - 30 * SEC, NOW - 5 * SEC):
        put(session, NIKE_SK, [ev("n1", sk_change, *names, sport=Sport.TENNIS)], at)
    # Pinnacle away 2.80 -> 2.50 at NOW-1 min, margin 11.4 %
    put(session, PINNACLE, [ev("p1", q(ML, 1.40, 2.50), "Alpha Player", "Beta Player",
                               sport=Sport.TENNIS)], NOW - MIN)
    return find_edges(session, NOW, SETTINGS)


def test_swapped_pair_uses_sk_outcome_for_move_check(session):
    # Niké changed its HOME (= canonical AWAY) after the Pinnacle move -> sharp discarded
    assert _swapped_move(session, q(ML, 3.25, 1.30)) == []


def test_swapped_pair_other_side_change_keeps_sharp(session):
    # Niké changed only its AWAY (= canonical HOME) -> canonical AWAY keeps its sharp move
    (e,) = _swapped_move(session, q(ML, 3.20, 1.29))
    assert e.outcome == Outcome.AWAY and e.sk_odds == D("3.200") and e.sharp is not None


def test_muted_then_loud_realerts_without_step(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    (base,) = find_edges(session, NOW, SETTINGS)
    muted = replace(base, edge=0.058, muted=True, pin_overround=0.064)
    (first,) = record_new_alerts(session, [muted], NOW, 0.02)
    assert first[1].muted is True and abs(first[1].pin_overround - 0.064) < 1e-12
    out = record_new_alerts(session, [replace(base, edge=0.049, muted=False)], NOW, 0.02)
    assert len(out) == 1 and out[0][1].muted is False
    # loud after loud still respects the step
    assert record_new_alerts(session, [replace(base, edge=0.05)], NOW, 0.02) == []


def test_muted_repeat_respects_step(session):
    setup(session, PIN_1X2, q(X12, 2.60, 3.40, 3.30))
    (base,) = find_edges(session, NOW, SETTINGS)
    assert len(record_new_alerts(session, [replace(base, edge=0.058, muted=True)], NOW, 0.02)) == 1
    assert record_new_alerts(session, [replace(base, edge=0.060, muted=True)], NOW, 0.02) == []
    assert len(session.scalars(select(Alert)).all()) == 1
