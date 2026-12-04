"""A runner of no framework, for testing what calls the DSL (invocations.py, server.py): it has every group, records
each call it's asked (its name, the person, the session, what it was given), and gives back what the test set:
`result` (its session id the call's), and for a stream `pieces` before it. `raises`: raised by the next call, as it's
made (a stream's, as its first piece is read, as a framework's is). The values are the DSL's own run types, the same a
framework's runner gives. And `Plain`: a runner with no group (it only runs and resumes)."""
from __future__ import annotations

import threading
from collections.abc import Iterator, Mapping
from dataclasses import replace
from typing import Any

from invoke_dsl import Agent
from run_types import Decision, Result, SessionState, User


class FakeRunner:
    framework = "fake"

    def __init__(self, result: Result | None = None, pieces: tuple[Any, ...] = ()) -> None:
        self.result = result or Result("answered", answer="Hi.")
        self.pieces = pieces
        self.raises: BaseException | None = None
        self.calls: list[tuple[Any, ...]] = []
        self.held = 0  # sessions held with tasks running (`holding`)
        self.blocking: threading.Event | None = None  # given: a run waits for it (or for its stop)
        self.state_is = SessionState("idle", answer="Hi.")  # what `state` gives

    def supports(self, agent: Any) -> frozenset[str]:
        return frozenset({"stream", "stop", "durable", "end", "delete", "approve", "approve.edit"})

    def _called(self, name: str, user: User, session_id: str, *given: Any) -> None:
        self.calls.append((name, user.id, session_id, *given))
        if self.raises is not None:
            raised, self.raises = self.raises, None
            raise raised

    def _ended(self, session_id: str) -> Result:
        return replace(self.result, session_id=session_id)

    def _streamed(self, name: str, user: User, session_id: str, *given: Any) -> Iterator[Any]:
        self._called(name, user, session_id, *given)
        yield from self.pieces
        yield self._ended(session_id)

    def run(self, agent: Any, user: User, session_id: str, message: str) -> Result:
        self._called("run", user, session_id, message)
        if self.blocking is not None:
            stopped = self.blocking.wait(10)
            return Result("stopped" if stopped else "answered", session_id=session_id)
        return self._ended(session_id)

    def resume(self, agent: Any, user: User, session_id: str, decisions: Mapping[str, Decision]) -> Result:
        self._called("resume", user, session_id, dict(decisions))
        return self._ended(session_id)

    def stream(self, agent: Any, user: User, session_id: str, message: str) -> Iterator[Any]:
        return self._streamed("stream", user, session_id, message)

    def resume_stream(self, agent: Any, user: User, session_id: str, decisions: Mapping[str, Decision]
                      ) -> Iterator[Any]:
        return self._streamed("resume_stream", user, session_id, dict(decisions))

    def state(self, agent: Any, user: User, session_id: str) -> SessionState:
        self._called("state", user, session_id)
        return self.state_is

    def stop(self, agent: Any, user: User, session_id: str, tasks: bool = True) -> bool:
        self._called("stop", user, session_id, tasks)
        if self.blocking is not None:
            self.blocking.set()
        return True

    def recover(self, agent: Any, user: User, session_id: str) -> Result:
        self._called("recover", user, session_id)
        return self._ended(session_id)

    def recover_stream(self, agent: Any, user: User, session_id: str) -> Iterator[Any]:
        return self._streamed("recover_stream", user, session_id)

    def end(self, agent: Any, user: User, session_id: str) -> bool:
        self._called("end", user, session_id)
        return True

    def delete(self, agent: Any, user: User, session_id: str) -> bool:
        self._called("delete", user, session_id)
        return False  # it had no sandbox: deleted all the same

    def stop_task(self, agent: Any, user: User, session_id: str, call: str) -> bool:
        self._called("stop_task", user, session_id, call)
        return True

    def wake_stream(self, agent: Any, user: User, session_id: str) -> Iterator[Any]:
        return self._streamed("wake_stream", user, session_id)

    def watch(self, ended: Any) -> None:
        pass

    def holds(self, user: str, session_id: str) -> bool:
        return False

    def holding(self) -> int:
        return self.held

    def tasks_ended(self, user: str, session_id: str) -> bool:
        return False

    def close(self) -> None:
        pass


class Plain:
    """A runner that only runs, resumes and reads a state: none of the groups."""
    framework = "plain"

    def supports(self, agent: Any) -> frozenset[str]:
        return frozenset()

    def run(self, agent: Any, user: User, session_id: str, message: str) -> Result:
        return Result("answered", answer="Hi.", session_id=session_id)

    def resume(self, agent: Any, user: User, session_id: str, decisions: Mapping[str, Decision]) -> Result:
        return Result("answered", answer="Hi.", session_id=session_id)

    def state(self, agent: Any, user: User, session_id: str) -> SessionState:
        return SessionState("idle")

    def close(self) -> None:
        pass


def agent_of(runner: Any) -> Agent:
    """An Agent on the runner, its native agent nothing: by Agent's own constructor (from_native's, internal), a
    fake runner being no framework's."""
    return Agent(runner, object())
