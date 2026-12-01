"""Pinnacle collector (reference "sharp" bookmaker).

Pinnacle's official API closed to the public in July 2025, so this reads the JSON
endpoints the pinnacle.com website itself calls with a guest key (read-only odds).
Recon was done 2026-12-01.

Endpoints (host ``https://guest.api.arcadia.pinnacle.com/0.1``):
  * ``GET /sports/{sportId}/matchups?withSpecials=false`` -> list of matchups (events
    and sub-matchups; specials/props excluded).
  * ``GET /sports/{sportId}/markets/straight?withSpecials=false`` (+ ``primaryOnly=true``
    for football, which keeps only period-0 markets) -> prices, joined by ``matchupId``.
Payload size (measured 2026-12-01, gzip, all 3 sports): without params ~4.4 MB
(soccer matchups 2.5 MB, soccer markets 1.5 MB); with the params above ~0.55 MB, and
matchups are cached in the collector for MATCHUP_TTL, so a steady-state cycle is
~0.3 MB. (primaryOnly must NOT be used for hockey: it drops period 6 regulation markets.)
Sport IDs: soccer/football = 29, hockey = 19, tennis = 33.

Headers: ``X-API-Key`` (guest key), plus browser-like ``User-Agent``, ``Accept``,
``Origin``/``Referer`` = https://www.pinnacle.com.

API key: public guest key used by the site's own JS. It is served by the site's
runtime config: ``GET https://www.pinnacle.com/config/app.json`` ->
``api.haywire.apiKey`` (the JS reads it as ``app.api.haywire.apiKey``). The collector
uses ``Settings.pinnacle_api_key`` / ``PinnacleCollector(api_key=...)`` when given,
otherwise fetches it from that config once and caches it. ``DEFAULT_API_KEY`` is the
value seen at recon time and is the last-resort fallback if the config fetch fails.

Identifying matchups: keep ``type == "matchup"``, ``parent is None`` (children are
corners/bookings/games sub-matchups), ``isLive`` false, home/away participants.
``type == "special"`` (props/futures) is skipped.

Identifying markets (market ``period``: 0 = full game, 1 = first half/set-1,
6 = hockey regulation time (60 min), 8 = soccer "to advance"/other; only open,
non-alternate markets are used):
  * football : period 0 ``moneyline`` (home/away/draw) -> ONE_X_TWO;
               period 0 ``total`` (main line only) -> TOTAL.
  * hockey   : period 6 ``moneyline`` (3-way, regulation time) -> ONE_X_TWO;
               period 0 ``moneyline`` (2-way, incl. OT/shootout) -> MONEYLINE;
               period 6 ``total`` (regulation time) -> TOTAL. (Period 0 totals,
               which include OT, are ignored.)
  * tennis   : period 0 ``moneyline`` (match winner) -> MONEYLINE. Totals (games) skipped.
Spreads, team totals, alternate lines, other periods and quarter lines (x.25/x.75)
are skipped.

Price format: AMERICAN odds (``price`` is e.g. -149 or 413); converted to decimal:
price > 0 -> 1 + price/100, price < 0 -> 1 + 100/|price| (rounded to 4 places).
"""

from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

import httpx

from compbet.collectors.base import CollectorError, is_quarter_line, parse_odds
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport

API_ROOT = "https://guest.api.arcadia.pinnacle.com/0.1"
CONFIG_URL = "https://www.pinnacle.com/config/app.json"
DEFAULT_API_KEY = "CmX2KcMrXuFmNg6YFbmTxE0y9CIrOi0R"  # public guest key, seen 2026-12-01

SPORT_IDS = {Sport.FOOTBALL: 29, Sport.HOCKEY: 19, Sport.TENNIS: 33}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Encoding": "gzip",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://www.pinnacle.com",
    "Referer": "https://www.pinnacle.com/",
}

_ALIGNMENT = {"home": Outcome.HOME, "away": Outcome.AWAY, "draw": Outcome.DRAW}
_TOTAL_SIDE = {"over": Outcome.OVER, "under": Outcome.UNDER}
_FOUR_DP = Decimal("0.0001")


def american_to_decimal(price: int | float) -> Decimal:
    p = Decimal(str(price))
    if p == 0:
        raise ValueError("american price cannot be 0")
    dec = 1 + p / 100 if p > 0 else 1 + 100 / abs(p)
    return parse_odds(dec.quantize(_FOUR_DP, rounding=ROUND_HALF_UP))


def _moneyline_quotes(market: dict, market_type: MarketType, three_way: bool) -> list[Quote]:
    key = MarketKey(market_type)
    by_outcome = {_ALIGNMENT[p["designation"]]: p["price"] for p in market["prices"]}
    expected = {Outcome.HOME, Outcome.AWAY} | ({Outcome.DRAW} if three_way else set())
    if set(by_outcome) != expected:
        return []
    return [Quote(key, o, american_to_decimal(price)) for o, price in by_outcome.items()]


def _total_quotes(market: dict) -> list[Quote]:
    prices = market["prices"]
    line = Decimal(str(prices[0]["points"]))
    if is_quarter_line(line):
        return []
    by_outcome = {_TOTAL_SIDE[p["designation"]]: p["price"] for p in prices}
    if set(by_outcome) != {Outcome.OVER, Outcome.UNDER}:
        return []
    key = MarketKey(MarketType.TOTAL, line)
    return [Quote(key, o, american_to_decimal(price)) for o, price in by_outcome.items()]


def _quotes_for(sport: Sport, markets: list[dict]) -> tuple[Quote, ...]:
    quotes: list[Quote] = []
    seen: set[tuple[str, int]] = set()
    for m in markets:
        if m.get("isAlternate") or m.get("status") != "open":
            continue
        kind, period = m["type"], m["period"]
        if (kind, period) in seen:
            continue
        found: list[Quote] = []
        if kind == "moneyline":
            if sport is Sport.FOOTBALL and period == 0:
                found = _moneyline_quotes(m, MarketType.ONE_X_TWO, three_way=True)
            elif sport is Sport.HOCKEY and period == 6:
                found = _moneyline_quotes(m, MarketType.ONE_X_TWO, three_way=True)
            elif sport is Sport.HOCKEY and period == 0:
                found = _moneyline_quotes(m, MarketType.MONEYLINE, three_way=False)
            elif sport is Sport.TENNIS and period == 0:
                found = _moneyline_quotes(m, MarketType.MONEYLINE, three_way=False)
        elif kind == "total":
            if (sport is Sport.FOOTBALL and period == 0) or (sport is Sport.HOCKEY and period == 6):
                found = _total_quotes(m)
        if found:
            seen.add((kind, period))
            quotes.extend(found)
    return tuple(quotes)


def parse_pinnacle(matchups: list[dict], markets: list[dict], sport: Sport) -> list[ScrapedEvent]:
    """Pure conversion of Pinnacle matchups + straight markets into ScrapedEvents."""
    by_matchup: dict[int, list[dict]] = {}
    for m in markets:
        by_matchup.setdefault(m["matchupId"], []).append(m)

    events: list[ScrapedEvent] = []
    for mu in matchups:
        if mu["type"] != "matchup" or mu.get("parent") is not None or mu["isLive"]:
            continue
        sides = {p["alignment"]: p["name"] for p in mu["participants"]}
        if "home" not in sides or "away" not in sides:
            continue
        quotes = _quotes_for(sport, by_matchup.get(mu["id"], []))
        if not quotes:
            continue
        events.append(
            ScrapedEvent(
                external_id=str(mu["id"]),
                sport=sport,
                league=mu["league"]["name"],
                home=sides["home"],
                away=sides["away"],
                start_time=datetime.fromisoformat(mu["startTime"].replace("Z", "+00:00")),
                quotes=quotes,
            )
        )
    return events


class PinnacleCollector:
    MATCHUP_TTL = timedelta(minutes=7)
    UNKNOWN_REFRESH_MIN_AGE = timedelta(seconds=60)

    def __init__(self, code: str = "pinnacle", name: str = "Pinnacle", api_key: str = "") -> None:
        self.code = code
        self.name = name
        self._api_key = api_key
        self._matchups: dict[Sport, tuple[datetime, list]] = {}

    async def _get_json(
        self, client: httpx.AsyncClient, url: str, headers: dict, params: dict | None = None
    ) -> object:
        try:
            resp = await client.get(url, headers=headers, params=params, timeout=60)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403):
                raise _AuthError(url) from exc
            raise CollectorError(f"Pinnacle request failed: {url}: {exc!r}") from exc
        except httpx.HTTPError as exc:
            raise CollectorError(f"Pinnacle request failed: {url}: {exc!r}") from exc
        except ValueError as exc:
            raise CollectorError(f"Pinnacle returned non-JSON: {url}") from exc

    async def _resolve_api_key(self, client: httpx.AsyncClient) -> str:
        if not self._api_key:
            try:
                cfg = await self._get_json(client, CONFIG_URL, HEADERS)
                self._api_key = cfg["api"]["haywire"]["apiKey"] or DEFAULT_API_KEY
            except (CollectorError, _AuthError, KeyError, TypeError):
                self._api_key = DEFAULT_API_KEY
        return self._api_key

    async def _api_get(
        self, client: httpx.AsyncClient, path: str, params: dict | None = None
    ) -> object:
        """GET an API path; on 401/403 re-resolve the key and retry once."""
        url = f"{API_ROOT}{path}"
        for attempt in (1, 2):
            headers = {**HEADERS, "X-API-Key": await self._resolve_api_key(client)}
            try:
                return await self._get_json(client, url, headers, params)
            except _AuthError:
                self._api_key = ""  # stale key: fetch a fresh one from the site config
                if attempt == 2:
                    raise CollectorError(f"Pinnacle rejected the API key (401/403): {url}") from None
        raise AssertionError("unreachable")

    async def _matchups_for(
        self, client: httpx.AsyncClient, sport: Sport, now: datetime, force: bool = False
    ) -> list:
        cached = self._matchups.get(sport)
        if cached is not None and not force and now - cached[0] < self.MATCHUP_TTL:
            return cached[1]
        matchups = await self._api_get(
            client, f"/sports/{SPORT_IDS[sport]}/matchups", {"withSpecials": "false"}
        )
        if not isinstance(matchups, list):
            raise CollectorError("Unexpected Pinnacle JSON shape: matchups is not a list")
        self._matchups[sport] = (now, matchups)
        return matchups

    async def fetch(
        self, client: httpx.AsyncClient, now: datetime, window_hours: int
    ) -> list[ScrapedEvent]:
        end = now + timedelta(hours=window_hours)
        result: list[ScrapedEvent] = []
        total_matchups = 0
        for sport, sport_id in SPORT_IDS.items():
            matchups = await self._matchups_for(client, sport, now)
            params = {"withSpecials": "false"}
            if sport is Sport.FOOTBALL:
                params["primaryOnly"] = "true"
            markets = await self._api_get(client, f"/sports/{sport_id}/markets/straight", params)
            if not isinstance(markets, list):
                raise CollectorError("Unexpected Pinnacle JSON shape: markets is not a list")
            known = {m.get("id") for m in matchups}
            if (
                any(m.get("matchupId") not in known for m in markets)
                and now - self._matchups[sport][0] >= self.UNKNOWN_REFRESH_MIN_AGE
            ):
                matchups = await self._matchups_for(client, sport, now, force=True)
            total_matchups += len(matchups)
            try:
                events = parse_pinnacle(matchups, markets, sport)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise CollectorError(f"Unexpected Pinnacle JSON shape: {exc!r}") from exc
            result.extend(e for e in events if now < e.start_time <= end)
        if total_matchups == 0:
            raise CollectorError("Pinnacle returned no matchups for any sport")
        return result


class _AuthError(Exception):
    """401/403 from the Pinnacle API (internal; surfaced as CollectorError)."""
