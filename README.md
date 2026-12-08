# Health Van Planner

**Where should the mobile clinic park this month?** A multi-agent planner that helps a community
health nurse in Fulton County, GA choose the neighborhoods (census tracts) a free health van
should visit, check that choice for fairness, find a real place to park in each one, and write
the outreach flyer.

**Try it:** https://health-van-ui-214780842367.us-east1.run.app

Built for A4I 2026, Challenge 5 (Dynamic Public Health Equity & Preventative Mobile Care). The
original challenge brief is in [CHALLENGE.md](CHALLENGE.md).

## What the nurse gets

- **A chat with the coordinator.** Ask "Plan next month's four Saturday stops", "Tell me about
  tract 13121010214", or "Is flu or COVID rising around here?".
- **A map that follows the conversation.** Plan stops are numbered; tracts the auditor sent back
  are marked. Click a stop, a tract ID in the chat, or anywhere on the map to zoom to that
  tract's outline and see its numbers: people, uninsured adults, households with no car, distance
  to a clinic that takes uninsured patients, and parking candidates.
- **"Behind the scenes"**: every step the agents took, including the auditor rejecting a plan
  and the planner revising it.
- **A bilingual flyer** (English and Spanish) with the stops and addresses.

## How it works

```
nurse ──► coordinator ──────────────── answers questions directly:
              │                         tract_profile, illness trends, air quality, BigQuery (MCP)
              │ "plan the month"
              ▼
        clinic_plan_pipeline
          1. plan_and_audit (loop, up to 3 rounds)
               planner  ── proposes stops by need and access (no race inputs)
               auditor  ── checks who the plan lands on (race/ethnicity, audit only);
                           approves or sends it back with reasons
          2. site_scout   ── finds where to park in each tract (Places API: schools, churches,
                             community centers near transit)
          3. communicator ── plain-language flyer, English and Spanish
          4. clinic_plan_assembler ── one plan: stops, reasons, sites, flyer
```

The planner and auditor have deliberately conflicting instructions, and pass work through
`session.state` (`plan`, `audit_verdict`, `audit_report`, `sites`, `flyer`, `clinic_plan`).
Details: [agent/README.md](agent/README.md) and [agent/clinic_planner/agent.py](agent/clinic_planner/agent.py).

**Data** lives in BigQuery (`a4i_health` dataset): CDC PLACES health estimates and CDC social
vulnerability by census tract, federal care sites (HRSA health centers, hospitals), shortage
areas, air quality and weekly emergency-room illness trends, plus distances from each tract to
the nearest care. What every column means, and its caveats:
[agent/data/data_dictionary.md](agent/data/data_dictionary.md). The van's need score is the
`van_need_v1` view ([sql/van_need_v1.sql](sql/van_need_v1.sql)); the auditor's check is
[sql/equity_audit.sql](sql/equity_audit.sql).

## What's in this repository

```
README.md                  this file
deploy.sh                  deploys the agent and the UI to Cloud Run
DEPLOY.md                  what the deploy does, settings, gotchas
CHALLENGE.md               the original challenge brief
agent/
  clinic_planner/          the ADK agents and their tools
  data/data_dictionary.md  what every table and column means (read by the agent)
  deploy.sh                deploys the agent (./deploy.sh agent)
  smoke_test.py            run the coordinator end to end
  mcp_test.py              check the BigQuery MCP connection
frontend/                  the nurse's chat + map page, and deploy.sh
sql/                       the van need score and the equity audit
notebooks/                 c5_01_load_explore.ipynb loads and explains the data
scripts/load.sh            loads the same data without the notebook
```

## Run it locally

The UI, against the deployed agent:

```bash
cd frontend
echo 'window.HVP_CONFIG_LOCAL = { mapsApiKey: "AIza..." };' > config.local.js   # optional, git-ignored
python3 serve.py            # http://localhost:8080
```

Without a Maps key the chat and the tract panel work and the map says how to add one. More in
[frontend/README.md](frontend/README.md).

The agent itself (needs `pip install -r agent/clinic_planner/requirements.txt` and
`gcloud auth application-default login`):

```bash
cd agent
python smoke_test.py        # one full run in the terminal
adk web                     # ADK's own chat UI on http://localhost:8000
```

To load the data into a fresh project, run `notebooks/c5_01_load_explore.ipynb`, or
`bash scripts/load.sh` in Cloud Shell ([scripts/README.md](scripts/README.md)).

## Deploy

Both parts run on Cloud Run in the lab project. From your laptop or Cloud Shell:

```bash
gcloud auth login
./deploy.sh            # agent, then UI;  ./deploy.sh agent  or  ./deploy.sh ui  for one
```

What each step does, the settings, the gotchas and moving to another project are in
**[DEPLOY.md](DEPLOY.md)**.

## Honest limits

- Health numbers are CDC **modeled estimates** at census-tract scale, not counts of patients.
- Distances are straight-line, to **federally recognized** sites only, so real gaps may be smaller.
- Parking candidates come from Google Places and need a check on the ground and permission from
  the site.
- The lab project (and the live URLs) are deleted after the event; see [DEPLOY.md](DEPLOY.md) to
  redeploy elsewhere.

## Contributing

Issues and pull requests are welcome. Never commit API keys: `frontend/config.local.js` is
git-ignored for that reason.

Apache License 2.0: see [LICENSE](LICENSE) and [NOTICE](NOTICE).
