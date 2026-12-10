"""Run every analysis and persist results: warehouse ``res_*`` tables and CSVs in output/analytics."""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config
from catbond.analytics import exposure, scenarios
from catbond.analytics.event_study import run_event_study
from catbond.analytics.optimize import run_optimization

log = logging.getLogger(__name__)
ANALYTICS_DIR = config.OUTPUT_DIR / "analytics"


def _save(con: duckdb.DuckDBPyConnection, name: str, df: pd.DataFrame, out_dir: Path) -> None:
    df = df.reset_index() if df.index.name or isinstance(df.index, pd.MultiIndex) else df
    con.register("_r", df)
    con.execute(f"CREATE OR REPLACE TABLE res_{name} AS SELECT * FROM _r")
    con.unregister("_r")
    df.to_csv(out_dir / f"{name}.csv", index=False)


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in d.items()}


def run_all(con: duckdb.DuckDBPyConnection, out_dir: Path = ANALYTICS_DIR) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    latest = con.execute("SELECT MAX(period_date) FROM periods").fetchone()[0]
    first = con.execute("SELECT MIN(period_date) FROM periods").fetchone()[0]

    # Exposure
    _save(con, "book_summary", exposure.book_summary(con), out_dir)
    _save(con, "peril_mix", exposure.peril_mix(con), out_dir)
    _save(con, "region_mix", exposure.region_mix(con), out_dir)
    _save(con, "region_peril", exposure.region_peril(con), out_dir)
    _save(con, "concentration", exposure.concentration(con), out_dir)
    _save(con, "maturity_ladder", exposure.maturity_ladder(con), out_dir)
    _save(con, "spread_history", exposure.spread_history(con), out_dir)
    _save(con, "trigger_mix", exposure.trigger_mix(con), out_dir)
    _save(con, "top_holdings_latest", exposure.top_holdings(con, latest), out_dir)
    _save(con, "peril_shift", exposure.peril_shift(con, first, latest), out_dir)

    # Hurricane Ian
    es = run_event_study(con)
    _save(con, "ian_panel", es.panel, out_dir)
    _save(con, "ian_by_group", es.by_group, out_dir)
    _save(con, "ian_largest_markdowns", es.largest_markdowns, out_dir)
    _save(con, "ian_recovery", es.recovery, out_dir)
    _save(con, "ian_seasons", es.seasons, out_dir)

    # Scenarios on the latest book
    presets = scenarios.ian_presets(es.by_group, es.panel)
    presets["us_wind_minus30_multiperil_minus15"] = {
        "United States/Windstorm": -0.30,
        "*/Multiperil": -0.15,
    }
    presets["california_quake_minus40"] = {"United States/Earthquake": -0.40}
    scen, scen_detail = scenarios.run_scenarios(con, presets, latest)
    _save(con, "scenarios", scen, out_dir)
    _save(con, "scenario_detail", scen_detail, out_dir)

    # Optimisation on the latest book
    opt = run_optimization(con, latest)
    _save(con, "opt_summary", opt.summary, out_dir)
    _save(con, "opt_weights", opt.weights, out_dir)
    _save(con, "opt_buckets", opt.buckets, out_dir)
    _save(con, "opt_frontier", opt.frontier, out_dir)
    _save(con, "opt_cap_sweep", opt.cap_sweep, out_dir)
    _save(con, "opt_max_w_sweep", opt.max_w_sweep, out_dir)

    headline = {
        "latest_period": latest,
        "ian": _jsonable(es.fund_impact) | {"tests": es.tests, "turnover": es.turnover},
        "scenarios": scen[["scenario", "loss_usd", "loss_pct_nav"]].to_dict("records"),
        "optimizer_actual_point": opt.actual_point,
        "optimizer": opt.summary.to_dict("records"),
        "presets": presets,
    }
    (out_dir / "headline.json").write_text(
        json.dumps(_jsonable(headline), indent=2, default=str), encoding="utf-8"
    )
    log.info("analytics written to %s", out_dir)
    return headline
