"""The sample agents (strands_agent.py, openhands_agent.py) on scripted models, to serve: what `python -m main` is
named for the end-to-end tests (served_scripted:strands, served_scripted:openhands; served_scripted:strands_refunds,
a Strands agent whose refunds wait for a person), their sessions kept in their part of the platform's sessions store
(platforms.here()). Each made as its first session is asked for: only the framework a
test runs is imported."""
from __future__ import annotations

import functools
from typing import Any

import platforms

ASKED = "Can S-1 be gift-wrapped?"
AGAIN = "And how many are left?"
ANSWER = "Yes, for $3."
LEFT = "4 are left."
SLOW = "Take your time."  # its reply a while coming (Strands: 2 s, then it looks at its stop; OpenHands: 30 s, cut)
HANGS = "Take forever."  # Strands: its reply 30 s coming, whatever stops it (it looks at its stop only as it comes)
WAITED = "Done waiting."


def sessions() -> Any:
    """Its part of the platform's sessions store, as its wiring gives it (a folder, or an S3's)."""
    return platforms.here().sessions


@functools.cache
def _strands() -> Any:
    import asyncio

    import strands_agent
    from scripted_strands import ScriptedModel

    class Slow(ScriptedModel):
        async def stream(self, messages: Any, *more: Any, **named: Any) -> Any:
            said = "".join(block.get("text", "") for block in messages[-1]["content"])
            await asyncio.sleep({SLOW: 2, HANGS: 30}.get(said, 0))
            async for event in super().stream(messages, *more, **named):
                yield event

    model = Slow({
        ASKED: [{"toolUse": {"toolUseId": "s2", "name": "skills", "input": {"skill_name": "gift-wrap"}}}],
        "Gift wrap costs...": [{"toolUse": {"toolUseId": "t2", "name": "stock_level", "input": {"sku": "S-1"}}}],
        "S-1: 4 in stock": [{"text": ANSWER}],
        AGAIN: [{"text": LEFT}], SLOW: [{"text": WAITED}], HANGS: [{"text": WAITED}]})
    return strands_agent.native(model, sessions())


def strands(user: str, session_id: str) -> Any:
    return _strands()(user, session_id)


@functools.cache
def _openhands() -> Any:
    import asyncio

    import openhands_agent
    from scripted_openhands import ScriptedLLM, assistant, tool_call

    class Slow(ScriptedLLM):
        async def acompletion(self, messages: Any, *more: Any, **named: Any) -> Any:
            if [getattr(part, "text", "") for part in messages[-1].content] == [SLOW]:
                await asyncio.sleep(30)
            return await super().acompletion(messages, *more, **named)

    llm = Slow(replies={
        ASKED: assistant("", tool_call("s2", "invoke_skill", {"name": "gift-wrap"})),
        "Gift wrap costs...": assistant("", tool_call("t2", "stock_level", {"sku": "S-1"})),
        "S-1: 4 in stock": ANSWER,
        AGAIN: LEFT, SLOW: WAITED})
    return openhands_agent.native(llm, sessions())


def _conversation(user: str, session_id: str, **given: Any) -> Any:
    return _openhands()(user, session_id, **given)


def _closed(conversation: Any, result: Any) -> Any:
    import openhands_agent
    return openhands_agent.closed(conversation, result)


openhands = {"native": _conversation, "ended": _closed}


REFUND = "Refund O-1."  # its refund waits for a person's decision (strands_refunds)
REFUNDED = "Done: refunded O-2."


@functools.cache
def _refunds() -> Any:
    from strands import Agent, tool
    from strands.hooks import BeforeToolCallEvent
    import strands_agent
    from scripted_strands import ScriptedModel

    @tool
    def refund(order_id: str) -> str:
        """Refund an order."""
        return f"Refunded {order_id}."

    def asking(event: BeforeToolCallEvent) -> None:
        """The app's own hook: a refund waits for a person; approved, it runs with their arguments, if any."""
        if event.tool_use["name"] != "refund":
            return
        said = event.interrupt("approval", reason={"name": "refund", "arguments": dict(event.tool_use["input"])})
        if isinstance(said, dict) and said.get("approved"):
            event.tool_use["input"] = dict(said.get("arguments") or event.tool_use["input"])
        elif said != "approved":
            event.cancel_tool = str(said)

    model = ScriptedModel({REFUND: [{"toolUse": {"toolUseId": "t1", "name": "refund", "input": {"order_id": "O-1"}}}],
                           "Refunded O-2.": [{"text": REFUNDED}], "Refunded O-1.": [{"text": "Done: refunded O-1."}],
                           "Too much.": [{"text": "Not refunded: too much."}]})
    place = sessions()

    def made(user: str, session_id: str) -> Any:
        native = Agent(model=model, tools=[refund], callback_handler=None,
                       session_manager=strands_agent.kept(user, session_id, place))
        native.hooks.add_callback(BeforeToolCallEvent, asking)
        return native
    return made


def strands_refunds(user: str, session_id: str) -> Any:
    """A Strands agent whose refunds wait for a person: approved (its arguments edited, or not) or denied."""
    return _refunds()(user, session_id)
