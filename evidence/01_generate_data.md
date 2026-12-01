# Evidence: Phase 1 synthetic data generation

Captured 2026-11-30 from the dev workspace. Output below is copied from the job run and from SQL run on the Serverless Starter Warehouse.

## Job run

- Job: `[dev grant_toeneboehn] nps generate data` (Asset Bundle `nps-capital-tracker`, target `dev`, serverless)
- Run ID: `112165019028837`, parameters `drop=2026-09`, `seed=20261130`

| Task | Notebook | Result | Duration |
|---|---|---|---|
| registry | `src/01a_generate_structured.py` | SUCCESS | 45 s |
| finance (after registry) | `src/01b_generate_finance.py` | SUCCESS | 22 s |
| reports (after registry) | `src/01c_generate_reports.py` | SUCCESS | 27 s |

Notebook exit values:

```
registry: {'drop': '2026-09', 'coefficients': {'remoteness': 0.1, 'per_contract_mod': 0.03, 'per_open_risk': 0.05, 'noise_sd': 0.04},
           '2026-09': {'registry_rows': 202}, 'portfolio': {'projects': 200, 'budget_bn': 7.09, 'mean_overrun_done': 0.262}}
finance:  {'drop': '2026-09', 'total_txns_all_periods': 4107,
           '2026-09': {'rows': 3949, 'outlays': 3577, 'null_amount': 58, 'orphan_ids': 59, 'usd_m': 14992.4}}
reports:  {'drop': '2026-09', '2026-09': {'pdfs': 60, 'with_funding_request': 33}}
```

`usd_m` adds obligations and outlays together. They are split out under "Finance extract".

Earlier runs: `367388301144141` failed in the finance task (`date_add` got a BIGINT from `dur DIV 2`; fixed with `cast(dur / 2 AS int)`). Run `805599584527723` passed but left 79 of 80 active projects short of funds, so appropriations were changed to include a 10-35% contingency (see "Funding gap").

## Truth table: `gtoen_cbp_classic_o1qvi1_catalog.nps_capital.ref_project_master`

```
status      | projects | budget_bn | approp_bn | avg_overrun | with_request
completed   | 120      | 3.97      | 4.86      | 0.262       | 0
in_progress | 80       | 3.12      | 3.81      | 0.25        | 44
```

Overrun by region and asset type. Remote regions (IMR, PWR) and water systems overrun most, as the generator's coefficients intend:

```
region | projects | budget_m | avg_overrun        asset_type       | n  | avg_overrun
IMR    | 42       | 1520     | 0.322              water_wastewater | 51 | 0.289
NER    | 40       | 1325     | 0.168              housing          | 30 | 0.263
PWR    | 49       | 1792     | 0.306              road             | 57 | 0.259
SER    | 69       | 2449     | 0.234              trail_bridge     | 31 | 0.232
                                                  visitor_center   | 31 | 0.221
```

### Funding gap

```
projects_short | gap_m        -- active projects whose true cost exceeds appropriation
44             | 213
```

Appropriations are 110-135% of baseline budget, as federal capital budgets usually carry contingency. With 97-105% (first version), 79 of 80 projects were short and the gap could not single out the projects that need attention.

## Registry CSV: `raw_landing/projects/2026-09/`

```
rows | neg_budget | null_approp | end_before_start | bad_region | dups
202  | 1          | 1           | 1                | 1          | 2
```

200 projects plus 2 duplicates. The 6 planted defect rows (3%) match the rules in `01a`. Sample:

```
project_id | park_code | region | asset_type     | baseline_budget | appropriated_amount | mods | open_risks | pct_complete | status
PIIA-0001  | OLYM      | PWR    | visitor_center | 30983000        | 40723000            | 3    | 2          | 100.0        | completed
PIIA-0002  | YELL      | IMR    | road           | 153659000       | 192020000           | 2    | 3          | 100.0        | completed
PIIA-0003  | OLYM      | PWR    | trail_bridge   | 14826000        | 16486000            | 4    | 2          | 100.0        | completed
```

## Finance extract: `raw_landing/finance/2026-09/`

```
txn_type   | n    | usd_m | null_amount | orphan
outlay     | 3577 | 6824  | 51          | 51
obligation | 372  | 8168  | 7           | 8
```

The September drop carries all history from 2022 (backfill). October and November add 158 transactions between them. Planted defects: 58 null amounts and 59 orphan project IDs, 117 of 3,949 rows (3.0%). Before the defects are planted, the notebook asserts that outlays on all 120 completed projects reconcile to final cost within 1%.

## Status reports: `raw_landing/status_reports/2026-09/`

60 PDFs (`PIIA-0121_2026-09.pdf`, `PIIA-0124_2026-09.pdf`, ...). The notebook asserts that each one has exactly one row in `ref_ground_truth_reports`. Ground truth sample:

```
project_id | park_name             | asset_type   | pct  | risk_flags                                                  | blocker                                       | requested_funds
PIIA-0121  | Olympic               | road         | 81.9 | weather window loss, permitting / NEPA review, scope change | Awaiting approval of a contract modification. | 13210000
PIIA-0124  | Great Smoky Mountains | road         | 67.1 |                                                             | None reported.                                | 0
PIIA-0125  | Yellowstone           | trail_bridge | 16.2 | supply chain delays                                         | Awaiting approval of a contract modification. | 90000
PIIA-0126  | Olympic               | road         | 27.0 | contractor labor shortage, weather window loss              | Seasonal road closure limits site access.     | 3140000
```

Requested funds come from the funding gap the PM can see, scaled by percent complete, so PMs under-request early. 33 of the 60 reporting projects ask for money.

## Not yet run

Drops `2026-10` and `2026-11` are generated in Phase 2, after the pipeline's first run, to show Auto Loader picking up only new files.
