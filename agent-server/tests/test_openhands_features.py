"""The invoker's features on agents of the app's own, written in OpenHands' own code as an app would (no AgentConfig,
no build): a step limit, a run's cost, a stop at once, its own analyzer and confirmation policy (approved, denied
all, some denied with why, arguments of a person's own refused), a message while a run waits, a resume streamed, its
own critic, the answer as data by its finish tool, a run asked where an event loop runs. The project tests these
through built agents (tests/test_openhands.py, test_conformance.py); here, what the build would make is made by hand:
its analyzer and its critic are the app's classes. Conversations kept in a folder, each closed as its run ends. On a
scripted LLM."""
from __future__ import annotations

import asyncio
import threading
import time
import uuid
from typing import Any

import pytest
from openhands.sdk import Agent as NativeAgent
from openhands.sdk import LocalConversation, Tool
from openhands.sdk.critic.base import CriticBase, IterativeRefinementConfig
from openhands.sdk.critic.result import CriticResult
from openhands.sdk.security.analyzer import SecurityAnalyzerBase
from openhands.sdk.security.confirmation_policy import ConfirmRisky
from openhands.sdk.security.risk import SecurityRisk
from openhands.sdk.tool import Action, Observation, ToolDefinition, ToolExecutor, register_tool
from pydantic import BaseModel

from invoke_dsl import Agent
from run_types import Decision, NotOffered, RunWaits, ToolCall, ToolResult
from scripted_openhands import ScriptedLLM, assistant, tool_call

SESSIONS = uuid.UUID("5d0c7e2a-8b1f-4c3d-9e6a-2f4b8c1d7e90")
DONE: list[tuple] = []


@pytest.fixture(autouse=True)
def nothing_done():
    DONE.clear()


class LookupAsked(Action):
    order_id: str


class RefundAsked(Action):
    order_id: str
    amount: float


class OrdersSaid(Observation):
    """What a tool of the orders' says (OpenHands knows an event's class by its name: one of its own here)."""


class Looking(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> OrdersSaid:
        user = conversation.state.tags["user"]
        DONE.append(("lookup_order", action.order_id, user))
        return OrdersSaid.from_text(f"{action.order_id} shipped, for {user}")


class Refunding(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> OrdersSaid:
        DONE.append(("refund", action.order_id, action.amount))
        return OrdersSaid.from_text(f"refunded {action.amount:g} of {action.order_id}")


def defined(name: str, asked: type[Action], executor: ToolExecutor, said: str) -> None:
    def create(cls: Any, conv_state: Any = None, **params: Any) -> list[Any]:
        return [cls(description=said, action_type=asked, observation_type=OrdersSaid, executor=executor)]

    made = type(f"Orders{name.title().replace('_', '')}Tool", (ToolDefinition[asked, OrdersSaid],),
                {"name": name, "create": classmethod(create)})
    register_tool(f"orders/{name}", made)


defined("lookup_order", LookupAsked, Looking(), "An order's status.")
defined("refund", RefundAsked, Refunding(), "Refund part of an order.")


class Refunds(SecurityAnalyzerBase):
    """The app's analyzer: a refund is HIGH, so its ConfirmRisky policy waits for a person; any other call LOW."""

    def security_risk(self, action: Any) -> SecurityRisk:
        return SecurityRisk.HIGH if action.tool_name in self.asked() else SecurityRisk.LOW

    def asked(self) -> tuple[str, ...]:
        return ("refund",)


class Both(Refunds):
    """Both tools wait for a person."""

    def asked(self) -> tuple[str, ...]:
        return ("refund", "lookup_order")


def said(event: Any) -> str:
    """An answer's text, as the critic is given it: its finish tool's message, or the agent's message."""
    action = getattr(event, "action", None)
    if action is not None:
        return getattr(action, "message", "") or ""
    message = getattr(event, "llm_message", None)
    return "".join(getattr(part, "text", "") for part in getattr(message, "content", None) or ())


class Shipped(CriticBase):
    """The app's critic: an answer that doesn't say the order shipped scores 0, its why the message its iterative
    refinement tells the model."""

    def evaluate(self, events: Any, git_patch: str | None = None) -> CriticResult:
        answer = said(events[-1]) if events else ""
        return CriticResult(score=1.0, message=None) if "shipped" in answer else \
            CriticResult(score=0.0, message=f"Not good: {answer}")

    def get_followup_prompt(self, critic_result: CriticResult, iteration: int) -> str:
        return critic_result.message or ""


def conversations(llm: ScriptedLLM, place: Any, *, analyzer: SecurityAnalyzerBase | None = None, steps: int = 500,
                  **agent: Any) -> Any:
    """The app's: its Agent (`agent`, OpenHands' own options), and each session's Conversation, kept in a folder;
    with an `analyzer`, its ConfirmRisky policy (a call it rates HIGH waits for a person); `steps`, a run's most."""
    native = NativeAgent(llm=llm, tools=[Tool(name="orders/lookup_order"), Tool(name="orders/refund"),
                                         *agent.pop("tools", ())], system_prompt="Be brief.", **agent)

    def made(user: str, session: str, **given: Any) -> LocalConversation:
        conversation = LocalConversation(agent=native, workspace=str(place / "work"),
                                         persistence_dir=str(place / "kept"),
                                         conversation_id=uuid.uuid5(SESSIONS, f"{user}/{session}"), visualizer=None,
                                         delete_on_close=False, tags={"user": user}, max_iteration_per_run=steps,
                                         **given)
        if analyzer is not None:
            conversation.set_security_analyzer(analyzer)
            conversation.set_confirmation_policy(ConfirmRisky())
        return conversation
    return made


def closed(conversation: Any, result: Any) -> Any:
    conversation.close()
    return result


def agent_of(llm: ScriptedLLM, place: Any, *, cost: float | None = None, **more: Any) -> Agent:
    return Agent.from_native("openhands", conversations(llm, place, **more), ended=closed, cost=cost)


SCRIPT = {"Where is O-1?": assistant("", tool_call("c1", "lookup_order", {"order_id": "O-1"})),
          "O-1 shipped, for C-1": "It shipped.", "And when?": "Tomorrow.", "Hi.": "Hello."}


def test_a_run_that_takes_more_steps_than_its_limit_ends_at_it(tmp_path):
    looping = {"Where is O-1?": assistant("", tool_call("c1", "lookup_order", {"order_id": "O-1"})),
               "O-1 shipped, for C-1": assistant("", tool_call("c1", "lookup_order", {"order_id": "O-1"}))}
    result = agent_of(ScriptedLLM(replies=looping), tmp_path, steps=3).session("C-1").run("Where is O-1?")
    assert result.status in ("limit", "failed"), result  # at the limit, or as OpenHands says it's stuck
    assert result.answer is None


def counted(llm: ScriptedLLM, place: Any, **more: Any) -> Any:
    """Each conversation, its scripted LLM's spend counted: OpenHands counts only an LLM of its own class, not a
    subclass (agent/base.py:766), so the test gives it, as a provider's LLM's is given. The scripted LLM's, not the
    invoker's."""
    made = conversations(llm, place, **more)

    def counting(user: str, session: str, **given: Any) -> Any:
        conversation = made(user, session, **given)
        conversation.conversation_stats.usage_to_metrics["scripted"] = conversation.agent.llm.metrics
        return conversation
    return counting


def test_a_runs_cost_is_limited_by_what_it_spends_not_what_its_conversation_has(tmp_path):
    llm = ScriptedLLM(replies=SCRIPT, usage=(100, 20), cost=0.3)  # each call
    agent = Agent.from_native("openhands", counted(llm, tmp_path), ended=closed, cost=0.5)
    session = agent.session("C-1")
    first = session.run("Where is O-1?")  # two calls: 0.6, past the budget only as it ends
    assert (first.status, first.answer) == ("answered", "It shipped."), first
    assert first.usage.cost == pytest.approx(0.6)
    later = session.run("Where is O-1?")  # its conversation has spent 0.6 already: this run, nothing yet
    assert (later.status, later.answer) == ("answered", "It shipped."), later


def test_a_run_past_its_cost_ends_at_its_limit(tmp_path):
    llm = ScriptedLLM(replies=SCRIPT, usage=(100, 20), cost=0.3)
    agent = Agent.from_native("openhands", counted(llm, tmp_path), ended=closed, cost=0.2)
    result = agent.session("C-1").run("Where is O-1?")
    assert (result.status, result.error) == ("limit", "MaxBudgetReached"), result


class Slow(ScriptedLLM):
    """The provider's reply to the first message a while coming; `replying` set as it's asked."""

    async def acompletion(self, messages: Any, *more: Any, **named: Any) -> Any:
        if [part.text for part in messages[-1].content] == ["Where is O-1?"]:
            REPLYING.set()
            await asyncio.sleep(10)
        return await super().acompletion(messages, *more, **named)


REPLYING = threading.Event()
JOINED = {**SCRIPT, "Where is O-1?And when?": "Tomorrow."}  # the stopped run's message, joined with the next


@pytest.mark.parametrize("streamed", [False, True])
def test_a_run_is_stopped_at_once_as_its_model_replies_and_its_session_goes_on(streamed, tmp_path):
    """OpenHands' interrupt() cancels its async run mid-call: a stop as the model replies ends the run then, the
    call it was asked for never made."""
    agent = agent_of(Slow(replies=JOINED), tmp_path)
    session, gave = agent.session("C-1"), []
    REPLYING.clear()
    if streamed:
        stream = session.stream("Where is O-1?")
        work = lambda: (list(stream.pieces()), gave.append(stream.result))  # noqa: E731
    else:
        work = lambda: gave.append(session.run("Where is O-1?"))  # noqa: E731
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    assert REPLYING.wait(30)
    began = time.monotonic()
    assert agent.session("C-1", session.id).stop()
    thread.join(5)
    assert time.monotonic() - began < 2 and gave and gave[0].status == "stopped", gave
    assert DONE == []  # the call it would have asked for, never made
    assert session.run("And when?").answer == "Tomorrow."


BOTH = {"Refund 10 and look O-1 up": assistant("", tool_call("c2", "refund", {"order_id": "O-1", "amount": 10}),
                                               tool_call("c1", "lookup_order", {"order_id": "O-1"})),
        "Refund 10 of O-1": assistant("", tool_call("c2", "refund", {"order_id": "O-1", "amount": 10})),
        "O-1 shipped, for C-1": "Refunded 10; it shipped.", "refunded 10 of O-1": "Refunded 10.",
        "Action rejected: A person turned it down.": "Not refunded."}  # as OpenHands words a rejection


def test_its_analyzer_and_confirmation_policy_wait_and_another_worker_goes_on_the_model_sent_the_pair(tmp_path):
    llm = ScriptedLLM(replies=BOTH)
    session = agent_of(llm, tmp_path, analyzer=Refunds()).session("C-1")
    waits = session.run("Refund 10 of O-1")
    assert (waits.status, DONE) == ("waiting", []), waits
    assert [(one.id, one.name, dict(one.arguments)) for one in waits.pending] == [
        ("c2", "refund", {"order_id": "O-1", "amount": 10})]
    later = agent_of(llm, tmp_path, analyzer=Refunds())  # another worker: its saved conversation still waits
    assert later.session("C-1", session.id).resume(approve=waits.pending).answer == "Refunded 10."
    assert DONE == [("refund", "O-1", 10)]
    sent = llm.sent[-1][0]
    calls = {call.id for message in sent for call in (message.tool_calls or [])}
    results = {message.tool_call_id for message in sent if message.role == "tool"}
    assert results and results <= calls, (results, calls)  # each result with its call (the WORKAROUND's)


def test_what_waits_is_the_whole_step_and_goes_as_one(tmp_path):
    session = agent_of(ScriptedLLM(replies=BOTH), tmp_path, analyzer=Refunds()).session("C-1")
    waits = session.run("Refund 10 and look O-1 up")
    assert [one.name for one in waits.pending] == ["refund"]  # only what its analyzer rated HIGH is asked of
    session.resume(approve=waits.pending)
    assert sorted(DONE) == [("lookup_order", "O-1", "C-1"), ("refund", "O-1", 10)]  # the call beside it ran too


def test_denied_all_is_its_reject_pending_actions_and_the_model_is_told(tmp_path):
    session = agent_of(ScriptedLLM(replies=BOTH), tmp_path, analyzer=Refunds()).session("C-1")
    waits = session.run("Refund 10 of O-1")
    done = session.resume(deny=waits.pending)
    assert (done.status, done.answer, DONE) == ("answered", "Not refunded.", []), done


def test_each_denied_call_is_blocked_by_its_state_and_told_the_model_with_its_why(tmp_path):
    script = {"Refund O-1 and O-2, look O-1 up": assistant(
        "", tool_call("c2", "refund", {"order_id": "O-1", "amount": 10}),
        tool_call("c3", "refund", {"order_id": "O-2", "amount": 20}),
        tool_call("c1", "lookup_order", {"order_id": "O-1"})),
        "O-1 shipped, for C-1": "Refunded O-1; it shipped."}
    llm = ScriptedLLM(replies=script)
    session = agent_of(llm, tmp_path, analyzer=Refunds()).session("C-1")
    waits = session.run("Refund O-1 and O-2, look O-1 up")
    assert sorted(one.id for one in waits.pending) == ["c2", "c3"], waits
    done = session.resume(decisions={"c2": Decision(True), "c3": Decision(False, why="Too much.")})
    assert sorted(DONE) == [("lookup_order", "O-1", "C-1"), ("refund", "O-1", 10)], DONE
    told = {message.tool_call_id: str(message.content) for message in llm.sent[-1][0] if message.role == "tool"}
    assert "Too much." in told["c3"] and "refunded 10 of O-1" in told["c2"], told
    assert (done.status, done.answer) == ("answered", "Refunded O-1; it shipped."), done


def test_arguments_of_a_persons_own_are_refused_and_it_still_waits(tmp_path):
    agent = agent_of(ScriptedLLM(replies=BOTH), tmp_path, analyzer=Both())
    assert "approve.edit" not in agent.supports
    session = agent.session("C-1")
    waits = session.run("Refund 10 and look O-1 up")
    assert len(waits.pending) == 2
    with pytest.raises(NotOffered, match=r"approve\.edit"):
        session.resume(decisions={one.id: Decision(True, {"order_id": "O-1", "amount": 5}) for one in waits.pending})
    assert DONE == []
    assert session.resume(approve=waits.pending).status == "answered" and len(DONE) == 2


def test_a_message_while_a_run_waits_is_refused_and_the_run_still_waits(tmp_path):
    agent = agent_of(ScriptedLLM(replies=BOTH), tmp_path, analyzer=Refunds())
    session = agent.session("C-1")
    waits = session.run("Refund 10 of O-1")
    with pytest.raises(RunWaits):
        session.run("Hi.")
    with pytest.raises(RunWaits):
        list(agent.session("C-1", session.id).stream("Hi.").pieces())
    assert session.resume(approve=waits.pending).answer == "Refunded 10."


def test_a_call_waiting_is_streamed_with_its_arguments_as_its_pending_call_has_them_and_resumed_streamed(tmp_path):
    # OpenHands asks the model for its own of every call (summary, security_risk): neither is the tool's
    own = {"order_id": "O-1", "amount": 10, "summary": "Refund 10 of O-1", "security_risk": "MEDIUM"}
    script = {**BOTH, "Refund 10 of O-1": assistant("", tool_call("c2", "refund", own))}
    agent = agent_of(ScriptedLLM(replies=script), tmp_path, analyzer=Refunds())
    stream = agent.session("C-1", "s-1").stream("Refund 10 of O-1")
    calls = [one for one in stream.pieces() if isinstance(one, ToolCall)]
    assert stream.result.status == "waiting", stream.result
    assert [(one.id, dict(one.arguments)) for one in calls] == \
        [(one.id, dict(one.arguments)) for one in stream.result.pending] == [("c2", {"order_id": "O-1", "amount": 10})]
    resumed = agent.session("C-1", "s-1").stream_resume(approve=stream.result.pending)
    pieces = list(resumed.pieces())
    assert pieces == [ToolResult("c2", "success", "refunded 10 of O-1"), "Refunded 10."], pieces
    assert resumed.result.answer == "Refunded 10."


def finish(message: str, **more: Any) -> Any:
    return assistant("", tool_call("f1", "finish", {"message": message, **more}))


def checked(llm: ScriptedLLM, place: Any) -> Agent:
    return agent_of(llm, place, critic=Shipped(iterative_refinement=IterativeRefinementConfig()))


def test_its_critic_has_the_model_told_why_after_its_finish_tool_and_tried_again(tmp_path):
    llm = ScriptedLLM(replies={"Where is O-1?": finish("On its way."), "Not good: On its way.": finish("It shipped.")})
    result = checked(llm, tmp_path).session("C-1").run("Where is O-1?")
    assert (result.status, result.answer) == ("answered", "It shipped."), result
    told = [message for message in llm.sent[-1][0] if message.role == "user"]
    assert "Not good: On its way." in str(told[-1].content)


def test_its_critic_refusing_every_time_fails_the_run_with_why(tmp_path):
    llm = ScriptedLLM(replies={"Where is O-1?": finish("Lost."), "Not good: Lost.": finish("Lost.")})
    result = checked(llm, tmp_path).session("C-1").run("Where is O-1?")
    assert (result.status, result.error) == ("failed", "checks: Not good: Lost."), result
    assert len(llm.sent) == 4  # its iterative refinement's three tries after the first


def test_its_critic_refusing_a_plain_message_isnt_tried_again(tmp_path):
    llm = ScriptedLLM(replies={"Where is O-1?": "Lost."})
    result = checked(llm, tmp_path).session("C-1").run("Where is O-1?")
    assert (result.status, result.error, len(llm.sent)) == ("failed", "checks: Not good: Lost.", 1), result


class Where(BaseModel):
    """The final answer: where an order is."""
    order_id: str
    shipped: bool


def test_the_answer_as_data_is_its_finish_tools_and_a_later_plain_message_has_none(tmp_path):
    from openhands.sdk.tool.builtins import BUILT_IN_TOOLS
    script = {**SCRIPT, "O-1 shipped, for C-1": finish("It shipped.", order_id="O-1", shipped=True)}
    agent = agent_of(ScriptedLLM(replies=script), tmp_path,  # its finish tool, given the answer's schema
                     tools=[Tool(name="FinishTool", params={"response_schema": Where})],
                     include_default_tools=[one.__name__ for one in BUILT_IN_TOOLS if one.__name__ != "FinishTool"])
    session = agent.session("C-1")
    assert session.run("Where is O-1?").data == {"order_id": "O-1", "shipped": True}
    later = session.run("And when?")  # a plain message: this run has no answer as data, whatever the last had
    assert (later.status, later.data) == ("failed", None), later


def test_a_run_asked_where_an_event_loop_runs_runs_too(tmp_path):
    """Its async run, in a loop of its own: an app's async handler, calling it as it is, blocks its own loop."""
    agent = agent_of(ScriptedLLM(replies=SCRIPT), tmp_path)

    async def handler() -> Any:
        return agent.session("C-1").run("Where is O-1?")

    assert asyncio.run(handler()).answer == "It shipped."
    assert DONE == [("lookup_order", "O-1", "C-1")]
