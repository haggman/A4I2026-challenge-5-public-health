# Agent architecture: Fulton County mobile clinic planner

One mobile clinic van, four Saturdays, one county (Fulton County, GA by default; six counties are loaded, one per session). The agent picks four census tracts,
checks who the plan reaches, suggests where to park in each, and writes a flyer for residents.
After each Saturday, it interviews the nurse, and the next plan learns from what the van saw.

Live: https://clinic-planner-214780842367.us-east1.run.app/dev-ui/?app=clinic_planner
Code: [`clinic_planner/agent.py`](clinic_planner/agent.py) (agents),
[`clinic_planner/tools.py`](clinic_planner/tools.py) (tools). Deploying: [`DEPLOY.md`](../DEPLOY.md).

## 1. The system at a glance

```mermaid
flowchart TD
    U([Outreach lead]) <--> C

    subgraph CR[Cloud Run: ADK 2.7.0, gemini-3.6-flash]
        C[coordinator<br/><i>answers questions, starts a plan</i>]
        subgraph P[clinic_plan_pipeline: SequentialAgent]
            subgraph L[plan_and_audit: LoopAgent, max 3 rounds]
                PL[planner<br/><i>never sees race</i>] -- "state: plan" --> AU[auditor<br/><i>sees race, only for auditing</i>]
                AU -- "state: audit_feedback<br/>(race-free, only if rejected)" --> PL
            end
            L --> SS[site_scout<br/><i>where to park</i>]
            SS --> CO[communicator<br/><i>bilingual flyer</i>]
            CO --> FA[clinic_flyer_artist<br/><i>code + Gemini image model</i>]
            FA --> AS[clinic_plan_assembler<br/><i>plain code, no model</i>]
        end
        C -- transfer --> P
        C -- transfer --> FR[field_reporter<br/><i>interviews the nurse after a clinic day</i>]
    end
    FR -- save_field_report --> FRT[(BigQuery<br/>a4i_health.field_reports)]
    FRT -. "state: field_notes<br/>(next plan)" .-> PL
    FRT -.-> SS

    C -. ad-hoc SQL .-> MCP[(BigQuery MCP server<br/>managed by Google)]
    C --> BQ[(BigQuery<br/>a4i_health)]
    PL --> BQ
    AU --> BQ
    AU --> ACS[(ACS census data<br/>bigquery-public-data)]
    SS --> GP[(Google Maps<br/>Places API)]
    SS --> BQ
    AS --> OUT([Clinic Plan])
```

**Six model agents and one code step.** Every model agent passes the "delete it" test: remove any
one and the answer gets worse in a specific way.

| Agent | Kind | Job | Remove it and... |
|---|---|---|---|
| `coordinator` | LlmAgent (root) | Talks to the outreach lead. Answers data questions, refuses what the data can't answer, and hands planning requests to the pipeline | No follow-up questions, no honest refusals |
| `planner` | LlmAgent | Picks 4 tracts, at least 5 km apart, and explains each | No plan |
| `auditor` | LlmAgent | Compares who the plan reaches with the whole county, race included. Rejects or approves, and states what each revision gained and cost | Under-served groups go unnoticed (in testing it caught older residents at 8.6% vs 12.3% county-wide) |
| `site_scout` | LlmAgent | Suggests a parking spot and a backup in each tract | The flyer has no real place to go |
| `communicator` | LlmAgent | Plain-language flyer in English and Spanish | Nothing residents can read |
| `field_reporter` | LlmAgent | After a clinic day, interviews the nurse (a conversation, not a form), saves the report to BigQuery; the next plan's site scout and planner read it | The van goes back to a spot the nurse said failed: nothing ever tells the system what the data can't see |
| `clinic_flyer_artist` | BaseAgent, calls a Gemini image model | One text-free header illustration per stop ("Nano Banana": `gemini-3.1-flash-image`, falling back to `gemini-2.5-flash-image`), saved as ADK artifacts for the illustrated flyer PDFs. The PDF prints every word, so the model can't misspell an address | Code, not an agent: no judgment, and plans still finish if it fails |
| `clinic_plan_assembler` | BaseAgent, no model | Assembles the final Clinic Plan from shared state | Formatting needs no judgment, so it is code, not a model |

## 2. Why it is split this way

**The race rule forces the planner/auditor split.** The challenge bans race as a model input but
requires it to audit the output. One agent cannot do both. So:

- The **planner**'s tools (`pick_stops`, `score_tracts`) read only need, distance and car access.
  No race column is reachable from them.
- The **auditor**'s tool (`equity_audit`) joins census race data, and only the auditor sees it.
- Both run with `include_contents="none"`: each sees only its own instructions and the state
  keys named in them, never the conversation or the other agent's reasoning.
- The only thing that flows back to the planner is `feedback_for_planner`, which the auditor is
  instructed to phrase in the planner's own terms ("raise age_weight") and never in terms of race.

The planner therefore never learns race, even indirectly, while the outreach lead still sees, in
the audit report, exactly who the plan reaches.

**The field reporter closes the loop on our biggest limitation.** Distances are straight lines and
no national list has the free clinics people use. Only the van sees that people had to cross six
lanes to reach it. The field reporter is conversational (multi-turn, follow-up questions), unlike
every other agent, which works from state alone; and it must never record patient details.

**The other splits are about conflicting instructions.** The auditor must hedge, cite numbers and
caveats. The communicator must be warm, short and plain, at a sixth-grade reading level, in two
languages. The site scout needs a different data source (Google Maps) and a different unit
(a building, not a tract). One prompt doing all of this would do each part worse.

## 3. One planning run, step by step

```mermaid
sequenceDiagram
    actor Lead as Outreach lead
    participant C as coordinator
    participant PL as planner
    participant AU as auditor
    participant SS as site_scout
    participant CO as communicator
    participant AS as assembler

    Lead->>C: "Plan next month's four Saturday stops"
    C->>PL: transfer to clinic_plan_pipeline (state reset)
    PL->>PL: pick_stops(age_weight=0)
    PL->>AU: state.plan (round 1)
    AU->>AU: equity_audit(4 tract IDs)
    AU-->>PL: REJECT: 65+ share 8.6% vs 12.3% county<br/>feedback: "raise age_weight" (no race)
    PL->>PL: pick_stops(age_weight=0.3)
    PL->>AU: state.plan (round 2)
    AU->>AU: equity_audit + comparison with round 1
    AU->>SS: APPROVE, with what the revision gained and cost (loop exits)
    SS->>SS: find_parking_sites × 4 tracts
    SS->>CO: state.sites
    CO->>AS: state.flyer
    AS->>Lead: Clinic Plan (stops, history, where to park, audit, limits, flyer)
```

If the auditor still rejects after 3 rounds, the loop stops and the pipeline continues, and the
Clinic Plan says "final verdict: rejected" with the auditor's reasons. The disagreement is shown,
not hidden.

## 4. Shared state: how agents talk to each other

Agents never call each other directly. They read and write keys in the ADK session state. This is
also the front end's API: everything below can be read with `GET /apps/clinic_planner/users/{user}/sessions/{session}`.

| Key | Written by | Read by | Contents |
|---|---|---|---|
| `plan_request` | pipeline start (callback) | planner | The lead's request, word for word |
| `plan` | planner | auditor, site_scout, communicator, assembler | The proposed stops, the rule used, and a final `STOP_IDS:` line |
| `audit_feedback` | auditor (`record_audit`) | planner | What to fix, race-free; empty once approved |
| `audit_report` | auditor | assembler | The full audit for humans, race included |
| `previous_audit_report`, `last_audit` | auditor | auditor | Last round's audit, for the round-to-round comparison |
| `audit_verdict`, `audit_rounds` | auditor | site_scout, assembler | approved / rejected, and how many rounds ran |
| `trace` | planner (callback), auditor | assembler, front end | Every proposal and verdict, in order: the "how the plan was made" history |
| `field_notes` | pipeline start, from BigQuery `field_reports` (written by field_reporter) | planner, site_scout, assembler | Recent nurse reports: where the van parked, what went wrong, whether to avoid the spot |
| `sites` | site_scout | communicator, assembler | Spot and backup per tract, with what to check on the ground |
| `flyer` | communicator | assembler | English and Spanish flyer |
| `clinic_plan` | assembler | front end | The finished Clinic Plan as markdown |

`audit_feedback` is the only key that crosses from the auditor back to the planner, which is how
the race rule is enforced by design rather than by trust.

## 5. Tools

**Built by us** (Python functions, in `tools.py`). Every result carries a note naming its scale
(tract, 12 km grid, four-county region) so agents can't blend scales.

| Tool | Used by | What it does |
|---|---|---|
| `pick_stops` | planner | Ranks tracts by `van_score` and greedily picks N at least `min_km_apart`; `need_weight`, `age_weight` and `exclude_geo_ids` let the planner respond to feedback |
| `score_tracts` | planner | The top-ranked tracts, to explain choices |
| `equity_audit` | auditor | Population-weighted plan vs county: race and ethnicity, income, uninsured adults 18–64, no vehicle, 65+, distance. From round 2, the change since the last plan, each labeled a gain or a cost, with dropped and added tracts |
| `record_audit` | auditor | Saves the verdict, the report and the race-free feedback; ends the loop on approval |
| `save_field_report` | field_reporter | Saves one clinic day's report (counts and places only) to BigQuery; finds the tract from the plan's site list or Google Maps |
| `nearby_care` | coordinator, assembler | The 3 nearest clinics that take uninsured patients per stop, with weekly hours where HRSA publishes them |
| `data_gaps` | coordinator, assembler | Live counts of what the data cannot see (0 shortage areas, clinic hours for 23 of 47 sites, missing income...) |
| `find_parking_sites` | site_scout | Libraries, community centers, schools and places of worship, each tested against the tract's real 2020 boundary (inside first; otherwise labeled "just outside, N m past its edge"), scored by kind and nearest bus stop |
| `tract_profile` | coordinator | All numbers for one tract |
| `regional_illness_trend` | coordinator | Weekly flu/COVID/RSV share of ED visits for the four-county region, with how old the latest week is |
| `air_quality_summary` | coordinator | PM2.5 across the county, with why it can't be used to site a van |

**Managed MCP server:** the coordinator also connects to Google's BigQuery MCP server
(`https://bigquery.googleapis.com/mcp`), limited to read-only tools (`execute_sql_readonly`,
`get_table_info`, `list_table_ids`, `get_dataset_info`), for questions no built-in tool covers.

## 6. Data

| Source | Where | Used for |
|---|---|---|
| CDC PLACES, CDC SVI | `a4i_health.burden_tracts` | Health need and vulnerability per tract (modeled estimates) |
| HRSA / CMS care sites | `a4i_health.care_sites`, `tract_access` | Straight-line km to the nearest safety-net clinic |
| Needs-the-van score | `a4i_health.van_need_v1` (view) | `van_score` = ½ need (uninsured ×2, no checkup, chronic disease) + ½ barrier (√(distance × no car)), all as county percentile ranks |
| ACS 2016–2020 | `bigquery-public-data.census_bureau_acs.censustract_2020_5yr` | Race, ethnicity and income, **for the audit only** |
| CDC NSSP | `a4i_health.disease_weekly` | Regional illness trend (four counties) |
| CDC/EPA PM2.5 model (2021) | `a4i_health.exposure_tracts` | Air quality (12 km grid; context, not siting) |
| Google Maps Places API | live calls | Parking candidates and bus stops (shown, not stored) |
| Census TIGERweb 2020 tract boundaries | `a4i_health.tract_shapes` (our table) | Keeps parking spots inside the chosen tract; matches field reports to the right tract |
| Nurse field reports | `a4i_health.field_reports` (our table) | Ground truth from each clinic day, written by the field reporter |

The full column list is in [`data/data_dictionary.md`](data/data_dictionary.md).

## 7. Google Cloud deployment

```mermaid
flowchart LR
    B([Browser / front end]) -->|HTTPS| R[Cloud Run: clinic-planner<br/>us-east1, 1 warm instance]
    R -->|service account: clinic-agent| V[Vertex AI<br/>Gemini, global endpoint]
    R --> BQ[(BigQuery)]
    R --> M[BigQuery MCP]
    R --> PA[Places API]
```

- **Runtime:** `adk deploy cloud_run`, with the ADK web UI and REST API (`/run`, `/run_sse`).
- **Identity:** service account `clinic-agent`, least privilege: BigQuery Job User, BigQuery Data
  Viewer, MCP Tool User, Vertex AI User, Service Usage Consumer, and BigQuery Data Editor on the
  `field_reports` table only. Places is called with this same
  OAuth identity, so there is no API key.
- **Resilience:** every model call retries with backoff on 429/5xx, because the Gemini quota is
  shared across the team's lab project. One warm instance avoids cold starts during the demo.

## 8. What it does not do

- **Rates are modeled estimates** (CDC PLACES), not counts. Tracts a point or two apart may be the same.
- **Distances are straight-line** to federally listed sites only (field reports are how we learn real access). Free and county clinics aren't
  in any national list, so the real nearest option may be closer.
- **Some neighborhoods have no library, school, community center or place of worship inside them;** the spot is then just outside and labeled so.
- **Parking spots are suggestions.** A person still checks highway frontage, sidewalks, Saturday
  access and the site's permission.
- **The illness trend describes a four-county region**, never a neighborhood.
- **It chooses where the van goes, not which Saturday** each stop gets.
- **No patient-level data or advice.** It plans where the van goes; it does not diagnose or treat.
