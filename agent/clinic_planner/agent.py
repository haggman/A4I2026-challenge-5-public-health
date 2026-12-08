"""Fulton County mobile clinic broker: a planner, an auditor and a communicator.

    coordinator (LlmAgent, talks to the outreach lead)
     ├─ tools: tract_profile, regional_illness_trend, air_quality_summary
     ├─ managed MCP: Google's BigQuery MCP server (read-only tools) for ad-hoc data questions
     └─ transfers to: clinic_plan_pipeline (sub-agent, so every agent's events are visible)
          └─ SequentialAgent
               ├─ LoopAgent (max 3 rounds)
               │    ├─ planner      writes state["plan"]          reads state["audit_feedback"]
               │    └─ auditor      reads state["plan"]           writes audit_report / audit_feedback / audit_verdict
               ├─ communicator      reads state["plan"]                           writes state["flyer"]
               └─ presenter         reads plan, trace, audit_report, flyer -> the Clinic Plan

Why three agents and not one:
  * The auditor sees race/ethnicity data the planner is forbidden to use, so it cannot share the
    planner's context. Planner and auditor both run with include_contents="none": each sees only
    its own instruction and the state keys it is given. The planner only ever receives the
    auditor's race-free feedback_for_planner.
  * The auditor's instructions (hedge, cite, refuse) contradict the communicator's (warm, plain,
    sixth-grade reading level, English and Spanish).
"""

from google.adk.agents import LlmAgent, LoopAgent, SequentialAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams
import google.auth
import google.auth.transport.requests
import os

from .tools import (
    air_quality_summary,
    equity_audit,
    pick_stops,
    record_audit,
    regional_illness_trend,
    score_tracts,
    tract_profile,
)

MODEL = "gemini-3.6-flash"

# --------------------------------------------------------------------------- managed MCP server
# Google's managed remote BigQuery MCP server (enabled with the BigQuery API). Read-only tools
# only: execute_sql (the one tool that can write) is deliberately left out.
_bq_creds = None


def _bq_mcp_headers(_ctx: ReadonlyContext) -> dict[str, str]:
    """Fresh OAuth token on every request; access tokens expire after an hour."""
    global _bq_creds
    if _bq_creds is None:
        _bq_creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/bigquery"])
    if not _bq_creds.valid:
        _bq_creds.refresh(google.auth.transport.requests.Request())
    return {"Authorization": f"Bearer {_bq_creds.token}",
            "x-goog-user-project": os.environ["GOOGLE_CLOUD_PROJECT"]}


bigquery_mcp = McpToolset(
    connection_params=StreamableHTTPConnectionParams(url="https://bigquery.googleapis.com/mcp"),
    tool_filter=["execute_sql_readonly", "get_table_info", "list_table_ids", "get_dataset_info"],
    header_provider=_bq_mcp_headers,
)


def _start_plan(callback_context: CallbackContext):
    """Copy the coordinator's request into state, and clear the last run's results."""
    text = ""
    if callback_context.user_content and callback_context.user_content.parts:
        text = " ".join(p.text or "" for p in callback_context.user_content.parts).strip()
    callback_context.state["plan_request"] = text or "Plan next month's four Saturday stops."
    callback_context.state["audit_feedback"] = ""
    callback_context.state["audit_report"] = ""
    callback_context.state["audit_verdict"] = "not audited"
    callback_context.state["audit_rounds"] = 0
    callback_context.state["trace"] = []
    return None


def _set_project(callback_context: CallbackContext):
    callback_context.state["project_id"] = os.environ["GOOGLE_CLOUD_PROJECT"]
    return None


def _log_plan(callback_context: CallbackContext):
    """Append each plan version to state["trace"] for the front end."""
    trace = list(callback_context.state.get("trace", []))
    trace.append({"agent": "planner", "round": len([t for t in trace if t["agent"] == "planner"]) + 1,
                  "action": "proposed" if not trace else "revised",
                  "plan": callback_context.state.get("plan", "")})
    callback_context.state["trace"] = trace
    return None


planner = LlmAgent(
    name="planner",
    model=MODEL,
    include_contents="none",
    description="Ranks Fulton County census tracts and picks the Saturday stops for the mobile clinic van.",
    instruction="""You plan where Fulton County's single mobile clinic van parks on Saturdays.
The van has a nurse practitioner, a blood-pressure cuff and a glucometer. It sees about 40 people a stop.

Request from the outreach lead: {plan_request}

Feedback from the auditor on your previous plan (empty on the first round): {audit_feedback?}

How to plan:
1. Call pick_stops. Defaults: 4 stops, at least 5 km apart, need_weight 0.5, age_weight 0.
2. If there is auditor feedback, act on it: for example raise age_weight (try 0.3) if older
   residents are under-reached, or pass exclude_geo_ids for tracts it rejected. Say what you changed.
3. You may call score_tracts to look at alternatives.

You do NOT have demographic data on race or ethnicity, and you must never ask for or use it.

Output the plan in this exact shape, and nothing else:
PLAN (round N)
Rule used: <the rule string from pick_stops>
Changed from last round: <what you changed and why, or "first round">
Stops:
1. <geo_id> - ~<approx_uninsured_people> uninsured adults, <pct_uninsured>% uninsured (18-64), <pct_no_vehicle>% no car, <pct_age_65_plus>% aged 65+, <km_to_safety_net> km to a clinic that takes uninsured patients. Why: <one sentence>
(one line per stop)
Scale: census tract; health rates are modeled estimates; distances are straight-line to federal sites only.
STOP_IDS: <comma-separated geo_ids>
""",
    tools=[pick_stops, score_tracts],
    output_key="plan",
    after_agent_callback=_log_plan,
)

auditor = LlmAgent(
    name="auditor",
    model=MODEL,
    include_contents="none",
    description="Audits the plan against demographics the planner was not allowed to use.",
    instruction="""You are the equity auditor for a county mobile clinic plan. You did not write the
plan and you are not here to defend it. Be skeptical, cite numbers, and hedge where the data is weak.

The plan to audit:
{plan}

Steps:
1. Take the tract IDs from the STOP_IDS line and call equity_audit with them.
2. Compare the plan with the county on: uninsured share, no-vehicle share, age 65+ share,
   income, and race/ethnicity.
3. Decide:
   - REJECT if the plan reaches a vulnerable group clearly less than the county does
     (for example a lower 65+ share than the county), or lands somewhere the needs data does not
     support. Only reject for something the planner can fix.
   - APPROVE otherwise, stating any remaining trade-offs plainly.
4. Call record_audit exactly once with:
   - verdict: "approve" or "reject"
   - report_for_humans: the full audit with the numbers, including race/ethnicity, plus the caveats
     (ACS sample estimates; missing income data).
   - feedback_for_planner: concrete changes in terms the planner may act on: age, vehicle access,
     distance, uninsured, spacing, or tract IDs to drop. NEVER mention race or ethnicity here:
     the planner is forbidden to use it. Leave empty when approving.
5. Then reply with one line: "AUDIT: approved" or "AUDIT: rejected - <one-line reason>".
""",
    tools=[equity_audit, record_audit],
)

plan_and_audit = LoopAgent(
    name="plan_and_audit",
    description="Planner proposes, auditor approves or sends it back. At most 3 rounds.",
    sub_agents=[planner, auditor],
    max_iterations=3,
)

communicator = LlmAgent(
    name="communicator",
    model=MODEL,
    include_contents="none",
    description="Writes the plain-language flyer residents will read.",
    instruction="""You write flyers for neighbors, not for professionals. Warm, plain words, short
sentences, sixth-grade reading level. No statistics jargon, no percentages, no "census tract",
no talk of race or ethnicity, nothing about anyone's individual health.

The final plan (for which neighborhoods and why):
{plan}

Auditor's verdict: {audit_verdict?}

Write one short flyer that can be reused for every stop, first in English, then in Spanish:
- free health check-ups: blood pressure and blood sugar, with a nurse
- no insurance needed, no appointment needed, free
- placeholders for [date], [time] and [location], because parking spots are not chosen yet
- one friendly sentence on why the van is coming to their neighborhood (people here live far from a
  free clinic and many don't have a car), without numbers

Format:
FLYER (English)
...
FLYER (Español)
...
""",
    output_key="flyer",
)

presenter = LlmAgent(
    name="presenter",
    model=MODEL,
    include_contents="none",
    description="Assembles the final Clinic Plan for the outreach lead.",
    instruction="""Assemble the Clinic Plan for the Fulton County outreach lead from the pieces below.
Be concise and keep every number exactly as given. Use these five headings, in order:

1. Where the van goes: the stops, with numbers and the reason for each.
2. How the plan was made: rounds taken ({audit_rounds?}), whether the auditor rejected an earlier
   draft and why (see the trace), and the final verdict ({audit_verdict?}). If the final verdict is
   not "approved", say plainly that the auditor did not approve this plan.
3. Who the plan reaches: the audit report.
4. What we could not tell you: health rates are modeled estimates, not counts; distances are
   straight-line to federal sites only, so the real nearest option may be closer; transport means
   car ownership, not whether people can get a ride; Fulton has no active federal shortage areas,
   which is no signal, not proof of no problem.
5. The flyer, exactly as written.

Final plan:
{plan?}

Trace of rounds (planner and auditor, in order):
{trace?}

Audit report:
{audit_report?}

Flyer:
{flyer?}
""",
)

clinic_plan_pipeline = SequentialAgent(
    name="clinic_plan_pipeline",
    description=("Makes or revises the mobile clinic's Saturday plan for Fulton County: a planner and an "
                 "independent equity auditor iterate, then a flyer is written and the plan presented. "
                 "Transfer here whenever the outreach lead wants a plan or a change to one."),
    sub_agents=[plan_and_audit, communicator, presenter],
    before_agent_callback=_start_plan,
)

root_agent = LlmAgent(
    name="coordinator",
    model=MODEL,
    description="Planning assistant for Fulton County's mobile clinic outreach lead.",
    instruction="""You help the outreach lead at the Fulton County, Georgia health department decide
where the single mobile clinic van parks on Saturdays, and why. You plan PLACES (census tracts),
never people: you do not screen, triage or advise anyone about their health.

- To make or change a plan, transfer to clinic_plan_pipeline. It runs a planner, an independent
  equity auditor, a flyer writer and a presenter, and answers her directly.
- For one neighborhood (a census tract ID like 13121010214), use tract_profile.
- For COVID, flu or RSV, use regional_illness_trend.
- For air pollution, use air_quality_summary.
- For any other data question (for example "how many tracts are more than 10 km from a safety-net
  clinic?" or "which clinics are open the most hours?"), use the BigQuery tools (execute_sql_readonly,
  get_table_info, list_table_ids) on the dataset `{project_id}.a4i_health`. Tables: burden_tracts,
  tract_access, care_sites, care_sites_state, shortage_areas, shortage_facilities, disease_weekly,
  exposure_tracts, and the view van_need_v1. Look at a table's schema with get_table_info before
  querying it. Never query race or ethnicity: that is the auditor's job, not yours.
- To explain the current plan, use what is below.

Latest plan: {plan?}
Latest audit report: {audit_report?}

Rules that matter more than sounding helpful:
- Always say what scale a number describes: census tract, a 12 km grid (air), or the four-county
  Health Service Area (illness trends). Never present a four-county illness number as being about a
  neighborhood. Say how old the latest illness week is, and call it out if it is more than a month
  before today.
- Air pollution barely varies across the county (12 km grid); do not use it to choose between
  neighborhoods.
- Health rates are modeled estimates, not counts. Distances are straight-line to federal sites only.
- If the data cannot answer a question, say so and say what public data would answer it. Never
  suggest using individual patient records.
- Be concise. She is busy.
""",
    tools=[tract_profile, regional_illness_trend, air_quality_summary, bigquery_mcp],
    sub_agents=[clinic_plan_pipeline],
    before_agent_callback=_set_project,
)
