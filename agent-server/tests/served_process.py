"""The server as a process of its own (`python -m main`, uvicorn on a free port of this machine's own), for the
end-to-end tests: `running(framework, native, sessions)` starts it on the tests' platform (local_platform.placed),
waits till its health answers, gives its address, and stops it as a place does (SIGTERM), its end checked;
`started(...)`, the same, its process given too. `busy`: till its health says a call is in progress. `streamed(...)`:
a POST's Server-Sent Events, each its data, its token ann's. `called(...)`: a POST, its token ann's."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from local_platform import issuer, placed

from layout import CODE

HERE = Path(__file__).parent


def _free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


@contextmanager
def started(framework: str, native: str, sessions: Path, *, grace_s: float | None = None,
            store: str | None = None) -> Iterator[tuple[str, Any]]:
    """The server started (`python -m main --port <a free one>`), `framework`'s `native` an agent on the tests'
    platform, its sessions store `sessions` (or `store`, an S3's URI; its log in `sessions` either way; its default
    model Anthropic's; `grace_s`, a stopping server's wait), its health answering: its address and its process (a
    test may stop it itself, as a place does). As it ends, stopped (SIGTERM) if it isn't already, and its end
    checked."""
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([*map(str, CODE), str(HERE)]),
           **placed(sessions, framework, native, grace_s=grace_s, sessions=store)}
    log = sessions / "server.log"
    with open(log, "w") as written:
        process = subprocess.Popen([sys.executable, "-m", "main", "--port", str(port)],
                                   env=env, stdout=written, stderr=subprocess.STDOUT)
    address = f"http://127.0.0.1:{port}"
    try:
        until = time.monotonic() + 60
        while True:
            assert process.poll() is None, f"the server ended: {log.read_text()}"
            try:
                if httpx.get(f"{address}/ping", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.monotonic() < until, f"the server never answered: {log.read_text()}"
            time.sleep(0.1)
        yield address, process
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)  # as a place stops it
        try:
            code = process.wait(30)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
    said = log.read_text()  # its calls waited for, its app's end run, then SIGTERM raised again (uvicorn's)
    assert code == -signal.SIGTERM and "Application shutdown complete" in said, (code, said)


@contextmanager
def running(framework: str, native: str, sessions: Path, store: str | None = None) -> Iterator[str]:
    """The server started, its address; stopped as it ends, and its end checked."""
    with started(framework, native, sessions, store=store) as (address, _):
        yield address


def busy(address: str, timeout: float = 30) -> None:
    """Till its health says a call is in progress."""
    until = time.monotonic() + timeout
    while httpx.get(f"{address}/ping").json()["status"] != "HealthyBusy":
        assert time.monotonic() < until, "no call began"
        time.sleep(0.05)


def streamed(address: str, event: dict[str, Any], timeout: float = 120, sub: str = "ann") -> list[dict]:
    pieces = []
    with httpx.stream("POST", address, json=event, headers={"Accept": "text/event-stream", **issuer().bearer(sub)},
                      timeout=timeout) as answer:
        assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/event-stream"), \
            answer.read()
        for line in answer.iter_lines():
            if line.startswith("data: "):
                pieces.append(json.loads(line.removeprefix("data: ")))
    return pieces


def called(address: str, event: dict[str, Any], timeout: float = 120, sub: str = "ann") -> httpx.Response:
    """A POST of `event`, its token `sub`'s."""
    return httpx.post(address, json=event, headers=issuer().bearer(sub), timeout=timeout)
