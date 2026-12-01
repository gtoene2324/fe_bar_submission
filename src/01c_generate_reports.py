# Databricks notebook source
# MAGIC %md
# MAGIC # 01c: Status report PDFs and ground truth
# MAGIC Park managers send a monthly status report as a PDF. This writes one per selected active project per drop to
# MAGIC `raw_landing/status_reports/{period}/`, plus `ref_ground_truth_reports`, the true values behind every PDF, so
# MAGIC Phase 2 can score `ai_extract` accuracy. Selection and text come from Spark; reportlab only renders the PDF,
# MAGIC because Spark cannot write PDF.

# COMMAND ----------

# MAGIC %pip install reportlab -q

# COMMAND ----------

import io
import os
from pyspark.sql import functions as F
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

for k, v in {"catalog": "gtoen_cbp_classic_o1qvi1_catalog", "schema": "nps_capital", "drop": "2026-09"}.items():
    dbutils.widgets.text(k, v)
CAT, SCH, DROP = (dbutils.widgets.get(k) for k in ("catalog", "schema", "drop"))
PERIODS = ["2026-09", "2026-10", "2026-11"]
WRITE = PERIODS if DROP == "all" else [DROP]
BASE = f"/Volumes/{CAT}/{SCH}/raw_landing/status_reports"

# COMMAND ----------

# 60 of the 80 active projects report each month (the rest are late, as in real programs). Ordering by a hash of
# the project ID keeps the same 60 every month, so a project's reports form a time series.
BLOCKERS = ["None reported.", "Awaiting approval of a contract modification.",
            "Seasonal road closure limits site access.", "Utility relocation by a third party is pending."]
gt = (spark.table(f"{CAT}.{SCH}.ref_project_master")
      .filter(F.col("reporting_period").isin(WRITE) & (F.col("status") == "in_progress"))
      .withColumn("rank", F.expr("row_number() OVER (PARTITION BY reporting_period ORDER BY xxhash64(project_id))"))
      .filter("rank <= 60")
      .withColumns({"n": F.expr("cast(substring(project_id, 6) AS int)"),
                    "blocker": F.expr(f"element_at(array({', '.join(repr(b) for b in BLOCKERS)}), "
                                      "cast(substring(project_id, 6) AS int) % 4 + 1)"),
                    "file_path": F.expr(f"'{BASE}/' || reporting_period || '/' || project_id || '_' || reporting_period || '.pdf'")})
      .select("file_path", "reporting_period", "project_id", "park_name", "asset_type", "pm_email", "pct_complete",
              "risk_flags", "blocker", "requested_funds", "n")
      .cache())

# Four phrasings per field, chosen by project number, so extraction cannot rely on a fixed sentence or position.
PCT = ["Work is {v}% complete as of the end of the period.", "Physical progress stands at {v} percent.",
       "The contractor reports {v}% of scope in place.", "Percent complete: {v}"]
RISK = ["Top risks: {v}.", "Key risks this month include {v}.", "Risks being tracked: {v}.", "The team is monitoring {v}."]
FUNDS = ["The park requests ${v:,.0f} in additional funding.", "Estimated shortfall requiring reprogramming: ${v:,.0f}.",
         "Additional funds needed: ${v:,.0f}", "We request supplemental funding of ${v:,.0f} to complete scope."]
NO_FUNDS = ["No additional funds are requested.", "The project remains within available funding.",
            "No funding shortfall is anticipated.", "Additional funds needed: none"]


def render(row) -> bytes:
    """Build one PDF in memory. Volumes accept sequential writes only, so bytes are written in one call."""
    i, buf = row.n % 4, io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 720, "National Park Service: PIIA Monthly Project Status Report")
    c.setFont("Helvetica", 10)
    lines = [f"Project: {row.project_id}   Park: {row.park_name}   Asset: {row.asset_type.replace('_', ' ')}",
             f"Reporting period: {row.reporting_period}   Project manager: {row.pm_email}", "",
             "Progress", PCT[i].format(v=row.pct_complete), "",
             "Risks", RISK[i].format(v=row.risk_flags) if row.risk_flags else "No significant risks reported.", "",
             "Blockers", row.blocker, "",
             "Funding", FUNDS[i].format(v=row.requested_funds) if row.requested_funds > 0 else NO_FUNDS[i]]
    for k, text in enumerate(lines):
        c.drawString(72, 690 - 16 * k, text)
    c.save()
    return buf.getvalue()


rows = gt.collect()  # at most 180 small rows, so rendering on the driver is simpler than a UDF
for row in rows:
    os.makedirs(os.path.dirname(row.file_path), exist_ok=True)
    with open(row.file_path, "wb") as f:
        f.write(render(row))

# COMMAND ----------

tbl = f"{CAT}.{SCH}.ref_ground_truth_reports"
w = gt.drop("n").write.mode("overwrite")
if spark.catalog.tableExists(tbl):  # a rerun of one drop replaces only its period
    w = w.option("replaceWhere", "reporting_period IN ('" + "','".join(WRITE) + "')")
w.saveAsTable(tbl)
spark.sql(f"COMMENT ON TABLE {tbl} IS 'True field values behind each synthetic status report PDF'")

# Assertions: 60 PDFs per period on the Volume, each with exactly one ground-truth row.
summary = {"drop": DROP}
for p in WRITE:
    files = {f.path.replace("dbfs:", "") for f in dbutils.fs.ls(f"{BASE}/{p}") if f.name.endswith(".pdf")}
    truth = {r.file_path for r in spark.table(tbl).filter(F.col("reporting_period") == p).select("file_path").collect()}
    assert len(files) == 60 and files == truth, f"{p}: {len(files)} PDFs, {len(truth)} truth rows"
    summary[p] = {"pdfs": len(files), "with_funding_request": sum(r.requested_funds > 0 for r in rows if r.reporting_period == p)}
print(summary)
display(spark.table(tbl).filter(F.col("reporting_period").isin(WRITE)).drop("file_path").limit(5))
dbutils.notebook.exit(str(summary))
