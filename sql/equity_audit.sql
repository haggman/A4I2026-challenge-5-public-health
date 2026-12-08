-- Equity audit: who does the plan land on?
--
-- Run by the AUDITOR agent only. It reads race/ethnicity from ACS, which the planner
-- never sees (race is banned as a model input and required as an audit of the output).
--
-- Parameter: @stops ARRAY<STRING> of 11-digit tract geo_ids chosen by the planner.
-- Compares the chosen tracts (population-weighted) to Fulton County as a whole.
-- Scale: census tract. ACS 2016-2020 5-year estimates (sampled, has margins of error).
-- ACS geo_id is LPAD'ed to 11 chars (it drops leading zeros for states with FIPS < 10).

WITH acs AS (
  SELECT
    LPAD(geo_id, 11, '0') AS geo_id,
    total_pop, white_pop, black_pop, hispanic_pop, asian_pop,
    IF(median_income > 0, median_income, NULL) AS median_income  -- ACS uses large negative sentinels for missing
  FROM `bigquery-public-data.census_bureau_acs.censustract_2020_5yr`
),
tracts AS (
  SELECT
    v.geo_id,
    v.geo_id IN UNNEST(@stops) AS chosen,
    a.total_pop, a.white_pop, a.black_pop, a.hispanic_pop, a.asian_pop, a.median_income,
    v.pct_uninsured, v.pct_no_vehicle, v.pct_age_65_plus, v.km_to_safety_net
  FROM `a4i_health.van_need_v1` v
  JOIN acs a USING (geo_id)
),
grouped AS (
  SELECT 'plan' AS grp, * FROM tracts WHERE chosen
  UNION ALL
  SELECT 'county' AS grp, * FROM tracts
)
SELECT
  grp,
  COUNT(*)                                                  AS tracts,
  CAST(SUM(total_pop) AS INT64)                             AS people,
  ROUND(100 * SUM(black_pop)    / SUM(total_pop), 1)        AS pct_black,
  ROUND(100 * SUM(hispanic_pop) / SUM(total_pop), 1)        AS pct_hispanic,
  ROUND(100 * SUM(white_pop)    / SUM(total_pop), 1)        AS pct_white,
  ROUND(100 * SUM(asian_pop)    / SUM(total_pop), 1)        AS pct_asian,
  ROUND(SUM(median_income * total_pop) / SUM(IF(median_income IS NULL, 0, total_pop))) AS pop_weighted_median_income,
  COUNTIF(median_income IS NULL)                            AS tracts_missing_income,
  ROUND(SUM(pct_uninsured  * total_pop) / SUM(total_pop), 1) AS pct_uninsured_18_64,
  ROUND(SUM(pct_no_vehicle * total_pop) / SUM(total_pop), 1) AS pct_no_vehicle,
  ROUND(SUM(pct_age_65_plus * total_pop) / SUM(total_pop), 1) AS pct_age_65_plus,
  ROUND(AVG(km_to_safety_net), 1)                           AS avg_km_to_safety_net
FROM grouped
GROUP BY grp
ORDER BY grp DESC;
