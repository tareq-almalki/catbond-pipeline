"""Build tests/fixtures/v1_stone_ridge_catbonds_2026-07-31.csv: the screener's answer key for the fixture.

The rows are v1's event-linked bonds in Stone Ridge's 2026-07-31 report (the filing in
nport_bulk_2026q3_sample.zip), copied from the v1 warehouse (``v_catbond_holdings``). The screener tests
build a small v1-shaped warehouse from them, so they run without the real one.

Run after the v1 pipeline has built data/warehouse/catbond.duckdb:
    python scripts/make_screen_fixture.py
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from catbond import config

ACCESSION = "0001193125-26-407010"
OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "v1_stone_ridge_catbonds_2026-07-31.csv"


def main() -> None:
    con = duckdb.connect(str(config.WAREHOUSE_PATH), read_only=True)
    con.execute(
        f"""COPY (SELECT accession, bond_id, cusip, isin, deal_name, class, xml_value_usd
                  FROM v_catbond_holdings WHERE accession = '{ACCESSION}' ORDER BY bond_id)
            TO '{OUT.as_posix()}' (HEADER)"""
    )
    n = con.execute(f"SELECT COUNT(*) FROM read_csv('{OUT.as_posix()}')").fetchone()[0]
    print(f"{OUT}: {n} cat bonds")


if __name__ == "__main__":
    main()
