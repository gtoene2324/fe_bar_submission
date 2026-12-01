"""Data and service calls for the PIIA tracker app: Lakebase reads, Genie (as the signed-in user), briefing model.

All connection details come from the app's resources at run time. The Lakebase login is short-lived OAuth minted
for the app service principal; nothing sensitive is stored in code or config.
"""
import os

import pandas as pd
import psycopg
import streamlit as st
from databricks.sdk import WorkspaceClient
from databricks.sdk.service.serving import ChatMessage, ChatMessageRole

w = WorkspaceClient()  # app service principal


@st.cache_resource(ttl=2700)  # the Lakebase OAuth login lasts about an hour; reconnect well before it expires
def pg() -> psycopg.Connection:
    login = w.postgres.generate_database_credential(endpoint=os.environ["LAKEBASE_ENDPOINT"])
    return psycopg.connect(host=os.environ["PGHOST"], dbname=os.environ["PGDATABASE"], user=os.environ["PGUSER"],
                           password=login.token, sslmode="require", autocommit=True)


def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    with pg().cursor() as cur:
        cur.execute(sql, params)
        return pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])


def user_access(email: str) -> pd.DataFrame:
    """Entitlements: the synced copy of ref_user_access, which also drives the UC ABAC policies."""
    return query("SELECT role, region FROM nps_capital.lb_user_access WHERE principal = %s", (email,))


@st.cache_data(ttl=600)
def projects() -> pd.DataFrame:
    """Current projects with their AI cost forecast (forecast columns are null for completed projects)."""
    df = query("SELECT s.*, f.predicted_overrun_pct, f.predicted_eac, f.predicted_funding_gap, f.risk_level, f.rationale "
               "FROM nps_capital.lb_project_scorecard s LEFT JOIN nps_capital.lb_cost_forecast f USING (project_id)")
    num = ["appropriated_amount", "baseline_budget", "contract_value", "outlaid", "obligated", "reported_funds_request",
           "pct_complete", "pct_spent", "predicted_overrun_pct", "predicted_eac", "predicted_funding_gap"]
    df[num] = df[num].astype(float)
    return df


def briefing(prompt: str) -> str:
    """Call the briefing model. Claude may return content blocks (reasoning + text); keep only the text."""
    out = w.serving_endpoints.query(name=os.environ["SERVING_ENDPOINT"],
                                    messages=[ChatMessage(role=ChatMessageRole.USER, content=prompt)])
    content = out.choices[0].message.content
    if isinstance(content, list):
        content = "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return content.strip()


def ask_genie(question: str, user_auth: str | None) -> list:
    """Ask Genie as the signed-in user (UC policies apply to them). Returns [(text, sql, DataFrame), ...]."""
    client = WorkspaceClient(host=w.config.host, token=user_auth, auth_type="pat") if user_auth else w
    space = os.environ["GENIE_SPACE_ID"]
    msg = client.genie.start_conversation_and_wait(space_id=space, content=question)
    parts = []
    for att in msg.attachments or []:
        text = att.text.content if att.text else None
        sql, table = None, None
        if att.query:
            res = client.genie.get_message_attachment_query_result(
                space_id=space, conversation_id=msg.conversation_id, message_id=msg.message_id,
                attachment_id=att.attachment_id).statement_response
            sql = att.query.query
            table = pd.DataFrame(res.result.data_array or [], columns=[c.name for c in res.manifest.schema.columns])
        parts.append((text, sql, table))
    return parts
