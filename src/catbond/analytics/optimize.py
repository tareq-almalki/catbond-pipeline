"""Constrained re-optimisation of the fund's own cat bond universe ("what the constraints imply").

Universe: event-linked bonds held in the period with a positive coupon margin, an expected loss
(published, or the flagged proxy from ``enrich/el_proxy.py``) and a price of at least ``MIN_PRICE`` (90):
a margin-based EL means nothing for a bond already marked down for a loss.

Model A (LP):   max Σ wᵢ (spreadᵢ − ELᵢ)
                s.t. Σ wᵢ = 1, 0 ≤ wᵢ ≤ max_w, Σ_{i∈b} wᵢ ≤ cap_b for every region/peril bucket b,
                     Σ wᵢ ELᵢ ≤ EL budget (default: the fund's own weighted EL on this universe).
Model B (CVaR): Model A plus CVaR_α(annual loss) ≤ budget, Rockafellar-Uryasev linearisation over
                simulated years: t + 1/((1-α)S) Σ_s z_s ≤ budget, z_s ≥ L_s·w − t, z_s ≥ 0.
                Reported as the frontier (``res_opt_frontier``): Model A's best portfolio already has a CVaR
                far below the fund's, so a CVaR budget equal to the fund's does not bind.

The LP has many optimal portfolios (with a proxy EL, margin − EL = (m − 1)·EL for every proxy bond, so once
the EL budget binds all proxy bonds earn the same per unit of EL). Every reported solution therefore takes a
second stage: minimise CVaR subject to the same constraints and margin − EL ≥ stage-one optimum − 0.1 bp.
Without it, the CVaR of "the" optimum is wherever the solver happens to stop.

Stylised loss simulation (a dependency model, **not** a cat model): each region/peril bucket has
Poisson(λ) events per year; every event draws a severity U ~ Uniform(0, 1) shared by all bonds in the
bucket, and bond i is triggered when U > 1 − qᵢ. With qᵢ = −ln(1 − pᵢ)/λ the annual trigger probability is
exactly pᵢ (pᵢ = attachment probability if published, else EL). A triggered bond loses ELᵢ/pᵢ of principal
(1 when only EL is known: total loss on trigger), at most once a year. Bonds in one bucket are therefore
comonotone within an event (riskier layers trigger first); buckets are independent, except that US
Windstorm and US Multiperil share one event stream (``SIM_BUCKETS``): one hurricane hits both. Losses are
fractions of principal applied to market-value weights; with prices ≥ 90 this overstates a bond's loss
share by at most ~11%.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import cvxpy as cp
import duckdb
import numpy as np
import pandas as pd
from scipy import sparse

from catbond.enrich.el_proxy import expected_loss_table

ALPHA = 0.99
MAX_W = 0.05
BUCKET_CAP = 0.35
N_YEARS = 10_000
LAMBDA = 1.0
SEED = 20220928  # Ian landfall date
MIN_PRICE = 90.0
CVAR_STAGE_TOL = 1e-5  # stage two keeps margin − EL within 0.1 bp of the stage-one optimum
# region/peril buckets that share simulated events (one US hurricane hits wind and multiperil bonds alike)
SIM_BUCKETS = {"United States/Multiperil": "United States/Windstorm"}


# ---- universe & simulation -------------------------------------------------------------------------
def build_universe(con: duckdb.DuckDBPyConnection, period: date, include_proxy: bool = True) -> pd.DataFrame:
    df = expected_loss_table(con, period)
    keep = df.el_used_pct.notna() & (df.spread_bps > 0) & (df.price_pct >= MIN_PRICE)
    if not include_proxy:
        keep &= df.el_source.str.startswith("published")
    u = df[keep].copy().reset_index(drop=True)
    u["bucket"] = u.region + "/" + u.peril
    u["sim_bucket"] = u.bucket.map(lambda b: SIM_BUCKETS.get(b, b))
    u["spread"] = u.spread_bps / 10_000.0
    u["el"] = u.el_used_pct / 100.0
    ap = u.attachment_prob_pct / 100.0
    u["p_trigger"] = np.where(ap.notna() & (ap >= u.el), ap, u.el)
    u["severity"] = np.clip(u.el / u.p_trigger, 0, 1)
    u["actual_w"] = u.fair_value_usd / u.fair_value_usd.sum()
    return u


def simulate_losses(
    universe: pd.DataFrame, n_years: int = N_YEARS, lam: float = LAMBDA, seed: int = SEED
) -> sparse.csr_matrix:
    """S × n sparse matrix of annual loss fractions (0..1) per bond."""
    rng = np.random.default_rng(seed)
    col = universe.sim_bucket if "sim_bucket" in universe else universe.bucket
    buckets = sorted(col.unique())
    b_idx = col.map({b: k for k, b in enumerate(buckets)}).to_numpy()
    n_events = rng.poisson(lam, size=(n_years, len(buckets)))
    # max of N iid uniforms ~ V**(1/N); no event -> 0
    v = rng.random((n_years, len(buckets)))
    with np.errstate(divide="ignore"):
        m = np.where(n_events > 0, v ** (1.0 / np.maximum(n_events, 1)), 0.0)
    q = -np.log1p(-universe.p_trigger.to_numpy()) / lam
    trig = m[:, b_idx] > (1.0 - q)
    return sparse.csr_matrix(trig * universe.severity.to_numpy())


def portfolio_cvar(losses: sparse.csr_matrix, w: np.ndarray, alpha: float = ALPHA) -> float:
    pl = np.sort(np.asarray(losses @ w).ravel())[::-1]
    k = (1 - alpha) * len(pl)
    whole = int(np.floor(k))
    tail = pl[:whole].sum() + (k - whole) * (pl[whole] if whole < len(pl) else 0.0)
    return float(tail / k)


# ---- solve -----------------------------------------------------------------------------------------
@dataclass
class Solution:
    status: str
    weights: np.ndarray | None
    excess_return: float | None  # Σ w (spread - EL), decimal per annum
    el: float | None
    cvar: float | None
    first_stage_cvar: float | None = None  # CVaR of the solver's first optimal vertex, for transparency


def _solve_once(
    u: pd.DataFrame,
    losses: sparse.csr_matrix | None = None,
    el_budget: float | None = None,
    cvar_budget: float | None = None,
    alpha: float = ALPHA,
    max_w: float = MAX_W,
    bucket_cap: float = BUCKET_CAP,
    bucket_caps: dict[str, float] | None = None,
    min_excess: float | None = None,
) -> Solution:
    """Max margin − EL; with ``min_excess`` instead min CVaR subject to margin − EL ≥ min_excess."""
    n = len(u)
    w = cp.Variable(n, nonneg=True)
    excess = (u.spread - u.el).to_numpy()
    cons = [cp.sum(w) == 1, w <= max_w]
    if min_excess is not None:
        cons.append(excess @ w >= min_excess)
    for b, idx in u.groupby("bucket").indices.items():
        cons.append(cp.sum(w[idx]) <= (bucket_caps or {}).get(b, bucket_cap))
    if el_budget is not None:
        cons.append(u.el.to_numpy() @ w <= el_budget)
    if cvar_budget is not None or min_excess is not None:
        if losses is None:
            raise ValueError("a CVaR budget or CVaR stage needs simulated losses")
        s = losses.shape[0]
        t = cp.Variable()
        z = cp.Variable(s, nonneg=True)
        cvar_expr = t + cp.sum(z) / ((1 - alpha) * s)
        cons.append(z >= losses @ w - t)
        if cvar_budget is not None:
            cons.append(cvar_expr <= cvar_budget)
    objective = cp.Minimize(cvar_expr) if min_excess is not None else cp.Maximize(excess @ w)
    prob = cp.Problem(objective, cons)
    try:
        prob.solve(solver=cp.HIGHS)
    except cp.SolverError:
        return Solution("solver_error", None, None, None, None)
    if prob.status not in ("optimal", "optimal_inaccurate"):
        return Solution(prob.status, None, None, None, None)
    wv = np.clip(np.asarray(w.value).ravel(), 0, None)
    wv = wv / wv.sum()
    return Solution(
        prob.status,
        wv,
        float(excess @ wv),
        float(u.el.to_numpy() @ wv),
        portfolio_cvar(losses, wv, alpha) if losses is not None else None,
    )


def solve(
    u: pd.DataFrame,
    losses: sparse.csr_matrix | None = None,
    el_budget: float | None = None,
    cvar_budget: float | None = None,
    alpha: float = ALPHA,
    max_w: float = MAX_W,
    bucket_cap: float = BUCKET_CAP,
    bucket_caps: dict[str, float] | None = None,
) -> Solution:
    """Max margin − EL under the limits, then (with losses) the lowest-CVaR portfolio among the optima."""
    kw = dict(
        el_budget=el_budget,
        cvar_budget=cvar_budget,
        alpha=alpha,
        max_w=max_w,
        bucket_cap=bucket_cap,
        bucket_caps=bucket_caps,
    )
    first = _solve_once(u, losses, **kw)
    if first.weights is None or losses is None:
        return first
    second = _solve_once(u, losses, min_excess=first.excess_return - CVAR_STAGE_TOL, **kw)
    if second.weights is None or second.cvar > first.cvar:
        return first
    second.first_stage_cvar = first.cvar
    return second


# ---- comparison, frontier, sensitivity -------------------------------------------------------------
def hhi(w: np.ndarray) -> float:
    return float(np.sum(w**2))


def compare(u: pd.DataFrame, sol: Solution, losses: sparse.csr_matrix, alpha: float = ALPHA) -> dict:
    a = u.actual_w.to_numpy()
    ex = (u.spread - u.el).to_numpy()
    pub = u.el_source.str.startswith("published").to_numpy()
    m = float(u.spread_el_multiple.iloc[0]) if "spread_el_multiple" in u else float("nan")
    return {
        "actual_excess_return_pct": 100 * float(ex @ a),
        "optimal_excess_return_pct": 100 * sol.excess_return,
        "actual_spread_pct": 100 * float(u.spread.to_numpy() @ a),
        "optimal_spread_pct": 100 * float(u.spread.to_numpy() @ sol.weights),
        "actual_el_pct": 100 * float(u.el.to_numpy() @ a),
        "optimal_el_pct": 100 * sol.el,
        "actual_cvar_pct": 100 * portfolio_cvar(losses, a, alpha),
        "optimal_cvar_pct": 100
        * (sol.cvar if sol.cvar is not None else portfolio_cvar(losses, sol.weights, alpha)),
        "actual_hhi": hhi(a),
        "optimal_hhi": hhi(sol.weights),
        "actual_effective_n": 1 / hhi(a),
        "optimal_effective_n": 1 / hhi(sol.weights),
        "optimal_n_bonds": int((sol.weights > 1e-6).sum()),
        "universe_n": len(u),
        "n_proxy_el": int((u.el_source == "proxy").sum()),
        # where the margin − EL comes from: bonds with a published (web-sourced, unverified) EL vs proxy EL
        "actual_w_published_pct": 100 * float(a[pub].sum()),
        "optimal_w_published_pct": 100 * float(sol.weights[pub].sum()),
        "actual_excess_from_published_pct": 100 * float(ex[pub] @ a[pub]),
        "optimal_excess_from_published_pct": 100 * float(ex[pub] @ sol.weights[pub]),
        "optimal_n_published": int((sol.weights[pub] > 1e-6).sum()),
        "first_stage_cvar_pct": None if sol.first_stage_cvar is None else 100 * sol.first_stage_cvar,
        # if every bond were priced at the proxy multiple m, margin − EL could not exceed (m − 1) × EL
        "proxy_multiple": m,
        "proxy_equivalent_excess_pct": 100 * (m - 1) * sol.el,
    }


def weight_table(u: pd.DataFrame, sol: Solution) -> pd.DataFrame:
    t = u[
        [
            "bond_id",
            "description",
            "bucket",
            "fair_value_usd",
            "spread_bps",
            "el_used_pct",
            "el_source",
            "actual_w",
        ]
    ].copy()
    t["optimal_w"] = sol.weights
    t["active_w"] = t.optimal_w - t.actual_w
    t["excess_return_pct"] = (u.spread - u.el) * 100
    return t.sort_values("active_w")


def bucket_table(u: pd.DataFrame, sol: Solution) -> pd.DataFrame:
    t = u.assign(optimal_w=sol.weights).groupby("bucket")[["actual_w", "optimal_w"]].sum()
    return t.sort_values("actual_w", ascending=False)


def cvar_frontier(
    u: pd.DataFrame, losses: sparse.csr_matrix, budgets: list[float], el_budget: float | None = None, **kw
) -> pd.DataFrame:
    rows = []
    for b in budgets:
        s = solve(u, losses, el_budget=el_budget, cvar_budget=b, **kw)
        rows.append(
            {
                "cvar_budget_pct": 100 * b,
                "status": s.status,
                "excess_return_pct": None if s.weights is None else 100 * s.excess_return,
                "el_pct": None if s.weights is None else 100 * s.el,
                "cvar_pct": None if s.weights is None else 100 * s.cvar,
                "binding": None if s.weights is None else bool(s.cvar >= b * 0.995),
            }
        )
    return pd.DataFrame(rows)


def cap_sweep(
    u: pd.DataFrame, losses: sparse.csr_matrix, bucket: str, caps: list[float], el_budget: float | None = None
) -> pd.DataFrame:
    rows = []
    for c in caps:
        s = solve(u, losses, el_budget=el_budget, bucket_caps={bucket: c})
        rows.append(
            {
                "bucket": bucket,
                "cap_pct": 100 * c,
                "status": s.status,
                "excess_return_pct": None if s.weights is None else 100 * s.excess_return,
                "cvar_pct": None if s.weights is None else 100 * s.cvar,
            }
        )
    return pd.DataFrame(rows)


def max_weight_sweep(
    u: pd.DataFrame, losses: sparse.csr_matrix, max_ws: list[float], el_budget: float | None = None
) -> pd.DataFrame:
    """How much of the gain survives position limits nearer the fund's own (largest position ~1.5%)."""
    rows = []
    for mw in max_ws:
        s = solve(u, losses, el_budget=el_budget, max_w=mw)
        rows.append(
            {
                "max_w_pct": 100 * mw,
                "status": s.status,
                "excess_return_pct": None if s.weights is None else 100 * s.excess_return,
                "effective_n": None if s.weights is None else 1 / hhi(s.weights),
                "cvar_pct": None if s.weights is None else 100 * s.cvar,
            }
        )
    return pd.DataFrame(rows)


@dataclass
class OptimizationResult:
    period: date
    universe: pd.DataFrame
    lp: Solution
    summary: pd.DataFrame
    weights: pd.DataFrame
    buckets: pd.DataFrame
    frontier: pd.DataFrame
    cap_sweep: pd.DataFrame
    max_w_sweep: pd.DataFrame
    actual_point: dict


def run_optimization(con: duckdb.DuckDBPyConnection, period: date | None = None) -> OptimizationResult:
    period = period or con.execute("SELECT MAX(period_date) FROM periods").fetchone()[0]
    u = build_universe(con, period)
    losses = simulate_losses(u)
    a = u.actual_w.to_numpy()
    el_budget = float(u.el.to_numpy() @ a)
    actual_cvar = portfolio_cvar(losses, a)

    lp = solve(u, losses, el_budget=el_budget)
    rows = [
        {"model": "A_lp_same_el", "status": lp.status, **compare(u, lp, losses)}
        if lp.weights is not None
        else {"model": "A_lp_same_el", "status": lp.status}
    ]

    # Sensitivity to proxied ELs: same models on bonds with published EL only (cap relaxed to stay feasible).
    up = build_universe(con, period, include_proxy=False)
    if len(up) >= 3:
        lp_pub_cap = max(MAX_W, 1.5 / len(up))
        lp_pub = solve(
            up,
            simulate_losses(up),
            el_budget=float(up.el.to_numpy() @ up.actual_w.to_numpy()),
            max_w=lp_pub_cap,
            bucket_cap=1.0,
        )
        if lp_pub.weights is not None:
            rows.append(
                {
                    "model": f"A_lp_published_el_only_maxw{lp_pub_cap:.2f}",
                    "status": lp_pub.status,
                    **compare(up, lp_pub, simulate_losses(up)),
                }
            )
        else:
            rows.append({"model": "A_lp_published_el_only", "status": lp_pub.status})

    # same EL budget as the fund, so every point is comparable with the actual book
    budgets = [actual_cvar * f for f in (0.3, 0.35, 0.4, 0.45, 0.5, 0.6, 0.7, 0.8, 1.0)]
    frontier = cvar_frontier(u, losses, budgets, el_budget=el_budget)
    us_wind = "United States/Windstorm"
    sweep = cap_sweep(u, losses, us_wind, [0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.50, 1.0], el_budget)
    mw = max_weight_sweep(u, losses, [0.005, 0.01, 0.015, 0.02, 0.03, 0.05, 0.10], el_budget)
    actual_point = {
        "excess_return_pct": 100 * float((u.spread - u.el).to_numpy() @ a),
        "el_pct": 100 * el_budget,
        "cvar_pct": 100 * actual_cvar,
        "largest_actual_w_pct": 100 * float(a.max()),
    }
    return OptimizationResult(
        period,
        u,
        lp,
        pd.DataFrame(rows),
        weight_table(u, lp),
        bucket_table(u, lp),
        frontier,
        sweep,
        mw,
        actual_point,
    )
