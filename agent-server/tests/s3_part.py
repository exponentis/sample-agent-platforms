"""A part of the tests' S3 of a test's own (compose.yaml's `objects-tests`, its endpoint and keys AWS's own
settings): `part()`, a prefix of the bucket, its URI given and everything under it deleted as it ends; `keys(uri)`,
the objects under one."""
from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

import boto3
from botocore.exceptions import ClientError

import platforms

BUCKET = "sessions"


def keys(uri: str) -> list[str]:
    """The objects under an S3 URI's prefix."""
    bucket, prefix = platforms.Store(uri).s3
    pages = boto3.client("s3").get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=f"{prefix}/")
    return [one["Key"] for page in pages for one in page.get("Contents", [])]


@contextmanager
def part() -> Iterator[str]:
    s3 = boto3.client("s3")
    try:
        s3.create_bucket(Bucket=BUCKET)
    except ClientError as wrong:
        if wrong.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise
    uri = f"s3://{BUCKET}/tests-{uuid.uuid4().hex[:8]}"
    try:
        yield uri
    finally:
        for key in keys(uri):
            s3.delete_object(Bucket=BUCKET, Key=key)
