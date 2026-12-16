"""Inline SVG charts for the directory site: no JavaScript library, no network, readable without CSS."""

from __future__ import annotations

import math
import zlib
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


def _year_ticks(x: Sequence[str], px: Callable[[int], float]) -> list[tuple[int, str | None]]:
    """Ticks where the year changes in quarter ("2019Q4") or month ("2019-11") labels, with the year as text.
    A partial first year gets a tick without a label when the next year's label would crowd it."""
    ticks: list[tuple[int, str | None]] = []
    for i, lab in enumerate(x):
        if i == 0 or lab[:4] != x[i - 1][:4]:
            ticks.append((i, lab[:4]))
    if len(ticks) > 1 and px(ticks[1][0]) - px(ticks[0][0]) < 50:
        ticks[0] = (ticks[0][0], None)
    if len(ticks) > 9:  # many years: label every other one counting back from the latest, keep the ticks
        ticks = [(i, lab if (len(ticks) - 1 - k) % 2 == 0 else None) for k, (i, lab) in enumerate(ticks)]
    return ticks


def _valid(v: float | None) -> bool:
    return v is not None and not (isinstance(v, float) and math.isnan(v))


def line_chart(
    x: Sequence[str],
    series: dict[str, Sequence[float | None]],
    title: str,
    y_fmt: Callable[[float], str] = lambda v: f"{v:,.0f}",
    width: int = 720,
    height: int = 280,
    y_zero: bool = True,
    tick_fmt: Callable[[float], str] | None = None,
    events: Sequence[tuple[str, str]] = (),
    band: bool = False,
    connect: bool = False,
    palette: Sequence[str] = PALETTE,
) -> str:
    """A line chart over quarters ("2019Q4") or months ("2019-11"). ``series`` maps a legend name to values
    (None = gap). One series gets a soft area and its latest value at the line's end; several get a legend.
    ``band`` shades between the first two series (a high/low range). ``events`` are ``(x label, text)``
    markers. ``connect`` joins a series across its gaps and dots each value (sparse report dates).
    A hover crosshair (site.js) reads every series at a period; without JavaScript each period's
    band carries a ``<title>``. A "Show the data" table follows the chart."""
    vals = [v for s in series.values() for v in s if _valid(v)]
    if not x or not vals:
        return f'<p class="note">{escape(title)}: no data.</p>'
    names = list(series)
    single = len(names) == 1
    lo, hi = (min(0.0, min(vals)) if y_zero else min(vals)), max(vals)
    if not y_zero and hi - lo < 1e-9:
        lo, hi = lo - 1, hi + 1
    ticks = _nice_ticks(lo, hi)
    lo, hi = ticks[0], ticks[-1]
    legend_rows = 0 if single else math.ceil(len(names) / 3)
    left, right = 60, (104 if single else 24)
    top, bottom = 14 + 20 * legend_rows + (14 if events else 0), 30
    w, h = width - left - right, height - top - bottom
    colors = [palette[k % len(palette)] for k in range(len(names))]

    def px(i: int) -> float:
        return left + (w * i / (len(x) - 1) if len(x) > 1 else w / 2)

    def py(v: float) -> float:
        return top + h - (v - lo) / (hi - lo) * h

    out = [
        f'<svg class="chart trend" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{escape(title)}" data-hover="1">',
        f"<title>{escape(title)}</title>",
    ]
    if single:
        out.append(
            f'<defs><linearGradient id="tg-{{uid}}" x1="0" x2="0" y1="0" y2="1">'
            f'<stop offset="0" stop-color="{colors[0]}" stop-opacity=".18"/>'
            f'<stop offset="1" stop-color="{colors[0]}" stop-opacity=".02"/></linearGradient></defs>'
        )
    for t in ticks:
        yy = py(t)
        cls = "base" if t == lo else "grid"
        out.append(f'<line x1="{left}" x2="{left + w}" y1="{yy:.1f}" y2="{yy:.1f}" class="{cls}"/>')
        label = escape((tick_fmt or y_fmt)(t))
        out.append(f'<text x="{left - 8}" y="{yy + 4:.1f}" class="ytick">{label}</text>')
    for i, yr in _year_ticks(x, px):
        tx = f"{px(i):.1f}"
        out.append(f'<line x1="{tx}" x2="{tx}" y1="{top + h}" y2="{top + h + 4}" class="tick"/>')
        if yr:
            out.append(f'<text x="{tx}" y="{height - 8}" class="xtick">{yr}</text>')
    for at, label in events:
        if at in x:
            ex = px(list(x).index(at))
            out.append(f'<line x1="{ex:.1f}" x2="{ex:.1f}" y1="{top - 12}" y2="{top + h}" class="event"/>')
            out.append(f'<text x="{ex + 5:.1f}" y="{top - 3}" class="event-l">{escape(label)}</text>')
    if band and len(names) >= 2:
        a, b = series[names[0]], series[names[1]]
        idx = [i for i in range(len(x)) if _valid(a[i]) and _valid(b[i])]
        if idx:
            upper = " ".join(f"{px(i):.1f},{py(a[i]):.1f}" for i in idx)
            lower = " ".join(f"{px(i):.1f},{py(b[i]):.1f}" for i in reversed(idx))
            out.append(f'<polygon points="{upper} {lower}" class="band" fill="{colors[0]}"/>')
    for k, name in enumerate(names):
        ys = series[name]
        runs: list[list[int]] = []
        for i, v in enumerate(ys):
            if not _valid(v):
                continue
            if runs and (connect or runs[-1][-1] == i - 1):
                runs[-1].append(i)
            else:
                runs.append([i])
        for run in runs:
            line = " ".join(f"{px(i):.1f},{py(ys[i]):.1f}" for i in run)
            if single:
                base = py(max(lo, 0.0))
                area = f"{px(run[0]):.1f},{base:.1f} {line} {px(run[-1]):.1f},{base:.1f}"
                out.append(f'<polygon points="{area}" fill="url(#tg-{{uid}})"/>')
            if connect and len(ys) <= 80:
                out.extend(
                    f'<circle cx="{px(i):.1f}" cy="{py(ys[i]):.1f}" r="2.5" fill="{colors[k]}"/>' for i in run
                )
            if len(run) == 1:  # an isolated point would otherwise be invisible
                i0 = run[0]
                out.append(f'<circle cx="{px(i0):.1f}" cy="{py(ys[i0]):.1f}" r="2.5" fill="{colors[k]}"/>')
            else:
                out.append(
                    f'<polyline points="{line}" fill="none" stroke="{colors[k]}" stroke-width="2" '
                    f'stroke-linejoin="round" stroke-linecap="round"/>'
                )
        if not single:
            lx, ly = left + (k % 3) * 214, 4 + 20 * (k // 3)
            out.append(
                f'<line x1="{lx}" x2="{lx + 16}" y1="{ly + 6}" y2="{ly + 6}" stroke="{colors[k]}" '
                f'stroke-width="3" stroke-linecap="round"/>'
            )
            label = name if len(name) <= 30 else name[:29] + "…"
            out.append(f'<text x="{lx + 22}" y="{ly + 10}" class="legend">{escape(label)}</text>')
    if single:
        ys = series[names[0]]
        li = max(i for i, v in enumerate(ys) if _valid(v))
        lv = float(ys[li])  # type: ignore[arg-type]
        cx, cy = px(li), py(lv)
        ring = 'stroke="#fff" stroke-width="2"'
        out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.5" fill="{colors[0]}" {ring}/>')
        out.append(f'<text x="{cx + 10:.1f}" y="{cy + 1:.1f}" class="end-v">{escape(y_fmt(lv))}</text>')
        out.append(f'<text x="{cx + 10:.1f}" y="{cy + 16:.1f}" class="end-l">{escape(x[li])}</text>')
    # hover: one invisible band per period; site.js draws the crosshair and readout
    step = w / max(len(x) - 1, 1)
    out.append(
        f'<g class="hits" data-top="{top}" data-bottom="{top + h}" data-colors="{",".join(colors)}" '
        f'data-names="{escape("|".join(names))}">'
    )
    for i, lab in enumerate(x):
        cells = [series[n][i] for n in names]
        shown = [y_fmt(v) if _valid(v) else "—" for v in cells]  # type: ignore[arg-type]
        ys_px = ",".join(f"{py(v):.1f}" if _valid(v) else "-1" for v in cells)  # type: ignore[arg-type]
        pairs = zip(names, shown, strict=True)
        tip = "; ".join(shown) if single else "; ".join(f"{n}: {s}" for n, s in pairs)
        out.append(
            f'<rect x="{px(i) - step / 2:.1f}" y="{top}" width="{step:.1f}" height="{h}" '
            f'data-x="{px(i):.1f}" '
            f'data-y="{ys_px}" data-label="{escape(lab)}" data-value="{escape("|".join(shown))}">'
            f"<title>{escape(lab)}: {escape(tip)}</title></rect>"
        )
    out.append("</g></svg>")
    head = "".join(f'<th class="r">{escape(n)}</th>' for n in names)
    rows = "".join(
        f"<tr><td>{escape(lab)}</td>"
        + "".join(
            f'<td class="r">{escape(y_fmt(v)) if _valid(v) else "—"}</td>'  # type: ignore[arg-type]
            for v in (series[n][i] for n in names)
        )
        + "</tr>"
        for i, lab in reversed(list(enumerate(x)))
        if any(_valid(series[n][i]) for n in names)
    )
    out.append(
        f'<details class="chart-data"><summary>Show the data</summary><div class="scroll">'
        f'<table class="tbl"><thead><tr><th>Period</th>{head}</tr></thead>'
        f"<tbody>{rows}</tbody></table></div></details>"
    )
    # gradient ids must be unique on a page that holds several charts
    uid = f"{zlib.crc32((title + '|'.join(x)).encode()):08x}"
    return "".join(out).replace("{uid}", uid)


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
