// Settings for the Health Van Planner UI.
//
// Do not put your Maps API key here: this file is committed. Put it in config.local.js
// (git-ignored), which loads after this file and overrides anything in it:
//
//   window.HVP_CONFIG_LOCAL = { mapsApiKey: "AIza..." };
//
// The real agent address is set on the server: AGENT_URL for serve.py and for the container.
//
// The Docker image writes config.local.js from the MAPS_API_KEY and MAP_ID env vars.
window.HVP_CONFIG = {
  // Where the page sends agent requests. "/agent" goes through this UI's own server (serve.py
  // locally, nginx in the container), which forwards to the deployed ADK agent. The agent rejects
  // browser requests from other origins, so keep this relative unless you change its CORS list.
  agentUrl: "/agent",
  appName: "clinic_planner",

  // Google Maps JavaScript API key. Restrict it to your HTTP referrers in the Cloud console.
  mapsApiKey: "",
  // Advanced markers need a map ID. DEMO_MAP_ID works for development; create your own for prod.
  mapId: "DEMO_MAP_ID",

  county: {
    name: "Fulton County, GA",
    fips: "13121",
    center: { lat: 33.79, lng: -84.47 },
    zoom: 10,
  },

  // 2020 census tract outlines (same tract vintage as CDC PLACES and the agent's data).
  tractService:
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Tracts_Blocks/MapServer/10",

  // Census Bureau layers used to say which ZIP and city a tract is in (no key needed).
  zipService:
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1",
  placeService:
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Places_CouSub_ConCity_SubMCD/MapServer/25",
  cdpService:
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Places_CouSub_ConCity_SubMCD/MapServer/26",
};
