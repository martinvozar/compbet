"""Fortuna.sk (ifortuna.sk) offer API: constants and pure parsing.

Read-only JSON endpoints the ifortuna.sk website itself calls (host ``API_ROOT``):
  * ``/structure/api/v1_0/sport/{id}/matches`` -> ``{"tournaments", "fixtures", "pagingInfo"}``;
  * ``/markets/api/v1_0/fixtures/markets/overview?fixtureIds=...`` -> ``{fixtureId: [market]}``;
  * ``/markets/api/v1_0/fixture/{id}/markets`` -> ``[market]`` (all markets of one fixture).
``startDatetime`` is milliseconds since the epoch (UTC). Outcome ``name`` "1"/"0"/"2" is
home/draw/away; totals use "Menej ako X"/"Viac ako X". A market with any outcome that is not
``displayType == "OPEN"`` or has odds <= 1.00 is dropped as a whole.
"""

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import httpx

from compbet.collectors.base import CollectorError, is_quarter_line, parse_odds
from compbet.config import SettingsProvider
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
from compbet.evaluation import PendingResult

log = logging.getLogger(__name__)

API_ROOT = "https://api.ifortuna.sk/offer"
SITE_ROOT = "https://www.ifortuna.sk"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Origin": SITE_ROOT,
    "Referer": f"{SITE_ROOT}/",
}

SPORT_IDS = {
    Sport.FOOTBALL: "ufo:sprt:00",
    Sport.HOCKEY: "ufo:sprt:0w",
    Sport.TENNIS: "ufo:sprt:0x",
}
_SPORT_BY_ID = {v: k for k, v in SPORT_IDS.items()}

# marketTypeId -> our market type; football totals come from the detail endpoint only
MARKETS: dict[Sport, dict[str, MarketType]] = {
    Sport.FOOTBALL: {"ufo:mtyp:00-00": MarketType.ONE_X_TWO},
    Sport.HOCKEY: {
        "ufo:mtyp:0w-00": MarketType.ONE_X_TWO,
        "ufo:mtyp:0w-0d": MarketType.MONEYLINE,
    },
    Sport.TENNIS: {"ufo:mtyp:0x-01": MarketType.MONEYLINE},
}
TOTAL_MARKET = "ufo:mtyp:00-0u"
OVERVIEW_BATCH = 40
PAGE_SIZE = 500
MAX_PAGES = 20  # safety stop against a paging loop

_NAME_OUTCOME = {"1": Outcome.HOME, "0": Outcome.DRAW, "2": Outcome.AWAY}
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_TOTAL_OUTCOME = {"menej ako": Outcome.UNDER, "viac ako": Outcome.OVER}


@dataclass(frozen=True)
class Fixture:
    id: str
    sport: Sport
    league: str
    home: str
    away: str
    start: datetime
    url: str


def _parse_fixture(fx: dict, tournaments: dict, now: datetime, end: datetime) -> Fixture | None:
    sport = _SPORT_BY_ID.get(fx.get("sportId"))
    if sport is None or fx.get("kind") != "PREMATCH":
        return None
    sides = {p.get("type"): p.get("name") for p in fx.get("participants") or []}
    if not sides.get("HOME") or not sides.get("AWAY") or len(fx["participants"]) != 2:
        return None
    start = datetime.fromtimestamp(fx["startDatetime"] / 1000, UTC)
    if not now < start <= end:
        return None
    url = "/".join(
        [
            f"{SITE_ROOT}/stavkovanie",
            fx["sportSeoName"],
            fx["categorySeoName"],
            fx["tournamentSeoName"],
            fx["seoName"],
        ]
    )
    return Fixture(
        id=fx["id"],
        sport=sport,
        league=tournaments.get(fx.get("tournamentId"), ""),
        home=sides["HOME"],
        away=sides["AWAY"],
        start=start,
        url=url,
    )


def tournament_names(payload: dict) -> dict[str, str]:
    """``{tournament id: name}`` of a ``matches`` page (entries without an id are skipped)."""
    return {
        t["id"]: (t.get("name") or "").strip()
        for t in payload.get("tournaments") or []
        if isinstance(t, dict) and t.get("id")
    }


def parse_fixtures(
    payload: dict,
    now: datetime,
    window_hours: int,
    tournaments: dict[str, str] | None = None,
) -> list[Fixture]:
    """PREMATCH fixtures of a ``matches`` page starting within ``(now, now + window]``.

    ``tournaments`` is the name map merged over all pages of the sport (a fixture's
    tournament may be listed on another page); the page's own tournaments are the default.
    """
    end = now + timedelta(hours=window_hours)
    names = {**tournament_names(payload), **(tournaments or {})}
    result: list[Fixture] = []
    for fx in payload.get("fixtures", []):
        if not isinstance(fx, dict):
            log.warning("Fortuna: skipping non-object fixture %r", str(fx)[:60])
            continue
        try:
            fixture = _parse_fixture(fx, names, now, end)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError):
            log.warning("Fortuna: skipping malformed fixture %r", str(fx.get("id"))[:60])
            continue
        if fixture is not None:
            result.append(fixture)
    return result


def _open_outcomes(market: dict) -> list[dict] | None:
    outcomes = market.get("outcomes") or []
    if not outcomes or any(o.get("displayType") != "OPEN" for o in outcomes):
        return None
    return outcomes


def _outcome_quotes(market: dict, mtype: MarketType) -> list[Quote]:
    outcomes = _open_outcomes(market)
    if outcomes is None:
        return []
    key = MarketKey(mtype)
    expected = {"1", "0", "2"} if mtype is MarketType.ONE_X_TWO else {"1", "2"}
    names = [str(o.get("name")).strip() for o in outcomes]
    if len(names) != len(expected) or set(names) != expected:
        return []
    try:
        return [
            Quote(key, _NAME_OUTCOME[name], parse_odds(o["odds"]))
            for name, o in zip(names, outcomes, strict=True)
        ]
    except (ValueError, KeyError, TypeError):
        return []


def parse_overview(markets: list[dict], sport: Sport) -> tuple[Quote, ...]:
    """Quotes of one fixture's overview markets (1X2 / moneyline per sport)."""
    wanted = MARKETS[sport]
    quotes: list[Quote] = []
    seen: set[MarketKey] = set()
    for market in markets:
        mtype = wanted.get(market.get("marketTypeId"))
        if mtype is None or market.get("kind", "PREMATCH") != "PREMATCH":
            continue
        found = _outcome_quotes(market, mtype)
        if found and found[0].market not in seen:
            seen.add(found[0].market)
            quotes.extend(found)
    return tuple(quotes)


def _total_line(market: dict) -> Decimal | None:
    spec, name = market.get("specifiers"), market.get("name") or ""
    for text in (spec if isinstance(spec, str) else "", name):
        found = _NUMBER.findall(text)
        if found:
            try:
                return Decimal(found[-1].replace(",", "."))
            except InvalidOperation:
                return None
    return None


def _total_quotes(market: dict) -> list[Quote]:
    outcomes = _open_outcomes(market)
    line = _total_line(market)
    if outcomes is None or line is None or is_quarter_line(line) or len(outcomes) != 2:
        return []
    key = MarketKey(MarketType.TOTAL, line)
    quotes: list[Quote] = []
    try:
        for o in outcomes:
            text = " ".join(str(o.get("name")).split()).lower()
            word, _, number = text.rpartition(" ")
            if word not in _TOTAL_OUTCOME or Decimal(number.replace(",", ".")) != line:
                return []
            quotes.append(Quote(key, _TOTAL_OUTCOME[word], parse_odds(o["odds"])))
    except (ValueError, KeyError, TypeError, InvalidOperation):
        return []
    return quotes if {q.outcome for q in quotes} == {Outcome.UNDER, Outcome.OVER} else []


def parse_totals(markets: list[dict]) -> tuple[Quote, ...]:
    """Football TOTAL quotes of one fixture's detail markets (all non-quarter lines)."""
    quotes: list[Quote] = []
    seen: set[MarketKey] = set()
    for market in markets:
        if market.get("marketTypeId") != TOTAL_MARKET:
            continue
        if market.get("kind", "PREMATCH") != "PREMATCH":
            continue
        found = _total_quotes(market)
        if found and found[0].market not in seen:
            seen.add(found[0].market)
            quotes.extend(found)
    return tuple(quotes)


def to_event(fx: Fixture, quotes: tuple[Quote, ...]) -> ScrapedEvent | None:
    if not quotes:
        return None
    return ScrapedEvent(
        external_id=fx.id,
        sport=fx.sport,
        league=fx.league,
        home=fx.home,
        away=fx.away,
        start_time=fx.start,
        quotes=quotes,
        url=fx.url,
    )


class NotFoundError(CollectorError):
    """HTTP 404 from the offer API (e.g. a fixture that disappeared meanwhile)."""


class FortunaCollector:
    """Fortuna.sk collector: paged ``matches`` + overview batches + near-term football totals."""

    def __init__(
        self,
        provider: SettingsProvider,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.code = "fortuna_sk"
        self.name = "Fortuna"
        self._provider = provider
        self._sleep = sleep
        self._last_request: float | None = None

    async def _pace(self) -> None:
        """Sequential requests, at least ``fortuna_request_delay_seconds`` apart."""
        delay = self._provider.current().fortuna_request_delay_seconds
        if delay > 0 and self._last_request is not None:
            wait = delay - (time.monotonic() - self._last_request)
            await self._sleep(max(wait, 0.0))
        self._last_request = time.monotonic()

    async def get_json(self, client: httpx.AsyncClient, path: str, params: dict) -> object:
        """Paced GET of an offer API path; CollectorError on HTTP errors or non-JSON."""
        url = f"{API_ROOT}{path}"
        await self._pace()
        try:
            resp = await client.get(url, headers=HEADERS, params=params, timeout=60)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise NotFoundError(f"Fortuna 404: {url}") from exc
            raise CollectorError(f"Fortuna request failed: {url}: {exc!r}") from exc
        except httpx.HTTPError as exc:
            raise CollectorError(f"Fortuna request failed: {url}: {exc!r}") from exc
        except ValueError as exc:
            raise CollectorError(f"Fortuna returned non-JSON: {url}") from exc

    async def _fixtures(
        self, client: httpx.AsyncClient, sport: Sport, now: datetime, window_hours: int
    ) -> list[Fixture]:
        path = f"/structure/api/v1_0/sport/{SPORT_IDS[sport]}/matches"
        pages: list[dict] = []
        for page in range(MAX_PAGES):
            params = {"timeFilter": "all", "pageSize": PAGE_SIZE, "page": page}
            payload = await self.get_json(client, path, params)
            if not isinstance(payload, dict) or not isinstance(payload.get("fixtures"), list):
                raise CollectorError(f"Unexpected Fortuna JSON shape: matches {sport.value}")
            pages.append(payload)
            if not (payload.get("pagingInfo") or {}).get("hasNext"):
                break
        else:
            log.warning("Fortuna: %s still had a next page after %d pages", sport.value, MAX_PAGES)
        names: dict[str, str] = {}
        for payload in pages:
            names.update(tournament_names(payload))
        fixtures: list[Fixture] = []
        for payload in pages:
            fixtures.extend(parse_fixtures(payload, now, window_hours, names))
        return fixtures

    async def _overview(
        self, client: httpx.AsyncClient, fixtures: list[Fixture]
    ) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for i in range(0, len(fixtures), OVERVIEW_BATCH):
            ids = ",".join(f.id for f in fixtures[i : i + OVERVIEW_BATCH])
            payload = await self.get_json(
                client, "/markets/api/v1_0/fixtures/markets/overview", {"fixtureIds": ids}
            )
            if not isinstance(payload, dict):
                raise CollectorError("Unexpected Fortuna JSON shape: overview")
            out.update(payload)
        return out

    async def fetch(
        self, client: httpx.AsyncClient, now: datetime, window_hours: int
    ) -> list[ScrapedEvent]:
        totals_hours = self._provider.current().fortuna_totals_window_hours
        totals_end = now + timedelta(hours=totals_hours)
        events: list[ScrapedEvent] = []
        try:
            for sport in SPORT_IDS:
                fixtures = await self._fixtures(client, sport, now, window_hours)
                overview = await self._overview(client, fixtures)
                for fx in fixtures:
                    quotes = parse_overview(overview.get(fx.id) or [], sport)
                    if sport is Sport.FOOTBALL and totals_hours > 0 and fx.start <= totals_end:
                        try:
                            detail = await self.get_json(
                                client, f"/markets/api/v1_0/fixture/{fx.id}/markets", {}
                            )
                        except NotFoundError:
                            log.warning("Fortuna: fixture %s has no detail (404), dropped", fx.id)
                            continue
                        if not isinstance(detail, list):
                            log.warning(
                                "Fortuna: fixture %s detail has an unexpected shape, dropped",
                                fx.id,
                            )
                            continue
                        quotes += parse_totals(detail)
                    event = to_event(fx, quotes)
                    if event is not None:
                        events.append(event)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise CollectorError(f"Unexpected Fortuna JSON shape: {exc!r}") from exc
        return events


# --- results --------------------------------------------------------------------------
# ``/result/api/v1_0/sport/{id}/tournaments?date=D`` -> ``{"tournaments": [{id, name}]}``;
# ``/result/api/v1_0/tournament/{tid}/fixtures?date=D&overviewMarkets=true`` ->
# ``{"fixtures": [{id, score, note}], "markets": [{fixtureId, marketTypeId, outcomes}]}``,
# outcome ``result`` WINNING/LOSING. D is the Europe/Bratislava date of the event start.

BRATISLAVA = ZoneInfo("Europe/Bratislava")
_OUTCOME_NAME = {v: k for k, v in _NAME_OUTCOME.items()}
_RESULT = {"WINNING": "win", "LOSING": "loss", "VOIDED": "void"}


def _result_market_id(sport: Sport, market_type: MarketType) -> str | None:
    for type_id, mtype in MARKETS.get(sport, {}).items():
        if mtype is market_type:
            return type_id
    return None


def _settle_total(fixture: dict, p: PendingResult) -> str | None:
    if p.sport is not Sport.FOOTBALL or p.line is None or p.sk_outcome not in (
        Outcome.OVER,
        Outcome.UNDER,
    ):
        log.warning("Fortuna: no total result rule for %s %s", p.sport.value, p.sk_outcome.value)
        return "unknown"
    if fixture.get("note"):
        log.warning(
            "Fortuna: fixture %s has note %r, total unknown", p.external_id, fixture["note"]
        )
        return "unknown"
    score = fixture.get("score") or {}
    home, away = score.get("homeScore"), score.get("awayScore")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (home, away)):
        return None
    goals = Decimal(home + away)
    if goals == p.line:
        return "void"
    over_wins = goals > p.line
    return "win" if over_wins == (p.sk_outcome is Outcome.OVER) else "loss"


def settle_fortuna(fixture: dict, markets: list[dict], p: PendingResult) -> str | None:
    """win/loss/void/unknown of one pending alert from a result fixture; None = not known yet.

    1X2/moneyline use the outcome ``result`` of the collector's market type; football totals
    are computed from ``score`` (a fixture ``note`` makes them unknown).
    """
    if p.market_type is MarketType.TOTAL:
        return _settle_total(fixture, p)
    type_id = _result_market_id(p.sport, p.market_type)
    name = _OUTCOME_NAME.get(p.sk_outcome)
    if type_id is None or name is None:
        log.warning(
            "Fortuna: no result market for %s %s %s",
            p.sport.value, p.market_type.value, p.sk_outcome.value,
        )
        return "unknown"
    fixture_id = fixture.get("id")
    market = next(
        (
            m
            for m in markets
            if m.get("fixtureId") == fixture_id and m.get("marketTypeId") == type_id
        ),
        None,
    )
    if market is None:
        return None
    outcome = next(
        (o for o in market.get("outcomes") or [] if str(o.get("name")).strip() == name), None
    )
    if outcome is None or outcome.get("result") is None:
        return None
    result = _RESULT.get(outcome["result"])
    if result is None:
        log.warning("Fortuna: unknown outcome result %r for %s", outcome["result"], fixture_id)
        return "unknown"
    return result


class FortunaResultSource:
    """Fortuna results: tournament (by league name) -> fixtures of date D, then D+1."""

    bookmaker_code = "fortuna_sk"

    def __init__(
        self, collector: FortunaCollector, client: httpx.AsyncClient, lock: asyncio.Lock
    ) -> None:
        self._collector = collector
        self._client = client
        self._lock = lock
        # caches live as long as this instance (one per settle run, shared by its events)
        self._tournaments: dict[tuple[Sport, date], list[dict]] = {}
        self._fixtures: dict[tuple[str, date], dict] = {}

    async def _get(self, path: str, params: dict) -> object:
        async with self._lock:  # one request at a time, shared with the collector loops
            return await self._collector.get_json(self._client, path, params)

    async def results(self, pending: list[PendingResult]) -> dict[int, str | None]:
        out: dict[int, str | None] = {p.alert_id: None for p in pending}
        found: dict[tuple, tuple[dict, list[dict]] | None] = {}
        for p in pending:
            day = p.start.astimezone(BRATISLAVA).date()
            key = (p.sport, p.league, p.external_id, day)
            try:
                if key not in found:
                    found[key] = await self._find(p, day)
                    if found[key] is None:
                        # warn on the first lookup only; retries are routine (DEBUG)
                        log.log(
                            logging.WARNING if p.tries == 0 else logging.DEBUG,
                            "Fortuna: no result for %s (%s, %s) around %s",
                            p.external_id, p.sport.value, p.league, day,
                        )
            except CollectorError as exc:
                log.warning("Fortuna result fetch failed for %s: %s", p.external_id, exc)
                return out
            hit = found[key]
            if hit is not None:
                out[p.alert_id] = settle_fortuna(hit[0], hit[1], p)
        return out

    async def _find(self, p: PendingResult, day: date) -> tuple[dict, list[dict]] | None:
        league = p.league.strip()
        tournaments, fixtures = self._tournaments, self._fixtures
        for d in (day, day + timedelta(days=1), day - timedelta(days=1)):
            if (p.sport, d) not in tournaments:
                payload = await self._get(
                    f"/result/api/v1_0/sport/{SPORT_IDS[p.sport]}/tournaments",
                    {"date": d.isoformat(), "overviewMarkets": "false"},
                )
                if not isinstance(payload, dict) or not isinstance(
                    payload.get("tournaments", []), list
                ):
                    raise CollectorError("Unexpected Fortuna JSON shape: result tournaments")
                tournaments[(p.sport, d)] = payload.get("tournaments", [])
            for t in tournaments[(p.sport, d)]:
                if not isinstance(t, dict) or (t.get("name") or "").strip() != league:
                    continue
                tid = t.get("id")
                if (tid, d) not in fixtures:
                    payload = await self._get(
                        f"/result/api/v1_0/tournament/{tid}/fixtures",
                        {"date": d.isoformat(), "overviewMarkets": "true"},
                    )
                    if (
                        not isinstance(payload, dict)
                        or not isinstance(payload.get("fixtures", []), list)
                        or not isinstance(payload.get("markets", []), list)
                    ):
                        raise CollectorError("Unexpected Fortuna JSON shape: result fixtures")
                    fixtures[(tid, d)] = payload
                payload = fixtures[(tid, d)]
                for fx in payload.get("fixtures", []):
                    if fx.get("id") == p.external_id:
                        markets = [
                            m for m in payload.get("markets", []) if m.get("fixtureId") == fx["id"]
                        ]
                        return fx, markets
        return None
