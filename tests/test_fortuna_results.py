import asyncio
import copy
import json
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

from compbet.collectors.base import CollectorError
from compbet.collectors.fortuna import FortunaResultSource, settle_fortuna
from compbet.domain import MarketType, Outcome, Sport
from compbet.evaluation import PendingResult

FIX = Path(__file__).parent / "fixtures" / "fortuna"
PIT = "ufo:mtch:1y6-014"  # Pittsburgh Penguins - Columbus Blue Jackets 3:5
MYA = "ufo:mtch:1y6-07t"  # Mjanmarsko - Hong Kong 4:2
TOURNAMENTS = "/result/api/v1_0/sport/ufo:sprt:0w/tournaments"
NHL_FIXTURES = "/result/api/v1_0/tournament/ufo:tour:0w-00j/fixtures"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf8"))


def fixture_and_markets(name, fixture_id):
    payload = load(name)
    fixture = next(f for f in payload["fixtures"] if f["id"] == fixture_id)
    markets = [m for m in payload["markets"] if m["fixtureId"] == fixture_id]
    return fixture, markets


def pending(
    outcome,
    market=MarketType.ONE_X_TWO,
    line=None,
    sport=Sport.HOCKEY,
    ext=PIT,
    league="NHL",
    start=datetime(2026, 12, 1, 0, 7, tzinfo=UTC),
    alert_id=1,
):
    return PendingResult(
        alert_id=alert_id, be_id=10, external_id=ext, sport=sport, market_type=market,
        line=line, sk_outcome=outcome, league=league, start=start,
    )


def test_settle_fortuna_1x2_from_result():
    fixture, markets = fixture_and_markets("result_fixtures_nhl.json", PIT)
    assert settle_fortuna(fixture, markets, pending(Outcome.AWAY)) == "win"
    assert settle_fortuna(fixture, markets, pending(Outcome.HOME)) == "loss"
    assert settle_fortuna(fixture, markets, pending(Outcome.DRAW)) == "loss"


def test_settle_fortuna_moneyline_from_result():
    fixture, markets = fixture_and_markets("result_fixtures_nhl.json", PIT)
    ml = MarketType.MONEYLINE
    assert settle_fortuna(fixture, markets, pending(Outcome.AWAY, ml)) == "win"
    assert settle_fortuna(fixture, markets, pending(Outcome.HOME, ml)) == "loss"


def test_settle_fortuna_total_from_score():
    fixture, markets = fixture_and_markets("result_fixtures_football.json", MYA)
    score = fixture["score"]
    goals = score["homeScore"] + score["awayScore"]
    tot = MarketType.TOTAL

    def settle(outcome, line):
        return settle_fortuna(fixture, markets, pending(outcome, tot, line, Sport.FOOTBALL, MYA))

    assert settle(Outcome.OVER, D(goals) - D("0.5")) == "win"
    assert settle(Outcome.UNDER, D(goals) - D("0.5")) == "loss"
    assert settle(Outcome.OVER, D(goals) + D("0.5")) == "loss"
    assert settle(Outcome.UNDER, D(goals) + D("0.5")) == "win"
    assert settle(Outcome.OVER, D(goals)) == "void"
    assert settle(Outcome.UNDER, D(goals)) == "void"


def test_settle_fortuna_total_with_note_unknown():
    fixture, markets = fixture_and_markets("result_fixtures_football.json", MYA)
    fixture = copy.deepcopy(fixture)
    fixture["note"] = "po predĺžení"
    p = pending(Outcome.OVER, MarketType.TOTAL, D("5.5"), Sport.FOOTBALL, MYA)
    assert settle_fortuna(fixture, markets, p) == "unknown"


def test_settle_fortuna_unknown_result_value(caplog):
    fixture, markets = fixture_and_markets("result_fixtures_nhl.json", PIT)
    markets = copy.deepcopy(markets)
    for market in markets:
        for outcome in market["outcomes"]:
            outcome["result"] = "CANCELLED"
    with caplog.at_level("WARNING"):
        assert settle_fortuna(fixture, markets, pending(Outcome.AWAY)) == "unknown"
    assert "CANCELLED" in caplog.text


def test_settle_fortuna_market_not_listed_is_not_known_yet():
    fixture, _ = fixture_and_markets("result_fixtures_nhl.json", PIT)
    assert settle_fortuna(fixture, [], pending(Outcome.AWAY)) is None


class FakeCollector:
    """get_json replacement: answers from {(path, date): payload}; records the calls."""

    def __init__(self, answers, fail=False):
        self.answers = answers
        self.fail = fail
        self.calls = []

    async def get_json(self, client, path, params):
        self.calls.append((client, path, dict(params)))
        if self.fail:
            raise CollectorError("boom")
        empty = {"tournaments": []} if path.endswith("/tournaments") else {"fixtures": []}
        return self.answers.get((path, params["date"]), empty)


async def test_fortuna_source_settles_on_event_date_with_one_request_each():
    collector = FakeCollector({
        (TOURNAMENTS, "2026-12-01"): load("result_tournaments_hockey.json"),
        (NHL_FIXTURES, "2026-12-01"): load("result_fixtures_nhl.json"),
    })
    source = FortunaResultSource(collector, "client", asyncio.Lock())
    got = await source.results([
        pending(Outcome.AWAY, alert_id=1),
        pending(Outcome.HOME, MarketType.MONEYLINE, alert_id=2),
    ])
    assert got == {1: "win", 2: "loss"}
    assert collector.calls == [
        ("client", TOURNAMENTS, {"date": "2026-12-01", "overviewMarkets": "false"}),
        ("client", NHL_FIXTURES, {"date": "2026-12-01", "overviewMarkets": "true"}),
    ]


async def test_fortuna_source_tries_next_day_and_logs_missing(caplog):
    start = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)  # Bratislava date D = 2026-11-30
    collector = FakeCollector({
        (TOURNAMENTS, "2026-12-01"): load("result_tournaments_hockey.json"),
        (NHL_FIXTURES, "2026-12-01"): load("result_fixtures_nhl.json"),
    })
    source = FortunaResultSource(collector, "client", asyncio.Lock())
    assert await source.results([pending(Outcome.AWAY, start=start)]) == {1: "win"}
    assert [(path, params["date"]) for _, path, params in collector.calls] == [
        (TOURNAMENTS, "2026-11-30"),
        (TOURNAMENTS, "2026-12-01"),
        (NHL_FIXTURES, "2026-12-01"),
    ]

    missing = FortunaResultSource(FakeCollector({}), "client", asyncio.Lock())
    with caplog.at_level("WARNING"):
        assert await missing.results([pending(Outcome.AWAY, start=start)]) == {1: None}
    assert PIT in caplog.text


async def test_fortuna_source_bratislava_date_and_unknown_fixture(caplog):
    # 23:30 UTC on 30 Nov is 00:30 on 1 Dec in Bratislava
    start = datetime(2026, 11, 30, 23, 30, tzinfo=UTC)
    collector = FakeCollector({
        (TOURNAMENTS, "2026-12-01"): load("result_tournaments_hockey.json"),
        (NHL_FIXTURES, "2026-12-01"): load("result_fixtures_nhl.json"),
        (NHL_FIXTURES, "2026-12-02"): load("result_fixtures_nhl.json"),
        (TOURNAMENTS, "2026-12-02"): load("result_tournaments_hockey.json"),
    })
    source = FortunaResultSource(collector, "client", asyncio.Lock())
    assert await source.results([pending(Outcome.AWAY, start=start)]) == {1: "win"}
    assert collector.calls[0][2]["date"] == "2026-12-01"

    collector.calls.clear()
    with caplog.at_level("WARNING"):
        got = await source.results([pending(Outcome.AWAY, ext="ufo:mtch:nope", start=start)])
    assert got == {1: None}
    # D is cached from the first call; D+1 (tournaments + fixtures) and D-1 (tournaments) are new
    assert len(collector.calls) == 3
    assert "ufo:mtch:nope" in caplog.text


async def test_fortuna_source_wrong_league_not_found():
    collector = FakeCollector({
        (TOURNAMENTS, "2026-12-01"): load("result_tournaments_hockey.json"),
        (NHL_FIXTURES, "2026-12-01"): load("result_fixtures_nhl.json"),
    })
    source = FortunaResultSource(collector, "client", asyncio.Lock())
    assert await source.results([pending(Outcome.AWAY, league="AHL")]) == {1: None}
    assert all(path == TOURNAMENTS for _, path, _ in collector.calls)


async def test_fortuna_source_network_error_is_not_known_yet():
    source = FortunaResultSource(FakeCollector({}, fail=True), "client", asyncio.Lock())
    assert await source.results([pending(Outcome.AWAY)]) == {1: None}


async def test_fortuna_source_holds_lock_per_request():
    lock = asyncio.Lock()
    held = []

    class Recording(FakeCollector):
        async def get_json(self, client, path, params):
            held.append(lock.locked())
            return await super().get_json(client, path, params)

    collector = Recording({
        (TOURNAMENTS, "2026-12-01"): load("result_tournaments_hockey.json"),
        (NHL_FIXTURES, "2026-12-01"): load("result_fixtures_nhl.json"),
    })
    await FortunaResultSource(collector, "client", lock).results([pending(Outcome.AWAY)])
    assert held == [True, True]
    assert not lock.locked()


def test_settle_fortuna_voided_outcome_is_void():
    fixture, markets = fixture_and_markets("result_fixtures_nhl.json", PIT)
    markets = copy.deepcopy(markets)
    for market in markets:
        for outcome in market["outcomes"]:
            outcome["result"] = "VOIDED"
    assert settle_fortuna(fixture, markets, pending(Outcome.AWAY)) == "void"


async def test_fortuna_source_caches_tournaments_and_fixtures_across_events():
    collector = FakeCollector({
        (TOURNAMENTS, "2026-12-01"): load("result_tournaments_hockey.json"),
        (NHL_FIXTURES, "2026-12-01"): load("result_fixtures_nhl.json"),
    })
    source = FortunaResultSource(collector, "client", asyncio.Lock())
    other = "ufo:mtch:1y6-015"
    first = await source.results([pending(Outcome.AWAY, alert_id=1)])
    second = await source.results([pending(Outcome.AWAY, ext=other, alert_id=2)])
    assert first == {1: "win"} and list(second) == [2]
    paths = [path for _, path, params in collector.calls if params["date"] == "2026-12-01"]
    assert paths.count(TOURNAMENTS) == 1
    assert paths.count(NHL_FIXTURES) == 1


async def test_fortuna_source_tries_previous_day_last():
    start = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    collector = FakeCollector({
        (TOURNAMENTS, "2026-12-01"): load("result_tournaments_hockey.json"),
        (NHL_FIXTURES, "2026-12-01"): load("result_fixtures_nhl.json"),
    })
    source = FortunaResultSource(collector, "client", asyncio.Lock())
    assert await source.results([pending(Outcome.AWAY, start=start)]) == {1: "win"}
    assert [p["date"] for _, path, p in collector.calls if path == TOURNAMENTS] == [
        "2026-12-02", "2026-12-03", "2026-12-01",
    ]


async def test_fortuna_source_not_found_warns_only_on_first_try(caplog):
    for tries, expected in ((0, True), (2, False)):
        caplog.clear()
        source = FortunaResultSource(FakeCollector({}), "client", asyncio.Lock())
        p = pending(Outcome.AWAY)
        p = PendingResult(**{**p.__dict__, "tries": tries})
        with caplog.at_level("WARNING"):
            assert await source.results([p]) == {1: None}
        assert (PIT in caplog.text) is expected
