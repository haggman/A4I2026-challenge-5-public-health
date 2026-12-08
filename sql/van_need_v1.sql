-- v1 "needs the van" score, one row per census tract.
--
-- Scale: census tract. Health measures are CDC PLACES MODELED prevalence; distances are
-- MEASURED straight-line km to FEDERAL sites only (an upper bound). Ranks are within the
-- loaded county, 0-1. No race inputs (race is audit-only: see equity_audit.sql).
--
-- Run in your project:  bq query --use_legacy_sql=false < sql/van_need_v1.sql

CREATE OR REPLACE VIEW `a4i_health.van_need_v1`
OPTIONS (description = "v1 needs-the-van score per tract. Tract-level, modeled (PLACES) + measured straight-line distance to federal sites only. Ranks are within county, 0-1. No race inputs.")
AS
WITH base AS (
  SELECT
    b.geo_id, b.total_pop, b.latitude, b.longitude,
    b.pct_uninsured,              -- PLACES, adults 18-64, modeled
    b.pct_checkup,                -- PLACES, LOW is bad
    b.pct_diabetes, b.pct_high_bp, b.pct_copd, b.pct_asthma,
    b.pct_no_vehicle,             -- SVI, vehicle ownership (not "can get a ride")
    b.pct_age_65_plus, b.pct_limited_english,
    a.km_to_any_care, a.km_to_safety_net, a.extra_km_if_uninsured
  FROM `a4i_health.burden_tracts` b
  JOIN `a4i_health.tract_access` a USING (geo_id)
  WHERE b.total_pop > 0
),
ranked AS (
  SELECT *,
    PERCENT_RANK() OVER (ORDER BY pct_uninsured)                           AS r_uninsured,
    PERCENT_RANK() OVER (ORDER BY pct_checkup DESC)                        AS r_no_checkup,
    PERCENT_RANK() OVER (ORDER BY (pct_diabetes + pct_high_bp + pct_copd)) AS r_chronic,
    PERCENT_RANK() OVER (ORDER BY km_to_safety_net)                        AS r_distance,
    PERCENT_RANK() OVER (ORDER BY pct_no_vehicle)                          AS r_no_vehicle,
    ROUND(total_pop * pct_uninsured / 100)                                 AS approx_uninsured_people
  FROM base
)
SELECT *,
  -- need: who is sick and not being seen (uninsured counted double)
  ROUND((2*r_uninsured + r_no_checkup + r_chronic) / 4, 3)  AS need_score,
  -- barrier: far from care that takes them AND unlikely to have a car (geometric mean,
  -- so a tract must be high on both)
  ROUND(SQRT(r_distance * r_no_vehicle), 3)                 AS barrier_score,
  ROUND(0.5 * (2*r_uninsured + r_no_checkup + r_chronic) / 4
      + 0.5 * SQRT(r_distance * r_no_vehicle), 3)           AS van_score
FROM ranked;
