#!/bin/sh
# Writes config.local.js from env vars at container start, so the image holds no key.
set -eu
OUT=/usr/share/nginx/html/config.local.js
{
  echo "window.HVP_CONFIG_LOCAL = {"
  [ -n "${MAPS_API_KEY:-}" ] && echo "  mapsApiKey: \"${MAPS_API_KEY}\","
  [ -n "${MAP_ID:-}" ] && echo "  mapId: \"${MAP_ID}\","
  echo "};"
} > "$OUT"
