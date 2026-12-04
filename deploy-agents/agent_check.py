"""A hosted agent called as a caller calls it, beyond the first call each place's check makes: what a real model
reliably does with the shop's agents, not its words. Run by each place's check (places/*.sh), with the Python
standard library alone; a person's token on its stdin, never on a command line.

    { printf '%s\\n' "$token"; printf '%s\\n' "$another"; } | python3 -I deploy-agents/agent_check.py <address> \\
        [--header 'Name: value']...

- A stream: the exchanges skill read (a tool call naming it, whatever the framework calls its skills' tool),
  order_status called for A-1, each call's result in the stream, text, and the result last, answered with the
  skill's code (EXC-7).
- The same session, called again without a stream: it remembers the order (A-1), which only its session says.
- Another person (the second line's token: the platform's sam) naming that session: a session is its person's and
  its id together, so theirs is a session of their own by that id, empty: answered, and nothing of A-1 in it. No
  second token (a provider of your own): not checked, said.
- Another stream: the gift-wrap skill read, stock_level called for S-1, the answer giving the skill's price ($3).

Each piece of a stream is a JSON object of the server's (agent-server/spec): `tool_call`, `tool_result`, `text`,
`result` last. `--header`: what the place needs on every call (AgentCore's session header). A failure says what was
missing and exits 1."""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

TIMEOUT = 180  # a model's turn with its tools, on a cold start


def call(address: str, headers: dict[str, str], event: dict, stream: bool) -> list[dict] | dict:
    request = urllib.request.Request(address, data=json.dumps(event).encode(), method="POST", headers={
        **headers, "Content-Type": "application/json", "Accept": "text/event-stream" if stream else "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            if not stream:
                return json.load(answer)
            kind = answer.headers.get("Content-Type", "")
            if not kind.startswith("text/event-stream"):
                sys.exit(f"asked for a stream, answered {kind}: {answer.read()[:500]!r}")
            return [json.loads(line[len(b"data: "):]) for line in answer if line.startswith(b"data: ")]
    except urllib.error.HTTPError as refused:
        sys.exit(f"answered {refused.code}: {refused.read()[:500]!r}")


def calls(pieces: list[dict]) -> list[dict]:
    return [piece["tool_call"] for piece in pieces if "tool_call" in piece]


def names(pieces: list[dict], skill: str) -> bool:
    """A tool call naming `skill` among its arguments: the framework's skills tool, whatever its name."""
    return any(skill in (str(value) for value in call["arguments"].values()) for call in calls(pieces))


def used(pieces: list[dict], tool: str, argument: str, value: str) -> bool:
    return any(call["name"] == tool and call["arguments"].get(argument) == value for call in calls(pieces))


def result(pieces: list[dict], what: str) -> dict:
    if not pieces or "result" not in pieces[-1]:
        sys.exit(f"{what}: no result last in the stream: {pieces[-3:]}")
    said = pieces[-1]["result"]
    if said.get("status") != "answered":
        sys.exit(f"{what}: not answered: {said}")
    return said


def check(address: str, headers: dict[str, str], another: str) -> None:
    pieces = call(address, headers, {"message": "Can I swap order A-1 for a bigger size?"}, stream=True)
    said = result(pieces, "the exchange's stream")
    missing = [name for name, ok in (
        ("the exchanges skill read", names(pieces, "exchanges")),
        ("order_status called for A-1", used(pieces, "order_status", "order", "A-1")),
        ("each call's result", {c["id"] for c in calls(pieces)} <= {p["tool_result"]["id"] for p in pieces
                                                                     if "tool_result" in p}),
        ("text", any((piece.get("text") or "").strip() for piece in pieces)),
        ("the skill's code, EXC-7, in the answer", "EXC-7" in (said.get("answer") or ""))) if not ok]
    if missing:
        sys.exit(f"the exchange's stream: missing {', '.join(missing)}; its calls: {calls(pieces)}; "
                 f"its answer: {said.get('answer')!r}")
    session = said["session_id"]
    print(f"a stream: {len(pieces)} pieces, the exchanges skill read, order_status for A-1, each call's result, "
          f"answered with EXC-7 (session {session})")

    again = call(address, headers, {"session_id": session, "message": "Which order did I ask about?"}, stream=False)
    if again.get("status") != "answered" or "A-1" not in (again.get("answer") or ""):
        sys.exit(f"the same session again: not answered with A-1: {again}")
    print("the same session again, no stream: it remembers A-1")

    if another:
        theirs = headers | {"Authorization": f"Bearer {another}"}
        said = call(address, theirs, {"session_id": session, "message": "Which order did I ask about?"}, stream=False)
        if said.get("status") != "answered" or "A-1" in (said.get("answer") or ""):
            sys.exit(f"another person naming that session: not a session of their own: {said}")
        print("another person naming that session: one of their own, nothing of A-1 in it")
    else:
        print("another person in that session: not checked (no second person's token)")

    pieces = call(address, headers, {"message": "Can item S-1 be gift-wrapped?"}, stream=True)
    said = result(pieces, "the gift wrap's stream")
    missing = [name for name, ok in (
        ("the gift-wrap skill read", names(pieces, "gift-wrap")),
        ("stock_level called for S-1", used(pieces, "stock_level", "sku", "S-1")),
        ("the skill's price, $3, in the answer", "$3" in (said.get("answer") or ""))) if not ok]
    if missing:
        sys.exit(f"the gift wrap's stream: missing {', '.join(missing)}; its calls: {calls(pieces)}; "
                 f"its answer: {said.get('answer')!r}")
    print("another stream: the gift-wrap skill read, stock_level for S-1, answered with its $3")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("address")
    parser.add_argument("--header", action="append", default=[], help="Name: value, on every call")
    given = parser.parse_args()
    token, another = sys.stdin.readline().strip(), sys.stdin.readline().strip()
    if not token:
        sys.exit("no token on stdin")
    headers = dict(one.split(": ", 1) for one in given.header) | {"Authorization": f"Bearer {token}"}
    check(given.address, headers, another)


if __name__ == "__main__":
    main()
