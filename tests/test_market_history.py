"""The oldest and a middle N-PORT file format, and history across quarters.

Fixtures (real rows, scripts/make_bulk_fixture.py): Stone Ridge's 2019-10-31 report from the 2019q4 data
set (the first quarter the SEC publishes) and its 2022-10-31 report from 2022q4, each whole, loaded beside
the 2026q3 fixture. v1's event-linked bonds in the three reports (scripts/make_screen_fixture.py) are the
answer key. Each fixture holds the whole filing, so the name, term and rate rules see what they see in the
full warehouse; R6 and R7 (screener v3) also draw on other funds' filings in every quarter, which the
fixtures leave out, so the full warehouse finds a few more (METHODOLOGY §11.4): Spectrum Capital in 2019
and Hypatia and Sierra in 2022, which cat bond funds hold.
"""

from __future__ import annotations

import json

import pytest

from catbond.market import checks
from tests.test_screen import FIXTURES

REPORTS = {  # report date: (accession, found by rules here, v1 event-linked bonds); full warehouse in comment
    "2019-10-31": ("0001145549-19-054218", 107, 112),  # 108 (v2: 100)
    "2022-10-31": ("0001145549-22-080383", 80, 85),  # 83 (v2: 79)
    "2026-07-31": ("0001193125-26-407010", 273, 273),  # 273 (v2: 272)
}


@pytest.mark.parametrize("quarter", ["2019q4", "2022q4"])
def test_older_formats_load_and_type_every_row(history, quarter):
    con, _ = history
    meta = json.loads((FIXTURES / f"nport_bulk_{quarter}_sample.json").read_text(encoding="utf-8"))
    loaded = dict(
        con.execute(
            "SELECT table_name, rows_loaded FROM market_load_log WHERE quarter = ?", [quarter]
        ).fetchall()
    )
    assert loaded == meta["rows"]
    staged = con.execute("SELECT COUNT(*) FROM stg_holding WHERE quarter = ?", [quarter]).fetchone()[0]
    assert staged == meta["rows"]["FUND_REPORTED_HOLDING"]
    for result in checks.check_typed_fields(con) + checks.check_row_counts(con):
        if result.quarter == quarter:
            assert result.passed, result.detail


def test_recall_on_older_reports(history):
    _, scores = history
    for report_date, (accession, found, key) in REPORTS.items():
        s = scores[report_date]
        assert (s.accession, s.found_by_rules, s.answer_key_bonds) == (accession, found, key)
        assert s.flagged_true == s.flagged_by_rules  # no false hits on Stone Ridge rows


def test_a_bond_keeps_one_key_across_periods(history):
    con, _ = history
    periods = con.execute("SELECT period, complete FROM mart_period ORDER BY period").fetchall()
    assert periods == [("2019Q4", False), ("2022Q4", False), ("2026Q3", False)]  # neighbours not loaded
    sr = con.execute(
        "SELECT period, n_bonds FROM mart_fund_period WHERE fund_key = 'CIK1581005' ORDER BY period"
    ).fetchall()
    assert [p for p, _ in sr] == ["2019Q4", "2022Q4", "2026Q3"]
    v1_ids = {r[0] for r in con.execute("SELECT bond_id FROM ref_v1_bond").fetchall()}
    keys = {r[0] for r in con.execute("SELECT bond_key FROM mart_catbond_holding").fetchall()}
    assert keys <= v1_ids  # every Stone Ridge bond is keyed by v1's bond_id
    spanning = con.execute(
        "SELECT bond_key, COUNT(DISTINCT period), COUNT(*) FROM mart_catbond_holding "
        "GROUP BY bond_key HAVING COUNT(DISTINCT period) > 1"
    ).fetchall()
    assert spanning and all(n_periods == n_rows for _, n_periods, n_rows in spanning)
