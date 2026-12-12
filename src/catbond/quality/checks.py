"""Data-quality checks on the warehouse. Results go to ``dq_results``; critical failures exit nonzero.

| # | check | severity |
|---|---|---|
| 1 | holdings sum within $10,000 of the schedule's TOTAL INVESTMENTS | critical |
| 1b | event-linked holdings sum within $10 of TOTAL EVENT LINKED BONDS | critical |
| 2 | no duplicate (accession, bond_id) | critical |
| 3 | every event-linked bond has region and peril | critical |
| 4 | price_pct within [0, 125]; prices < 80 listed as impaired | warning / info |
| 5 | coupon parse rate ≥ 98% of event-linked bonds | warning |
| 6 | reconcile match rate ≥ 95% of event-linked bonds (periods with XML), unmatched listed | warning |
| 7 | no missing quarter-end between the first and last period | warning |
| 8 | bonds held past scheduled maturity listed | info |
| 9 | deal-metadata coverage by fair value, latest period | info |
| 10 | event-linked value in the N-PORT XML within 2% of the schedule's (independent source) | warning |
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

import duckdb
import pandas as pd

TI_TOL_USD = 10_000.0  # observed gaps are rounding (< $1k); 2% would hide a $30m+ parsing error
ELB_TOL_USD = 10.0
PRICE_MAX = 125.0  # observed maximum 114.85 (Integrity Re III 2025-1 D, 2025-10-31)
XML_TOL = 0.02  # observed: within 0.3%, except 2020-01-31 at -1.3% (trade-date timing)
IMPAIRED_BELOW = 80.0
COUPON_MIN_RATE = 0.98
MATCH_MIN_RATE = 0.95
QUARTER_MONTHS = (1, 4, 7, 10)


@dataclass
class CheckResult:
    check_name: str
    severity: str
    passed: bool
    detail: str
    period_date: date | None = None
    accession: str | None = None


def _df(con: duckdb.DuckDBPyConnection, sql: str) -> pd.DataFrame:
    return con.execute(sql).df()


def _list(items, n: int = 8) -> str:
    items = list(items)
    more = f" (+{len(items) - n} more)" if len(items) > n else ""
    return "; ".join(str(i) for i in items[:n]) + more


def check_total_investments(con) -> list[CheckResult]:
    df = _df(
        con,
        """
        SELECT p.period_date, p.accession, p.total_investments_usd AS reported,
               SUM(h.fair_value_usd) AS parsed
        FROM periods p JOIN holdings h ON h.period_date = p.period_date AND h.accession = p.accession
        GROUP BY ALL ORDER BY 1
        """,
    )
    out = []
    for r in df.itertuples():
        gap = (r.parsed - r.reported) / r.reported if r.reported else float("nan")
        out.append(
            CheckResult(
                "total_investments_tie",
                "critical",
                bool(abs(r.parsed - r.reported) <= TI_TOL_USD),
                f"parsed {r.parsed:,.0f} vs reported {r.reported:,.0f} ({gap:+.4%})",
                r.period_date,
                r.accession,
            )
        )
    return out


def check_elb_total(con) -> list[CheckResult]:
    df = _df(
        con,
        """
        SELECT p.period_date, p.accession, p.elb_value_reported_usd AS reported,
               COALESCE(SUM(v.fair_value_usd), 0) AS parsed
        FROM periods p LEFT JOIN v_catbond_holdings v ON v.period_date = p.period_date
        GROUP BY ALL ORDER BY 1
        """,
    )
    return [
        CheckResult(
            "elb_section_total_tie",
            "critical",
            r.reported is not None and abs(r.parsed - r.reported) <= ELB_TOL_USD,
            f"parsed {r.parsed:,.0f} vs reported {r.reported:,.0f}",
            r.period_date,
            r.accession,
        )
        for r in df.itertuples()
    ]


def check_duplicates(con) -> list[CheckResult]:
    dup = _df(
        con,
        "SELECT accession, bond_id, COUNT(*) n FROM holdings GROUP BY 1, 2 HAVING COUNT(*) > 1",
    )
    staged = _df(
        con, "SELECT period_date, raw_text, detail FROM reconcile_issues WHERE issue = 'duplicate_bond_id'"
    )
    detail = f"{len(dup)} duplicate keys in holdings; {len(staged)} rows needed a ~n suffix"
    if len(staged):
        detail += ": " + _list(f"{r.period_date} {r.detail} {r.raw_text[:50]}" for r in staged.itertuples())
    return [CheckResult("no_duplicate_holdings", "critical", dup.empty and staged.empty, detail)]


def check_classified(con) -> list[CheckResult]:
    df = _df(
        con,
        """
        SELECT period_date, COUNT(*) n,
               COUNT(CASE WHEN region IS NULL OR peril IS NULL THEN 1 END) AS missing
        FROM v_catbond_holdings GROUP BY 1 ORDER BY 1
        """,
    )
    return [
        CheckResult(
            "elb_region_peril_present",
            "critical",
            r.missing == 0,
            f"{r.missing} of {r.n} event-linked bonds lack region or peril",
            r.period_date,
        )
        for r in df.itertuples()
    ]


def check_prices(con) -> list[CheckResult]:
    out = []
    bad = _df(
        con,
        f"""
        SELECT period_date, description, price_pct FROM v_catbond_holdings
        WHERE price_pct < 0 OR price_pct > {PRICE_MAX} ORDER BY 1
        """,
    )
    out.append(
        CheckResult(
            "price_in_range",
            "warning",
            bad.empty,
            f"{len(bad)} outliers"
            + (": " + _list(f"{r.period_date} {r.description} {r.price_pct:.1f}" for r in bad.itertuples()))
            if len(bad)
            else f"all event-linked prices within [0, {PRICE_MAX:.0f}]",
        )
    )
    imp = _df(
        con,
        f"""
        SELECT period_date, COUNT(*) n, SUM(fair_value_usd) fv,
               STRING_AGG(description || ' ' || CAST(ROUND(price_pct, 1) AS VARCHAR), '; '
                          ORDER BY price_pct) AS names
        FROM v_catbond_holdings WHERE price_pct < {IMPAIRED_BELOW} GROUP BY 1 ORDER BY 1
        """,
    )
    for r in imp.itertuples():
        out.append(
            CheckResult(
                "impaired_below_80",
                "info",
                True,
                f"{r.n} impaired (value {r.fv:,.0f}): {r.names[:400]}",
                r.period_date,
            )
        )
    return out


def check_coupon_rate(con) -> list[CheckResult]:
    df = _df(
        con,
        """
        SELECT period_date, AVG(CASE WHEN coupon_parsed THEN 1.0 ELSE 0.0 END) AS rate, COUNT(*) n
        FROM v_catbond_holdings GROUP BY 1 ORDER BY 1
        """,
    )
    return [
        CheckResult(
            "coupon_parse_rate", "warning", r.rate >= COUPON_MIN_RATE, f"{r.rate:.1%} of {r.n}", r.period_date
        )
        for r in df.itertuples()
    ]


def check_match_rate(con) -> list[CheckResult]:
    df = _df(
        con,
        """
        SELECT v.period_date,
               AVG(CASE WHEN v.match_method NOT IN ('html_only') THEN 1.0 ELSE 0.0 END) AS rate,
               COUNT(*) n,
               STRING_AGG(CASE WHEN v.match_method = 'html_only' THEN v.description END, '; ') AS unmatched
        FROM v_catbond_holdings v JOIN periods p ON p.period_date = v.period_date
        WHERE p.xml_accession IS NOT NULL
        GROUP BY 1 ORDER BY 1
        """,
    )
    return [
        CheckResult(
            "reconcile_match_rate",
            "warning",
            r.rate >= MATCH_MIN_RATE,
            f"{r.rate:.1%} of {r.n}"
            + (f"; unmatched: {r.unmatched[:300]}" if isinstance(r.unmatched, str) else ""),
            r.period_date,
        )
        for r in df.itertuples()
    ]


def expected_quarter_ends(first: date, last: date) -> list[date]:
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        if m in QUARTER_MONTHS:
            nxt = date(y + (m == 12), m % 12 + 1, 1)
            out.append(date.fromordinal(nxt.toordinal() - 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def check_continuity(con) -> list[CheckResult]:
    got = [r[0] for r in con.execute("SELECT period_date FROM periods ORDER BY 1").fetchall()]
    if not got:
        return [CheckResult("period_continuity", "warning", False, "no periods loaded")]
    missing = sorted(set(expected_quarter_ends(got[0], got[-1])) - set(got))
    return [
        CheckResult(
            "period_continuity",
            "warning",
            not missing,
            f"{len(got)} periods {got[0]} → {got[-1]}; missing: {', '.join(map(str, missing)) or 'none'}",
        )
    ]


def check_past_maturity(con) -> list[CheckResult]:
    df = _df(
        con,
        """
        SELECT period_date, COUNT(*) n, SUM(fair_value_usd) fv,
               STRING_AGG(description || ' (mat ' || CAST(maturity_date AS VARCHAR) || ', px '
                          || COALESCE(CAST(ROUND(price_pct, 1) AS VARCHAR), 'n/a') || ')', '; ') AS names
        FROM v_catbond_holdings WHERE maturity_date < period_date GROUP BY 1 ORDER BY 1
        """,
    )
    return [
        CheckResult(
            "held_past_maturity",
            "info",
            True,
            f"{r.n} bonds, value {r.fv:,.0f}: {r.names[:400]}",
            r.period_date,
        )
        for r in df.itertuples()
    ]


def check_metadata_coverage(con) -> list[CheckResult]:
    r = con.execute(
        """
        SELECT period_date, metadata_coverage_pct FROM v_book_summary
        WHERE period_date = (SELECT MAX(period_date) FROM periods)
        """
    ).fetchone()
    if r is None:
        return []
    return [CheckResult("metadata_coverage_latest", "info", True, f"{r[1]:.1f}% of fair value", r[0])]


def check_value_agreement(con) -> list[CheckResult]:
    """The section-total tie compares the parser with the same document's printed total; this one compares the
    schedule with the separately filed N-PORT XML, so it can catch an error both schedule numbers share."""
    df = _df(
        con,
        """
        SELECT p.period_date,
               SUM(v.fair_value_usd) FILTER (WHERE v.xml_value_usd IS NOT NULL) AS schedule_usd,
               SUM(v.xml_value_usd) AS xml_usd,
               (SELECT COUNT(*) FROM reconcile_issues i
                 WHERE i.period_date = p.period_date AND i.issue = 'value_mismatch') AS n_bonds
        FROM periods p JOIN v_catbond_holdings v ON v.period_date = p.period_date
        WHERE p.xml_accession IS NOT NULL GROUP BY 1 ORDER BY 1
        """,
    )
    out = []
    for r in df.itertuples():
        gap = (r.xml_usd - r.schedule_usd) / r.schedule_usd if r.schedule_usd else float("nan")
        out.append(
            CheckResult(
                "xml_value_agreement",
                "warning",
                bool(abs(gap) <= XML_TOL),
                f"XML {r.xml_usd:,.0f} vs schedule {r.schedule_usd:,.0f} ({gap:+.2%}); "
                f"{r.n_bonds} bonds differ >1% and >$10k",
                r.period_date,
            )
        )
    return out


ALL_CHECKS = [
    check_total_investments,
    check_elb_total,
    check_duplicates,
    check_classified,
    check_prices,
    check_coupon_rate,
    check_match_rate,
    check_continuity,
    check_past_maturity,
    check_metadata_coverage,
    check_value_agreement,
]


def run_checks(con: duckdb.DuckDBPyConnection) -> list[CheckResult]:
    results: list[CheckResult] = []
    for check in ALL_CHECKS:
        results.extend(check(con))
    run_at = datetime.now(UTC).replace(tzinfo=None)
    df = pd.DataFrame(
        [
            {
                "run_at": run_at,
                "check_name": r.check_name,
                "severity": r.severity,
                "accession": r.accession,
                "period_date": r.period_date,
                "passed": r.passed,
                "detail": r.detail,
            }
            for r in results
        ]
    )
    con.register("_dq", df)
    con.execute(
        "INSERT INTO dq_results (run_at, check_name, severity, accession, period_date, passed, detail) "
        "SELECT run_at, check_name, severity, accession, period_date, passed, detail FROM _dq"
    )
    con.unregister("_dq")
    return results


def summarize(results: list[CheckResult]) -> pd.DataFrame:
    df = pd.DataFrame([r.__dict__ for r in results])
    return (
        df.groupby(["check_name", "severity"])
        .agg(checks=("passed", "size"), failed=("passed", lambda s: int((~s).sum())))
        .reset_index()
        .sort_values(["severity", "check_name"])
    )


def critical_failures(results: list[CheckResult]) -> list[CheckResult]:
    return [r for r in results if r.severity == "critical" and not r.passed]
