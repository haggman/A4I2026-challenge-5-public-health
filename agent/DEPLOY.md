# Deploying the agent

Live: https://clinic-planner-214780842367.us-east1.run.app (ADK web UI at `/dev-ui/`)

Runs as service account `clinic-agent@qwiklabs-gcp-00-bc77d9885078.iam.gserviceaccount.com`
with only: BigQuery Job User, BigQuery Data Viewer, MCP Tool User, Vertex AI User.

Redeploy from the `agent/` folder (one warm instance so the demo never hits a cold start):

```bash
adk deploy cloud_run --project qwiklabs-gcp-00-bc77d9885078 --region us-east1 \
  --service_name clinic-planner --with_ui \
  --allow_origins "regex:https://.*\.run\.app" --allow_origins "http://localhost:8080" \
  ./clinic_planner -- \
  --service-account clinic-agent@qwiklabs-gcp-00-bc77d9885078.iam.gserviceaccount.com \
  --allow-unauthenticated --min-instances 1 --memory 1Gi
```

Gotchas we hit:
- `adk deploy` sets `GOOGLE_CLOUD_LOCATION` to the Cloud Run region; Gemini 3.6 Flash only exists on
  `global`. `clinic_planner/__init__.py` forces `global` (override with `GEMINI_LOCATION`).
- ADK 2.7's MCP support breaks on `mcp` 2.x. `clinic_planner/requirements.txt` pins `mcp<2`.

## Calling it from the front end

```
POST /apps/clinic_planner/users/{user}/sessions            -> {"id": "<session_id>", ...}
POST /run   {"appName": "clinic_planner", "userId": "{user}", "sessionId": "<session_id>",
             "newMessage": {"role": "user", "parts": [{"text": "Plan next month's four Saturday stops."}]}}
             -> list of events (author, content.parts[].text / functionCall / functionResponse)
GET  /apps/clinic_planner/users/{user}/sessions/{session_id}
             -> session with .state: plan, trace, audit_report, audit_verdict, audit_rounds, flyer
```

A full plan takes about 1-3 minutes (two planner/auditor rounds). `/run_sse` streams events as
they happen, which suits the "How the plan was made" panel.
