"""Hurricane Ian (Florida landfall 2022-09-28) event study on the fund's own quarter-end marks.

Windows: pre 2022-07-31, post 2022-10-31, recovery 2023-01-31 and 2023-04-30.
Core result uses a **constant-holdings set**: event-linked bonds held at both pre and post (same
``bond_id``), so purchases, sales and maturities between snapshots cannot move the numbers.

Group statistics, the significance tests and the scenario calibration use only bonds priced at least
``MIN_PRE_PRICE`` (80) before the event: bonds already written down for earlier losses (e.g. Caelus Re 2018,
priced 0.5-73 in July 2022) say nothing about Ian and add noise. The fund-level dollar impact keeps every
bond, because those dollars really moved; the all-bonds test is kept as a sensitivity (``all_bonds_*``).

Groups (by the schedule's region / peril at the pre date):
* ``treated``  United States Windstorm or Multiperil (Ian's exposure);
* ``us_other`` other US perils excluding earthquake (e.g. FloodSmart Re: NFIP flood, also hit by Ian);
* ``control``  earthquake anywhere and every non-US bond;
* ``unclassified`` (other funds, Phase 11) a bond whose region and peril are unknown: never control.

Other funds report on other calendars: ``fund_windows`` picks a fund's own reports around landfall, and
``run_event_study`` takes them as arguments (the defaults are Stone Ridge's).

A seasonal comparison repeats the measurement for the Jul → Oct quarter of every year with marks on both
ends, because cat bond marks normally drift up through the wind season as risk elapses. Several of those
quarters had their own US landfalls (labelled in ``SEASON_EVENTS``), so the comparison is context, not a
clean placebo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import duckdb
import pandas as pd
from scipy import stats

IAN_LANDFALL = date(2022, 9, 28)
PRE = date(2022, 7, 31)
POST = date(2022, 10, 31)
RECOVERY = (date(2023, 1, 31), date(2023, 4, 30))
# Major US hurricane landfalls inside each Jul 31 -> Oct 31 window (public NHC record), for labelling only.
SEASON_EVENTS = {
    2019: "Dorian (Bahamas; minor US)",
    2020: "Laura, Sally, Delta (Gulf coast)",
    2021: "Ida (Louisiana, 2021-08-29)",
    2022: "Ian (Florida, 2022-09-28)",
    2023: "Idalia (Florida Big Bend, 2023-08-30)",
    2024: "Helene (2024-09-26), Milton (2024-10-09), Florida",
    2025: "no major US landfall",
}
GROUPS = ("treated", "us_other", "control", "unclassified")
MIN_PRE_PRICE = 80.0
UNCLASSIFIED = "Unclassified"  # region and peril of a bond v1 does not know (other funds)
MAX_WINDOW_DAYS = 123  # pre and post reports at most about four months apart


def assign_group(region: str, peril: str) -> str:
    if region in (None, UNCLASSIFIED) or peril in (None, UNCLASSIFIED):
        return "unclassified"
    if region == "United States" and peril in ("Windstorm", "Multiperil"):
        return "treated"
    if region == "United States" and peril != "Earthquake":
        return "us_other"
    return "control"


def _snapshot(con: duckdb.DuckDBPyConnection, period: date) -> pd.DataFrame:
    return con.execute(
        """SELECT bond_id, description, region, peril, price_pct, fair_value_usd, principal_usd,
                  maturity_date, net_assets_usd
           FROM v_catbond_holdings WHERE period_date = ?""",
        [period],
    ).df()


def constant_holdings(con: duckdb.DuckDBPyConnection, pre: date, post: date) -> pd.DataFrame:
    """Bonds held at both dates, with mark and value changes. Price changes are in price points."""
    a, b = _snapshot(con, pre), _snapshot(con, post)
    df = a.merge(b, on="bond_id", suffixes=("_pre", "_post"))
    df = df[df.price_pct_pre.notna() & df.price_pct_post.notna()].copy()
    df["region"], df["peril"] = df.region_pre, df.peril_pre
    df["group"] = [assign_group(r, p) for r, p in zip(df.region, df.peril, strict=True)]
    df["d_price"] = df.price_pct_post - df.price_pct_pre
    df["rel_change"] = df.price_pct_post / df.price_pct_pre - 1
    # Mark-to-market impact on the principal held before the event (ignores later trades).
    df["d_value_usd"] = df.d_price / 100.0 * df.principal_usd_pre
    df["impaired_pre"] = df.price_pct_pre < MIN_PRE_PRICE
    return df


def _tests(panel: pd.DataFrame) -> dict:
    t = panel[panel.group == "treated"].d_price
    c = panel[panel.group == "control"].d_price
    if len(t) < 2 or len(c) < 2:  # another fund may hold too few classified bonds to compare
        return {"n_treated": len(t), "n_control": len(c)}
    welch = stats.ttest_ind(t, c, equal_var=False)
    mw = stats.mannwhitneyu(t, c, alternative="less")
    return {
        "n_treated": len(t),
        "n_control": len(c),
        "treated_mean": float(t.mean()),
        "control_mean": float(c.mean()),
        "treated_minus_control_mean": float(t.mean() - c.mean()),
        "treated_minus_control_median": float(t.median() - c.median()),
        "welch_t": float(welch.statistic),
        "welch_p": float(welch.pvalue),
        "mann_whitney_p_one_sided": float(mw.pvalue),
    }


@dataclass
class EventStudy:
    panel: pd.DataFrame  # constant-holdings set, one row per bond
    by_group: pd.DataFrame
    largest_markdowns: pd.DataFrame
    fund_impact: dict
    recovery: pd.DataFrame
    seasons: pd.DataFrame
    tests: dict = field(default_factory=dict)
    turnover: dict = field(default_factory=dict)


def _group_table(panel: pd.DataFrame) -> pd.DataFrame:
    g = panel.groupby("group")
    out = pd.DataFrame(
        {
            "n_bonds": g.size(),
            "pre_value_usd": g.fair_value_usd_pre.sum(),
            "mean_d_price": g.d_price.mean(),
            "median_d_price": g.d_price.median(),
            "p10_d_price": g.d_price.quantile(0.10),
            "min_d_price": g.d_price.min(),
            "d_value_usd": g.d_value_usd.sum(),
            # value-weighted relative change of the group's marks (used for scenario calibration)
            "vw_rel_change": g.apply(
                lambda x: (x.rel_change * x.fair_value_usd_pre).sum() / x.fair_value_usd_pre.sum(),
                include_groups=False,
            ),
            "share_marked_down_5pts": g.apply(lambda x: (x.d_price <= -5).mean(), include_groups=False),
        }
    )
    return out.reindex([gr for gr in GROUPS if gr in out.index])


def fund_windows(report_dates: list[date]) -> tuple[date, date, tuple[date, ...]] | None:
    """A fund's own Ian windows: its last report before landfall, its first on or after it (at most
    ``MAX_WINDOW_DAYS`` apart), and the next two as the recovery path. None when it has no such pair."""
    dates = sorted(set(report_dates))
    before = [d for d in dates if d < IAN_LANDFALL]
    after = [d for d in dates if d >= IAN_LANDFALL]
    if not before or not after or (after[0] - before[-1]).days > MAX_WINDOW_DAYS:
        return None
    return before[-1], after[0], tuple(after[1:3])


def run_event_study(
    con: duckdb.DuckDBPyConnection,
    pre: date = PRE,
    post: date = POST,
    recovery: tuple[date, ...] = RECOVERY,
) -> EventStudy:
    panel = constant_holdings(con, pre, post)
    clean = panel[~panel.impaired_pre]
    by_group = _group_table(clean)

    nav_pre = float(panel.net_assets_usd_pre.iloc[0])
    pre_all = _snapshot(con, pre)
    post_all = _snapshot(con, post)
    impact = {
        "pre_date": pre,
        "post_date": post,
        "landfall": IAN_LANDFALL,
        "net_assets_pre_usd": nav_pre,
        "book_pre_usd": float(pre_all.fair_value_usd.sum()),
        "constant_set_n": len(panel),
        "constant_set_n_impaired_pre": int(panel.impaired_pre.sum()),
        "constant_set_pre_usd": float(panel.fair_value_usd_pre.sum()),
        "constant_set_d_value_usd": float(panel.d_value_usd.sum()),
        "constant_set_d_value_pct_nav": float(100 * panel.d_value_usd.sum() / nav_pre),
        "treated_d_value_usd": float(panel.loc[panel.group == "treated", "d_value_usd"].sum()),
        "treated_d_value_pct_nav": float(
            100 * panel.loc[panel.group == "treated", "d_value_usd"].sum() / nav_pre
        ),
        # total fair value / total principal: written-down bonds count at their par
        "book_par_price_pre": float(100 * pre_all.fair_value_usd.sum() / pre_all.principal_usd.sum()),
        "book_par_price_post": float(100 * post_all.fair_value_usd.sum() / post_all.principal_usd.sum()),
    }
    turnover = {
        "pre_only_n": len(set(pre_all.bond_id) - set(post_all.bond_id)),
        "post_only_n": len(set(post_all.bond_id) - set(pre_all.bond_id)),
        "pre_only_matured_by_post": int(
            (pre_all[~pre_all.bond_id.isin(post_all.bond_id)].maturity_date <= pd.Timestamp(post)).sum()
        ),
    }

    tests = _tests(clean) | {f"all_bonds_{k}": v for k, v in _tests(panel).items()}

    largest = panel.nsmallest(12, "d_price")[
        [
            "description_pre",
            "region",
            "peril",
            "group",
            "price_pct_pre",
            "price_pct_post",
            "d_price",
            "d_value_usd",
            "impaired_pre",
        ]
    ].rename(columns={"description_pre": "description"})

    # Recovery path for constant-set bonds still held later.
    frames = [clean[["bond_id", "description_pre", "group", "price_pct_pre", "price_pct_post"]]]
    path = frames[0].rename(columns={"description_pre": "description"})
    for d in recovery:
        snap = _snapshot(con, d)[["bond_id", "price_pct"]].rename(columns={"price_pct": f"price_{d:%Y_%m}"})
        path = path.merge(snap, on="bond_id", how="left")
    recovery_cols = [c for c in path.columns if c.startswith("price_")]
    rec_group = path.groupby("group")[
        ["price_pct_pre", "price_pct_post", *[c for c in recovery_cols if c[6:8] == "20"]]
    ]
    recovery = rec_group.median().reindex([g for g in GROUPS if g in path.group.unique()])
    for c in recovery_cols:  # medians cover only the bonds still held on that date
        recovery[f"n_held_{c[6:]}"] = path.groupby("group")[c].count()

    seasons = seasonal_comparison(con, pre, post)
    return EventStudy(panel, by_group, largest, impact, recovery, seasons, tests, turnover)


def seasonal_comparison(con: duckdb.DuckDBPyConnection, pre: date = PRE, post: date = POST) -> pd.DataFrame:
    """Constant-holdings mark changes over the Ian window's months (Jul 31 -> Oct 31 for Stone Ridge) in
    every year with both snapshots (bonds priced below ``MIN_PRE_PRICE`` at the start excluded, as in the
    Ian result). ``SEASON_EVENTS`` labels only Stone Ridge's window, the one it was written for."""
    periods = {r[0] for r in con.execute("SELECT period_date FROM periods").fetchall()}
    labelled = (pre.month, pre.day, post.month, post.day) == (PRE.month, PRE.day, POST.month, POST.day)
    rows = []
    for year in sorted({p.year for p in periods}):
        try:
            y_pre = date(year, pre.month, pre.day)
            y_post = date(year + post.year - pre.year, post.month, post.day)
        except ValueError:  # 29 February in a common year
            continue
        if y_pre not in periods or y_post not in periods:
            continue
        full = constant_holdings(con, y_pre, y_post)
        panel = full[~full.impaired_pre]
        n_excl = full[full.impaired_pre].groupby("group").size()
        for grp, g in panel.groupby("group"):
            rows.append(
                {
                    "season": year,
                    "events": SEASON_EVENTS.get(year, "") if labelled else "",
                    "group": grp,
                    "n_bonds": len(g),
                    "n_excluded_impaired": int(n_excl.get(grp, 0)),
                    "mean_d_price": g.d_price.mean(),
                    "median_d_price": g.d_price.median(),
                    "vw_rel_change": (g.rel_change * g.fair_value_usd_pre).sum() / g.fair_value_usd_pre.sum(),
                    "share_marked_down_5pts": (g.d_price <= -5).mean(),
                    "d_value_usd": g.d_value_usd.sum(),
                }
            )
    return pd.DataFrame(rows)
