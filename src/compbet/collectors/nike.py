"""Niké.sk collector (Slovak bookmaker).

Reads the JSON endpoints the nike.sk website itself calls (read-only, no login, no cookies
were required at recon time, 2026-12-01). Tipsport.sk sits behind a Cloudflare challenge
(HTTP 403), so Niké was chosen instead.

Host ``https://www.nike.sk/api-gw/nikeone/v1`` ("nikeone" gateway used by the SPA):
  * ``GET /menu`` -> sport/country/tournament tree; leaf ``boxId`` ("bi-<sport>-<tournament>-
    <n>") identifies a tournament box. Sport ids: football 1, hockey 3, tennis 7. ~19 KB gz,
    cached for MENU_TTL.
  * ``GET /boxes/search/mobile?boxId=<id,id,...>&prematch=true&live=false&results=false
    &minutes=<window minutes>&channel=Mobile`` -> events + bets of the *shortcut* market of
    each box (football 361 "Zapas" 1X2, hockey 363 "Zapas" 1X2, tennis 367 "Vitaz zapasu").
    ``minutes`` filters server-side to events starting within that many minutes, which keeps
    the payload small. At most ~100 box ids per request are accepted (>=120 -> HTTP 400), so
    ids are chunked by 60.
  * ``GET /boxes/search/portal?boxId=<one box>&boxMarket=<box>||<marketId>,...`` (same flags)
    -> all bets of the requested extra markets for one box (a single box per request; HTTP 400
    if the box does not offer a requested market, which is treated as "not offered").
Response shape: ``{"boxes": [...], "bets": [...], "markets": [...], "sportEvents": [...]}``.
``sportEvents[]``: ``sportEventId``, ``participants`` [home, away], ``expiration`` (ISO with
offset, e.g. ``2026-12-02T20:30:00+01:00``), ``tournamentName``, ``isLive``, ``matchTemplate``
("H2H" for normal matches). ``bets[]``: one per market (per line for totals), with
``marketId``, ``sportEventId``, ``game`` ("Prematch"), ``bettingState`` ("RUNNING"),
``betParams`` (the total line, e.g. ``["2.5"]``) and ``selectionGrid`` (row 0 holds the
selections: ``tip`` 49 = home/"menej ako" (under), 88 = draw, 50 = away/"viac ako" (over);
``odds`` are DECIMAL numbers; ``enabled``/``locked`` flag suspended selections).

Markets used (market ids, Slovak labels):
  * football: 361 "Zapas" (regulation-time 1X2) -> ONE_X_TWO; 3675 "Pocet golov v zapase"
    (full-game total, every line) -> TOTAL.
  * hockey:   363 "Zapas" (3-way, regulation time) -> ONE_X_TWO; 324 "Vitaz zapasu do
    rozhodnutia" (2-way, incl. OT/shootout) -> MONEYLINE. 4135 "Pocet golov v zapase" is NOT
    emitted (HOCKEY_TOTALS_ENABLED = False): its label does not say regulation time, and the
    ruling is to emit hockey totals only when they are explicitly regulation time. 2510
    "Pocet golov do rozhodnutia" (incl. OT) is ignored.
  * tennis:   367 "Vitaz zapasu" (match winner) -> MONEYLINE.
Skipped: double chance, halves/periods, team totals, handicaps, outrights (e.g. 10330
"Celkovo - Vitaz"), live events, quarter lines (x.25/x.75), and any market with a suspended
(locked/disabled), non-running or odds <= 1.00 selection (the whole market is dropped).

Times: ``expiration`` carries a UTC offset (Bratislava, +01:00/+02:00) and is converted to
UTC; a naive timestamp is interpreted as Europe/Bratislava local time.
Match page: ``https://www.nike.sk/tipovanie/zapas/<sportEventId>``.

Session: no cookie was needed, but the site is fronted by an F5 gateway that sets cookies on
the homepage. On 401/403 the collector GETs the homepage (cookies land in the shared httpx
client) and retries the request once; a second 401/403 raises CollectorError.

Pacing: requests are sequential, >= request_delay (0.25 s) apart; the portal is only called
for boxes with an event inside the window. Payload ~0.13 MB per 6 h cycle, ~0.6 MB per 48 h.
"""

import asyncio
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import httpx

from compbet.collectors.base import CollectorError, is_quarter_line, parse_odds
from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport

HOME_URL = "https://www.nike.sk/"
API_ROOT = "https://www.nike.sk/api-gw/nikeone/v1"
MATCH_URL = "https://www.nike.sk/tipovanie/zapas/{}"
BRATISLAVA = ZoneInfo("Europe/Bratislava")

SPORT_IDS = {Sport.FOOTBALL: 1, Sport.HOCKEY: 3, Sport.TENNIS: 7}
BOX_CHUNK = 60

# Hockey total 4135 is labelled "Počet gólov v zápase" without saying "regulation time" (no
# "základná hracia doba" / "bez predĺženia"), so it is not emitted until that is confirmed.
# Enabling it also requires a (Sport.HOCKEY, MarketType.TOTAL) entry in RESULT_MARKETS,
# otherwise its alerts could never be settled.
HOCKEY_TOTALS_ENABLED = False

# marketId -> (market type, three_way)
_MARKETS: dict[Sport, dict[str, tuple[MarketType, bool]]] = {
    Sport.FOOTBALL: {"361": (MarketType.ONE_X_TWO, True), "3675": (MarketType.TOTAL, False)},
    Sport.HOCKEY: {
        "363": (MarketType.ONE_X_TWO, True),
        "324": (MarketType.MONEYLINE, False),
    },
    Sport.TENNIS: {"367": (MarketType.MONEYLINE, False)},
}
# markets not in the box's shortcut list, fetched per box from the portal endpoint
_EXTRA_MARKETS = {Sport.FOOTBALL: ("3675",), Sport.HOCKEY: ("324",)}
_HOCKEY_TOTAL_MARKET = "4135"

_TIP_OUTCOME = {"49": Outcome.HOME, "88": Outcome.DRAW, "50": Outcome.AWAY}
_TOTAL_TIP = {"49": (Outcome.UNDER, "menej"), "50": (Outcome.OVER, "viac")}

# (sport, market type) -> Niké market id that settles it (regulation-time 1X2 where 3-way)
RESULT_MARKETS: dict[tuple[Sport, MarketType], str] = {
    (Sport.FOOTBALL, MarketType.ONE_X_TWO): "361",
    (Sport.FOOTBALL, MarketType.TOTAL): "3675",
    (Sport.HOCKEY, MarketType.ONE_X_TWO): "363",
    (Sport.HOCKEY, MarketType.MONEYLINE): "324",
    (Sport.TENNIS, MarketType.MONEYLINE): "367",
}
_OUTCOME_TIP = {
    Outcome.HOME: "49",
    Outcome.UNDER: "49",
    Outcome.DRAW: "88",
    Outcome.AWAY: "50",
    Outcome.OVER: "50",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Encoding": "gzip",
    "Accept-Language": "sk-SK,sk;q=0.9,en;q=0.8",
    "Content-Language": "sk",
    "Referer": "https://www.nike.sk/tipovanie",
}


def _parse_time(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=BRATISLAVA)
    return dt.astimezone(ZoneInfo("UTC"))


def _selections(bet: dict, expected_tips: set[str]) -> dict[str, dict] | None:
    row = bet["selectionGrid"][0]
    by_tip = {str(s["tip"]): s for s in row}
    if set(by_tip) != expected_tips:
        return None
    for s in by_tip.values():
        if s.get("type") != "selection" or not s.get("enabled") or s.get("locked"):
            return None
    return by_tip


def _bet_quotes(bet: dict, mtype: MarketType, three_way: bool) -> list[Quote]:
    try:
        if mtype is MarketType.TOTAL:
            sels = _selections(bet, {"49", "50"})
            line = Decimal(str(bet["betParams"][0]))
            if sels is None or is_quarter_line(line):
                return []
            key = MarketKey(MarketType.TOTAL, line)
            quotes = []
            for tip, (outcome, word) in _TOTAL_TIP.items():
                if not sels[tip]["name"].lower().startswith(word):
                    return []
                quotes.append(Quote(key, outcome, parse_odds(sels[tip]["odds"])))
            return quotes
        sels = _selections(bet, {"49", "88", "50"} if three_way else {"49", "50"})
        if sels is None:
            return []
        key = MarketKey(mtype)
        return [Quote(key, _TIP_OUTCOME[t], parse_odds(s["odds"])) for t, s in sels.items()]
    except (ValueError, InvalidOperation, IndexError):
        return []  # odds <= 1.00, bad line: drop the whole market


def parse_nike(payload: dict, sport: Sport) -> list[ScrapedEvent]:
    """Pure conversion of merged Niké ``boxes/search`` payloads into ScrapedEvents."""
    markets = dict(_MARKETS[sport])
    if sport is Sport.HOCKEY and HOCKEY_TOTALS_ENABLED:
        markets[_HOCKEY_TOTAL_MARKET] = (MarketType.TOTAL, False)
    bets_by_event: dict[str, list[dict]] = defaultdict(list)
    for bet in payload["bets"]:
        if bet.get("game") == "Prematch" and bet.get("bettingState") == "RUNNING":
            bets_by_event[bet["sportEventId"]].append(bet)

    events: list[ScrapedEvent] = []
    for ev in payload["sportEvents"]:
        if str(ev.get("sportId")) != str(SPORT_IDS[sport]) or ev.get("isLive"):
            continue
        participants = ev.get("participants") or []
        if len(participants) != 2 or ev.get("matchTemplate", "H2H") != "H2H":
            continue
        quotes: list[Quote] = []
        seen: set[MarketKey] = set()
        for bet in bets_by_event.get(ev["sportEventId"], []):
            spec = markets.get(bet["marketId"])
            if spec is None:
                continue
            found = _bet_quotes(bet, *spec)
            if found and found[0].market not in seen:
                seen.add(found[0].market)
                quotes.extend(found)
        if not quotes:
            continue
        events.append(
            ScrapedEvent(
                external_id=ev["sportEventId"],
                sport=sport,
                league=(ev.get("tournamentName") or "").strip(),
                home=participants[0],
                away=participants[1],
                start_time=_parse_time(ev["expiration"]),
                quotes=tuple(quotes),
                url=MATCH_URL.format(ev["sportEventId"]),
            )
        )
    return events


def result_tip(outcome: Outcome) -> str:
    """Niké selection ``tip`` of an outcome; ValueError for an unmapped outcome."""
    try:
        return _OUTCOME_TIP[outcome]
    except KeyError:
        raise ValueError(f"No Niké tip for outcome {outcome!r}") from None


def find_result(
    bets: list[dict], market_id: str, line: Decimal | None, tip: str
) -> tuple[str, object] | None:
    """Settlement of one selection: ``("finished", winState)`` or None when not (yet) known.

    ``winState`` is e.g. "Win"/"Losing", or None for a void (push) selection. For totals
    (``line`` given) the bet is matched on ``Decimal(betParams[0]) == line``.
    """
    for bet in bets:
        if bet.get("marketId") != market_id:
            continue
        if line is not None:
            try:
                if Decimal(str(bet["betParams"][0])) != line:
                    continue
            except (KeyError, IndexError, InvalidOperation):
                continue
        if bet.get("bettingState") != "FINISHED":
            return None
        for sel in bet["selectionGrid"][0]:
            if str(sel.get("tip")) == tip:
                return "finished", sel.get("winState")
        return None
    return None


def merge_payloads(*payloads: dict) -> dict:
    """Concatenate several search responses, de-duplicating boxes, bets and events."""
    merged: dict[str, dict] = {"boxes": {}, "bets": {}, "sportEvents": {}}
    keys = {"boxes": "boxId", "bets": "betId", "sportEvents": "sportEventId"}
    for payload in payloads:
        for name, key in keys.items():
            for item in payload.get(name, []):
                merged[name].setdefault(item[key], item)
    return {name: list(items.values()) for name, items in merged.items()}


class _AuthError(Exception):
    """401/403 from nike.sk (internal; surfaced as CollectorError)."""


class _BadRequest(Exception):
    """HTTP 400: the box does not offer the requested market."""


class NikeCollector:
    MENU_TTL = timedelta(hours=1)
    MISSING_TTL = timedelta(minutes=10)  # a 400 may be transient: retry soon

    def __init__(
        self,
        code: str = "nike_sk",
        name: str = "Niké",
        request_delay: float = 0.25,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.code = code
        self.name = name
        self._delay = request_delay
        self._sleep = sleep
        self._last_request: float | None = None
        self._menu: tuple[datetime, dict[Sport, list[str]]] | None = None
        self._missing: dict[tuple[str, str], datetime] = {}  # (box, market) -> when seen absent

    async def _pace(self) -> None:
        """Sequential requests, at least ``request_delay`` seconds apart."""
        if self._delay > 0 and self._last_request is not None:
            wait = self._delay - (time.monotonic() - self._last_request)
            await self._sleep(max(wait, 0.0))
        self._last_request = time.monotonic()

    async def _request(self, client: httpx.AsyncClient, path: str, params: dict) -> object:
        url = f"{API_ROOT}{path}"
        await self._pace()
        try:
            resp = await client.get(url, headers=HEADERS, params=params, timeout=60)
            if resp.status_code in (401, 403):
                raise _AuthError(url)
            if resp.status_code == 400:
                raise _BadRequest(url)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as exc:
            raise CollectorError(f"Niké request failed: {url}: {exc!r}") from exc
        except ValueError as exc:
            raise CollectorError(f"Niké returned non-JSON: {url}") from exc

    async def _get(
        self, client: httpx.AsyncClient, path: str, params: dict, missing_ok: bool = False
    ) -> object:
        """GET an API path; on 401/403 re-acquire the session once and retry once.

        HTTP 400 raises _BadRequest when ``missing_ok`` (box lacks the market), else CollectorError.
        """
        for attempt in (1, 2):
            try:
                return await self._request(client, path, params)
            except _AuthError:
                if attempt == 2:
                    raise CollectorError(f"Niké rejected the session (401/403): {path}") from None
                try:
                    await self._pace()
                    await client.get(HOME_URL, headers=HEADERS, timeout=60)
                except httpx.HTTPError as exc:
                    raise CollectorError(f"Niké session refresh failed: {exc!r}") from exc
            except _BadRequest:
                if missing_ok:
                    raise
                raise CollectorError(f"Niké rejected the request (400): {path}") from None
        raise AssertionError("unreachable")

    async def _box_ids(self, client: httpx.AsyncClient, now: datetime) -> dict[Sport, list[str]]:
        if self._menu is not None and now - self._menu[0] < self.MENU_TTL:
            return self._menu[1]
        menu = await self._get(client, "/menu", {"channel": "Mobile"})
        if not isinstance(menu, dict) or not isinstance(menu.get("items"), list):
            raise CollectorError("Unexpected Niké JSON shape: menu has no items")
        boxes: dict[Sport, list[str]] = {}
        for sport, sport_id in SPORT_IDS.items():
            found: dict[str, None] = {}

            def walk(node: dict, found: dict[str, None] = found) -> None:
                box_id = node.get("boxId") or ""
                if box_id and "null" not in box_id:
                    found[box_id] = None
                for child in node.get("items", []):
                    walk(child)

            for top in menu["items"]:
                if top.get("sportId") == sport_id:
                    walk(top)
            if not found:
                raise CollectorError(f"Unexpected Niké JSON shape: no boxes for {sport.value}")
            boxes[sport] = list(found)
        self._menu = (now, boxes)
        return boxes

    @staticmethod
    def _check_shape(payload: object) -> dict:
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("bets"), list)
            or not isinstance(payload.get("sportEvents"), list)
        ):
            raise CollectorError("Unexpected Niké JSON shape: missing bets/sportEvents")
        return payload

    async def _extra_markets(
        self,
        client: httpx.AsyncClient,
        sport: Sport,
        boxes: list[dict],
        in_window: set[str],
        flags: dict,
        now: datetime,
    ) -> list[dict]:
        wanted = list(_EXTRA_MARKETS.get(sport, ()))
        if sport is Sport.HOCKEY and HOCKEY_TOTALS_ENABLED:
            wanted.append(_HOCKEY_TOTAL_MARKET)
        out: list[dict] = []
        for box in boxes:
            if not in_window.intersection(box.get("sportEventIds") or ()):
                continue  # no event inside the window in this box: nothing to ask for
            box_id = box["boxId"]
            todo = [
                m
                for m in wanted
                if now - self._missing.get((box_id, m), datetime.min.replace(tzinfo=now.tzinfo))
                >= self.MISSING_TTL
            ]
            for group in ([todo] if len(todo) > 1 else []) + [[m] for m in todo]:
                params = {**flags, "boxId": box_id, "boxMarket": ",".join(f"{box_id}||{m}" for m in group)}
                try:
                    out.append(self._check_shape(await self._get(client, "/boxes/search/portal", params, missing_ok=True)))
                    break  # the combined request succeeded; skip the single-market fallbacks
                except _BadRequest:
                    if len(group) == 1:
                        self._missing[(box_id, group[0])] = now
        return out

    async def fetch(
        self, client: httpx.AsyncClient, now: datetime, window_hours: int
    ) -> list[ScrapedEvent]:
        end = now + timedelta(hours=window_hours)
        flags = {
            "prematch": "true",
            "live": "false",
            "results": "false",
            "minutes": str(window_hours * 60),
            "channel": "Mobile",
        }
        all_boxes = await self._box_ids(client, now)
        result: list[ScrapedEvent] = []
        raw_events = parsed_events = 0
        for sport, ids in all_boxes.items():
            payloads: list[dict] = []
            for i in range(0, len(ids), BOX_CHUNK):
                params = {**flags, "boxId": ",".join(ids[i : i + BOX_CHUNK])}
                payloads.append(
                    self._check_shape(await self._get(client, "/boxes/search/mobile", params))
                )
            boxes = [b for p in payloads for b in p.get("boxes", [])]
            try:
                in_window = {
                    ev["sportEventId"]
                    for p in payloads
                    for ev in p["sportEvents"]
                    if now < _parse_time(ev["expiration"]) <= end
                }
                payloads += await self._extra_markets(client, sport, boxes, in_window, flags, now)
                merged = merge_payloads(*payloads)
                raw_events += len(merged["sportEvents"])
                events = parse_nike(merged, sport)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise CollectorError(f"Unexpected Niké JSON shape: {exc!r}") from exc
            parsed_events += len(events)
            result.extend(e for e in events if now < e.start_time <= end)
        if raw_events == 0:
            raise CollectorError("Niké returned no events for any sport")
        if parsed_events == 0:
            raise CollectorError("Niké returned events but none could be parsed (schema change?)")
        return result

    async def fetch_result_bets(
        self, client: httpx.AsyncClient, sport_event_id: str, needed: set[str]
    ) -> list[dict]:
        """Bets of one event incl. settled markets; extended markets are fetched only if needed."""
        try:
            first = self._check_shape(
                await self._get(client, "/boxes/sport-events", {"sportEventId": sport_event_id})
            )
            payloads = [first]
            if not needed.issubset({b["marketId"] for b in first["bets"]}):
                for box in first.get("boxes", []):
                    if sport_event_id not in (box.get("sportEventIds") or ()):
                        continue
                    params = {
                        "boxId": box["boxId"],
                        "hideCollapsedMarkets": "true",
                        "sportEventId": sport_event_id,
                    }
                    payloads.append(
                        self._check_shape(
                            await self._get(client, "/boxes/extended/sport-event-id", params)
                        )
                    )
            return merge_payloads(*payloads)["bets"]
        except (KeyError, TypeError, AttributeError) as exc:
            raise CollectorError(f"Unexpected Niké JSON shape: {exc!r}") from exc
