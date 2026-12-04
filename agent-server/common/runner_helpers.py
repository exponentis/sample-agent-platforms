"""The runners' helpers: what a framework's runner (its invoker) uses, never its caller. Today's (agent_dsl's
engines/streams.py), unchanged.

- drained, fed, waited: an async framework's stream or call, from sync code, on a loop of the runner's (Background);
- Stops: the runs in progress, each by its cancel signal; ended: a run's end, waited for.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import queue
import threading
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from typing import Any, TypeVar

T = TypeVar("T")

_END = object()


def drained(stream: AsyncIterator[T], on: asyncio.AbstractEventLoop | Background | None = None) -> Iterator[T]:
    """Each thing the async `stream` gives, as it gives it. The stream is read whole in one task (an engine keeps
    its bearings by the task it's in), and handed over piece by piece: on `on`, a running loop the engine's calls
    must stay on; by default on a loop of its own, in a thread of its own, with the caller's context. What the
    stream raises is raised here. A reader that stops early leaves the run to finish."""
    pieces: queue.Queue[tuple[Any, BaseException | None]] = queue.Queue()

    async def read() -> None:
        try:
            async for piece in stream:
                pieces.put((piece, None))
        except BaseException as failed:  # noqa: BLE001  # raised where it's read
            pieces.put((None, failed))
        finally:
            pieces.put((_END, None))

    if isinstance(on, Background):
        on.start(read())
    elif on is not None:
        asyncio.run_coroutine_threadsafe(read(), on)
    else:
        context = contextvars.copy_context()
        threading.Thread(target=lambda: context.run(asyncio.run, read()), name="agent_dsl.stream",
                         daemon=True).start()
    while True:
        piece, failed = pieces.get()
        if failed is not None:
            raise failed
        if piece is _END:
            return
        yield piece


def fed(work: Callable[[Callable[[Any], None]], T]) -> Iterator[Any]:
    """What an engine's callback is given while `work` runs, as it's given, then what `work` returns. `work` is
    handed the callback to give the engine; it runs in a thread of its own, with the caller's context. What it
    raises is raised here. A reader that stops early leaves the run to finish."""
    pieces: queue.Queue[tuple[Any, BaseException | None]] = queue.Queue()

    def run() -> None:
        try:
            pieces.put((work(lambda piece: pieces.put((piece, None))), None))
        except BaseException as failed:  # noqa: BLE001  # raised where it's read
            pieces.put((None, failed))
        finally:
            pieces.put((_END, None))

    context = contextvars.copy_context()
    threading.Thread(target=lambda: context.run(run), name="agent_dsl.fed", daemon=True).start()
    while True:
        piece, failed = pieces.get()
        if failed is not None:
            raise failed
        if piece is _END:
            return
        yield piece


class Background:
    """An event loop of its own, in a daemon thread, started at the first call: for an engine's async calls from a
    plain function. One loop, kept: a connection (a provider's HTTP client, a pool) lives on the loop that opened it.
    The work runs with the caller's context."""

    def __init__(self, name: str):
        self.name, self._loop, self._made = name, None, threading.Lock()

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._made:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=self._loop.run_forever, name=self.name, daemon=True).start()
            return self._loop

    def start(self, work: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
        """`work`, started on the loop with the caller's context: its result, to come."""
        loop, context, done = self.loop(), contextvars.copy_context(), concurrent.futures.Future()

        def ended(task: asyncio.Task) -> None:
            if task.cancelled():
                done.cancel()
            elif task.exception() is not None:
                done.set_exception(task.exception())
            else:
                done.set_result(task.result())

        loop.call_soon_threadsafe(lambda: loop.create_task(work, context=context).add_done_callback(ended))
        return done

    def run(self, work: Coroutine[Any, Any, T]) -> T:
        """`work`'s result, awaited on the loop; what it raised, raised here."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop():  # a call made from the loop's own thread (a tool calling back) would wait on itself
            work.close()
            raise RuntimeError(f"a call on the loop {self.name} can't wait for another from inside it")
        return self.start(work).result()


def waited(work: Coroutine[Any, Any, T]) -> T:
    """`work`'s result. Where a loop already runs in this thread (the caller is async code: a web route), it's
    awaited on a loop of its own in a thread of its own, with the caller's context: asyncio.run would refuse."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(work)
    done: list[Any] = []
    context = contextvars.copy_context()

    def run() -> None:
        try:
            done.append((context.run(asyncio.run, work), None))
        except BaseException as failed:  # noqa: BLE001  # raised where it was asked for
            done.append((None, failed))

    thread = threading.Thread(target=run, name="agent_dsl.waited")
    thread.start()
    thread.join()
    result, failed = done[0]
    if failed is not None:
        raise failed
    return result


class Stops:
    """The runs in progress in this process, by session (any key), each with its framework's own way to stop it: a
    function of no arguments, safe to call from any thread. A run is in it while `running`; `stop` calls its
    function. A session takes one run at a time: a second's would take the first's place."""

    def __init__(self) -> None:
        self._stops: dict[Any, Callable[[], Any]] = {}
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def running(self, key: Any, stop: Callable[[], Any]) -> Iterator[None]:
        with self._lock:
            self._stops[key] = stop
        try:
            yield
        finally:
            with self._lock:
                if self._stops.get(key) is stop:
                    del self._stops[key]

    def running_now(self, key: Any) -> bool:
        """Whether a run of the session's is in progress here."""
        with self._lock:
            return key in self._stops

    def stop(self, key: Any) -> bool:
        """The session's run, asked to stop: False, if none is in progress here."""
        with self._lock:
            stop = self._stops.get(key)
        if stop is None:
            return False
        stop()
        return True


def ended(pieces: Iterator[Any]) -> Any:
    """What `pieces` ends with: a run's Result."""
    last = None
    for last in pieces:  # noqa: B007
        pass
    return last
