"""Build tests/fixtures/v1_stone_ridge_catbonds_<report date>.csv: the screener's answer key for the fixtures.

The rows are v1's event-linked bonds in Stone Ridge's reports for 2026-07-31, 2022-10-31 and 2019-10-31
(the filings in nport_bulk_2026q3_sample.zip, _2022q4_ and _2019q4_), copied from the v1 warehouse
(``v_catbond_holdings``). The screener and mart tests build a small v1-shaped warehouse from them, so they
run without the real one.

Run after the v1 pipeline has built data/warehouse/catbond.duckdb:
    python scripts/make_screen_fixture.py
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from catbond import config

REPORTS = {
    "2026-07-31": "0001193125-26-407010",
    "2022-10-31": "0001145549-22-080383",
    "2019-10-31": "0001145549-19-054218",
}
FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"


def main() -> None:
    con = duckdb.connect(str(config.WAREHOUSE_PATH), read_only=True)
    for report_date, accession in REPORTS.items():
        out = FIXTURES / f"v1_stone_ridge_catbonds_{report_date}.csv"
        con.execute(
            f"""COPY (SELECT accession, bond_id, cusip, isin, deal_name, class, xml_value_usd
                      FROM v_catbond_holdings WHERE accession = '{accession}' ORDER BY bond_id)
                TO '{out.as_posix()}' (HEADER)"""
        )
        n = con.execute(f"SELECT COUNT(*) FROM read_csv('{out.as_posix()}')").fetchone()[0]
        print(f"{out}: {n} cat bonds")


if __name__ == "__main__":
    main()
