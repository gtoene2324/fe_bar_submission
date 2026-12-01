"""Phase 6: create or update the NPS PIIA Genie space, then benchmark it with 10 business questions.

Run locally:  ~/.ai-dev-kit/.venv/bin/python -I src/06_genie.py
Auth is the CLI profile's OAuth login. Genie answers as the caller, so the Phase 3 ABAC policies apply.
Grading: Genie's result passes when every expected label (region, project ID, risk) from the canonical SQL appears
in it and every expected number matches within 1% (raw, $M, or percent scaling).
"""
import json
import sys

from databricks.sdk import WorkspaceClient

PROFILE, WAREHOUSE = "fevm-cbp-classic", "301170f896918e45"
T = "gtoen_cbp_classic_o1qvi1_catalog.nps_capital."
TITLE = "NPS PIIA Capital Program"
SC, FG, RR, CF = (T + t for t in ("gold_project_scorecard", "gold_funding_gap", "gold_risk_register", "gold_cost_forecast"))

INSTRUCTIONS = [
    "Data covers National Park Service projects funded by the Park Infrastructure Investment Act (PIIA). Synthetic data.",
    "Regions: NER = Northeast, SER = Southeast, IMR = Intermountain, PWR = Pacific West.",
    "Active projects have status = 'in_progress'. gold_cost_forecast holds active projects only.",
    "Funding gap or shortfall means predicted_funding_gap in gold_cost_forecast (AI estimate of cost at completion "
    "minus appropriation). reported_funds_request is what park PMs have asked for so far; it lags the true gap.",
    "predicted_overrun_pct is a fraction (0.25 = 25%). pct_complete and pct_spent are 0-100.",
    "Overspent means outlaid > appropriated_amount in gold_project_scorecard.",
    "Show dollar totals in millions rounded to 1 decimal unless asked otherwise.",
]
EXAMPLES = [
    ("What is the predicted funding gap by region?",
     f"SELECT region, ROUND(SUM(predicted_funding_gap) / 1e6, 1) AS gap_m FROM {CF} GROUP BY region ORDER BY gap_m DESC"),
    ("Which active projects have the highest risk?",
     f"SELECT project_id, park_name, risk_level, predicted_overrun_pct, rationale FROM {CF} "
     "WHERE risk_level = 'high' ORDER BY predicted_overrun_pct DESC"),
    ("How do PM funding requests compare with the forecast gap?",
     f"SELECT f.region, ROUND(SUM(s.reported_funds_request) / 1e6, 1) AS requested_m, "
     f"ROUND(SUM(f.predicted_funding_gap) / 1e6, 1) AS predicted_gap_m FROM {CF} f "
     f"JOIN {SC} s ON s.project_id = f.project_id GROUP BY f.region ORDER BY predicted_gap_m DESC"),
    ("What are the open risks at Glacier?",
     f"SELECT project_id, risk, blocker FROM {RR} WHERE park_name = 'Glacier' ORDER BY project_id"),
]
BENCHMARK = [  # (question, canonical SQL)
    ("What is the total predicted funding gap across all active projects?", f"SELECT SUM(predicted_funding_gap) FROM {CF}"),
    ("Which region has the largest predicted funding gap?",
     f"SELECT region, SUM(predicted_funding_gap) g FROM {CF} GROUP BY region ORDER BY g DESC LIMIT 1"),
    ("How many active projects are predicted to be short of funds?", f"SELECT COUNT(*) FROM {CF} WHERE predicted_funding_gap > 0"),
    ("What are the top 5 projects by predicted funding gap?",
     f"SELECT project_id, predicted_funding_gap FROM {CF} ORDER BY predicted_funding_gap DESC LIMIT 5"),
    ("What is the total appropriated amount by region?", f"SELECT region, SUM(appropriated_amount) FROM {SC} GROUP BY region"),
    ("Which 2 risks appear most often in the risk register?",
     f"SELECT risk, COUNT(*) n FROM {RR} GROUP BY risk ORDER BY n DESC LIMIT 2"),
    ("How many projects have requested additional funds, and how much in total?",
     f"SELECT COUNT(*), SUM(reported_funds_request) FROM {SC} WHERE reported_funds_request > 0"),
    ("How many active projects have spent more than their appropriation?",
     f"SELECT COUNT(*) FROM {SC} WHERE status = 'in_progress' AND outlaid > appropriated_amount"),
    ("What is the average predicted overrun for water and wastewater projects?",
     f"SELECT AVG(predicted_overrun_pct) FROM {CF} WHERE asset_type = 'water_wastewater'"),
    ("Compare reported funding requests with predicted funding gaps by region.",
     f"SELECT f.region, SUM(s.reported_funds_request), SUM(f.predicted_funding_gap) FROM {CF} f "
     f"JOIN {SC} s ON s.project_id = f.project_id GROUP BY f.region"),
]


def hex_id(prefix: str, i: int) -> str:
    """Deterministic 32-hex ID; Genie requires id-keyed arrays sorted by id."""
    return f"{prefix}{i:0{32 - len(prefix)}x}"


def column(name: str, **cfg) -> dict:
    return {"column_name": name, **cfg}


def space_definition() -> dict:
    match = {"enable_entity_matching": True, "enable_format_assistance": True}
    cols = {
        CF: [column("asset_type", **match), column("predicted_eac", synonyms=["EAC", "cost at completion"]),
             column("predicted_funding_gap", synonyms=["funding gap", "shortfall"]), column("region", **match),
             column("risk_level", **match)],
        SC: [column("asset_type", **match), column("region", **match),
             column("reported_funds_request", synonyms=["requested funds", "funding request"])],
        RR: [column("region", **match), column("risk", **match)],
        FG: [column("region", **match)],
    }
    tables = [{"identifier": t, "column_configs": sorted(cols[t], key=lambda c: c["column_name"])} for t in sorted(cols)]
    return {
        "version": 2,
        "config": {"sample_questions": [{"id": hex_id("1", i), "question": [q]} for i, (q, _) in enumerate(EXAMPLES[:3])]},
        "data_sources": {"tables": tables},
        "instructions": {
            "text_instructions": [{"id": hex_id("3", 0), "content": INSTRUCTIONS}],
            "example_question_sqls": [{"id": hex_id("2", i), "question": [q], "sql": [s]} for i, (q, s) in enumerate(EXAMPLES)],
        },
        "benchmarks": {"questions": [{"id": hex_id("4", i), "question": [q], "answer": [{"format": "SQL", "content": [s]}]}
                                     for i, (q, s) in enumerate(BENCHMARK)]},
    }


def upsert_space(w: WorkspaceClient) -> str:
    body = dict(warehouse_id=WAREHOUSE, serialized_space=json.dumps(space_definition()), title=TITLE,
                description="Ask about PIIA project funding gaps, overruns, risks, and spend. For PMs and executives.")
    existing = [s for s in (w.genie.list_spaces().spaces or []) if s.title == TITLE]
    if existing:
        return w.genie.update_space(space_id=existing[0].space_id, **body).space_id
    return w.genie.create_space(**body).space_id


def run_sql(w: WorkspaceClient, sql: str) -> list:
    r = w.statement_execution.execute_statement(statement=sql, warehouse_id=WAREHOUSE, wait_timeout="50s")
    return r.result.data_array or []


def ask(w: WorkspaceClient, space_id: str, question: str) -> tuple:
    """Ask Genie in a fresh conversation; return (generated SQL, result rows, text answer)."""
    msg = w.genie.start_conversation_and_wait(space_id=space_id, content=question)
    sql, rows, text = None, [], ""
    for a in msg.attachments or []:
        if a.text and a.text.content:
            text = a.text.content
        if a.query:
            sql = a.query.query
            res = w.genie.get_message_attachment_query_result(space_id=space_id, conversation_id=msg.conversation_id,
                                                              message_id=msg.message_id, attachment_id=a.attachment_id)
            rows = res.statement_response.result.data_array or []
    return sql, rows, text


def grade(expected: list, got: list) -> bool:
    def split(rows):
        labels, nums = set(), []
        for v in (c for r in rows for c in r if c is not None):
            try:
                nums.append(float(v))
            except ValueError:
                labels.add(v.strip().lower())
        return labels, nums
    exp_labels, exp_nums = split(expected)
    got_labels, got_nums = split(got)
    scales = (1, 1e-6, 100)  # raw dollars, $M, fraction shown as percent

    def near(x):
        return any(abs(g - x * s) <= max(abs(x * s) * 0.01, 0.051) for g in got_nums for s in scales)
    return exp_labels <= got_labels and all(near(x) for x in exp_nums)


def main() -> None:
    w = WorkspaceClient(profile=PROFILE)
    space_id = upsert_space(w)
    print(f"space_id={space_id}")
    results = []
    for i, (question, sql) in enumerate(BENCHMARK, 1):
        expected = run_sql(w, sql)
        genie_sql, rows, text = ask(w, space_id, question)
        ok = grade(expected, rows)
        results.append({"n": i, "question": question, "pass": ok, "expected": expected, "genie_rows": rows[:6],
                        "genie_sql": genie_sql, "genie_text": text[:300]})
        print(f"Q{i} {'PASS' if ok else 'FAIL'}: {question}\n  expected={expected}\n  genie={rows[:6]}\n  sql={genie_sql}")
    score = sum(r["pass"] for r in results)
    print(f"SCORE {score}/10")
    json.dump({"space_id": space_id, "score": score, "results": results}, open("/tmp/nps_tools/genie_results.json", "w"), indent=1)
    sys.exit(0 if score >= 8 else 1)


if __name__ == "__main__":
    main()
