"""The fund pipeline (src/catbond/market/fund.py, fund_xml.py) on real data, offline.

The marts come from the three-quarter history fixture (conftest.py: Stone Ridge's 2019-10-31, 2022-10-31
and 2026-07-31 reports whole, among other funds' filings). The XML path uses Stone Ridge's own N-PORT
filings in tests/fixtures/nport_<date>.xml.gz. Ticker lookup is given a table, so nothing calls SEC.
"""

from __future__ import annotations

import gzip
import shutil
from datetime import date

import duckdb
import pandas as pd
import pytest

from catbond import pipeline
from catbond.analytics.event_study import assign_group, fund_windows
from catbond.market import fund
from tests.conftest import FIXTURES, HISTORY_REPORTS

SR = "CIK1581005"


@pytest.fixture(scope="module")
def sr(history_env):
    found = fund.resolve("1581005", history_env["market_dir"])
    return found, fund.run_fund(found, history_env["market_dir"], v1_path=history_env["v1"])


def test_resolve_by_cik_key_series_and_ticker(history_env, tmp_path):
    market = history_env["market_dir"]
    assert fund.resolve("1581005", market).fund_key == SR
    assert fund.resolve("cik1581005", market).fund_key == SR
    tickers = lambda: {"SRRIX": (None, "1581005"), "ZZZZX": ("S000000001", "1")}  # noqa: E731
    assert fund.resolve("srrix", market, tickers=tickers).name.startswith("Stone Ridge Reinsurance")
    with pytest.raises(LookupError, match="no such fund"):
        fund.resolve("ZZZZX", market, tickers=tickers)
    with pytest.raises(LookupError, match="not a series ID"):
        fund.resolve("NOPEX", market, tickers=tickers)
    # a CIK whose trust has two series that held cat bonds must name one (real keys from the marts)
    shutil.copytree(market, tmp_path / "m")
    duckdb.execute(
        f"""COPY (SELECT * FROM VALUES
                ('S000039565', 'Stone Ridge High Yield Reinsurance Risk Premium Fund', '1559992',
                 'S000039565'),
                ('S000068675', 'Stone Ridge Diversified Alternatives Fund', '1559992', 'S000068675')
              t(fund_key, series_name, cik, series_id))
            TO '{(tmp_path / "m" / "mart_fund.parquet").as_posix()}' (FORMAT PARQUET)"""
    )
    with pytest.raises(LookupError, match="2 series"):
        fund.resolve("1559992", tmp_path / "m")
    assert fund.resolve("S000068675", tmp_path / "m").name.endswith("Alternatives Fund")


def test_tables_follow_v1_and_tie_to_the_marts(sr, history_env):
    _, result = sr
    book = result.tables["book_summary"]
    assert [str(d.date()) for d in book.period_date] == list(HISTORY_REPORTS)
    marts = duckdb.execute(
        "SELECT report_date, COUNT(*), SUM(value_usd) FROM read_parquet(?) WHERE fund_key = ? "
        "AND latest_in_period GROUP BY 1 ORDER BY 1",
        [(history_env["market_dir"] / "mart_catbond_holding.parquet").as_posix(), SR],
    ).fetchall()
    assert book.n_bonds.tolist() == [n for _, n, _ in marts]
    assert book.catbond_value_usd.round(2).tolist() == [round(v, 2) for _, _, v in marts]
    # the fixture's mini v1 warehouse carries no region or peril, so every bond is Unclassified here
    # (on the real warehouse every Stone Ridge bond is classified; output/funds/CIK1581005/compare_v1.csv)
    assert set(result.tables["peril_mix"].peril) == {"Unclassified"}
    assert result.tables["peril_mix"].groupby("period_date").pct_book.sum().round(6).eq(100).all()
    for name in ("region_peril", "concentration", "maturity_ladder", "spread_history", "mark_history"):
        assert len(result.tables[name]), name
    h = result.tables["holdings"]
    assert h.cost_usd.isna().all() and h.acquisition_date.isna().all()  # in the printed schedule only
    assert (h.description.str.contains(" Class ") | h.deal_name.isna()).all()  # v1's descriptions
    # neither report next to landfall (2022-07-31 is not in the fixtures), so no Ian study
    assert result.meta["ian"] is None


def test_xml_reports_fill_periods_the_marts_lack(history_env, tmp_path):
    xml = tmp_path / "xml"
    xml.mkdir()
    for d in ("2025-04-30", "2022-10-31"):
        shutil.copy(FIXTURES / f"nport_{d}.xml.gz", xml / f"nport_{d}.xml.gz")
    (xml / "notes.txt").write_text("not a filing", encoding="utf-8")
    found = fund.resolve(SR, history_env["market_dir"])
    result = fund.run_fund(found, history_env["market_dir"], xml_dir=xml, v1_path=history_env["v1"])
    used = {r["file"]: r for r in result.meta["xml_reports"]}
    assert set(used) == {"nport_2022-10-31.xml.gz", "nport_2025-04-30.xml.gz"}
    assert used["nport_2022-10-31.xml.gz"]["reason"] == "the marts cover 2022Q4"
    new = used["nport_2025-04-30.xml.gz"]
    assert new["used"] and new["holdings"] == 285
    book = result.tables["book_summary"].set_index("period_date")
    row = book.loc[pd.Timestamp("2025-04-30")]
    # v1 found 231 event-linked bonds with an XML value in this report (METHODOLOGY §11.4). Here 230: Hypatia
    # 2023-1 Class A (44914CAC0) fires only R2/R3, and is caught on real data by R4 (v1 knows it) or by the
    # marts holding its CUSIP; the fixture's mini v1 and three-quarter marts have neither (METHODOLOGY §11.6).
    assert row.n_bonds == new["catbonds"] == 230
    assert "44914CAC0" not in set(result.tables["holdings"].bond_id)
    assert row.net_assets_usd == pytest.approx(1151563714.37)
    # the bonds the marts know keep their keys
    keys = set(result.tables["holdings"].bond_id)
    assert {"011395AP5"} <= keys  # Alamo Re 2024-1 Class B, a CUSIP the marts carry


def test_write_fund_keeps_stone_ridge_out_of_the_snapshot(sr, tmp_path):
    _, result = sr
    paths = fund.write_fund(result, tmp_path / "out", tmp_path / "snap")
    assert "snapshot" not in paths and (paths["output"] / "book_summary.csv").is_file()
    other = fund.FundResult(fund.Fund("S000000001", "Other", "1", "S000000001"), result.tables, result.meta)
    paths = fund.write_fund(other, tmp_path / "out", tmp_path / "snap")
    assert (paths["snapshot"] / "holdings.parquet").is_file() and (paths["snapshot"] / "meta.json").is_file()


def test_ian_windows_follow_the_funds_own_reports():
    sr = [date(2022, 4, 30), date(2022, 7, 31), date(2022, 10, 31), date(2023, 1, 31), date(2023, 4, 30)]
    assert fund_windows(sr) == (date(2022, 7, 31), date(2022, 10, 31), (date(2023, 1, 31), date(2023, 4, 30)))
    cal = [date(2022, 6, 30), date(2022, 9, 30), date(2022, 12, 31)]
    assert fund_windows(cal) == (date(2022, 6, 30), date(2022, 9, 30), (date(2022, 12, 31),))
    assert fund_windows([date(2021, 12, 31), date(2023, 12, 31)]) is None  # no reports near landfall
    assert fund_windows([date(2023, 12, 31)]) is None


def test_unclassified_bonds_are_never_the_control_group():
    assert assign_group("Unclassified", "Unclassified") == "unclassified"
    assert assign_group("Japan", "Earthquake") == "control"


def test_cli_needs_a_fund(capsys):
    assert pipeline.main(["fund"]) == 2
    assert "name a fund" in capsys.readouterr().out


def test_xml_fixture_is_stone_ridge():
    from catbond.parse.nport_xml import parse_nport

    f = parse_nport(gzip.decompress((FIXTURES / "nport_2025-04-30.xml.gz").read_bytes()))
    assert (f.reg_cik, f.series_id, str(f.report_date)) == ("0001581005", None, "2025-04-30")


def test_a_fund_reporting_the_final_maturity_gets_the_scheduled_one_until_it_passes(history_env, tmp_path):
    # Stone Ridge reports bond 12765KAB1 at its final date, 2024-06-05, on 2022-10-31:
    # after the scheduled 2020-06-05, so the reported date is kept (METHODOLOGY §11.5)
    found = fund.resolve(SR, history_env["market_dir"])
    con, _ = fund.build_fund_db(found, history_env["market_dir"], v1_path=history_env["v1"])
    q = "SELECT maturity_date FROM holdings WHERE bond_id = '12765KAB1' AND period_date = DATE '2022-10-31'"
    assert con.execute(q).fetchone()[0] == date(2024, 6, 5)
    # with a scheduled date still ahead of that report, the fund gets the scheduled date instead
    market = tmp_path / "m"
    shutil.copytree(history_env["market_dir"], market)
    src = (history_env["market_dir"] / "mart_bond.parquet").as_posix()
    duckdb.execute(
        "COPY (SELECT * REPLACE (CASE WHEN bond_key = '12765KAB1' THEN DATE '2023-06-05' ELSE maturity_date "
        f"END AS maturity_date) FROM read_parquet('{src}')) TO '{(market / 'mart_bond.parquet').as_posix()}' "
        "(FORMAT PARQUET)"
    )
    con, _ = fund.build_fund_db(found, market, v1_path=history_env["v1"])
    assert con.execute(q).fetchone()[0] == date(2023, 6, 5)
