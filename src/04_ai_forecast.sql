-- Phase 4: GenAI cost overrun and funding gap forecast for active PIIA projects.
-- Runs on the SQL warehouse (job refresh_and_score, after the pipeline). One ai_query call per active project.
--
-- Why an LLM: the program needs a forecast now and an explanation a PM or executive can read. Claude estimates
-- each project's final cost overrun from the same drivers a cost analyst would weigh and states its reasoning in
-- one sentence. The estimate is then checked against the synthetic ground truth below, so its accuracy is measured,
-- not assumed. Funding gap = predicted cost at completion (budget x (1 + overrun)) minus appropriation.
-- Grounding: the prompt includes this program's own history (average overrun of completed projects in the same
-- region and asset type). Without it, the first run underestimated: average 14.9% vs about 25% true.

USE CATALOG gtoen_cbp_classic_o1qvi1_catalog;
USE SCHEMA nps_capital;

-- 1. Forecast. Reads silver (no ABAC policy), so the result never depends on who runs it.
CREATE OR REPLACE TABLE gold_cost_forecast
COMMENT 'LLM-estimated final cost overrun, cost at completion, and funding gap per active PIIA project'
AS
WITH hist AS (
  SELECT region, asset_type, round(avg(final_cost / baseline_budget - 1), 3) hist_overrun, count(*) hist_n
  FROM silver_projects WHERE __END_AT IS NULL AND status = 'completed' GROUP BY region, asset_type),
active AS (
  SELECT p.*, datediff(p.forecast_end, p.baseline_end) schedule_variance_days, r.risks, r.blocker,
         h.hist_overrun, h.hist_n
  FROM silver_projects p
  LEFT JOIN hist h ON h.region = p.region AND h.asset_type = p.asset_type
  LEFT JOIN (SELECT project_id, risks, blocker,
                    row_number() OVER (PARTITION BY project_id ORDER BY reporting_period DESC) rn
             FROM silver_status_reports) r ON r.project_id = p.project_id AND r.rn = 1
  WHERE p.__END_AT IS NULL AND p.status = 'in_progress'),
scored AS (
  SELECT *, ai_query('databricks-claude-opus-5-5', concat(
    'You are a federal capital program cost analyst. Estimate the FINAL cost overrun of this National Park ',
    'Service construction project as a fraction of baseline budget (0.25 means 25% over). Typical drivers: ',
    'remote parks, water/wastewater systems, many contract modifications, open risks, schedule slip. ',
    'In this program, completed projects of the same region and asset type finished ',
    coalesce(cast(hist_overrun AS STRING), 'unknown'), ' over budget on average (', coalesce(hist_n, 0),
    ' projects); start from that and adjust for this project. Reply with ',
    'only a JSON object with keys predicted_overrun_pct (number), risk_level (low, medium or high), and ',
    'rationale (one sentence). Project: ',
    to_json(named_struct('asset_type', asset_type, 'region', region, 'remoteness_index', remoteness_index,
                         'baseline_budget', baseline_budget, 'pct_complete', pct_complete,
                         'contract_mod_count', contract_mod_count, 'open_risk_count', open_risk_count,
                         'schedule_variance_days', schedule_variance_days, 'latest_reported_risks', risks,
                         'latest_blocker', blocker)))) raw
  FROM active),
parsed AS (
  SELECT *, from_json(regexp_extract(raw, '[{].*[}]', 0),
                      'predicted_overrun_pct DOUBLE, risk_level STRING, rationale STRING') e
  FROM scored)
SELECT project_id, park_name, region, asset_type, pm_email, pct_complete, baseline_budget, appropriated_amount,
       round(e.predicted_overrun_pct, 4) predicted_overrun_pct,
       round(baseline_budget * (1 + e.predicted_overrun_pct), -3) predicted_eac,
       greatest(round(baseline_budget * (1 + e.predicted_overrun_pct), -3) - appropriated_amount, 0) predicted_funding_gap,
       e.risk_level, e.rationale,
       'databricks-claude-opus-5-5' model, current_timestamp() scored_at
FROM parsed;

-- 2. Same tags as the other gold tables, so the Phase 3 region filter governs forecasts automatically.
ALTER TABLE gold_cost_forecast SET TAGS ('layer' = 'gold', 'nps_data_origin' = 'synthetic');
ALTER TABLE gold_cost_forecast ALTER COLUMN region SET TAGS ('row_filter_dim' = 'region');
GRANT SELECT ON TABLE gold_cost_forecast TO `account users`;

-- 3. Portfolio summary.
SELECT count(*) projects, count(predicted_overrun_pct) parsed, count_if(predicted_funding_gap > 0) with_gap,
       round(sum(predicted_funding_gap) / 1e6, 1) predicted_gap_m, round(avg(predicted_overrun_pct), 3) avg_overrun
FROM gold_cost_forecast;

-- 4. Accuracy vs synthetic ground truth, compared with the regional historical mean a program office uses today.
WITH truth AS (SELECT DISTINCT project_id, true_overrun_pct, appropriated_amount, baseline_budget
               FROM ref_project_master WHERE status = 'in_progress'),
hist AS (SELECT region, avg(final_cost / baseline_budget - 1) regional_mean
         FROM silver_projects WHERE __END_AT IS NULL AND status = 'completed' GROUP BY region)
SELECT round(avg(abs(f.predicted_overrun_pct - t.true_overrun_pct)), 4) llm_mae,
       round(avg(abs(h.regional_mean - t.true_overrun_pct)), 4) regional_mean_mae,
       round(corr(f.predicted_overrun_pct, t.true_overrun_pct), 3) llm_correlation,
       round(sum(greatest(t.baseline_budget * (1 + t.true_overrun_pct) - t.appropriated_amount, 0)) / 1e6, 1) true_gap_m,
       count_if((f.predicted_funding_gap > 0) = (t.baseline_budget * (1 + t.true_overrun_pct) > t.appropriated_amount))
         / count(*) gap_flag_accuracy
FROM gold_cost_forecast f JOIN truth t USING (project_id) JOIN hist h USING (region);

-- 5. Largest predicted funding gaps, with the model's reasoning.
SELECT project_id, park_name, asset_type, predicted_overrun_pct, round(predicted_funding_gap / 1e6, 2) gap_m,
       risk_level, rationale
FROM gold_cost_forecast ORDER BY predicted_funding_gap DESC LIMIT 5;
