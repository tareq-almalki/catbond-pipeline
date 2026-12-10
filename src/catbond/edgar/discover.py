"""Find the fund's filings on EDGAR and the documents that carry its holdings.

Each quarter-end period needs two documents:

* the **N-PORT XML** (``primary_doc.xml`` in an NPORT-P filing): identifiers and values for every holding;
* an **HTML Schedule of Investments**: region / peril / section classification and the coupon terms.
  N-PORT attaches it (Part F) only for fiscal Q1 and Q3 (Jan 31, Jul 31). For Q2 and Q4 (Apr 30, Oct 31)
  the same schedule is published in the semi-annual / annual shareholder report (N-CSRS / N-CSR).

Amendments (``/A``) supersede the original for the same period and document kind.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from catbond import config
from catbond.edgar.client import EdgarClient

NPORT_FORMS = {"NPORT-P", "NPORT-P/A"}
NPORT_EX_FORMS = {"NPORT-EX", "NPORT-EX/A"}
SHAREHOLDER_REPORT_FORMS = {"N-CSR", "N-CSR/A", "N-CSRS", "N-CSRS/A"}
ALL_FORMS = NPORT_FORMS | NPORT_EX_FORMS | SHAREHOLDER_REPORT_FORMS
SUBMISSIONS_MAX_AGE_S = 24 * 3600
# The N-PORT era starts with the first public NPORT filing for this fund (NPORT-EX for 2019-07-31).
FIRST_PERIOD = date(2019, 7, 31)


@dataclass(frozen=True)
class FilingRef:
    accession: str
    form_type: str
    filed_date: date
    period_date: date
    primary_document: str
    cik: str = config.CIK

    @property
    def is_amendment(self) -> bool:
        return self.form_type.endswith("/A")

    @property
    def folder_url(self) -> str:
        return f"https://www.sec.gov/Archives/edgar/data/{int(self.cik)}/{self.accession.replace('-', '')}/"


@dataclass
class PeriodSources:
    """The documents chosen for one quarter-end, plus the filings they superseded."""

    period_date: date
    xml_filing: FilingRef | None = None
    xml_doc: str | None = None
    html_filing: FilingRef | None = None
    html_doc: str | None = None
    html_source: str | None = None  # "NPORT Part F" | "NPORT-EX" | "N-CSR" | "N-CSRS"
    html_fallbacks: list[tuple[FilingRef, str]] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)


# ---- submissions -----------------------------------------------------------------------------------
def _submissions_pages(client: EdgarClient, cik: str) -> list[dict]:
    cik10 = f"{int(cik):010d}"
    sub_dir = client.cache_dir / "submissions"
    first = json.loads(
        client.get_cached(
            f"https://data.sec.gov/submissions/CIK{cik10}.json",
            sub_dir / f"CIK{cik10}.json",
            max_age_s=SUBMISSIONS_MAX_AGE_S,
        )
    )
    pages = [first["filings"]["recent"]]
    for extra in first["filings"].get("files", []):
        name = extra["name"]
        pages.append(
            json.loads(
                client.get_cached(
                    f"https://data.sec.gov/submissions/{name}",
                    sub_dir / name,
                    max_age_s=SUBMISSIONS_MAX_AGE_S,
                )
            )
        )
    return pages


def list_filings(client: EdgarClient, cik: str = config.CIK, forms: set[str] = ALL_FORMS) -> list[FilingRef]:
    """All filings of the given form types, oldest period first."""
    out: list[FilingRef] = []
    for page in _submissions_pages(client, cik):
        for i, form in enumerate(page["form"]):
            if form not in forms or not page["reportDate"][i]:
                continue
            out.append(
                FilingRef(
                    accession=page["accessionNumber"][i],
                    form_type=form,
                    filed_date=date.fromisoformat(page["filingDate"][i]),
                    period_date=date.fromisoformat(page["reportDate"][i]),
                    primary_document=page["primaryDocument"][i],
                    cik=cik,
                )
            )
    return sorted(out, key=lambda f: (f.period_date, f.filed_date, f.accession))


# ---- folder contents -------------------------------------------------------------------------------
def folder_documents(client: EdgarClient, filing: FilingRef) -> list[str]:
    raw = client.get_accession_file(filing.cik, filing.accession, "index.json")
    items = json.loads(raw)["directory"]["item"]
    return [it["name"] for it in items]


def _is_content_html(name: str, accession: str) -> bool:
    lower = name.lower()
    return lower.endswith((".htm", ".html")) and not lower.startswith(accession.lower())


def nport_documents(names: list[str], accession: str) -> tuple[str | None, list[str]]:
    """(XML name, Part F HTML names) inside an NPORT-P folder."""
    xml = "primary_doc.xml" if "primary_doc.xml" in names else None
    html = [n for n in names if _is_content_html(n, accession)]
    return xml, html


def shareholder_report_document(filing: FilingRef, names: list[str]) -> str | None:
    """The report body of an N-CSR(S): the filing's primary document, else the largest non-exhibit .htm."""
    primary = filing.primary_document.split("/")[-1]
    if primary in names:
        return primary
    candidates = [n for n in names if _is_content_html(n, filing.accession) and "ex99" not in n.lower()]
    return candidates[0] if candidates else None


# ---- per-period selection --------------------------------------------------------------------------
def _latest(filings: list[FilingRef]) -> tuple[FilingRef | None, list[FilingRef]]:
    """Latest-filed filing (amendments supersede the original) and the ones it supersedes."""
    if not filings:
        return None, []
    ordered = sorted(filings, key=lambda f: (f.filed_date, f.accession))
    return ordered[-1], ordered[:-1]


def select_period_sources(
    client: EdgarClient, filings: list[FilingRef], first_period: date = FIRST_PERIOD
) -> list[PeriodSources]:
    by_period: dict[date, list[FilingRef]] = {}
    for f in filings:
        if f.period_date >= first_period:
            by_period.setdefault(f.period_date, []).append(f)

    periods: list[PeriodSources] = []
    for period in sorted(by_period):
        group = by_period[period]
        ps = PeriodSources(period_date=period)

        nport, nport_old = _latest([f for f in group if f.form_type in NPORT_FORMS])
        if nport is not None:
            names = folder_documents(client, nport)
            ps.xml_doc, part_f = nport_documents(names, nport.accession)
            ps.xml_filing = nport if ps.xml_doc else None
            if part_f:
                ps.html_filing, ps.html_doc, ps.html_source = nport, part_f[0], "NPORT Part F"
            ps.superseded += [f.accession for f in nport_old]

        if ps.html_filing is None:
            ex, ex_old = _latest([f for f in group if f.form_type in NPORT_EX_FORMS])
            if ex is not None:
                names = folder_documents(client, ex)
                _, html = nport_documents(names, ex.accession)
                if html:
                    ps.html_filing, ps.html_doc, ps.html_source = ex, html[0], "NPORT-EX"
                ps.superseded += [f.accession for f in ex_old]

        reports = sorted(
            [f for f in group if f.form_type in SHAREHOLDER_REPORT_FORMS],
            key=lambda f: (f.filed_date, f.accession),
            reverse=True,
        )
        for rep in reports:  # newest (amendment) first; older ones kept as fallbacks
            doc = shareholder_report_document(rep, folder_documents(client, rep))
            if doc is None:
                continue
            if ps.html_filing is None:
                ps.html_filing, ps.html_doc = rep, doc
                ps.html_source = rep.form_type.removesuffix("/A")
            else:
                ps.html_fallbacks.append((rep, doc))
                if ps.html_source in ("N-CSR", "N-CSRS"):
                    ps.superseded.append(rep.accession)
        periods.append(ps)
    return periods


def download_period_documents(client: EdgarClient, periods: list[PeriodSources]) -> None:
    """Cache the chosen XML and HTML documents (no-op for documents already cached)."""
    for ps in periods:
        if ps.xml_filing and ps.xml_doc:
            client.get_accession_file(ps.xml_filing.cik, ps.xml_filing.accession, ps.xml_doc)
        if ps.html_filing and ps.html_doc:
            client.get_accession_file(ps.html_filing.cik, ps.html_filing.accession, ps.html_doc)


def document_path(client: EdgarClient, filing: FilingRef, doc: str) -> Path:
    return client.accession_dir(filing.accession) / doc


def coverage_frame(periods: list[PeriodSources]) -> pd.DataFrame:
    rows = []
    for ps in periods:
        rows.append(
            {
                "period_date": ps.period_date,
                "xml_accession": ps.xml_filing.accession if ps.xml_filing else None,
                "xml_form": ps.xml_filing.form_type if ps.xml_filing else None,
                "xml_filed": ps.xml_filing.filed_date if ps.xml_filing else None,
                "has_xml": ps.xml_filing is not None,
                "html_accession": ps.html_filing.accession if ps.html_filing else None,
                "html_form": ps.html_filing.form_type if ps.html_filing else None,
                "html_source": ps.html_source,
                "html_doc": ps.html_doc,
                "has_html": ps.html_filing is not None,
                "is_amendment": bool(
                    (ps.xml_filing and ps.xml_filing.is_amendment)
                    or (ps.html_filing and ps.html_filing.is_amendment)
                ),
                "superseded": ";".join(ps.superseded) or None,
            }
        )
    return pd.DataFrame(rows)


def filing_to_dict(f: FilingRef) -> dict:
    d = asdict(f)
    d["filed_date"] = f.filed_date.isoformat()
    d["period_date"] = f.period_date.isoformat()
    return d
