"""Print the README's headline findings straight from the warehouse, each with the query it came from.

Run after the pipeline: ``python scripts/findings.py``. Every number in README.md "Findings" is printed here,
so a reader can re-derive it from the warehouse (``data/warehouse/catbond.duckdb``).
"""

from __future__ import annotations

import json

from catbond import config
from catbond.db import load as db

QUERIES = {
    "Coverage": """
        SELECT COUNT(*) AS periods, MIN(period_date) AS first, MAX(period_date) AS last,
               (SELECT COUNT(*) FROM filings) AS filings,
               (SELECT COUNT(DISTINCT bond_id) FROM v_catbond_holdings) AS cat_bonds_ever_held,
               (SELECT COUNT(*) FROM v_catbond_holdings) AS cat_bond_holding_rows
        FROM periods""",
    "Book size (first, low, latest)": """
        SELECT period_date, n_bonds, ROUND(catbond_value_usd / 1e6, 1) AS book_usd_m,
               ROUND(net_assets_usd / 1e9, 2) AS nav_usd_bn, ROUND(catbond_pct_nav, 1) AS pct_nav
        FROM v_book_summary
        WHERE period_date IN ((SELECT MIN(period_date) FROM periods), (SELECT MAX(period_date) FROM periods))
           OR period_date = (SELECT period_date FROM v_book_summary ORDER BY catbond_value_usd LIMIT 1)
        ORDER BY period_date""",
    "Peril mix, first vs latest (% of book)": """
        SELECT peril,
               ROUND(SUM(CASE WHEN period_date = (SELECT MIN(period_date) FROM periods) THEN pct_book END), 1) AS first,
               ROUND(SUM(CASE WHEN period_date = (SELECT MAX(period_date) FROM periods) THEN pct_book END), 1) AS latest
        FROM v_exposure_by_peril GROUP BY peril ORDER BY latest DESC NULLS LAST""",
    "US share of the latest book (%)": """
        SELECT ROUND(pct_book, 1) AS us_pct_book FROM v_exposure_by_region
        WHERE region = 'United States' AND period_date = (SELECT MAX(period_date) FROM periods)""",
    "Concentration (first, most concentrated, latest)": """
        SELECT period_date, n_bonds, ROUND(top10_pct, 1) AS top10_pct, ROUND(effective_n, 0) AS effective_n
        FROM v_concentration
        WHERE period_date IN ((SELECT MIN(period_date) FROM periods), (SELECT MAX(period_date) FROM periods))
           OR period_date = (SELECT period_date FROM v_concentration ORDER BY effective_n LIMIT 1)
        ORDER BY period_date""",
    "Coupon margin (bps): book first/peak/latest, new purchases peak": """
        SELECT
          (SELECT ROUND(book_wavg_spread_bps) FROM v_spread_history ORDER BY period_date LIMIT 1) AS book_first,
          (SELECT ROUND(MAX(book_wavg_spread_bps)) FROM v_spread_history) AS book_peak,
          (SELECT ROUND(book_wavg_spread_bps) FROM v_spread_history ORDER BY period_date DESC LIMIT 1) AS book_latest,
          (SELECT ROUND(MAX(new_wavg_spread_bps)) FROM v_spread_history WHERE new_n_bonds >= 5) AS new_peak,
          (SELECT period_date FROM v_spread_history WHERE new_n_bonds >= 5
             ORDER BY new_wavg_spread_bps DESC LIMIT 1) AS new_peak_quarter""",
    "New purchases in 2026 (>= 5 bonds)": """
        SELECT period_date, new_n_bonds, ROUND(new_wavg_spread_bps) AS new_wavg_spread_bps
        FROM v_spread_history WHERE period_date >= DATE '2026-01-01' AND new_n_bonds >= 5 ORDER BY 1""",
    "Hurricane Ian, constant holdings 2022-07-31 -> 2022-10-31 (bonds priced >= 80 before)": """
        SELECT "group", n_bonds, ROUND(mean_d_price, 1) AS mean_pts, ROUND(median_d_price, 1) AS median_pts,
               ROUND(d_value_usd / 1e6, 1) AS d_value_usd_m, ROUND(100 * vw_rel_change, 1) AS vw_rel_pct,
               ROUND(100 * share_marked_down_5pts) AS pct_down_5pts
        FROM res_ian_by_group ORDER BY "group" DESC""",
    "Ian total, % of NAV (all bonds held on both dates)": """
        SELECT COUNT(*) AS n_bonds, SUM(CASE WHEN impaired_pre THEN 1 ELSE 0 END) AS n_priced_below_80_before,
               ROUND(SUM(d_value_usd) / 1e6, 1) AS d_value_usd_m,
               ROUND(SUM(CASE WHEN "group" = 'treated' THEN d_value_usd END) / 1e6, 1) AS us_wind_multi_usd_m,
               ROUND(100 * SUM(d_value_usd) / (SELECT net_assets_usd FROM periods
                                               WHERE period_date = DATE '2022-07-31'), 2) AS pct_nav
        FROM res_ian_panel""",
    "Book price, fair value / par, around Ian": """
        SELECT period_date, ROUND(par_price_pct, 1) AS price_value_over_par,
               ROUND(wavg_price_pct, 1) AS value_weighted_price
        FROM v_book_summary WHERE period_date IN (DATE '2022-07-31', DATE '2022-10-31') ORDER BY 1""",
    "Same quarter, US wind/multiperil, every season": """
        SELECT season, events, n_bonds, ROUND(mean_d_price, 1) AS mean_pts, ROUND(median_d_price, 1) AS median_pts
        FROM res_ian_seasons WHERE "group" = 'treated' ORDER BY season""",
    "Scenarios on the latest book": """
        SELECT scenario, ROUND(loss_usd / 1e6, 1) AS loss_usd_m, ROUND(loss_pct_nav, 2) AS pct_nav
        FROM res_scenarios ORDER BY loss_usd DESC""",
    "Optimizer (margin - EL, %)": """
        SELECT model, universe_n, n_proxy_el, ROUND(actual_excess_return_pct, 2) AS actual,
               ROUND(optimal_excess_return_pct, 2) AS optimal, ROUND(actual_cvar_pct, 1) AS actual_cvar,
               ROUND(optimal_cvar_pct, 1) AS optimal_cvar, ROUND(actual_effective_n) AS actual_eff_n,
               ROUND(optimal_effective_n) AS optimal_eff_n
        FROM res_opt_summary""",
    "Optimizer: where the return comes from (model A)": """
        SELECT ROUND(proxy_multiple, 2) AS proxy_multiple,
               ROUND(proxy_equivalent_excess_pct, 2) AS bound_if_all_at_proxy_multiple,
               optimal_n_published, ROUND(optimal_w_published_pct, 1) AS optimal_w_published_pct,
               ROUND(optimal_excess_from_published_pct, 2) AS optimal_excess_from_published,
               ROUND(first_stage_cvar_pct, 1) AS cvar_first_optimum_found
        FROM res_opt_summary WHERE model = 'A_lp_same_el'""",
    "Optimizer: CVaR budget vs best margin - EL (fund's EL budget)": """
        SELECT ROUND(cvar_budget_pct, 1) AS cvar_budget, ROUND(excess_return_pct, 2) AS excess_return_pct,
               ROUND(cvar_pct, 1) AS cvar_pct, binding
        FROM res_opt_frontier ORDER BY cvar_budget_pct""",
    "Optimizer with position caps near the fund's own": """
        SELECT max_w_pct, ROUND(excess_return_pct, 2) AS excess_return_pct, ROUND(effective_n) AS effective_n
        FROM res_opt_max_w_sweep ORDER BY max_w_pct""",
    "Deal metadata coverage, latest book (% by value)": """
        SELECT ROUND(100 * SUM(CASE WHEN NOT metadata_missing THEN fair_value_usd ELSE 0 END)
                     / SUM(fair_value_usd), 1) AS any_metadata,
               ROUND(100 * SUM(CASE WHEN expected_loss_pct IS NOT NULL THEN fair_value_usd ELSE 0 END)
                     / SUM(fair_value_usd), 1) AS published_el
        FROM v_catbond_holdings WHERE period_date = (SELECT MAX(period_date) FROM periods)""",
    "Data quality, latest run": """
        SELECT severity, COUNT(*) AS checks, SUM(CASE WHEN passed THEN 0 ELSE 1 END) AS failed
        FROM dq_results WHERE run_at = (SELECT MAX(run_at) FROM dq_results) GROUP BY severity ORDER BY 1""",
}


def main() -> None:
    con = db.connect(read_only=True)
    try:
        for title, sql in QUERIES.items():
            print(f"\n## {title}")
            print(con.execute(sql).df().to_string(index=False))
    finally:
        con.close()
    tests = json.loads((config.OUTPUT_DIR / "analytics" / "headline.json").read_text(encoding="utf-8"))
    print("\n## Ian tests (output/analytics/headline.json)")
    print(json.dumps(tests["ian"].get("tests", {}), indent=2))


if __name__ == "__main__":
    main()
