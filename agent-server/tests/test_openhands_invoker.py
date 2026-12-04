"""The native OpenHands agent (openhands_agent.py) invoked through the invoke DSL: Agent.from_native and its sessions.
No AgentConfig, no build. On a scripted OpenHands LLM (scripted_openhands.py): no provider, no network."""
from __future__ import annotations

import pytest
from openhands.sdk import Agent as NativeAgent

import openhands_agent
from invoke_dsl import Agent, Session
from openhands_invoker import OpenHandsInvoker, OpenHandsNative
from run_types import NotOffered, ToolCall, ToolResult
from scripted_openhands import ScriptedLLM, assistant, tool_call


def skill(call: str, name: str) -> object:
    return tool_call(call, "invoke_skill", {"name": name})


LLM = ScriptedLLM(replies={  # each reply, for the last thing the model is sent (a skill's: its instructions first)
    "Can I swap order A-1 for a bigger size?": assistant("Let me check. ", skill("s1", "exchanges")),
    "An exchange is free...": assistant("", tool_call("t1", "order_status", {"order": "A-1"})),
    "A-1: delivered 3 days ago": "Yes, it's free. Your exchange code is EXC-7.",
    "Can S-1 be gift-wrapped?": assistant("", skill("s2", "gift-wrap")),
    "Gift wrap costs...": assistant("", tool_call("t2", "stock_level", {"sku": "S-1"})),
    "S-1: 4 in stock": "Yes, for $3.",
    "Fail.": RuntimeError("the provider is down"),
})


@pytest.fixture
def shop(tmp_path) -> Agent[OpenHandsNative]:
    with Agent.from_native("openhands", openhands_agent.native(LLM, tmp_path), id="shop",
                           ended=openhands_agent.closed) as agent:
        yield agent


def session(agent: Agent[OpenHandsNative], session_id: str = "s1") -> Session[OpenHandsNative]:
    return agent.session("C-1", session_id)


def test_a_run_reads_a_skill_calls_a_tool_and_answers(shop):
    talk = session(shop)
    result = talk.run("Can I swap order A-1 for a bigger size?")
    assert result.status == "answered" and "EXC-7" in result.answer, result
    assert talk.last is result and result.session_id == "s1"
    assert openhands_agent.asked_by[-1] == "C-1"  # the tool read the session's user, not anything the model said


def test_a_stream_gives_each_skill_read_and_tool_call_in_order_and_the_result_last(shop):
    stream = session(shop).stream("Can I swap order A-1 for a bigger size?")
    pieces = list(stream.pieces())
    activity = [piece for piece in pieces if not isinstance(piece, str)]
    assert [type(piece) for piece in activity] == [ToolCall, ToolResult, ToolCall, ToolResult], pieces
    assert activity[0] == ToolCall("s1", "invoke_skill", {"name": "exchanges"})
    assert activity[1].status == "success" and activity[1].content.startswith("An exchange is free")
    assert activity[2] == ToolCall("t1", "order_status", {"order": "A-1"})
    assert [piece for piece in pieces if isinstance(piece, str)] == ["Let me check. ",
                                                                     "Yes, it's free. Your exchange code is EXC-7."]
    assert stream.result is not None and stream.result.status == "answered"


def test_the_skills_catalog_is_in_the_prompt_their_instructions_only_once_read(shop):
    session(shop).run("Can S-1 be gift-wrapped?")
    prompt = "".join(getattr(part, "text", "") for part in LLM.sent[-1][0][0].content)  # its system message
    assert "exchanges" in prompt and "gift-wrap" in prompt  # the catalog: names and descriptions
    assert "for items in stock only" not in prompt  # the instructions come from invoke_skill


def test_a_framework_failure_is_a_failed_result(shop):
    result = session(shop).run("Fail.")
    assert result.status == "failed" and "the provider is down" in result.error, result


def test_stop_with_no_run_in_progress_and_resume_with_nothing_waiting(shop):
    assert session(shop).stop() is False
    with pytest.raises(NotOffered):
        session(shop).stop(tasks=False)  # OpenHands has no background tasks to keep
    with pytest.raises(LookupError):
        session(shop).resume(approve=["c1"])  # no run waits in the session


def test_what_it_offers_is_todays_end_and_delete_only_with_the_apps_released(shop, tmp_path):
    assert shop.engine == "openhands" and shop.supports == {"stream", "stop", "approve", "durable"}
    assert shop.background is None
    released = Agent.from_native("openhands", openhands_agent.native(LLM, tmp_path), released=lambda *_: True)
    assert released.supports == {"stream", "stop", "approve", "durable", "end", "delete"}


def test_from_native_takes_the_native_agent_raw_or_already_wrapped(tmp_path):
    wrapped = OpenHandsNative("wrapped", openhands_agent.native(LLM, tmp_path), ended=openhands_agent.closed)
    with Agent.from_native("openhands", wrapped, runner=OpenHandsInvoker()) as agent:  # used as it is
        assert agent.session("C-1").run("Can S-1 be gift-wrapped?").answer == "Yes, for $3."
    with pytest.raises(TypeError, match="every session's"):
        Agent.from_native("openhands", NativeAgent(llm=ScriptedLLM(), tools=[]))  # an Agent alone
