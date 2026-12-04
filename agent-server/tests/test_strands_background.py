"""Strands' own background tasks on an agent of the app's own (`background_tasks` on its Agent, as the build sets
it): a call answered at once and the run going on from its result when it ends; a stop that cancels them or keeps
them; a task's end told (`watch`) and a turn with no message (`stream_wake`); one task stopped (`stop_task`); a
session deleted with a task running. The project's tests of them (tests/test_strands.py) go through built agents;
these build the same Agent by hand. On a scripted model."""
from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from strands import Agent as NativeAgent
from strands import tool
from strands.session import FileSessionManager

from invoke_dsl import Agent
from run_types import ToolCall, ToolResult
from scripted_strands import ScriptedModel
from strands_agent import kept_as

SHIPPED = "O-1 shipped on 28 October"
ANSWER = "Your order O-1 shipped on 28 October."
AUDITED = "Audit done: 3 orders, all fine."
STARTED = "I've started the audit; I'll say when it's done."
FOLLOWED = "The audit's done: your 3 orders are all fine."


def call(call_id: str, name: str, given: dict) -> list[dict]:
    return [{"toolUse": {"toolUseId": call_id, "name": name, "input": given}}]


AUDIT = {"Audit my orders.": call("a1", "audit_orders", {}), "Background task dispatched....": [{"text": STARTED}],
         AUDITED: [{"text": FOLLOWED}]}


@tool
def lookup_order(order_id: str) -> str:
    """Where one of the person's orders is."""
    return SHIPPED


@pytest.fixture
def audit():
    """A tool that takes a while: it runs till the test lets it end (`released`); `ran` says how far it got."""
    released, ran = threading.Event(), []

    @tool
    def audit_orders() -> str:
        """Audit the person's orders: it takes a while."""
        ran.append("started")
        released.wait(30)
        ran.append("ended")
        return AUDITED

    yield audit_orders, released, ran
    released.set()


def agent_of(model: ScriptedModel, tools: list[Any], place: Any = None, **tasks: Any) -> Agent:
    """The app's agent: `audit_orders` run by Strands' background tasks (`always`, no other: none left to the model
    to choose), the run waiting for them, as the build sets it; its sessions kept in `place`, if given."""
    background = {"always": ["audit_orders"], "agentic": [], "wait_for_completion": True, **tasks}

    def made(user: str, session: str) -> NativeAgent:
        kept = {"session_manager": FileSessionManager(session_id=kept_as(user, session), storage_dir=str(place))} \
            if place is not None else {}
        return NativeAgent(model=model, tools=tools, callback_handler=None, background_tasks=background, **kept)

    return Agent.from_native("strands", made)


def kinds(pieces: list) -> list:
    return [type(one).__name__ if not isinstance(one, str) else one for one in pieces]


def until(check: Any, seconds: float = 10) -> None:
    ends = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < ends, "never"
        time.sleep(0.02)


def test_a_background_tools_call_is_answered_at_once_and_the_run_goes_on_from_its_result_when_it_ends(audit):
    audit_orders, released, ran = audit
    model = ScriptedModel(AUDIT)
    agent = agent_of(model, [audit_orders, lookup_order])
    threading.Timer(1, released.set).start()  # it ends a while after the agent has gone on
    streamed = agent.session("C-1").stream("Audit my orders.")
    pieces = list(streamed.pieces())
    assert kinds(pieces) == ["ToolCall", "ToolResult", STARTED, "ToolResult", FOLLOWED], pieces
    called, told, done = pieces[0], pieces[1], pieces[3]
    assert called.name == "audit_orders" and told.id == done.id == called.id
    assert told.background and told.status == "success" and "dispatched" in told.content
    assert not done.background and done.status == "success" and done.content == AUDITED
    assert streamed.result.status == "answered" and streamed.result.answer == FOLLOWED, streamed.result
    assert ran == ["started", "ended"]
    offered = [spec.get("inputSchema", {}).get("json", {}).get("properties", {}) for spec in model.sent[0][1]]
    assert not any("_background_execution" in one for one in offered)  # no tool's left to the model to choose


def test_a_background_call_that_fails_has_its_own_result_an_error_with_why():
    @tool
    def audit_orders() -> str:
        """Audit the person's orders: it takes a while."""
        raise RuntimeError("the audit service is down")

    agent = agent_of(ScriptedModel({**AUDIT, "Error: RuntimeError - the audit service is down": [{"text": FOLLOWED}]}),
                     [audit_orders])
    streamed = agent.session("C-1").stream("Audit my orders.")
    pieces = [one for one in streamed.pieces() if not isinstance(one, str)]
    assert streamed.result.status == "answered", streamed.result
    told, done = pieces[1], pieces[2]
    assert told.background and told.id == done.id == "a1" and not done.background, pieces
    assert done.status == "error" and "the audit service is down" in done.content, done


def test_a_tool_not_named_in_background_runs_in_the_run(audit):
    audit_orders, _, _ = audit
    model = ScriptedModel({"Where is O-1?": call("l1", "lookup_order", {"order_id": "O-1"}),
                           SHIPPED: [{"text": ANSWER}]})
    agent = agent_of(model, [audit_orders, lookup_order])
    pieces = list(agent.session("C-1").stream("Where is O-1?").pieces())
    assert pieces == [ToolCall("l1", "lookup_order", {"order_id": "O-1"}), ToolResult("l1", "success", SHIPPED),
                      ANSWER], pieces


def test_a_stop_while_the_run_waits_for_its_tools_stops_it_and_cancels_them(audit, tmp_path):
    """A stop ends the run and its background tasks (Strands' own cancel), not only its wait: the session's next run
    gives the model each task's end, the call's own result, cancelled. A plain function's code runs on."""
    audit_orders, released, ran = audit
    agent = agent_of(ScriptedModel({**AUDIT, "": [{"text": "The audit was cancelled."}], "Hello.": [{"text": "Hi."}]}),
                     [audit_orders], tmp_path)
    session = agent.session("C-1")
    threading.Timer(1, session.stop).start()
    streamed = session.stream("Audit my orders.")
    pieces = list(streamed.pieces())
    assert streamed.result.status == "stopped", streamed.result
    assert [type(one).__name__ for one in pieces if not isinstance(one, str)] == ["ToolCall", "ToolResult"]
    assert pieces[1].background, pieces  # its own result not given in the run stopped
    again = list(session.stream("Hello.").pieces())
    ended = [one for one in again if not isinstance(one, str)]
    assert len(ended) == 1 and ended[0].id == pieces[0].id and not ended[0].background, again
    assert ended[0].status == "error" and ended[0].content == "cancelled", ended
    released.set()
    assert ran[0] == "started"


def test_a_message_sent_now_stops_the_run_its_tasks_kept_and_the_next_run_follows_up_on_them(audit, tmp_path):
    """A stop that keeps the tasks: the run's wait ended, its reply given; its Agent kept here with its task; the
    next run, on the same Agent, waits for the task and follows up on it."""
    audit_orders, released, ran = audit
    agent = agent_of(ScriptedModel({**AUDIT, "Hello.": [{"text": "Hi."}]}), [audit_orders], tmp_path)
    session = agent.session("C-1", "s-1")
    threading.Timer(1, lambda: session.stop(tasks=False)).start()
    first = session.stream("Audit my orders.")
    calls = [one for one in first.pieces() if not isinstance(one, str)]
    assert first.result.status == "answered" and first.result.answer == STARTED, first.result
    assert [type(one).__name__ for one in calls] == ["ToolCall", "ToolResult"] and calls[1].background
    assert agent.background.holds("C-1", "s-1") and agent.background.holding() == 1 and ran == ["started"]
    threading.Timer(1, released.set).start()  # the task ends during the next run
    second = session.stream("Hello.")
    pieces = list(second.pieces())
    done = [one for one in pieces if not isinstance(one, str)]
    assert len(done) == 1 and done[0].id == calls[0].id and done[0].content == AUDITED and not done[0].background
    assert pieces[0] == "Hi." and pieces[-1] == FOLLOWED and second.result.answer == FOLLOWED, pieces
    assert not agent.background.holds("C-1", "s-1") and agent.background.holding() == 0  # none left: let go of


def test_a_tasks_end_with_no_run_in_progress_is_told_and_a_turn_with_no_message_follows_up_on_it(audit, tmp_path):
    audit_orders, released, _ = audit
    agent = agent_of(ScriptedModel(AUDIT), [audit_orders], tmp_path)
    told = []
    agent.background.watch(lambda user, session: told.append((user, session)))
    session = agent.session("C-1", "s-1")
    threading.Timer(1, lambda: session.stop(tasks=False)).start()
    list(session.stream("Audit my orders.").pieces())
    with pytest.raises(LookupError):  # nothing has ended: no turn
        list(session.stream_wake().pieces())
    assert not agent.background.tasks_ended("C-1", "s-1")
    released.set()
    until(lambda: told)
    assert told == [("C-1", "s-1")] and agent.background.tasks_ended("C-1", "s-1")
    woken = session.stream_wake()
    pieces = list(woken.pieces())
    assert [type(one).__name__ for one in pieces if not isinstance(one, str)] == ["ToolResult"], pieces
    assert pieces[0].content == AUDITED and pieces[-1] == FOLLOWED and woken.result.answer == FOLLOWED
    assert not agent.background.holds("C-1", "s-1")


def test_a_tasks_own_stop_cancels_it_the_run_going_on_and_a_cancelled_task_starts_no_turn(audit, tmp_path):
    audit_orders, released, _ = audit
    agent = agent_of(ScriptedModel({**AUDIT, "": [{"text": "The audit was cancelled."}]}), [audit_orders], tmp_path)
    told = []
    agent.background.watch(lambda user, session: told.append(session))
    session = agent.session("C-1", "s-1")
    assert not session.stop_task("a1")  # none running
    threading.Timer(1, lambda: told.append(session.stop_task("a1"))).start()
    streamed = session.stream("Audit my orders.")
    pieces = list(streamed.pieces())
    results = [one for one in pieces if isinstance(one, ToolResult)]
    assert [one.background for one in results] == [True, False] and results[1].content == "cancelled", pieces
    assert results[1].status == "error" and streamed.result.answer == "The audit was cancelled."
    released.set()
    assert told == [True] and not agent.background.tasks_ended("C-1", "s-1")  # stopped: no turn begun


def test_a_session_with_a_task_running_is_deleted_its_task_cancelled_and_isnt_ended_till_it_stops(audit, tmp_path):
    audit_orders, released, _ = audit
    agent = agent_of(ScriptedModel(AUDIT), [audit_orders], tmp_path)
    session = agent.session("C-1", "s-1")
    threading.Timer(1, lambda: session.stop(tasks=False)).start()
    list(session.stream("Audit my orders.").pieces())
    with pytest.raises(LookupError):
        session.end()
    session.delete()
    assert not agent.background.holds("C-1", "s-1")
    released.set()


def test_an_apps_agent_that_doesnt_wait_for_its_tasks_ends_its_run_and_a_tasks_end_starts_a_turn(audit):
    """Strands' `wait_for_completion=False`: the run ends with the agent's reply, its task running on, its Agent
    kept here; the task's end told, and the turn it starts follows up."""
    audit_orders, released, _ = audit
    agent = agent_of(ScriptedModel(AUDIT), [audit_orders], wait_for_completion=False)
    told = []
    agent.background.watch(lambda user, session: told.append(session))
    session = agent.session("C-1", "s-1")
    first = session.stream("Audit my orders.")
    list(first.pieces())
    assert first.result.status == "answered" and first.result.answer == STARTED, first.result
    assert agent.background.holds("C-1", "s-1") and agent.background.holding() == 1 and not told
    released.set()
    until(lambda: told)
    woken = session.stream_wake()
    pieces = list(woken.pieces())
    assert pieces[0].id == "a1" and pieces[0].content == AUDITED and woken.result.answer == FOLLOWED, pieces
    assert not agent.background.holds("C-1", "s-1")


@pytest.mark.xfail(strict=True, reason="the project's shortfall durable+background: Strands' checkpointing and its "
                                       "background tasks together")
def test_a_durable_run_goes_on_while_its_background_tool_runs(audit, tmp_path):
    audit_orders, released, _ = audit
    model = ScriptedModel(AUDIT)
    agent = Agent.from_native("strands", lambda user, session: NativeAgent(
        model=model, tools=[audit_orders], callback_handler=None, checkpointing=True,
        background_tasks={"always": ["audit_orders"], "agentic": [], "wait_for_completion": True},
        session_manager=FileSessionManager(session_id=kept_as(user, session), storage_dir=str(tmp_path))))
    threading.Timer(1, released.set).start()
    said = kinds(list(agent.session("C-1").stream("Audit my orders.").pieces()))
    assert STARTED in said and said.index(STARTED) < said.index(FOLLOWED), said
