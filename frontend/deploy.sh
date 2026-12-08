#!/usr/bin/env bash
# Deploy (or redeploy) the Health Van Planner UI to Cloud Run, in front of the deployed agent.
#
#   gcloud auth login          # your lab account, once
#   ./frontend/deploy.sh       # from anywhere in the repo
#
# Full deploy notes (agent and UI): DEPLOY.md at the repo root. ./deploy.sh deploys both.
#
# Settings (env vars, all optional):
#   PROJECT      default qwiklabs-gcp-00-bc77d9885078
#   REGION       default us-east1
#   SERVICE      default health-van-ui
#   AGENT_URL    default the clinic-planner service in the same project and region
#   MAPS_API_KEY default: the project's "Health Van Planner UI" key (created if missing)
#   PRIVATE=1    deploy without public access (open it with: gcloud run services proxy $SERVICE)
#
# What it does: enables the APIs it needs, finds or creates the Maps key, builds and deploys the
# container (frontend/Dockerfile), then adds the service's URLs to the key's allowed websites.
set -euo pipefail

PROJECT="${PROJECT:-qwiklabs-gcp-00-bc77d9885078}"
REGION="${REGION:-us-east1}"
SERVICE="${SERVICE:-health-van-ui}"
KEY_NAME="Health Van Planner UI"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
G=(--project "$PROJECT" --quiet)

say() { printf '\n==> %s\n' "$*"; }

if ! gcloud auth print-access-token >/dev/null 2>&1; then
  echo "gcloud is not signed in (or the login expired). Run: gcloud auth login" >&2
  exit 1
fi
echo "Account: $(gcloud config get-value account 2>/dev/null)   Project: $PROJECT   Region: $REGION"

say "Enabling APIs (no-op if already on)"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  apikeys.googleapis.com maps-backend.googleapis.com "${G[@]}"

if [[ -z "${AGENT_URL:-}" ]]; then
  AGENT_URL="$(gcloud run services describe clinic-planner --region "$REGION" "${G[@]}" \
    --format='value(status.url)' 2>/dev/null || true)"
  [[ -n "$AGENT_URL" ]] || { echo "Could not find the clinic-planner agent; set AGENT_URL." >&2; exit 1; }
fi
echo "Agent: $AGENT_URL"

say "Maps API key"
KEY_ID="$(gcloud services api-keys list "${G[@]}" --filter="displayName='$KEY_NAME'" \
  --format='value(name)' --limit=1)"
if [[ -z "$KEY_ID" ]]; then
  echo "No \"$KEY_NAME\" key yet; creating one (Maps JavaScript API only)."
  gcloud services api-keys create --display-name="$KEY_NAME" \
    --api-target=service=maps-backend.googleapis.com \
    --allowed-referrers='http://localhost:8080/*' "${G[@]}" >/dev/null 2>&1
  KEY_ID="$(gcloud services api-keys list "${G[@]}" --filter="displayName='$KEY_NAME'" \
    --format='value(name)' --limit=1)"
fi
if [[ -z "${MAPS_API_KEY:-}" ]]; then
  MAPS_API_KEY="$(gcloud services api-keys get-key-string "$KEY_ID" "${G[@]}" --format='value(keyString)')"
fi
echo "Using key: $KEY_NAME ($KEY_ID)"

say "Building and deploying $SERVICE (takes a few minutes)"
ACCESS=(--allow-unauthenticated)
[[ "${PRIVATE:-0}" == "1" ]] && ACCESS=(--no-allow-unauthenticated)
gcloud run deploy "$SERVICE" --source "$DIR" --region "$REGION" "${G[@]}" "${ACCESS[@]}" \
  --set-env-vars "MAPS_API_KEY=$MAPS_API_KEY,AGENT_URL=$AGENT_URL" \
  --port 8080 --timeout 600 --memory 256Mi

say "Allowing the service's URLs on the Maps key"
URLS="$(gcloud run services describe "$SERVICE" --region "$REGION" "${G[@]}" \
  --format='value(status.url,metadata.annotations."run.googleapis.com/urls")')"
EXISTING="$(gcloud services api-keys describe "$KEY_ID" "${G[@]}" \
  --format='value(restrictions.browserKeyRestrictions.allowedReferrers)')"
REFERRERS="$(printf '%s\n' "$EXISTING" "$URLS" | tr ';,[]" \t' '\n' | sed -nE 's#^(https?://[^/]*).*#\1/*#p' \
  | sort -u | paste -sd, -)"
gcloud services api-keys update "$KEY_ID" "${G[@]}" --allowed-referrers="$REFERRERS" >/dev/null 2>&1
echo "Allowed: $REFERRERS"

URL="$(gcloud run services describe "$SERVICE" --region "$REGION" "${G[@]}" --format='value(status.url)')"
say "Done: $URL"
if [[ "${PRIVATE:-0}" == "1" ]]; then
  echo "Private service. Open it with: gcloud run services proxy $SERVICE --region $REGION --project $PROJECT"
  echo "(then http://localhost:8080)"
fi
echo "Maps key changes can take a few minutes to apply; if the map says the key was rejected, wait and reload."
