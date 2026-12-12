import pandas as pd
import snapshot_data as sd
import streamlit as st

periods = sd.period_labels()
st.title("Exposure", anchor=False)
period = st.select_slider(
    "Quarter-end", options=periods, value=periods[-1], key="period", bind="query-params"
)
pdate = pd.Timestamp(period)

peril = sd.with_label(sd.table("peril_mix"))
with st.container(border=True):
    st.markdown("**Peril mix over time**")
    st.caption("Share of the cat bond book by fair value; perils beyond the top five fold into Other")
    st.echarts_chart(
        sd.stacked_share_spec(peril, "peril", "pct_book", 5, "% of book"),
        height=340,
        alt="Windstorm share rose from 14 to 35 percent while multiperil fell from 64 to 43 percent since 2019",
    )

rp = sd.table("region_peril")
rp = rp[rp.period_date == pdate]
top_rp = rp.loc[rp.pct_book.idxmax()]
regions = rp.groupby("region").fair_value_usd.sum().sort_values().index.tolist()  # largest at the top
perils = rp.groupby("peril").fair_value_usd.sum().sort_values(ascending=False).index.tolist()
cells = [
    [perils.index(r.peril), regions.index(r.region), round(float(r.pct_book), 1)] for r in rp.itertuples()
]
with st.container(border=True):
    st.markdown(f"**Region × peril, {period}**")
    st.caption(
        "% of the cat bond book by fair value; regions and perils as the schedule's headings name them"
    )
    st.echarts_chart(
        {
            "tooltip": {"position": "top", "formatter": "{c}"},
            "xAxis": {
                "type": "category",
                "data": perils,
                "splitArea": {"show": True},
                "axisLabel": {"interval": 0, "rotate": 25},
            },
            "yAxis": {"type": "category", "data": regions, "splitArea": {"show": True}},
            "visualMap": {
                "min": 0,
                "max": float(rp.pct_book.max()),
                "calculable": True,
                "orient": "horizontal",
                "left": "center",
                "bottom": 0,
                "text": ["% of book", ""],
            },
            "grid": {"left": 10, "right": 30, "top": 10, "bottom": 70},
            "series": [
                {
                    "type": "heatmap",
                    "name": "% of book",
                    "data": cells,
                    "label": {"show": True, "formatter": "{@[2]}"},
                    "itemStyle": {"borderColor": "#fff", "borderWidth": 2},
                }
            ],
        },
        height=170 + 34 * len(regions),
        alt=f"Share of the book by region and peril at {period}; largest: {top_rp.region} {top_rp.peril.lower()}, {top_rp.pct_book:.0f} percent",
    )

conc = sd.with_label(sd.table("concentration"))
c0, c1, c2 = st.columns(3)
with c0, st.container(border=True):
    st.markdown(f"**Maturity ladder, {period}**")
    st.caption("Fair value by year of scheduled maturity, $ millions")
    ml = sd.table("maturity_ladder")
    ml = ml[ml.period_date == pdate].assign(
        year=lambda d: d.maturity_year.astype(int).astype(str), value_m=lambda d: d.fair_value_usd / 1e6
    )
    big = ml.loc[ml.value_m.idxmax()]
    st.echarts_chart(
        {
            "tooltip": {"trigger": "axis", "valueFormatter": "%,.1f"},
            "dataset": {"source": ml[["year", "value_m"]]},
            "xAxis": {"type": "category"},
            "yAxis": {"type": "value", "name": "$m"},
            "grid": {"left": 55, "right": 20, "top": 40, "bottom": 40},
            "series": [{"type": "bar", "name": "Fair value", "encode": {"x": "year", "y": "value_m"}}],
        },
        height=260,
        alt=f"Fair value by maturity year at {period}; largest year {big.year}, {big.value_m:,.0f} million dollars",
    )
with c1, st.container(border=True):
    st.markdown("**Effective number of bonds**")
    st.caption("1 / Herfindahl index of bond weights within the book")
    st.echarts_chart(
        sd.line_spec(conc, "quarter", {"effective_n": "Effective N"}, "bonds", "%.0f"),
        height=260,
        alt="Effective number of bonds fell from about 52 in 2019 to 34 in April 2022 and rose to 167 by July 2026",
    )
with c2, st.container(border=True):
    st.markdown("**Top-10 bonds, % of book**")
    st.caption("Share of the ten largest positions")
    st.echarts_chart(
        sd.line_spec(conc, "quarter", {"top10_pct": "Top 10"}, "% of book", "%.1f"),
        height=260,
        alt="The ten largest bonds rose from 32 percent of the book in 2019 to 45 percent in April 2022, then fell to 13 percent by July 2026",
    )

sh = sd.with_label(sd.table("spread_history"))
with st.container(border=True):
    st.markdown("**Coupon margin over the floating index**")
    st.caption(
        "Value-weighted, bps. New purchases: bonds acquired in the quarter and not held at the previous "
        "quarter-end (shown when at least five were bought). Margins over T-bill, money-market and other "
        "floating indices are averaged together. Zero-margin discount notes and fixed coupons excluded."
    )
    sh = sh.assign(new_spread=sh.new_wavg_spread_bps.where(sh.new_n_bonds >= 5))
    spec = sd.line_spec(sh, "quarter", {"book_wavg_spread_bps": "Whole book"}, "bps", "%.0f")
    spec["legend"] = {"top": 0}
    spec["dataset"]["source"] = sh[["quarter", "book_wavg_spread_bps", "new_spread"]]
    spec["series"].append(
        {
            "type": "scatter",
            "name": "New purchases",
            "encode": {"x": "quarter", "y": "new_spread"},
            "symbolSize": 9,
        }
    )
    st.echarts_chart(
        spec,
        height=320,
        alt="Book margin rose from about 600 bps in 2019 to 814 bps in 2024 and 2025, then eased to 727; new purchases peaked at 974 bps in July 2024",
    )

with st.container(border=True):
    st.markdown(f"**Largest holdings, {period}**")
    h = sd.table("holdings")
    top = h[h.period_date == pdate].nlargest(15, "fair_value_usd")
    st.dataframe(
        top[
            [
                "description",
                "region",
                "peril",
                "fair_value_usd",
                "pct_nav",
                "price_pct",
                "spread_bps",
                "maturity_date",
            ]
        ],
        hide_index=True,
        column_config={
            "description": "Bond",
            "region": "Region",
            "peril": "Peril",
            "fair_value_usd": st.column_config.NumberColumn("Fair value ($)", format="compact"),
            "pct_nav": st.column_config.NumberColumn("% NAV", format="%.2f"),
            "price_pct": st.column_config.NumberColumn("Price", format="%.1f"),
            "spread_bps": st.column_config.NumberColumn("Margin (bps)", format="%.0f"),
            "maturity_date": st.column_config.DateColumn("Maturity"),
        },
        alt=f"Fifteen largest cat bond positions at {period}",
    )
