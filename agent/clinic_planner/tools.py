"""Tools for the clinic planner agents. Plain Python functions, so ADK uses them as function tools.

Who gets which tool is the point of the architecture:
  planner      -> score_tracts, pick_stops                (never sees race/ethnicity)
  auditor      -> equity_audit, record_audit              (sees race/ethnicity, outside the planner's context)
  coordinator  -> tract_profile, regional_illness_trend, air_quality_summary

Every result carries a "scale" note so agents can say what kind of area a number describes.
"""

import datetime
import math
import os
import re

from google.adk.tools.tool_context import ToolContext
from google.cloud import bigquery

from .counties import county as _county_for

_client = None

TRACT_NOTE = (
    "Census tract level. Health figures are CDC PLACES modeled estimates, not counts. "
    "Distances are straight-line km to federally recognized sites only, so they are upper "
    "bounds. Scores are ranks within the county (0-1). pct_uninsured and approx_uninsured_people "
    "cover adults aged 18-64 only: call them uninsured adults aged 18-64, not uninsured residents."
)


# Field reports and plan spots live in one shared dataset for every county (tract IDs carry the
# county FIPS), so the agent needs write access to only these two tables.
SHARED_DATASET = "a4i_health"


def _project() -> str:
    return os.environ["GOOGLE_CLOUD_PROJECT"]


def _county(tool_context: ToolContext | None) -> dict:
    """The county this session is about (chosen when the session started; Fulton by default)."""
    return _county_for(tool_context.state.get("county_fips") if tool_context else None)


def _ds(tool_context: ToolContext | None) -> str:
    return f"{_project()}.{_county(tool_context)['dataset']}"


def _bq() -> bigquery.Client:
    global _client
    if _client is None:
        _client = bigquery.Client(project=_project())
    return _client


def _rows(sql: str, params: list | None = None) -> list[dict]:
    cfg = bigquery.QueryJobConfig(query_parameters=params or [])
    out = []
    for r in _bq().query(sql, job_config=cfg).result():
        out.append({k: (round(v, 3) if isinstance(v, float) else v) for k, v in dict(r).items()})
    return out


def _km(a: dict, b: dict) -> float:
    la1, lo1, la2, lo2 = map(math.radians, [a["latitude"], a["longitude"], b["latitude"], b["longitude"]])
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


# --------------------------------------------------------------------------- planner tools

def score_tracts(top_n: int = 15, need_weight: float = 0.5, age_weight: float = 0.0,
                 tool_context: ToolContext = None) -> dict:
    """Rank the county's census tracts by how much they need the mobile clinic van.

    Args:
        top_n: how many tracts to return.
        need_weight: 0-1. Weight on NEED (uninsured adults, missed checkups, chronic illness).
            The rest goes to BARRIER (distance to a clinic that takes uninsured patients,
            combined with the share of households without a car).
        age_weight: 0-1. Extra weight on the share of residents aged 65+. Use it when the
            auditor reports the plan under-reaches older residents (the uninsured measure only
            covers ages 18-64, so older residents are otherwise invisible).

    Returns ranked tracts with every score component, and a scale note.
    """
    w = max(0.0, min(1.0, need_weight))
    a = max(0.0, min(1.0, age_weight))
    sql = f"""
        SELECT geo_id, total_pop, latitude, longitude, pct_uninsured, pct_checkup,
               pct_no_vehicle, pct_age_65_plus, km_to_safety_net, km_to_any_care,
               approx_uninsured_people, need_score, barrier_score,
               ROUND((1 - @a) * (@w * need_score + (1 - @w) * barrier_score)
                     + @a * PERCENT_RANK() OVER (ORDER BY pct_age_65_plus), 3) AS van_score
        FROM `{_ds(tool_context)}.van_need_v1`
        ORDER BY van_score DESC
        LIMIT @n
    """
    rows = _rows(sql, [
        bigquery.ScalarQueryParameter("w", "FLOAT64", w),
        bigquery.ScalarQueryParameter("a", "FLOAT64", a),
        bigquery.ScalarQueryParameter("n", "INT64", int(top_n)),
    ])
    return {"need_weight": w, "age_weight": a, "tracts": rows, "scale": TRACT_NOTE}


def pick_stops(n_stops: int = 4, min_km_apart: float = 5.0, need_weight: float = 0.5,
               age_weight: float = 0.0, exclude_geo_ids: list[str] | None = None,
               tool_context: ToolContext = None) -> dict:
    """Choose the Saturday stops: highest van_score first, skipping any tract closer than
    min_km_apart to a stop already chosen, so the month is not four neighbors.

    Args:
        n_stops: number of Saturdays to fill (usually 4).
        min_km_apart: minimum straight-line distance between stops.
        need_weight: see score_tracts.
        age_weight: see score_tracts.
        exclude_geo_ids: tracts that must not be chosen (for example ones the auditor rejected).

    Returns the chosen stops with their numbers, tracts skipped for spacing, the rule used,
    and a scale note.
    """
    excluded = set(exclude_geo_ids or [])
    ranked = score_tracts(top_n=2000, need_weight=need_weight, age_weight=age_weight,
                          tool_context=tool_context)["tracts"]
    stops, skipped = [], []
    for t in ranked:
        if t["geo_id"] in excluded or t["latitude"] is None:
            continue
        near = [s["geo_id"] for s in stops if _km(t, s) < min_km_apart]
        if near:
            if len(skipped) < 8:
                skipped.append({"geo_id": t["geo_id"], "van_score": t["van_score"], "too_close_to": near})
            continue
        stops.append(t)
        if len(stops) == n_stops:
            break
    return {
        "stops": stops,
        "skipped_for_spacing": skipped,
        "rule": (f"top van_score, at least {min_km_apart} km apart, need_weight={need_weight}, "
                 f"age_weight={age_weight}, excluded={sorted(excluded)}"),
        "scale": TRACT_NOTE,
    }


# --------------------------------------------------------------------------- auditor tools

_AUDIT_SQL = """
WITH acs AS (
  SELECT LPAD(geo_id, 11, '0') AS geo_id, total_pop, white_pop, black_pop, hispanic_pop, asian_pop,
         IF(median_income > 0, median_income, NULL) AS median_income  -- negative values are ACS sentinels
  FROM `bigquery-public-data.census_bureau_acs.censustract_2020_5yr`
),
tracts AS (
  SELECT v.geo_id, v.geo_id IN UNNEST(@stops) AS chosen,
         a.total_pop, a.white_pop, a.black_pop, a.hispanic_pop, a.asian_pop, a.median_income,
         v.pct_uninsured, v.pct_no_vehicle, v.pct_age_65_plus, v.km_to_safety_net
  FROM `{dataset}.van_need_v1` v
  JOIN acs a USING (geo_id)
),
grouped AS (
  SELECT 'plan' AS grp, * FROM tracts WHERE chosen
  UNION ALL
  SELECT 'county' AS grp, * FROM tracts
)
SELECT grp, COUNT(*) AS tracts, CAST(SUM(total_pop) AS INT64) AS people,
  ROUND(100 * SUM(black_pop) / SUM(total_pop), 1)    AS pct_black,
  ROUND(100 * SUM(hispanic_pop) / SUM(total_pop), 1) AS pct_hispanic,
  ROUND(100 * SUM(white_pop) / SUM(total_pop), 1)    AS pct_white,
  ROUND(100 * SUM(asian_pop) / SUM(total_pop), 1)    AS pct_asian,
  ROUND(SUM(median_income * total_pop) / SUM(IF(median_income IS NULL, 0, total_pop))) AS pop_weighted_median_income,
  COUNTIF(median_income IS NULL)                      AS tracts_missing_income,
  ROUND(SUM(pct_uninsured * total_pop) / SUM(total_pop), 1)   AS pct_uninsured_18_64,
  ROUND(SUM(pct_no_vehicle * total_pop) / SUM(total_pop), 1)  AS pct_no_vehicle,
  ROUND(SUM(pct_age_65_plus * total_pop) / SUM(total_pop), 1) AS pct_age_65_plus,
  ROUND(AVG(km_to_safety_net), 1)                     AS avg_km_to_safety_net
FROM grouped GROUP BY grp ORDER BY grp DESC
"""


def equity_audit(stop_geo_ids: list[str], tool_context: ToolContext) -> dict:
    """Compare who lives in the planned stop tracts with the county as a whole, including
    race/ethnicity, which the planner is forbidden to use. From the second round on, it also
    compares this plan with the previous round's plan (vs_previous_plan): what the revision
    gained, what it cost, and which tracts were dropped or added.

    Args:
        stop_geo_ids: 11-digit census tract IDs from the plan.

    Returns population-weighted plan vs county rows, the comparison with the previous plan
    (None on the first round), and caveats.
    """
    rows = _rows(_AUDIT_SQL.format(dataset=_ds(tool_context)),
                 [bigquery.ArrayQueryParameter("stops", "STRING", stop_geo_ids)])
    plan_row = next((r for r in rows if r["grp"] == "plan"), {})

    vs_previous = None
    prev = tool_context.state.get("last_audit")
    if prev and sorted(prev["stops"]) != sorted(stop_geo_ids):
        keys = ["people", "pct_uninsured_18_64", "pct_no_vehicle", "pct_age_65_plus",
                "avg_km_to_safety_net", "pop_weighted_median_income"]
        changes = {}
        for k in keys:
            a, b = prev["plan"].get(k), plan_row.get(k)
            if a is not None and b is not None:
                changes[k] = {"previous": a, "now": b, "change": round(b - a, 1)}
        dropped = sorted(set(prev["stops"]) - set(stop_geo_ids))
        added = sorted(set(stop_geo_ids) - set(prev["stops"]))
        detail = _rows(f"""
            SELECT geo_id, approx_uninsured_people, pct_uninsured, pct_no_vehicle,
                   pct_age_65_plus, km_to_safety_net, van_score
            FROM `{_ds(tool_context)}.van_need_v1` WHERE geo_id IN UNNEST(@ids)""",
            [bigquery.ArrayQueryParameter("ids", "STRING", dropped + added)])
        vs_previous = {
            "changes": changes,
            "dropped_tracts": [d for d in detail if d["geo_id"] in dropped],
            "added_tracts": [d for d in detail if d["geo_id"] in added],
            "direction": {
                "people": "higher is better (more residents reached)",
                "pct_uninsured_18_64": "higher is better (reaches more uninsured adults aged 18-64)",
                "pct_no_vehicle": "higher is better (reaches more households without a car)",
                "pct_age_65_plus": "higher is better (reaches more older residents)",
                "avg_km_to_safety_net": ("higher is better: the van should go where clinics are FAR. "
                                         "A DROP means the stops are now closer to existing clinics, "
                                         "which is a COST"),
                "pop_weighted_median_income": "lower is better (reaches lower-income tracts)",
            },
            "note": ("Report this as 'What this revision gained and what it cost', using "
                     "'direction' to decide which changes are gains and which are costs. A drop in "
                     "uninsured share, people reached, no-vehicle share or distance to clinics is a "
                     "cost, even if the plan is approved. You have no map: never say where a tract "
                     "is (north, south, downtown)."),
        }
    tool_context.state["last_audit"] = {"stops": list(stop_geo_ids), "plan": plan_row}

    return {
        "comparison": rows,
        "vs_previous_plan": vs_previous,
        "caveats": ("ACS 2016-2020 5-year sample estimates, census tract level, with margins of "
                    "error. Median income is missing for many tracts in this public table; check "
                    "tracts_missing_income before quoting it. Uninsured figures cover adults aged "
                    "18-64 only."),
    }


def record_audit(verdict: str, report_for_humans: str, feedback_for_planner: str,
                 tool_context: ToolContext) -> dict:
    """Record the audit result. Call this exactly once per audit, after equity_audit.

    Args:
        verdict: "approve" or "reject".
        report_for_humans: the full audit, including race/ethnicity findings, with numbers.
            Shown to the outreach lead; never shown to the planner.
        feedback_for_planner: what the planner should change, phrased ONLY in terms it is
            allowed to act on (age, vehicle access, distance, uninsured, spacing, specific
            tracts to drop). Must not mention race or ethnicity. Empty when approving.
    """
    approved = verdict.strip().lower().startswith("approve")
    # Keep the previous round's report, so the next audit can say what the revision gained and cost.
    tool_context.state["previous_audit_report"] = tool_context.state.get("audit_report", "")
    tool_context.state["audit_report"] = report_for_humans
    tool_context.state["audit_feedback"] = "" if approved else feedback_for_planner
    tool_context.state["audit_verdict"] = "approved" if approved else "rejected"
    tool_context.state["audit_rounds"] = tool_context.state.get("audit_rounds", 0) + 1
    trace = list(tool_context.state.get("trace", []))
    trace.append({"agent": "auditor", "round": tool_context.state["audit_rounds"],
                  "action": tool_context.state["audit_verdict"],
                  "feedback_for_planner": tool_context.state["audit_feedback"],
                  "report": report_for_humans})
    tool_context.state["trace"] = trace
    if approved:
        tool_context.actions.escalate = True  # ends the plan/audit loop
    return {"recorded": True, "verdict": tool_context.state["audit_verdict"]}


# --------------------------------------------------------------------------- coordinator tools

def tract_profile(geo_id: str, tool_context: ToolContext = None) -> dict:
    """Everything we know about one census tract: people, health, insurance, access, and its
    van score components.

    Args:
        geo_id: 11-digit census tract ID, e.g. "13121010214".
    """
    ds = _ds(tool_context)
    rows = _rows(f"""
        SELECT v.*, b.pct_mobility_difficulty, b.pct_any_disability, b.pct_no_internet
        FROM `{ds}.van_need_v1` v
        JOIN `{ds}.burden_tracts` b USING (geo_id)
        WHERE v.geo_id = @g""", [bigquery.ScalarQueryParameter("g", "STRING", geo_id)])
    if not rows:
        return {"found": False, "geo_id": geo_id,
                "note": f"Not a {_county(tool_context)['label']} tract in our data."}
    try:
        reports = _rows(f"""
            SELECT visit_date, site_name, patients_seen, worked, avoid_site, access_problems,
                   unmet_needs, suggested_alternative
            FROM `{_project()}.{SHARED_DATASET}.field_reports` WHERE geo_id = @g
            ORDER BY visit_date DESC LIMIT 5""", [bigquery.ScalarQueryParameter("g", "STRING", geo_id)])
    except Exception:  # noqa: BLE001
        reports = []
    return {"found": True, "tract": rows[0], "scale": TRACT_NOTE,
            "field_reports": reports,
            "field_reports_note": ("What the van's nurse reported here. A spot with avoid_site true must "
                                   "never be suggested again." if reports else "No field reports for this tract yet.")}


def regional_illness_trend(weeks: int = 8, tool_context: ToolContext = None) -> dict:
    """Recent emergency-department visit trends for COVID, influenza and RSV.

    IMPORTANT: this is a Health Service Area figure covering several counties (listed in
    hsa_counties). It cannot describe any single neighborhood or tract. Some regions publish no
    data at all; then weeks is empty and the note says so.
    """
    c = _county(tool_context)
    rows = _rows(f"""
        SELECT FORMAT_DATE('%Y-%m-%d', DATE(week_end)) AS week_end, percent_visits_covid,
               percent_visits_influenza, percent_visits_rsv, ed_trends_covid,
               ed_trends_influenza, ed_trends_rsv, hsa_counties
        FROM `{_ds(tool_context)}.disease_weekly`
        WHERE COALESCE(percent_visits_covid, percent_visits_influenza, percent_visits_rsv) IS NOT NULL
        ORDER BY week_end DESC LIMIT @n""", [bigquery.ScalarQueryParameter("n", "INT64", int(weeks))])
    if not rows:
        return {
            "county": c["label"], "weeks": [], "today": datetime.date.today().isoformat(),
            "note": (f"CDC publishes no emergency-room illness trend for {c['label']}'s region: every "
                     "week is 'Data Unavailable'. We cannot say whether COVID, flu or RSV is rising. "
                     "The state or county health department's respiratory dashboard may have it."),
        }
    latest = rows[0]["week_end"]
    age_days = (datetime.date.today() - datetime.date.fromisoformat(latest)).days
    region = rows[0].get("hsa_counties") or "several counties"
    return {
        "county": c["label"],
        "weeks": rows,
        "today": datetime.date.today().isoformat(),
        "latest_week_end": latest,
        "days_since_latest_week": age_days,
        "freshness": (f"The latest week is {age_days} days old, so this is NOT current."
                      if age_days > 30 else "Recent."),
        "scale": (f"Multi-county Health Service Area ({region}), written onto every county in it. "
                  "Says nothing about a neighborhood. Check how old the latest week is before "
                  "calling anything current."),
    }


def air_quality_summary(tool_context: ToolContext = None) -> dict:
    """County-wide spread of fine particulate pollution (PM2.5) across the county's tracts."""
    rows = _rows(f"""
        SELECT ROUND(MIN(mean_pm), 2) AS min_mean_pm, ROUND(MAX(mean_pm), 2) AS max_mean_pm,
               COUNT(DISTINCT ROUND(mean_pm, 2)) AS distinct_values, COUNT(*) AS tracts
        FROM `{_ds(tool_context)}.exposure_tracts`""")
    return {
        "county": _county(tool_context)["label"],
        "summary": rows[0],
        "scale": ("EPA model on a 12 km grid, reported at tract centers. Tracts in the same cell share "
                  "a value, so it cannot tell neighborhoods apart. Useful for county-level bad-air "
                  "days, not for siting."),
    }


# --------------------------------------------------------------------------- site scout tools
# Google Maps Places API (New), called with the same OAuth identity as everything else (no API key).
# Places content may be shown to users but not stored long-term; we only keep it in session state.

import requests as _requests  # noqa: E402

_ANCHOR_TYPES = ["library", "community_center", "school", "primary_school", "secondary_school", "church", "mosque", "synagogue", "hindu_temple"]
_PRIORITY = {"library": 1, "community_center": 2, "school": 3, "primary_school": 3,
             "secondary_school": 3, "church": 4, "place_of_worship": 4, "mosque": 4,
             "synagogue": 4, "hindu_temple": 4}
_KIND_PENALTY = {"library": 0.0, "community_center": 0.3, "school": 0.5, "primary_school": 0.5,
                 "secondary_school": 0.5, "church": 1.0, "mosque": 1.0, "synagogue": 1.0,
                 "hindu_temple": 1.0}
_places_creds = None


def _not_a_venue(name: str) -> bool:
    """Little Free Library book boxes and places named after a street address are not venues."""
    n = (name or "").strip().lower()
    return (not n or n[0].isdigit() or "little library" in n or "little free library" in n
            or n.startswith("lfl"))


def _places(body: dict, field_mask: str) -> list[dict]:
    global _places_creds
    import google.auth
    import google.auth.transport.requests
    if _places_creds is None:
        _places_creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not _places_creds.valid:
        _places_creds.refresh(google.auth.transport.requests.Request())
    r = _requests.post(
        "https://places.googleapis.com/v1/places:searchNearby",
        headers={"Authorization": f"Bearer {_places_creds.token}",
                 "X-Goog-User-Project": _project(),
                 "X-Goog-FieldMask": field_mask},
        json=body, timeout=20)
    r.raise_for_status()
    return r.json().get("places", [])


def _avoided_sites(geo_id: str | None = None) -> list[dict]:
    """Spots a field report said never to use again, anywhere in the county of geo_id, newest first.

    County-wide on purpose: a "do not visit" is about a physical place, and a search from a
    neighboring tract reaches past its edge and can find the same place (it did: 13121011204
    suggested Love Center Atlanta, reported under 13121007603). The report's tract is approximate too.
    """
    try:
        return _rows(f"""
            SELECT site_name, geo_id, visit_date, access_problems
            FROM `{_project()}.{SHARED_DATASET}.field_reports`
            WHERE avoid_site AND (@f IS NULL OR geo_id IS NULL OR STARTS_WITH(geo_id, @f))
            ORDER BY visit_date DESC""", [bigquery.ScalarQueryParameter("f", "STRING", (geo_id or "")[:5] or None)])
    except Exception:  # noqa: BLE001  (no table or no access: nothing to exclude)
        return []


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", (name or "").lower().split(" on ")[0].split(",")[0]).strip()


def _is_avoided(name: str, avoided: list[dict]) -> dict | None:
    n = _norm(name)
    for a in avoided:
        k = _norm(a["site_name"])
        if n and k and (n == k or n in k or k in n):
            return a
    return None


def find_parking_sites(geo_id: str, tool_context: ToolContext = None) -> dict:
    """Find candidate places to park the van INSIDE one census tract: libraries, community centers,
    schools and places of worship (places people already know and walk to, usually with a lot),
    each checked against the tract's real 2020 boundary, plus the nearest bus or transit stop.

    Args:
        geo_id: 11-digit census tract ID from the approved plan.

    Returns candidates ranked best-first (inside the tract first), how many are inside, the
    transit stops found, and what to check on the ground.
    """
    # Tract boundary: 2020 Census TIGERweb (a4i_health.tract_shapes). The search circle is sized to
    # cover the whole tract; every candidate is then tested against the boundary itself.
    tract = _rows(f"""
        SELECT b.geo_id, b.latitude, b.longitude, b.pct_no_vehicle,
               ST_MAXDISTANCE(ST_GEOGPOINT(b.longitude, b.latitude), s.geom) AS reach_m
        FROM `{_ds(tool_context)}.burden_tracts` b
        JOIN `{_ds(tool_context)}.tract_shapes` s USING (geo_id)
        WHERE b.geo_id = @g""", [bigquery.ScalarQueryParameter("g", "STRING", geo_id)])
    if not tract:
        return {"found": False, "geo_id": geo_id,
                "note": f"Not a {_county(tool_context)['label']} tract in our data."}
    t = tract[0]
    center = {"latitude": t["latitude"], "longitude": t["longitude"]}
    radius = float(min(max(t["reach_m"] + 300, 600), 5000))  # whole tract plus a margin
    fields = ("places.id,places.displayName,places.formattedAddress,places.location,"
              "places.primaryType,places.types,places.businessStatus")
    anchors, seen = [], set()
    for types_ in (["library", "community_center"], ["school", "primary_school", "secondary_school"],
                   ["church", "mosque", "synagogue", "hindu_temple"]):
        for p in _places({"includedTypes": types_, "maxResultCount": 20, "rankPreference": "DISTANCE",
                          "locationRestriction": {"circle": {"center": center, "radius": radius}}}, fields):
            if p["id"] not in seen:
                seen.add(p["id"])
                anchors.append(p)
    transit = _places({"includedTypes": ["bus_stop", "bus_station", "transit_station", "subway_station"],
                       "maxResultCount": 20, "rankPreference": "DISTANCE",
                       "locationRestriction": {"circle": {"center": center, "radius": radius}}},
                      "places.displayName,places.location,places.primaryType")
    pts = [p for p in anchors if p.get("location")
           and p.get("businessStatus") in (None, "OPERATIONAL")
           and not _not_a_venue(p.get("displayName", {}).get("text"))]
    # Enforced in code, not left to a prompt: spots a field report marked "avoid" are removed here,
    # so no agent can suggest them.
    # Matched by name AND by street address, because one building can have several Google listings
    # (Love Center Atlanta and Love Life Ministries are both 1680 Campbellton Rd SW).
    avoided = _avoided_sites(geo_id)
    street = lambda p: (p.get("formattedAddress") or "").split(",")[0].strip().lower()  # noqa: E731
    bad_streets = {}
    for p in pts:
        hit = _is_avoided(p.get("displayName", {}).get("text"), avoided)
        if hit and street(p):
            bad_streets[street(p)] = hit
    for a in avoided:  # an avoided spot that is not among today's candidates: look up its address
        if not any(_is_avoided(p.get("displayName", {}).get("text"), [a]) for p in pts):
            try:
                found = _places_text(f"{a['site_name']}, {_county(tool_context)['label']}", tool_context)
                if found and found[0].get("formattedAddress"):
                    bad_streets.setdefault(found[0]["formattedAddress"].split(",")[0].strip().lower(), a)
            except Exception:  # noqa: BLE001
                pass
    excluded, kept = [], []
    for p in pts:
        hit = _is_avoided(p.get("displayName", {}).get("text"), avoided) or bad_streets.get(street(p))
        if hit:
            excluded.append({"name": p.get("displayName", {}).get("text"), "address": p.get("formattedAddress"),
                             "report_date": str(hit["visit_date"]), "reported_site": hit["site_name"],
                             "problem": hit["access_problems"]})
        else:
            kept.append(p)
    pts = kept

    # Inside the boundary? And if not, how far outside its edge (meters)?
    edge = {}
    if pts:
        for r in _rows(f"""
                SELECT pid, ROUND(ST_DISTANCE(ST_GEOGPOINT(lon, lat), s.geom)) AS m_outside
                FROM UNNEST(@ids) AS pid WITH OFFSET i
                JOIN UNNEST(@lats) AS lat WITH OFFSET j ON i = j
                JOIN UNNEST(@lons) AS lon WITH OFFSET k ON i = k
                CROSS JOIN (SELECT geom FROM `{_ds(tool_context)}.tract_shapes` WHERE geo_id = @g) s""", [
                bigquery.ArrayQueryParameter("ids", "STRING", [p["id"] for p in pts]),
                bigquery.ArrayQueryParameter("lats", "FLOAT64", [p["location"]["latitude"] for p in pts]),
                bigquery.ArrayQueryParameter("lons", "FLOAT64", [p["location"]["longitude"] for p in pts]),
                bigquery.ScalarQueryParameter("g", "STRING", geo_id)]):
            edge[r["pid"]] = r["m_outside"]

    def ll(p):
        return {"latitude": p["location"]["latitude"], "longitude": p["location"]["longitude"]}

    cands = []
    for p in pts:
        kind = p.get("primaryType") or next((x for x in p.get("types", []) if x in _PRIORITY), "other")
        loc = ll(p)
        nearest = min((_km(loc, ll(s)) for s in transit if s.get("location")), default=None)
        m_out = edge.get(p["id"])
        cands.append({
            "name": p.get("displayName", {}).get("text"),
            "address": p.get("formattedAddress"),
            "kind": kind,
            "latitude": round(loc["latitude"], 5), "longitude": round(loc["longitude"], 5),
            "inside_tract": m_out == 0,
            "m_outside_tract_edge": m_out,
            "km_from_tract_center": round(_km(loc, center), 2),
            "km_to_nearest_transit_stop": round(nearest, 2) if nearest is not None else None,
        })

    # Best first: inside the tract, then by kind (library > community center > school > place of
    # worship) plus 0.5 if no bus stop within 0.8 km. Outside spots are ranked by how far past the
    # edge they are. Keep one place per address.
    def _score(c):
        bus = c["km_to_nearest_transit_stop"]
        out = (c["m_outside_tract_edge"] or 0) / 1000
        return (_KIND_PENALTY.get(c["kind"], 1.5) + (0.5 if bus is None or bus > 0.8 else 0.0)
                + 0.2 * c["km_from_tract_center"] + 3 * out)
    for c in cands:
        c["site_score"] = round(_score(c), 2)
    cands.sort(key=lambda c: (not c["inside_tract"], c["site_score"]))
    by_address = {}
    for c in cands:
        key = (c["address"] or c["name"] or "").split(",")[0].strip().lower()
        by_address.setdefault(key, c)
    cands = list(by_address.values())
    n_inside = sum(c["inside_tract"] for c in cands)
    return {
        "found": True,
        "geo_id": geo_id,
        "tract_center": center,
        "pct_households_no_car": t["pct_no_vehicle"],
        "candidates_inside_tract": n_inside,
        "excluded_by_field_report": excluded,
        "candidates": cands[:8],
        "transit_stops_found": len(transit),
        "note": ("" if n_inside else
                 "No library, community center, school or place of worship is inside this tract. "
                 "The candidates are just outside it: say so, with how far past the edge."),
        "scale": ("Boundaries: 2020 census tracts (Census TIGERweb). Distances are straight-line, "
                  "not walking routes."),
        "check_on_the_ground": ("Not visible in this data: whether the lot is next to a highway or "
                                "busy arterial, sidewalk access, Saturday hours, and permission from "
                                "the site. Confirm before booking."),
        "source": "Places data from Google Maps. Shown to the user, not stored.",
    }


# --------------------------------------------------------------------------- what we can and cannot see

_SAFETY_NET = "site_kind IN ('FQHC', 'Health Center site')"


def nearby_care(geo_ids: list[str], tool_context: ToolContext = None) -> dict:
    """For each tract: the nearest clinics that take uninsured patients, with how many hours a week
    each is open where the federal data says (HRSA publishes hours for Health Center sites only).
    A clinic open 8 hours a week is not the same supply as one open 60.

    Args:
        geo_ids: 11-digit census tract IDs.

    Returns, per tract, the 3 nearest safety-net sites (name, kind, km, weekly hours or null) and
    the weekly hours known within 5 km, plus how many sites have no published hours.
    """
    rows = _rows(f"""
        WITH t AS (
          SELECT geo_id, ST_GEOGPOINT(longitude, latitude) AS pt
          FROM `{_ds(tool_context)}.burden_tracts` WHERE geo_id IN UNNEST(@ids)),
        s AS (
          SELECT FACILITY_NM AS name, site_kind AS kind, TOT_OPER_HR_PER_WEEK AS hours,
                 ST_GEOGPOINT(longitude, latitude) AS pt
          FROM `{_ds(tool_context)}.care_sites` WHERE {_SAFETY_NET}),
        d AS (
          SELECT t.geo_id, s.name, s.kind, s.hours, ROUND(ST_DISTANCE(t.pt, s.pt) / 1000, 2) AS km,
                 ROW_NUMBER() OVER (PARTITION BY t.geo_id ORDER BY ST_DISTANCE(t.pt, s.pt)) AS rk
          FROM t CROSS JOIN s)
        SELECT geo_id,
               ARRAY_AGG(IF(rk <= 3, STRUCT(name, kind, km, hours), NULL) IGNORE NULLS ORDER BY rk) AS nearest,
               SUM(IF(km <= 5, hours, 0)) AS known_hours_within_5km,
               COUNTIF(km <= 5) AS sites_within_5km,
               COUNTIF(km <= 5 AND hours IS NULL) AS sites_within_5km_without_hours
        FROM d GROUP BY geo_id""",
        [bigquery.ArrayQueryParameter("ids", "STRING", list(geo_ids))])
    by_id = {r["geo_id"]: r for r in rows}
    return {
        "tracts": [by_id[g] for g in geo_ids if g in by_id],
        "scale": ("Facility points; straight-line km from the tract center. Weekly hours come from "
                  "HRSA and exist only for Health Center sites; FQHC records carry no hours, so "
                  "'hours: null' means not published, not closed."),
    }


def data_gaps(tool_context: ToolContext = None) -> dict:
    """Count what this data cannot see for the session's county, computed live: missing values, coverage
    and scale. 'No signal' is not 'no problem': use this to say what an answer is blind to.

    Returns a list of plain-language gap statements, each with its numbers.
    """
    ds, label = _ds(tool_context), _county(tool_context)["label"]
    r = _rows(f"""
        SELECT
          (SELECT COUNT(*) FROM `{ds}.burden_tracts`) AS tracts,
          (SELECT COUNTIF(pct_lack_transport IS NOT NULL) FROM `{ds}.burden_tracts`) AS tracts_with_transport,
          (SELECT COUNT(*) FROM `{ds}.shortage_areas`) AS shortage_areas,
          (SELECT COUNTIF({_SAFETY_NET}) FROM `{ds}.care_sites`) AS safety_net_sites,
          (SELECT COUNTIF({_SAFETY_NET} AND TOT_OPER_HR_PER_WEEK IS NOT NULL) FROM `{ds}.care_sites`) AS safety_net_with_hours,
          (SELECT COUNT(*) FROM `{ds}.burden_tracts` b JOIN `{ds}.exposure_tracts` e USING (geo_id)) AS tracts_with_air,
          (SELECT MAX(week_end) FROM `{ds}.disease_weekly`) AS latest_week,
          (SELECT ANY_VALUE(hsa_counties) FROM `{ds}.disease_weekly`) AS hsa_counties,
          (SELECT COUNTIF(a.median_income IS NULL OR a.median_income <= 0)
             FROM `{ds}.burden_tracts` b
             LEFT JOIN `bigquery-public-data.census_bureau_acs.censustract_2020_5yr` a
               ON LPAD(a.geo_id, 11, '0') = b.geo_id) AS tracts_missing_income""")[0]
    days_old = None
    if r["latest_week"]:
        days_old = (datetime.date.today() - r["latest_week"].date()).days
    n = r["tracts"]
    gaps = [
        (f"Shortage areas: 0 active federal shortage designations in {label}. No signal, not proof "
         "that there is no shortage." if not r["shortage_areas"] else
         f"Shortage areas: {r['shortage_areas']} federal shortage designations in {label}. They mark "
         "where the government says providers are lacking; our ranking does not use them."),
        f"Clinic hours: published for {r['safety_net_with_hours']} of {r['safety_net_sites']} clinics "
        "that take uninsured patients (Health Center sites only). For the rest we cannot tell an "
        "8-hour-a-week site from a 60-hour one.",
        f"Income: missing for {r['tracts_missing_income']} of {n} tracts in the census table, so "
        "income figures in the audit cover only the tracts that report it.",
        f"Transportation: 'lacked reliable transportation' is published for {r['tracts_with_transport']} "
        f"of {n} tracts. Our score uses households without a car, which is not the same as having no ride.",
        f"Illness trend: one series for {r['hsa_counties'] or 'a multi-county region'}; latest week "
        f"{r['latest_week'].date() if r['latest_week'] else 'unknown'}"
        + (f" ({days_old} days ago)" if days_old is not None else "")
        + ". It cannot describe a neighborhood.",
        f"Air quality: {r['tracts_with_air']} of {n} tracts have a 2021 PM2.5 estimate, from a 12 km "
        "grid. Too coarse to choose between neighborhoods, so it is not used for siting.",
        "Free and county clinics are in no national list, and distances are straight lines, not "
        "travel time. The real nearest option may be closer, or harder to reach.",
    ]
    return {"gaps": gaps, "counts": {k: (str(v) if k == "latest_week" else v) for k, v in r.items()}}


# --------------------------------------------------------------------------- field reports (ground truth from the van)

import uuid  # noqa: E402

_FIELD_TABLE = "field_reports"


def _last_saturday() -> datetime.date:
    today = datetime.date.today()
    return today - datetime.timedelta(days=(today.weekday() - 5) % 7 or 7) if today.weekday() != 5 else today


def _tract_for_site(site_name: str, plan_sites: str, tool_context: ToolContext = None) -> tuple[str, str]:
    """Which tract a named site belongs to: from the plan's site list if it is there, otherwise
    via Google Maps text search and the nearest tract center."""
    name = (site_name or "").strip().lower()
    for line in (plan_sites or "").splitlines():
        m = re.match(r"\s*(\d{11})\s*:", line)
        if m and name and name.split(",")[0] in line.lower():
            return m.group(1), "matched to the plan's site list"
    try:  # spots chosen by recent plans (any session)
        for r in _rows(f"""
                SELECT geo_id, site_name FROM `{_project()}.{SHARED_DATASET}.plan_sites`
                WHERE created_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 120 DAY)
                ORDER BY created_at DESC LIMIT 200"""):
            known = r["site_name"].lower()
            if name and (known in name or name.split(" on ")[0].split(",")[0].strip() in known):
                return r["geo_id"], "matched to a spot chosen by a recent plan"
    except Exception:  # noqa: BLE001
        pass
    try:
        found = _places_text(f"{site_name}, {_county(tool_context)['label']}", tool_context)
    except Exception:  # noqa: BLE001
        found = []
    if not found:
        return "", "could not locate the site"
    loc = found[0]["location"]
    row = _rows(f"""
        SELECT geo_id FROM `{_ds(tool_context)}.tract_shapes`
        WHERE ST_CONTAINS(geom, ST_GEOGPOINT(@lon, @lat)) LIMIT 1""",
        [bigquery.ScalarQueryParameter("lat", "FLOAT64", loc["latitude"]),
         bigquery.ScalarQueryParameter("lon", "FLOAT64", loc["longitude"])])
    return (row[0]["geo_id"], "Google Maps location inside the 2020 tract boundary") if row else ("", f"outside {_county(tool_context)['label']} tracts")


_centers: dict = {}


def _county_center(tool_context: ToolContext = None) -> dict:
    """Average tract center of the session's county, to bias Google Maps text search."""
    ds = _ds(tool_context)
    if ds not in _centers:
        r = _rows(f"SELECT AVG(latitude) AS lat, AVG(longitude) AS lon FROM `{ds}.burden_tracts`")[0]
        _centers[ds] = {"latitude": r["lat"], "longitude": r["lon"]}
    return _centers[ds]


def _places_text(query: str, tool_context: ToolContext = None) -> list[dict]:
    global _places_creds
    import google.auth
    import google.auth.transport.requests
    if _places_creds is None:
        _places_creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if not _places_creds.valid:
        _places_creds.refresh(google.auth.transport.requests.Request())
    r = _requests.post(
        "https://places.googleapis.com/v1/places:searchText",
        headers={"Authorization": f"Bearer {_places_creds.token}", "X-Goog-User-Project": _project(),
                 "X-Goog-FieldMask": "places.displayName,places.formattedAddress,places.location"},
        json={"textQuery": query, "maxResultCount": 1,
              "locationBias": {"circle": {"center": _county_center(tool_context), "radius": 50000.0}}},
        timeout=20)
    r.raise_for_status()
    return r.json().get("places", [])


def save_field_report(site_name: str, patients_seen: int, worked: str, avoid_site: bool,
                      access_problems: str, where_people_came_from: str, unmet_needs: str,
                      suggested_alternative: str, summary: str, tool_context: ToolContext,
                      visit_date: str = "", geo_id: str = "") -> dict:
    """Save the nurse's report on one clinic day to BigQuery, so the next plan can use it.
    Counts and places only: never names, ages or any one person's health details.

    Args:
        site_name: where the van parked, as the nurse said it (e.g. "Love Center Atlanta").
        patients_seen: roughly how many people were seen.
        worked: "yes", "partly" or "no": did the spot work for the people it was meant for?
        avoid_site: True if the van should not park at this exact spot again.
        access_problems: what got in the way (busy road, highway, crossing, hours, signage, safety).
        where_people_came_from: where people walked or came from, and how.
        unmet_needs: what people asked for that the van could not give (e.g. Medicaid, dental).
        suggested_alternative: a better spot nearby, if the nurse named one ("" if none).
        summary: two or three plain sentences for the next planner.
        visit_date: YYYY-MM-DD; leave "" for the most recent Saturday.
        geo_id: the tract, if known; leave "" to work it out from the site name.
    """
    gid, source = (geo_id, "given") if re.fullmatch(r"\d{11}", geo_id or "") else \
        _tract_for_site(site_name, tool_context.state.get("sites", ""), tool_context)
    try:
        vdate = datetime.date.fromisoformat(visit_date) if visit_date else _last_saturday()
    except ValueError:
        vdate = _last_saturday()
    worked_norm = (worked or "").strip().lower()
    worked_norm = worked_norm if worked_norm in ("yes", "partly", "no") else "partly"
    rid = uuid.uuid4().hex[:12]
    params = [
        bigquery.ScalarQueryParameter("report_id", "STRING", rid),
        bigquery.ScalarQueryParameter("visit_date", "DATE", vdate),
        bigquery.ScalarQueryParameter("geo_id", "STRING", gid or None),
        bigquery.ScalarQueryParameter("geo_id_source", "STRING", source),
        bigquery.ScalarQueryParameter("site_name", "STRING", site_name),
        bigquery.ScalarQueryParameter("patients_seen", "INT64", int(patients_seen or 0)),
        bigquery.ScalarQueryParameter("worked", "STRING", worked_norm),
        bigquery.ScalarQueryParameter("avoid_site", "BOOL", bool(avoid_site)),
        bigquery.ScalarQueryParameter("access_problems", "STRING", access_problems),
        bigquery.ScalarQueryParameter("where_people_came_from", "STRING", where_people_came_from),
        bigquery.ScalarQueryParameter("unmet_needs", "STRING", unmet_needs),
        bigquery.ScalarQueryParameter("suggested_alternative", "STRING", suggested_alternative),
        bigquery.ScalarQueryParameter("summary", "STRING", summary),
    ]
    _bq().query(f"""
        INSERT `{_project()}.{SHARED_DATASET}.{_FIELD_TABLE}`
          (report_id, created_at, visit_date, geo_id, geo_id_source, site_name, patients_seen, worked,
           avoid_site, access_problems, where_people_came_from, unmet_needs, suggested_alternative, summary)
        VALUES (@report_id, CURRENT_TIMESTAMP(), @visit_date, @geo_id, @geo_id_source, @site_name,
                @patients_seen, @worked, @avoid_site, @access_problems, @where_people_came_from,
                @unmet_needs, @suggested_alternative, @summary)""",
        job_config=bigquery.QueryJobConfig(query_parameters=params)).result()
    tool_context.state["last_field_report"] = {"report_id": rid, "geo_id": gid, "site_name": site_name,
                                               "visit_date": str(vdate), "avoid_site": bool(avoid_site)}
    return {"saved": True, "report_id": rid, "visit_date": str(vdate), "geo_id": gid or None,
            "how_tract_was_found": source,
            "note": "The next plan will read this: the site scout will not return to a spot marked avoid."}


def field_notes(county_fips: str | None = None, days: int = 120, limit: int = 12) -> str:
    """Recent field reports as plain lines for the planner and site scout ('' if none)."""
    try:
        rows = _rows(f"""
            SELECT visit_date, geo_id, site_name, patients_seen, worked, avoid_site, access_problems,
                   where_people_came_from, unmet_needs, suggested_alternative
            FROM `{_project()}.{SHARED_DATASET}.{_FIELD_TABLE}`
            WHERE visit_date >= DATE_SUB(CURRENT_DATE(), INTERVAL @d DAY)
              AND (@f IS NULL OR STARTS_WITH(geo_id, @f))
            ORDER BY visit_date DESC, created_at DESC LIMIT @n""",
            [bigquery.ScalarQueryParameter("d", "INT64", days), bigquery.ScalarQueryParameter("n", "INT64", limit),
             bigquery.ScalarQueryParameter("f", "STRING", county_fips)])
    except Exception:  # noqa: BLE001  (no table yet, or no access: plan without field notes)
        return ""
    return "\n".join(
        f"- {r['visit_date']} | tract {r['geo_id'] or 'unknown'} | parked at {r['site_name']} | "
        f"{r['patients_seen']} seen | worked: {r['worked']} | AVOID THIS SITE: {'yes' if r['avoid_site'] else 'no'} | "
        f"problems: {r['access_problems'] or '-'} | people came from: {r['where_people_came_from'] or '-'} | "
        f"asked for: {r['unmet_needs'] or '-'} | nurse suggests: {r['suggested_alternative'] or '-'}"
        for r in rows)


def remember_plan_sites(sites_text: str) -> int:
    """Save the spots a plan chose (main and backup per tract), so a later field report naming the
    spot can be matched to the right tract. Called by code, not by a model."""
    rows = []
    for line in (sites_text or "").splitlines():
        m = re.match(r"\s*(\d{11})\s*:\s*([^,]+),", line)
        if not m:
            continue
        rows.append({"geo_id": m.group(1), "site_name": m.group(2).strip(), "role": "main"})
        b = re.search(r"Backup:\s*([^,]+),", line)
        if b:
            rows.append({"geo_id": m.group(1), "site_name": b.group(1).strip(), "role": "backup"})
    if not rows:
        return 0
    _bq().query(f"""
        INSERT `{_project()}.{SHARED_DATASET}.plan_sites` (created_at, geo_id, site_name, role)
        SELECT CURRENT_TIMESTAMP(), r.geo_id, r.site_name, r.role FROM UNNEST(@rows) r""",
        job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ArrayQueryParameter(
            "rows", "STRUCT", [bigquery.StructQueryParameter(
                None, *[bigquery.ScalarQueryParameter(k, "STRING", v) for k, v in r.items()]) for r in rows])])).result()
    return len(rows)



# --------------------------------------------------------------------------- flyer illustrations (Nano Banana)
# Gemini image models draw the ART only. Every word on a flyer (date, place, address, English and
# Spanish) is printed by the PDF code, so an image model can never misspell an address.

IMAGE_MODELS = [m for m in os.environ.get("FLYER_IMAGE_MODELS",
                                          "gemini-3.1-flash-image,gemini-2.5-flash-image").split(",") if m]

_PLACE_WORDS = {
    "library": "a small public library", "community_center": "a neighborhood community center",
    "school": "a neighborhood school", "primary_school": "an elementary school",
    "secondary_school": "a high school", "preschool": "a small preschool",
    "church": "a neighborhood church", "mosque": "a neighborhood mosque",
    "synagogue": "a neighborhood synagogue", "hindu_temple": "a neighborhood temple",
}


def _season(d: datetime.date) -> str:
    return {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
            6: "summer", 7: "summer", 8: "summer"}.get(d.month, "autumn")


def _as_jpeg(data: bytes, mime: str) -> tuple[bytes, str]:
    """PNG from the model is ~1 MB; a JPEG at 1600 px wide is ~150 KB and prints the same."""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(data)).convert("RGB")
        if im.width > 1600:
            im = im.resize((1600, round(im.height * 1600 / im.width)))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82, optimize=True)
        return out.getvalue(), "image/jpeg"
    except Exception:  # noqa: BLE001  (keep the original if Pillow is missing)
        return data, mime


def flyer_illustration(kind: str, county_label: str, when: datetime.date | None = None) -> tuple[bytes, str, str]:
    """One header illustration for a stop's flyer. Returns (image bytes, mime type, model used).

    Generic on purpose: it shows the KIND of place (a school, a church), never the real building,
    and contains no text of any kind.
    """
    from google import genai
    from google.genai import types as gtypes
    when = when or _last_saturday() + datetime.timedelta(days=7)
    place = _PLACE_WORDS.get(kind, "a neighborhood gathering place")
    prompt = (
        f"Warm, friendly flat vector illustration for the top banner of a free community health "
        f"flyer. A white mobile health clinic van with a simple green cross on its side is parked "
        f"in front of {place} (generic, not a real building) in a {county_label} neighborhood, on a "
        f"bright {_season(when)} Saturday morning. Neighbors of different ages and backgrounds walk "
        f"up: an older adult with a cane, a parent holding a child's hand, a young adult. A nurse "
        f"in scrubs smiles at the van's open door. Soft optimistic colors, teal and mint accents, "
        f"simple shapes, gentle shadows. Keep the LEFT THIRD of the picture calm and plain (sky "
        f"and soft background, no people or objects) so a headline can sit there; put the van and "
        f"people in the right two thirds. Absolutely no text, letters, numbers, words, signs with "
        f"writing, logos or brand names anywhere in the image.")
    client = genai.Client()
    last = None
    for model in IMAGE_MODELS:
        try:
            r = client.models.generate_content(
                model=model, contents=prompt,
                config=gtypes.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=gtypes.ImageConfig(aspect_ratio="21:9")))
            for p in r.candidates[0].content.parts:
                if p.inline_data and p.inline_data.data:
                    data, mime = _as_jpeg(p.inline_data.data, p.inline_data.mime_type or "image/png")
                    return data, mime, model
            last = RuntimeError(f"{model} returned no image")
        except Exception as e:  # noqa: BLE001  (try the next model)
            last = e
    raise last or RuntimeError("no image model configured")
