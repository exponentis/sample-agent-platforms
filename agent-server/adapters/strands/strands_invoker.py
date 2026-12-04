"""Strands' invoker: its agent type (StrandsNative) and its runner (StrandsInvoker), on the invoke DSL. Today's Invoker
(agent_dsl/engines/strands.py), ported: what the agent is moved to StrandsNative, the runner handed it with each call;
its helpers copied unchanged. An app writes a StrandsNative around its native Strands agent (or a build makes one).
"""
from __future__ import annotations

import asyncio
import inspect
import threading
import weakref
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel
from strands import Agent as NativeAgent
from strands.hooks import AfterToolCallEvent, MessageAddedEvent

from run_types import (
    ANSWERED,
    FAILED,
    LIMIT,
    STOPPED,
    WAITING,
    Decision,
    Pending,
    Result,
    CUT_SHORT,
    IDLE,
    IN_PROGRESS,
    NOTHING_CUT_SHORT,
    NOTHING_ENDED,
    NOTHING_WAITS,
    Conflict,
    RunWaits,
    SessionState,
    ToolCall,
    ToolOutput,
    ToolResult,
    Usage,
    User,
)
from runner_helpers import Background, Stops, drained, ended

NAME = "strands"
USER = "user"  # where a run's person is, in its invocation_state: their id (the build's tools read it)
APPROVED = "approved"  # an interrupt's answer, approved (the build's approval hook reads it)
CHECKPOINT = "agent_dsl.checkpoint"  # in the agent's state: where a durable run paused last, to go on from
_LOOP = Background("agent_dsl.strands")  # every run's, and the engine's other async calls: one loop, kept


class Sandboxes(Protocol):
    """What a platform does with a session's sandbox, handed to the invoker (agent_platform.strands has the three):
    `began(agent)`, a session's sandbox gone on with, as its state kept it (a microVM resumed); `ran(agent)`,
    whether its sandbox needs kept with the session as a run ends; `released(agent, deleting)`, the session's
    sandbox released (its files with it, deleting), whether it had one."""

    def began(self, agent: Any) -> None: ...

    def ran(self, agent: Any) -> bool: ...

    async def released(self, agent: Any, deleting: bool = False) -> bool: ...


class NoSandboxes:
    """Where no platform's sandboxes are: nothing to go on with, keep or release."""

    def began(self, agent: Any) -> None:
        return None

    def ran(self, agent: Any) -> bool:
        return False

    async def released(self, agent: Any, deleting: bool = False) -> bool:
        return False


@dataclass(frozen=True)
class StrandsNative:
    """A native Strands agent, as StrandsInvoker takes it (an Agent holds it, and hands it to the runner). `id`, what
    this process tells its runs apart by; `native(user, session_id)`, the Agent for a person's session, or a context
    manager giving it (what it opened closed as the run ends): Strands' Agent is one conversation; `limits`, Strands'
    own (`turns`, `total_tokens`); `goal`, a GoalLoop whose last judgement ends a run refused; `began(agent)`,
    `ended(agent, result)`, as a run's Agent is had, and as it ends; `sample`, an Agent as each session's is (the
    server's); `build`, what made it, where the DSL's build did."""
    id: str
    native: Callable[[str, str], Any]
    limits: Mapping[str, int] = field(default_factory=dict)
    goal: Any = None
    began: Callable[[Any], None] | None = None
    ended: Callable[[Any, Result], None] | None = None
    sample: Any = field(default=None, compare=False, repr=False)
    build: Any = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if isinstance(self.native, NativeAgent) or not callable(self.native):
            raise TypeError("Strands' Agent is one conversation: give a function of a person's session giving it")


class StrandsInvoker:  # Runner[StrandsNative], and each group
    """Any Strands agent (a StrandsNative: whoever made it, the build or an app's own code), handed with each call,
    run by the one interface (Session, invocations) by Strands' own: the agent's `native(user, session_id)` gives the
    Agent for a person's session (or a context manager giving it, what it opened closed as the run ends), from what
    its session manager kept (an Agent alone won't do: it's one conversation); each run is given the person's id in
    its invocation state
    (`user`), a cancel signal (`stop`), the agent's `limits` (`turns`, `total_tokens`). A run that waits is its
    interrupts, each a `Pending` (its reason's `name` and `arguments`, where it says them), answered as decided:
    `"approved"`, `{"approved": True, "arguments"}`, or why not (what the agent's own hook reads). A durable run is
    its checkpointing's: each pause kept in the agent's state by its session manager, and gone on with; `recover`
    from the last. `goal`: a GoalLoop whose last judgement ends a run refused. `began(agent)`, `ended(agent,
    result)`: as a run's agent is had, and as it ends. Today's Invoker, ported: what the agent is (`native`,
    `limits`, `goal`, `began`, `ended`, `sample`) is the StrandsNative's; what's in progress here is this runner's, by
    the agent's id, the person and the session.

    Background tasks (Strands' own, `background_tasks`): a task is its Agent object's, and an Agent made again from
    the session marks one not ended failed (its plugin's `load_state`). So a run that ends with tasks not yet given
    to the model leaves its Agent held here, the session's next run using it rather than making one, let go of (what
    its function opened closed) once none is left (`holds`, `holding`). A task's end is told to whoever `watch`es
    (the platform: a turn of the session started, `wake_stream`), from Strands' public `AfterToolCallEvent` for a
    call its tasks took, then a look at the task in the Agent's state till it's ended (SETTLES at most: Strands has no
    public event of a task's end). `stop(tasks=False)`: the run stopped, its tasks kept (a person's next message sent
    now); `stop_task`, one task cancelled by Strands' own."""
    framework = NAME

    def supports(self, agent: StrandsNative) -> frozenset[str]:
        """Today's Invoker's: the same for every agent."""
        return frozenset({"stream", "stop", "end", "delete", "approve", "approve.edit", "durable"})

    def __init__(self, sandboxes: Sandboxes | None = None) -> None:
        self.sandboxes = sandboxes or NoSandboxes()  # the platform's, handed in by whoever wires this process
        self.stops = Stops()  # the runs in progress here, each by its cancel signal
        self._held: dict[tuple[str, str, str], tuple[Any, ExitStack]] = {}  # a session's Agent kept with its tasks
        self._live: dict[tuple[str, str, str], Any] = {}  # a session's Agent, its run in progress here
        self._keeping: set[tuple[str, str, str]] = set()  # sessions whose run's stop keeps its tasks
        self._lock = threading.Lock()
        self.woken: Callable[[str, str], None] | None = None  # told (user, session) as a task has ended

    def watch(self, ended: Callable[[str, str], None]) -> None:
        """`ended(user, session)`, called (on a thread of its own) as a background task of the session's has
        ended, its result not yet given to the agent: for a turn of the session (`wake_stream`)."""
        self.woken = ended

    def holds(self, user: str, session_id: str) -> bool:
        """Whether this process has the session's Agent: a run in progress, or kept with its tasks."""
        with self._lock:
            return any(key[1:] == (user, session_id) for key in (*self._held, *self._live))

    def holding(self) -> int:
        """The sessions whose Agent is kept here with a task still running, no run in progress: what keeps the
        process busy (AgentCore's HealthyBusy, a draining server's wait)."""
        with self._lock:
            return sum(1 for key, (native, _) in self._held.items() if key not in self._live and _going(native))

    def tasks_ended(self, user: str, session_id: str) -> bool:
        """Whether a task of the session's kept here has ended, its result not yet given to the agent."""
        with self._lock:
            held = [native for key, (native, _) in self._held.items() if key[1:] == (user, session_id)]
        return any(_ended(native) for native in held)

    def _holding(self, key: tuple[str, str, str]) -> Any:
        with self._lock:
            held = self._held.get(key)
        return None if held is None else held[0]

    def _kept_or_let_go(self, key: tuple[str, str, str], native: Any, opened: ExitStack) -> None:
        """As a run ends: its Agent kept while it has tasks not given to the model yet; let go of once none."""
        with self._lock:
            self._live.pop(key, None)
            held = self._held.get(key)
            if native.state.get(TASKS):
                if held is None:
                    self._held[key] = (native, opened.pop_all())  # what its function opened, closed when let go
                return
            if held is not None:
                del self._held[key]
        if held is not None:
            held[1].close()

    def _run(self, agent: StrandsNative, user: User, session_id: str, said: Any, streaming: bool = False
             ) -> Iterator[Any]:
        """A run of the session's Agent; `said`, the person's message, or a function of the agent that gives what
        it's told. Gives the run's Result, last; `streaming`, the text's pieces before it, by Strands' own
        `stream_async`. Its stop is had from its first moment (Strands' cancel signal, set from any thread): one asked
        as its Agent is made is taken as it begins."""
        key = (agent.id, user.id, session_id)
        stopping = threading.Event()  # what session.stop() sets: each call of a durable run's
        with self.stops.running(key, stopping.set), ExitStack() as opened:
            try:
                native = self._holding(key)  # kept with its tasks: the same Agent, its tasks its own
                if native is None:
                    made = agent.native(user.id, session_id)
                    native = made if isinstance(made, NativeAgent) else opened.enter_context(made)
                    self.sandboxes.began(native)  # a session's microVM gone on with, as its state kept it
                if agent.began is not None:
                    agent.began(native)
            except Exception as failed:  # noqa: BLE001  # a server or sandbox not had: the run's failure
                yield Result(FAILED, session_id=session_id, error=f"{type(failed).__name__}: {failed}",
                             native=failed)
                return
            try:
                if not callable(said) and native._interrupt_state.activated:  # a message, while a run waits
                    raise RunWaits(session_id)
                told = said(native) if callable(said) else said  # what can't go on (nothing waits), raised
            except BaseException:
                self._kept_or_let_go(key, native, opened)
                raise
            with self._lock:
                self._live[key] = native
            _watched(native, self, key[1:])  # the watcher's told (user, session), as today
            try:
                yield from self._pieces(agent, user, session_id, native, told, streaming, stopping)
            finally:
                self._kept_or_let_go(key, native, opened)

    def _pieces(self, agent: StrandsNative, user: User, session_id: str, native: Any, said: Any, streaming: bool,
                stopping: threading.Event) -> Iterator[Any]:
        """The run's pieces, its Result last: what its sandbox needs kept as it ends, kept."""
        for piece in self._ran(agent, user, session_id, native, said, streaming, stopping):
            if isinstance(piece, Result) and self.sandboxes.ran(native):  # its microVM, kept with the session
                _kept(native)
            if isinstance(piece, Result) and agent.ended is not None:
                try:
                    agent.ended(native, piece)
                except Exception as failed:  # noqa: BLE001  # what its sandbox needed kept, not kept
                    piece = Result(FAILED, session_id=session_id, error=f"{type(failed).__name__}: {failed}",
                                   native=failed)
            yield piece

    def _ran(self, agent: StrandsNative, user: User, session_id: str, native: Any, said: Any, streaming: bool,
             stopping: threading.Event) -> Iterator[Any]:
        if stopping.is_set():  # stopped as its Agent was made: not begun
            with self._lock:
                self._keeping.discard((agent.id, user.id, session_id))
            yield Result(STOPPED, session_id=session_id)
            return
        given = {"invocation_state": {USER: user.id}, "limits": dict(agent.limits) or None, "cancel_signal": stopping}
        spent = [0, 0]
        heard, told = _heard(native) if streaming else deque(), set()
        try:
            while True:
                if streaming:
                    ran = None
                    for event in drained(_flushed(native, native.stream_async(said, **given)), on=_LOOP):
                        yield from _new(heard, told)  # what was added to its messages before this event
                        if "data" in event:
                            yield event["data"]
                        elif "tool_stream_event" in event:
                            yield from _output(event["tool_stream_event"])
                        ran = event.get("result", ran)
                    yield from _new(heard, told)
                else:
                    ran = _LOOP.run(_invoked(native, said, given))
                used = getattr(ran.metrics.latest_agent_invocation, "usage", None) or {}
                spent = [spent[0] + used.get("inputTokens", 0), spent[1] + used.get("outputTokens", 0)]
                if ran.stop_reason != "checkpoint":
                    break
                # a durable run, paused at a step's end by its checkpointing: where it is, kept with the session
                # (its session manager saves the agent's state), and gone on with
                native.state.set(CHECKPOINT, ran.checkpoint.to_dict())
                _kept(native)
                said = {"checkpointResume": {"checkpoint": ran.checkpoint.to_dict()}}
        except Exception as failed:  # noqa: BLE001  # the engine's own failure: said, with what it was
            yield Result(FAILED, session_id=session_id, error=f"{type(failed).__name__}: {failed}", native=failed)
            return
        with self._lock:
            keeping = (agent.id, user.id, session_id) in self._keeping
            self._keeping.discard((agent.id, user.id, session_id))
        # its background tasks too, not only its wait for them; unless the stop keeps them (a message sent now)
        cut = stopping.is_set() and not keeping and _halted(native)
        if native.state.get(CHECKPOINT) is not None:
            native.state.delete(CHECKPOINT)  # the run is over: nothing to go on with
            _kept(native)
        goal = agent.goal.last_result(native) if agent.goal is not None else None
        if goal is not None and not goal.passed:  # refused each time it was tried: its GoalLoop gave up
            why = goal.attempts[-1].feedback if goal.attempts else None
            yield Result(FAILED, session_id=session_id, error=f"checks: {goal.stop_reason}: {why}", native=ran)
            return
        yield Result(STOPPED, session_id=session_id, usage=Usage(*spent), native=ran) if cut else \
            _result(ran, session_id, Usage(*spent))

    def run(self, agent: StrandsNative, user: User, session_id: str, message: str) -> Result:
        return ended(self._run(agent, user, session_id, message))

    def state(self, agent: StrandsNative, user: User, session_id: str) -> SessionState:
        """How the session stands, from what its session manager keeps: its Agent (the one held with its tasks, else
        made by the app's function as a run's is, nothing begun on it), read and let go. Waiting, by Strands' own
        interrupt state (its pending calls, as a run's result gives them); cut short, a durable run's checkpoint
        still in its state; else idle, its last answer where the conversation ends with one."""
        with ExitStack() as opened:
            native = self._holding((agent.id, user.id, session_id))
            if native is None:
                made = agent.native(user.id, session_id)
                native = made if isinstance(made, NativeAgent) else opened.enter_context(made)
            waiting = native._interrupt_state  # Strands says what waits nowhere else once a run is over
            if waiting.activated:
                return SessionState(WAITING, pending=tuple(_pending(asked) for asked in waiting.interrupts.values()))
            if native.state.get(CHECKPOINT) is not None:
                return SessionState(CUT_SHORT)
            return SessionState(IDLE, answer=_answered(native.messages))

    def stop(self, agent: StrandsNative, user: User, session_id: str, tasks: bool = True) -> bool:
        """The session's run in progress here stopped; with `tasks` False, its background tasks kept going (the
        run's wait for them ended, or its reply cut, and the next run waits for them)."""
        key = (agent.id, user.id, session_id)
        if not tasks:
            with self._lock:
                self._keeping.add(key)
        stopped = self.stops.stop(key)
        if not stopped:
            with self._lock:
                self._keeping.discard(key)
        return stopped

    def stop_task(self, agent: StrandsNative, user: User, session_id: str, call: str) -> bool:
        """The background task running the call `call` (its id) cancelled by Strands' own (its plugin's tool,
        called directly and unrecorded: the person's word, not the model's), the session's run in progress, if any,
        going on. Whether one was running, in this process."""
        key = (agent.id, user.id, session_id)
        with self._lock:
            native = self._live.get(key) or (self._held.get(key) or (None,))[0]
        if native is None:
            return False
        for task in native.state.get(TASKS) or []:
            if task.get("tool_use_id") == call and task.get("status") not in ENDED:
                getattr(native.tool, MANAGE)(mode="cancel", task_id=task["task_id"], record_direct_tool_call=False)
                return True
        return False

    def wake_stream(self, agent: StrandsNative, user: User, session_id: str) -> Iterator[Any]:
        """A turn of the session with no message: its background tasks that have ended given to the agent (Strands
        gives them before its model's call), and its follow-up streamed. LookupError, with none ended."""
        def woken(native: Any) -> None:
            if not _ended(native):
                raise Conflict(NOTHING_ENDED, f"no background task of the session {session_id!r} has ended")
            return None

        return self._run(agent, user, session_id, woken, streaming=True)

    def end(self, agent: StrandsNative, user: User, session_id: str) -> bool:
        """The session's sandbox released, as after its idle time (Sandboxes.released); its
        conversation kept, a later run going on from it in a sandbox made again. Whether it had one."""
        return self._released(agent, user, session_id, deleting=False)

    def delete(self, agent: StrandsNative, user: User, session_id: str) -> bool:
        """The session ended, its sandbox's files with it, then what its session manager kept of it deleted, by
        Strands' own `delete_session`. Whether it had a sandbox."""
        return self._released(agent, user, session_id, deleting=True)

    def _released(self, agent: StrandsNative, user: User, session_id: str, deleting: bool) -> bool:
        """On the session's Agent, as its function builds it (its session manager's, its sandbox, its state), or
        as it's kept here with its background tasks: a LookupError while a run of the session's is in progress here,
        or, ending it, while a task of its runs (deleted, its tasks are cancelled, and the Agent let go of)."""
        key = (agent.id, user.id, session_id)
        if self.stops.running_now(key):
            raise Conflict(IN_PROGRESS, f"a run of the session {session_id!r} is in progress: stop it first")
        with ExitStack() as opened:
            with self._lock:
                held = self._held.get(key)
                going = held is not None and any(task.get("status") not in ENDED
                                                 for task in held[0].state.get(TASKS) or [])
                if going and not deleting:
                    raise Conflict(IN_PROGRESS, f"a background task of the session {session_id!r} is running: stop it "
                                                "first")
                if held is not None:
                    del self._held[key]
                    opened.push(lambda *_: held[1].close())  # what its function opened, closed after
            if held is not None:
                native = held[0]
                for task in native.state.get(TASKS) or []:
                    if task.get("status") not in ENDED:
                        getattr(native.tool, MANAGE)(mode="cancel", task_id=task["task_id"],
                                                     record_direct_tool_call=False)
            else:
                made = agent.native(user.id, session_id)
                native = made if isinstance(made, NativeAgent) else opened.enter_context(made)
            had = _LOOP.run(self.sandboxes.released(native, deleting))
            manager = getattr(native, "_session_manager", None)
            if deleting and manager is not None:
                asked = inspect.signature(manager.delete_session).parameters
                done = manager.delete_session(*((manager.session_id,) if asked else ()))
                if inspect.isawaitable(done):
                    _LOOP.run(done)
            elif had:
                _kept(native)  # its sandbox forgotten in its state
        return had

    def recover(self, agent: StrandsNative, user: User, session_id: str) -> Result:
        """The session's durable run, cut short, gone on with from where it last paused: the agent restored by its
        session manager, and resumed by its own checkpoint (the calls with no result yet run first)."""
        return ended(self._run(agent, user, session_id, self._resumed(session_id)))

    def recover_stream(self, agent: StrandsNative, user: User, session_id: str) -> Iterator[Any]:
        """`recover`, its text and the tools' activity given as `stream` gives them (Strands' `stream_async` on the
        checkpoint): a call cut short mid-tool, run again, has its result."""
        return self._run(agent, user, session_id, self._resumed(session_id), streaming=True)

    @staticmethod
    def _resumed(session_id: str) -> Callable[[Any], dict[str, Any]]:
        """What the agent is told to go on from: where its durable run last paused, kept in its state."""
        def resumed(native: Any) -> dict[str, Any]:
            paused = native.state.get(CHECKPOINT)
            if paused is None:
                raise Conflict(NOTHING_CUT_SHORT, f"no run of the session {session_id!r} was cut short")
            return {"checkpointResume": {"checkpoint": paused}}

        return resumed

    def stream(self, agent: StrandsNative, user: User, session_id: str, message: str) -> Iterator[Any]:
        return self._run(agent, user, session_id, message, streaming=True)

    def resume(self, agent: StrandsNative, user: User, session_id: str, decisions: Mapping[str, Decision]) -> Result:
        return ended(self._run(agent, user, session_id, self._answers(session_id, decisions)))

    def resume_stream(self, agent: StrandsNative, user: User, session_id: str, decisions: Mapping[str, Decision]
                      ) -> Iterator[Any]:
        return self._run(agent, user, session_id, self._answers(session_id, decisions), streaming=True)

    @staticmethod
    def _answers(session_id: str, decisions: Mapping[str, Decision]) -> Callable[[Any], list[dict]]:
        """What the agent is told of its interrupts, as decided."""
        def answers(native: Any) -> list[dict]:
            waiting = native._interrupt_state  # Strands says what waits nowhere else once a run is over
            if not waiting.activated:
                raise Conflict(NOTHING_WAITS, f"no run waits in the session {session_id!r}")
            said = []
            for asked in waiting.interrupts:
                decision = decisions.get(asked)
                if decision is None:
                    answer: Any = "No one decided on it."
                elif not decision.approved:
                    answer = decision.why
                elif decision.arguments is not None:
                    answer = {APPROVED: True, "arguments": dict(decision.arguments)}
                else:
                    answer = APPROVED
                said.append({"interruptResponse": {"interruptId": asked, "response": answer}})
            return said

        return answers

    def close(self) -> None:
        """As today's: Strands' runner holds nothing to let go of past what its runs close themselves (a session's
        Agent kept for its tasks is let go of as they end)."""


_HEARD: weakref.WeakKeyDictionary[Any, deque] = weakref.WeakKeyDictionary()  # an Agent: its run's activity, heard
MANAGE = "strands_manage_background_task"  # Strands' background tasks' own tool: a task's result is its `get`'s
TASKS = "strands.background_tasks"  # where its plugin keeps the tasks not yet delivered, in the Agent's state
ENDED = ("completed", "failed", "cancelled")  # a task's statuses once it's over (Strands' `is_task_status_terminal`)
SETTLES = 2.0  # seconds a task's end is looked for in the Agent's state, once its tool has returned
_WATCHED: weakref.WeakKeyDictionary[Any, tuple[Any, tuple[str, str]]] = weakref.WeakKeyDictionary()  # an Agent: its
# invoker and session, for its tasks' ends


WAKES = ("completed", "failed")  # a task's end that starts a turn: not one cancelled (a person's stop, or the model's)


def _ended(native: Any) -> list[str]:
    """The calls whose background tasks have ended by themselves (done, or failed), their results not yet given to
    the model: a turn's worth. One cancelled is given at the session's next run, starting none."""
    return [task["tool_use_id"] for task in native.state.get(TASKS) or [] if task.get("status") in WAKES]


def _going(native: Any) -> bool:
    return any(task.get("status") not in ENDED for task in native.state.get(TASKS) or [])


def _watched(native: Any, invoker: Any, key: tuple[str, str]) -> None:
    """The Agent's tasks' ends told to its invoker's watcher: its hook added once an Agent (Strands' hooks aren't
    removed), its session the run's."""
    if native not in _WATCHED:
        native.hooks.add_callback(AfterToolCallEvent, _returned)
    _WATCHED[native] = (invoker, key)


def _returned(event: AfterToolCallEvent) -> None:
    """A tool has returned: where it's a background task's (its call's id a task's `tool_use_id`, in the Agent's
    state), its end looked for, on the engine's loop, where Strands runs it."""
    watched = _WATCHED.get(event.agent)
    call = (event.tool_use or {}).get("toolUseId")
    if watched is None or watched[0].woken is None or not any(
            task.get("tool_use_id") == call for task in event.agent.state.get(TASKS) or []):
        return
    asyncio.get_running_loop().create_task(_settled(event.agent, call, *watched))


def _going_call(native: Any, call: str) -> bool:
    return any(task.get("tool_use_id") == call and task.get("status") not in ENDED
               for task in native.state.get(TASKS) or [])


async def _settled(native: Any, call: str, invoker: Any, key: tuple[str, str]) -> None:
    """The task's end, once its plugin has it in the Agent's state (some ms after its tool returns; SETTLES at
    most, a look each 10 ms: Strands has no public event of it), told on a thread of its own. Told then anyway: the
    platform's turn is refused if nothing has ended, and a run's end looks again."""
    until = asyncio.get_running_loop().time() + SETTLES
    while _going_call(native, call) and asyncio.get_running_loop().time() < until:  # noqa: ASYNC110  # no event
        await asyncio.sleep(0.01)
    if invoker.woken is not None and call in _ended(native):  # not cancelled: a person's stop starts no turn
        threading.Thread(target=invoker.woken, args=key, name=f"woken {key[1]}", daemon=True).start()


def _halted(native: Any) -> bool:
    """A run stopped, as it ends: whether it left background tasks undelivered (a run let end gives each task's end
    before it does: `wait_for_completion`), so the stop cut it short, though Strands ends it as its model's turn
    (`end_turn`). A task is run on its run's event loop (`in_process/_manager.py:301-308`), the engine's, kept
    (`_LOOP`), so it outlives the run unless cancelled; one not ended yet is cancelled here by Strands' own cancel
    (its plugin's tool, called directly and unrecorded, the person's word and not the model's:
    `_background_tasks.py:132-160`), a tool's code that doesn't watch its cancel signal running on, its result not
    given. The Agent's state is kept, so the
    session's next run gives the model each task's end. In the run's own thread, after it: not as the stop comes,
    which would end the wait as tasks settling, and the run go on."""
    tasks = native.state.get(TASKS) or []
    for task in tasks:
        if task.get("status") not in ENDED:
            getattr(native.tool, MANAGE)(mode="cancel", task_id=task["task_id"], record_direct_tool_call=False)
    if tasks:
        _kept(native)
    return bool(tasks)


def _heard(native: Any) -> deque:
    """The tools' activity of the run starting on this Agent, from each message as Strands adds it to the
    conversation (its MessageAddedEvent): the model's calls, the tools' results, and what's added for the run to go
    on with (a background task's result, as its plugin delivers it; a durable run's calls run first). Its hook is added
    once an Agent (Strands' hooks aren't removed), and hears for the run in progress on it (an Agent runs one at a
    time); what was there as the Agent was made isn't heard."""
    if native not in _HEARD:
        native.hooks.add_callback(MessageAddedEvent, _added)
    _HEARD[native] = deque()
    return _HEARD[native]


def _added(event: MessageAddedEvent) -> None:
    heard = _HEARD.get(event.agent)
    if heard is not None:
        heard.extend(_activity(event.message, event.agent))


def _new(heard: deque, said: set) -> Iterator[ToolCall | ToolResult]:
    """What's been heard since, each call and result once (a message Strands merges into the last is added again):
    a call run in the background, its two results (what the model was told at once, then its own)."""
    while heard:
        piece = heard.popleft()
        once = (type(piece), piece.id, getattr(piece, "background", False))
        if once not in said:
            said.add(once)
            yield piece


def _activity(message: Mapping[str, Any], native: Any) -> Iterator[ToolCall | ToolResult]:
    """The tools' activity in a message of the run's: the model's calls (each `toolUse` of its own message, given as
    the model's turn ends, before they run), and the tools' results (each `toolResult` of the message they make).
    A call the Agent's background tasks run (a task of its plugin's, kept in the Agent's state till it's delivered,
    whatever made it one: `always`, or the model's choice) is answered at once: that result, `background`. Its own
    comes when the task's done, as the call and result the plugin adds (`get`, the task's id its call's:
    `_deliver_ready`, `_background_tasks.py:373-423`): given as the call's own result, by the task's `tool_use_id`,
    its status (completed, or failed or cancelled: an error) and content (the tool's, or the failure's message). A
    `get` the model makes is a call as any."""
    for block in message.get("content") or ():
        if "toolUse" in block and message.get("role") == "assistant":
            used = block["toolUse"]
            given = used.get("input")
            if _delivering(used):
                continue
            yield ToolCall(used["toolUseId"], used["name"], dict(given) if isinstance(given, Mapping) else
                           {"input": given})
        elif "toolResult" in block:
            done = block["toolResult"]
            blocks, status = done.get("content") or [], done.get("status") or "success"
            task = _delivered(done)
            if task is not None:
                failed = task.get("status") != "completed"
                yield ToolResult(task["tool_use_id"], "error" if failed else "success",
                                 (task.get("error") or {}).get("message") or task.get("status") if failed
                                 else _content(blocks[1:]))
            else:
                tasks = native.state.get(TASKS) or []
                yield ToolResult(done["toolUseId"], status, _content(blocks), background=status == "success" and any(
                    task.get("tool_use_id") == done["toolUseId"] for task in tasks))


def _delivering(used: Mapping[str, Any]) -> bool:
    """Whether a call is the background tasks plugin's own, delivering a task's result: a `get` whose id is the
    task's (a call the model makes has its own)."""
    given = used.get("input")
    return used.get("name") == MANAGE and isinstance(given, Mapping) and given.get("mode") == "get" \
        and given.get("task_id") == used.get("toolUseId")


def _delivered(done: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The task a result delivers, where it's the plugin's own `get`'s: its first part the task (its `task_id` the
    result's id, its `tool_use_id` the call it ran)."""
    blocks = done.get("content") or []
    task = blocks[0].get("json") if blocks and isinstance(blocks[0], Mapping) else None
    if isinstance(task, Mapping) and task.get("task_id") == done.get("toolUseId") and "tool_use_id" in task:
        return task
    return None


def _content(blocks: list[Mapping[str, Any]]) -> Any:
    """A tool result's content: its text, where it's text alone; else its parts, each `{"text"}`, `{"json"}`, or
    the kind it is (an image's or a document's bytes aren't given)."""
    if all("text" in one for one in blocks):
        return "\n".join(one["text"] for one in blocks)
    return [{"text": one["text"]} if "text" in one else {"json": one["json"]} if "json" in one
            else {"kind": next(iter(one), "")} for one in blocks]


def _output(streamed: Mapping[str, Any]) -> Iterator[ToolOutput]:
    """What a tool gives as it runs, where it's text: a tool that yields text, or a member agent (an agent as a
    tool), its text as it's written; the rest of what a member streams isn't given."""
    data, call = streamed.get("data"), (streamed.get("tool_use") or {}).get("toolUseId")
    text = data if isinstance(data, str) else data.get("data") if isinstance(data, Mapping) else \
        getattr(data, "data", None)
    if call and isinstance(text, str) and text:
        yield ToolOutput(call, text)


async def _flushed(native: Any, stream: AsyncIterator[Any]) -> AsyncIterator[Any]:
    """Strands' stream, then what its memory still has to save, saved (`MemoryManager.flush`), on the run's loop:
    as Strands' synchronous call does. Its extraction runs in the background, on its trigger's cadence; flushed, the
    run's memory is saved as it ends, so a session begun next reads it."""
    try:
        async for event in stream:
            yield event
    finally:
        manager = getattr(native, "memory_manager", None)
        if manager is not None:
            await manager.flush()


async def _invoked(native: Any, said: Any, given: Mapping[str, Any]) -> Any:
    """A run not streamed: Strands' `invoke_async`, then its memory saved (`_flushed`'s), on the run's loop."""
    try:
        return await native.invoke_async(said, **given)
    finally:
        manager = getattr(native, "memory_manager", None)
        if manager is not None:
            await manager.flush()


def _kept(native: Any) -> None:
    """The agent's state kept by its session manager, where it has one (Strands' Agent holds it as its own)."""
    manager = getattr(native, "_session_manager", None)
    if manager is not None:
        manager.sync_agent(native)



def _result(ran: Any, session_id: str, usage: Usage) -> Result:
    """Strands' result, as the DSL's; `usage`, the whole run's, over the calls a durable run is made of."""
    common = {"usage": usage, "session_id": session_id, "native": ran}
    if ran.stop_reason == "interrupt":
        pending = tuple(_pending(asked) for asked in ran.interrupts or [])
        return Result(WAITING, pending=pending, **common)
    if ran.stop_reason == "cancelled":  # session.stop(): what it did so far kept by its session manager
        return Result(STOPPED, **common)
    if ran.stop_reason.startswith("limit_"):
        return Result(LIMIT, error=ran.stop_reason, **common)
    if isinstance(ran.structured_output, BaseModel):
        return Result(ANSWERED, data=ran.structured_output.model_dump(mode="json"), **common)
    if ran.stop_reason != "end_turn":
        return Result(FAILED, error=f"the run stopped: {ran.stop_reason}", **common)
    return Result(ANSWERED, answer=str(ran).strip(), **common)


def _answered(messages: list[Mapping[str, Any]]) -> str | None:
    """The agent's last answer: its last message's text, where the conversation ends with one (not a tool's call, nor
    a person's message, nor a result given back)."""
    if not messages or messages[-1].get("role") != "assistant":
        return None
    blocks = messages[-1].get("content", [])
    if any("toolUse" in block for block in blocks):
        return None
    return "".join(block["text"] for block in blocks if "text" in block).strip() or None


def _pending(asked: Any) -> Pending:
    """An interrupt, as a call that waits: its reason's `name` and `arguments`, where it says them (the DSL's hook
    does); else the interrupt's own name, and its reason as it is."""
    reason = asked.reason if isinstance(asked.reason, Mapping) else {}
    arguments = reason.get("arguments", {} if asked.reason is None else {"reason": asked.reason})
    return Pending(asked.id, reason.get("name", asked.name), dict(arguments) if isinstance(arguments, Mapping)
                   else {"arguments": arguments})
