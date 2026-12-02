"""The agent: drafts next steps for one discharge, then waits for the nurse.

A two-node LangGraph graph:

  draft    a ReAct agent reads the member's warehouse history with three tools and
           returns next steps, each with a reason and the evidence it used
  review   interrupt(): the graph pauses and hands the draft to the nurse. It resumes
           with the nurse's answer, which becomes the final result

The agent only recommends. The nurse approves, edits or rejects every step.

Usage:
  python -m next_step.agent CLM20250012345     # draft for one discharge, stop at the review
"""
from __future__ import annotations

import json
import sys
from typing import TypedDict

from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from next_step import warehouse
from next_step.db import CONFIG


@tool
def member_profile(member_id: str) -> str:
    """The member's age, gender, state, risk score and area deprivation index."""
    return json.dumps(warehouse.member_profile(member_id), default=str)


@tool
def recent_claims(member_id: str, discharge_date: str) -> str:
    """The member's medical claims in the year before the discharge date (YYYY-MM-DD)."""
    return json.dumps(warehouse.recent_claims(member_id, discharge_date), default=str)


@tool
def recent_meds(member_id: str, discharge_date: str) -> str:
    """The member's pharmacy fills in the year before the discharge date (YYYY-MM-DD)."""
    return json.dumps(warehouse.recent_meds(member_id, discharge_date), default=str)


class Step(BaseModel):
    step: str = Field(description="One action for the nurse, starting with a verb")
    reason: str = Field(description="Why, in one sentence")
    evidence: str = Field(description="The warehouse facts behind it: dates, codes, drugs")


class Steps(BaseModel):
    steps: list[Step] = Field(description=f"At most {CONFIG['agent']['max_steps']} next steps, most important first")


PROMPT = (
    "You help a transitional care nurse plan a follow-up call after a hospital discharge. "
    "Use the tools to read the member's profile, claims and medications. Then recommend next steps "
    "such as booking a follow-up visit, reconciling medications, or a social needs referral. "
    "Base every step on facts the tools returned and cite them as evidence. Do not invent facts. "
    "You recommend; the nurse decides. Never recommend denying or reducing care."
)


class State(TypedDict, total=False):
    discharge: dict       # claim_id, member_id, discharge_date, reason_for_stay, risk
    draft: list[dict]     # the agent's steps
    review: dict          # the nurse's answer


llm = ChatAnthropic(model=CONFIG["agent"]["model"])
react = create_agent(llm, [member_profile, recent_claims, recent_meds], system_prompt=PROMPT)
as_steps = llm.with_structured_output(Steps, method="json_schema")


def draft_steps(d: dict) -> list[dict]:
    """Let the agent research with its tools, then ask it for the steps in a fixed shape."""
    ask = (f"Member {d['member_id']} was discharged on {d['discharge_date']} after: {d['reason_for_stay']}. "
           f"Readmission risk {d['risk']:.0%}. What should the nurse do next?")
    research = react.invoke({"messages": [("user", ask)]})["messages"]
    steps = as_steps.invoke(research + [("user", "Return those next steps.")])
    return [s.model_dump() for s in steps.steps]


def draft(state: State) -> State:
    """Draft the steps, unless they were already drafted ahead of time (next_step/predraft.py)."""
    return {} if state.get("draft") else {"draft": draft_steps(state["discharge"])}


def review(state: State) -> State:
    """Pause until the nurse answers. Resumed with Command(resume=answer)."""
    return {"review": interrupt(state["draft"])}


graph = (StateGraph(State)
         .add_node("draft", draft).add_node("review", review)
         .add_edge(START, "draft").add_edge("draft", "review").add_edge("review", END)
         .compile(checkpointer=MemorySaver()))


def paused(claim_id: str):
    """The graph's saved state if it is waiting for this discharge's nurse, else None.
    Streamlit reruns and reloads, so the graph is the one record of whether a draft is waiting."""
    state = graph.get_state({"configurable": {"thread_id": claim_id}})
    return state if state.next else None


def start(discharge: dict, draft: list[dict] | None = None) -> list[dict]:
    """Start the graph for one discharge, using a draft made ahead of time if there is one.
    Returns the draft the nurse will review; the graph then waits for the nurse."""
    config = {"configurable": {"thread_id": discharge["claim_id"]}}
    result = graph.invoke({"discharge": discharge, "draft": draft}, config)
    return result["__interrupt__"][0].value


def finish(claim_id: str, answer: dict) -> dict:
    """Resume the paused graph with the nurse's answer. Returns the final state."""
    return graph.invoke(Command(resume=answer), {"configurable": {"thread_id": claim_id}})


if __name__ == "__main__":
    df = warehouse.discharges()
    row = df[df["claim_id"] == sys.argv[1]].iloc[0] if len(sys.argv) > 1 else df.iloc[-1]
    discharge = {**row[["claim_id", "member_id", "reason_for_stay"]].to_dict(),
                 "discharge_date": str(row["discharge_date"]), "risk": 0.5}
    for s in start(discharge):
        print(f"- {s['step']}\n    why: {s['reason']}\n    evidence: {s['evidence']}")
    print("\nPaused for the nurse's review.")
