"""The native Strands agent (strands_agent.py) invoked through the invoke DSL: an Agent on StrandsInvoker, its
sessions, and its handler (as_function, as_stream). No AgentConfig, no build. On a scripted Strands model
(scripted_strands.py): no provider, no network."""
from __future__ import annotations

import pytest

import strands_agent
from invoke_dsl import Agent, Session
from run_types import NotOffered, ToolCall, ToolResult
from scripted_strands import ScriptedModel
from strands_invoker import StrandsInvoker, StrandsNative


def skill(call: str, name: str) -> dict:
    return {"toolUse": {"toolUseId": call, "name": "skills", "input": {"skill_name": name}}}


MODEL = ScriptedModel({  # each reply, for the last thing the model is sent (a skill's answer: its instructions first)
    "Can I swap order A-1 for a bigger size?": [{"text": "Let me check. "}, skill("s1", "exchanges")],
    "An exchange is free...": [{"toolUse": {"toolUseId": "t1", "name": "order_status", "input": {"order": "A-1"}}}],
    "A-1: delivered 3 days ago": [{"text": "Yes, it's free. Your exchange code is EXC-7."}],
    "Can S-1 be gift-wrapped?": [skill("s2", "gift-wrap")],
    "Gift wrap costs...": [{"toolUse": {"toolUseId": "t2", "name": "stock_level", "input": {"sku": "S-1"}}}],
    "S-1: 4 in stock": [{"text": "Yes, for $3."}],
    "Fail.": RuntimeError("the provider is down"),
})

@pytest.fixture
def shop(tmp_path) -> Agent[StrandsNative]:
    """The native agent, ready: its sessions kept in the test's folder."""
    return Agent.from_native("strands", strands_agent.native(MODEL, tmp_path), id="shop")


def session(shop: Agent[StrandsNative], session_id: str = "s1") -> Session[StrandsNative]:
    return shop.session("C-1", session_id)


def test_a_run_reads_a_skill_calls_a_tool_and_answers(shop):
    talk = session(shop)
    result = talk.run("Can I swap order A-1 for a bigger size?")
    assert result.status == "answered" and "EXC-7" in result.answer
    assert talk.last is result and result.session_id == "s1"
    assert strands_agent.asked_by[-1] == "C-1"  # the tool read the session's user, not anything the model said


def test_a_stream_gives_each_skill_read_and_tool_call_in_order_and_the_result_last(shop):
    stream = session(shop).stream("Can I swap order A-1 for a bigger size?")
    pieces = list(stream.pieces())
    # the tools' activity in order; the text around it as today's gives it (where the first call's text falls is
    # timing's: the call is heard by a hook on the loop's thread, the text queued; to look at after the port)
    activity = [piece for piece in pieces if not isinstance(piece, str)]
    assert [type(piece) for piece in activity] == [ToolCall, ToolResult, ToolCall, ToolResult]
    assert activity[0] == ToolCall("s1", "skills", {"skill_name": "exchanges"})
    assert activity[1].status == "success" and activity[1].content.startswith("An exchange is free")
    assert activity[2] == ToolCall("t1", "order_status", {"order": "A-1"})
    assert [piece for piece in pieces if isinstance(piece, str)] == ["Let me check. ",
                                                                     "Yes, it's free. Your exchange code is EXC-7."]
    assert stream.result is not None and stream.result.status == "answered"


def test_the_skills_catalog_is_in_the_prompt_their_instructions_only_once_read(shop):
    session(shop).run("Can S-1 be gift-wrapped?")
    prompt = MODEL.sent[-1][2]
    assert "exchanges" in prompt and "gift-wrap" in prompt  # the catalog: names and descriptions
    assert "for items in stock only" not in prompt  # the instructions come from the skills tool


def test_a_framework_failure_is_a_failed_result(shop):
    result = session(shop).run("Fail.")
    assert result.status == "failed" and "the provider is down" in result.error


def test_stop_with_no_run_in_progress_and_resume_with_nothing_waiting(shop):
    assert session(shop).stop() is False
    assert session(shop).stop(tasks=False) is False  # Strands has background tasks: a stop that keeps them
    with pytest.raises(LookupError):
        session(shop).resume(approve=["c1"])  # no run waits in the session


def test_a_session_is_a_persons_and_its_id_is_checked(shop):
    assert len(shop.session("C-1").id) == 32  # none given: a new conversation, its id made
    for user, given in (("", "s1"), ("C-1", "a b"), ("C-1", "x" * 129)):
        with pytest.raises(ValueError):
            shop.session(user, given)


def test_the_agent_says_what_it_offers_as_todays(shop):
    assert shop.engine == "strands"
    assert shop.supports == {"stream", "stop", "end", "delete", "approve", "approve.edit", "durable"}
    assert shop.background is shop.runner  # its background tasks: the server's to watch
    with pytest.raises(NotOffered):
        shop.as_app()  # Strands has no server of its own


def test_the_handler_answers_json_and_streams_json_pieces(shop):
    answered = shop.as_function()({"user_id": "C-1", "message": "Can S-1 be gift-wrapped?"})
    assert answered["status"] == "answered" and answered["answer"] == "Yes, for $3."
    event = {"user_id": "C-1", "session_id": "s2", "message": "Can S-1 be gift-wrapped?"}
    pieces = list(shop.as_stream()(event))
    assert [next(iter(piece)) for piece in pieces] == ["tool_call", "tool_result", "tool_call", "tool_result", "text",
                                                       "result"]
    assert [piece["tool_call"]["name"] for piece in pieces if "tool_call" in piece] == ["skills", "stock_level"]
    assert pieces[-1]["result"]["session_id"] == "s2"


def test_the_handler_refuses_a_malformed_event(shop):
    handle = shop.as_function()
    for event in ({"message": "Hi"}, {"user_id": "C-1"}, {"user_id": "C-1", "session_id": "a b", "message": "Hi"}):
        with pytest.raises(ValueError):
            handle(event)


def test_the_handler_stops_by_event(shop):
    assert shop.as_function()({"user_id": "C-1", "session_id": "s1", "stop": True}) == {"stopped": False}


def test_from_native_takes_the_native_agent_raw_or_already_wrapped(shop, tmp_path):
    wrapped = StrandsNative("wrapped", strands_agent.native(MODEL, tmp_path), limits={"turns": 5})
    with Agent.from_native("strands", wrapped, runner=StrandsInvoker()) as agent:  # used as it is
        assert agent.engine == "strands" and agent.supports == shop.supports
        assert agent.session("C-1").run("Can S-1 be gift-wrapped?").answer == "Yes, for $3."
    with pytest.raises(TypeError):
        Agent.from_native("strands", wrapped, limits={"turns": 2})  # settings twice
    with pytest.raises(NotImplementedError):
        Agent.from_native("crewai", object())  # not ported yet
