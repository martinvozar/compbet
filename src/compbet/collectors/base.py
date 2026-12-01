from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol

import httpx

from compbet.domain import ScrapedEvent


class CollectorError(Exception):
    """A collector could not fetch or understand a bookmaker's response."""


class Collector(Protocol):
    code: str
    name: str

    async def fetch(
        self, client: httpx.AsyncClient, now: datetime, window_hours: int
    ) -> list[ScrapedEvent]:
        """Events with now < start_time <= now + window_hours.

        Raises CollectorError on HTTP error, non-JSON or unexpected JSON shape.
        """
        ...


def parse_odds(value: str | float | int) -> Decimal:
    """Parse decimal odds ("2,45", "2.45", 2.45). Raises ValueError if <= 1.0."""
    try:
        if isinstance(value, str):
            odds = Decimal(value.strip().replace(",", "."))
        else:
            odds = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"invalid odds: {value!r}") from exc
    if not odds.is_finite() or odds <= 1:
        raise ValueError(f"odds must be > 1.0, got {value!r}")
    return odds


def is_quarter_line(line: Decimal) -> bool:
    """True for Asian quarter lines (x.25 / x.75)."""
    return (line * 4) % 2 != 0
