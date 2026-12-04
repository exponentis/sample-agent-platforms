"""The native Strands agent invoked through the invoke DSL, on its own model (strands_agent.model(): AGENT_MODEL, Haiku
by default): what a real model reliably does, not its words. Run only when asked (-m live): network, a key, a few
cents."""
from __future__ import annotations

import httpx
import pytest

import strands_agent
from invoke_dsl import Agent, Session
from openapi_spec import check
from run_types import ToolCall, ToolResult
from local_platform import issuer
from served_process import running, streamed
from strands_invoker import StrandsNative

pytestmark = pytest.mark.live

@pytest.fixture
def session(tmp_path) -> Session[StrandsNative]:
    """A new conversation each test, kept in its folder."""
    return Agent.from_native("strands", strands_agent.native(strands_agent.model(), tmp_path), id="shop").session("C-1")


def called(pieces: list, name: str) -> list[ToolCall]:
    return [piece for piece in pieces if isinstance(piece, ToolCall) and piece.name == name]


def test_an_exchange_is_answered_with_its_code(session):
    result = session.run("Can I swap order A-1 for a bigger size?")
    assert result.status == "answered", result.error
    assert "EXC-7" in result.answer  # the skill's instructions say to give it
    assert strands_agent.asked_by[-1] == "C-1"  # order_status ran, in the session's user's run


def test_a_stream_gives_the_skill_read_and_the_tool_call_and_the_result_last(session):
    stream = session.stream("Can I swap order A-1 for a bigger size?")
    pieces = list(stream.pieces())
    assert stream.result is not None and stream.result.status == "answered", stream.result
    assert any(call.arguments.get("skill_name") == "exchanges" for call in called(pieces, "skills"))
    assert any(call.arguments.get("order") == "A-1" for call in called(pieces, "order_status"))
    calls = {piece.id for piece in pieces if isinstance(piece, ToolCall)}
    assert calls and calls <= {piece.id for piece in pieces if isinstance(piece, ToolResult)}  # each call, its result
    assert any(isinstance(piece, str) and piece.strip() for piece in pieces)


def test_gift_wrap_reads_its_skill_and_checks_the_stock(session):
    stream = session.stream("Can item S-1 be gift-wrapped?")
    pieces = list(stream.pieces())
    assert stream.result is not None and stream.result.status == "answered", stream.result
    assert any(call.arguments.get("skill_name") == "gift-wrap" for call in called(pieces, "skills"))
    assert any(call.arguments.get("sku") == "S-1" for call in called(pieces, "stock_level"))
    assert "$3" in stream.result.answer


def test_served_as_a_process_of_its_own_a_stream_and_then_the_same_session_over_http(tmp_path):
    """End to end: `python -m main` on the sample agent as it's served (strands_agent:served), its own model."""
    with running("strands", "strands_agent:served", tmp_path) as address:
        pieces = streamed(address, {"message": "Can I swap order A-1 for a bigger size?"}, sub="C-1")
        for piece in pieces:
            check("piece", piece)
        result = pieces[-1]["result"]
        assert result["status"] == "answered" and "EXC-7" in result["answer"], result
        calls = [piece["tool_call"] for piece in pieces if "tool_call" in piece]
        assert any(call["name"] == "skills" and call["arguments"].get("skill_name") == "exchanges" for call in calls)
        assert any(call["name"] == "order_status" and call["arguments"].get("order") == "A-1" for call in calls)
        again = httpx.post(f"{address}/invocations", timeout=120, headers=issuer().bearer("C-1"), json={
            "session_id": result["session_id"], "message": "Which order did I ask about?"}).json()
        check("result", again)
    assert again["status"] == "answered" and "A-1" in again["answer"], again  # only its session says so
