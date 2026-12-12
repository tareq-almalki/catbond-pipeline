import pandas as pd
import snapshot_data as sd
import streamlit as st

panel = sd.table("ian_panel")
clean = panel[~panel.impaired_pre]
by = sd.table("ian_by_group").set_index("group")
tests = sd.meta()["ian_tests"]
seasons = sd.table("ian_seasons")

st.title("Hurricane Ian event study", anchor=False)
st.caption(
    "Landfall in southwest Florida on 2022-09-28. Marks at 2022-07-31 (before) and 2022-10-31 (after) for the "
    f"{len(panel)} event-linked bonds held on both dates, so trades between the two snapshots cannot move the result. "
    f"Group statistics leave out the {int(panel.impaired_pre.sum())} bonds already priced below 80 before the storm "
    "(written down for earlier events); the dollar impact keeps them."
)

nav = float(panel.net_assets_usd_pre.iloc[0])  # schedule TOTAL NET ASSETS at 2022-07-31
with st.container(horizontal=True):
    st.metric("Book impact (held on both dates)", sd.usd_m(panel.d_value_usd.sum()), border=True)
    st.metric("Impact, % of NAV", f"{100 * panel.d_value_usd.sum() / nav:.2f}%", border=True)
    st.metric(
        "US wind / multiperil: mean change", f"{by.loc['treated', 'mean_d_price']:.1f} pts", border=True
    )
    st.metric(
        "US wind / multiperil marked down ≥ 5 pts",
        f"{100 * by.loc['treated', 'share_marked_down_5pts']:.0f}%",
        border=True,
    )

with st.container(border=True):
    st.markdown("**Mark change by group, Jul 31 → Oct 31 2022**")
    st.caption("Each dot is a bond; price points of par. Hover for the bond name.")
    pts = clean.assign(group_label=clean.group.map(sd.GROUP_LABELS))[
        ["group_label", "d_price", "description_pre", "price_pct_pre", "price_pct_post"]
    ]
    st.echarts_chart(
        {
            "tooltip": {
                "trigger": "item",
                "formatter": "{@description_pre}<br/>{@price_pct_pre} → {@price_pct_post}",
            },
            "dataset": {"source": pts},
            "xAxis": {
                "type": "category",
                "data": list(sd.GROUP_LABELS.values()),
                "axisLabel": {"interval": 0},
            },
            "yAxis": {"type": "value", "name": "change, pts"},
            "grid": {"left": 60, "right": 20, "top": 40, "bottom": 40},
            "series": [
                {
                    "type": "scatter",
                    "encode": {"x": "group_label", "y": "d_price"},
                    "symbolSize": 10,
                    "itemStyle": {"opacity": 0.6},
                }
            ],
        },
        height=360,
        alt="Most bonds moved less than 5 points; eight US windstorm, multiperil and flood bonds fell 31 to 78 points",
    )
with st.container(border=True):
    st.markdown("**By group**")
    tbl = by.reset_index().assign(group=lambda d: d.group.map(sd.GROUP_LABELS))
    st.dataframe(
        tbl[
            [
                "group",
                "n_bonds",
                "mean_d_price",
                "median_d_price",
                "p10_d_price",
                "d_value_usd",
                "vw_rel_change",
            ]
        ],
        hide_index=True,
        column_config={
            "group": "Group",
            "n_bonds": "Bonds",
            "mean_d_price": st.column_config.NumberColumn("Mean (pts)", format="%.1f"),
            "median_d_price": st.column_config.NumberColumn("Median", format="%.1f"),
            "p10_d_price": st.column_config.NumberColumn("10th pct", format="%.1f"),
            "d_value_usd": st.column_config.NumberColumn("Value change ($)", format="compact"),
            "vw_rel_change": st.column_config.NumberColumn("Value-weighted", format="percent"),
        },
        alt="US flood bonds fell most; US wind and multiperil fell on average; control fell slightly",
    )
    st.caption(
        f"US wind / multiperil vs earthquake & non-US, mean change {tests['treated_minus_control_mean']:+.1f} pts: "
        f"Welch t-test p = {tests['welch_p']:.3f} (p = {tests['all_bonds_welch_p']:.2f} if the written-down bonds "
        f"are kept). A rank test finds no shift in the typical bond (one-sided Mann-Whitney p = "
        f"{tests['mann_whitney_p_one_sided']:.2f}): the gap in means comes from a few large markdowns."
    )

with st.container(border=True):
    st.markdown("**Same quarter in every wind season**")
    st.caption(
        "Mean mark change Jul 31 → Oct 31, bonds held on both dates and priced 80 or more at the start. Marks "
        "normally rise through the season as risk elapses; labels name each season's major US landfalls."
    )
    wide = seasons.pivot_table(index="season", columns="group", values="mean_d_price").reset_index()
    wide["season"] = wide.season.astype(str)
    events = seasons.drop_duplicates("season").set_index("season").events
    wide["events"] = wide.season.map(lambda s: events[int(s)])
    st.echarts_chart(
        {
            "tooltip": {"trigger": "axis", "valueFormatter": "%.1f"},
            "legend": {"top": 0},
            "dataset": {"source": wide[["season", "treated", "control", "events"]]},
            "xAxis": {"type": "category"},
            "yAxis": {"type": "value", "name": "mean change, pts"},
            "grid": {"left": 60, "right": 20, "top": 40, "bottom": 40},
            "series": [
                {
                    "type": "bar",
                    "name": sd.GROUP_LABELS["treated"],
                    "encode": {"x": "season", "y": "treated"},
                },
                {
                    "type": "bar",
                    "name": sd.GROUP_LABELS["control"],
                    "encode": {"x": "season", "y": "control"},
                },
            ],
        },
        height=320,
        alt="US windstorm and multiperil marks fell 6.7 points on average in 2022 and 1.5 in 2021 (Ida); in the other five seasons they rose 1.5 to 3.1 points",
    )
    st.dataframe(
        wide[["season", "events"]],
        hide_index=True,
        column_config={"season": "Season", "events": "Major US landfalls"},
        alt="Major US hurricane landfalls in each season",
    )

left, right = st.columns(2)
with left, st.container(border=True):
    st.markdown("**Largest markdowns**")
    md = sd.table("ian_largest_markdowns")
    st.dataframe(
        md[["description", "peril", "price_pct_pre", "price_pct_post", "d_price", "d_value_usd"]],
        hide_index=True,
        column_config={
            "description": "Bond",
            "peril": "Peril",
            "price_pct_pre": st.column_config.NumberColumn("Jul-22", format="%.1f"),
            "price_pct_post": st.column_config.NumberColumn("Oct-22", format="%.1f"),
            "d_price": st.column_config.NumberColumn("Change", format="%.1f"),
            "d_value_usd": st.column_config.NumberColumn("Value change ($)", format="compact"),
        },
        alt="FloodSmart Re 2020 Class B fell most in price, 78 points; the two Kilimanjaro III Re classes lost most in value, 8.6 million dollars together",
    )
with right, st.container(border=True):
    st.markdown("**Recovery (median price of bonds still held)**")
    st.caption("Bonds priced 80 or more before the storm; each median covers only the bonds still held then")
    rec = sd.table("ian_recovery").assign(group=lambda d: d.group.map(sd.GROUP_LABELS))
    st.dataframe(
        rec,
        hide_index=True,
        column_config={
            "group": "Group",
            "price_pct_pre": st.column_config.NumberColumn("Jul-22", format="%.1f"),
            "price_pct_post": st.column_config.NumberColumn("Oct-22", format="%.1f"),
            "price_2023_01": st.column_config.NumberColumn("Jan-23", format="%.1f"),
            "price_2023_04": st.column_config.NumberColumn("Apr-23", format="%.1f"),
            "n_held_pct_pre": None,
            "n_held_pct_post": None,
            "n_held_2023_01": "Held Jan-23",
            "n_held_2023_04": "Held Apr-23",
        },
        alt="US windstorm and multiperil marks kept falling into January 2023 and partly recovered by April",
    )

h = sd.table("holdings")
post = h[h.period_date == pd.Timestamp("2022-10-31")]
low = post[post.price_pct < 80]
st.info(
    "Quarterly marks only: no intra-quarter path. Marks are the fund's own fair values as filed: Level 2 for most "
    f"bonds, but {int((low.fair_value_level.astype(str) == '3').sum())} of the {len(low)} bonds below 80 at 2022-10-31 were "
    "Level 3. The control group also fell slightly, consistent with market-wide repricing after Ian. Group labels "
    "come from the schedule's region and peril headings.",
    title="Caveats",
    icon=":material/info:",
)
