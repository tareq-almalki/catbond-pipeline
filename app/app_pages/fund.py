"""Another fund's cat bond book, from the market marts (python -m catbond.pipeline fund <id>; Phase 11)."""

import pandas as pd
import snapshot_data as sd
import streamlit as st

key = st.session_state["fund"]
meta = sd.fund_meta(key)
bs = sd.with_label(sd.fund_table(key, "book_summary").sort_values("period_date"))
latest = bs.iloc[-1]
prev = bs.iloc[-2] if len(bs) > 1 else latest

st.title(meta["name"], anchor=False)
ident = f"series {meta['series_id']}" if meta.get("series_id") else f"CIK {meta['cik']}"
st.caption(
    f"SEC {ident} · cat bonds found by the screener in the SEC's N-PORT data sets · {meta['n_periods']} reports, "
    f"{meta['first_period']} to {meta['latest_period']} · built {meta['generated_at'][:10]}"
)
with st.expander("What this view can and can't show", icon=":material/info:"):
    st.markdown(
        "This fund's view comes from the N-PORT data sets, not from printed schedules of investments, so:\n"
        + "".join(f"- **{k}**: {v}\n" for k, v in meta["not_in_nport"].items())
        + f"- **Prices**: value ÷ principal, per 100 of par. {meta.get('n_price_not_par', 0)} holdings report a "
        "balance that is not their par (sidecar notes such as Sector Re V); their price is left blank.\n"
        "- Scenarios, the optimizer and the data-quality page need Stone Ridge's printed schedules and deal "
        "metadata; they are shown for Stone Ridge only."
    )

k1, k2, k3, k4 = st.columns(4)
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
        "Price (value ÷ par)",
        "—" if pd.isna(latest.par_price_pct) else f"{latest.par_price_pct:.1f}",
        None
        if pd.isna(latest.par_price_pct - prev.par_price_pct)
        else f"{latest.par_price_pct - prev.par_price_pct:+.1f}",
        delta_color="off",
        border=True,
        help="Total fair value ÷ total principal, per 100 of par.",
    )

left, right = st.columns(2)
with left, st.container(border=True):
    st.markdown("**Cat bond book value**")
    st.caption("Fair value of the holdings the screener flags, $ millions, at each report date")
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
        alt=f"Cat bond book of {meta['name']} by report date",
    )
with right, st.container(border=True):
    st.markdown("**Share of fund net assets**")
    st.caption("Cat bonds as % of the fund's net assets")
    sd.chart(
        sd.line_spec(bs, "quarter", {"catbond_pct_nav": "% of NAV"}, "% NAV", "%.1f"),
        height=300,
        alt=f"Cat bonds as a share of {meta['name']}'s net assets by report date",
    )

peril = sd.with_label(sd.fund_table(key, "peril_mix"))
region = sd.with_label(sd.fund_table(key, "region_mix"))
classified = 100 - peril[peril.peril == "Unclassified"].groupby("quarter").pct_book.sum()
share_now = classified.get(bs.quarter.iloc[-1], 100.0)
left, right = st.columns(2)
with left, st.container(border=True):
    st.markdown("**Peril mix**")
    st.caption(
        f"% of book; a bond's peril comes from Stone Ridge's schedules when Stone Ridge has held it, else "
        f"Unclassified. Classified now: {share_now:.0f}% of value"
    )
    sd.chart(
        sd.stacked_share_spec(peril, "peril", "pct_book", 6, "% of book"),
        height=320,
        alt="Peril shares of the book over time",
    )
with right, st.container(border=True):
    st.markdown("**Region mix**")
    st.caption("% of book, same source and gaps as the peril mix")
    sd.chart(
        sd.stacked_share_spec(region, "region", "pct_book", 6, "% of book"),
        height=320,
        alt="Region shares of the book over time",
    )

with st.container(border=True):
    st.markdown(f"**Largest holdings, {meta['latest_period']}**")
    top = sd.fund_table(key, "top_holdings_latest")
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
            "fair_value_usd": st.column_config.NumberColumn("Value", format="dollar"),
            "pct_nav": st.column_config.NumberColumn("% NAV", format="%.2f"),
            "price_pct": st.column_config.NumberColumn("Price", format="%.2f"),
            "spread_bps": st.column_config.NumberColumn(
                "Margin (bps)", format="%.0f", help="Annualized coupon minus the 3-month T-bill, USD floaters"
            ),
            "maturity_date": st.column_config.DateColumn("Maturity"),
        },
    )

marks = sd.fund_table(key, "mark_history")
with st.container(border=True):
    st.markdown("**One bond's marks over time**")
    labels = marks.drop_duplicates("bond_id").set_index("bond_id").description.sort_values()
    bond = st.selectbox(
        "Bond", labels.index, format_func=lambda b: f"{labels[b]} ({b})", key="fund_mark_bond"
    )
    one = sd.with_label(marks[marks.bond_id == bond].dropna(subset=["price_pct"]))
    if one.empty:
        st.caption("No price per 100 of par for this holding.")
    else:
        sd.chart(
            sd.line_spec(one, "quarter", {"price_pct": "Price"}, "price", "%.2f"),
            height=260,
            alt=f"Price of {labels[bond]} at each report date",
        )

ian = meta.get("ian")
with st.container(border=True):
    st.markdown("**Hurricane Ian (landfall 2022-09-28)**")
    if not ian:
        st.caption("This fund has no reports either side of landfall with a cat bond held at both.")
    else:
        w = meta["ian_windows"]
        st.caption(
            f"Bonds held at both of this fund's reports around landfall ({w['pre']} and {w['post']}); groups by "
            "region and peril; mark changes for bonds priced 80 or more before the storm, as in v1."
        )
        c1, c2, c3 = st.columns(3)
        c1.metric("Bonds held at both", ian["constant_set_n"], border=True)
        c2.metric("Change in their value", sd.usd_m(ian["constant_set_d_value_usd"]), border=True)
        c3.metric("As % of net assets", f"{ian['constant_set_d_value_pct_nav']:+.2f}%", border=True)
        by = sd.fund_table(key, "ian_by_group").assign(group=lambda d: d.group.map(sd.GROUP_LABELS))
        st.dataframe(
            by[["group", "n_bonds", "mean_d_price", "median_d_price", "d_value_usd"]],
            hide_index=True,
            column_config={
                "group": "Group",
                "n_bonds": "Bonds",
                "mean_d_price": st.column_config.NumberColumn("Mean change (pts)", format="%+.1f"),
                "median_d_price": st.column_config.NumberColumn("Median change (pts)", format="%+.1f"),
                "d_value_usd": st.column_config.NumberColumn("Value change", format="dollar"),
            },
        )
