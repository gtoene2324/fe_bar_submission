-- Phase 5: policy-free serving copies that Lakebase syncs into Postgres.
-- Why: Lakebase rejects syncing a table with row or column security ("cannot have both row/column security and
-- online materialized views"), and the gold tables carry the Phase 3 ABAC policies. These copies have no policy
-- tags and no consumer grants: only the sync pipeline (and, through Postgres, the app) reads them. The app applies
-- the same entitlements from lb_user_access.
--
-- Run as an executive-entitled identity (the job owner), so the copy is complete; the asserts below fail otherwise.
-- Runs in job refresh_and_score after the forecast.

USE CATALOG gtoen_cbp_classic_o1qvi1_catalog;
USE SCHEMA nps_capital;

CREATE OR REPLACE TABLE serving_project_scorecard
COMMENT 'Policy-free copy of gold_project_scorecard for Lakebase sync. No consumer grants.'
AS SELECT * FROM gold_project_scorecard;

CREATE OR REPLACE TABLE serving_cost_forecast
COMMENT 'Policy-free copy of gold_cost_forecast for Lakebase sync. No consumer grants.'
AS SELECT * FROM gold_cost_forecast;

-- Completeness check: a filtered copy (runner not entitled to all regions) must not reach Postgres.
SELECT assert_true(
  (SELECT count(*) FROM serving_project_scorecard) = (SELECT count(*) FROM silver_projects WHERE __END_AT IS NULL),
  'serving_project_scorecard is incomplete: run as an executive-entitled identity');
SELECT assert_true(
  (SELECT count(*) FROM serving_cost_forecast)
    = (SELECT count(*) FROM silver_projects WHERE __END_AT IS NULL AND status = 'in_progress'),
  'serving_cost_forecast is incomplete: run as an executive-entitled identity');
