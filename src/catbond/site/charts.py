"""Inline SVG charts for the directory site: no JavaScript library, no network, readable without CSS."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from html import escape

# A restrained palette (blue first); colour-blind-distinct in order.
PALETTE = ("#2563a6", "#d97706", "#0f766e", "#9333ea", "#be123c", "#4b5563", "#65a30d", "#0891b2")


def _nice_ticks(lo: float, hi: float, n: int = 4) -> list[float]:
    if hi <= lo:
        hi = lo + 1
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    ticks = [math.floor(lo / step) * step]
    while ticks[-1] < hi - step * 1e-9:  # the last tick is at or above the maximum
        ticks.append(round(ticks[-1] + step, 10))
    return ticks


def line_chart(
    x: Sequence[str],
    series: dict[str, Sequence[float | None]],
    title: str,
    y_fmt: Callable[[float], str] = lambda v: f"{v:,.0f}",
    width: int = 720,
    height: int = 260,
    y_zero: bool = True,
    colors: Sequence[str] = PALETTE,
) -> str:
    """A line chart over a categorical x-axis. ``series`` maps a legend name to values (None = gap)."""
    vals = [v for s in series.values() for v in s if v is not None and not math.isnan(v)]
    if not x or not vals:
        return f'<p class="note">{escape(title)}: no data.</p>'
    lo, hi = (min(0.0, min(vals)) if y_zero else min(vals)), max(vals)
    ticks = _nice_ticks(lo, hi)
    lo, hi = ticks[0], ticks[-1]
    rows = math.ceil(len(series) / 3) if len(series) > 1 else 0
    left, right, top, bottom = 64, 32, 16 + 18 * rows, 34
    w, h = width - left - right, height - top - bottom

    def px(i: int) -> float:
        return left + (w * i / (len(x) - 1) if len(x) > 1 else w / 2)

    def py(v: float) -> float:
        return top + h - (v - lo) / (hi - lo) * h

    out = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">',
        f"<title>{escape(title)}</title>",
    ]
    for t in ticks:
        y = py(t)
        out.append(f'<line x1="{left}" x2="{left + w}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>')
        out.append(f'<text x="{left - 6}" y="{y + 4:.1f}" class="ytick">{escape(y_fmt(t))}</text>')
    step = max(1, math.ceil(len(x) / 8))
    for i in range(0, len(x), step):
        out.append(f'<text x="{px(i):.1f}" y="{height - 12}" class="xtick">{escape(x[i])}</text>')
    for k, (name, ys) in enumerate(series.items()):
        color = colors[k % len(colors)]
        runs, cur = [], []
        for i, v in enumerate(ys):
            if v is None or (isinstance(v, float) and math.isnan(v)):
                if cur:
                    runs.append(cur)
                cur = []
            else:
                cur.append((px(i), py(v), v, x[i]))
        if cur:
            runs.append(cur)
        for run in runs:
            pts = " ".join(f"{a:.1f},{b:.1f}" for a, b, _, _ in run)
            out.append(f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="2"/>')
            if len(x) <= 40:
                for a, b, v, lab in run:
                    out.append(
                        f'<circle cx="{a:.1f}" cy="{b:.1f}" r="2.5" fill="{color}">'
                        f"<title>{escape(name)} · {escape(lab)}: {escape(y_fmt(v))}</title></circle>"
                    )
        if len(series) > 1:
            lx = left + (k % 3) * 210
            ly = 2 + 18 * (k // 3)
            out.append(f'<rect x="{lx}" y="{ly}" width="10" height="10" fill="{color}"/>')
            label = name if len(name) <= 28 else name[:27] + "…"
            out.append(f'<text x="{lx + 14}" y="{ly + 9}" class="legend">{escape(label)}</text>')
    out.append("</svg>")
    return "".join(out)


def bar_list(items: Sequence[tuple[str, float]], fmt: Callable[[float], str] = lambda v: f"{v:.1f}%") -> str:
    """Horizontal bars as an HTML list (shares that sum to 100), widest first."""
    if not items:
        return '<p class="note">No data.</p>'
    top = max(v for _, v in items) or 1
    rows = [
        f'<li><span class="bl-label">{escape(k)}</span>'
        f'<span class="bl-bar"><span style="width:{100 * v / top:.1f}%">'
        f'</span></span><span class="bl-val">{escape(fmt(v))}</span></li>'
        for k, v in items
    ]
    return '<ul class="barlist">' + "".join(rows) + "</ul>"
