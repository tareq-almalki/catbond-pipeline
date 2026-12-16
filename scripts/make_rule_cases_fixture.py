"""Build tests/fixtures/screen_rule_cases.parquet: real staged holdings that exercise each screener rule.

The rows are copied as they are from the market warehouse's ``stg_holding`` (every column), with the
``stg_fund`` rows of their funds in ``screen_rule_cases_funds.parquet``. ``tests/test_screen_rules.py``
loads them into an empty database and runs the screener on them, so each rule is tested on the filing
fields that made it necessary, without the 31 GB warehouse.

Run after ``market-stage`` has built data/warehouse/market.duckdb:
    python scripts/make_rule_cases_fixture.py
"""

from __future__ import annotations

from pathlib import Path

import duckdb

from catbond import config

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
# (quarter, holding_id) -> what the row tests (screener v5 rules, METHODOLOGY.md §11.4)
RULE_CASES = {
    ("2020q1", 22496418): "Atlas Capital UK 2018 PLC, held only by a Stone Ridge fund: Capital vehicle, high",
    ("2021q2", 42671006): "Indika Energy Capital IV Pte Ltd, fixed 8.25%: Capital name, fixed, not flagged",
    ("2021q2", 42614831): "USB Capital IX, a bank trust preferred: no Ltd, not a candidate",
    ("2025q2", 143656566): "Vita Capital VI Ltd, floating 0.05 over the T-bill: Capital vehicle, medium",
    ("2024q2", 122100792): "Atlas Capital DAC in Pioneer CAT Bond Fund: the R7 evidence",
    ("2024q2", 118892643): "Atlas Capital DAC in NVIT Strategic Income Fund: R7, high",
    ("2024q2", 122209929): "Atlas Capital DAC in Stone Ridge's high-yield fund: R7 from Pioneer, high",
    ("2026q2", 169049978): "PCC Global plc, fixed 8.25%: PCC is the company's name, not flagged",
    ("2021q2", 43442249): "Anolis Capital Markets PCC, fixed 4.15%: not flagged",
    ("2026q2", 168621161): "London Bridge 2 PCC Limited (Fuchsia): a PCC Ltd vehicle, high",
    ("2020q1", 18980456): "Credito Real ... Entidad Re, floating: R5 issuer, not flagged",
    ("2020q1", 20970797): "Societe Generale note on Swiss Re AG shares: R5 issuer, not flagged",
    ("2026q2", 167634852): "Vitality Re XVII, floating: high (the R6 evidence)",
    ("2026q2", 168183647): "Vitality Re XVII at 0%: R6 from the row above, medium",
    ("2021q1", 37875910): "Ursa Re II Class AA in a Pioneer fund, DBT: high (the R6 evidence)",
    ("2021q1", 38938491): "Ursa Re II Class AA in a Nuveen fund, filed as ABS-O: R6, medium",
    ("2019q4", 18036283): "IBRD CAR 116 in Stone Ridge's interval fund: high (the R6 evidence)",
    (
        "2019q4",
        16878893,
    ): "IBRD CAR 116 in Pioneer Bond Fund: no CAR in the title, issuer type USGA: R6, medium",
    ("2021q2", 45515550): "Ursa Re II 2021-1 Class F in Stone Ridge's high-yield fund: high",
    (
        "2021q3",
        49238310,
    ): "L Catterton Growth IV, L.P., filed with Ursa Re's ISIN: a partnership, not flagged",
    ("2019q4", 16540551): "Reynolds Group Issuer / RE: R5 issuer, not flagged",
    ("2025q3", 150038848): "Vicinity Centres RE Ltd (property trust): R5 issuer, not flagged",
    ("2019q4", 17599273): "GPT RE Ltd (property trust): R5 issuer, not flagged",
    ("2021q2", 45140575): "Greenlight Capital Re's convertible notes: R5 issuer, not flagged",
    ("2025q4", 161024600): "Peak Re BVI Holding (reinsurer's own debt): R5 issuer, not flagged",
    ("2024q2", 122204978): "Sector Re V (Swiss Re sidecar): R5 issuer, not flagged",
    ("2023q3", 98624095): "Gateway Re, floating, in Pioneer Bond Fund: high (the R8 evidence)",
    ("2023q3", 101416305): "Gateway Re 2023-2 Class C at 0% in The Ambassador Fund: R8, medium",
    ("2023q3", 98621030): "Eden Re II (a sidecar) at 0%: no flagged note from the issuer, not flagged",
}


def main() -> None:
    con = duckdb.connect(str(config.MARKET_WAREHOUSE_PATH), read_only=True)
    keys = ", ".join(f"('{q}', {h})" for q, h in RULE_CASES)
    con.execute(
        f"CREATE TEMP TABLE picked AS SELECT h.* FROM stg_holding h "
        f"WHERE (h.quarter, h.holding_id) IN (SELECT * FROM (VALUES {keys}))"
    )
    n = con.execute("SELECT COUNT(*) FROM picked").fetchone()[0]
    if n != len(RULE_CASES):
        raise SystemExit(f"found {n} of {len(RULE_CASES)} rows: the warehouse changed")
    out = FIXTURES / "screen_rule_cases.parquet"
    con.execute(
        f"COPY (SELECT * FROM picked ORDER BY quarter, holding_id) TO '{out.as_posix()}' (FORMAT PARQUET)"
    )
    funds = FIXTURES / "screen_rule_cases_funds.parquet"
    con.execute(
        f"COPY (SELECT * FROM stg_fund WHERE fund_key IN (SELECT fund_key FROM picked) ORDER BY fund_key) "
        f"TO '{funds.as_posix()}' (FORMAT PARQUET)"
    )
    print(f"{out}: {n} holdings; {funds}")


if __name__ == "__main__":
    main()
