"""Invocations: an agent as a function, an event in, a result out, both plain JSON. Today's
(agent_dsl/hosting.py), ported: nothing changed but its name. What a server's route (server.py) or a Lambda's
handler calls, on any engine; nothing is held between calls but what the engine keeps where the build says
(sessions=).

- as_function(agent): the function, for an agent (`Agent.as_function()` calls it);
- as_stream(agent): the same, its run's text given as it's written: `{"text"}` pieces, then `{"result"}`
  (`Agent.as_stream()`); between them, where the engine gives it, the tools' activity: `{"tool_call": {"id", "name",
  "arguments"}}` as the model makes a call, `{"tool_output": {"id", "data"}}` what a tool gives as it runs,
  `{"tool_result": {"id", "status", "content"}}` as it's done (a call run in the background: first with
  `"background": true`, what the model was told at once, then its own result, the same `id`, when it's done);
- as_json(result): a result as a dict, without the engine's own (`native`).

An event names the person and what they ask:

| The event | Does |
|---|---|
| `{"user_id", "message"}` | a run, in a new session; with `"session_id"`, in that one |
| `{"user_id", "session_id", "approve": [ids], "deny": [ids]}` | the run that waits there goes on |
| `... "decisions": {id: {"approved", "arguments", "why"}}` | the same, with edited arguments or a reason |
| `{"user_id", "session_id", "recover": true}` | a durable run cut short there goes on from its last saved step |
| `{"user_id", "session_id", "stop": true}` | the run in progress there, in this process, stopped: `{"stopped": true}` |
| `... "stop": true, "tasks": false}` | the same, its background tasks kept going (a message sent now) |
| `{"user_id", "session_id", "stop": true, "call": id}` | the background task running that call stopped |
| `{"user_id", "session_id", "woken": true}` | a turn with no message: the background tasks ended, followed up |
| `{"user_id", "session_id", "end": true}` | its sandbox released, its conversation kept: `{"ended": true}` (or false) |
| `{"user_id", "session_id", "delete": true}` | ended, and what's kept of it deleted: `{"deleted": true}` |
| `{"user_id", "session_id", "state": true}` | how it stands: `{"state", "pending", "answer", "tasks"}` |

The function takes the event's word for who the person is: whoever calls it has checked that. A malformed event is a
ValueError; a session with no run waiting, or none cut short, or a message while one waits, a Conflict (its reason), as
a session's own. A stop is asked, not waited for (`session.stop()`): the run it stops ends `stopped`, answering the call
that started it; with no run of the session's in progress in this process, `{"stopped": false}` (on another worker,
routing it there is the host's); on a framework that can't stop a run, NotOffered.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, replace
from typing import Any

from invoke_dsl import Agent, Session, Stream
from run_types import Decision, Pending, Result, SessionState, ToolCall, ToolOutput, ToolResult


def as_json(result: Result) -> dict[str, Any]:
    """The result, as plain data: what it says, without the engine's own."""
    said = asdict(replace(result, native=None))  # the engine's own isn't data, and may not even be copied
    del said["native"]
    said["pending"] = [{**one, "arguments": dict(one["arguments"])} for one in said["pending"]]
    return said


def state_json(state: SessionState) -> dict[str, Any]:
    """A session's state, as plain data: its status under `state`."""
    return {"state": state.status, "pending": [_pending(one) for one in state.pending], "answer": state.answer,
            "tasks": state.tasks}


def _pending(one: Pending) -> dict[str, Any]:
    return {"id": one.id, "name": one.name, "arguments": dict(one.arguments)}


def as_function(agent: Agent) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """The agent, as a function of an event."""

    def handle(event: Mapping[str, Any]) -> dict[str, Any]:
        kind, session, given = _asked(agent, event)
        if kind == "stop":
            return _stopped(session, given)
        if kind in ("end", "delete"):
            return _released(session, kind)
        if kind == "state":
            return state_json(session.state())
        if kind == "recover":
            return as_json(session.recover())
        if kind == "wake":
            stream = session.stream_wake()
            for _ in stream.pieces():
                pass
            return as_json(stream.result)
        return as_json(session.resume(**given) if kind == "resume" else session.run(given))

    return handle


def as_stream(agent: Agent, eager: bool = True) -> Callable[[Mapping[str, Any]], Iterator[dict[str, Any]]]:
    """The agent, as a function of an event whose run's text is given as it's written: each piece (`{"text"}`), then
    how the run ended (`{"result"}`), each plain JSON. What's refused is refused as it's called, before any piece:
    an event that's malformed, or one that can't go on (no run waits, none cut short), its first piece read then. A
    recovery is streamed where its engine streams one (Strands), else is its result alone; a stop, whether it stopped
    a run (`{"stopped"}`). Not `eager`: a malformed event refused as it's called, but the run begun only as its first
    piece is read, and what the engine refuses (nothing waits, nothing cut short) raised then: for a caller that
    runs it elsewhere than where it's called (a server's run that outlives its call)."""

    def handle(event: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
        kind, session, given = _asked(agent, event)
        if kind == "stop":
            return iter([_stopped(session, given)])
        if kind in ("end", "delete"):
            return iter([_released(session, kind)])
        if kind == "state":
            return iter([state_json(session.state())])
        pieces = _pieces(session.stream_recover() if kind == "recover" else session.stream_wake() if kind == "wake" else
                         session.stream_resume(**given) if kind == "resume" else session.stream(given))
        if not eager:
            return pieces
        first = next(pieces, None)  # what can't go on, refused here
        return _Begun(first, pieces)

    return handle


class _Begun:
    """The first piece, read already, then the rest. Closed, the rest is closed too, even before anything's read
    from it (a generator not begun has nothing to close: what it wraps would be left to the collector)."""

    def __init__(self, first: dict[str, Any] | None, rest: Iterator[dict[str, Any]]) -> None:
        self._first, self._rest = [] if first is None else [first], rest

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return self

    def __next__(self) -> dict[str, Any]:
        return self._first.pop() if self._first else next(self._rest)

    def close(self) -> None:
        self._first = []
        close = getattr(self._rest, "close", None)
        if close is not None:
            close()


ACTIVITY = {ToolCall: "tool_call", ToolOutput: "tool_output", ToolResult: "tool_result"}  # each piece's key


def _pieces(stream: Stream) -> Iterator[dict[str, Any]]:
    pieces = stream.pieces()
    try:
        for piece in pieces:
            if isinstance(piece, str):
                yield {"text": piece}
            elif type(piece) in ACTIVITY:
                told = {**asdict(piece),
                        **({"arguments": dict(piece.arguments)} if isinstance(piece, ToolCall) else {})}
                if isinstance(piece, ToolResult) and not piece.background:
                    del told["background"]  # said only of a call run in the background
                yield {ACTIVITY[type(piece)]: told}
    finally:  # closed early (its reader gone): the stream's closed at once, not when it's collected
        pieces.close()
    if stream.result is not None:
        yield {"result": as_json(stream.result)}


def _stopped(session: Session, given: Mapping[str, Any]) -> dict[str, bool]:
    if given.get("call") is not None:
        return {"stopped": session.stop_task(given["call"])}
    return {"stopped": session.stop(tasks=given.get("tasks", True))}


def _released(session: Session, kind: str) -> dict[str, bool]:
    if kind == "end":
        return {"ended": session.end()}
    session.delete()
    return {"deleted": True}


def _asked(agent: Agent, event: Mapping[str, Any]) -> tuple[str, Session, Any]:
    """What an event asks, of which session: a run (`"run"`, its message), what was decided of one that waits
    (`"resume"`, as `resume` takes it), a run cut short gone on with (`"recover"`), the run in progress stopped
    (`"stop"`), or the session ended or deleted (`"end"`, `"delete"`). A ValueError, for one that doesn't say enough."""
    user, message = event.get("user_id"), event.get("message")
    if not isinstance(user, str) or not user:
        raise ValueError("an event names its person: user_id")
    deciding = any(name in event for name in ("approve", "deny", "decisions"))
    recovering, stopping = event.get("recover") is True, event.get("stop") is True
    waking, reading = event.get("woken") is True, event.get("state") is True
    releasing = [name for name in ("end", "delete") if event.get(name) is True]
    if (deciding or recovering or stopping or releasing or waking or reading) and not event.get("session_id"):
        raise ValueError("an event that goes on with a session names it: session_id")
    session = agent.session(user, event.get("session_id"))
    if reading:
        if releasing or deciding or recovering or stopping or waking or message is not None:
            raise ValueError("an event reads a session's state, or says something else: not both")
        return "state", session, None
    if releasing:
        if len(releasing) > 1 or deciding or recovering or stopping or message is not None:
            raise ValueError("an event ends or deletes a session, or says something else: not both")
        return releasing[0], session, None
    if stopping:
        if deciding or recovering or waking or message is not None:
            raise ValueError("an event stops a run, or says something else: not both")
        call, tasks = event.get("call"), event.get("tasks", True)
        if call is not None and (not isinstance(call, str) or not call or "tasks" in event):
            raise ValueError("a task's stop names its call: call, an id")
        if not isinstance(tasks, bool):
            raise ValueError("a stop's tasks is true or false")
        return "stop", session, {"call": call, "tasks": tasks}
    if waking:
        if deciding or recovering or message is not None:
            raise ValueError("a turn with no message says nothing else")
        return "wake", session, None
    if recovering:
        if deciding or message is not None:
            raise ValueError("an event recovers a run cut short, or says something else: not both")
        return "recover", session, None
    if deciding:
        if message is not None:
            raise ValueError("an event decides on what waits, or asks something new: not both")
        return "resume", session, {"approve": _ids(event, "approve"), "deny": _ids(event, "deny"),
                                   "decisions": _decisions(event.get("decisions"))}
    if not isinstance(message, str) or not message:
        raise ValueError("an event says what the person asks: message")
    return "run", session, message


def _ids(event: Mapping[str, Any], name: str) -> list[str]:
    """`approve` or `deny`: call ids. A ValueError, for anything else."""
    ids = event.get(name) or []
    if not isinstance(ids, list) or not all(isinstance(one, str) and one for one in ids):
        raise ValueError(f"an event's {name} is a list of call ids")
    return ids


def _decisions(given: Any) -> dict[str, Decision]:
    """`decisions`: by call id, each `{"approved": true or false, "arguments": {...}, "why": "..."}`, as the spec's
    `decision` (not approved, denied). A ValueError, for anything else (a string's "false" isn't false)."""
    if given is None:
        return {}
    if not isinstance(given, dict):
        raise ValueError("an event's decisions are by call id: {id: {\"approved\": ...}}")
    decided = {}
    for call, one in given.items():
        if not isinstance(one, dict) or not isinstance(one.get("approved", False), bool):
            raise ValueError(f"the decision on {call!r} is an object; its approved, true or false")
        if set(one) - {"approved", "arguments", "why"}:
            raise ValueError(f"the decision on {call!r} says approved, arguments and why: nothing else")
        arguments, why = one.get("arguments"), one.get("why")
        if arguments is not None and not isinstance(arguments, dict):
            raise ValueError(f"the decision on {call!r}: its arguments are an object")
        if why is not None and not isinstance(why, str):
            raise ValueError(f"the decision on {call!r}: its why is text")
        decided[call] = Decision(one.get("approved", False), arguments, **({"why": why} if why else {}))
    return decided
