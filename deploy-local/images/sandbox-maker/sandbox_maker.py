"""(Copied from the platform library, agent_platform.common.docker: run here as the module sandbox_maker.)

Each session's own sandbox, on a Docker host (the local place): what an agent's
`sandbox: {ssh: agent_platform.common.docker:on_docker}` calls when a run needs the session's host, with the
session (as its store keys it), as `on_kubernetes` is on EKS. Two halves, the platform's own code:

- The maker, `python -m agent_platform.common.docker`: a platform component, the one holding the Docker daemon's
  socket, answering on its network. It makes, for a session's name (`s-` and 32 hex digits, a hash of the session:
  the session itself isn't sent), a container of the one image it's given (SANDBOX_IMAGE: no caller chooses it),
  named `<SANDBOX_PREFIX>-<name>`, with a volume of its own at SANDBOX_WORKSPACE (/workspace unless given) and no
  host's folder, on SANDBOX_NETWORK (the network the agents reach it on), without new privileges, its processes at
  most SANDBOX_PIDS (1024), its command the image's or SANDBOX_COMMAND's arguments. Its environment the maker's
  variables SANDBOX_PASSED names (comma-separated: the ssh keys, as the sandbox image takes them), and, where
  SANDBOX_KEYED names one, that variable set to the session's own key (an HMAC of the maker's key and its name: the
  same each time, kept nowhere), which its server lets in by; nothing else. Each run lets it run again and pushes
  its stop back (SANDBOX_IDLE seconds after, an hour unless given); stopped, its volume (the session's files) stays.
  One of an image other than the maker's (one before it: the platform redeployed) is made again of the maker's as its
  session runs, running or not, its volume kept: a session's sandbox is always of the image the platform's given.
  A run waits till its server answers on SANDBOX_PORT (22, an ssh server's greeting; another, a connection taken),
  at most SANDBOX_READY seconds (300). What's given back is its address, `<SANDBOX_USER>@<its name>` (agent, the
  sandbox image's; its name alone, where SANDBOX_USER is empty), and the session's key, where it has one. Only
  callers with the maker's key (SANDBOX_MAKER_KEY, a bearer token) are answered; only containers and volumes
  labelled its own are touched.
- The agents' half, `on_docker(session)`: the maker asked (SANDBOX_MAKER, its URL; SANDBOX_MAKER_KEY), the address
  given back; `made(session)`, what it said (`host`, and `key` where its sandboxes have one).
  `on_docker.released(session, deleting)`, as the session ends: its container stopped (its volume kept), or,
  `deleting`, removed with its volume. Whether there was one to release.

What it isn't: one network for every session (a session's container reaches the others' and the agents' on it; on
EKS a NetworkPolicy keeps each apart), and no limit of memory or CPU of its own; said in docs/aws-strands.md.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import os
import re
import shlex
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DAEMON = "/var/run/docker.sock"
LABEL = "agent-platform.sandboxes"  # what the maker makes: its prefix
NAME = re.compile(r"s-[0-9a-f]{32}")


def _named(session: str) -> str:
    return "s-" + hashlib.sha256(session.encode()).hexdigest()[:32]


# The agents' half

def _maker(method: str, path: str) -> tuple[int, dict]:
    asked = urllib.request.Request(os.environ["SANDBOX_MAKER"].rstrip("/") + path, method=method, data=b"",
                                   headers={"Authorization": f"Bearer {os.environ['SANDBOX_MAKER_KEY']}"})
    try:
        with urllib.request.urlopen(asked, timeout=int(os.environ.get("SANDBOX_READY", "300")) + 30) as said:
            return said.status, json.load(said)
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except json.JSONDecodeError:
            return error.code, {}


def made(session: str) -> dict:
    """The session's sandbox, made or found, running till SANDBOX_IDLE after this run, once ready: its `host`, and
    its `key` where it has one."""
    status, said = _maker("POST", f"/sandboxes/{_named(session)}")
    if status != 200:
        raise RuntimeError(f"the session's sandbox: {status} {said.get('error', said)}")
    return said


def on_docker(session: str) -> str:
    """The session's sandbox, made or found, running till SANDBOX_IDLE after this run: its address, once ready."""
    return made(session)["host"]


def _released(session: str, deleting: bool = False) -> bool:
    status, said = _maker("DELETE" if deleting else "POST",
                          f"/sandboxes/{_named(session)}" + ("" if deleting else "/stop"))
    if status != 200:
        raise RuntimeError(f"the session's sandbox: {status} {said.get('error', said)}")
    return bool(said["released"])


on_docker.released = _released  # type: ignore[attr-defined]  # what ends it, beside what makes it


# The maker

class _Daemon(http.client.HTTPConnection):
    """Docker's Engine API, on its socket."""

    def __init__(self) -> None:
        super().__init__("docker", timeout=60)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(os.environ.get("SANDBOX_DAEMON", DAEMON))


def _docker(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    connection = _Daemon()
    try:
        connection.request(method, path, body=json.dumps(body) if body is not None else None,
                           headers={"Content-Type": "application/json"})
        answer = connection.getresponse()
        text = answer.read()
        try:
            return answer.status, json.loads(text) if text else {}
        except json.JSONDecodeError:
            return answer.status, {"message": text.decode(errors="replace")}
    finally:
        connection.close()


class Maker:
    """What the maker does, its settings read once."""

    def __init__(self) -> None:
        self.image = os.environ["SANDBOX_IMAGE"]
        self.network = os.environ["SANDBOX_NETWORK"]
        self.prefix = os.environ.get("SANDBOX_PREFIX", "sandbox")
        self.workspace = os.environ.get("SANDBOX_WORKSPACE", "/workspace")
        self.user = os.environ.get("SANDBOX_USER", "agent")
        self.port = int(os.environ.get("SANDBOX_PORT", "22"))
        self.idle = int(os.environ.get("SANDBOX_IDLE", "3600"))
        self.ready = int(os.environ.get("SANDBOX_READY", "300"))
        self.pids = int(os.environ.get("SANDBOX_PIDS", "1024"))
        self.passed = [f"{name}={os.environ[name]}"
                       for name in filter(None, os.environ.get("SANDBOX_PASSED", "").split(","))]
        self.command = shlex.split(os.environ.get("SANDBOX_COMMAND", ""))
        self.keyed = os.environ.get("SANDBOX_KEYED", "")
        self.key = os.environ["SANDBOX_MAKER_KEY"].encode()
        self.until: dict[str, float] = {}  # each running one's stop
        self.locks: dict[str, threading.Lock] = {}
        self.lock = threading.Lock()

    def _lock(self, name: str) -> threading.Lock:
        with self.lock:
            return self.locks.setdefault(name, threading.Lock())

    def _ours(self, container: str) -> dict | None:
        """The container, where it's the maker's (labelled its own), None where there's none; refused otherwise."""
        status, one = _docker("GET", f"/containers/{container}/json")
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"{container}: {status} {one.get('message')}")
        if (one["Config"].get("Labels") or {}).get(LABEL) != self.prefix:
            raise PermissionError(f"{container}: not the maker's")
        return one

    def _image(self) -> str:
        """The id of the image the maker's given (its name looked up each time: one tagged anew is the new one)."""
        status, one = _docker("GET", f"/images/{urllib.parse.quote(self.image, safe='/:@')}/json")
        if status != 200:
            raise RuntimeError(f"{self.image}: {status} {one.get('message')}")
        return one["Id"]

    def _keyed(self, name: str) -> str:
        return hmac.new(self.key, name.encode(), hashlib.sha256).hexdigest()

    def run(self, name: str) -> dict:
        container = f"{self.prefix}-{name}"
        with self._lock(name):
            one = self._ours(container)
            if one is not None and one["Image"] != self._image():  # of an image before the maker's: made again
                status, said = _docker("DELETE", f"/containers/{container}?force=true")
                if status not in (204, 404):
                    raise RuntimeError(f"{container}: {status} {said.get('message')}")
                one = None
            if one is None:  # its first run, or of the maker's image now: its volume (kept where there's one), then it
                labels = {LABEL: self.prefix}
                status, said = _docker("POST", "/volumes/create", {"Name": container, "Labels": labels})
                if status not in (200, 201) or (said.get("Labels") or {}).get(LABEL) != self.prefix:
                    raise RuntimeError(f"{container}'s volume: {status} {said.get('message')}")
                status, said = _docker("POST", f"/containers/create?name={container}", {
                    "Image": self.image, "Hostname": container, "Labels": labels,
                    "Env": [*self.passed, *([f"{self.keyed}={self._keyed(name)}"] if self.keyed else [])],
                    **({"Cmd": self.command} if self.command else {}),
                    "HostConfig": {"Mounts": [{"Type": "volume", "Source": container, "Target": self.workspace}],
                                   "NetworkMode": self.network, "SecurityOpt": ["no-new-privileges"],
                                   "PidsLimit": self.pids, "RestartPolicy": {"Name": "no"}}})
                if status != 201:
                    raise RuntimeError(f"{container}: {status} {said.get('message')}")
            status, said = _docker("POST", f"/containers/{container}/start")
            if status not in (204, 304):  # started, or running
                raise RuntimeError(f"{container}: {status} {said.get('message')}")
            self.until[name] = time.time() + self.idle
        self._answering(container)
        return {"host": f"{self.user}@{container}" if self.user else container,
                **({"key": self._keyed(name)} if self.keyed else {})}

    def _answering(self, container: str) -> None:
        """Its server's greeting, on its port: what ssh needs before it's let in."""
        ready = time.monotonic() + self.ready
        while time.monotonic() < ready:
            try:
                with socket.create_connection((container, self.port), timeout=2) as server:
                    if self.port != 22 or server.recv(4).startswith(b"SSH-"):  # ssh's greeting, its server's own
                        return
            except OSError:
                pass
            time.sleep(0.3)
        raise TimeoutError(f"{container}: not answering")

    def released(self, name: str, deleting: bool) -> bool:
        container = f"{self.prefix}-{name}"
        with self._lock(name):
            self.until.pop(name, None)
            if self._ours(container) is None:
                return False
            if deleting:
                status, said = _docker("DELETE", f"/containers/{container}?force=true")
                if status not in (204, 404):
                    raise RuntimeError(f"{container}: {status} {said.get('message')}")
                status, said = _docker("DELETE", f"/volumes/{container}")
                if status not in (204, 404):
                    raise RuntimeError(f"{container}'s volume: {status} {said.get('message')}")
            else:
                status, said = _docker("POST", f"/containers/{container}/stop")
                if status not in (204, 304):
                    raise RuntimeError(f"{container}: {status} {said.get('message')}")
            return True

    def stop_idle(self) -> None:
        """Each running one past its stop, stopped (its volume kept); one the maker doesn't know (it restarted) given
        SANDBOX_IDLE from now."""
        filters = urllib.parse.quote(json.dumps({"label": [f"{LABEL}={self.prefix}"], "status": ["running"]}))
        status, running = _docker("GET", f"/containers/json?filters={filters}")
        if status != 200:
            return
        for one in running:
            name = one["Names"][0].lstrip("/").removeprefix(f"{self.prefix}-")
            if not NAME.fullmatch(name):
                continue
            with self._lock(name):
                now = time.time()
                if now >= self.until.setdefault(name, now + self.idle):
                    _docker("POST", f"/containers/{self.prefix}-{name}/stop")
                    self.until.pop(name, None)


def _handler(maker: Maker, key: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _answer(self, status: int, body: dict) -> None:
            text = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def _do(self, method: str) -> None:
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {key}".encode()):
                return self._answer(401, {"error": "not let in"})
            parts = self.path.strip("/").split("/")
            if len(parts) not in (2, 3) or parts[0] != "sandboxes" or not NAME.fullmatch(parts[1]):
                return self._answer(404, {"error": "no such path"})
            name, action = parts[1], (parts[2] if len(parts) == 3 else "")
            try:
                if method == "POST" and action == "":
                    return self._answer(200, maker.run(name))
                if (method, action) in (("POST", "stop"), ("DELETE", "")):
                    return self._answer(200, {"released": maker.released(name, deleting=method == "DELETE")})
                return self._answer(405, {"error": "not done"})
            except PermissionError as error:
                return self._answer(403, {"error": str(error)})
            except Exception as error:  # noqa: BLE001  # the daemon's, said to the caller
                return self._answer(502, {"error": f"{type(error).__name__}: {error}"})

        def do_POST(self) -> None:
            self._do("POST")

        def do_DELETE(self) -> None:
            self._do("DELETE")

        def log_message(self, format: str, *args: object) -> None:
            print(f"{self.address_string()} {format % args}", flush=True)

    return Handler


def main() -> None:
    maker, key = Maker(), os.environ["SANDBOX_MAKER_KEY"]
    if len(key) < 32:
        raise SystemExit("SANDBOX_MAKER_KEY: at least 32 characters")

    def idle() -> None:
        while True:
            time.sleep(30)
            try:
                maker.stop_idle()
            except Exception as error:  # noqa: BLE001  # the daemon away for a while: tried again
                print(f"stopping idle sandboxes: {error}", flush=True)

    threading.Thread(target=idle, daemon=True).start()
    port = int(os.environ.get("PORT", "8080"))
    print(f"sandboxes of {maker.image} on {maker.network}, port {port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), _handler(maker, key)).serve_forever()


if __name__ == "__main__":
    main()
