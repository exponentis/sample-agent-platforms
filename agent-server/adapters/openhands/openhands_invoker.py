"""OpenHands' invoker: its agent type (OpenHandsNative) and its runner (OpenHandsInvoker), on the invoke
DSL. Today's Invoker (agent_dsl/engines/openhands.py), ported by .port/openhands.py: what the agent is moved to
OpenHandsNative, the runner handed it with each call; its helpers copied unchanged.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import json
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from openhands.sdk import Agent as NativeAgent
from openhands.sdk import AgentBase, LocalConversation
from openhands.sdk.conversation.response_utils import get_agent_final_response
from openhands.sdk.conversation.state import ConversationExecutionStatus as Status
from openhands.sdk.conversation.state import ConversationState
from openhands.sdk.security.risk import SecurityRisk

from run_types import (ANSWERED, CUT_SHORT, FAILED, IDLE, IN_PROGRESS, LIMIT, NOTHING_CUT_SHORT, NOTHING_WAITS, STOPPED,
                       WAITING, Conflict, Decision, NotOffered, Pending, Result, RunWaits, SessionState, ToolCall,
                       ToolResult, Usage, User)
from runner_helpers import Stops, fed

NAME = "openhands"
SERVES: contextvars.ContextVar[str] = contextvars.ContextVar("serves", default="")  # whom the run in hand serves:

@dataclass(frozen=True)
class OpenHandsNative:
    """A native OpenHands agent, as OpenHandsInvoker takes it (an Agent holds it, and hands it to the runner). `id`,
    what this process tells its runs apart by; `native(user, session_id)`, the Conversation of a person's session,
    opened for a run (OpenHands' Agent is every session's, and runs only in a conversation); `cost`, a run's budget;
    `ended(conversation, result)`, as a run ends, what it opened let go, giving its Result (None: no run ended);
    `released(user, session_id, deleting)`, the session's sandbox released (and what's kept of it deleted): given,
    `end` and `delete` are offered; `sample`, the agent each session's conversation runs; `build`, what made it, where
    the DSL's build did."""
    id: str
    native: Callable[..., Any]
    cost: float | None = None
    ended: Callable[[Any, Result | None], Result | None] | None = None
    released: Callable[[str, str, bool], bool] | None = None
    sample: Any = field(default=None, compare=False, repr=False)
    build: Any = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if isinstance(self.native, AgentBase) or not callable(self.native):
            raise TypeError("OpenHands' Agent is every session's, and runs in a conversation: give a function of a "
                            "person's session giving its Conversation")


class OpenHandsInvoker:  # Runner[OpenHandsNative], and its groups
    """Any OpenHands conversation, whoever made it and its Agent (the DSL's build, or an app's own code), run by the
    DSL's one interface (Agent, Session) by OpenHands' own: the agent's `native(user, session_id)` gives the
    Conversation of a person's session, opened for a run (an Agent alone won't do: it's every session's, and runs
    only in a conversation, which has its workspace and where it's kept). Each run is OpenHands' own loop on it
    (`send_message`, then `arun`; an agent with only its own `step`, or a server's conversation, `run`); its
    person, the conversation's tags (`user`), which its tools read (`conversation.state.tags`). A run that waits
    is the conversation waiting for confirmation (its confirmation policy), each call that waits a `Pending` (those
    its analyzer rated HIGH; with none, every call of the step): all denied, by its `reject_pending_actions`; else
    each denied one blocked by its state's `block_action`, and the rest run (arguments of a person's own: NotOffered).
    A stop is its `interrupt()` (an agent with only its `step`, its `pause()`). A durable run is its conversation,
    saved event by event where it's kept: `recover`, one that was running, reopened and run again. Its answer, the
    agent's final response; as data, where its finish tool has a `response_schema`; refused, where its critic
    refused the last. `cost`: a run's budget, of what it spends (OpenHands' is the conversation's whole). `ended
    (conversation, result)`: as a run ends, what it opened let go, giving its Result (None: no run ended). `sample`:
    the agent each session's conversation runs (`Agent.native`). `released(user, session_id, deleting)`: the
    session's sandbox released, and `deleting`, what's kept of it deleted; whether it had a sandbox. The app's, since
    only it knows where its sessions are, and OpenHands has no call for it: its conversation, opened, would open its
    workspace (a remote one, its sandbox) only to release it. Given, the session's `end` and `delete` are offered."""
    framework = NAME

    def __init__(self) -> None:
        self.stops = Stops()  # the runs in progress here, each by its conversation's interrupt (or pause)

    def supports(self, agent: OpenHandsNative) -> frozenset[str]:
        """Today's Invoker's: end and delete only where the agent has its `released`."""
        return frozenset({"stream", "stop", "approve", "durable", *(("end", "delete") if agent.released else ())})

    def _let_go(self, agent: OpenHandsNative, conversation: Any) -> None:
        """What was opened for a run that didn't end, let go."""
        if agent.ended is not None:
            agent.ended(conversation, None)

    def run(self, agent: OpenHandsNative, user: User, session_id: str, message: str) -> Result:
        return self._run(agent, user, session_id, lambda: self._opened(agent, user, session_id), message)

    def state(self, agent: OpenHandsNative, user: User, session_id: str) -> SessionState:
        """How the session stands, from its saved Conversation: opened as a run's is (its agent's tools are made only
        as a run begins: nothing started), read, and let go as an unended run's is. Waiting for confirmation, its
        pending calls (as a run's result gives them); still running with no run here, cut short (what `recover` goes
        on with); else idle, its last answer where it finished with one."""
        conversation = self._opened(agent, user, session_id)
        try:
            status = conversation.state.execution_status
            if status is Status.WAITING_FOR_CONFIRMATION:
                return SessionState(WAITING, pending=tuple(_pending(conversation)))
            if status is Status.RUNNING:
                return SessionState(CUT_SHORT)
            finished = status is Status.FINISHED
            return SessionState(IDLE, answer=(get_agent_final_response(conversation.state.events) or None)
                                if finished else None)
        finally:
            self._let_go(agent, conversation)

    def stop(self, agent: OpenHandsNative, user: User, session_id: str) -> bool:
        return self.stops.stop((agent.id, user.id, session_id))

    def stream(self, agent: OpenHandsNative, user: User, session_id: str, message: str) -> Iterator[Any]:
        """The text the model streams, as it streams it, by the conversation's token callbacks; then the Result."""
        return self._streamed(agent, lambda tokens, events: self._opened(agent, user, session_id, tokens, events), user,
                              session_id, message)

    def _opened(self, agent: OpenHandsNative, user: User, session_id: str, tokens: list[Any] | None = None,
                events: list[Any] | None = None) -> Any:
        """The session's conversation, given the run's token callbacks: as it's made, where the app's function takes
        them (`token_callbacks=`: a server's conversation, OpenHands' `RemoteConversation`, takes them only so); and
        by its `set_token_callbacks`, where it has one (its own, here). A server's conversation made by a function
        that doesn't take them streams no text: its answer comes whole, with its Result. The run's `events`, its
        callbacks (`callbacks=`, OpenHands' as a conversation is made), where the function takes them: else no tool
        activity is streamed."""
        given = {"token_callbacks": tokens} if tokens and _takes(agent.native, "token_callbacks") else {}
        held: list[Any] = []  # the conversation, once made: what `_resynced` looks at
        if _takes(agent.native, "callbacks"):
            given["callbacks"] = [*(events or ()), _resynced(held)]
        try:
            conversation = agent.native(user.id, session_id, **given)
        except Exception as failed:  # the app's function: its model, its key, its folder not had
            raise _Unopened(f"{type(failed).__name__}: {failed}") from failed
        held.append(conversation)
        if tokens and hasattr(conversation, "set_token_callbacks"):
            conversation.set_token_callbacks(tokens)
        return conversation

    def _streamed(self, agent: OpenHandsNative, opened: Callable[[list[Any], list[Any]], Any],
                  user: User, session_id: str,
                  message: str | None) -> Iterator[Any]:
        def run(give: Callable[[Any], None]) -> Result:
            said: set[tuple[str, str]] = set()  # each call and result once (a server's events may come again)
            held: list[Any] = []

            def opening() -> Any:
                held.append(opened([lambda chunk: [give(text) for text in _text(chunk)]],
                                   [lambda event: [give(piece) for piece in _activity(event, said)]]))
                return held[0]

            try:
                return self._run(agent, user, session_id, opening, message)
            finally:
                if held and hasattr(held[0], "set_token_callbacks"):
                    held[0].set_token_callbacks(None)

        return fed(run)

    def _run(self, agent: OpenHandsNative, user: User, session_id: str, opening: Callable[[], Any],
             message: str | None) -> Result:
        """OpenHands' own loop, on the person's message (none: going on with what's there), in the conversation
        `opening()` gives (what it refuses, raised: nothing waits, nothing cut short). Its stop is had from its first
        moment: one asked as its conversation is opened is taken as its run begins (_Stop). A conversation the app's
        function can't open: the run's failure, as Strands' Agent not made is."""
        stop = _Stop()
        with self.stops.running((agent.id, user.id, session_id), stop):  # from any thread
            try:
                conversation = opening()
            except _Unopened as failed:
                return Result(FAILED, session_id=session_id, error=str(failed), native=failed.__cause__)
            return self._ran(agent, user, session_id, conversation, message, stop)

    def _ran(self, agent: OpenHandsNative, user: User, session_id: str, conversation: Any, message: str | None,
             stop: _Stop) -> Result:
        if message is not None and conversation.state.execution_status is Status.WAITING_FOR_CONFIRMATION:
            self._let_go(agent, conversation)  # a message, while a run waits: its `run` would take it as approval
            raise RunWaits(session_id)
        serving = SERVES.set(user.id)
        result: Result | None = None
        try:
            before = _spent(conversation)  # OpenHands counts a conversation's whole: a run's is what it adds
            if agent.cost is not None:  # its budget is of the conversation's whole spend
                budget = before[2] + float(agent.cost)  # (conversation/request.py:473-476): a run's, so
                if getattr(getattr(type(conversation), "max_budget_per_run", None), "fset", None) is not None:
                    conversation.max_budget_per_run = budget
                else:  # its server's, in a sandbox: set by its own API (agent_server/conversation_router.py:749)
                    conversation.workspace.client.patch(f"/api/conversations/{conversation.id}",
                                                        json={"max_budget_per_run": budget}).raise_for_status()
            if message is not None:
                conversation.send_message(message)
            if _awaits(conversation):  # its async run, which its interrupt() ends at once, mid-call
                stopped = _awaited(_arun(conversation, stop))  # OpenHands' own loop
            else:  # an app's step, or its server's run (a sandbox): stopped by its pause, after the step. A pause in
                # the instant before its run sets RUNNING is lost (OpenHands' own run() overwrites PAUSED)
                stopped = not stop.taking(conversation.pause)
                if not stopped:
                    conversation.run()  # OpenHands' own loop
        except Exception as failed:  # noqa: BLE001  # the engine's own failure: said, with what it was
            result = Result(FAILED, session_id=session_id, error=f"{type(failed).__name__}: {failed}", native=failed)
        else:
            result = _result(conversation, session_id, before, stopped)
        finally:
            SERVES.reset(serving)
            if result is None:  # gone with no result (cancelled)
                self._let_go(agent, conversation)
        return agent.ended(conversation, result) if agent.ended is not None else result  # type: ignore[return-value]

    def end(self, agent: OpenHandsNative, user: User, session_id: str) -> bool:
        """The session's sandbox released, its conversation kept: a later run goes on from it in a sandbox made
        again. Whether it had one."""
        return self._released(agent, user, session_id, deleting=False)

    def delete(self, agent: OpenHandsNative, user: User, session_id: str) -> bool:
        """The session's sandbox released, and what's kept of it (its conversation, its sandbox's files) deleted.
        Whether it had a sandbox."""
        return self._released(agent, user, session_id, deleting=True)

    def _released(self, agent: OpenHandsNative, user: User, session_id: str, deleting: bool) -> bool:
        if agent.released is None:
            raise NotOffered(NAME, ["delete" if deleting else "end"])
        if self.stops.running_now((agent.id, user.id, session_id)):
            raise Conflict(IN_PROGRESS, f"a run of the session {session_id!r} is in progress: stop it first")
        return bool(agent.released(user.id, session_id, deleting))

    def close(self) -> None:
        """Nothing of its own to let go: an app's conversations are its own to close (`ended`). OPEN, for the build
        side (from_config): what a build holds, today closed here (`build.close()`), is the built agent's."""

    def recover(self, agent: OpenHandsNative, user: User, session_id: str) -> Result:
        """The session's run, cut short, gone on with: its Conversation reopened from where it was saved
        event by event, and run again; OpenHands runs first the calls that have no result yet."""
        def reopened() -> Any:
            conversation = self._opened(agent, user, session_id)
            if conversation.state.execution_status is not Status.RUNNING:
                self._let_go(agent, conversation)
                raise Conflict(NOTHING_CUT_SHORT, f"no run of the session {session_id!r} was cut short")
            return conversation

        return self._run(agent, user, session_id, reopened, None)

    def resume(self, agent: OpenHandsNative, user: User, session_id: str, decisions: Mapping[str, Decision]) -> Result:
        """The run that waits for confirmation, gone on with: approved, its `run` runs what waits; denied, its
        `reject_pending_actions` tells the model so, and the run goes on."""
        return self._run(agent, user, session_id, lambda: self._decided(agent, user, session_id, decisions), None)

    def resume_stream(self, agent: OpenHandsNative, user: User, session_id: str, decisions: Mapping[str, Decision]
                      ) -> Iterator[Any]:
        return self._streamed(agent, lambda tokens, events: self._decided(agent, user, session_id, decisions, tokens,
                                                                                 events),
                              user, session_id, None)

    def _decided(self, agent: OpenHandsNative, user: User, session_id: str, decisions: Mapping[str, Decision],
                 tokens: list[Any] | None = None, events: list[Any] | None = None) -> Any:
        """The conversation that waits, told what was decided: all of it rejected, by its `reject_pending_actions`;
        else each denied call blocked by its state's `block_action`, which its next step tells the model as rejected,
        with that call's why, and runs the rest. Arguments of a person's own are refused, and it still waits."""
        conversation = self._opened(agent, user, session_id, tokens, events)
        try:
            if conversation.state.execution_status is not Status.WAITING_FOR_CONFIRMATION:
                raise Conflict(NOTHING_WAITS, f"no run waits in the session {session_id!r}")
            waiting = _waiting(conversation)
            said = [decisions.get(one.tool_call_id) or Decision(False, why="No one decided on it.") for one in waiting]
            if any(one.approved and one.arguments is not None for one in said):
                raise NotOffered(NAME, ["approve with arguments of a person's own"])
            if said and not any(one.approved for one in said):
                conversation.reject_pending_actions("; ".join(dict.fromkeys(one.why for one in said)))
            else:
                with conversation.state:  # its lock, as its own hooks block a call (hooks/conversation_hooks.py)
                    for event, decision in zip(waiting, said, strict=True):
                        if not decision.approved:
                            conversation.state.block_action(event.id, decision.why)
        except Exception:
            self._let_go(agent, conversation)
            raise
        return conversation


def _arguments(event: Any) -> dict[str, Any]:
    """A call's arguments, as the model gave them; what OpenHands asks of every call besides (`security_risk`,
    `summary`) left out, but where the tool's own."""
    given = json.loads(event.tool_call.arguments or "{}")
    own = set(type(event.action).model_fields) if event.action is not None else set()
    return {name: value for name, value in given.items() if name not in ("security_risk", "summary") or name in own}


def _resynced(held: list[Any]) -> Callable[[Any], None]:
    """WORKAROUND, of a bug of OpenHands' (its issue 4532, closed unfixed; a fix proposed in its pull request 4616,
    not merged; in 1.64.1 and main too), to be removed once it's fixed there: a conversation reopened while a call
    has no result yet (one waiting for a person's approval, or cut short) rebuilds the view it sends the model without
    that call (its ToolCallMatchingProperty, as it's loaded: conversation/state.py:438-450, context/view/properties/
    tool_call_matching.py), and the call's result is appended to that view after it runs (state.py:411-413): the
    model is sent a result with no call (OpenAI refuses it; Claude calls again, and waits again). A callback of the
    run's: as a result is told (OpenHands tells its callbacks after its log has it), where the view lacks its call,
    the view is rebuilt from the log (its own `rebuild_view`, under its view's own lock), the call and its result now
    a pair. A conversation in a sandbox (its server's) is rebuilt there, where this can't reach: not covered."""
    from openhands.sdk.event import ActionEvent, ObservationBaseEvent

    def told(event: Any) -> None:
        state = held[0].state if held else None
        if not isinstance(event, ObservationBaseEvent) or not hasattr(state, "rebuild_view"):
            return
        if not any(isinstance(one, ActionEvent) and one.tool_call_id == event.tool_call_id
                   for one in state.view.events):
            state.rebuild_view()
    return told


def _takes(function: Callable[..., Any], name: str) -> bool:
    """Whether `function` takes the keyword `name` (or any keyword)."""
    try:
        given = inspect.signature(function).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(one.name == name or one.kind is inspect.Parameter.VAR_KEYWORD for one in given)


def _awaits(conversation: Any) -> bool:
    """Whether a conversation's run is its async `arun()`, which `interrupt()` cancels at once (conversation/impl/
    local_conversation.py:2946): its own, here (a sandbox's server runs its own); not an app's loop with only its own
    `step`, which its `astep` doesn't run (agent/agent.py:943)."""
    kind = type(conversation.agent)
    return isinstance(conversation, LocalConversation) and (kind.step is NativeAgent.step
                                                            or kind.astep is not NativeAgent.astep)


class _Unopened(Exception):
    """The app's function didn't give the session's conversation: what it raised, its cause."""


class _Stop:
    """A run's stop, asked from any thread at any moment of the run (a Stops entry's function): kept till the run
    can take it (`taking`, as OpenHands' own run begins), then given to it at once."""

    def __init__(self) -> None:
        self._lock, self._asked, self._take = threading.Lock(), False, None

    def __call__(self) -> None:
        with self._lock:
            self._asked, take = True, self._take
        if take is not None:
            take()

    def taking(self, take: Callable[[], Any]) -> bool:
        """`take`, the run's own way to stop, from now on. False, if a stop was asked already: the run not begun."""
        with self._lock:
            if self._asked:
                return False
            self._take = take
            return True


async def _arun(conversation: Any, stop: _Stop) -> bool:
    """OpenHands' own async run, its stop its `interrupt()`, called on the run's loop: there, it can't land before
    the run has set its task (`arun` sets it before its first await), so it never falls back to a pause the run's
    start overwrites. Whether it was stopped where OpenHands' own run doesn't say so: asked before it began, or
    landed as it readied its agent (before its own handler)."""
    loop = asyncio.get_running_loop()

    def interrupt() -> None:
        with contextlib.suppress(RuntimeError):  # its loop closed: the run's over
            loop.call_soon_threadsafe(conversation.interrupt)

    if not stop.taking(interrupt):
        return True
    try:
        await conversation.arun()
    except asyncio.CancelledError:
        return True
    return False


def _awaited(run: Any) -> Any:
    """Its async run, to its end, in an event loop of its own: this thread's; where one runs here already (a caller's
    own, which it blocks), a thread's, the caller's context with it (the person a member's tools serve)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(run)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(1) as one:
        return one.submit(contextvars.copy_context().run, asyncio.run, run).result()


def _activity(event: Any, said: set[tuple[str, str]]) -> Iterator[ToolCall | ToolResult]:
    """The tools' activity in one of a conversation's events, each call and result once: a call the model made
    (its `ActionEvent`, before it runs, or waits to be confirmed), and its result (what the model is told of it: its
    observation, the person's rejection, or the agent's error). `finish`, the answer, isn't a tool's activity."""
    name, called = type(event).__name__, getattr(event, "tool_call_id", None)
    if not called or getattr(event, "tool_name", None) == "finish":
        return
    if name == "ActionEvent" and ("call", called) not in said:
        said.add(("call", called))
        try:  # as its pending call has them (`_arguments`): OpenHands' own of every call left out
            arguments: Any = _arguments(event)
        except (ValueError, AttributeError):  # not a JSON object
            arguments = {"input": getattr(event.tool_call, "arguments", None)}
        yield ToolCall(called, event.tool_name, arguments)
    elif name in ("ObservationEvent", "UserRejectObservation", "AgentErrorEvent") and ("result", called) not in said:
        said.add(("result", called))
        if name == "ObservationEvent":
            told = list(event.observation.to_llm_content)
            failed = bool(getattr(event.observation, "is_error", False))
            content: Any = "".join(one.text for one in told) if all(hasattr(one, "text") for one in told) else [
                {"text": one.text} if hasattr(one, "text") else {"kind": type(one).__name__} for one in told]
            yield ToolResult(called, "error" if failed else "success", content)
        else:
            yield ToolResult(called, "error", getattr(event, "rejection_reason", None) or getattr(event, "error", ""))


def _text(chunk: Any) -> list[str]:
    """The text in a chunk of what OpenHands' LLM streams (litellm's): its reasoning and tool calls aren't text."""
    return [choice.delta.content for choice in getattr(chunk, "choices", None) or ()
            if getattr(choice, "delta", None) is not None and getattr(choice.delta, "content", None)]


def _spent(conversation: Any) -> tuple[int, int, float]:
    """What the conversation's model calls have taken so far: tokens in and out, and cost."""
    spent = conversation.conversation_stats.get_combined_metrics()
    tokens = spent.accumulated_token_usage
    return (getattr(tokens, "prompt_tokens", 0) or 0, getattr(tokens, "completion_tokens", 0) or 0,
            float(spent.accumulated_cost or 0))


def _waiting(conversation: Any) -> list[Any]:
    """The calls that wait for a person, its ActionEvents: those of the step that waits which its analyzer rated
    HIGH, as it recorded them."""
    waiting = ConversationState.get_unmatched_actions(conversation.state.active_branch())
    rated = [event for event in conversation.state.events if type(event).__name__ == "SecurityAnalysisEvent"]
    risks = rated[-1].risks if rated else {}
    return [event for event in waiting if risks.get(event.id, SecurityRisk.HIGH) is SecurityRisk.HIGH]


def _pending(conversation: Any) -> list[Pending]:
    """The calls that wait for a person, as the DSL says them."""
    return [Pending(event.tool_call_id, event.tool_name, _arguments(event)) for event in _waiting(conversation)]


def _refused(state: Any, critic: Any) -> str | None:
    """Why the critic refused the run's last answer (its finish tool's, or the agent's message), if it did: scored
    below what its iterative refinement takes (else, below its result's own threshold)."""
    refining = getattr(critic, "iterative_refinement", None)
    for event in reversed(list(state.events)):
        name = type(event).__name__
        if (name == "ActionEvent" and event.tool_name == "finish") or (
                name == "MessageEvent" and event.source == "agent"):
            judged = event.critic_result
            if judged is None or (judged.score >= refining.success_threshold if refining is not None
                                  else judged.success):
                return None
            return judged.message or "a check refused it"
        if name == "MessageEvent" and event.source == "user":
            return None
    return None


def _schemed(agent: Any) -> bool:
    """Whether the agent's finish tool takes its answer as data: given a `response_schema`."""
    return any(tool.name == "FinishTool" and (tool.params or {}).get("response_schema") is not None
               for tool in getattr(agent, "tools", None) or ())


def _data(state: Any) -> Any:
    """The answer as data its finish tool took in this run: the last since the person's message. The events are the
    conversation's whole, and an earlier run's answer isn't this one's."""
    for event in reversed(list(state.events)):
        name = type(event).__name__
        if name == "MessageEvent" and event.source == "user":
            return None
        if (name == "ActionEvent" and event.tool_name == "finish" and event.action is not None
                and event.action.structured_output is not None):
            return event.action.structured_output
    return None


def _result(conversation: Any, session_id: str, before: tuple[int, int, float], stopped: bool = False) -> Result:
    """How OpenHands' conversation stands after a run, as the DSL's result; the answer as data, as its finish tool
    took it, where the agent's has a `response_schema`; failed, if its critic refused the last answer. `stopped`: a
    stop its own run didn't take (asked before it began)."""
    state, agent = conversation.state, getattr(conversation, "agent", None)
    usage = Usage(*(now - then for now, then in zip(_spent(conversation), before, strict=True)))
    common = {"usage": usage, "session_id": session_id, "run_id": str(conversation.id), "native": conversation}
    if stopped or state.execution_status is Status.PAUSED:  # session.stop(): its interrupt, or its pause
        return Result(STOPPED, **common)
    if state.execution_status is Status.WAITING_FOR_CONFIRMATION:
        return Result(WAITING, pending=tuple(_pending(conversation)), **common)
    if state.execution_status is Status.FINISHED:
        answer = get_agent_final_response(state.events)
        critic = getattr(agent, "critic", None)
        why = _refused(state, critic) if critic is not None else None
        if why is not None:
            return Result(FAILED, answer=answer, error=f"checks: {why}", **common)
        if not _schemed(agent):
            return Result(ANSWERED, answer=answer, **common)
        data = _data(state)
        if data is None:  # it ended with a message, not by its finish tool: no answer as data
            return Result(FAILED, answer=answer, error="the run ended without its answer as data", **common)
        return Result(ANSWERED, answer=answer or None, data=data, **common)
    errors = [event for event in state.events if type(event).__name__ == "ConversationErrorEvent"]
    code = getattr(errors[-1], "code", "") if errors else ""
    if code in ("MaxIterationsReached", "MaxBudgetReached"):
        return Result(LIMIT, error=code, **common)
    detail = getattr(errors[-1], "detail", "") if errors else ""
    return Result(FAILED, error=f"{state.execution_status.name}: {code} {detail}".strip(), **common)
