"""A durable run on an agent of the app's own: OpenHands' own conversation, saved event by event in its folder. The
first worker is a process of its own, which dies after the order was looked up (as a crash would leave it); this one
goes on with the run (`recover`: the conversation reopened, the call with no result run first), and the order isn't
looked up again. The project's tests (tests/test_durable.py) go through built agents. On a scripted LLM."""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from openhands.sdk import Agent as NativeAgent
from openhands.sdk import LocalConversation, Tool
from openhands.sdk.tool import Action, Observation, ToolDefinition, ToolExecutor, register_tool

from invoke_dsl import Agent
from layout import CODE
from run_types import SessionState
from scripted_openhands import ScriptedLLM, assistant, tool_call

ASKED = "Where is my order O-1?"
SHIPPED = "O-1 shipped on 28 October"
ANSWER = "Your order O-1 shipped on 28 October."
SESSIONS = uuid.UUID("7a3e9f10-2c4b-4d8e-a1f6-5b9c0d3e2f71")
HERE = Path(__file__).parent


class LookedUp(Action):
    order_id: str


class Notified(Action):
    news: str


class DurableSaid(Observation):
    """What a tool of the durable agent's says (OpenHands knows an event's class by its name: one of its own)."""


class Looking(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> DurableSaid:
        with open(os.environ["LOOKED_UP"], "a") as done:  # each call, a line: the processes' count
            done.write(f"{action.order_id}\n")
        return DurableSaid.from_text(SHIPPED)


class Notifying(ToolExecutor):
    def __call__(self, action: Any, conversation: Any = None) -> DurableSaid:
        if os.environ.get("CRASH"):
            os._exit(3)  # the worker is gone, mid-run
        return DurableSaid.from_text("Notified.")


def defined(name: str, asked: type[Action], executor: ToolExecutor) -> None:
    def create(cls: Any, conv_state: Any = None, **params: Any) -> list[Any]:
        return [cls(description=name, action_type=asked, observation_type=DurableSaid, executor=executor)]

    made = type(f"Durable{name.title().replace('_', '')}Tool", (ToolDefinition[asked, DurableSaid],),
                {"name": name, "create": classmethod(create)})
    register_tool(f"durable/{name}", made)


defined("lookup_order", LookedUp, Looking())
defined("notify", Notified, Notifying())


def durable(place: Path) -> Agent:
    """The app's agent, each session's conversation kept in `place`, closed as its run ends."""
    llm = ScriptedLLM(replies={ASKED: assistant("", tool_call("d1", "lookup_order", {"order_id": "O-1"})),
                               SHIPPED: assistant("", tool_call("d2", "notify", {"news": SHIPPED})),
                               "Notified.": ANSWER})
    native = NativeAgent(llm=llm, tools=[Tool(name="durable/lookup_order"), Tool(name="durable/notify")],
                         system_prompt="Look orders up.")

    def made(user: str, session: str, **given: Any) -> LocalConversation:
        return LocalConversation(agent=native, workspace=str(place / "work"), persistence_dir=str(place / "kept"),
                                 conversation_id=uuid.uuid5(SESSIONS, f"{user}/{session}"), visualizer=None,
                                 delete_on_close=False, tags={"user": user}, **given)

    def closed(conversation: Any, result: Any) -> Any:
        conversation.close()
        return result
    return Agent.from_native("openhands", made, ended=closed)


def crashed(place: Path) -> None:
    """The first worker, a process of its own, which dies mid-run."""
    died = subprocess.run([sys.executable, str(Path(__file__)), str(place)],
                          env={**os.environ, "CRASH": "1", "PYTHONPATH": os.pathsep.join([*map(str, CODE), str(HERE)])},
                          capture_output=True, text=True, timeout=120)
    assert died.returncode == 3, died.stderr


@pytest.fixture
def looked_up(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "looked_up.txt"
    monkeypatch.setenv("LOOKED_UP", str(path))
    return path


def test_a_run_cut_short_goes_on_from_its_last_saved_step_on_another_worker(tmp_path, looked_up):
    crashed(tmp_path)
    assert looked_up.read_text() == "O-1\n"
    with durable(tmp_path) as agent:
        assert agent.session("C-1", "s-1").state().status == "cut_short"  # read on the other worker
        went_on = agent.session("C-1", "s-1").recover()
        assert agent.session("C-1", "s-1").state() == SessionState("idle", answer=ANSWER)
    assert (went_on.status, went_on.answer) == ("answered", ANSWER), went_on
    assert looked_up.read_text() == "O-1\n"  # the order's lookup was saved: not made again
    with pytest.raises(LookupError):  # nothing cut short any more
        durable(tmp_path).session("C-1", "s-1").recover()


def test_with_no_run_cut_short_there_is_nothing_to_recover(tmp_path, looked_up):
    session = durable(tmp_path).session("C-1", "s-2")
    with pytest.raises(LookupError):
        session.recover()
    assert session.run(ASKED).answer == ANSWER
    with pytest.raises(LookupError):
        session.recover()


def test_a_recovery_streamed_gives_its_result_alone(tmp_path, looked_up):
    """As today's: OpenHands' invoker doesn't stream a recovery (no `recover_stream`): a Stream with no pieces, its
    result."""
    crashed(tmp_path)
    with durable(tmp_path) as agent:
        stream = agent.session("C-1", "s-1").stream_recover()
        pieces = list(stream.pieces())
    assert pieces == [] and (stream.result.status, stream.result.answer) == ("answered", ANSWER), stream.result
    assert looked_up.read_text() == "O-1\n"


if __name__ == "__main__":  # the first worker
    durable(Path(sys.argv[1])).session("C-1", "s-1").run(ASKED)
