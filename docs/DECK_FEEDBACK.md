# Pitch deck feedback (checked against the code)

Review of the submission deck (7 slides) against `agent/clinic_planner/agent.py`, `tools.py`,
`data/FINDINGS.md` and the front end. The short version: the code is much stronger than the deck.
Slides 6 and 7 still have only the template text, and those are the two slides where our best
work would show.

## Fix before we submit

1. **The deck is readable by anyone with the link.** The team slide has phone numbers and emails.
   Restrict sharing to the organizers.
2. **There are 7 slides; the template says 6.** Delete slide 1, the instructions slide.
3. **The team slide isn't fully filled out**, and the template says it must be:
   - The last row is missing "Project Sharing".
   - There are three empty rows to delete.
   - One "Yes" is in italics and the others aren't.
4. **Slides 4 and 5 have black highlight boxes behind the text** (pasted formatting). Paste as
   plain text instead (Cmd+Shift+V).

## Slide 4 (Challenge): too generic, use our own numbers

As written, it could describe any team's project. `data/FINDINGS.md` has a sharper story:

- Fulton County has 326 tracts and 67 care sites.
- 135 tracts are further from safety-net care than from other care, and the worst is 28.6 km away.
- **There are 0 active federal shortage areas.** The federal signal is silent, so you can't simply
  look up the answer.

Also name the user: one outreach lead, one van, four Saturdays.

## Slide 5 (Impact): show the result, not the promise

The code produces a plan we can quote:

- **Reach:** the plan covers 21.6% uninsured adults aged 18–64 against 10.9% for the county, and
  23.4% of households without a car against 10.4%.
- **No race in the model:** the plan reaches poorer, more Black and Hispanic tracts, but race was
  never an input. It appears only in the audit.
- **The self-correction:** the plan under-reached people 65+ (9.8% vs 12.3% county). The auditor
  rejected it, and the planner raised `age_weight` and tried again. That is judge question 4
  ("where did your system reject its own first answer?"), and the deck never mentions it. Show the
  before and after.
- **What the user gets:** a parking spot per tract, from Google Places, and a flyer in English and
  Spanish.

## Slide 6 (Sources): empty. Fill it from the code, with the scale of each source

Judges check which numbers are measured and which are modeled, so give each source its scale:

| Source | Scale | Used by |
|---|---|---|
| `burden_tracts` (CDC PLACES modeled estimates + ACS) | census tract | planner |
| `tract_access`: straight-line km to any site and to a safety-net site | tract | planner |
| `care_sites` (HRSA / FQHC) | facility point | access distances, map |
| `shortage_areas` (HPSA) | polygon. Fulton has 0 active | coordinator |
| `disease_weekly` | 4-county region, **not a neighborhood** | coordinator |
| `exposure_tracts` (PM2.5) | 12 km grid, **not used to rank** (varies only 1.05× across the county) | coordinator |
| `van_need_v1`: **our view**, need + barrier score | tract | planner |
| ACS 2020 race/ethnicity (`bigquery-public-data`) | tract | **auditor only** |
| Google Places, Census TIGERweb | points, outlines | site scout, map |

## Slide 7 (Architecture): empty. The diagram is already in the `agent.py` docstring

```
coordinator (tools + Google-managed BigQuery MCP)
 └─ clinic_plan_pipeline (Sequential)
     ├─ Loop ≤3: planner ⇄ auditor
     ├─ site_scout
     ├─ communicator (EN/ES flyer)
     └─ assembler (plain code, no model)
```

- Label the arrows with the shared state keys: `plan`, `audit_feedback`, `audit_verdict`, `sites`,
  `flyer`. That answers judge question 2 (a key written by one agent and read by another).
- Say that the planner and auditor both run with `include_contents="none"`. The auditor sees race
  data and the planner never does; it gets only the race-free `feedback_for_planner`.
- Show the conflicting instructions: the auditor's "hedge, cite, refuse" against the communicator's
  "warm, sixth-grade reading level". That is judge question 3.
- Show deployment: the agent and the UI each run on Cloud Run.

## Smaller points

- The deck says "Vankare" and the UI says "Health Van Planner". Pick one name.
- The code lists what it can't know (modeled rates, a four-county illness signal, straight-line
  distances), and the challenge rewards that honesty. Put one line of it on slide 5 or 7.
