"""Invocations (src/invocations.py): how an event calls the DSL. Each kind of event, the call it makes (on a fake
runner, which records it) and what comes back, each checked against spec/openapi.json: the event, its answer, a
stream's pieces. What a framework does with the call is its own tests'. No framework: runs in every environment."""
from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from fake_runner import FakeRunner, Plain, agent_of
from invocations import as_function, as_stream
from openapi_spec import check, check_event
from run_types import (Conflict, Decision, NotOffered, Pending, Result, SessionState, ToolCall, ToolOutput, ToolResult,
                       Usage)

WAITING = Result("waiting", pending=(Pending("c1", "refund", {"order_id": "O-1"}),), usage=Usage(100, 20, 0.01),
                 run_id="r-1")


def asked(event: dict, runner: FakeRunner | None = None) -> tuple[dict, FakeRunner]:
    """The event (valid by the spec), answered as a function: its answer, and the runner's record."""
    check_event("event", event)
    runner = runner or FakeRunner()
    return as_function(agent_of(runner))(event), runner


def test_a_message_is_a_run_in_a_new_session_or_the_one_named():
    said, runner = asked({"user_id": "ann", "message": "Hi."})
    (name, user, session, message), = runner.calls
    assert (name, user, message) == ("run", "ann", "Hi.") and len(session) == 32  # a new session's id, made
    assert said["session_id"] == session
    check("result", said)
    said, runner = asked({"user_id": "ann", "session_id": "s-1", "message": "Hi."})
    assert runner.calls == [("run", "ann", "s-1", "Hi.")] and said["session_id"] == "s-1"


def test_a_result_that_waits_is_said_with_its_pending_calls_and_usage():
    said, _ = asked({"user_id": "ann", "session_id": "s-1", "message": "Refund O-1."}, FakeRunner(WAITING))
    check("result", said)
    assert said["status"] == "waiting" and said["pending"] == [
        {"id": "c1", "name": "refund", "arguments": {"order_id": "O-1"}}]
    assert said["usage"] == {"input_tokens": 100, "output_tokens": 20, "cost": 0.01} and "native" not in said


def test_decisions_go_as_resume_takes_them_by_call_id():
    _, runner = asked({"user_id": "ann", "session_id": "s-1", "approve": ["c1"], "deny": ["c2"],
                       "decisions": {"c3": {"approved": True, "arguments": {"order_id": "O-2"}},
                                     "c4": {"approved": False, "why": "Too much."}}})
    assert runner.calls == [("resume", "ann", "s-1", {
        "c1": Decision(True), "c2": Decision(False), "c3": Decision(True, {"order_id": "O-2"}),
        "c4": Decision(False, why="Too much.")})]


@pytest.mark.parametrize(("event", "call", "answer", "schema"), [
    ({"recover": True}, ("recover",), None, "result"),
    ({"stop": True}, ("stop", True), {"stopped": True}, "stopped"),
    ({"stop": True, "tasks": False}, ("stop", False), {"stopped": True}, "stopped"),
    ({"stop": True, "call": "a1"}, ("stop_task", "a1"), {"stopped": True}, "stopped"),
    ({"woken": True}, ("wake_stream",), None, "result"),
    ({"end": True}, ("end",), {"ended": True}, "ended"),
    ({"delete": True}, ("delete",), {"deleted": True}, "deleted")])
def test_each_other_kind_is_its_call_of_the_session_named(event, call, answer, schema):
    said, runner = asked({"user_id": "ann", "session_id": "s-1", **event})
    name, *given = call
    assert runner.calls == [(name, "ann", "s-1", *given)]
    check(schema, said)
    if answer is not None:
        assert said == answer
    else:
        assert said["status"] == "answered" and said["session_id"] == "s-1"


PIECES = ("Let me check. ", ToolCall("t1", "lookup_order", {"order_id": "O-1"}), ToolOutput("t1", "looking"),
          ToolResult("t1", "success", "O-1 shipped"), ToolCall("a1", "audit", {}),
          ToolResult("a1", "success", "dispatched", background=True), ToolResult("a1", "error", "cancelled"),
          "It shipped.")


@pytest.mark.parametrize(("event", "call"), [
    ({"message": "Where is O-1?"}, ("stream", "Where is O-1?")),
    ({"approve": ["c1"]}, ("resume_stream", {"c1": Decision(True)})),
    ({"recover": True}, ("recover_stream",)),
    ({"woken": True}, ("wake_stream",))])
def test_streamed_each_piece_is_its_json_the_result_last_each_by_the_spec(event, call):
    event = {"user_id": "ann", "session_id": "s-1", **event}
    check_event("event", event)
    runner = FakeRunner(pieces=PIECES)
    pieces = list(as_stream(agent_of(runner))(event))
    for piece in pieces:
        check("piece", piece)
    assert runner.calls == [(call[0], "ann", "s-1", *call[1:])]
    assert pieces[:-1] == [
        {"text": "Let me check. "},
        {"tool_call": {"id": "t1", "name": "lookup_order", "arguments": {"order_id": "O-1"}}},
        {"tool_output": {"id": "t1", "data": "looking"}},
        {"tool_result": {"id": "t1", "status": "success", "content": "O-1 shipped"}},
        {"tool_call": {"id": "a1", "name": "audit", "arguments": {}}},
        {"tool_result": {"id": "a1", "status": "success", "content": "dispatched", "background": True}},
        {"tool_result": {"id": "a1", "status": "error", "content": "cancelled"}},  # background said only if so
        {"text": "It shipped."}]
    assert pieces[-1]["result"]["status"] == "answered"


@pytest.mark.parametrize(("event", "pieces"), [
    ({"stop": True}, [{"stopped": True}]), ({"end": True}, [{"ended": True}]), ({"delete": True}, [{"deleted": True}])])
def test_streamed_a_stop_end_or_delete_is_its_answer_alone(event, pieces):
    assert list(as_stream(agent_of(FakeRunner()))({"user_id": "ann", "session_id": "s-1", **event})) == pieces


@pytest.mark.parametrize("event", [
    {"message": "Hi."},  # no person
    {"user_id": "", "message": "Hi."},
    {"user_id": "ann"},  # nothing asked
    {"user_id": "ann", "message": ""},
    {"user_id": "ann", "session_id": "a b", "message": "Hi."},  # not a session id
    {"user_id": "ann", "approve": ["c1"]},  # a decision names its session
    {"user_id": "ann", "stop": True},
    {"user_id": "ann", "recover": True},
    {"user_id": "ann", "woken": True},
    {"user_id": "ann", "session_id": "s-1", "approve": ["c1"], "message": "Hi."},  # two kinds at once
    {"user_id": "ann", "session_id": "s-1", "stop": True, "message": "Hi."},
    {"user_id": "ann", "session_id": "s-1", "end": True, "delete": True},
    {"user_id": "ann", "session_id": "s-1", "recover": True, "message": "Hi."},
    {"user_id": "ann", "session_id": "s-1", "woken": True, "recover": True},
    {"user_id": "ann", "session_id": "s-1", "stop": True, "call": "a1", "tasks": False},  # a task's stop: its call
    {"user_id": "ann", "session_id": "s-1", "stop": True, "call": ""},
    {"user_id": "ann", "session_id": "s-1", "stop": True, "tasks": "no"},
    {"user_id": "ann", "session_id": "s-1", "decisions": {"c1": True}},  # a decision is an object
    {"user_id": "ann", "session_id": "s-1", "decisions": {"c1": {"approved": "false"}}},  # not false: refused
    {"user_id": "ann", "session_id": "s-1", "decisions": {"c1": {"approved": True, "arguments": "x"}}},
    {"user_id": "ann", "session_id": "s-1", "decisions": {"c1": {"approved": False, "why": 3}}},
    {"user_id": "ann", "session_id": "s-1", "decisions": {"c1": {"approved": True, "args": {}}}},
    {"user_id": "ann", "session_id": "s-1", "decisions": ["c1"]},
    {"user_id": "ann", "session_id": "s-1", "approve": "c1"},  # ids, a list
    {"user_id": "ann", "session_id": "s-1", "deny": [1]}])
def test_a_malformed_event_is_refused_before_any_call(event):
    runner = FakeRunner()
    for handled in (as_function(agent_of(runner)), as_stream(agent_of(runner))):
        with pytest.raises(ValueError):
            handled(event)
    assert runner.calls == []


def test_streamed_what_cant_go_on_is_refused_as_its_called_or_not_eager_at_its_first_piece():
    runner = FakeRunner()
    event = {"user_id": "ann", "session_id": "s-1", "recover": True}
    runner.raises = LookupError("no run of the session 's-1' was cut short")
    with pytest.raises(LookupError):
        as_stream(agent_of(runner))(event)  # eager: as it's called
    runner.raises = LookupError("no run of the session 's-1' was cut short")
    pieces = as_stream(agent_of(runner), eager=False)(event)  # its run begun only as it's read
    assert runner.calls[-1] == ("recover_stream", "ann", "s-1")  # the first, eager
    with pytest.raises(LookupError):
        next(pieces)


def test_edited_arguments_are_refused_where_the_framework_hasnt_them():
    class NoEdit(FakeRunner):
        def supports(self, agent):
            return super().supports(agent) - {"approve.edit"}

    runner = NoEdit()
    with pytest.raises(NotOffered, match=r"approve\.edit"):
        as_function(agent_of(runner))({"user_id": "ann", "session_id": "s-1",
                                       "decisions": {"c1": {"approved": True, "arguments": {"order_id": "O-2"}}}})
    assert runner.calls == []


@pytest.mark.parametrize(("event", "feature"), [
    ({"stop": True}, "stop"), ({"recover": True}, "durable"), ({"end": True}, "end"), ({"delete": True}, "delete"),
    ({"woken": True}, "background"), ({"stop": True, "call": "a1"}, "background")])
def test_what_the_framework_hasnt_is_not_offered(event, feature):
    with pytest.raises(NotOffered, match=feature):
        as_function(agent_of(Plain()))({"user_id": "ann", "session_id": "s-1", **event})


def test_a_framework_that_doesnt_stream_has_no_stream():
    with pytest.raises(NotOffered, match="stream"):
        agent_of(Plain()).as_stream()
    assert agent_of(Plain()).as_function()({"user_id": "ann", "message": "Hi."})["answer"] == "Hi."


def test_a_decision_with_no_approved_is_a_denial_as_the_spec_has_it():
    _, runner = asked({"user_id": "ann", "session_id": "s-1", "decisions": {"c1": {"why": "Too much."}}})
    assert runner.calls[0][3] == {"c1": Decision(False, why="Too much.")}


def _in_progress(runner: FakeRunner, agent: Any, session_id: str = "s-1") -> tuple[threading.Thread, list]:
    """A run of the session's, in progress on another thread (the fake runner's, waiting for its stop)."""
    runner.blocking, gave = threading.Event(), []
    thread = threading.Thread(target=lambda: gave.append(agent.session("ann", session_id).run("Wait.")), daemon=True)
    thread.start()
    until = time.monotonic() + 10
    while not runner.calls:
        assert time.monotonic() < until, "the run never began"
        time.sleep(0.01)
    return thread, gave


def test_a_session_takes_one_call_at_a_time_a_second_refused_its_stop_reaching_the_first():
    """Two at once on one session would both write its conversation: the second is refused (409 over HTTP), a run, a
    stream, a decision, an end or a delete alike; a stop isn't a call of its own, it reaches the run."""
    runner = FakeRunner()
    agent = agent_of(runner)
    thread, gave = _in_progress(runner, agent)
    handle, streamed = as_function(agent), as_stream(agent)
    for event in ({"message": "Again."}, {"approve": ["c1"]}, {"end": True}, {"delete": True}):
        with pytest.raises(Conflict, match="has a call in progress") as refused:
            handle({"user_id": "ann", "session_id": "s-1", **event})
        assert refused.value.reason == "busy"
    said = handle({"user_id": "ann", "session_id": "s-1", "state": True})  # a read: running, the runner not asked
    assert said == {"state": "running", "pending": [], "answer": None, "tasks": False}
    check("session_state", said)
    with pytest.raises(LookupError, match="has a call in progress"):
        streamed({"user_id": "ann", "session_id": "s-1", "message": "Again."})  # eager: refused before it begins
    assert agent.busy.now() == [("ann", "s-1")]  # another session isn't held by it
    assert handle({"user_id": "ann", "session_id": "s-1", "stop": True}) == {"stopped": True}
    thread.join(10)
    assert gave[0].status == "stopped"
    runner.blocking = None
    assert handle({"user_id": "ann", "session_id": "s-1", "message": "Hi."})["status"] == "answered"  # free again
    assert [one[0] for one in runner.calls] == ["run", "stop", "run"]  # none of the refused reached it


def test_a_call_that_comes_while_its_session_is_read_waits_for_the_read_and_runs():
    """A client reading how its session stands, as it sends its next message: the message isn't refused busy."""
    reading, read_now = threading.Event(), threading.Event()

    class Slow(FakeRunner):
        def state(self, agent: Any, user: Any, session_id: str) -> SessionState:
            read_now.set()
            reading.wait(10)
            return super().state(agent, user, session_id)

    runner = Slow()
    handle = as_function(agent_of(runner))
    read: list = []
    thread = threading.Thread(target=lambda: read.append(handle({"user_id": "ann", "session_id": "s-1",
                                                                  "state": True})), daemon=True)
    thread.start()
    assert read_now.wait(10)
    ran: list = []
    running = threading.Thread(target=lambda: ran.append(handle({"user_id": "ann", "session_id": "s-1",
                                                                  "message": "Hi."})), daemon=True)
    running.start()
    running.join(0.2)
    assert ran == []  # waiting for the read
    reading.set()
    thread.join(10)
    running.join(10)
    assert read[0]["state"] == "idle" and ran[0]["status"] == "answered", (read, ran)
    assert [one[0] for one in runner.calls] == ["state", "run"]


def test_a_state_read_is_the_runners_with_its_background_tasks_said_and_answered_alone_in_a_stream():
    runner = FakeRunner()
    runner.state_is = SessionState("waiting", pending=WAITING.pending)
    said, _ = asked({"user_id": "ann", "session_id": "s-1", "state": True}, runner)
    assert said == {"state": "waiting", "pending": [{"id": "c1", "name": "refund", "arguments": {"order_id": "O-1"}}],
                    "answer": None, "tasks": False}
    check("session_state", said)
    assert runner.calls == [("state", "ann", "s-1")]

    class Holding(FakeRunner):
        def holds(self, user: str, session_id: str) -> bool:
            return True

    said, _ = asked({"user_id": "ann", "session_id": "s-1", "state": True}, Holding())
    assert (said["state"], said["answer"], said["tasks"]) == ("idle", "Hi.", True)
    assert list(as_stream(agent_of(FakeRunner()))({"user_id": "ann", "session_id": "s-1", "state": True})) == [
        {"state": "idle", "pending": [], "answer": "Hi.", "tasks": False}]


def test_a_stream_whose_reader_goes_leaves_its_run_to_go_on_to_its_end_its_session_held_till_then():
    made: list[str] = []

    class Going(FakeRunner):
        def _streamed(self, name: str, user: Any, session_id: str, *given: Any) -> Any:
            for one in ("a", "b", "c"):
                made.append(one)
                yield one
            made.append("ended")
            yield self._ended(session_id)

    agent = agent_of(Going())
    pieces = as_stream(agent)({"user_id": "ann", "session_id": "s-1", "message": "Hi."})
    assert next(pieces) == {"text": "a"}
    pieces.close()  # its reader gone: the run goes on, here, to its end
    assert made == ["a", "b", "c", "ended"]
    assert agent.busy.now() == []  # let go of once it ended


def test_stop_all_asks_each_run_in_progress_to_stop():
    runner = FakeRunner()
    agent = agent_of(runner)
    thread, gave = _in_progress(runner, agent)
    assert agent.stop_all() == 1
    thread.join(10)
    assert gave[0].status == "stopped" and agent.stop_all() == 0
