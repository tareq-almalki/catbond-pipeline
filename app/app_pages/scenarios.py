import ast

import pandas as pd
import snapshot_data as sd
import streamlit as st

from catbond.analytics.scenarios import apply_scenario, summarize

SLIDERS = {  # session key -> (label, selector)
    "sh_us_wind": ("US windstorm", "United States/Windstorm"),
    "sh_us_multi": ("US multiperil", "United States/Multiperil"),
    "sh_us_quake": ("US earthquake", "United States/Earthquake"),
    "sh_us_flood": ("US flood", "United States/Flood"),
    "sh_us_other": ("Other US perils", "United States/*"),
    "sh_non_us": ("Everything outside the US", "*/*"),
}
NAMES = {
    "ian_like": "Ian-like",
    "ian_like_severe": "Ian-like, severe",
    "us_wind_minus30_multiperil_minus15": "US wind −30%, multiperil −15%",
    "us_quake_minus40": "US quake −40%",
}
saved = sd.table("scenarios").set_index("scenario")
# the pipeline's saved shocks are the single source for every preset
PRESETS = {label: ast.literal_eval(saved.loc[name, "shocks"]) for name, label in NAMES.items()}


def load_preset() -> None:
    shocks = PRESETS.get(st.session_state.preset)
    if shocks is None:
        return
    for key, (_, sel) in SLIDERS.items():
        st.session_state[key] = round(100 * shocks.get(sel, 0.0))


for key in SLIDERS:
    st.session_state.setdefault(key, 0)
if "preset" not in st.session_state:
    st.session_state.preset = "Ian-like"
    load_preset()

st.title("Scenarios", anchor=False)
st.caption(
    "Mark-down shocks applied to the fund's cat bond book at a quarter-end. Each bond takes the shock of the most "
    "specific row that matches its region and peril. The Ian presets use the value-weighted (or 10th-percentile) "
    "mark change of each group of bonds held through Hurricane Ian (bonds priced 80 or more before the storm); "
    "US flood takes the flood bonds' Ian shock, other US perils and non-US bonds the control group's. Gains are "
    "floored at zero."
)

periods = sd.period_labels()
with st.container(horizontal=True, vertical_alignment="bottom"):
    st.segmented_control("Preset", [*PRESETS, "Custom"], key="preset", on_change=load_preset, required=True)
    period = st.selectbox("Book at", periods[::-1], key="scen_period", width=180)

cols = st.columns(len(SLIDERS))
for col, (key, (label, _)) in zip(cols, SLIDERS.items(), strict=True):
    col.slider(
        label, -100, 0, key=key, format="%d%%", on_change=lambda: st.session_state.update(preset="Custom")
    )

# a preset applies its exact shocks; the sliders show them rounded to whole percents
# every slider is kept, zeros included: a 0 must stop a bond falling through to a wildcard row
shocks = PRESETS.get(st.session_state.preset) or {
    sel: st.session_state[key] / 100 for key, (_, sel) in SLIDERS.items()
}
h = sd.table("holdings")
pdate = pd.Timestamp(period)
book = h[h.period_date == pdate]
nav = float(sd.table("periods").set_index("period_date").loc[pdate, "net_assets_usd"])
hit = apply_scenario(book, shocks)
s = summarize(hit, nav)

with st.container(horizontal=True):
    st.metric("Loss", sd.usd_m(s["loss_usd"]), border=True)
    st.metric("Loss, % of cat bond book", f"{s['loss_pct_book']:.1f}%", border=True)
    st.metric("Loss, % of fund NAV", f"{s['loss_pct_nav']:.2f}%", border=True)
    st.metric("Bonds marked down", f"{s['n_bonds_hit']} of {len(hit)}", border=True)

left, right = st.columns(2)
with left, st.container(border=True):
    st.markdown(f"**Loss by region and peril, {period}**")
    st.caption("$ millions; the ten largest buckets, the rest folded into Other")
    by = (
        hit.assign(bucket=hit.region + " / " + hit.peril)
        .groupby("bucket", as_index=False)
        .agg(loss_m=("loss_usd", "sum"), value_m=("fair_value_usd", "sum"))
        .assign(loss_m=lambda d: d.loss_m / 1e6, value_m=lambda d: d.value_m / 1e6)
        .sort_values("loss_m", ascending=False)
    )
    top = by[by.loss_m > 0].head(10)
    rest = by[~by.bucket.isin(top.bucket)]
    if rest.loss_m.sum() > 0:
        top = pd.concat([top, pd.DataFrame([{"bucket": "Other", **rest[["loss_m", "value_m"]].sum()}])])
    if top.empty:
        st.info("No shock applied: move a slider or pick a preset.")
    else:
        st.echarts_chart(
            {
                "tooltip": {"trigger": "axis", "valueFormatter": "%,.1f"},
                "dataset": {"source": top[["bucket", "loss_m"]].iloc[::-1]},
                "xAxis": {"type": "value", "name": "$m"},
                "yAxis": {"type": "category"},
                "grid": {"left": 10, "right": 40, "top": 20, "bottom": 30},
                "series": [{"type": "bar", "name": "Loss", "encode": {"x": "loss_m", "y": "bucket"}}],
            },
            height=max(180, 60 + 30 * len(top)),
            alt="Scenario loss by region and peril bucket",
        )
with right, st.container(border=True):
    st.markdown("**Saved scenarios on the latest book**")
    st.caption("Computed by the pipeline's analytics stage")
    st.dataframe(
        saved.reset_index().assign(
            scenario=lambda d: d.scenario.map(NAMES), loss_m=lambda d: d.loss_usd / 1e6
        )[["scenario", "loss_m", "loss_pct_book", "loss_pct_nav", "n_bonds_hit"]],
        hide_index=True,
        column_config={
            "scenario": "Scenario",
            "loss_m": st.column_config.NumberColumn("Loss", format="$%.1fm"),
            "loss_pct_book": st.column_config.NumberColumn("% book", format="%.1f"),
            "loss_pct_nav": st.column_config.NumberColumn("% NAV", format="%.2f"),
            "n_bonds_hit": "Bonds hit",
        },
        alt="Loss of the four saved scenarios on the latest book",
    )

st.info(
    "A scenario re-marks today's book; it is not a probability-weighted loss. Region and peril come from the "
    "schedule's headings, so a multiperil bond covering Florida and Texas moves as one unit.",
    title="How to read this",
    icon=":material/info:",
)
