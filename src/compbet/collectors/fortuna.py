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
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation

import httpx

from compbet.collectors.base import CollectorError, is_quarter_line, parse_odds
from compbet.config import SettingsProvider
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport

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


def parse_fixtures(payload: dict, now: datetime, window_hours: int) -> list[Fixture]:
    """PREMATCH fixtures of a ``matches`` page starting within ``(now, now + window]``."""
    end = now + timedelta(hours=window_hours)
    tournaments = {t["id"]: (t.get("name") or "").strip() for t in payload.get("tournaments", [])}
    result: list[Fixture] = []
    for fx in payload.get("fixtures", []):
        try:
            fixture = _parse_fixture(fx, tournaments, now, end)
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
        except httpx.HTTPError as exc:
            raise CollectorError(f"Fortuna request failed: {url}: {exc!r}") from exc
        except ValueError as exc:
            raise CollectorError(f"Fortuna returned non-JSON: {url}") from exc

    async def _fixtures(
        self, client: httpx.AsyncClient, sport: Sport, now: datetime, window_hours: int
    ) -> list[Fixture]:
        path = f"/structure/api/v1_0/sport/{SPORT_IDS[sport]}/matches"
        fixtures: list[Fixture] = []
        for page in range(MAX_PAGES):
            params = {"timeFilter": "all", "pageSize": PAGE_SIZE, "page": page}
            payload = await self.get_json(client, path, params)
            if not isinstance(payload, dict) or not isinstance(payload.get("fixtures"), list):
                raise CollectorError(f"Unexpected Fortuna JSON shape: matches {sport.value}")
            fixtures.extend(parse_fixtures(payload, now, window_hours))
            if not (payload.get("pagingInfo") or {}).get("hasNext"):
                return fixtures
        log.warning("Fortuna: %s still had a next page after %d pages", sport.value, MAX_PAGES)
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
                        detail = await self.get_json(
                            client, f"/markets/api/v1_0/fixture/{fx.id}/markets", {}
                        )
                        if not isinstance(detail, list):
                            raise CollectorError("Unexpected Fortuna JSON shape: fixture markets")
                        quotes += parse_totals(detail)
                    event = to_event(fx, quotes)
                    if event is not None:
                        events.append(event)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise CollectorError(f"Unexpected Fortuna JSON shape: {exc!r}") from exc
        return events
