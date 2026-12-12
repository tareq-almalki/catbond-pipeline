"""Scenario shocks on a period's cat bond book.

A scenario maps selectors to relative mark changes, e.g. ``{"United States/Windstorm": -0.30,
"United States/Multiperil": -0.15}``: every bond whose ``region/peril`` matches loses that fraction of
its fair value.
Selectors are ``region/peril`` with ``*`` as a wildcard; the most specific matching selector wins
(exact > region/* > */peril > */*).

Presets calibrated to the observed Ian marks (constant holdings, 2022-07-31 → 2022-10-31): the shock for
each event-study group is that group's value-weighted relative change (``ian_like``) or its 10th-percentile
relative change (``ian_like_severe``), applied to today's book. Gains are floored at zero. The ``us_other``
group was all flood bonds in 2022, so its shock goes to US Flood only; other US perils (wildfire, mortality,
fire) take the control shock.

Every preset here and on the dashboard comes from :func:`standard_presets`, so the two cannot disagree.
"""

from __future__ import annotations

from datetime import date

import duckdb
import pandas as pd

from catbond.analytics.event_study import assign_group


def _specificity(selector: str) -> int:
    region, peril = selector.split("/", 1)
    return (region != "*") * 2 + (peril != "*")


def shock_for(region: str, peril: str, shocks: dict[str, float]) -> float:
    best, best_spec = 0.0, -1
    for sel, value in shocks.items():
        r, p = sel.split("/", 1)
        if (r in ("*", region)) and (p in ("*", peril)):
            spec = _specificity(sel)
            if spec > best_spec:
                best, best_spec = value, spec
    return best


def apply_scenario(book: pd.DataFrame, shocks: dict[str, float]) -> pd.DataFrame:
    """``book`` needs region, peril, fair_value_usd. Returns it with shock and loss columns."""
    out = book.copy()
    out["shock"] = [shock_for(r, p, shocks) for r, p in zip(out.region, out.peril, strict=True)]
    out["loss_usd"] = -out.shock * out.fair_value_usd  # positive = loss
    return out


def summarize(book: pd.DataFrame, net_assets_usd: float) -> dict:
    loss = float(book.loss_usd.sum())
    return {
        "book_usd": float(book.fair_value_usd.sum()),
        "loss_usd": loss,
        "loss_pct_book": 100 * loss / float(book.fair_value_usd.sum()),
        "loss_pct_nav": 100 * loss / net_assets_usd,
        "n_bonds_hit": int((book.shock < 0).sum()),
    }


def ian_presets(by_group: pd.DataFrame, panel: pd.DataFrame) -> dict[str, dict[str, float]]:
    """Group-level shocks from the Ian event study, mapped to region/peril selectors."""
    p10 = panel.groupby("group").rel_change.quantile(0.10)
    presets = {}
    for name, values in (("ian_like", by_group.vw_rel_change), ("ian_like_severe", p10)):
        g = {k: min(0.0, float(v)) for k, v in values.items()}
        presets[name] = {
            "United States/Windstorm": g.get("treated", 0.0),
            "United States/Multiperil": g.get("treated", 0.0),
            "United States/Earthquake": g.get("control", 0.0),
            "United States/Flood": g.get("us_other", 0.0),
            "United States/*": g.get("control", 0.0),
            "*/*": g.get("control", 0.0),
        }
    return presets


def standard_presets(by_group: pd.DataFrame, panel: pd.DataFrame) -> dict[str, dict[str, float]]:
    """The four saved scenarios: two Ian calibrations and two round-number shocks."""
    return ian_presets(by_group, panel) | {
        "us_wind_minus30_multiperil_minus15": {
            "United States/Windstorm": -0.30,
            "United States/Multiperil": -0.15,
        },
        "us_quake_minus40": {"United States/Earthquake": -0.40},
    }


def latest_book(
    con: duckdb.DuckDBPyConnection, period: date | None = None
) -> tuple[pd.DataFrame, float, date]:
    period = period or con.execute("SELECT MAX(period_date) FROM periods").fetchone()[0]
    book = con.execute(
        """SELECT bond_id, description, region, peril, fair_value_usd, price_pct, net_assets_usd
           FROM v_catbond_holdings WHERE period_date = ?""",
        [period],
    ).df()
    book["group"] = [assign_group(r, p) for r, p in zip(book.region, book.peril, strict=True)]
    return book, float(book.net_assets_usd.iloc[0]), period


def run_scenarios(
    con: duckdb.DuckDBPyConnection, presets: dict[str, dict[str, float]], period: date | None = None
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(summary per scenario, loss by region/peril per scenario) on the period's book."""
    book, nav, period = latest_book(con, period)
    rows, detail = [], []
    for name, shocks in presets.items():
        hit = apply_scenario(book, shocks)
        rows.append({"scenario": name, "period_date": period, **summarize(hit, nav), "shocks": str(shocks)})
        d = hit.groupby(["region", "peril"], as_index=False).agg(
            fair_value_usd=("fair_value_usd", "sum"), loss_usd=("loss_usd", "sum"), shock=("shock", "first")
        )
        d.insert(0, "scenario", name)
        detail.append(d)
    return pd.DataFrame(rows), pd.concat(detail, ignore_index=True)
