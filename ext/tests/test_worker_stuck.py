"""A stuck job handler: worker.MAX_BUSY_S gives its job up, the other threads finish theirs and the process ends for
the platform to restart it; a job that hangs every time ends `failed`. The last class runs a real process.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_worker_stuck.py
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import textwrap
import threading
import time
import types
import unittest
from unittest import mock

import history_jobs
import jobqueue
import test_worker as tw
import worker
import worker_garmin
from jobqueue import DONE, FAILED, QUEUED, RUNNING, MemoryJobQueue

EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = "index_day:2026-11-23"


class CountingQueue(MemoryJobQueue):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.beats = 0

    def heartbeat(self, job):
        self.beats += 1
        return super().heartbeat(job)


class Stuck(unittest.TestCase):
    """Handlers that wait on an event; the run time is a clock the test moves."""

    def setUp(self):
        self.clock = tw.Clock()
        self.mono = tw.Clock(0.0)
        self.q = CountingQueue(clock=self.clock, rng=lambda: 0.5)
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.started = threading.Event()
        self.stop = threading.Event()

    def hang(self, job, ctx):
        self.ctx = ctx
        self.started.set()
        self.release.wait(20)

    def make(self, fn, kind="index_day", **kw):
        kw = {"heartbeat_s": 0.01, "poll_s": 0.01, "stop": self.stop, "monotonic": self.mono, **kw}
        return worker.Worker(self.q, handlers=tw.handlers(**{kind: (fn, False)}), clock=self.clock, **kw)

    def start(self, *workers):
        threads = [threading.Thread(target=w.run, daemon=True) for w in workers]
        for t in threads:
            t.start()
            self.addCleanup(t.join, 10)
        self.addCleanup(self.stop.set)  # cleanups run last first: let the handler go, stop, then join
        self.addCleanup(self.release.set)
        return threads

    def until(self, check, why):
        end = time.monotonic() + 10
        while not check():
            self.assertLess(time.monotonic(), end, why)
            time.sleep(0.005)

    def test_the_lease_is_renewed_up_to_the_limit_and_never_after_it(self):
        self.q.enqueue("index_day", KEY)
        w = self.make(self.hang)
        self.start(w)
        self.assertTrue(self.started.wait(10))
        self.mono.advance(worker.MAX_BUSY_S - 1)
        beats = self.q.beats
        self.until(lambda: self.q.beats > beats + 2, "a slow job keeps its lease")
        self.assertFalse(self.ctx.lost.is_set())
        self.mono.advance(1)
        self.until(self.ctx.lost.is_set, "the heartbeat thread gives the job up")
        time.sleep(0.05)
        beats = self.q.beats
        time.sleep(0.1)
        self.assertEqual(self.q.beats, beats, "no renewal after the limit")
        self.clock.advance(jobqueue.LEASE_S + 1)
        self.assertEqual(self.q.reap()["requeued"], 1)
        row = self.q.rows()[0]
        self.assertEqual((row.status, row.attempts, row.last_error_group), (QUEUED, 1, jobqueue.LEASE_EXPIRED))

    def test_supervise_logs_one_line_with_the_kind_and_the_age_only(self):
        self.q.enqueue("index_day", KEY)
        w = self.make(self.hang)
        threads = self.start(w)
        self.assertTrue(self.started.wait(10))
        self.mono.advance(worker.MAX_BUSY_S + 60)
        with self.assertLogs("garmin_ext.worker", "INFO") as logs:
            self.assertFalse(worker.supervise([w], threads, self.stop))
        self.assertEqual(
            [r.getMessage() for r in logs.records],
            ["worker: stuck for 121 min (index_day job): the job is given up and the worker restarts"],
        )
        self.assertTrue(threads[0].is_alive(), "supervise does not wait for the stuck thread")
        self.assertTrue(self.stop.is_set())

    def test_a_healthy_job_of_another_thread_finishes_first_and_no_new_one_starts(self):
        healthy, finish, ran = threading.Event(), threading.Event(), []

        def slow(job, ctx):
            ran.append(job.key)
            healthy.set()
            finish.wait(20)

        self.q.enqueue("index_day", KEY)
        a = self.make(self.hang)
        threads = self.start(a)
        self.assertTrue(self.started.wait(10))
        self.mono.advance(worker.MAX_BUSY_S)  # before the healthy job starts: only the first is past the limit
        for n in (1, 2):
            self.q.enqueue("embed_doc", f"embed_doc:{n}")
        b = self.make(slow, kind="embed_doc")
        threads += self.start(b)
        self.assertTrue(healthy.wait(10))
        answers = []
        with self.assertLogs("garmin_ext.worker", "ERROR") as logs:
            watch = threading.Thread(target=lambda: answers.append(worker.supervise([a, b], threads, self.stop)))
            watch.start()
            self.assertTrue(self.stop.wait(10))
            watch.join(1.5)
            self.assertTrue(watch.is_alive(), "the process waits for the healthy job")
            finish.set()
            watch.join(10)
        self.assertEqual(answers, [False])
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(ran, ["embed_doc:1"])
        self.assertEqual(
            {r.key: r.status for r in self.q.rows()}, {KEY: RUNNING, "embed_doc:1": DONE, "embed_doc:2": QUEUED}
        )

    def test_a_handler_that_comes_back_late_stores_nothing(self):
        def late(job, ctx):
            self.hang(job, ctx)
            ctx.queue.enqueue("build_week", "build_week:2026-11-23", conn=ctx.conn)

        self.q.enqueue("index_day", KEY)
        w = self.make(late)
        threads = self.start(w)
        self.assertTrue(self.started.wait(10))
        self.mono.advance(worker.MAX_BUSY_S)
        self.assertEqual(w.overrun()[0], "index_day")
        self.release.set()
        with self.assertLogs("garmin_ext.worker", "INFO"):
            self.until(lambda: w.outcomes, "the handler returned")
        self.stop.set()
        threads[0].join(10)
        self.assertEqual(w.outcomes[0][2], "lost")
        self.assertEqual([(r.key, r.status) for r in self.q.rows()], [(KEY, RUNNING)])

    def test_a_stuck_thread_that_came_back_still_ends_the_worker(self):
        self.q.enqueue("index_day", KEY)
        w = self.make(self.hang)
        threads = self.start(w)
        self.assertTrue(self.started.wait(10))
        self.mono.advance(worker.MAX_BUSY_S)

        class Slow:  # the thread as supervise sees it: stuck at the first look, ended at the next
            looks = 0

            def __init__(self, thread, release):
                self.thread, self.release = thread, release

            def join(self, timeout=None):
                self.looks += 1
                if self.looks > 1:
                    self.release.set()
                    self.thread.join(10)

            def is_alive(self):
                return self.thread.is_alive()

        other = threading.Thread(target=time.sleep, args=(0.1,))
        other.start()
        with self.assertLogs("garmin_ext.worker", "INFO"):
            got = worker.supervise([w, self.make(self.hang)], [Slow(threads[0], self.release), other], self.stop)
        self.assertFalse(got, "its lease was dropped and the loop has stopped: the process must restart")

    def test_a_database_call_that_hangs_counts_too(self):
        def claim(worker_id, kinds=None):
            self.started.set()
            self.release.wait(20)

        self.q.claim = claim
        w = self.make(self.hang)
        threads = self.start(w)
        self.assertTrue(self.started.wait(10))
        self.mono.advance(worker.MAX_BUSY_S)
        with self.assertLogs("garmin_ext.worker", "ERROR") as logs:
            self.assertFalse(worker.supervise([w], threads, self.stop))
        self.assertIn("(no job, a database call)", logs.output[0])

    def test_an_idle_or_busy_worker_is_never_stuck_however_long_it_runs(self):
        w = self.make(lambda job, ctx: self.mono.advance(worker.MAX_BUSY_S / 2))
        for n in range(6):
            self.q.enqueue("index_day", f"index_day:2026-11-{n + 1:02d}")
        for _ in range(6):
            self.assertTrue(w.run_once())
            self.assertIsNone(w.overrun())
        self.mono.advance(worker.MAX_BUSY_S * 5)
        self.assertIsNone(w.overrun())
        self.assertEqual({r.status for r in self.q.rows()}, {DONE})

    def test_supervise_says_true_on_a_normal_stop(self):
        w = self.make(self.hang)
        threads = self.start(w)
        self.stop.set()
        self.assertTrue(worker.supervise([w], threads, self.stop))

    def test_a_job_that_hangs_every_time_ends_failed(self):
        """Each round is one process: it claims, hangs past the limit, and the next one reaps the lease."""
        self.q.enqueue("index_day", KEY)
        for n in range(1, jobqueue.MAX_ATTEMPTS + 1):
            self.assertIsNotNone(self.q.claim(f"w-{n}"), f"attempt {n}")
            self.clock.advance(jobqueue.LEASE_S + 1)
            self.q.reap()
        row = self.q.rows()[0]
        self.assertEqual((row.status, row.attempts), (FAILED, jobqueue.MAX_ATTEMPTS))
        self.assertIsNone(self.q.claim("w-last"))

    def test_a_job_given_back_goes_behind_the_waiting_ones(self):
        self.q.enqueue("index_day", KEY)
        self.q.claim("w-1")
        self.q.enqueue("index_day", "index_day:2026-11-22")
        self.clock.advance(jobqueue.LEASE_S + 1)
        self.q.reap()
        self.assertEqual(self.q.claim("w-2").key, "index_day:2026-11-22")


class Limits(unittest.TestCase):
    def test_the_limit_is_well_above_the_longest_healthy_job(self):
        call = worker_garmin.INLINE_WAIT_TOTAL_S + worker_garmin.INLINE_WAIT_MAX_S + 60
        self.assertGreaterEqual(worker.MAX_BUSY_S, 2 * 6 * call)
        self.assertGreater(worker.MAX_BUSY_S, 10 * jobqueue.LEASE_S)
        # Every kind of the queue registers with one limit: a new kind with a longer worst case must raise it.
        kinds = []
        history_jobs.register_jobs(lambda kind, *a, **k: kinds.append(kind))
        self.assertEqual(sorted(kinds), ["build_week", "index_day", "rebuild", "sweep"])


class CooldownGauge(tw.Base):
    def sent(self, guard):
        out = []
        tele = types.SimpleNamespace(metric_gauge=lambda name, value, attrs=None: out.append((name, value, attrs)))
        self.make({}, telemetry=tele, guard=guard).maybe_reap()
        return [row for row in out if row[0] == "coach.garmin.cooldown.active"]

    def test_the_worker_reports_an_expired_login_with_no_tool_call(self):
        name = "coach.garmin.cooldown.active"
        guard = types.SimpleNamespace(cooldown=lambda: (time.time() + 60, "login"))
        self.assertEqual(self.sent(guard), [(name, 1, {"coach.error_group": "login"})])
        guard = types.SimpleNamespace(cooldown=lambda: (None, None))
        self.assertEqual(self.sent(guard), [(name, 0, {})])
        self.assertEqual(self.sent(None), [])

    def test_a_guard_that_cannot_answer_never_stops_the_worker(self):
        def broken():
            raise RuntimeError("database down")

        self.assertEqual(self.sent(types.SimpleNamespace(cooldown=broken)), [])


class RealProcess(unittest.TestCase):
    """main() with stand-ins for the database modules: a handler that never returns, in a process of its own."""

    CODE = textwrap.dedent(
        """
        import sys, threading, types
        sys.path.insert(0, sys.argv[1])
        import jobqueue, worker
        queue = jobqueue.MemoryJobQueue()
        queue.enqueue("sweep", "sweep:2026-11-23")

        class Thing:
            def __init__(self, *a, **k): pass
            def __getattr__(self, name): return lambda *a, **k: None

        def module(name, **names):
            sys.modules[name] = m = types.ModuleType(name)
            m.__dict__.update(names)

        module("history_store", PgHistoryStore=Thing)
        module("garmin_guard_pg", PgSharedState=Thing)
        module("garmin_guard", GarminGuard=Thing)
        module("worker_garmin", PgTokenStore=Thing, build=lambda *a, **k: None)
        module("history_retrieval", worker_vectors=lambda dsn: None)
        jobqueue.PgJobQueue = lambda dsn: queue
        worker.load_handlers = lambda: worker.register("sweep", lambda job, ctx: threading.Event().wait()) or ["x"]
        worker.MAX_BUSY_S = 0.3
        worker.Worker.__init__.__kwdefaults__["max_busy_s"] = 0.3
        worker.configure_logging()
        sys.exit(worker.main(environ={
            "ROLE": "worker", "HISTORY_SEARCH": "on", "GARMIN_AUTH": "key", "REPORT_TZ": "UTC",
            "GARMIN_PERSONAL_API_KEY": "TEST-ONLY-" + "k" * 40, "DATABASE_URL": "postgresql://u:TEST-ONLY@h/x"}))
        """
    )

    def test_the_process_ends_with_a_failure_status(self):
        got = subprocess.run(
            [sys.executable, "-B", "-c", self.CODE, EXT],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "REPORT_TZ": "UTC"},
        )
        self.assertEqual(got.returncode, worker.EXIT_STUCK, got.stderr)
        self.assertNotEqual(worker.EXIT_STUCK, 0)
        self.assertEqual(got.stderr.count("stuck for 0 min (sweep job)"), 1, got.stderr)

    def test_a_tracing_flush_that_hangs_does_not_keep_the_process(self):
        never = threading.Event()
        self.addCleanup(never.set)
        tele = types.SimpleNamespace(shutdown=never.wait)
        with (
            mock.patch.object(worker, "EXIT_FLUSH_S", 0.05),
            mock.patch.object(worker.os, "_exit", side_effect=SystemExit) as end,
            contextlib.suppress(SystemExit),
        ):
            worker._end_process(tele)
        end.assert_called_once_with(worker.EXIT_STUCK)


if __name__ == "__main__":
    unittest.main()
