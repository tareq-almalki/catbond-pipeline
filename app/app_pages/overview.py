import snapshot_data as sd
import streamlit as st

bs = sd.with_label(sd.table("book_summary").sort_values("period_date"))
latest, prev = bs.iloc[-1], bs.iloc[-2]
meta = sd.meta()

st.title("Cat bond holdings monitor", anchor=False)
st.caption(
    f"Stone Ridge Reinsurance Risk Premium Interval Fund (SEC CIK 1581005) · event-linked bonds only · "
    f"{meta['n_periods']} quarter-ends from N-PORT and shareholder-report filings · latest "
    f"{sd.qlabel(latest.period_date)} · snapshot {meta['generated_at'][:10]}"
)

st.caption(
    "Latest quarter-end; arrows show the change from the prior quarter-end, lines the full history. "
    "Coupon margin is value-weighted; price is total fair value ÷ total par."
)
k1, k2, k3, k4, k5 = st.columns(5)
with k1:
    st.metric(
        "Cat bond book",
        sd.usd_m(latest.catbond_value_usd),
        f"{(latest.catbond_value_usd / prev.catbond_value_usd - 1) * 100:+.1f}%",
        delta_color="off",
        border=True,
        chart_data=(bs.catbond_value_usd / 1e6).round(1).tolist(),
        chart_type="area",
    )
with k2:
    st.metric(
        "Share of fund NAV",
        f"{latest.catbond_pct_nav:.1f}%",
        f"{latest.catbond_pct_nav - prev.catbond_pct_nav:+.1f} pp",
        delta_color="off",
        border=True,
        chart_data=bs.catbond_pct_nav.round(1).tolist(),
        chart_type="line",
    )
with k3:
    st.metric(
        "Bonds held",
        int(latest.n_bonds),
        int(latest.n_bonds - prev.n_bonds),
        delta_color="off",
        border=True,
        chart_data=bs.n_bonds.tolist(),
        chart_type="bar",
    )
with k4:
    st.metric(
        "Coupon margin",
        f"{latest.wavg_spread_bps:.0f} bps",
        f"{latest.wavg_spread_bps - prev.wavg_spread_bps:+.0f} bps",
        delta_color="off",
        border=True,
        chart_data=bs.wavg_spread_bps.round(0).tolist(),
        chart_type="line",
    )
with k5:
    st.metric(
        "Price (value ÷ par)",
        f"{latest.par_price_pct:.1f}",
        f"{latest.par_price_pct - prev.par_price_pct:+.1f}",
        delta_color="off",
        border=True,
        help="Total fair value ÷ total principal, per 100 of par. Written-down bonds count at their full par, "
        "so this falls when bonds take losses; a value-weighted average price would barely move.",
        chart_data=bs.par_price_pct.round(1).tolist(),
        chart_type="line",
    )

left, right = st.columns(2)
with left, st.container(border=True):
    st.markdown("**Cat bond book value**")
    st.caption("Fair value of event-linked bonds, $ millions")
    sd.chart(
        sd.line_spec(
            bs.assign(value_m=bs.catbond_value_usd / 1e6),
            "quarter",
            {"value_m": "Book"},
            "$m",
            "%,.0f",
            events=sd.ian_marker(bs.quarter),
        ),
        height=300,
        alt="Book peaked at 681 million dollars in April 2020, fell to 195 million by January 2023 and was 283 million in July 2026",
    )
with right, st.container(border=True):
    st.markdown("**Share of fund net assets**")
    st.caption(
        "Event-linked bonds as % of NAV; the rest is quota shares, other reinsurance-related securities and cash"
    )
    sd.chart(
        sd.line_spec(bs, "quarter", {"catbond_pct_nav": "% of NAV"}, "% NAV", "%.1f"),
        height=300,
        alt="Event-linked bonds rose from 11 percent of NAV in 2019 to about 20 percent from April 2020 on",
    )

ian = sd.table("ian_by_group").set_index("group")
panel = sd.table("ian_panel")  # every bond held on both dates: the dollar impact keeps written-down bonds
seasons = sd.table("ian_seasons")
other = seasons[(seasons.group == "treated") & (seasons.season != 2022)].set_index("season").mean_d_price
sh = sd.table("spread_history").set_index("period_date")
peak = sh.new_wavg_spread_bps.where(sh.new_n_bonds >= 5).idxmax()
with st.container(border=True):
    st.markdown("**What the filings show**")
    st.markdown(
        f"""
- The fund's cat bond book is **{sd.usd_m(latest.catbond_value_usd)}** across **{int(latest.n_bonds)}** bonds,
  {latest.catbond_pct_nav:.1f}% of NAV. The rest of the fund is quota shares, other reinsurance-related securities
  (preference shares, participation notes) and short-term investments.
- **Hurricane Ian** (landfall 2022-09-28): bonds held from July 31 to October 31 2022 lost
  **{sd.usd_m(-panel.d_value_usd.sum())}** of value,
  {sd.usd_m(-panel.loc[panel.group == "treated", "d_value_usd"].sum())} of it in US windstorm / multiperil bonds,
  whose marks fell {abs(ian.loc["treated", "mean_d_price"]):.1f} points on average (bonds priced 80 or more
  before the storm).
  In the same quarter of the other seasons the mean change ranged from {other.min():+.1f} ({other.idxmin()}) to
  {other.max():+.1f} points ({other.idxmax()}).
- The book has diversified: {int(latest.n_bonds)} bonds now against {int(bs.n_bonds.min())} at the low point.
  Coupon margins on new purchases peaked at {sh.new_wavg_spread_bps[peak]:.0f} bps ({sd.qlabel(peak)[:7]}); the
  whole book's margin is {latest.wavg_spread_bps:.0f} bps.
"""
    )
