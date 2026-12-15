"""Tests for running blocking work under a limiter."""

import asyncio
import threading
from collections.abc import Callable

import anyio
import pytest

from app.concurrency import run_to_completion_in_thread


class Blocker:
    """Blocking work that finishes only when released."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = False

    def __call__(self) -> None:
        self.started.set()
        self.release.wait(timeout=5)
        self.finished = True


async def wait_for_start(blocker: Blocker) -> None:
    assert await asyncio.to_thread(blocker.started.wait, 5)


@pytest.mark.parametrize("cancellations", [1, 3])
def test_task_cancellation_is_delivered_after_the_thread_finishes(
    cancellations: int,
) -> None:
    async def scenario() -> None:
        limiter = anyio.CapacityLimiter(1)
        blocker = Blocker()
        task = asyncio.create_task(run_to_completion_in_thread(blocker, limiter))
        await wait_for_start(blocker)

        for _ in range(cancellations):
            task.cancel()
            await asyncio.sleep(0.05)
        assert not task.done()
        assert limiter.borrowed_tokens == 1

        blocker.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert blocker.finished
        assert limiter.borrowed_tokens == 0

    asyncio.run(scenario())


def test_cancel_scope_is_delivered_after_the_thread_finishes() -> None:
    async def scenario() -> None:
        blocker = Blocker()
        finished_at_exit: list[bool] = []

        async def run() -> None:
            try:
                await run_to_completion_in_thread(blocker, anyio.CapacityLimiter(1))
            finally:
                finished_at_exit.append(blocker.finished)

        async with anyio.create_task_group() as group:
            group.start_soon(run)
            await wait_for_start(blocker)
            group.cancel_scope.cancel()
            threading.Timer(0.1, blocker.release.set).start()

        assert finished_at_exit == [True]

    asyncio.run(scenario())


def test_work_cancelled_while_queued_never_starts() -> None:
    async def scenario() -> None:
        limiter = anyio.CapacityLimiter(1)
        first, queued = Blocker(), Blocker()
        running = asyncio.create_task(run_to_completion_in_thread(first, limiter))
        await wait_for_start(first)
        waiting = asyncio.create_task(run_to_completion_in_thread(queued, limiter))
        await asyncio.sleep(0.05)

        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        first.release.set()
        await running

        assert not queued.started.is_set()

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", [False, True])
def test_errors_from_the_thread(cancel: bool) -> None:
    release = threading.Event()

    def fail() -> None:
        release.wait(timeout=5)
        raise ValueError("boom")

    async def scenario(run: Callable[[], None]) -> None:
        task = asyncio.create_task(
            run_to_completion_in_thread(run, anyio.CapacityLimiter(1))
        )
        await asyncio.sleep(0.05)
        if cancel:
            task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError if cancel else ValueError):
            await task

    asyncio.run(scenario(fail))


def test_result_of_the_function_is_returned() -> None:
    async def run() -> str:
        return await run_to_completion_in_thread(
            lambda: "value", anyio.CapacityLimiter(1)
        )

    assert asyncio.run(run()) == "value"
