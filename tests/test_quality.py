from __future__ import annotations

from datetime import date

import pytest

from catbond.quality import checks
from tests.warehouse_helpers import fixture_warehouse


@pytest.fixture
def con(tmp_path):
    c, *_ = fixture_warehouse(tmp_path)
    yield c
    c.close()


def _by_name(results, name):
    return [r for r in results if r.check_name == name]


def test_clean_fixture_warehouse_has_no_critical_failures(con):
    results = checks.run_checks(con)
    assert checks.critical_failures(results) == []
    assert con.execute("SELECT COUNT(*) FROM dq_results").fetchone()[0] == len(results)


def test_missing_peril_fails_critical(con):
    con.execute(
        "UPDATE holdings SET peril = NULL "
        "WHERE section = 'EVENT LINKED BONDS' AND description LIKE 'Integrity%'"
    )
    failed = checks.critical_failures(checks.run_checks(con))
    assert any(r.check_name == "elb_region_peril_present" for r in failed)


def test_dropped_holding_breaks_total_ties(con):
    con.execute(
        """DELETE FROM holdings WHERE bond_id = (
             SELECT bond_id FROM holdings WHERE section = 'EVENT LINKED BONDS'
             ORDER BY fair_value_usd DESC LIMIT 1)"""
    )
    failed = {r.check_name for r in checks.critical_failures(checks.run_checks(con))}
    assert "elb_section_total_tie" in failed


def test_duplicate_staging_is_critical(con):
    con.execute(
        "INSERT INTO reconcile_issues "
        "VALUES ('x', DATE '2022-10-31', 'html', 'Some Re', 'duplicate_bond_id', 'X #2')"
    )
    failed = {r.check_name for r in checks.critical_failures(checks.run_checks(con))}
    assert "no_duplicate_holdings" in failed


def test_price_outlier_is_warning_not_critical(con):
    con.execute(
        "UPDATE holdings SET price_pct = 140 "
        "WHERE description LIKE 'Integrity%' AND period_date = DATE '2022-10-31'"
    )
    results = checks.run_checks(con)
    assert not _by_name(results, "price_within_0_115")[0].passed
    assert checks.critical_failures(results) == []


def test_expected_quarter_ends():
    q = checks.expected_quarter_ends(date(2022, 7, 31), date(2023, 4, 30))
    assert q == [date(2022, 7, 31), date(2022, 10, 31), date(2023, 1, 31), date(2023, 4, 30)]


def test_continuity_flags_gap(con):
    results = _by_name(checks.run_checks(con), "period_continuity")
    # fixtures are 2022-10-31 and 2024-07-31: the quarters between are missing
    assert not results[0].passed and "2023-01-31" in results[0].detail
