# NPS Capital Program Tracker

**Customer:** National Park Service (NPS). **Problem:** Congress funded priority park infrastructure through the Park Infrastructure Investment Act (PIIA; fictional, synthetic data). Four regions track delivery in separate systems, and park managers report progress as monthly PDF status reports. Leadership learns about cost overruns only when a park asks for money, which is months late, and every White House briefing starts with a manual data call.

**Outcome:** one governed data journey on Databricks that forecasts each project's funding gap before the request arrives.

| Audience | What they get | Result in this build |
|---|---|---|
| Executive sponsor (Associate Director, Park Planning, Facilities and Lands) | Portfolio gap vs requests, ten projects needing a decision, a one-click White House briefing | **$183.2M predicted gap vs $85.9M requested: $97.4M visible months early.** 43 of 79 active projects flagged |
| Regional program managers | Their projects ranked by predicted overrun, with the reason in plain words | Intermountain PM: 18 active projects, $90.4M predicted gap, 9 high risk |
| Anyone | Ask questions in plain English (Genie), governed per user | 10/10 benchmark questions correct |

## Architecture

```
UC Volume raw_landing (monthly drops: registry CSV, finance JSON, status report PDFs)
  -> Lakeflow pipeline (Auto Loader bronze -> silver: expectations, AUTO CDC SCD2, ai_parse_document + ai_extract -> gold MVs)
  -> Unity Catalog: governed tags + ABAC row filter (region) and column mask (contract $) on gold
  -> GenAI forecast: ai_query (Claude) per active project, grounded on program history -> gold_cost_forecast
  -> Lakebase: snapshot-synced tables (scorecard, forecast, entitlements) for millisecond app reads
  -> Genie space over the 4 gold tables (runs as the asking user, so ABAC applies)
  -> Databricks App (Streamlit): executive overview, PM view, Ask the data
One job (refresh_and_score) runs pipeline -> forecast -> serving copies -> Lakebase syncs each month.
```

## Stages and evidence

| Stage | What was built | Code | Proof (EVIDENCE.md) |
|---|---|---|---|
| Data | 200 projects, 3 monthly drops, ~3% planted defects, 180 PDFs, ground truth | `src/01a-01c` | 1 |
| Lakeflow | 3 bronze, 3 silver (drop expectations, SCD2), 3 gold MVs; incremental over 3 drops | `src/02_pipeline.py` | 2: every planted defect caught; extraction 100/100/99.4/100% |
| Unity Catalog | Tags, access table, 2 schema-level ABAC policies, gold-only grants, lineage | `src/03_governance.sql` | 3: four-entitlement proof |
| GenAI | LLM cost overrun estimate + rationale, measured vs truth | `src/04_ai_forecast.sql` | 4: MAE 0.048 vs 0.073 baseline |
| Lakebase | Autoscaling project, 3 synced tables, refresh in job | `src/05_*` | 5: 2 ms lookups |
| Genie | Curated space with embedded benchmarks | `src/06_genie.py` | 6: 10/10 |
| App | 3 tabs, role filter, Genie as user, briefing | `app/` | 7: browser-verified |
| Deploy | Asset Bundle: 2 jobs, pipeline, app | `databricks.yml` | all |

## Decisions and trade-offs

- **Forecast with an LLM, not a trained regressor.** Speed to value and a readable reason for every number. Claude starts from the program's own regional and asset-type history, then adjusts. Accuracy is measured against ground truth: 35% lower error than the regional average a program office uses today, and 44 of 44 short projects flagged. A trained model is the next step once real history exists.
- **ABAC on gold only, and gold reads only silver.** Policies are evaluated as the pipeline owner during refresh, so a gold table that read another governed table would store one role's filtered view. Consumers get SELECT on gold only.
- **Entitlements as data.** `ref_user_access` (role, region) drives the UC policies and the app. Changing access is a row update, not a code change.
- **Policy-free serving copies for Lakebase.** Lakebase cannot sync row- or column-secured tables. The copies have no consumer grants, are asserted complete, and the app re-applies the same role filter.
- **Snapshot sync, triggered pipeline.** Data changes monthly, so continuous modes would add cost for no benefit.
- **Synthetic data** with known drivers, so every AI component can be graded, not just demoed.

## Known limitations

- **Shared sandbox catalog:** other principals hold catalog-wide grants that are inherited into this schema (including the `ref_*` ground-truth tables). In production the catalog would grant only `USE CATALOG`.
- **LLM variance:** reruns move portfolio totals a few percent (43 vs 44 projects short). The top-gap ranking is stable.
- **Regions:** 4 legacy NPS regions (NER, SER, IMR, PWR) for simplicity; the design reads any region list.
- **Lineage:** the Volume-to-bronze hop is not recorded by system lineage for Auto Loader; `_source_file` on each bronze row covers it.
- **No write-back:** PM updates arrive through the monthly status reports, which keeps one source of truth.

## How to run

```bash
databricks bundle deploy --profile <profile>
databricks bundle run generate_data --params drop=2026-09   # then 2026-10, 2026-11
databricks bundle run nps_pipeline
# once: run src/03_governance.sql on a SQL warehouse; ./src/05_lakebase.sh; python src/06_genie.py
databricks bundle run refresh_and_score                     # monthly: pipeline, forecast, Lakebase sync
databricks bundle run nps_app
```

Workspace sign-in uses OAuth. The app connects to Lakebase with short-lived OAuth issued to its service principal at run time. No connection details are stored in this repository.
