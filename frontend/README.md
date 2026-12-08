# Front end: Health Van Planner

A chat with the coordinator agent next to a Google Map. When the nurse picks a census tract
(a stop card, a tract ID in the chat, or a click anywhere on the map), the map zooms to that
tract's outline and a panel shows its numbers, its place in the plan, and parking candidates.

| File | What it is |
|---|---|
| `index.html`, `styles.css`, `app.js` | The page. No build step, no dependencies |
| `config.js` | Settings (committed, no secrets) |
| `config.local.js` | Your Maps API key (git-ignored; you create it) |
| `serve.py` | Local server: serves the page and forwards `/agent/*` to the deployed agent |
| `deploy.sh` | Deploys the UI to Cloud Run (see below) |
| `Dockerfile`, `default.conf.template`, `40-write-config.sh`, `.gcloudignore` | nginx container for Cloud Run |
| `mock_plan.json` | The agreed plan shape (below). The UI only reads its `clinics` list, for map markers |

## Run it locally

```bash
cd frontend
echo 'window.HVP_CONFIG_LOCAL = { mapsApiKey: "AIza..." };' > config.local.js   # optional
python3 serve.py            # http://localhost:8080
```

Without a key the chat and the tract panel work, and the map area says how to add one. The key
needs the **Maps JavaScript API** enabled; restrict it to your site's address (HTTP referrers).
Advanced markers use `DEMO_MAP_ID`; set `mapId` in `config.local.js` for your own map style.

**Why the page goes through `/agent`:** the deployed agent rejects browser requests from any other
origin (`403 Forbidden: origin not allowed`, including `localhost:8080`, despite the
`--allow_origins` flags in `agent/DEPLOY.md`). `serve.py` and the container's nginx forward the
calls server-to-server, which has no Origin header, so no agent change is needed.

## Deploy to Cloud Run

Live: https://health-van-ui-214780842367.us-east1.run.app

Anyone on the team can redeploy from their own laptop:

```bash
gcloud auth login            # your lab account
./frontend/deploy.sh
```

It enables the APIs it needs, finds the project's "Health Van Planner UI" Maps key (or creates
it), builds `frontend/Dockerfile` with Cloud Build, deploys the `health-van-ui` service in
front of the `clinic-planner` agent, and adds the service's URLs to the key's allowed websites.
Override with `PROJECT`, `REGION`, `SERVICE` or `AGENT_URL`; `PRIVATE=1` deploys without public
access (open it with `gcloud run services proxy health-van-ui --region us-east1`).

**No secret goes into git.** The script reads the key from Google Cloud on each run and passes
it to Cloud Run as an environment variable; `.gcloudignore` keeps `config.local.js` out of the
upload. A Maps JavaScript key is visible to every browser that loads the page by design; what
protects it is the restriction to the Maps JavaScript API and to these sites.

## Where the map data comes from

Nothing is added to the agent. The page reads what the agents already return in the event
stream (`/run_sse`):

| Shown | Source |
|---|---|
| Plan stops (numbered) and the auditor's verdict | The planner's `STOP_IDS` line in `state.plan`; `state.audit_verdict` |
| Tracts sent back (✕) | Earlier `pick_stops` proposals in the same run that are not in the final plan |
| Tract numbers | `pick_stops`, `score_tracts` and `tract_profile` responses |
| Parking candidates | `find_parking_sites` responses (the site scout's search, ranked) |
| Tract outlines and names | Census Bureau TIGERweb, 2020 tracts (same vintage as CDC PLACES) |
| Clinic markers | `clinics` in `mock_plan.json` (real `care_sites` rows for Fulton) |

"Serve this tract" is the nurse's own shortlist: it is saved in the browser and highlighted
on the map, and it is not sent to the agent. The conversation is kept in the agent's session, so a
reload picks it back up; "New conversation" starts a new session.

---

## The plan shape (`mock_plan.json`)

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
