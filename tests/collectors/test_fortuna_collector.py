import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from compbet.collectors.base import CollectorError
from compbet.collectors.fortuna import FortunaCollector
from compbet.config import Settings, SettingsProvider
from compbet.domain import MarketType, Sport

FIX = Path(__file__).parent.parent / "fixtures" / "fortuna"
SPORT_PATH = {"00": "football", "0w": "hockey", "0x": "tennis"}


def load(name: str):
    with open(FIX / name, encoding="utf-8") as fh:
        return json.load(fh)


async def no_sleep(_delay):
    return None


def make(**overrides):
    provider = SettingsProvider(Settings(_env_file=None, database_url="sqlite://", **overrides))
    return FortunaCollector(provider, sleep=no_sleep)


class Fake:
    """MockTransport handler serving the fixtures by path; records requests."""

    def __init__(self, matches_has_next=False):
        self.requests: list[httpx.Request] = []
        self.has_next = matches_has_next
        self.matches = {s: load(f"matches_{s}.json") for s in SPORT_PATH.values()}
        self.overview = {s: load(f"overview_{s}.json") for s in SPORT_PATH.values()}
        base = min(f["startDatetime"] for f in self.matches["football"]["fixtures"])
        for m in self.matches.values():
            m["pagingInfo"]["hasNext"] = False
            shift = base - min(f["startDatetime"] for f in m["fixtures"])
            for f in m["fixtures"]:  # all sports start at the same time as football
                f["startDatetime"] += shift

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, q = request.url.path, request.url.params
        if path.endswith("/matches"):
            sport = SPORT_PATH[path.split("/sport/ufo:sprt:")[1].split("/")[0]]
            page = int(q["page"])
            payload = copy.deepcopy(self.matches[sport])
            if self.has_next and page == 0:
                payload["pagingInfo"]["hasNext"] = True
            elif page > 0:
                payload = {"tournaments": [], "fixtures": [], "pagingInfo": {"hasNext": False}}
            return httpx.Response(200, json=payload)
        if path.endswith("/markets/overview"):
            ids = q["fixtureIds"].split(",")
            merged = {k: v for o in self.overview.values() for k, v in o.items() if k in ids}
            return httpx.Response(200, json=merged)
        if "/fixture/" in path and path.endswith("/markets"):
            return httpx.Response(200, json=load("fixture_markets_football.json"))
        return httpx.Response(404)

    def count(self, suffix):
        return sum(r.url.path.endswith(suffix) for r in self.requests)

    def details(self):
        return [r for r in self.requests if "/fixture/" in r.url.path]


def start_of(sport: str, idx: int = 0) -> datetime:
    ms = sorted(f["startDatetime"] for f in load(f"matches_{sport}.json")["fixtures"])[idx]
    return datetime.fromtimestamp(ms / 1000, UTC)


async def run(collector, handler, now, window):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await collector.fetch(client, now, window)


def has_total(ev):
    return any(q.market.type is MarketType.TOTAL for q in ev.quotes)


async def test_fetch_builds_events_all_sports():
    fake = Fake()
    now = start_of("football") - timedelta(hours=1)  # first football fixtures 1 h ahead
    events = await run(make(), fake, now, 48)
    assert {e.sport for e in events} == {Sport.FOOTBALL, Sport.HOCKEY, Sport.TENNIS}
    football = [e for e in events if e.sport is Sport.FOOTBALL]
    window_end = now + timedelta(hours=2)
    inside = [e for e in football if e.start_time <= window_end]
    assert inside and all(has_total(e) for e in inside)
    assert not any(has_total(e) for e in football if e.start_time > window_end)
    assert fake.count("/matches") == 3
    assert fake.count("/overview") == 3
    assert len(fake.details()) == len(inside)
    assert len(fake.requests) == 3 + 3 + len(inside)


async def test_totals_window_zero_means_no_detail_calls():
    fake = Fake()
    now = start_of("football") - timedelta(hours=1)
    events = await run(make(fortuna_totals_window_hours=0), fake, now, 48)
    assert events
    assert not any(has_total(e) for e in events)
    assert not fake.details()


async def test_far_fetch_includes_totals_for_fixtures_in_totals_window():
    fake = Fake()
    now = start_of("football") - timedelta(hours=1)
    events = await run(make(), fake, now, 48)
    ev = next(e for e in events if e.external_id == "ufo:mtch:1ya-06f")
    assert has_total(ev)


async def test_paging_follows_has_next():
    fake = Fake(matches_has_next=True)
    now = start_of("football") - timedelta(hours=1)
    await run(make(), fake, now, 48)
    pages = [r.url.params["page"] for r in fake.requests if r.url.path.endswith("/matches")]
    assert pages.count("0") == 3 and pages.count("1") == 3
    assert "2" not in pages


async def test_overview_batches_of_40():
    fake = Fake()
    base = fake.matches["football"]["fixtures"][0]
    fake.matches["football"]["fixtures"] = [{**base, "id": f"x{i}"} for i in range(85)]
    now = start_of("football") - timedelta(hours=1)
    await run(make(fortuna_totals_window_hours=0), fake, now, 48)
    calls = [
        r
        for r in fake.requests
        if r.url.path.endswith("/overview") and r.url.params["fixtureIds"].startswith("x")
    ]
    assert [len(r.url.params["fixtureIds"].split(",")) for r in calls] == [40, 40, 5]


@pytest.mark.parametrize(
    "response",
    [httpx.Response(500), httpx.Response(200, content=b"<html>nope</html>")],
)
async def test_http_error_raises_collector_error(response):
    with pytest.raises(CollectorError):
        await run(make(), lambda request: response, datetime.now(UTC), 48)


async def test_unexpected_shape_raises_collector_error():
    with pytest.raises(CollectorError):
        await run(make(), lambda r: httpx.Response(200, json=[1, 2]), datetime.now(UTC), 48)


async def test_requests_are_paced():
    sleeps = []

    async def sleep(delay):
        sleeps.append(delay)

    provider = SettingsProvider(
        Settings(_env_file=None, database_url="sqlite://", fortuna_request_delay_seconds=5)
    )
    collector = FortunaCollector(provider, sleep=sleep)
    now = start_of("football") - timedelta(hours=1)
    await run(collector, Fake(), now, 48)
    assert len(sleeps) >= 5 and all(0 < d <= 5 for d in sleeps)


class DetailFake(Fake):
    """Fake whose detail endpoint answers with a custom response for the first fixture."""

    def __init__(self, bad_response):
        super().__init__()
        self.bad_response = bad_response
        self.bad_id = None

    def __call__(self, request):
        if "/fixture/" in request.url.path and request.url.path.endswith("/markets"):
            self.requests.append(request)
            fid = request.url.path.split("/fixture/")[1].split("/")[0]
            if self.bad_id is None:
                self.bad_id = fid
            if fid == self.bad_id:
                return self.bad_response
            return httpx.Response(200, json=load("fixture_markets_football.json"))
        return super().__call__(request)


@pytest.mark.parametrize(
    "bad", [httpx.Response(404), httpx.Response(200, json={"not": "a list"})]
)
async def test_bad_fixture_detail_drops_only_that_fixture(bad, caplog):
    fake = DetailFake(bad)
    now = start_of("football") - timedelta(hours=1)
    with caplog.at_level("WARNING"):
        events = await run(make(), fake, now, 48)
    assert {e.sport for e in events} == {Sport.FOOTBALL, Sport.HOCKEY, Sport.TENNIS}
    assert fake.bad_id is not None and fake.bad_id not in {e.external_id for e in events}
    assert fake.bad_id in caplog.text
    assert any(has_total(e) for e in events)


@pytest.mark.parametrize("bad", [httpx.Response(500), httpx.Response(503)])
async def test_detail_server_error_still_fails_cycle(bad):
    with pytest.raises(CollectorError):
        await run(make(), DetailFake(bad), start_of("football") - timedelta(hours=1), 48)


async def test_detail_transport_error_still_fails_cycle():
    class Boom(DetailFake):
        def __call__(self, request):
            if "/fixture/" in request.url.path:
                raise httpx.ConnectError("down")
            return super().__call__(request)

    with pytest.raises(CollectorError):
        await run(make(), Boom(httpx.Response(200)), start_of("football") - timedelta(hours=1), 48)


async def test_tournament_names_merged_across_pages():
    fake = Fake(matches_has_next=True)
    football = fake.matches["football"]
    names = {t["id"]: t["name"] for t in football["tournaments"]}
    # page 0 keeps the fixtures but loses the tournament list; page 1 carries it
    page1 = {"tournaments": football["tournaments"], "fixtures": [],
             "pagingInfo": {"hasNext": False}}
    football["tournaments"] = []
    base = fake.__call__

    def handler(request):
        if request.url.path.endswith("/matches") and request.url.params["page"] == "1" \
                and "00" in request.url.path:
            fake.requests.append(request)
            return httpx.Response(200, json=page1)
        return base(request)

    now = start_of("football") - timedelta(hours=1)
    events = await run(make(fortuna_totals_window_hours=0), handler, now, 48)
    leagues = {e.league for e in events if e.sport is Sport.FOOTBALL}
    assert leagues and leagues <= set(names.values()) and "" not in leagues
