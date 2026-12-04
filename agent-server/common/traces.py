"""The run's trace context: its person and session, for the spans that start while it runs (whoever exports
traces reads RUN). Today's (agent_dsl's traces.py run context), unchanged.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

RUN: ContextVar[tuple[str, str] | None] = ContextVar("agent_dsl_run", default=None)  # (user, session)


@contextmanager
def running(user: str, session_id: str) -> Iterator[None]:
    """The run's person and session, for whatever spans start while it runs."""
    token = RUN.set((user, session_id))
    try:
        yield
    finally:
        RUN.reset(token)
