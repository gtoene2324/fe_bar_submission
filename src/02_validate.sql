-- Phase 2 validation: run on the SQL warehouse after each pipeline update.
-- Catalog and schema: gtoen_cbp_classic_o1qvi1_catalog.nps_capital

USE CATALOG gtoen_cbp_classic_o1qvi1_catalog;
USE SCHEMA nps_capital;

-- 1. Row counts per layer.
SELECT 'bronze_projects' t, count(*) n FROM bronze_projects
UNION ALL SELECT 'bronze_finance', count(*) FROM bronze_finance
UNION ALL SELECT 'bronze_status_reports', count(*) FROM bronze_status_reports
UNION ALL SELECT 'silver_projects (all versions)', count(*) FROM silver_projects
UNION ALL SELECT 'silver_projects (current)', count(*) FROM silver_projects WHERE __END_AT IS NULL
UNION ALL SELECT 'silver_finance', count(*) FROM silver_finance
UNION ALL SELECT 'silver_status_reports', count(*) FROM silver_status_reports
UNION ALL SELECT 'gold_project_scorecard', count(*) FROM gold_project_scorecard
UNION ALL SELECT 'gold_funding_gap', count(*) FROM gold_funding_gap
UNION ALL SELECT 'gold_risk_register', count(*) FROM gold_risk_register;

-- 2. Incremental proof: which drop folder each bronze row came from, and when it was ingested.
SELECT regexp_extract(_source_file, '/(projects|finance|status_reports)/', 1) source,
       regexp_extract(_source_file, '/(\\d{4}-\\d{2})/', 1) drop_folder,
       count(*) rows, min(_ingested_at) first_ingested
FROM (SELECT _source_file, _ingested_at FROM bronze_projects
      UNION ALL SELECT _source_file, _ingested_at FROM bronze_finance
      UNION ALL SELECT _source_file, _ingested_at FROM bronze_status_reports)
GROUP BY ALL ORDER BY source, drop_folder;

-- 3. Rows dropped or flagged by each expectation, summed over all updates (pipeline event log).
SELECT e.dataset, e.name expectation, sum(e.passed_records) passed, sum(e.failed_records) failed
FROM (SELECT explode(from_json(details:flow_progress:data_quality:expectations,
             'ARRAY<STRUCT<name STRING, dataset STRING, passed_records BIGINT, failed_records BIGINT>>')) e
      FROM event_log(TABLE(silver_projects))
      WHERE event_type = 'flow_progress' AND details:flow_progress:data_quality:expectations IS NOT NULL)
GROUP BY ALL ORDER BY dataset, expectation;

-- 4. Duplicates removed before AUTO CDC.
SELECT count(*) - count(DISTINCT project_id, reporting_period) duplicate_rows_in_bronze FROM bronze_projects;

-- 4b. Finance rows gold leaves out: planted orphan IDs, and spend on projects whose registry row was rejected.
SELECT IF(f.project_id LIKE 'PIIA-9%', 'orphan project id', 'project rejected by registry rules') reason, count(*) txns
FROM silver_finance f LEFT ANTI JOIN silver_projects p USING (project_id) GROUP BY 1;

-- 5. SCD2 history: projects with more than one version (progress or forecast changed between drops).
SELECT count(DISTINCT project_id) projects_with_history, max(versions) max_versions
FROM (SELECT project_id, count(*) versions FROM silver_projects GROUP BY project_id HAVING count(*) > 1);

-- 6. Extraction accuracy vs ground truth (FR-2 target: at least 90% per field).
SELECT count(*) reports,
       round(avg(IF(abs(s.percent_complete - g.pct_complete) <= 0.5, 1, 0)), 3) pct_complete_acc,
       round(avg(IF(s.requested_funds = g.requested_funds, 1, 0)), 3) requested_funds_acc,
       round(avg(IF(array_sort(split(lower(s.risks), ',\\s*')) = array_sort(split(lower(g.risk_flags), ',\\s*')), 1, 0)), 3) risks_acc,
       round(avg(IF(lower(s.blocker) = lower(regexp_replace(g.blocker, '[.]$', '')), 1, 0)), 3) blocker_acc
FROM silver_status_reports s
JOIN ref_ground_truth_reports g USING (project_id, reporting_period);

-- 7. Gold samples: largest funding requests, and funding position by region.
SELECT project_id, park_name, asset_type, pct_complete, pct_spent, schedule_variance_days,
       reported_funds_request, risks
FROM gold_project_scorecard WHERE status = 'in_progress'
ORDER BY reported_funds_request DESC LIMIT 5;

SELECT region, sum(projects) projects, round(sum(appropriated) / 1e6) appropriated_m, round(sum(outlaid) / 1e6) outlaid_m,
       round(sum(requested_funds) / 1e6, 1) requested_m, sum(projects_requesting_funds) requesting
FROM gold_funding_gap GROUP BY region ORDER BY requested_m DESC;
