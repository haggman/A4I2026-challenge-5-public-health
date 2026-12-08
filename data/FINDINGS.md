# Data lane: Fulton County (13121), first pass

Loaded with `bash scripts/load.sh 13121` into the team project, dataset `a4i_health`.
All row counts match the organizers' published numbers (326 tracts, 67 care sites,
135 tracts further from safety-net care, worst 28.6 km, 0 shortage areas).

## Files

| File | What it is |
|---|---|
| `sql/van_need_v1.sql` | Creates the view `a4i_health.van_need_v1`: one row per tract with need, barrier and van scores |
| `sql/equity_audit.sql` | Plan-vs-county comparison, including race/ethnicity. Auditor only. Parameter `@stops` |
| `agent/tools/data_tools.py` | `score_tracts`, `pick_stops` (planner) and `equity_audit` (auditor), ready to use as ADK function tools |

## The score (v1, open to change: judges grade this choice)

- **need_score**: uninsured 18-64 (counted double), low routine-checkup rate, chronic illness
  (diabetes + high blood pressure + COPD). Within-county percentile ranks.
- **barrier_score**: geometric mean of distance to a safety-net clinic and no-vehicle share,
  so a tract only scores high if it is far away *and* has few cars.
- **van_score** = 0.5 need + 0.5 barrier. `need_weight` is a parameter in the tools.
- Stops: highest van_score first, at least 5 km apart.

## Draft month (need_weight 0.5, 5 km apart)

| Stop | Tract | Uninsured (approx.) | km to safety-net | No car |
|---|---|---:|---:|---:|
| 1 | 13121007604 | ~632 | 4.6 | 33% |
| 2 | 13121007400 | ~722 | 3.9 | 32% |
| 3 | 13121011430 | ~1,080 | 13.5 | 7% |
| 4 | 13121008701 | ~590 | 4.4 | 29% |

## Equity audit of that draft

| | Plan (4 tracts) | Fulton County |
|---|---:|---:|
| People | 15,616 | 1,051,550 |
| Black | 63.6% | 43.1% |
| Hispanic | 25.4% | 7.2% |
| White | 6.8% | 39.3% |
| Asian | 0.6% | 7.3% |
| Pop-weighted median income | $29,347 (3 of 4 tracts) | $62,220 (138 of 326 tracts) |
| Uninsured 18-64 | 21.6% | 10.9% |
| No vehicle | 23.4% | 10.4% |
| **Age 65+** | **9.8%** | **12.3%** |

Reading: the plan lands on poorer, less-insured, less-car-owning neighborhoods with far
larger Black and Hispanic shares than the county, without race as an input. **But it
under-reaches older residents** (9.8% vs 12.3% aged 65+), probably because the uninsured
measure is 18-64 and Medicare covers most people over 65. That is a real disagreement for
the auditor to raise with the planner.

## Findings worth a slide

- **Air pollution can't rank neighborhoods.** PM2.5 runs 8.98 to 9.81 across all 326
  tracts (p90/p10 = 1.05x) and takes only 64 distinct values: it is a 12 km grid. Uninsured
  varies 3.16x across the same tracts.
- **The top of the ranking is nearly tied** (van_score 0.76 down to 0.69 across the top 15),
  so the weights decide the list. Show alternatives and argue for one.
- **Stop 3 is a different kind of need**: 13.5 km from safety-net care, but only 7% of
  households have no car.
- **README tract 13121010214** (43% no vehicle, 8.1 km) ranks #5 on v1 with no tuning.
- **`pct_lack_transport` is not in the loaded `burden_tracts`**, though the README lists it.
  Transport here = `pct_no_vehicle` (car ownership, not "can get a ride").
- **Median income is missing for 184 of 327 Fulton tracts** in the public ACS 2016-2020 table.
  Race columns are complete.
- `shortage_areas` is empty for Fulton on purpose (all 99 designations proposed for withdrawal).

## Not done yet

- PLACES confidence intervals (`_crude95ci`) are not loaded, so we can't yet say which
  ranking differences are real.
- `disease_weekly` summary for the context agent (label it: four-county Health Service Area).
- The Python tools compile but have not been run end to end against BigQuery. When deploying,
  ship `sql/` alongside `agent/` (`equity_audit` reads the SQL file).

## Update: the auditor's fix (computed, not hypothetical)

Swapping stop 3 (13121011430: 7% no car, 2% aged 65+) for **13121010214** (43% no car, 22%
aged 65+, 8.1 km from safety-net care) is the best single swap for older residents that keeps
the 5 km spacing and the average van score (0.745 → 0.743):

| | First plan | Revised plan | County |
|---|---:|---:|---:|
| Age 65+ | 9.8% | **15.0%** | 12.3% |
| No vehicle | 23.4% | **33.5%** | 10.4% |
| Uninsured 18-64 | 21.6% | 18.9% | 10.9% |
| Residents reached | 15,616 | 13,184 | |

A real trade-off, which is what the planner/auditor disagreement should show. Full numbers in
`frontend/mock_plan.json`.
