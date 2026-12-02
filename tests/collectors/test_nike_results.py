import copy
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from compbet.collectors.base import CollectorError
from compbet.collectors.nike import RESULT_MARKETS, NikeCollector, find_result, result_tip
from compbet.domain import MarketType, Outcome, Sport

FIX = Path(__file__).parent.parent / "fixtures" / "nike"


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


EXT_BETS = _load("result_extended.json")["bets"]


def test_find_result_regulation_draw():
    assert find_result(EXT_BETS, "363", None, "88") == ("finished", "Win")
    assert find_result(EXT_BETS, "363", None, "49") == ("finished", "Losing")


def test_find_result_moneyline_overtime():
    assert find_result(EXT_BETS, "324", None, "49") == ("finished", "Win")


def test_find_result_total_void_line():
    assert find_result(EXT_BETS, "389", Decimal("1.0"), "50") == ("finished", None)
    assert find_result(EXT_BETS, "389", Decimal("0.5"), "50") == ("finished", "Win")


def test_find_result_missing_or_unfinished():
    assert find_result(EXT_BETS, "999", None, "49") is None
    assert find_result(EXT_BETS, "389", Decimal("9.5"), "50") is None
    bets = copy.deepcopy(EXT_BETS)
    for b in bets:
        if b["marketId"] == "363":
            b["bettingState"] = "RUNNING"
    assert find_result(bets, "363", None, "88") is None


def test_result_tip_mapping():
    assert result_tip(Outcome.HOME) == "49"
    assert result_tip(Outcome.UNDER) == "49"
    assert result_tip(Outcome.DRAW) == "88"
    assert result_tip(Outcome.AWAY) == "50"
    assert result_tip(Outcome.OVER) == "50"
    assert RESULT_MARKETS[(Sport.HOCKEY, MarketType.MONEYLINE)] == "324"
    assert RESULT_MARKETS[(Sport.FOOTBALL, MarketType.TOTAL)] == "3675"


def _client(calls: list[httpx.Request]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path.endswith("/boxes/sport-events"):
            return httpx.Response(200, json=_load("result_sport_events.json"))
        return httpx.Response(200, json=_load("result_extended.json"))

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_fetch_result_bets_skips_extended_when_present():
    calls: list[httpx.Request] = []
    async with _client(calls) as client:
        bets = await NikeCollector(request_delay=0).fetch_result_bets(
            client, "1016365968", {"363"}
        )
    assert len(calls) == 1
    assert calls[0].url.params["sportEventId"] == "1016365968"
    assert any(b["marketId"] == "363" for b in bets)


async def test_fetch_result_bets_fetches_extended():
    calls: list[httpx.Request] = []
    async with _client(calls) as client:
        bets = await NikeCollector(request_delay=0).fetch_result_bets(
            client, "1016365968", {"324"}
        )
    assert len(calls) == 2
    assert calls[1].url.path.endswith("/boxes/extended/sport-event-id")
    assert calls[1].url.params["boxId"] == "bi-3-318-11"
    assert any(b["marketId"] == "324" for b in bets)
    ids = [b["betId"] for b in bets]
    assert len(ids) == len(set(ids))


async def test_fetch_result_bets_bad_shape():
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json={"x": 1}))
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(CollectorError):
            await NikeCollector(request_delay=0).fetch_result_bets(client, "1", {"363"})


def test_every_emitted_market_has_result_market():
    from compbet.collectors import nike
    from compbet.domain import Sport

    emitted = {(s, t) for s, ms in nike._MARKETS.items() for t, _ in ms.values()}
    if nike.HOCKEY_TOTALS_ENABLED:
        emitted.add((Sport.HOCKEY, nike.MarketType.TOTAL))
    assert emitted <= set(nike.RESULT_MARKETS)
