"""Exports from the warehouse: the dashboard snapshot (parquet, committed) and Tableau extracts (CSV).

The dashboard reads only ``app/snapshot/``, so it runs (and deploys to Streamlit Community Cloud) without
the warehouse or EDGAR access. The refresh workflow regenerates the snapshot after each pipeline run.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config
from catbond.analytics.optimize import build_universe

SNAPSHOT_DIR = config.ROOT / "app" / "snapshot"
TABLEAU_DIR = config.OUTPUT_DIR / "tableau"

HOLDING_COLS = """period_date, bond_id, description, deal_name, class, region, peril, currency, principal,
    principal_usd, fair_value_usd, xml_value_usd, cost_usd, price_pct, pct_nav, acquisition_date,
    maturity_date, coupon_index, spread_bps, fixed_rate_pct, current_rate_pct, fair_value_level,
    match_method, sponsor, trigger_type, expected_loss_pct, attachment_prob_pct, metadata_source_url,
    metadata_verified, metadata_missing"""

RESULT_TABLES = [
    "book_summary",
    "peril_mix",
    "region_mix",
    "region_peril",
    "concentration",
    "maturity_ladder",
    "spread_history",
    "trigger_mix",
    "ian_panel",
    "ian_by_group",
    "ian_largest_markdowns",
    "ian_recovery",
    "ian_seasons",
    "scenarios",
    "scenario_detail",
    "opt_summary",
    "opt_weights",
    "opt_buckets",
    "opt_frontier",
    "opt_cap_sweep",
    "opt_max_w_sweep",
]


def _df(con: duckdb.DuckDBPyConnection, sql: str) -> pd.DataFrame:
    return con.execute(sql).df()


def write_snapshot(con: duckdb.DuckDBPyConnection, out: Path = SNAPSHOT_DIR) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    frames = {
        "holdings": _df(con, f"SELECT {HOLDING_COLS} FROM v_catbond_holdings ORDER BY period_date, bond_id"),
        "periods": _df(con, "SELECT * FROM periods ORDER BY period_date"),
        "dq_latest": _df(
            con,
            "SELECT * FROM dq_results WHERE run_at = (SELECT MAX(run_at) FROM dq_results) "
            "ORDER BY severity, check_name",
        ),
        "reconcile_issues": _df(con, "SELECT * FROM reconcile_issues ORDER BY period_date, issue"),
        "deal_metadata": _df(con, "SELECT * FROM deal_metadata ORDER BY deal_key"),
    }
    for name in RESULT_TABLES:
        frames[name] = _df(con, f"SELECT * FROM res_{name}")
    latest = con.execute("SELECT MAX(period_date) FROM periods").fetchone()[0]
    frames["opt_universe"] = build_universe(con, latest)
    for name, df in frames.items():
        df.to_parquet(out / f"{name}.parquet", index=False)
    meta = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "latest_period": str(latest),
        "n_periods": len(frames["periods"]),
        "source": "SEC EDGAR, Stone Ridge Trust II (CIK 1581005)",
        "tables": sorted(frames),
    }
    headline = config.OUTPUT_DIR / "analytics" / "headline.json"
    if headline.exists():  # Ian significance tests, shown on the dashboard's Ian page
        meta["ian_tests"] = json.loads(headline.read_text(encoding="utf-8"))["ian"].get("tests", {})
    (out / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def write_tableau(con: duckdb.DuckDBPyConnection, out: Path = TABLEAU_DIR) -> list[Path]:
    """Tidy (long) CSVs for a Tableau Public workbook: exposure over time, marks, spreads, Ian."""
    out.mkdir(parents=True, exist_ok=True)
    extracts = {
        "exposure_long": """
            SELECT period_date, region, peril, region_peril, COUNT(*) AS n_bonds,
                   SUM(fair_value_usd) AS fair_value_usd,
                   100.0 * SUM(fair_value_usd)
                     / SUM(SUM(fair_value_usd)) OVER (PARTITION BY period_date) AS pct_book,
                   100.0 * SUM(fair_value_usd) / MAX(net_assets_usd) AS pct_nav
            FROM v_catbond_holdings GROUP BY period_date, region, peril, region_peril
            ORDER BY period_date, fair_value_usd DESC""",
        "marks_long": """
            SELECT period_date, bond_id, description, region, peril, price_pct, prev_price_pct,
                   price_change_pct, fair_value_usd, impaired
            FROM v_mark_history ORDER BY bond_id, period_date""",
        "spread_history": "SELECT * FROM v_spread_history ORDER BY period_date",
        "book_summary": "SELECT * FROM v_book_summary ORDER BY period_date",
        "ian_panel": """
            SELECT bond_id, description_pre AS description, region, peril, "group", price_pct_pre,
                   price_pct_post, d_price, rel_change, d_value_usd
            FROM res_ian_panel""",
    }
    paths = []
    for name, sql in extracts.items():
        p = out / f"{name}.csv"
        _df(con, sql).to_csv(p, index=False)
        paths.append(p)
    return paths
