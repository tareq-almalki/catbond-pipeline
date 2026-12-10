"""Expected loss per bond for the optimizer: published EL where curated, otherwise a flagged proxy.

``EL_proxy = spread / m`` where ``m`` is the median spread-to-EL multiple of bonds in the same period that
have both a published EL and a positive coupon margin. With fewer than ``MIN_MATCHED`` such bonds in the
period, the multiple is pooled across all periods (``m_source = 'pooled'``). Bonds without a positive
margin (zero-margin discount notes, fixed coupons) get no proxy and stay out of the optimizer universe.
"""

from __future__ import annotations

from datetime import date

import duckdb
import numpy as np
import pandas as pd

MIN_MATCHED = 5


def _multiples(df: pd.DataFrame) -> pd.Series:
    ok = df.expected_loss_pct.notna() & (df.expected_loss_pct > 0) & (df.spread_bps > 0)
    return (df.loc[ok, "spread_bps"] / 100.0) / df.loc[ok, "expected_loss_pct"]


def expected_loss_table(con: duckdb.DuckDBPyConnection, period: date) -> pd.DataFrame:
    df = con.execute(
        """
        SELECT bond_id, description, deal_name, class, region, peril, region_peril, fair_value_usd,
               price_pct, spread_bps, coupon_index, maturity_date, expected_loss_pct, attachment_prob_pct,
               trigger_type, metadata_verified
        FROM v_catbond_holdings WHERE period_date = ?
        """,
        [period],
    ).df()
    period_m = _multiples(df)
    if len(period_m) >= MIN_MATCHED:
        m, m_source, n_m = float(period_m.median()), "period", len(period_m)
    else:
        allp = con.execute(
            "SELECT spread_bps, expected_loss_pct FROM v_catbond_holdings WHERE expected_loss_pct IS NOT NULL"
        ).df()
        pooled = _multiples(allp)
        m, m_source, n_m = (
            (float(pooled.median()), "pooled", len(pooled)) if len(pooled) else (np.nan, "none", 0)
        )

    df["el_source"] = np.where(
        df.expected_loss_pct.notna(),
        np.where(df.metadata_verified.fillna(False), "published", "published_unverified"),
        np.where((df.spread_bps > 0) & np.isfinite(m), "proxy", "missing"),
    )
    df["el_used_pct"] = np.where(
        df.expected_loss_pct.notna(),
        df.expected_loss_pct,
        np.where(df.el_source == "proxy", (df.spread_bps / 100.0) / m, np.nan),
    )
    df["spread_el_multiple"] = m
    df["multiple_source"] = m_source
    df["multiple_n"] = n_m
    return df
