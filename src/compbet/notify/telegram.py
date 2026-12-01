import logging
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import httpx

from compbet.detector import Edge
from compbet.domain import MarketType, Outcome, Sport

log = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"
LOCAL_TZ = ZoneInfo("Europe/Bratislava")
_ICONS = {Sport.FOOTBALL: "⚽", Sport.HOCKEY: "🏒", Sport.TENNIS: "🎾"}
_ONE_X_TWO_LABELS = {Outcome.HOME: "1", Outcome.DRAW: "X", Outcome.AWAY: "2"}


class NotifyError(Exception):
    pass


def _round(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def _num(value: Decimal, places: int) -> str:
    return f"{_round(value, places):f}".replace(".", ",")


def _line(value: Decimal) -> str:
    return format(value.normalize(), "f").replace(".", ",")


def _outcome_label(edge: Edge) -> str:
    if edge.market.type == MarketType.ONE_X_TWO:
        return _ONE_X_TWO_LABELS[edge.outcome]
    if edge.market.type == MarketType.MONEYLINE:
        name = edge.home if edge.outcome == Outcome.HOME else edge.away
        return f"víťaz {name}"
    word = "nad" if edge.outcome == Outcome.OVER else "pod"
    return f"{word} {_line(edge.market.line)}"


def format_alert(edge: Edge, now: datetime) -> str:
    start = edge.start_time.astimezone(LOCAL_TZ).strftime("%d.%m. %H:%M")
    lines = [
        f"{_ICONS[edge.sport]} {edge.home} – {edge.away} ({edge.league}), {start}",
        f"{edge.bookmaker_name}: {_outcome_label(edge)} {_num(edge.sk_odds, 2)}"
        f" | Pinnacle férový {_num(edge.fair_odds, 2)}"
        f" | +{_num(Decimal(repr(edge.edge)) * 100, 1)} %",
    ]
    move = edge.pinnacle_move
    if move is not None:
        minutes = max(0, int((now - move.at).total_seconds() // 60))
        lines.append(
            f"Pinnacle pohyb pred {minutes} min "
            f"({_num(move.old, 2)} → {_num(move.new, 2)})"
        )
    if edge.url is not None:
        lines.append(edge.url)
    return "\n".join(lines)


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str, client: httpx.AsyncClient) -> None:
        self._token = token
        self._chat_id = chat_id
        self._client = client

    @property
    def enabled(self) -> bool:
        return bool(self._token and self._chat_id)

    async def send(self, text: str) -> None:
        if not self._token:
            log.warning("Telegram token not configured; alert not sent")
            return
        try:
            response = await self._client.post(
                f"{TELEGRAM_API}/bot{self._token}/sendMessage",
                json={
                    "chat_id": self._chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                },
            )
        except httpx.HTTPError as exc:
            # the exception carries the token-bearing URL: report only its type, no chaining
            raise NotifyError(f"Telegram request failed: {type(exc).__name__}") from None
        if not 200 <= response.status_code < 300:
            raise NotifyError(f"Telegram sendMessage failed: HTTP {response.status_code}")
