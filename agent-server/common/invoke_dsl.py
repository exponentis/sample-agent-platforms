"""The invoke DSL: the one way any native agent is run, whatever its framework. Today's run side
(deployment.py's Agent, its serving half, Runner, Session and Stream), ported: the Agent holds its framework's runner
and the native agent (as the framework's runner takes it: StrandsNative, ...), and hands the native agent to the
runner with each call; nothing points back.

    server ──> invocations ──> Agent ──> Session ──> Runner[A] ──> A       (A: StrandsNative, ...)

- Agent[A]: a native agent ready to talk to and to serve: Agent(runner, native, traces=None), or
  Agent.from_native(framework, native, **own); its session(), as_function(), as_stream(), as_app(), stop_all(),
  close();
- Session[A]: a person's conversation with it, one call at a time (Busy), its state read without a run (`state`);
  Stream: a run's pieces, then its result;
- Runner[A]: what every framework's runner has (run, resume, state, close), and its groups, each a small protocol a
  runner has or hasn't as a whole: Streams, Stops, Recovers, RecoversStreamed, Ends, Deletes, Background, Apps;
  FEATURES, each group's name as NotOffered says it.

The run types are run_types.py's, the trace context traces.py's; a runner's helpers, runner_helpers.py's.
"""
from __future__ import annotations

import contextlib
import importlib
import logging
import threading
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable
from uuid import uuid4

from run_types import (BUSY, RUNNING, SESSION_ID, Conflict, Decision, NotOffered, Pending, Piece, Result, SessionState,
                       User)
from traces import running

A = TypeVar("A")
LOG = logging.getLogger("invoke_dsl")
READ_WAIT = 30.0  # seconds a call waits for a state read of its session before it's refused busy

A_in = TypeVar("A_in", contravariant=True)  # a framework's agent, as a runner takes it


@runtime_checkable
class Runner(Protocol[A_in]):
    """What every framework's runner has."""
    framework: str

    def supports(self, agent: A_in) -> frozenset[str]:
        """What it offers of the agent: today's runner's `supports` (stream, stop, end, delete, durable, approve,
        approve.edit, ...), the agent's own where it decides (OpenHands' end and delete, given its `released`)."""
        ...

    def run(self, agent: A_in, user: User, session_id: str, message: str) -> Result:
        """`message`, the person's, answered in the session, by the framework's own run."""
        ...

    def resume(self, agent: A_in, user: User, session_id: str, decisions: Mapping[str, Decision]) -> Result:
        """The run that waits in the session, gone on with what a person decided, by call id. A pending call no one
        decided on is denied."""
        ...

    def state(self, agent: A_in, user: User, session_id: str) -> SessionState:
        """How the session stands, from what the framework keeps of it, read without a run: a run waiting (its
        pending calls), one cut short, or none going (idle); the agent's last answer, where it keeps one. Called with
        no call of the session's in progress in this process (Session's), so never `running`, nor `tasks` (Session
        says both)."""
        ...

    def close(self) -> None:
        """What it holds in this process, let go of: runs in progress, sessions held for their background tasks."""
        ...


@runtime_checkable
class Streams(Protocol[A_in]):
    """FEATURE stream: a run's pieces as the framework gives them (text as str, ToolCall, ToolOutput, ToolResult),
    its Result last."""

    def stream(self, agent: A_in, user: User, session_id: str, message: str) -> Iterator[Piece]: ...

    def resume_stream(self, agent: A_in, user: User, session_id: str, decisions: Mapping[str, Decision]
                      ) -> Iterator[Piece]:
        """A run that waits, gone on with as `resume` does, streamed. LookupError, as it's read, with none waiting."""
        ...


@runtime_checkable
class Stops(Protocol[A_in]):
    """FEATURE stop: the session's run in progress in this process, stopped by the framework's own cancel."""

    def stop(self, agent: A_in, user: User, session_id: str, tasks: bool = True) -> bool:
        """Whether a run of the session's was in progress here. With `tasks` False, its background tasks kept going
        (only a runner that's also Background takes it)."""
        ...


@runtime_checkable
class Recovers(Protocol[A_in]):
    """FEATURE durable: a run cut short (its process gone), gone on with from its last saved step."""

    def recover(self, agent: A_in, user: User, session_id: str) -> Result:
        """LookupError, if no run of the session's was cut short."""
        ...


@runtime_checkable
class RecoversStreamed(Protocol[A_in]):
    """A recovery streamed, where the framework streams one; else Session gives `recover`'s Result alone."""

    def recover_stream(self, agent: A_in, user: User, session_id: str) -> Iterator[Piece]: ...


@runtime_checkable
class Ends(Protocol[A_in]):
    """FEATURE end: the session's sandbox released now; its conversation kept."""

    def end(self, agent: A_in, user: User, session_id: str) -> bool:
        """Whether it had a sandbox. LookupError while a run of the session's is in progress here."""
        ...


@runtime_checkable
class Deletes(Protocol[A_in]):
    """FEATURE delete: the session ended, and what the framework kept of it deleted by its own call."""

    def delete(self, agent: A_in, user: User, session_id: str) -> bool:
        """Whether it had a sandbox. LookupError while a run of the session's is in progress here."""
        ...


@runtime_checkable
class Background(Protocol[A_in]):
    """FEATURE background: tool calls the framework runs past a run's end (Strands'). The first two a Session calls;
    the last four the server does, to route a session's next turn and keep the process up while tasks run."""

    def stop_task(self, agent: A_in, user: User, session_id: str, call: str) -> bool:
        """The task running the call `call` cancelled, the run in progress going on. Whether one was running here."""
        ...

    def wake_stream(self, agent: A_in, user: User, session_id: str) -> Iterator[Piece]:
        """A turn with no message, for tasks that have ended: their results given to the agent, its follow-up
        streamed. LookupError, as it's read, with none ended."""
        ...

    def watch(self, ended: Callable[[str, str], None]) -> None:
        """`ended(user, session)`, told as a task has ended."""
        ...

    def holds(self, user: str, session_id: str) -> bool:
        """Whether this process has the session: a run, or tasks."""
        ...

    def holding(self) -> int:
        """How many sessions have tasks running here."""
        ...

    def tasks_ended(self, user: str, session_id: str) -> bool:
        """Whether one of the session's tasks has ended, not given to the agent yet."""
        ...


@runtime_checkable
class Apps(Protocol[A_in]):
    """FEATURE app: the agent on the framework's own server (Agno's, ADK's), as that server's app, run as any is."""

    def as_app(self, agent: A_in, **settings: Any) -> Any:
        """Its API, session ids and how callers are told apart are the framework's; `settings`, that server's."""
        ...


# each group, by the name NotOffered says
FEATURES: dict[type, str] = {Streams: "stream", Stops: "stop", Recovers: "durable", Ends: "end", Deletes: "delete",
                             Background: "background", Apps: "app"}


# OPEN (each kind twice): run/stream, resume/resume_stream, recover/recover_stream: kept, as today. Whether a runner
#   that streams gives only the stream (run then reads it to its end) is still to settle.
# OPEN (the server's four): watch, holds, holding and tasks_ended take no agent, as today. With one runner per
#   framework, two agents of one framework in one process would share them: should they take the agent (and
#   `ended` be told its id)?

# ═══ Session ══════════════════════════════════════════════════════════════════════════════════════════════════════════

_DONE = object()


class Busy:
    """The sessions with a call in progress in this process, by (user, session id): a run, a stream, a resume, a
    recovery, a turn woken, an end or a delete; or a state read (`reading`). One at a time: a call while another's in
    progress is refused at once (Conflict, busy), never run beside it (both would write the session's conversation);
    a call while a state read is, waits for it (READ_WAIT at most: a read takes a moment), so a client reading how its
    session stands never makes its own next call fail. A stop isn't one: it reaches the call in progress. An Agent's;
    on another worker, nothing says so here (the host routes a session to one)."""

    def __init__(self) -> None:
        self._now: dict[tuple[str, str], bool] = {}  # each session held: whether by a state read
        self._free = threading.Condition()

    @contextlib.contextmanager
    def claimed(self, user: str, session_id: str, reading: bool = False) -> Iterator[None]:
        key = (user, session_id)
        with self._free:
            if not self._free.wait_for(lambda: self._now.get(key) is not True, timeout=READ_WAIT):
                raise Conflict(BUSY, f"the session {session_id!r} is being read: try again")
            if key in self._now:
                raise Conflict(BUSY, f"the session {session_id!r} has a call in progress: wait for its answer, or "
                                     "stop it")
            self._now[key] = reading
        try:
            yield
        finally:
            with self._free:
                del self._now[key]
                self._free.notify_all()

    def now(self) -> list[tuple[str, str]]:
        """The sessions with a call in progress (or a state read), now."""
        with self._free:
            return list(self._now)


class Session(Generic[A]):
    """A person's conversation with an agent, for as long as a request lasts. One call at a time, in this process
    (`busy`, the Agent's): a second, while one is in progress, LookupError; on another worker, it's the host's to
    route a session to one."""

    def __init__(self, runner: Runner[A], native: A, user: User, session_id: str, busy: Busy | None = None) -> None:
        self.runner, self.native, self.user, self.id = runner, native, user, session_id
        self.last: Result | None = None
        self._busy = busy or Busy()

    def _claimed(self, reading: bool = False) -> contextlib.AbstractContextManager[None]:
        return self._busy.claimed(self.user.id, self.id, reading)

    def _has(self, group: type) -> Any:
        """The runner, where it has the group's methods; else NotOffered, by the group's feature."""
        if not isinstance(self.runner, group):
            raise NotOffered(self.runner.framework, [FEATURES[group]])
        return self.runner

    def run(self, message: str) -> Result:
        """`message`, the person's, answered in this session, by the framework's own run."""
        with self._claimed(), running(self.user.id, self.id):
            self.last = self.runner.run(self.native, self.user, self.id, message)
        return self.last

    def stream(self, message: str) -> Stream:
        """`message`, answered as `run` answers it, its text given as the framework writes it: read the pieces,
        then `result`. NotOffered, on a framework that doesn't stream (`available("stream")`)."""
        runner = self._has(Streams)
        return Stream(self._running(lambda: runner.stream(self.native, self.user, self.id, message)), self)

    def resume(self, *, approve: Any = (), deny: Any = (), decisions: Mapping[str, Decision] | None = None
               ) -> Result:
        """The run that waits in this session, gone on with what a person decided: `approve` and `deny`, pending
        calls (or their ids); or `decisions`, by call id, for an approval with edited arguments or a reason. A
        pending call no one decided on is denied."""
        decided = self._decided(approve, deny, decisions)
        with self._claimed(), running(self.user.id, self.id):
            self.last = self.runner.resume(self.native, self.user, self.id, decided)
        return self.last

    def _decided(self, approve: Any, deny: Any, decisions: Mapping[str, Decision] | None) -> dict[str, Decision]:
        """What was decided, by call id; arguments of a person's own refused where the framework hasn't them
        (`approve.edit`)."""
        said = _decided(approve, deny, decisions)
        edited = any(one.approved and one.arguments is not None for one in said.values())
        if edited and "approve.edit" not in self.runner.supports(self.native):
            raise NotOffered(self.runner.framework, ["approve.edit"])
        return said

    def stop(self, tasks: bool = True) -> bool:
        """The run this session has in progress in this process (a run, a stream or a resume, called on another
        thread: another request), stopped by the framework's own cancel, at its own point: at once, its next step,
        or once a tool already running returns (no framework stops a running tool). The run ends `stopped`, the
        session kept as the framework leaves it, and its next run goes on from there. False, if no run of the
        session's is in progress here: on another worker, it's the host's to route the stop there. NotOffered, on
        a framework that can't stop a run (`available("stop")`). With `tasks` False, its background tasks kept going
        (a person's next message, sent now): NotOffered where there are none (`background`)."""
        runner = self._has(Stops)
        if not tasks:
            self._has(Background)
            return runner.stop(self.native, self.user, self.id, tasks=False)
        return runner.stop(self.native, self.user, self.id)

    def stop_task(self, call: str) -> bool:
        """The background task running the call `call` (its id) stopped by the framework's own cancel, the run in
        progress, if any, going on; its result (cancelled) given to the agent at the session's next run. Whether one
        was running in this process. NotOffered, where there are none (`background`)."""
        return self._has(Background).stop_task(self.native, self.user, self.id, call)

    def stream_wake(self) -> Stream:
        """A turn of the session with no message, for its background tasks that have ended: their results given
        to the agent, and its follow-up streamed. LookupError, as it's read, with none ended; NotOffered where there
        are none (`background`)."""
        runner = self._has(Background)
        return Stream(self._running(lambda: runner.wake_stream(self.native, self.user, self.id)), self)

    def end(self) -> bool:
        """The session's sandbox released now, as after its idle time (its microVM terminated, its E2B sandbox
        paused, its Sandbox on Kubernetes suspended): its conversation kept, so a later run goes on from it, in a
        sandbox made again. Whether it had one. A LookupError while a run of the session's is in progress in this
        process (on another worker, nothing says so here); NotOffered, on a framework that can't (`end`)."""
        runner = self._has(Ends)
        with self._claimed():
            return runner.end(self.native, self.user, self.id)

    def delete(self) -> bool:
        """The session ended, its sandbox's files with it, and what the framework kept of it deleted by its own
        call (its conversation, a durable run's steps): it can't be gone on with. A person's memory, theirs across
        sessions, is kept. Whether it had a sandbox. As `end` refuses, and NotOffered (`delete`)."""
        runner = self._has(Deletes)
        with self._claimed():
            return runner.delete(self.native, self.user, self.id)

    def state(self) -> SessionState:
        """How the session stands now, read without a run: `running`, while a call of the session's is in progress
        in this process (another request's); else what the framework keeps of it (the runner's `state`): a run
        waiting with its pending calls, one cut short, or idle, and the agent's last answer. `tasks`, its background
        tasks still running here (where the framework has them). Claimed while it's read (the framework's session
        opened by one at a time): a call that comes meanwhile waits for it (Busy's)."""
        with contextlib.ExitStack() as held:
            try:
                held.enter_context(self._claimed(reading=True))
            except Conflict:  # a call in progress: what it'll give is its own answer
                return SessionState(RUNNING)
            tasks = isinstance(self.runner, Background) and self.runner.holds(self.user.id, self.id)
            read = self.runner.state(self.native, self.user, self.id)
            return SessionState(read.status, read.pending, read.answer, tasks)

    def recover(self) -> Result:
        """The session's run that was cut short (its process gone: a crash, a deploy), gone on with from its last
        saved step, by the framework's own call. For an agent that's `durable` (NotOffered, on a framework that has
        no such runs). LookupError, if no run of the session's was cut short; one waiting for a person goes on by
        `resume`."""
        runner = self._has(Recovers)
        with self._claimed(), running(self.user.id, self.id):
            self.last = runner.recover(self.native, self.user, self.id)
        return self.last

    def stream_resume(self, *, approve: Any = (), deny: Any = (), decisions: Mapping[str, Decision] | None = None
                      ) -> Stream:
        """The run that waits, gone on with as `resume` does, its text given as the framework writes it, as
        `stream` gives it. NotOffered, on a framework that doesn't stream. With no run waiting, LookupError, as it's
        read."""
        runner = self._has(Streams)
        decided = self._decided(approve, deny, decisions)
        return Stream(self._running(lambda: runner.resume_stream(self.native, self.user, self.id, decided)), self)

    def stream_recover(self) -> Stream:
        """The run cut short, gone on with as `recover` does, its text and the tools' activity given as `stream`
        gives them; on a framework that doesn't stream a recovery, its result alone (a Stream with no pieces).
        NotOffered as `recover`; with no run cut short, LookupError, as it's read."""
        runner = self._has(Recovers)
        if isinstance(runner, RecoversStreamed):
            return Stream(self._running(lambda: runner.recover_stream(self.native, self.user, self.id)), self)

        def recovered() -> Iterator[Result]:
            yield runner.recover(self.native, self.user, self.id)

        return Stream(self._running(recovered), self)

    def _running(self, made: Callable[[], Iterator[Any]]) -> Iterator[Any]:
        """A stream's pieces (`made`, as it's first read), each made while the run's person and session are set, for
        the traces; the session claimed from its first piece to its last. A reader that stops early (a client's
        connection dropped: the stream closed) leaves the run to go on to its end, here, its session held till then,
        as a run's is: what it gives is let go of, what it raises logged (no one is left to tell)."""
        with self._claimed():
            with running(self.user.id, self.id):
                pieces = made()
            try:
                while True:
                    with running(self.user.id, self.id):
                        piece = next(pieces, _DONE)
                    if piece is _DONE:
                        return
                    yield piece
            except GeneratorExit:
                try:
                    while True:
                        with running(self.user.id, self.id):
                            if next(pieces, _DONE) is _DONE:
                                break
                except Exception:  # its reader gone: said in the log
                    LOG.exception("a run of the session %r, its stream's reader gone, failed", self.id)
                raise


class Stream:
    """A run's text, as it's written: iterate for its pieces; then `result`, how the run ended (None till then).
    The pieces are what the model writes, in order: where it speaks before it calls a tool, that too. `pieces()`:
    the same, with the tools' activity between, where the framework gives it (ToolCall, ToolOutput, ToolResult):
    one or the other read, not both."""

    def __init__(self, pieces: Iterator[Any], session: Session[Any]) -> None:
        self._pieces, self._session = pieces, session
        self.result: Result | None = None

    def __iter__(self) -> Iterator[str]:
        for piece in self.pieces():
            if isinstance(piece, str):
                yield piece

    def pieces(self) -> Iterator[Any]:
        try:
            for piece in self._pieces:
                if isinstance(piece, Result):
                    self.result = self._session.last = piece
                elif piece:
                    yield piece
        finally:  # closed early: the run's own pieces closed too, at once (its run goes on, Session._running)
            _close(self._pieces)


def _close(pieces: Iterator[Any]) -> None:
    """An iterator's close, where it has one (a generator's)."""
    close = getattr(pieces, "close", None)
    if close is not None:
        close()


def _decided(approve: Any, deny: Any, decisions: Mapping[str, Decision] | None) -> dict[str, Decision]:
    said: dict[str, Decision] = dict(decisions or {})
    said |= {_id(one): Decision(True) for one in approve}
    said |= {_id(one): Decision(False) for one in deny}
    return said


def _id(call: Pending | str) -> str:
    return call.id if isinstance(call, Pending) else call


# ═══ Agent ════════════════════════════════════════════════════════════════════════════════════════════════════════════

# each framework's runner and native agent type, by its name (Agent.from_native): imported as asked, a framework's own
# package being only where it's used. Today's found a framework's Invoker by its module's name.
FRAMEWORKS: dict[str, tuple[str, str, str]] = {
    "strands": ("strands_invoker", "StrandsInvoker", "StrandsNative"),
    "openhands": ("openhands_invoker", "OpenHandsInvoker", "OpenHandsNative"),
}


class Agent(Generic[A]):
    """A native agent, ready to talk to and to serve: `Agent.from_native(...)` (later, `Agent.from_config(...)`, the
    build making the native agent). It holds its framework's runner (one may run several agents) and the native agent
    as that runner takes it (StrandsNative, ...), handed to the runner with each call and never given back; `traces`,
    where its spans go, flushed as it closes. Today's Agent, its serving half: `engine`, the framework's name;
    `supports`, what it offers (as today's: `background` isn't said there, `background` is)."""

    def __init__(self, runner: Runner[A], native: A, traces: Any = None) -> None:
        """Internal: an Agent is made by `from_native` (or `from_config`), not called directly."""
        self.runner, self._native, self.traces = runner, native, traces
        self.busy = Busy()  # the sessions with a call in progress here
        self.engine = runner.framework
        self.supports = frozenset(runner.supports(native) | ({"app"} if isinstance(runner, Apps) else set()))

    @classmethod
    def from_native(cls, framework: str, native: Any, *, traces: Any = None, runner: Any = None, **own: Any
                    ) -> Agent[Any]:
        """A framework's own agent, built in its own code, invoked by the framework's runner. `native`, the native
        agent: raw, as the framework's native type takes it (Strands: a function of a person's session giving its
        Agent), with `own`, what else that type takes (Strands: limits, goal, began, ended, sample; `id`, the
        framework's name unless given); or already of that type (a StrandsNative), used as it is. `runner`, the
        framework's, where the process makes it with what it has (Strands' sandboxes, or one shared by its agents);
        else a new one. `traces`, where its spans go."""
        if framework not in FRAMEWORKS:
            raise NotImplementedError(f"{framework}'s agents of its own aren't invoked yet")
        module, runner_type, native_type = FRAMEWORKS[framework]
        kinds = importlib.import_module(module)
        if runner is not None and runner.framework != framework:
            raise TypeError(f"a {runner.framework} runner can't run a {framework} agent")
        if isinstance(native, getattr(kinds, native_type)):
            if own:
                raise TypeError(f"{', '.join(own)}: the {native_type}'s own, given as it was made")
        else:
            own.setdefault("id", framework)
            native = getattr(kinds, native_type)(native=native, **own)
        return cls(runner or getattr(kinds, runner_type)(), native, traces)

    @property
    def background(self) -> Any:
        """Its background tasks, where its framework runs them past a run (Strands'): `watch(ended)`, told `(user,
        session)` as one has ended (for a turn of the session, `Session.stream_wake`); `holds(user, session)`,
        whether this process has the session (a run, or tasks); `holding()`, the sessions with tasks running here;
        `tasks_ended(user, session)`, whether one has ended not given to the agent yet. None, on the others."""
        return self.runner if isinstance(self.runner, Background) else None

    def session(self, user_id: str, session_id: str | None = None) -> Session[A]:
        """The person's session: the one `session_id` names, opened again; or, with none, a new conversation, its
        id made here. The caller keeps the id, to come back. An id is letters, digits, `.`, `_` and `-`, at most
        128: it's part of what the frameworks name files and rows by, and may come from outside."""
        if not user_id:
            raise ValueError("a session is a person's: user_id")
        if session_id is not None and not SESSION_ID.fullmatch(session_id):
            raise ValueError(f"a session's id is letters, digits, '.', '_' and '-', at most 128: not {session_id!r}")
        return Session(self.runner, self._native, User(user_id), session_id or uuid4().hex, self.busy)

    def stop_all(self) -> int:
        """Every run in progress in this process asked to stop, as a person's stop asks (the process is ending): each
        ends `stopped`, at its framework's own point, answering the call that started it. How many were asked."""
        if not isinstance(self.runner, Stops):
            return 0
        return sum(bool(self.runner.stop(self._native, User(user), session_id))
                   for user, session_id in self.busy.now())

    def as_function(self) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
        """The agent as a function: an event in, a result out, both plain JSON (invocations)."""
        from invocations import as_function
        return as_function(self)

    def as_stream(self, eager: bool = True) -> Callable[[Mapping[str, Any]], Iterator[dict[str, Any]]]:
        """The agent as a function whose run's text is given as it's written: an event in, pieces and then the
        result out, plain JSON (invocations; `eager`, its refusals as it's called, else at its first piece). NotOffered,
        on a framework that doesn't stream."""
        if "stream" not in self.supports:
            raise NotOffered(self.engine, ["stream"])
        from invocations import as_stream
        return as_stream(self, eager)

    def as_app(self, **settings: Any) -> Any:
        """The agent on the framework's own server, as that server's app (Agno's: a FastAPI app), run as any is. Its
        API, its session ids and how its callers are told apart are the framework's; `settings` are that server's
        own. NotOffered, on a framework with no server of its own: `as_function` is there for those."""
        if not isinstance(self.runner, Apps):
            raise NotOffered(self.engine, ["app"])
        return self.runner.as_app(self._native, **settings)

    def close(self) -> None:
        """Let go of what the agent holds in this process: its runner's (a framework's open conversations, what's
        kept for background tasks); spans not yet sent are sent. What's kept where sessions are kept stays. Or use it
        in a `with`."""
        self.runner.close()
        if self.traces is not None:
            self.traces.flush()

    def __enter__(self) -> Agent[A]:
        return self

    def __exit__(self, *raised: object) -> None:
        self.close()


# For after the port (as today now): Session(...) skips the id check that Agent.session does; a runner handed another
# framework's agent isn't caught.
