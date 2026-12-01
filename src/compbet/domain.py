from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum


class Sport(StrEnum):
    FOOTBALL = "football"
    HOCKEY = "hockey"
    TENNIS = "tennis"


class MarketType(StrEnum):
    ONE_X_TWO = "1x2"  # regulation time
    MONEYLINE = "moneyline"  # incl. OT / match winner
    TOTAL = "total"


class Outcome(StrEnum):
    HOME = "home"
    DRAW = "draw"
    AWAY = "away"
    OVER = "over"
    UNDER = "under"


@dataclass(frozen=True)
class MarketKey:
    type: MarketType
    line: Decimal | None = None

    def __post_init__(self) -> None:
        if self.type == MarketType.TOTAL and self.line is None:
            raise ValueError("TOTAL market requires a line")
        if self.type != MarketType.TOTAL and self.line is not None:
            raise ValueError(f"{self.type} market must not have a line")


@dataclass(frozen=True)
class Quote:
    market: MarketKey
    outcome: Outcome
    odds: Decimal


@dataclass(frozen=True)
class ScrapedEvent:
    external_id: str
    sport: Sport
    league: str
    home: str
    away: str
    start_time: datetime
    quotes: tuple[Quote, ...]
    url: str | None = None

    def __post_init__(self) -> None:
        if self.start_time.tzinfo is None:
            raise ValueError("start_time must be timezone-aware")
