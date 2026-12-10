"""Command-line entry point: ``python -m catbond.pipeline <stage>``.

Stages run in order: ingest → load (parse + reconcile + warehouse) → enrich → dq → analytics → export →
report → sync. ``all`` runs every stage; ``sync`` is a no-op unless DATABASE_URL is set.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date

import pandas as pd

from catbond import config

log = logging.getLogger("catbond")

MANIFEST = config.COVERAGE_DIR / "manifest.json"
COVERAGE_CSV = config.COVERAGE_DIR / "coverage.csv"


# ---- ingest ---------------------------------------------------------------------------------------
def ingest() -> int:
    from catbond.edgar import discover
    from catbond.edgar.client import EdgarClient

    client = EdgarClient()
    filings = discover.list_filings(client)
    periods = discover.select_period_sources(client, filings)
    discover.download_period_documents(client, periods)

    config.COVERAGE_DIR.mkdir(parents=True, exist_ok=True)
    cov = discover.coverage_frame(periods)
    cov.to_csv(COVERAGE_CSV, index=False)
    manifest = {
        "cik": config.CIK,
        "generated_on": date.today().isoformat(),
        "filings": [discover.filing_to_dict(f) for f in filings],
        "periods": [
            {
                "period_date": ps.period_date.isoformat(),
                "xml": _doc_entry(ps.xml_filing, ps.xml_doc),
                "html": _doc_entry(ps.html_filing, ps.html_doc, ps.html_source),
                "html_fallbacks": [_doc_entry(f, d) for f, d in ps.html_fallbacks],
                "superseded": ps.superseded,
            }
            for ps in periods
        ],
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    log.info("EDGAR requests this run: %d", client.requests_made)
    print(cov[["period_date", "xml_accession", "has_xml", "html_source", "has_html", "is_amendment"]])
    print(f"\n{len(cov)} periods; {int(cov.has_xml.sum())} with XML, {int(cov.has_html.sum())} with HTML.")
    print(f"Coverage table: {COVERAGE_CSV}")
    return 0


def _doc_entry(filing, doc, source=None) -> dict | None:
    if filing is None or doc is None:
        return None
    entry = {
        "accession": filing.accession,
        "form_type": filing.form_type,
        "filed_date": filing.filed_date.isoformat(),
        "period_date": filing.period_date.isoformat(),
        "doc": doc,
        "url": filing.folder_url + doc,
    }
    if source:
        entry["source"] = source
    return entry


def md_table(df: pd.DataFrame) -> str:
    """Minimal GitHub-flavoured markdown table (avoids a tabulate dependency)."""
    head = "| " + " | ".join(map(str, df.columns)) + " |"
    sep = "|" + "---|" * len(df.columns)
    body = [
        "| " + " | ".join("" if pd.isna(v) else str(v) for v in row) + " |"
        for row in df.itertuples(index=False)
    ]
    return "\n".join([head, sep, *body])


def load_manifest() -> dict:
    if not MANIFEST.is_file():
        raise SystemExit("No manifest yet: run `python -m catbond.pipeline ingest` first.")
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


# ---- parse ----------------------------------------------------------------------------------------
PARSE_SUMMARY = config.COVERAGE_DIR / "parse_summary.csv"


def parse() -> int:
    """Parse + reconcile every period and write a per-period summary (no warehouse writes)."""
    from catbond.parse.run import parse_all, summary_frame

    summary = summary_frame(parse_all(load_manifest()))
    summary.to_csv(PARSE_SUMMARY, index=False)
    cols = [
        "period_date",
        "html_source",
        "elb_rows",
        "elb_value_parsed",
        "elb_value_reported",
        "elb_match_rate",
    ]
    print(summary[cols].to_string(index=False))
    gap = (summary.elb_value_parsed - summary.elb_value_reported).abs().max()
    print(f"\nMax |parsed - reported| event-linked total across periods: ${gap:,.0f}")
    print(f"Min event-linked reconcile match rate: {summary.elb_match_rate.min():.1%}")
    print(f"Parse summary: {PARSE_SUMMARY}")
    return 0


# ---- load + dq ------------------------------------------------------------------------------------
def load() -> int:
    """Parse + reconcile every period and upsert the warehouse."""
    from catbond.db import load as db
    from catbond.parse.run import parse_all, summary_frame

    manifest = load_manifest()
    parses = parse_all(manifest)
    summary_frame(parses).to_csv(PARSE_SUMMARY, index=False)
    frames = db.build_frames(parses, manifest)
    with db.connect() as con:
        counts = db.load_frames(con, frames)
    for table, n in counts.items():
        print(f"{table:18s} {n:6d} rows")
    print(f"Warehouse: {config.WAREHOUSE_PATH}")
    return 0


def dq() -> int:
    """Run the data-quality checks; exit 1 if any critical check fails."""
    from catbond.db import load as db
    from catbond.quality import checks

    with db.connect() as con:
        db.create_views(con)
        results = checks.run_checks(con)
    summary = checks.summarize(results)
    print(summary.to_string(index=False))
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    detail = pd.DataFrame([r.__dict__ for r in results])
    detail.to_csv(config.OUTPUT_DIR / "dq_results.csv", index=False)
    (config.OUTPUT_DIR / "dq_summary.md").write_text(
        "# Data-quality summary\n\n" + md_table(summary) + "\n", encoding="utf-8"
    )
    failed = checks.critical_failures(results)
    for r in failed:
        print(f"CRITICAL FAIL {r.check_name} {r.period_date or ''}: {r.detail}")
    print(f"\n{len(results)} checks, {len(failed)} critical failures.")
    return 1 if failed else 0


# ---- enrich ---------------------------------------------------------------------------------------
def enrich() -> int:
    """Load data/reference/deal_metadata.csv, match it to bonds, report coverage, refresh the worklist."""
    from catbond.db import load as db
    from catbond.enrich import metadata

    with db.connect() as con:
        db.create_views(con)
        stats = metadata.load_metadata(con)
        cov = metadata.coverage(con)
        work = metadata.build_worklist(con)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cov.to_csv(config.OUTPUT_DIR / "metadata_coverage.csv", index=False)
    work.to_csv(metadata.WORKLIST_CSV, index=False)
    print(stats)
    print(cov.tail(6).round(1).to_string(index=False))
    print(f"Worklist ({len(work)} rows, unmatched first by value): {metadata.WORKLIST_CSV}")
    return 0


# ---- analytics ------------------------------------------------------------------------------------
def analytics() -> int:
    """Exposure, Hurricane Ian event study, scenarios, optimizer -> res_* tables and output/analytics."""
    from catbond.analytics.run import ANALYTICS_DIR, run_all
    from catbond.db import load as db

    with db.connect() as con:
        db.create_views(con)
        h = run_all(con)
    ian = h["ian"]
    print(f"Latest period {h['latest_period']}")
    dv, pct, tr = (
        ian["constant_set_d_value_usd"],
        ian["constant_set_d_value_pct_nav"],
        ian["treated_d_value_usd"],
    )
    print(
        f"Ian (constant holdings {ian['constant_set_n']} bonds): {dv / 1e6:,.1f}m = {pct:.2f}% of NAV; "
        f"US wind/multiperil {tr / 1e6:,.1f}m"
    )
    for sc in h["scenarios"]:
        print(
            f"Scenario {sc['scenario']:40s} loss {sc['loss_usd'] / 1e6:7.1f}m = {sc['loss_pct_nav']:.2f}% NAV"
        )
    for m in h["optimizer"]:
        if "optimal_excess_return_pct" in m:
            print(
                f"Optimizer {m['model']:40s} excess return {m['actual_excess_return_pct']:.2f}% -> "
                f"{m['optimal_excess_return_pct']:.2f}%, "
                f"CVaR99 {m['actual_cvar_pct']:.1f}% -> {m['optimal_cvar_pct']:.1f}%"
            )
    print(f"Result tables: {ANALYTICS_DIR}")
    return 0


# ---- export / report ------------------------------------------------------------------------------
def export() -> int:
    """Dashboard snapshot (app/snapshot/*.parquet) and Tableau extracts (output/tableau/*.csv)."""
    from catbond.db import load as db
    from catbond.report import export as ex

    with db.connect() as con:
        db.create_views(con)
        meta = ex.write_snapshot(con)
        paths = ex.write_tableau(con)
    print(f"Snapshot: {ex.SNAPSHOT_DIR} ({len(meta['tables'])} tables, latest {meta['latest_period']})")
    print("Tableau extracts: " + ", ".join(p.name for p in paths))
    return 0


def report() -> int:
    """HTML snapshot report for the latest period (output/report/cat_bond_book_monitor.html)."""
    from catbond.report.build_report import build_report

    path = build_report()
    print(f"Report: {path}")
    return 0


def sync() -> int:
    """Copy the warehouse to Postgres when DATABASE_URL is set (optional; skipped otherwise)."""
    from catbond.db import load as db
    from catbond.db.sync import SCHEMA, sync_postgres

    url = config.database_url()
    if not url:
        print("DATABASE_URL not set: skipping the Postgres sync.")
        return 0
    with db.connect() as con:
        db.create_views(con)
        counts = sync_postgres(con, url)
    print(f"Synced {len(counts)} tables to Postgres schema {SCHEMA!r} ({sum(counts.values()):,} rows).")
    return 0


# ---- CLI ------------------------------------------------------------------------------------------
STAGES = {
    "ingest": ingest,
    "load": load,
    "enrich": enrich,
    "dq": dq,
    "analytics": analytics,
    "export": export,
    "report": report,
    "sync": sync,
}
EXTRA = {"parse": parse}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="catbond.pipeline", description=__doc__)
    parser.add_argument("stage", choices=[*STAGES, *EXTRA, "all"])
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    stages = list(STAGES) if args.stage == "all" else [args.stage]
    for name in stages:
        log.info("== stage: %s", name)
        code = {**STAGES, **EXTRA}[name]()
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
