from decimal import Decimal

import pytest

from compbet.fairodds import edge, remove_margin


def test_two_way_equal():
    assert remove_margin([Decimal("1.90"), Decimal("1.90")]) == [Decimal("2.0000"), Decimal("2.0000")]


def test_three_way_sums_to_one():
    fair = remove_margin([Decimal("2.10"), Decimal("3.40"), Decimal("3.60")])
    assert abs(sum(1 / f for f in fair) - 1) < Decimal("0.001")


def test_rejects_bad_odds():
    with pytest.raises(ValueError):
        remove_margin([Decimal("1.00"), Decimal("5")])


def test_edge():
    assert edge(Decimal("2.45"), Decimal("2.10")) == pytest.approx(0.1667, abs=1e-4)
