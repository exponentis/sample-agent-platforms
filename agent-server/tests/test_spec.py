"""spec/ follows the code: each contract is what tests/openapi_spec.py writes now. Each kind of event in
event.schema.json is what invocations takes, and a malformed one is refused by both; each request in openapi.json is
that event without its user, and one that names a user is refused; the answers and pieces the code gives fit
openapi.json. No framework: runs in every environment."""
from __future__ import annotations

import json

import jsonschema
import pytest

import openapi_spec
from invocations import _asked, as_json
from openapi_spec import check, check_event
from run_types import Pending, Result, Usage


@pytest.mark.parametrize("path", openapi_spec.written(), ids=lambda path: path.name)
def test_each_contract_is_what_the_code_says_now(path):
    assert path.read_text() == openapi_spec.written()[path], f"spec/{path.name} is stale: python -m openapi_spec"


class _Agent:
    def session(self, user, session_id):
        return None


EVENTS = {  # each kind, as invocations' `_asked` names it
    "message": [{"user_id": "C-1", "message": "Where's my order?"},
                {"user_id": "C-1", "session_id": "s", "message": "And the other?"}],
    "decide": [{"user_id": "C-1", "session_id": "s", "approve": ["c1"]},
               {"user_id": "C-1", "session_id": "s", "deny": ["c1"]},
               {"user_id": "C-1", "session_id": "s", "decisions": {"c1": {"approved": True, "arguments": {"n": 2}},
                                                                   "c2": {"why": "No."}}}],
    "recover": [{"user_id": "C-1", "session_id": "s", "recover": True}],
    "stop": [{"user_id": "C-1", "session_id": "s", "stop": True},
             {"user_id": "C-1", "session_id": "s", "stop": True, "tasks": False}],
    "stop_task": [{"user_id": "C-1", "session_id": "s", "stop": True, "call": "c1"}],
    "wake": [{"user_id": "C-1", "session_id": "s", "woken": True}],
    "end": [{"user_id": "C-1", "session_id": "s", "end": True}],
    "delete": [{"user_id": "C-1", "session_id": "s", "delete": True}],
    "state": [{"user_id": "C-1", "session_id": "s", "state": True}],
}
KIND = {"decide": "resume", "stop_task": "stop", "message": "run"}
MALFORMED = [{"message": "Hi"}, {"user_id": "C-1"}, {"user_id": "", "message": "Hi"},
             {"user_id": "C-1", "message": ""}, {"user_id": "C-1", "recover": True},
             {"user_id": "C-1", "session_id": "s", "message": "Hi", "approve": ["c1"]},
             {"user_id": "C-1", "session_id": "s", "approve": "c1"},
             {"user_id": "C-1", "session_id": "s", "decisions": {"c1": {"approved": "false"}}},
             {"user_id": "C-1", "session_id": "s", "decisions": {"c1": {"approved": True, "note": "x"}}},
             {"user_id": "C-1", "session_id": "s", "stop": True, "call": "c1", "tasks": False},
             {"user_id": "C-1", "session_id": "s", "stop": True, "message": "Hi"},
             {"user_id": "C-1", "session_id": "s", "end": True, "delete": True},
             {"user_id": "C-1", "session_id": "s", "woken": True, "message": "Hi"},
             {"user_id": "C-1", "session_id": "s", "stop": True, "tasks": "no"},
             {"user_id": "C-1", "state": True}, {"user_id": "C-1", "session_id": "s", "state": True, "message": "Hi"},
             {"user_id": "C-1", "session_id": "s", "state": True, "stop": True}]


@pytest.mark.parametrize("name", EVENTS)
def test_each_kind_of_event_fits_its_schema_and_is_what_invocations_takes(name):
    defined = openapi_spec.EVENT["$defs"]
    assert {f"event_{one}" for one in EVENTS} == {one for one in defined if one.startswith("event_")}
    for event in EVENTS[name]:
        check_event(f"event_{name}", event)
        check_event("event", event)
        assert _asked(_Agent(), event)[0] == KIND.get(name, name), event


@pytest.mark.parametrize("name", EVENTS)
def test_each_request_is_its_event_without_its_user_and_one_that_names_a_user_is_refused(name):
    schemas = openapi_spec.SPEC["components"]["schemas"]
    assert {f"request_{one}" for one in EVENTS} == {one for one in schemas if one.startswith("request_")}
    assert not any("user_id" in json.dumps(said) for one, said in schemas.items() if one.startswith("request"))
    for event in EVENTS[name]:
        request = {key: value for key, value in event.items() if key != "user_id"}
        check(f"request_{name}", request)
        check("request", request)
        with pytest.raises(jsonschema.ValidationError):
            check("request", event)


@pytest.mark.parametrize("event", MALFORMED, ids=range(len(MALFORMED)))
def test_a_malformed_event_is_refused_by_both(event):
    with pytest.raises(jsonschema.ValidationError):
        check_event("event", event)
    with pytest.raises(ValueError):
        _asked(_Agent(), event)


def test_its_refs_resolve_and_the_answers_and_pieces_the_code_gives_fit_it():
    said = openapi_spec.SPEC
    try:
        from openapi_spec_validator import validate
    except ImportError:
        validate = None
    if validate is not None:
        validate(said)
    text = json.dumps(said)
    for name in {part.split('"')[0] for part in text.split('"#/components/schemas/')[1:]}:
        assert name in said["components"]["schemas"], name
    post = said["paths"]["/"]["post"]["responses"]["200"]["content"]

    def fits(value, media):
        jsonschema.validate(value, {**post[media]["schema"], "components": said["components"]},
                            cls=jsonschema.Draft202012Validator)

    result = as_json(Result("waiting", pending=(Pending("c1", "refund", {"order": "A-1"}),), usage=Usage(100, 20),
                            session_id="s", run_id="r"))
    for one in (result, {"stopped": True}, {"ended": False}, {"deleted": True}):
        fits(one, "application/json")
    for piece in ({"text": "It "}, {"tool_call": {"id": "c1", "name": "track", "arguments": {"order": "A-1"}}},
                  {"tool_output": {"id": "c1", "data": "…"}},
                  {"tool_result": {"id": "c1", "status": "success", "content": "Shipped."}},
                  {"tool_result": {"id": "c1", "status": "success", "content": "Begun.", "background": True}},
                  {"result": result}, {"error": "the model's call failed"}, {"stopped": False}):
        fits(piece, "text/event-stream")
    for wrong in ({"text": 1}, {"result": {"status": "fine"}}, {"text": "a", "error": "b"}):
        with pytest.raises(jsonschema.ValidationError):
            fits(wrong, "text/event-stream")
