from __future__ import annotations

import gzip
from collections import Counter
from datetime import date

import pytest

from catbond.normalize.coupon import parse_coupon
from catbond.parse.nport_xml import NportHolding, parse_nport
from catbond.parse.reconcile import reconcile
from catbond.parse.schedule_html import ScheduleRow, parse_schedule
from tests.conftest import FIXTURES


def _load(period):
    html = parse_schedule(gzip.decompress((FIXTURES / f"schedule_{period}.html.gz").read_bytes()))
    xml = parse_nport(gzip.decompress((FIXTURES / f"nport_{period}.xml.gz").read_bytes()))
    return html, xml


@pytest.mark.parametrize("period", ["2020-01-31", "2022-10-31", "2024-07-31", "2025-04-30"])
def test_event_linked_match_rate_at_least_95pct(period):
    html, xml = _load(period)
    matches = reconcile(html.rows, xml.holdings)
    elb = [m for m in matches if m.html and m.html.is_event_linked]
    assert len(elb) == len(html.event_linked())  # nothing dropped
    assert sum(1 for m in elb if m.xml) / len(elb) >= 0.95
    # every input row appears exactly once
    assert sum(1 for m in matches if m.html) == len(html.rows)
    assert sum(1 for m in matches if m.xml) == len(xml.holdings)


def test_most_matches_are_exact():
    html, xml = _load("2022-10-31")
    methods = Counter(m.method for m in reconcile(html.rows, xml.holdings))
    assert methods["exact"] >= 140


def _row(desc, principal, value):
    return ScheduleRow(
        row_no=1,
        section="EVENT LINKED BONDS",
        subsection=None,
        region="United States",
        peril="Windstorm",
        raw_text=desc,
        description=desc,
        deal_name=desc,
        class_=None,
        coupon=parse_coupon("T-Bill 3 Month + 5.000%"),
        current_rate_pct=None,
        maturity_date=date(2025, 1, 1),
        currency="USD",
        units="PRINCIPAL",
        principal=principal,
        fair_value=value,
        cost=None,
        acquisition_date=None,
        acquisition_date_last=None,
        footnotes="",
    )


def _xml(seq, title, balance, value):
    return NportHolding(
        seq=seq,
        name=title,
        title=title,
        lei=None,
        cusip=None,
        isin=None,
        other_id=None,
        balance=balance,
        units="PA",
        currency="USD",
        exchange_rate=None,
        value_usd=value,
        pct_val=None,
        asset_cat="DBT",
        issuer_cat="CORP",
        inv_country="BM",
        fair_value_level="2",
        is_restricted=False,
        maturity_date=None,
        coupon_kind="Floating",
        annualized_rate=None,
        is_default=False,
    )


def test_tiers_and_leftovers():
    html = [
        _row("Alpha Re 2023-1 Class A", 1_000_000, 990_000),  # exact
        _row("Beta Re 2023-1 Class A", 2_000_000, 1_500_000),  # same principal, value moved -> bal_name
        _row("Gamma Re 2024-1 Class B", 500_000, 450_000),  # no XML counterpart
    ]
    xml = [
        _xml(1, "Alpha Re Ltd 2023-1 A", 1_000_000, 990_000.40),
        _xml(2, "Beta Re 2023-1 Class A", 2_000_000, 1_400_000),
        _xml(3, "United States Treasury Bill", 1_000_000, 999_000),
    ]
    by = {(m.html.description if m.html else m.xml.title): m.method for m in reconcile(html, xml)}
    assert by["Alpha Re 2023-1 Class A"] == "exact"
    assert by["Beta Re 2023-1 Class A"] == "bal_name"
    assert by["Gamma Re 2024-1 Class B"] == "html_only"
    assert by["United States Treasury Bill"] == "xml_only"
