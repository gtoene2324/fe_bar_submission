#!/usr/bin/env bash
# Phase 5: Lakebase operational serving for the NPS PIIA tracker.
# Creates a Lakebase Autoscaling project and snapshot-syncs three gold/ref tables into Postgres, so the Databricks
# App reads them with low latency. Synced tables are registered in the project's own UC schema (nps_capital); a
# separate Lakebase catalog is not needed, and this shared metastore does not grant CREATE CATALOG.
#
# Auth: the CLI profile's OAuth login. Postgres checks use `databricks psql`, which signs in with short-lived
# OAuth per session, so nothing sensitive is ever written to disk.
#
# Usage: PROFILE=fevm-cbp-classic ./src/05_lakebase.sh
set -euo pipefail

PROFILE="${PROFILE:-fevm-cbp-classic}"
PROJECT="nps-capital-tracker"
BRANCH="projects/${PROJECT}/branches/production"
PGDB="databricks_postgres"                 # default database created with the project
SRC="gtoen_cbp_classic_o1qvi1_catalog.nps_capital"

# 1. Project. Auto-creates branch "production" and a read-write endpoint that scales to zero when idle.
if ! databricks postgres get-project "projects/${PROJECT}" --profile "$PROFILE" >/dev/null 2>&1; then
  databricks postgres create-project "$PROJECT" --profile "$PROFILE" \
    --json '{"spec": {"display_name": "NPS PIIA capital tracker"}}'
fi

# 2. Snapshot-synced tables. Lakebase cannot sync a table with row/column security, so the gold tables are synced
# through the policy-free copies built by src/05_serving_copies.sql. Snapshot = full copy per refresh: no change data feed needed, and the data changes
# monthly. Unity Catalog row filters and masks do not carry into Postgres, so the app applies the same rules
# using lb_user_access (the synced copy of ref_user_access).
sync() {  # sync <target table> <source table> <json array of primary key columns>
  if ! databricks postgres get-synced-table "synced_tables/${SRC}.$1" --profile "$PROFILE" >/dev/null 2>&1; then
    databricks postgres create-synced-table "${SRC}.$1" --profile "$PROFILE" --json "{\"spec\": {
      \"source_table_full_name\": \"${SRC}.$2\", \"primary_key_columns\": $3, \"scheduling_policy\": \"SNAPSHOT\",
      \"branch\": \"${BRANCH}\", \"postgres_database\": \"${PGDB}\", \"create_database_objects_if_missing\": true,
      \"new_pipeline_spec\": {\"storage_catalog\": \"${SRC%%.*}\", \"storage_schema\": \"${SRC##*.}\"}}}"
  fi
}
sync lb_project_scorecard serving_project_scorecard '["project_id"]'
sync lb_cost_forecast serving_cost_forecast '["project_id"]'
sync lb_user_access ref_user_access '["principal", "region"]'

# 3. Checks. Postgres schema = UC schema name (nps_capital). Needs a local psql client; the recorded evidence ran
# the same queries from a serverless notebook with psycopg (see evidence/05_lakebase.md).
# Monthly snapshot refreshes run as the sync_* tasks of job refresh_and_score. (run after the first snapshots finish).
pg() { databricks psql --project "$PROJECT" --profile "$PROFILE" -- -d "$PGDB" -c "$1"; }
pg "SELECT 'lb_project_scorecard' t, count(*) FROM nps_capital.lb_project_scorecard
    UNION ALL SELECT 'lb_cost_forecast', count(*) FROM nps_capital.lb_cost_forecast
    UNION ALL SELECT 'lb_user_access', count(*) FROM nps_capital.lb_user_access;"
# Executive view query: largest predicted funding gaps, joined with current spend.
pg "SELECT f.project_id, f.park_name, f.region, round(f.predicted_overrun_pct::numeric, 2) overrun,
           round((f.predicted_funding_gap / 1e6)::numeric, 2) gap_m, s.pct_complete, s.pct_spent, f.risk_level
    FROM nps_capital.lb_cost_forecast f JOIN nps_capital.lb_project_scorecard s USING (project_id)
    ORDER BY f.predicted_funding_gap DESC LIMIT 5;"
# PM view query with the app's role filter, shown for a PM in IMR.
pg "WITH me AS (SELECT 'pm'::text AS role, 'IMR'::text AS region)
    SELECT s.region, count(*) projects, round(sum(f.predicted_funding_gap / 1e6)::numeric, 1) gap_m
    FROM nps_capital.lb_project_scorecard s LEFT JOIN nps_capital.lb_cost_forecast f USING (project_id), me
    WHERE me.role IN ('executive', 'analyst') OR (me.role = 'pm' AND s.region = me.region)
    GROUP BY s.region;"
# Point lookup latency, the app's main access pattern.
pg "EXPLAIN ANALYZE SELECT * FROM nps_capital.lb_project_scorecard WHERE project_id = 'PIIA-0121';"
