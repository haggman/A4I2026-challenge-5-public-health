"""Refresh counties/<fips>.tracts.json: one row per tract in a county, with its van score and demographics.

The page shows every tract in its sidebar and map, so it needs the whole table, not just the tracts
the agent happens to mention. This asks the deployed coordinator to run one read-only query against
the van_need_v1 view (the same view the planner scores from) and saves the answer next to the page.
The data does not change during the event, so run it once, or again after the view changes:

    python3 fetch_tracts.py                      # Fulton: writes counties/13121.tracts.json
    python3 fetch_tracts.py 17031 48201          # other counties (agent/clinic_planner/counties.py)
    AGENT_URL=https://... python3 fetch_tracts.py

A server-to-server call carries no Origin header, which is why this works where a browser would not.
"""
import json
import os
import runpy
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_URL = os.environ.get("AGENT_URL", "https://clinic-planner-214780842367.us-east1.run.app").rstrip("/")
COUNTIES = runpy.run_path(os.path.join(HERE, "..", "agent", "clinic_planner", "counties.py"))["COUNTIES"]
SQL = ("SELECT v.*, b.pct_mobility_difficulty, b.pct_any_disability, b.pct_no_internet "
       "FROM `{ds}.van_need_v1` v JOIN `{ds}.burden_tracts` b USING (geo_id) "
       "ORDER BY v.van_score DESC")


def post(path, body):
    req = urllib.request.Request(AGENT_URL + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.load(urllib.request.urlopen(req, timeout=300))


TIGER = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb"
ZCTA = TIGER + "/PUMA_TAD_TAZ_UGA_ZCTA/MapServer/1"          # 2020 ZIP Code Tabulation Areas
PLACES = TIGER + "/Places_CouSub_ConCity_SubMCD/MapServer/25"  # incorporated places (cities)
CDPS = TIGER + "/Places_CouSub_ConCity_SubMCD/MapServer/26"    # census designated places
TRACTS = TIGER + "/Tracts_Blocks/MapServer/10"                 # 2020 census tracts


def census(url, params):
    q = urllib.parse.urlencode({"f": "json", "returnGeometry": "false", **params})
    for _ in range(3):
        try:
            with urllib.request.urlopen(f"{url}/query?{q}", timeout=60) as r:
                return json.load(r).get("features", [])
        except Exception:
            pass
    return []


def where_is(rec):
    """ZIP and city of the tract's centre, from the Census Bureau (free, no key)."""
    pt = {"geometry": f"{rec['longitude']},{rec['latitude']}", "geometryType": "esriGeometryPoint",
          "inSR": "4326", "spatialRel": "esriSpatialRelIntersects", "outFields": "BASENAME"}
    first = lambda fs: fs[0]["attributes"]["BASENAME"] if fs else ""
    rec["zip"] = first(census(ZCTA, pt))
    rec["city"] = first(census(PLACES, pt)) or first(census(CDPS, pt))


def main(fips):
    ds = COUNTIES[fips]["dataset"]
    # The session's county decides which dataset the coordinator may query.
    sid = post("/apps/clinic_planner/users/snapshot/sessions", {"state": {"county_fips": fips}})["id"]
    msg = (f"Using your project's dataset {ds}, run this exact SQL once with execute_sql_readonly "
           "and reply with only the word done: " + SQL.format(ds=ds))
    events = post("/run", {"appName": "clinic_planner", "userId": "snapshot", "sessionId": sid,
                           "newMessage": {"role": "user", "parts": [{"text": msg}]}})
    result = None
    for e in events:
        for p in (e.get("content") or {}).get("parts", []):
            fr = p.get("functionResponse")
            if fr and fr["name"] == "execute_sql_readonly":
                result = json.loads(fr["response"]["content"][0]["text"])
    if not result or not result.get("rows"):
        raise SystemExit("The agent did not return any rows. Try again, or check that it is up.")
    fields = [f["name"] for f in result["schema"]["fields"]]
    tracts = []
    for row in result["rows"]:
        rec = {}
        for name, cell in zip(fields, row["f"]):
            v = cell["v"]
            if v is None:
                rec[name] = None
            elif name == "geo_id":
                rec[name] = v
            else:
                n = float(v)
                rec[name] = round(n, 6) if name in ("latitude", "longitude") else round(n, 3)
        tracts.append(rec)
    # Name each tract (Census Tract 76.04) and say which ZIP and city it is in.
    names = {f["attributes"]["GEOID"]: f["attributes"]["NAME"]
             for f in census(TRACTS, {"where": f"STATE='{fips[:2]}' AND COUNTY='{fips[2:]}'",
                                    "outFields": "GEOID,NAME"})}
    with ThreadPoolExecutor(12) as pool:
        list(pool.map(where_is, tracts))
    for rec in tracts:
        rec["name"] = names.get(rec["geo_id"], "")
    out = os.path.join(HERE, "counties", f"{fips}.tracts.json")
    with open(out, "w") as f:
        json.dump({"source": f"{ds}.van_need_v1 + burden_tracts", "tracts": tracts}, f, separators=(",", ":"))
    print(f"Wrote counties/{fips}.tracts.json: {len(tracts)} tracts")


if __name__ == "__main__":
    for fips in sys.argv[1:] or ["13121"]:
        main(fips)
