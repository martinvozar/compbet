from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("Europe/Bratislava")


def num(value: Decimal | float, places: int) -> str:
    """Slovak decimal comma, half-up rounding."""
    if not isinstance(value, Decimal):
        value = Decimal(repr(value))
    rounded = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return f"{rounded:f}".replace(".", ",")


def pct(fraction: float, places: int = 1) -> str:
    return f"{num(Decimal(repr(fraction)) * 100, places)} %"


def line(value: Decimal) -> str:
    return format(value.normalize(), "f").replace(".", ",")


def local_time(dt: datetime, fmt: str = "%d.%m. %H:%M") -> str:
    return dt.astimezone(LOCAL_TZ).strftime(fmt)
