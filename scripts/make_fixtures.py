"""Build the small test fixtures in tests/fixtures/ from cached EDGAR documents.

HTML schedules are reduced to their table rows (cell text only, no styling) plus the
"Schedule of Investments as of ..." line, then gzipped. N-PORT XML is gzipped as filed.
Run after `python -m catbond.pipeline ingest`:  python scripts/make_fixtures.py
"""

from __future__ import annotations

import gzip
import html
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup

from catbond import config

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
# period -> why it is a fixture
PERIODS = {
    "2020-01-31": "Part F, 2019-2023 layout, name and terms on separate rows (Acorn Re spot check)",
    "2021-01-31": "Part F, name row carries the numbers and the terms follow on the next row",
    "2022-10-31": "N-CSR/A annual report, 2019-2023 layout in one cell; Hurricane Ian post-event marks",
    "2024-07-31": "Part F, 2024+ layout with current rate and (Acquired ...; Cost ...)",
    "2025-04-30": "N-CSRS, 2024+ layout with numbers on their own row and page footers",
}
AS_OF = re.compile(r"Schedule of Investments.{0,60}?\d{4}", re.I | re.S)


def minimize_html(raw: bytes) -> str:
    soup = BeautifulSoup(raw, "lxml")
    text = " ".join(soup.get_text(" ", strip=True).split())
    m = AS_OF.search(text)
    parts = ["<html><body>", f"<p>{html.escape(m.group(0)) if m else ''}</p>", "<table>"]
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        cells = [c for c in cells if c]
        if cells:
            parts.append("<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in cells) + "</tr>")
    parts.append("</table></body></html>")
    return "\n".join(parts)


def main() -> None:
    manifest = json.loads((config.COVERAGE_DIR / "manifest.json").read_text(encoding="utf-8"))
    periods = {p["period_date"]: p for p in manifest["periods"]}
    FIXTURE_DIR.mkdir(parents=True, exist_ok=True)
    index = {}
    for period, why in PERIODS.items():
        p = periods[period]
        h = p["html"]
        raw = (config.CACHE_DIR / "filings" / h["accession"] / h["doc"]).read_bytes()
        out = FIXTURE_DIR / f"schedule_{period}.html.gz"
        out.write_bytes(gzip.compress(minimize_html(raw).encode("utf-8"), mtime=0))
        entry = {"why": why, "html_source": h["url"], "html_fixture": out.name}
        if p["xml"]:
            x = p["xml"]
            xml_raw = (config.CACHE_DIR / "filings" / x["accession"] / x["doc"]).read_bytes()
            xout = FIXTURE_DIR / f"nport_{period}.xml.gz"
            xout.write_bytes(gzip.compress(xml_raw, mtime=0))
            entry.update(xml_source=x["url"], xml_fixture=xout.name)
        index[period] = entry
        print(period, out.stat().st_size, "bytes")
    (FIXTURE_DIR / "fixtures.json").write_text(json.dumps(index, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
