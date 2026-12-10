"""Command-line entry point: ``python -m catbond.pipeline <stage>``.

Stages run in order: ingest → load (parse + reconcile + warehouse) → enrich → dq → analytics → report.
``all`` runs every stage.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date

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


def load_manifest() -> dict:
    if not MANIFEST.is_file():
        raise SystemExit("No manifest yet: run `python -m catbond.pipeline ingest` first.")
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


# ---- CLI ------------------------------------------------------------------------------------------
STAGES = {"ingest": ingest}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="catbond.pipeline", description=__doc__)
    parser.add_argument("stage", choices=[*STAGES, "all"])
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    stages = list(STAGES) if args.stage == "all" else [args.stage]
    for name in stages:
        log.info("== stage: %s", name)
        code = STAGES[name]()
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
