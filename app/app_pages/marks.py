import pandas as pd
import snapshot_data as sd
import streamlit as st

h = sd.table("holdings")
periods = sd.period_labels()
st.title("Marks", anchor=False)

latest = h[h.period_date == h.period_date.max()].sort_values("fair_value_usd", ascending=False)
others = h.drop_duplicates("bond_id", keep="last").sort_values("description")
options = list(dict.fromkeys([*latest.bond_id, *others.bond_id]))
names = h.drop_duplicates("bond_id", keep="last").set_index("bond_id").description
bond = st.selectbox(
    "Bond",
    options,
    format_func=lambda b: f"{names[b]}  ·  {b}",
    key="bond",
    help="Bonds in the latest book first (largest first), then every bond ever held",
)

hist = sd.with_label(h[h.bond_id == bond].sort_values("period_date"))
first = hist.iloc[0]
m1, m2, m3, m4 = st.columns([3, 3, 2, 1])
with m1:
    st.metric("Region / peril", f"{first.region} / {first.peril}", border=True)
with m2:
    if pd.notna(first.spread_bps):
        coupon = f"{first.coupon_index or 'n/a'} + {first.spread_bps:.0f} bps"
    elif pd.notna(first.fixed_rate_pct):
        coupon = f"{first.fixed_rate_pct:.2f}% fixed"
    else:
        coupon = "n/a"
    st.metric("Coupon", coupon, border=True)
with m3:
    st.metric("Maturity", sd.qlabel(hist.maturity_date.iloc[-1]), border=True)
with m4:
    st.metric("Quarters held", len(hist), border=True)

with st.container(border=True):
    st.markdown(f"**{names[bond]}: price history**")
    st.caption("Fund's fair value as % of principal at each quarter-end (FX-adjusted for non-USD bonds)")
    st.echarts_chart(
        sd.line_spec(
            hist,
            "quarter",
            {"price_pct": "Price"},
            "% of par",
            "%.1f",
            yAxis={"type": "value", "name": "% of par", "min": 0},
        ),
        height=300,
        alt=f"Price history of {names[bond]} from {hist.quarter.iloc[0]} to {hist.quarter.iloc[-1]}",
    )

period = st.select_slider("Quarter-end", options=periods, value=periods[-1], key="marks_period")
pdate = pd.Timestamp(period)
left, right = st.columns(2)
cur = h[h.period_date == pdate]
cols = {
    "description": "Bond",
    "peril": "Peril",
    "price_pct": st.column_config.NumberColumn("Price", format="%.1f"),
    "fair_value_usd": st.column_config.NumberColumn("Fair value ($)", format="compact"),
}
with left, st.container(border=True):
    st.markdown(f"**Impaired bonds (price below 80), {period}**")
    imp = cur[cur.price_pct < 80].sort_values("price_pct")
    st.dataframe(
        imp[list(cols)],
        hide_index=True,
        column_config=cols,
        alt=f"{len(imp)} bonds priced below 80 at {period}",
    )
with right, st.container(border=True):
    idx = periods.index(period)
    st.markdown(f"**Largest mark changes since {periods[idx - 1] if idx else 'n/a'}**")
    if idx:
        prev = h[h.period_date == pd.Timestamp(periods[idx - 1])][["bond_id", "price_pct"]]
        mv = cur.merge(prev, on="bond_id", suffixes=("", "_prev")).assign(
            change=lambda d: d.price_pct - d.price_pct_prev
        )
        mv = mv.reindex(mv.change.abs().sort_values(ascending=False).index).head(15)
        st.dataframe(
            mv[["description", "peril", "price_pct_prev", "price_pct", "change"]],
            hide_index=True,
            column_config={
                "description": "Bond",
                "peril": "Peril",
                "price_pct_prev": st.column_config.NumberColumn("Prior", format="%.1f"),
                "price_pct": st.column_config.NumberColumn("Price", format="%.1f"),
                "change": st.column_config.NumberColumn("Change (pts)", format="%+.1f"),
            },
            alt=f"Bonds with the largest price changes in the quarter to {period}",
        )
    else:
        st.info("No earlier quarter to compare with.")
