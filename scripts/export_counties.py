"""Write frontend/counties/<fips>.json for every county the planner supports.

Each file is what the UI needs to show a county before the agent has said anything: the map
center and bounds, an example tract for the suggestion buttons, and the clinic markers
(care_sites). Re-run after loading or reloading a county's dataset:

    python3 scripts/export_counties.py              # uses the bq CLI and your gcloud login

The county list itself (FIPS -> dataset) lives in agent/clinic_planner/counties.py.
"""
import json
import os
import pathlib
import runpy
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROJECT = os.environ.get("PROJECT", "qwiklabs-gcp-00-bc77d9885078")
COUNTIES = runpy.run_path(str(ROOT / "agent/clinic_planner/counties.py"))["COUNTIES"]
OUT = ROOT / "frontend/counties"


def bq(sql):
    out = subprocess.run(["bq", f"--project_id={PROJECT}", "query", "--use_legacy_sql=false",
                          "--format=json", "--max_rows=10000", sql],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out[out.index("["):])


OUT.mkdir(exist_ok=True)
index = []
for fips, c in COUNTIES.items():
    T = f"`{PROJECT}.{c['dataset']}"
    ext = bq(f"""SELECT MIN(latitude) s, MAX(latitude) n, MIN(longitude) w, MAX(longitude) e,
                        AVG(latitude) lat, AVG(longitude) lng FROM {T}.burden_tracts`
                 WHERE latitude IS NOT NULL""")[0]
    top = bq(f"SELECT geo_id FROM {T}.van_need_v1` ORDER BY van_score DESC LIMIT 1")[0]["geo_id"]
    clinics = bq(f"""SELECT FACILITY_NM name, site_kind, site_kind IN ('FQHC', 'Health Center site') safety_net,
                            ROUND(latitude, 5) lat, ROUND(longitude, 5) lon,
                            TOT_OPER_HR_PER_WEEK hours_per_week
                     FROM {T}.care_sites` WHERE latitude IS NOT NULL ORDER BY name""")
    for k in clinics:
        k["safety_net"] = k["safety_net"] in (True, "true")
        k["lat"], k["lon"] = float(k["lat"]), float(k["lon"])
        h = k.get("hours_per_week")
        k["hours_per_week"] = round(float(h), 1) if h not in (None, "") else None
    doc = {
        "fips": fips, "name": c["label"], "dataset": c["dataset"],
        "center": {"lat": round(float(ext["lat"]), 4), "lng": round(float(ext["lng"]), 4)},
        "bounds": {k: round(float(ext[k]), 4) for k in ("s", "n", "w", "e")},
        "example_tract": top,
        "clinics": clinics,
    }
    (OUT / f"{fips}.json").write_text(json.dumps(doc, indent=1) + "\n")
    index.append({"fips": fips, "name": c["label"], "blurb": c["blurb"]})
    print(f"{fips} {c['label']}: {len(clinics)} clinics, example tract {top}")

(OUT / "index.json").write_text(json.dumps(index, indent=1) + "\n")
