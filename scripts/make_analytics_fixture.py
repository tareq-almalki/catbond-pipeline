"""Build tests/fixtures/analytics_marts/: a slice of the real market marts for tests/test_market_analytics.py.

Rows are copied unchanged from data/market/*.parquet (screener v3), for four funds: Stone Ridge's interval
fund (CIK1581005) and high-yield fund (S000039565), Pioneer ILS Interval Fund (CIK1616037) and Victory
Pioneer CAT Bond Fund (S000089751). Holdings are kept for report dates from 2022-06-01 to 2022-12-31
(Hurricane Ian) and
from 2026-01-01 to 2026-06-30 (the 2026Q2 alerts); the funds' fund-period rows for every period; the bonds
they hold; and every period. So the market-wide Ian study, dispersion between managers, flows and alerts run
on real marks without the full marts.

Run after ``market-marts``:
    python scripts/make_analytics_fixture.py
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from catbond import config

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "analytics_marts"
FUNDS = ("CIK1581005", "S000039565", "CIK1616037", "S000089751")
WINDOWS = (("2022-06-01", "2022-12-31"), ("2026-01-01", "2026-06-30"))


def main() -> None:
    src = config.DATA_DIR / "market"
    OUT.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    for name in ("mart_catbond_holding", "mart_bond", "mart_fund", "mart_fund_period", "mart_period"):
        con.execute(
            f"CREATE TABLE {name} AS SELECT * FROM read_parquet('{(src / f'{name}.parquet').as_posix()}')"
        )
    funds = ", ".join(f"'{f}'" for f in FUNDS)
    dates = " OR ".join(f"report_date BETWEEN '{a}' AND '{b}'" for a, b in WINDOWS)
    queries = {
        "mart_catbond_holding": (
            f"SELECT * FROM mart_catbond_holding WHERE fund_key IN ({funds}) AND ({dates})"
        ),
        "mart_fund": f"SELECT * FROM mart_fund WHERE fund_key IN ({funds})",
        "mart_fund_period": f"SELECT * FROM mart_fund_period WHERE fund_key IN ({funds})",
        "mart_period": "SELECT * FROM mart_period",
    }
    for name, sql in queries.items():
        con.execute(f"COPY ({sql} ORDER BY ALL) TO '{(OUT / f'{name}.parquet').as_posix()}' (FORMAT PARQUET)")
    held = (
        f"SELECT DISTINCT bond_key FROM read_parquet('{(OUT / 'mart_catbond_holding.parquet').as_posix()}')"
    )
    con.execute(
        f"COPY (SELECT * FROM mart_bond WHERE bond_key IN ({held}) ORDER BY bond_key) "
        f"TO '{(OUT / 'mart_bond.parquet').as_posix()}' (FORMAT PARQUET)"
    )
    for p in sorted(OUT.glob("*.parquet")):
        n = con.execute(f"SELECT COUNT(*) FROM read_parquet('{p.as_posix()}')").fetchone()[0]
        print(f"{p.name}: {n} rows, {p.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
