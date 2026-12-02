import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from compbet.collectors import nike
from compbet.collectors.base import CollectorError
from compbet.config import Settings
from compbet.db.models import (
    NIKE_SK,
    PINNACLE,
    Alert,
    AlertEval,
    BookmakerEvent,
    Event,
    Team,
    ensure_bookmaker,
)
from compbet.domain import MarketType, Sport
from compbet.evaluation import settle_results

FIX = Path(__file__).parent / "fixtures" / "nike"
START = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
SETTINGS = Settings(_env_file=None, database_url="sqlite://")
H = timedelta(hours=1)
MIN = timedelta(minutes=1)


def fixture_bets():
    bets = []
    for name in ("result_sport_events.json", "result_extended.json"):
        bets += json.loads((FIX / name).read_text(encoding="utf8"))["bets"]
    return bets


class Fetch:
    def __init__(self, bets=None, fail=()):
        self.bets = fixture_bets() if bets is None else bets
        self.fail = set(fail)
        self.calls = []

    async def __call__(self, ext, needed):
        self.calls.append((ext, set(needed)))
        if ext in self.fail:
            raise CollectorError("boom")
        return self.bets


@pytest.fixture(autouse=True)
def hockey_total(monkeypatch):
    monkeypatch.setitem(nike.RESULT_MARKETS, (Sport.HOCKEY, MarketType.TOTAL), "389")


def make_event(session, sport=Sport.HOCKEY, start=START):
    n = session.query(Team).count()
    home = Team(sport=sport.value, name=f"H{n}")
    away = Team(sport=sport.value, name=f"A{n}")
    session.add_all([home, away])
    session.flush()
    ev = Event(sport=sport.value, league="L", home_team_id=home.id, away_team_id=away.id,
               start_time=start)
    session.add(ev)
    session.flush()
    return ev


def make_be(session, ev, ext="1016365968", code=NIKE_SK, start=None):
    bm = ensure_bookmaker(session, code, code)
    be = BookmakerEvent(
        bookmaker_id=bm.id, external_id=ext, sport=ev.sport, league_raw="L", home_raw="h",
        away_raw="a", start_time=start or ev.start_time, url="", first_seen_at=START,
        last_seen_at=START, event_id=ev.id, match_status="auto",
    )
    session.add(be)
    session.flush()
    return be


def make_eval(session, be, market, line, outcome, sk_out=None, sk_odds="2.50", status="closed"):
    alert = Alert(
        bookmaker_event_id=be.id, event_id=be.event_id, market_type=market.value, line=line,
        outcome=outcome, sk_odds=D(sk_odds), fair_odds=D("2.0"), edge=0.2, created_at=START - H,
    )
    session.add(alert)
    session.flush()
    row = AlertEval(alert_id=alert.id, status=status, sk_outcome=sk_out or outcome,
                    closed_at=START + 10 * MIN)
    session.add(row)
    session.commit()
    return row


async def test_settle_win_loss_void(session):
    ev = make_event(session)
    be = make_be(session, ev)
    draw = make_eval(session, be, MarketType.ONE_X_TWO, None, "draw", sk_odds="3.40")
    ml = make_eval(session, be, MarketType.MONEYLINE, None, "away", sk_odds="2.10")
    tot = make_eval(session, be, MarketType.TOTAL, D("1.0"), "over", sk_odds="1.90")
    fetch = Fetch()
    now = START + 3 * H
    assert await settle_results(session, fetch, now, SETTINGS) == 3
    assert len(fetch.calls) == 1
    assert fetch.calls[0] == ("1016365968", {"363", "324", "389"})
    assert (draw.result, draw.profit) == ("win", pytest.approx(2.4))
    assert (ml.result, ml.profit) == ("loss", -1.0)
    assert (tot.result, tot.profit) == ("void", 0.0)
    assert draw.settled_at == now and draw.result_checked_at == now


async def test_settle_swapped_uses_frozen_sk_outcome(session):
    ev = make_event(session)
    be = make_be(session, ev)
    row = make_eval(session, be, MarketType.MONEYLINE, None, "away", sk_out="home")
    await settle_results(session, Fetch(), START + 3 * H, SETTINGS)
    assert row.result == "win"  # tip 49 -> Win


async def test_settle_waits_three_hours_and_retries_after_30min(session):
    ev = make_event(session)
    be = make_be(session, ev)
    row = make_eval(session, be, MarketType.MONEYLINE, None, "home")
    fetch = Fetch(bets=[])
    assert await settle_results(session, fetch, START + 2 * H, SETTINGS) == 0
    assert fetch.calls == []
    assert await settle_results(session, fetch, START + 3 * H, SETTINGS) == 0
    assert len(fetch.calls) == 1
    assert row.result_tries == 1 and row.result is None
    await settle_results(session, fetch, START + 3 * H + 10 * MIN, SETTINGS)
    assert len(fetch.calls) == 1
    await settle_results(session, fetch, START + 3 * H + 31 * MIN, SETTINGS)
    assert len(fetch.calls) == 2
    assert row.result_tries == 2


async def test_settle_gives_up_after_three_days(session):
    ev = make_event(session)
    be = make_be(session, ev)
    row = make_eval(session, be, MarketType.MONEYLINE, None, "home")
    fetch = Fetch()
    now = START + timedelta(days=3)
    assert await settle_results(session, fetch, now, SETTINGS) == 1
    assert fetch.calls == []
    assert row.result == "unknown" and row.profit is None and row.settled_at == now


async def test_settle_skips_unpaired_and_other_bookmakers(session):
    ev = make_event(session)
    be = make_be(session, ev)
    pin = make_be(session, ev, ext="p1", code=PINNACLE)
    unpaired = make_eval(session, be, MarketType.MONEYLINE, None, "home", status="unpaired")
    other = make_eval(session, pin, MarketType.MONEYLINE, None, "home")
    fetch = Fetch()
    assert await settle_results(session, fetch, START + 3 * H, SETTINGS) == 0
    assert fetch.calls == []
    assert unpaired.result is None and other.result is None


async def test_settle_network_error_recorded(session):
    ev1 = make_event(session, start=START)
    ev2 = make_event(session, start=START + MIN)
    be1 = make_be(session, ev1, ext="bad")
    be2 = make_be(session, ev2, ext="1016365968")
    r1 = make_eval(session, be1, MarketType.MONEYLINE, None, "home")
    r2 = make_eval(session, be2, MarketType.MONEYLINE, None, "home")
    fetch = Fetch(fail={"bad"})
    assert await settle_results(session, fetch, START + 4 * H, SETTINGS) == 1
    assert r1.result_tries == 1 and r1.result is None and r1.result_checked_at is not None
    assert r2.result == "win"


async def test_settle_uses_later_start(session):
    ev = make_event(session)
    be = make_be(session, ev, start=START + H)
    row = make_eval(session, be, MarketType.MONEYLINE, None, "home")
    fetch = Fetch()
    await settle_results(session, fetch, START + 3 * H, SETTINGS)
    assert fetch.calls == []
    await settle_results(session, fetch, START + 4 * H, SETTINGS)
    assert len(fetch.calls) == 1 and row.result == "win"


async def test_settle_unmapped_market_is_unknown(session):
    ev = make_event(session, sport=Sport.TENNIS)
    be = make_be(session, ev)
    row = make_eval(session, be, MarketType.ONE_X_TWO, None, "home")
    fetch = Fetch()
    now = START + 3 * H
    assert await settle_results(session, fetch, now, SETTINGS) == 1
    assert fetch.calls == []
    assert row.result == "unknown" and row.settled_at == now


async def test_settle_malformed_bet_counts_as_try(session):
    ev = make_event(session)
    be = make_be(session, ev)
    row = make_eval(session, be, MarketType.MONEYLINE, None, "home")
    bad = [{"marketId": "324", "bettingState": "FINISHED", "selectionGrid": []}]
    assert await settle_results(session, Fetch(bets=bad), START + 3 * H, SETTINGS) == 0
    assert row.result_tries == 1 and row.result is None


async def test_settle_unknown_win_state_warns(session, caplog):
    ev = make_event(session)
    be = make_be(session, ev)
    row = make_eval(session, be, MarketType.MONEYLINE, None, "home")
    bets = [{"marketId": "324", "bettingState": "FINISHED",
             "selectionGrid": [[{"tip": 49, "winState": "Weird"}]]}]
    with caplog.at_level("WARNING"):
        await settle_results(session, Fetch(bets=bets), START + 3 * H, SETTINGS)
    assert row.result == "unknown" and row.profit is None
    assert "Weird" in caplog.text


async def test_settle_fetch_runs_outside_transaction(session):
    ev = make_event(session)
    be = make_be(session, ev)
    make_eval(session, be, MarketType.MONEYLINE, None, "home")
    seen = []

    async def fetch(ext, needed):
        seen.append(session.in_transaction())
        return fixture_bets()

    await settle_results(session, fetch, START + 3 * H, SETTINGS)
    assert seen == [False]


async def test_settle_unexpected_error_still_records_try(session):
    ev1 = make_event(session, start=START)
    ev2 = make_event(session, start=START + MIN)
    be1 = make_be(session, ev1, ext="bad")
    be2 = make_be(session, ev2, ext="1016365968")
    r1 = make_eval(session, be1, MarketType.MONEYLINE, None, "home")
    r2 = make_eval(session, be2, MarketType.MONEYLINE, None, "home")
    now = START + 4 * H

    async def fetch(ext, needed):
        if ext == "bad":
            raise RuntimeError("boom")
        return fixture_bets()

    assert await settle_results(session, fetch, now, SETTINGS) == 1
    assert r1.result_tries == 1 and r1.result_checked_at == now and r1.result is None
    assert r2.result == "win"
