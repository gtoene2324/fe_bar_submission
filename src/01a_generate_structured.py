# Databricks notebook source
# MAGIC %md
# MAGIC # 01a: Project registry and truth table (PySpark)
# MAGIC Fictional Park Infrastructure Investment Act (PIIA) projects. Writes the registry CSV per monthly drop and
# MAGIC `ref_project_master` (truth for 01b, 01c, and later checks). One seed rebuilds all; `drop` filters the writes.

# COMMAND ----------

from pyspark.sql import functions as F

for k, v in {"catalog": "gtoen_cbp_classic_o1qvi1_catalog", "schema": "nps_capital", "drop": "2026-09", "seed": "20261130"}.items():
    dbutils.widgets.text(k, v)
CAT, SCH, DROP = (dbutils.widgets.get(k) for k in ("catalog", "schema", "drop"))
S = int(dbutils.widgets.get("seed"))
PERIODS = ["2026-09", "2026-10", "2026-11"]
WRITE = PERIODS if DROP == "all" else [DROP]
assert set(WRITE) <= set(PERIODS), f"unknown drop {DROP}"
BASE = f"/Volumes/{CAT}/{SCH}/raw_landing"
# Created in code: as bundle resources, dev mode would prefix the names and `bundle destroy` would drop data.
spark.sql(f"CREATE SCHEMA IF NOT EXISTS {CAT}.{SCH} COMMENT 'NPS PIIA capital program tracker (synthetic)'")
spark.sql(f"CREATE VOLUME IF NOT EXISTS {CAT}.{SCH}.raw_landing COMMENT 'Raw drops: registry, finance, PDFs'")

# COMMAND ----------

# Remote parks cost more (labor, freight, short seasons). Water systems overrun most (buried conditions).
parks = spark.createDataFrame([
    (0, "ACAD", "Acadia", "NER", .3), (1, "SHEN", "Shenandoah", "NER", .2), (2, "GETT", "Gettysburg", "NER", .1),
    (3, "GRSM", "Great Smoky Mountains", "SER", .3), (4, "EVER", "Everglades", "SER", .5), (5, "BISC", "Biscayne", "SER", .6),
    (6, "YELL", "Yellowstone", "IMR", .8), (7, "GRCA", "Grand Canyon", "IMR", .7), (8, "GLAC", "Glacier", "IMR", .9),
    (9, "YOSE", "Yosemite", "PWR", .6), (10, "OLYM", "Olympic", "PWR", .7), (11, "HAVO", "Hawaii Volcanoes", "PWR", .9)],
    "park_idx int, park_code string, park_name string, region string, park_remote double")
assets = spark.createDataFrame([("road", 17.8, .08), ("water_wastewater", 17.2, .14), ("visitor_center", 17.4, .06),
                                ("housing", 16.8, .10), ("trail_bridge", 16.2, .04)],
                               "asset_type string, log_budget double, base_overrun double")
# True overrun drivers, so Phase 4 feature importance can be checked against them.
COEF = {"remoteness": .10, "per_contract_mod": .03, "per_open_risk": .05, "noise_sd": .04}
RISKS = "'supply chain delays','contractor labor shortage','weather window loss','permitting / NEPA review','scope change','unforeseen site conditions'"

# One partition keeps rand(seed) reproducible; all draws happen before any join.
draws = {f"u{i}": F.expr(f"rand({S + i})") for i in range(1, 12) if i != 7} | {f"z{i}": F.expr(f"randn({S + i})") for i in range(12, 16)}
proj = (spark.range(200, numPartitions=1).withColumns(draws)
        .withColumns({"done": F.expr("id < 120"), "park_idx": F.expr("cast(floor(u1 * 12) AS int)"),
                      "asset_type": F.expr("CASE WHEN u2 < .30 THEN 'road' WHEN u2 < .55 THEN 'water_wastewater' "
                                           "WHEN u2 < .70 THEN 'visitor_center' WHEN u2 < .85 THEN 'housing' ELSE 'trail_bridge' END")})
        .join(parks, "park_idx").join(assets, "asset_type")
        .withColumns({"project_id": F.expr("format_string('PIIA-%04d', id + 1)"),
                      "remoteness_index": F.expr("round(least(1.0, greatest(0.0, park_remote + .05 * z12)), 2)"),
                      "baseline_budget": F.expr("round(exp(log_budget + .5 * z13), -3)"),
                      "dur": F.expr("cast(IF(done, 300 + 300 * u5, 500 + 600 * u5) AS int)"),
                      # Completed projects finish (with slip) before mid-2026; active ones run into 2027-2029.
                      "baseline_start": F.expr("date_add(IF(done, date'2022-01-01', date'2024-07-01'), cast(u6 * IF(done, 500, 650) AS int))"),
                      "pm_email": F.expr("lower(park_code) || '.pm@nps.example.gov'")})
        .withColumns({"contract_mod_count": F.expr("cast(floor(u3 * (2 + 6 * remoteness_index)) AS int)"),
                      "open_risk_count": F.expr("cast(least(3, floor(u4 * (1 + 3 * remoteness_index))) AS int)"),
                      "appropriated_amount": F.expr("round(baseline_budget * (1.10 + .25 * u8), -3)"),
                      "contract_value": F.expr("round(baseline_budget * (.75 + .15 * u10), -3)"),
                      "baseline_end": F.expr("date_add(baseline_start, dur)")})
        .withColumns({"overrun": F.expr(f"least(.6, greatest(-.05, base_overrun + {COEF['remoteness']} * remoteness_index + "
                                        f"{COEF['per_contract_mod']} * contract_mod_count + {COEF['per_open_risk']} * open_risk_count + "
                                        f"{COEF['noise_sd']} * z14))"),
                      "risk_flags": F.expr(f"array_join(slice(array({RISKS},{RISKS}), cast(u11 * 6 AS int) + 1, open_risk_count), ', ')")})
        # Slip shares the overrun drivers, so reported schedule slip is an early warning, not a cause.
        .withColumns({"slip": F.expr("least(.8, greatest(-.05, .9 * overrun + .05 * z15))"),
                      "total_cost": F.expr("baseline_budget * (1 + overrun)")})
        .withColumn("actual_end", F.expr("date_add(baseline_end, cast(dur * slip AS int))"))
        .cache())

# COMMAND ----------

# Monthly snapshots. PMs recognize slip gradually, so forecast end drifts out as work progresses.
snap = (proj.crossJoin(spark.createDataFrame([(p,) for p in PERIODS], "reporting_period string"))
        .withColumns({"status": F.expr("IF(done, 'completed', 'in_progress')"),
                      "pct_complete": F.expr("IF(done, 100.0, round(least(95.0, greatest(5.0, datediff(last_day(to_date("
                                             "reporting_period || '-01')), baseline_start) / (dur * (1 + slip)) * 100)), 1))"),
                      "final_cost": F.expr("IF(done, round(total_cost, -3), NULL)")})
        .withColumns({"forecast_end": F.expr("IF(done, actual_end, date_add(baseline_end, cast(dur * slip * pct_complete / 100 AS int)))"),
                      # PMs ask for the gap they can already see, which grows with progress.
                      "requested_funds": F.expr("IF(done, 0, round(greatest(total_cost - appropriated_amount, 0)"
                                                " * pct_complete / 100, -4))")}))
REGISTRY = ["project_id", "park_code", "park_name", "region", "asset_type", "remoteness_index", "baseline_budget",
            "appropriated_amount", "contract_value", "contract_mod_count",
            "open_risk_count", "baseline_start", "baseline_end", "forecast_end", "pct_complete", "status", "final_cost",
            "pm_email", "reporting_period"]
in_drop = F.col("reporting_period").isin(WRITE)
master = snap.filter(in_drop).select(*REGISTRY, F.round("overrun", 4).alias("true_overrun_pct"), "risk_flags",
                                     "requested_funds", "actual_end")
tbl = f"{CAT}.{SCH}.ref_project_master"
w = master.write.mode("overwrite")
if spark.catalog.tableExists(tbl):  # a rerun of one drop replaces only its period
    w = w.option("replaceWhere", "reporting_period IN ('" + "','".join(WRITE) + "')")
w.saveAsTable(tbl)
spark.sql(f"COMMENT ON TABLE {tbl} IS 'Synthetic truth per project and period (incl. true overrun)'")  # tags: Phase 3

# ~3% registry defects for Phase 2 expectations, fixed by row id so counts are known: 4 bad rows + 2 duplicates of 202.
reg = snap.withColumns({
    "baseline_budget": F.expr("IF(id = 17, -baseline_budget, baseline_budget)"),         # negative budget
    "appropriated_amount": F.expr("IF(id = 58, NULL, appropriated_amount)"),             # missing appropriation
    "baseline_end": F.expr("IF(id = 99, date_sub(baseline_start, 30), baseline_end)"),   # end before start
    "region": F.expr("IF(id = 140, 'XXR', region)")})                                    # unknown region
reg = reg.unionByName(reg.filter("id IN (33, 171)"))                                     # duplicate rows
for p in WRITE:  # one part file per period folder; Auto Loader reads folders
    reg.filter(F.col("reporting_period") == p).select(REGISTRY).coalesce(1).write.mode("overwrite") \
        .option("header", True).csv(f"{BASE}/projects/{p}")

# COMMAND ----------

# Assertions fail the job loudly if a drop is not what downstream phases expect.
summary = {"drop": DROP, "coefficients": COEF}
for p in WRITE:
    rows = spark.read.option("header", True).csv(f"{BASE}/projects/{p}").count()
    assert rows == 202, f"{p}: expected 202 registry rows, got {rows}"
    summary[p] = {"registry_rows": rows}
assert spark.table(tbl).filter(in_drop).count() == 200 * len(WRITE)
summary["portfolio"] = proj.selectExpr("count(*) projects", "round(sum(baseline_budget) / 1e9, 2) budget_bn",
                                      "round(avg(IF(done, overrun, NULL)), 4) mean_overrun_done").first().asDict()
print(summary)
dbutils.notebook.exit(str(summary))
