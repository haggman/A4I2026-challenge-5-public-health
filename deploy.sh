#!/usr/bin/env bash
# Deploy the Health Van Planner to Cloud Run: the agent, then the UI in front of it.
#
#   gcloud auth login      # your lab account, once
#   ./deploy.sh            # both (agent first, the UI looks it up)
#   ./deploy.sh agent      # only the agent   (same as ./agent/deploy.sh)
#   ./deploy.sh ui         # only the UI      (same as ./frontend/deploy.sh)
#
# PROJECT and REGION apply to both; see each script for its other settings, and DEPLOY.md.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

case "${1:-all}" in
  agent) "$ROOT/agent/deploy.sh" ;;
  ui)    "$ROOT/frontend/deploy.sh" ;;
  all)   "$ROOT/agent/deploy.sh" && "$ROOT/frontend/deploy.sh" ;;
  *)     echo "Usage: ./deploy.sh [all|agent|ui]" >&2; exit 2 ;;
esac
