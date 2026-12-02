import math
from decimal import Decimal as D

import pytest

from compbet.evaluation import moves, profit, result_from_win_state, verdict

approx = pytest.approx
log = math.log


def test_nike_caught_up():  # spec example: Niké 2.40→2.15, Pinnacle fair 2.14→2.12
    m = moves(D("2.40"), D("2.14"), D("2.15"), D("2.12"))
    assert m.clv == approx(2.40 / 2.12 - 1)
    assert m.sk_move == approx(log(2.15 / 2.40)) and m.pin_move == approx(log(2.12 / 2.14))
    assert m.gap_close == approx(log(2.15 / 2.12))
    assert m.verdict == "nike"


def test_pinnacle_caught_up():  # Niké 2.40 stays, Pinnacle 2.14 -> 2.38
    assert moves(D("2.40"), D("2.14"), D("2.40"), D("2.38")).verdict == "pinnacle"


def test_both():  # Niké 2.40 -> 2.27, Pinnacle 2.14 -> 2.26 (each ~half)
    assert moves(D("2.40"), D("2.14"), D("2.27"), D("2.26")).verdict == "both"


def test_none_when_gap_persists():  # closed < 25 % of gap0
    assert moves(D("2.40"), D("2.14"), D("2.38"), D("2.15")).verdict == "none"


def test_diverged():  # gap_close > 1.25 * gap0
    assert moves(D("2.40"), D("2.14"), D("2.50"), D("2.05")).verdict == "diverged"


def test_missing_inputs():
    m = moves(D("2.40"), D("2.14"), None, D("2.12"))
    assert m.clv == approx(2.40 / 2.12 - 1) and m.sk_move is None and m.verdict is None
    m = moves(D("2.40"), D("2.14"), D("2.15"), None)
    assert m.clv is None and m.pin_move is None and m.sk_move == approx(log(2.15 / 2.40))


def test_non_positive_gap_has_no_verdict():
    assert moves(D("2.00"), D("2.10"), D("1.95"), D("2.05")).verdict is None


def test_verdict_boundaries():
    # closed exactly 25 % of gap0 -> not "none"; Niké share exactly 0.6 -> "nike"
    assert verdict(0.1, -0.015, 0.01, 0.075) != "none"
    assert verdict(0.1, -0.06, 0.04, 0.0) == "nike"
    assert verdict(0.1, -0.04, 0.06, 0.0) == "pinnacle"


def test_profit_and_win_state():
    assert profit("win", D("2.40")) == approx(1.40) and profit("loss", D("2.40")) == -1.0
    assert profit("void", D("2.40")) == 0.0 and profit("unknown", D("2.40")) is None
    assert [result_from_win_state(w) for w in ("Win", "Losing", None, "HalfWin")] == [
        "win",
        "loss",
        "void",
        "unknown",
    ]
