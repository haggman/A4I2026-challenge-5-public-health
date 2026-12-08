# Front end: mock data

`mock_plan.json` is the shape we've agreed the agent will return. Build the UI against it now
and swap in the live agent later. All numbers are real (queried from `a4i_health` on
2026-12-08); only the flyer text and the agents' exact wording are placeholders.

| Key | Use it for |
|---|---|
| `county` | Header, and `center` for the initial map view |
| `stops` | The four Saturdays: date, tract, coordinates, numbers, and a one-line `reason` |
| `rejected_stops` | Draw on the map as ✕: the stop the auditor sent back, and why |
| `trace` | The "How the plan was made" panel: planner proposes → auditor rejects → planner revises → auditor approves → communicator writes. `state_key` is the session-state key each agent wrote |
| `audit.first_plan` / `audit.final_plan` | The "Who it reaches" tab: plan vs county, before and after the revision |
| `limits` | The "What we couldn't tell you" tab: each claim, its scale, and whether it's modeled or measured |
| `clinics` | Map markers. `safety_net: true` = takes uninsured patients (FQHC / health center); `false` = hospital |
| `flyer.en` / `flyer.es` | The flyer tab (placeholder text) |

The story the mock tells: the first plan reached poorer, less-insured neighborhoods but only
9.8% of its residents were 65+ (county: 12.3%). The auditor rejected it; the planner swapped
tract 011430 for 010214; the revised plan reaches 15.0% aged 65+ and far more households
without a car, at the cost of a lower uninsured share (18.9% vs 21.6%).
