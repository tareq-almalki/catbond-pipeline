"""'Cat Bond Book Monitor': a 2-3 page HTML snapshot report for the latest period.

Reads the warehouse (views and ``res_*`` tables written by the analytics stage). Charts are Plotly with
hover tooltips, with plotly.js embedded so the file works offline; tables are plain HTML. Colors follow the validated reference
palette used by the dashboard theme (fixed categorical order, one hue for magnitude).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd
import plotly.graph_objects as go
from jinja2 import Template
from plotly.offline import get_plotlyjs

from catbond import config
from catbond.db import load as db

REPORT_DIR = config.OUTPUT_DIR / "report"
CATEGORICAL = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
TOP_PERILS = 5  # beyond this, perils fold into "Other" so the stack never needs a 9th hue


def _layout(fig: go.Figure, title: str, y_title: str, height: int = 320) -> go.Figure:
    fig.update_layout(
        title={"text": title, "font": {"size": 15, "color": TEXT}, "x": 0},
        height=height,
        margin={"l": 60, "r": 20, "t": 50, "b": 40},
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        font={"family": "Inter, Segoe UI, Arial, sans-serif", "color": TEXT, "size": 12},
        legend={"orientation": "h", "y": -0.18, "font": {"color": TEXT}},
        hovermode="x unified",
    )
    fig.update_xaxes(showgrid=False, linecolor=GRID, tickfont={"color": MUTED})
    fig.update_yaxes(title=y_title, gridcolor=GRID, zeroline=False, tickfont={"color": MUTED})
    return fig


def peril_mix_chart(mix: pd.DataFrame) -> go.Figure:
    order = mix.groupby("peril").fair_value_usd.sum().sort_values(ascending=False).index.tolist()
    keep = [p for p in order if p != "Other"][:TOP_PERILS]  # a native "Other" joins the folded rest
    m = mix.assign(peril=mix.peril.where(mix.peril.isin(keep), "Other"))
    wide = m.pivot_table(index="period_date", columns="peril", values="pct_book", aggfunc="sum").fillna(0)
    fig = go.Figure()
    for i, peril in enumerate([*keep, "Other"]):
        if peril not in wide:
            continue
        fig.add_trace(
            go.Scatter(
                x=wide.index,
                y=wide[peril],
                name=peril,
                stackgroup="one",
                mode="lines",
                line={"width": 0.5, "color": CATEGORICAL[i]},
                hovertemplate="%{y:.1f}%",
            )
        )
    return _layout(fig, "Cat bond book by peril, % of book value", "% of book")


def spread_chart(sh: pd.DataFrame) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=sh.period_date,
            y=sh.book_wavg_spread_bps,
            name="Whole book",
            mode="lines+markers",
            line={"width": 2, "color": CATEGORICAL[0]},
            marker={"size": 8},
            hovertemplate="%{y:.0f} bps",
        )
    )
    new = sh[sh.new_n_bonds >= 5]
    fig.add_trace(
        go.Scatter(
            x=new.period_date,
            y=new.new_wavg_spread_bps,
            name="Bought this quarter (≥ 5 bonds)",
            mode="markers",
            marker={"size": 9, "color": CATEGORICAL[1]},
            hovertemplate="%{y:.0f} bps",
        )
    )
    return _layout(fig, "Coupon margin over the floating index, value-weighted", "bps")


def ian_chart(panel: pd.DataFrame) -> go.Figure:
    labels = {
        "treated": "US windstorm / multiperil",
        "us_other": "US flood & other",
        "control": "Earthquake & non-US",
    }
    fig = go.Figure()
    for i, (g, label) in enumerate(labels.items()):
        d = panel[panel.group == g]
        fig.add_trace(
            go.Box(
                y=d.d_price,
                name=f"{label} (n={len(d)})",
                boxpoints="all",
                jitter=0.4,
                pointpos=0,
                marker={"size": 8, "color": CATEGORICAL[i]},
                line={"width": 1.5, "color": CATEGORICAL[i]},
                fillcolor="rgba(0,0,0,0)",
                text=d.description_pre,
                hovertemplate="%{text}<br>%{y:.1f} pts<extra></extra>",
            )
        )
    fig = _layout(fig, "Mark change Jul 31 → Oct 31 2022, bonds held on both dates", "price points")
    fig.update_layout(hovermode="closest", showlegend=False)
    return fig


SCENARIO_LABELS = {
    "ian_like": "Ian-like",
    "ian_like_severe": "Ian-like, severe",
    "us_wind_minus30_multiperil_minus15": "US wind −30%, multiperil −15%",
    "us_quake_minus40": "US quake −40%",
}


def scenario_chart(sc: pd.DataFrame) -> go.Figure:
    s = sc.sort_values("loss_pct_nav")
    fig = go.Figure(
        go.Bar(
            x=s.loss_pct_nav,
            y=s.scenario.map(SCENARIO_LABELS).fillna(s.scenario),
            orientation="h",
            marker={"color": CATEGORICAL[0]},
            text=[f"${v / 1e6:,.1f}m" for v in s.loss_usd],
            textposition="outside",
            cliponaxis=False,
            hovertemplate="%{x:.2f}% of NAV<extra></extra>",
        )
    )
    fig = _layout(fig, "Scenario loss on the latest book, % of NAV", "", height=260)
    fig.update_layout(hovermode="closest", margin={"l": 230, "r": 60})
    fig.update_xaxes(title="% of NAV", showgrid=True, gridcolor=GRID)
    return fig


def _table(df: pd.DataFrame, fmt: dict[str, str] | None = None) -> str:
    fmt = fmt or {}
    out = df.copy()
    for col, f in fmt.items():
        out[col] = out[col].map(lambda v, f=f: "" if pd.isna(v) else f.format(v))
    out.columns = [COLUMN_LABELS.get(c, c.replace("_", " ").capitalize()) for c in out.columns]
    return out.to_html(index=False, border=0, classes="tbl", escape=True)


COLUMN_LABELS = {
    "description": "Bond",
    "n_bonds": "Bonds",
    "fair_value_usd": "Fair value",
    "pct_book": "% of book",
    "price_pct": "Price",
    "prev_price_pct": "Prior price",
    "price_change_pct": "Change (pts)",
    "spread_bps": "Margin (bps)",
    "check_name": "Check",
    "loss_usd": "Loss",
    "loss_pct_nav": "% of NAV",
    "loss_pct_book": "% of book",
    "n_bonds_hit": "Bonds hit",
}


TEMPLATE = Template(
    """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Cat Bond Book Monitor — {{ period }}</title>
<script>{{ plotlyjs }}</script>
<style>
 body{font-family:Inter,"Segoe UI",Arial,sans-serif;color:#191919;max-width:1000px;margin:24px auto;padding:0 16px;line-height:1.45}
 h1{font-size:26px;margin:0} h2{font-size:18px;margin:28px 0 8px;border-bottom:1px solid #e6e6e6;padding-bottom:4px}
 .sub{color:#666;margin:4px 0 16px} .kpis{display:flex;flex-wrap:wrap;gap:12px}
 .kpi{border:1px solid #e6e6e6;border-radius:6px;padding:10px 14px;min-width:170px}
 .kpi .v{font-size:22px;font-weight:600} .kpi .l{color:#666;font-size:12px}
 table.tbl{border-collapse:collapse;font-size:12.5px;width:100%;margin:6px 0}
 table.tbl th{text-align:left;border-bottom:1px solid #999;padding:4px 6px;color:#444}
 table.tbl td{border-bottom:1px solid #eee;padding:4px 6px}
 .note{color:#666;font-size:12px} .pass{color:#006c10;font-weight:600} .fail{color:#b3261e;font-weight:600}
 @media print{h2{break-before:auto} .plot{break-inside:avoid}}
</style></head><body>
<h1>Cat Bond Book Monitor</h1>
<div class="sub">Stone Ridge Reinsurance Risk Premium Interval Fund · event-linked bonds · period ending
 <b>{{ period }}</b> · generated {{ generated }} from SEC EDGAR filings (CIK 1581005)</div>
<div class="kpis">{% for k in kpis %}<div class="kpi"><div class="v">{{ k.v }}</div><div class="l">{{ k.l }}</div></div>{% endfor %}</div>

<h2>1. Exposure</h2>
<div class="plot">{{ peril_chart }}</div>
<p class="note">Region × peril, latest period (share of the cat bond book):</p>
{{ region_peril_table }}
<p class="note">Concentration: top-10 bonds {{ top10 }} of the book; effective number of bonds {{ eff_n }}.
 Largest holdings:</p>
{{ top_table }}

<h2>2. Spreads</h2>
<div class="plot">{{ spread_chart }}</div>
<p class="note">Margins are the coupon terms printed in the schedule. Zero-margin discount notes and fixed coupons are
 excluded from the averages.</p>

<h2>3. Notable mark moves since {{ prev_period }}</h2>
{{ moves_table }}
<p class="note">Impaired (price &lt; 80): {{ n_impaired }} bonds.</p>

<h2>4. Hurricane Ian and scenarios</h2>
<div class="plot">{{ ian_chart }}</div>
<p class="note">Constant holdings: {{ ian.constant_set_n }} bonds held on both dates. Book impact
 {{ ian_dv }} ({{ ian_pct }} of NAV, all {{ ian.constant_set_n }} bonds). The chart and group statistics leave out the
 {{ ian.constant_set_n_impaired_pre }} bonds already priced below 80 before the storm. US windstorm/multiperil: mean
 {{ ian_mean }} pts, median {{ ian_median }} pts; mean vs earthquake &amp; non-US: Welch p = {{ ian_p }}
 (p = {{ ian_p_all }} with the written-down bonds included); a rank test finds no difference (p = {{ ian_mw }}),
 so the mean is driven by a few large markdowns. Quarterly marks are the fund's own fair values.</p>
<div class="plot">{{ scenario_chart }}</div>

<h2>5. Data quality</h2>
<p>Latest pipeline run: {{ dq_checks }} checks,
 {% if dq_critical == 0 %}<span class="pass">0 critical failures</span>{% else %}<span class="fail">{{ dq_critical }} critical failures</span>{% endif %},
 {{ dq_warn }} warnings. Deal metadata covers {{ meta_cov }} of the book by value ({{ el_cov }} with a published expected loss).</p>
{{ dq_table }}
<p class="note">Sources: N-PORT XML and the Schedule of Investments (N-PORT Part F, N-CSR/N-CSRS) on SEC EDGAR. Every number traces
 to an accession in the warehouse. See METHODOLOGY.md for definitions and caveats.</p>
</body></html>"""
)


def _fig_html(fig: go.Figure, alt: str) -> str:
    html = fig.to_html(full_html=False, include_plotlyjs=False, config={"displaylogo": False})
    return f'<div role="img" aria-label="{alt}">{html}</div>'


def build_report(con: duckdb.DuckDBPyConnection | None = None, out_dir: Path = REPORT_DIR) -> Path:
    own = con is None
    con = con or db.connect(read_only=True)
    try:
        q = lambda sql, *p: con.execute(sql, list(p)).df()  # noqa: E731
        periods = q("SELECT period_date FROM periods ORDER BY 1").period_date.dt.date.tolist()
        period, prev = periods[-1], periods[-2]
        bs = q("SELECT * FROM v_book_summary WHERE period_date = ?", period).iloc[0]
        conc = q("SELECT * FROM v_concentration WHERE period_date = ?", period).iloc[0]
        cov = q(
            """SELECT 100.0*SUM(CASE WHEN NOT metadata_missing THEN fair_value_usd ELSE 0 END)/SUM(fair_value_usd) a,
                      100.0*SUM(CASE WHEN expected_loss_pct IS NOT NULL THEN fair_value_usd ELSE 0 END)
                        /SUM(fair_value_usd) e
               FROM v_catbond_holdings WHERE period_date = ?""",
            period,
        ).iloc[0]
        rp = q(
            """SELECT region, peril, n_bonds, fair_value_usd, pct_book FROM v_exposure_by_region_peril
               WHERE period_date = ? ORDER BY fair_value_usd DESC LIMIT 10""",
            period,
        )
        top = q(
            """SELECT description, region, peril, fair_value_usd, price_pct, spread_bps FROM v_catbond_holdings
               WHERE period_date = ? ORDER BY fair_value_usd DESC LIMIT 10""",
            period,
        )
        moves = q(
            """SELECT description, region, peril, prev_price_pct, price_pct, price_change_pct FROM v_mark_history
               WHERE period_date = ? AND prev_period_date = ? ORDER BY ABS(price_change_pct) DESC LIMIT 10""",
            period,
            prev,
        )
        dq = q("SELECT * FROM dq_results WHERE run_at = (SELECT MAX(run_at) FROM dq_results)")
        dq_sum = (
            dq.groupby(["check_name", "severity"])
            .agg(checks=("passed", "size"), failed=("passed", lambda s: int((~s).sum())))
            .reset_index()
            .sort_values(["severity", "check_name"])
        )
        headline = json.loads((config.OUTPUT_DIR / "analytics" / "headline.json").read_text(encoding="utf-8"))
        ian = headline["ian"]
        ian_group = q("SELECT * FROM res_ian_by_group")
        treated = ian_group[ian_group.group == "treated"].iloc[0]

        html = TEMPLATE.render(
            plotlyjs=get_plotlyjs(),  # embedded: the report works offline and matches plotly.py
            period=period,
            prev_period=prev,
            generated=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            kpis=[
                {"v": f"${bs.catbond_value_usd / 1e6:,.1f}m", "l": "Cat bond book (fair value)"},
                {"v": f"{bs.catbond_pct_nav:.1f}%", "l": f"of NAV (${bs.net_assets_usd / 1e9:,.2f}bn)"},
                {"v": f"{int(bs.n_bonds)}", "l": "event-linked bonds"},
                {"v": f"{bs.wavg_spread_bps:.0f} bps", "l": "value-weighted coupon margin"},
                {"v": f"{bs.par_price_pct:.1f}", "l": "price, fair value ÷ par"},
            ],
            peril_chart=_fig_html(
                peril_mix_chart(q("SELECT * FROM v_exposure_by_peril")),
                "Peril mix over time: windstorm share up, multiperil down since 2019",
            ),
            region_peril_table=_table(rp, {"fair_value_usd": "${:,.0f}", "pct_book": "{:.1f}%"}),
            top10=f"{conc.top10_pct:.1f}%",
            eff_n=f"{conc.effective_n:.0f}",
            top_table=_table(
                top, {"fair_value_usd": "${:,.0f}", "price_pct": "{:.1f}", "spread_bps": "{:.0f}"}
            ),
            spread_chart=_fig_html(
                spread_chart(q("SELECT * FROM v_spread_history ORDER BY period_date")),
                "Book coupon margin rose from about 600 bps in 2019 to over 800 in 2024-25, then eased",
            ),
            moves_table=_table(
                moves, {"prev_price_pct": "{:.1f}", "price_pct": "{:.1f}", "price_change_pct": "{:+.1f}"}
            ),
            n_impaired=int(bs.n_impaired),
            ian_chart=_fig_html(
                ian_chart(q("SELECT * FROM res_ian_panel WHERE NOT impaired_pre")),
                "Ian marks: a minority of US wind and flood bonds fell sharply, most bonds moved little",
            ),
            ian=ian,
            ian_dv=f"−${abs(ian['constant_set_d_value_usd']) / 1e6:,.1f}m"
            if ian["constant_set_d_value_usd"] < 0
            else f"${ian['constant_set_d_value_usd'] / 1e6:,.1f}m",
            ian_pct=f"{ian['constant_set_d_value_pct_nav']:.2f}%",
            ian_mean=f"{treated.mean_d_price:.1f}",
            ian_median=f"{treated.median_d_price:.1f}",
            ian_p=f"{ian['tests']['welch_p']:.3f}",
            ian_p_all=f"{ian['tests']['all_bonds_welch_p']:.2f}",
            ian_mw=f"{ian['tests']['mann_whitney_p_one_sided']:.2f}",
            scenario_chart=_fig_html(
                scenario_chart(q("SELECT * FROM res_scenarios")),
                "Scenario losses on the latest book as % of NAV",
            ),
            dq_checks=len(dq),
            dq_critical=int(((dq.severity == "critical") & ~dq.passed).sum()),
            dq_warn=int(((dq.severity == "warning") & ~dq.passed).sum()),
            dq_table=_table(dq_sum),
            meta_cov=f"{cov.a:.1f}%",
            el_cov=f"{cov.e:.1f}%",
        )
    finally:
        if own:
            con.close()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "cat_bond_book_monitor.html"
    path.write_text(html, encoding="utf-8")
    return path
