"""Server-side SVG step chart (the web uses no JavaScript)."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from html import escape

from compbet.fmt import local_time, num

COLORS = ("#1f77b4", "#e8590c", "#2f9e44", "#9c36b5")
_PAD_L, _PAD_R, _PAD_T, _PAD_B = 34, 6, 16, 16


def svg_lines(
    series: dict[str, list[tuple[datetime, Decimal]]],
    start: datetime,
    end: datetime,
    width: int = 300,
    height: int = 110,
    markers: Sequence[tuple[datetime, str]] = (),
) -> str:
    """One step-shaped polyline per non-empty series; each value holds until the next point."""
    head = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="100%" role="img" style="max-width:{width * 2}px">'
    )
    data = {name: sorted(pts) for name, pts in series.items() if pts}
    if not data or end <= start:
        return (
            f'{head}<text x="{width / 2}" y="{height / 2}" text-anchor="middle" '
            f'fill="currentColor" font-size="12">bez dát</text></svg>'
        )
    values = [v for pts in data.values() for _t, v in pts]
    lo, hi = min(values), max(values)
    if lo == hi:
        lo, hi = lo - Decimal("0.05"), hi + Decimal("0.05")
    span_t = (end - start).total_seconds()
    plot_w = width - _PAD_L - _PAD_R
    plot_h = height - _PAD_T - _PAD_B

    def x(t: datetime) -> float:
        frac = min(max((t - start).total_seconds() / span_t, 0.0), 1.0)
        return round(_PAD_L + frac * plot_w, 1)

    def y(v: Decimal) -> float:
        return round(_PAD_T + float((hi - v) / (hi - lo)) * plot_h, 1)

    parts = [head]
    axis = 'stroke="currentColor" stroke-opacity="0.3"'
    parts.append(f'<line x1="{_PAD_L}" y1="{_PAD_T}" x2="{_PAD_L}" y2="{_PAD_T + plot_h}" {axis}/>')
    parts.append(
        f'<line x1="{_PAD_L}" y1="{_PAD_T + plot_h}" x2="{width - _PAD_R}" '
        f'y2="{_PAD_T + plot_h}" {axis}/>'
    )
    label = 'fill="currentColor" font-size="9"'
    y_label = f'x="{_PAD_L - 3}" text-anchor="end" {label}'
    parts.append(f'<text y="{_PAD_T + 3}" {y_label}>{num(hi, 2)}</text>')
    parts.append(f'<text y="{_PAD_T + plot_h}" {y_label}>{num(lo, 2)}</text>')
    parts.append(
        f'<text x="{_PAD_L}" y="{height - 3}" {label}>{local_time(start, "%H:%M")}</text>'
    )
    parts.append(
        f'<text x="{width - _PAD_R}" y="{height - 3}" text-anchor="end" {label}>'
        f'{local_time(end, "%H:%M")}</text>'
    )
    legend_x = _PAD_L + 4
    for i, (name, pts) in enumerate(data.items()):
        color = COLORS[i % len(COLORS)]
        coords: list[tuple[float, float]] = []
        for j, (t, v) in enumerate(pts):
            if j:
                coords.append((x(t), coords[-1][1]))  # hold previous value until this point
            coords.append((x(t), y(v)))
        coords.append((x(end), coords[-1][1]))
        points = " ".join(f"{px},{py}" for px, py in coords)
        parts.append(
            f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2"/>'
        )
        parts.append(
            f'<text x="{legend_x}" y="{_PAD_T - 5}" fill="{color}" font-size="10">'
            f"{escape(name)}</text>"
        )
        legend_x += 8 + 6 * len(name)
    for t, text in markers:
        if not start <= t <= end:
            continue
        mx = x(t)
        parts.append(
            f'<line x1="{mx}" y1="{_PAD_T}" x2="{mx}" y2="{_PAD_T + plot_h}" '
            f'stroke="currentColor" stroke-opacity="0.5" stroke-dasharray="3,3"/>'
        )
        anchor = "end" if mx > width - 40 else "start"
        tx = mx - 2 if anchor == "end" else mx + 2
        parts.append(
            f'<text x="{tx}" y="{_PAD_T + 9}" text-anchor="{anchor}" {label}>{escape(text)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)
