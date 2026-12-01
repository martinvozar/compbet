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


def _validate(odds: Sequence[Decimal]) -> None:
    if len(odds) < 2:
        raise ValueError("at least two odds are required")
    if any(o <= 1 for o in odds):
        raise ValueError("all odds must be greater than 1")


def remove_margin_power(odds: Sequence[Decimal]) -> list[Decimal]:
    """Margin-free odds with the power method: find k with sum((1/o)^k) == 1.

    Spreads the margin over outcomes without inflating long-shot odds the way
    proportional normalisation does. Fair odds are 1 / (1/o)^k, 4 decimal places.
    """
    _validate(odds)
    probs = [1.0 / float(o) for o in odds]
    lo, hi = 1.0, 2.0  # book total >= 1, so k >= 1 (k == 1 for a zero margin)
    while sum(p**hi for p in probs) > 1.0:
        hi *= 2
        if hi > 1e6:
            raise ValueError("cannot remove margin")
    if sum(p**lo for p in probs) <= 1.0:
        hi = lo
    for _ in range(200):
        if hi - lo < 1e-12:
            break
        mid = (lo + hi) / 2
        if sum(p**mid for p in probs) > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2
    return [Decimal(repr(1.0 / p**k)).quantize(_PLACES, ROUND_HALF_UP) for p in probs]


def fair_odds(odds: Sequence[Decimal], method: str) -> list[Decimal]:
    if method == "power":
        return remove_margin_power(odds)
    if method == "proportional":
        return remove_margin(odds)
    raise ValueError(f"unknown margin method: {method}")


def overround(odds: Sequence[Decimal]) -> float:
    return float(sum((Decimal(1) / o for o in odds), Decimal(0)) - 1)


def edge(offered: Decimal, fair: Decimal) -> float:
    """Relative value of the offered odds against fair odds (0.1 = 10% edge)."""
    return float(offered / fair - 1)
