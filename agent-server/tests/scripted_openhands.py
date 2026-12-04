"""An OpenHands LLM whose replies are given in advance, for tests and demos: no provider, no network. The project's
(tests/scripted/openhands.py), copied; one addition, as its Strands model has it: a key ending in "..." is the start of
what it's a reply to (a skill's text, which OpenHands ends with where the skill's folder is)."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from litellm.types.utils import Delta, ModelResponse, ModelResponseStream, StreamingChoices
from openhands.sdk.llm import LLM, LLMResponse, Message, MessageToolCall, TextContent
from pydantic import Field

if TYPE_CHECKING:
    from openhands.sdk.llm import LLMCallContext
    from openhands.sdk.llm.streaming import TokenCallbackType
    from openhands.sdk.tool import ToolDefinition


class ScriptedLLM(LLM):
    """Replies given in advance, each for the last message the model is sent: the customer's message, a tool's
    result, a summary, an instruction. So it's pure: the same reply every time and in any process, whatever came
    before, a compacted conversation included. A reply is an OpenHands Message (`assistant(...)` makes one), text
    (the assistant's answer), or an exception it raises (a provider's error, LLMContextWindowExceedError); a last
    message with no reply raises LookupError. Every reply adds `usage` (its input and output tokens) and `cost` to
    the LLM's metrics, as a provider's call does (OpenHands counts them only of an LLM of its own class: a test gives
    them to the conversation); given a token callback, its text is streamed to it. The tools offered don't matter:
    the script says which are called. `sent` keeps what each call was sent (the messages, and each tool as it's
    offered, in OpenAI's shape), for tests.

    OpenHands' own TestLLM gives its replies in order, whatever it's sent, and keeps nothing of it."""

    replies: dict[str, Any] = Field(default_factory=dict)
    usage: tuple[int, int] = (0, 0)
    cost: float = 0.0
    sent: list[tuple[list[Message], list[dict[str, Any]] | None]] = Field(default_factory=list)

    def __init__(self, **fields: Any):
        super().__init__(**{"model": "scripted", "usage_id": "scripted", **fields})  # LLM's check wants them given

    def completion(self, messages: list[Message], tools: Sequence[ToolDefinition] | None = None,
                   add_security_risk_prediction: bool = False, on_token: TokenCallbackType | None = None,
                   call_context: LLMCallContext | None = None, **kwargs: Any) -> LLMResponse:
        offered = [dict(tool.to_openai_tool()) for tool in tools] if tools else None
        self.sent.append(([message.model_copy(deep=True) for message in messages], offered))
        last = "".join(part.text for part in messages[-1].content if isinstance(part, TextContent)) if messages else ""
        key = last if last in self.replies else next(
            (one for one in self.replies if one.endswith("...") and last.startswith(one[:-3])), None)
        if key is None:
            raise LookupError(f"the script has no reply to {last!r}")
        found = self.replies[key]
        if isinstance(found, BaseException):
            raise found
        said = found.model_copy(deep=True) if isinstance(found, Message) else assistant(found)
        text = "".join(part.text for part in said.content if isinstance(part, TextContent))
        if on_token is not None and text:  # streamed, as a provider streams: here, the text in one chunk
            on_token(ModelResponseStream(choices=[StreamingChoices(delta=Delta(content=text))]))
        self.metrics.add_token_usage(prompt_tokens=self.usage[0], completion_tokens=self.usage[1],
                                     cache_read_tokens=0, cache_write_tokens=0, context_window=0,
                                     response_id=f"scripted-{len(self.sent)}")
        if self.cost:
            self.metrics.add_cost(self.cost)
        return LLMResponse(message=said, metrics=self.metrics.get_snapshot(),
                           raw_response=ModelResponse(model=self.model))


    async def acompletion(self, messages: list[Message], tools: Sequence[ToolDefinition] | None = None,
                          add_security_risk_prediction: bool = False, on_token: TokenCallbackType | None = None,
                          call_context: LLMCallContext | None = None, **kwargs: Any) -> LLMResponse:
        """The same reply, to its async run (`arun`)."""
        return self.completion(messages, tools, add_security_risk_prediction, on_token, call_context, **kwargs)


def assistant(said: str = "", *calls: MessageToolCall) -> Message:
    """The assistant's message, for a ScriptedLLM's reply: what it says, and the tools it calls (`tool_call`)."""
    return Message(role="assistant", content=[TextContent(text=said)] if said else [], tool_calls=list(calls) or None)


def tool_call(call_id: str, name: str, arguments: Mapping[str, Any] | str) -> MessageToolCall:
    """One tool call, as OpenHands' LLM gives them: `arguments` as JSON text."""
    return MessageToolCall(id=call_id, name=name, origin="completion",
                           arguments=arguments if isinstance(arguments, str) else json.dumps(arguments))
