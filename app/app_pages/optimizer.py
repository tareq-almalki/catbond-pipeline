import numpy as np
import pandas as pd
import snapshot_data as sd
import streamlit as st

from catbond.analytics.optimize import compare, portfolio_cvar, simulate_losses, solve, weight_table


# version: the snapshot file's stamp, so a refreshed snapshot is optimised again (see snapshot_data.stamp)
@st.cache_resource(show_spinner=False, max_entries=4)
def universe(include_proxy: bool, version: tuple[int, int]) -> tuple[pd.DataFrame, object]:
    u = sd.table("opt_universe")
    if not include_proxy:
        u = u[u.el_source.str.startswith("published")].reset_index(drop=True)
    u = u.assign(actual_w=u.fair_value_usd / u.fair_value_usd.sum())
    return u, simulate_losses(u)


@st.cache_data(show_spinner=False, max_entries=100)
def optimise(
    include_proxy: bool,
    max_w: float,
    cap: float,
    el_mult: float,
    cvar_mult: float | None,
    version: tuple[int, int],
):
    u, losses = universe(include_proxy, version)
    a = u.actual_w.to_numpy()
    el_budget = el_mult * float(u.el.to_numpy() @ a)
    cvar_budget = None if cvar_mult is None else cvar_mult * portfolio_cvar(losses, a)
    sol = solve(u, losses, el_budget=el_budget, cvar_budget=cvar_budget, max_w=max_w, bucket_cap=cap)
    if sol.weights is None:
        return sol.status, None, None, None
    buckets = (
        u.assign(optimal_w=sol.weights)
        .groupby("bucket")[["actual_w", "optimal_w"]]
        .sum()
        .mul(100)
        .reset_index()
    )
    return sol.status, compare(u, sol, losses), weight_table(u, sol), buckets


st.title("Optimizer", anchor=False)
st.caption(
    "Re-weights the fund's own latest cat bond book (bonds priced 90 or more) to maximise coupon margin minus "
    "expected loss, under position, bucket and risk limits, then picks the lowest-CVaR portfolio among those "
    "earning that maximum. It shows what the constraints imply; it is not a recommendation."
)

version = sd.stamp(sd.SNAPSHOT / "opt_universe.parquet")
u_all, _ = universe(True, version)
n_pub = int(u_all.el_source.str.startswith("published").sum())
with st.form("opt"):
    c1, c2, c3 = st.columns(3)
    max_w = c1.slider("Max weight per bond", 0.5, 10.0, 5.0, 0.5, format="%.1f%%")
    cap = c2.slider("Max weight per region/peril bucket", 10, 100, 35, 5, format="%d%%")
    el_mult = c3.slider("Expected-loss budget, × the fund's own", 0.8, 1.5, 1.0, 0.05, format="%.2f×")
    c4, c5, c6 = st.columns(3)
    use_cvar = c4.toggle("Also cap tail loss (CVaR 99%)", value=False)
    cvar_mult = c5.slider("CVaR budget, × the fund's own", 0.2, 1.0, 0.35, 0.05, format="%.2f×")
    include_proxy = c6.toggle(
        "Include bonds with proxy EL",
        value=True,
        help=f"Off: only the {n_pub} bonds with a published (unverified) expected loss",
    )
    st.form_submit_button("Optimise", type="primary")

with st.spinner("Solving…"):
    status, res, weights, buckets = optimise(
        include_proxy, max_w / 100, cap / 100, el_mult, cvar_mult if use_cvar else None, version
    )
if res is None:
    u, _ = universe(include_proxy, version)
    st.error(
        f"No feasible portfolio ({status}). With {len(u)} bonds the weight cap must be at least "
        f"{100 / len(u):.1f}% per bond; also try a looser bucket cap or risk budget.",
        icon=":material/error:",
    )
    st.stop()

with st.container(horizontal=True):
    st.metric(
        "Margin − EL, optimal",
        f"{res['optimal_excess_return_pct']:.2f}%",
        f"{res['optimal_excess_return_pct'] - res['actual_excess_return_pct']:+.2f} pp vs actual",
        border=True,
    )
    st.metric("Margin − EL, actual book", f"{res['actual_excess_return_pct']:.2f}%", border=True)
    st.metric(
        "Expected loss",
        f"{res['optimal_el_pct']:.2f}%",
        f"{res['optimal_el_pct'] - res['actual_el_pct']:+.2f} pp"
        if abs(res["optimal_el_pct"] - res["actual_el_pct"]) >= 0.005
        else None,
        delta_color="inverse",
        border=True,
    )
    st.metric(
        "CVaR 99% (simulated)",
        f"{res['optimal_cvar_pct']:.1f}%",
        f"{res['optimal_cvar_pct'] - res['actual_cvar_pct']:+.1f} pp",
        delta_color="inverse",
        border=True,
        help="Average loss in the worst 1% of simulated years, for the lowest-CVaR portfolio among those with the "
        "best margin − EL. Other portfolios earn the same return with a higher CVaR.",
    )
    st.metric(
        "Effective number of bonds",
        f"{res['optimal_effective_n']:.0f}",
        f"{res['optimal_effective_n'] - res['actual_effective_n']:+.0f}",
        delta_color="off",
        border=True,
    )

pub_share = res["optimal_excess_from_published_pct"] / res["optimal_excess_return_pct"]
st.caption(
    f"Where the return comes from: {res['optimal_n_published']} bonds with a published (web-sourced, unverified) "
    f"expected loss hold {res['optimal_w_published_pct']:.0f}% of the optimal book and earn "
    f"{res['optimal_excess_from_published_pct']:.2f} of its {res['optimal_excess_return_pct']:.2f}% "
    f"({100 * pub_share:.0f}%). Priced at the proxy multiple ({res['proxy_multiple']:.2f}×), every bond would earn "
    f"(multiple − 1) × EL, so no portfolio could beat {res['proxy_equivalent_excess_pct']:.2f}% at this EL; the "
    "rest of the gain is a bet on those published ELs."
)

left, right = st.columns(2)
with left, st.container(border=True):
    st.markdown("**Weight by region/peril bucket**")
    st.caption("% of the book; the ten largest buckets by actual or optimal weight")
    b = buckets.assign(size=buckets[["actual_w", "optimal_w"]].max(axis=1)).nlargest(10, "size").iloc[::-1]
    st.echarts_chart(
        {
            "tooltip": {"trigger": "axis", "valueFormatter": "%.1f%"},
            "legend": {"top": 0},
            "dataset": {"source": b[["bucket", "actual_w", "optimal_w"]]},
            "xAxis": {"type": "value", "name": "%"},
            "yAxis": {"type": "category"},
            "grid": {"left": 10, "right": 30, "top": 40, "bottom": 30},
            "series": [
                {"type": "bar", "name": "Actual", "encode": {"x": "actual_w", "y": "bucket"}},
                {"type": "bar", "name": "Optimal", "encode": {"x": "optimal_w", "y": "bucket"}},
            ],
        },
        height=80 + 36 * len(b),
        alt="Actual and optimal weight in each region and peril bucket",
    )
with right, st.container(border=True):
    st.markdown("**Return against tail risk (default limits)**")
    st.caption(
        "Best margin − EL at each CVaR budget with the fund's own EL budget and default position and bucket "
        "limits, against the fund's actual book; from the pipeline run. The line is flat where the CVaR limit "
        "does not bind."
    )
    fr = sd.table("opt_frontier").dropna(subset=["excess_return_pct"])
    act = sd.table("opt_summary").iloc[0]
    st.echarts_chart(
        {
            "tooltip": {"trigger": "item", "formatter": "{a}<br/>CVaR {@[0]}%, margin − EL {@[1]}%"},
            "legend": {"top": 0},
            "xAxis": {"type": "value", "name": "CVaR 99%, %", "scale": True},
            "yAxis": {"type": "value", "name": "margin − EL, %", "scale": True},
            "grid": {"left": 60, "right": 30, "top": 40, "bottom": 50},
            "series": [
                {
                    "type": "line",
                    "name": "Optimal",
                    "data": fr[["cvar_pct", "excess_return_pct"]].round(2).values.tolist(),
                    "symbolSize": 8,
                },
                {
                    "type": "scatter",
                    "name": "Actual book",
                    "data": [[round(act.actual_cvar_pct, 2), round(act.actual_excess_return_pct, 2)]],
                    "symbolSize": 14,
                },
            ],
        },
        height=360,
        alt="With the fund's expected loss, the optimal book earns about 6.2 percent over EL at a CVaR of about 26 percent, against 5.5 percent at 64 percent for the actual book; tighter CVaR budgets cost a little return",
    )

with st.container(border=True):
    st.markdown("**Largest weight changes**")
    w = weights.reindex(weights.active_w.abs().sort_values(ascending=False).index).head(20)
    w = w.assign(
        el_source=w.el_source.map(
            {"proxy": "Proxy", "published_unverified": "Published, unverified", "published": "Published"}
        )
    )
    st.dataframe(
        w[
            [
                "description",
                "bucket",
                "spread_bps",
                "el_used_pct",
                "el_source",
                "actual_w",
                "optimal_w",
                "active_w",
            ]
        ],
        hide_index=True,
        column_config={
            "description": "Bond",
            "bucket": "Region / peril",
            "spread_bps": st.column_config.NumberColumn("Margin (bps)", format="%.0f"),
            "el_used_pct": st.column_config.NumberColumn("EL %", format="%.2f"),
            "el_source": "EL source",
            "actual_w": st.column_config.NumberColumn("Actual", format="percent"),
            "optimal_w": st.column_config.NumberColumn("Optimal", format="percent"),
            "active_w": st.column_config.NumberColumn("Change", format="percent"),
        },
        alt="Bonds whose weight changes most between the actual and optimal book",
    )

proxy_share = 100 * float(np.mean(u_all.el_source == "proxy"))
st.warning(
    f"{proxy_share:.0f}% of the universe has no published expected loss and uses the flagged proxy EL = "
    "margin ÷ the median margin/EL multiple of bonds with a published EL. Under the proxy every such bond earns "
    "the same margin − EL per unit of EL, so the optimizer cannot tell them apart; any gain over the proxy bound "
    "comes from the few bonds whose published multiple is above the median, and those ELs are unverified. "
    "Losses come from a stylised Poisson-bucket simulation (one hurricane hits US wind and multiperil bonds "
    "together), not a catastrophe model.",
    icon=":material/warning:",
)
