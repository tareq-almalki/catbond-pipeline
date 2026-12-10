import snapshot_data as sd
import streamlit as st

dq = sd.table("dq_latest")
issues = sd.table("reconcile_issues")
st.title("Data quality", anchor=False)
st.caption(f"Checks from the latest pipeline run ({dq.run_at.max():%Y-%m-%d %H:%M} UTC)")

summary = (
    dq.groupby(["check_name", "severity"], as_index=False)
    .agg(checks=("passed", "size"), failed=("passed", lambda s: int((~s).sum())))
    .sort_values(["severity", "check_name"])
)
with st.container(horizontal=True):
    for sev in ("critical", "warning", "info"):
        sub = summary[summary.severity == sev]
        st.metric(f"{sev.title()} checks failed", f"{sub.failed.sum()} of {sub.checks.sum()}", border=True)
    st.metric("Reconcile issues logged", len(issues), border=True)

with st.container(border=True):
    st.markdown("**Checks**")
    st.dataframe(
        summary,
        hide_index=True,
        column_config={"check_name": "Check", "severity": "Severity", "checks": "Runs", "failed": "Failed"},
        alt="Every data-quality check with its number of runs and failures",
    )
    only_failed = st.toggle("Show failed checks only", value=False)
    detail = dq[~dq.passed] if only_failed else dq
    st.dataframe(
        detail[["check_name", "severity", "period_date", "passed", "detail"]],
        hide_index=True,
        column_config={
            "check_name": "Check",
            "severity": "Severity",
            "period_date": st.column_config.DateColumn("Quarter-end"),
            "passed": "Passed",
            "detail": "Detail",
        },
        alt="Result of each data-quality check for each quarter-end",
    )

with st.container(border=True):
    st.markdown("**Reconciliation issues between the XML and the schedule**")
    st.caption(
        "Rows in one source that could not be matched to the other, and matched rows whose values or "
        "currencies disagree. Unmatched XML rows are kept out of the holdings table."
    )
    kinds = sorted(issues.issue.unique())
    pick = st.multiselect("Issue type", kinds, default=kinds)
    st.dataframe(
        issues[issues.issue.isin(pick)][["period_date", "side", "issue", "raw_text", "detail"]],
        hide_index=True,
        column_config={
            "period_date": st.column_config.DateColumn("Quarter-end"),
            "side": "Source",
            "issue": "Issue",
            "raw_text": "Raw text",
            "detail": "Detail",
        },
        alt="Reconciliation issues logged by the load stage",
    )

bs = sd.with_label(sd.table("book_summary"))
left, right = st.columns([1, 2])
with left, st.container(border=True):
    st.markdown("**Deal metadata coverage**")
    st.caption("% of the cat bond book (by value) with any matched deal metadata")
    st.echarts_chart(
        sd.line_spec(bs, "quarter", {"metadata_coverage_pct": "Coverage"}, "% of book", "%.1f"),
        height=300,
        alt="Metadata covers under a third of the latest book and less of earlier quarters",
    )
with right, st.container(border=True):
    md = sd.table("deal_metadata")
    st.markdown(f"**Curated deal metadata ({len(md)} rows, none verified yet)**")
    st.caption("Proposed from public pages; each row needs a human check against its source before use")
    st.dataframe(
        md[
            [
                "deal_name",
                "class",
                "source_url",
                "expected_loss_pct",
                "attachment_prob_pct",
                "trigger_type",
                "sponsor",
            ]
        ],
        hide_index=True,
        column_config={
            "deal_name": "Deal",
            "class": "Class",
            "sponsor": "Sponsor",
            "trigger_type": "Trigger",
            "expected_loss_pct": st.column_config.NumberColumn("EL %", format="%.2f"),
            "attachment_prob_pct": st.column_config.NumberColumn("Attach. prob. %", format="%.2f"),
            "source_url": st.column_config.LinkColumn("Source", display_text="open"),
        },
        alt="Deal metadata rows with their source links",
    )
