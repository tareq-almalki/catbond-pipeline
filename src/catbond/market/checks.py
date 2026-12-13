"""Data-quality checks on the market warehouse (raw + staging). Critical failures exit nonzero.

| # | check | severity |
|---|---|---|
| 1 | rows loaded equal the data rows in each file | critical |
| 2 | every documented column was present in the file | warning |
| 3 | typed fields parse where present; every filing has a filing date | critical / warning |
| 3b | every loaded quarter is staged, from its latest load, with the current staging SQL | critical |
| 4 | no duplicate (quarter, holding_id) in staged holdings | critical |
| 5 | every raw holding belongs to a filing in the same quarter | critical |
| 6 | every filing has a fund key and a report date | critical |
| 7 | each accession appears in one quarter only | warning |
| 8 | same-day filings either share no holding or mostly the same ones | warning |
| 8b | a resubmission is only decided between filings from the same filer agent | warning |
| 9 | at most one ISIN and one debt row per holding | warning |
| 10 | holdings total within 0.5×–2× of net assets for ≥ 95% of current filings | warning |
| 11 | amendments, resubmissions, multi-part reports, filings without holdings | info |
| 12 | Stone Ridge: staged holdings match the v1 warehouse for every shared accession | critical |
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config

log = logging.getLogger(__name__)

NAV_RATIO_LOW, NAV_RATIO_HIGH = 0.5, 2.0  # observed 2026q3: p5 0.80, median 1.00, p95 1.15
NAV_RATIO_MIN_SHARE = 0.95
V1_VALUE_TOL_USD = 1.0
V1_CIK = config.CIK

RESULTS_DDL = """
CREATE TABLE IF NOT EXISTS market_dq_results (
    run_at TIMESTAMP, check_name VARCHAR, severity VARCHAR, quarter VARCHAR, passed BOOLEAN, detail VARCHAR
)
"""


@dataclass
class MarketCheck:
    check_name: str
    severity: str
    passed: bool
    detail: str
    quarter: str | None = None


def _rows(con, sql: str, params=None) -> list[tuple]:
    return con.execute(sql, params or []).fetchall()


def _list(items, n: int = 6) -> str:
    items = list(items)
    more = f" (+{len(items) - n} more)" if len(items) > n else ""
    return "; ".join(str(i) for i in items[:n]) + more


# ---- raw -----------------------------------------------------------------------------------------
def check_row_counts(con) -> list[MarketCheck]:
    rows = _rows(con, "SELECT quarter, table_name, rows_loaded, file_rows FROM market_load_log ORDER BY 1, 2")
    out = []
    for quarter, table, loaded, file_rows in rows:
        out.append(
            MarketCheck(
                f"raw_rows_match_file:{table}",
                "critical",
                loaded == file_rows,
                f"{loaded:,} loaded, {file_rows:,} in the file",
                quarter,
            )
        )
    return out


def check_missing_columns(con) -> list[MarketCheck]:
    rows = _rows(
        con,
        "SELECT quarter, table_name, missing_columns FROM market_load_log WHERE missing_columns IS NOT NULL",
    )
    return [
        MarketCheck(
            "raw_columns_present",
            "warning",
            not rows,
            _list(f"{q} {t}: {m}" for q, t, m in rows) or "all documented columns present",
        )
    ]


# ---- typing --------------------------------------------------------------------------------------
# (name, severity, SQL counting raw values that are present but did not parse)
TYPED_FIELDS = [
    # A filing date is required, not just parseable: without one a filing cannot be versioned.
    ("filing_date", "critical",
     "SELECT quarter, COUNT(*) FROM raw_submission WHERE sub_type IN ('NPORT-P', 'NPORT-P/A') "
     "AND nport_date(filing_date) IS NULL GROUP BY 1"),
    ("report_date", "critical",
     "SELECT quarter, COUNT(*) FROM raw_submission WHERE report_date IS NOT NULL "
     "AND nport_date(report_date) IS NULL GROUP BY 1"),
    ("holding_id", "critical",
     "SELECT quarter, COUNT(*) FROM raw_fund_reported_holding WHERE TRY_CAST(holding_id AS BIGINT) IS NULL "
     "GROUP BY 1"),
    ("holding_value_usd", "critical",
     "SELECT quarter, COUNT(*) FROM raw_fund_reported_holding WHERE nport_text(currency_value) IS NOT NULL "
     "AND nport_num(currency_value) IS NULL GROUP BY 1"),
    ("net_assets", "critical",
     "SELECT quarter, COUNT(*) FROM raw_fund_reported_info WHERE nport_text(net_assets) IS NOT NULL "
     "AND nport_num(net_assets) IS NULL GROUP BY 1"),
    ("balance", "warning",
     "SELECT quarter, COUNT(*) FROM raw_fund_reported_holding WHERE nport_text(balance) IS NOT NULL "
     "AND nport_num(balance) IS NULL GROUP BY 1"),
    ("pct_nav", "warning",
     "SELECT quarter, COUNT(*) FROM raw_fund_reported_holding WHERE nport_text(percentage) IS NOT NULL "
     "AND nport_num(percentage) IS NULL GROUP BY 1"),
    ("maturity_date", "warning",
     "SELECT quarter, COUNT(*) FROM raw_debt_security WHERE nport_text(maturity_date) IS NOT NULL "
     "AND nport_date(maturity_date) IS NULL GROUP BY 1"),
    ("annualized_rate", "warning",
     "SELECT quarter, COUNT(*) FROM raw_debt_security WHERE nport_text(annualized_rate) IS NOT NULL "
     "AND nport_num(annualized_rate) IS NULL GROUP BY 1"),
]  # fmt: skip


def check_typed_fields(con) -> list[MarketCheck]:
    quarters = [q for (q,) in _rows(con, "SELECT DISTINCT quarter FROM market_load_log ORDER BY 1")]
    out = []
    for name, severity, sql in TYPED_FIELDS:
        bad = dict(_rows(con, sql))
        for q in quarters:
            n = bad.get(q, 0)
            what = "missing or did not parse" if name == "filing_date" else "did not parse"
            out.append(MarketCheck(f"typed:{name}", severity, n == 0, f"{n:,} values {what}", q))
    return out


def check_staged(con) -> list[MarketCheck]:
    """Every loaded quarter is staged, from its latest load, with the current staging SQL."""
    from catbond.market import stage

    rows = _rows(
        con,
        """
        SELECT l.quarter, s.quarter IS NULL, s.raw_loaded_at IS DISTINCT FROM l.loaded_at,
               s.stage_sql_sha256 IS DISTINCT FROM ?
        FROM (SELECT quarter, MAX(loaded_at) AS loaded_at FROM market_load_log GROUP BY 1) l
        LEFT JOIN market_stage_log s USING (quarter)
        ORDER BY 1
        """,
        [stage.sql_hash()],
    )
    return [
        MarketCheck(
            "quarter_staged",
            "critical",
            not (missing or stale_raw or stale_sql),
            "not staged"
            if missing
            else "staged from an older load"
            if stale_raw
            else "staged with older staging SQL"
            if stale_sql
            else "staged from its latest load",
            q,
        )
        for q, missing, stale_raw, stale_sql in rows
    ]


# ---- keys ----------------------------------------------------------------------------------------
def check_holding_key(con) -> list[MarketCheck]:
    n = _rows(
        con,
        "SELECT COUNT(*) FROM (SELECT quarter, holding_id FROM stg_holding GROUP BY ALL HAVING COUNT(*) > 1)",
    )[0][0]
    return [MarketCheck("unique_holding_key", "critical", n == 0, f"{n:,} duplicate (quarter, holding_id)")]


def check_orphan_holdings(con) -> list[MarketCheck]:
    rows = _rows(
        con,
        """
        SELECT h.quarter, COUNT(*) FROM raw_fund_reported_holding h
        ANTI JOIN raw_submission s ON s.quarter = h.quarter AND s.accession_number = h.accession_number
        GROUP BY 1
        """,
    )
    return [
        MarketCheck(
            "holdings_have_filing",
            "critical",
            not rows,
            _list(f"{q}: {n:,} holdings without a submission" for q, n in rows) or "all holdings matched",
        )
    ]


def check_filing_keys(con) -> list[MarketCheck]:
    n = _rows(con, "SELECT COUNT(*) FROM stg_filing WHERE fund_key IS NULL OR report_date IS NULL")[0][0]
    return [MarketCheck("filing_has_fund_and_date", "critical", n == 0, f"{n:,} filings missing either")]


def check_accession_once(con) -> list[MarketCheck]:
    rows = _rows(
        con,
        "SELECT accession, STRING_AGG(quarter, ',') FROM stg_filing "
        "GROUP BY 1 HAVING COUNT(DISTINCT quarter) > 1",
    )
    return [
        MarketCheck(
            "accession_in_one_quarter",
            "warning",
            not rows,
            _list(f"{a} in {q}" for a, q in rows) or "every accession in one quarter",
        )
    ]


def check_same_day_overlap(con) -> list[MarketCheck]:
    rows = _rows(
        con,
        """
        SELECT o.fund_key, o.report_date, o.accession_a, o.accession_b, o.share_a,
               o.shared_keys / NULLIF(o.n_keys_b, 0), f.status
        FROM stg_same_day_overlap o JOIN stg_filing f ON f.accession = o.accession_a
        WHERE (o.share_a > 0 AND o.share_a < 0.9)
           OR (o.shared_keys > 0 AND o.shared_keys < 0.9 * o.n_keys_b)
        ORDER BY 1, 2
        """,
    )
    agents = _rows(
        con,
        """
        SELECT o.fund_key, o.report_date, o.accession_a, o.accession_b
        FROM stg_same_day_overlap o JOIN stg_filing f ON f.accession = o.accession_a
        WHERE f.status = 'resubmitted' AND NOT o.same_filer_agent AND o.share_a >= 0.5
        ORDER BY 1, 2
        """,
    )
    return [
        MarketCheck(
            "same_day_filings_clear_cut",
            "warning",
            not rows,
            _list(
                f"{f} {d} {a}/{b}: {sa:.0%} of {a} in {b}, {sb:.0%} of {b} in {a}; {a} treated as {st}"
                for f, d, a, b, sa, sb, st in rows
            )
            or "same-day filings share either nothing or ≥ 90% of each one's holdings",
        ),
        MarketCheck(
            "resubmission_order_known",
            "warning",
            not agents,
            _list(
                f"{f} {d}: {a} dropped for {b}, filed by different agents (order by number is a guess)"
                for f, d, a, b in agents
            )
            or "every resubmission was decided between filings from the same filer agent",
        ),
    ]


def check_one_isin_one_debt_row(con) -> list[MarketCheck]:
    multi_isin = _rows(con, "SELECT COUNT(*) FROM stg_identifier WHERE n_isin > 1")[0][0]
    multi_debt = _rows(
        con,
        "SELECT COUNT(*) FROM (SELECT quarter, holding_id FROM raw_debt_security "
        "GROUP BY ALL HAVING COUNT(*) > 1)",
    )[0][0]
    return [
        MarketCheck(
            "one_isin_and_debt_row_per_holding",
            "warning",
            multi_isin == 0 and multi_debt == 0,
            f"{multi_isin:,} holdings with 2+ ISINs (lowest kept); "
            f"{multi_debt:,} with 2+ debt rows (first kept)",
        )
    ]


# ---- totals --------------------------------------------------------------------------------------
def check_holdings_vs_net_assets(con) -> list[MarketCheck]:
    rows = _rows(
        con,
        f"""
        WITH r AS (
            SELECT f.quarter, f.fund_key, f.report_date, SUM(h.value_usd) / MAX(f.net_assets_usd) AS ratio
            FROM stg_filing f JOIN stg_holding h USING (quarter, accession)
            WHERE f.status = 'current' AND f.net_assets_usd > 0
            GROUP BY ALL
        )
        SELECT quarter, COUNT(*), AVG((ratio BETWEEN {NAV_RATIO_LOW} AND {NAV_RATIO_HIGH})::INT),
               MEDIAN(ratio)
        FROM r GROUP BY 1 ORDER BY 1
        """,
    )
    return [
        MarketCheck(
            "holdings_total_near_net_assets",
            "warning",
            share >= NAV_RATIO_MIN_SHARE,
            f"{share:.1%} of {n:,} fund reports within {NAV_RATIO_LOW}–{NAV_RATIO_HIGH}× net assets "
            f"(median {median:.3f}×)",
            q,
        )
        for q, n, share, median in rows
    ]


def check_versions(con) -> list[MarketCheck]:
    rows = _rows(
        con,
        """
        WITH f AS (SELECT * FROM stg_filing),
        h AS (SELECT quarter, accession_number AS accession, COUNT(*) AS n
              FROM raw_fund_reported_holding GROUP BY ALL)
        SELECT f.quarter,
               COUNT(*) FILTER (WHERE f.is_amendment),
               COUNT(*) FILTER (WHERE f.status = 'superseded'),
               COUNT(*) FILTER (WHERE f.status = 'resubmitted'),
               COUNT(*) FILTER (WHERE f.status = 'undated'),
               COALESCE(SUM(h.n) FILTER (WHERE f.status <> 'current'), 0),
               COUNT(DISTINCT (f.fund_key, f.report_date))
                   FILTER (WHERE f.status = 'current' AND f.n_parts > 1),
               COUNT(*) FILTER (WHERE f.status = 'current' AND h.n IS NULL)
        FROM f LEFT JOIN h USING (quarter, accession)
        GROUP BY 1 ORDER BY 1
        """,
    )
    nt = dict(
        _rows(con, "SELECT quarter, COUNT(*) FROM raw_submission WHERE sub_type = 'NT NPORT-P' GROUP BY 1")
    )
    return [
        MarketCheck(
            "filing_versions",
            "info",
            True,
            f"amendments: {amend:,}; dropped: {sup:,} superseded filings, {resub:,} resubmissions and "
            f"{undated:,} without a filing date ({rows_dropped:,} holding rows); multi-part reports: "
            f"{parts:,}; current filings without holdings: {empty:,}; "
            f"late-filing notices (NT NPORT-P) skipped: {nt.get(q, 0):,}",
            q,
        )
        for q, amend, sup, resub, undated, rows_dropped, parts, empty in rows
    ]


# ---- tie to v1 -----------------------------------------------------------------------------------
def check_v1_tie(con, v1_path: Path | None = None) -> list[MarketCheck]:
    """Stone Ridge's staged holdings against the v1 warehouse, which parsed the same filings' XML.

    The bulk data is the N-PORT XML, so it is compared with v1's XML side only: holdings that carry an
    XML value plus the XML holdings v1 logs as ``xml_unmatched`` (no row in the printed schedule, such as
    a money-market fund). Cat bonds that v1 knows only from the printed schedule have no XML value and
    cannot be in the bulk data; they are counted in the detail, not failed.
    """
    v1_path = Path(v1_path or config.WAREHOUSE_PATH)
    if not v1_path.is_file():
        return [MarketCheck("v1_stone_ridge_tie", "info", True, f"no v1 warehouse at {v1_path}; skipped")]
    con.execute(f"ATTACH '{v1_path.as_posix()}' AS v1 (READ_ONLY)")
    try:
        rows = _rows(
            con,
            f"""
            WITH b AS (SELECT * FROM stg_holding WHERE cik = '{V1_CIK}'),
            v1_xml AS (
                SELECT accession, xml_value_usd AS value_usd FROM v1.holdings WHERE xml_value_usd IS NOT NULL
                UNION ALL
                SELECT accession, TRY_CAST(json_extract_string(detail, '$.value_usd') AS DOUBLE)
                FROM v1.reconcile_issues WHERE issue = 'xml_unmatched'
            ),
            acc AS (SELECT DISTINCT accession FROM b WHERE accession IN (SELECT accession FROM v1_xml)),
            tot AS (
                SELECT a.accession,
                       (SELECT COUNT(*) FROM b WHERE b.accession = a.accession) AS n_bulk,
                       (SELECT SUM(value_usd) FROM b WHERE b.accession = a.accession) AS v_bulk,
                       (SELECT COUNT(*) FROM v1_xml x WHERE x.accession = a.accession) AS n_v1,
                       (SELECT SUM(value_usd) FROM v1_xml x WHERE x.accession = a.accession) AS v_v1
                FROM acc a
            ),
            cb AS (
                SELECT v.accession, v.bond_id, v.xml_value_usd,
                       COALESCE(bc.value_usd, bi.value_usd, bk.value_usd) AS bulk_value
                FROM v1.v_catbond_holdings v
                JOIN acc USING (accession)
                LEFT JOIN b bc ON bc.accession = v.accession AND bc.cusip = v.cusip
                LEFT JOIN b bi ON bc.cusip IS NULL AND bi.accession = v.accession AND bi.isin = v.isin
                LEFT JOIN b bk ON bc.cusip IS NULL AND bi.isin IS NULL AND bk.accession = v.accession
                     AND bk.cusip = v.bond_id
            )
            SELECT t.accession, t.n_bulk, t.n_v1, t.v_bulk, t.v_v1,
                   (SELECT COUNT(*) FROM cb WHERE cb.accession = t.accession
                      AND cb.xml_value_usd IS NOT NULL),
                   (SELECT COUNT(*) FROM cb WHERE cb.accession = t.accession AND cb.xml_value_usd IS NOT NULL
                      AND cb.bulk_value IS NULL),
                   (SELECT COUNT(*) FROM cb WHERE cb.accession = t.accession
                      AND ABS(cb.bulk_value - cb.xml_value_usd) > {V1_VALUE_TOL_USD}),
                   (SELECT COUNT(*) FROM cb WHERE cb.accession = t.accession AND cb.xml_value_usd IS NULL)
            FROM tot t ORDER BY 1
            """,
        )
    finally:
        con.execute("DETACH v1")
    if not rows:
        return [
            MarketCheck("v1_stone_ridge_tie", "info", True, "no Stone Ridge accession in both warehouses")
        ]
    out = []
    for acc, n_b, n_v, v_b, v_v, n_cb, missing, off, schedule_only in rows:
        ok = n_b == n_v and abs((v_b or 0) - (v_v or 0)) <= V1_VALUE_TOL_USD and missing == 0 and off == 0
        out.append(
            MarketCheck(
                "v1_stone_ridge_tie",
                "critical",
                ok,
                f"{acc}: {n_b} holdings vs v1 {n_v} (XML side); ${v_b:,.0f} vs ${v_v:,.0f}; "
                f"{n_cb} v1 cat bonds in the XML, {missing} not found, "
                f"{off} off by > ${V1_VALUE_TOL_USD:,.0f}; "
                f"{schedule_only} only in the printed schedule (not expected in bulk)",
            )
        )
    return out


ALL_CHECKS = [
    check_row_counts,
    check_missing_columns,
    check_typed_fields,
    check_staged,
    check_holding_key,
    check_orphan_holdings,
    check_filing_keys,
    check_accession_once,
    check_same_day_overlap,
    check_one_isin_one_debt_row,
    check_holdings_vs_net_assets,
    check_versions,
    check_v1_tie,
]


def run_checks(con: duckdb.DuckDBPyConnection, v1_path: Path | None = None) -> list[MarketCheck]:
    results: list[MarketCheck] = []
    for check in ALL_CHECKS:
        results.extend(check(con, v1_path) if check is check_v1_tie else check(con))
    con.execute(RESULTS_DDL)
    run_at = datetime.now(UTC).replace(tzinfo=None)
    df = pd.DataFrame([{"run_at": run_at, **r.__dict__} for r in results])
    con.register("_dq", df)
    con.execute(
        "INSERT INTO market_dq_results SELECT run_at, check_name, severity, quarter, passed, detail FROM _dq"
    )
    con.unregister("_dq")
    return results


def summarize(results: list[MarketCheck]) -> pd.DataFrame:
    df = pd.DataFrame([r.__dict__ for r in results])
    return (
        df.groupby(["check_name", "severity"])
        .agg(checks=("passed", "size"), failed=("passed", lambda s: int((~s).sum())))
        .reset_index()
        .sort_values(["severity", "check_name"])
    )


def critical_failures(results: list[MarketCheck]) -> list[MarketCheck]:
    return [r for r in results if r.severity == "critical" and not r.passed]
