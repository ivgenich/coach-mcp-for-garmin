"""Security review B-1 (1.2.0): plan_assess and plan_preview run on the server's event loop
(mcp2_compat.server_loop), and one legal preview (20 edits of a three-sport plan 400 days out) held that loop for
about 25 s. The planner now runs in a worker thread, one build at a time per loop, and a preview with edits
builds no what-if variants. On test_plan_tools' fake Garmin and MemoryPlanStore. Standard library only."""

from __future__ import annotations

import asyncio
import json
import threading
import time
import unittest
import unittest.mock

import plan_engine as pe
import plan_tools as pt
import test_plan_tools as tpt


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

        def slow(*args, **kwargs):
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
        self.assertLess(max(gaps), 0.4, gaps)

    def test_parallel_previews_build_one_at_a_time(self):
        async def main():
            return await asyncio.gather(self.svc.preview(**tpt.ARGS), self.svc.preview(**tpt.ARGS),
                                        self.svc.assess(**tpt.ARGS))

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
            waiting = not second.done()     # queued behind the first build's thread, which still runs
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


class WhatIfWithEdits(tpt.Base):
    def setUp(self):
        super().setUp()
        self.spy = Spy(self)

    def test_a_preview_with_edits_builds_no_what_if_variants(self):
        base = json.loads(self.preview())
        self.assertTrue(base["what_if"])                       # the run plan's variants, without edits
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
        self.assertEqual(out, pt.bad_input_text(f"overrides takes at most {pt.MAX_OVERRIDES} edits"))
        self.assertEqual(self.spy.calls, 0)


if __name__ == "__main__":
    unittest.main()
