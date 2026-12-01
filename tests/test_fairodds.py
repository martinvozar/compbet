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


def test_power_two_way_equal():
    from compbet.fairodds import remove_margin_power

    assert remove_margin_power([Decimal("1.90"), Decimal("1.90")]) == [
        Decimal("2.0000"),
        Decimal("2.0000"),
    ]


def test_power_three_way_sums_to_one_and_longshot_lower_than_proportional():
    from compbet.fairodds import remove_margin_power

    odds = [Decimal("1.25"), Decimal("6.00"), Decimal("11.00")]
    power = remove_margin_power(odds)
    prop = remove_margin(odds)
    assert abs(sum(1 / f for f in power) - 1) < Decimal("0.001")
    # power takes more margin off the long shot: higher fair odds -> smaller edge there
    assert power[2] > prop[2]
    assert power[0] < prop[0]


def test_power_rejects_bad_odds():
    from compbet.fairodds import remove_margin_power

    with pytest.raises(ValueError):
        remove_margin_power([Decimal("1.00"), Decimal("5")])
    with pytest.raises(ValueError):
        remove_margin_power([Decimal("2")])


def test_fair_odds_dispatch():
    from compbet.fairodds import fair_odds, remove_margin_power

    odds = [Decimal("1.25"), Decimal("6.00"), Decimal("11.00")]
    assert fair_odds(odds, "power") == remove_margin_power(odds)
    assert fair_odds(odds, "proportional") == remove_margin(odds)
    with pytest.raises(ValueError):
        fair_odds(odds, "nope")
