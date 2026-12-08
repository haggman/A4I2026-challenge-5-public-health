# Deploying

Two Cloud Run services in the lab project `qwiklabs-gcp-00-bc77d9885078`, region `us-east1`:

| Service | What it is | URL |
|---|---|---|
| `clinic-planner` | The ADK agent (coordinator and the plan pipeline) | https://clinic-planner-214780842367.us-east1.run.app (ADK web UI at `/dev-ui/`) |
| `health-van-ui` | The nurse's chat + map page; forwards `/agent/*` to `clinic-planner` | https://health-van-ui-214780842367.us-east1.run.app |

```
browser ──► health-van-ui (nginx) ──/agent/*──► clinic-planner (ADK) ──► Gemini, BigQuery (MCP), Places API
              static page + Maps key
```

```bash
gcloud auth login      # your lab account, once
./deploy.sh            # both: the agent first (the UI looks it up by name), then the UI
./deploy.sh agent      # only the agent   (same as ./agent/deploy.sh)
./deploy.sh ui         # only the UI      (same as ./frontend/deploy.sh)
```

Run them from your laptop or Cloud Shell; each needs only `gcloud` and Python 3. Redeploying one
service does not touch the other. `PROJECT` and `REGION` apply to both; nothing changes your
default gcloud project, since every command names the project.

## 1. The agent (`clinic-planner`)

Runs as service account `clinic-agent@qwiklabs-gcp-00-bc77d9885078.iam.gserviceaccount.com`
with only: BigQuery Job User, BigQuery Data Viewer, MCP Tool User, Vertex AI User, and Service Usage
Consumer (so it can call the Places API (New), which is enabled on the project, with its own
OAuth identity: no API key).

Redeploy with `./agent/deploy.sh`. It:
1. Uses `adk` 2.7.0 from your PATH, or installs it into `agent/.venv` (git-ignored) the first time.
2. Enables Cloud Run, Cloud Build, Artifact Registry, Vertex AI, BigQuery, Places and IAM.
3. Creates the `clinic-agent` service account with the five roles above if it doesn't exist (an
   existing one is left as it is).
4. Runs `adk deploy cloud_run` with one warm instance, so the demo never hits a cold start.

Settings, all optional: `PROJECT`, `REGION`, `SERVICE`, `SA_NAME`, `MIN_INSTANCES`, `PRIVATE=1`,
and `DRY_RUN=1` to print the commands without running them. The deploy command it runs, by hand
from the `agent/` folder:

```bash
cd agent
adk deploy cloud_run --project qwiklabs-gcp-00-bc77d9885078 --region us-east1 \
  --service_name clinic-planner --with_ui \
  --allow_origins "regex:https://.*\.run\.app" --allow_origins "http://localhost:8080" \
  ./clinic_planner -- \
  --service-account clinic-agent@qwiklabs-gcp-00-bc77d9885078.iam.gserviceaccount.com \
  --allow-unauthenticated --min-instances 1 --memory 1Gi
```

Check it with `python smoke_test.py` (runs the coordinator end to end locally).

Gotchas we hit:
- `adk deploy` sets `GOOGLE_CLOUD_LOCATION` to the Cloud Run region; Gemini 3.6 Flash only exists on
  `global`. `clinic_planner/__init__.py` forces `global` (override with `GEMINI_LOCATION`).
- ADK 2.7's MCP support breaks on `mcp` 2.x. `clinic_planner/requirements.txt` pins `mcp<2`.
- Stay on `google-adk==2.7.0`: it is what is deployed and tested. Do not upgrade before the demo.
- The Gemini quota (tokens per minute) is shared by the whole lab project. Every agent retries
  with backoff on 429, so a busy minute slows a plan down rather than failing it. Avoid several
  people running full plans at the same moment.
- `place_of_worship` is not a valid Places search type; search `church`, `mosque`, `synagogue`
  and `hindu_temple` instead.
- **The `--allow_origins` flags do not take effect on the deployed service:** it answers
  `403 origin not allowed` to every browser origin, `localhost:8080` and `*.run.app` included.
  The UI does not depend on them (it calls the agent server-to-server through `/agent`), so this
  only matters if something else calls the agent straight from a browser.

## 2. The UI (`health-van-ui`)

From anywhere in the repo:

```bash
./frontend/deploy.sh
```

What it does, in order:
1. Enables Cloud Run, Cloud Build, Artifact Registry, API Keys and the Maps JavaScript API (no-op
   if already on).
2. Finds the `clinic-planner` URL in the same project and region.
3. Finds the project's "Health Van Planner UI" Maps key, or creates it (Maps JavaScript API only).
4. Builds `frontend/Dockerfile` (nginx) with Cloud Build and deploys `health-van-ui`, passing the
   key and the agent URL as environment variables.
5. Adds the service's URLs to the key's allowed websites. Google can take a few minutes to apply
   this; if the map says the key was rejected, wait and reload.

Settings, all optional: `PROJECT`, `REGION`, `SERVICE`, `AGENT_URL`, `MAPS_API_KEY`, and
`PRIVATE=1` to deploy without public access (then open it with
`gcloud run services proxy health-van-ui --region us-east1 --project qwiklabs-gcp-00-bc77d9885078`
and go to http://localhost:8080).

**No secret goes into git.** The script reads the key from Google Cloud on each run and hands it
to Cloud Run as an environment variable; the container writes it into `config.local.js` at start.
`.gcloudignore` keeps your local `config.local.js` out of the upload, and `.gitignore` keeps it
out of the repo. A Maps JavaScript key is visible to every browser that loads the page by design;
what protects it is the restriction to the Maps JavaScript API and to `localhost:8080` plus the
service's two addresses.

## Calling the agent

The UI uses these; anything else can too (server-side, or through the UI's `/agent` path):

```
POST /apps/clinic_planner/users/{user}/sessions            -> {"id": "<session_id>", ...}
POST /run   {"appName": "clinic_planner", "userId": "{user}", "sessionId": "<session_id>",
             "newMessage": {"role": "user", "parts": [{"text": "Plan next month's four Saturday stops."}]}}
             -> list of events (author, content.parts[].text / functionCall / functionResponse)
POST /run_sse   same body, plus "streaming": false -> the same events as server-sent events, as they happen
GET  /apps/clinic_planner/users/{user}/sessions/{session_id}
             -> session with .state: plan, trace, audit_report, audit_verdict, audit_rounds, sites, flyer, clinic_plan
```

A full plan takes about 1–3 minutes (two planner/auditor rounds, then the site scout and the
communicator).

## Agent data the deploy does not load

- **`tract_shapes`** (2020 census tract boundaries, Census TIGERweb, public domain) in each county
  dataset. The site scout uses them to keep parking spots inside the chosen tract. Load once per
  county: `agent/.venv/bin/python agent/scripts/load_tract_shapes.py` (all counties in
  `counties.py`, or pass a FIPS code).
- **`a4i_health.field_reports`** and **`a4i_health.plan_sites`**: shared across counties (tract IDs
  carry the county). `agent/deploy.sh` creates them and gives the agent write access to these two
  tables only. Every plan reads the last 120 days of reports for its county; spots marked "avoid"
  are removed in code. To start a demo clean:
  `bq query --use_legacy_sql=false 'DELETE FROM \`PROJECT.a4i_health.field_reports\` WHERE TRUE'`

## Illustrated flyers (Gemini image models)

After the communicator, `clinic_flyer_artist` asks a Gemini image model for one header
illustration per stop (no text in it) and saves each as an ADK artifact
(`flyer_art_<geo_id>.jpg`, about 120 KB). The UI's "Illustrated" PDF buttons fetch them from
`GET /apps/clinic_planner/users/{user}/sessions/{session}/artifacts/{name}`. Settings (env vars on
the agent service): `FLYER_ART=off` turns it off; `FLYER_IMAGE_MODELS` (default
`gemini-3.1-flash-image,gemini-2.5-flash-image`) is tried in order. Adds about 10 seconds to a plan;
if it fails, the plan and the plain flyers are unaffected. Artifacts live in memory, like sessions:
a redeploy clears them.

## Testing the orchestration

`agent/judge_tests.py` turns the judges' orchestration questions into 22 automated checks (delete
each agent and show the answer gets worse, state handoffs, conflicting instructions, the round-1
rejection, parking spots inside their tract, no reported spot suggested again). About 4 minutes:

    cd agent && .venv/bin/python judge_tests.py      # report: agent/test_results/latest.md

## One service, one deployer

Every deploy replaces the running revision and **erases all open sessions** (they live in memory).
Two people deploying different branches also overwrite each other's code. Agree who deploys, from
`main`, with `agent/deploy.sh`, and announce it before running it.

`agent/deploy.sh` enforces this: it refuses to deploy anything but a clean `main` that matches
GitHub (override: `ALLOW_ANY_BRANCH=1`), and labels each revision with its commit. To see what is
live and who deployed it:

    gcloud run revisions list --service clinic-planner --region us-east1 \
      --format='table(metadata.name,metadata.labels.commit,metadata.labels.branch,metadata.annotations."serving.knative.dev/creator")'


## After the hackathon

Both services, the service account and the Maps key live in the Qwiklabs project, which is
deleted when the lab ends. To move to another project:
1. Load the data there: `bash scripts/load.sh` in Cloud Shell (or run the notebook), which creates
   the `a4i_health` dataset, then `bq query --use_legacy_sql=false < sql/van_need_v1.sql`.
2. `clinic_planner/__init__.py` defaults `GOOGLE_CLOUD_PROJECT` to the lab project; change that
   default.
3. `PROJECT=<new project> ./deploy.sh`: it enables the APIs, creates the service account and a
   new Maps key, and deploys both services.
