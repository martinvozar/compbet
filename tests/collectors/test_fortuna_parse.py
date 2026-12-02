import copy
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from compbet.collectors import fortuna
from compbet.collectors.base import is_quarter_line
from compbet.collectors.fortuna import (
    parse_fixtures,
    parse_overview,
    parse_totals,
    to_event,
)
from compbet.domain import MarketKey, MarketType, Outcome, Sport

FIX = Path(__file__).parent.parent / "fixtures" / "fortuna"
ONE_X_TWO = MarketKey(MarketType.ONE_X_TWO)
MONEYLINE = MarketKey(MarketType.MONEYLINE)


def load(name: str):
    with open(FIX / name, encoding="utf-8") as fh:
        return json.load(fh)


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def earliest_minus_1h(payload: dict) -> datetime:
    first = min(f["startDatetime"] for f in payload["fixtures"])
    return datetime.fromtimestamp(first / 1000, UTC) - timedelta(hours=1)


def test_parse_fixtures_football():
    payload = load("matches_football.json")
    fixtures = parse_fixtures(payload, earliest_minus_1h(payload), 48)
    assert len(fixtures) == 6
    fx = next(f for f in fixtures if f.id == "ufo:mtch:1ya-06f")
    assert fx.sport is Sport.FOOTBALL
    assert fx.home == "Komárno"
    assert fx.away == "Banská Bystrica"
    assert fx.league == "1. Slovensko"
    assert fx.url == (
        "https://www.ifortuna.sk/stavkovanie/futbal/slovensko-6/1-slovensko-2/"
        "komarno-banska-bystrica"
    )
    assert fx.start == datetime.fromtimestamp(1796481000, UTC)
    assert fx.start.tzinfo is not None and fx.start.utcoffset() == timedelta(0)


def test_parse_fixtures_window_and_live():
    payload = load("matches_football.json")
    now = earliest_minus_1h(payload)
    fixtures = parse_fixtures(payload, now, 1)
    assert 0 < len(fixtures) < 6  # three fixtures share the earliest start
    assert all(now < f.start <= now + timedelta(hours=1) for f in fixtures)

    tennis = load("matches_tennis.json")
    tennis["fixtures"][0]["kind"] = "LIVE"
    got = parse_fixtures(tennis, earliest_minus_1h(tennis), 100)
    assert tennis["fixtures"][0]["id"] not in {f.id for f in got}
    assert len(got) == 5


def test_parse_fixtures_needs_two_participants_and_future():
    payload = load("matches_football.json")
    payload["fixtures"][0]["participants"] = payload["fixtures"][0]["participants"][:1]
    got = parse_fixtures(payload, earliest_minus_1h(payload), 48)
    assert len(got) == 5
    late = datetime.fromtimestamp(2_000_000_000, UTC)
    assert parse_fixtures(payload, late, 48) == []


def _odds(markets: list[dict], type_id: str) -> dict[str, Decimal]:
    market = next(m for m in markets if m["marketTypeId"] == type_id)
    return {o["name"]: Decimal(str(o["odds"])) for o in market["outcomes"]}


def test_parse_overview_1x2_and_moneyline():
    football = load("overview_football.json")["ufo:mtch:1ya-06f"]
    quotes = parse_overview(football, Sport.FOOTBALL)
    assert {q.market for q in quotes} == {ONE_X_TWO}
    assert len(quotes) == 3
    raw = _odds(football, "ufo:mtyp:00-00")
    by_outcome = {q.outcome: q.odds for q in quotes}
    assert by_outcome == {
        Outcome.HOME: raw["1"],
        Outcome.DRAW: raw["0"],
        Outcome.AWAY: raw["2"],
    }

    hockey = next(iter(load("overview_hockey.json").values()))
    quotes = parse_overview(hockey, Sport.HOCKEY)
    assert {q.market for q in quotes} == {ONE_X_TWO, MONEYLINE}
    ml = {q.outcome: q.odds for q in quotes if q.market == MONEYLINE}
    raw = _odds(hockey, "ufo:mtyp:0w-0d")
    assert ml == {Outcome.HOME: raw["1"], Outcome.AWAY: raw["2"]}

    tennis = next(iter(load("overview_tennis.json").values()))
    quotes = parse_overview(tennis, Sport.TENNIS)
    assert {q.market for q in quotes} == {MONEYLINE}
    raw = _odds(tennis, "ufo:mtyp:0x-01")
    assert {q.outcome: q.odds for q in quotes} == {
        Outcome.HOME: raw["1"],
        Outcome.AWAY: raw["2"],
    }


def test_parse_overview_suspended_market_dropped():
    hockey = copy.deepcopy(next(iter(load("overview_hockey.json").values())))
    market = next(m for m in hockey if m["marketTypeId"] == "ufo:mtyp:0w-00")
    market["outcomes"][1]["displayType"] = "SUSPENDED"
    quotes = parse_overview(hockey, Sport.HOCKEY)
    assert {q.market for q in quotes} == {MONEYLINE}


def test_parse_overview_bad_odds_and_wrong_outcomes_dropped():
    hockey = copy.deepcopy(next(iter(load("overview_hockey.json").values())))
    ml = next(m for m in hockey if m["marketTypeId"] == "ufo:mtyp:0w-0d")
    ml["outcomes"][0]["odds"] = 1.0
    x12 = next(m for m in hockey if m["marketTypeId"] == "ufo:mtyp:0w-00")
    x12["outcomes"][0]["name"] = "X"
    assert parse_overview(hockey, Sport.HOCKEY) == ()


def test_parse_totals_lines():
    markets = load("fixture_markets_football.json")
    quotes = parse_totals(markets)
    lines = {q.market.line for q in quotes}
    assert {Decimal("2.5"), Decimal("3.5"), Decimal("2"), Decimal("3")} <= lines
    assert not any(is_quarter_line(line) for line in lines)
    assert all(q.market.type is MarketType.TOTAL for q in quotes)
    assert len(lines) == 11
    assert len(quotes) == 22
    by = {(q.market.line, q.outcome): q.odds for q in quotes}
    assert by[(Decimal("3.5"), Outcome.UNDER)] == Decimal("1.5")
    assert by[(Decimal("3.5"), Outcome.OVER)] == Decimal("2.46")
    assert by[(Decimal("2"), Outcome.OVER)] == Decimal("1.26")
    assert by[(Decimal("2"), Outcome.UNDER)] == Decimal("3.5")


def test_parse_totals_specifier_quarter_and_suspended():
    markets = copy.deepcopy(load("fixture_markets_football.json"))
    totals = [m for m in markets if m["marketTypeId"] == fortuna.TOTAL_MARKET]
    totals[0]["name"] = "Počet gólov 2.25"  # quarter line
    totals[1]["outcomes"][0]["displayType"] = "SUSPENDED"
    quotes = parse_totals(markets)
    assert len({q.market.line for q in quotes}) == len(totals) - 2

    one = copy.deepcopy(totals[2])
    one["name"] = "Počet gólov"
    one["specifiers"] = "total=6.5"
    for o in one["outcomes"]:
        o["name"] = "Menej ako 6.5" if o["name"].startswith("Menej") else "Viac ako 6.5"
    got = parse_totals([one])
    assert {q.market.line for q in got} == {Decimal("6.5")}


def test_to_event():
    payload = load("matches_football.json")
    fx = parse_fixtures(payload, earliest_minus_1h(payload), 48)[0]
    assert to_event(fx, ()) is None
    quotes = parse_overview(next(iter(load("overview_football.json").values())), Sport.FOOTBALL)
    ev = to_event(fx, quotes)
    assert ev is not None
    assert (ev.external_id, ev.sport, ev.league) == (fx.id, fx.sport, fx.league)
    assert (ev.home, ev.away, ev.start_time, ev.url) == (fx.home, fx.away, fx.start, fx.url)
    assert ev.quotes == quotes


def test_parse_fixtures_skips_malformed_fixture_and_keeps_rest():
    payload = copy.deepcopy(load("matches_football.json"))
    good = len(payload["fixtures"])
    now = earliest_minus_1h(payload)
    broken = [dict(f) for f in payload["fixtures"][:3]]
    del broken[0]["startDatetime"]
    del broken[1]["participants"]
    del broken[2]["categorySeoName"]
    payload["fixtures"] = broken + payload["fixtures"]
    fixtures = parse_fixtures(payload, now, 48)
    assert len(fixtures) == good


def test_parse_fixtures_skips_non_dict_entries_and_tournaments_without_id():
    import json
    from datetime import UTC, datetime
    from pathlib import Path

    from compbet.collectors.fortuna import parse_fixtures

    payload = json.loads(
        (Path(__file__).parent.parent / "fixtures" / "fortuna" / "matches_football.json")
        .read_text(encoding="utf-8")
    )
    good = parse_fixtures(
        payload, datetime(2000, 1, 1, tzinfo=UTC), 24 * 365 * 100
    )
    assert good
    payload["fixtures"] = [None, "x", 5, *payload["fixtures"]]
    payload["tournaments"] = [{"name": "no id"}, None, *payload["tournaments"]]
    again = parse_fixtures(payload, datetime(2000, 1, 1, tzinfo=UTC), 24 * 365 * 100)
    assert [f.id for f in again] == [f.id for f in good]
