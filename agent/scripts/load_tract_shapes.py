"""Load Fulton County 2020 census tract boundaries (Census TIGERweb, public domain) into BigQuery."""
import json, warnings, requests
warnings.filterwarnings("ignore")
from google.cloud import bigquery as bq

P = "qwiklabs-gcp-00-bc77d9885078"
URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/tigerWMS_Census2020/MapServer/6/query"
feats, offset = [], 0
while True:
    r = requests.get(URL, params={"where": "STATE='13' AND COUNTY='121'", "outFields": "GEOID,AREALAND,AREAWATER",
                                  "returnGeometry": "true", "outSR": "4326", "f": "geojson",
                                  "resultOffset": offset, "resultRecordCount": 100}, timeout=60)
    r.raise_for_status()
    batch = r.json().get("features", [])
    feats += batch
    if len(batch) < 100:
        break
    offset += 100
print("features:", len(feats))
rows = [{"geo_id": f["properties"]["GEOID"], "area_land_m2": f["properties"].get("AREALAND"),
         "geojson": json.dumps(f["geometry"])} for f in feats]
c = bq.Client(project=P)
stage = f"{P}.a4i_health._tract_shapes_stage"
c.load_table_from_json(rows, stage, job_config=bq.LoadJobConfig(
    write_disposition="WRITE_TRUNCATE",
    schema=[bq.SchemaField("geo_id", "STRING"), bq.SchemaField("area_land_m2", "INT64"),
            bq.SchemaField("geojson", "STRING")])).result()
c.query(f"""
  CREATE OR REPLACE TABLE `{P}.a4i_health.tract_shapes`
  OPTIONS (description = "Fulton County 2020 census tract boundaries, from Census TIGERweb (public domain). Used to keep parking spots inside the chosen tract.")
  AS SELECT geo_id, area_land_m2, ST_GEOGFROMGEOJSON(geojson, make_valid => TRUE) AS geom FROM `{stage}`""").result()
c.delete_table(stage)
for r in c.query(f"""
  SELECT COUNT(*) n, COUNTIF(b.geo_id IS NOT NULL) matched_to_burden_tracts,
         ROUND(APPROX_QUANTILES(ST_AREA(geom)/1e6, 2)[OFFSET(1)], 2) median_km2,
         ROUND(MIN(ST_AREA(geom))/1e6, 2) min_km2
  FROM `{P}.a4i_health.tract_shapes` s LEFT JOIN `{P}.a4i_health.burden_tracts` b USING (geo_id)""").result():
    print(dict(r))
