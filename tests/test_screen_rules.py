"""Screener v5 rules on the real holdings that made each one necessary (METHODOLOGY.md §11.4).

tests/fixtures/screen_rule_cases.parquet holds 29 staged holdings copied from the market warehouse, and
screen_rule_cases_funds.parquet their funds (scripts/make_rule_cases_fixture.py lists why each row is
there). The screener runs on them alone, with no v1 warehouse, so R4 is empty and every flag is the rules'.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from catbond.market import screen

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("rules")
    con = duckdb.connect(str(tmp / "market.duckdb"))
    for table, name in (("stg_holding", "screen_rule_cases"), ("stg_fund", "screen_rule_cases_funds")):
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM '{(FIXTURES / name).as_posix()}.parquet'")
    screen.build_screen(con, v1_path=tmp / "no_v1.duckdb")
    yield con
    con.close()


def _row(con, holding_id: int):
    return con.execute(
        "SELECT confidence, rules, flag_rules FROM mart_screen WHERE holding_id = ?", [holding_id]
    ).fetchone()


def test_every_case_row_is_screened_except_the_bank_trust(cases):
    ids = {r[0] for r in cases.execute("SELECT holding_id FROM mart_screen").fetchall()}
    assert 42614831 not in ids  # USB Capital IX: "Capital IX" with no Ltd, DAC or plc is not a vehicle
    assert len(ids) == 28


def test_capital_vehicles(cases):
    # Atlas Capital UK 2018 PLC: no "Re" in the name; v2 missed it and Stone Ridge's main fund never held it
    conf, rules, _ = _row(cases, 22496418)
    assert conf == "high" and {"R1", "R1vehicle", "R3rate"} <= set(rules)
    # Vita Capital VI, floating at 0.05 over the T-bill: fails the rate test, kept as a medium vehicle
    conf, rules, _ = _row(cases, 143656566)
    assert conf == "medium" and "R1vehicle" in rules and "R3rate" not in rules
    # Indika Energy Capital IV Pte Ltd: the name matches, but a fixed coupon is neither high nor a vehicle
    conf, rules, flag = _row(cases, 42671006)
    assert (conf, flag) == (None, False) and "R1" in rules and "R1vehicle" not in rules


def test_held_by_a_cat_bond_fund(cases):
    # Atlas Capital DAC (2023 on): a plain name, flagged everywhere because Pioneer CAT Bond Fund holds it
    for holding_id in (122100792, 118892643, 122209929):
        conf, rules, _ = _row(cases, holding_id)
        assert conf == "high" and "R7" in rules and "R1" not in rules
    funds = {r[0] for r in cases.execute("SELECT fund_key FROM ref_dedicated_fund").fetchall()}
    assert funds == {"S000078993"}  # Pioneer CAT Bond Fund; Stone Ridge's funds are never evidence


def test_stone_ridge_holdings_are_not_r7_evidence(cases):
    # Atlas Capital UK 2018 PLC is held here only by Stone Ridge's high-yield fund, whose name matches
    _, rules, _ = _row(cases, 22496418)
    assert "R7" not in rules


def test_pcc_needs_ltd_or_a_cell(cases):
    assert _row(cases, 168621161)[0] == "high"  # LONDON BRIDGE 2 PCC LIMITED (Fuchsia)
    for holding_id in (169049978, 43442249):  # PCC Global plc, Anolis Capital Markets PCC: both fixed
        conf, rules, flag = _row(cases, holding_id)
        assert (conf, flag) == (None, False) and "R1vehicle" not in rules


def test_r5_issuer_exclusions(cases):
    for holding_id in (18980456, 20970797):  # Crédito Real (Entidad Re[gulada]); SocGen on Swiss Re AG
        conf, rules, flag = _row(cases, holding_id)
        assert (conf, flag) == (None, False) and "R5issuer" in rules


def test_no_coupon_lifted_by_the_same_bond_elsewhere(cases):
    assert _row(cases, 167634852)[0] == "high"  # Vitality Re XVII, floating
    conf, rules, _ = _row(cases, 168183647)  # the same ISIN reported at 0%
    assert conf == "medium" and {"R5nocoupon", "R6"} <= set(rules)


def test_the_same_bond_counts_however_a_fund_files_it(cases):
    for evidence, holding_id in ((37875910, 38938491), (18036283, 16878893)):  # Ursa Re II; IBRD CAR 116
        assert _row(cases, evidence)[0] == "high"
        conf, rules, _ = _row(cases, holding_id)
        assert conf == "medium" and "R6" in rules and "R2" not in rules
    # a private-equity partnership filed with Ursa Re II's ISIN is looked at, but is not a debt security
    conf, rules, flag = _row(cases, 49238310)
    assert (conf, flag) == (None, False) and "R6" in rules


def test_company_debt_and_sidecars_are_not_cat_bonds(cases):
    for holding_id in (16540551, 150038848, 17599273, 45140575, 161024600, 122204978):
        conf, rules, flag = _row(cases, holding_id)
        assert (conf, flag) == (None, False) and "R5issuer" in rules


def test_no_coupon_note_of_a_cat_bond_issuer(cases):
    assert _row(cases, 98624095)[0] == "high"  # Gateway Re, floating
    conf, rules, _ = _row(cases, 101416305)  # its 2023-2 Class C, sold at a discount with a 0% coupon
    assert conf == "medium" and {"R5nocoupon", "R8"} <= set(rules) and "R6" not in rules
    conf, rules, flag = _row(cases, 98621030)  # Eden Re II, a sidecar: every note is at 0%
    assert (conf, flag) == (None, False) and "R8" not in rules


def test_v5_is_the_version_recorded(cases):
    assert cases.execute("SELECT DISTINCT screener_version FROM mart_screen").fetchall() == [("5",)]
    assert screen.sample_path().name == "screener_precision_sample_all_v5.csv"
