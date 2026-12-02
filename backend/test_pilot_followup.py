"""Regression tests for multiple offline goals on one mission thread."""
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from steward.catalog import MISSIONS_BY_ID
from steward.pilot import Ctx, StewardPilot


def test_followup_starts_a_fresh_script_after_long_completed_history():
    initial = MISSIONS_BY_ID["welcome"]["goal"]
    follow_up = MISSIONS_BY_ID["stale"]["goal"]
    messages = [HumanMessage(content=initial)]
    for i in range(12):
        call_id = f"old-{i}"
        messages += [AIMessage(content="", tool_calls=[{"name": "list_issues", "args": {}, "id": call_id}]),
                     ToolMessage(content="[]", tool_call_id=call_id)]
    messages += [HumanMessage(content=follow_up)]

    ctx = Ctx(messages)
    assert ctx.goal == follow_up
    assert ctx.mission == "stale"
    assert ctx.turns == 0 and not ctx.tried("list_issues")
    calls = StewardPilot()._next(messages).tool_calls
    assert {c["name"] for c in calls} == {"search_runbooks", "list_issues", "list_pulls"}
    stale_query = next(c for c in calls if c["name"] == "list_issues")
    assert stale_query["args"] == {"only": "stale"}


def test_pilot_call_ids_are_unique_across_goals():
    model = StewardPilot()
    messages = [HumanMessage(content=MISSIONS_BY_ID["welcome"]["goal"])]
    first = model._next(messages)
    messages += [first, *[ToolMessage(content="[]", tool_call_id=tc["id"]) for tc in first.tool_calls],
                 HumanMessage(content=MISSIONS_BY_ID["welcome"]["goal"])]
    second = model._next(messages)
    assert {c["name"] for c in first.tool_calls} == {c["name"] for c in second.tool_calls}
    assert {c["id"] for c in first.tool_calls}.isdisjoint({c["id"] for c in second.tool_calls})


def test_followup_ignores_previous_results_but_keeps_current_decisions():
    messages = [HumanMessage(content=MISSIONS_BY_ID["welcome"]["goal"]),
                AIMessage(content="", tool_calls=[{"name": "comment", "args": {"number": 113}, "id": "old"}]),
                ToolMessage(content="Commented on #113.", tool_call_id="old"),
                HumanMessage(content=MISSIONS_BY_ID["welcome"]["goal"]),
                AIMessage(content="", tool_calls=[{"name": "comment", "args": {"number": 114}, "id": "new"}]),
                ToolMessage(content="User rejected this action", tool_call_id="new")]
    ctx = Ctx(messages)
    assert ctx.turns == 1
    assert not ctx.tried("comment", number=113)
    assert ctx.tried("comment", number=114)
    assert not ctx.executed()
    assert len(ctx.rejected()) == 1


def test_followup_accepts_structured_human_message_text():
    goal = MISSIONS_BY_ID["release"]["goal"]
    messages = [HumanMessage(content="first"), HumanMessage(content=[{"type": "text", "text": goal}])]
    assert Ctx(messages).mission == "release"
