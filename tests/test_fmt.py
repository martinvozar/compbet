from datetime import UTC, datetime
from decimal import Decimal as D

from compbet.fmt import line, local_time, num, pct


def test_num_half_up_comma():
    assert num(D("2.445"), 2) == "2,45"
    assert num(2.5, 0) == "3"


def test_pct():
    assert pct(0.0582) == "5,8 %"
    assert pct(0.118) == "11,8 %"


def test_line():
    assert line(D("2.50")) == "2,5"


def test_local_time():
    assert local_time(datetime(2026, 12, 2, 17, 45, tzinfo=UTC)) == "02.12. 18:45"
