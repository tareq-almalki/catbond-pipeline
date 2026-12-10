"""Every coupon variant met in the 2019-2026 schedules."""

import pytest

from catbond.normalize.coupon import parse_coupon


@pytest.mark.parametrize(
    "text, index, bps",
    [
        ("3 Month Libor USD + 2.750%", "LIBOR_3M", 275.0),
        ("6 Month Libor USD + 5.310%", "LIBOR_6M", 531.0),
        ("T-Bill 3 Month + 8.250%", "TBILL_3M", 825.0),
        ("T-Bill 3 month + 6.750%", "TBILL_3M", 675.0),
        ("T-Bill\n3 Month + 7.325%", "TBILL_3M", 732.5),
        ("3 Month Euribor + 4.500%", "EURIBOR_3M", 450.0),
        ("3 Month EURIBOR + 6.50%", "EURIBOR_3M", 650.0),
        ("SOFR + 5.315%", "SOFR", 531.5),
        ("1 Month SOFR + 3.000%", "SOFR_1M", 300.0),
        ("CORRA + 2.90%", "CORRA", 290.0),
        ("U.S. Treasury Money Market Fund + 6.00%", "MMF", 600.0),
    ],
)
def test_floating_variants(text, index, bps):
    c = parse_coupon(text)
    assert c.index == index
    assert c.spread_bps == pytest.approx(bps)
    assert c.parsed


def test_fixed_and_zero_coupon():
    c = parse_coupon("0.000%")
    assert c.index == "FIXED" and c.fixed_rate_pct == 0.0 and c.spread_bps is None and c.parsed
    assert parse_coupon("7.500%").fixed_rate_pct == 7.5


def test_missing_or_unknown():
    assert not parse_coupon(None).parsed
    assert not parse_coupon("").parsed
    c = parse_coupon("Some Index + 1.00%")
    assert c.index is None and c.spread_bps == 100.0 and not c.parsed
