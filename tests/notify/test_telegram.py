import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import httpx
import pytest
from respx import MockRouter

from compbet.detector import Edge, PinnacleMove
from compbet.domain import MarketKey, MarketType, Outcome, Sport
from compbet.notify.telegram import NotifyError, TelegramNotifier, format_alert

NOW = datetime(2026, 12, 1, 16, 3, tzinfo=UTC)
START = datetime(2026, 12, 1, 17, 0, tzinfo=UTC)  # 18:00 in Europe/Bratislava (CET)
X12 = MarketKey(MarketType.ONE_X_TWO)
TOTAL_2_5 = MarketKey(MarketType.TOTAL, D("2.5"))
ML = MarketKey(MarketType.MONEYLINE)


def make_edge(**overrides) -> Edge:
    base = dict(
        bookmaker_event_id=1,
        event_id=1,
        bookmaker_name="Niké",
        sport=Sport.FOOTBALL,
        league="Niké liga",
        home="Slovan",
        away="Trnava",
        start_time=START,
        url="https://nike.example/match/1",
        market=X12,
        outcome=Outcome.HOME,
        sk_odds=D("2.45"),
        fair_odds=D("2.10"),
        edge=2.45 / 2.10 - 1,
        pinnacle_move=PinnacleMove(old=D("2.40"), new=D("2.15"), at=NOW - timedelta(minutes=3)),
    )
    base.update(overrides)
    return Edge(**base)


def test_format_football_home():
    expected = (
        "⚽ Slovan – Trnava (Niké liga), 01.12. 18:00\n"
        "Niké: 1 2,45 | Pinnacle férový 2,10 | +16,7 %\n"
        "Pinnacle pohyb pred 3 min (2,40 → 2,15)\n"
        "https://nike.example/match/1"
    )
    assert format_alert(make_edge(), NOW) == expected


def test_format_total_no_move_no_url():
    edge = make_edge(
        sport=Sport.HOCKEY,
        league="Tipos extraliga",
        home="Košice",
        away="Zvolen",
        market=TOTAL_2_5,
        outcome=Outcome.OVER,
        sk_odds=D("2.00"),
        fair_odds=D("1.90"),
        edge=2.00 / 1.90 - 1,
        pinnacle_move=None,
        url=None,
    )
    expected = (
        "🏒 Košice – Zvolen (Tipos extraliga), 01.12. 18:00\n"
        "Niké: nad 2,5 2,00 | Pinnacle férový 1,90 | +5,3 %"
    )
    assert format_alert(edge, NOW) == expected


def test_format_moneyline_away_under_total_and_tennis_icon():
    edge = make_edge(
        sport=Sport.TENNIS,
        league="ATP",
        home="Alcaraz",
        away="Sinner",
        market=ML,
        outcome=Outcome.AWAY,
        sk_odds=D("1.80"),
        fair_odds=D("1.60"),
        edge=1.80 / 1.60 - 1,
        pinnacle_move=None,
        url=None,
    )
    assert format_alert(edge, NOW) == (
        "🎾 Alcaraz – Sinner (ATP), 01.12. 18:00\n"
        "Niké: víťaz Sinner 1,80 | Pinnacle férový 1,60 | +12,5 %"
    )


def test_format_move_minutes_floored_and_never_negative():
    move = PinnacleMove(old=D("2.40"), new=D("2.15"), at=NOW + timedelta(minutes=2))
    text = format_alert(make_edge(pinnacle_move=move), NOW)
    assert "Pinnacle pohyb pred 0 min (2,40 → 2,15)" in text


async def test_send_posts(respx_mock: MockRouter):
    route = respx_mock.post("https://api.telegram.org/botTOKEN/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    async with httpx.AsyncClient() as client:
        await TelegramNotifier("TOKEN", "12345", client).send("hello")
    assert route.called
    assert route.calls.last.request.read() == (
        b'{"chat_id":"12345","text":"hello","disable_web_page_preview":true}'
    )


async def test_send_error_raises(respx_mock: MockRouter):
    respx_mock.post("https://api.telegram.org/botTOKEN/sendMessage").mock(
        return_value=httpx.Response(400, json={"ok": False})
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(NotifyError):
            await TelegramNotifier("TOKEN", "12345", client).send("hello")


async def test_send_empty_token_logs_and_skips_http(respx_mock: MockRouter, caplog):
    route = respx_mock.post(host="api.telegram.org").mock(return_value=httpx.Response(200))
    caplog.set_level(logging.WARNING, logger="compbet.notify.telegram")
    async with httpx.AsyncClient() as client:
        await TelegramNotifier("", "12345", client).send("hello")
    assert not route.called
    assert any("token" in r.getMessage().lower() for r in caplog.records)


async def test_send_network_error_raises_notify_error_without_token(respx_mock: MockRouter):
    token = "SECRET-TOKEN-123"
    respx_mock.post(f"https://api.telegram.org/bot{token}/sendMessage").mock(
        side_effect=httpx.ConnectTimeout("timed out")
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(NotifyError) as info:
            await TelegramNotifier(token, "12345", client).send("hello")
    assert token not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


def test_format_rounds_half_up_for_odds_and_edge():
    edge = make_edge(
        sk_odds=D("2.445"),
        fair_odds=D("2.10"),
        edge=0.1225,
        pinnacle_move=None,
        url=None,
    )
    assert format_alert(edge, NOW) == (
        "⚽ Slovan – Trnava (Niké liga), 01.12. 18:00\n"
        "Niké: 1 2,45 | Pinnacle férový 2,10 | +12,3 %"
    )


def test_format_alert_sharp_line():
    edge = make_edge(sharp=PinnacleMove(D("12.41"), D("9.94"), NOW - timedelta(minutes=8)))
    assert "📉 Pinnacle 12,41 → 9,94 pred 8 min, Niké nezmenené" in format_alert(edge, NOW)


def test_format_alert_overround_warning():
    text = format_alert(make_edge(pin_overround=0.118), NOW)
    assert "⚠ marža Pinnacle 11,8 % – férový kurz menej presný" in text
    assert "⚠" not in format_alert(make_edge(pin_overround=0.06), NOW)


def test_format_alert_link_last():
    text = format_alert(make_edge(), NOW, alert_id=11, web_base_url="http://192.168.1.5:8080")
    assert text.splitlines()[-1] == "http://192.168.1.5:8080/a/11"
    assert "/a/" not in format_alert(make_edge(), NOW, alert_id=11, web_base_url="")


def test_format_alert_sharp_suppresses_move_line():
    edge = make_edge(sharp=PinnacleMove(D("12.41"), D("9.94"), NOW - timedelta(minutes=8)))
    text = format_alert(edge, NOW)
    assert "📉" in text and "Pinnacle pohyb pred" not in text
