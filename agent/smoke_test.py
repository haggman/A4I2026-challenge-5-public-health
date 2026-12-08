"""Smoke test: run the coordinator end to end and print which agent wrote which state key.

    cd agent && python smoke_test.py
"""
import asyncio
import warnings

warnings.filterwarnings("ignore")

import clinic_planner  # noqa: E402  (sets project defaults)
from clinic_planner.agent import root_agent  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

QUESTIONS = [
    "Plan next month's four Saturday stops for the van.",
]


async def main():
    runner = InMemoryRunner(agent=root_agent, app_name="clinic_planner")
    session = await runner.session_service.create_session(app_name="clinic_planner", user_id="lead")
    for q in QUESTIONS:
        print(f"\n===== USER: {q}")
        msg = types.Content(role="user", parts=[types.Part(text=q)])
        async for ev in runner.run_async(user_id="lead", session_id=session.id, new_message=msg):
            for p in (ev.content.parts if ev.content else []) or []:
                if p.function_call:
                    print(f"[{ev.author}] -> {p.function_call.name}({dict(p.function_call.args or {})})")
                elif p.text and ev.is_final_response() and ev.author in ("coordinator", "clinic_plan_assembler"):
                    print(f"[{ev.author}] {p.text[:1500]}")
            if ev.actions and ev.actions.state_delta:
                print(f"[{ev.author}] wrote state: {sorted(ev.actions.state_delta)}")
    s = await runner.session_service.get_session(app_name="clinic_planner", user_id="lead", session_id=session.id)
    print("\n===== FINAL STATE KEYS:", sorted(s.state))
    print("\n===== SITES\n" + str(s.state.get("sites", "")))
    print("\n===== FLYER\n" + str(s.state.get("flyer", ""))[:2500])
    print("audit_rounds:", s.state.get("audit_rounds"), "| verdict:", s.state.get("audit_verdict"))
    for t in s.state.get("trace", []):
        extra = t.get("feedback_for_planner") or ""
        print(f"  trace: round {t['round']} {t['agent']} {t['action']} {extra[:300]}")


asyncio.run(main())
