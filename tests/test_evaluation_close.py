import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import select

from compbet import evaluation
from compbet.config import Settings
from compbet.db.models import (
    NIKE_SK,
    PINNACLE,
    Alert,
    AlertEval,
    BookmakerEvent,
    Event,
    ensure_bookmaker,
)
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
from compbet.evaluation import (
    close_alerts,
    closing_value,
    fresh_at_start,
    pinnacle_fair_close,
    sk_first_move_at,
)
from compbet.fairodds import fair_odds
from compbet.matching.matcher import ensure_canonical_events, match_unmatched
from compbet.storage import persist_snapshot, record_failed_run

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)  # alert time
START = NOW + timedelta(hours=5)
SETTINGS = Settings(database_url="sqlite://")
ML = MarketKey(MarketType.MONEYLINE)
X12 = MarketKey(MarketType.ONE_X_TWO)
MIN = timedelta(minutes=1)


def q(market, *odds):
    outs = {
        3: (Outcome.HOME, Outcome.DRAW, Outcome.AWAY),
        2: (Outcome.HOME, Outcome.AWAY),
    }[len(odds)]
    return tuple(
        Quote(market, o, D(str(v))) for o, v in zip(outs, odds, strict=True) if v is not None
    )


def ev(ext, quotes, home="Slovan Bratislava", away="Spartak Trnava", sport=Sport.FOOTBALL):
    return ScrapedEvent(ext, sport, "L", home, away, START, quotes, f"https://sk/{ext}")


def put(session, code, events, at):
    persist_snapshot(session, code, events, started_at=at, finished_at=at)


def be_of(session, ext):
    return session.scalars(select(BookmakerEvent).where(BookmakerEvent.external_id == ext)).one()


def setup(session, pin_quotes, sk_quotes, *, sport=Sport.FOOTBALL,
          pin_home="Slovan Bratislava", pin_away="Spartak Trnava",
          sk_home="Slovan Bratislava", sk_away="Spartak Trnava"):
    put(session, PINNACLE, [ev("p1", pin_quotes, pin_home, pin_away, sport)],
        NOW - timedelta(seconds=10))
    ensure_canonical_events(session, now=NOW)
    ensure_bookmaker(session, NIKE_SK, "Niké")
    put(session, NIKE_SK, [ev("n1", sk_quotes, sk_home, sk_away, sport)],
        NOW - timedelta(seconds=5))
    match_unmatched(session, NIKE_SK, NOW)
    sk = be_of(session, "n1")
    assert sk.match_status == "auto" and sk.event_id is not None
    return sk


def make_alert(session, sk, market, outcome, sk_odds, fair):
    alert = Alert(
        bookmaker_event_id=sk.id, event_id=sk.event_id, market_type=market.type.value,
        line=market.line, outcome=outcome.value, sk_odds=D(sk_odds), fair_odds=D(fair),
        edge=float(D(sk_odds) / D(fair)) - 1, created_at=NOW,
    )
    session.add(alert)
    session.commit()
    return alert


def fair_home(*odds):
    return fair_odds([D(str(o)) for o in odds], SETTINGS.margin_method)[0]


# --- closing_value ---------------------------------------------------------------


def test_closing_value_last_before_start(session):
    put(session, NIKE_SK, [ev("n1", q(X12, 2.10, 3.40, 3.30))], START - 30 * MIN)
    put(session, NIKE_SK, [ev("n1", q(X12, 2.05, 3.40, 3.30))], START - 10 * MIN)
    put(session, NIKE_SK, [ev("n1", q(X12, 1.90, 3.40, 3.30))], START)  # after start - 1 min
    sk = be_of(session, "n1")
    assert closing_value(session, sk.id, X12, Outcome.HOME, START) == D("2.05")
    assert closing_value(session, sk.id, X12, Outcome.HOME, START - 40 * MIN) is None


def test_closing_value_null_fallback_within_60min(session):
    put(session, NIKE_SK, [ev("n1", q(X12, 2.05, 3.40, 3.30))], START - 50 * MIN)
    put(session, NIKE_SK, [ev("n1", q(X12, None, 3.40, 3.30))], START - 20 * MIN)  # home NULL
    put(session, NIKE_SK, [ev("n2", q(X12, 2.05, 3.40, 3.30))], START - 3 * 60 * MIN)
    put(session, NIKE_SK, [ev("n2", q(X12, None, 3.40, 3.30))], START - 2 * 60 * MIN)
    assert closing_value(session, be_of(session, "n1").id, X12, Outcome.HOME, START) == D("2.05")
    assert closing_value(session, be_of(session, "n2").id, X12, Outcome.HOME, START) is None


def test_closing_value_total_line_key(session):
    t25, t35 = MarketKey(MarketType.TOTAL, D("2.5")), MarketKey(MarketType.TOTAL, D("3.5"))
    quotes = (Quote(t25, Outcome.OVER, D("1.90")), Quote(t35, Outcome.OVER, D("2.80")))
    put(session, NIKE_SK, [ev("n1", quotes)], START - 30 * MIN)
    sk = be_of(session, "n1")
    assert closing_value(session, sk.id, t35, Outcome.OVER, START) == D("2.80")
    assert closing_value(session, sk.id, X12, Outcome.HOME, START) is None


# --- fresh_at_start --------------------------------------------------------------


def test_fresh_at_start(session):
    put(session, "a", [], START - 10 * MIN)
    put(session, "b", [], START - 40 * MIN)
    record_failed_run(session, "c", started_at=START - 6 * MIN, finished_at=START - 5 * MIN,
                      error="boom")
    ids = {code: ensure_bookmaker(session, code, code).id for code in ("a", "b", "c")}
    assert fresh_at_start(session, ids["a"], START) is True
    assert fresh_at_start(session, ids["b"], START) is False
    assert fresh_at_start(session, ids["c"], START) is False
    put(session, "b", [], START + 5 * MIN)  # inclusive upper bound
    assert fresh_at_start(session, ids["b"], START) is True


# --- pinnacle_fair_close ---------------------------------------------------------


def test_pinnacle_fair_close_needs_all_outcomes(session):
    put(session, PINNACLE, [ev("p1", q(X12, 2.15, 3.50, 3.40))], START - 20 * MIN)
    pin = be_of(session, "p1")
    got = pinnacle_fair_close(session, pin, X12, Outcome.HOME, START, "power")
    assert got == fair_home(2.15, 3.50, 3.40)
    # draw withdrawn 3 h before start: no fallback, no fair close
    put(session, PINNACLE, [ev("p2", q(X12, 2.15, 3.50, 3.40))], START - 4 * 60 * MIN)
    put(session, PINNACLE, [ev("p2", q(X12, 2.15, None, 3.40))], START - 3 * 60 * MIN)
    pin2 = be_of(session, "p2")
    assert pinnacle_fair_close(session, pin2, X12, Outcome.HOME, START, "power") is None


# --- sk_first_move_at ------------------------------------------------------------


def test_sk_first_move_ignores_bounce_and_last_minutes(session):
    put(session, NIKE_SK, [ev("n1", q(X12, 2.40, 3.40, 3.30)),
                           ev("n2", q(X12, 2.40, 3.40, 3.30))], NOW - 5 * MIN)
    put(session, NIKE_SK, [ev("n1", q(X12, None, 3.40, 3.30))], NOW + 3 * MIN)  # NULL
    put(session, NIKE_SK, [ev("n1", q(X12, 2.40, 3.40, 3.30))], NOW + 4 * MIN)  # back
    put(session, NIKE_SK, [ev("n1", q(X12, 2.30, 3.40, 3.30))], NOW + 10 * MIN)  # real
    put(session, NIKE_SK, [ev("n2", q(X12, 2.20, 3.40, 3.30))], START - 2 * MIN)  # too late
    n1, n2 = be_of(session, "n1"), be_of(session, "n2")
    assert sk_first_move_at(session, n1.id, X12, Outcome.HOME, NOW, START) == NOW + 10 * MIN
    assert sk_first_move_at(session, n2.id, X12, Outcome.HOME, NOW, START) is None


def test_sk_first_move_null_without_return_counts(session):
    put(session, NIKE_SK, [ev("n1", q(X12, 2.40, 3.40, 3.30)),
                           ev("n2", q(X12, 2.40, 3.40, 3.30))], NOW - 5 * MIN)
    put(session, NIKE_SK, [ev("n1", q(X12, None, 3.40, 3.30))], NOW + 3 * MIN)
    put(session, NIKE_SK, [ev("n1", q(X12, 2.40, 3.40, 3.30))], NOW + 6 * MIN)  # > BOUNCE
    put(session, NIKE_SK, [ev("n2", q(X12, None, 3.40, 3.30))], NOW + 3 * MIN)
    put(session, NIKE_SK, [ev("n2", q(X12, 2.25, 3.40, 3.30))], NOW + 4 * MIN)  # other odds
    n1, n2 = be_of(session, "n1"), be_of(session, "n2")
    assert sk_first_move_at(session, n1.id, X12, Outcome.HOME, NOW, START) == NOW + 3 * MIN
    assert sk_first_move_at(session, n2.id, X12, Outcome.HOME, NOW, START) == NOW + 3 * MIN


# --- close_alerts ----------------------------------------------------------------


def _x12_scenario(session, sk_close=2.15, pin_home_close=2.15):
    """Pinnacle and Niké at the alert, Niké drops home 2.40 -> 2.15, Pinnacle moves a little."""
    sk = setup(session, q(X12, 2.20, 3.40, 3.30), q(X12, 2.40, 3.40, 3.30))
    fair0 = fair_home(2.20, 3.40, 3.30).quantize(D("0.001"))
    alert = make_alert(session, sk, X12, Outcome.HOME, "2.40", str(fair0))
    put(session, NIKE_SK, [ev("n1", q(X12, sk_close, 3.40, 3.30))], NOW + 30 * MIN)
    put(session, PINNACLE, [ev("p1", q(X12, pin_home_close, 3.50, 3.40))], START - 20 * MIN)
    # fresh runs for both bookmakers (no changes)
    put(session, NIKE_SK, [ev("n1", q(X12, sk_close, 3.40, 3.30))], START - 10 * MIN)
    put(session, PINNACLE, [ev("p1", q(X12, pin_home_close, 3.50, 3.40))], START - 10 * MIN)
    return sk, alert, fair0


def test_close_alerts_computes_clv_and_verdict(session):
    sk, alert, fair0 = _x12_scenario(session)
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    row = session.get(AlertEval, alert.id)
    pin_close = fair_home(2.15, 3.50, 3.40).quantize(D("0.001"))
    assert row.status == "closed" and row.verdict == "nike"
    assert row.sk_close == D("2.15") and row.sk_outcome == "home"
    assert row.pin_fair_close == pin_close
    assert row.clv == pytest.approx(float(D("2.40") / pin_close) - 1)
    assert row.sk_first_move_at == NOW + 30 * MIN
    assert row.closed_at == START + 5 * MIN
    assert row.sk_move is not None and row.pin_move is not None and row.gap_close is not None


def test_close_alerts_waits_for_close_delay(session):
    _x12_scenario(session)
    assert close_alerts(session, START + 4 * MIN, SETTINGS) == 0
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    assert close_alerts(session, START + 6 * MIN, SETTINGS) == 0
    assert len(session.scalars(select(AlertEval)).all()) == 1


def test_close_delay_from_settings(session):
    _x12_scenario(session)
    custom = Settings(_env_file=None, database_url="sqlite://", eval_close_delay_minutes=10)
    assert close_alerts(session, START + 6 * MIN, custom) == 0
    assert close_alerts(session, START + 10 * MIN, custom) == 1


def test_verdict_thresholds_from_settings(session):
    # Niké share of the closed gap is ~0.80, Pinnacle ~0.20
    sk, alert, fair0 = _x12_scenario(session, sk_close=2.35, pin_home_close=2.26)
    strict = Settings(_env_file=None, database_url="sqlite://", verdict_share=0.9)
    assert close_alerts(session, START + 5 * MIN, strict) == 1
    assert session.get(AlertEval, alert.id).verdict == "both"


def test_same_scenario_gives_nike_with_default_settings(session):
    sk, alert, fair0 = _x12_scenario(session, sk_close=2.35, pin_home_close=2.26)
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    assert session.get(AlertEval, alert.id).verdict == "nike"


def test_close_alerts_swapped_uses_nike_side(session):
    sk = setup(session, q(ML, 2.00, 1.85), q(ML, 1.50, 2.40), sport=Sport.TENNIS,
               pin_home="Alpha Player", pin_away="Beta Player",
               sk_home="Beta Player", sk_away="Alpha Player")
    assert sk.swapped
    alert = make_alert(session, sk, ML, Outcome.HOME, "2.40", "2.050")
    put(session, NIKE_SK, [ev("n1", q(ML, 1.60, 2.20), "Beta Player", "Alpha Player",
                              Sport.TENNIS)], START - 10 * MIN)
    put(session, PINNACLE, [ev("p1", q(ML, 2.00, 1.85), "Alpha Player", "Beta Player",
                               Sport.TENNIS)], START - 10 * MIN)
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    row = session.get(AlertEval, alert.id)
    assert row.sk_outcome == "away" and row.sk_close == D("2.20")
    assert row.pin_fair_close == fair_home(2.00, 1.85).quantize(D("0.001"))


def test_close_alerts_unpaired(session):
    sk, alert, _ = _x12_scenario(session)
    event = session.get(Event, sk.event_id)
    other = Event(sport=event.sport, league=event.league, home_team_id=event.home_team_id,
                  away_team_id=event.away_team_id, start_time=event.start_time)
    session.add(other)
    session.flush()
    sk.event_id = other.id
    session.commit()
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    row = session.get(AlertEval, alert.id)
    assert row.status == "unpaired" and row.clv is None and row.sk_close is None
    assert row.sk_outcome is None and row.closed_at == START + 5 * MIN


def test_close_alerts_no_pinnacle_event(session):
    sk, alert, _ = _x12_scenario(session)
    pin = be_of(session, "p1")
    pin.match_status = "rejected"
    session.commit()
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    row = session.get(AlertEval, alert.id)
    assert row.status == "no_data" and row.clv is None and row.pin_fair_close is None
    assert row.sk_close == D("2.15") and row.sk_first_move_at == NOW + 30 * MIN


def test_close_alerts_stale_pinnacle_gives_none(session):
    sk = setup(session, q(X12, 2.20, 3.40, 3.30), q(X12, 2.40, 3.40, 3.30))
    fair0 = fair_home(2.20, 3.40, 3.30).quantize(D("0.001"))
    alert = make_alert(session, sk, X12, Outcome.HOME, "2.40", str(fair0))
    put(session, NIKE_SK, [ev("n1", q(X12, 2.15, 3.40, 3.30))], START - 10 * MIN)
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    row = session.get(AlertEval, alert.id)
    assert row.status == "closed" and row.clv is None and row.verdict is None
    assert row.pin_fair_close is None and row.sk_close == D("2.15")


def test_close_alerts_stale_nike_gives_no_sk_close(session):
    sk = setup(session, q(X12, 2.20, 3.40, 3.30), q(X12, 2.40, 3.40, 3.30))
    fair0 = fair_home(2.20, 3.40, 3.30).quantize(D("0.001"))
    alert = make_alert(session, sk, X12, Outcome.HOME, "2.40", str(fair0))
    put(session, PINNACLE, [ev("p1", q(X12, 2.15, 3.50, 3.40))], START - 10 * MIN)
    assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    row = session.get(AlertEval, alert.id)
    assert row.status == "closed" and row.sk_close is None and row.verdict is None
    assert row.clv is not None and row.sk_move is None


def test_close_alerts_skips_failing_alert(session, monkeypatch, caplog):
    sk, home_alert, fair0 = _x12_scenario(session)
    away_alert = make_alert(session, sk, X12, Outcome.AWAY, "3.60", "3.400")
    original = evaluation.sk_first_move_at

    def flaky(session, sk_be_id, market, sk_out, after, start, **kw):
        if sk_out == Outcome.HOME:
            raise RuntimeError("boom")
        return original(session, sk_be_id, market, sk_out, after, start, **kw)

    monkeypatch.setattr(evaluation, "sk_first_move_at", flaky)
    with caplog.at_level(logging.ERROR, logger="compbet.evaluation"):
        assert close_alerts(session, START + 5 * MIN, SETTINGS) == 1
    assert f"alert {home_alert.id}" in caplog.text
    assert session.get(AlertEval, home_alert.id) is None
    assert session.get(AlertEval, away_alert.id).status == "closed"
    monkeypatch.undo()
    assert close_alerts(session, START + 6 * MIN, SETTINGS) == 1  # retried next cycle
    assert session.get(AlertEval, home_alert.id).verdict == "nike"
