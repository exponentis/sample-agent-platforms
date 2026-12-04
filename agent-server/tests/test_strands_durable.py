"""A durable run on an agent of the app's own: Strands' own checkpointing (`checkpointing=True` on its Agent, as the
build sets it), kept by its FileSessionManager. The first worker is a process of its own, which dies after the order
was looked up (as a crash would leave it); this one goes on with the run (`recover`), and the order isn't looked up
again. The project's tests (tests/test_durable.py) go through built agents. On a scripted model."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from strands import Agent as NativeAgent
from strands import tool
from strands.session import FileSessionManager

from invoke_dsl import Agent
from run_types import SessionState, ToolResult
from scripted_strands import ScriptedModel

from layout import CODE
from strands_agent import kept_as

ASKED = "Where is my order O-1?"
SHIPPED = "O-1 shipped on 28 October"
ANSWER = "Your order O-1 shipped on 28 October."
HERE = Path(__file__).parent


@tool
def lookup_order(order_id: str) -> str:
    """Where one of the person's orders is."""
    with open(os.environ["LOOKED_UP"], "a") as done:  # each call, a line: the processes' count
        done.write(f"{order_id}\n")
    return SHIPPED


@tool
def notify(news: str) -> str:
    """Tell the person their order's news."""
    if os.environ.get("CRASH"):
        os._exit(3)  # the worker is gone, mid-run
    return "Notified."


def call(call_id: str, name: str, given: dict) -> list[dict]:
    return [{"toolUse": {"toolUseId": call_id, "name": name, "input": given}}]


def durable(place: str) -> Agent:
    """The app's agent, its runs durable, its sessions kept in `place`."""
    model = ScriptedModel({ASKED: call("d1", "lookup_order", {"order_id": "O-1"}),
                           SHIPPED: call("d2", "notify", {"news": SHIPPED}), "Notified.": [{"text": ANSWER}]})

    def made(user: str, session: str) -> Any:
        return NativeAgent(model=model, tools=[lookup_order, notify], callback_handler=None, checkpointing=True,
                           session_manager=FileSessionManager(session_id=kept_as(user, session), storage_dir=place))
    return Agent.from_native("strands", made)


def crashed(place: str) -> None:
    """The first worker, a process of its own, which dies mid-run."""
    died = subprocess.run([sys.executable, str(Path(__file__)), place],
                          env={**os.environ, "CRASH": "1", "PYTHONPATH": os.pathsep.join([*map(str, CODE), str(HERE)])},
                          capture_output=True, text=True, timeout=120)
    assert died.returncode == 3, died.stderr


@pytest.fixture
def looked_up(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "looked_up.txt"
    monkeypatch.setenv("LOOKED_UP", str(path))
    return path


def test_a_run_cut_short_goes_on_from_its_last_saved_step_on_another_worker(tmp_path, looked_up):
    crashed(str(tmp_path))
    assert looked_up.read_text() == "O-1\n"
    with durable(str(tmp_path)) as agent:
        assert agent.session("C-1", "s-1").state().status == "cut_short"  # read on the other worker
        went_on = agent.session("C-1", "s-1").recover()
        assert agent.session("C-1", "s-1").state() == SessionState("idle", answer=ANSWER)
    assert (went_on.status, went_on.answer) == ("answered", ANSWER), went_on
    assert looked_up.read_text() == "O-1\n"  # the order's lookup was saved: not made again
    with pytest.raises(LookupError):  # nothing cut short any more
        durable(str(tmp_path)).session("C-1", "s-1").recover()


def test_a_recovery_streamed_gives_the_call_cut_short_its_result(tmp_path, looked_up):
    crashed(str(tmp_path))
    with durable(str(tmp_path)) as agent:
        stream = agent.session("C-1", "s-1").stream_recover()
        pieces = list(stream.pieces())
    assert [(one.id, one.content) for one in pieces if isinstance(one, ToolResult)] == [("d2", "Notified.")], pieces
    assert (stream.result.status, stream.result.answer) == ("answered", ANSWER), stream.result
    assert looked_up.read_text() == "O-1\n"


def test_with_no_run_cut_short_there_is_nothing_to_recover(tmp_path, looked_up):
    session = durable(str(tmp_path)).session("C-1", "s-2")
    with pytest.raises(LookupError):
        session.recover()
    assert session.run(ASKED).answer == ANSWER
    with pytest.raises(LookupError):
        session.recover()


if __name__ == "__main__":  # the first worker
    durable(sys.argv[1]).session("C-1", "s-1").run(ASKED)
