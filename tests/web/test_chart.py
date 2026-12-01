from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

from compbet.web.chart import svg_lines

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
