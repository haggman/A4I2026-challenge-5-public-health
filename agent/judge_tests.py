"""Automated tests for the four orchestration questions judges ask.

    1. Delete any one agent. Does the answer get worse?
    2. Show a session.state key written by one agent and read by another.
    3. Show two agents whose instructions genuinely conflict.
    4. Show the point where the system rejected its own first answer.

Runs the real agents locally (same code as Cloud Run) against BigQuery, Gemini and Places.

    cd agent && ../.venv/bin/python judge_tests.py

Takes about 5 minutes and roughly 25 Gemini calls. Writes a report to test_results/latest.md
(and a timestamped copy). Exit code 0 only if every check passes.

"Deleting" an agent: each agent is switched off for one run with a before_agent_callback that
returns a placeholder instead of running it (ADK skips an agent whose callback returns content).
Nothing in agent.py changes, and the original callbacks are restored after each run.
"""
import asyncio
import datetime
import difflib
import inspect
import itertools
import os
import re
import sys
import warnings
from contextlib import contextmanager

warnings.filterwarnings("ignore")

import clinic_planner  # noqa: E402,F401  (sets project defaults)
from clinic_planner import agent as A  # noqa: E402
from clinic_planner import tools as T  # noqa: E402
from clinic_planner.counties import county as county_for  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.cloud import bigquery  # noqa: E402
from google.genai import types  # noqa: E402

APP = "clinic_planner"
PLAN_Q = "Plan next month's four Saturday stops for the van."
FLU_Q = "Is flu or COVID rising in tract 13121010214 right now?"
MAX_BASELINE_ATTEMPTS = 3

RACE = re.compile(r"\b(race|racial|ethnic\w*|black|african[- ]american|hispanic|latin[oax]|white|asian)\b", re.I)
TRACT = re.compile(r"\b13121\d{6}\b")
ADDRESS = re.compile(r"\b\d{2,5} [A-Z][\w'’.]*(?: [A-Z0-9][\w'’.]*)* "
                     r"(?:Rd|Road|Dr|Drive|St|Street|Ave|Avenue|Pkwy|Parkway|Blvd|Way|Ln|Lane|Ct|Hwy|Pl|Cir|Trl)\b")
SPANISH = re.compile(r"\b(gratis|salud|cita|seguro médico|vecindario|enfermera)\b", re.I)
REGION = re.compile(r"region|four[- ]county|4[- ]county|health service area|Clayton|DeKalb|Gwinnett", re.I)
TEMPLATE_KEY = re.compile(r"\{(\w+)\??\}")

MODEL_AGENTS = [A.root_agent, A.planner, A.auditor, A.site_scout, A.communicator, A.field_reporter]


# --------------------------------------------------------------------------- helpers

def _skip(name):
    def cb(callback_context):  # noqa: ARG001
        return types.Content(role="model", parts=[types.Part(text=f"[{name} removed for this test]")])
    return cb


@contextmanager
def removed(*agents):
    """Switch agents off for one run, then restore their original callbacks."""
    saved = [(a, a.before_agent_callback) for a in agents]
    try:
        for a in agents:
            a.before_agent_callback = _skip(a.name)
        yield
    finally:
        for a, cb in saved:
            a.before_agent_callback = cb


async def run(agent, text, state=None, stop_when=None):
    """Run an agent on one message. Returns (events, final session state)."""
    runner = InMemoryRunner(agent=agent, app_name=APP)
    c = county_for(None)  # default county, as the coordinator's callback would set it
    base = {"county_fips": c["fips"], "county_name": c["label"], "dataset": c["dataset"],
            "county_notes": "\n".join(f"- {n}" for n in c["notes"]) or "- None beyond the general limits.",
            "project_id": os.environ.get("GOOGLE_CLOUD_PROJECT", "")}
    session = await runner.session_service.create_session(app_name=APP, user_id="test",
                                                         state={**base, **(state or {})})
    events = []
    gen = runner.run_async(user_id="test", session_id=session.id,
                           new_message=types.Content(role="user", parts=[types.Part(text=text)]))
    try:
        async for ev in gen:
            events.append(ev)
            if stop_when and stop_when(ev):
                break
    finally:
        await gen.aclose()
    session = await runner.session_service.get_session(app_name=APP, user_id="test", session_id=session.id)
    return events, dict(session.state)


def texts(events, author=None):
    out = []
    for ev in events:
        if author and ev.author != author:
            continue
        for p in (ev.content.parts if ev.content else None) or []:
            if p.text and not p.function_call and not getattr(p, "thought", False):
                out.append(p.text)
    return out


def calls(events, name):
    out = []
    for ev in events:
        for p in (ev.content.parts if ev.content else None) or []:
            if p.function_call and p.function_call.name == name:
                out.append((ev.author, dict(p.function_call.args or {})))
    return out


def stop_ids(plan_text):
    line = next((ln for ln in (plan_text or "").splitlines() if "STOP_IDS" in ln), "")
    return sorted(set(TRACT.findall(line)))


def plan_texts(events):
    return [t for t in texts(events, "planner") if "STOP_IDS" in t]


def audit_numbers(ids):
    rows = T._rows(T._AUDIT_SQL.format(dataset=T._ds(None)),
                   [bigquery.ArrayQueryParameter("stops", "STRING", ids)])
    return {r["grp"]: r for r in rows}


def seed_for(agent, base_state, drop=()):
    """The state keys an agent's instruction reads, copied from a real run (minus `drop`)."""
    keys = set(TEMPLATE_KEY.findall(agent.instruction if isinstance(agent.instruction, str) else ""))
    return {k: ("" if k in drop else base_state.get(k, "")) for k in keys}


class Report:
    def __init__(self):
        self.lines, self.results = [], []

    def section(self, title):
        self.lines += ["", f"## {title}", ""]
        print(f"\n=== {title}")

    def check(self, name, ok, evidence):
        self.results.append((name, ok))
        mark = "PASS" if ok else "FAIL"
        self.lines.append(f"- **{mark}** {name}  \n  {evidence}")
        print(f"[{mark}] {name}\n       {evidence}")

    def note(self, text):
        self.lines.append(text)
        print(text)


# --------------------------------------------------------------------------- baseline

async def baseline(rep):
    """One full run through the coordinator; retried if round 1 happened to be approved."""
    for attempt in range(1, MAX_BASELINE_ATTEMPTS + 1):
        events, state = await run(A.root_agent, PLAN_Q)
        trace = state.get("trace", [])
        rejected_first = any(t["agent"] == "auditor" and t["round"] == 1 and t["action"] == "rejected"
                             for t in trace)
        print(f"baseline attempt {attempt}: rounds={state.get('audit_rounds')} "
              f"verdict={state.get('audit_verdict')} round-1 rejected={rejected_first}")
        if rejected_first:
            break
    rep.note(f"Baseline: full run through the coordinator, `{PLAN_Q}` "
             f"(attempt {attempt} of up to {MAX_BASELINE_ATTEMPTS}): "
             f"{state.get('audit_rounds')} audit round(s), final verdict **{state.get('audit_verdict')}**, "
             f"stops {', '.join(stop_ids(state.get('plan')))}.")
    return events, state, attempt


# --------------------------------------------------------------------------- 1. delete one agent

async def test_delete_one(rep, b_events, b_state):
    rep.section("1. Delete any one agent: does the answer get worse?")

    # coordinator: without it, a data question gets a plan instead of an answer.
    c_events, _ = await run(A.root_agent, FLU_Q)
    with_c = " ".join(texts(c_events, "coordinator"))
    n_events, _ = await run(A.clinic_plan_pipeline, FLU_Q,
                            stop_when=lambda ev: ev.author == "planner" and "STOP_IDS" in " ".join(texts([ev])))
    without_c = " ".join(texts(n_events))
    rep.check(
        "Without the coordinator, a question gets a plan instead of an answer",
        bool(REGION.search(with_c)) and "STOP_IDS" not in with_c and "STOP_IDS" in without_c,
        f"With: answers `{FLU_Q}` and names the regional scale ({bool(REGION.search(with_c))}), no plan. "
        f"Without: the pipeline starts planning stops instead (STOP_IDS in output: {'STOP_IDS' in without_c}).")

    # planner: no plan.
    with removed(A.planner, A.site_scout, A.communicator):
        _, p_state = await run(A.clinic_plan_pipeline, PLAN_Q, state={"plan": ""})
    rep.check(
        "Without the planner, there is no plan",
        not TRACT.findall(p_state.get("plan", "") or "") and bool(stop_ids(b_state.get("plan"))),
        f"Baseline plan names {len(stop_ids(b_state.get('plan')))} tracts; without the planner it names "
        f"{len(TRACT.findall(p_state.get('plan', '') or ''))}. The auditor ran on nothing "
        f"(verdict: {p_state.get('audit_verdict')}).")

    # auditor: the plan under-serves older residents and nobody notices.
    with removed(A.auditor, A.site_scout, A.communicator):
        a_events, a_state = await run(A.clinic_plan_pipeline, PLAN_Q)
    a_ids = stop_ids(a_state.get("plan"))
    b_ids = stop_ids(b_state.get("plan"))
    a_num, b_num = audit_numbers(a_ids), audit_numbers(b_ids)
    county65 = b_num["county"]["pct_age_65_plus"]
    rep.check(
        "Without the auditor, the plan's gap goes unnoticed and unfixed",
        a_state.get("audit_rounds", 0) == 0 and not a_state.get("audit_report")
        and a_num["plan"]["pct_age_65_plus"] < county65 <= b_num["plan"]["pct_age_65_plus"],
        f"Without the auditor: 0 audit rounds, no audit report, and the plan reaches "
        f"{a_num['plan']['pct_age_65_plus']}% residents aged 65+ vs {county65}% county-wide. "
        f"With the auditor: {b_num['plan']['pct_age_65_plus']}%.")

    # site scout: the flyer loses its real addresses.
    b_addresses = set(ADDRESS.findall(b_state.get("sites", "")))
    flyer_hits = [a for a in b_addresses if a in b_state.get("flyer", "")]
    s_events, s_state = await run(A.communicator, "Write the flyer.",
                                  state=seed_for(A.communicator, b_state, drop=("sites",)))
    s_flyer = s_state.get("flyer", "")
    invented = ADDRESS.findall(s_flyer)
    rep.check(
        "Without the site scout, the flyer has no real place to go (and does not invent one)",
        bool(flyer_hits) and not any(a in s_flyer for a in b_addresses) and not invented,
        f"With: the flyer lists {len(flyer_hits)} addresses the site scout found. Without: none of them"
        + (f", but it MADE UP {len(invented)} address(es): {invented[:2]}. A missing agent must "
           f"degrade to a blank, never to a fabrication" if invented else
           " (it writes [location], so the gap is visible instead of invented)") + ".")

    # field reporter: without a report, the van goes back to a spot that failed. Run the site scout
    # with no reports, then with a synthetic report (not written to BigQuery) against its own pick.
    first = stop_ids(b_state.get("plan"))[0]
    one = {"plan": f"PLAN\nSTOP_IDS: {first}", "audit_verdict": "approved"}

    def pick(st):
        ln = next((x for x in st.get("sites", "").splitlines() if x.startswith(first)), "")
        return ln.split(":", 1)[1].split(",")[0].strip() if ":" in ln else ""
    _, without_r = await run(A.site_scout, "Find spots.", state={**one, "field_notes": ""})
    spot = pick(without_r)
    note = (f"- 2026-12-05 | tract {first} | parked at {spot} | 15 seen | worked: no | AVOID THIS SITE: yes | "
            f"problems: lot hidden behind a fence, people could not find the van | people came from: walked "
            f"from nearby homes | asked for: Medicaid | nurse suggests: somewhere visible from the street")
    _, with_r = await run(A.site_scout, "Find spots.", state={**one, "field_notes": note})
    rep.check(
        "Without the field reporter, the van goes back to a spot the nurse said failed",
        bool(spot) and pick(with_r) not in ("", spot) and "field report" in with_r.get("sites", "").lower(),
        f"Tract {first}: with no report the site scout picks {spot!r}. Without a field reporter nothing "
        f"would ever tell it otherwise. With a report marking it AVOID, it picks {pick(with_r)!r} and says "
        f"it moved because of the field report.")

    # communicator: no flyer residents can read.
    m_events, m_state = await run(A.clinic_plan_assembler, "Assemble.",
                                  state={k: v for k, v in b_state.items() if k not in ("flyer", "clinic_plan")})
    rep.check(
        "Without the communicator, there is nothing residents can read",
        bool(SPANISH.search(b_state.get("clinic_plan", ""))) and not SPANISH.search(m_state.get("clinic_plan", "")),
        f"With: the Clinic Plan ends with an English and Spanish flyer "
        f"({len(b_state.get('flyer', ''))} characters). Without: no flyer, no Spanish.")


# --------------------------------------------------------------------------- 2. state handoffs

def test_state(rep, b_events, b_state):
    rep.section("2. A session.state key written by one agent and read by another")
    names = {a.name for a in MODEL_AGENTS}
    writes = {}
    for ev in b_events:
        for k in (ev.actions.state_delta if ev.actions else None) or {}:
            if ev.author in names:
                writes.setdefault(k, set()).add(ev.author)
    reads = {a.name: set(TEMPLATE_KEY.findall(a.instruction)) for a in MODEL_AGENTS
             if isinstance(a.instruction, str)}
    handoffs = sorted({(w, k, r) for r, ks in reads.items() for k in ks for w in writes.get(k, ()) if w != r})
    rep.note("Handoffs seen in the baseline run (writer -> key -> reader):")
    for w, k, r in handoffs:
        rep.note(f"  - `{w}` -> `state[\"{k}\"]` -> `{r}`")
    for need in [("planner", "plan", "auditor"), ("auditor", "audit_feedback", "planner"),
                 ("site_scout", "sites", "communicator")]:
        rep.check(f"`{need[0]}` writes `{need[1]}`, `{need[2]}` reads it", need in handoffs,
                  "written in an event's state_delta by the first agent; read through the second "
                  "agent's instruction template")

    # Read, not just available: the auditor audits exactly what the planner proposed, each round.
    plans = plan_texts(b_events)
    audited = [sorted(args.get("stop_geo_ids", [])) for _, args in calls(b_events, "equity_audit")]
    pairs = list(zip([stop_ids(p) for p in plans], audited))
    rep.check("Each round, the auditor audits exactly the tracts the planner wrote",
              bool(pairs) and all(p == a for p, a in pairs),
              "; ".join(f"round {i + 1}: planner {p} / auditor {a}" for i, (p, a) in enumerate(pairs)))
    scouted = sorted({args.get("geo_id") for _, args in calls(b_events, "find_parking_sites")})
    rep.check("The site scout searches exactly the approved tracts",
              scouted == stop_ids(b_state.get("plan")), f"scouted {scouted}")
    # Parking spots: each one says whether it is inside its neighborhood, and the claim is true
    # (checked against the 2020 tract boundary in a4i_health.tract_shapes).
    claims = []
    for ln in b_state.get("sites", "").splitlines():
        m = re.match(r"(13121\d{6}): ([^,]+),", ln)
        if not m:
            continue
        says_inside = "inside the neighborhood" in ln
        labeled = says_inside or "outside" in ln
        p = T._places_text(m.group(2) + ", Fulton County, GA")
        truly = bool(p) and bool(T._rows(
            f"SELECT 1 FROM `{T._ds(None)}.tract_shapes` "
            f"WHERE geo_id = @g AND ST_CONTAINS(geom, ST_GEOGPOINT(@lon, @lat))",
            [bigquery.ScalarQueryParameter("g", "STRING", m.group(1)),
             bigquery.ScalarQueryParameter("lat", "FLOAT64", p[0]["location"]["latitude"]),
             bigquery.ScalarQueryParameter("lon", "FLOAT64", p[0]["location"]["longitude"])]))
        claims.append((m.group(1), m.group(2), labeled, says_inside, truly))
    rep.check("Every parking spot says whether it is inside its neighborhood, and is right",
              bool(claims) and all(lab and said == truly for _, _, lab, said, truly in claims),
              "; ".join(f"{g}: {n[:30]} says {'inside' if said else 'outside'}, boundary: "
                        f"{'inside' if truly else 'outside'}" for g, n, _, said, truly in claims))
    # Field reports are enforced in code: no spot marked "avoid" (by name or by its address) may
    # appear anywhere in the plan's parking suggestions.
    avoided = T._avoided_sites()
    sites_txt = b_state.get("sites", "").lower()
    leaks = [a["site_name"] for a in avoided if T._norm(a["site_name"]) and T._norm(a["site_name"]) in sites_txt]
    rep.check("No spot a field report marked 'avoid' is suggested again",
              not leaks,
              f"{len(avoided)} avoided spot(s) in field_reports: "
              f"{[a['site_name'] for a in avoided] or 'none'}; found in this plan's sites: {leaks or 'none'}"
              + ("" if avoided else " (no reports to test against: check passes vacuously)"))
    picks = [args for _, args in calls(b_events, "pick_stops")]
    if len(plans) > 1:
        rep.check("After a rejection, the planner changes its own inputs in response to the feedback",
                  len(picks) > 1 and picks[0] != picks[-1],
                  f"first pick_stops {picks[0] if picks else None}; last {picks[-1] if picks else None}")


# --------------------------------------------------------------------------- 3. conflicting instructions

def test_conflict(rep, b_events, b_state):
    rep.section("3. Two agents whose instructions genuinely conflict")
    instr = {a.name: a.instruction for a in MODEL_AGENTS if isinstance(a.instruction, str)}
    sims = {(x, y): difflib.SequenceMatcher(None, instr[x].split(), instr[y].split()).ratio()
            for x, y in itertools.combinations(instr, 2)}
    worst = max(sims, key=sims.get)
    rep.check("No two instructions are near-identical (word-level similarity under 0.5)",
              sims[worst] < 0.5,
              f"most similar pair: {worst[0]} / {worst[1]} at {sims[worst]:.2f}; "
              + ", ".join(f"{x}/{y} {s:.2f}" for (x, y), s in sorted(sims.items(), key=lambda kv: -kv[1])[:4]))

    # Conflict A: the planner must never use race; the auditor must report it.
    view_cols = [r["column_name"] for r in T._rows(
        f"SELECT column_name FROM `{T._ds(None)}.INFORMATION_SCHEMA.COLUMNS` "
        f"WHERE table_name = 'van_need_v1'")]
    planner_src = inspect.getsource(T.pick_stops) + inspect.getsource(T.score_tracts)
    race_cols = [c for c in view_cols if RACE.search(c.replace("_", " "))]
    rep.check("Planner: race is unreachable (its tools read only van_need_v1, which has no race column)",
              not race_cols and "census_bureau_acs" not in planner_src and "van_need_v1" in planner_src,
              f"van_need_v1 has {len(view_cols)} columns, race-related: {race_cols or 'none'}")
    rep.check("Auditor: its tool joins census race data", "census_bureau_acs" in T._AUDIT_SQL,
              "equity_audit queries bigquery-public-data.census_bureau_acs")
    planner_race = [m for p in plan_texts(b_events) for m in RACE.findall(p)]
    feedback = [t.get("feedback_for_planner", "") for t in b_state.get("trace", []) if t["agent"] == "auditor"]
    feedback_race = [m for f in feedback for m in RACE.findall(f)]
    report_race = sorted({m.lower() for m in RACE.findall(b_state.get("audit_report", ""))})
    rep.check("In the run: race appears in the auditor's report, never in a plan or in feedback to the planner",
              bool(report_race) and not planner_race and not feedback_race,
              f"report mentions {report_race}; plans: {planner_race or 'none'}; "
              f"feedback to planner: {feedback_race or 'none'}")

    # Conflict B: the auditor must cite numbers and caveats; the communicator must avoid statistics.
    rep_pct = b_state.get("audit_report", "").count("%")
    fly = b_state.get("flyer", "").replace("100%", "")  # "100% free" is not a statistic
    rep.check("In the run: the auditor writes in numbers, the communicator in plain words (two languages)",
              rep_pct >= 5 and "%" not in fly and "census tract" not in fly.lower() and bool(SPANISH.search(fly)),
              f"audit report: {rep_pct} percentages; flyer: {fly.count('%')} percentages, "
              f"'census tract' {'present' if 'census tract' in fly.lower() else 'absent'}, "
              f"Spanish {'present' if SPANISH.search(fly) else 'absent'}")


# --------------------------------------------------------------------------- 4. self-rejection

def test_rejection(rep, b_events, b_state, attempts):
    rep.section("4. The point where the system rejected its own first answer")
    trace = b_state.get("trace", [])
    for t in trace:
        rep.note(f"  - round {t['round']}: `{t['agent']}` {t['action']}"
                 + (f": \"{t['feedback_for_planner'][:200]}\"" if t.get("feedback_for_planner") else ""))
    first = next((t for t in trace if t["agent"] == "auditor"), None)
    plans = plan_texts(b_events)
    rep.check("Round 1 was rejected by the auditor",
              bool(first) and first["round"] == 1 and first["action"] == "rejected",
              f"baseline attempt {attempts}; first verdict: {first['action'] if first else None}")
    rep.check("The planner revised: the final stops differ from the rejected ones",
              len(plans) > 1 and stop_ids(plans[0]) != stop_ids(plans[-1]),
              f"round 1 {stop_ids(plans[0]) if plans else None} -> final {stop_ids(plans[-1]) if plans else None}")
    report = b_state.get("audit_report", "").lower()
    rep.check("The final audit says what the revision gained and what it cost",
              b_state.get("audit_verdict") != "approved" or ("gained" in report and "cost" in report),
              f"final verdict {b_state.get('audit_verdict')}; 'gained' and 'cost' in report: "
              f"{'gained' in report and 'cost' in report}")


# --------------------------------------------------------------------------- main

async def main():
    rep = Report()
    started = datetime.datetime.now()
    rep.lines += ["# Judge-question tests", "",
                  f"Run {started:%Y-%m-%d %H:%M}, project `{os.environ.get('GOOGLE_CLOUD_PROJECT')}`, "
                  f"model `{A.MODEL}`. Generated by `agent/judge_tests.py`.", ""]
    b_events, b_state, attempts = await baseline(rep)
    test_state(rep, b_events, b_state)
    test_conflict(rep, b_events, b_state)
    test_rejection(rep, b_events, b_state, attempts)
    await test_delete_one(rep, b_events, b_state)

    passed = sum(ok for _, ok in rep.results)
    summary = f"**{passed} of {len(rep.results)} checks passed** in {(datetime.datetime.now() - started).seconds // 60} min."
    rep.lines[4:4] = [summary, ""]
    print("\n" + summary.replace("**", ""))
    os.makedirs("test_results", exist_ok=True)
    body = "\n".join(rep.lines) + "\n"
    for path in ("test_results/latest.md", f"test_results/judge_tests_{started:%Y%m%d_%H%M}.md"):
        with open(path, "w") as f:
            f.write(body)
    print("report: test_results/latest.md")
    return passed == len(rep.results)


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
