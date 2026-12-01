# Evidence: Phase 3 Unity Catalog governance

Captured 2026-12-01 on the Serverless Starter Warehouse. Source: `src/03_governance.sql`.

## Design in one paragraph

Gold tables carry governed tags. Two ABAC policies on the `nps_capital` schema apply one row filter and one column mask to every table tagged `layer=gold`, now and in future. Each policy function reads the caller's role and region from `ref_user_access` using `current_user()`. Changing a person's access is a one-row data change: no code or group changes. Consumers (`account users`) get `SELECT` on the 3 gold tables only. Bronze, silver, and ref tables get no consumer grants.

## Two platform constraints and how the design handles them

| Constraint | Handling |
|---|---|
| The shared account is at its governed-tag quota (`create-tag-policy` returned "The maximum number of tag policies allowed is reached for the account") | Reused existing generic governed tags without modifying them: `layer` (bronze, silver, gold), `row_filter_dim` (region), `classification` (confidential, restricted). The policies are attached to this schema only, so other teams' use of the same tags cannot reach these tables. |
| ABAC evaluates policies as the pipeline owner when it refreshes an MV, which would bake that role's filter into the data | Policies apply to gold only, and no pipeline table reads gold: all 3 gold MVs build from silver through one `scorecard()` function in `src/02_pipeline.py`. After refresh update `e5c8e9ee-d3f0-420b-ba35-7f57dedb758b`, gold still holds 196 projects and $8,571.7M appropriated. |

## Policies

```
Policy Name       | Policy Type | on_securable_fullname
nps_mask_contract | COLUMN_MASK | gtoen_cbp_classic_o1qvi1_catalog.nps_capital
nps_region_rows   | ROW_FILTER  | gtoen_cbp_classic_o1qvi1_catalog.nps_capital
```

Both apply `TO account users`, `FOR TABLES WHEN has_tag_value('layer', 'gold')`. The row filter matches columns tagged `row_filter_dim=region`; the mask matches columns tagged `classification=confidential`.

Existing catalog-level policies were checked for conflicts, since two row filters on one table would error. `abac_mf_atos_gate` and `abac_tpc_atos_gate` apply only to two test groups and hide every table lacking their own tags, which includes these. `test-policy` matches only `tower=TPC` tables. Neither conflicts.

## Tags (after the pipeline refresh, so they persist)

```
table tags                                        column tags
bronze_finance / projects / status_reports layer=bronze    gold_funding_gap.region        row_filter_dim=region
silver_finance / projects / status_reports layer=silver    gold_project_scorecard.region  row_filter_dim=region
gold_funding_gap / project_scorecard / risk_register layer=gold    gold_risk_register.region  row_filter_dim=region
ref_project_master, ref_ground_truth_reports classification=restricted    gold_project_scorecard.contract_value classification=confidential
```

Every table also carries the ungoverned tag `nps_data_origin=synthetic`. The governed `source` tag was not used because its allowed values belong to another team.

## Proof: same queries, four entitlement states

One identity changed its own row in `ref_user_access` between runs, then the row was restored to `executive, *`.

**Rows by region** (`gold_project_scorecard`):

```
executive / analyst            pm (IMR)                 no entitlement row
IMR | 42 | 1843.8              IMR | 42 | 1843.8        (no rows)
NER | 40 | 1670.5
PWR | 49 | 2211.7
SER | 65 | 2845.7
```

**Contract value mask** (same 3 projects):

```
project   | region | executive   | pm (IMR)    | analyst  | no row
PIIA-0002 | IMR    | 120,777,000 | 120,777,000 | 1.2E8    | (no rows)
PIIA-0121 | PWR    | 75,901,000  | (filtered)  | 8.0E7    | (no rows)
PIIA-0138 | SER    | 59,750,000  | (filtered)  | 6.0E7    | (no rows)
```

The analyst sees every region, but contract dollars are rounded to the nearest $10M. That is enough for portfolio analysis without exposing negotiated contract values.

**Funding requests by region** (`gold_funding_gap`, policy applies to the aggregate table too):

```
executive / analyst: IMR 32.1 | NER 0.0 | PWR 31.1 | SER 22.6 ($M)     pm (IMR): IMR 32.1     no row: (no rows)
```

**Risk register rows:** executive 56, pm (IMR) 26, analyst 56, no row 0.

## Lineage (system.access.table_lineage, captured automatically)

```
bronze_finance        -> silver_finance
bronze_projects       -> silver_projects
bronze_status_reports -> silver_status_reports
silver_finance        -> gold_project_scorecard
silver_projects       -> gold_project_scorecard
silver_status_reports -> gold_project_scorecard
gold_project_scorecard -> gold_funding_gap, gold_risk_register   (before the refactor; edges from silver appear after the lineage lag)
```

Lineage from the Volume path into bronze was not recorded for these Auto Loader tables in this workspace. The bronze rows carry `_source_file` instead, which links each row to its file (see `evidence/02_pipeline.md`).

## Known gap: inherited catalog grants (left as is, by decision)

`SHOW GRANTS ON SCHEMA nps_capital` shows principals with catalog-wide privileges that are inherited into this schema: `cbp-admin` (SELECT, USE SCHEMA), `test-mf-atos-group` and `test-tpc-atos-group` (SELECT, READ VOLUME, EXECUTE), plus three users with ALL PRIVILEGES. They can read bronze, silver, and `ref_*` directly. The two test groups get no rows from any table here because of the catalog gate policies above. The gold policies still filter and mask everyone in `account users`.

In production the catalog would grant only `USE CATALOG`, and the schema grants in `03_governance.sql` would be the only read path. The `ref_*` tables are labeled `classification=restricted` so a later policy can target them.
