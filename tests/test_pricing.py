"""Pricing tables (src/catbond/market/pricing.py): hand-made marts for the rules, real ones for the tie."""

from __future__ import annotations

import duckdb
import pytest

from catbond.market import analytics
from catbond.market.pricing import pricing
from tests.conftest import FIXTURES


def _run(holdings, bonds) -> dict:
    """holdings: bond, fund, period, report date, rate, T-bill, price; bonds: bond, maturity, first period."""
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE h (bond_key VARCHAR, fund_key VARCHAR, period VARCHAR, report_date DATE, "
        "value_usd DOUBLE, annualized_rate_pct DOUBLE, margin_pct DOUBLE, price_pct DOUBLE, "
        "currency_code VARCHAR, latest_in_period BOOLEAN)"
    )
    con.executemany(
        "INSERT INTO h VALUES (?, ?, ?, ?, 1e6, ?, ?, ?, 'USD', TRUE)",
        [(b, f, p, d, rate, rate - tbill, px) for b, f, p, d, rate, tbill, px in holdings],
    )
    con.execute(
        "CREATE TABLE fund_manager AS SELECT DISTINCT fund_key, left(fund_key, 1) AS manager_key FROM h"
    )
    con.execute(
        "CREATE TABLE b (bond_key VARCHAR, maturity_date DATE, first_period VARCHAR, first_report_date DATE, "
        "peril VARCHAR)"
    )
    con.executemany(
        "INSERT INTO b SELECT ?, ?, ?, (SELECT MIN(report_date) FROM h WHERE bond_key = ?), 'Windstorm'",
        [(b, m, p, b) for b, m, p in bonds],
    )
    con.execute("CREATE TABLE p AS SELECT DISTINCT period, TRUE AS complete FROM h")
    return pricing(con)


def test_each_manager_counts_once_and_a_discount_adds_to_the_spread():
    rows = [
        ("B", f"p{i}", "2025Q1", "2025-03-31", 11.0, 4.0, 90.0) for i in range(5)
    ]  # one manager, 7 points
    rows.append(("B", "s1", "2025Q1", "2025-03-31", 10.0, 4.0, 94.0))  # another, 6 points
    t = _run(rows, [("B", "2027-03-31", "2025Q1")])["pricing_bond_period"].iloc[0]
    assert t.n_managers == 2 and t.margin_pct == 6.5 and t.price_pct == 92
    assert (t.min_margin_pct, t.max_margin_pct) == (6, 7)
    assert t.spread_at_mark_pct == pytest.approx(6.5 + 8 / 2, abs=0.01)


def test_no_spread_for_distressed_or_short_bonds_and_no_margin_under_a_point():
    rows = [
        ("LOW", "s1", "2025Q1", "2025-03-31", 10.0, 4.0, 60.0),
        ("SHORT", "s1", "2025Q1", "2025-03-31", 10.0, 4.0, 99.0),
        ("UNSET", "s1", "2025Q1", "2025-03-31", 4.1, 4.0, 100.0),
    ]
    bonds = [
        ("LOW", "2027-03-31", "2025Q1"),
        ("SHORT", "2025-06-30", "2025Q1"),
        ("UNSET", "2028-03-31", "2025Q1"),
    ]
    t = _run(rows, bonds)["pricing_bond_period"].set_index("bond_key")
    assert set(t.index) == {"LOW", "SHORT"}
    assert t.spread_at_mark_pct.isna().all()


def test_a_fund_reporting_the_margin_as_its_rate_is_left_out():
    rows, bonds = [], []
    for i in range(20):
        rows.append((f"B{i}", "s1", "2025Q1", "2025-03-31", 11.0, 4.0, 100.0))
        rows.append((f"B{i}", "a1", "2025Q1", "2025-03-31", 7.0, 4.0, 100.0))
        bonds.append((f"B{i}", "2028-03-31", "2025Q1"))
    t = _run(rows, bonds)
    assert t["pricing_spread_only_fund"].fund_key.tolist() == ["a1"]
    assert (t["pricing_bond_period"].margin_pct == 7).all()


def test_a_new_bonds_margin_steps_over_an_unset_first_coupon():
    rows = [
        ("B", "s1", "2025Q1", "2025-03-31", 4.2, 4.0, 100.0),  # 0.2-point first coupon: left out
        ("B", "s1", "2025Q2", "2025-06-30", 9.0, 4.0, 100.0),
        ("B", "s1", "2025Q3", "2025-09-30", 11.0, 4.0, 100.0),
        ("B", "s1", "2025Q4", "2025-12-31", 13.0, 4.0, 100.0),
    ]
    new = _run(rows, [("B", "2028-03-31", "2025Q1")])["pricing_new_bond"].iloc[0]
    # the median of the first periods with a coupon set (5, 7, 9), not the first one alone
    assert new.period == "2025Q1" and new.issue_margin_pct == 7 and new.n_periods_used == 3


def test_on_real_marts_the_margin_matches_the_printed_spread():
    con = analytics.connect(FIXTURES / "analytics_marts")
    t = pricing(con)
    # Cape Lookout Re 2025-1 Class A: T-bill + 690 bps in Stone Ridge's schedule
    x = t["pricing_bond_period"]
    cape = x[(x.bond_key == "13947LAG7") & (x.period == "2026Q1")].iloc[0]
    assert cape.margin_pct == pytest.approx(6.9, abs=0.25)
    assert set(x.period) <= {"2022Q2", "2022Q3", "2022Q4", "2026Q1", "2026Q2"}
    assert t["pricing_by_period"].query("peril == 'All'").n_bonds.min() >= 1
