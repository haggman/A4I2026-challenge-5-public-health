"""Ask the coordinator a question only the BigQuery MCP tools can answer."""
import asyncio, warnings
warnings.filterwarnings("ignore")
import clinic_planner  # noqa
from clinic_planner.agent import root_agent
from google.adk.runners import InMemoryRunner
from google.genai import types

Q = "Which 3 safety-net clinics in Fulton are open the most hours per week, and how many tracts are more than 10 km from any safety-net clinic?"

async def main():
    r = InMemoryRunner(agent=root_agent, app_name="clinic_planner")
    s = await r.session_service.create_session(app_name="clinic_planner", user_id="lead")
    async for ev in r.run_async(user_id="lead", session_id=s.id, new_message=types.Content(role="user", parts=[types.Part(text=Q)])):
        for p in (ev.content.parts if ev.content else []) or []:
            if p.function_call:
                print(f"[{ev.author}] -> {p.function_call.name}({str(dict(p.function_call.args or {}))[:300]})")
            elif p.text and ev.is_final_response():
                print(f"[{ev.author}] {p.text[:1500]}")
asyncio.run(main())
