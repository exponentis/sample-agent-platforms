"""The run types: what a run is asked and gives, the same for every framework. Today's (agent_dsl's spec.py run
types), unchanged. Used past invoking too: the server's JSON, the build's tools (User), the spec's schemas.

- User, Result (its statuses), Usage, Pending, Decision, ToolCall, ToolOutput, ToolResult, Piece;
- SessionState (its statuses): how a session stands, read without a run;
- NotOffered; Conflict (its reasons: CONFLICTS), RunWaits; SESSION_ID.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Union

SESSION_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")


@dataclass(frozen=True)
class User:
    """Who a run serves: their id, as the app knows them. Given by the session, never by the model."""
    id: str


class NotOffered(Exception):
    """A description asks an engine for what it hasn't: said as the agent is built, never worked around. By option,
    `why` the engine lacks it, where its adapter says, and what offering it would `take` (agent_dsl.lacking)."""

    def __init__(self, engine: str, options: list[str], why: Mapping[str, str] | None = None,
                 take: Mapping[str, str] | None = None) -> None:
        self.engine, self.options = engine, sorted(options)
        self.why = {one: why[one] for one in self.options if why and one in why}
        self.take = {one: take[one] for one in self.options if take and one in take}
        said = [one + (f" ({self.why[one]})" if one in self.why else "")
                + (f" (to offer it would take {self.take[one]})" if one in self.take else "") for one in self.options]
        super().__init__(f"{engine} doesn't offer {', '.join(said)}: leave it out, or choose an engine that does "
                         "(agent_dsl.available)")

    reason = "not_offered"  # what a refusal says it was, as Conflict's


# What a session's state refuses now, by its reason: another call of the session's in progress; a run (or a background
# task) of the session's still going, to stop first; a message while a run waits for a person; a decision with no run
# waiting, a recovery with none cut short, a turn with no message with no background task ended.
BUSY, IN_PROGRESS, RUN_WAITS = "busy", "in_progress", "run_waits"
NOTHING_WAITS, NOTHING_CUT_SHORT, NOTHING_ENDED = "nothing_waits", "nothing_cut_short", "nothing_ended"
CONFLICTS = (BUSY, IN_PROGRESS, RUN_WAITS, NOTHING_WAITS, NOTHING_CUT_SHORT, NOTHING_ENDED)


class Conflict(LookupError):
    """What the session's state refuses now (a server's 409): `reason`, one of CONFLICTS, for a caller to act on;
    its text, why, for a person. Raised by the DSL and a framework's runner alike: no LookupError of anything else's
    (a KeyError, a model's) is taken for one."""

    def __init__(self, reason: str, why: str) -> None:
        if reason not in CONFLICTS:
            raise ValueError(f"a conflict's reason is one of {CONFLICTS}, not {reason!r}")
        self.reason = reason
        super().__init__(why)


class RunWaits(Conflict):
    """A person's message to a session whose run waits for their decision on its calls: refused, nothing run, the
    run still waiting (it goes on by `resume`). What the framework would do with the message isn't asked: some run
    the waiting call undecided, some drop it, some keep both."""

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        super().__init__(RUN_WAITS, f"a run waits in the session {session_id!r}: decide on its calls before a new "
                                    "message")


@dataclass(frozen=True)
class Pending:
    """A tool's call that waits for a person: its `id`, the tool's `name`, and the `arguments` the model gave."""
    id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class ToolCall:
    """A tool's call, as the model made it (streamed before it runs, so a call that will wait is seen first): its
    `id`, the tool's `name`, and the `arguments` the model gave."""
    id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class ToolOutput:
    """What a tool gives as it runs, before its result (a member agent's text, a tool that yields): its call's `id`,
    and the text."""
    id: str
    data: str


@dataclass(frozen=True)
class ToolResult:
    """A tool's call, done: its `id`, its `status` (`success`, or `error`: it failed, or was turned down), and its
    `content`: its text; or, where it gave more than text, its parts, each `{"text"}`, `{"json"}` or what else it was
    (`{"kind"}`). `background`: the call goes on in the background, where the engine runs tools so: this is what the
    model was told at once (the engine's acknowledgment, the run going on); the call's own result comes later, a
    ToolResult of the same `id`, not `background`."""
    id: str
    status: str
    content: Any
    background: bool = False


@dataclass(frozen=True)
class Decision:
    """What a person said of a pending call: approved (with `arguments` of their own, where the engine lets them be
    edited), or denied, with why."""
    approved: bool
    arguments: Mapping[str, Any] | None = None
    why: str = "A person turned it down."


@dataclass(frozen=True)
class Usage:
    """What a run's model calls took: tokens; `cost`, where the engine says it."""
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float | None = None


ANSWERED, WAITING, LIMIT, FAILED, STOPPED = "answered", "waiting", "limit", "failed", "stopped"


@dataclass(frozen=True)
class Result:
    """How a run ended. `status`: answered; waiting (calls wait for a person: `pending`); limit (a limit ended it;
    `answer`, if the engine gave one); failed (`error`); stopped (`session.stop()` ended it, by the framework's own
    cancel: the session kept as the framework left it).
    `data`, the answer fitting the agent's `answer` model, as a dict. `native`, the engine's own result, as it gave
    it: whatever isn't here is there."""
    status: str
    answer: str | None = None
    data: dict | None = None
    pending: tuple[Pending, ...] = ()
    usage: Usage = Usage()
    session_id: str | None = None
    run_id: str | None = None
    error: str | None = None
    native: Any = field(default=None, compare=False, repr=False)


Piece = Union[str, ToolCall, ToolOutput, ToolResult, Result]  # noqa: UP007  # what a stream gives, Result last


IDLE, RUNNING, CUT_SHORT = "idle", "running", "cut_short"  # and WAITING, as a result's


@dataclass(frozen=True)
class SessionState:
    """How a session stands, read without a run, from what its framework keeps of it. `status`: idle (no run going:
    a new message runs); running (a call of the session's in progress in this process); waiting (a run waits for a
    person's decision on `pending`); cut_short (a run's process went mid-run: `recover` goes on with it). `answer`,
    the agent's last answer, where the framework keeps one; `tasks`, its background tasks still running here. How the
    last run ended (answered, stopped, a limit) isn't kept by every framework, so isn't here."""
    status: str
    pending: tuple[Pending, ...] = ()
    answer: str | None = None
    tasks: bool = False
