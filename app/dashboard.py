"""Cat bond holdings dashboard. Run: streamlit run app/dashboard.py"""

import snapshot_data as sd
import streamlit as st

st.set_page_config(layout="wide", page_icon=":material/waves:")

names = sd.fund_names()
with st.sidebar:
    fund = st.selectbox(
        "Fund",
        list(names),
        format_func=names.get,
        key="fund",
        bind="query-params",
        help="Stone Ridge has the full v1 analysis (printed schedules, scenarios, optimizer). Other funds "
        "come from the SEC's N-PORT data sets: python -m catbond.pipeline fund <series ID | CIK | ticker>.",
    )

if fund == sd.STONE_RIDGE:
    pages = [
        st.Page("app_pages/overview.py", title="Overview", icon=":material/dashboard:", default=True),
        st.Page("app_pages/exposure.py", title="Exposure", icon=":material/pie_chart:"),
        st.Page("app_pages/marks.py", title="Marks", icon=":material/show_chart:"),
        st.Page("app_pages/ian.py", title="Hurricane Ian", icon=":material/storm:"),
        st.Page("app_pages/scenarios.py", title="Scenarios", icon=":material/tune:"),
        st.Page("app_pages/optimizer.py", title="Optimizer", icon=":material/insights:"),
        st.Page("app_pages/quality.py", title="Data quality", icon=":material/verified:"),
    ]
else:
    pages = [
        st.Page(
            "app_pages/fund.py",
            title="Fund",
            icon=":material/account_balance:",
            default=True,
            help="Another fund's cat bond book from the SEC's N-PORT data sets: size, exposure, top "
            "holdings, marks and, where its reports straddle landfall, Hurricane Ian.",
        )
    ]
st.navigation(pages).run()
