"""stock called as an agent calls it, from inside the platform's network (run in stock's container by check.sh): a
call with no token refused (401); then, with the agents' token (read from stdin, never on a command line), an MCP
session opened, stock_level S-1 called ("S-1: 4 in stock"), and caller asked whom the call's for. Exit 1 on any
other answer."""
import json
import sys
import urllib.error
import urllib.request

URL = "http://localhost:8001/mcp"
TOKEN = sys.stdin.readline().strip()


def post(body, session=None, token=TOKEN):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session:
        headers["Mcp-Session-Id"] = session
    asked = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(asked, timeout=30) as said:
            text = said.read().decode()
            return said.status, said.headers.get("Mcp-Session-Id"), text
    except urllib.error.HTTPError as wrong:
        return wrong.code, None, wrong.read().decode(errors="replace")


def result(text):
    """The JSON-RPC result in an answer, plain or as server-sent events."""
    for line in text.splitlines():
        line = line.removeprefix("data:").strip()
        if line.startswith("{"):
            return json.loads(line).get("result", {})
    return {}


def text_of(called):
    return " ".join(one.get("text", "") for one in result(called).get("content", []))


status, _, _ = post({"jsonrpc": "2.0", "id": 0, "method": "tools/list"}, token="")
if status != 401:
    sys.exit(f"a call with no token: {status}, not 401")
print("no token: refused (401)")

status, session, said = post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "check", "version": "1"}}})
if status != 200 or not session:
    sys.exit(f"initialize: {status} {said[:300]}")
post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session)

_, _, called = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                     "params": {"name": "stock_level", "arguments": {"sku": "S-1"}}}, session)
if "S-1: 4 in stock" not in text_of(called):
    sys.exit(f"stock_level S-1: {called[:300]}")
print("stock_level S-1: S-1: 4 in stock")

_, _, called = post({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "caller", "arguments": {}}},
                    session)
print(f"caller: {text_of(called) or called[:300]}")
