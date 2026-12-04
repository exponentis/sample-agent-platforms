"""The agent's server: an invocation function (invocations.py's, or an app's own around a framework's agent: an event
in, a JSON object out) behind HTTP, on Starlette, served by uvicorn. Today's Server (agent_platform/common/server.py,
on Python's own http.server), its generic part ported; spec/openapi.json is its contract.

- app(answer, streamed=None, *, identity, about=None, refused=(ValueError, TypeError), conflicts=(),
  refused_status=None, origins=(), background=None, closed=None): the Starlette app; `closed()`, called as serving ends
  (the agent's close: what its runner holds let go, its traces sent), before the process does. A POST (any path:
  AgentCore Runtime calls /invocations) is its caller's first: `identity(authorization)`, the user its `Authorization`
  header names (tokens.Tokens' `user`), or Unauthenticated: 401, nothing of its body read. Its body, a request: an event
  without its user, who's the token's (one that names a `user_id`, 400). The event, the request and its user
  (`user_id`), gets `answer(event)` back, as JSON; one that accepts `text/event-stream` gets `streamed(event)`'s pieces
  as Server-Sent Events, each as it comes (what goes wrong once begun, an `{"error"}` event, the last). What they raise:
  in `refused`, 400; a PermissionError, 403; in `conflicts`, 409 (what the session's state refuses now: a call of the
  session's in progress, no run waits, ...); anything else, the server's failure: 500, `{"status": "failed", "error"}`,
  logged. A refusal's answer is `{"status": "refused", "code", "reason", "error"}`: `reason` the exception's own (its
  `reason`), else MALFORMED (400), FORBIDDEN (403) or CONFLICT (409), or UNAUTHENTICATED (401); its HTTP status its
  code, or `refused_status` (200 on AgentCore Runtime, which answers any error of its container's with its own, the body
  dropped). A GET (any path: AgentCore calls /ping), its health: `{"ok": true, "status", **about}`, its status
  AgentCore's (`Healthy`; `HealthyBusy` while a call's in progress, or a session's held with its background tasks
  running: `background`, the agent's). With `origins`, the browsers' origins that may call it (CORS: a preflight
  answered, each answer saying the origin it's for; none, no CORS). Threads, as today's: the invocation function blocks,
  so each call runs in a thread. A run (a message, a decision, a recovery, a turn with no message; a stream, while it
  waits for its next piece), in a pool of its own with no cap: one thread a run, as today's thread a connection (a limit
  on runs, refused with 503, is for later, set per place). A stop, an end, a delete or a state read, in a small pool of
  their own (QUICK): never waiting behind the runs. Health and a preflight take no thread. Starlette's own pool (40),
  not used. A stream's client gone: its pieces closed at once, in a thread of its pool, where its run goes on to its end
  (a run isn't cut short by a dropped connection).
- serve(app, port, host="127.0.0.1", *, stopping=None, grace=GRACE): served by uvicorn till the process is asked to stop
  (SIGTERM, SIGINT): `stopping()` called at once (the agent's stop_all: each run in progress asked to stop, its call
  answered `stopped`), its calls waited for `grace` seconds at most, then `closed()`, then the process ends.

What today's has besides, each for its own step: a token exchanged for one on the user's behalf; the platform's: `runs`
(a stop reaching the task where the session's run is, 502 if it doesn't say), `events` (runs the server's, `detach`,
`follow` and the session's log, `now`; 500, a run of the server's with no result), `received` (an AgentCore session's
caller), `before` (a durable executor's), draining on SIGTERM (health 503 while new calls are still taken, `settle`),
`reported` (load).
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from typing import Any

import anyio
import anyio.to_thread
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

LOG = logging.getLogger("server")
QUICK = 8  # threads for stops, ends and deletes: each done in a moment (a sandbox released, at most seconds)
GRACE = 8.0  # seconds a stopping server waits for its calls: under Docker's 10 before its SIGKILL
SHORT = ("stop", "end", "delete", "state")  # the events that are quick: not runs
MALFORMED, FORBIDDEN, CONFLICT = "malformed", "forbidden", "conflict"  # a refusal's reason, where it says none
UNAUTHENTICATED = "unauthenticated"  # a call whose caller isn't known
ORIGIN = "origin_not_allowed"  # a preflight's refusal


class Unauthenticated(Exception):
    """A call without a valid token: who's calling isn't known (401)."""

    reason = UNAUTHENTICATED


class _Calls:
    """The calls in progress: a call till it's answered, a stream till its last piece is sent."""

    def __init__(self) -> None:
        self.count, self._lock = 0, threading.Lock()

    def add(self, change: int) -> None:
        with self._lock:
            self.count += change


def app(answer: Callable[[Any], Mapping], streamed: Callable[[Any], Iterator[Mapping]] | None = None, *,
        identity: Callable[[str | None], str], about: Mapping[str, Any] | None = None,
        refused: tuple[type[BaseException], ...] = (ValueError, TypeError),
        conflicts: tuple[type[BaseException], ...] = (), refused_status: int | None = None,
        origins: tuple[str, ...] | list[str] = (), background: Any = None,
        closed: Callable[[], None] | None = None) -> Starlette:
    about, allowed, calls = dict(about or {}), frozenset(origins), _Calls()
    runs, quick = anyio.CapacityLimiter(math.inf), anyio.CapacityLimiter(QUICK)
    checks = anyio.CapacityLimiter(QUICK)  # a caller's token checked: its issuer's keys fetched, at times

    def cors(request: Request) -> dict[str, str]:
        """An answer to an origin allowed says so; each varies by the origin asking."""
        if not allowed:
            return {}
        origin = request.headers.get("origin")
        return {**({"Access-Control-Allow-Origin": origin} if origin in allowed else {}), "Vary": "Origin"}

    def refuse(request: Request, code: int, reason: str, why: str, more: Mapping[str, str] | None = None
               ) -> JSONResponse:
        return JSONResponse({"status": "refused", "code": code, "reason": reason, "error": why},
                            status_code=refused_status or code, headers={**cors(request), **(more or {})})

    async def health(request: Request) -> JSONResponse:  # no thread: answered whatever runs
        busy = calls.count + (background.holding() if background is not None else 0)
        return JSONResponse({"ok": True, "status": "HealthyBusy" if busy else "Healthy", **about},
                            headers=cors(request))

    async def preflight(request: Request) -> Response:
        """A browser's preflight, for an origin allowed."""
        if not allowed or request.headers.get("origin") not in allowed:
            return JSONResponse({"status": "refused", "code": 403, "reason": ORIGIN, "error": "an origin not allowed"},
                                status_code=403, headers=cors(request))
        asked = request.headers.get("access-control-request-headers", "authorization, content-type")
        return Response(status_code=204, headers={"Access-Control-Allow-Methods": "POST, GET",
                                                  "Access-Control-Max-Age": "600",
                                                  "Access-Control-Allow-Headers": asked, **cors(request)})

    async def post(request: Request) -> Response:
        calls.add(1)  # in progress till it's answered
        handed = False  # a stream's: its response's, done as it ends
        try:
            try:
                user = await anyio.to_thread.run_sync(identity, request.headers.get("authorization"), limiter=checks)
            except Unauthenticated as wrong:  # who's calling isn't known: nothing of its body read
                return refuse(request, 401, UNAUTHENTICATED, str(wrong),
                              {"WWW-Authenticate": 'Bearer error="invalid_token"'})
            try:
                asked = json.loads(await request.body() or b"{}")
                if not isinstance(asked, dict):
                    raise ValueError("a request is an object")
                if "user_id" in asked:
                    return refuse(request, 400, MALFORMED, "a request names no user: the token's is its user")
                event = {**asked, "user_id": user}
                pool = quick if any(event.get(one) is True for one in SHORT) else runs
                if streamed is not None and "text/event-stream" in request.headers.get("accept", ""):
                    # what's refused, refused here: before it begins
                    pieces = await anyio.to_thread.run_sync(streamed, event, limiter=pool)
                    response = _Streamed(pieces, pool, calls, {"Cache-Control": "no-cache", **cors(request)})
                    handed = True
                    return response
                answered = await anyio.to_thread.run_sync(answer, event, limiter=pool)
            except refused as wrong:  # an event that isn't one, or asks what isn't offered
                return refuse(request, 400, getattr(wrong, "reason", MALFORMED), str(wrong))
            except PermissionError as wrong:  # not its caller's: another person's session, say
                return refuse(request, 403, getattr(wrong, "reason", FORBIDDEN), str(wrong))
            except conflicts as wrong:  # what the session's state refuses now: its reason its own
                return refuse(request, 409, getattr(wrong, "reason", CONFLICT), _said(wrong))
            return JSONResponse(answered, headers=cors(request))  # written here: what can't be, the server's failure
        except Exception as failed:  # the server's, or its agent's, not the event's: said as the spec says, logged
            LOG.exception("a call failed")
            return JSONResponse({"status": "failed", "error": f"{type(failed).__name__}: {failed}"}, status_code=500,
                                headers=cors(request))
        finally:
            if not handed:
                calls.add(-1)

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        try:
            yield
        finally:  # serving's end: here, not after uvicorn's run, which ends the process (its signal raised again)
            if closed is not None:
                await anyio.to_thread.run_sync(closed)

    path = "/{path:path}"  # any path
    return Starlette(routes=[Route(path, post, methods=["POST"]), Route(path, health, methods=["GET"]),
                             Route(path, preflight, methods=["OPTIONS"])], lifespan=lifespan)


_END = object()


class _Streamed(StreamingResponse):
    """A stream's pieces, as Server-Sent Events, each read in a thread of its pool (Starlette's own would read them in
    its pool of 40). As the response ends, however it ends (its last piece sent, its client gone, even before its
    first), the pieces are closed in a thread of the pool, at once: a run left mid-way goes on to its end there
    (Session's); then the call is counted done. Its own end, not a generator's `finally`: one never begun has none,
    and one let go of is closed only when it's collected, on whatever thread that is."""

    def __init__(self, pieces: Iterator[Mapping], pool: anyio.CapacityLimiter, calls: _Calls,
                 headers: Mapping[str, str]) -> None:
        self._pieces, self._events, self._pool, self._calls = pieces, _events(pieces), pool, calls
        super().__init__(_threaded(self._events, pool), media_type="text/event-stream", headers=headers)

    def _closed(self) -> None:
        """Its events closed, and its pieces: those too, where its events never began (its client gone first)."""
        self._events.close()
        _close(self._pieces)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):  # a thread reading a piece is waited for before any cancel lands
                try:
                    await anyio.to_thread.run_sync(self._closed, limiter=self._pool)
                except Exception:  # its run's own failure, its reader gone
                    LOG.exception("a stream's run failed as it was closed")
                finally:
                    self._calls.add(-1)


async def _threaded(events: Iterator[str], pool: anyio.CapacityLimiter) -> AsyncIterator[str]:
    while (one := await anyio.to_thread.run_sync(next, events, _END, limiter=pool)) is not _END:
        yield one


def _events(pieces: Iterator[Mapping]) -> Iterator[str]:
    """Each piece, a Server-Sent Event; what goes wrong once begun (the model's call, say), an event too, the last.
    Closed, its pieces closed too."""
    try:
        for one in pieces:
            yield f"data: {json.dumps(one)}\n\n"
    except Exception as wrong:  # noqa: BLE001  # begun: said to the caller, as the stream's last
        yield f"data: {json.dumps({'error': _said(wrong)})}\n\n"
    finally:
        _close(pieces)


def _close(pieces: Iterator[Any]) -> None:
    """An iterator's close, where it has one (a generator's): closed once, the next is nothing."""
    close = getattr(pieces, "close", None)
    if close is not None:
        close()


def _said(wrong: BaseException) -> str:
    """What went wrong, in its own words (a KeyError's str() quotes them)."""
    return str(wrong.args[0]) if len(wrong.args) == 1 else str(wrong)


def serve(served: Starlette, port: int, host: str = "127.0.0.1", *, stopping: Callable[[], int] | None = None,
          grace: float = GRACE) -> None:
    """Served by uvicorn till the process is asked to stop (SIGTERM, SIGINT). Then: no new connection taken;
    `stopping()` called at once (each run in progress asked to stop, its call answered `stopped`: no one could reach
    it now); its calls waited for, `grace` seconds at most (one still going is cut off: a durable run recovered
    later); the app's end (`closed`) run; then the signal raised again, as uvicorn does (the process's end, -15 on
    SIGTERM). `host`: this machine's own, by default (unauthenticated: for local use); in a container, "0.0.0.0",
    its port published."""
    import uvicorn

    class Server(uvicorn.Server):
        async def shutdown(self, sockets: Any = None) -> None:
            if stopping is not None:
                asked = await anyio.to_thread.run_sync(stopping)
                LOG.warning("stopping: %d run(s) in progress asked to stop; waiting %gs at most", asked, grace)
            await super().shutdown(sockets)

    Server(uvicorn.Config(served, host=host, port=port, timeout_graceful_shutdown=grace)).run()
