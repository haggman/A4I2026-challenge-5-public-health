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
    return {"found": True, "tract": rows[0], "scale": TRACT_NOTE}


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


def find_parking_sites(geo_id: str, radius_m: int = 1500, tool_context: ToolContext = None) -> dict:
    """Find candidate places to park the van in or near one census tract: libraries, community
    centers, schools and churches (places people already know and walk to, usually with a lot),
    plus how far each is from the tract's center and from the nearest bus stop or transit station.

    Args:
        geo_id: 11-digit census tract ID from the approved plan.
        radius_m: search radius around the tract center, in meters (max 5000).

    Returns candidates ranked best-first, the transit stops found, and what to check on the ground.
    """
    # Tract centers come from CDC PLACES (2020 tracts). The public tract-boundary tables in BigQuery
    # use the 2010 tract map, whose IDs differ, so we rank by distance from the 2020 center instead
    # of testing "inside the tract".
    tract = _rows(f"""
        SELECT geo_id, latitude, longitude, total_pop, pct_no_vehicle
        FROM `{_ds(tool_context)}.burden_tracts` WHERE geo_id = @g""",
        [bigquery.ScalarQueryParameter("g", "STRING", geo_id)])
    if not tract:
        return {"found": False, "geo_id": geo_id,
                "note": f"Not a {_county(tool_context)['label']} tract in our data."}
    t = tract[0]
    center = {"latitude": t["latitude"], "longitude": t["longitude"]}
    circle = {"circle": {"center": center, "radius": float(min(max(radius_m, 300), 5000))}}

    # Search each kind of place separately, so a cluster of nearby churches cannot crowd out a
    # library a little farther away. Preferred kinds get a wider radius.
    fields = ("places.id,places.displayName,places.formattedAddress,places.location,"
              "places.primaryType,places.types,places.businessStatus")
    base = float(min(max(radius_m, 300), 5000))
    anchors, seen = [], set()
    for types_, radius in ((["library", "community_center"], max(base, 2500.0)),
                           (["school", "primary_school", "secondary_school"], base),
                           (["church", "mosque", "synagogue", "hindu_temple"], min(base, 1000.0))):
        for p in _places({"includedTypes": types_, "maxResultCount": 10, "rankPreference": "DISTANCE",
                          "locationRestriction": {"circle": {"center": center, "radius": radius}}}, fields):
            if p["id"] not in seen:
                seen.add(p["id"])
                anchors.append(p)
    transit = _places({"includedTypes": ["bus_stop", "bus_station", "transit_station", "subway_station"],
                       "maxResultCount": 20, "rankPreference": "DISTANCE", "locationRestriction": circle},
                      "places.displayName,places.location,places.primaryType")
    pts = [p for p in anchors if p.get("location")]

    def ll(p):
        return {"latitude": p["location"]["latitude"], "longitude": p["location"]["longitude"]}

    cands = []
    for p in pts:
        if p.get("businessStatus") not in (None, "OPERATIONAL"):
            continue
        if _not_a_venue(p.get("displayName", {}).get("text")):
            continue
        kind = p.get("primaryType") or next((x for x in p.get("types", []) if x in _PRIORITY), "other")
        loc = ll(p)
        nearest = min((_km(loc, ll(s)) for s in transit if s.get("location")), default=None)
        cands.append({
            "name": p.get("displayName", {}).get("text"),
            "address": p.get("formattedAddress"),
            "kind": kind,
            "latitude": round(loc["latitude"], 5), "longitude": round(loc["longitude"], 5),
            "within_walk_of_center": _km(loc, center) <= 0.8,
            "km_from_tract_center": round(_km(loc, center), 2),
            "km_to_nearest_transit_stop": round(nearest, 2) if nearest is not None else None,
        })
    # Best first by one score: straight-line km from the tract center, plus a penalty by kind
    # (library 0, community center 0.3, school 0.5, place of worship 1.0) and 0.5 if the nearest
    # bus stop is over 0.8 km away. A library 2 km away does not beat a school next door.
    def _score(c):
        bus = c["km_to_nearest_transit_stop"]
        return (c["km_from_tract_center"] + _KIND_PENALTY.get(c["kind"], 1.5)
                + (0.5 if bus is None or bus > 0.8 else 0.0))
    for c in cands:
        c["site_score"] = round(_score(c), 2)
    cands.sort(key=lambda c: c["site_score"])
    by_address = {}
    for c in cands:
        key = (c["address"] or c["name"] or "").split(",")[0].strip().lower()
        by_address.setdefault(key, c)
    cands = list(by_address.values())
    return {
        "found": True,
        "geo_id": geo_id,
        "tract_center": center,
        "pct_households_no_car": t["pct_no_vehicle"],
        "candidates": cands[:8],
        "transit_stops_found": len(transit),
        "scale": ("Distances are straight-line from the tract's center point (CDC PLACES, 2020 tracts), "
                  "not walking routes. 'within_walk_of_center' means within 0.8 km."),
        "check_on_the_ground": ("Not visible in this data: whether the lot is next to a highway or "
                                "busy arterial, sidewalk access, Saturday hours, and permission from "
                                "the site. Confirm before booking."),
        "source": "Places data from Google Maps. Shown to the user, not stored.",
    }
