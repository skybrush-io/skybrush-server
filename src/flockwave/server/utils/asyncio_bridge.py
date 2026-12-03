"""Bridge that runs an ``asyncio`` event loop in a worker thread and lets Trio
tasks run coroutines on it.

Use it to work with libraries that support ``asyncio`` only. ``trio-asyncio``
is not an option because it does not support Python 3.14 or later.
"""

# Guideline: we are importing `trio` and `asyncio` directly to make it clear which
# API comes from where. Otherwise it's hard to understand what's going on, especially
# because some class names like Event are present in both libraries.

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import ParamSpec, TypeVar

import trio

__all__ = ("AsyncioLoopThread", "open_asyncio_loop_thread")

P = ParamSpec("P")
T = TypeVar("T")


class AsyncioLoopThread:
    """An ``asyncio`` event loop running in a dedicated worker thread.

    Use `open_asyncio_loop_thread()` to create an instance. Call `run()` from
    a Trio task to execute a coroutine function on the loop and wait for its
    result.
    """

    _loop: asyncio.AbstractEventLoop | None = None
    """The event loop running in the worker thread; ``None`` if the loop is
    not running.
    """

    _stop_event: asyncio.Event | None = None
    """Event that tells the worker thread to shut down the loop."""

    _stopping: bool = False
    """Whether a shutdown has been requested. Calls to `run()` are rejected
    after this flag is set.
    """

    async def run(
        self, fn: Callable[P, Awaitable[T]], *args: P.args, **kwds: P.kwargs
    ) -> T:
        """Runs the given coroutine function on the ``asyncio`` event loop and
        returns its result.

        Cancelling the calling Trio task cancels the ``asyncio`` task as well.
        This method returns only after the ``asyncio`` task has finished,
        including any cleanup that it performs while being cancelled.

        Raises:
            RuntimeError: if the event loop is not running, or if it was shut
                down while the coroutine was still running
        """
        loop = self._loop
        if loop is None or self._stopping:
            raise RuntimeError("asyncio event loop is not running")

        token = trio.lowlevel.current_trio_token()
        done = trio.Event()
        task: asyncio.Task[T] | None = None
        finished_task: asyncio.Task[T] | None = None

        async def invoke() -> T:
            # Wrapping the call turns synchronous exceptions from fn() into
            # task exceptions.
            return await fn(*args, **kwds)

        def on_task_done(t: asyncio.Task[T]) -> None:
            # Runs in the Trio thread
            nonlocal finished_task
            finished_task = t
            done.set()

        def start_task() -> None:
            # Runs in the asyncio thread
            nonlocal task
            task = asyncio.get_running_loop().create_task(invoke())
            task.add_done_callback(lambda t: token.run_sync_soon(on_task_done, t))

        def cancel_task() -> None:
            # Runs in the asyncio thread. call_soon_threadsafe() preserves
            # ordering, which guarantees that start_task() has already run.
            if task is not None:
                task.cancel()

        loop.call_soon_threadsafe(start_task)

        try:
            await done.wait()
        except trio.Cancelled:
            try:
                loop.call_soon_threadsafe(cancel_task)
            except RuntimeError:
                # Loop already closed. The task has finished and on_task_done()
                # is already scheduled in the Trio thread.
                pass
            with trio.CancelScope(shield=True):
                await done.wait()
            raise

        assert finished_task is not None
        if finished_task.cancelled():
            raise RuntimeError("asyncio task was cancelled during loop shutdown")
        return finished_task.result()

    async def _serve(
        self, *, task_status: trio.TaskStatus[None] = trio.TASK_STATUS_IGNORED
    ) -> None:
        """Runs the event loop in a worker thread until `_request_stop()` is
        called.
        """
        await trio.to_thread.run_sync(
            asyncio.run,
            self._main(task_status),
            limiter=trio.CapacityLimiter(1),
        )

    async def _main(self, task_status: trio.TaskStatus[None]) -> None:
        # Runs in the asyncio thread
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        try:
            trio.from_thread.run_sync(task_status.started)
            await self._stop_event.wait()
        finally:
            self._loop = None

    def _request_stop(self) -> None:
        """Asks the worker thread to stop the event loop.

        Pending ``asyncio`` tasks are cancelled by `asyncio.run()` when the
        loop shuts down.
        """
        self._stopping = True
        loop, stop_event = self._loop, self._stop_event
        if loop is not None and stop_event is not None:
            try:
                loop.call_soon_threadsafe(stop_event.set)
            except RuntimeError:
                # Loop already closed
                pass


@asynccontextmanager
async def open_asyncio_loop_thread() -> AsyncGenerator[AsyncioLoopThread]:
    """Async context manager that starts an ``asyncio`` event loop in a worker
    thread and stops it when the context is exited.

    Exiting the context cancels all ``asyncio`` tasks that are still running
    and waits for the worker thread to finish.
    """
    bridge = AsyncioLoopThread()
    async with trio.open_nursery() as nursery:
        await nursery.start(bridge._serve)
        try:
            yield bridge
        finally:
            bridge._request_stop()
