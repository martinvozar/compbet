from datetime import datetime
from decimal import Decimal

import pytest

from compbet.domain import MarketKey, MarketType, ScrapedEvent, Sport


def test_total_requires_line():
    with pytest.raises(ValueError):
        MarketKey(MarketType.TOTAL)


def test_1x2_rejects_line():
    with pytest.raises(ValueError):
        MarketKey(MarketType.ONE_X_TWO, Decimal("2.5"))


def test_event_requires_aware_start():
    with pytest.raises(ValueError):
        ScrapedEvent("1", Sport.FOOTBALL, "L", "A", "B", datetime(2026, 12, 1, 18, 0), ())
