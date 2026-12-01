# Evidence: Phase 7 Databricks App

Captured 2026-12-01. Source: `app/app.py` (UI), `app/backend.py` (Lakebase, Genie, briefing model), `app/app.yaml`, and `resources.apps.nps_app` in `databricks.yml`.

## Deployment

| Item | Value |
|---|---|
| App | `nps-capital-tracker`, Streamlit, deployed with `databricks bundle run nps_app` |
| URL | https://nps-capital-tracker-7474647752241014.aws.databricksapps.com |
| Status | `app_status=RUNNING compute=ACTIVE`, deployment `01f1ed4102551294953adab7ceabd062` SUCCEEDED |
| Service principal | `app-56oxd3 nps-capital-tracker` (client ID `56ce7658-3a3c-4dad-8070-afe70264db95`) |
| Resources | serving endpoint `databricks-claude-opus-5-5` (CAN_QUERY), Genie space `01f1ed3d63cc10d2a1a02da52b56a819` (CAN_RUN), Lakebase `projects/nps-capital-tracker/branches/production/databases/databricks-postgres` (CAN_CONNECT_AND_CREATE) |
| User scopes | `sql`, `dashboards.genie` (Genie runs as the signed-in user) |

Build log (excerpt):

```
[BUILD] Successfully installed databricks-sdk-0.171.0 psycopg-3.3.9 psycopg-binary-3.3.9
[BUILD] [INFO] Starting app with command: [streamlit run app.py]
[BUILD] [INFO] Deployment successful
```

## Least privilege for the app identity

The service principal can read only the 3 synced tables in Postgres. It gets nothing in Unity Catalog beyond its resources:

```
GRANT USAGE ON SCHEMA nps_capital TO "56ce7658-..."
GRANT SELECT ON nps_capital.lb_project_scorecard, nps_capital.lb_cost_forecast, nps_capital.lb_user_access TO "56ce7658-..."
grants after a snapshot refresh of lb_project_scorecard: [('lb_cost_forecast', 'SELECT'), ('lb_project_scorecard', 'SELECT'), ('lb_user_access', 'SELECT')]
```

`ALTER DEFAULT PRIVILEGES` for the sync role was refused ("permission denied to change default privileges"). The check above shows the grants persist through a refresh anyway, because snapshot refreshes reload the same table.

## What each audience sees (verified in the browser as the executive user)

**Executive overview**
- Headline: "Predicted shortfall $183.2M vs $85.9M requested: $97.4M not yet visible to leadership"
- KPI tiles: Appropriated $8,571.7M · Outlaid $6,857.2M · PM-requested funds $85.9M · Predicted funding gap $183.2M · Projects short of funds 43 of 79
- Chart: predicted gap (alert red) vs PM requests (gray) by region
- "Ten projects that need a funding decision", each with the AI rationale (top: PIIA-0195 Glacier water wastewater, 46% complete, $13.3M, high)

**Project manager view**: NER, as an executive picking a region: 18 active projects, predicted gap $1.2M, 0 high risk. Table columns: complete, spent, slip days, predicted overrun, predicted gap, risk. A PM is locked to their own region from `lb_user_access`.

**Ask the data** (Genie, as the signed-in user): "Compare reported funding requests with predicted funding gaps by region." returned a result table, the generated SQL, and: "Across the 4 regions shown, reported funding requests are lower than predicted funding gaps in every region ... IMR: $32.1M requested vs $90.4M predicted gap ... The largest mismatch is in IMR."

## Generated White House briefing (button output, verbatim)

Built only from the facts shown under it in the app (rounded figures passed to the model).

**Subject: PIIA predicted funding gap of $183.2M, with $97.4M not yet requested by parks**

### Bottom line
Of the $8,571.7M appropriated for the NPS Park Infrastructure Investment Act (PIIA), $6,857.2M has been spent, and 43 of 79 active projects are now predicted to run short of funds. The predicted funding gap is $183.2M, but park managers have requested only $85.9M, leaving $97.4M not yet requested.

### Where the gap is
| Region | Predicted gap | Requested |
|---|---|---|
| Intermountain | $90.4M | $32.1M |
| Pacific West | $56.7M | $31.1M |
| Southeast | $35.0M | $22.6M |
| Northeast | $1.2M | $0.0M |

### Decisions needed
- **PIIA-0195 Glacier water/wastewater ($13.3M):** The site is very remote, the work is 103 days behind schedule, and this $58.5M project is less than half done.
- **PIIA-0140 Glacier visitor center ($11.7M):** The site is very remote, the contract has been changed six times, and the work is 67 days behind with only a third complete.
- **PIIA-0150 Yellowstone road ($11.7M):** The project is mostly on track so far, but remoteness, seasonal closures and most of the work still ahead keep the risk real.
- **PIIA-0138 Biscayne road ($9.8M):** The work is 157 days behind, seasonal closures block access, and supply-chain and labor problems are unresolved.
- **PIIA-0121 Olympic road ($9.0M):** The work is 209 days behind, the contract has been changed six times with another change pending, and weather, environmental review and scope risks remain open. It is 90% done, which limits further growth.

### Recommended actions
- **Close the request gap in Intermountain and Pacific West.** Direct both regions to submit requests covering their unrequested shortfalls. Intermountain has requested $32.1M against a $90.4M gap.
- **Prioritize the two Glacier projects.** Fund the $13.3M and $11.7M Glacier gaps first, since together they account for the largest share of predicted shortfalls among top projects.
- **Track road project schedules monthly.** Require monthly schedule and contract-change reporting for the Yellowstone, Biscayne and Olympic roads. Also confirm whether Northeast's $1.2M gap needs a request.

## Fixes made during verification

The first deployment rendered the briefing badly, and three things were fixed:
1. The model returns content blocks (reasoning plus text), and the app printed the raw list. `backend.briefing()` now keeps only text blocks. The same bug crashed the download button ("Uncaught app exception" in the log at 04:36).
2. Streamlit markdown treats `$...$` as math, which ate the dollar figures. All markdown output now escapes `$`.
3. The prompt now passes pre-rounded figures, fixes the memo structure, and bans horizontal rules and rounding caveats.

Also fixed: chart colors (Streamlit orders series A-Z), the progress column showing 4,640%, raw column names, and unformatted dollar amounts.
