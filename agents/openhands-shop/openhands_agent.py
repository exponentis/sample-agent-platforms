"""A simple native OpenHands agent: a shop's assistant, two tools and two skills (OpenHands' own: its loader of the
AgentSkills format, its invoke_skill tool), from skills/. Plain OpenHands, nothing of the invoke DSL. `native(llm,
place)` gives what an OpenHandsNative takes: a function of a person's session giving its Conversation (OpenHands' Agent
is every session's; a conversation is one), kept in `place`: a folder (OpenHands' own LocalFileStore), or an S3's
part (an S3FileStore of the platform's, src/openhands_s3.py). Its model: `model()`, the agent's own choice
(AGENT_MODEL), or any other LLM the caller gives (a test's scripted one). `served`: the agent as the server serves it
(`python -m main`, its entry `openhands_agent:served`), on the model its wiring gives, its conversations kept in its
part of the platform's sessions store (a folder, or an S3's), each closed as its run ends."""
from __future__ import annotations

import functools
import os
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pydantic
from openhands.sdk import LLM, Agent, AgentContext, LocalConversation, Tool
from openhands.sdk.skills.skill import load_skills_from_dir
from openhands.sdk.tool import Action, Observation, ToolDefinition, ToolExecutor, register_tool

import platforms
from openhands_s3 import S3FileStore

SKILLS = Path(__file__).parent / "skills"  # exchanges/ and gift-wrap/, each a SKILL.md
MODEL = "anthropic/claude-haiku-5-5"  # AGENT_MODEL's default: provider/model id
PROMPT = "You help a shop's customers. Use your skills and tools; never guess."
USER = "user"  # the conversation's tag that says whose it is: what its tools read
SESSIONS = uuid.UUID("0b6f5a64-4a43-4f9e-9c8e-6a1d2f3e4b5c")  # a conversation's id, made of the person and session
asked_by: list[str] = []  # whose run each order_status call was in, as the tool read it (the test looks)


class OrderAsked(Action):
    order: str


class StockAsked(Action):
    sku: str


class StoreSaid(Observation):
    """What a tool of the shop's says (OpenHands knows an event's class by its name: one of its own here)."""


class OrderStatus(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> StoreSaid:
        asked_by.append(conversation.state.tags[USER])  # the run's person, its conversation's tag, not the model's
        return StoreSaid.from_text(f"{action.order}: delivered 3 days ago")


class StockLevel(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> StoreSaid:
        return StoreSaid.from_text(f"{action.sku}: 4 in stock")


def _defined(name: str, asked: type[Action], executor: ToolExecutor, said: str) -> None:
    """A tool, OpenHands' own: its definition, registered by name for an Agent's `Tool(name=...)`."""
    def create(cls: Any, conv_state: Any = None, **params: Any) -> list[Any]:
        return [cls(description=said, action_type=asked, observation_type=StoreSaid, executor=executor)]

    made = type(f"Shop{name.title().replace('_', '')}Tool", (ToolDefinition[asked, StoreSaid],),
                {"name": name, "create": classmethod(create)})
    register_tool(f"shop/{name}", made)


_defined("order_status", OrderAsked, OrderStatus(), "Where an order is.")
_defined("stock_level", StockAsked, StockLevel(), "How many of an item are in stock.")


def model(chosen: str | None = None, key: str | None = None) -> LLM:
    """The agent's model, `chosen` (`provider/model id`; else AGENT_MODEL's), OpenHands' own LLM (LiteLLM's):
    Anthropic's, its key `key` (else ANTHROPIC_API_KEY), streaming. Another provider: not here yet."""
    provider, _, model_id = (chosen or os.environ.get("AGENT_MODEL", MODEL)).partition("/")
    if provider != "anthropic" or not model_id:
        raise ValueError(f"the model is anthropic/<model id> here: not {provider}/{model_id}")
    return LLM(model=f"anthropic/{model_id}", api_key=pydantic.SecretStr(key or os.environ["ANTHROPIC_API_KEY"]),
               usage_id="agent", stream=True)


def native(llm: LLM, place: platforms.Store | Path | str) -> Callable[..., LocalConversation]:
    """The session's Conversation, on `llm`, kept in `place` (its state and events, saved as they happen): a folder
    (a path, or a `file://` store: `<it>/kept`, its workspace `<it>/work`), or an S3's part (`s3://bucket/prefix`:
    `<prefix>/<its id>`, by AWS's own settings; its workspace a folder of this machine's, kept nowhere: the sample's
    tools write no files); `given`, what the invoker adds as it's made (its callbacks)."""
    skills = [skill for kind in load_skills_from_dir(str(SKILLS)) for skill in kind.values()]
    agent = Agent(llm=llm, tools=[Tool(name="shop/order_status"), Tool(name="shop/stock_level")],
                  system_prompt=PROMPT, agent_context=AgentContext(skills=skills))

    s3 = isinstance(place, platforms.Store) and place.uri.startswith("s3://")
    folder = None if s3 else Path(place.path if isinstance(place, platforms.Store) else place)

    def conversation(user: str, session_id: str, **given: Any) -> LocalConversation:
        named = uuid.uuid5(SESSIONS, f"{user}/{session_id}")
        if s3:
            bucket, prefix = place.s3
            kept = {"file_store": S3FileStore(bucket, f"{prefix}/{named.hex}"),
                    "workspace": str(Path(tempfile.gettempdir()) / "work" / named.hex)}
        else:
            kept = {"persistence_dir": str(folder / "kept"), "workspace": str(folder / "work")}
        return LocalConversation(agent=agent, conversation_id=named, visualizer=None, delete_on_close=False,
                                 tags={USER: user}, **kept, **given)
    return conversation


def closed(conversation: Any, result: Any) -> Any:
    """As a run ends: its conversation closed (it's kept in its folder). What an OpenHandsNative's `ended` takes."""
    conversation.close()
    return result


@functools.cache
def _serving() -> Callable[..., LocalConversation]:
    wired = platforms.here()
    if wired.model is None or wired.sessions is None:
        raise LookupError(f"{wired.agent.id} needs a model and its sessions: its platform gives neither a default "
                          "model nor, unless its agent.yaml needs them, sessions")
    access, model_id = wired.model
    key = access.credentials.read() if access.credentials else None
    return native(model(f"{access.provider}/{model_id}", key), wired.sessions)


def _conversation(user: str, session_id: str, **given: Any) -> LocalConversation:
    """The session's Conversation as the server serves it: on its wiring's model (made once, as the first is
    asked for), kept in its part of the sessions store."""
    return _serving()(user, session_id, **given)


served = {"native": _conversation, "ended": closed}  # what an OpenHandsNative takes besides: closed as a run ends
