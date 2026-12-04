"""End to end on Strands: HTTP → the server → invocations → the Agent and its session → StrandsInvoker → the native
agent. In this process, by Starlette's test client, on the app the entry point makes (main.served); and as a process
of its own (`python -m main`, uvicorn), called over HTTP. On scripted models: no network. Each answer and piece
checked against spec/openapi.json."""
from __future__ import annotations

import json
import signal
import threading
import time
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient
from strands import Agent as NativeAgent
from strands import tool
from strands.hooks import BeforeToolCallEvent
from strands.session import FileSessionManager

import main
import platforms
import served_scripted
from invoke_dsl import Agent
from openapi_spec import check
from local_platform import issuer, placed, platform
from served_process import busy, running, started, streamed
from server import GRACE
from scripted_strands import ScriptedModel
from strands_agent import kept_as


def kept(place: Any, user: str, session: str) -> FileSessionManager:
    return FileSessionManager(session_id=kept_as(user, session), storage_dir=str(place))


def client(agent: Agent) -> TestClient:
    """The agent served as the entry point serves it, on the tests' platform; each call's token ann's."""
    return TestClient(main.served(agent, platform()), headers=issuer().bearer())


@pytest.fixture
def shop(tmp_path, monkeypatch) -> Agent:
    """The sample agent, as the entry point makes it (`python -m main`, its entry served_scripted:strands), its
    sessions in the test's folder (its part of the sessions store)."""
    for setting, value in placed(tmp_path, "strands", "served_scripted:strands").items():
        monkeypatch.setenv(setting, value)
    served_scripted._strands.cache_clear()  # its sessions in this test's folder
    return main.agent(platforms.here())


def test_a_conversation_goes_on_across_requests(shop):
    with client(shop) as served:
        first = served.post("/invocations", json={"message": served_scripted.ASKED}).json()
        check("result", first)
        assert (first["status"], first["answer"]) == ("answered", served_scripted.ANSWER), first
        again = served.post("/invocations", json={"session_id": first["session_id"],
                                                  "message": served_scripted.AGAIN}).json()
    assert (again["answer"], again["session_id"]) == (served_scripted.LEFT, first["session_id"]), again
    kept_now = served_scripted.strands("ann", first["session_id"]).messages  # the session's Agent, made again
    said = [block["text"] for message in kept_now if message["role"] == "user" for block in message["content"]
            if "text" in block]
    assert said == [served_scripted.ASKED, served_scripted.AGAIN], said  # both, kept by its FileSessionManager


def test_a_stream_over_http_gives_the_tools_activity_then_the_text_and_the_result(shop):
    with client(shop) as served:
        answer = served.post("/", json={"message": served_scripted.ASKED},
                             headers={"Accept": "text/event-stream"})
    pieces = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]
    for piece in pieces:
        check("piece", piece)
    assert [next(iter(one)) for one in pieces] == ["tool_call", "tool_result", "tool_call", "tool_result", "text",
                                                   "result"], pieces
    assert [one["tool_call"]["name"] for one in pieces if "tool_call" in one] == ["skills", "stock_level"]
    assert pieces[-1]["result"]["answer"] == served_scripted.ANSWER


@tool
def refund(order_id: str) -> str:
    """Refund an order."""
    return f"Refunded {order_id}."


def asking(event: BeforeToolCallEvent) -> None:
    """The app's own hook: a refund waits for a person; approved, it runs with their arguments, if they gave any."""
    if event.tool_use["name"] != "refund":
        return
    said = event.interrupt("approval", reason={"name": "refund", "arguments": dict(event.tool_use["input"])})
    if isinstance(said, dict) and said.get("approved"):
        event.tool_use["input"] = dict(said["arguments"])
    elif said != "approved":
        event.cancel_tool = str(said)


def refunding(place: Any) -> Agent:
    model = ScriptedModel({"Refund O-1.": [{"toolUse": {"toolUseId": "t1", "name": "refund",
                                                        "input": {"order_id": "O-1"}}}],
                           "Refunded O-2.": [{"text": "Done: refunded O-2."}],
                           "Too much.": [{"text": "Not refunded: too much."}]})

    def made(user: str, session: str) -> NativeAgent:
        native = NativeAgent(model=model, tools=[refund], callback_handler=None,
                             session_manager=kept(place, user, session))
        native.hooks.add_callback(BeforeToolCallEvent, asking)
        return native
    return Agent.from_native("strands", made)


def state(served: TestClient, session: str) -> dict:
    said = served.post("/", json={"session_id": session, "state": True}).json()
    check("session_state", said)
    return said


def test_an_approval_waits_over_http_and_goes_on_as_decided(tmp_path):
    with client(refunding(tmp_path)) as served:
        assert state(served, "s-1") == {"state": "idle", "pending": [], "answer": None, "tasks": False}
        waits = served.post("/", json={"session_id": "s-1", "message": "Refund O-1."}).json()
        check("result", waits)
        assert waits["status"] == "waiting" and waits["pending"][0]["arguments"] == {"order_id": "O-1"}, waits
        asked = waits["pending"][0]["id"]
        assert state(served, "s-1") == {"state": "waiting", "pending": waits["pending"], "answer": None,
                                        "tasks": False}  # the answer lost, what waits read again
        busy = served.post("/", json={"session_id": "s-1", "message": "Hello?"})
        assert (busy.status_code, busy.json()["reason"]) == (409, "run_waits")  # a message while a run waits
        check("refusal", busy.json())
        done = served.post("/", json={"session_id": "s-1", "decisions": {
            asked: {"approved": True, "arguments": {"order_id": "O-2"}}}}).json()
        assert (done["status"], done["answer"]) == ("answered", "Done: refunded O-2."), done
        assert state(served, "s-1") == {"state": "idle", "pending": [], "answer": "Done: refunded O-2.",
                                        "tasks": False}
        nothing = served.post("/", json={"session_id": "s-1", "approve": [asked]})
        assert (nothing.status_code, nothing.json()["reason"]) == (409, "nothing_waits")
        waits = served.post("/", json={"session_id": "s-2", "message": "Refund O-1."}).json()
        denied = served.post("/", json={"session_id": "s-2", "decisions": {
            waits["pending"][0]["id"]: {"approved": False, "why": "Too much."}}}).json()
    assert denied["answer"] == "Not refunded: too much.", denied


STARTED, RELEASED = threading.Event(), threading.Event()


@tool
def wait_for_scan(parcel_id: str) -> str:
    """Wait till a parcel is scanned."""
    STARTED.set()
    RELEASED.wait(10)
    return "P-1 was scanned"


def test_a_stop_over_http_stops_the_run_another_request_has_in_progress(tmp_path):
    model = ScriptedModel({"Wait for P-1's scan.": [{"toolUse": {"toolUseId": "w1", "name": "wait_for_scan",
                                                                 "input": {"parcel_id": "P-1"}}}],
                           "P-1 was scanned": RuntimeError("the model was asked again after the stop"),
                           "Hello again.": [{"text": "Hello."}]})
    agent = Agent.from_native("strands", lambda user, session: NativeAgent(
        model=model, tools=[wait_for_scan], callback_handler=None, session_manager=kept(tmp_path, user, session)))
    STARTED.clear()
    RELEASED.clear()
    with client(agent) as served:
        gave: list = []
        thread = threading.Thread(target=lambda: gave.append(served.post("/", json={
            "session_id": "s-1", "message": "Wait for P-1's scan."}).json()), daemon=True)
        thread.start()
        assert STARTED.wait(30), "the tool was never called"
        threading.Timer(1, RELEASED.set).start()
        began = time.monotonic()
        stopped = served.post("/", json={"session_id": "s-1", "stop": True}).json()
        assert stopped == {"stopped": True} and time.monotonic() - began < 0.5
        thread.join(30)
        assert gave and gave[0]["status"] == "stopped", gave
        again = served.post("/", json={"session_id": "s-1", "message": "Hello again."}).json()
    assert again["answer"] == "Hello.", again


def test_end_and_delete_over_http_and_a_deleted_session_starts_anew(shop, tmp_path):
    with client(shop) as served:
        first = served.post("/", json={"session_id": "s-1", "message": served_scripted.ASKED})
        assert first.json()["status"] == "answered"
        assert served.post("/", json={"session_id": "s-1", "end": True}).json() == {"ended": False}
        folder = tmp_path / "shop" / "sessions" / f"session_{kept_as('ann', 's-1')}"  # its part of the store
        assert folder.is_dir()  # ended: its conversation kept (no sandbox to release)
        assert served.post("/", json={"session_id": "s-1", "delete": True}).json() == {
            "deleted": True}
        assert not folder.exists()  # Strands' own delete_session
        nothing = served.post("/", json={"session_id": "s-1", "recover": True})
    assert (nothing.status_code, nothing.json()["reason"]) == (409, "nothing_cut_short")
    check("refusal", nothing.json())


def test_as_a_process_of_its_own_over_http(tmp_path):
    with running("strands", "served_scripted:strands", tmp_path) as address:
        health = httpx.get(f"{address}/ping").json()
        assert health == {"ok": True, "status": "Healthy", "framework": "strands"}, health
        first = httpx.post(f"{address}/invocations", headers=issuer().bearer(), json={"message": served_scripted.ASKED},
                           timeout=60).json()
        check("result", first)
        assert first["answer"] == served_scripted.ANSWER, first
        pieces = streamed(address, {"session_id": first["session_id"],
                                    "message": served_scripted.AGAIN})
        for piece in pieces:
            check("piece", piece)
        assert pieces == [{"text": served_scripted.LEFT}, pieces[-1]] and pieces[-1]["result"]["answer"] == \
            served_scripted.LEFT, pieces
        refused = httpx.post(address, headers=issuer().bearer(), json={})
        assert refused.status_code == 400
        check("refusal", refused.json())


def test_a_second_call_on_a_session_in_progress_is_refused_and_its_conversation_kept_whole(shop):
    """Two runs at once would each write the session's messages, the second's over the first's: the second is
    refused (409), the first's kept."""
    with client(shop) as served:
        gave: list = []
        thread = threading.Thread(target=lambda: gave.append(served.post("/", json={
            "session_id": "s-1", "message": served_scripted.SLOW}).json()), daemon=True)
        thread.start()
        until = time.monotonic() + 10
        while served.get("/ping").json()["status"] != "HealthyBusy":
            assert time.monotonic() < until, "the run never began"
            time.sleep(0.02)
        second = served.post("/", json={"session_id": "s-1", "message": served_scripted.AGAIN})
        assert (second.status_code, second.json()["reason"]) == (409, "busy"), second.json()
        check("refusal", second.json())
        assert state(served, "s-1")["state"] == "running"  # read without opening the session
        thread.join(30)
    assert gave[0]["answer"] == served_scripted.WAITED, gave
    kept_now = served_scripted.strands("ann", "s-1").messages
    said = [block["text"] for message in kept_now for block in message["content"] if "text" in block]
    assert said == [served_scripted.SLOW, served_scripted.WAITED], said


REFUNDING, REFUNDED = threading.Event(), threading.Event()
REFUNDS: list[str] = []


@tool
def slow_refund(order_id: str) -> str:
    """Refund an order, slowly."""
    REFUNDS.append(order_id)
    REFUNDING.set()
    REFUNDED.wait(10)
    return f"Refunded {order_id}."


def test_an_approval_sent_twice_runs_the_call_once(tmp_path):
    model = ScriptedModel({"Refund O-1.": [{"toolUse": {"toolUseId": "t1", "name": "slow_refund",
                                                        "input": {"order_id": "O-1"}}}],
                           "Refunded O-1.": [{"text": "Done."}]})

    def asking_too(event: BeforeToolCallEvent) -> None:
        if event.interrupt("approval", reason={"name": "slow_refund"}) != "approved":
            event.cancel_tool = "Not approved."

    def made(user: str, session: str) -> NativeAgent:
        native = NativeAgent(model=model, tools=[slow_refund], callback_handler=None,
                             session_manager=kept(tmp_path, user, session))
        native.hooks.add_callback(BeforeToolCallEvent, asking_too)
        return native

    REFUNDING.clear()
    REFUNDED.clear()
    REFUNDS.clear()
    with client(Agent.from_native("strands", made)) as served:
        waits = served.post("/", json={"session_id": "s-1", "message": "Refund O-1."}).json()
        approve = {"session_id": "s-1", "approve": [waits["pending"][0]["id"]]}
        gave: list = []
        thread = threading.Thread(target=lambda: gave.append(served.post("/", json=approve).json()), daemon=True)
        thread.start()
        try:
            assert REFUNDING.wait(10)
            again = served.post("/", json=approve)  # a double click
            assert again.status_code == 409, again.json()
        finally:  # the refund let go, whatever the test found
            REFUNDED.set()
        thread.join(10)
    assert gave[0]["answer"] == "Done." and REFUNDS == ["O-1"], (gave, REFUNDS)


def test_a_stop_or_a_delete_as_a_runs_agent_is_made_is_had_by_that_run(tmp_path):
    """The run's stop is had from its first moment: one asked while the app's function makes its Agent stops it as
    it begins; a delete then is refused (it would remove the session the run then writes again)."""
    making, made_now = threading.Event(), threading.Event()
    model = ScriptedModel({"Hi.": [{"text": "Hello."}]})

    def made(user: str, session: str) -> NativeAgent:
        making.set()
        made_now.wait(10)
        return NativeAgent(model=model, callback_handler=None, session_manager=kept(tmp_path, user, session))

    with client(Agent.from_native("strands", made)) as served:
        gave: list = []
        thread = threading.Thread(target=lambda: gave.append(served.post("/", json={
            "session_id": "s-1", "message": "Hi."}).json()), daemon=True)
        thread.start()
        try:
            assert making.wait(10)
            assert served.post("/", json={"session_id": "s-1", "delete": True}).status_code == 409
            assert served.post("/", json={"session_id": "s-1", "stop": True}).json() == {
                "stopped": True}
        finally:  # its maker let go, whatever the test found
            made_now.set()
        thread.join(10)
    assert gave[0]["status"] == "stopped", gave


def test_stopped_as_a_place_stops_it_its_run_is_asked_to_stop_and_answered_stopped(tmp_path):
    with started("strands", "served_scripted:strands", tmp_path) as (address, process):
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


def test_stopped_as_a_place_stops_it_a_run_that_cant_stop_is_waited_for_its_grace_alone(tmp_path):
    """A run that doesn't take its stop (Strands looks at it only as its model's reply comes: 30 s here) holds the
    process for its grace (`--grace`) at most; its app's end run all the same (checked by `started`)."""
    with started("strands", "served_scripted:strands", tmp_path, grace_s=1) as (address, process):
        threading.Thread(target=lambda: httpx.post(address, headers=issuer().bearer(), timeout=60, json={
            "message": served_scripted.HANGS}), daemon=True).start()
        busy(address)
        began = time.monotonic()
        process.send_signal(signal.SIGTERM)
        process.wait(30)
        assert time.monotonic() - began < 5
