"""The server (src/server.py) over HTTP, by Starlette's test client: an event POSTed is answered as JSON, or as
Server-Sent Events where it accepts them; refusals as their status; its health; CORS; a stop from another request
reaching a run in progress. Its invocation function on a fake runner (what a framework does is its own tests'). Each
answer, piece and refusal checked against spec/openapi.json. No framework: runs in every environment."""
from __future__ import annotations

import gc
import json
import logging
import threading
import time
from typing import Any

import anyio
import pytest
from starlette.testclient import TestClient

import server
from fake_runner import FakeRunner, agent_of
from openapi_spec import check
from run_types import NOTHING_WAITS, Conflict, NotOffered, ToolCall, ToolResult

REFUSED = (ValueError, TypeError, NotOffered)  # as the deploy app has them
TOKEN = {"Authorization": "Bearer ann's"}  # what `known` takes for ann's token (tokens.Tokens is test_tokens.py's)


def known(authorization: str | None) -> str:
    """The server's identity step, as a token check gives it: ann, for her token; else Unauthenticated."""
    if authorization != TOKEN["Authorization"]:
        raise server.Unauthenticated("no bearer token: who's calling isn't known")
    return "ann"


def client(runner: FakeRunner | None = None, **settings: Any) -> TestClient:
    agent = agent_of(runner or FakeRunner())
    return TestClient(server.app(agent.as_function(), agent.as_stream(), identity=known, refused=REFUSED,
                                 conflicts=(Conflict,), background=agent.background, **settings), headers=TOKEN)


def events(response: Any) -> list[dict]:
    """A stream's events, each its data."""
    return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]


@pytest.mark.parametrize("path", ["/", "/invocations"])
def test_an_event_posted_is_answered_as_json_on_any_path(path):
    with client() as served:
        answered = served.post(path, json={"session_id": "s-1", "message": "Hi."})
    assert answered.status_code == 200 and answered.headers["content-type"] == "application/json"
    check("result", answered.json())
    assert (answered.json()["answer"], answered.json()["session_id"]) == ("Hi.", "s-1")


def test_an_event_that_accepts_a_stream_gets_its_pieces_as_server_sent_events():
    runner = FakeRunner(pieces=("Let me check. ", ToolCall("t1", "lookup_order", {"order_id": "O-1"}),
                                ToolResult("t1", "success", "O-1 shipped"), "It shipped."))
    with client(runner) as served:
        answered = served.post("/", json={"message": "Where is O-1?"},
                               headers={"Accept": "text/event-stream"})
    assert answered.status_code == 200 and answered.headers["content-type"].startswith("text/event-stream")
    pieces = events(answered)
    for piece in pieces:
        check("piece", piece)
    assert [next(iter(one)) for one in pieces] == ["text", "tool_call", "tool_result", "text", "result"]


def test_what_goes_wrong_once_a_stream_has_begun_is_its_last_event():
    class Failing(FakeRunner):
        def _streamed(self, name, user, session_id, *given):
            yield "Let me check. "
            raise RuntimeError("the model's call failed")

    with client(Failing()) as served:
        answered = served.post("/", json={"message": "Hi."}, headers={"Accept": "text/event-stream"})
    pieces = events(answered)
    assert answered.status_code == 200 and pieces == [{"text": "Let me check. "},
                                                      {"error": "the model's call failed"}], pieces
    check("piece", pieces[-1])


@pytest.mark.parametrize(("raised", "code", "reason"), [
    (Conflict(NOTHING_WAITS, "no run waits in the session 's-1'"), 409, "nothing_waits"),
    (NotOffered("fake", ["stop"]), 400, "not_offered"), (ValueError("not an event"), 400, "malformed")])
@pytest.mark.parametrize("streaming", [False, True])
def test_what_the_call_raises_is_refused_with_its_status_and_reason_before_any_stream(raised, code, reason, streaming):
    runner = FakeRunner()
    runner.raises = raised
    headers = {"Accept": "text/event-stream"} if streaming else {}
    with client(runner) as served:
        answered = served.post("/", json={"session_id": "s-1", "recover": True}, headers=headers)
    assert answered.status_code == code and answered.headers["content-type"] == "application/json"
    check("refusal", answered.json())
    assert answered.json() == {"status": "refused", "code": code, "reason": reason, "error": str(raised)}


def test_a_permission_error_of_an_apps_own_is_refused_403_forbidden():
    """The server's, for an app's own function (main's agent raises none: not in the spec)."""
    runner = FakeRunner()
    runner.raises = PermissionError("not your session")
    with client(runner) as served:
        answered = served.post("/", json={"session_id": "s-1", "recover": True})
    assert answered.status_code == 403 and answered.json()["reason"] == "forbidden"


@pytest.mark.parametrize("raised", [LookupError("no run waits"), KeyError("ANTHROPIC_API_KEY")])
def test_a_lookup_error_thats_not_a_conflict_is_the_servers_failure_not_a_409(raised):
    """A KeyError in an agent's code, a scripted model's LookupError: a failure, 500, not taken for the session's
    state."""
    runner = FakeRunner()
    runner.raises = raised
    with client(runner) as served:
        answered = served.post("/", json={"session_id": "s-1", "recover": True})
    assert answered.status_code == 500
    check("failed", answered.json())


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'{}', b'{"message": ""}',
                                  b'{"user_id": "ann", "message": "Hi."}'])
def test_an_event_that_isnt_one_is_refused_400(body):
    runner = FakeRunner()
    with client(runner) as served:
        answered = served.post("/", content=body)
    assert answered.status_code == 400 and runner.calls == []
    check("refusal", answered.json())


def test_on_agentcore_a_refusal_comes_as_200_its_code_in_its_body():
    runner = FakeRunner()
    runner.raises = Conflict(NOTHING_WAITS, "no run waits")
    with client(runner, refused_status=200) as served:
        answered = served.post("/", json={"session_id": "s-1", "recover": True})
    assert answered.status_code == 200 and answered.json() == {"status": "refused", "code": 409,
                                                               "reason": "nothing_waits", "error": "no run waits"}


def test_stop_end_and_delete_are_answered_as_the_spec_says():
    with client() as served:
        for event, schema in (({"stop": True}, "stopped"), ({"end": True}, "ended"), ({"delete": True}, "deleted"),
                              ({"state": True}, "session_state")):
            answered = served.post("/", json={"session_id": "s-1", **event})
            assert answered.status_code == 200
            check(schema, answered.json())


def test_a_stop_from_another_request_reaches_the_run_in_progress():
    runner = FakeRunner()
    runner.blocking = threading.Event()
    with client(runner) as served:
        gave: list = []
        running = threading.Thread(target=lambda: gave.append(
            served.post("/", json={"session_id": "s-1", "message": "Wait."})), daemon=True)
        running.start()
        until = time.monotonic() + 10
        while not runner.calls:
            assert time.monotonic() < until, "the run never began"
            time.sleep(0.01)
        assert served.get("/ping").json()["status"] == "HealthyBusy"  # a call in progress
        assert served.post("/", json={"session_id": "s-1", "stop": True}).json() == {
            "stopped": True}
        running.join(10)
        assert gave and gave[0].json()["status"] == "stopped", gave
        assert served.get("/ping").json()["status"] == "Healthy"


def test_past_starlettes_forty_threads_runs_go_on_and_health_and_a_stop_answer_at_once():
    """Each run a thread of its own pool, uncapped, as today's thread a connection; health takes none; a stop is in
    a pool of its own: neither waits behind the runs."""
    runner, many = FakeRunner(), 45
    runner.blocking = threading.Event()
    with client(runner) as served:
        gave: list = []
        runs = [threading.Thread(target=lambda one=one: gave.append(served.post("/", json={
            "session_id": f"s-{one}", "message": "Wait."})), daemon=True) for one in range(many)]
        for one in runs:
            one.start()
        until = time.monotonic() + 10
        while len(runner.calls) < many:  # every run begun: none queued
            assert time.monotonic() < until, f"{len(runner.calls)} of {many} runs begun"
            time.sleep(0.01)
        began = time.monotonic()
        assert served.get("/ping").json()["status"] == "HealthyBusy"
        assert served.post("/", json={"session_id": "s-0", "stop": True}).json() == {
            "stopped": True}
        assert time.monotonic() - began < 1
        for one in runs:
            one.join(10)
    assert len(gave) == many and {one.json()["status"] for one in gave} == {"stopped"}


def test_its_health_on_any_path_with_what_it_says_of_itself_and_busy_while_tasks_are_held():
    runner = FakeRunner()
    with client(runner, about={"framework": "fake"}) as served:
        health = served.get("/ping")
        assert health.status_code == 200 and health.json() == {"ok": True, "status": "Healthy", "framework": "fake"}
        check("health", health.json())
        runner.held = 1  # a session held with its background tasks running
        assert served.get("/").json()["status"] == "HealthyBusy"


def test_with_no_origins_there_is_no_cors():
    with client() as served:
        preflight = served.options("/", headers={"Origin": "https://shop.test",
                                                 "Access-Control-Request-Method": "POST"})
        answered = served.post("/", json={"message": "Hi."}, headers={"Origin": "https://shop.test"})
    assert preflight.status_code == 403
    check("refusal", preflight.json())
    assert "access-control-allow-origin" not in answered.headers and "vary" not in answered.headers


def test_an_origin_allowed_is_answered_its_preflight_and_each_answer_says_it():
    shop = {"Origin": "https://shop.test"}
    with client(origins=["https://shop.test"]) as served:
        preflight = served.options("/", headers={**shop, "Access-Control-Request-Method": "POST",
                                                 "Access-Control-Request-Headers": "authorization, content-type"})
        answered = served.post("/", json={"message": "Hi."}, headers=shop)
        streamed = served.post("/", json={"message": "Hi."},
                               headers={**shop, "Accept": "text/event-stream"})
        refused = served.post("/", json={}, headers=shop)
        other = served.options("/", headers={"Origin": "https://elsewhere.test"})
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == "https://shop.test"
    assert preflight.headers["access-control-allow-methods"] == "POST, GET"
    assert preflight.headers["access-control-allow-headers"] == "authorization, content-type"
    for one in (answered, streamed, refused):
        assert one.headers["access-control-allow-origin"] == "https://shop.test" and one.headers["vary"] == "Origin"
    assert other.status_code == 403


def test_what_its_given_to_close_is_closed_as_serving_ends():
    heard: list[str] = []
    agent = agent_of(FakeRunner())
    with TestClient(server.app(agent.as_function(), identity=known, closed=lambda: heard.append("closed")),
                    headers=TOKEN) as served:
        assert served.post("/", json={"message": "Hi."}).status_code == 200
        assert heard == []
    assert heard == ["closed"]


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer someone else's"}, {"Authorization": "Basic x"}])
@pytest.mark.parametrize("streaming", [False, True])
def test_a_call_without_a_valid_token_is_refused_401_and_its_body_never_read(headers, streaming):
    runner = FakeRunner()
    with client(runner) as served:
        served.headers.pop("Authorization")
        answered = served.post("/", content=b"not json", headers={
            **headers, **({"Accept": "text/event-stream"} if streaming else {})})
    assert (answered.status_code, answered.json()["reason"]) == (401, "unauthenticated"), answered.json()
    assert answered.headers["www-authenticate"] == 'Bearer error="invalid_token"'
    check("refusal", answered.json())
    assert runner.calls == []


def test_the_user_is_the_tokens_and_a_request_that_names_one_is_refused():
    runner = FakeRunner()
    with client(runner) as served:
        answered = served.post("/", json={"session_id": "s-1", "message": "Hi."})
        refused = served.post("/", json={"user_id": "bob", "session_id": "s-2", "message": "Hi."})
    assert answered.status_code == 200 and [call[1:3] for call in runner.calls] == [("ann", "s-1")], runner.calls
    assert (refused.status_code, refused.json()["reason"]) == (400, "malformed"), refused.json()
    check("refusal", refused.json())


def test_health_and_a_preflight_need_no_token():
    with client(origins=["https://shop.test"]) as served:
        served.headers.pop("Authorization")
        assert served.get("/ping").status_code == 200
        assert served.options("/", headers={"Origin": "https://shop.test",
                                            "Access-Control-Request-Method": "POST"}).status_code == 204


async def _asgi(served: Any, method: str, event: dict | None = None, gone_after: float | None = None) -> list[dict]:
    """One request, as uvicorn's h11 hands it to the app (ASGI 2.3: a disconnect said by `receive`): its body, then,
    with `gone_after`, the client gone that many seconds on. What the app sent."""
    sent: list[dict] = []
    asked = iter([{"type": "http.request", "body": json.dumps(event or {}).encode(), "more_body": False}])

    async def receive() -> dict:
        one = next(asked, None)
        if one is not None:
            return one
        await anyio.sleep(3600 if gone_after is None else gone_after)
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
             "method": method, "scheme": "http", "path": "/", "raw_path": b"/", "query_string": b"", "root_path": "",
             "headers": [(b"accept", b"text/event-stream"), (b"content-type", b"application/json"),
                         (b"authorization", TOKEN["Authorization"].encode())],
             "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 2)}
    await served(scope, receive, send)
    return sent


def _health(served: Any) -> str:
    async def asked() -> str:
        sent = await _asgi(served, "GET")
        return json.loads(sent[-1]["body"])["status"]
    return anyio.run(asked)


def test_a_stream_whose_client_goes_is_closed_at_once_in_a_thread_of_its_own_and_counted_done():
    """Not when Python's collector happens to run, on whatever thread: closed as its response ends, in a thread of
    its pool (a run left mid-way goes on to its end there)."""
    closed_on: list[threading.Thread] = []

    def streamed(event: dict) -> Any:
        def pieces() -> Any:
            try:
                yield {"text": "a"}
                time.sleep(0.3)
                yield {"text": "b"}
                time.sleep(0.3)
                yield {"result": {}}
            finally:
                closed_on.append(threading.current_thread())
        return pieces()

    served = server.app(lambda event: {}, streamed, identity=known)
    gc.disable()  # the collector can't be what closes it
    try:
        sent = anyio.run(_asgi, served, "POST", {}, 0.1)
        said = [json.loads(one["body"][6:]) for one in sent if one.get("body")]
        assert said[0] == {"text": "a"} and {"result": {}} not in said, said  # gone: noticed as its next piece came
        assert len(closed_on) == 1 and closed_on[0] is not threading.main_thread(), closed_on
        assert _health(served) == "Healthy"
    finally:
        gc.enable()


def test_a_client_gone_before_the_first_piece_is_sent_leaves_the_server_healthy_and_its_run_closed():
    """Its first piece read already (refusals before a stream begins), the client gone as the response begins: its
    run's pieces closed all the same (on the DSL's own stream, its session let go of), and the call counted done."""
    closed: list[str] = []

    class Closing(FakeRunner):
        def _streamed(self, name: str, user: Any, session_id: str, *given: Any) -> Any:
            try:
                yield "a"
                yield self._ended(session_id)
            finally:
                closed.append("closed")

    agent = agent_of(Closing())
    served = server.app(agent.as_function(), agent.as_stream(), identity=known)
    gc.disable()
    try:
        anyio.run(_asgi, served, "POST", {"session_id": "s-1", "message": "Hi."}, 0)
        assert closed == ["closed"] and _health(served) == "Healthy" and agent.busy.now() == []
    finally:
        gc.enable()


def test_a_failure_of_the_servers_own_is_a_500_as_the_spec_says_with_its_cors(caplog):
    def answer(event: dict) -> dict:
        raise RuntimeError("the agent's store is gone")

    shop = {"Origin": "https://shop.test"}
    with caplog.at_level(logging.ERROR, logger="server"), \
            TestClient(server.app(answer, identity=known, origins=["https://shop.test"]), raise_server_exceptions=False,
                       headers=TOKEN) as served:
        failed = served.post("/", json={"message": "Hi."}, headers=shop)
    assert failed.status_code == 500 and failed.json() == {"status": "failed",
                                                           "error": "RuntimeError: the agent's store is gone"}
    check("failed", failed.json())
    assert failed.headers["access-control-allow-origin"] == "https://shop.test"
    assert any("a call failed" in one.message for one in caplog.records)  # with its traceback


def test_an_answer_that_cant_be_written_is_the_servers_failure_not_the_events():
    with TestClient(server.app(lambda event: {"answer": object()}, identity=known), raise_server_exceptions=False,
                    headers=TOKEN) as served:
        failed = served.post("/", json={"message": "Hi."})
    assert failed.status_code == 500 and failed.json()["status"] == "failed", failed.json()  # not a 400 refusal
