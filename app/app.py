"""NPS PIIA Capital Program Tracker: Databricks App (Streamlit).

Executives see the funding gap before PMs report it; PMs see their projects ranked by risk; anyone can ask Genie.
Data: Lakebase synced tables (fast reads). Access: the signed-in user's row in lb_user_access, the same entitlement
table that drives the Unity Catalog ABAC policies. Genie runs as the signed-in user, so UC policies apply there too.
"""
import json
import os

import streamlit as st

import backend as db

st.set_page_config(page_title="PIIA Capital Program Tracker", layout="wide")
SAMPLES = ["Which region has the largest predicted funding gap?", "What are the top 5 projects by predicted funding gap?",
           "Compare reported funding requests with predicted funding gaps by region."]


COLS = {"project_id": "Project", "park_name": "Park", "region": "Region", "asset_type": "Asset",
        "pct_complete": st.column_config.ProgressColumn("Complete", min_value=0, max_value=100, format="%.0f%%"),
        "pct_spent": st.column_config.NumberColumn("Spent", format="%.0f%%"),
        "gap_m": st.column_config.NumberColumn("Predicted gap", format="$%.1fM"),
        "overrun": st.column_config.NumberColumn("Predicted overrun", format="%.0f%%"),
        "schedule_variance_days": st.column_config.NumberColumn("Slip (days)"),
        "risk_level": "Risk", "rationale": st.column_config.TextColumn("Why (AI rationale)", width="large")}


def md(text: str) -> str:
    """Escape $ so Streamlit markdown does not render dollar amounts as math."""
    return text.replace("$", "\\$")


def m(v: float) -> str:
    return f"${v / 1e6:,.1f}M"


# ---------- Who is this user? Same rules as the UC policies in src/03_governance.sql ----------
email = st.context.headers.get("x-forwarded-email") or os.environ.get("LOCAL_USER_EMAIL", "")
access = db.user_access(email)
if access.empty:
    st.error(f"No access is set up for {email or 'this user'}. Ask the program office to add you to ref_user_access.")
    st.stop()
role = "executive" if "executive" in set(access.role) else access.role.iloc[0]
regions = sorted(access.region) if role == "pm" else ["NER", "SER", "IMR", "PWR"]
df = db.projects()
df = df[df.region.isin(regions)].copy()
if role == "analyst":  # contract dollars rounded to the nearest $10M, as the UC column mask does
    df["contract_value"] = df.contract_value.round(-7)
active = df[df.status == "in_progress"]

st.title("Park Infrastructure Investment Act: Capital Program Tracker")
st.caption("National Park Service · synthetic data for demonstration · refreshed monthly by the Lakeflow pipeline")
st.sidebar.markdown(f"**Signed in:** {email}  \n**Role:** {role}  \n**Regions:** {', '.join(regions)}")
exec_tab, pm_tab, ask_tab = st.tabs(["Executive overview", "Project manager view", "Ask the data"])

# ---------- Executive overview ----------
with exec_tab:
    gap, asked = active.predicted_funding_gap.sum(), active.reported_funds_request.sum()
    short = int((active.predicted_funding_gap > 0).sum())
    st.subheader(md(f"Predicted shortfall {m(gap)} vs {m(asked)} requested: {m(gap - asked)} not yet visible to leadership"))
    cols = st.columns(5)
    for c, (label, value) in zip(cols, [("Appropriated", m(df.appropriated_amount.sum())), ("Outlaid", m(df.outlaid.sum())),
                                        ("PM-requested funds", m(asked)), ("Predicted funding gap", m(gap)),
                                        ("Projects short of funds", f"{short} of {len(active)}")]):
        c.metric(label, value)
    by_region = (active.groupby("region")[["reported_funds_request", "predicted_funding_gap"]].sum() / 1e6).round(1)
    by_region.columns = ["Requested by PMs ($M)", "Predicted gap ($M)"]
    st.markdown("**Funding gap by region: forecast vs what PMs have asked for**")
    st.bar_chart(by_region, stack=False, color=["#C0392B", "#8C9BAB"], horizontal=True)  # series sort A-Z: gap, requested
    top = active.nlargest(10, "predicted_funding_gap")
    st.markdown("**Ten projects that need a funding decision**")
    st.dataframe(top.assign(gap_m=top.predicted_funding_gap / 1e6, asset_type=top.asset_type.str.replace("_", " "))[
                     ["project_id", "park_name", "region", "asset_type", "pct_complete", "gap_m", "risk_level", "rationale"]],
                 hide_index=True, use_container_width=True, column_config=COLS)

    if st.button("Generate White House briefing", type="primary"):
        facts = {"program": "NPS Park Infrastructure Investment Act (PIIA)", "regions_in_scope": ", ".join(regions),
                 "appropriated": m(df.appropriated_amount.sum()), "spent_to_date": m(df.outlaid.sum()),
                 "requested_by_park_managers": m(asked), "predicted_funding_gap": m(gap),
                 "gap_not_yet_requested": m(gap - asked), "projects_short_of_funds": f"{short} of {len(active)} active",
                 "gap_by_region": {r: {"predicted_gap": m(v["Predicted gap ($M)"] * 1e6), "requested": m(v["Requested by PMs ($M)"] * 1e6)}
                                   for r, v in by_region.to_dict(orient="index").items()},
                 "top_projects": [{"project": f"{t.project_id} {t.park_name} {t.asset_type.replace('_', ' ')}",
                                   "predicted_gap": m(t.predicted_funding_gap), "why": t.rationale} for t in top.head(5).itertuples()]}
        prompt = ("You are a senior budget advisor to the NPS Director. Write a one-page memo to the White House Office "
                  "of Management and Budget on the PIIA program. Use ONLY the facts below and copy every dollar figure "
                  "exactly as written (they are already rounded). Format in Markdown: a bold one-line subject, then "
                  "sections '### Bottom line' (2 sentences), '### Where the gap is' (a 3-column table: Region, Predicted "
                  "gap, Requested), '### Decisions needed' (top 5 projects, one line each with the reason in plain words), "
                  "'### Recommended actions' (3 bullets). No horizontal rules, no caveats about rounding, no preamble, "
                  "under 350 words. Region codes: NER Northeast, SER Southeast, IMR Intermountain, PWR Pacific West. "
                  "Facts: " + json.dumps(facts))
        with st.spinner("Drafting briefing from program data..."):
            brief = db.briefing(prompt)
        st.markdown(md(brief))
        st.download_button("Download briefing (.md)", brief, file_name="piia_white_house_briefing.md")
        with st.expander("Facts the briefing was built from"):
            st.json(facts)

# ---------- Project manager view ----------
with pm_tab:
    region = st.selectbox("Region", regions) if len(regions) > 1 else regions[0]
    mine = active[active.region == region].sort_values("predicted_funding_gap", ascending=False)
    a, b, c = st.columns(3)
    a.metric("Active projects", len(mine))
    b.metric("Predicted gap", m(mine.predicted_funding_gap.sum()))
    c.metric("High risk", int((mine.risk_level == "high").sum()))
    st.dataframe(mine.assign(gap_m=mine.predicted_funding_gap / 1e6, overrun=mine.predicted_overrun_pct * 100,
                             asset_type=mine.asset_type.str.replace("_", " "))[
                     ["project_id", "park_name", "asset_type", "pct_complete", "pct_spent", "schedule_variance_days",
                      "overrun", "gap_m", "risk_level"]], hide_index=True, use_container_width=True, column_config=COLS)
    if not mine.empty:
        pick = st.selectbox("Project detail", mine.project_id)
        p = mine[mine.project_id == pick].iloc[0]
        st.markdown(md(f"**{p.project_id} · {p.park_name} · {p.asset_type.replace('_', ' ')}** ({p.risk_level} risk)  \n"
                    f"Budget {m(p.baseline_budget)} · appropriated {m(p.appropriated_amount)} · contract {m(p.contract_value)} · "
                    f"predicted cost at completion {m(p.predicted_eac)}  \n"
                    f"Latest risks: {p.risks or 'none reported'} · blocker: {p.blocker}  \n"
                    f"Why: {p.rationale}"))

# ---------- Ask the data (Genie, as the signed-in user) ----------
with ask_tab:
    st.caption("Answers come from the governed gold tables; Genie applies your Unity Catalog access.")
    picked = next((q for q in SAMPLES if st.button(q)), None)
    question = st.chat_input("Ask about funding gaps, overruns, risks, or spend") or picked
    if question:
        st.chat_message("user").write(question)
        with st.spinner("Genie is querying the data..."):
            parts = db.ask_genie(question, st.context.headers.get("x-forwarded-access-token"))
        with st.chat_message("assistant"):
            for text, sql, table in parts:
                if text:
                    st.markdown(md(text))
                if table is not None:
                    st.dataframe(table, hide_index=True)
                if sql:
                    with st.expander("SQL Genie generated"):
                        st.code(sql, language="sql")
