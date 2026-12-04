"""The project's native Strands tests (tests/test_invoke.py), ported: an agent of the app's own, through
Agent.from_native and its sessions. Where today's go through the handler (as_function, as_stream), these call the
session it calls (run, stream, stream_resume). Sessions kept by Strands' own FileSessionManager in a folder, where
today's used the platform's (agent_platform.strands.sessions). On a scripted model: no network."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from strands import Agent as NativeAgent
from strands import ToolContext, tool
from strands.hooks import BeforeToolCallEvent
from strands.session import FileSessionManager

from invoke_dsl import Agent
from run_types import Decision, ToolCall, ToolOutput, ToolResult
from scripted_strands import ScriptedModel
from strands_agent import kept_as

ASKED, LOOKED = "Where is my order O-1?", "Order O-1 of customer ann: shipped on 28 October, in the parcel P-7."


def kept(place: Any, user: str, session: str) -> FileSessionManager:
    """The session's conversation, kept in a folder: what another process goes on from."""
    return FileSessionManager(session_id=kept_as(user, session), storage_dir=str(place))


@tool(context=True)
def lookup_order(order_id: str, tool_context: ToolContext) -> str:
    """Where an order is."""
    return f"Order {order_id} of customer {tool_context.invocation_state['user']}: shipped on 28 October, in the " \
           "parcel P-7."


def assistant(model: Any, place: Any) -> Any:
    def agents(user: str, session: str) -> NativeAgent:
        return NativeAgent(model=model, tools=[lookup_order], callback_handler=None,
                           session_manager=kept(place, user, session))
    return agents


def test_strands_own_agent_is_invoked_its_person_passed_in_its_session_kept(tmp_path):
    model = ScriptedModel({
        ASKED: [{"toolUse": {"toolUseId": "t1", "name": "lookup_order", "input": {"order_id": "O-1"}}}],
        LOOKED: [{"text": "It shipped on 28 October."}],
        "And which parcel?": [{"text": "The parcel P-7."}]})
    agent = Agent.from_native("strands", assistant(model, tmp_path))
    assert agent.engine == "strands"
    said = agent.session("ann", "s-1").run(ASKED)
    assert (said.status, said.answer) == ("answered", "It shipped on 28 October.")  # its tool had ann, the run's
    again = agent.session("ann", "s-1").run("And which parcel?")
    assert (again.status, again.answer) == ("answered", "The parcel P-7.")
    assert any(block.get("text") == ASKED for message in model.sent[-1][0] for block in message["content"])
    with pytest.raises(LookupError, match="no run waits"):
        agent.session("bob", "s-1").resume(approve=["t1"])  # the same session id, another person's: nothing


@tool(context=True)
def refund(order_id: str, tool_context: ToolContext) -> str:
    """Refund an order."""
    return f"Refunded {order_id} for {tool_context.invocation_state['user']}."


def asking(event: BeforeToolCallEvent) -> None:
    """The app's own hook: a refund waits for a person, by Strands' interrupt; runs only if approved."""
    if event.tool_use["name"] == "refund":
        said = event.interrupt("refund", reason={"name": "refund", "arguments": dict(event.tool_use["input"])})
        if said != "approved":
            event.cancel_tool = str(said)


def refunding(model: Any, place: Any) -> Any:
    def agents(user: str, session: str) -> NativeAgent:
        made = NativeAgent(model=model, tools=[refund], callback_handler=None,
                           session_manager=kept(place, user, session))
        made.hooks.add_callback(BeforeToolCallEvent, asking)
        return made
    return agents


def test_its_own_interrupt_waits_for_a_person_and_any_process_goes_on_with_what_they_decided(tmp_path):
    model = ScriptedModel({
        "Refund O-1.": [{"toolUse": {"toolUseId": "t1", "name": "refund", "input": {"order_id": "O-1"}}}],
        "Refunded O-1 for ann.": [{"text": "Done: refunded."}]})
    first = Agent.from_native("strands", refunding(model, tmp_path))
    waits = first.session("ann", "s-1").run("Refund O-1.")
    assert waits.status == "waiting" and [(one.name, one.arguments) for one in waits.pending] == [
        ("refund", {"order_id": "O-1"})]
    other = Agent.from_native("strands", refunding(model, tmp_path))  # another worker's
    done = other.session("ann", "s-1").resume(approve=waits.pending)
    assert (done.status, done.answer) == ("answered", "Done: refunded.")


def test_an_agent_alone_isnt_what_strands_invokes_its_agent_being_one_conversation():
    with pytest.raises(TypeError, match="one conversation"):
        Agent.from_native("strands", NativeAgent(model=ScriptedModel({}), callback_handler=None))


def test_a_stream_gives_each_tool_call_as_the_model_makes_it_then_its_result_then_the_text(tmp_path):
    model = ScriptedModel({
        ASKED: [{"toolUse": {"toolUseId": "t1", "name": "lookup_order", "input": {"order_id": "O-1"}}}],
        LOOKED: [{"text": "It shipped on 28 October."}]})
    agent = Agent.from_native("strands", assistant(model, tmp_path))
    stream = agent.session("ann", "s-1").stream(ASKED)
    said = list(stream.pieces())
    assert said == [ToolCall("t1", "lookup_order", {"order_id": "O-1"}), ToolResult("t1", "success", LOOKED),
                    "It shipped on 28 October."], said
    assert stream.result is not None and stream.result.status == "answered"
    assert list(agent.session("ann", "s-2").stream(ASKED)) == ["It shipped on 28 October."]  # its text alone


def test_a_call_that_waits_is_streamed_first_and_its_result_comes_when_it_is_decided(tmp_path):
    model = ScriptedModel({
        "Refund O-1.": [{"toolUse": {"toolUseId": "t1", "name": "refund", "input": {"order_id": "O-1"}}}],
        "Refunded O-1 for ann.": [{"text": "Done: refunded."}],
        "Refund O-2.": [{"toolUse": {"toolUseId": "t2", "name": "refund", "input": {"order_id": "O-2"}}}],
        "Too much": [{"text": "Not refunded."}]})
    agent = Agent.from_native("strands", refunding(model, tmp_path))
    stream = agent.session("ann", "s-1").stream("Refund O-1.")
    waits = list(stream.pieces())
    assert waits[0] == ToolCall("t1", "refund", {"order_id": "O-1"})
    assert stream.result.status == "waiting" and not any(isinstance(one, ToolResult) for one in waits)
    asked = stream.result.pending[0].id  # Strands' interrupt's, not the call's
    resumed = agent.session("ann", "s-1").stream_resume(approve=[asked])
    done = list(resumed.pieces())
    assert done[0] == ToolResult("t1", "success", "Refunded O-1 for ann.")
    assert resumed.result.answer == "Done: refunded."
    waiting = agent.session("ann", "s-2").stream("Refund O-2.")
    list(waiting.pieces())
    denied = agent.session("ann", "s-2").stream_resume(
        decisions={waiting.result.pending[0].id: Decision(False, why="Too much")})
    first = next(iter(denied.pieces()))
    assert isinstance(first, ToolResult) and first.id == "t2" and first.status == "error", first


@tool
async def counting(upto: int):
    """Count, saying each number as it goes."""
    for number in range(1, upto + 1):
        yield f"{number} "
    yield f"Counted to {upto}."


def test_what_a_tool_gives_as_it_runs_is_streamed_before_its_result(tmp_path):
    model = ScriptedModel({
        "Count to 3.": [{"toolUse": {"toolUseId": "t1", "name": "counting", "input": {"upto": 3}}}],
        "Counted to 3.": [{"text": "Done."}]})
    agent = Agent.from_native("strands", lambda user, session: NativeAgent(
        model=model, tools=[counting], callback_handler=None, session_manager=kept(tmp_path, user, session)))
    said = list(agent.session("ann").stream("Count to 3.").pieces())
    assert [one.data for one in said if isinstance(one, ToolOutput)] == [
        "1 ", "2 ", "3 ", "Counted to 3."]  # Strands streams each yield, its last (the result) too
    assert next(one for one in said if isinstance(one, ToolResult)).content == "Counted to 3."


class Kept:
    """A memory store of the person's, kept here: what a run said, given to it by Strands' extraction a moment after
    (`add_messages`, its own extraction: no model's call), as a store across the network takes a while."""
    name, description, writable = "kept", "What the person said.", True

    def __init__(self) -> None:
        from strands.memory import ExtractionConfig, InvocationTrigger
        self.extraction = ExtractionConfig(trigger=InvocationTrigger())
        self.saved: list[Any] = []

    async def search(self, query: str, options: Any = None) -> list[Any]:
        return []

    async def add_messages(self, messages: list[Any], context: Any = None) -> None:
        await asyncio.sleep(0.05)
        self.saved += messages


def test_what_a_streamed_run_leaves_its_memory_to_save_is_saved_before_the_stream_ends(tmp_path):
    from strands.memory import MemoryManager
    store = Kept()
    agent = Agent.from_native("strands", lambda user, session: NativeAgent(
        model=ScriptedModel({"I like green tea.": [{"text": "Noted."}]}), callback_handler=None,
        memory_manager=MemoryManager(stores=[store]), session_manager=kept(tmp_path, user, session)))
    stream = agent.session("ann").stream("I like green tea.")
    list(stream.pieces())
    assert stream.result.status == "answered", stream.result
    assert "green tea" in str(store.saved), store.saved  # saved, not cancelled as the stream's loop ended
