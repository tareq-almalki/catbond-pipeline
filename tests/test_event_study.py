"""Event study and scenarios on a small synthetic warehouse built from the fixtures' schema."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from catbond.analytics import event_study as es
from catbond.analytics import scenarios as sc
from catbond.db import load as db


def _holding(period, bond, region, peril, price, principal=1_000_000):
    return {
        "accession": f"A{period:%Y%m}",
        "bond_id": bond,
        "period_date": period,
        "section": "EVENT LINKED BONDS",
        "region": region,
        "peril": peril,
        "description": f"{bond} Re",
        "currency": "USD",
        "units": "PRINCIPAL",
        "principal": principal,
        "fx_rate": 1.0,
        "principal_usd": principal,
        "fair_value_usd": principal * price / 100,
        "price_pct": price,
        "pct_nav": None,
    }


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "es.duckdb")
    db.init_schema(c)
    pre, post = es.PRE, es.POST
    rows = [
        # held across Ian
        _holding(pre, "W1", "United States", "Windstorm", 99),
        _holding(post, "W1", "United States", "Windstorm", 45),
        _holding(pre, "M1", "United States", "Multiperil", 98),
        _holding(post, "M1", "United States", "Multiperil", 97),
        _holding(pre, "Q1", "United States", "Earthquake", 99),
        _holding(post, "Q1", "United States", "Earthquake", 98),
        _holding(pre, "J1", "Japan", "Earthquake", 100),
        _holding(post, "J1", "Japan", "Earthquake", 99.5),
        _holding(pre, "F1", "United States", "Flood", 96),
        _holding(post, "F1", "United States", "Flood", 60),
        # already written down before Ian: in the dollar impact, out of group statistics
        _holding(pre, "OLD", "United States", "Windstorm", 40),
        _holding(post, "OLD", "United States", "Windstorm", 42),
        # sold before post: must be excluded
        _holding(pre, "SOLD", "United States", "Windstorm", 97),
        # bought after Ian: must be excluded
        _holding(post, "NEW", "United States", "Windstorm", 90),
    ]
    hold = pd.DataFrame(rows)
    periods = pd.DataFrame(
        [{"period_date": d, "accession": f"A{d:%Y%m}", "net_assets_usd": 100e6} for d in (pre, post)]
    )
    bonds = pd.DataFrame({"bond_id": hold.bond_id.unique()})
    for t, df in (("periods", periods), ("bonds", bonds), ("holdings", hold)):
        db._insert(c, t, df)
    yield c
    c.close()


def test_constant_holdings_only(con):
    panel = es.constant_holdings(con, es.PRE, es.POST)
    assert set(panel.bond_id) == {"W1", "M1", "Q1", "J1", "F1", "OLD"}
    assert panel.set_index("bond_id").impaired_pre.to_dict()["OLD"]


def test_groups_and_impact(con):
    res = es.run_event_study(con)
    groups = res.panel.set_index("bond_id").group
    assert groups["W1"] == groups["M1"] == "treated"
    assert groups["F1"] == "us_other"
    assert groups["Q1"] == groups["J1"] == "control"
    assert res.by_group.loc["treated", "mean_d_price"] == pytest.approx((-54 + -1) / 2)
    # mark-to-market impact on pre-event principal: Σ Δprice/100 × principal
    expected = (-54 - 1 - 1 - 0.5 - 36 + 2) / 100 * 1_000_000
    assert res.fund_impact["constant_set_d_value_usd"] == pytest.approx(expected)
    assert res.fund_impact["constant_set_d_value_pct_nav"] == pytest.approx(100 * expected / 100e6)
    assert res.turnover == {"pre_only_n": 1, "post_only_n": 1, "pre_only_matured_by_post": 0}
    assert res.by_group.loc["treated", "n_bonds"] == 2  # OLD excluded from group statistics
    assert res.fund_impact["constant_set_n_impaired_pre"] == 1
    assert res.tests["n_treated"] == 2 and res.tests["all_bonds_n_treated"] == 3


def test_assign_group():
    assert es.assign_group("United States", "Windstorm") == "treated"
    assert es.assign_group("United States", "Earthquake") == "control"
    assert es.assign_group("Global", "Multiperil") == "control"
    assert es.assign_group("United States", "Cyber") == "us_other"


def test_scenario_selector_precedence():
    shocks = {"*/*": -0.01, "United States/*": -0.10, "*/Windstorm": -0.05, "United States/Windstorm": -0.30}
    assert sc.shock_for("United States", "Windstorm", shocks) == -0.30
    assert sc.shock_for("United States", "Flood", shocks) == -0.10
    assert sc.shock_for("Japan", "Windstorm", shocks) == -0.05
    assert sc.shock_for("Japan", "Earthquake", shocks) == -0.01


def test_scenario_arithmetic():
    book = pd.DataFrame(
        {
            "region": ["United States", "United States", "Japan"],
            "peril": ["Windstorm", "Multiperil", "Earthquake"],
            "fair_value_usd": [10.0, 20.0, 30.0],
        }
    )
    hit = sc.apply_scenario(book, {"United States/Windstorm": -0.30, "*/Multiperil": -0.15})
    s = sc.summarize(hit, net_assets_usd=600.0)
    assert s["loss_usd"] == pytest.approx(3.0 + 3.0)
    assert s["loss_pct_nav"] == pytest.approx(1.0)
    assert s["n_bonds_hit"] == 2


def test_zero_shock_stops_wildcard_fallthrough():
    """A slider at 0 must keep its bonds at 0, not hand them to a broader row (dashboard bug, 2026-12)."""
    shocks = {"United States/Earthquake": 0.0, "United States/*": -0.52, "*/*": 0.0}
    assert sc.shock_for("United States", "Earthquake", shocks) == 0.0
    assert sc.shock_for("Japan", "Windstorm", shocks) == 0.0
    assert sc.shock_for("United States", "Flood", shocks) == -0.52


def test_standard_presets_multiperil_is_us_only():
    by_group = pd.DataFrame(
        {"vw_rel_change": [-0.10, -0.50, -0.02]}, index=["treated", "us_other", "control"]
    )
    panel = pd.DataFrame({"group": ["treated", "us_other", "control"], "rel_change": [-0.1, -0.5, -0.02]})
    p = sc.standard_presets(by_group, panel)
    assert set(p) == {"ian_like", "ian_like_severe", "us_wind_minus30_multiperil_minus15", "us_quake_minus40"}
    assert sc.shock_for("Global", "Multiperil", p["us_wind_minus30_multiperil_minus15"]) == 0.0
    assert sc.shock_for("United States", "Multiperil", p["us_wind_minus30_multiperil_minus15"]) == -0.15
    # Ian's us_other shock was measured on flood bonds: only US Flood takes it
    assert sc.shock_for("United States", "Flood", p["ian_like"]) == -0.50
    assert sc.shock_for("United States", "Brushfire", p["ian_like"]) == -0.02
    assert sc.shock_for("United States", "Mortality/Longevity/Disease", p["ian_like"]) == -0.02


def test_ian_presets_floor_gains_at_zero():
    by_group = pd.DataFrame({"vw_rel_change": [-0.10, -0.50, 0.02]}, index=["treated", "us_other", "control"])
    panel = pd.DataFrame(
        {"group": ["treated"] * 3 + ["control"] * 2, "rel_change": [-0.5, 0.0, 0.01, 0.0, 0.03]}
    )
    p = sc.ian_presets(by_group, panel)
    assert p["ian_like"]["United States/Windstorm"] == -0.10
    assert p["ian_like"]["*/*"] == 0.0  # control gained: no shock
    assert p["ian_like_severe"]["United States/Windstorm"] < -0.3


def test_event_dates():
    assert es.PRE < es.IAN_LANDFALL < es.POST
    assert date(2022, 9, 28) == es.IAN_LANDFALL
