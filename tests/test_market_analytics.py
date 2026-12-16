"""Market analytics (src/catbond/market/analytics.py) on real data, offline.

Two inputs: ``tests/fixtures/analytics_marts/``, rows of the real marts for four funds around Hurricane Ian
and in 2026Q1-Q2 (``scripts/make_analytics_fixture.py``); and the three-quarter history fixture (conftest.py),
whose marts are built here from N-PORT samples and hold Stone Ridge only.
"""

from __future__ import annotations

import duckdb
import pytest

from catbond import pipeline
from catbond.market import analytics
from catbond.market.marts import PAR_PRICE_MAX
from tests.conftest import FIXTURES

SR = "CIK1581005"
MARTS = FIXTURES / "analytics_marts"


@pytest.fixture(scope="module")
def con():
    c = analytics.connect(MARTS)
    yield c
    c.close()


def _marts(name: str) -> str:
    return (MARTS / f"{name}.parquet").as_posix()


def test_manager_key_groups_one_adviser():
    assert analytics.manager_key("Victory Pioneer CAT Bond Fund", "Victory Portfolios IV") == "pioneer"
    assert analytics.manager_key("Pioneer ILS Interval Fund", "Pioneer ILS Interval Fund") == "pioneer"
    assert analytics.manager_key(
        "Stone Ridge High Yield Reinsurance Risk Premium Fund", "Stone Ridge Trust"
    ) == ("stone")
    # a generic first word falls back to the registrant
    assert analytics.manager_key("Capital Appreciation Value Fund", "John Hancock Funds II") == "john"
    assert analytics.manager_key(None, "PIMCO FUNDS") == "pimco"
    assert analytics.prev_period("2023Q1") == "2022Q4" and analytics.prev_period("2022Q4") == "2022Q3"


def test_dispersion_matches_the_marts(con):
    d = analytics.dispersion(con)["bond_month"]
    assert len(d) and (d.n_funds >= 2).all()
    assert (d.max_price <= PAR_PRICE_MAX).all()
    assert (d.range_pts.round(6) == (d.max_price - d.min_price).round(6)).all()
    assert d.manager_range_pts.isna().eq(d.n_managers < 2).all()
    # recompute one bond × month straight from the holdings mart
    r = d.sort_values(["n_funds", "range_pts"], ascending=False).iloc[0]
    prices = (
        duckdb.execute(
            f"SELECT price_pct FROM read_parquet('{_marts('mart_catbond_holding')}') "
            "WHERE bond_key = ? AND DATE_TRUNC('month', report_date) = ? AND price_pct <= ? AND balance >= ?",
            [r.bond_key, r.mark_month, PAR_PRICE_MAX, analytics.MIN_PAR],
        )
        .df()
        .price_pct
    )
    assert len(prices) == r.n_funds
    assert prices.max() - prices.min() == pytest.approx(r.range_pts, abs=1e-6)
    # Stone Ridge and Pioneer are two managers; Stone Ridge's two funds are one
    assert d.n_managers.max() == 2
    one = d[(d.n_funds == 2) & (d.n_managers == 1)]
    assert len(one) and one.manager_range_pts.isna().all()
    ian = analytics.dispersion(con)["ian"]
    assert ian["treated"]["n_bonds"] > 0 and ian["treated"]["n_wider"] >= ian["treated"]["n_narrower"]


def test_market_ian_matches_v1_and_the_fund_pipeline(con):
    """Each fund's own window; Stone Ridge's dollar impact is v1's (METHODOLOGY §8: 74 bonds, -1.53% of net
    assets on 2022-07-31 -> 2022-10-31); the others are pinned to the figures ``fund`` gave (§11.6)."""
    ian = analytics.market_ian(con)
    f = ian.funds.set_index("fund_key")
    assert str(f.loc[SR, "pre_date"]) == "2022-07-31" and str(f.loc[SR, "post_date"]) == "2022-10-31"
    assert f.loc[SR, "n_bonds"] == 74
    assert f.loc[SR, "d_value_usd"] == pytest.approx(-18_409_925.85, abs=1)
    assert f.loc[SR, "d_value_pct_nav"] == pytest.approx(-1.5343, abs=1e-4)
    assert str(f.loc["CIK1616037", "pre_date"]) == "2022-07-29"  # Pioneer: last business day
    # without Sector Re V's sidecar notes, which screener v4 drops
    assert f.loc["CIK1616037", "d_value_pct_nav"] == pytest.approx(-2.0664, abs=1e-4)
    assert f.loc["S000039565", "d_value_pct_nav"] == pytest.approx(-7.4290, abs=1e-4)
    assert "S000089751" not in f.index  # Victory Pioneer CAT Bond Fund starts in 2025
    p = ian.pairs
    assert (p.impaired_pre == (p.price_pct_pre < 80)).all()
    assert (p.d_value_usd.round(6) == (p.d_price / 100 * p.principal_usd_pre).round(6)).all()
    g = ian.groups.set_index("group")
    assert g.n_pairs.sum() == (~p.impaired_pre).sum()
    assert g.d_value_usd.sum() == pytest.approx(p.d_value_usd.sum())
    assert g.loc["treated", "bond_mean_d_price"] < g.loc["control", "bond_mean_d_price"]


def test_no_ian_window_without_reports_near_landfall(history_env):
    c = analytics.connect(history_env["market_dir"])  # 2019q4, 2022q4 and 2026q3 only
    try:
        ian = analytics.market_ian(c)
    finally:
        c.close()
    assert ian.pairs.empty and ian.tests["n_funds"] == 0


def test_flows_entries_and_exits(con):
    fl = analytics.flows(con)
    ff = fl["fund_flows"]
    n = duckdb.execute(f"SELECT COUNT(*) FROM read_parquet('{_marts('mart_fund_period')}')").fetchone()[0]
    assert len(ff) == n
    entry = ff[ff.status == "entry"]
    assert (entry.catbond_usd > 0).all() and (entry.prev_catbond_usd.fillna(0) == 0).all()
    exit_ = ff[ff.status == "exit"]
    assert (exit_.catbond_usd == 0).all() and (exit_.prev_catbond_usd > 0).all()
    m = fl["market_flows"].set_index("period")
    by_period = ff.groupby("period").catbond_usd.sum()
    assert m.catbond_usd.round(2).equals(by_period.reindex(m.index).fillna(0).round(2))
    # Victory Pioneer CAT Bond Fund's first report holds cat bonds: an entry in 2025Q2
    v = ff[ff.fund_key == "S000089751"].iloc[0]
    assert (v.period, v.status) == ("2025Q2", "entry")


def test_alerts_digest(con):
    a = analytics.alerts(con, "2026Q2")
    assert a["prev_period"] == "2026Q1"
    md = a["markdowns"]
    assert (md.d_price <= -10).all()
    # FloodSmart Re 2023-1 Class B: Pioneer's two funds 40 -> 5, Stone Ridge's high-yield fund 42.5 -> 12.5
    flood = md[md.bond.str.startswith("FloodSmart Re 2023-1 Class B")].set_index("fund_key").d_price
    assert flood.to_dict() == pytest.approx({"CIK1616037": -35.0, "S000089751": -35.0, "S000039565": -30.0})
    assert (a["new_bonds"].n_funds >= 1).all()
    assert "Palm Re 2026-1 Class A" in set(a["new_bonds"].bond)
    text = analytics.digest(a, analytics.flows(con)["market_flows"])
    assert text.startswith("# Cat bond market alerts: 2026Q2 against 2026Q1")
    assert "## New bonds" in text and "| FloodSmart Re 2023-1 Class B | Pioneer ILS Interval Fund |" in text


def test_run_and_write(tmp_path):
    res = analytics.run(MARTS)
    paths = analytics.write(res, tmp_path / "tables", tmp_path / "out")
    for name in ("dispersion_bond_month", "fund_flows", "market_flows", "alerts", "fund_manager"):
        assert (paths["tables"] / f"{name}.parquet").is_file()
        assert (paths["output"] / f"{name}.csv").is_file()
    assert (paths["tables"] / "summary.json").is_file()
    assert (paths["output"] / "alerts_2026Q2.md").is_file()


def test_stage_is_market_only():
    assert "market-analytics" in pipeline.MARKET_STAGES
    assert "market-analytics" in pipeline.MARKET_PIPELINE
    assert "market-analytics" not in pipeline.STAGES
