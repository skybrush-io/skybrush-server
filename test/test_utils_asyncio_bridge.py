import asyncio
import threading

import pytest
import trio

from flockwave.server.utils.asyncio_bridge import open_asyncio_loop_thread


@pytest.mark.trio
async def test_returns_result_from_asyncio_thread():
    async def work(x: int) -> tuple[int, str]:
        await asyncio.sleep(0.01)
        return x * 2, threading.current_thread().name

    async with open_asyncio_loop_thread() as bridge:
        value, thread_name = await bridge.run(work, 21)

    assert value == 42
    assert thread_name != threading.current_thread().name


@pytest.mark.trio
async def test_propagates_exceptions():
    async def fail() -> None:
        await asyncio.sleep(0)
        raise ValueError("boom")

    def fail_synchronously():
        raise KeyError("sync")

    async with open_asyncio_loop_thread() as bridge:
        with pytest.raises(ValueError, match="boom"):
            await bridge.run(fail)
        with pytest.raises(KeyError, match="sync"):
            await bridge.run(fail_synchronously)  # type: ignore[arg-type]


@pytest.mark.trio
async def test_cancellation_waits_for_asyncio_cleanup():
    events: list[str] = []

    async def slow() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            events.append("cancelled")
            await asyncio.sleep(0.05)
            events.append("cleaned up")
            raise

    async with open_asyncio_loop_thread() as bridge:
        with trio.move_on_after(0.05) as scope:
            await bridge.run(slow)
        assert scope.cancelled_caught
        assert events == ["cancelled", "cleaned up"]

        # The loop is still usable after a cancelled call
        assert await bridge.run(asyncio.sleep, 0, "ok") == "ok"


@pytest.mark.trio
async def test_exit_while_call_is_pending():
    started = trio.Event()
    errors: list[BaseException] = []

    async def forever() -> None:
        await asyncio.sleep(10)

    async def caller(bridge) -> None:
        started.set()
        try:
            await bridge.run(forever)
        except RuntimeError as ex:
            errors.append(ex)

    with trio.fail_after(2):
        async with trio.open_nursery() as nursery:
            async with open_asyncio_loop_thread() as bridge:
                nursery.start_soon(caller, bridge)
                await started.wait()
                await trio.sleep(0.05)

    assert len(errors) == 1
    assert "shutdown" in str(errors[0])


@pytest.mark.trio
async def test_run_after_exit_fails():
    async with open_asyncio_loop_thread() as bridge:
        pass

    with pytest.raises(RuntimeError, match="not running"):
        await bridge.run(asyncio.sleep, 0)
