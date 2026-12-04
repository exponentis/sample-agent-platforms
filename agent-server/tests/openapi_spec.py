"""The contracts in spec/, written from this code: openapi.json, the server's (a request: an event without its user,
who's its bearer token's); event.schema.json, the function's (invocations': an event, its user named), what the
server hands it, or a Lambda's handler.
`check(name, value)`, a value checked against openapi.json; `check_event(name, value)`, against event.schema.json.
agent_dsl_v2's tests/spec.py, its openapi part, ported to what this server does: no runs of the server's own
(detach, follow, now), no draining. Needs no framework installed:

    PYTHONPATH=src:tests python -m openapi_spec          # writes the three

From the code: the statuses, a refusal's reasons, the session id's pattern, the frameworks, each piece's key
(invocations.ACTIVITY) and the fields of a result, its usage, a pending call, a decision, a session's state and each
piece; a field added there and not here stops
the writing. What the server answers (its refusals' codes, its health) is said here; tests/test_spec.py holds the
file to what's written now, and each kind of event to what invocations takes.

- check(name, value): valid by the components' schema of that name (JSON Schema 2020-12, as OpenAPI 3.1's).
"""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import jsonschema

from invocations import ACTIVITY
from invoke_dsl import FRAMEWORKS
from run_types import (ANSWERED, CONFLICTS, CUT_SHORT, FAILED, IDLE, LIMIT, RUNNING, SESSION_ID, STOPPED, WAITING,
                       Decision, NotOffered, Pending, Result, SessionState, ToolCall, ToolOutput, ToolResult, Usage)
from server import MALFORMED, ORIGIN, UNAUTHENTICATED

SPEC_DIR = Path(__file__).resolve().parents[1] / "spec"
PATH, EVENT_PATH = (SPEC_DIR / name for name in ("openapi.json", "event.schema.json"))
TEXT, FLAG, COUNT = {"type": "string"}, {"type": "boolean"}, {"type": "integer"}
TEXTS, ON, OBJECT = {"type": "array", "items": TEXT}, {"const": True}, {"type": "object"}
CALL_ID = {"type": "string", "minLength": 1}
USER = {"type": "string", "minLength": 1, "description": "The user: whoever calls the function has checked it (the "
                                                         "server: its bearer token's subject)"}


def closed(properties: dict[str, Any], required: tuple[str, ...] = (), **more: Any) -> dict[str, Any]:
    """An object of these properties and no other."""
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False,
            **more}


def ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def fields(kind: type, said: dict[str, Any], *, leaving: tuple[str, ...] = ()) -> dict[str, Any]:
    """`said`, a dataclass's fields as JSON: each of its fields said (but `leaving`), or the writing stops."""
    names = {one.name for one in dataclasses.fields(kind)} - set(leaving)
    if names != set(said):
        raise SystemExit(f"{kind.__name__}'s fields aren't the spec's: {sorted(names ^ set(said))}")
    return said


def schemas() -> dict[str, Any]:
    nullable = {"type": ["string", "null"]}
    pending = fields(Pending, {"id": TEXT, "name": TEXT, "arguments": OBJECT})
    usage = fields(Usage, {"input_tokens": COUNT, "output_tokens": COUNT, "cost": {"type": ["number", "null"]}})
    result = fields(Result, {
        "status": {"enum": [ANSWERED, WAITING, LIMIT, FAILED, STOPPED]}, "answer": nullable,
        "data": {"type": ["object", "null"], "description": "The answer as data, where the agent gives one"},
        "pending": {"type": "array", "items": closed(pending, tuple(pending)),
                    "description": "The calls waiting for a decision (`waiting`)"},
        "usage": closed(usage, tuple(usage)), "session_id": nullable, "run_id": nullable, "error": nullable},
        leaving=("native",))
    decision = fields(Decision, {"approved": {**FLAG, "description": "Absent: denied"},
                                 "arguments": {"type": ["object", "null"], "description": "Edited, where the framework "
                                                                                          "lets them be"},
                                 "why": {**TEXT, "description": "Why it was denied, said to the model"}})
    tool_result = fields(ToolResult, {
        "id": CALL_ID, "status": {"enum": ["success", "error"]},
        "content": {"description": "Its text; or, where it gave more, its parts: each {text}, {json} or {kind}"},
        "background": {**ON, "description": "What the model was told at once; the call's own result comes later, "
                                            "the same id"}})
    activity = {ToolCall: closed(fields(ToolCall, {"id": CALL_ID, "name": TEXT, "arguments": OBJECT}),
                                 ("id", "name", "arguments")),
                ToolOutput: closed(fields(ToolOutput, {"id": CALL_ID, "data": TEXT}), ("id", "data")),
                ToolResult: closed(tool_result, ("id", "status", "content"))}
    if set(activity) != set(ACTIVITY):
        apart = sorted(kind.__name__ for kind in set(ACTIVITY) ^ set(activity))
        raise SystemExit(f"the pieces aren't the spec's: {apart}")
    one = lambda key, said: closed({key: said}, (key,))  # noqa: E731
    pieces = {"text": one("text", TEXT), **{ACTIVITY[kind]: one(ACTIVITY[kind], said) for kind, said in
                                            activity.items()},
              "result": one("result", ref("result")),
              "error": one("error", {**TEXT, "description": "What went wrong once the stream began: its last piece"})}
    stands = fields(SessionState, {
        "status": {"enum": [IDLE, RUNNING, WAITING, CUT_SHORT],
                   "description": "idle: no run going; running: a call of the session's in progress here; waiting: a "
                                  "run waits for a decision on `pending`; cut_short: a run's process went mid-run "
                                  "(recover goes on with it)"},
        "pending": {"type": "array", "items": closed(pending, tuple(pending))},
        "answer": {**nullable, "description": "The agent's last answer, where the conversation ends with one"},
        "tasks": {**FLAG, "description": "Its background tasks still running here"}})
    stands = {"state" if name == "status" else name: said for name, said in stands.items()}  # its status, `state`
    session_state = closed(stands, tuple(stands), description="How a session stands, read without a run. How its "
                                                              "last run ended isn't kept by every framework, so isn't "
                                                              "here")
    return {
        "result": closed(result, tuple(result), description="How a run ended"),
        "session_state": session_state,
        "decision": closed(decision),
        "session_id": {"type": "string", "pattern": f"^{SESSION_ID.pattern}$"},
        **events("request"),
        "piece": {"oneOf": [ref(f"piece_{name}") for name in pieces],
                  "description": "A streamed run's piece: its text and its tools' activity as they come, then its "
                                 "result; or, where it failed once begun, an error"},
        **{f"piece_{name}": said for name, said in pieces.items()},
        "stopped": closed({"stopped": FLAG}, ("stopped",), description="Whether a run (or the background task) was "
                                                                       "asked to stop"),
        "ended": closed({"ended": FLAG}, ("ended",), description="Whether a sandbox was released"),
        "deleted": closed({"deleted": ON}, ("deleted",)),
        "refusal": closed({"status": {"const": "refused"}, "code": COUNT,
                           "reason": {"enum": [MALFORMED, UNAUTHENTICATED, NotOffered.reason, *CONFLICTS, ORIGIN],
                                      "description": "What it was, for a caller to act on: malformed (400); "
                                                     "unauthenticated (401: no valid bearer token); "
                                                     "not_offered (400: the framework hasn't it); busy (409: a call of "
                                                     "the session's in progress, try again); in_progress (409: a run "
                                                     "or a background task still going, stop it first); run_waits "
                                                     "(409: decide first); nothing_waits, nothing_cut_short, "
                                                     "nothing_ended (409: nothing to go on with); origin_not_allowed "
                                                     "(403, a preflight)"},
                           "error": TEXT}, ("status", "code", "reason", "error"),
                          description="A refusal: its HTTP status (`code`), its reason, and why in words"),
        "failed": closed({"status": {"const": "failed"}, "error": TEXT}, ("status", "error"),
                         description="The server's own failure, or its agent's, not the event's"),
        "health": {"type": "object", "required": ["ok", "status", "framework"],
                   "properties": {"ok": ON, "status": {"enum": ["Healthy", "HealthyBusy"]},
                                  "framework": {**TEXT, "description": "The agent's framework: "
                                                                       f"{', '.join(sorted(FRAMEWORKS))}"}},
                   "description": "Serving; HealthyBusy while a call is in progress, or a session's background "
                                  "tasks run"},
    }


def events(name: str) -> dict[str, Any]:
    """Each kind of event, as invocations' `_asked` takes it: one kind an event. `event`, the function's: its user
    named; `request`, the server's: its user its token's, never the body's."""
    session = ref("session_id")
    user = {"user_id": USER} if name == "event" else {}
    whose = ("user_id",) if user else ()

    def of(said: dict[str, Any], required: tuple[str, ...], about: str, **more: Any) -> dict[str, Any]:
        return closed({**user, "session_id": session, **said}, (*whose, "session_id", *required),
                      description=about, **more)

    kinds = {
        "message": closed({**user, "session_id": session, "message": {"type": "string", "minLength": 1}},
                          (*whose, "message"), description="A run of the message: in a new session, or in the "
                                                           "one named"),
        "decide": of({"approve": TEXTS, "deny": TEXTS,
                      "decisions": {"type": "object", "additionalProperties": ref("decision")}}, (),
                     "The run waiting in the session goes on: its calls approved, denied, or decided with edited "
                     "arguments or a reason",
                     anyOf=[{"required": [name]} for name in ("approve", "deny", "decisions")]),
        "recover": of({"recover": ON}, ("recover",), "A durable run cut short goes on from its last saved step"),
        "stop": of({"stop": ON, "tasks": {**FLAG, "description": "false: the session's background tasks kept going"}},
                   ("stop",), "The run in progress in the session asked to stop; answered at once"),
        "stop_task": of({"stop": ON, "call": CALL_ID}, ("stop", "call"),
                        "The background task running that call stopped, where the framework runs tools in the "
                        "background (else 400)"),
        "wake": of({"woken": ON}, ("woken",), "A turn with no message: the session's background tasks ended, "
                                              "followed up, where the framework runs tools in the background (else "
                                              "400)"),
        "end": of({"end": ON}, ("end",), "The session's sandbox released, its conversation kept"),
        "delete": of({"delete": ON}, ("delete",), "The session ended, and what's kept of it deleted"),
        "state": of({"state": ON}, ("state",), "How the session stands, read without a run"),
    }
    return {name: {"oneOf": [ref(f"{name}_{kind}") for kind in kinds],
                   "description": "One kind of event: what it asks, of which session. Two kinds at once are refused"
                                  + (" (400). Its user, its bearer token's: a request that names one is refused"
                                     if name == "request" else "")},
            **{f"{name}_{kind}": said for kind, said in kinds.items()}}


def openapi() -> dict[str, Any]:
    """The server (server.py, as main.py serves it) over HTTP: an event POSTed, answered as JSON or streamed as
    Server-Sent Events; its health; a browser's preflight."""
    refused = lambda why: {"description": why,  # noqa: E731
                           "content": {"application/json": {"schema": ref("refusal")}}}
    answers = ("stopped", "ended", "deleted", "session_state")
    call = {
        "summary": "An event: a run, a decision on one that waits, a recovery, a stop, an end, a delete, a state "
                   "read",
        "description": "Its user, its bearer token's subject. Answered as JSON; streamed as Server-Sent Events where "
                       "it accepts text/event-stream and the framework streams. Any path. Where the platform's way in "
                       "says (ingress.refusal_status: 200 on AgentCore Runtime), every refusal comes with that "
                       "status, its own in its body.",
        "security": [{"bearer": []}],
        "requestBody": {"required": True, "content": {"application/json": {"schema": ref("request")}}},
        "responses": {
            "200": {"description": "Its answer, or its stream",
                    "content": {"application/json": {"schema": {"oneOf": [ref(name) for name in ("result",
                                                                                                  *answers)]}},
                                "text/event-stream": {"schema": {
                                    "oneOf": [ref(name) for name in ("piece", *answers)],
                                    "description": "Each event's data, one JSON object: a run's pieces, its result "
                                                   "last; a stop's, an end's, a delete's or a state read's answer, "
                                                   "alone"}}}},
            "400": refused("Malformed (a request that names a user_id too), or asks what the framework doesn't "
                           "offer"),
            "401": refused("No valid bearer token: who's calling isn't known. Nothing of the request is read"),
            "409": refused("Nothing waits in the session, nothing was cut short, a message while a run waits, or a "
                           "call of the session's in progress"),
            "500": {"description": "The server's own failure, or its agent's",
                    "content": {"application/json": {"schema": ref("failed")}}},
        },
    }
    health = {"summary": "Its health (any path)",
              "responses": {"200": {"description": "Serving",
                                    "content": {"application/json": {"schema": ref("health")}}}}}
    preflight = {"summary": "A browser's preflight, where the platform has origins (ingress.origins)",
                 "responses": {"204": {"description": "The origin is allowed"},
                               "403": refused("An origin not allowed, or none set")}}
    return {"openapi": "3.1.0",
            "info": {"title": "An agent's server", "version": "0.2.0",
                     "description": "One route: a JSON request in, a JSON answer or a stream of pieces out. Each "
                                    "call's user is its bearer token's subject, checked against the platform's "
                                    "identity provider; health and a preflight need none."},
            "paths": {"/": {"post": call, "get": {**health, "security": []},
                            "options": {**preflight, "security": []}}},
            "components": {"schemas": schemas(),
                           "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT",
                                                          "description": "The platform's identity provider's "
                                                                         "token (identity.issuer), for one of "
                                                                         "its audience"}}}}


def event_schema() -> dict[str, Any]:
    """The function's event (invocations'), its own schema: what a server hands it, its user named, or a Lambda's
    handler; what it shares with the server's contract (a decision, a session id), its own copy."""
    shared = schemas()
    defined = {**events("event"), "decision": shared["decision"], "session_id": shared["session_id"]}
    text = json.dumps(defined).replace("#/components/schemas/", "#/$defs/")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "An agent function's event",
            "$ref": "#/$defs/event", "$defs": json.loads(text)}


def written() -> dict[Path, str]:
    """Each contract, as it's written."""
    said = {PATH: openapi(), EVENT_PATH: event_schema()}
    return {path: json.dumps(one, indent=2, ensure_ascii=False) + "\n" for path, one in said.items()}


SPEC = json.loads(PATH.read_text())
EVENT = json.loads(EVENT_PATH.read_text()) if EVENT_PATH.exists() else {}


def check(name: str, value: Any) -> None:
    jsonschema.validate(value, {"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]},
                        cls=jsonschema.Draft202012Validator)


def check_event(name: str, value: Any) -> None:
    jsonschema.validate(value, {"$ref": f"#/$defs/{name}", "$defs": EVENT["$defs"]},
                        cls=jsonschema.Draft202012Validator)


if __name__ == "__main__":
    for path, text in written().items():
        path.write_text(text)
        print(path.relative_to(SPEC_DIR.parent))
