"""Draw a sample of R7-only holdings for a person to judge: the precision check the screener's R7 lacks.

R7 flags a security because a fund named for cat bonds holds it (METHODOLOGY.md §11.4). The v3 precision
sample held only 3 rows flagged that way without an R1 name, against 1,018 in the v3 marts (1,232 with v4).
This draws a
stratified random sample of them from the committed ``data/market/mart_catbond_holding.parquet`` (no
warehouse, no network):

* pool: rows flagged by the rules (``flagged_by = 'rules'``) with R7 and without R1, leaving out rows
  that carry R4 (an identifier Stone Ridge files as event-linked: already known cat bonds) and the
  answer key fund (CIK 1581005, scored exactly);
* strata: World Bank (IBRD) notes, Asian Development Bank notes, and the rest, by issuer name;
* within a stratum, rows are put in a fixed order and drawn with a fixed seed, so the file regenerates
  the same from the same parquet.

The file gives the filing fields and where to find the filing (fund key, CIK, accession), but no fund
names and no list of other holders: that a cat bond fund holds the security is R7's own evidence, so it
cannot be the evidence for the verdict. ``verdict`` (``catbond``, ``not``, ``unsure``), ``evidence``
(the source read, with its URL) and ``judged_by`` are left empty for a person to fill.

    python scripts/sample_r7_only.py
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
MART = ROOT / "data" / "market" / "mart_catbond_holding.parquet"
OUT = ROOT / "data" / "reference" / "screener_r7_sample_v4.csv"
SEED = 2026121401
PER_STRATUM = {"IBRD": 15, "ADB": 5, "other": 30}  # a stratum smaller than this is taken whole
ANSWER_KEY_CIK = "1581005"

POOL_SQL = """
SELECT
    CASE WHEN regexp_matches(issuer_name || ' ' || issuer_title,
                             '(?i)\\bibrd\\b|recon(struction|\\.)?\\s*(&|and)?\\s*dev')
         THEN 'IBRD'
         WHEN regexp_matches(issuer_name || ' ' || issuer_title, '(?i)asian dev') THEN 'ADB'
         ELSE 'other' END AS stratum,
    period, report_date, fund_key, cik, accessions, bond_key, issuer_name, issuer_title, cusip, isin,
    currency_code, coupon_type, annualized_rate_pct, round(margin_pct, 2) AS margin_pct, maturity_date,
    value_usd, confidence, array_to_string(rules, ' ') AS rules
FROM read_parquet($mart)
WHERE flagged_by = 'rules' AND list_contains(rules, 'R7') AND NOT list_contains(rules, 'R1')
  AND NOT list_contains(rules, 'R4') AND cik <> $answer_key
ORDER BY stratum, period, fund_key, report_date, bond_key
"""


def r7_only_pool(mart: Path = MART) -> pd.DataFrame:
    """Every R7-only holding outside the answer key fund whose identifier v1 does not know."""
    return duckdb.connect().execute(POOL_SQL, {"mart": str(mart), "answer_key": ANSWER_KEY_CIK}).df()


def draw(pool: pd.DataFrame, per_stratum: dict[str, int] = PER_STRATUM, seed: int = SEED) -> pd.DataFrame:
    """A fixed-seed random sample per stratum, with each stratum's size, and empty judgement columns."""
    rng = np.random.default_rng(seed)
    parts = []
    for stratum, n in per_stratum.items():
        rows = pool[pool.stratum == stratum].reset_index(drop=True)
        picked = rows if len(rows) <= n else rows.iloc[np.sort(rng.choice(len(rows), n, replace=False))]
        parts.append(
            picked.assign(
                stratum_rows=len(rows),
                stratum_bonds=rows.bond_key.nunique(),
                stratum_usd=round(float(rows.value_usd.sum()), 2),
            )
        )
    out = pd.concat(parts, ignore_index=True)
    return out.assign(verdict=None, evidence=None, judged_by=None)


def main() -> None:
    pool = r7_only_pool()
    sample = draw(pool)
    sample.to_csv(OUT, index=False)
    print(pool.groupby("stratum").agg(rows=("bond_key", "size"), bonds=("bond_key", "nunique")).to_string())
    print(f"{len(sample)} rows to judge: {OUT}")


if __name__ == "__main__":
    main()
