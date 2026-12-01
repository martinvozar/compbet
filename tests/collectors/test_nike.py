import copy
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx

from compbet.collectors.base import CollectorError, is_quarter_line
from compbet.collectors import nike
from compbet.collectors.nike import NikeCollector, merge_payloads, parse_nike
from compbet.domain import MarketKey, MarketType, Outcome, Sport

FIX = Path(__file__).parent.parent / "fixtures" / "nike"
API = "https://www.nike.sk/api-gw/nikeone/v1"
HOME = "https://www.nike.sk/"
ONE_X_TWO = MarketKey(MarketType.ONE_X_TWO)
MONEYLINE = MarketKey(MarketType.MONEYLINE)
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
NEWCASTLE = "1016389143"
CHELSEA = "1016389141"


def load(name: str):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


def parse(sport: Sport, *names: str):
    payload = merge_payloads(*(load(n) for n in names))
    return {e.external_id: e for e in parse_nike(payload, sport)}


def odds_of(event, market: MarketKey) -> dict[Outcome, Decimal]:
    return {q.outcome: q.odds for q in event.quotes if q.market == market}


def test_parse_football_1x2_and_totals():
    ev = parse(Sport.FOOTBALL, "football_1x2", "football_totals")[NEWCASTLE]
    assert (ev.home, ev.away) == ("Newcastle Utd.", "Manchester Utd.")
    assert ev.league == "Anglicko I. liga"
    assert ev.url == f"https://www.nike.sk/tipovanie/zapas/{NEWCASTLE}"
    assert odds_of(ev, ONE_X_TWO) == {
        Outcome.HOME: Decimal("2.34"),
        Outcome.DRAW: Decimal("3.95"),
        Outcome.AWAY: Decimal("2.8"),
    }
    assert odds_of(ev, MarketKey(MarketType.TOTAL, Decimal("2.5"))) == {
        Outcome.UNDER: Decimal("2.65"),
        Outcome.OVER: Decimal("1.47"),
    }
    assert odds_of(ev, MarketKey(MarketType.TOTAL, Decimal("2.0")))[Outcome.OVER] == Decimal("1.2")
    # double chance (1X / 12 / X2) is not a market we use
    assert {q.market.type for q in ev.quotes} == {MarketType.ONE_X_TWO, MarketType.TOTAL}


def test_football_event_without_totals_keeps_1x2():
    ev = parse(Sport.FOOTBALL, "football_1x2")["1019729384"]
    assert (ev.home, ev.away) == ("FC Barcelona", "Atletico Madrid")
    assert {q.market for q in ev.quotes} == {ONE_X_TWO}


def test_hockey_regulation_1x2_vs_winner():
    ev = parse(Sport.HOCKEY, "hockey_1x2", "hockey_extra")["1016365967"]
    assert odds_of(ev, ONE_X_TWO) == {
        Outcome.HOME: Decimal("3"),
        Outcome.DRAW: Decimal("3.9"),
        Outcome.AWAY: Decimal("2.03"),
    }
    # "Vitaz zapasu do rozhodnutia" = winner including OT / shootout
    assert odds_of(ev, MONEYLINE) == {Outcome.HOME: Decimal("2.2"), Outcome.AWAY: Decimal("1.6")}


def test_hockey_total_label_is_not_explicit_regulation_time():
    # pins why totals are off: the real label carries no "regulation time" wording
    payload = load("hockey_extra")
    labels = {b["headerFull"] for b in payload["bets"] if b["marketId"] == "4135"}
    assert labels == {"Počet gólov v zápase"}
    assert nike.HOCKEY_TOTALS_ENABLED is False


def test_hockey_totals_not_emitted_by_default():
    ev = parse(Sport.HOCKEY, "hockey_1x2", "hockey_extra")["1016365967"]
    assert MarketType.TOTAL not in {q.market.type for q in ev.quotes}


def test_hockey_totals_emitted_when_enabled(monkeypatch):
    monkeypatch.setattr(nike, "HOCKEY_TOTALS_ENABLED", True)
    ev = parse(Sport.HOCKEY, "hockey_1x2", "hockey_extra")["1016365967"]
    assert odds_of(ev, MarketKey(MarketType.TOTAL, Decimal("6.5"))) == {
        Outcome.UNDER: Decimal("1.66"),
        Outcome.OVER: Decimal("2.09"),
    }


def test_tennis_winner_is_moneyline():
    ev = parse(Sport.TENNIS, "tennis")["1020560940"]
    assert (ev.home, ev.away) == ("Hussey G.", "Marek W.")
    assert {q.market for q in ev.quotes} == {MONEYLINE}
    assert odds_of(ev, MONEYLINE) == {Outcome.HOME: Decimal("1.29"), Outcome.AWAY: Decimal("3.3")}


def test_local_time_converted_to_utc_winter():
    # payload carries "+01:00" (CET): 20:30 Bratislava -> 19:30 UTC
    ev = parse(Sport.FOOTBALL, "football_1x2")[CHELSEA]
    assert ev.start_time == datetime(2026, 12, 2, 19, 30, tzinfo=UTC)
    assert ev.start_time.utcoffset().total_seconds() == 0


def _with_time(expiration: str):
    payload = copy.deepcopy(load("football_1x2"))
    for e in payload["sportEvents"]:
        if e["sportEventId"] == CHELSEA:
            e["expiration"] = expiration
    for b in payload["bets"]:
        if b["sportEventId"] == CHELSEA:
            b["expirationTime"] = expiration
    return {e.external_id: e for e in parse_nike(payload, Sport.FOOTBALL)}[CHELSEA]


def test_local_time_dst_summer():
    assert _with_time("2026-07-01T18:00:00+02:00").start_time == datetime(
        2026, 7, 1, 16, 0, tzinfo=UTC
    )


@pytest.mark.parametrize(
    ("naive", "expected"),
    [
        ("2026-07-01T18:00:00", datetime(2026, 7, 1, 16, 0, tzinfo=UTC)),
        ("2026-12-01T18:00:00", datetime(2026, 12, 1, 17, 0, tzinfo=UTC)),
    ],
)
def test_naive_time_is_bratislava_local(naive, expected):
    assert _with_time(naive).start_time == expected


def _quotes_after(fn):
    payload = copy.deepcopy(load("football_1x2"))
    fn(next(b for b in payload["bets"] if b["sportEventId"] == NEWCASTLE))
    events = {e.external_id: e for e in parse_nike(payload, Sport.FOOTBALL)}
    return events[NEWCASTLE].quotes if NEWCASTLE in events else ()


def test_suspended_outcome_omitted():
    def lock_draw(bet):
        bet["selectionGrid"][0][1]["locked"] = True
        bet["selectionGrid"][0][1]["enabled"] = False

    # the whole market is dropped (a partial 1X2 would corrupt margin removal)
    quotes = _quotes_after(lock_draw)
    assert not [q for q in quotes if q.outcome == Outcome.DRAW]
    assert not [q for q in quotes if q.market == ONE_X_TWO]


def test_odds_of_one_and_non_running_bet_omitted():
    def odds_one(bet):
        bet["selectionGrid"][0][0]["odds"] = 1.0

    def paused(bet):
        bet["bettingState"] = "SUSPENDED"

    assert not [q for q in _quotes_after(odds_one) if q.market == ONE_X_TWO]
    assert not [q for q in _quotes_after(paused) if q.market == ONE_X_TWO]


def test_quarter_lines_dropped():
    payload = copy.deepcopy(load("football_totals"))
    quarter = copy.deepcopy(next(b for b in payload["bets"] if b["betParams"] == ["2.5"]))
    quarter["betId"] = "quarter"
    quarter["betParams"] = ["2.25"]
    payload["bets"].append(quarter)
    merged = merge_payloads(load("football_1x2"), payload)
    ev = {e.external_id: e for e in parse_nike(merged, Sport.FOOTBALL)}[NEWCASTLE]
    lines = [q.market.line for q in ev.quotes if q.market.type == MarketType.TOTAL]
    assert lines and not any(is_quarter_line(x) for x in lines)


def test_real_suspended_selection_drops_event():
    # 1020564312 has a locked/disabled selection with odds 1.00 in the real payload
    assert "1020564312" not in parse(Sport.TENNIS, "tennis")


def test_live_and_unusable_events_skipped():
    payload = copy.deepcopy(load("football_1x2"))
    for e in payload["sportEvents"]:
        if e["sportEventId"] == NEWCASTLE:
            e["isLive"] = True
        if e["sportEventId"] == CHELSEA:
            e["participants"] = ["Only one"]
    ids = {e.external_id for e in parse_nike(payload, Sport.FOOTBALL)}
    assert NEWCASTLE not in ids and CHELSEA not in ids
    assert "1019729384" in ids


# ---------------------------------------------------------------- fetch


def _chunk_ids(request: httpx.Request) -> list[str]:
    return request.url.params["boxId"].split(",")


def _mobile_fixture(request: httpx.Request) -> dict:
    prefix = _chunk_ids(request)[0].split("-")[1]
    return load({"1": "football_1x2", "3": "hockey_1x2", "7": "tennis"}[prefix])


def mock_site(mock, *, mobile_status=200, mobile_body=None, ctype="application/json"):
    mock.get(f"{API}/menu").respond(json=load("menu"))

    def mobile(request: httpx.Request) -> httpx.Response:
        if mobile_body is not None:
            return httpx.Response(mobile_status, content=mobile_body, headers={"content-type": ctype})
        return httpx.Response(200, json=_mobile_fixture(request))

    def portal(request: httpx.Request) -> httpx.Response:
        box = request.url.params["boxId"]
        if box == "bi-1-802-1":
            return httpx.Response(200, json=load("football_totals"))
        if box == "bi-3-318-11":
            return httpx.Response(200, json=load("hockey_extra"))
        return httpx.Response(400)  # the server answers 400 when a box lacks the market

    mock.get(f"{API}/boxes/search/mobile").mock(side_effect=mobile)
    mock.get(f"{API}/boxes/search/portal").mock(side_effect=portal)
    mock.get(HOME).respond(200, html="<html>home</html>")


@respx.mock
async def test_fetch_window_headers_and_markets():
    mock_site(respx.mock)
    async with httpx.AsyncClient() as client:
        events = await NikeCollector(request_delay=0).fetch(client, NOW, 48)
    by_id = {e.external_id: e for e in events}
    assert all(NOW < e.start_time <= datetime(2026, 12, 3, 8, 0, tzinfo=UTC) for e in events)
    assert MarketKey(MarketType.TOTAL, Decimal("2.5")) in {q.market for q in by_id[NEWCASTLE].quotes}
    assert MONEYLINE in {q.market for q in by_id["1016365967"].quotes}  # hockey winner incl. OT
    assert "1020560940" in by_id  # tennis
    assert respx.calls[0].request.headers["accept-encoding"] == "gzip"
    mobile = next(c.request for c in respx.calls if "search/mobile" in str(c.request.url))
    params = mobile.url.params
    assert params["minutes"] == "2880"
    assert (params["prematch"], params["live"], params["results"]) == ("true", "false", "false")


@respx.mock
async def test_fetch_short_window_excludes_later_events():
    mock_site(respx.mock)
    async with httpx.AsyncClient() as client:
        events = await NikeCollector(request_delay=0).fetch(client, NOW, 6)
    ids = {e.external_id for e in events}
    assert {"1020560940", "1020561366"} <= ids
    assert "1020505780" not in ids  # tennis 15:00 UTC, beyond 6 h
    assert NEWCASTLE not in ids  # football tomorrow


@respx.mock
async def test_menu_cached_between_fetches():
    mock_site(respx.mock)
    collector = NikeCollector(request_delay=0)
    async with httpx.AsyncClient() as client:
        await collector.fetch(client, NOW, 6)
        await collector.fetch(client, NOW.replace(minute=1), 6)
    assert sum(1 for c in respx.calls if str(c.request.url).startswith(f"{API}/menu")) == 1


@respx.mock
async def test_box_ids_chunked_to_limit():
    mock_site(respx.mock)
    menu = load("menu")
    menu["items"][0]["items"] = [
        {"itemId": i, "parentId": 164, "boxId": f"bi-1-{i}-1", "slug": f"/f/{i}", "items": []}
        for i in range(130)
    ]
    respx.get(f"{API}/menu").respond(json=menu)
    async with httpx.AsyncClient() as client:
        await NikeCollector(request_delay=0).fetch(client, NOW, 6)
    sizes = [
        len(_chunk_ids(c.request))
        for c in respx.calls
        if "search/mobile" in str(c.request.url) and _chunk_ids(c.request)[0].startswith("bi-1-")
    ]
    assert sizes and max(sizes) <= 60 and sum(sizes) == 130


@respx.mock
async def test_fetch_blocked_403_raises_after_one_reacquire():
    respx.get(f"{API}/menu").respond(json=load("menu"))
    route = respx.get(f"{API}/boxes/search/mobile").respond(403, html="<html>denied</html>")
    home = respx.get(HOME).respond(200, html="<html/>")
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await NikeCollector(request_delay=0).fetch(client, NOW, 6)
    assert route.call_count == 2 and home.call_count == 1


@respx.mock
async def test_session_expiry_recovers_after_reacquire():
    mock_site(respx.mock)
    state = {"n": 0}

    def mobile(request: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(401)
        return httpx.Response(200, json=_mobile_fixture(request))

    respx.get(f"{API}/boxes/search/mobile").mock(side_effect=mobile)
    async with httpx.AsyncClient() as client:
        events = await NikeCollector(request_delay=0).fetch(client, NOW, 48)
    assert events
    assert sum(1 for c in respx.calls if str(c.request.url) == HOME) == 1


@respx.mock
async def test_fetch_html_response_raises():
    mock_site(respx.mock, mobile_body=b"<html>blocked</html>", ctype="text/html")
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await NikeCollector(request_delay=0).fetch(client, NOW, 6)


@respx.mock
async def test_fetch_unexpected_shape_raises():
    mock_site(respx.mock, mobile_body=b'{"error": "nope"}')
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await NikeCollector(request_delay=0).fetch(client, NOW, 6)


@respx.mock
async def test_fetch_server_error_raises():
    mock_site(respx.mock, mobile_status=500, mobile_body=b"{}")
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await NikeCollector(request_delay=0).fetch(client, NOW, 6)


@respx.mock
async def test_fetch_zero_events_everywhere_raises():
    empty = {"boxes": [], "bets": [], "markets": [], "sportEvents": []}
    mock_site(respx.mock, mobile_body=json.dumps(empty).encode())
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await NikeCollector(request_delay=0).fetch(client, NOW, 6)


def _portal_boxes():
    return [
        c.request.url.params["boxId"] for c in respx.calls if "search/portal" in str(c.request.url)
    ]


@respx.mock
async def test_portal_only_for_boxes_with_events_in_window():
    mock_site(respx.mock)  # the mocked mobile endpoint ignores `minutes`: it returns tomorrow's events
    async with httpx.AsyncClient() as client:
        await NikeCollector(request_delay=0).fetch(client, NOW, 6)
    assert _portal_boxes() == []  # football/hockey events start tomorrow: nothing to ask for
    respx.calls.reset()
    async with httpx.AsyncClient() as client:
        await NikeCollector(request_delay=0).fetch(client, NOW, 48)
    assert sorted(_portal_boxes()) == ["bi-1-802-1", "bi-1-994-24", "bi-3-318-11"]


@respx.mock
async def test_requests_are_paced_sequentially():
    mock_site(respx.mock)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    collector = NikeCollector(request_delay=0.25, sleep=fake_sleep)
    async with httpx.AsyncClient() as client:
        await collector.fetch(client, NOW, 48)
    n_requests = len(respx.calls)
    assert n_requests > 5
    assert len(sleeps) == n_requests - 1  # one wait between each pair of requests
    assert all(0 < s <= 0.25 for s in sleeps)


@respx.mock
async def test_no_pacing_wait_when_delay_is_zero():
    mock_site(respx.mock)
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async with httpx.AsyncClient() as client:
        await NikeCollector(request_delay=0, sleep=fake_sleep).fetch(client, NOW, 6)
    assert sleeps == []


@respx.mock
async def test_events_present_but_none_parseable_raises():
    # e.g. `sportId` renamed upstream: raw events exist but none can be attributed to a sport
    def renamed(request: httpx.Request) -> httpx.Response:
        payload = _mobile_fixture(request)
        for ev in payload["sportEvents"]:
            ev["sportKind"] = ev.pop("sportId")
        return httpx.Response(200, json=payload)

    mock_site(respx.mock)
    respx.get(f"{API}/boxes/search/mobile").mock(side_effect=renamed)
    async with httpx.AsyncClient() as client:
        with pytest.raises(CollectorError):
            await NikeCollector(request_delay=0).fetch(client, NOW, 48)


@respx.mock
async def test_missing_market_suppressed_only_ten_minutes():
    mock_site(respx.mock)
    collector = NikeCollector(request_delay=0)

    def portal_calls() -> int:
        return sum(
            1
            for c in respx.calls
            if "search/portal" in str(c.request.url)
            and c.request.url.params["boxId"] not in ("bi-1-802-1", "bi-3-318-11")  # those answer 200
        )

    async with httpx.AsyncClient() as client:
        await collector.fetch(client, NOW, 48)
        first = portal_calls()
        await collector.fetch(client, NOW + timedelta(minutes=5), 48)
        assert portal_calls() == first  # still suppressed after a 400
        await collector.fetch(client, NOW + timedelta(minutes=11), 48)
        assert portal_calls() > first  # suppression expired (menu still cached: TTL 1 h)
