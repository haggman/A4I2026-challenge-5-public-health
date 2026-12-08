"""Load 2020 census tract boundaries (Census TIGERweb, public domain) into each county's dataset as
`tract_shapes`. The site scout uses them to keep parking spots inside the chosen tract.

    ../.venv/bin/python scripts/load_tract_shapes.py            # every county in counties.py
    ../.venv/bin/python scripts/load_tract_shapes.py 13121      # one county
"""
import json
import os
import sys
import warnings

import requests

warnings.filterwarnings("ignore")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from clinic_planner.counties import COUNTIES  # noqa: E402
from google.cloud import bigquery as bq  # noqa: E402

P = os.environ.get("GOOGLE_CLOUD_PROJECT", "qwiklabs-gcp-00-bc77d9885078")
URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Census2020/MapServer/6/query"
c = bq.Client(project=P)
existing = {d.dataset_id for d in c.list_datasets()}

for fips in (sys.argv[1:] or COUNTIES):
    ds = COUNTIES[fips]["dataset"]
    if ds not in existing:
        print(f"{fips} {ds}: dataset not loaded yet, skipped")
        continue
    feats, offset = [], 0
    while True:
        r = requests.get(URL, params={"where": f"STATE='{fips[:2]}' AND COUNTY='{fips[2:]}'",
                                      "outFields": "GEOID,AREALAND", "returnGeometry": "true", "outSR": "4326",
                                      "f": "geojson", "resultOffset": offset, "resultRecordCount": 100}, timeout=120)
        r.raise_for_status()
        batch = r.json().get("features", [])
        feats += batch
        if len(batch) < 100:
            break
        offset += 100
    stage = f"{P}.{ds}._tract_shapes_stage"
    c.load_table_from_json(
        [{"geo_id": f["properties"]["GEOID"], "area_land_m2": f["properties"].get("AREALAND"),
          "geojson": json.dumps(f["geometry"])} for f in feats], stage,
        job_config=bq.LoadJobConfig(write_disposition="WRITE_TRUNCATE", schema=[
            bq.SchemaField("geo_id", "STRING"), bq.SchemaField("area_land_m2", "INT64"),
            bq.SchemaField("geojson", "STRING")])).result()
    c.query(f"""
      CREATE OR REPLACE TABLE `{P}.{ds}.tract_shapes`
      OPTIONS (description = "2020 census tract boundaries for {COUNTIES[fips]['label']}, from Census TIGERweb (public domain).")
      AS SELECT geo_id, area_land_m2, ST_GEOGFROMGEOJSON(geojson, make_valid => TRUE) AS geom FROM `{stage}`""").result()
    c.delete_table(stage)
    m = list(c.query(f"SELECT COUNT(*) n, COUNTIF(b.geo_id IS NOT NULL) matched FROM `{P}.{ds}.tract_shapes` s "
                     f"LEFT JOIN `{P}.{ds}.burden_tracts` b USING (geo_id)").result())[0]
    print(f"{fips} {ds}: {m['n']} tract shapes, {m['matched']} match burden_tracts")
