"""The entry point (src/main.py): its command line (the process's own: its address), and the agent served as its
platform says: each call's token checked against the platform's identity provider, its refusal status and origins
the way in's. On a fake runner and the tests' issuer: no framework, runs in every environment (an agent made from its
folder, and served, is each framework's served tests')."""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

import main
import platforms
from fake_runner import FakeRunner, agent_of
from local_platform import issuer, settings


def test_its_command_line_is_its_address_alone_by_default_this_machines_own():
    assert vars(main.arguments([])) == {"host": "127.0.0.1", "port": 8000}
    assert vars(main.arguments(["--host", "0.0.0.0", "--port", "8080"])) == {"host": "0.0.0.0", "port": 8080}


@pytest.mark.parametrize("given", [["strands"], ["--port", "eighty"], ["--grace", "1"]])
def test_what_isnt_a_command_line_of_its_is_refused(given, capsys):
    with pytest.raises(SystemExit) as ended:
        main.arguments(given)
    assert ended.value.code == 2 and "usage: python -m main" in capsys.readouterr().err


def platform(**ingress: str) -> platforms.Platform:
    """The tests' platform, its way in's settings as `ingress` says (INGRESS__<NAME>)."""
    return platforms.platform({**settings(), **{f"INGRESS__{name.upper()}": value for name, value in ingress.items()}})


def test_served_each_calls_token_is_checked_against_the_platforms_issuer_its_subject_the_user():
    runner = FakeRunner()
    with TestClient(main.served(agent_of(runner), platform())) as served:
        answered = served.post("/", json={"session_id": "s-1", "message": "Hi."}, headers=issuer().bearer("ben"))
        forged = served.post("/", json={"session_id": "s-1", "message": "Hi."},
                             headers={"Authorization": f"Bearer {issuer().token(aud='elsewhere')}"})
    assert answered.status_code == 200 and [call[1:3] for call in runner.calls] == [("ben", "s-1")], runner.calls
    assert (forged.status_code, forged.json()["reason"]) == (401, "unauthenticated")


def test_served_its_refusal_status_and_origins_the_ways_ins():
    shop = {"Origin": "https://shop.test", **issuer().bearer()}
    with TestClient(main.served(agent_of(FakeRunner()),
                                platform(refusal_status="200", origins="https://shop.test"))) as served:
        refused = served.post("/", json={}, headers=shop)
    assert (refused.status_code, refused.json()["code"]) == (200, 400)
    assert refused.headers["access-control-allow-origin"] == "https://shop.test"


def test_an_agent_of_a_framework_with_no_runner_is_refused():
    with pytest.raises(ValueError, match="no runner for 'langchain'"):
        main.agent(platforms.Wiring(platform(), platforms.Agent("shop", "langchain", "app:agent"), None, None, None))
