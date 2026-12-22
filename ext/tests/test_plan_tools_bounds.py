"""Security review B-1 (1.2.0): plan_assess and plan_preview run on the server's event loop
(mcp2_compat.server_loop), and one legal preview (20 edits of a three-sport plan 400 days out) held that loop for
about 25 s. The planner now runs in a worker thread, one build at a time per loop, and a preview with edits
builds no what-if variants. On test_plan_tools' fake Garmin and MemoryPlanStore. Standard library only."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
import unittest
import unittest.mock

import garmin_paths
import plan_activate as pa
import plan_engine as pe
import plan_review_tools as prt
import plan_store as ps
import plan_tools as pt
import plan_tools.service
import plan_writes as pw
import test_plan_review_tools as tprt
import test_plan_tools as tpt
import test_plan_writes as tpw
import tool_errors


class Spy:
    """Wraps pe.build_plan and pe.assess: the thread each call ran in, every call, and the most threads inside them
    at once (a build calls build_plan again for its what-if variants, in the same thread)."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.threads: list = []
        self.calls = 0
        self.live: dict = {}
        self.most = 0
        self._lock = threading.Lock()
        for name in ("build_plan", "assess"):
            real = getattr(pe, name)
            patch = unittest.mock.patch.object(pe, name, self._wrap(real))
            patch.start()
            test.addCleanup(patch.stop)

    def _wrap(self, real):
        def spy(*args, **kwargs):
            me = threading.current_thread()
            with self._lock:
                self.threads.append(me)
                self.calls += 1
                self.live[me] = self.live.get(me, 0) + 1
                self.most = max(self.most, len(self.live))
            try:
                return real(*args, **kwargs)
            finally:
                with self._lock:
                    self.live[me] -= 1
                    if not self.live[me]:
                        del self.live[me]

        return spy


class OffTheLoop(tpt.Base):
    def setUp(self):
        super().setUp()
        self.spy = Spy(self)

    def _loop_thread_of(self, coro):
        box = {}

        async def main():
            box["thread"] = threading.current_thread()
            box["out"] = await coro

        asyncio.run(main())
        return box["thread"], box["out"]

    def test_preview_builds_in_a_worker_thread(self):
        loop_thread, out = self._loop_thread_of(self.svc.preview(**tpt.ARGS))
        self.assertTrue(json.loads(out)["invariants"]["ok"])
        self.assertTrue(self.spy.threads)
        self.assertNotIn(loop_thread, self.spy.threads)

    def test_assess_builds_in_a_worker_thread(self):
        loop_thread, out = self._loop_thread_of(self.svc.assess(**tpt.ARGS))
        self.assertEqual(json.loads(out)["kind"], "plan_assessment")
        self.assertTrue(self.spy.threads)
        self.assertNotIn(loop_thread, self.spy.threads)

    def test_the_loop_keeps_serving_during_a_build(self):
        # a slow build (0.6 s of blocking work in place of the planner's CPU) must not hold a ticker on the loop
        real = pe.build_plan
        threads = []

        def slow(*args, **kwargs):
            threads.append(threading.current_thread())
            time.sleep(0.6)
            return real(*args, **kwargs)

        gaps = []

        async def main():
            stop = False

            async def ticker():
                last = time.perf_counter()
                while not stop:
                    await asyncio.sleep(0.02)
                    now = time.perf_counter()
                    gaps.append(now - last)
                    last = now

            task = asyncio.create_task(ticker())
            with unittest.mock.patch.object(pe, "build_plan", slow):
                out = await self.svc.preview(**tpt.ARGS)
            stop = True
            await task
            return out

        self.assertTrue(json.loads(asyncio.run(main()))["invariants"]["ok"])
        self.assertNotIn(threading.current_thread(), threads)  # the cause; asyncio.run's loop is on this thread
        self.assertTrue(threads)
        self.assertLess(max(gaps), LOOSE_S, gaps)

    def test_a_cpu_bound_build_leaves_the_loop_free(self):
        # Review 4 L4: time.sleep above releases the GIL, so it says nothing of the planner's real work, pure
        # Python that holds it. A pure-Python stand-in of 0.5 s: in a worker thread the loop still gets the GIL
        # every switch interval (gaps of milliseconds); on the loop's thread (rc-1.2.0-final5) it waits 0.5 s+.
        real = pe.build_plan
        spun, threads = [], []

        def spin(*args, **kwargs):
            threads.append(threading.current_thread())
            if not spun:  # the first build only (its what-if variants call build_plan again)
                end = time.perf_counter() + 0.5
                n = 0
                while time.perf_counter() < end:
                    n += 1
                spun.append(n)
            return real(*args, **kwargs)

        with unittest.mock.patch.object(pe, "build_plan", spin):
            out, loop_thread, gap = ticking(lambda: self.svc.preview(**tpt.ARGS))
        self.assertTrue(json.loads(out)["invariants"]["ok"])
        self.assertTrue(spun)
        self.assertNotIn(loop_thread, threads)
        self.assertLess(gap, LOOSE_S)

    def test_parallel_previews_build_one_at_a_time(self):
        async def main():
            return await asyncio.gather(
                self.svc.preview(**tpt.ARGS), self.svc.preview(**tpt.ARGS), self.svc.assess(**tpt.ARGS)
            )

        outs = asyncio.run(main())
        self.assertTrue(all(json.loads(o)["kind"] in ("training_plan", "plan_assessment") for o in outs))
        self.assertEqual(self.spy.most, 1)


class CancelledCallKeepsTheQueue(unittest.TestCase):
    """N-6/R-3: a caller cancelled while its build runs must not let the next call build beside it: the worker
    thread cannot be cancelled, so off_loop holds its lock until the thread ends."""

    def test_a_cancelled_call_holds_the_lock_until_its_build_ends(self):
        started, release = threading.Event(), threading.Event()
        live: list = []
        most = [0]
        guard = threading.Lock()

        def work(tag):
            with guard:
                live.append(tag)
                most[0] = max(most[0], len(live))
            try:
                if tag == "first":
                    started.set()
                    release.wait(5)
                return tag
            finally:
                with guard:
                    live.remove(tag)

        async def main():
            first = asyncio.create_task(pt.off_loop(work, "first"))
            self.assertTrue(await asyncio.to_thread(started.wait, 5))
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            second = asyncio.create_task(pt.off_loop(work, "second"))
            await asyncio.sleep(0.2)
            waiting = not second.done()  # queued behind the first build's thread, which still runs
            release.set()
            return waiting, await second

        waiting, out = asyncio.run(main())
        self.assertTrue(waiting)
        self.assertEqual(out, "second")
        self.assertEqual(most[0], 1)

    def test_a_cancelled_call_whose_build_fails_still_frees_the_lock(self):
        started, release = threading.Event(), threading.Event()

        def boom():
            started.set()
            release.wait(5)
            raise pe.PlanError("synthetic")

        async def main():
            first = asyncio.create_task(pt.off_loop(boom))
            self.assertTrue(await asyncio.to_thread(started.wait, 5))
            first.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await first
            release.set()
            return await asyncio.wait_for(pt.off_loop(lambda: "next"), 5)

        self.assertEqual(asyncio.run(main()), "next")

    def test_a_failed_build_reaches_its_caller(self):
        def boom():
            raise pe.PlanError("synthetic")

        async def main():
            with self.assertRaises(pe.PlanError):
                await pt.off_loop(boom)
            return await pt.off_loop(lambda: "next")

        self.assertEqual(asyncio.run(main()), "next")


# The tests name the thread a call ran on, which is what matters; a clock alone fails on a busy CI runner (0.29 s of
# gap with nothing wrong), so it only catches a loop that hangs.
LOOSE_S = 2.0


def ticking(coro_fn, tick=0.01):
    """Run coro_fn() on a new event loop beside a ticker: (its answer, the loop's thread, the longest gap between
    two ticks beyond the tick itself, in seconds)."""
    box = {"gaps": [0.0]}

    async def main():
        box["thread"] = threading.current_thread()
        stop = []

        async def ticker():
            last = time.perf_counter()
            while not stop:
                await asyncio.sleep(tick)
                now = time.perf_counter()
                box["gaps"].append(now - last - tick)
                last = now

        task = asyncio.create_task(ticker())
        await asyncio.sleep(3 * tick)
        try:
            return await coro_fn()
        finally:
            stop.append(True)
            await task

    out = asyncio.run(main())
    return out, box["thread"], max(box["gaps"])


class ThreadStore:
    """MemoryPlanStore with every public method timed: while `slow` is set, each call records its name and thread
    and sleeps `slow` seconds first (a stand-in for PgPlanStore's connect and query)."""

    def __init__(self, real):
        self._real = real
        self.slow = 0.0
        self.calls: list = []

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        if name.startswith("_") or not callable(attr):
            return attr

        def call(*args, **kwargs):
            if self.slow:
                self.calls.append((name, threading.current_thread()))
                time.sleep(self.slow)
            return attr(*args, **kwargs)

        return call


class ReviewedPlan(unittest.TestCase):
    """An active run plan reviewed after its first week (test_plan_review_tools' fake Garmin), its change ids in
    self.ids; the store is a ThreadStore, and the store getter records its thread too."""

    def setUp(self):
        garmin_paths.allow_plan_writes(set(garmin_paths.WRITE_PATHS))
        self.addCleanup(garmin_paths.allow_plan_writes, ())
        self.garmin = tprt.Garmin()
        self.addCleanup(self._release)
        self.today = tprt.BUILT
        clock = tpw.Clock(tprt.T0)
        real = ps.MemoryPlanStore(clock=clock)
        real.meta[ps.META_ACCOUNT] = real.account_fp("123456")
        self.store = ThreadStore(real)
        self.plans = pt.PlanService(lambda: self.garmin, self._get_store, lambda: self.today)
        out = json.loads(asyncio.run(self.plans.preview(**tpt.ARGS)))
        self.pid = out["stored"]["plan_id"]
        started = json.loads(pa.ActivateService(lambda: real, lambda: self.today).activate(self.pid, 1))
        self.assertEqual(started["status"], "active")
        self.today = tprt.REVIEW
        clock.advance(days=12)
        week0, week1 = ([s["key"] for s in w["sessions"] if s["role"] in ("easy", "strides")] for w in out["weeks"][:2])
        real.save_feedback(self.pid, week0[0], 6, 0, "none", False)
        real.save_feedback(self.pid, week1[0], 6, 5, "calf", False)
        self.review_svc = prt.ReviewService(
            lambda: self.garmin, self._get_store, lambda: self.today, daily_level=self._level
        )
        review = json.loads(asyncio.run(self.review_svc.review(plan_id=self.pid, week_start=tprt.WEEK.isoformat())))
        self.ids = [c["change_id"] for c in review["changes"]]
        self.assertTrue(self.ids, review)

    def _get_store(self):
        if self.store.slow:
            self.store.calls.append(("store getter", threading.current_thread()))
        return self.store

    async def _level(self, client, day):
        return None

    def _release(self):
        self.garmin.blocked.set()
        self.assertTrue(pw.join_write_threads(10))


class AcceptOffTheLoop(ReviewedPlan):
    """Review 4 L1: plan_preview(accept_changes) read the plan, its changes and links and the account's
    fingerprint on the event loop; PgPlanStore opens a connection for each call (1.2 s of loop gap with
    0.3 s stand-ins). Every store call now runs in a worker thread."""

    def test_no_store_call_runs_on_the_loop(self):
        self.store.slow = 0.2
        out, loop_thread, gap = ticking(lambda: self.plans.preview(plan_id=self.pid, accept_changes=",".join(self.ids)))
        self.store.slow = 0.0
        acc = json.loads(out)
        self.assertEqual(sorted(acc["changes"]["accepted"]), sorted(self.ids))
        self.assertEqual(acc["stored"]["version"], 2)
        names = {name for name, _thread in self.store.calls}
        self.assertTrue(
            {"store getter", "history_account", "get_plan", "changes_of", "links", "account_fp", "save_preview"}
            <= names,
            names,
        )
        self.assertEqual([name for name, thread in self.store.calls if thread is loop_thread], [])
        self.assertLess(gap, LOOSE_S)

    def test_a_store_that_fails_answers_its_text_off_the_loop(self):
        def down(*args, **kwargs):
            raise ps.StoreError("synthetic")

        self.store.slow = 0.05
        with (
            unittest.mock.patch.object(self.store._real, "account_fp", down),
            unittest.mock.patch.object(self.store._real, "ready", lambda: True),
        ):
            out, loop_thread, _gap = ticking(
                lambda: self.plans.preview(plan_id=self.pid, accept_changes=",".join(self.ids))
            )
        self.store.slow = 0.0
        self.assertEqual(out, pt.TEXT_DB)
        self.assertIn("ready", {name for name, _thread in self.store.calls})
        self.assertEqual([name for name, thread in self.store.calls if thread is loop_thread], [])


class ReviewStoreErrorOffTheLoop(ReviewedPlan):
    """Review 4 L1: plan_review_week's store-error text asks the store whether its tables exist (a database
    call); it ran on the event loop."""

    def test_the_error_text_is_read_off_the_loop(self):
        def down(*args, **kwargs):
            raise ps.StoreError("synthetic")

        self.store.slow = 0.05
        with (
            unittest.mock.patch.object(self.store._real, "save_changes", down),
            unittest.mock.patch.object(self.store._real, "ready", lambda: False),
        ):
            out, loop_thread, _gap = ticking(
                lambda: self.review_svc.review(plan_id=self.pid, week_start=tprt.WEEK.isoformat())
            )
        self.store.slow = 0.0
        self.assertEqual(out, pt.TEXT_STARTING)
        self.assertIn("ready", {name for name, _thread in self.store.calls})
        self.assertEqual([name for name, thread in self.store.calls if thread is loop_thread], [])


class OneCpuStepAtATime(ReviewedPlan):
    """Review 4 L2: plan_preview(accept_changes) and plan_review_week's apply token patched the stored version
    (its checks rebuilt for each change, about 0.4 s for 6 changes) in a plain worker thread, beside a build
    holding the lock. The patch now queues with the builds."""

    def setUp(self):
        super().setUp()
        self.review_svc.apply_hook = pw.apply_section
        self.live: dict = {}
        self.most = 0
        self.steps: list = []
        guard = threading.Lock()
        for mod, name in ((pe, "build_plan"), (pe, "assess"), (prt, "patched")):
            real = getattr(mod, name)

            def step(*args, _real=real, _name=name, **kwargs):
                me = threading.current_thread()
                with guard:
                    self.steps.append(_name)
                    self.live[me] = self.live.get(me, 0) + 1
                    self.most = max(self.most, len(self.live))
                try:
                    time.sleep(0.15)  # widens each step, so two steps side by side cannot miss each other
                    return _real(*args, **kwargs)
                finally:
                    with guard:
                        self.live[me] -= 1
                        if not self.live[me]:
                            del self.live[me]

            patch = unittest.mock.patch.object(mod, name, step)
            patch.start()
            self.addCleanup(patch.stop)

    def test_preview_accept_and_review_apply_run_one_step_at_a_time(self):
        async def main():
            return await asyncio.gather(
                self.plans.preview(**tpt.ARGS),
                self.plans.preview(plan_id=self.pid, accept_changes=",".join(self.ids)),
                self.review_svc.review(plan_id=self.pid, week_start=tprt.WEEK.isoformat()),
                self.plans.assess(**tpt.ARGS),
            )

        built, accepted, review, assessed = (json.loads(o) for o in asyncio.run(main()))
        self.assertEqual(
            (built["kind"], review["kind"], assessed["kind"]), ("training_plan", "plan_review", "plan_assessment")
        )
        self.assertTrue(accepted["changes"]["accepted"], accepted)
        self.assertIn("apply", review)
        self.assertEqual(self.steps.count("patched"), 2, self.steps)
        self.assertEqual(self.most, 1, self.steps)


class BoundedQueue(tpt.Base):
    """Review 4 L3: the build queue had no bound. One build runs, at most pt.BUILD_QUEUE_MAX calls wait, and the
    next call answers pt.TEXT_BUSY at once without building."""

    def test_the_overflow_waits_for_nothing_and_builds_nothing(self):
        started, release = threading.Event(), threading.Event()
        ran: list = []

        def work(tag):
            if tag == 0:
                started.set()
                release.wait(5)
            ran.append(tag)
            return tag

        async def main():
            first = asyncio.create_task(pt.off_loop(work, 0))
            self.assertTrue(await asyncio.to_thread(started.wait, 5))
            queued = [asyncio.create_task(pt.off_loop(work, i)) for i in range(1, pt.BUILD_QUEUE_MAX + 1)]
            await asyncio.sleep(0.05)
            with self.assertRaises(pt.Busy):
                await pt.off_loop(work, "overflow")
            # a waiter cancelled in the queue frees its place
            queued[0].cancel()
            await asyncio.sleep(0)
            late = asyncio.create_task(pt.off_loop(work, "late"))
            await asyncio.sleep(0.05)
            release.set()
            done = await asyncio.gather(first, *queued, late, return_exceptions=True)
            return done, await pt.off_loop(work, "after")

        done, after = asyncio.run(main())
        self.assertIsInstance(done[1], asyncio.CancelledError)
        self.assertEqual([d for d in done if not isinstance(d, BaseException)], [0, 2, 3, 4, "late"])
        self.assertEqual(after, "after")
        self.assertNotIn("overflow", ran)
        self.assertNotIn(1, ran)

    def test_six_previews_with_a_slow_build_one_is_busy(self):
        real = pt.PlanService._built
        builds: list = []

        def slow(svc, *args):
            builds.append(threading.current_thread())
            time.sleep(0.3)
            return real(svc, *args)

        async def main():
            with unittest.mock.patch.object(pt.PlanService, "_built", slow):
                return await asyncio.gather(*(self.svc.preview(**tpt.ARGS) for _ in range(pt.BUILD_QUEUE_MAX + 2)))

        outs = asyncio.run(main())
        self.assertEqual(outs.count(pt.TEXT_BUSY), 1)
        self.assertTrue(pt.TEXT_BUSY.startswith("Error: plan builder busy"))
        self.assertEqual(
            sorted(json.loads(o)["kind"] for o in outs if o != pt.TEXT_BUSY),
            ["training_plan"] * (pt.BUILD_QUEUE_MAX + 1),
        )
        self.assertEqual(len(builds), pt.BUILD_QUEUE_MAX + 1)

    def test_assess_answers_busy(self):
        async def busy(*args):
            raise pt.Busy()

        with busy_off_loop(busy):
            self.assertEqual(asyncio.run(self.svc.assess(**tpt.ARGS)), pt.TEXT_BUSY)


@contextlib.contextmanager
def busy_off_loop(busy):
    """off_loop replaced where it is read: plan_review_tools reads pt.off_loop, PlanService its own module's."""
    with (
        unittest.mock.patch.object(pt, "off_loop", busy),
        unittest.mock.patch.object(plan_tools.service, "off_loop", busy),
    ):
        yield


class BusyReviewedPlan(ReviewedPlan):
    """Review 4 L3 for the patch of a reviewed plan: accept_changes answers the busy text; plan_review_week
    answers its review (the changes are stored) with apply token null and why."""

    async def _busy(self, *args):
        raise pt.Busy()

    def test_accept_answers_busy(self):
        with busy_off_loop(self._busy):
            out = asyncio.run(self.plans.preview(plan_id=self.pid, accept_changes=",".join(self.ids)))
        self.assertEqual(out, pt.TEXT_BUSY)

    def test_review_answers_with_a_busy_apply(self):
        self.review_svc.apply_hook = pw.apply_section
        with busy_off_loop(self._busy):
            out = json.loads(asyncio.run(self.review_svc.review(plan_id=self.pid, week_start=tprt.WEEK.isoformat())))
        self.assertEqual([c["change_id"] for c in out["changes"]], self.ids)
        self.assertEqual(out["apply"], {"token": None, "why": prt.WHY_BUSY})


class CountingClient:
    """A Garmin client that records the name of every method called on it."""

    def __init__(self, real) -> None:
        self._real = real
        self.calls: list = []

    def __getattr__(self, name):
        attr = getattr(self._real, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            self.calls.append(name)
            return attr(*args, **kwargs)

        return call


async def with_full_queue(coro_fn):
    """coro_fn() awaited while one off_loop build runs and pt.BUILD_QUEUE_MAX calls wait for it; its answer."""
    started, release = threading.Event(), threading.Event()

    def hold():
        started.set()
        release.wait(10)

    first = asyncio.create_task(pt.off_loop(hold))
    queued: list = []
    try:
        if not await asyncio.to_thread(started.wait, 5):
            raise AssertionError("the holding build did not start")
        queued += [asyncio.create_task(pt.off_loop(time.sleep, 0)) for _ in range(pt.BUILD_QUEUE_MAX)]
        await asyncio.sleep(0.05)
        assert pt.build_queue_full()
        return await coro_fn()
    finally:
        release.set()
        await asyncio.gather(first, *queued)


class SnapshotSpy:
    """Counts fetch_snapshot calls (plan_review_tools calls pt.fetch_snapshot, PlanService plan_tools.service's)."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.calls = 0
        real = pt.fetch_snapshot

        async def spy(*args, **kwargs):
            self.calls += 1
            return await real(*args, **kwargs)

        for mod in (pt, plan_tools.service):  # plan_review_tools reads pt.fetch_snapshot, PlanService its own
            patch = unittest.mock.patch.object(mod, "fetch_snapshot", spy)
            patch.start()
            test.addCleanup(patch.stop)


class BusyBeforeGarmin(tpt.Base):
    """Review 4 L3, "at once": with the queue full, plan_assess and plan_preview met the limit only inside
    off_loop, after their Garmin snapshot (9 Garmin calls, 0.35 s each time). They now answer TEXT_BUSY before
    any Garmin read."""

    def setUp(self):
        super().setUp()
        self.counting = CountingClient(self.client)
        self.svc = pt.PlanService(lambda: self.counting, lambda: self.store, lambda: tpt.TODAY)
        self.snapshots = SnapshotSpy(self)

    def test_preview_answers_busy_before_any_garmin_read(self):
        out = asyncio.run(with_full_queue(lambda: self.svc.preview(**tpt.ARGS)))
        self.assertEqual((out, self.counting.calls, self.snapshots.calls), (pt.TEXT_BUSY, [], 0))

    def test_assess_answers_busy_before_any_garmin_read(self):
        out = asyncio.run(with_full_queue(lambda: self.svc.assess(**tpt.ARGS)))
        self.assertEqual((out, self.counting.calls, self.snapshots.calls), (pt.TEXT_BUSY, [], 0))

    def test_bad_input_still_says_what_to_fix(self):
        out = asyncio.run(with_full_queue(lambda: self.svc.preview(**{**tpt.ARGS, "race_date": "soon"})))
        self.assertTrue(out.startswith("Error: Invalid input: race_date"), out)

    def test_a_short_queue_reads_garmin_and_builds(self):
        out = json.loads(asyncio.run(self.svc.preview(**tpt.ARGS)))
        self.assertEqual((out["kind"], self.snapshots.calls), ("training_plan", 1))
        self.assertTrue(self.counting.calls)


class BusyBeforeGarminReviewedPlan(ReviewedPlan):
    """The same for accept_changes (before its store reads too) and plan_review_week's apply token (before the
    snapshot it fetches for the patch; the review's own Garmin reads come first and are answered)."""

    def setUp(self):
        super().setUp()
        self.counting = CountingClient(self.garmin)
        self.plans = pt.PlanService(lambda: self.counting, self._get_store, lambda: self.today)
        self.snapshots = SnapshotSpy(self)

    def test_accept_answers_busy_before_any_garmin_or_store_read(self):
        self.store.slow = 0.001
        out = asyncio.run(
            with_full_queue(lambda: self.plans.preview(plan_id=self.pid, accept_changes=",".join(self.ids)))
        )
        self.assertEqual((out, self.counting.calls, self.snapshots.calls, self.store.calls), (pt.TEXT_BUSY, [], 0, []))

    def test_review_apply_fetches_no_snapshot_when_busy(self):
        self.review_svc.apply_hook = pw.apply_section
        out = json.loads(
            asyncio.run(
                with_full_queue(lambda: self.review_svc.review(plan_id=self.pid, week_start=tprt.WEEK.isoformat()))
            )
        )
        self.assertEqual(out["apply"], {"token": None, "why": prt.WHY_BUSY})
        self.assertEqual(self.snapshots.calls, 0)


class AssessWithoutHistory(tpt.Base):
    """The limit at the other end: an account without any training. plan_assess said "feasible" and plan_preview then
    refused the same arguments (review of 1.4.5)."""

    CASES = (
        {"goal_time": "", "b_races": ""},
        {"goal_time": "", "b_races": "", "race_distance": "half"},
        {"goal_time": "", "b_races": "", "sport": "bike", "distance_km": 100},
        {"goal_time": "", "b_races": "", "sport": "swim", "distance_km": 1.5},
        {"goal_time": "", "b_races": "", "race_date": "", "goal": "fitness", "plan_sports": "run", "target_hours": 4},
    )

    def test_a_plan_that_is_refused_is_never_called_feasible(self):
        self.client.data = {}
        refused = 0
        for case in self.CASES:
            with self.subTest(case=case):
                feas = json.loads(self.assess(**case))["feasibility"]
                if not self.preview(**case).startswith("Error"):
                    self.assertIsNotNone(feas["verdict"])
                    continue
                refused += 1
                self.assertIn(feas["verdict"], (None, "unrealistic"))
                if feas["verdict"] is None:
                    self.assertIn("plan_preview refuses too", feas["why"])
        self.assertGreater(refused, 0)

    def test_a_plan_that_builds_keeps_its_answer(self):
        self.assertNotIn("why", json.loads(self.assess())["feasibility"])


class WhatIfWithEdits(tpt.Base):
    def setUp(self):
        super().setUp()
        self.spy = Spy(self)

    def test_a_preview_with_edits_builds_no_what_if_variants(self):
        base = json.loads(self.preview())
        self.assertTrue(base["what_if"])  # the run plan's variants, without edits
        self.assertNotIn("what_if_skipped", [w["id"] for w in base["warnings"]])
        long_s = next(s for w in base["weeks"] if w["kind"] == "taper" for s in w["sessions"] if s["role"] == "long")
        edits = [{"kind": "cap_long", "date": long_s["date"], "km": 12.0}, {"kind": "rest", "date": tpt.RACE}]
        self.spy.calls = 0
        out = json.loads(self.preview(overrides=json.dumps(edits)))
        self.assertEqual(out["overrides"]["applied"], [edits[0]])
        self.assertEqual([r["rule"] for r in out["overrides"]["refused"]], ["race_day"])
        # one build with both edits, one with the edit that applied: no variant was built (before: 2 x (1 + 4))
        self.assertEqual(self.spy.calls, 2)
        self.assertEqual(out["what_if"], [])
        warn = next(w for w in out["warnings"] if w["id"] == "what_if_skipped")
        self.assertIn("without edits", warn["detail"])
        self.assertTrue(out["invariants"]["ok"], out["invariants"]["failed"])

    def test_every_edit_refused_keeps_the_variants(self):
        # the second build has no edit left: its variants are answered as without edits
        out = json.loads(self.preview(overrides=json.dumps([{"kind": "rest", "date": tpt.RACE}])))
        self.assertEqual(out["inputs"]["overrides"], [])
        self.assertTrue(out["what_if"])
        self.assertNotIn("what_if_skipped", [w["id"] for w in out["warnings"]])

    def test_the_override_cap_is_refused_by_name(self):
        edits = [{"kind": "rest", "date": tpt.RACE}] * (pt.MAX_OVERRIDES + 1)
        out = self.preview(overrides=json.dumps(edits))
        self.assertEqual(out, tool_errors.bad_input_text(f"overrides takes at most {pt.MAX_OVERRIDES} edits"))
        self.assertEqual(self.spy.calls, 0)


if __name__ == "__main__":
    unittest.main()
