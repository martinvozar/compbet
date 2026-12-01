import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx

from compbet.collectors.base import CollectorError, is_quarter_line, parse_odds
from compbet.collectors.pinnacle import PinnacleCollector, parse_pinnacle
from compbet.domain import MarketKey, MarketType, Outcome, Sport

FIX = Path(__file__).parent.parent / "fixtures" / "pinnacle"
ROOT = "https://guest.api.arcadia.pinnacle.com/0.1/sports"
ONE_X_TWO = MarketKey(MarketType.ONE_X_TWO)
MONEYLINE = MarketKey(MarketType.MONEYLINE)


def load(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def parse(sport: Sport, name: str):
    events = parse_pinnacle(load(f"{name}_matchups.json"), load(f"{name}_markets.json"), sport)
    return {e.external_id: e for e in events}


def odds_of(event, market: MarketKey) -> dict[Outcome, Decimal]:
    return {q.outcome: q.odds for q in event.quotes if q.market == market}


def test_parse_football_1x2_and_totals():
    ev = parse(Sport.FOOTBALL, "football")["1641007660"]
    assert (ev.home, ev.away) == ("Aubagne", "Orleans")
    assert ev.league == "France - Ligue 3"
    assert ev.start_time == datetime(2026, 12, 5, 13, 45, tzinfo=UTC)
    assert odds_of(ev, ONE_X_TWO) == {
        Outcome.HOME: Decimal("3.09"),
        Outcome.AWAY: Decimal("2.27"),
        Outcome.DRAW: Decimal("3.38"),
    }
    assert odds_of(ev, MarketKey(MarketType.TOTAL, Decimal("2.5"))) == {
        Outcome.OVER: Decimal("2"),
        Outcome.UNDER: Decimal("1.8"),
    }
    # the soccer "to advance" (period 8) moneyline and alternate totals are not used
    assert {q.market for q in ev.quotes} == {ONE_X_TWO, MarketKey(MarketType.TOTAL, Decimal("2.5"))}


def test_hockey_regulation_vs_moneyline():
    ev = parse(Sport.HOCKEY, "hockey")["1641196352"]
    assert odds_of(ev, ONE_X_TWO) == {
        Outcome.HOME: Decimal("2"),
        Outcome.AWAY: Decimal("2.89"),
        Outcome.DRAW: Decimal("4.42"),
    }
    assert odds_of(ev, MONEYLINE) == {
        Outcome.HOME: Decimal("1.6452"),
        Outcome.AWAY: Decimal("2.27"),
    }
    # hockey totals are regulation time (period 6): 6.5, not the 7.5 incl. OT line
    assert odds_of(ev, MarketKey(MarketType.TOTAL, Decimal("6.5"))) == {
        Outcome.OVER: Decimal("1.8696"),
        Outcome.UNDER: Decimal("1.8696"),
    }


def test_tennis_match_winner_is_moneyline():
    events = parse(Sport.TENNIS, "tennis")
    ev = events["1641429295"]
    assert {q.market for q in ev.quotes} == {MONEYLINE}
    assert set(odds_of(ev, MONEYLINE)) == {Outcome.HOME, Outcome.AWAY}


def test_quarter_lines_dropped():
    events = parse(Sport.FOOTBALL, "football")
    totals = [
        q.market.line for e in events.values() for q in e.quotes if q.market.type == MarketType.TOTAL
    ]
    assert totals  # Hue FC 3.0 / Aubagne 2.5 / Man City 4.0 kept
    assert not any(is_quarter_line(line) for line in totals)
    # Long An's main line is 2.25 -> no total at all, only 1x2
    assert {q.market for q in events["1641025212"].quotes} == {ONE_X_TWO}


def test_live_and_specials_skipped():
    football = parse(Sport.FOOTBALL, "football")
    assert "1641463597" not in football  # live matchup
    assert "1641418355" not in football  # special (futures-style prop)
    assert "1641364387" not in football  # corners sub-matchup of another match
    assert set(football) == {"1641025212", "1641025213", "1641007660", "1639488953"}
    assert "1641468304" not in parse(Sport.HOCKEY, "hockey")
    assert "1641448751" not in parse(Sport.TENNIS, "tennis")  # live
    assert "1641454500" not in parse(Sport.TENNIS, "tennis")  # games sub-matchup


def test_parse_odds_comma():
    assert parse_odds("2,45") == Decimal("2.45")
    assert parse_odds("2.45") == Decimal("2.45")
    assert parse_odds(2.45) == Decimal("2.45")
    assert parse_odds(3) == Decimal("3")


@pytest.mark.parametrize("bad", ["1.0", 1, 0.5, "abc", "nan"])
def test_parse_odds_rejects_invalid(bad):
    with pytest.raises(ValueError):
        parse_odds(bad)


def test_is_quarter_line():
    assert is_quarter_line(Decimal("2.25")) and is_quarter_line(Decimal("2.75"))
    assert not any(is_quarter_line(Decimal(x)) for x in ("2", "2.5", "3.0", "0.5"))


def mock_sports(mock, football_status=200, football_body=None, football_ctype="application/json"):
    for sport_id, name in ((29, "football"), (19, "hockey"), (33, "tennis")):
        if sport_id == 29 and football_body is not None:
            mock.get(f"{ROOT}/29/matchups").respond(
                football_status, content=football_body, headers={"content-type": football_ctype}
            )
        else:
            mock.get(f"{ROOT}/{sport_id}/matchups").respond(json=load(f"{name}_matchups.json"))
        mock.get(f"{ROOT}/{sport_id}/markets/straight").respond(json=load(f"{name}_markets.json"))


NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


@respx.mock
async def test_fetch_html_response_raises():
    mock_sports(respx.mock, football_body=b"<html>blocked</html>", football_ctype="text/html")
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await PinnacleCollector(api_key="k").fetch(client, NOW, 6)


@respx.mock
async def test_fetch_http_error_raises():
    mock_sports(respx.mock, football_status=500, football_body=b"{}")
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await PinnacleCollector(api_key="k").fetch(client, NOW, 6)


@respx.mock
async def test_fetch_unexpected_shape_raises():
    mock_sports(respx.mock, football_body=b'{"error": "nope"}')
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await PinnacleCollector(api_key="k").fetch(client, NOW, 6)


@respx.mock
async def test_fetch_filters_window_and_sends_headers():
    mock_sports(respx.mock)
    async with httpx.AsyncClient() as client:
        events = await PinnacleCollector(api_key="secret").fetch(client, NOW, 6)
    assert all(NOW < e.start_time <= datetime(2026, 12, 1, 14, 0, tzinfo=UTC) for e in events)
    ids = {e.external_id for e in events}
    assert {"1641025212", "1641025213", "1641388351", "1641429295", "1641427470"} <= ids
    assert "1641007660" not in ids  # football event 4 days out
    request = respx.calls[0].request
    assert request.headers["x-api-key"] == "secret"
    assert request.headers["origin"] == "https://www.pinnacle.com"


@respx.mock
async def test_fetch_gets_api_key_from_site_config_when_missing():
    respx.get("https://www.pinnacle.com/config/app.json").respond(
        json={"api": {"haywire": {"apiKey": "fromsite"}}}
    )
    mock_sports(respx.mock)
    async with httpx.AsyncClient() as client:
        await PinnacleCollector().fetch(client, NOW, 6)
    assert respx.calls[-1].request.headers["x-api-key"] == "fromsite"


CONFIG = "https://www.pinnacle.com/config/app.json"


@respx.mock
async def test_fetch_empty_matchups_everywhere_raises():
    for sport_id in (29, 19, 33):
        respx.get(f"{ROOT}/{sport_id}/matchups").respond(json=[])
        respx.get(f"{ROOT}/{sport_id}/markets/straight").respond(json=[])
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await PinnacleCollector(api_key="k").fetch(client, NOW, 6)


@respx.mock
async def test_stale_key_is_refreshed_once_and_request_retried():
    respx.get(CONFIG).respond(json={"api": {"haywire": {"apiKey": "fresh"}}})
    football_matchups = respx.get(f"{ROOT}/29/matchups").mock(
        side_effect=lambda req: httpx.Response(
            200 if req.headers["x-api-key"] == "fresh" else 401,
            json=load("football_matchups.json"),
        )
    )
    for sport_id, name in ((29, "football"), (19, "hockey"), (33, "tennis")):
        if sport_id != 29:
            respx.get(f"{ROOT}/{sport_id}/matchups").respond(json=load(f"{name}_matchups.json"))
        respx.get(f"{ROOT}/{sport_id}/markets/straight").respond(json=load(f"{name}_markets.json"))
    async with httpx.AsyncClient() as client:
        events = await PinnacleCollector(api_key="stale").fetch(client, NOW, 6)
    assert events
    assert football_matchups.call_count == 2
    assert respx.calls.last.request.headers["x-api-key"] == "fresh"


@respx.mock
async def test_persistent_auth_failure_raises_after_one_retry():
    respx.get(CONFIG).respond(json={"api": {"haywire": {"apiKey": "fresh"}}})
    route = respx.get(f"{ROOT}/29/matchups").respond(403, json={})
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await PinnacleCollector(api_key="stale").fetch(client, NOW, 6)
    assert route.call_count == 2


@respx.mock
async def test_matchups_cached_and_light_query_params():
    mock_sports(respx.mock)
    collector = PinnacleCollector(api_key="k")
    async with httpx.AsyncClient() as client:
        first = await collector.fetch(client, NOW, 6)
        calls_after_first = len(respx.calls)
        second = await collector.fetch(client, NOW.replace(minute=1), 6)
        assert len(respx.calls) - calls_after_first == 3  # only the 3 markets calls
        await collector.fetch(client, NOW.replace(minute=30), 6)  # > TTL: matchups refetched
        assert len(respx.calls) - calls_after_first == 3 + 6
    assert {e.external_id for e in first} == {e.external_id for e in second}
    urls = [str(c.request.url) for c in respx.calls[:6]]
    assert all("withSpecials=false" in u for u in urls)
    assert "primaryOnly=true" in str(respx.calls[1].request.url)  # football markets
    assert "primaryOnly" not in str(respx.calls[3].request.url)  # hockey needs period 6
    assert respx.calls[0].request.headers["accept-encoding"] == "gzip"
