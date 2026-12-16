"""Offline tests for the market marts (src/catbond/market/marts.py, marts.sql) and incremental loading.

Bond identity is tested on small hand-made frames. The marts are built on the real 2026q3 bulk fixture
(ten filings, Stone Ridge's 2026-07-31 report whole) after the screener, with v1's event-linked bonds
for that report as the v1 warehouse (the same inputs as tests/test_screen.py).
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import date

import duckdb
import pandas as pd
import pytest

from catbond.market import checks, ingest, marts, screen, stage
from tests.test_screen import BULK, EARLIER_ACC, QUARTER, SR_ACC, _add_earlier_report, _mini_v1

COLS = ["quarter", "holding_id", "cusip", "isin", "issuer_name", "issuer_title", "maturity_date"]
MAT = date(2027, 1, 8)


def _frame(rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=COLS)


def _keys(df: pd.DataFrame) -> dict[int, tuple[str, str]]:
    out = marts.assign_bonds(df)
    return {r.holding_id: (r.bond_key, r.id_method) for r in out.itertuples()}


def test_identifiers_link_holdings_into_one_bond():
    keys = _keys(
        _frame(
            [
                ("q", 1, "00485YAD1", None, "Acorn Re Ltd", "Acorn Re 2023-1 A", MAT),
                ("q", 2, None, "US00485YAD13", "ACORN RE LTD", "ACORN RE 2023-1 A", MAT),  # ISIN embeds it
                ("q", 3, "00485YAE9", "XS0000000001", "Acorn Re Ltd", "Acorn Re 2024-1 A", MAT),
                ("q", 4, None, "XS0000000001", "Acorn Re Ltd", "Acorn 2024-1", MAT),  # same ISIN as 3
            ]
        )
    )
    assert keys[1] == keys[2] == ("00485YAD1", "identifier")
    assert keys[3] == keys[4] == ("00485YAE9", "identifier")


def test_a_contradictory_cusip_and_isin_pair_keeps_the_one_with_a_valid_check_digit():
    out = marts.assign_bonds(
        _frame(
            [  # a mistyped CUSIP (bad check digit) beside the right ISIN: the CUSIP is ignored
                ("q", 1, "00485YAD2", "US00485YAD13", "Acorn Re", "A", MAT),
                ("q", 2, "00485YAD1", None, "Acorn Re", "A", MAT),
                # a valid CUSIP beside the ISIN of another security: the ISIN is ignored
                ("q", 3, "00485YAE9", "US00485YAD13", "Acorn Re", "B", MAT),
            ]
        )
    ).set_index("holding_id")
    assert out.loc[1, "bond_key"] == out.loc[2, "bond_key"] == "00485YAD1"
    assert out.loc[3, "bond_key"] == "00485YAE9"
    assert [x if isinstance(x, str) else None for x in out.ignored_id] == ["cusip", None, "isin"]


def test_bond_key_prefers_v1_then_the_only_cusip_then_the_shared_isin():
    rows = [
        ("q", 1, "ACI2PJTV3", "XS2845137541", "Windmill III Re", "A", MAT, "F1"),
        ("q", 2, "ACI2PJTV3", "XS2845137541", "Windmill III Re", "A", MAT, "F2"),
        ("q", 3, "G96996AA4", "XS2845137541", "Windmill III Re", "A", MAT, "F3"),
        ("q", 4, "YQ2208250", "XS3019877813", "Vision 2039", "A", MAT, "F1"),
        ("q", 5, None, "XS3019877813", "Vision 2039", "A", MAT, "F2"),
        ("q", 6, "00485YAD1", "US00485YAD13", "Acorn Re", "A", MAT, "F1"),
    ]
    df = pd.DataFrame(rows, columns=[*COLS, "fund_key"])
    out = marts.assign_bonds(df, known={"XS3019877813": "YQ2208250"}).set_index("holding_id")
    assert out.loc[1, "bond_key"] == out.loc[3, "bond_key"] == "XS2845137541"  # two CUSIP-field values
    assert out.loc[5, "bond_key"] == "YQ2208250"  # v1's bond_id
    assert out.loc[6, "bond_key"] == "00485YAD1"  # the only CUSIP


def test_holding_without_identifier_joins_by_name_and_maturity_or_gets_its_own_key():
    keys = _keys(
        _frame(
            [
                ("q", 1, "00485YAD1", None, "Acorn Re Ltd", "Acorn Re Ltd. 2023-1 Class A", MAT),
                ("q", 2, None, None, "Acorn Re", "Acorn Re 2023-1 Class A", MAT),  # same name key
                ("q", 3, None, None, "Acorn Re", "Acorn Re 2023-1 Class A", date(2028, 1, 8)),  # other date
                ("q", 4, "11111111X", None, "Twin Re", "Twin Re 2025-1 A", MAT),
                ("q", 5, "22222222X", None, "Twin Re", "Twin Re 2025-1 A", MAT),
                ("q", 6, None, None, "Twin Re", "Twin Re 2025-1 A", MAT),  # two bonds share the name
            ]
        )
    )
    assert keys[2] == ("00485YAD1", "name+maturity")
    expected = "H" + hashlib.sha1(b"ACORN 2023-1 A|2028-01-08").hexdigest()[:12]
    assert keys[3] == (expected, "name_only")
    assert keys[6][1] == "name_only" and keys[6][0] not in {"11111111X", "22222222X"}


def test_assign_bonds_is_deterministic():
    df = _frame(
        [
            ("q", 1, "00485YAD1", "US00485YAD13", "Acorn Re", "A", MAT),
            ("q", 2, None, "US00485YAE95", "Acorn Re", "B", MAT),
            ("q", 3, None, None, "Bowline Re", "Bowline Re 2018-1 A", None),
        ]
    )
    a, b = marts.assign_bonds(df), marts.assign_bonds(df.iloc[::-1].reset_index(drop=True))
    assert (
        a.sort_values("holding_id")
        .reset_index(drop=True)
        .equals(b.sort_values("holding_id").reset_index(drop=True))
    )


# ---- marts on the fixture --------------------------------------------------------------------------
@pytest.fixture
def built(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    shutil.copy(BULK, bulk / f"{QUARTER}_nport.zip")
    ingest.write_sidecar(bulk / f"{QUARTER}_nport.zip", ingest.zip_url(QUARTER))
    con = ingest.connect(tmp_path / "market.duckdb")
    ingest.load_quarter(con, QUARTER, bulk_dir=bulk)
    stage.build_staging(con)
    v1 = _mini_v1(tmp_path / "v1.duckdb")
    screen.build_screen(con, v1_path=v1)
    counts = marts.build_marts(con, v1_path=v1)
    yield con, counts, tmp_path
    con.close()


def test_marts_tie_to_the_screener_flags(built):
    con, counts, _ = built
    flagged = con.execute("SELECT COUNT(*), SUM(value_usd) FROM mart_screen WHERE flag").fetchone()
    lots, usd = con.execute("SELECT SUM(n_lots), SUM(value_usd) FROM mart_catbond_holding").fetchone()
    assert lots == flagged[0]
    assert usd == pytest.approx(flagged[1], abs=1)
    dupes = con.execute(
        "SELECT COUNT(*) FROM (SELECT fund_key, report_date, bond_key FROM mart_catbond_holding "
        "GROUP BY ALL HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    assert dupes == 0
    assert counts["mart_catbond_holding"] > 0


def test_stone_ridge_bonds_take_v1_bond_ids(built):
    con, _, _ = built
    keys = {
        r[0]
        for r in con.execute(
            "SELECT bond_key FROM mart_catbond_holding WHERE accessions = ?", [SR_ACC]
        ).fetchall()
    }
    v1_ids = {r[0] for r in con.execute("SELECT bond_id FROM ref_v1_bond").fetchall()}
    assert keys and keys <= v1_ids
    assert len(keys) == len(v1_ids)  # every Stone Ridge event-linked bond is a bond in the mart
    known = con.execute(
        "SELECT COUNT(*) FROM mart_bond WHERE bond_key IN (SELECT bond_key FROM mart_catbond_holding "
        "WHERE accessions = ?) AND v1_bond_id IS NULL",
        [SR_ACC],
    ).fetchone()[0]
    assert known == 0


def test_fund_period_and_period_tables(built):
    con, _, _ = built
    sr = con.execute(
        "SELECT period, catbond_usd, n_bonds FROM mart_fund_period WHERE accessions = ?", [SR_ACC]
    ).fetchone()
    total = con.execute(
        "SELECT SUM(value_usd) FROM mart_catbond_holding WHERE accessions = ?", [SR_ACC]
    ).fetchone()[0]
    assert sr[0] == "2026Q3" and sr[1] == pytest.approx(total) and sr[2] > 250
    period = con.execute("SELECT period, complete, catbond_usd FROM mart_period").fetchall()
    assert [(p, c) for p, c, _ in period] == [("2026Q3", False)]  # 2026q4 is not loaded
    assert period[0][2] == pytest.approx(
        con.execute("SELECT SUM(value_usd) FROM mart_catbond_holding WHERE latest_in_period").fetchone()[0]
    )
    funds = con.execute("SELECT COUNT(*) FROM mart_fund WHERE n_periods_holding > 0").fetchone()[0]
    assert funds == con.execute("SELECT COUNT(DISTINCT fund_key) FROM mart_catbond_holding").fetchone()[0]


def test_two_reports_in_one_period_the_later_one_counts(built):
    con, _, tmp = built
    before = con.execute("SELECT * FROM mart_period").fetchall()
    sr_before = con.execute("SELECT * FROM mart_fund_period WHERE fund_key = 'CIK1581005'").fetchall()
    _add_earlier_report(con, "2026-07-01")  # same fund, same period (2026Q3), half the value
    marts.build_marts(con, v1_path=tmp / "v1.duckdb")
    rows = con.execute(
        "SELECT report_date, latest_in_period, COUNT(*), SUM(value_usd) FROM mart_catbond_holding "
        "WHERE fund_key = 'CIK1581005' GROUP BY ALL ORDER BY report_date"
    ).fetchall()
    assert [(str(d), latest) for d, latest, _, _ in rows] == [("2026-07-01", False), ("2026-07-31", True)]
    assert rows[0][2] == rows[1][2] and rows[0][3] == pytest.approx(rows[1][3] / 2, abs=1)
    # period tables see only the later report: unchanged by the earlier one
    assert con.execute("SELECT * FROM mart_fund_period WHERE fund_key = 'CIK1581005'").fetchall() == sr_before
    assert con.execute("SELECT * FROM mart_period").fetchall() == before
    assert con.execute(
        "SELECT COUNT(*) FROM mart_fund_period WHERE accessions LIKE ?", [f"%{EARLIER_ACC}%"]
    ).fetchone() == (0,)


def test_a_period_is_complete_once_the_next_quarter_is_loaded(built):
    con, _, tmp = built
    assert con.execute("SELECT complete FROM mart_period WHERE period = '2026Q3'").fetchone() == (False,)
    # a constructed log row: the 2026q4 zip counted as loaded (no rows are added)
    con.execute(
        "INSERT INTO market_load_log (quarter, table_name, source_file) "
        "VALUES ('2026q4', 'SUBMISSION', 'test: next quarter loaded')"
    )
    marts.build_marts(con, v1_path=tmp / "v1.duckdb")
    assert con.execute("SELECT complete FROM mart_period WHERE period = '2026Q3'").fetchone() == (True,)


def test_unit_priced_holdings_are_listed(built):
    con, _, _ = built
    assert checks.check_unit_priced(con).passed  # Stone Ridge's 2026-07-31 report: none
    # a constructed row: one holding at the 19,157 Sector Re V's series notes show in the full marts
    con.execute(
        "UPDATE mart_catbond_holding SET price_pct = 19157.25 "
        "WHERE bond_key = (SELECT MIN(bond_key) FROM mart_catbond_holding)"
    )
    result = checks.check_unit_priced(con)
    assert (result.severity, result.passed) == ("warning", False)
    assert "1 mart rows (1 bonds)" in result.detail and "19,157" in result.detail


def test_outputs_and_parquet_are_repeatable(built):
    con, _, tmp = built
    path = marts.write_outputs(con, tmp / "out")
    who = pd.read_csv(tmp / "out" / "who_holds_catbonds.csv")
    assert set(who.period) == {"2026Q3"} and (who.catbond_usd_m > 0).all()
    assert "Cat bonds across all funds" in path.read_text(encoding="utf-8")
    first = marts.export_marts(con, tmp / "a")
    marts.build_marts(con, v1_path=tmp / "v1.duckdb")
    marts.export_marts(con, tmp / "b")
    for table in first:
        a = (tmp / "a" / f"{table}.parquet").read_bytes()
        b = (tmp / "b" / f"{table}.parquet").read_bytes()
        assert a == b, table


def test_without_v1_bonds_are_unclassified(built):
    con, _, tmp = built
    marts.build_marts(con, v1_path=tmp / "missing.duckdb")
    assert con.execute("SELECT COUNT(*) FROM mart_bond WHERE v1_bond_id IS NOT NULL").fetchone()[0] == 0
    assert con.execute("SELECT SUM(usd_known_to_v1) FROM mart_period").fetchone()[0] == 0


# ---- incremental load ------------------------------------------------------------------------------
def test_quarters_to_load_skips_a_quarter_loaded_from_the_same_zip(built):
    con, _, tmp = built
    bulk = tmp / "bulk"
    assert ingest.quarters_to_load(con, [QUARTER], bulk) == []
    sidecar = ingest.sidecar_path(ingest.zip_path(QUARTER, bulk))
    meta = json.loads(sidecar.read_text(encoding="utf-8"))
    sidecar.write_text(json.dumps({**meta, "sha256": "0" * 64}), encoding="utf-8")
    assert ingest.quarters_to_load(con, [QUARTER], bulk) == [QUARTER]  # a different zip
    fresh = ingest.connect(tmp / "fresh.duckdb")
    try:
        assert ingest.quarters_to_load(fresh, [QUARTER], bulk) == [QUARTER]  # never loaded
    finally:
        fresh.close()


def test_load_quarters_isolated_loads_in_a_child_process(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    shutil.copy(BULK, bulk / f"{QUARTER}_nport.zip")
    ingest.write_sidecar(bulk / f"{QUARTER}_nport.zip", ingest.zip_url(QUARTER))
    db = tmp_path / "market.duckdb"
    assert ingest.load_quarters_isolated([QUARTER], db, bulk) == [QUARTER]
    assert ingest.load_quarters_isolated([QUARTER], db, bulk) == []  # already loaded
    with ingest.connect(db) as con:
        n = con.execute("SELECT COUNT(*) FROM raw_fund_reported_holding").fetchone()[0]
    assert n > 0


# ---- scheduled and final maturity ------------------------------------------------------------------
def _maturities(rows) -> tuple:
    """(maturity_date, final_maturity_date) of one bond from (fund, report date, maturity) rows."""
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE mart_catbond_holding (bond_key VARCHAR, fund_key VARCHAR, report_date DATE, "
        "maturity_date DATE)"
    )
    con.executemany("INSERT INTO mart_catbond_holding VALUES ('B', ?, ?, ?)", rows)
    sql = next(
        s for s in stage.statements(marts.SQL_PATH.read_text(encoding="utf-8")) if "TABLE _bond_maturity" in s
    )
    con.execute(sql)
    return con.execute("SELECT maturity_date, final_maturity_date FROM _bond_maturity").fetchone()


def test_scheduled_maturity_wins_even_when_more_funds_report_the_final_one():
    rows = [("sr", "2025-04-30", "2028-03-13")] + [
        (f"pimco{i}", "2025-03-31", "2032-03-13") for i in range(5)
    ]
    assert _maturities(rows) == (date(2028, 3, 13), date(2032, 3, 13))


def test_dates_a_few_days_apart_are_one_maturity():
    rows = [("a", "2025-03-31", "2026-06-06"), ("b", "2025-03-31", "2026-06-08")]
    rows.append(("c", "2025-03-31", "2026-06-08"))
    assert _maturities(rows) == (date(2026, 6, 8), None)


def test_a_date_the_fund_went_back_on_is_ignored_unless_another_fund_supports_it():
    rows = [  # Integrity Re 2024-1 on 2025-03-31
        ("p", "2024-12-31", "2026-06-06"),
        ("p", "2025-03-31", "2025-06-06"),
        ("p", "2025-06-30", "2026-06-06"),
    ]
    assert _maturities(rows) == (date(2026, 6, 6), None)
    assert _maturities([*rows, ("sr", "2025-01-31", "2025-06-06")]) == (date(2025, 6, 6), date(2026, 6, 6))


def test_an_extended_bond_keeps_its_scheduled_maturity():
    rows = [("a", "2025-03-31", "2025-06-06"), ("a", "2025-09-30", "2026-06-06")]
    assert _maturities(rows) == (date(2025, 6, 6), date(2026, 6, 6))


def test_terms_appended_to_a_name_do_not_split_a_bond():
    # one fund files King Max Re as "KING MAX RE DAC CAT BOND 01/05/27   /", the same bond as
    # "King Max Re DAC"
    when = date(2027, 1, 5)
    plain = marts._alias("King Max Re DAC", None, when)
    assert marts._alias("KING MAX RE DAC CAT BOND 01/05/27   /", None, when) == plain
    assert marts._alias("KING MAX RE DAC CAT VAR RT 01/05/27", None, when) == plain
    assert marts._alias("King Max Re DAC Class B", None, when) != plain  # other words still count


def test_a_fund_holding_only_zero_value_cat_bonds_is_not_counted_as_holding(history_env):
    # 2022Q1-Q4 had funds whose only cat bonds were worth $0 (METHODOLOGY §11.5). The history fixture has one
    # fund per period, so its 2022Q4 holdings are set to $0 for the test and rolled back after.
    con = history_env["con"]
    period, fund = "2022Q4", "CIK1581005"
    sql = next(
        s for s in stage.statements(marts.SQL_PATH.read_text(encoding="utf-8")) if "TABLE mart_period" in s
    )
    count = "SELECT n_funds_holding, n_holdings FROM mart_period WHERE period = ?"
    before = con.execute(count, [period]).fetchone()
    con.execute("BEGIN")
    try:
        con.execute(
            "UPDATE mart_catbond_holding SET value_usd = 0 WHERE period = ? AND fund_key = ?", [period, fund]
        )
        con.execute(sql)
        after = con.execute(count, [period]).fetchone()
    finally:
        con.execute("ROLLBACK")
    assert after == (before[0] - 1, before[1])  # the fund drops out; its holdings are still listed
    assert con.execute(count, [period]).fetchone() == before
