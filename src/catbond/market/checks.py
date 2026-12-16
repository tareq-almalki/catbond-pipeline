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
| 12 | Stone Ridge: staged holdings match v1's XML side, and no v1 XML filing is missing | critical |
| 13 | marts (when built): every flagged holding in exactly one mart row, values tie, keys unique | critical |
| 14 | marts cover every staged quarter; a bond linked to 2+ v1 bonds; price gaps > 25 pts; prices
       over 200 (unit-quoted holdings) | warning |
| 14b | R7 leaves out the same funds by Stone Ridge's registrant CIKs as by its name | warning |
| 15 | periods complete or partial; how holdings were matched to bonds; identifier detail | info |
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config
from catbond.market import screen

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


# ---- marts ---------------------------------------------------------------------------------------
MARK_GAP_POINTS = 25.0  # same bond, same report date: price gaps between funds above this get a look
UNIT_PRICE_PCT = 200.0  # price_pct above this: a balance in units, not principal (see check_marts)
MATURITY_GAP_DAYS = 366  # one bond key reported with maturities further apart than this


def _has_table(con, name: str) -> bool:
    sql = "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = ?"
    return bool(_rows(con, sql, [name])[0][0])


def check_marts(con) -> list[MarketCheck]:
    """Checks on the marts, when ``market-marts`` has built them (none otherwise)."""
    if not _has_table(con, "mart_catbond_holding"):
        return []
    out: list[MarketCheck] = []
    n_flag, usd_flag = _rows(con, "SELECT COUNT(*), COALESCE(SUM(value_usd), 0) FROM mart_screen WHERE flag")[
        0
    ]
    n_lots, usd_mart, n_rows = _rows(
        con,
        "SELECT COALESCE(SUM(n_lots), 0), COALESCE(SUM(value_usd), 0), COUNT(*) FROM mart_catbond_holding",
    )[0]
    unmapped = _rows(
        con,
        "SELECT COUNT(*) FROM mart_screen s ANTI JOIN mart_holding_bond b USING (quarter, holding_id) "
        "WHERE s.flag",
    )[0][0]
    dupes = _rows(
        con,
        "SELECT COUNT(*) FROM (SELECT 1 FROM mart_catbond_holding "
        "GROUP BY fund_key, report_date, bond_key HAVING COUNT(*) > 1)",
    )[0][0]
    tol = 0.01 * max(n_rows, 1)  # each mart row's value is rounded to the cent
    out.append(
        MarketCheck(
            "marts_tie_to_screener",
            "critical",
            n_lots == n_flag and abs(usd_mart - usd_flag) <= tol and unmapped == 0 and dupes == 0,
            f"{n_flag:,} flagged holdings (${usd_flag / 1e9:,.3f}bn) → {n_rows:,} fund × report × bond rows "
            f"holding {n_lots:,} lots (${usd_mart / 1e9:,.3f}bn; gap ${usd_mart - usd_flag:,.2f}); "
            f"{unmapped:,} flagged holdings without a bond key; {dupes:,} duplicate keys. Rebuild with "
            f"market-screen then market-marts if this fails after a re-stage.",
        )
    )
    staged = {r[0] for r in _rows(con, "SELECT DISTINCT quarter FROM stg_holding_all")}
    screened = {r[0] for r in _rows(con, "SELECT DISTINCT quarter FROM mart_screen")}
    missing = sorted(staged - screened)
    out.append(
        MarketCheck(
            "marts_cover_staged_quarters",
            "warning",
            not missing,
            f"every staged quarter ({len(staged)}) is screened"
            if not missing
            else f"staged but not screened (run market-screen, market-marts): {_list(missing)}",
        )
    )
    two_v1 = _rows(
        con,
        """
        WITH b AS (
            SELECT DISTINCT h.bond_key, s.cusip, s.isin
            FROM mart_holding_bond h JOIN mart_screen s USING (quarter, holding_id)
        )
        SELECT b.bond_key, list_sort(list_distinct(LIST(v.bond_id)))
        FROM b JOIN ref_v1_bond v ON v.bond_id = b.bond_key OR v.cusip = b.cusip OR v.isin = b.isin
        GROUP BY b.bond_key HAVING COUNT(DISTINCT v.bond_id) > 1 ORDER BY 1
        """,
    )
    out.append(
        MarketCheck(
            "bond_identity_conflicts",
            "warning",
            not two_v1,
            "no bond links identifiers of two different v1 bonds"
            if not two_v1
            else f"{len(two_v1)} bonds link identifiers of 2+ v1 bonds: "
            + _list(f"{b}: {ids}" for b, ids in two_v1),
        )
    )
    multi = _rows(con, "SELECT COUNT(*) FROM mart_bond WHERE len(cusips) > 1 OR len(isins) > 1")[0][0]
    ignored = _rows(
        con,
        "SELECT COUNT(*), COUNT(DISTINCT bond_key) FROM mart_holding_bond WHERE ignored_id IS NOT NULL",
    )[0]
    spread = _rows(
        con,
        f"""
        SELECT COUNT(*) FROM (
            SELECT bond_key FROM mart_catbond_holding GROUP BY bond_key
            HAVING date_diff('day', MIN(maturity_date), MAX(maturity_date)) > {MATURITY_GAP_DAYS})
        """,
    )[0][0]
    out.append(
        MarketCheck(
            "bond_identity_detail",
            "info",
            True,
            f"{multi:,} bonds reported under 2+ CUSIP-field values or ISINs (internal IDs in the CUSIP "
            f"field, Reg S and 144A numbers, all linked through a shared identifier); {ignored[0]:,} "
            f"holdings ({ignored[1]:,} bonds) whose US/CA ISIN contradicted their CUSIP, matched by the "
            f"one whose check digit holds (the CUSIP when both do); {spread:,} bonds reported with "
            f"maturities more than {MATURITY_GAP_DAYS} days apart "
            "(scheduled versus final or extended maturity)",
        )
    )
    gaps = _rows(
        con,
        f"""
        SELECT bond_key, report_date, COUNT(*) AS funds, MIN(price_pct), MAX(price_pct)
        FROM mart_catbond_holding
        WHERE price_pct IS NOT NULL
        GROUP BY bond_key, report_date
        HAVING COUNT(*) > 1 AND MAX(price_pct) - MIN(price_pct) > {MARK_GAP_POINTS}
        ORDER BY MAX(price_pct) - MIN(price_pct) DESC
        """,
    )
    pairs = _rows(
        con,
        "SELECT COUNT(*) FROM (SELECT 1 FROM mart_catbond_holding WHERE price_pct IS NOT NULL "
        "GROUP BY bond_key, report_date HAVING COUNT(*) > 1)",
    )[0][0]
    out.append(
        MarketCheck(
            "cross_fund_price_gaps",
            "warning",
            not gaps,
            f"{len(gaps):,} of {pairs:,} bond × report dates held by 2+ funds have prices more than "
            f"{MARK_GAP_POINTS:g} points apart: "
            + _list(f"{b} {d}: {n} funds {lo:.1f}–{hi:.1f}" for b, d, n, lo, hi in gaps),
        )
    )
    out.append(check_unit_priced(con))
    periods = _rows(con, "SELECT period, complete FROM mart_period ORDER BY period")
    done = [p for p, c in periods if c]
    partial = [p for p, c in periods if not c]
    out.append(
        MarketCheck(
            "mart_periods",
            "info",
            True,
            f"{len(done)} complete periods ({done[0] if done else '-'}–{done[-1] if done else '-'}); "
            f"partial: {_list(partial)}",
        )
    )
    methods = _rows(
        con,
        "SELECT id_method, COUNT(*), SUM(value_usd) FROM mart_catbond_holding GROUP BY 1 ORDER BY 2 DESC",
    )
    double = _rows(
        con,
        "SELECT COUNT(*) FROM (SELECT DISTINCT fund_key, period FROM mart_catbond_holding "
        "WHERE NOT latest_in_period)",
    )[0][0]
    out.append(
        MarketCheck(
            "bond_matching",
            "info",
            True,
            "; ".join(f"{m}: {n:,} rows (${v / 1e6:,.0f}m)" for m, n, v in methods)
            + f"; {double:,} fund × periods with an earlier report in the same period "
            "(left out of period totals)",
        )
    )
    return out


def check_unit_priced(con) -> MarketCheck:
    """Mart rows whose price is over UNIT_PRICE_PCT: the fund reports the balance as principal (``PA``)
    but it is a count of units or notes (Sector Re V's series notes were near 19,157 until screener v4), so
    ``price_pct`` (value ÷ balance) means nothing there. Listed, not changed."""
    rows = _rows(
        con,
        f"""
        SELECT bond_key, ANY_VALUE(issuer_title), COUNT(*), MIN(price_pct), MAX(price_pct)
        FROM mart_catbond_holding WHERE price_pct > {UNIT_PRICE_PCT}
        GROUP BY bond_key ORDER BY MAX(price_pct) DESC, bond_key
        """,
    )
    n = sum(r[2] for r in rows)
    return MarketCheck(
        "unit_priced_holdings",
        "warning",
        not rows,
        f"no mart row is priced over {UNIT_PRICE_PCT:g}"
        if not rows
        else f"{n:,} mart rows ({len(rows)} bonds) priced over {UNIT_PRICE_PCT:g}, a balance in units "
        "rather than principal, so price_pct is not a price there: "
        + _list(f"{b} {t}: {k} rows {lo:,.0f}–{hi:,.0f}" for b, t, k, lo, hi in rows),
    )


def check_answer_key_exclusion(con) -> list[MarketCheck]:
    """R7 leaves Stone Ridge's funds out by name (``screen.ANSWER_KEY_MANAGER``). Among funds named for cat
    bonds, those left out by name must be exactly those of Stone Ridge's registrant CIKs
    (``screen.ANSWER_KEY_MANAGER_CIKS``) before the rule can switch to the CIKs without changing results."""
    if not _has_table(con, "stg_fund"):
        return []
    rows = _rows(
        con,
        """
        SELECT * FROM (
            SELECT fund_key, cik, series_name,
                   COALESCE(regexp_matches(series_name, $manager), FALSE) AS by_name,
                   COALESCE(list_contains($ciks, cik), FALSE) AS by_cik
            FROM stg_fund WHERE regexp_matches(series_name, $dedicated)
        ) WHERE by_name OR by_cik ORDER BY fund_key
        """,
        {
            "dedicated": screen.DEDICATED_FUND,
            "manager": screen.ANSWER_KEY_MANAGER,
            "ciks": list(screen.ANSWER_KEY_MANAGER_CIKS),
        },
    )
    differ = [r for r in rows if r[3] != r[4]]
    return [
        MarketCheck(
            "r7_answer_key_exclusion",
            "warning",
            not differ,
            (
                f"the {len(rows)} Stone Ridge funds named for cat bonds are the same by name and by CIK "
                f"({', '.join(screen.ANSWER_KEY_MANAGER_CIKS)}): "
                + _list(f"{k} {n}" for k, _, n, _, _ in rows)
            )
            if not differ
            else "R7's Stone Ridge exclusion differs by name and by CIK: "
            + _list(
                f"{k} (CIK {c}) {n}: {'name only' if by_name else 'CIK only'}"
                for k, c, n, by_name, _ in differ
            ),
        )
    ]


# ---- tie to v1 -----------------------------------------------------------------------------------
def _sql_str(value: str) -> str:
    """A SQL string literal (single quotes doubled), for statements that take no parameters (ATTACH)."""
    return "'" + value.replace("'", "''") + "'"


V1_TIE_SQL = f"""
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
-- Bulk values per identifier, so a security held in two lots is one value (no double counting).
by_cusip AS (SELECT accession, cusip, SUM(value_usd) AS v FROM b WHERE cusip IS NOT NULL GROUP BY ALL),
by_isin AS (SELECT accession, isin, SUM(value_usd) AS v FROM b WHERE isin IS NOT NULL GROUP BY ALL),
-- CUSIPs that Stone Ridge's rows, in any filing, report with exactly one ISIN. Some filings drop a bond's
-- CUSIP (000000000) but keep its ISIN, while v1 keys the bond by the CUSIP it saw elsewhere.
link AS (
    SELECT cusip, MIN(isin) AS isin FROM b WHERE cusip IS NOT NULL AND isin IS NOT NULL
    GROUP BY cusip HAVING COUNT(DISTINCT isin) = 1
),
-- v1 row → bulk value, by the first that matches: v1's CUSIP; v1's ISIN; v1's bond_id as a CUSIP or as an
-- ISIN (v1's bond_id is the CUSIP, else the ISIN); the one ISIN linked to v1's bond_id.
m AS (
    SELECT v.accession, v.xml_value_usd,
           CASE WHEN c.cusip IS NOT NULL THEN 'cusip:' || c.cusip
                WHEN i.isin IS NOT NULL THEN 'isin:' || i.isin
                WHEN k.cusip IS NOT NULL THEN 'cusip:' || k.cusip
                WHEN j.isin IS NOT NULL THEN 'isin:' || j.isin
                WHEN l.isin IS NOT NULL THEN 'isin:' || l.isin END AS match_key,
           COALESCE(c.v, i.v, k.v, j.v, l.v) AS bulk_value
    FROM v1.v_catbond_holdings v
    JOIN acc USING (accession)
    LEFT JOIN by_cusip c ON c.accession = v.accession AND c.cusip = v.cusip
    LEFT JOIN by_isin i ON c.cusip IS NULL AND i.accession = v.accession AND i.isin = v.isin
    LEFT JOIN by_cusip k ON c.cusip IS NULL AND i.isin IS NULL AND k.accession = v.accession
         AND k.cusip = v.bond_id
    LEFT JOIN by_isin j ON c.cusip IS NULL AND i.isin IS NULL AND k.cusip IS NULL
         AND j.accession = v.accession AND j.isin = v.bond_id
    LEFT JOIN link ON link.cusip = v.bond_id
    LEFT JOIN by_isin l ON c.cusip IS NULL AND i.isin IS NULL AND k.cusip IS NULL AND j.isin IS NULL
         AND l.accession = v.accession AND l.isin = link.isin
),
-- v1 rows that matched the same bulk identifier (v1 keeps lots as bond_id, bond_id~2, ...) are summed.
cb AS (
    SELECT accession, match_key, SUM(xml_value_usd) AS v1_value, ANY_VALUE(bulk_value) AS bulk_value
    FROM m WHERE match_key IS NOT NULL AND xml_value_usd IS NOT NULL GROUP BY ALL
)
SELECT t.accession, t.n_bulk, t.n_v1, t.v_bulk, t.v_v1,
       (SELECT COUNT(*) FROM m WHERE m.accession = t.accession AND m.xml_value_usd IS NOT NULL),
       (SELECT COUNT(*) FROM m WHERE m.accession = t.accession AND m.xml_value_usd IS NOT NULL
          AND m.match_key IS NULL),
       (SELECT COUNT(*) FROM cb WHERE cb.accession = t.accession
          AND ABS(cb.bulk_value - cb.v1_value) > {V1_VALUE_TOL_USD}),
       (SELECT COUNT(*) FROM m WHERE m.accession = t.accession AND m.xml_value_usd IS NULL)
FROM tot t ORDER BY 1
"""

# v1 accessions with an XML side that were filed in a quarter the market warehouse has loaded, but
# have no current holdings there: absent from the bulk data, or present with another status.
V1_MISSING_SQL = f"""
WITH x AS (
    SELECT DISTINCT accession FROM v1.holdings WHERE xml_value_usd IS NOT NULL
    UNION
    SELECT DISTINCT accession FROM v1.reconcile_issues WHERE issue = 'xml_unmatched'
),
f AS (
    SELECT x.accession, fl.filed_date,
           CAST(year(fl.filed_date) AS VARCHAR) || 'q' || CAST(quarter(fl.filed_date) AS VARCHAR) AS quarter
    FROM x JOIN v1.filings fl USING (accession)
)
SELECT f.accession, f.filed_date, f.quarter, s.status
FROM f
LEFT JOIN stg_filing s ON s.accession = f.accession
WHERE f.quarter IN (SELECT quarter FROM market_load_log)
  AND f.accession NOT IN (SELECT accession FROM stg_holding WHERE cik = '{V1_CIK}')
ORDER BY 1
"""


def check_v1_tie(con, v1_path: Path | None = None) -> list[MarketCheck]:
    """Stone Ridge's staged holdings against the v1 warehouse, which parsed the same filings' XML.

    The bulk data is the N-PORT XML, so it is compared with v1's XML side only: holdings that carry an
    XML value plus the XML holdings v1 logs as ``xml_unmatched`` (no row in the printed schedule, such as
    a money-market fund). Per shared accession: holding count, total value, and each v1 cat bond with an
    XML value found in the bulk rows (CUSIP, else ISIN, else v1's bond_id as a CUSIP or ISIN, else the one
    ISIN that Stone Ridge's rows report with that bond_id as CUSIP in other filings) within $1, values
    summed per identifier on both sides. Cat bonds that v1 knows only from the printed schedule have no
    XML value and cannot be in the bulk data; they are counted in the detail, not failed. A v1 XML
    accession filed in a quarter that is loaded but missing from the bulk data's current holdings fails.
    """
    v1_path = Path(v1_path or config.WAREHOUSE_PATH)
    if not v1_path.is_file():
        return [MarketCheck("v1_stone_ridge_tie", "info", True, f"no v1 warehouse at {v1_path}; skipped")]
    con.execute(f"ATTACH {_sql_str(v1_path.as_posix())} AS v1 (READ_ONLY)")
    try:
        rows = _rows(con, V1_TIE_SQL)
        missing_acc = _rows(con, V1_MISSING_SQL)
    finally:
        con.execute("DETACH v1")
    out = [
        MarketCheck(
            "v1_stone_ridge_tie",
            "critical",
            False,
            f"{acc}: v1 parsed its XML (filed {filed}, quarter {q} is loaded) but "
            + (f"the bulk data has it as {status}" if status else "it is not in the bulk data"),
            q,
        )
        for acc, filed, q, status in missing_acc
    ]
    for acc, n_b, n_v, v_b, v_v, n_cb, missing, off, schedule_only in rows:
        ok = n_b == n_v and abs((v_b or 0) - (v_v or 0)) <= V1_VALUE_TOL_USD and missing == 0 and off == 0
        out.append(
            MarketCheck(
                "v1_stone_ridge_tie",
                "critical",
                ok,
                f"{acc}: {n_b} holdings vs v1 {n_v} (XML side); ${v_b or 0:,.0f} vs ${v_v or 0:,.0f}; "
                f"{n_cb} v1 cat bonds in the XML, {missing} not found, "
                f"{off} identifiers off by > ${V1_VALUE_TOL_USD:,.0f}; "
                f"{schedule_only} only in the printed schedule (not expected in bulk)",
            )
        )
    if not out:
        return [
            MarketCheck(
                "v1_stone_ridge_tie",
                "info",
                True,
                "no v1 XML accession filed in a loaded quarter, so nothing to compare",
            )
        ]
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
    check_marts,
    check_answer_key_exclusion,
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
