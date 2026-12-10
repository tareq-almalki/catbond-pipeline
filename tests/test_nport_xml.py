from __future__ import annotations

import gzip
from datetime import date

import pytest

from catbond.parse.nport_xml import parse_nport
from tests.conftest import FIXTURES


@pytest.fixture(scope="module")
def oct22():
    return parse_nport(gzip.decompress((FIXTURES / "nport_2022-10-31.xml.gz").read_bytes()))


def test_fund_level_fields(oct22):
    assert oct22.series_name == "Stone Ridge Reinsurance Risk Premium Interval Fund"
    assert oct22.reg_cik == "0001581005"
    assert oct22.report_date == date(2022, 10, 31)
    assert oct22.net_assets == pytest.approx(1_004_918_246.0, abs=1)
    assert len(oct22.holdings) == 162


def test_holding_fields(oct22):
    integ = next(h for h in oct22.holdings if (h.title or "").startswith("Integrity Re 2020-1"))
    assert integ.units == "PA" and integ.currency == "USD" and integ.asset_cat == "DBT"
    assert integ.balance == 2_061_000
    assert integ.maturity_date == date(2023, 4, 12)
    assert integ.coupon_kind == "Floating"
    assert integ.value_usd == pytest.approx(927_450, abs=1)


def test_foreign_currency_and_placeholder_ids(oct22):
    azz = next(h for h in oct22.holdings if h.name.startswith("Azzurro"))
    assert azz.currency == "EUR" and 0.9 < azz.exchange_rate < 1.1
    assert azz.cusip is None  # 000000000 placeholder dropped
    assert azz.isin == "XS2193952053"


def test_shares_have_no_debt_fields(oct22):
    eq = [h for h in oct22.holdings if h.units == "NS"]
    assert eq and all(h.maturity_date is None for h in eq)


@pytest.mark.parametrize("period", ["2020-01-31", "2021-01-31", "2024-07-31", "2025-04-30"])
def test_all_fixture_years_parse(period):
    f = parse_nport(gzip.decompress((FIXTURES / f"nport_{period}.xml.gz").read_bytes()))
    assert f.report_date == date.fromisoformat(period)
    assert len(f.holdings) > 150
    assert sum(1 for h in f.holdings if h.asset_cat == "DBT") > 100
