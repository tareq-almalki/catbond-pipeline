"""Market analytics over the marts (Phase 13; METHODOLOGY.md §11.7). ``market-analytics`` stage.

Reads the committed marts in ``data/market/`` (no warehouse needed) and writes five results:

* **Mark dispersion**: for a bond marked by two or more funds on the same report date, the spread of their
  prices, overall and between managers; by period and Ian group, and whether it widened after Ian.
* **Market-wide Ian study**: v1's constant-holdings design (``analytics/event_study.py``) in every fund that
  reported either side of landfall, on each fund's own report dates, with v1's pre-event price >= 80 rule.
* **Fund flows**: each fund's net assets and cat bond holdings report to report, with entries and exits,
  and the market's change per period split into entries, exits and funds that held on both dates.
* **Pricing** (``market/pricing.py``): coupon margins, spreads at the funds' marks and new bonds' margins.
* **Alerts**: a quarterly diff (new bonds, bonds marked down >= 10 points, funds entering or leaving),
  written as a markdown digest.

Tables go to ``data/market/analytics/*.parquet`` (committed; the directory site reads them) and CSVs plus
the digests to ``output/market/analytics/``.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
from scipy import stats

from catbond import config
from catbond.analytics.event_study import (
    IAN_LANDFALL,
    MIN_PRE_PRICE,
    UNCLASSIFIED,
    assign_group,
    fund_windows,
)
from catbond.market.marts import PAR_PRICE_MAX
from catbond.market.pricing import pricing

log = logging.getLogger(__name__)

SQL_PATH = Path(__file__).with_name("analytics.sql")
MARKET_DIR = config.DATA_DIR / "market"
TABLES_DIR = MARKET_DIR / "analytics"
OUTPUT_DIR = config.OUTPUT_DIR / "market" / "analytics"
MARKDOWN_PTS = 10.0  # alerts: a fund's mark down this many points or more since its previous report
# Dispersion leaves out positions under this much par. Three bonds have any: Hestia Re 2022-1, Putnam Re
# 2021-1 and Espada Re 2016-1, all repaid or written down to a residual (a fund marks Putnam's at 0.01, worth
# $0.16, another at 100).
MIN_PAR = 25_000
WIDE_PTS = 1.0  # dispersion: share of bond × dates whose funds' prices are more than a point apart
# Ian dispersion windows (report months): the quarter before landfall, and the quarter from its month on
# (a 2022-09-30 report is two days after landfall).
IAN_DISPERSION_PRE = (date(2022, 6, 1), date(2022, 8, 1))
IAN_DISPERSION_POST = (date(2022, 9, 1), date(2022, 11, 1))

# Manager key: the first word of the fund's name, or of its registrant's when the fund's own name starts with
# a generic word; then aliases for one adviser under several names. A heuristic, used only to say whether two
# funds that mark a bond differently are under one manager (METHODOLOGY §11.7).
GENERIC_FIRST_WORDS = {"capital", "multi-asset", "multi-strategy", "global", "the"}
MANAGER_ALIASES = {
    "victory": "pioneer",  # Victory Pioneer funds: Pioneer's funds after Victory Capital bought Amundi US
    "amundi": "pioneer",  # Amundi US was Pioneer's adviser (Pioneer Series Trust IV)
    "college": "nuveen",  # TIAA's CREF accounts and TIAA-CREF funds are advised by Nuveen
    "tiaa-cref": "nuveen",
    "nushares": "nuveen",
    "nvit": "nationwide",
    "nb": "neuberger",
    "mml": "massmutual",
    "aim": "invesco",
}


def manager_key(series_name: str | None, registrant_name: str | None) -> str:
    def first(name: str | None) -> str:
        words = re.findall(r"[a-z0-9][a-z0-9&'-]*", (name if isinstance(name, str) else "").lower())
        return words[0] if words else ""

    key = first(series_name)
    if key in GENERIC_FIRST_WORDS or not key:
        key = first(registrant_name) or key
    return MANAGER_ALIASES.get(key, key)


def prev_period(period: str) -> str:
    year, q = int(period[:4]), int(period[-1])
    return f"{year - 1}Q4" if q == 1 else f"{year}Q{q - 1}"


# ---- loading ------------------------------------------------------------------------------------------
def connect(market_dir: Path = MARKET_DIR) -> duckdb.DuckDBPyConnection:
    """An in-memory database with the marts as h, b, f, fp, p and the analytics tables built."""
    con = duckdb.connect()
    con.execute("PRAGMA disable_progress_bar")
    for alias, name in (
        ("h", "mart_catbond_holding"),
        ("b", "mart_bond"),
        ("f", "mart_fund"),
        ("fp", "mart_fund_period"),
        ("p", "mart_period"),
    ):
        path = (Path(market_dir) / f"{name}.parquet").as_posix()
        con.execute(f"CREATE TABLE {alias} AS SELECT * FROM read_parquet('{path}')")
    funds = con.execute("SELECT fund_key, series_name, registrant_name FROM f").df()
    funds["manager_key"] = [
        manager_key(s, r) for s, r in zip(funds.series_name, funds.registrant_name, strict=True)
    ]
    con.register("_mgr", funds[["fund_key", "manager_key"]])
    con.execute("CREATE TABLE fund_manager AS SELECT * FROM _mgr")
    con.unregister("_mgr")
    sql = SQL_PATH.read_text(encoding="utf-8").replace("{PAR_PRICE_MAX}", str(PAR_PRICE_MAX))
    con.execute(sql.replace("{MIN_PAR}", str(MIN_PAR)))
    return con


def _bond_groups(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Bond key -> label, region, peril and v1's Ian group (Unclassified when v1 does not know the bond)."""
    b = con.execute(
        """SELECT bond_key, COALESCE(deal_name || COALESCE(' Class ' || class, ''), issuer_title, issuer_name)
               AS bond, COALESCE(region, ?) AS region, COALESCE(peril, ?) AS peril FROM b""",
        [UNCLASSIFIED, UNCLASSIFIED],
    ).df()
    b["group"] = [assign_group(r, p) for r, p in zip(b.region, b.peril, strict=True)]
    return b


# ---- mark dispersion -------------------------------------------------------------------------------------
def _summarise(df: pd.DataFrame) -> dict:
    cross = df.manager_range_pts.dropna()
    return {
        "n_bond_months": len(df),
        "n_bonds": df.bond_key.nunique(),
        "median_range_pts": df.range_pts.median(),
        "mean_range_pts": df.range_pts.mean(),
        "p90_range_pts": df.range_pts.quantile(0.9),
        "p95_range_pts": df.range_pts.quantile(0.95),
        "max_range_pts": df.range_pts.max(),
        "share_wide": (df.range_pts > WIDE_PTS).mean(),
        "n_cross_manager": len(cross),
        "median_manager_range_pts": cross.median() if len(cross) else None,
        "mean_manager_range_pts": cross.mean() if len(cross) else None,
        "p95_manager_range_pts": cross.quantile(0.95) if len(cross) else None,
        "share_manager_wide": (cross > WIDE_PTS).mean() if len(cross) else None,
    }


def dispersion(con: duckdb.DuckDBPyConnection) -> dict[str, pd.DataFrame | dict]:
    """Per bond × report month (``dispersion_bond_month``), per period, per period × Ian group, and Ian."""
    groups = _bond_groups(con)
    d = con.execute("SELECT * FROM dispersion_bond_month").df().merge(groups, on="bond_key", how="left")
    complete = dict(con.execute("SELECT period, complete FROM p").fetchall())
    by_period = pd.DataFrame(
        [{"period": per, "complete": complete.get(per)} | _summarise(g) for per, g in d.groupby("period")]
    )
    by_group = pd.DataFrame(
        [{"period": per, "group": grp} | _summarise(g) for (per, grp), g in d.groupby(["period", "group"])]
    )
    return {"bond_month": d, "by_period": by_period, "by_group": by_group, "ian": _ian_dispersion(d)}


def _ian_dispersion(d: pd.DataFrame) -> dict:
    """Did funds disagree more after Ian? Bonds marked by 2+ managers both in a report month of the quarter
    before landfall and in one of the quarter after: each bond's last cross-manager range before against its
    first after (Wilcoxon signed-rank, two-sided), by group; and every bond × month, unpaired."""
    lo, hi = (pd.Timestamp(x) for x in IAN_DISPERSION_PRE)
    lo2, hi2 = (pd.Timestamp(x) for x in IAN_DISPERSION_POST)
    rd = pd.to_datetime(d.mark_month)
    x = d[d.manager_range_pts.notna()]
    xd = pd.to_datetime(x.mark_month)
    pre = x[(xd >= lo) & (xd <= hi)].sort_values("mark_month").groupby("bond_key").last()
    post = x[(xd >= lo2) & (xd <= hi2)].sort_values("mark_month").groupby("bond_key").first()
    pair = pre[["group", "manager_range_pts"]].merge(
        post[["manager_range_pts"]], left_index=True, right_index=True, suffixes=("_pre", "_post")
    )
    out = {
        "pre_window": [str(v) for v in IAN_DISPERSION_PRE],
        "post_window": [str(v) for v in IAN_DISPERSION_POST],
    }
    for name, g in [("all", pair), *pair.groupby("group")]:
        diff = g.manager_range_pts_post - g.manager_range_pts_pre
        rec = {
            "n_bonds": len(g),
            "mean_range_pre": g.manager_range_pts_pre.mean(),
            "mean_range_post": g.manager_range_pts_post.mean(),
            "median_range_pre": g.manager_range_pts_pre.median(),
            "median_range_post": g.manager_range_pts_post.median(),
            "n_wider": int((diff > 0).sum()),
            "n_narrower": int((diff < 0).sum()),
        }
        nonzero = diff[diff != 0]
        if len(nonzero) >= 5:
            rec["wilcoxon_p"] = float(stats.wilcoxon(nonzero).pvalue)
        out[name] = rec
    windows = {"pre": (rd >= lo) & (rd <= hi), "post": (rd >= lo2) & (rd <= hi2)}
    out["all_bond_months"] = {k: _summarise(d[m]) for k, m in windows.items()}
    return out


# ---- market-wide Ian ------------------------------------------------------------------------------------
@dataclass
class MarketIan:
    pairs: pd.DataFrame  # fund × bond held at both of the fund's dates
    funds: pd.DataFrame  # one row per fund with a window
    groups: pd.DataFrame  # pooled by group: fund × bond pairs and bond-level averages
    tests: dict = field(default_factory=dict)


def market_ian(con: duckdb.DuckDBPyConnection, windows_for=fund_windows) -> MarketIan:
    """v1's constant-holdings Ian study in every fund with reports either side of landfall.

    For each fund: its last report before landfall and its first on or after it (``fund_windows``); the bonds
    held at both with a price per 100 of par; ``impaired_pre`` when the price before was under 80 (v1's rule:
    kept in dollar totals, left out of mark changes). Pooled two ways: fund × bond pairs, and bond-level (a
    bond's mean change across the funds that held it), which the treated-vs-control tests use, since one bond
    held by several funds is not several observations."""
    groups = _bond_groups(con)
    dates = con.execute("SELECT fund_key, report_date FROM fp ORDER BY 1, 2").df()
    names = dict(con.execute("SELECT fund_key, series_name FROM f").fetchall())
    nav = {
        (k, pd.Timestamp(d)): v
        for k, d, v in con.execute("SELECT fund_key, report_date, net_assets_usd FROM fp").fetchall()
    }
    marks = con.execute(
        f"""SELECT fund_key, report_date, bond_key, value_usd,
                  CASE WHEN price_pct <= {PAR_PRICE_MAX} THEN price_pct END AS price_pct,
                  -- principal in USD as the fund pipeline (§11.6): the balance of a USD principal amount
                  CASE WHEN unit = 'PA' AND currency_code = 'USD' THEN balance
                       WHEN price_pct > 0 AND price_pct <= {PAR_PRICE_MAX} THEN value_usd * 100 / price_pct
                  END AS principal_usd
           FROM h"""
    ).df()
    marks["report_date"] = pd.to_datetime(marks.report_date)
    frames, fund_rows = [], []
    for key, g in dates.groupby("fund_key"):
        w = windows_for([pd.Timestamp(x).date() for x in g.report_date])
        if not w:
            continue
        pre, post = pd.Timestamp(w[0]), pd.Timestamp(w[1])
        m = marks[marks.fund_key == key]
        a = m[m.report_date == pre].drop(columns=["fund_key", "report_date"])
        z = m[m.report_date == post].drop(columns=["fund_key", "report_date"])
        both = a.merge(z, on="bond_key", suffixes=("_pre", "_post"))
        both = both[both.price_pct_pre.notna() & both.price_pct_post.notna()]  # v1: priced at both
        if both.empty:
            continue
        both = both.assign(fund_key=key, pre_date=pre, post_date=post)
        both["d_price"] = both.price_pct_post - both.price_pct_pre
        # v1: mark-to-market on the principal held before the event (later trades ignored)
        both["d_value_usd"] = both.d_price / 100.0 * both.principal_usd_pre
        both["impaired_pre"] = both.price_pct_pre < MIN_PRE_PRICE
        frames.append(both)
        nav_pre = nav.get((key, pre))
        fund_rows.append(
            {
                "fund_key": key,
                "series_name": names.get(key),
                "pre_date": pre.date(),
                "post_date": post.date(),
                "n_bonds": len(both),
                "n_impaired_pre": int(both.impaired_pre.sum()),
                "pre_value_usd": both.value_usd_pre.sum(),
                "d_value_usd": both.d_value_usd.sum(),
                "net_assets_pre_usd": nav_pre,
                "d_value_pct_nav": 100 * both.d_value_usd.sum() / nav_pre if nav_pre else None,
            }
        )
    if not frames:  # no fund reported either side of landfall (a test fixture without 2022Q3)
        return MarketIan(pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), {"n_funds": 0, "n_pairs": 0})
    pairs = pd.concat(frames, ignore_index=True).merge(groups, on="bond_key", how="left")
    funds = pd.DataFrame(fund_rows).sort_values("pre_value_usd", ascending=False, ignore_index=True)
    clean = pairs[~pairs.impaired_pre]  # mark changes: priced 80 or more before, as v1
    bond_level = clean.groupby(["bond_key", "group"], as_index=False).agg(
        d_price=("d_price", "mean"), n_funds=("fund_key", "nunique")
    )
    rows = []
    for grp, g in clean.groupby("group"):
        bl = bond_level[bond_level.group == grp]
        rows.append(
            {
                "group": grp,
                "n_pairs": len(g),
                "n_bonds": g.bond_key.nunique(),
                "n_funds": g.fund_key.nunique(),
                "pair_mean_d_price": g.d_price.mean(),
                "pair_median_d_price": g.d_price.median(),
                "bond_mean_d_price": bl.d_price.mean(),
                "bond_median_d_price": bl.d_price.median(),
                "pre_value_usd": pairs[pairs.group == grp].value_usd_pre.sum(),
                "d_value_usd": pairs[pairs.group == grp].d_value_usd.sum(),  # impaired bonds included, as v1
                "n_impaired_excluded": int(((pairs.group == grp) & pairs.impaired_pre).sum()),
            }
        )
    order = {"treated": 0, "us_other": 1, "control": 2, "unclassified": 3}
    by_group = pd.DataFrame(rows).sort_values("group", key=lambda s: s.map(order), ignore_index=True)
    t = bond_level[bond_level.group == "treated"].d_price
    c = bond_level[bond_level.group == "control"].d_price
    tests = {"n_treated_bonds": len(t), "n_control_bonds": len(c)}
    if len(t) >= 2 and len(c) >= 2:
        tests |= {
            "treated_mean": t.mean(),
            "control_mean": c.mean(),
            "treated_minus_control_mean": t.mean() - c.mean(),
            "treated_minus_control_median": t.median() - c.median(),
            "welch_p": float(stats.ttest_ind(t, c, equal_var=False).pvalue),
            "mann_whitney_p_one_sided": float(stats.mannwhitneyu(t, c, alternative="less").pvalue),
        }
    tests |= {
        "landfall": str(IAN_LANDFALL),
        "n_funds": len(funds),
        "n_pairs": len(pairs),
        "d_value_usd": float(pairs.d_value_usd.sum()),
    }
    return MarketIan(pairs, funds, by_group, tests)


# ---- fund flows --------------------------------------------------------------------------------------------
def flows(con: duckdb.DuckDBPyConnection) -> dict[str, pd.DataFrame]:
    """``fund_flows`` (fund × report) and the market per period: entries, exits (including funds that stopped
    reporting after holding) and the change from funds holding at both reports. Changes in holdings value mix
    purchases, sales and price moves: N-PORT gives positions, not trades."""
    ff = con.execute("SELECT * FROM fund_flows").df()
    periods = [r[0] for r in con.execute("SELECT period FROM p ORDER BY 1").fetchall()]
    complete = dict(con.execute("SELECT period, complete FROM p").fetchall())
    # A fund that held cat bonds and filed no report in the next period, while that period is complete,
    # left the data (merged, liquidated or deregistered): an exit in that period.
    last = ff.sort_values("period").groupby("fund_key").last()
    gone = []
    for key, r in last.iterrows():
        nxt = periods[periods.index(r.period) + 1] if r.period != periods[-1] else None
        if r.catbond_usd > 0 and nxt and complete.get(nxt):
            gone.append(
                {
                    "fund_key": key,
                    "series_name": r.series_name,
                    "period": nxt,
                    "prev_period": r.period,
                    "prev_catbond_usd": r.catbond_usd,
                    "status": "stopped_reporting",
                }
            )
    exits_gone = pd.DataFrame(
        gone, columns=["fund_key", "series_name", "period", "prev_period", "prev_catbond_usd", "status"]
    )
    rows = []
    for per in periods:
        cur = ff[ff.period == per]
        consecutive = cur.prev_period == cur.period.map(prev_period)
        entries = cur[cur.status == "entry"]
        exits = cur[cur.status == "exit"]
        stopped = exits_gone[exits_gone.period == per]
        held = cur[(cur.status == "holding") & consecutive]
        rows.append(
            {
                "period": per,
                "complete": complete.get(per),
                "n_funds_holding": int((cur.catbond_usd > 0).sum()),
                "catbond_usd": cur.catbond_usd.sum(),
                "n_entries": len(entries),
                "entries_usd": entries.catbond_usd.sum(),
                "n_exits": len(exits) + len(stopped),
                "exits_usd": exits.prev_catbond_usd.sum() + stopped.prev_catbond_usd.sum(),
                "n_continuing": len(held),
                "continuing_d_usd": held.d_catbond_usd.sum(),
                "n_continuing_up": int((held.d_catbond_usd > 0).sum()),
                "n_continuing_down": int((held.d_catbond_usd < 0).sum()),
            }
        )
    market = pd.DataFrame(rows)
    exits_all = pd.concat(
        [
            ff[ff.status == "exit"][
                ["fund_key", "series_name", "period", "prev_period", "prev_catbond_usd", "status"]
            ],
            exits_gone,
        ],
        ignore_index=True,
    ).sort_values(["period", "fund_key"], ignore_index=True)
    return {"fund_flows": ff, "market_flows": market, "exits": exits_all}


# ---- alerts ----------------------------------------------------------------------------------------------
def latest_complete_period(con: duckdb.DuckDBPyConnection) -> str | None:
    return con.execute("SELECT MAX(period) FROM p WHERE complete").fetchone()[0]


def alerts(con: duckdb.DuckDBPyConnection, period: str, fl: dict[str, pd.DataFrame] | None = None) -> dict:
    """What changed in ``period`` against the period before: new bonds, marks down >= 10 points at the same
    fund (consecutive reports), funds entering and leaving."""
    fl = fl or flows(con)
    before = prev_period(period)
    groups = _bond_groups(con)
    names = dict(con.execute("SELECT fund_key, series_name FROM f").fetchall())
    new = con.execute(
        """SELECT b.bond_key, b.first_report_date, b.maturity_date, b.currency_code,
                  COUNT(DISTINCT h.fund_key) AS n_funds, SUM(h.value_usd) AS value_usd
           FROM b JOIN h ON h.bond_key = b.bond_key AND h.period = b.first_period AND h.latest_in_period
           WHERE b.first_period = ? GROUP BY ALL ORDER BY value_usd DESC""",
        [period],
    ).df()
    new = new.merge(groups, on="bond_key", how="left")
    mc = con.execute(
        "SELECT * FROM mark_changes WHERE period = ? AND prev_period = ? AND d_price <= ? ORDER BY d_price",
        [period, before, -MARKDOWN_PTS],
    ).df()
    mc = mc.merge(groups, on="bond_key", how="left").assign(series_name=lambda d: d.fund_key.map(names))
    ff = fl["fund_flows"]
    entering = ff[(ff.period == period) & (ff.status == "entry")].sort_values("catbond_usd", ascending=False)
    leaving = fl["exits"][fl["exits"].period == period].sort_values("prev_catbond_usd", ascending=False)
    return {
        "period": period,
        "prev_period": before,
        "new_bonds": new,
        "markdowns": mc,
        "entering": entering,
        "leaving": leaving,
    }


def _usd(x: float) -> str:
    return f"${x / 1e6:,.1f}m"


def digest(a: dict, market: pd.DataFrame) -> str:
    """The alerts as a markdown digest."""
    per, before = a["period"], a["prev_period"]
    row = market.set_index("period").loc[per]
    lines = [
        f"# Cat bond market alerts: {per} against {before}",
        "",
        "Source: SEC Form N-PORT data sets, cat bonds found by the screener (data/market/). Each fund",
        "reports the last month of its fiscal quarter, so a period mixes report dates. Prices are per 100",
        "of par.",
        "",
        f"- Funds holding cat bonds: {int(row.n_funds_holding)}; holdings {_usd(row.catbond_usd)}.",
        f"- New bonds: {len(a['new_bonds'])}. Marks down {MARKDOWN_PTS:.0f}+ points: {len(a['markdowns'])}"
        f" (fund × bond). Funds entering: {len(a['entering'])}; leaving: {len(a['leaving'])}.",
        "",
        f"## New bonds (first held by any fund in {per})",
        "",
    ]
    if a["new_bonds"].empty:
        lines.append("None.")
    else:
        lines += [
            "| Bond | Bond key | Region / peril | Maturity | Funds | Value |",
            "|---|---|---|---|---|---|",
        ]
        for r in a["new_bonds"].itertuples():
            mat = "" if pd.isna(r.maturity_date) else str(pd.Timestamp(r.maturity_date).date())
            lines.append(
                f"| {r.bond} | {r.bond_key} | {r.region} / {r.peril} | {mat} | {r.n_funds} "
                f"| {_usd(r.value_usd)} |"
            )
    lines += ["", f"## Marked down {MARKDOWN_PTS:.0f} points or more (same fund, {before} to {per})", ""]
    if a["markdowns"].empty:
        lines.append("None.")
    else:
        lines += ["| Bond | Fund | Before | After | Change |", "|---|---|---|---|---|"]
        for r in a["markdowns"].itertuples():
            lines.append(
                f"| {r.bond} | {r.series_name} | {r.prev_price_pct:.2f} "
                f"({pd.Timestamp(r.prev_report_date).date()}) | {r.price_pct:.2f} "
                f"({pd.Timestamp(r.report_date).date()}) | {r.d_price:+.2f} |"
            )
    lines += ["", f"## Funds entering (cat bonds in {per}, none at their previous report)", ""]
    if a["entering"].empty:
        lines.append("None.")
    else:
        lines += ["| Fund | Cat bonds | % of net assets |", "|---|---|---|"]
        for r in a["entering"].itertuples():
            lines.append(f"| {r.series_name} | {_usd(r.catbond_usd)} | {r.catbond_pct_nav:.2f}% |")
    lines += ["", f"## Funds leaving (held cat bonds in their previous report, none in {per})", ""]
    if a["leaving"].empty:
        lines.append("None.")
    else:
        lines += ["| Fund | Held before | How |", "|---|---|---|"]
        for r in a["leaving"].itertuples():
            how = "stopped reporting" if r.status == "stopped_reporting" else "reported, no cat bonds"
            lines.append(f"| {r.series_name} | {_usd(r.prev_catbond_usd)} ({r.prev_period}) | {how} |")
    return "\n".join(lines) + "\n"


# ---- run and write ---------------------------------------------------------------------------------------
@dataclass
class Results:
    tables: dict[str, pd.DataFrame]
    summary: dict
    digests: dict[str, str]


def run(market_dir: Path = MARKET_DIR, windows_for=fund_windows) -> Results:
    con = connect(market_dir)
    try:
        disp = dispersion(con)
        ian = market_ian(con, windows_for)
        fl = flows(con)
        latest = latest_complete_period(con)
        all_alerts = []
        digests = {}
        # every complete period whose previous period is also loaded
        loaded = {r[0] for r in con.execute("SELECT period FROM p").fetchall()}
        complete = [r[0] for r in con.execute("SELECT period FROM p WHERE complete ORDER BY 1").fetchall()]
        for per in [x for x in complete if prev_period(x) in loaded]:
            a = alerts(con, per, fl)
            all_alerts += [
                {
                    "period": per,
                    "kind": "new_bond",
                    "bond_key": r.bond_key,
                    "fund_key": None,
                    "detail": r.bond,
                    "value": r.value_usd,
                }
                for r in a["new_bonds"].itertuples()
            ]
            all_alerts += [
                {
                    "period": per,
                    "kind": "markdown",
                    "bond_key": r.bond_key,
                    "fund_key": r.fund_key,
                    "detail": f"{r.bond}: {r.prev_price_pct:.2f} -> {r.price_pct:.2f}",
                    "value": r.d_price,
                }
                for r in a["markdowns"].itertuples()
            ]
            all_alerts += [
                {
                    "period": per,
                    "kind": "fund_entry",
                    "bond_key": None,
                    "fund_key": r.fund_key,
                    "detail": r.series_name,
                    "value": r.catbond_usd,
                }
                for r in a["entering"].itertuples()
            ]
            all_alerts += [
                {
                    "period": per,
                    "kind": "fund_exit",
                    "bond_key": None,
                    "fund_key": r.fund_key,
                    "detail": r.series_name,
                    "value": r.prev_catbond_usd,
                }
                for r in a["leaving"].itertuples()
            ]
            if per == latest:
                digests[per] = digest(a, fl["market_flows"])
        tables = {
            "dispersion_bond_month": disp["bond_month"],
            "dispersion_by_period": disp["by_period"],
            "dispersion_by_group": disp["by_group"],
            "ian_market_pairs": ian.pairs,
            "ian_market_funds": ian.funds,
            "ian_market_groups": ian.groups,
            "fund_flows": fl["fund_flows"],
            "market_flows": fl["market_flows"],
            "fund_exits": fl["exits"],
            "alerts": pd.DataFrame(all_alerts),
            "fund_manager": con.execute("SELECT * FROM fund_manager ORDER BY 1").df(),
            **pricing(con),
        }
        summary = {
            "par_price_max": PAR_PRICE_MAX,
            "latest_complete_period": latest,
            "dispersion_all": _summarise(disp["bond_month"]),
            "dispersion_ian": disp["ian"],
            "ian_market": ian.tests,
            "markdown_alert_pts": MARKDOWN_PTS,
        }
        return Results(tables, summary, digests)
    finally:
        con.close()


def _jsonable(x):
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, float | int) and not isinstance(x, bool):
        return None if pd.isna(x) else (round(x, 6) if isinstance(x, float) else x)
    return x.item() if hasattr(x, "item") else x


def write(results: Results, tables_dir: Path = TABLES_DIR, out_dir: Path = OUTPUT_DIR) -> dict[str, Path]:
    tables_dir, out_dir = Path(tables_dir), Path(out_dir)
    tables_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in results.tables.items():
        df.to_parquet(tables_dir / f"{name}.parquet", index=False, compression="zstd")
        df.to_csv(out_dir / f"{name}.csv", index=False)
    summary = json.dumps(_jsonable(results.summary), indent=2, default=str)
    (tables_dir / "summary.json").write_text(summary, encoding="utf-8")
    (out_dir / "summary.json").write_text(summary, encoding="utf-8")
    for per, text in results.digests.items():
        (out_dir / f"alerts_{per}.md").write_text(text, encoding="utf-8")
    return {"tables": tables_dir, "output": out_dir}
