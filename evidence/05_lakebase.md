# Evidence: Phase 5 Lakebase operational serving

Captured 2026-12-01. Sources: `src/05_lakebase.sh` (project and synced tables), `src/05_serving_copies.sql` (policy-free copies), and the `refresh_and_score` job tasks in `databricks.yml`.

## What was built

| Resource | Value |
|---|---|
| Lakebase Autoscaling project | `nps-capital-tracker` ("NPS PIIA capital tracker"), branch `production` |
| Endpoint | `projects/nps-capital-tracker/branches/production/endpoints/primary`: read-write, ACTIVE, 1 CU, scales to zero |
| Postgres database / schema | `databricks_postgres` / `nps_capital` |
| Synced tables (snapshot) | `lb_project_scorecard` (PK `project_id`), `lb_cost_forecast` (PK `project_id`), `lb_user_access` (PK `principal, region`) |
| UC names | `gtoen_cbp_classic_o1qvi1_catalog.nps_capital.lb_*` |

Final status of all 3 synced tables: `SYNCED_TABLE_ONLINE_NO_PENDING_UPDATE`.

## Three platform constraints and how the design handles them

1. **No CREATE CATALOG on the shared metastore.** `create-catalog nps_capital_lb` failed ("does not have CREATE CATALOG on Metastore"). Synced tables are registered in the existing `nps_capital` schema instead. That works for Autoscaling, and the Postgres schema takes the UC schema name.
2. **Lakebase cannot sync a table with row or column security.** Syncing `gold_project_scorecard` returned: "cannot have both row/column security and online materialized views". The Phase 3 ABAC policies cover every gold table. Fix: `src/05_serving_copies.sql` builds `serving_project_scorecard` and `serving_cost_forecast`. These copies carry no policy tags and no consumer grants, and the sync reads them. Each copy is asserted complete (196 and 79 rows) so a run by a less-entitled identity can't push filtered data to Postgres.
3. **UC row filters and masks do not apply in Postgres.** The app applies the same rules itself from `lb_user_access`, the synced copy of `ref_user_access`. One entitlement table drives both the UC policies and the app.

## Postgres verification

Run from a serverless notebook with `psycopg`, signed in with a short-lived OAuth login generated at run time (no stored connection details). Timings measured client-side, after warm-up.

```
== row counts (6.8 ms)
lb_project_scorecard | 196
lb_cost_forecast     | 79
lb_user_access       | 1

== primary keys
lb_cost_forecast     | project_id
lb_project_scorecard | project_id
lb_user_access       | principal
lb_user_access       | region
```

Counts match the UC sources: 196 current projects, 79 active forecasts, 1 entitlement row.

**Executive view query** (forecast joined to the scorecard, 4.0 ms):

```
project_id | park_name | region | overrun | gap_m | pct_complete | pct_spent | risk_level
PIIA-0195  | Glacier   | IMR    | 0.34    | 11.57 | 46.4         | 54.1      | high
PIIA-0184  | Olympic   | PWR    | 0.34    | 10.94 | 45.3         | 48.9      | high
PIIA-0140  | Glacier   | IMR    | 0.29    | 10.42 | 33.6         | 45.4      | high
PIIA-0121  | Olympic   | PWR    | 0.36    | 8.96  | 89.9         | 101.2     | high
PIIA-0174  | Glacier   | IMR    | 0.29    | 8.62  | 74.3         | 78.7      | high
```

**PM view with the app's role filter** (role `pm`, region `IMR`, 4.1 ms). This matches the UC policy result in `evidence/03_governance.md` (42 IMR projects):

```
region | projects | gap_m
IMR    | 42       | 85.4
```

**Point lookup** (the app's main access pattern, one project by primary key):

```
lookup 1: 2.6 ms   lookup 2: 2.3 ms   lookup 3: 2.2 ms
PIIA-0121 | Olympic | 89.9 | 14510000.0
```

NFR-1 targets app views under 3 seconds. A project lookup takes about 2 ms, and the heaviest dashboard query takes 4 ms.

## Refresh path (end to end)

Job `refresh_and_score` (monthly, manual trigger for the prototype):

```
pipeline (Lakeflow) -> ai_forecast (SQL, Claude) -> serving_copies (SQL) -> sync_scorecard, sync_forecast, sync_access (Lakebase snapshot)
```

End-to-end run `727919601539051` (2026-12-01), all tasks SUCCESS:

```
pipeline 113 s -> ai_forecast 78 s -> serving_copies 9 s -> sync_scorecard 42 s | sync_forecast 32 s | sync_access 22 s
```

The re-scored forecast differs slightly from `evidence/04_ai_forecast.md` (43 projects short, $183.2M, vs 44 and $177.2M). That is run-to-run LLM variance: on reruns, totals move a few percent while the ranking of the largest gaps stays stable. A production version would fix temperature or average several runs.

The snapshot mode copies each table in full per refresh. With 196 rows that takes seconds, and it needs no change data feed on the source.

## Choices to defend

- **Synced only, no write-back:** Lakebase serves reads for the app. PM updates continue to arrive through the monthly status report PDFs, which the pipeline already ingests. That keeps one source of truth.
- **Snapshot, not triggered or continuous:** data changes once a month. Incremental modes would need change data feed on the source and add moving parts for no benefit.
