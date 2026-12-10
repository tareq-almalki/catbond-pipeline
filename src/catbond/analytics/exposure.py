"""Exposure analytics: thin readers over the SQL views (the SQL does the work)."""

from __future__ import annotations

import duckdb
import pandas as pd


def _q(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> pd.DataFrame:
    return con.execute(sql, params or []).df()


def book_summary(con) -> pd.DataFrame:
    return _q(con, "SELECT * FROM v_book_summary ORDER BY period_date")


def peril_mix(con) -> pd.DataFrame:
    """Long table: period × peril → fair value and % of book (stacked-area chart input)."""
    return _q(con, "SELECT * FROM v_exposure_by_peril ORDER BY period_date, fair_value_usd DESC")


def region_mix(con) -> pd.DataFrame:
    return _q(con, "SELECT * FROM v_exposure_by_region ORDER BY period_date, fair_value_usd DESC")


def region_peril(con, period=None) -> pd.DataFrame:
    if period is None:
        return _q(con, "SELECT * FROM v_exposure_by_region_peril ORDER BY period_date, fair_value_usd DESC")
    return _q(con, "SELECT * FROM v_exposure_by_region_peril WHERE period_date = ? ORDER BY 6 DESC", [period])


def heatmap(con, period) -> pd.DataFrame:
    """Region (rows) × peril (columns) % of book for one period."""
    df = region_peril(con, period)
    return df.pivot_table(index="region", columns="peril", values="pct_book", aggfunc="sum", fill_value=0.0)


def concentration(con) -> pd.DataFrame:
    return _q(con, "SELECT * FROM v_concentration ORDER BY period_date")


def maturity_ladder(con, period=None) -> pd.DataFrame:
    if period is None:
        return _q(con, "SELECT * FROM v_maturity_ladder ORDER BY period_date, maturity_year")
    return _q(con, "SELECT * FROM v_maturity_ladder WHERE period_date = ? ORDER BY maturity_year", [period])


def spread_history(con) -> pd.DataFrame:
    return _q(con, "SELECT * FROM v_spread_history ORDER BY period_date")


def trigger_mix(con) -> pd.DataFrame:
    return _q(con, "SELECT * FROM v_exposure_by_trigger ORDER BY period_date, fair_value_usd DESC")


def top_holdings(con, period, n: int = 15) -> pd.DataFrame:
    return _q(
        con,
        f"""SELECT description, region, peril, fair_value_usd, pct_nav, price_pct, spread_bps, maturity_date,
                   trigger_type, expected_loss_pct
            FROM v_catbond_holdings WHERE period_date = ? ORDER BY fair_value_usd DESC LIMIT {int(n)}""",
        [period],
    )


def peril_shift(con, first, last) -> pd.DataFrame:
    """Peril share of book at two dates and the change in percentage points."""
    df = peril_mix(con)
    a = df[df.period_date == pd.Timestamp(first)].set_index("peril").pct_book
    b = df[df.period_date == pd.Timestamp(last)].set_index("peril").pct_book
    out = pd.DataFrame({"pct_first": a, "pct_last": b}).fillna(0.0)
    out["change_pp"] = out.pct_last - out.pct_first
    return out.sort_values("pct_last", ascending=False)
