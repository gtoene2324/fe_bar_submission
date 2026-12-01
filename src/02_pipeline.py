# Lakeflow Spark Declarative Pipeline: NPS PIIA capital tracker (bronze -> silver -> gold).
# Default catalog/schema come from the pipeline settings; `raw_root` (the Volume) from pipeline configuration.
from pyspark import pipelines as dp
from pyspark.sql import functions as F

RAW = spark.conf.get("raw_root")
REGIONS = "('NER', 'SER', 'IMR', 'PWR')"


def autoload(fmt: str, path: str, **opts):
    """Auto Loader stream with source lineage columns. The pipeline manages schema location and checkpoints."""
    reader = spark.readStream.format("cloudFiles").option("cloudFiles.format", fmt)
    for k, v in opts.items():
        reader = reader.option(k, v)
    return (reader.load(f"{RAW}/{path}")
            .withColumn("_source_file", F.col("_metadata.file_path"))
            .withColumn("_ingested_at", F.current_timestamp()))


# ---------- Bronze: raw files as they land, one streaming table per source system ----------

@dp.table(comment="Raw monthly project registry exports (CSV), one row per project per reporting period.")
def bronze_projects():
    return autoload("csv", "projects", header="true", **{
        "cloudFiles.schemaHints": "baseline_budget DOUBLE, appropriated_amount DOUBLE, contract_value DOUBLE, "
        "remoteness_index DOUBLE, contract_mod_count INT, open_risk_count INT, pct_complete DOUBLE, "
        "final_cost DOUBLE, baseline_start DATE, baseline_end DATE, forecast_end DATE"})


@dp.table(comment="Raw finance-system extract (JSON lines): obligations and outlays.")
def bronze_finance():
    return autoload("json", "finance", **{"cloudFiles.schemaHints": "amount DOUBLE, txn_date DATE"})


@dp.table(comment="Raw park status report PDFs (binary content plus file path).")
def bronze_status_reports():
    return autoload("binaryFile", "status_reports", pathGlobFilter="*.pdf")


# ---------- Silver: validated, typed, deduplicated ----------

@dp.temporary_view()
@dp.expect_all_or_drop({
    "valid_budget": "baseline_budget > 0",
    "has_appropriation": "appropriated_amount IS NOT NULL",
    "valid_dates": "baseline_end >= baseline_start",
    "known_region": f"region IN {REGIONS}",
})
def projects_valid():
    # Expectations check one row at a time, so duplicate rows are removed here explicitly.
    return spark.readStream.table("bronze_projects").dropDuplicates(["project_id", "reporting_period"])


# SCD Type 2 keeps every monthly version of a project, so progress and forecast drift stay queryable.
# Period and file columns change every month; excluding them means a new version only when real values change.
dp.create_streaming_table("silver_projects", cluster_by=["project_id"],
                          comment="Project registry history (SCD2). Current version: __END_AT IS NULL.")
dp.create_auto_cdc_flow(
    target="silver_projects", source="projects_valid", keys=["project_id"], sequence_by="reporting_period",
    stored_as_scd_type=2, except_column_list=["_rescued_data"],
    track_history_except_column_list=["reporting_period", "_source_file", "_ingested_at"])


@dp.table(cluster_by=["project_id"], comment="Validated finance transactions. Orphan project IDs are removed in gold.")
@dp.expect_all_or_drop({"has_amount": "amount IS NOT NULL",
                        "valid_txn_type": "txn_type IN ('obligation', 'outlay')"})
def silver_finance():
    return spark.readStream.table("bronze_finance").drop("_rescued_data")


@dp.table(cluster_by=["project_id"],
          comment="Fields extracted from status report PDFs with ai_parse_document and ai_extract.")
@dp.expect("pct_in_range", "percent_complete BETWEEN 0 AND 100")  # warn only: count extraction misses, keep row
def silver_status_reports():
    elements = "transform(cast(doc:document:elements AS ARRAY<VARIANT>), e -> cast(e:content AS STRING))"
    return (spark.readStream.table("bronze_status_reports")
            .withColumn("doc", F.expr("ai_parse_document(content)"))
            .withColumn("report_text", F.expr(f"concat_ws('\\n', {elements})"))
            # Label "risk names" (not "risks") makes ai_extract return the names, not the whole sentence; tested on all 4 phrasings.
            .withColumn("x", F.expr("ai_extract(report_text, array('percent_complete', 'risk names', 'blockers', 'requested_funds'))"))
            # ai_extract returns text ("81.9 percent", "$13,210,000", "none"), so numbers are parsed here.
            .select(F.regexp_extract("_source_file", r"(PIIA-\d+)_", 1).alias("project_id"),
                    F.regexp_extract("_source_file", r"_(\d{4}-\d{2})\.pdf", 1).alias("reporting_period"),
                    F.expr(r"try_cast(regexp_extract(x.percent_complete, '(\\d+(\\.\\d+)?)', 1) AS DOUBLE)").alias("percent_complete"),
                    F.expr("IF(lower(x.`risk names`) RLIKE 'no significant|^none', '', coalesce(regexp_replace(x.`risk names`, '[.]$', ''), ''))").alias("risks"),
                    F.expr("coalesce(regexp_replace(x.blockers, '[.]$', ''), 'None reported')").alias("blocker"),
                    F.expr("coalesce(try_cast(nullif(regexp_replace(x.requested_funds, '[^0-9.]', ''), '') AS DOUBLE), 0)")
                     .alias("requested_funds"),
                    "report_text", "_source_file", "_ingested_at"))


# ---------- Gold: business views for the app, Genie, Lakebase, and the model ----------

def current_projects():
    return spark.read.table("silver_projects").filter("__END_AT IS NULL").drop("__START_AT", "__END_AT")


def latest_reports():
    return spark.read.table("silver_status_reports").withColumn(
        "rn", F.expr("row_number() OVER (PARTITION BY project_id ORDER BY reporting_period DESC)")).filter("rn = 1")


# Every gold table builds from silver through scorecard(); no gold table reads another. ABAC policies on gold
# are evaluated as the pipeline owner during refresh, so reading a governed table would bake that role's filter in.
def scorecard():
    # Inner join drops finance rows whose project ID is not in the registry (orphans).
    spend = (spark.read.table("silver_finance").join(current_projects().select("project_id"), "project_id")
             .groupBy("project_id").agg(F.sum(F.when(F.col("txn_type") == "obligation", F.col("amount"))).alias("obligated"),
                                        F.sum(F.when(F.col("txn_type") == "outlay", F.col("amount"))).alias("outlaid")))
    rpt = latest_reports().select("project_id", F.col("reporting_period").alias("last_report_period"), "risks",
                                  "blocker", F.col("requested_funds").alias("reported_funds_request"))
    return (current_projects().join(spend, "project_id", "left").join(rpt, "project_id", "left")
            .fillna({"obligated": 0, "outlaid": 0, "reported_funds_request": 0})
            .withColumns({
                "pct_spent": F.expr("round(100 * outlaid / appropriated_amount, 1)"),
                "schedule_variance_days": F.expr("datediff(forecast_end, baseline_end)"),
                "unobligated_balance": F.expr("appropriated_amount - obligated")})
            .drop("_source_file", "_ingested_at"))


@dp.materialized_view(cluster_by=["project_id"],
                      comment="One row per current PIIA project: budget, funding, spend, schedule, and latest field report.")
def gold_project_scorecard():
    return scorecard()


@dp.materialized_view(comment="Funding position by region and asset type: appropriated, obligated, outlaid, requested.")
def gold_funding_gap():
    return (scorecard().groupBy("region", "asset_type").agg(
        F.count("*").alias("projects"),
        F.sum(F.expr("IF(status = 'in_progress', 1, 0)")).alias("active_projects"),
        F.sum("appropriated_amount").alias("appropriated"), F.sum("obligated").alias("obligated"),
        F.sum("outlaid").alias("outlaid"), F.sum("reported_funds_request").alias("requested_funds"),
        F.sum(F.expr("IF(reported_funds_request > 0, 1, 0)")).alias("projects_requesting_funds")))


@dp.materialized_view(comment="Open risks from the latest status report: one row per project and risk, with blocker.")
def gold_risk_register():
    return (scorecard().filter("risks <> ''")
            .select("project_id", "park_name", "region", "asset_type", "pm_email", "last_report_period",
                    F.explode(F.split("risks", r",\s*")).alias("risk"), "blocker", "reported_funds_request",
                    "schedule_variance_days"))
