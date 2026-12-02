"""Evaluation of alerts: CLV, Niké/Pinnacle moves, "who corrected" verdict, profit."""

import logging
import math
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

log = logging.getLogger(__name__)

# Close part: computed once the event has started for CLOSE_DELAY.
CLOSE_DELAY = timedelta(minutes=5)
# Closing value is the value in force at start - CLOSE_AT.
CLOSE_AT = timedelta(minutes=1)
# If that value is NULL, use the last non-NULL value whose validity ended >= start - NULL_FALLBACK.
NULL_FALLBACK = timedelta(minutes=60)
# A closing value counts only if the bookmaker has an ok collector_run with finished_at in
# [start - FRESH_BEFORE, start + FRESH_AFTER].
FRESH_BEFORE = timedelta(minutes=15)
FRESH_AFTER = timedelta(minutes=5)
# First-move detection (Task 3).
BOUNCE = timedelta(minutes=2)
IGNORE_LAST = timedelta(minutes=5)
# Result part: timers count from max(event.start_time, be.start_time).
RESULT_AFTER = timedelta(hours=3)
RESULT_RETRY = timedelta(minutes=30)
RESULT_GIVE_UP = timedelta(days=3)
RESULTS_PER_RUN = 20
# Loop period in seconds.
EVAL_INTERVAL = 300

# Verdict thresholds.
NONE_BELOW = 0.25
SHARE = 0.6
DIVERGED_ABOVE = 1.25

_EPS = 1e-9


@dataclass(frozen=True)
class Moves:
    clv: float | None
    sk_move: float | None
    pin_move: float | None
    gap_close: float | None
    verdict: str | None


def moves(
    sk_odds: Decimal,
    fair_odds: Decimal,
    sk_close: Decimal | None,
    pin_fair_close: Decimal | None,
) -> Moves:
    """Compute CLV, the moves of both sides and the verdict for one bet.

    clv needs only pin_fair_close, sk_move only sk_close, pin_move only
    pin_fair_close; gap_close and verdict need both.
    """
    clv = None
    if pin_fair_close is not None:
        clv = float(sk_odds / pin_fair_close) - 1

    sk_move = None
    if sk_close is not None:
        sk_move = math.log(float(sk_close / sk_odds))

    pin_move = None
    if pin_fair_close is not None:
        pin_move = math.log(float(pin_fair_close / fair_odds))

    gap_close = None
    result = None
    if sk_close is not None and pin_fair_close is not None:
        gap_close = math.log(float(sk_close / pin_fair_close))
        gap0 = math.log(float(sk_odds / fair_odds))
        if sk_move is not None and pin_move is not None:
            result = verdict(gap0, sk_move, pin_move, gap_close)

    return Moves(clv=clv, sk_move=sk_move, pin_move=pin_move, gap_close=gap_close, verdict=result)


def verdict(gap0: float, sk_move: float, pin_move: float, gap_close: float) -> str | None:
    """Classify which side corrected the gap between Niké and Pinnacle fair odds.

    Returns "diverged", "none", "nike", "pinnacle", "both", or None when there
    is no positive initial gap to explain.
    """
    if gap0 <= 0:
        return None
    if gap_close > gap0 * DIVERGED_ABOVE + _EPS:
        return "diverged"
    closed = gap0 - gap_close
    if closed < gap0 * NONE_BELOW - _EPS:
        return "none"
    n = -sk_move / closed
    p = pin_move / closed
    if n >= SHARE - _EPS:
        return "nike"
    if p >= SHARE - _EPS:
        return "pinnacle"
    return "both"


def profit(result: str, sk_odds: Decimal) -> float | None:
    """Profit of one unit stake at the Niké odds; None for unknown results."""
    if result == "win":
        return float(sk_odds) - 1
    if result == "loss":
        return -1.0
    if result == "void":
        return 0.0
    return None


def result_from_win_state(win_state: object) -> str:
    """Map a Niké winState to win, loss, void or unknown (logs unknown states)."""
    if win_state == "Win":
        return "win"
    if win_state == "Losing":
        return "loss"
    if win_state is None:
        return "void"
    log.warning("unknown Niké winState: %r", win_state)
    return "unknown"
