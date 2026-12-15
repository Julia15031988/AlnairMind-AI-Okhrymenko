"""Running blocking work without blocking the event loop."""

import asyncio
import contextlib
from collections.abc import Callable

import anyio


async def run_to_completion_in_thread[T](
    function: Callable[[], T], limiter: anyio.CapacityLimiter
) -> T:
    """Run ``function`` in a worker thread, at most ``limiter`` at a time.

    A request cancelled while queued never starts the work. Once the thread has
    started it cannot be stopped, so cancellation is delivered only after it has
    finished. Until then the limiter slot stays taken and the caller's resources,
    such as the uploaded file, stay open.

    ``anyio.to_thread`` alone guarantees this for AnyIO cancel scopes, but not
    for a plain ``asyncio`` ``task.cancel()``.
    """
    async with limiter:
        work = asyncio.ensure_future(anyio.to_thread.run_sync(function))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # The scope stops AnyIO from cancelling again on every iteration.
            with anyio.CancelScope(shield=True):
                while not work.done():
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait({work})
            # The outcome no longer matters, but must be marked as retrieved.
            work.exception()
            raise
