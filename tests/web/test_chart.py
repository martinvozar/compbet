from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from compbet.web.chart import svg_lines

MIN = timedelta(minutes=1)
END = datetime(2026, 12, 1, 13, 20, tzinfo=UTC)
START = END - timedelta(hours=2)


def test_chart_step_series():
    out = svg_lines(
        {
            "Niké": [(START + timedelta(minutes=10), D("18.00"))],
            "Pinnacle": [
                (START, D("12.41")),
                (END - timedelta(minutes=1), D("9.94")),
            ],
        },
        START,
        END,
    )
    assert out.startswith("<svg") and out.count("<polyline") == 2
    assert "Niké" in out and "Pinnacle" in out
    assert "bez dát" not in out


def test_chart_empty():
    assert "bez dát" in svg_lines({}, START, END)
    assert "bez dát" in svg_lines({"Niké": []}, START, END)


def test_chart_step_shape_extends_to_end():
    out = svg_lines({"a": [(START, D("2")), (START + timedelta(hours=1), D("3"))]}, START, END)
    pts = out.split('points="')[1].split('"')[0].split()
    # step: start, horizontal to change, vertical jump, horizontal to end
    assert len(pts) == 4
    xs = [float(p.split(",")[0]) for p in pts]
    ys = [float(p.split(",")[1]) for p in pts]
    assert xs[1] == xs[2] and ys[0] == ys[1] and ys[2] == ys[3] and xs[3] > xs[2]


def test_svg_markers():
    inside = [(START + timedelta(minutes=30), "upozornenie"), (START + timedelta(hours=1), "začiatok")]
    out = svg_lines({"Niké": [(START, D("2.40"))]}, START, END, markers=inside)
    assert out.count("stroke-dasharray") == 2
    assert ">upozornenie</text>" in out and ">začiatok</text>" in out
    outside = [(END + timedelta(minutes=5), "neskoro"), (START - MIN, "skoro")]
    out = svg_lines({"Niké": [(START, D("2.40"))]}, START, END, markers=outside)
    assert "stroke-dasharray" not in out and "neskoro" not in out


def test_fair_history_steps(session):
    from compbet.db.models import PINNACLE, BookmakerEvent
    from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
    from compbet.fairodds import fair_odds
    from compbet.storage import persist_snapshot
    from compbet.web.queries import _fair_history

    market = MarketKey(MarketType.ONE_X_TWO)
    t0, t1 = START + timedelta(minutes=10), START + timedelta(minutes=20)

    def snap(odds, at):
        quotes = tuple(
            Quote(market, o, D(v))
            for o, v in zip((Outcome.HOME, Outcome.DRAW, Outcome.AWAY), odds, strict=True)
            if v is not None
        )
        persist_snapshot(
            session, PINNACLE,
            [ScrapedEvent("p1", Sport.FOOTBALL, "L", "A", "B", END, quotes, "u")],
            started_at=at, finished_at=at,
        )

    snap(("2.00", "3.40", "3.60"), t0)
    snap(("1.90", "3.40", "3.60"), t1)
    be = session.query(BookmakerEvent).one()
    pts = _fair_history(session, be.id, market, Outcome.HOME, START, END, "power")
    assert [t for t, _ in pts] == [t0, t1]
    expected = fair_odds([D("1.90"), D("3.40"), D("3.60")], "power")[0]
    assert pts[1][1] == expected


def test_fair_history_skips_odds_at_or_below_one(session):
    from compbet.db.models import PINNACLE, BookmakerEvent
    from compbet.domain import MarketKey, MarketType, Outcome, Quote, ScrapedEvent, Sport
    from compbet.storage import persist_snapshot
    from compbet.web.queries import _fair_history

    market = MarketKey(MarketType.ONE_X_TWO)
    t0, t1, t2 = (START + timedelta(minutes=m) for m in (10, 20, 30))

    def snap(odds, at):
        quotes = tuple(
            Quote(market, o, D(v))
            for o, v in zip((Outcome.HOME, Outcome.DRAW, Outcome.AWAY), odds, strict=True)
        )
        persist_snapshot(
            session, PINNACLE,
            [ScrapedEvent("p1", Sport.FOOTBALL, "L", "A", "B", END, quotes, "u")],
            started_at=at, finished_at=at,
        )

    snap(("2.00", "3.40", "3.60"), t0)
    snap(("1.00", "3.40", "3.60"), t1)
    snap(("1.90", "3.40", "3.60"), t2)
    be = session.query(BookmakerEvent).one()
    pts = _fair_history(session, be.id, market, Outcome.HOME, START, END, "power")
    assert [t for t, _ in pts] == [t0, t2]
