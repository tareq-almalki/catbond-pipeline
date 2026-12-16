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
        color = PALETTE[k % len(PALETTE)]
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


def trend_chart(
    x: Sequence[str],
    y: Sequence[float | None],
    title: str,
    y_fmt: Callable[[float], str] = lambda v: f"{v:,.0f}",
    events: Sequence[tuple[str, str]] = (),
    tick_fmt: Callable[[float], str] | None = None,
    width: int = 720,
    height: int = 300,
) -> str:
    """One series over quarters ("2019Q4"): a soft area under a 2px line, the latest value labelled at
    the line's end, year ticks, optional event markers ``(period, label)``, a hover crosshair (site.js)
    and a data table below. Without JavaScript each quarter's band still carries a ``<title>`` tooltip."""
    pts = [(i, v) for i, v in enumerate(y) if v is not None and not math.isnan(v)]
    if not x or not pts:
        return f'<p class="note">{escape(title)}: no data.</p>'
    ticks = _nice_ticks(min(0.0, min(v for _, v in pts)), max(v for _, v in pts))
    lo, hi = ticks[0], ticks[-1]
    left, right, top, bottom = 56, 108, 22, 30
    w, h = width - left - right, height - top - bottom
    color = PALETTE[0]

    def px(i: int) -> float:
        return left + (w * i / (len(x) - 1) if len(x) > 1 else w / 2)

    def py(v: float) -> float:
        return top + h - (v - lo) / (hi - lo) * h

    out = [
        f'<svg class="chart trend" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(title)}" data-hover="1">',
        f"<title>{escape(title)}</title>",
        f'<defs><linearGradient id="tg-fill" x1="0" x2="0" y1="0" y2="1">'
        f'<stop offset="0" stop-color="{color}" stop-opacity=".18"/>'
        f'<stop offset="1" stop-color="{color}" stop-opacity=".02"/></linearGradient></defs>',
    ]
    for t in ticks:
        yy = py(t)
        cls = "base" if t == 0 else "grid"
        out.append(f'<line x1="{left}" x2="{left + w}" y1="{yy:.1f}" y2="{yy:.1f}" class="{cls}"/>')
        label = escape((tick_fmt or y_fmt)(t))
        out.append(f'<text x="{left - 8}" y="{yy + 4:.1f}" class="ytick">{label}</text>')
    # year ticks: label the first quarter of each year (or the first period) with the year alone
    seen: set[str] = set()
    for i, lab in enumerate(x):
        yr = lab[:4]
        if yr in seen or (i > 0 and not lab.endswith("Q1")):
            continue
        seen.add(yr)
        tx = f"{px(i):.1f}"
        out.append(f'<line x1="{tx}" x2="{tx}" y1="{top + h}" y2="{top + h + 4}" class="tick"/>')
        if i == 0 and not lab.endswith("Q1") and len(x) > 1 and px(1) - px(0) < 30:
            continue  # a partial first year: tick only, so its label doesn't crowd the next year's
        out.append(f'<text x="{px(i):.1f}" y="{height - 8}" class="xtick">{escape(yr)}</text>')
    for period, label in events:
        if period in x:
            ex = px(list(x).index(period))
            out.append(f'<line x1="{ex:.1f}" x2="{ex:.1f}" y1="{top}" y2="{top + h}" class="event"/>')
            out.append(f'<text x="{ex + 5:.1f}" y="{top + 10}" class="event-l">{escape(label)}</text>')
    # area and line, split at gaps
    runs: list[list[tuple[int, float]]] = []
    for i, v in pts:
        if runs and runs[-1][-1][0] == i - 1:
            runs[-1].append((i, v))
        else:
            runs.append([(i, v)])
    for run in runs:
        line = " ".join(f"{px(i):.1f},{py(v):.1f}" for i, v in run)
        base = py(max(lo, 0.0))
        area = f"{px(run[0][0]):.1f},{base:.1f} {line} {px(run[-1][0]):.1f},{base:.1f}"
        out.append(f'<polygon points="{area}" fill="url(#tg-fill)"/>')
        out.append(
            f'<polyline points="{line}" fill="none" stroke="{color}" stroke-width="2" '
            f'stroke-linejoin="round" stroke-linecap="round"/>'
        )
    li, lv = pts[-1]
    out.append(
        f'<circle cx="{px(li):.1f}" cy="{py(lv):.1f}" r="4.5" fill="{color}" stroke="#fff" stroke-width="2"/>'
    )
    out.append(f'<text x="{px(li) + 10:.1f}" y="{py(lv) + 1:.1f}" class="end-v">{escape(y_fmt(lv))}</text>')
    out.append(f'<text x="{px(li) + 10:.1f}" y="{py(lv) + 16:.1f}" class="end-l">{escape(x[li])}</text>')
    # hover: one invisible band per quarter; site.js draws the crosshair and readout
    band = w / max(len(x) - 1, 1)
    out.append(f'<g class="hits" data-top="{top}" data-bottom="{top + h}" data-color="{color}">')
    for i, lab in enumerate(x):
        v = y[i]
        ok = v is not None and not math.isnan(v)
        val = y_fmt(v) if ok else "no data"
        out.append(
            f'<rect x="{px(i) - band / 2:.1f}" y="{top}" width="{band:.1f}" height="{h}" '
            f'data-x="{px(i):.1f}" data-y="{py(v) if ok else -1:.1f}" data-label="{escape(lab)}" '
            f'data-value="{escape(val)}"><title>{escape(lab)}: {escape(val)}</title></rect>'
        )
    out.append("</g></svg>")
    rows = "".join(
        f'<tr><td>{escape(lab)}</td><td class="r">{escape(y_fmt(v)) if v is not None else "—"}</td></tr>'
        for lab, v in reversed(list(zip(x, y, strict=True)))
    )
    out.append(
        f'<details class="chart-data"><summary>Show the data</summary><div class="scroll">'
        f'<table class="tbl"><thead><tr><th>Period</th><th class="r">{escape(title)}</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div></details>"
    )
    return "".join(out)
