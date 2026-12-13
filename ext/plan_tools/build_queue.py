"""The build queue: one build lock per event loop, BUILD_QUEUE_MAX callers waiting, off_loop."""

from __future__ import annotations

import asyncio
import weakref
from typing import Any, Callable


# Security review B-1 (1.2.0): the planner is pure CPU, and plan_assess and plan_preview run on the server's
# event loop (mcp2_compat.server_loop), so a build held every other request (/healthz, the sign-in pages, the
# other tools' deadlines): one legal preview, 20 edits of a three-sport plan 400 days out, held the loop for
# about 25 s. Every build now runs in a worker thread (asyncio.to_thread: the caller's contextvars go along),
# one at a time per event loop, and a preview with edits builds no what-if variants: each variant is the whole
# plan built again with every edit applied and checked again (up to 2 + 3 x 2 of them, twice when an edit was
# refused), about 85% of the work.
#
# Review 4 L3: the queue had no bound, so a burst of calls (a client retrying a slow preview) stacked builds
# behind the lock for minutes, each holding its request and its Garmin snapshot. One build runs and at most
# BUILD_QUEUE_MAX calls wait for it; the next call gets TEXT_BUSY at once and builds nothing. "At once" means
# before its Garmin reads too: each tool asks build_queue_full() before it fetches its snapshot (an overflow
# call made every Garmin read first, then got TEXT_BUSY), and off_loop's own check stays the gate for a call
# that passed while the queue was still short.
BUILD_QUEUE_MAX = 4
TEXT_BUSY = "Error: plan builder busy (other plan calls are queued); try again in a minute."


class Busy(Exception):
    """off_loop: BUILD_QUEUE_MAX calls already wait for the build lock (review 4 L3); answer TEXT_BUSY."""

    __module__ = "plan_tools"  # log lines name it module.Class (log_privacy): the same in every file of the package


class _BuildQueue:
    """One event loop's build lock and the number of calls waiting for it."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.waiting = 0


_BUILD_QUEUES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _BuildQueue]" = weakref.WeakKeyDictionary()
WHAT_IF_SKIPPED = {
    "id": "what_if_skipped",
    "dates": [],
    "detail": "the what-if variants are left out of a plan with edits (overrides, the stored version's included): "
    "each would build the whole plan again with every edit; a preview without edits answers them",
}


def build_queue_full() -> bool:
    """True when BUILD_QUEUE_MAX calls already wait for this event loop's build lock: the call would get Busy
    from off_loop, so it answers TEXT_BUSY before any Garmin or store read. Reserves nothing (review 4 L3)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    queue = _BUILD_QUEUES.get(loop)
    return queue is not None and queue.waiting >= BUILD_QUEUE_MAX


async def off_loop(fn: Callable[..., Any], *args: Any) -> Any:
    """fn(*args) in a worker thread with the caller's context, one at a time on this event loop: a plan build
    never blocks the loop (B-1), and parallel calls queue instead of piling up threads.

    The lock is held until the worker thread ends, not until the caller stops waiting: a thread cannot be
    cancelled, so a caller cancelled mid-build (a dropped client) leaves its build running, and releasing the
    lock then let the next call start a second build beside it (security review N-6/R-3). The worker is shielded
    from the caller's cancellation and its done-callback releases the lock.

    Raises Busy, before waiting or building anything, when BUILD_QUEUE_MAX calls already wait (review 4 L3)."""
    loop = asyncio.get_running_loop()
    queue = _BUILD_QUEUES.get(loop)
    if queue is None:
        queue = _BUILD_QUEUES[loop] = _BuildQueue()
    if queue.waiting >= BUILD_QUEUE_MAX:
        raise Busy()
    lock = queue.lock
    queue.waiting += 1
    try:
        await lock.acquire()  # a waiter cancelled here leaves the queue (asyncio.Lock) and the count
    finally:
        queue.waiting -= 1
    try:
        worker = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    except BaseException:
        lock.release()
        raise

    def finished(done: "asyncio.Future[Any]") -> None:
        lock.release()
        if not done.cancelled():
            done.exception()  # retrieved: a cancelled caller's failed build logs no "never retrieved" error

    worker.add_done_callback(finished)
    return await asyncio.shield(worker)
