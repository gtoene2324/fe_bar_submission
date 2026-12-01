# Databricks notebook source
# MAGIC %md
# MAGIC # 01b: Finance extract (PySpark)
# MAGIC Mimics a monthly finance-system extract of obligations and outlays per PIIA project, written as JSON lines to
# MAGIC `raw_landing/finance/{period}/`. Built from `ref_project_master` (01a), so total outlays on a completed project
# MAGIC reconcile to its final cost, which gives Phase 2 a check that finance and registry agree.

# COMMAND ----------

from pyspark.sql import Window, functions as F

for k, v in {"catalog": "gtoen_cbp_classic_o1qvi1_catalog", "schema": "nps_capital", "drop": "2026-09"}.items():
    dbutils.widgets.text(k, v)
CAT, SCH, DROP = (dbutils.widgets.get(k) for k in ("catalog", "schema", "drop"))
PERIODS = ["2026-09", "2026-10", "2026-11"]
WRITE = PERIODS if DROP == "all" else [DROP]
BASE = f"/Volumes/{CAT}/{SCH}/raw_landing"

# Project attributes are the same in every period, so one row per project is enough. Finance is deterministic
# (no random draws), so any drop can be rebuilt on its own once 01a has written at least one period.
proj = (spark.table(f"{CAT}.{SCH}.ref_project_master").dropDuplicates(["project_id"])
        .selectExpr("project_id", "contract_value", "baseline_start", "actual_end", "status = 'completed' AS done",
                    "baseline_budget * (1 + true_overrun_pct) AS total_cost",
                    "datediff(baseline_end, baseline_start) AS dur")
        .cache())
assert proj.count() == 200, "run 01a first"

# COMMAND ----------

# Award obligation, one modification obligation covering any overrun, then flat monthly outlays to the actual end.
# Data stops at 2026-11-30, the last reporting month.
months = "sequence(trunc(baseline_start, 'MM'), trunc(actual_end, 'MM'), interval 1 month)"
award = proj.selectExpr("project_id", "'obligation' AS txn_type", "contract_value AS amount",
                        "date_add(baseline_start, 5) AS txn_date")
mods = proj.filter("total_cost > contract_value").selectExpr(
    "project_id", "'obligation' AS txn_type", "total_cost - contract_value AS amount",
    "date_add(baseline_start, cast(dur / 2 AS int)) AS txn_date")
outlays = proj.selectExpr("project_id", "total_cost", f"explode({months}) AS m", f"size({months}) AS n").selectExpr(
    "project_id", "'outlay' AS txn_type", "total_cost / n AS amount", "date_add(m, 14) AS txn_date")
fin = (award.unionByName(mods).unionByName(outlays).filter("txn_date <= date'2026-11-30'")
       .withColumn("rn", F.row_number().over(Window.orderBy("txn_date", "project_id", "txn_type")))
       .withColumns({"txn_id": F.expr("format_string('TXN-%06d', rn)"), "amount": F.expr("round(amount, 2)"),
                     # History before September arrives in the first drop, like a day-one backfill extract.
                     "reporting_period": F.expr("IF(txn_date < date'2026-09-01', '2026-09', date_format(txn_date, 'yyyy-MM'))")})
       .cache())

# Generator check before defects are planted: outlays on completed projects equal final cost within 1%.
paid = fin.filter("txn_type = 'outlay'").groupBy("project_id").agg(F.sum("amount").alias("paid"))
err = paid.join(proj.filter("done"), "project_id").selectExpr("abs(paid / total_cost - 1) AS e")
assert err.count() == 120 and err.filter("e > .01").count() == 0, "completed outlays do not reconcile"

# COMMAND ----------

# ~3% planted defects by row number, for Phase 2 expectations: null amounts and orphan project IDs.
fin_bad = fin.withColumns({
    "amount": F.expr("IF(rn % 67 = 0, NULL, amount)"),
    "project_id": F.expr("IF(rn % 67 = 33, format_string('PIIA-9%03d', rn % 1000), project_id)")})
summary = {"drop": DROP, "total_txns_all_periods": fin.count()}
for p in WRITE:
    path = f"{BASE}/finance/{p}"
    (fin_bad.filter(F.col("reporting_period") == p).select("txn_id", "project_id", "txn_type", "amount", "txn_date")
     .coalesce(1).write.mode("overwrite").json(path))
    back = spark.read.json(path)
    expected = fin.filter(F.col("reporting_period") == p).count()
    assert back.count() == expected > 0, f"{p}: finance row count mismatch"
    summary[p] = back.selectExpr("count(*) rows", "sum(IF(txn_type = 'outlay', 1, 0)) outlays",
                                 "sum(IF(amount IS NULL, 1, 0)) null_amount",
                                 "sum(IF(project_id LIKE 'PIIA-9%', 1, 0)) orphan_ids",
                                 "round(sum(amount) / 1e6, 1) usd_m").first().asDict()
print(summary)
dbutils.notebook.exit(str(summary))
