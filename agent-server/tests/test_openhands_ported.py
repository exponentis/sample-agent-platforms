"""The project's native OpenHands tests (tests/test_invoke_openhands.py), ported: an app's own Agent and
Conversation, through Agent.from_native and its sessions. Where today's go through the handler (as_function), these
call the session it calls. On a scripted LLM: no network."""
from __future__ import annotations

import uuid
from typing import Any

import pytest
from openhands.sdk import Agent as NativeAgent
from openhands.sdk import LocalConversation, Tool
from openhands.sdk.security.confirmation_policy import AlwaysConfirm
from openhands.sdk.tool import Action, Observation, ToolDefinition, ToolExecutor, register_tool

from invoke_dsl import Agent
from run_types import NotOffered
from scripted_openhands import ScriptedLLM, assistant, tool_call

ASKED, LOOKED = "Where is my order O-1?", "Order O-1 of customer ann: shipped on 28 October, in the parcel P-7."
SESSIONS = uuid.UUID("0b6f5a64-4a43-4f9e-9c8e-6a1d2f3e4b5c")


class ShopOrderAction(Action):
    order_id: str


class ShopSaid(Observation):
    """What a tool of the shop's says."""


class ShopLooking(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> ShopSaid:
        user = conversation.state.tags["user"]  # the run's, its conversation's tag
        return ShopSaid.from_text(f"Order {action.order_id} of customer {user}: shipped on 28 October, in the "
                                  "parcel P-7.")


class ShopRefunding(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> ShopSaid:
        return ShopSaid.from_text(f"Refunded {action.order_id} for {conversation.state.tags['user']}.")


def defined(named: str, executor: ToolExecutor, said: str) -> type[ToolDefinition]:
    def create(cls: Any, conv_state: Any = None, **params: Any) -> list[Any]:
        return [cls(description=said, action_type=ShopOrderAction, observation_type=ShopSaid, executor=executor)]

    made = type(f"Shop{named.title().replace('_', '')}Tool", (ToolDefinition[ShopOrderAction, ShopSaid],),
                {"name": named, "create": classmethod(create)})
    register_tool(f"shop/{named}", made)
    return made


defined("lookup_order", ShopLooking(), "An order's status.")
defined("refund", ShopRefunding(), "Refund an order.")


def shop(llm: ScriptedLLM, place: Any, asking: bool = False) -> Any:
    """The app's: its Agent, and each session's Conversation, kept in a folder; with `asking`, every call it makes
    confirmed by a person (its own policy)."""
    agent = NativeAgent(llm=llm, tools=[Tool(name="shop/lookup_order"), Tool(name="shop/refund")],
                        system_prompt="Be brief.")

    def conversations(user: str, session: str) -> LocalConversation:
        made = LocalConversation(agent=agent, workspace=str(place / "work"), persistence_dir=str(place / "kept"),
                                 conversation_id=uuid.uuid5(SESSIONS, f"{user}/{session}"), visualizer=None,
                                 delete_on_close=False, tags={"user": user})
        if asking:
            made.set_confirmation_policy(AlwaysConfirm())
        return made
    return conversations


def closed(conversation: Any, result: Any) -> Any:
    """The app's: a conversation closed as its run ends (it's kept in its folder)."""
    conversation.close()
    return result


def test_its_own_conversations_are_invoked_the_person_its_tags_the_session_kept(tmp_path):
    llm = ScriptedLLM(replies={ASKED: assistant("", tool_call("t1", "lookup_order", {"order_id": "O-1"})),
                               LOOKED: "It shipped on 28 October.", "And which parcel?": "The parcel P-7."})
    agent = Agent.from_native("openhands", shop(llm, tmp_path), ended=closed)
    assert agent.engine == "openhands"
    said = agent.session("ann", "s-1").run(ASKED)
    assert (said.status, said.answer) == ("answered", "It shipped on 28 October."), said  # its tool had ann
    again = agent.session("ann", "s-1").run("And which parcel?")
    assert (again.status, again.answer) == ("answered", "The parcel P-7."), again
    heard = ["".join(getattr(part, "text", "") for part in one.content) for one in llm.sent[-1][0]]
    assert ASKED in heard, heard  # the session gone on with
    with pytest.raises(LookupError, match="no run waits"):
        agent.session("bob", "s-1").resume(approve=["t1"])  # the same session id, another person's: nothing


def test_its_own_confirmation_policy_waits_for_a_person_and_another_worker_goes_on_as_they_decided(tmp_path):
    llm = ScriptedLLM(replies={"Refund O-1.": assistant("", tool_call("t1", "refund", {"order_id": "O-1"})),
                               "Refunded O-1 for ann.": "Done: refunded."})
    first = Agent.from_native("openhands", shop(llm, tmp_path, asking=True), ended=closed)
    waits = first.session("ann", "s-1").run("Refund O-1.")
    assert waits.status == "waiting" and [(one.name, one.arguments) for one in waits.pending] == [
        ("refund", {"order_id": "O-1"})], waits
    other = Agent.from_native("openhands", shop(llm, tmp_path, asking=True), ended=closed)  # another worker
    done = other.session("ann", "s-1").resume(approve=waits.pending)
    assert (done.status, done.answer) == ("answered", "Done: refunded."), done


def test_an_agent_alone_isnt_what_it_invokes_its_agent_being_every_sessions():
    with pytest.raises(TypeError, match="every session's"):
        Agent.from_native("openhands", NativeAgent(llm=ScriptedLLM(), tools=[]))


def test_a_sessions_end_and_delete_are_the_apps_released_offered_only_where_it_gives_one(tmp_path):
    llm = ScriptedLLM(replies={})
    plain = Agent.from_native("openhands", shop(llm, tmp_path), ended=closed)
    assert not {"end", "delete"} & plain.supports
    with pytest.raises(NotOffered):
        plain.session("ann", "s-1").end()
    asked: list[tuple[str, str, bool]] = []

    def released(user: str, session: str, deleting: bool) -> bool:
        asked.append((user, session, deleting))
        return deleting

    agent = Agent.from_native("openhands", shop(llm, tmp_path), ended=closed, released=released)
    assert {"end", "delete"} <= agent.supports
    assert agent.session("ann", "s-1").end() is False and agent.session("ann", "s-1").delete() is True
    assert agent.session("bob", "s-2").delete() is True
    assert asked == [("ann", "s-1", False), ("ann", "s-1", True), ("bob", "s-2", True)]
