"""End to end on OpenHands: HTTP → the server → invocations → the Agent and its session → OpenHandsInvoker → the
native agent (its Conversation). In this process, by Starlette's test client, on the app the entry point makes
(main.served); and as a process of its own (`python -m main`, uvicorn), called over HTTP. On scripted LLMs: no
network. Each answer and piece checked against spec/openapi.json."""
from __future__ import annotations

import asyncio
import json
import signal
import threading
import time
import uuid
from typing import Any

import httpx
import pytest
from openhands.sdk import Agent as NativeAgent
from openhands.sdk import LocalConversation, Tool
from openhands.sdk.security.analyzer import SecurityAnalyzerBase
from openhands.sdk.security.confirmation_policy import ConfirmRisky
from openhands.sdk.security.risk import SecurityRisk
from openhands.sdk.tool import Action, Observation, ToolDefinition, ToolExecutor, register_tool
from starlette.testclient import TestClient

import openhands_agent
import main
import platforms
import served_scripted
from invoke_dsl import Agent
from openapi_spec import check
from scripted_openhands import ScriptedLLM, assistant, tool_call
from local_platform import issuer, placed, platform
from served_process import busy, running, started, streamed
from server import GRACE

SESSIONS = uuid.UUID("3c9a1e57-6d2b-4f80-b4e1-8a7d0c5f2e19")


def client(agent: Agent) -> TestClient:
    """The agent served as the entry point serves it, on the tests' platform; each call's token ann's."""
    return TestClient(main.served(agent, platform()), headers=issuer().bearer())


@pytest.fixture
def shop(tmp_path, monkeypatch) -> Agent:
    """The sample agent, as the entry point makes it (`python -m main`, its entry served_scripted:openhands), its
    conversations in the test's folder (its part of the sessions store)."""
    for setting, value in placed(tmp_path, "openhands", "served_scripted:openhands").items():
        monkeypatch.setenv(setting, value)
    served_scripted._openhands.cache_clear()  # its conversations in this test's folder
    return main.agent(platforms.here())


def test_a_conversation_goes_on_across_requests(shop):
    with client(shop) as served:
        first = served.post("/invocations", json={"message": served_scripted.ASKED}).json()
        check("result", first)
        assert (first["status"], first["answer"]) == ("answered", served_scripted.ANSWER), first
        again = served.post("/invocations", json={"session_id": first["session_id"],
                                                  "message": served_scripted.AGAIN}).json()
    assert (again["answer"], again["session_id"]) == (served_scripted.LEFT, first["session_id"]), again
    conversation = served_scripted._openhands()("ann", first["session_id"])  # its LLM's last call's messages
    llm = conversation.agent.llm
    conversation.close()
    heard = ["".join(getattr(part, "text", "") for part in one.content) for one in llm.sent[-1][0]
             if one.role == "user"]
    assert heard[:1] == [served_scripted.ASKED] and heard[-1] == served_scripted.AGAIN, heard  # the session's


def test_a_stream_over_http_gives_the_tools_activity_then_the_text_and_the_result(shop):
    with client(shop) as served:
        answer = served.post("/", json={"message": served_scripted.ASKED},
                             headers={"Accept": "text/event-stream"})
    pieces = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]
    for piece in pieces:
        check("piece", piece)
    assert [next(iter(one)) for one in pieces] == ["tool_call", "tool_result", "tool_call", "tool_result", "text",
                                                   "result"], pieces
    assert [one["tool_call"]["name"] for one in pieces if "tool_call" in one] == ["invoke_skill", "stock_level"]
    assert pieces[-1]["result"]["answer"] == served_scripted.ANSWER


class ServedRefundAsked(Action):
    order_id: str


class ServedSaid(Observation):
    """What the served test's tool says (OpenHands knows a class by its name, process-wide: each here its own)."""


class ServedRefunding(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> ServedSaid:
        return ServedSaid.from_text(f"Refunded {action.order_id}.")


class ServedRefundTool(ToolDefinition[ServedRefundAsked, ServedSaid]):
    name = "refund"

    @classmethod
    def create(cls, conv_state: Any = None, **params: Any) -> list[Any]:
        return [cls(description="Refund an order.", action_type=ServedRefundAsked, observation_type=ServedSaid,
                    executor=ServedRefunding())]


register_tool("served/refund", ServedRefundTool)


class ServedRefunds(SecurityAnalyzerBase):
    """The app's analyzer: a refund waits for a person (its ConfirmRisky policy)."""

    def security_risk(self, action: Any) -> SecurityRisk:
        return SecurityRisk.HIGH if action.tool_name == "refund" else SecurityRisk.LOW


def conversations(llm: ScriptedLLM, place: Any, asking: bool = False) -> Any:
    native = NativeAgent(llm=llm, tools=[Tool(name="served/refund")], system_prompt="Be brief.")

    def made(user: str, session: str, **given: Any) -> LocalConversation:
        conversation = LocalConversation(agent=native, workspace=str(place / "work"),
                                         persistence_dir=str(place / "kept"),
                                         conversation_id=uuid.uuid5(SESSIONS, f"{user}/{session}"), visualizer=None,
                                         delete_on_close=False, tags={"user": user}, **given)
        if asking:
            conversation.set_security_analyzer(ServedRefunds())
            conversation.set_confirmation_policy(ConfirmRisky())
        return conversation
    return made


def state(served: TestClient, session: str) -> dict:
    said = served.post("/", json={"session_id": session, "state": True}).json()
    check("session_state", said)
    return said


def test_an_approval_waits_over_http_and_goes_on_as_decided(tmp_path):
    llm = ScriptedLLM(replies={"Refund O-1.": assistant("", tool_call("t1", "refund", {"order_id": "O-1"})),
                               "Refunded O-1.": "Done: refunded O-1.",
                               "Action rejected: Too much.": "Not refunded: too much."})
    agent = Agent.from_native("openhands", conversations(llm, tmp_path, asking=True), ended=openhands_agent.closed)
    with client(agent) as served:
        assert state(served, "s-1") == {"state": "idle", "pending": [], "answer": None, "tasks": False}
        waits = served.post("/", json={"session_id": "s-1", "message": "Refund O-1."}).json()
        check("result", waits)
        assert waits["status"] == "waiting" and waits["pending"] == [
            {"id": "t1", "name": "refund", "arguments": {"order_id": "O-1"}}], waits
        assert state(served, "s-1") == {"state": "waiting", "pending": waits["pending"], "answer": None,
                                        "tasks": False}  # the answer lost, what waits read again
        busy = served.post("/", json={"session_id": "s-1", "message": "Hello?"})
        assert (busy.status_code, busy.json()["reason"]) == (409, "run_waits")
        edited = served.post("/", json={"session_id": "s-1", "decisions": {
            "t1": {"approved": True, "arguments": {"order_id": "O-2"}}}})
        assert (edited.status_code, edited.json()["reason"]) == (400, "not_offered")  # OpenHands hasn't it
        assert "approve.edit" in edited.json()["error"]
        done = served.post("/", json={"session_id": "s-1", "approve": ["t1"]}).json()
        assert (done["status"], done["answer"]) == ("answered", "Done: refunded O-1."), done
        assert state(served, "s-1") == {"state": "idle", "pending": [], "answer": "Done: refunded O-1.",
                                        "tasks": False}
        nothing = served.post("/", json={"session_id": "s-1", "approve": ["t1"]})
        assert (nothing.status_code, nothing.json()["reason"]) == (409, "nothing_waits")
        served.post("/", json={"session_id": "s-2", "message": "Refund O-1."})
        denied = served.post("/", json={"session_id": "s-2", "decisions": {
            "t1": {"approved": False, "why": "Too much."}}}).json()
    assert denied["answer"] == "Not refunded: too much.", denied


REPLYING = threading.Event()


class ServedSlow(ScriptedLLM):
    """The reply to the first message a while coming; `REPLYING` set as it's asked."""

    async def acompletion(self, messages: Any, *more: Any, **named: Any) -> Any:
        if [part.text for part in messages[-1].content] == ["Wait."]:
            REPLYING.set()
            await asyncio.sleep(10)
        return await super().acompletion(messages, *more, **named)


def test_a_stop_over_http_stops_the_run_another_request_has_in_progress(tmp_path):
    llm = ServedSlow(replies={"Wait.": "Waited.", "Wait.Hello again.": "Hello."})  # the stopped message, joined
    agent = Agent.from_native("openhands", conversations(llm, tmp_path), ended=openhands_agent.closed)
    REPLYING.clear()
    with client(agent) as served:
        gave: list = []
        thread = threading.Thread(target=lambda: gave.append(served.post("/", json={
            "session_id": "s-1", "message": "Wait."}).json()), daemon=True)
        thread.start()
        assert REPLYING.wait(30)
        assert state(served, "s-1")["state"] == "running"  # read without opening the conversation
        began = time.monotonic()
        stopped = served.post("/", json={"session_id": "s-1", "stop": True}).json()
        assert stopped == {"stopped": True}
        thread.join(5)
        assert time.monotonic() - began < 2 and gave and gave[0]["status"] == "stopped", gave
        again = served.post("/", json={"session_id": "s-1", "message": "Hello again."}).json()
    assert again["answer"] == "Hello.", again


def test_end_and_delete_are_the_apps_and_not_offered_without_it_over_http(shop):
    with client(shop) as served:
        for event in ({"end": True}, {"delete": True}):
            refused = served.post("/", json={"session_id": "s-1", **event})
            assert refused.status_code == 400  # NotOffered: the app gave no `released`
            check("refusal", refused.json())


def test_as_a_process_of_its_own_over_http(tmp_path):
    with running("openhands", "served_scripted:openhands", tmp_path) as address:
        health = httpx.get(f"{address}/ping").json()
        assert health == {"ok": True, "status": "Healthy", "framework": "openhands"}, health
        first = httpx.post(f"{address}/invocations", headers=issuer().bearer(), json={"message": served_scripted.ASKED},
                           timeout=60).json()
        check("result", first)
        assert first["answer"] == served_scripted.ANSWER, first
        pieces = streamed(address, {"session_id": first["session_id"],
                                    "message": served_scripted.AGAIN})
        for piece in pieces:
            check("piece", piece)
        assert pieces[-1]["result"]["answer"] == served_scripted.LEFT and {"text": served_scripted.LEFT} in pieces, \
            pieces


def test_a_stop_as_a_runs_conversation_is_opened_is_had_by_that_run(tmp_path):
    """The run's stop is had from its first moment: one asked while the app's function opens its conversation is
    taken as its run begins, not lost to a pause OpenHands' own run start overwrites."""
    opening, opened = threading.Event(), threading.Event()
    llm = ScriptedLLM(replies={"Hi.": "Hello.", "Hi.Again.": "Hello again."})  # the stopped message, joined
    made = conversations(llm, tmp_path)

    def slowly(user: str, session: str, **given: Any) -> LocalConversation:
        opening.set()
        opened.wait(10)
        return made(user, session, **given)

    agent = Agent.from_native("openhands", slowly, ended=openhands_agent.closed)
    with client(agent) as served:
        gave: list = []
        thread = threading.Thread(target=lambda: gave.append(served.post("/", json={
            "session_id": "s-1", "message": "Hi."}).json()), daemon=True)
        thread.start()
        try:
            assert opening.wait(10)
            assert served.post("/", json={"session_id": "s-1", "stop": True}).json() == {
                "stopped": True}
        finally:  # its opener let go, whatever the test found
            opened.set()
        thread.join(10)
        assert gave and gave[0]["status"] == "stopped", gave
        check("result", gave[0])
        again = served.post("/", json={"session_id": "s-1", "message": "Again."}).json()
    assert again["answer"] == "Hello again.", again


def test_a_conversation_the_apps_function_cant_open_is_the_runs_failure_not_a_refusal(tmp_path):
    """Its model's key missing, say: a failed run (as Strands' Agent not made is), not a 409 as if the event were
    wrong."""
    def unopened(user: str, session: str, **given: Any) -> LocalConversation:
        raise KeyError("ANTHROPIC_API_KEY")

    with client(Agent.from_native("openhands", unopened, ended=openhands_agent.closed)) as served:
        failed = served.post("/", json={"session_id": "s-1", "message": "Hi."})
    assert failed.status_code == 200 and failed.json()["status"] == "failed", failed.json()
    assert failed.json()["error"] == "KeyError: 'ANTHROPIC_API_KEY'"
    check("result", failed.json())


def test_stopped_as_a_place_stops_it_its_run_is_asked_to_stop_and_answered_stopped(tmp_path):
    with started("openhands", "served_scripted:openhands", tmp_path) as (address, process):
        gave: list = []
        thread = threading.Thread(target=lambda: gave.append(httpx.post(
            address, headers=issuer().bearer(), timeout=60, json={"message": served_scripted.SLOW}).json()),
            daemon=True)
        thread.start()
        busy(address)
        began = time.monotonic()
        process.send_signal(signal.SIGTERM)
        thread.join(30)
        process.wait(30)
        assert time.monotonic() - began < GRACE
    assert gave and gave[0]["status"] == "stopped", gave
    said = " ".join((tmp_path / "server.log").read_text().split())  # as written: a log formatter may wrap it
    assert "stopping: 1 run(s) in progress asked" in said
