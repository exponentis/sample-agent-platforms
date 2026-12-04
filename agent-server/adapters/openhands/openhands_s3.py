"""OpenHands' FileStore on S3: the SDK's own interface for keeping a conversation (its state, and its events one by
one) somewhere but the machine's disk, implemented for a place it ships no store for (its own are a folder and
memory), as v2's PostgresFileStore is for Postgres. A store of the platform's, for OpenHands' interface: nothing of
the invoke DSL.

- S3FileStore(bucket, root): one conversation's files, under `root` (`<prefix>/<its id>`), in `bucket`, by AWS's own
  settings (its endpoint, region and keys: AWS's S3, or the platform's on this machine). What the interface asks,
  as a folder's (io/local.py): `write`, `read`, `list` (a file, itself; a folder, what's in it, a folder's name
  ending in `/`), `delete` (a file, or a folder and all in it), `exists`; and `lock(path, timeout)`, which its event
  log holds as it appends.
- The lock: an object of its own (the path's), made only if there's none (`If-None-Match: *`), so one holder at a
  time on any machine; renewed while it's held (every LEASE_S / 3, `If-Match` its last); let go by a delete only if
  it's still the holder's (`If-Match`). A holder gone with no word (its machine dead) leaves it: taken over once it's
  gone unrenewed for LEASE_S, as the S3 sees it (its `Date` against the object's `LastModified`: the S3's own clock,
  not the machines'), again by `If-Match`, so of two that find it stale, one takes it. Waited for no longer than
  `timeout`, else TimeoutError, as the interface says.
- No file system path (`get_absolute_path`): nothing of OpenHands' asks for one, with a store given.
"""
from __future__ import annotations

import logging
import posixpath
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

import boto3
from botocore.exceptions import ClientError
from openhands.sdk.io.base import FileStore

LEASE_S = 30.0  # a lock not renewed for this long is its holder's no longer: taken over
POLL_S = 0.1  # between tries for a lock held
TAKEN = ("PreconditionFailed", "ConditionalRequestConflict", "412", "409")  # another wrote it meanwhile
MISSING = ("NoSuchKey", "404", "NotFound")
log = logging.getLogger(__name__)


class S3FileStore(FileStore):
    def __init__(self, bucket: str, root: str, client: Any = None, lease_s: float = LEASE_S) -> None:
        self.bucket, self.root, self.lease_s = bucket, root.strip("/"), lease_s
        self.client = client or boto3.client("s3")
        self._local = threading.Lock()
        self._holding: dict[str, threading.Lock] = {}  # this process's holders of a path's lock, one at a time

    def _key(self, path: str) -> str:
        """`path` as it's kept: under the root, normalised; one reaching out of it refused, as a folder's is."""
        kept = posixpath.normpath(path.replace("\\", "/").lstrip("/") or ".")
        if kept == ".." or kept.startswith("../"):
            raise ValueError(f"path escapes filestore root: {path}")
        return self.root if kept == "." else f"{self.root}/{kept}"

    def _under(self, key: str) -> Iterator[dict[str, Any]]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=f"{key}/"):
            yield from page.get("Contents", [])

    def write(self, path: str, contents: str | bytes) -> None:
        body = contents.encode("utf-8") if isinstance(contents, str) else contents
        self.client.put_object(Bucket=self.bucket, Key=self._key(path), Body=body)

    def read(self, path: str) -> str:
        try:
            found = self.client.get_object(Bucket=self.bucket, Key=self._key(path))
        except ClientError as wrong:
            if wrong.response["Error"]["Code"] in MISSING:
                raise FileNotFoundError(path) from None
            raise
        return found["Body"].read().decode("utf-8")

    def _is_file(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as wrong:
            if wrong.response["Error"]["Code"] in MISSING:
                return False
            raise

    def list(self, path: str) -> list[str]:
        """A file, itself; a folder, what's in it (a folder's name ending in `/`), each joined to `path`."""
        key = self._key(path)
        if key != self.root and self._is_file(key):
            return [path]
        inside: dict[str, bool] = {}  # each name in the folder: whether it's a folder
        for one in self._under(key):
            name, _, rest = one["Key"][len(key) + 1:].partition("/")
            inside[name] = inside.get(name, False) or bool(rest)
        return [posixpath.join(path, name) + ("/" if folder else "") for name, folder in sorted(inside.items())]

    def delete(self, path: str) -> None:
        key = self._key(path)
        for one in [*self._under(key), {"Key": key}]:
            self.client.delete_object(Bucket=self.bucket, Key=one["Key"])

    def exists(self, path: str) -> bool:
        key = self._key(path)
        return key == self.root or self._is_file(key) or next(self._under(key), None) is not None

    def get_absolute_path(self, path: str) -> str:
        raise NotImplementedError(f"{path}: kept in S3, on no file system")

    def _put(self, key: str, holder: str, **only_if: str) -> str | None:
        """The lock's object written as `holder`'s, only if `only_if` holds: its ETag, or None if it didn't. Each
        write's body its own (a count of the holder's), so each its own ETag."""
        try:
            return self.client.put_object(Bucket=self.bucket, Key=key, Body=f"{holder} {time.monotonic_ns()}".encode(),
                                          **only_if)["ETag"]
        except ClientError as wrong:
            if wrong.response["Error"]["Code"] in TAKEN:
                return None
            raise

    def _stale(self, key: str) -> str | None:
        """The lock's ETag, if it's gone unrenewed for the lease (by the S3's own clock); else None."""
        try:
            found = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as wrong:
            if wrong.response["Error"]["Code"] in MISSING:
                return None  # let go meanwhile: made again on the next try
            raise
        now: datetime = parsedate_to_datetime(found["ResponseMetadata"]["HTTPHeaders"]["date"])
        return found["ETag"] if (now - found["LastModified"]).total_seconds() > self.lease_s else None

    @contextmanager
    def lock(self, path: str, timeout: float = 30.0) -> Iterator[None]:
        key, until, holder = self._key(path), time.monotonic() + timeout, uuid.uuid4().hex
        with self._local:
            here = self._holding.setdefault(key, threading.Lock())
        if not here.acquire(timeout=max(timeout, 0)):
            raise TimeoutError(f"Lock acquisition timed out: {path}")
        try:
            while (etag := self._put(key, holder, IfNoneMatch="*")) is None:
                stale = self._stale(key)
                if stale and (etag := self._put(key, holder, IfMatch=stale)):
                    log.warning("the lock %s/%s taken over: its holder renewed it no more", self.bucket, key)
                    break
                if time.monotonic() >= until:
                    raise TimeoutError(f"Lock acquisition timed out: {path}")
                time.sleep(POLL_S)
            held = {"etag": etag}
            done = threading.Event()
            renewing = threading.Thread(target=self._renewed, args=(key, holder, held, done), daemon=True)
            renewing.start()
            try:
                yield
            finally:
                done.set()
                renewing.join()
                if held["etag"]:
                    try:
                        self.client.delete_object(Bucket=self.bucket, Key=key, IfMatch=held["etag"])
                    except ClientError as wrong:
                        if wrong.response["Error"]["Code"] not in (*TAKEN, *MISSING):
                            raise
        finally:
            here.release()

    def _renewed(self, key: str, holder: str, held: dict[str, str | None], done: threading.Event) -> None:
        """The lock renewed while it's held; lost (another took it over), said and no longer renewed."""
        while not done.wait(self.lease_s / 3):
            try:
                held["etag"] = self._put(key, holder, IfMatch=held["etag"])
            except ClientError:  # the S3 unreached: tried again, the lease not over yet
                log.exception("the lock %s/%s not renewed", self.bucket, key)
                continue
            if held["etag"] is None:
                log.error("the lock %s/%s lost: another took it over as it went unrenewed", self.bucket, key)
                return
