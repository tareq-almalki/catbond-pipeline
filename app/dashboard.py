"""Cat bond holdings dashboard. Run: streamlit run app/dashboard.py"""

import streamlit as st

st.set_page_config(layout="wide", page_icon=":material/waves:")

pages = [
    st.Page("app_pages/overview.py", title="Overview", icon=":material/dashboard:", default=True),
    st.Page("app_pages/exposure.py", title="Exposure", icon=":material/pie_chart:"),
    st.Page("app_pages/marks.py", title="Marks", icon=":material/show_chart:"),
    st.Page("app_pages/ian.py", title="Hurricane Ian", icon=":material/storm:"),
    st.Page("app_pages/scenarios.py", title="Scenarios", icon=":material/tune:"),
    st.Page("app_pages/optimizer.py", title="Optimizer", icon=":material/insights:"),
    st.Page("app_pages/quality.py", title="Data quality", icon=":material/verified:"),
]
st.navigation(pages).run()
