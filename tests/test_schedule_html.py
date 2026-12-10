"""Schedule parser against fixtures from 2020, 2021, 2022, 2024 and 2025 (both text layouts)."""

from __future__ import annotations

import gzip
from datetime import date

import pytest

from catbond.parse.schedule_html import parse_holding_text, parse_schedule, split_cells

ALL = ["2020-01-31", "2021-01-31", "2022-10-31", "2024-07-31", "2025-04-30"]


@pytest.fixture(scope="module")
def schedules(request):
    from tests.conftest import FIXTURES

    return {
        p: parse_schedule(gzip.decompress((FIXTURES / f"schedule_{p}.html.gz").read_bytes())) for p in ALL
    }


@pytest.mark.parametrize("period", ALL)
def test_event_linked_total_matches_schedule(schedules, period):
    res = schedules[period]
    assert res.as_of == date.fromisoformat(period)
    parsed = sum(r.fair_value for r in res.event_linked())
    assert parsed == pytest.approx(res.section_totals["EVENT LINKED BONDS"], abs=1)
    # every holding of every section adds up to TOTAL INVESTMENTS
    assert sum(r.fair_value for r in res.rows) == pytest.approx(res.total_investments, abs=1)
    assert res.issues == []


@pytest.mark.parametrize("period", ALL)
def test_every_event_linked_bond_is_classified(schedules, period):
    for r in schedules[period].event_linked():
        assert r.region and r.peril, r.raw_text
        assert r.coupon.parsed, r.raw_text
        assert r.maturity_date, r.raw_text


def test_acorn_re_spot_check(schedules):
    rows = [r for r in schedules["2020-01-31"].event_linked() if r.description == "Acorn Re 2018-1 Class A"]
    assert len(rows) == 1
    r = rows[0]
    assert (r.region, r.peril) == ("Global", "Earthquake")
    assert (r.coupon.index, r.coupon.spread_bps) == ("LIBOR_3M", 275.0)
    assert r.maturity_date == date(2021, 11, 10)
    assert (r.deal_name, r.class_) == ("Acorn Re 2018-1", "A")
    assert (r.principal, r.fair_value, r.cost) == (6_413_000, 6_398_571, 6_413_000)
    assert r.acquisition_date == date(2018, 7, 3)


def test_ian_post_marks_in_annual_report(schedules):
    rows = {r.description: r for r in schedules["2022-10-31"].event_linked()}
    integrity = rows["Integrity Re 2020-1 Class A"]
    assert (integrity.region, integrity.peril) == ("United States", "Windstorm")
    assert integrity.fair_value == 927_450 and integrity.principal == 2_061_000


def test_eur_bond_currency(schedules):
    azz = next(r for r in schedules["2022-10-31"].event_linked() if r.deal_name.startswith("Azzurro"))
    assert azz.currency == "EUR" and azz.region == "Europe" and azz.coupon.index == "EURIBOR_3M"


def test_2024_layout_current_rate_and_acquired_range(schedules):
    car = next(r for r in schedules["2024-07-31"].event_linked() if r.description == "IBRD CAR 131")
    assert car.current_rate_pct == 10.15
    assert (car.coupon.index, car.coupon.spread_bps) == ("SOFR", 479.0)
    assert car.acquisition_date == date(2023, 3, 17) and car.acquisition_date_last == date(2024, 2, 29)
    assert car.cost == 2_956_656 and car.region == "Chile" and car.peril == "Earthquake"


def test_numbers_on_their_own_row(schedules):
    car = next(r for r in schedules["2025-04-30"].event_linked() if r.description == "IBRD CAR 131")
    assert (car.principal, car.fair_value) == (2_946_000, 2_980_495)


def test_name_row_with_numbers_then_terms_row(schedules):
    res = next(r for r in schedules["2021-01-31"].event_linked() if r.description.endswith("1711A"))
    assert res.principal == 25_000_000 and res.fair_value == 0
    assert res.coupon.index == "FIXED" and res.maturity_date == date(2021, 5, 1)


def test_quota_shares_are_not_event_linked(schedules):
    res = schedules["2022-10-31"]
    sections = {r.section for r in res.rows}
    assert "QUOTA SHARES AND OTHER REINSURANCE-RELATED SECURITIES" in sections
    pref = [r for r in res.rows if r.subsection == "PREFERENCE SHARES"]
    assert pref and all(r.units == "SHARES" for r in pref)


def test_parse_holding_text_variants():
    a = parse_holding_text(
        "Atlas Capital UK 2019 PLC 2019-1 (3 Month Libor USD + 11.600%), 06/07/2023 (b)(c)(d)(e) "
        "(Cost: $4,564,000; Original Acquisition Date: 05/24/2019)"
    )
    assert a["description"] == "Atlas Capital UK 2019 PLC 2019-1" and a["coupon"].spread_bps == 1160
    b = parse_holding_text(
        "Bayou Re 2024-1 Class B, 22.78% (3 Month US Treasury Bill Rate + 18.50%), 04/30/202 7 "
        "(Acquired 4/18/2024, Cost $419,000) (b)(c)(d)"
    )
    assert b["maturity_date"] == date(2027, 4, 30) and b["coupon"].index == "TBILL_3M"
    c = parse_holding_text(
        "Kauai (Artex Segregated Account Company) (b)(e)(f)(h)(i) (Cost: $24,615,538; "
        "Original Acquisition Date: 01/07/2016)"
    )
    assert c["description"] == "Kauai (Artex Segregated Account Company)" and c["maturity_date"] is None
    d = parse_holding_text("Gateway Re 2025-1 Class AA, 4.28% (3 Month US Treasury Bill Rate), 12/22/2025")
    assert d["coupon"].spread_bps == 0.0 and d["class_"] == "AA"


def test_split_cells():
    assert split_cells(["Name", "EUR", "319,000", "$", "324,598"]) == (["Name"], [319000, 324598], "EUR")
    assert split_cells(["CAD 942,000", "$ 681,991"]) == ([], [942000, 681991], "CAD")
    assert split_cells(["X", "25,000,000", "—"]) == (["X"], [25000000, 0], None)
    assert split_cells(["$", "588,000", "585,795"]) == ([], [588000, 585795], "USD")
    assert split_cells(["$ 2,946,000", "$2,987,484"]) == ([], [2946000, 2987484], "USD")
