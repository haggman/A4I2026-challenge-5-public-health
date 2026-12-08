#!/usr/bin/env bash
# Deploy (or redeploy) the clinic-planner ADK agent to Cloud Run.
#
#   gcloud auth login          # your lab account, once
#   ./agent/deploy.sh          # from anywhere in the repo
#
# Full deploy notes (agent and UI): DEPLOY.md at the repo root. ./deploy.sh deploys both.
#
# Settings (env vars, all optional):
#   PROJECT       default qwiklabs-gcp-00-bc77d9885078
#   REGION        default us-east1
#   SERVICE       default clinic-planner
#   SA_NAME       default clinic-agent (the service account the agent runs as)
#   MIN_INSTANCES default 1 (one warm instance, so the demo never waits for a cold start)
#   PRIVATE=1     deploy without public access
#   DRY_RUN=1     print the deploy command instead of running it
#
# What it does: installs the pinned ADK (google-adk 2.7.0) into agent/.venv if `adk` is missing,
# enables the APIs the agent uses, makes sure its service account exists with only the roles it
# needs, then runs `adk deploy cloud_run`.
set -euo pipefail

PROJECT="${PROJECT:-qwiklabs-gcp-00-bc77d9885078}"
REGION="${REGION:-us-east1}"
SERVICE="${SERVICE:-clinic-planner}"
SA_NAME="${SA_NAME:-clinic-agent}"
SA="$SA_NAME@$PROJECT.iam.gserviceaccount.com"
MIN_INSTANCES="${MIN_INSTANCES:-1}"
ADK_VERSION="2.7.0"   # what is deployed and tested; do not upgrade before the demo
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
G=(--project "$PROJECT" --quiet)
ROLES=(roles/bigquery.jobUser roles/bigquery.dataViewer roles/mcp.toolUser roles/aiplatform.user
       roles/serviceusage.serviceUsageConsumer)

say() { printf '\n==> %s\n' "$*"; }
run() { if [[ "${DRY_RUN:-0}" == "1" ]]; then printf '[dry run]'; printf ' %q' "$@"; echo; else "$@"; fi; }

if ! gcloud auth print-access-token >/dev/null 2>&1; then
  echo "gcloud is not signed in (or the login expired). Run: gcloud auth login" >&2
  exit 1
fi
echo "Account: $(gcloud config get-value account 2>/dev/null)   Project: $PROJECT   Region: $REGION"

say "ADK command line"
ADK="$(command -v adk || true)"
if [[ -n "$ADK" ]] && ! "$ADK" --version 2>/dev/null | grep -q "$ADK_VERSION"; then
  echo "Found $("$ADK" --version 2>/dev/null) on PATH, but the agent is pinned to $ADK_VERSION; using agent/.venv."
  ADK=""
fi
if [[ -z "$ADK" ]]; then
  if [[ ! -x "$DIR/.venv/bin/adk" ]] || ! "$DIR/.venv/bin/adk" --version 2>/dev/null | grep -q "$ADK_VERSION"; then
    echo "Installing google-adk $ADK_VERSION into agent/.venv (once; takes a minute)."
    python3 -m venv "$DIR/.venv"
    "$DIR/.venv/bin/pip" install -q --upgrade pip
    "$DIR/.venv/bin/pip" install -q -r "$DIR/clinic_planner/requirements.txt"
  fi
  ADK="$DIR/.venv/bin/adk"
fi
echo "Using $("$ADK" --version 2>/dev/null) ($ADK)"

say "Enabling APIs (no-op if already on)"
run gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  aiplatform.googleapis.com bigquery.googleapis.com places.googleapis.com iam.googleapis.com "${G[@]}"

say "Service account $SA"
if gcloud iam service-accounts describe "$SA" "${G[@]}" >/dev/null 2>&1; then
  echo "Exists; roles left as they are."
else
  echo "Creating it with only: ${ROLES[*]}"
  run gcloud iam service-accounts create "$SA_NAME" --display-name="Clinic planner agent" "${G[@]}"
  for r in "${ROLES[@]}"; do
    run gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$SA" --role="$r" \
      --condition=None --quiet >/dev/null
  done
fi

say "Field-report tables (shared across counties; the agent may write to these two only)"
for spec in \
  "field_reports:report_id:STRING,created_at:TIMESTAMP,visit_date:DATE,geo_id:STRING,geo_id_source:STRING,site_name:STRING,patients_seen:INT64,worked:STRING,avoid_site:BOOL,access_problems:STRING,where_people_came_from:STRING,unmet_needs:STRING,suggested_alternative:STRING,summary:STRING" \
  "plan_sites:created_at:TIMESTAMP,geo_id:STRING,site_name:STRING,role:STRING"; do
  table="${spec%%:*}"; schema="${spec#*:}"
  bq --project_id="$PROJECT" show "${PROJECT}:a4i_health.${table}" >/dev/null 2>&1 || \
    run bq --project_id="$PROJECT" mk --table "${PROJECT}:a4i_health.${table}" "$schema"
  run bq --project_id="$PROJECT" add-iam-policy-binding --member="serviceAccount:${SA}" \
    --role=roles/bigquery.dataEditor "${PROJECT}:a4i_health.${table}" >/dev/null
done
echo "Tract boundaries: run 'agent/.venv/bin/python agent/scripts/load_tract_shapes.py' once per new county dataset."

say "Checking that what you deploy is what is on GitHub main"
# One source of truth: deploy only a clean, up-to-date main, so "what's on main" is what's live.
# Override for emergencies with ALLOW_ANY_BRANCH=1 (the revision is still labeled with its commit).
BRANCH="$(git -C "$DIR" rev-parse --abbrev-ref HEAD)"
SHA="$(git -C "$DIR" rev-parse --short HEAD)"
if [[ "${ALLOW_ANY_BRANCH:-0}" != "1" ]]; then
  git -C "$DIR" fetch -q origin main
  [[ "$BRANCH" == "main" ]] || { echo "Refusing: on branch '$BRANCH'. Merge to main and deploy from main (or ALLOW_ANY_BRANCH=1)."; exit 1; }
  [[ -z "$(git -C "$DIR" status --porcelain --untracked-files=no)" ]] || { echo "Refusing: uncommitted changes. Commit and merge them first."; exit 1; }
  [[ "$(git -C "$DIR" rev-parse HEAD)" == "$(git -C "$DIR" rev-parse origin/main)" ]] || { echo "Refusing: local main is not origin/main. Run 'git pull' first."; exit 1; }
fi
LABEL="commit=${SHA},branch=$(echo "$BRANCH" | tr -c 'a-z0-9_-' '-' | cut -c1-60)"
echo "Deploying $BRANCH @ $SHA. Tell the team: 'deploying the agent ($SHA)'."

say "Deploying $SERVICE (builds the container; takes a few minutes)"
ACCESS=(--allow-unauthenticated)
[[ "${PRIVATE:-0}" == "1" ]] && ACCESS=(--no-allow-unauthenticated)
cd "$DIR"
run "$ADK" deploy cloud_run --project "$PROJECT" --region "$REGION" \
  --service_name "$SERVICE" --with_ui \
  --allow_origins "regex:https://.*\.run\.app" --allow_origins "http://localhost:8080" \
  ./clinic_planner -- \
  --service-account "$SA" "${ACCESS[@]}" --min-instances "$MIN_INSTANCES" --memory 1Gi \
  --labels "$LABEL"

if [[ "${DRY_RUN:-0}" != "1" ]]; then
  URL="$(gcloud run services describe "$SERVICE" --region "$REGION" "${G[@]}" --format='value(status.url)')"
  say "Done: $URL   (ADK's own chat UI: $URL/dev-ui/)"
fi
