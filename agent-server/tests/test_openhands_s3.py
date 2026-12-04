"""OpenHands' conversations in an S3, by the platform's S3FileStore (src/openhands_s3.py): it does what OpenHands' own
LocalFileStore does, call for call (written, read, listed, deleted, a path out of its root refused); its lock is one
holder's at a time across stores (as across machines), waited for no longer than asked, renewed while it's held, and
taken over once a holder gone leaves it unrenewed; and the sample agent served with its conversations there, kept
under its part of the store alone, a conversation going on across a restart of the server's process. On a SeaweedFS
of the tests' own (compose.yaml's `objects-tests`: docker compose run --rm openhands-s3). Scripted models: no network
but the S3's."""
from __future__ import annotations

import threading
import time

import boto3
import httpx
import pytest
from openhands.sdk.io.local import LocalFileStore

import platforms
import served_scripted
from local_platform import issuer
from openhands_s3 import S3FileStore
from s3_part import keys, part
from served_process import running

pytestmark = pytest.mark.s3


@pytest.fixture
def store():
    """A store of the test's own: a prefix of the bucket, emptied as the test ends."""
    with part() as uri:
        yield uri


def s3_store(uri: str, **given) -> S3FileStore:
    bucket, prefix = platforms.Store(uri).s3
    return S3FileStore(bucket, f"{prefix}/conversation", **given)


def calls(files) -> list:
    """What a store answers to one sequence of calls, as a conversation's state and events use it."""
    def tried(call):
        try:
            said = call()
        except (FileNotFoundError, ValueError) as wrong:
            return type(wrong).__name__
        return sorted(said) if isinstance(said, list) else said
    files.write("base_state.json", "{}")
    files.write("events/event-00000-a.json", "first")
    files.write("events/event-00001-b.json", b"second")
    said = [tried(lambda: files.read("base_state.json")), tried(lambda: files.read("events/event-00001-b.json")),
            tried(lambda: files.read("missing.json")), tried(lambda: files.read("../out.json")),
            tried(lambda: files.list("")), tried(lambda: files.list("events")),
            tried(lambda: files.list("events/event-00000-a.json")), tried(lambda: files.list("missing")),
            tried(lambda: files.exists("")), tried(lambda: files.exists("events")),
            tried(lambda: files.exists("events/event-00000-a.json")), tried(lambda: files.exists("missing"))]
    files.write("events/event-00000-a.json", "first, again")
    said.append(tried(lambda: files.read("events/event-00000-a.json")))
    files.delete("events/event-00000-a.json")
    said.append(tried(lambda: files.list("events")))
    files.delete("events")
    said += [tried(lambda: files.exists("events")), tried(lambda: files.list(""))]
    return said


def test_it_answers_each_call_as_openhands_own_folder_store_does(store, tmp_path):
    assert calls(s3_store(store)) == calls(LocalFileStore(str(tmp_path / "conversation")))


def test_its_lock_is_one_holders_at_a_time_across_stores_and_waited_for_no_longer_than_asked(store):
    first, second = s3_store(store), s3_store(store)  # as on two machines
    held, let_go = threading.Event(), threading.Event()

    def holding():
        with first.lock("events/.lock"):
            held.set()
            let_go.wait(10)
    thread = threading.Thread(target=holding)
    thread.start()
    assert held.wait(10)
    began = time.monotonic()
    with pytest.raises(TimeoutError), second.lock("events/.lock", timeout=0.5):
        pass
    assert 0.5 <= time.monotonic() - began < 3
    let_go.set()
    thread.join(10)
    with second.lock("events/.lock", timeout=5):  # let go: had at once
        assert keys(store)  # the lock's object, while it's held
    assert keys(store) == []  # let go: gone


def test_a_lock_held_past_its_lease_is_renewed_and_one_left_by_a_holder_gone_is_taken_over(store):
    first, second = s3_store(store, lease_s=1), s3_store(store, lease_s=1)
    with first.lock("events/.lock"):
        with pytest.raises(TimeoutError), second.lock("events/.lock", timeout=3):  # 3 leases: renewed meanwhile
            pass
    bucket, prefix = platforms.Store(store).s3
    boto3.client("s3").put_object(Bucket=bucket, Key=f"{prefix}/conversation/events/.lock", Body=b"a holder gone")
    began = time.monotonic()
    with second.lock("events/.lock", timeout=10):  # unrenewed past its lease, by the S3's clock: taken over
        pass
    assert time.monotonic() - began < 10


def test_the_sample_agent_keeps_its_conversation_in_its_part_and_goes_on_after_a_restart(tmp_path, store):
    with running("openhands", "served_scripted:openhands", tmp_path, store=store) as address:
        first = httpx.post(address, headers=issuer().bearer(), json={"session_id": "s-1", "message":
                                                                     served_scripted.ASKED}, timeout=60).json()
        assert first["answer"] == served_scripted.ANSWER, first
    _, prefix = platforms.Store(store).s3
    kept = keys(store)
    assert any(key.endswith("base_state.json") for key in kept), kept
    assert all(key.startswith(f"{prefix}/shop/") for key in kept), kept  # its part alone
    with running("openhands", "served_scripted:openhands", tmp_path, store=store) as address:  # a new process
        again = httpx.post(address, headers=issuer().bearer(), json={"session_id": "s-1", "message":
                                                                     served_scripted.AGAIN}, timeout=60).json()
        state = httpx.post(address, headers=issuer().bearer(), json={"session_id": "s-1", "state": True},
                           timeout=60).json()
    assert again["answer"] == served_scripted.LEFT, again
    assert (state["state"], state["answer"]) == ("idle", served_scripted.LEFT), state  # read from the S3
