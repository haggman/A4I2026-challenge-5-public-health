"""The counties the planner supports, and the BigQuery dataset each one lives in.

The UI sends only `county_fips` when it starts a session; the agent looks everything else up
here, so a browser can never point the agent at another dataset. Each dataset is a full run of
notebooks/c5_01_load_explore.ipynb for that county, plus the van_need_v1 view
(sql/van_need_v1.sql with the dataset name swapped in).

`notes` are the county's known data gaps, measured in that notebook run. The agents repeat them
in "What we could not tell you" and when a question runs into one.
"""

DEFAULT_FIPS = "13121"

COUNTIES = {
    "13121": {
        "label": "Fulton County, GA",
        "dataset": "a4i_health",
        "blurb": "Atlanta. Widest gap between any clinic and one that takes uninsured patients.",
        "notes": [
            "Fulton has no active federal shortage areas (all 99 are proposed for withdrawal): "
            "no signal, not proof of no problem.",
        ],
    },
    "17031": {
        "label": "Cook County, IL",
        "dataset": "a4i_health_cook_il",
        "blurb": "Chicago. The only county with every data layer, including 498 shortage areas.",
        "notes": [],
    },
    "48201": {
        "label": "Harris County, TX",
        "dataset": "a4i_health_harris_tx",
        "blurb": "Houston. Highest uninsured rates: about 41% in the hardest-hit tracts.",
        "notes": [
            "Texas has no CDC 'lack of reliable transportation' measure; transport here means "
            "households without a car only.",
        ],
    },
    "48453": {
        "label": "Travis County, TX",
        "dataset": "a4i_health_travis_tx",
        "blurb": "Austin. Smallest county in the set; 31% of tracts have a safety-net gap.",
        "notes": [
            "Travis has no active federal shortage areas: no signal, not proof of no problem.",
            "Texas has no CDC 'lack of reliable transportation' measure; transport here means "
            "households without a car only.",
        ],
    },
    "06085": {
        "label": "Santa Clara County, CA",
        "dataset": "a4i_health_santa_clara_ca",
        "blurb": "San José. No respiratory illness data: CDC reports it as unavailable.",
        "notes": [
            "Santa Clara has no active federal shortage areas: no signal, not proof of no problem.",
            "CDC publishes no emergency-room illness trend for Santa Clara's region (every week is "
            "'Data Unavailable'), so we cannot say whether flu or COVID is rising.",
        ],
    },
    "36005": {
        "label": "Bronx County, NY",
        "dataset": "a4i_health_bronx_ny",
        "blurb": "Dense: every tract is within 5 km of a safety-net clinic. No illness data.",
        "notes": [
            "In the Bronx every tract is within about 5 km of a safety-net clinic, so distance is a "
            "weak reason to send a van here; need (uninsured, no car, missed checkups) matters more.",
            "CDC publishes no emergency-room illness trend for the Bronx's region (every week is "
            "'Data Unavailable'), so we cannot say whether flu or COVID is rising.",
        ],
    },
}


def county(fips: str | None) -> dict:
    """The county for a FIPS code, falling back to the default for unknown or missing codes."""
    fips = fips if fips in COUNTIES else DEFAULT_FIPS
    return {"fips": fips, **COUNTIES[fips]}
