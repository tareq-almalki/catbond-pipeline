"""Parse and reconcile every period listed in the ingest manifest."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from catbond import config
from catbond.parse.nport_xml import NportFiling, parse_nport
from catbond.parse.reconcile import Match, reconcile
from catbond.parse.schedule_html import ScheduleResult, parse_schedule

log = logging.getLogger(__name__)


@dataclass
class PeriodParse:
    period_date: date
    xml_ref: dict | None
    html_ref: dict | None
    schedule: ScheduleResult
    nport: NportFiling | None
    matches: list[Match]

    @property
    def filing_accession(self) -> str:
        """The period's primary filing: the NPORT-P (XML), else the schedule's filing."""
        ref = self.xml_ref or self.html_ref
        return ref["accession"]


def _doc_path(ref: dict, cache_dir: Path) -> Path:
    return cache_dir / "filings" / ref["accession"] / ref["doc"]


def parse_period(entry: dict, cache_dir: Path = config.CACHE_DIR) -> PeriodParse:
    period = date.fromisoformat(entry["period_date"])
    html_ref = entry["html"]
    schedule = parse_schedule(_doc_path(html_ref, cache_dir).read_bytes()) if html_ref else None
    # An amended report that lacks the schedule falls back to the superseded original.
    for fb in entry.get("html_fallbacks", []):
        if schedule is not None and schedule.event_linked():
            break
        log.warning("%s: no event-linked rows in %s; trying %s", period, html_ref["doc"], fb["doc"])
        html_ref = fb
        schedule = parse_schedule(_doc_path(fb, cache_dir).read_bytes())
    if schedule is None:
        schedule = ScheduleResult(as_of=None, issues=[("", "no HTML schedule for this period")])
    if schedule.as_of and schedule.as_of != period:
        schedule.issues.append(("", f"schedule as-of {schedule.as_of} differs from period {period}"))

    nport = parse_nport(_doc_path(entry["xml"], cache_dir).read_bytes()) if entry["xml"] else None
    matches = reconcile(schedule.rows, nport.holdings if nport else [])
    return PeriodParse(period, entry["xml"], html_ref, schedule, nport, matches)


def parse_all(manifest: dict, cache_dir: Path = config.CACHE_DIR) -> list[PeriodParse]:
    out = []
    for entry in manifest["periods"]:
        pp = parse_period(entry, cache_dir)
        log.info(
            "%s: %d schedule rows (%d event-linked), %d XML holdings",
            pp.period_date,
            len(pp.schedule.rows),
            len(pp.schedule.event_linked()),
            len(pp.nport.holdings) if pp.nport else 0,
        )
        out.append(pp)
    return out


def summary_frame(parses: list[PeriodParse]) -> pd.DataFrame:
    rows = []
    for pp in parses:
        s = pp.schedule
        elb = [m for m in pp.matches if m.html and m.html.is_event_linked]
        rows.append(
            {
                "period_date": pp.period_date,
                "html_source": (pp.html_ref or {}).get("source"),
                "html_rows": len(s.rows),
                "xml_rows": len(pp.nport.holdings) if pp.nport else 0,
                "elb_rows": len(elb),
                "elb_value_parsed": sum(m.html.fair_value for m in elb),
                "elb_value_reported": s.section_totals.get("EVENT LINKED BONDS"),
                "elb_pct_nav_reported": s.section_pct_nav.get("EVENT LINKED BONDS"),
                "total_investments_parsed": sum(r.fair_value for r in s.rows),
                "total_investments_reported": s.total_investments,
                "net_assets_html": s.net_assets,
                "net_assets_xml": pp.nport.net_assets if pp.nport else None,
                "elb_match_rate": (sum(1 for m in elb if m.xml) / len(elb)) if (elb and pp.nport) else None,
                "all_match_rate": (
                    sum(1 for m in pp.matches if m.html and m.xml) / len(s.rows)
                    if (s.rows and pp.nport)
                    else None
                ),
                "xml_only": sum(1 for m in pp.matches if m.method == "xml_only"),
                "parse_issues": len(s.issues),
            }
        )
    return pd.DataFrame(rows)
