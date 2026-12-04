"""A simple native Strands agent: a shop's assistant, two tools and two skills (Strands' own AgentSkills, from
skills/). Plain Strands, nothing of the invoke DSL. `native(model, place)` gives what a StrandsNative takes: a
function of a person's session giving its Agent (Strands' Agent is one conversation, held in memory), the session's
conversation kept in `place` by Strands' own session managers (`kept`: a folder's, FileSessionManager; an S3 part's,
S3SessionManager), so each run goes on from the last. Its model:
`model()`, the agent's own choice (AGENT_MODEL), or any other the caller gives (a test's scripted one). `served`: the
agent as the server serves it (`python -m main`, its entry `strands_agent:served`), on the model its wiring gives,
its sessions kept in its part of the platform's sessions store (a folder, or an S3's)."""
from __future__ import annotations

import functools
import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from strands import Agent, tool
from strands.session import FileSessionManager, S3SessionManager
from strands.session.session_manager import SessionManager
from strands.vended_plugins.skills import AgentSkills, Skill

import platforms

SKILLS = Path(__file__).parent / "skills"  # exchanges/ and gift-wrap/, each a SKILL.md
MODEL = "anthropic/claude-haiku-5-5"  # AGENT_MODEL's default: provider/model id
PROMPT = "You help a shop's customers. Use your skills and tools; never guess."
asked_by: list[str] = []  # whose run each order_status call was in, as the tool read it (the test looks)


@tool(context=True)
def order_status(order: str, tool_context) -> str:
    """Where an order is."""
    asked_by.append(tool_context.invocation_state["user"])  # the run's person, given by the invoker, not the model
    return f"{order}: delivered 3 days ago"


@tool
def stock_level(sku: str) -> str:
    """How many of an item are in stock."""
    return f"{sku}: 4 in stock"


def model(chosen: str | None = None, key: str | None = None) -> Any:
    """The agent's model, `chosen` (`provider/model id`; else AGENT_MODEL's), in Strands' own class for the provider:
    Anthropic's (AnthropicModel; its key `key`, else ANTHROPIC_API_KEY, read by Anthropic's client). Another
    provider: not here yet."""
    provider, _, model_id = (chosen or os.environ.get("AGENT_MODEL", MODEL)).partition("/")
    if provider != "anthropic" or not model_id:
        raise ValueError(f"the model is anthropic/<model id> here: not {provider}/{model_id}")
    from strands.models.anthropic import AnthropicModel  # Anthropic's client, only where it's used
    return AnthropicModel(model_id=model_id, max_tokens=4096, **({"client_args": {"api_key": key}} if key else {}))


SESSIONS = uuid.UUID("7e1d4c2a-9b3f-4a6e-8c5d-2f0a1b3c4d5e")  # a conversation's name, made of the person and session


def kept_as(user: str, session_id: str) -> str:
    """The name a session's conversation is kept by: one a person and session (an id has no "/": the pair is told
    apart), and a folder's name whatever the person's id says."""
    return str(uuid.uuid5(SESSIONS, f"{user}/{session_id}"))


def kept(user: str, session_id: str, place: platforms.Store | Path | str) -> SessionManager:
    """Where the session's conversation is kept, by Strands' own session manager for it: a folder (a path, or a
    `file://` store), FileSessionManager; an S3 part (`s3://bucket/prefix`), S3SessionManager, its endpoint, region
    and keys AWS's own settings (the platform's S3 on this machine, AWS's on AWS)."""
    named = kept_as(user, session_id)
    if isinstance(place, platforms.Store) and place.uri.startswith("s3://"):
        bucket, prefix = place.s3
        return S3SessionManager(session_id=named, bucket=bucket, prefix=prefix)
    return FileSessionManager(session_id=named,
                              storage_dir=str(place.path if isinstance(place, platforms.Store) else place))


def native(model: Any, place: platforms.Store | Path | str) -> Callable[[str, str], Agent]:
    """The session's Agent, on `model`: a new one each run, its conversation read from `place` and kept there as it
    goes (`kept`: a session's messages and state)."""
    def agent(user: str, session_id: str) -> Agent:
        return Agent(model=model, system_prompt=PROMPT, tools=[order_status, stock_level],
                     plugins=[AgentSkills(skills=Skill.from_directory(SKILLS))], callback_handler=None,
                     session_manager=kept(user, session_id, place))
    return agent


@functools.cache
def _serving() -> Callable[[str, str], Agent]:
    wired = platforms.here()
    if wired.model is None or wired.sessions is None:
        raise LookupError(f"{wired.agent.id} needs a model and its sessions: its platform gives neither a default "
                          "model nor, unless its agent.yaml needs them, sessions")
    access, model_id = wired.model
    key = access.credentials.read() if access.credentials else None
    return native(model(f"{access.provider}/{model_id}", key), wired.sessions)


def served(user: str, session_id: str) -> Agent:
    """The session's Agent as the server serves it: on its wiring's model (made once, as the first session is
    asked for), its sessions kept in its part of the sessions store."""
    return _serving()(user, session_id)
