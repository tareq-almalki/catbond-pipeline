"""Command-line entry point: ``python -m catbond.pipeline <stage>``.

Stages run in order: ingest → load (parse + reconcile + warehouse) → enrich → dq → analytics → export →
report → sync. ``all`` runs every stage; ``sync`` is a no-op unless DATABASE_URL is set.

Market (all funds, SEC N-PORT data sets; not part of ``all``): ``market-download --quarter 2026q3`` is the
only step that uses the network. ``market`` rebuilds the market warehouse from cached zips:
market-load → market-stage → market-screen → market-marts → market-dq (load and stage skip quarters that
are already done; ``--full`` redoes them). ``market-verify`` re-hashes the cached zips (after moving them,
set CATBOND_BULK_DIR to their new folder). ``market-screen`` flags cat bonds in every fund's holdings and
scores the rules against Stone Ridge (v1 warehouse); ``--sample`` also draws a precision sample to judge.
``market-marts`` builds the cat bond, bond, fund and period marts, exports them to data/market/ and
writes the coverage and who-holds tables to output/market/.

``market-analytics`` (Phase 13) reads data/market/ and writes mark dispersion, the market-wide Ian study, fund
flows and an alerts digest to data/market/analytics/ and output/market/analytics/.

``site`` (Phase 12) builds the static cat bond directory into site/ from data/market/ and checks its links.

``fund <series ID | CIK | ticker> [--xml-dir DIR]`` writes one fund's v1 result tables from data/market/
(no warehouse needed) to output/funds/<fund_key>/ and app/snapshot/funds/<fund_key>/; ticker lookup is
SEC's mutual fund list, through the EDGAR client.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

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


# ---- market (all funds, SEC N-PORT data sets) -----------------------------------------------------
def market_download(quarters: list[str], all_quarters: bool) -> int:
    """The only market step that uses the network: fetch quarterly zips into data/cache/bulk/."""
    from catbond.edgar.client import EdgarClient
    from catbond.market import ingest

    client = EdgarClient()
    if all_quarters:
        quarters = ingest.available_quarters(client)
    if not quarters:
        raise SystemExit(
            "Name the quarters to download (--quarter 2026q3, repeatable) or pass --all-quarters."
        )
    for q in quarters:
        meta = ingest.download_quarter(client, q)
        print(f"{q}: {meta['bytes']:,} bytes, sha256 {meta['sha256']}")
    log.info("EDGAR requests this run: %d", client.requests_made)
    return 0


def market_verify() -> int:
    """Re-hash every cached zip against its download record (run after copying the folder elsewhere)."""
    from catbond.market import ingest

    results = ingest.verify_cache()
    for name, ok, detail in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}")
    bad = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(bad)} of {len(results)} files verified in {config.BULK_DIR}")
    return 1 if bad or not results else 0


def market_load(quarters: list[str], full: bool = False) -> int:
    """Raw layer from cached zips only (no network). Default: every cached quarter not loaded yet (or
    loaded from a different zip); ``full`` reloads them all. One process per quarter."""
    from catbond.market import ingest

    quarters = quarters or ingest.cached_quarters()
    if not quarters:
        raise SystemExit(f"No quarterly zips in {config.BULK_DIR}; run market-download first.")
    loaded = ingest.load_quarters_isolated(quarters, full=full)
    skipped = len(quarters) - len(loaded)
    print(f"Loaded {len(loaded)} quarter(s); {skipped} already loaded from the same zip.")
    print(f"Market warehouse: {config.MARKET_WAREHOUSE_PATH}")
    return 0


def market_stage(full: bool = False) -> int:
    from catbond.market import ingest, stage

    counts = stage.build_staging_isolated(full=full)  # one process per quarter: keeps quarters fast
    with ingest.connect() as con:
        status = stage.filing_status_counts(con)
    for t, n in counts.items():
        print(f"{t:22s} {n:12,d} rows")
    for q, s, n in status:
        print(f"{q} {s:12s} {n:8,d} filings")
    return 0


def market_dq() -> int:
    from catbond.market import checks, ingest

    with ingest.connect() as con:
        results = checks.run_checks(con)
    summary = checks.summarize(results)
    print(summary.to_string(index=False))
    out = config.MARKET_OUTPUT_DIR
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame([r.__dict__ for r in results]).to_csv(out / "dq_results.csv", index=False)
    detail = pd.DataFrame([r.__dict__ for r in results])[
        ["check_name", "severity", "quarter", "passed", "detail"]
    ]
    (out / "dq_summary.md").write_text(
        "# Market data-quality summary\n\n"
        + md_table(summary)
        + "\n\n## Detail\n\n"
        + md_table(detail)
        + "\n",
        encoding="utf-8",
    )
    for r in results:
        if r.severity in ("info", "warning") or not r.passed:
            flag = "ok " if r.passed else "FAIL"
            print(f"{flag} {r.severity:8s} {r.check_name} {r.quarter or ''}: {r.detail}")
    failed = checks.critical_failures(results)
    print(f"\n{len(results)} checks, {len(failed)} critical failures. Detail: {out / 'dq_summary.md'}")
    return 1 if failed else 0


def market_screen(quarter: str | None, draw_sample: bool) -> int:
    """Rebuild the screener over every staged quarter, score it against Stone Ridge, write the report."""
    from catbond.market import ingest, screen

    with ingest.connect() as con:
        counts = screen.build_screen(con)
        scores = screen.evaluate(con)
        quarter = quarter or con.execute("SELECT MAX(quarter) FROM mart_screen").fetchone()[0]
        path = screen.write_report(con, scores, quarter, config.MARKET_OUTPUT_DIR)
        if draw_sample:  # from every period (v3 on)
            name = f"screener_sample_{screen.SAMPLE_SCOPE}_v{screen.SCREENER_VERSION}.csv"
            out = config.MARKET_OUTPUT_DIR / name
            screen.sample_for_review(con).to_csv(out, index=False)
            print(f"Sample to judge: {out} (judged copy goes to {screen.sample_path()})")
    print(counts)
    for s in scores:
        print(
            f"{s.report_date}: recall {s.recall:.1%} ({s.found_by_rules}/{s.answer_key_bonds}), "
            f"by value {s.recall_usd:.1%}; precision on Stone Ridge rows {s.precision:.1%}"
        )
    print(f"Report: {path}")
    return 0


def market_marts() -> int:
    """Cat bond holdings, bonds, funds and periods from the screener's flags; parquet and tables."""
    from catbond.market import ingest, marts

    with ingest.connect() as con:
        counts = marts.build_marts(con)
        sizes = marts.export_marts(con)
        path = marts.write_outputs(con)
    for t, n in counts.items():
        print(f"{t:22s} {n:10,d} rows")
    for t, b in sizes.items():
        print(f"{marts.EXPORT_DIR / (t + '.parquet')}: {b / 1e6:.2f} MB")
    print(f"Report: {path}")
    return 0


def fund(target: str | None, xml_dir: str | None) -> int:
    """One fund's v1 result tables from the market marts (data/market/), optionally with its own XML files."""
    from catbond.market import fund as fund_mod

    if not target:
        print("fund: name a fund: a series ID (S000039565), a CIK (1616037) or a ticker")
        return 2
    try:
        found = fund_mod.resolve(target)
    except LookupError as e:
        print(f"fund: {e}")
        return 2
    result = fund_mod.run_fund(found, xml_dir=Path(xml_dir) if xml_dir else None)
    paths = fund_mod.write_fund(result)
    book = result.tables["book_summary"]
    last = book.iloc[-1]
    print(
        f"{found.name} ({found.fund_key}): {len(book)} reports with cat bonds, {result.meta['first_period']} "
        f"to {result.meta['latest_period']}"
    )
    print(
        f"latest: {int(last.n_bonds)} bonds, ${last.catbond_value_usd / 1e6:,.1f}m, "
        f"{last.catbond_pct_nav:.1f}% of net assets"
    )
    ian = result.meta.get("ian")
    if ian:
        print(
            f"Ian ({ian['pre_date']} -> {ian['post_date']}): {ian['constant_set_n']} bonds held at both, "
            f"{ian['constant_set_d_value_pct_nav']:+.2f}% of net assets"
        )
    else:
        print("Ian: no reports either side of landfall with a bond held at both")
    for rec in result.meta["xml_reports"]:
        print(f"XML {rec['file']}: {rec['report_date']} " + ("used" if rec["used"] else rec["reason"]))
    if found.fund_key == fund_mod.V1_FUND_KEY and config.WAREHOUSE_PATH.is_file():
        cmp = fund_mod.compare_with_v1(result)["book"]
        cmp.to_csv(paths["output"] / "compare_v1.csv", index=False)
        print(f"Compared with v1: {paths['output'] / 'compare_v1.csv'}")
    for where, path in paths.items():
        print(f"{where}: {path}")
    return 0


def market_analytics() -> int:
    """Mark dispersion, the market-wide Ian study, fund flows and the alerts digest, from data/market/."""
    from catbond.market import analytics

    results = analytics.run()
    paths = analytics.write(results)
    s = results.summary
    d, di, ian = s["dispersion_all"], s["dispersion_ian"], s["ian_market"]
    print(
        f"dispersion: {d['n_bond_months']} bond x months marked by 2+ funds; median range "
        f"{d['median_range_pts']:.2f} pts, p95 {d['p95_range_pts']:.2f}; between managers median "
        f"{d['median_manager_range_pts']:.2f}, p95 {d['p95_manager_range_pts']:.2f} ({d['n_cross_manager']})"
    )
    t = di.get("treated", {})
    if t:
        print(
            f"Ian, US wind/multiperil bonds marked by 2+ managers either side ({t['n_bonds']}): median range "
            f"{t['median_range_pre']:.2f} -> {t['median_range_post']:.2f} pts"
        )
    print(
        f"market-wide Ian: {ian['n_funds']} funds, {ian['n_pairs']} fund x bond pairs, "
        f"${ian['d_value_usd'] / 1e6:,.1f}m; treated {ian.get('treated_mean', float('nan')):+.2f} pts vs "
        f"control {ian.get('control_mean', float('nan')):+.2f} (bond-level means)"
    )
    print(f"alerts digest: {s['latest_complete_period']}")
    for where, path in paths.items():
        print(f"{where}: {path}")
    return 0


def site() -> int:
    """Build the static cat bond directory into site/ from data/market/ and METHODOLOGY.md; check links."""
    from catbond.site import build, linkcheck

    counts = build.build()
    rep = linkcheck.check(build.SITE_DIR)
    print(
        f"site: {counts['pages']} pages, {counts['files']} files "
        f"({counts['bonds']} bonds, {counts['funds']} funds)"
    )
    print(linkcheck.summary(rep))
    print(f"open {build.SITE_DIR / 'index.html'}")
    return 1 if rep.broken else 0


def _market_stage_runner(name: str, args: argparse.Namespace):
    quarters = list(args.quarter or [])
    return {
        "market-download": lambda: market_download(quarters, args.all_quarters),
        "market-verify": market_verify,
        "market-load": lambda: market_load(quarters, args.full),
        "market-stage": lambda: market_stage(args.full),
        "market-dq": market_dq,
        "market-screen": lambda: market_screen((args.quarter or [None])[-1], args.sample),
        "market-marts": market_marts,
        "market-analytics": market_analytics,
    }[name]


MARKET_STAGES = (
    "market-download",
    "market-verify",
    "market-load",
    "market-stage",
    "market-dq",
    "market-screen",
    "market-marts",
    "market-analytics",
)
# Offline: rebuild the market warehouse from cached zips. market-download is always a separate step.
MARKET_PIPELINE = (
    "market-load",
    "market-stage",
    "market-screen",
    "market-marts",
    "market-dq",
    "market-analytics",
)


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
    parser.add_argument("stage", choices=[*STAGES, *EXTRA, "all", *MARKET_STAGES, "market", "fund", "site"])
    parser.add_argument("target", nargs="?", help="fund: a series ID, CIK or share-class ticker")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument(
        "--quarter",
        action="append",
        metavar="YYYYqN",
        help="market stages: a quarter such as 2026q3 (repeatable)",
    )
    parser.add_argument(
        "--all-quarters", action="store_true", help="market-download: every quarter on the SEC data sets page"
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="market-load / market-stage: redo every quarter, not just new or changed ones",
    )
    parser.add_argument(
        "--sample", action="store_true", help="market-screen: also draw a precision sample to judge"
    )
    parser.add_argument("--xml-dir", help="fund: a folder of the fund's own N-PORT XML files (optional)")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.stage == "fund":  # reads data/market/, not a warehouse; never part of all or market
        return fund(args.target, args.xml_dir)
    if args.stage == "site":  # reads data/market/; never part of all or market
        return site()
    if args.stage == "all":
        stages = list(STAGES)
    elif args.stage == "market":
        stages = list(MARKET_PIPELINE)
    else:
        stages = [args.stage]
    for name in stages:
        log.info("== stage: %s", name)
        run = _market_stage_runner(name, args) if name in MARKET_STAGES else {**STAGES, **EXTRA}[name]
        code = run()
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
