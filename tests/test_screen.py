"""Offline tests for the cat bond screener (src/catbond/market/screen.sql, screen.py).

Inputs are real: the 2026q3 bulk fixture (ten filings, Stone Ridge's 2026-07-31 report whole), v1's
event-linked bonds in that report (tests/fixtures/v1_stone_ridge_catbonds_2026-07-31.csv, built by
scripts/make_screen_fixture.py), and the committed FRED T-bill series (data/reference/tbill_3m.csv).
"""

from __future__ import annotations

import csv
import shutil
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from catbond.market import ingest, screen, stage

FIXTURES = Path(__file__).parent / "fixtures"
BULK = FIXTURES / "nport_bulk_2026q3_sample.zip"
ANSWER_KEY = FIXTURES / "v1_stone_ridge_catbonds_2026-07-31.csv"
QUARTER = "2026q3"
SR_ACC = "0001193125-26-407010"


def _mini_v1(path: Path, extra_known: list[str] = (), answer_keys: tuple[Path, ...] = (ANSWER_KEY,)) -> Path:
    """A v1-shaped warehouse holding only Stone Ridge's event-linked bonds in the given reports (default:
    2026-07-31)."""
    rows = []
    for key in answer_keys:
        with key.open(encoding="utf-8") as fh:
            rows += list(csv.DictReader(fh))
    v1 = duckdb.connect(str(path))
    v1.execute("CREATE TABLE bonds (section TEXT, bond_id TEXT, cusip TEXT, isin TEXT)")
    v1.execute(
        "CREATE TABLE v_catbond_holdings "
        "(accession TEXT, bond_id TEXT, cusip TEXT, isin TEXT, xml_value_usd DOUBLE)"
    )
    seen: set[str] = set()
    for r in rows:
        cusip, isin = r["cusip"] or None, r["isin"] or None
        if r["bond_id"] not in seen:
            seen.add(r["bond_id"])
            v1.execute(
                "INSERT INTO bonds VALUES ('EVENT LINKED BONDS', ?, ?, ?)", [r["bond_id"], cusip, isin]
            )
        v1.execute(
            "INSERT INTO v_catbond_holdings VALUES (?, ?, ?, ?, ?)",
            [r["accession"], r["bond_id"], cusip, isin, float(r["xml_value_usd"])],
        )
    for isin in extra_known:
        v1.execute("INSERT INTO bonds VALUES ('EVENT LINKED BONDS', ?, NULL, ?)", [isin, isin])
    v1.close()
    return path


@pytest.fixture
def staged(tmp_path):
    bulk = tmp_path / "bulk"
    bulk.mkdir()
    shutil.copy(BULK, bulk / f"{QUARTER}_nport.zip")
    ingest.write_sidecar(bulk / f"{QUARTER}_nport.zip", ingest.zip_url(QUARTER))  # as market-download does
    con = ingest.connect(tmp_path / "market.duckdb")
    ingest.load_quarter(con, QUARTER, bulk_dir=bulk)
    stage.build_staging(con)
    yield con
    con.close()


@pytest.fixture
def screened(staged, tmp_path):
    v1 = _mini_v1(tmp_path / "v1.duckdb")
    screen.build_screen(staged, v1_path=v1)
    return staged, v1


def test_recall_and_precision_on_stone_ridge(screened):
    con, v1 = screened
    (score,) = screen.evaluate(con, v1_path=v1)
    assert (score.accession, score.answer_key_bonds) == (SR_ACC, 273)
    assert score.found_by_rules == 273 and score.recall_usd > 0.998
    assert score.flagged_by_rules == score.flagged_true == 273  # nothing else in the filing is flagged
    assert score.misses.empty
    # v4's one miss: a new bond reported at a 0% coupon, found by its issuer's other notes (R8, v5)
    rules = con.execute(
        "SELECT rules FROM mart_screen WHERE accession = ? "
        "AND issuer_title = 'Sanders Re III 2026-3 Class A'",
        [SR_ACC],
    ).fetchone()[0]
    assert {"R5nocoupon", "R8"} <= set(rules)


def test_flagged_row_carries_its_features_and_rules(screened):
    con, _ = screened
    row = con.execute(
        "SELECT confidence, rules, round(tbill_pct, 4), round(margin_pct, 4), months_to_maturity, "
        "screener_version FROM mart_screen "
        "WHERE accession = ? AND issuer_title = 'Veraison Re 2025-1 Class B'",
        [SR_ACC],
    ).fetchone()
    # DTB3 on 2026-07-31 is 3.69 (discount); investment yield 365*d/(360-91*d) = 3.7765%
    assert row[0] == "high"
    assert row[1] == ["R1", "R1vehicle", "R2", "R3term", "R3rate", "R4"]
    assert row[2] == pytest.approx(3.7765, abs=1e-4)
    assert row[3] == pytest.approx(9.97 - 3.7765, abs=1e-3)
    assert row[5] == screen.SCREENER_VERSION


def test_other_funds_in_the_fixture_have_no_cat_bonds(screened):
    con, _ = screened
    assert con.execute("SELECT COUNT(*) FROM mart_screen WHERE flag AND cik <> '1581005'").fetchone()[0] == 0


def test_known_identifier_on_a_non_debt_holding_is_not_flagged(staged, tmp_path):
    # Some funds report cat bond ISINs against private-fund interests; R4 alone must not flag those.
    isin, asset_cat = staged.execute(
        "SELECT isin, asset_cat FROM stg_holding WHERE accession = ? AND isin IS NOT NULL "
        "AND asset_cat <> 'DBT' LIMIT 1",
        [SR_ACC],
    ).fetchone()
    screen.build_screen(staged, v1_path=_mini_v1(tmp_path / "v1.duckdb", extra_known=[isin]))
    row = staged.execute(
        "SELECT r4_known, flag FROM mart_screen WHERE accession = ? AND isin = ?", [SR_ACC, isin]
    ).fetchone()
    assert row == (True, False), asset_cat


def test_without_v1_the_rules_still_run(staged, tmp_path):
    counts = screen.build_screen(staged, v1_path=tmp_path / "missing.duckdb")
    assert counts["known_identifiers"] == 0
    assert counts["flagged_by_rules"] == counts["flagged"] == 273
    assert screen.evaluate(staged, v1_path=tmp_path / "missing.duckdb") == []


def test_build_is_repeatable(screened):
    con, v1 = screened
    before = con.execute("SELECT holding_id, confidence, rules FROM mart_screen ORDER BY 1").fetchall()
    screen.build_screen(con, v1_path=v1)
    assert (
        con.execute("SELECT holding_id, confidence, rules FROM mart_screen ORDER BY 1").fetchall() == before
    )


def test_placeholder_cusips_are_null(staged):
    got = staged.execute(
        "SELECT nport_cusip('999999999'), nport_cusip('000000000'), nport_cusip('92335TAE9')"
    )
    assert got.fetchone() == (None, None, "92335TAE9")


def test_sample_leaves_out_stone_ridge_and_known_bonds(screened):
    con, _ = screened
    df = screen.sample_for_review(con, QUARTER)
    assert len(df) == 0  # every flagged row in the fixture is Stone Ridge's
    assert {"judgement", "judged_why", "dedicated_holders", "n_other_funds"} <= set(df.columns)


def test_judged_precision_counts_unsure_both_ways(tmp_path):
    p = tmp_path / "sample.csv"
    p.write_text("holding_id,judgement\n1,catbond\n2,catbond\n3,not\n4,unsure\n", encoding="utf-8")
    got = screen.judged_precision(p)
    assert (got["catbond"], got["not"], got["unsure"]) == (2, 1, 1)
    assert (got["precision_low"], got["precision_high"]) == (0.5, 0.75)


# ---- two reports of one fund in one zip ------------------------------------------------------------
EARLIER_ACC = "test-earlier-report"


def _add_earlier_report(con, report_date: str, value_factor: float = 0.5) -> None:
    """A constructed case on real rows: Stone Ridge's 2026-07-31 report copied as an earlier report of
    the same fund in the same zip (as a late filing sits beside the next report), with its flagged
    holdings at ``value_factor`` of their value. Only ``stg_filing`` and ``mart_screen`` get the copy."""
    con.execute(
        "INSERT INTO stg_filing SELECT * REPLACE (? AS accession, CAST(? AS DATE) AS report_date) "
        "FROM stg_filing WHERE accession = ?",
        [EARLIER_ACC, report_date, SR_ACC],
    )
    con.execute(
        "INSERT INTO mart_screen SELECT * REPLACE (? AS accession, CAST(? AS DATE) AS report_date, "
        "holding_id + 1000000000 AS holding_id, value_usd * ? AS value_usd) "
        "FROM mart_screen WHERE accession = ?",
        [EARLIER_ACC, report_date, value_factor, SR_ACC],
    )


def test_market_view_uses_each_funds_latest_report_in_the_zip(screened):
    con, _ = screened
    before = screen.market_view(con, QUARTER)
    before_totals = screen.market_totals(con, QUARTER)
    _add_earlier_report(con, "2026-04-30")
    after = screen.market_view(con, QUARTER)
    assert len(after) == 1 and after.report_date.iloc[0] == "2026-07-31"
    pd.testing.assert_frame_equal(after, before)  # the earlier report is not added in
    assert screen.market_totals(con, QUARTER) == before_totals
    issuers = screen.top_issuers(con, QUARTER, top=1000)
    assert issuers.holdings.sum() == before_totals[0]


# ---- R7 on a cat bond fund's collateral and non-USD notes ------------------------------------------
PIONEER_CAT = "S000078993"  # Pioneer CAT Bond Fund (tests/fixtures/screen_rule_cases_funds.parquet)


@pytest.fixture
def cat_bond_fund_copy(staged, tmp_path):
    """A constructed case on real rows: Stone Ridge's Treasury bills, government money funds and non-USD
    notes from its 2026-07-31 report, copied as holdings of Pioneer CAT Bond Fund (a fund whose name
    makes its holdings R7 evidence), beside the originals. The screener then runs without v1 (no R4)."""
    staged.execute("CREATE TABLE _h AS SELECT * FROM stg_holding")
    staged.execute("DROP VIEW stg_holding")
    staged.execute(
        "CREATE TABLE stg_holding AS SELECT * FROM _h UNION ALL "
        "SELECT * REPLACE (? AS fund_key, holding_id + 1000000000 AS holding_id) FROM _h "
        "WHERE accession = ? AND (issuer_type = 'UST' OR asset_cat = 'STIV' OR currency_code <> 'USD')",
        [PIONEER_CAT, SR_ACC],
    )
    staged.execute(
        f"INSERT INTO stg_fund SELECT * FROM '{(FIXTURES / 'screen_rule_cases_funds.parquet').as_posix()}' "
        "WHERE fund_key = ?",
        [PIONEER_CAT],
    )
    screen.build_screen(staged, v1_path=tmp_path / "no_v1.duckdb")
    return staged


def test_cat_bond_funds_collateral_is_r7_but_not_flagged(cat_bond_fund_copy):
    con = cat_bond_fund_copy
    assert con.execute("SELECT fund_key FROM ref_dedicated_fund").fetchall() == [(PIONEER_CAT,)]
    rows = con.execute(
        "SELECT fund_key, asset_cat, issuer_type, r7_held, r2_debt, flag FROM mart_screen "
        "WHERE issuer_type = 'UST' OR asset_cat = 'STIV' ORDER BY ALL"
    ).fetchall()
    # three Treasury bills and two money funds, in both funds: R7 holds (a cat bond fund holds them), but
    # R2 (corporate, other or non-US sovereign debt) fails, so none is flagged
    assert len(rows) == 10 and {r[0] for r in rows} == {PIONEER_CAT, "CIK1581005"}
    assert all(r7 and not r2 and not flag for _, _, _, r7, r2, flag in rows)


def test_r7_does_not_test_the_margin_of_non_usd_floating_notes(cat_bond_fund_copy):
    con = cat_bond_fund_copy
    rows = con.execute(
        "SELECT currency_code, coupon_type, margin_pct, r7_held, r3_rate, confidence FROM mart_screen "
        "WHERE fund_key = ? AND currency_code <> 'USD' ORDER BY ALL",
        [PIONEER_CAT],
    ).fetchall()
    assert {r[0] for r in rows} == {"CAD", "EUR", "GBP", "NZD"} and all(r[3] for r in rows)
    floating = [r for r in rows if r[1] in ("Floating", "Variable")]
    # no T-bill for other currencies: no margin, and the rate test passes on the coupon type alone
    assert len(floating) == 13 and all(m is None and rate and c == "high" for _, _, m, _, rate, c in floating)
    # a fixed coupon still fails the rate test, R7 or not (Totara Re, NZD 13.385%: medium on its name)
    (fixed,) = [r for r in rows if r[1] == "Fixed"]
    assert (fixed[4], fixed[5]) == (False, "medium")
