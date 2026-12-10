"""Build a small warehouse from the committed fixtures (no network, no cache)."""

from __future__ import annotations

import gzip
from datetime import date

from catbond.db import load as db
from catbond.parse.nport_xml import parse_nport
from catbond.parse.reconcile import reconcile
from catbond.parse.run import PeriodParse
from catbond.parse.schedule_html import parse_schedule
from tests.conftest import FIXTURES

PERIODS = ["2022-10-31", "2024-07-31"]


def fixture_parses(periods=PERIODS) -> tuple[list[PeriodParse], dict]:
    parses, filings, entries = [], [], []
    for i, p in enumerate(periods):
        html = parse_schedule(gzip.decompress((FIXTURES / f"schedule_{p}.html.gz").read_bytes()))
        xml = parse_nport(gzip.decompress((FIXTURES / f"nport_{p}.xml.gz").read_bytes()))
        xref = {"accession": f"0000000000-00-00000{i}", "doc": "primary_doc.xml", "form_type": "NPORT-P"}
        href = {
            "accession": f"0000000000-00-10000{i}",
            "doc": "s.htm",
            "form_type": "N-CSR",
            "source": "N-CSR",
        }
        parses.append(
            PeriodParse(date.fromisoformat(p), xref, href, html, xml, reconcile(html.rows, xml.holdings))
        )
        for ref in (xref, href):
            filings.append(
                {
                    "accession": ref["accession"],
                    "form_type": ref["form_type"],
                    "filed_date": p,
                    "period_date": p,
                    "primary_document": ref["doc"],
                    "cik": "1581005",
                }
            )
        entries.append({"period_date": p, "xml": xref, "html": href, "html_fallbacks": [], "superseded": []})
    return parses, {"filings": filings, "periods": entries}


def fixture_warehouse(tmp_path):
    parses, manifest = fixture_parses()
    con = db.connect(tmp_path / "test.duckdb")
    counts = db.load_frames(con, db.build_frames(parses, manifest))
    return con, counts, parses, manifest
