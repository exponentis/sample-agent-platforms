"""The invoker's features on agents of the app's own, written in Strands' own code as an app would (no AgentConfig,
no build): limits, a goal's checks, a stop mid-run, approvals with edited arguments or denied, a message while a run
waits, the answer as data, `began` and `ended`, a platform's sandboxes on `end` and `delete`, one loop for every run.
The project tests these through built agents (tests/test_strands.py, test_stop.py, test_conformance.py); here, what
the build would make is made by hand. Sessions kept by Strands' own FileSessionManager. On a scripted model."""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from pydantic import BaseModel
from strands import Agent as NativeAgent
from strands import tool
from strands.hooks import BeforeToolCallEvent
from strands.session import FileSessionManager
from strands.vended_plugins.goal import GoalLoop

from invoke_dsl import Agent
from run_types import Decision, RunWaits, ToolResult
from scripted_strands import ScriptedModel
from strands_agent import kept_as
from strands_invoker import StrandsInvoker

ASKED = "Where is my order O-1?"
SHIPPED = "O-1 shipped on 28 October"
ANSWER = "Your order O-1 shipped on 28 October."
DONE: list[str] = []
USAGE = {"inputTokens": 100, "outputTokens": 20, "totalTokens": 120}  # each call


@pytest.fixture(autouse=True)
def nothing_done():
    DONE.clear()


def kept(place: Any, user: str, session: str) -> FileSessionManager:
    return FileSessionManager(session_id=kept_as(user, session), storage_dir=str(place))


@tool
def lookup_order(order_id: str) -> str:
    """Where one of the person's orders is."""
    DONE.append(order_id)
    return SHIPPED


@tool
def notify(news: str) -> str:
    """Tell the person their order's news."""
    DONE.append("notified")
    return "Notified."


def call(call_id: str, name: str, given: dict) -> list[dict]:
    return [{"toolUse": {"toolUseId": call_id, "name": name, "input": given}}]


def agents(model: Any, place: Any, tools: list[Any], **more: Any) -> Any:
    """The app's: each session's Agent, on `model`, kept in `place`; `more`, Strands' own options."""
    def made(user: str, session: str) -> NativeAgent:
        return NativeAgent(model=model, tools=tools, callback_handler=None, session_manager=kept(place, user, session),
                           **more)
    return made


STEPS = {ASKED: call("d1", "lookup_order", {"order_id": "O-1"}), SHIPPED: call("d2", "notify", {"news": SHIPPED}),
         "Notified.": [{"text": ANSWER}]}


@pytest.mark.parametrize("limits", [{"turns": 2}, {"total_tokens": 200}])  # 120 tokens a step
def test_a_runs_limits_stop_it(limits, tmp_path):
    model = ScriptedModel(STEPS, usage=USAGE)
    agent = Agent.from_native("strands", agents(model, tmp_path, [lookup_order, notify]), limits=limits)
    result = agent.session("C-1").run(ASKED)
    assert result.status == "limit" and result.error.startswith("limit_"), result


def test_without_limits_the_same_run_answers(tmp_path):
    model = ScriptedModel(STEPS, usage=USAGE)
    result = Agent.from_native("strands", agents(model, tmp_path, [lookup_order, notify])).session("C-1").run(ASKED)
    assert (result.status, result.answer, DONE) == ("answered", ANSWER, ["O-1", "notified"]), result
    assert (result.usage.input_tokens, result.usage.output_tokens) == (300, 60)  # its three calls


@pytest.mark.xfail(strict=True, reason="the project's shortfall durable+limits: a durable run's checkpoints end a "
                                       "call at each step, and Strands counts its limits by a call")
@pytest.mark.parametrize("limits", [{"turns": 2}, {"total_tokens": 200}])
def test_a_durable_runs_limits_stop_it(limits, tmp_path):
    model = ScriptedModel(STEPS, usage=USAGE)
    agent = Agent.from_native("strands", agents(model, tmp_path, [lookup_order, notify], checkpointing=True),
                              limits=limits)
    assert agent.session("C-1").run(ASKED).status == "limit"


def shipped(response: Any, agent: Any = None, **_: Any) -> dict[str, Any]:
    """The app's check of an answer: it says whether the order shipped."""
    text = "".join(block.get("text", "") for block in response.get("content", []))
    return {"passed": True} if "shipped" in text else {"passed": False, "feedback": "Say whether it shipped."}


RETRY = "Your previous attempt did not satisfy the goal...."  # GoalLoop's own retry message, its feedback in it


def test_a_goals_check_has_the_agent_try_again_and_answers_once_it_passes(tmp_path):
    goal = GoalLoop(shipped, max_attempts=3)  # Strands' own: the app's plugin, and the invoker's to read
    model = ScriptedModel({ASKED: [{"text": "On its way."}], RETRY: [{"text": "It shipped."}]})
    agent = Agent.from_native("strands", agents(model, tmp_path, [], plugins=[goal]), goal=goal)
    result = agent.session("C-1").run(ASKED)
    assert (result.status, result.answer) == ("answered", "It shipped."), result
    assert "Say whether it shipped." in str(model.sent[-1][0][-1])  # why, told the model


def test_a_goals_check_refusing_every_try_fails_the_run_with_why(tmp_path):
    goal = GoalLoop(shipped, max_attempts=3)
    model = ScriptedModel({ASKED: [{"text": "Lost."}], RETRY: [{"text": "Still lost."}]})
    agent = Agent.from_native("strands", agents(model, tmp_path, [], plugins=[goal]), goal=goal)
    result = agent.session("C-1").run(ASKED)
    assert (result.status, result.error) == ("failed", "checks: max_attempts: Say whether it shipped."), result
    assert len(model.sent) == 3


@pytest.mark.xfail(strict=True, reason="the project's shortfall durable+checks: its GoalLoop judges each paused step "
                                       "as if it were the answer")
def test_a_durable_run_with_a_goal_answers_once_its_steps_are_done(tmp_path):
    goal = GoalLoop(shipped, max_attempts=3)
    model = ScriptedModel({ASKED: call("d1", "lookup_order", {"order_id": "O-1"}), SHIPPED: [{"text": ANSWER}]})
    agent = Agent.from_native("strands", agents(model, tmp_path, [lookup_order], plugins=[goal], checkpointing=True),
                              goal=goal)
    result = agent.session("C-1").run(ASKED)
    assert (result.status, result.answer, DONE) == ("answered", ANSWER, ["O-1"]), result


STARTED, RELEASED = threading.Event(), threading.Event()


@tool
def wait_for_scan(parcel_id: str) -> str:
    """Wait till a parcel is scanned."""
    STARTED.set()
    RELEASED.wait(10)
    return "P-1 was scanned"


SCAN = {"Wait for P-1's scan.": call("w1", "wait_for_scan", {"parcel_id": "P-1"}),
        "P-1 was scanned": RuntimeError("the model was asked again after the stop"),
        "Hello again.": [{"text": "Hello."}]}


def started(work: Any) -> tuple[threading.Thread, list]:
    """`work` in a thread of its own, as a request would be; what it gave, once done."""
    gave: list = []
    thread = threading.Thread(target=lambda: gave.append(work()), daemon=True)
    STARTED.clear()
    RELEASED.clear()
    thread.start()
    assert STARTED.wait(30), "the tool was never called"
    return thread, gave


def stopped(agent: Agent, user: str, session_id: str) -> None:
    """The run stopped from another request (another session object), not waited for; the tool let go after."""
    threading.Timer(1, RELEASED.set).start()
    began = time.monotonic()
    assert agent.session(user, session_id).stop()
    assert time.monotonic() - began < 0.5, "the stop waited for the run"


def test_a_run_is_stopped_from_another_request_and_its_session_goes_on(tmp_path):
    agent = Agent.from_native("strands", agents(ScriptedModel(SCAN), tmp_path, [wait_for_scan]))
    session = agent.session("C-1", "s-1")
    thread, gave = started(lambda: session.run("Wait for P-1's scan."))
    stopped(agent, "C-1", "s-1")
    thread.join(30)
    assert gave and gave[0].status == "stopped", gave
    assert not agent.session("C-1", "s-1").stop()  # over: nothing to stop
    assert session.run("Hello again.").answer == "Hello."  # what Strands kept doesn't break the next run


def test_a_streamed_run_is_stopped_the_same(tmp_path):
    agent = Agent.from_native("strands", agents(ScriptedModel(SCAN), tmp_path, [wait_for_scan]))
    session = agent.session("C-1", "s-2")
    stream = session.stream("Wait for P-1's scan.")
    thread, gave = started(lambda: list(stream.pieces()))
    stopped(agent, "C-1", "s-2")
    thread.join(30)
    assert gave and stream.result is not None and stream.result.status == "stopped", stream.result
    assert session.run("Hello again.").answer == "Hello."


def test_end_or_delete_while_a_run_is_in_progress_is_refused(tmp_path):
    agent = Agent.from_native("strands", agents(ScriptedModel(SCAN), tmp_path, [wait_for_scan]))
    session = agent.session("C-1", "s-3")
    thread, gave = started(lambda: session.run("Wait for P-1's scan."))
    for called in (session.end, session.delete):
        with pytest.raises(LookupError, match="in progress"):
            called()
    stopped(agent, "C-1", "s-3")
    thread.join(30)
    assert gave and gave[0].status == "stopped", gave


@tool
def refund(order_id: str) -> str:
    """Refund an order."""
    DONE.append(f"refund {order_id}")
    return f"Refunded {order_id}."


def asking(event: BeforeToolCallEvent) -> None:
    """The app's own hook, as the build's: a refund waits for a person (Strands' interrupt); approved, it runs, with
    the arguments the person gave, if they gave any; else it's cancelled with what they said."""
    if event.tool_use["name"] != "refund":
        return
    said = event.interrupt("approval", reason={"name": "refund", "arguments": dict(event.tool_use["input"])})
    if isinstance(said, dict) and said.get("approved"):
        event.tool_use["input"] = dict(said["arguments"])
    elif said != "approved":
        event.cancel_tool = str(said)


def refunding(model: Any, place: Any) -> Any:
    def made(user: str, session: str) -> NativeAgent:
        native = agents(model, place, [refund, lookup_order])(user, session)
        native.hooks.add_callback(BeforeToolCallEvent, asking)
        return native
    return made


REFUNDS = {"Refund O-1.": call("t1", "refund", {"order_id": "O-1"}),
           "Refunded O-1.": [{"text": "Done: refunded O-1."}], "Refunded O-2.": [{"text": "Done: refunded O-2."}],
           "Too much.": [{"text": "Not refunded: too much."}],
           "No one decided on it.": [{"text": "Not refunded: no one decided."}]}


def test_an_approval_with_arguments_of_the_persons_own_runs_the_call_with_them(tmp_path):
    agent = Agent.from_native("strands", refunding(ScriptedModel(REFUNDS), tmp_path))
    assert "approve.edit" in agent.supports
    session = agent.session("C-1")
    waits = session.run("Refund O-1.")
    assert waits.status == "waiting" and dict(waits.pending[0].arguments) == {"order_id": "O-1"}, waits
    done = session.resume(decisions={waits.pending[0].id: Decision(True, {"order_id": "O-2"})})
    assert (done.status, done.answer, DONE) == ("answered", "Done: refunded O-2.", ["refund O-2"]), done


@pytest.mark.parametrize(("decided", "answer"), [
    ({"why": "Too much."}, "Not refunded: too much."),
    ({}, "Not refunded: no one decided.")])  # no decision on it: denied
def test_a_call_denied_isnt_made_and_the_model_is_told_why(decided, answer, tmp_path):
    agent = Agent.from_native("strands", refunding(ScriptedModel(REFUNDS), tmp_path))
    session = agent.session("C-1")
    waits = session.run("Refund O-1.")
    asked = waits.pending[0].id
    done = session.resume(decisions={asked: Decision(False, **decided)} if decided else {})
    assert (done.status, done.answer, DONE) == ("answered", answer, []), done


def test_a_message_while_a_run_waits_is_refused_and_the_run_still_waits(tmp_path):
    agent = Agent.from_native("strands", refunding(ScriptedModel(REFUNDS), tmp_path))
    session = agent.session("C-1")
    waits = session.run("Refund O-1.")
    with pytest.raises(RunWaits):
        session.run("Hello?")
    with pytest.raises(RunWaits):
        list(agent.session("C-1", session.id).stream("Hello?").pieces())
    assert session.resume(approve=waits.pending).answer == "Done: refunded O-1."


class Where(BaseModel):
    """Where an order is."""
    order_id: str
    shipped: bool


def test_the_answer_as_data_is_strands_own_structured_output(tmp_path):
    model = ScriptedModel({ASKED: call("d1", "lookup_order", {"order_id": "O-1"}),
                           SHIPPED: call("f1", "Where", {"order_id": "O-1", "shipped": True})})
    agent = Agent.from_native("strands", agents(model, tmp_path, [lookup_order], structured_output_model=Where))
    result = agent.session("C-1").run(ASKED)
    assert (result.status, result.data) == ("answered", {"order_id": "O-1", "shipped": True}), result


def test_began_and_ended_are_told_each_run_and_an_ended_failing_fails_it(tmp_path):
    heard: list[Any] = []
    model = ScriptedModel({"Hello.": [{"text": "Hi."}]})
    agent = Agent.from_native("strands", agents(model, tmp_path, []), began=lambda native: heard.append("began"),
                              ended=lambda native, result: heard.append(result.status))
    assert agent.session("C-1").run("Hello.").answer == "Hi."
    assert heard == ["began", "answered"]

    def failing(native: Any, result: Any) -> None:
        raise OSError("the sandbox wasn't kept")

    failed = Agent.from_native("strands", agents(model, tmp_path, []), ended=failing).session("C-1").run("Hello.")
    assert failed.status == "failed" and failed.error == "OSError: the sandbox wasn't kept", failed


class Sandboxes:
    """A platform's sandboxes, faked: what the invoker asks of them, heard."""

    def __init__(self) -> None:
        self.heard: list[Any] = []

    def began(self, agent: Any) -> None:
        self.heard.append("began")

    def ran(self, agent: Any) -> bool:
        self.heard.append("ran")
        return True

    async def released(self, agent: Any, deleting: bool = False) -> bool:
        self.heard.append(("released", deleting))
        return True


def test_end_releases_the_sessions_sandbox_its_conversation_kept_and_delete_deletes_it(tmp_path):
    boxes = Sandboxes()
    model = ScriptedModel({"Hello.": [{"text": "Hi."}], "Again.": [{"text": "Hi again."}]})
    agent = Agent.from_native("strands", agents(model, tmp_path, []), runner=StrandsInvoker(boxes))
    session = agent.session("C-1", "s-1")
    assert session.run("Hello.").answer == "Hi."
    assert boxes.heard == ["began", "ran"]
    assert session.end() is True and boxes.heard[-1] == ("released", False)
    assert session.run("Again.").answer == "Hi again."
    assert any(block.get("text") == "Hello." for message in model.sent[-1][0] for block in message["content"])
    folder = tmp_path / f"session_{kept_as('C-1', 's-1')}"
    assert folder.exists()
    assert session.delete() is True and boxes.heard[-1] == ("released", True)
    assert not folder.exists()  # Strands' own delete_session


def test_with_no_platforms_sandboxes_end_and_delete_had_none(tmp_path):
    model = ScriptedModel({"Hello.": [{"text": "Hi."}]})
    session = Agent.from_native("strands", agents(model, tmp_path, [])).session("C-1", "s-1")
    session.run("Hello.")
    assert session.end() is False and session.delete() is False
    assert not (tmp_path / f"session_{kept_as('C-1', 's-1')}").exists()


def test_its_runs_streamed_or_not_are_on_one_loop_kept_for_the_process(tmp_path):
    """A model's async client keeps its connections on the loop that opened them: every run, streamed or not, on
    one loop the invoker keeps, open after the run."""
    model = ScriptedModel({"Hello.": [{"text": "Hi."}]})
    loops, streamed = [], model.stream

    async def stream(*args: Any, **named: Any) -> Any:
        loops.append(asyncio.get_running_loop())
        async for one in streamed(*args, **named):
            yield one

    model.stream = stream  # type: ignore[method-assign]
    session = Agent.from_native("strands", agents(model, tmp_path, [])).session("C-1")
    assert session.run("Hello.").answer == "Hi."
    assert "".join(session.stream("Hello.")) == "Hi."
    assert session.run("Hello.").answer == "Hi."
    assert len(loops) == 3 and len({id(one) for one in loops}) == 1 and not loops[0].is_closed(), loops


def test_a_stream_resumed_gives_the_calls_result_then_the_text(tmp_path):
    agent = Agent.from_native("strands", refunding(ScriptedModel(REFUNDS), tmp_path))
    waits = agent.session("C-1", "s-1").run("Refund O-1.")
    resumed = agent.session("C-1", "s-1").stream_resume(approve=waits.pending)
    pieces = list(resumed.pieces())
    assert pieces == [ToolResult("t1", "success", "Refunded O-1."), "Done: refunded O-1."], pieces
