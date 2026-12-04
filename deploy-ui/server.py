"""deploy-ui: a page on this machine for the deploy-* folders beside it (and one level inside a folder beside it:
an agent's, deploy-agents/deploy-<agent>-<platform>). It runs only their own scripts (bin/up.sh,
bin/check.sh, bin/down.sh [--all], and, asked, bin/status.sh and bin/removes.sh [--all]) and knows nothing of what
they deploy: a folder with those scripts is shown, whichever platform it makes.

    python3 deploy-ui/server.py [--port 8791] [--folder PATH ...] [--logs PATH]

Python's standard library alone. On the loopback alone; a Host other than its own refused (a name rebound to the
loopback), a call from another page refused (its Origin), every call but the page's own files needing the token it
prints once as it starts (kept in a cookie once its address is opened).

A run is a process of its own, in a session of its own (no terminal: a script that would ask for something typed
fails, saying so), writing straight to its log in `logs/`: it outlives the page, and this server too. The server
follows the log; started again, it picks up the runs its logs show, a run still going followed again."""
from __future__ import annotations

import argparse
import hmac
import http.server
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE = HERE / "page" / "dist"  # the page, built by page/build.sh
ACTIONS = {"up": ("bin/up.sh",), "check": ("bin/check.sh",), "down": ("bin/down.sh",),
           "down-all": ("bin/down.sh", "--all")}
ASKED = {"status": ("bin/status.sh",), "removes": ("bin/removes.sh",), "removes-all": ("bin/removes.sh", "--all")}
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")  # terminals' colours and cursor moves, which Terraform and docker print
MARK = "== deploy-ui: "  # the lines a run's log has of deploy-ui's own: its start, its process, its exit
ENDED = re.compile(r"^== deploy-ui: exit (-?\d+)")
RUNNER = "deploy-ui-run"  # a run's shell's name, as `ps` shows it: how a run found still going is told from another
SECRETISH = re.compile(r"SECRET|PASSWORD|TOKEN|PRIVATE|CREDENTIAL", re.IGNORECASE)  # never shown, if put there
COOKIE = "deploy_ui"
KINDS = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
         ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2", ".json": "application/json"}
GUARDED = {  # every answer: no other page frames it (its buttons clicked through another's), nothing from elsewhere
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


class Folder:
    """A deploy folder: its scripts, its settings (deploy.env, shown, never changed here) and its README's first
    paragraph."""
    def __init__(self, path: Path):
        self.path, self.name = path, path.name
        self.asking = threading.Lock()  # one script asked at a time (each runs terraform init, writing its folder)

    def has(self, script: str) -> bool:
        return (self.path / script).is_file()

    def settings(self) -> list[list[str]] | None:
        """deploy.env's settings, as written (`$HOME` and the like not expanded); a value whose name says it's a
        secret shown as hidden. None where there's no deploy.env."""
        file = self.path / "deploy.env"
        if not file.is_file():
            return None
        said = []
        for line in file.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.removeprefix("export ").split("=", 1)
            said.append([key.strip(), "(hidden)" if SECRETISH.search(key) else value.strip()])
        return said

    def about(self) -> str:
        """The README's first paragraph after its title."""
        readme = self.path / "README.md"
        if not readme.is_file():
            return ""
        paragraphs = [one.strip() for one in readme.read_text().split("\n\n")]
        text = next((one for one in paragraphs if one and not one.startswith("#")), "")
        return " ".join(text.split())

    def described(self) -> dict:
        return {"name": self.name, "about": self.about(), "settings": self.settings(),
                "example": (self.path / "deploy.env.example").is_file(),
                "actions": [action for action, script in ACTIONS.items() if self.has(script[0])],
                "status": self.has("bin/status.sh"), "removes": self.has("bin/removes.sh")}


class Run:
    """A run of a folder's script: its log (what the process writes, deploy-ui's start and exit lines among it), and
    how it ended (`ended`: its exit, None while it runs; -1 where it ended unseen)."""
    def __init__(self, id: str, folder: str, action: str, log: Path, started: str, ended: int | None = None):
        self.id, self.folder, self.action, self.log, self.started, self.ended = id, folder, action, log, started, ended
        self.changed = threading.Condition()

    def end(self, code: int) -> None:
        with self.changed:
            self.ended = code
            self.changed.notify_all()

    def listed(self) -> dict:
        return {"id": self.id, "folder": self.folder, "action": self.action, "started": self.started,
                "ended": self.ended, "about": f"{self.action} {self.folder}, {self.started}"}

    def follow(self) -> Iterator[dict]:
        """Each line it wrote, from its first, as it comes, then its end: {"line"} each, {"end"} last."""
        with open(self.log, "rb") as file:
            rest = b""
            while True:
                with self.changed:
                    ended = self.ended
                chunk = file.read()
                if chunk:
                    rest += chunk
                    *lines, rest = rest.split(b"\n")
                    for line in lines:
                        text = ANSI.sub("", line.decode(errors="replace")).rstrip("\r").rsplit("\r", 1)[-1]
                        if not text.startswith(MARK):
                            yield {"line": text}
                elif ended is not None:
                    if rest.strip():
                        yield {"line": ANSI.sub("", rest.decode(errors="replace"))}
                    yield {"end": ended}
                    return
                else:
                    with self.changed:
                        self.changed.wait(timeout=0.3)


def _alive(pid: int) -> bool:
    """Whether a run's shell is still running: the process there, and it's a run's (a pid reused by another isn't)."""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    shown = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    return RUNNER in shown.stdout


class Console:
    """The folders (each a deploy-* folder with bin/up.sh), the runs (their logs in `logs`), on the loopback's `port`
    (0: one free)."""
    def __init__(self, folders: list[Path], *, logs: Path, port: int = 8791, page: Path = PAGE):
        self.folders = {one.name: one for one in (Folder(path.resolve()) for path in folders)}
        self.logs, self.port, self.page = logs.resolve(), port, page.resolve()
        self.token = secrets.token_urlsafe(32)
        self.runs: dict[str, Run] = {}
        self.lock = threading.Lock()
        self.logs.mkdir(parents=True, exist_ok=True)
        self.picked_up()

    def running(self) -> Run | None:
        return next((one for one in self.runs.values() if one.ended is None), None)

    def picked_up(self) -> None:
        """The runs its logs show, in order: one ended, as it ended; one still going (its shell alive), followed
        till it ends; one whose shell is gone with no exit written (killed), ended unseen (-1)."""
        for log in sorted(self.logs.glob("*.log")):
            lines = log.read_text(errors="replace").splitlines()
            start = re.match(r"^== deploy-ui: (\S+) (\S+), (.+)$", lines[0]) if lines else None
            if not start:
                continue
            pid = next((int(line.split()[-1]) for line in lines[1:3] if line.startswith(f"{MARK}pid ")), None)
            exit = next((ENDED.match(line) for line in reversed(lines) if ENDED.match(line)), None)
            run = Run(log.stem, start[2], start[1], log, start[3], int(exit[1]) if exit else None)
            self.runs[run.id] = run
            if exit is None:
                if pid is not None and _alive(pid):
                    threading.Thread(target=self._watched, args=(run, pid), daemon=True).start()
                else:
                    with open(log, "a") as file:
                        file.write(f"{MARK}exit -1 (its process ended with no exit written: killed)\n")
                    run.end(-1)

    def _watched(self, run: Run, pid: int) -> None:
        """A run found going as this server started: its shell polled till it's gone, its exit read from its log."""
        while _alive(pid):
            time.sleep(2)
        exit = next((ENDED.match(line) for line in reversed(run.log.read_text(errors="replace").splitlines())
                     if ENDED.match(line)), None)
        run.end(int(exit[1]) if exit else -1)

    def asked(self, folder: Folder, what: str) -> tuple[int, dict]:
        """A script asked and waited for (status, removes): {"said": its output, "code"}; 409 while a run of the
        folder goes on, or another script of it is asked."""
        going = self.running()
        if going is not None and going.folder == folder.name:
            return 409, {"error": f"a run of {folder.name} is going on: {going.action}"}
        script = ASKED[what]
        if not folder.has(script[0]):
            return 404, {"error": f"{folder.name} has no {script[0]}"}
        if not folder.asking.acquire(timeout=120):
            return 409, {"error": f"{folder.name}: another script of it is being asked"}
        try:
            ran = subprocess.run(["bash", *script], cwd=folder.path, capture_output=True, text=True,
                                 stdin=subprocess.DEVNULL, start_new_session=True, timeout=900,
                                 env={**os.environ, "NO_COLOR": "1"})
        except subprocess.TimeoutExpired:
            return 504, {"error": f"{script[0]}: no answer in 15 minutes"}
        finally:
            folder.asking.release()
        said = ANSI.sub("", ran.stdout)
        return 200, {"said": said, "code": ran.returncode, "errors": ANSI.sub("", ran.stderr)[-4000:]}

    def begin(self, folder: Folder, action: str) -> Run:
        """A run started (one at a time, of any folder), its process in a session of its own writing to its log;
        RuntimeError while another goes on or one of the folder's scripts is being asked."""
        with self.lock:
            going = self.running()
            if going is not None:
                raise RuntimeError(f"a run is going on: {going.action} {going.folder}")
            if not folder.asking.acquire(blocking=False):
                raise RuntimeError(f"{folder.name}: a script of it is being asked; try again once it's answered")
            folder.asking.release()
            started = time.strftime("%Y-%m-%d %H:%M:%S")
            id = f"{time.strftime('%Y%m%d-%H%M%S')}-{folder.name}-{action}"
            log = self.logs / f"{id}.log"
            log.write_text(f"{MARK}{action} {folder.name}, {started}\n")
            run = Run(id, folder.name, action, log, started)
            self.runs[id] = run
            # Its shell writes its own pid, the script's output, then the script's exit: the log is the run's whole
            # record, kept whether this server follows it or not.
            with open(log, "ab") as out:
                process = subprocess.Popen(
                    ["bash", "-c", f'echo "{MARK}pid $$"; "$@"; echo "{MARK}exit $?"', RUNNER,
                     "bash", *ACTIONS[action]],
                    cwd=folder.path, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    start_new_session=True, env={**os.environ, "NO_COLOR": "1"})
        threading.Thread(target=self._waited, args=(run, process), daemon=True).start()
        return run

    def _waited(self, run: Run, process: subprocess.Popen) -> None:
        code = process.wait()
        text = run.log.read_text(errors="replace").splitlines()
        exit = next((ENDED.match(line) for line in reversed(text) if ENDED.match(line)), None)
        if exit is None:  # its shell killed before it could write the exit
            with open(run.log, "a") as file:
                file.write(f"{MARK}exit -1 (its process ended by signal {-code if code < 0 else code})\n")
        run.end(int(exit[1]) if exit else -1)

    def start(self) -> None:
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), handler(self))
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def handler(console: Console) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "deploy-ui"

        def log_message(self, format: str, *args) -> None:  # the calls aren't logged (the token in an address)
            pass

        def checked(self, token: bool = True) -> bool:
            """The loopback's Host, the page's own Origin where there's one, and, unless not `token` (the page's own
            files, which hold nothing), the token: its header, or the cookie the printed address set."""
            hosts = {f"127.0.0.1:{console.port}", f"localhost:{console.port}"}
            if self.headers.get("Host") not in hosts:
                return self.answer(403, {"error": "not deploy-ui's host"})
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{one}" for one in hosts}:
                return self.answer(403, {"error": "not deploy-ui's page"})
            if not token:
                return True
            given = self.headers.get("Authorization", "").removeprefix("Bearer ")
            for part in self.headers.get("Cookie", "").split(";"):
                key, _, value = part.strip().partition("=")
                if key == COOKIE and not given:
                    given = value
            split = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(split.query)
            if self.command == "GET" and split.path == "/" and "token" in query:
                given = query["token"][0]
            if not hmac.compare_digest(given.encode(), console.token.encode()):
                return self.answer(401, {"error": "deploy-ui's token: open the address it printed"})
            return True

        def answer(self, status: int, body, kind: str = "application/json", headers: dict | None = None) -> bool:
            data = body if isinstance(body, bytes) else (json.dumps(body) if kind == "application/json"
                                                         else body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for key, value in {**GUARDED, **(headers or {})}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)
            return False

        def do_GET(self) -> None:
            split = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(split.query))
            if not self.checked(token=split.path.startswith("/api/") or "token" in query):
                return
            folder = console.folders.get(query.get("folder", ""))
            if split.path == "/" and "token" in query:  # the token given once: a cookie, the address left clean
                self.answer(303, "", "text/plain", {
                    "Location": "/", "Set-Cookie": f"{COOKIE}={console.token}; HttpOnly; SameSite=Strict; Path=/"})
            elif split.path == "/api/folders":
                self.answer(200, [one.described() for one in console.folders.values()])
            elif split.path in ("/api/status", "/api/removes"):
                if folder is None:
                    self.answer(400, {"error": "a folder"})
                else:
                    what = split.path.removeprefix("/api/") + ("-all" if query.get("all") == "1" else "")
                    self.answer(*console.asked(folder, what))
            elif split.path == "/api/runs":
                self.answer(200, [one.listed() for one in console.runs.values()])
            elif split.path.startswith("/api/runs/") and (
                    run := console.runs.get(split.path.removeprefix("/api/runs/"))):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                for key, value in GUARDED.items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    for event in run.follow():
                        self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):  # the page closed: the run goes on
                    pass
            elif not split.path.startswith("/api/"):
                self.file(split.path)
            else:
                self.answer(404, {"error": "no such call"})

        def file(self, path: str) -> None:
            """One of the page's built files (`/`, its index), none outside its folder."""
            if not (console.page / "index.html").exists():
                self.answer(200, "deploy-ui: its page isn't built: run deploy-ui/page/build.sh, then open the "
                                 "address again.\n", "text/plain; charset=utf-8")
                return
            found = (console.page / (path.lstrip("/") or "index.html")).resolve()
            if not found.is_relative_to(console.page) or not found.is_file() or found.suffix not in KINDS:
                self.answer(404, {"error": "no such file"})
                return
            self.answer(200, found.read_bytes(), KINDS[found.suffix])

        def do_POST(self) -> None:
            if not self.checked():
                return
            if urllib.parse.urlsplit(self.path).path != "/api/runs":
                self.answer(404, {"error": "no such call"})
                return
            if self.headers.get("Content-Type") != "application/json":
                self.answer(400, {"error": "a run asked as JSON"})
                return
            try:
                asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
            except ValueError:
                asked = None
            folder = console.folders.get(asked.get("folder")) if isinstance(asked, dict) else None
            action = asked.get("action") if isinstance(asked, dict) else None
            if folder is None or action not in ACTIONS:
                self.answer(400, {"error": f"a run: folder, and action ({', '.join(ACTIONS)})"})
                return
            if not folder.has(ACTIONS[action][0]):
                self.answer(404, {"error": f"{folder.name} has no {ACTIONS[action][0]}"})
                return
            if folder.settings() is None:
                self.answer(409, {"error": f"{folder.name} has no deploy.env: copy deploy.env.example and fill it in"})
                return
            try:
                run = console.begin(folder, action)
            except RuntimeError as busy:
                self.answer(409, {"error": str(busy)})
                return
            self.answer(202, run.listed())

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(prog="deploy-ui", description="A page for the deploy-* folders' scripts.")
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--folder", action="append", type=Path, default=None,
                        help="a deploy folder (repeated for more); default: the deploy-* folders beside deploy-ui, and "
                             "one level inside a folder beside it")
    parser.add_argument("--logs", type=Path, default=HERE / "logs", help="where each run's log is kept")
    given = parser.parse_args()
    # The deploy-* folders with bin/up.sh beside deploy-ui, and one level inside a folder beside it (an agent's on a
    # platform: deploy-agents/deploy-<agent>-<platform>); by their shape alone. Names are the page's keys: unique.
    found = [*HERE.parent.glob("deploy-*"), *HERE.parent.glob("*/deploy-*")]
    folders = given.folder or sorted(path for path in found
                                     if path.resolve() != HERE and (path / "bin" / "up.sh").is_file())
    names = [path.name for path in folders]
    if len(names) != len(set(names)):
        sys.exit(f"Two deploy folders of one name: {sorted({one for one in names if names.count(one) > 1})}")
    if not folders:
        sys.exit("No deploy folder: none beside deploy-ui with bin/up.sh, and none given with --folder.")
    console = Console(folders, logs=given.logs, port=given.port)
    console.start()
    print(f"deploy-ui: http://127.0.0.1:{console.port}/?token={console.token}", flush=True)
    print(f"Folders: {', '.join(console.folders)}. Stopped with Ctrl-C (a run going on goes on; started again, "
          "deploy-ui follows it).", flush=True)
    try:
        console.thread.join()
    except KeyboardInterrupt:
        console.stop()


if __name__ == "__main__":
    main()
