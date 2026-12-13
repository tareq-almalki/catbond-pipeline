"""Staging layer: typed, keyed tables built from every raw quarter loaded so far (``stage.sql``).

``stg_filing`` (one row per NPORT-P / NPORT-P/A with its status: current, superseded or resubmitted),
``stg_holding`` (holdings of current filings), ``stg_identifier`` (one row per holding) and
``stg_fund`` (one row per fund key). The whole layer is rebuilt on each run, so it is idempotent.
"""

from __future__ import annotations

import logging
from importlib import resources

import duckdb

log = logging.getLogger(__name__)

STAGING_TABLES = ("stg_filing", "stg_same_day_overlap", "stg_identifier", "stg_holding", "stg_fund")


def statements(sql: str) -> list[str]:
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def build_staging(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    sql = resources.files("catbond.market").joinpath("stage.sql").read_text(encoding="utf-8")
    con.begin()
    try:
        for stmt in statements(sql):
            con.execute(stmt)
        con.commit()
    except Exception:
        con.rollback()
        raise
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in STAGING_TABLES}
    for t, n in counts.items():
        log.info("%-22s %12s rows", t, f"{n:,}")
    return counts


def filing_status_counts(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    return con.execute(
        "SELECT quarter, status, COUNT(*) FROM stg_filing GROUP BY ALL ORDER BY 1, 2"
    ).fetchall()
