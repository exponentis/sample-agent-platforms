"""Strands' sessions in an S3 (its own S3SessionManager), the platform's sessions store an S3's: the sample agent
served, its conversation kept under its part of the store (<store>/shop) and nowhere else, read back by an agent
made anew (as after a restart), and gone with its session's delete; and as a process of its own, over HTTP, a
conversation going on across a restart of it. On a SeaweedFS of the tests' own (compose.yaml's `objects-tests`:
docker compose run --rm strands-s3), its endpoint and keys AWS's own settings. Scripted models: no network but the
S3's."""
from __future__ import annotations

import httpx
import pytest
from starlette.testclient import TestClient

import main
import platforms
import served_scripted
from local_platform import issuer, placed, platform
from s3_part import keys, part
from served_process import running
from strands_agent import kept_as

pytestmark = pytest.mark.s3


@pytest.fixture
def store():
    """A store of the test's own: a prefix of the bucket, emptied as the test ends."""
    with part() as uri:
        yield uri


@pytest.fixture
def shop(tmp_path, monkeypatch, store):
    """The sample agent as the entry point makes it, on a platform whose sessions store is `store`."""
    for setting, value in placed(tmp_path, "strands", "served_scripted:strands", sessions=store).items():
        monkeypatch.setenv(setting, value)
    served_scripted._strands.cache_clear()  # its sessions in this test's store
    yield main.agent(platforms.here())
    served_scripted._strands.cache_clear()


def said_by_ann(session: str) -> list[str]:
    kept = served_scripted.strands("ann", session).messages  # the session's Agent, made anew from the S3
    return [block["text"] for message in kept if message["role"] == "user" for block in message["content"]
            if "text" in block]


def test_a_conversation_is_kept_in_its_part_of_the_s3_read_back_anew_and_gone_with_its_delete(shop, store):
    with TestClient(main.served(shop, platform()), headers=issuer().bearer()) as served:
        first = served.post("/", json={"session_id": "s-1", "message": served_scripted.ASKED}).json()
        again = served.post("/", json={"session_id": "s-1", "message": served_scripted.AGAIN}).json()
        assert (first["answer"], again["answer"]) == (served_scripted.ANSWER, served_scripted.LEFT), (first, again)
        kept = keys(store)
        _, prefix = platforms.Store(store).s3
        assert kept and all(key.startswith(f"{prefix}/shop/session_{kept_as('ann', 's-1')}/") for key in kept), kept
        served_scripted._strands.cache_clear()  # as after a restart: nothing of it in memory
        assert said_by_ann("s-1") == [served_scripted.ASKED, served_scripted.AGAIN]
        assert served.post("/", json={"session_id": "s-1", "delete": True}).json() == {"deleted": True}
    assert keys(store) == []  # Strands' own delete_session, on the S3


def test_as_a_process_of_its_own_a_conversation_goes_on_across_a_restart(tmp_path, store):
    with running("strands", "served_scripted:strands", tmp_path, store=store) as address:
        first = httpx.post(address, headers=issuer().bearer(), json={"session_id": "s-1", "message":
                                                                     served_scripted.ASKED}, timeout=60).json()
        assert first["answer"] == served_scripted.ANSWER, first
    with running("strands", "served_scripted:strands", tmp_path, store=store) as address:  # a new process
        state = httpx.post(address, headers=issuer().bearer(), json={"session_id": "s-1", "state": True},
                           timeout=60).json()
    assert (state["state"], state["answer"]) == ("idle", served_scripted.ANSWER), state  # read from the S3
