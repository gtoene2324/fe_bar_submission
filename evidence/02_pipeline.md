# Evidence: Phase 2 Lakeflow pipeline

Captured 2026-12-01 (UTC) from the dev workspace. Pipeline `[dev grant_toeneboehn] [dev] nps capital pipeline` (serverless, triggered, Python `pyspark.pipelines`), source `src/02_pipeline.py`. Query output below comes from `src/02_validate.sql` on the Serverless Starter Warehouse.

## Pipeline updates

| # | Update ID | What it did | Result |
|---|---|---|---|
| 1 | `16a2548f-f3a2-4392-8563-94bedf1e533c` | First run: drop 2026-09 | COMPLETED |
| 2 | `8b22aebd-4160-4ba6-b13a-e3549542e79b` | Full refresh of `silver_status_reports` after the `risk names` label fix | COMPLETED |
| 3 | `b2dbed49-c264-4591-8310-258005ab5620` | Full refresh of `silver_status_reports` after blocker normalization | COMPLETED |
| 4 | `3eccdfe2-40af-4aba-8b90-9b3520276339` | Incremental: drop 2026-10 (generator run `115780068627332`) | COMPLETED |
| 5 | `28a48f60-92fe-41c3-a1b3-8f81a146723c` | Incremental: drop 2026-11 (generator run `630596950359073`) | COMPLETED |

## Incremental ingestion

Each bronze row records its source file. Each drop was picked up by the update that followed it, and no earlier file was read again:

```
source         | drop_folder | rows | first_ingested
finance        | 2026-09     | 3949 | 2026-12-01T02:40:56Z
finance        | 2026-10     | 82   | 2026-12-01T02:49:32Z
finance        | 2026-11     | 76   | 2026-12-01T02:52:35Z
projects       | 2026-09     | 202  | 2026-12-01T02:40:56Z
projects       | 2026-10     | 202  | 2026-12-01T02:49:32Z
projects       | 2026-11     | 202  | 2026-12-01T02:52:36Z
status_reports | 2026-09     | 60   | 2026-12-01T02:40:56Z
status_reports | 2026-10     | 60   | 2026-12-01T02:49:31Z
status_reports | 2026-11     | 60   | 2026-12-01T02:52:35Z
```

## Row counts after update 5

```
bronze_projects       606   silver_projects (all versions) 341   gold_project_scorecard 196
bronze_finance       4107   silver_projects (current)      196   gold_funding_gap        20
bronze_status_reports 180   silver_finance                4046   gold_risk_register      56
                            silver_status_reports          180
```

`silver_projects` has 196 current projects: 200 less the 4 whose registry rows fail validation every month. SCD Type 2 kept 341 versions. 73 projects have more than one version (max 3), because progress and forecast end changed between drops. Projects with no change got no new version, because `reporting_period` and the file columns are excluded from history tracking.

## Data quality: planted defects vs pipeline results

Expectation results from the pipeline event log, summed over all updates:

```
dataset               | expectation       | passed | failed
projects_valid        | has_appropriation | 597    | 3
projects_valid        | known_region      | 597    | 3
projects_valid        | valid_budget      | 597    | 3
projects_valid        | valid_dates       | 597    | 3
silver_finance        | has_amount        | 4046   | 61
silver_finance        | valid_txn_type    | 4107   | 0
silver_status_reports | pct_in_range      | 300    | 0     (warn only; includes the 2 full refreshes)
```

| Planted in Phase 1 | Caught by | Count |
|---|---|---|
| 1 row per rule per drop (4 rules x 3 drops) | `expect_all_or_drop` on `projects_valid` | 3 per rule, as planted |
| 2 duplicate rows per drop | `dropDuplicates` before AUTO CDC | 6 in bronze, 0 in silver |
| Null finance amounts (58 + 2 + 1) | `has_amount` | 61 |
| Orphan project IDs (59 + 1 + 1) | inner join in gold | 61 excluded |

Gold also excludes 83 finance rows for the 4 projects rejected by registry rules. If a project's registry row is invalid, its spend stays out of gold until the source is fixed. That behavior is intended.

## AI extraction accuracy (FR-2 target: 90% or better)

`ai_parse_document` reads each PDF. `ai_extract` pulls 4 fields, and silver converts text such as `"81.9 percent"` and `"$13,210,000"` into numbers. Scored against `ref_ground_truth_reports`:

```
reports | pct_complete_acc | requested_funds_acc | risks_acc | blocker_acc
180     | 1.0              | 1.0                 | 0.994     | 1.0
```

How extraction was tuned on update 1 (60 reports):

| Version | Risks | Blocker | Change made |
|---|---|---|---|
| Label `risks` | 0.900 | 0.983 | For "The team is monitoring X", `ai_extract` returned the whole sentence |
| Label `risk names` | 0.983 | 0.883 | Returned names only; for "None reported." it now returned null |
| + `coalesce(blocker, 'None reported')` | 1.000 | 1.000 | Null and "None reported" mean the same, so they are normalized |

The remaining miss (1 of 180) is run-to-run model variance on one sentence that parsed correctly elsewhere. The fix was a clearer field label, not a regex for each phrasing, so new phrasings in real reports have a fair chance of extracting cleanly.

## Gold samples

Largest funding requests among active projects (`gold_project_scorecard`):

```
project_id | park_name   | asset_type     | pct_complete | pct_spent | schedule_var_days | funds_request | risks
PIIA-0121  | Olympic     | road           | 89.9         | 101.2     | 209               | 14,510,000    | weather window loss, permitting / NEPA review, scope change
PIIA-0138  | Biscayne    | road           | 64.1         | 67.7      | 157               | 13,650,000    | supply chain delays, contractor labor shortage
PIIA-0174  | Glacier     | visitor_center | 74.3         | 78.7      | 172               | 6,870,000     | contractor labor shortage, weather window loss
PIIA-0184  | Olympic     | road           | 45.3         | 48.9      | 143               | 5,380,000     | scope change, unforeseen site conditions
PIIA-0198  | Yellowstone | road           | 36.9         | 43.3      | 150               | 4,730,000     | supply chain delays, contractor labor shortage, weather window loss
```

PIIA-0121 has spent more than its appropriation (101.2%) at 89.9% complete. The PM report shows $14.5M requested, which is the signal the executive view will surface.

Funding position by region (`gold_funding_gap`):

```
region | projects | appropriated_m | outlaid_m | requested_m | requesting
IMR    | 42       | 1844           | 1500      | 32.1        | 16
PWR    | 49       | 2212           | 1912      | 31.1        | 9
SER    | 65       | 2846           | 2286      | 22.6        | 8
NER    | 40       | 1671           | 1159      | 0.0         | 0
```

Requests come from PMs and lag the true gap, since they ask for what they can see so far. Phase 4's model predicts the full gap before PMs report it.
