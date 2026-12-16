"""Cat bond screener over every fund's holdings (``screen.sql`` → ``mart_screen``), scored on Stone Ridge.

* ``build_screen`` loads the reference inputs (3-month T-bill, v1's known event-linked identifiers, the
  funds named for cat bonds) and rebuilds ``mart_screen``: one row per candidate holding with its
  features, the rules that fired, a confidence (high / medium / none) and ``flag_rules`` / ``flag``.
* ``evaluate`` scores the rules against the answer key: Stone Ridge's event-linked bonds as v1 parsed them,
  for every Stone Ridge report in the warehouse. Recall uses the rules only (R4 would be circular there),
  and it is in-sample: v3's and v4's rules were set after reading misses on these same reports. Precision is
  exact on Stone Ridge's own rows, and estimated elsewhere from a random sample (``sample_for_review``,
  judged in ``data/reference/screener_precision_sample_<scope>_v<version>.csv``; v1 and v2 sampled
  2026q3, v3 and v4 every period). Most verdicts are made by ``scripts/judge_screener_sample.py`` from
  evidence that overlaps the rules (a Stone Ridge vehicle name, holdings of funds named for cat bonds),
  and only rows it leaves unsure are read by hand, so the result is a proxy precision (METHODOLOGY.md
  §11.4).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config
from catbond.market import stage

log = logging.getLogger(__name__)

SCREENER_VERSION = "4"  # history and scores: METHODOLOGY.md §11.4
TBILL_CSV = config.REFERENCE_DIR / "tbill_3m.csv"
SAMPLE_SEED = {"1": 20261213, "2": 2026121302, "3": 2026121303, "4": 2026121504}  # a fresh sample per version
SAMPLE_SCOPE = "all"  # v3 and v4 sample every period; v1 and v2 sampled 2026q3
ANSWER_KEY_CIK = config.CIK
# A fund whose name says it holds cat bonds. Since v3 a rule (R7: a security such a fund holds), and
# evidence when judging the sample only for rows the rules flag without R7.
DEDICATED_FUND = r"(?i)cat(astroph\w*)? ?bond|reinsurance|insurance[- ]linked|\bils\b"
# The answer key's manager: its funds are never R7 evidence, so recall on Stone Ridge tests the rules.
ANSWER_KEY_MANAGER = r"(?i)stone ridge"
# Its registrants as the filings name them (mart_fund): Stone Ridge Trust and Stone Ridge Trust II (v1's
# fund). Not used by the rules yet: market-dq's r7_answer_key_exclusion checks that excluding by these
# CIKs would leave out the same funds as the name does (METHODOLOGY.md §11.4, R7).
ANSWER_KEY_MANAGER_CIKS = ("1559992", "1581005")


def sample_path(scope: str = SAMPLE_SCOPE, version: str = SCREENER_VERSION) -> Path:
    """Judged sample for a version: ``scope`` is a quarter (v1, v2: 2026q3) or "all" (v3 on)."""
    return config.REFERENCE_DIR / f"screener_precision_sample_{scope}_v{version}.csv"


def _load_references(con: duckdb.DuckDBPyConnection, tbill_csv: Path, v1_path: Path | None) -> int:
    con.execute(
        "CREATE OR REPLACE TABLE ref_tbill AS SELECT observation_date::DATE AS observation_date, "
        "dtb3_discount_pct::DOUBLE AS dtb3_discount_pct FROM read_csv(?, header = true)",
        [str(tbill_csv)],
    )
    con.execute(
        "CREATE OR REPLACE TABLE ref_dedicated_fund AS SELECT fund_key, series_name FROM stg_fund "
        "WHERE regexp_matches(series_name, ?) AND NOT regexp_matches(series_name, ?) ORDER BY fund_key",
        [DEDICATED_FUND, ANSWER_KEY_MANAGER],
    )
    con.execute("CREATE OR REPLACE TABLE ref_known_catbond (identifier VARCHAR PRIMARY KEY)")
    v1_path = Path(v1_path or config.WAREHOUSE_PATH)
    if not v1_path.is_file():
        log.warning("No v1 warehouse at %s: R4 (known cat bonds) is empty and nothing can be scored", v1_path)
        return 0
    con.execute(f"ATTACH '{v1_path.as_posix()}' AS v1 (READ_ONLY)")
    try:
        con.execute(
            """
            INSERT INTO ref_known_catbond
            SELECT DISTINCT k FROM (
                SELECT cusip AS k FROM v1.bonds WHERE section = 'EVENT LINKED BONDS'
                UNION ALL SELECT isin FROM v1.bonds WHERE section = 'EVENT LINKED BONDS'
                UNION ALL SELECT bond_id FROM v1.bonds WHERE section = 'EVENT LINKED BONDS'
                    AND regexp_full_match(bond_id, '[0-9A-Z]{8}[0-9]')
            ) WHERE k IS NOT NULL
            """
        )
    finally:
        con.execute("DETACH v1")
    return con.execute("SELECT COUNT(*) FROM ref_known_catbond").fetchone()[0]


def build_screen(
    con: duckdb.DuckDBPyConnection, tbill_csv: Path | None = None, v1_path: Path | None = None
) -> dict[str, int]:
    known = _load_references(con, Path(tbill_csv or TBILL_CSV), v1_path)
    sql = resources.files("catbond.market").joinpath("screen.sql").read_text(encoding="utf-8")
    con.begin()
    try:
        for stmt in stage.statements(sql):
            con.execute(stmt)
        con.execute("ALTER TABLE mart_screen ADD COLUMN screener_version VARCHAR")
        con.execute("UPDATE mart_screen SET screener_version = ?", [SCREENER_VERSION])
        con.commit()
    except Exception:
        con.rollback()
        raise
    row = con.execute(
        "SELECT COUNT(*), COUNT(*) FILTER (WHERE flag_rules), COUNT(*) FILTER (WHERE flag) FROM mart_screen"
    ).fetchone()
    counts = {"known_identifiers": known, "candidates": row[0], "flagged_by_rules": row[1], "flagged": row[2]}
    log.info("screener v%s: %s", SCREENER_VERSION, counts)
    return counts


# ---- evaluation ----------------------------------------------------------------------------------
@dataclass
class ReportScore:
    report_date: object
    accession: str
    answer_key_bonds: int
    answer_key_usd: float
    found_by_rules: int
    found_by_rules_usd: float
    flagged_by_rules: int
    flagged_true: int
    misses: pd.DataFrame = field(repr=False)
    false_hits: pd.DataFrame = field(repr=False)

    @property
    def recall(self) -> float:
        return self.found_by_rules / self.answer_key_bonds if self.answer_key_bonds else float("nan")

    @property
    def recall_usd(self) -> float:
        return self.found_by_rules_usd / self.answer_key_usd if self.answer_key_usd else float("nan")

    @property
    def precision(self) -> float:
        return self.flagged_true / self.flagged_by_rules if self.flagged_by_rules else float("nan")


def _answer_key(con: duckdb.DuckDBPyConnection, v1_path: Path) -> None:
    """``_key``: one row per Stone Ridge holding in the bulk data, with ``is_catbond`` from v1."""
    con.execute(f"ATTACH '{v1_path.as_posix()}' AS v1 (READ_ONLY)")
    try:
        con.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _key AS
            WITH b AS (SELECT quarter, accession, holding_id, report_date, cusip, isin, value_usd
                       FROM stg_holding WHERE cik = '{ANSWER_KEY_CIK}'),
            v AS (SELECT accession, bond_id, cusip, isin FROM v1.v_catbond_holdings
                  WHERE xml_value_usd IS NOT NULL AND accession IN (SELECT accession FROM b)),
            -- A CUSIP Stone Ridge reports with exactly one ISIN in any filing: some filings drop the
            -- CUSIP and keep the ISIN, while v1 keys the bond by the CUSIP (same rule as market-dq's tie).
            link AS (SELECT cusip, MIN(isin) AS isin FROM b WHERE cusip IS NOT NULL AND isin IS NOT NULL
                     GROUP BY cusip HAVING COUNT(DISTINCT isin) = 1),
            v2 AS (SELECT v.*, link.isin AS linked_isin FROM v LEFT JOIN link ON link.cusip = v.bond_id),
            m AS (
                SELECT DISTINCT b.holding_id, b.quarter
                FROM v2 v JOIN b ON b.accession = v.accession
                 AND (b.cusip = v.cusip OR b.isin = v.isin
                      OR (v.cusip IS NULL AND (b.cusip = v.bond_id OR b.isin = v.bond_id))
                      OR (v.cusip IS NULL AND v.isin IS NULL AND b.isin = v.linked_isin))
            )
            SELECT b.*, m.holding_id IS NOT NULL AS is_catbond
            FROM b LEFT JOIN m USING (quarter, holding_id)
            """
        )
        n_v1 = con.execute(
            "SELECT accession, COUNT(*) FROM v1.v_catbond_holdings WHERE xml_value_usd IS NOT NULL "
            "AND accession IN (SELECT accession FROM _key) GROUP BY 1"
        ).fetchall()
    finally:
        con.execute("DETACH v1")
    matched = dict(
        con.execute("SELECT accession, COUNT(*) FILTER (WHERE is_catbond) FROM _key GROUP BY 1").fetchall()
    )
    for acc, n in n_v1:
        if matched.get(acc) != n:
            raise RuntimeError(
                f"Answer key: {acc} has {n} v1 cat bonds but {matched.get(acc)} matched in bulk"
            )


def evaluate(con: duckdb.DuckDBPyConnection, v1_path: Path | None = None) -> list[ReportScore]:
    v1_path = Path(v1_path or config.WAREHOUSE_PATH)
    if not v1_path.is_file():
        return []
    _answer_key(con, v1_path)
    scores = []
    for report_date, accession in con.execute(
        "SELECT DISTINCT report_date, accession FROM _key ORDER BY 1"
    ).fetchall():
        df = con.execute(
            """
            SELECT k.is_catbond, COALESCE(s.flag_rules, FALSE) AS flag_rules, k.value_usd,
                   s.issuer_name, s.issuer_title, s.cusip, s.asset_cat, s.issuer_type, s.coupon_type,
                   s.annualized_rate_pct, s.margin_pct, s.months_to_maturity, s.fair_value_level,
                   array_to_string(s.rules, ' ') AS rules,
                   s.confidence, k.holding_id
            FROM _key k LEFT JOIN mart_screen s USING (quarter, holding_id)
            WHERE k.accession = ?
            ORDER BY s.issuer_name, s.issuer_title, k.holding_id
            """,
            [accession],
        ).df()
        key = df[df.is_catbond]
        hit = df[df.flag_rules]
        scores.append(
            ReportScore(
                report_date=report_date,
                accession=accession,
                answer_key_bonds=len(key),
                answer_key_usd=float(key.value_usd.sum()),
                found_by_rules=int(key.flag_rules.sum()),
                found_by_rules_usd=float(key[key.flag_rules].value_usd.sum()),
                flagged_by_rules=len(hit),
                flagged_true=int(hit.is_catbond.sum()),
                misses=key[~key.flag_rules],
                false_hits=hit[~hit.is_catbond],
            )
        )
    return scores


# ---- precision sample ----------------------------------------------------------------------------
def sample_for_review(
    con: duckdb.DuckDBPyConnection, quarter: str | None = None, n: int = 100
) -> pd.DataFrame:
    """A reproducible random sample of rule-flagged holdings outside Stone Ridge whose identifier is not
    already known (the rows where mistakes can hide), with evidence columns and blanks for the judgement.
    ``quarter`` None draws from every period (each holding equally likely). Evidence (other funds holding
    the same CUSIP or ISIN, and those named for cat bonds) comes from every period's filings."""
    return con.execute(
        f"""
        WITH pool AS (
            SELECT s.*, f.series_name AS fund_name
            FROM mart_screen s JOIN stg_fund f USING (fund_key)
            WHERE (s.quarter = $quarter OR $quarter IS NULL)
              AND s.flag_rules AND NOT s.r4_known AND s.cik <> '{ANSWER_KEY_CIK}'
        ),
        picked AS (
            SELECT * FROM pool ORDER BY hash(holding_id + {SAMPLE_SEED[SCREENER_VERSION]}) LIMIT {int(n)}
        ),
        held AS (
            SELECT p.quarter, p.holding_id,
                   STRING_AGG(DISTINCT f.series_name, '; ' ORDER BY f.series_name) FILTER (
                       WHERE regexp_matches(f.series_name, '{DEDICATED_FUND}')) AS dedicated_holders,
                   COUNT(DISTINCT h.fund_key) AS n_other_funds
            FROM picked p
            JOIN mart_screen h ON (h.cusip = p.cusip OR h.isin = p.isin)
             AND h.fund_key <> p.fund_key  -- evidence comes from other funds, not the sampled holder
            JOIN stg_fund f ON f.fund_key = h.fund_key
            GROUP BY 1, 2
        )
        SELECT p.quarter, p.holding_id, p.accession, p.report_date, p.fund_name, p.issuer_name,
               p.issuer_title, p.cusip, p.isin, p.country, p.currency_code, p.coupon_type,
               p.annualized_rate_pct,
               round(p.margin_pct, 2) AS margin_pct, p.maturity_date, p.months_to_maturity,
               p.fair_value_level, p.value_usd, p.confidence, array_to_string(p.rules, ' ') AS rules,
               COALESCE(h.n_other_funds, 0) AS n_other_funds, h.dedicated_holders,
               NULL::VARCHAR AS judgement, NULL::VARCHAR AS judged_why
        FROM picked p LEFT JOIN held h USING (quarter, holding_id)
        ORDER BY p.issuer_name, p.issuer_title, p.quarter, p.holding_id
        """,
        {"quarter": quarter},
    ).df()


def judged_precision(path: Path) -> dict | None:
    """Precision from a judged sample: judgement is 'catbond', 'not', or 'unsure' (bounds both ways)."""
    if not path.is_file():
        return None
    df = pd.read_csv(path)
    j = df["judgement"].fillna("").str.strip().str.lower()
    good, bad, unsure = int((j == "catbond").sum()), int((j == "not").sum()), int((j == "unsure").sum())
    judged = good + bad + unsure
    return {
        "rows": len(df),
        "judged": judged,
        "catbond": good,
        "not": bad,
        "unsure": unsure,
        "precision_low": good / judged if judged else float("nan"),
        "precision_high": (good + unsure) / judged if judged else float("nan"),
    }


def judged_by_confidence(path: Path) -> pd.DataFrame | None:
    if not path.is_file():
        return None
    df = pd.read_csv(path)
    return df.groupby(["confidence", "judgement"]).size().unstack(fill_value=0).reset_index()


def _latest_reports(con: duckdb.DuckDBPyConnection, quarter: str) -> None:
    """``_latest_report``: each fund's latest current report date among a zip quarter's filings, with its
    net assets. A zip can hold two reports of one fund (a late filing beside the next one); market totals
    use the later one, so a fund's holdings are not added across report dates."""
    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _latest_report AS
        SELECT fund_key, report_date, MAX(net_assets_usd) AS net_assets_usd  -- parts share net assets
        FROM stg_filing
        WHERE quarter = ? AND status = 'current'
        GROUP BY fund_key, report_date
        QUALIFY report_date = MAX(report_date) OVER (PARTITION BY fund_key)
        """,
        [quarter],
    )


def market_view(con: duckdb.DuckDBPyConnection, quarter: str, top: int = 25) -> pd.DataFrame:
    """Funds holding flagged bonds in a quarter's filings, each at its latest report date in the quarter:
    value, count, share of net assets."""
    _latest_reports(con, quarter)
    return con.execute(
        f"""
        SELECT f.series_name AS fund, s.fund_key, CAST(l.report_date AS VARCHAR) AS report_date,
               COUNT(*) AS bonds, ROUND(SUM(s.value_usd) / 1e6, 1) AS catbond_usd_m,
               ROUND(SUM(s.value_usd) / ANY_VALUE(l.net_assets_usd) * 100, 1) AS pct_net_assets
        FROM mart_screen s
        JOIN _latest_report l USING (fund_key, report_date)
        JOIN stg_fund f USING (fund_key)
        WHERE s.quarter = ? AND s.flag
        GROUP BY 1, 2, 3 ORDER BY catbond_usd_m DESC, s.fund_key LIMIT {int(top)}
        """,
        [quarter],
    ).df()


def top_issuers(con: duckdb.DuckDBPyConnection, quarter: str, top: int = 20) -> pd.DataFrame:
    """Flagged holdings grouped by issuer, the name normalised so "POLESTAR RE LTD" = "Polestar Re Ltd.",
    each fund at its latest report date in the quarter."""
    _latest_reports(con, quarter)
    return con.execute(
        f"""
        WITH n AS (
            SELECT trim(regexp_replace(regexp_replace(lower(issuer_name), '[^a-z0-9 ]', ' ', 'g'),
                   '\\b(ltd|limited|dac|designated activity company|pte|plc)\\b|\\s+', ' ', 'g')) AS issuer,
                   s.* FROM mart_screen s JOIN _latest_report l USING (fund_key, report_date)
            WHERE s.quarter = ? AND s.flag
        )
        SELECT issuer, COUNT(*) AS holdings, COUNT(DISTINCT fund_key) AS funds,
               ROUND(SUM(value_usd) / 1e6, 1) AS usd_m,
               COUNT(*) FILTER (WHERE r4_known) AS known_to_stone_ridge
        FROM n GROUP BY 1 ORDER BY usd_m DESC LIMIT {int(top)}
        """,
        [quarter],
    ).df()


def market_totals(con: duckdb.DuckDBPyConnection, quarter: str) -> tuple[int, int, float]:
    """Flagged holdings (with R4), funds and $ billion in a zip quarter, each fund at its latest report."""
    _latest_reports(con, quarter)
    n, funds, usd = con.execute(
        """SELECT COUNT(*), COUNT(DISTINCT s.fund_key), ROUND(COALESCE(SUM(s.value_usd), 0) / 1e9, 2)
           FROM mart_screen s JOIN _latest_report l USING (fund_key, report_date)
           WHERE s.quarter = ? AND s.flag""",
        [quarter],
    ).fetchone()
    return n, funds, usd


def write_report(
    con: duckdb.DuckDBPyConnection, scores: list[ReportScore], quarter: str, out_dir: Path
) -> Path:
    from catbond.pipeline import md_table

    out_dir.mkdir(parents=True, exist_ok=True)
    totals = con.execute(
        """SELECT COUNT(*) FILTER (WHERE flag_rules), COUNT(*) FILTER (WHERE flag_rules AND r4_known),
                  COUNT(*) FILTER (WHERE flag_rules AND confidence = 'high'),
                  COUNT(*) FILTER (WHERE flag_rules AND confidence = 'medium')
           FROM mart_screen WHERE quarter = ?""",
        [quarter],
    ).fetchone()
    market = market_totals(con, quarter)
    lines = [
        f"# Cat bond screener report: {quarter} (screener v{SCREENER_VERSION})",
        "",
        "Rules: METHODOLOGY.md §11.4. Recall uses the rules only (R1–R3, R5–R7); R4 (identifiers "
        "already known from Stone Ridge) would make it circular, and R7 never counts Stone Ridge's own "
        "funds as cat bond funds. Recall is in-sample: the rules were set after reading misses on "
        "these same reports, so it shows fit, not performance on unseen reports.",
        "",
        "## Recall and precision on the answer key (Stone Ridge, every report in the warehouse)",
        "",
    ]
    rec = pd.DataFrame(
        [
            {
                "report": s.report_date,
                "cat bonds": s.answer_key_bonds,
                "found": s.found_by_rules,
                "recall": f"{s.recall:.1%}",
                "recall by value": f"{s.recall_usd:.1%}",
                "flagged Stone Ridge rows": s.flagged_by_rules,
                "precision": f"{s.precision:.1%}",
            }
            for s in scores
        ]
    )
    lines += [md_table(rec) if len(rec) else "_No v1 warehouse: nothing to score._", ""]
    misses = pd.concat([s.misses.assign(report=s.report_date) for s in scores]) if scores else pd.DataFrame()
    if len(misses):
        cols = ["report", "issuer_title", "coupon_type", "annualized_rate_pct", "margin_pct", "rules"]
        lines += ["Missed cat bonds:", "", md_table(misses[cols].round(2)), ""]
    false_hits = (
        pd.concat([s.false_hits.assign(report=s.report_date) for s in scores]) if scores else pd.DataFrame()
    )
    if len(false_hits):
        lines += ["Flagged Stone Ridge rows that are not cat bonds:", "", md_table(false_hits), ""]
    lines += [
        f"## {quarter} filings, all funds",
        "",
        f"Flagged by the rules in this zip's filings: {totals[0]:,} holdings ({totals[2]:,} high, "
        f"{totals[3]:,} medium confidence), of which {totals[1]:,} carry an identifier Stone Ridge "
        f"already files as event-linked. Market, with R4, each fund at its latest report date in the "
        f"zip: {market[0]:,} holdings in {market[1]:,} funds, ${market[2]:,} billion (report dates "
        f"differ between funds: METHODOLOGY.md §11).",
        "",
    ]
    sample_file = sample_path()
    judged = judged_precision(sample_file)
    if judged:
        precision = f"{judged['precision_low']:.0%}"
        if judged["unsure"]:
            precision += f"–{judged['precision_high']:.0%} (unsure counted as wrong / right)"
        lines += [
            f"**Precision sample** (`{sample_file.name}`): {judged['rows']} random rule-flagged "
            f"holdings outside Stone Ridge whose identifier is not already known, drawn from every "
            f"period. Judged (proxy precision: most verdicts are made by script from evidence that "
            f"overlaps the rules, METHODOLOGY.md §11.4): "
            f"{judged['catbond']} cat bonds, {judged['not']} not, {judged['unsure']} unsure → precision "
            f"{precision}.",
            "",
            md_table(judged_by_confidence(sample_file)),
            "",
        ]
        sample = pd.read_csv(sample_file)
        doubtful = sample[sample.judgement.isin(["not", "unsure"])]
        if len(doubtful):
            cols = ["issuer_title", "fund_name", "coupon_type", "confidence", "judgement", "judged_why"]
            lines += ["False or doubtful hits in the sample, and why:", "", md_table(doubtful[cols]), ""]
    else:
        lines += [f"_No judged precision sample for screener v{SCREENER_VERSION} yet._", ""]
    lines += [
        "### Funds holding flagged bonds (largest 25 by value, each at its latest report date in the zip)",
        "",
        md_table(market_view(con, quarter)),
        "",
    ]
    lines += ["### Issuers flagged (largest 20 by value)", "", md_table(top_issuers(con, quarter)), ""]
    path = out_dir / f"screener_report_{quarter}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
