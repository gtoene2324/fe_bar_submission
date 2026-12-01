# Evidence: Phase 4 GenAI cost overrun and funding gap forecast

Captured 2026-12-01. Source: `src/04_ai_forecast.sql`, run on the Serverless Starter Warehouse. In production it runs as task `ai_forecast` of job `refresh_and_score`, after the pipeline.

## Approach

For each of the 79 active projects, `ai_query('databricks-claude-opus-5-5', ...)` gets the project's drivers as JSON: asset type, region, remoteness, budget, percent complete, contract mods, open risks, schedule slip, and the latest risks and blocker that `ai_extract` pulled from the status report PDF. It returns a final cost overrun estimate, a risk level, and a one-sentence rationale. SQL derives:

- predicted cost at completion (EAC) = baseline budget x (1 + predicted overrun)
- predicted funding gap = max(EAC - appropriation, 0)

The result is `gold_cost_forecast`. It is tagged `layer=gold` with `region` tagged `row_filter_dim=region`, so the Phase 3 ABAC region filter governs it with no extra policy. Consumers get SELECT.

**Why an LLM, not a trained model:** the program needed a forecast quickly and an explanation a PM or executive can read for every number. An earlier gradient-boosting notebook was dropped to save time. Accuracy is measured against the synthetic ground truth below, so it is reported, not assumed.

**Structured output:** `responseFormat` is rejected for this Claude endpoint ("Structured output is not supported for this model because its translation requires forced tool use"). The prompt asks for a JSON object instead, and `from_json` parses it. All 79 responses parsed.

## Prompt grounding: before and after

The first run gave the model only the project's drivers. It ranked projects well but underestimated badly, because it had no sense of how large overruns run in this program. The second run adds the program's own history to each prompt: the average overrun of completed projects in the same region and asset type, from `silver_projects`.

| Metric (79 active projects vs ground truth) | Drivers only | + program history | Regional-mean baseline |
|---|---|---|---|
| Mean absolute error (overrun fraction) | 0.1042 | **0.0480** | 0.0734 |
| Correlation with true overrun | 0.861 | 0.840 | n/a |
| Average predicted overrun | 0.149 | 0.239 | n/a |
| Projects flagged with a funding gap (true: 44) | 18 | **44** | n/a |
| Gap flag correct (short vs not short) | 67.1% | **89.9%** | n/a |
| Total predicted funding gap (true: $212.5M) | $36.5M | **$177.2M** | n/a |

With grounding, the forecast is 35% more accurate than the regional historical mean a program office would use today (MAE 0.048 vs 0.073). It also flags the right number of short projects, and gets short vs not short right 9 times in 10. It still understates the total gap by about 17%, which a production version could correct by calibrating against completed projects each month.

## Output

```
projects | parsed | with_gap | predicted_gap_m | avg_overrun
79       | 79     | 44       | 177.2           | 0.239
```

By region:

```
region | projects short | predicted gap ($M)
IMR    | 18             | 85.4
PWR    | 12             | 57.8
SER    | 13             | 33.6
NER    | 1              | 0.5
```

Remote regions (Intermountain, Pacific West) carry 81% of the predicted gap, which matches the generator's true drivers.

By risk level:

```
risk_level | projects | avg predicted overrun
high       | 18       | 0.359
medium     | 52       | 0.218
low        | 9        | 0.124
```

## Largest predicted gaps, with the model's reasoning

```
PIIA-0195 | Glacier | water_wastewater | 0.34 | $11.57M | high
  "Starting from the 0.351 average for IMR water/wastewater projects, high remoteness (0.86) and a 103-day slip at
   only 46% complete push the estimate up, while just 2 contract modifications and 1 open risk offset this, for a
   net estimate slightly below the peer average."
PIIA-0184 | Olympic | road | 0.34 | $10.94M | high
  "Starting from the 0.313 average for PWR road projects, I adjusted slightly upward because of high remoteness
   (0.76), a 143-day schedule slip at only 45% complete, and open scope-change and unforeseen-site-condition risks,
   partly offset by just one contract modification and no reported blocker."
PIIA-0140 | Glacier | visitor_center | 0.29 | $10.42M | high
  "Starting from the 0.258 regional visitor-center average (a thin two-project sample), I adjusted upward for high
   remoteness (0.87), six contract modifications and a 67-day slip with only a third of the work complete, partly
   offset by just one open risk."
PIIA-0121 | Olympic | road | 0.36 | $8.96M | high
  "Starting from the 0.313 PWR road average, I adjusted upward for high remoteness (0.82), a 209-day schedule slip,
   six contract modifications with another pending approval, and open weather, NEPA and scope-change risks,
   tempered slightly because the project is nearly 90% complete."
```

The rationale names the peer-group baseline it started from and each adjustment. A PM can challenge a specific driver, and an executive can repeat the reason in a briefing.

## Business read

PMs have requested $85.9M so far (`evidence/02_pipeline.md`). The forecast puts the gap at $177.2M across 44 projects, against a true $212.5M. That is about $91M of shortfall leadership can see and plan for now, months before PMs ask for it.
