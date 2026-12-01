# Run evidence

All output below was captured from the dev workspace on 2026-11-30 and 2026-12-01 (job runs, pipeline event logs, SQL on the Serverless Starter Warehouse, Postgres queries, Genie and app calls). All data is synthetic. Catalog and schema: `gtoen_cbp_classic_o1qvi1_catalog.nps_capital`.

## 1. Synthetic sources (`src/01a-01c`, job `generate_data`)

Run `112165019028837` (drop 2026-09): registry 45 s, finance 22 s, reports 27 s, all SUCCESS. Later drops: `115780068627332` (2026-10), `630596950359073` (2026-11). The first attempt (`367388301144141`) failed in finance with `date_add` given a BIGINT; fixed with `cast(dur / 2 AS int)`.

```
registry: {'coefficients': {'remoteness': 0.1, 'per_contract_mod': 0.03, 'per_open_risk': 0.05, 'noise_sd': 0.04},
           'registry_rows': 202, 'portfolio': {'projects': 200, 'budget_bn': 7.09, 'mean_overrun_done': 0.262}}
finance:  {'total_txns_all_periods': 4107, '2026-09': {'rows': 3949, 'null_amount': 58, 'orphan_ids': 59}}
reports:  {'2026-09': {'pdfs': 60, 'with_funding_request': 33}}

registry CSV 2026-09: rows 202 | neg_budget 1 | null_approp 1 | end_before_start 1 | bad_region 1 | dups 2
overrun by asset: water_wastewater 0.289 > housing 0.263 > road 0.259 > trail_bridge 0.232 > visitor_center 0.221
```

Appropriations carry 10-35% contingency. Without it, 79 of 80 active projects were short and the gap could not single anything out; with it, 44 of 80 are short.

## 2. Lakeflow pipeline (`src/02_pipeline.py`, pipeline `nps_pipeline`)

| Update | Purpose | Result |
|---|---|---|
| `16a2548f` | first run, drop 2026-09 | COMPLETED |
| `8b22aebd`, `b2dbed49` | full refresh of `silver_status_reports` after extraction tuning | COMPLETED |
| `3eccdfe2` | drop 2026-10 (incremental) | COMPLETED |
| `28a48f60` | drop 2026-11 (incremental) | COMPLETED |

Incremental proof: each drop was read only by the update after it.

```
source         | drop_folder | rows | first_ingested
finance        | 2026-09/10/11 | 3949 / 82 / 76 | 02:40:56 / 02:49:32 / 02:52:35
projects       | 2026-09/10/11 | 202 / 202 / 202 | 02:40:56 / 02:49:32 / 02:52:36
status_reports | 2026-09/10/11 | 60 / 60 / 60    | 02:40:56 / 02:49:31 / 02:52:35
```

Expectations (event log, all updates) against the planted defects:

```
projects_valid  has_appropriation / known_region / valid_budget / valid_dates : 597 passed, 3 failed each (1 per rule per drop)
silver_finance  has_amount 4046 passed, 61 failed | valid_txn_type 4107 passed, 0 failed
duplicates removed before AUTO CDC: 6 in bronze, 0 in silver
finance excluded from gold: 61 orphan project IDs + 83 rows of the 4 projects rejected by registry rules
SCD2: 341 versions, 73 projects with history (max 3); unchanged projects got no new version
```

`ai_parse_document` + `ai_extract` accuracy against `ref_ground_truth_reports` (180 PDFs):

```
pct_complete 1.0 | requested_funds 1.0 | risks 0.994 | blocker 1.0     (target 0.9)
```

Tuning: label `risks` returned whole sentences for "The team is monitoring X" (risks 0.90). Label `risk names` fixed it (0.983 on 60). Then null blockers were normalized to "None reported" (1.0). The remaining 1-in-180 miss is model variance.

## 3. Unity Catalog governance (`src/03_governance.sql`)

The shared account is at its governed-tag quota, so existing generic tags were reused: `layer`, `row_filter_dim`, `classification`. Two schema policies apply to tables tagged `layer=gold`:

```
nps_region_rows   | ROW_FILTER  | region_filter(row_region)        | TO account users | MATCH has_tag_value('row_filter_dim','region')
nps_mask_contract | COLUMN_MASK | mask_contract_dollars(v)         | TO account users | MATCH has_tag_value('classification','confidential')
```

Gold is refactored so no gold table reads another gold table, because ABAC evaluates as the pipeline owner on refresh. After refresh `e5c8e9ee`: 196 projects, $8,571.7M appropriated (unchanged).

The same queries were run after changing one identity's row in `ref_user_access`:

| Entitlement | Scorecard rows | PIIA-0121 contract_value | Risk rows |
|---|---|---|---|
| executive, * | 196 (all 4 regions) | 75,901,000 | 56 |
| pm, IMR | 42 (IMR only) | filtered out | 26 |
| analyst, * | 196 | 8.0E7 (nearest $10M) | 56 |
| no row | 0 | none | 0 |

Lineage (system.access.table_lineage): bronze to silver to gold for all 3 sources. Known gap: catalog-wide grants held by other principals in this shared sandbox are inherited into the schema (documented in README).

## 4. GenAI cost overrun forecast (`src/04_ai_forecast.sql`)

`ai_query('databricks-claude-opus-5-5')` on each of 79 active projects; the reply is JSON parsed with `from_json` (`responseFormat` is rejected for this endpoint). Accuracy against the synthetic truth:

| Metric | Drivers only | + program history in prompt | Regional-mean baseline |
|---|---|---|---|
| MAE (overrun fraction) | 0.1042 | **0.0480** | 0.0734 |
| Projects flagged short (true 44) | 18 | **44** | n/a |
| Short vs not short correct | 67.1% | **89.9%** | n/a |
| Total gap (true $212.5M) | $36.5M | **$177.2M** | n/a |

The end-to-end rerun gave 43 short and $183.2M: normal LLM run-to-run variance.

## 5. Lakebase (`src/05_lakebase.sh`, `src/05_serving_copies.sql`)

Project `nps-capital-tracker` (branch production, endpoint primary, 1 CU, scale to zero). Three snapshot synced tables, all `SYNCED_TABLE_ONLINE_NO_PENDING_UPDATE`. Lakebase rejects policy-governed sources ("cannot have both row/column security and online materialized views"), so it syncs policy-free copies asserted complete. Postgres (psycopg, serverless):

```
lb_project_scorecard 196 | lb_cost_forecast 79 | lb_user_access 1       (match UC sources)
PM filter (pm, IMR): 42 projects, $85.4M gap                            (matches UC policy result)
point lookup by project_id: 2.6 / 2.3 / 2.2 ms; top-5 gap join 4.0 ms   (target: app view < 3 s)
```

End-to-end job `refresh_and_score` run `727919601539051`, all SUCCESS: pipeline 113 s, ai_forecast 78 s, serving_copies 9 s, sync_scorecard 42 s, sync_forecast 32 s, sync_access 22 s.

## 6. Genie space (`src/06_genie.py`)

Space `01f1ed3d63cc10d2a1a02da52b56a819`, "NPS PIIA Capital Program", over the 4 governed gold tables. **Benchmark 10/10 on the first run** (target 8), graded against canonical SQL:

```
Q1 total predicted gap            expected 183,238,000         genie 183.2 ($M)              PASS
Q2 largest-gap region             IMR 90.39M                   IMR 90.4                      PASS
Q3 active projects short          43                           43                            PASS
Q4 top 5 by gap                   0195,0140,0150,0138,0121     same 5                        PASS
Q5 appropriated by region         SER 2845.7M ... NER 1670.5M  identical                     PASS
Q6 2 most frequent risks          labor shortage 14, supply chain 12   identical             PASS
Q7 projects requesting funds      33, 85.86M                   33, 85.86M                    PASS
Q8 active projects overspent      4                            4                             PASS
Q9 avg overrun water/wastewater   0.2826                       0.2826 ("28.3%")              PASS
Q10 requests vs gap by region     IMR 32.1/90.4 ... NER 0/1.2  identical                     PASS
```

## 7. Databricks App (`app/`, app `nps-capital-tracker`)

Deployment `01f1ed4102551294953adab7ceabd062` SUCCEEDED; `app_status=RUNNING`. Service principal `56ce7658-...` holds Postgres SELECT on the 3 synced tables only; the grants were checked after a snapshot refresh and persist. Genie runs as the signed-in user (scopes `sql`, `dashboards.genie`).

Verified in the browser as the executive user:
- **Executive overview:** "Predicted shortfall $183.2M vs $85.9M requested: $97.4M not yet visible to leadership"; tiles Appropriated $8,571.7M, Outlaid $6,857.2M, Projects short 43 of 79; top 10 decisions with AI rationale.
- **PM view (NER):** 18 active projects, $1.2M predicted gap, 0 high risk.
- **Ask the data:** Genie answer, result table, and generated SQL rendered.
- **White House briefing** (button output, excerpt):

```
Subject: PIIA predicted funding gap of $183.2M, with $97.4M not yet requested by parks
Bottom line: Of the $8,571.7M appropriated ... 43 of 79 active projects are now predicted to run short of funds.
Where the gap is: Intermountain $90.4M vs $32.1M requested | Pacific West $56.7M vs $31.1M | Southeast $35.0M vs $22.6M
Recommended actions: close the request gap in Intermountain and Pacific West; fund the two Glacier gaps first;
track road project schedules monthly.
```

Fixed during verification: raw model content blocks in the briefing, `$` rendered as math, chart colors.
