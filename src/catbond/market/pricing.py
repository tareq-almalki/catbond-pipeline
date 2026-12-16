"""What cat bonds pay, from the coupons and prices funds report (METHODOLOGY.md §11.9).

Part of the ``market-analytics`` stage: ``pricing.sql`` runs on the marts ``analytics.connect`` loads. It
gives each bond's coupon margin over the 3-month T-bill, its spread at the funds' marks, medians by period
and peril, and margins of new bonds by year. Neither measure adjusts for risk: N-PORT has no expected loss.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd

from catbond.market.marts import PAR_PRICE_MAX

SQL_PATH = Path(__file__).with_name("pricing.sql")
TABLES = (
    "pricing_bond_period",
    "pricing_by_period",
    "pricing_new_bond",
    "pricing_new_by_year",
    "pricing_spread_only_fund",
)
MIN_BONDS = 5  # medians of fewer bonds are not shown


def pricing(con: duckdb.DuckDBPyConnection) -> dict[str, pd.DataFrame]:
    """The pricing tables, from a connection with the marts and ``fund_manager``."""
    con.execute(SQL_PATH.read_text(encoding="utf-8").replace("{PAR_PRICE_MAX}", str(PAR_PRICE_MAX)))
    return {t: con.execute(f"SELECT * FROM {t}").df() for t in TABLES}
