"""Data-lane tools for the clinic planner and auditor agents.

Plain Python functions, so ADK can use them directly as function tools:
    from tools.data_tools import score_tracts, pick_stops, equity_audit
    planner = LlmAgent(..., tools=[score_tracts, pick_stops])
    auditor = LlmAgent(..., tools=[equity_audit])   # planner must NOT get this one

Every result carries a "scale" note so agents can say what kind of area a number describes.
Requires: google-cloud-bigquery, and the a4i_health dataset plus the van_need_v1 view
(sql/van_need_v1.sql) in GOOGLE_CLOUD_PROJECT.
"""

import math
import os
from pathlib import Path

from google.cloud import bigquery

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT")
DATASET = "a4i_health"
_client = None

SCALE_NOTE = (
    "Census tract level. Health figures are CDC PLACES modeled estimates, not counts. "
    "Distances are straight-line km to federally recognized sites only, so they are upper "
    "bounds. Scores are ranks within this county (0-1)."
)


def _bq() -> bigquery.Client:
    global _client
    if _client is None:
        _client = bigquery.Client(project=PROJECT)
    return _client


def _km(a: dict, b: dict) -> float:
    la1, lo1, la2, lo2 = map(math.radians, [a["latitude"], a["longitude"], b["latitude"], b["longitude"]])
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def score_tracts(top_n: int = 15, need_weight: float = 0.5) -> dict:
    """Rank census tracts by how much they need the mobile clinic van.

    Args:
        top_n: how many tracts to return.
        need_weight: 0-1. Weight on need (uninsured, missed checkups, chronic illness);
            the rest goes to barrier (distance to a safety-net clinic x no-vehicle share).

    Returns a dict with the ranked tracts, each score component, and a scale note.
    """
    w = max(0.0, min(1.0, need_weight))
    sql = f"""
        SELECT geo_id, total_pop, latitude, longitude, pct_uninsured, pct_checkup,
               pct_no_vehicle, km_to_safety_net, km_to_any_care, approx_uninsured_people,
               need_score, barrier_score,
               ROUND(@w * need_score + (1 - @w) * barrier_score, 3) AS van_score
        FROM `{PROJECT}.{DATASET}.van_need_v1`
        ORDER BY van_score DESC
        LIMIT @n
    """
    cfg = bigquery.QueryJobConfig(query_parameters=[
        bigquery.ScalarQueryParameter("w", "FLOAT64", w),
        bigquery.ScalarQueryParameter("n", "INT64", int(top_n)),
    ])
    rows = [dict(r) for r in _bq().query(sql, job_config=cfg).result()]
    return {"need_weight": w, "tracts": rows, "scale": SCALE_NOTE}


def pick_stops(n_stops: int = 4, min_km_apart: float = 5.0, need_weight: float = 0.5) -> dict:
    """Choose n_stops Saturday locations: highest van_score first, skipping any tract closer
    than min_km_apart to a stop already chosen (so the month is not four neighbors).

    Returns the chosen tracts with their numbers, the tracts skipped for spacing, and a
    scale note.
    """
    ranked = score_tracts(top_n=400, need_weight=need_weight)["tracts"]
    stops, skipped = [], []
    for t in ranked:
        near = [s["geo_id"] for s in stops if _km(t, s) < min_km_apart]
        if near:
            if len(skipped) < 10:
                skipped.append({"geo_id": t["geo_id"], "van_score": t["van_score"], "too_close_to": near})
            continue
        stops.append(t)
        if len(stops) == n_stops:
            break
    return {
        "stops": stops,
        "skipped_for_spacing": skipped,
        "rule": f"top van_score, at least {min_km_apart} km apart, need_weight={need_weight}",
        "scale": SCALE_NOTE,
    }


def equity_audit(stop_geo_ids: list[str]) -> dict:
    """AUDITOR ONLY. Compare who lives in the chosen tracts with the whole county, including
    race/ethnicity, which the planner is forbidden to use.

    Args:
        stop_geo_ids: 11-digit census tract IDs chosen by the planner.

    Returns plan vs county rows (population-weighted shares) and caveats.
    """
    sql = (Path(__file__).resolve().parents[2] / "sql" / "equity_audit.sql").read_text()
    cfg = bigquery.QueryJobConfig(
        default_dataset=f"{PROJECT}.{DATASET}",
        query_parameters=[bigquery.ArrayQueryParameter("stops", "STRING", stop_geo_ids)],
    )
    rows = [dict(r) for r in _bq().query(sql, job_config=cfg).result()]
    return {
        "comparison": rows,
        "caveats": (
            "Race/ethnicity and income are ACS 2016-2020 5-year sample estimates (with margins "
            "of error), census tract level. Median income is missing for many tracts in the "
            "public ACS table; see tracts_missing_income before quoting it."
        ),
    }
