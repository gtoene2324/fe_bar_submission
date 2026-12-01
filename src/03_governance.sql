-- Phase 3: Unity Catalog governance for gtoen_cbp_classic_o1qvi1_catalog.nps_capital
-- Run top to bottom on the SQL warehouse (serverless). Safe to rerun.
--
-- Model: ABAC. Governed tags mark gold tables and their sensitive columns. Two schema-level policies attach one
-- row filter and one column mask to every table so tagged, now and in future. Each function reads the caller's
-- role and region from ref_user_access, so access changes are data changes, not code or group changes.
--
-- Governed tags: this shared account is at its governed-tag quota, so existing generic tags are reused, not
-- modified: layer (bronze|silver|gold), row_filter_dim (region), classification (confidential|restricted).
-- Policies are attached to this schema only, so other users' policies on the same tags cannot reach these tables.

USE CATALOG gtoen_cbp_classic_o1qvi1_catalog;
USE SCHEMA nps_capital;

-- 1. Tags. Layer on every table; ungoverned nps_data_origin marks the data as synthetic.
ALTER TABLE bronze_projects SET TAGS ('layer' = 'bronze', 'nps_data_origin' = 'synthetic');
ALTER TABLE bronze_finance SET TAGS ('layer' = 'bronze', 'nps_data_origin' = 'synthetic');
ALTER TABLE bronze_status_reports SET TAGS ('layer' = 'bronze', 'nps_data_origin' = 'synthetic');
ALTER TABLE silver_projects SET TAGS ('layer' = 'silver', 'nps_data_origin' = 'synthetic');
ALTER TABLE silver_finance SET TAGS ('layer' = 'silver', 'nps_data_origin' = 'synthetic');
ALTER TABLE silver_status_reports SET TAGS ('layer' = 'silver', 'nps_data_origin' = 'synthetic');
ALTER MATERIALIZED VIEW gold_project_scorecard SET TAGS ('layer' = 'gold', 'nps_data_origin' = 'synthetic');
ALTER MATERIALIZED VIEW gold_funding_gap SET TAGS ('layer' = 'gold', 'nps_data_origin' = 'synthetic');
ALTER MATERIALIZED VIEW gold_risk_register SET TAGS ('layer' = 'gold', 'nps_data_origin' = 'synthetic');
-- Ground truth: labeled restricted. Not policy-protected (see "Known gap" at the end).
ALTER TABLE ref_project_master SET TAGS ('classification' = 'restricted', 'nps_data_origin' = 'synthetic');
ALTER TABLE ref_ground_truth_reports SET TAGS ('classification' = 'restricted', 'nps_data_origin' = 'synthetic');

-- Column tags: region drives the row filter; contract_value is the confidential dollar column.
ALTER MATERIALIZED VIEW gold_project_scorecard ALTER COLUMN region SET TAGS ('row_filter_dim' = 'region');
ALTER MATERIALIZED VIEW gold_funding_gap ALTER COLUMN region SET TAGS ('row_filter_dim' = 'region');
ALTER MATERIALIZED VIEW gold_risk_register ALTER COLUMN region SET TAGS ('row_filter_dim' = 'region');
ALTER MATERIALIZED VIEW gold_project_scorecard ALTER COLUMN contract_value SET TAGS ('classification' = 'confidential');

-- 2. Access table: who is which role, for which region. '*' means all regions.
CREATE TABLE IF NOT EXISTS ref_user_access (
  principal STRING NOT NULL COMMENT 'User email or service principal application ID',
  role STRING NOT NULL COMMENT 'executive | pm | analyst',
  region STRING NOT NULL COMMENT 'NER | SER | IMR | PWR, or * for all')
COMMENT 'Entitlements read by region_filter and mask_contract_dollars. Change a row to change access.';
MERGE INTO ref_user_access t
USING (SELECT current_user() principal, 'executive' role, '*' region) s ON t.principal = s.principal
WHEN MATCHED THEN UPDATE SET role = s.role, region = s.region
WHEN NOT MATCHED THEN INSERT *;

-- 3. Policy functions. They run with the owner's rights, so readers need no access to ref_user_access.
CREATE OR REPLACE FUNCTION region_filter(row_region STRING) RETURNS BOOLEAN
COMMENT 'Row filter: executives and analysts see all regions, PMs see their own, anyone else sees nothing.'
RETURN EXISTS (
  SELECT 1 FROM gtoen_cbp_classic_o1qvi1_catalog.nps_capital.ref_user_access a
  WHERE a.principal = current_user()
    AND (a.role IN ('executive', 'analyst') OR (a.role = 'pm' AND a.region = row_region)));

CREATE OR REPLACE FUNCTION mask_contract_dollars(v DOUBLE) RETURNS DOUBLE
COMMENT 'Column mask: exact for executives and PMs, nearest $10M for analysts, NULL for anyone else.'
RETURN CASE (SELECT max(role) FROM gtoen_cbp_classic_o1qvi1_catalog.nps_capital.ref_user_access
             WHERE principal = current_user())
  WHEN 'executive' THEN v
  WHEN 'pm' THEN v
  WHEN 'analyst' THEN round(v, -7)
  ELSE NULL END;

-- 4. Policies on the schema, applied to gold tables only. The pipeline never reads gold, so refreshes (which
-- evaluate policies as the pipeline owner) always build complete data.
CREATE OR REPLACE POLICY nps_region_rows ON SCHEMA nps_capital
COMMENT 'NPS PIIA: limit gold rows to the caller''s regions'
ROW FILTER gtoen_cbp_classic_o1qvi1_catalog.nps_capital.region_filter
TO `account users`
FOR TABLES WHEN has_tag_value('layer', 'gold')
MATCH COLUMNS has_tag_value('row_filter_dim', 'region') AS r
USING COLUMNS (r);

CREATE OR REPLACE POLICY nps_mask_contract ON SCHEMA nps_capital
COMMENT 'NPS PIIA: mask contract dollar values for non-entitled callers'
COLUMN MASK gtoen_cbp_classic_o1qvi1_catalog.nps_capital.mask_contract_dollars
TO `account users`
FOR TABLES WHEN has_tag_value('layer', 'gold')
MATCH COLUMNS has_tag_value('classification', 'confidential') AS v
ON COLUMN v;

-- 5. Least-privilege grants: consumers read gold only; bronze, silver, and ref stay with the data team.
GRANT USE SCHEMA ON SCHEMA nps_capital TO `account users`;
GRANT SELECT ON TABLE gold_project_scorecard TO `account users`;
GRANT SELECT ON TABLE gold_funding_gap TO `account users`;
GRANT SELECT ON TABLE gold_risk_register TO `account users`;
GRANT EXECUTE ON FUNCTION region_filter TO `account users`;
GRANT EXECUTE ON FUNCTION mask_contract_dollars TO `account users`;

-- 6. Proof queries (run once per role; see evidence/03_governance.md). Switch role with, for example:
--   UPDATE ref_user_access SET role = 'pm', region = 'IMR' WHERE principal = current_user();
--   UPDATE ref_user_access SET role = 'analyst', region = '*' WHERE principal = current_user();
--   UPDATE ref_user_access SET role = 'executive', region = '*' WHERE principal = current_user();  -- restore
SELECT region, count(*) projects, round(sum(appropriated_amount) / 1e6, 1) appropriated_m
FROM gold_project_scorecard GROUP BY region ORDER BY region;
SELECT project_id, region, contract_value FROM gold_project_scorecard
WHERE project_id IN ('PIIA-0002', 'PIIA-0121', 'PIIA-0138') ORDER BY project_id;
SELECT region, round(sum(requested_funds) / 1e6, 1) requested_m FROM gold_funding_gap GROUP BY region ORDER BY region;

-- 7. Lineage: Volume -> bronze -> silver -> gold, captured automatically by Unity Catalog.
SELECT DISTINCT coalesce(source_table_full_name, source_path) source, target_table_full_name target
FROM system.access.table_lineage
WHERE target_table_full_name LIKE 'gtoen_cbp_classic_o1qvi1_catalog.nps_capital.%'
  AND (source_table_full_name LIKE 'gtoen_cbp_classic_o1qvi1_catalog.nps_capital.%' OR source_path LIKE '%raw_landing%')
  AND event_date >= '2026-11-30'
ORDER BY target, source;

-- Known gap (shared sandbox catalog): principals with catalog-wide SELECT inherit read on every table in this
-- schema, including bronze, silver, and ref_*. SHOW GRANTS ON SCHEMA nps_capital lists them. In production, the
-- catalog would grant only USE CATALOG, and this schema's grants above would be the only read path.
