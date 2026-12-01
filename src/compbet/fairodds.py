from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from compbet.domain import MarketType, Outcome

REQUIRED_OUTCOMES: dict[MarketType, tuple[Outcome, ...]] = {
    MarketType.ONE_X_TWO: (Outcome.HOME, Outcome.DRAW, Outcome.AWAY),
    MarketType.MONEYLINE: (Outcome.HOME, Outcome.AWAY),
    MarketType.TOTAL: (Outcome.OVER, Outcome.UNDER),
}

_PLACES = Decimal("0.0001")


def remove_margin(odds: Sequence[Decimal]) -> list[Decimal]:
    """Return margin-free (fair) odds using proportional normalisation.

    Each implied probability 1/odds_i is divided by the book total, so the
    fair odds are odds_i * book_total, rounded to 4 decimal places.
    """
    if len(odds) < 2:
        raise ValueError("at least two odds are required")
    if any(o <= 1 for o in odds):
        raise ValueError("all odds must be greater than 1")

    book_total = sum((Decimal(1) / o for o in odds), Decimal(0))
    return [(o * book_total).quantize(_PLACES, ROUND_HALF_UP) for o in odds]


def edge(offered: Decimal, fair: Decimal) -> float:
    """Relative value of the offered odds against fair odds (0.1 = 10% edge)."""
    return float(offered / fair - 1)
