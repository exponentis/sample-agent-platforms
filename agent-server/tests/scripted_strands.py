"""A Strands model whose replies are given in advance, for tests and demos: no provider, no network."""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Mapping
from typing import Any

from strands.models.model import Model


class ScriptedModel(Model):
    """Replies given in advance, each for the last message the model is sent: the customer's message, a tool's
    result, a summary, an instruction. So it's pure: the same reply every time and in any process, whatever came
    before, a compacted conversation included. A reply is an assistant's content blocks (text and toolUse), or an
    exception it raises (a provider's error); a last message with no reply raises LookupError. Every reply uses
    `usage`. The tools offered don't matter: the script says which are called. `sent` keeps what each call was sent
    (the messages, the tool specs, the system prompt), for tests. `window`: its context window, in its config as a
    provider's model has it (None: it has none). A key ending in "..." is the start of what it's a reply to: for
    what has a part made anew each time (a background task's id)."""

    def __init__(self, replies: Mapping[str, list[dict] | Exception], *,
                 usage: Mapping[str, int] | None = None, window: int | None = 200_000):
        self.replies = dict(replies)
        self.usage = dict(usage or {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0})
        self.sent: list[tuple[list[dict], Any, str | None]] = []
        self.window = window

    def update_config(self, **model_config: Any) -> None:
        pass

    def get_config(self) -> dict:
        return {"model_id": "scripted", **({"context_window_limit": self.window} if self.window else {})}

    async def structured_output(self, output_model: Any, prompt: Any, system_prompt: str | None = None,
                                **kwargs: Any) -> AsyncGenerator[dict, None]:
        raise NotImplementedError("the script gives replies, not structured output")
        yield {}  # an async generator, as Model's is

    async def stream(self, messages: list[dict], tool_specs: Any = None, system_prompt: str | None = None,
                     **kwargs: Any) -> AsyncGenerator[dict, None]:
        self.sent.append((messages, tool_specs, system_prompt))
        last = _last_text(messages)
        begun = [key for key in self.replies if key.endswith("...") and last.startswith(key[:-3])]
        if last not in self.replies and not begun:
            raise LookupError(f"the script has no reply to {last!r}")
        found = self.replies[last if last in self.replies else begun[0]]
        if isinstance(found, Exception):
            raise found
        yield {"messageStart": {"role": "assistant"}}
        for block in found:
            if "toolUse" in block:
                use = block["toolUse"]
                started = {"toolUse": {"toolUseId": use["toolUseId"], "name": use["name"]}}
                yield {"contentBlockStart": {"start": started}}
                yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps(use.get("input", {}))}}}}
            else:
                yield {"contentBlockDelta": {"delta": {"text": block["text"]}}}
            yield {"contentBlockStop": {}}
        calls = any("toolUse" in block for block in found)
        yield {"messageStop": {"stopReason": "tool_use" if calls else "end_turn"}}
        yield {"metadata": {"usage": self.usage, "metrics": {"latencyMs": 0}}}


def _last_text(messages: list[dict]) -> str:
    """The last message's last block, as text: a text block's, or a tool result's."""
    if not messages or not messages[-1].get("content"):
        return ""
    block = messages[-1]["content"][-1]
    if "toolResult" in block:
        return "".join(part.get("text", "") for part in block["toolResult"].get("content", []))
    return block.get("text", "")
