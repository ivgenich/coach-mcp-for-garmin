"""Tests for daily_status: daily rules v6 in shadow: computed and logged, never in the answer."""

from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import threading
import time
import unittest
from unittest import mock

from test_daily_status_support import (
    DAY,
    GOLDEN_DAYS,
    NOW,
    PREV,
    PROFILE,
    TZ,
    build,
    checkin,
    fake_checkin,
    golden_payloads,
    golden_status,
    hard_today,
    plan_client,
    run,
    setUpModule as setUpModule,
    stable,
    tearDownModule as tearDownModule,
    without_unchecked,
)

import daily_status as ds
import status_common as sc


# --- daily rules v6 in shadow (1.4.2): computed and logged, never in the answer -----------------------------------


def shadow_checkin(record=None, earlier=(), mode="shadow", raise_span=False, gate=None):
    """fake_checkin with the real v6 parts of ext/checkin.py: the earlier check-ins checkins_between gives,
    carried_caps, and RULES_V6 as `mode` (None: a check-in module from before 1.4.2, without them)."""
    import checkin as real

    mod = fake_checkin(record, unavailable=True)
    if mode is None:
        return mod

    def checkins_between(account, start, end):
        mod.calls.append(("checkins_between", account, start, end))
        if gate is not None:
            gate.wait(5)
        if raise_span:
            raise mod.CheckinUnavailable("db down: secret row value")
        return copy.deepcopy(list(earlier))

    mod.checkins_between = checkins_between
    mod.carried_caps = real.carried_caps
    mod.CARRY_DAYS = real.CARRY_DAYS
    mod.RULES_V6_SHADOW = real.RULES_V6_SHADOW
    mod.rules_v6_mode = lambda: real.rules_v6_mode({"RULES_V6": mode})
    return mod


def without_note(answer):
    """An answer's JSON without symptom_note (1.4.5), which a check-in module without the span read cannot give."""
    status = json.loads(answer)
    note = status.pop("symptom_note", None)
    if note and "text" in status:
        status["text"] = status["text"].replace("- " + sc.md_escape(note) + "\n", "")
    return sc.compact_json(status)


def day_ago(n, **kw):
    when = dt.date(2026, 3, 18) - dt.timedelta(days=n)
    return dict(checkin(**kw), date=when.isoformat())


CHEST_2D = [day_ago(2, symptoms="chest_fever_aches", feel=2)]
PAIN_1D = [day_ago(1, pain=6, pain_location="knee", sharp=False)]
# Every kind of carry at once, and the rows that end nothing (a field not answered).
CARRY_ALL = [day_ago(3, symptoms="nose_throat"), day_ago(2, symptoms="chest_fever_aches"), day_ago(1, feel=3)] + PAIN_1D


def join_shadow_threads(gate):
    gate.set()
    for thread in threading.enumerate():
        if thread.name in ("checkin-status", "earlier-status"):
            thread.join(5)


class RulesV6Shadow(unittest.TestCase):
    """Rules v6 runs in shadow: what it would recommend is logged; level, flags, recommendation and every other
    key of the answer stay v5's, byte for byte, and rules_version stays 5."""

    def setUp(self):
        self._log = (ds.log.handlers[:], ds.log.propagate)
        ds.log.handlers, ds.log.propagate = [logging.NullHandler()], False
        ds._SHADOW_LOGGED.clear()  # the INFO line is once per report date per process

    def tearDown(self):
        join_shadow_threads(threading.Event())
        ds.log.handlers, ds.log.propagate = self._log
        ds._SHADOW_LOGGED.clear()

    def build_with(self, module, client=None, **kw):
        with mock.patch.dict("sys.modules", {"checkin": module}):
            return build(client or plan_client(), **kw)

    def test_rules_version_stays_five(self):
        self.assertEqual(ds.RULES_VERSION, 5)

    def test_the_answer_is_v5s_byte_for_byte(self):
        hard = hard_today
        for client in (plan_client, hard):
            for record in (checkin(feel=3), checkin(pain=5, pain_location="knee", sharp=False)):
                for earlier in (PAIN_1D, CARRY_ALL):
                    with self.subTest(client=client.__name__, record=record, earlier=earlier):
                        golden = self.build_with(
                            shadow_checkin(record, earlier, mode="off"), client(), text_format="markdown"
                        )
                        old = self.build_with(
                            shadow_checkin(record, earlier, mode=None), client(), text_format="markdown"
                        )
                        out = self.build_with(shadow_checkin(record, earlier), client(), text_format="markdown")
                        self.assertEqual(stable(out), stable(golden))
                        self.assertEqual(without_note(stable(out)), stable(old))
                        self.assertEqual(out["rules_version"], 5)
                        self.assertNotIn("shadow", sc.compact_json(out))
                        self.assertNotIn("v6", sc.compact_json(out))

    def test_v5_unchanged_on_every_golden_day(self):
        """The explain pack's golden days (every flag both ways, every level), through the cap stage and the
        shadow (key mode: no plan), with and without carried caps."""
        for name in GOLDEN_DAYS:
            payloads, today = golden_payloads(**GOLDEN_DAYS[name])
            for earlier in (CHEST_2D, PAIN_1D, CARRY_ALL):
                with self.subTest(day=name, earlier=earlier):
                    outs = []
                    for mode in ("off", "shadow", None):
                        status = golden_status(name)
                        with mock.patch.dict("sys.modules", {"checkin": shadow_checkin(None, earlier, mode=mode)}):
                            run(ds.finish_status(status, dt.date(2026, 3, 18), TZ, payloads, None, today, NOW, True))
                        outs.append(sc.compact_json(status))
                    self.assertEqual(outs[1], outs[0])
                    self.assertEqual(without_note(outs[1]), outs[2])

    def test_what_v6_would_say(self):
        """INFO: the date, same or differs and the oldest carried day; DEBUG: the two codes and the kinds."""
        hard = hard_today
        cases = [
            (CHEST_2D, plan_client, "rest", "symptoms 2d", "2d"),
            (PAIN_1D, hard, "zone2_or_shorten", "pain 1d", "1d"),
            (CARRY_ALL, hard, "rest", "symptoms 2d, pain 1d", "2d"),
            ([day_ago(2, symptoms="nose_throat")], hard, "zone2_or_shorten", "symptoms 2d", "2d"),
        ]
        for earlier, client, v6, carried, oldest in cases:
            ds._SHADOW_LOGGED.clear()
            with self.subTest(earlier=earlier), self.assertLogs(ds.log, "DEBUG") as logs:
                out = self.build_with(shadow_checkin(checkin(feel=3), earlier), client())
            v5 = out["recommendation"]
            info = [r.getMessage() for r in logs.records if r.levelno == logging.INFO and "rules v6 shadow" in r.msg]
            debug = [r.getMessage() for r in logs.records if r.levelno == logging.DEBUG and "rules v6 shadow" in r.msg]
            outcome = "same" if v5 == v6 else "differs"
            self.assertEqual(info, [f"rules v6 shadow: report {DAY}: {outcome}; carried from {oldest}"])
            self.assertEqual(debug, [f"rules v6 shadow detail: report {DAY}: v5 {v5}, v6 {v6}; carried {carried}"])

    def test_the_info_line_tells_no_kind_and_no_code(self):
        """Review R1 F4: the INFO line (what a platform's log keeps) names neither the cap kind nor a
        recommendation code, so it does not tell the symptom class."""
        with self.assertLogs(ds.log, "INFO") as logs:
            self.build_with(shadow_checkin(checkin(feel=3), CARRY_ALL), hard_today())
        info = [r.getMessage() for r in logs.records if r.levelno >= logging.INFO and "rules v6" in r.getMessage()]
        self.assertEqual(len(info), 1)
        for word in ("symptoms", "pain", "rest", "zone2", "as_planned", "v5", "v6 ", "chest", "nose", "knee"):
            self.assertNotIn(word, info[0].split("rules v6 shadow: ", 1)[1])
        for code in ds.RECOMMENDATION_EN:
            self.assertNotIn(code, info[0])

    def test_one_info_line_per_report_date(self):
        """Review R1 F10: three reports of one date are one INFO line (the DEBUG line comes each time); another
        date gets its own; the remembered dates stay bounded."""
        with self.assertLogs(ds.log, "DEBUG") as logs:
            for _ in range(3):
                self.build_with(shadow_checkin(checkin(feel=3), CHEST_2D))
        info = [r for r in logs.records if r.levelno == logging.INFO and "rules v6 shadow" in r.msg]
        debug = [r for r in logs.records if r.levelno == logging.DEBUG and "rules v6 shadow" in r.msg]
        self.assertEqual((len(info), len(debug)), (1, 3))
        shadow = {"date": PREV, "v5": "as_planned", "v6": "rest", "carried": [{"source": "carried_pain", "days": 1}]}
        with self.assertLogs(ds.log, "INFO") as logs:
            ds.log_shadow(shadow)
            ds.log_shadow(shadow)
        self.assertEqual(len([r for r in logs.records if r.levelno == logging.INFO]), 1)
        with mock.patch("daily_status.finish.SHADOW_DATES_MAX", 3):
            for n in range(6):
                ds._first_shadow_of(f"2026-01-0{n + 1}")
            self.assertEqual(list(ds._SHADOW_LOGGED), ["2026-01-04", "2026-01-05", "2026-01-06"])

    def test_no_shadow_read_after_a_failed_checkin_read(self):
        """Review 1.4.2 R4-6: when the v5 check-in read fails, the shadow (on, with a real carry waiting) never
        calls checkins_between: one warning, no second wait."""
        module = shadow_checkin(checkin(feel=3), CHEST_2D)
        real_for = module.checkin_for

        def failing(account, day):
            real_for(account, day)
            raise module.CheckinUnavailable("db down: secret row value")

        module.checkin_for = failing
        with self.assertLogs(ds.log, "WARNING") as logs:
            self.build_with(module)
        self.assertNotIn("checkins_between", [c[0] for c in module.calls])
        self.assertIn("checkin_for", [c[0] for c in module.calls])
        self.assertFalse([line for line in logs.output if "rules v6" in line])

    def test_the_shadow_waits_at_most_one_second(self):
        # docs/daily-status.md: "at most 1 second", on another day's report (today's also reads the marks: 3 seconds)
        self.assertEqual((ds.SHADOW_TIMEOUT_S, ds.PLAN_TIMEOUT_S), (1.0, 3.0))

    def test_a_shadow_that_cannot_start_fails_nothing(self):
        """Review R1 F3: the shadow read's thread cannot start (plan_call raises, as threading does when the
        process is short of threads): one log line, no shadow, the v5 answer whole."""
        golden = without_note(stable(self.build_with(shadow_checkin(checkin(feel=3), CHEST_2D, mode="off"))))
        real = ds.plan_call

        async def plan_call(work, timeout, what="plan", **kw):
            if what == "earlier":
                raise RuntimeError("can't start new thread")
            return await real(work, timeout, what=what, **kw)

        with mock.patch("daily_status.finish.plan_call", plan_call), self.assertLogs(ds.log, "WARNING") as logs:
            out = self.build_with(shadow_checkin(checkin(feel=3), CHEST_2D))
        self.assertEqual(stable(without_unchecked(out)), golden)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("checkin: the earlier check-ins lookup failed (RuntimeError", logs.output[0])
        self.assertNotIn("thread", logs.output[0].split("(RuntimeError", 1)[1])

    def test_no_line_without_a_carried_cap(self):
        for earlier in ([], [day_ago(1, symptoms="none")], [day_ago(8, symptoms="chest_fever_aches")]):
            with self.subTest(earlier=earlier), self.assertNoLogs(ds.log, "INFO"):
                self.build_with(shadow_checkin(checkin(feel=4), earlier))
        # today's own answer ends the carry
        with self.assertNoLogs(ds.log, "INFO"):
            self.build_with(shadow_checkin(checkin(symptoms="none"), CHEST_2D))

    def test_reads_the_seven_days_before_after_the_v5_read(self):
        module = shadow_checkin(checkin(feel=3), CHEST_2D)
        self.build_with(module)
        reads = [c for c in module.calls if c[0] in ("checkin_for", "checkins_between")]
        self.assertEqual(
            reads,
            [
                ("checkin_for", str(PROFILE), dt.date(2026, 3, 18)),
                ("checkins_between", str(PROFILE), dt.date(2026, 3, 11), dt.date(2026, 3, 17)),
            ],
        )
        # with RULES_V6=off too: the symptom note reads them (1.4.5), and no shadow line is written
        module = shadow_checkin(checkin(feel=3), CHEST_2D, mode="off")
        with self.assertNoLogs(ds.log, "INFO"):
            self.assertIn("symptom_note", self.build_with(module))
        module = fake_checkin(checkin(feel=3), raise_in="checkin_for", unavailable=True)
        module.checkins_between = mock.Mock()
        self.build_with(module)
        module.checkins_between.assert_not_called()  # no v5 read, no shadow

    def test_a_failing_or_slow_shadow_read_changes_nothing(self):
        golden = without_note(stable(self.build_with(shadow_checkin(checkin(feel=3), CHEST_2D, mode="off"))))
        with self.assertLogs(ds.log, "WARNING") as logs:
            out = self.build_with(shadow_checkin(checkin(feel=3), CHEST_2D, raise_span=True))
        self.assertEqual(stable(out), golden)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("checkin: the earlier check-ins lookup failed (CheckinUnavailable)", logs.output[0])
        self.assertNotIn("secret", "\n".join(logs.output))
        gate = threading.Event()
        self.addCleanup(join_shadow_threads, gate)
        with mock.patch("daily_status.finish.PLAN_TIMEOUT_S", 0.05), self.assertLogs(ds.log, "WARNING") as logs:
            started = time.monotonic()
            out = self.build_with(shadow_checkin(checkin(feel=3), CHEST_2D, gate=gate))
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertEqual(stable(without_unchecked(out)), golden)
        self.assertIn("checkin: the earlier check-ins lookup took longer than 0.05s", logs.output[0])

    def test_shadow_v6_is_never_weaker_than_v5(self):
        for code in ds.RECOMMENDATION_EN:
            for level in ("green", "yellow", "red", "incomplete"):
                for earlier in (CHEST_2D, PAIN_1D, CARRY_ALL):
                    status = {"date": DAY, "recommendation": code, "level": level, "today": None}
                    with self.subTest(code=code, level=level, earlier=earlier):
                        shadow = ds.shadow_v6(status, None, earlier)
                        self.assertEqual(shadow["v5"], code)
                        if earlier is not PAIN_1D:
                            self.assertEqual(shadow["v6"], "rest")
                        else:
                            self.assertEqual(shadow["v6"], ds.pain_capped(code, level, None, False))
        self.assertIsNone(ds.shadow_v6({"date": DAY, "recommendation": "as_planned"}, None, []))
        self.assertIsNone(ds.shadow_v6({"date": "bad", "recommendation": "as_planned"}, None, CHEST_2D))

    def test_the_log_line_holds_no_value(self):
        shadow = {
            "date": DAY,
            "v5": "as_planned",
            "v6": "<b>knee</b>",
            "carried": [{"cap": "rest", "source": "carried_symptoms", "from": PREV, "days": True}],
        }
        with self.assertLogs(ds.log, "DEBUG") as logs:
            ds.log_shadow(shadow)
        self.assertEqual(
            [r.getMessage() for r in logs.records],
            [
                f"rules v6 shadow detail: report {DAY}: v5 as_planned, v6 other; carried symptoms ?d",
                f"rules v6 shadow: report {DAY}: differs; carried from ?d",
            ],
        )
        for word in ("knee", "chest", "fever", "nose", "pain_location", "sharp"):
            self.assertNotIn(word, "\n".join(logs.output))
        self.assertNotRegex(ds.SHADOW_LOG, r"%r")
        self.assertNotRegex(ds.SHADOW_LOG_DEBUG, r"%r")
