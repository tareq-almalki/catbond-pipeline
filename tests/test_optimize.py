"""Optimizer: budget constraint, caps, CVaR binding, and the loss simulation's marginals."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from catbond.analytics import optimize as opt


def _universe(n=40, seed=0):
    rng = np.random.default_rng(seed)
    buckets = [
        "United States/Windstorm",
        "United States/Multiperil",
        "United States/Earthquake",
        "Japan/Earthquake",
    ]
    el = rng.uniform(0.005, 0.05, n)
    u = pd.DataFrame(
        {
            "bond_id": [f"b{i}" for i in range(n)],
            "description": [f"Bond {i}" for i in range(n)],
            "bucket": [buckets[i % len(buckets)] for i in range(n)],
            "el": el,
            "spread": el * rng.uniform(1.5, 6.0, n),
            "el_source": "published",
            "fair_value_usd": rng.uniform(1e6, 5e6, n),
            "spread_bps": 0.0,
            "el_used_pct": el * 100,
        }
    )
    u["p_trigger"] = u.el * 1.2
    u["severity"] = u.el / u.p_trigger
    u["actual_w"] = u.fair_value_usd / u.fair_value_usd.sum()
    u["spread_bps"] = u.spread * 10_000
    return u


@pytest.fixture(scope="module")
def setup():
    u = _universe()
    losses = opt.simulate_losses(u, n_years=4000, seed=1)
    return u, losses


def test_lp_weights_sum_to_one_and_respect_caps(setup):
    u, losses = setup
    el_budget = float(u.el @ u.actual_w)
    s = opt.solve(u, losses, el_budget=el_budget, max_w=0.05, bucket_cap=0.30)
    assert s.status == "optimal"
    assert s.weights.sum() == pytest.approx(1.0, abs=1e-6)
    assert s.weights.max() <= 0.05 + 1e-6 and s.weights.min() >= -1e-9
    by_bucket = pd.Series(s.weights).groupby(u.bucket).sum()
    assert (by_bucket <= 0.30 + 1e-6).all()
    assert s.el <= el_budget + 1e-6
    # the optimum beats the fund's actual weights at the same EL
    assert s.excess_return >= float((u.spread - u.el) @ u.actual_w) - 1e-9


def test_tighter_bucket_cap_lowers_return(setup):
    u, losses = setup
    loose = opt.solve(u, losses, bucket_cap=1.0)
    tight = opt.solve(u, losses, bucket_cap=0.26)
    assert tight.excess_return <= loose.excess_return + 1e-9


def test_cvar_constraint_binds_when_tightened(setup):
    u, losses = setup
    free = opt.solve(u, losses)
    equal = opt.portfolio_cvar(losses, np.full(len(u), 1 / len(u)))  # a feasible, more diversified point
    assert equal < free.cvar
    budget = (equal + free.cvar) / 2
    capped = opt.solve(u, losses, cvar_budget=budget)
    assert capped.status == "optimal"
    assert capped.cvar <= budget * 1.001  # constraint holds (RU is exact on the sample)
    assert capped.cvar >= budget * 0.98  # ...and binds
    assert capped.excess_return < free.excess_return


def test_infeasible_when_max_weight_too_small(setup):
    u, losses = setup
    s = opt.solve(u, losses, max_w=0.01)  # 40 bonds x 1% < 100%
    assert s.weights is None and s.status.startswith("infeasible")


def test_simulated_trigger_probabilities_match_inputs():
    u = _universe(n=12, seed=3)
    losses = opt.simulate_losses(u, n_years=60_000, seed=5)
    triggered = (losses.toarray() > 0).mean(axis=0)
    np.testing.assert_allclose(triggered, u.p_trigger, atol=0.004)
    mean_loss = losses.toarray().mean(axis=0)
    np.testing.assert_allclose(mean_loss, u.el, atol=0.003)


def test_same_bucket_bonds_are_dependent():
    u = _universe(n=8, seed=4)
    losses = (opt.simulate_losses(u, n_years=60_000, seed=6).toarray() > 0).astype(float)
    corr = np.corrcoef(losses.T)
    same = [corr[i, j] for i in range(8) for j in range(i + 1, 8) if u.bucket[i] == u.bucket[j]]
    diff = [corr[i, j] for i in range(8) for j in range(i + 1, 8) if u.bucket[i] != u.bucket[j]]
    assert np.mean(same) > 0.3 and abs(np.mean(diff)) < 0.02


def test_portfolio_cvar_simple_case():
    from scipy import sparse

    losses = sparse.csr_matrix(np.array([[1.0], [0.0], [0.0], [0.0]] * 25))  # 25% of years lose 100%
    assert opt.portfolio_cvar(losses, np.array([1.0]), alpha=0.9) == pytest.approx(1.0)
    assert opt.portfolio_cvar(losses, np.array([1.0]), alpha=0.5) == pytest.approx(0.5)


def test_second_stage_picks_lowest_cvar_at_same_return(setup):
    u, losses = setup
    el_budget = float(u.el @ u.actual_w)
    first = opt._solve_once(u, losses, el_budget=el_budget)
    best = opt.solve(u, losses, el_budget=el_budget)
    assert best.excess_return == pytest.approx(first.excess_return, abs=2 * opt.CVAR_STAGE_TOL)
    assert best.cvar <= first.cvar + 1e-9
    assert best.first_stage_cvar is None or best.first_stage_cvar == pytest.approx(first.cvar)


def test_us_wind_and_multiperil_share_events():
    u = _universe(n=8)
    u["sim_bucket"] = u.bucket.map(lambda b: opt.SIM_BUCKETS.get(b, b))
    u["p_trigger"] = 0.2
    u["severity"] = 1.0
    losses = opt.simulate_losses(u, n_years=5000, seed=3).toarray() > 0
    wind = u.index[u.bucket == "United States/Windstorm"][0]
    multi = u.index[u.bucket == "United States/Multiperil"][0]
    quake = u.index[u.bucket == "Japan/Earthquake"][0]
    # equal trigger probability and one shared severity draw: the two always trigger together
    assert (losses[:, wind] == losses[:, multi]).all()
    assert not (losses[:, wind] == losses[:, quake]).all()
