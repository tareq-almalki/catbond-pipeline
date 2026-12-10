"""Offline tests for filing discovery: a fake client serves submissions and folder indexes."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from catbond.edgar import discover as d


class FakeClient:
    def __init__(self, tmp_path: Path, submissions: dict, folders: dict[str, list[str]]):
        self.cache_dir = tmp_path
        self.submissions = submissions
        self.folders = folders
        self.requests_made = 0

    def get_cached(self, url, path, max_age_s=None):
        return json.dumps(self.submissions).encode()

    def get_accession_file(self, cik, accession, filename):
        assert filename == "index.json"
        items = [{"name": n} for n in self.folders[accession]]
        return json.dumps({"directory": {"item": items}}).encode()

    def accession_dir(self, accession):
        return self.cache_dir / accession


def _submissions(rows):
    keys = ["accessionNumber", "form", "filingDate", "reportDate", "primaryDocument"]
    recent = {k: [r[i] for r in rows] for i, k in enumerate(keys)}
    return {"filings": {"recent": recent, "files": []}}


ROWS = [
    # Jan period: NPORT-P with Part F exhibit
    ("0001-22-000001", "NPORT-P", "2022-04-01", "2022-01-31", "xslFormNPORT-P_X01/primary_doc.xml"),
    # Oct period: NPORT-P (XML only) + N-CSR + its amendment
    ("0001-22-000002", "NPORT-P", "2022-12-30", "2022-10-31", "xslFormNPORT-P_X01/primary_doc.xml"),
    ("0002-23-000003", "N-CSR", "2023-01-09", "2022-10-31", "ncsr.htm"),
    ("0002-23-000004", "N-CSR/A", "2023-02-10", "2022-10-31", "ncsra.htm"),
    # Jul 2019: NPORT-EX only (pre-XML era)
    ("0003-19-000005", "NPORT-EX", "2019-09-30", "2019-07-31", "nportex.htm"),
    # Not a holdings form: ignored
    ("0004-22-000006", "N-PX", "2022-08-01", "2022-06-30", "npx.htm"),
]
FOLDERS = {
    "0001-22-000001": ["0001-22-000001-index.html", "primary_doc.xml", "trustiipartf13122.htm"],
    "0001-22-000002": ["0001-22-000002-index.html", "0001-22-000002.txt", "primary_doc.xml"],
    "0002-23-000003": ["0002-23-000003-index.html", "ncsr.htm", "ex99cert.htm"],
    "0002-23-000004": ["0002-23-000004-index.html", "ncsra.htm", "ex99cert.htm"],
    "0003-19-000005": ["0003-19-000005-index.html", "nportex.htm"],
}


def _periods(tmp_path):
    client = FakeClient(tmp_path, _submissions(ROWS), FOLDERS)
    filings = d.list_filings(client, cik="1581005")
    return filings, d.select_period_sources(client, filings)


def test_list_filings_keeps_holdings_forms_only(tmp_path):
    filings, _ = _periods(tmp_path)
    assert {f.form_type for f in filings} == {"NPORT-P", "N-CSR", "N-CSR/A", "NPORT-EX"}
    assert filings[0].period_date == date(2019, 7, 31)


def test_part_f_period_uses_nport_html(tmp_path):
    _, periods = _periods(tmp_path)
    jan = next(p for p in periods if p.period_date == date(2022, 1, 31))
    assert jan.xml_doc == "primary_doc.xml"
    assert jan.html_source == "NPORT Part F" and jan.html_doc == "trustiipartf13122.htm"


def test_oct_period_uses_amended_shareholder_report(tmp_path):
    _, periods = _periods(tmp_path)
    oct_ = next(p for p in periods if p.period_date == date(2022, 10, 31))
    assert oct_.xml_filing.accession == "0001-22-000002"
    assert oct_.html_filing.form_type == "N-CSR/A" and oct_.html_doc == "ncsra.htm"
    assert oct_.html_source == "N-CSR"
    assert oct_.superseded == ["0002-23-000003"]
    assert oct_.html_fallbacks[0][1] == "ncsr.htm"


def test_nport_ex_period_has_html_but_no_xml(tmp_path):
    _, periods = _periods(tmp_path)
    jul = next(p for p in periods if p.period_date == date(2019, 7, 31))
    assert jul.xml_filing is None and jul.html_source == "NPORT-EX"


def test_coverage_frame_columns(tmp_path):
    _, periods = _periods(tmp_path)
    cov = d.coverage_frame(periods)
    assert list(cov.period_date) == [date(2019, 7, 31), date(2022, 1, 31), date(2022, 10, 31)]
    assert list(cov.has_xml) == [False, True, True]
    assert list(cov.has_html) == [True, True, True]
    assert list(cov.is_amendment) == [False, False, True]


def test_nport_documents_ignores_index_pages():
    xml, html = d.nport_documents(["A-index.html", "A.txt", "primary_doc.xml", "x.htm"], "A")
    assert xml == "primary_doc.xml" and html == ["x.htm"]
