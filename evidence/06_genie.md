# Evidence: Phase 6 Genie space

Captured 2026-12-01. Source: `src/06_genie.py` (creates or updates the space, then runs the benchmark), run locally with the CLI profile's OAuth login.

## Space

| Item | Value |
|---|---|
| Title | NPS PIIA Capital Program |
| Space ID | `01f1ed3d63cc10d2a1a02da52b56a819` |
| Warehouse | Serverless Starter Warehouse `301170f896918e45` |
| Tables | `gold_cost_forecast`, `gold_funding_gap`, `gold_project_scorecard`, `gold_risk_register` (all in `gtoen_cbp_classic_o1qvi1_catalog.nps_capital`) |
| Curation | 1 instruction block (7 lines), 4 example SQLs, 3 sample questions, column configs (entity matching on region, asset_type, risk, risk_level; synonyms such as "shortfall" for predicted_funding_gap and "EAC" for predicted_eac), 10 benchmark questions stored in the space |

**Governance:** every table is ABAC-governed (Phase 3), and Genie runs queries as the person asking. A PM in IMR who asks Genie gets IMR rows only, and an analyst sees contract dollars rounded, with no Genie-specific setup. The benchmark ran under an executive entitlement.

**Key instruction lines** (they settle the ambiguities a business user would hit):
- "Funding gap or shortfall means predicted_funding_gap ... reported_funds_request is what park PMs have asked for so far; it lags the true gap."
- "predicted_overrun_pct is a fraction (0.25 = 25%)."
- "Overspent means outlaid > appropriated_amount."
- "Show dollar totals in millions rounded to 1 decimal."

## Benchmark: 10 of 10 correct (target at least 8)

Each question went to Genie in a new conversation through the Conversation API. Genie's result rows were graded against canonical SQL run directly on the warehouse: every expected label must appear, and every expected number must match within 1% (raw dollars, $M, or percent). Passed on the first run, with no tuning.

| # | Question | Expected | Genie answer | Result |
|---|---|---|---|---|
| 1 | Total predicted funding gap across all active projects? | $183,238,000 | 183.2 ($M) | PASS |
| 2 | Which region has the largest predicted funding gap? | IMR, $90.39M | IMR, 90.4 | PASS |
| 3 | How many active projects are predicted to be short of funds? | 43 | 43 | PASS |
| 4 | Top 5 projects by predicted funding gap? | 0195, 0140, 0150, 0138, 0121 | same 5, with park, region, asset, $M | PASS |
| 5 | Total appropriated amount by region? | SER 2,845.7M, PWR 2,211.7M, IMR 1,843.8M, NER 1,670.5M | identical | PASS |
| 6 | Which 2 risks appear most often? | contractor labor shortage 14, supply chain delays 12 | identical | PASS |
| 7 | How many projects requested funds, and how much? | 33, $85.86M | 33, $85.86M | PASS |
| 8 | How many active projects have spent more than their appropriation? | 4 | 4 | PASS |
| 9 | Average predicted overrun for water and wastewater projects? | 0.2826 | 0.2826 ("28.3%") | PASS |
| 10 | Compare reported requests with predicted gaps by region | IMR 32.1 / 90.4, PWR 31.1 / 56.7, SER 22.6 / 35.0, NER 0.0 / 1.2 ($M) | identical | PASS |

## Sample of Genie's own answers and SQL

**Q2:** "The **IMR** region has the largest predicted funding gap at **$90.4 million**."

```sql
WITH region_gaps AS (
  SELECT region, ROUND(try_divide(SUM(predicted_funding_gap), 1e6), 1) AS gap_m
  FROM gtoen_cbp_classic_o1qvi1_catalog.nps_capital.gold_cost_forecast
  WHERE region IS NOT NULL GROUP BY region),
ranked_regions AS (SELECT region, gap_m, RANK() OVER (ORDER BY gap_m DESC) AS rnk FROM region_gaps)
SELECT region, gap_m FROM ranked_regions WHERE rnk = 1
```

**Q5:** Genie chose the pre-aggregated table on its own:

```sql
SELECT region, SUM(appropriated) AS total_appropriated
FROM gtoen_cbp_classic_o1qvi1_catalog.nps_capital.gold_funding_gap
WHERE region IS NOT NULL AND appropriated IS NOT NULL
GROUP BY region ORDER BY total_appropriated DESC
```

**Q10:** "Across the 4 regions shown, **predicted funding gaps are higher than reported funding requests in every region**." The SQL joins the forecast to the scorecard on project_id, sums both measures by region, and shows $M, as the instructions ask. That is the executive storyline in one question.

## Grading notes

- The grader accepts $M scaling because the instructions tell Genie to show millions. Q1, Q2, and Q10 came back in $M and matched to 1 decimal.
- Questions were worded to have one correct answer. Q6 asks for 2 risks because ranks 3 and 4 tie at 9. Q8 counts active projects rather than listing all 63 overspent projects, most of which are completed.
- The 10 questions and their canonical SQL are stored in the space's `benchmarks`, so the same set can be rerun from the Genie UI after any change to instructions or data.
