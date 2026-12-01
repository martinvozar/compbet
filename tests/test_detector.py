from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from sqlalchemy import select

from compbet.config import Settings
from compbet.db.models import NIKE_SK, PINNACLE, Alert, BookmakerEvent, ensure_bookmaker
from compbet.detector import PinnacleMove, find_edges, record_new_alerts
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
          pin_home="Slovan Bratislava", pin_away="Spartak Trnava"):
    put(session, PINNACLE, [ev("p1", pin_quotes, pin_home, pin_away, start, sport)], pin_at)
    ensure_canonical_events(session, now=NOW)
    ensure_bookmaker(session, NIKE_SK, "Niké")
    put(session, NIKE_SK, [ev("n1", sk_quotes, sk_home, sk_away, start, sport)],
        NOW - timedelta(seconds=5))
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
