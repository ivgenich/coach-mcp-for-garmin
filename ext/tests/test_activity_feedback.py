"""log_feedback's activity form (1.4.0, ACTIVITY_FEEDBACK=on) on MemoryPlanStore, standard library only: the fixed
lists and ranges, no free text, the store's merge and retention, the switch off (the tool as before, byte for byte)
and on, the read-back, the per-day and per-session forms unchanged, the read helpers and migration 007.
The Postgres side of the store contract is in test_activity_feedback_pg.py.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import inspect
import json
import logging
import os
import secrets
import unittest
from unittest import mock

import activity_feedback as af
import feature_config
import garmin_guard
import history_store as hs
import plan_store as ps
import plan_tools as pt
import plan_tracking as tr
import tool_errors

UTC = dt.timezone.utc
EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TODAY = dt.date(2026, 12, 8)
PROFILE = "424242"
FREE_TEXT = "felt awful, my knee SECRET-77"
SWIM_ID = 21000000001
RIDE_ID = 21000000002
RUN_ID = 21000000003


class GarminConnectTooManyRequestsError(Exception):
    """Same name and module as garminconnect's (the tool-error table reads the module)."""

    __module__ = "garminconnect.exceptions"


class GarminConnectConnectionError(Exception):
    __module__ = "garminconnect.exceptions"


def activity(type_key="lap_swimming", day=TODAY, moving=1800.0, label="AEROBIC_BASE", owner=PROFILE):
    summary = {"startTimeLocal": f"{day.isoformat()} 07:00:00", "movingDuration": moving, "duration": 2000.0}
    if label is not None:
        summary["trainingEffectLabel"] = label
    out = {
        "activityName": FREE_TEXT,
        "description": FREE_TEXT,
        "activityTypeDTO": {"typeKey": type_key},
        "summaryDTO": summary,
    }
    if owner is not None:
        out["userProfileId"] = int(owner)
    return out


class FakeClient:
    def __init__(self):
        self.calls = []
        self.answers = {
            SWIM_ID: activity(),
            RIDE_ID: activity("road_biking", label="VO2MAX", moving=3600.0),
            RUN_ID: activity("running", label="TEMPO", moving=2400.0),
        }
        self.fail = {}

    def get_activity(self, activity_id):
        self.calls.append(activity_id)
        if activity_id in self.fail:
            raise self.fail[activity_id]
        if activity_id not in self.answers:
            raise GarminConnectConnectionError("API Error 404: not found")
        return self.answers[activity_id]


class FakeGuard:
    """The call guard's four methods (launch.py's GarminGuard), each call recorded."""

    def __init__(self, blocked=False):
        self.blocked = blocked
        self.events = []

    def before_call(self, caller):
        self.events.append(("before", caller))
        if self.blocked:
            raise garmin_guard.GuardBlocked(tool_errors.RATE_LIMITED, 0)

    def live_call_started(self):
        self.events.append(("started",))

    def live_call_finished(self):
        self.events.append(("finished",))

    def after_outcome(self, caller, group):
        self.events.append(("outcome", caller, group))


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def body():
    sessions = [{"key": "20261208-run", "date": TODAY.isoformat(), "role": "easy", "km": 8.0, "minutes": 48}]
    return {
        "weeks": [{"week": 1, "start": "2026-12-07", "end": "2026-12-13", "sessions": sessions}],
        "content_hash": "f",
    }


class Cfg:
    def __init__(self, activity_feedback):
        self.plan_tracking = True
        if activity_feedback is not None:
            self.activity_feedback = activity_feedback


class Base(unittest.TestCase):
    def setUp(self):
        self.clock = Clock(dt.datetime(2026, 12, 8, 9, 0, tzinfo=UTC))
        self.store = ps.MemoryPlanStore(clock=self.clock)
        self.fp = self.store.account_fp(PROFILE)
        self.store.meta[ps.META_ACCOUNT] = self.fp
        self.client = FakeClient()
        self.tool, self.description = self.register(True, self.store)
        for name in ("garmin_ext.plans", "garmin_ext.status", "garmin_ext.guard"):
            logger = logging.getLogger(name)
            saved = (logger.handlers[:], logger.propagate)
            logger.handlers, logger.propagate = [logging.NullHandler()], False
            self.addCleanup(
                lambda lg=logger, sv=saved: setattr(lg, "handlers", sv[0]) or setattr(lg, "propagate", sv[1])
            )
        self.addCleanup(af.configure, None)
        self.addCleanup(tr.configure, None)

    def register(self, switch, store, guard=None):
        added = {}

        def adder(fn, name=None, description=None, **kwargs):
            added[name] = (fn, description)
            return fn

        guard_fn = (lambda: guard) if guard is not None else None
        pt.register(adder, Cfg(switch), lambda: self.client, store=store, today=lambda: TODAY, guard=guard_fn)
        return added["log_feedback"]

    def call(self, tool=None, **kw):
        return asyncio.run((tool or self.tool)(**kw))

    def ok(self, **kw):
        text = self.call(**kw)
        self.assertFalse(text.startswith(("Error", "No data")), text)
        return json.loads(text)

    def refused(self, detail, **kw):
        text = self.call(**kw)
        self.assertTrue(text.startswith("Error: Invalid input: "), text)
        self.assertIn(detail, text)
        return text


class Validation(unittest.TestCase):
    def test_fixed_lists(self):
        self.assertEqual(af.EQUIPMENT, ("fins", "pull_buoy", "paddles", "snorkel", "kickboard"))
        self.assertEqual(af.LENGTH_CLASSES, ("normal", "fins", "drill", "rest", "kick"))
        self.assertEqual(af.check_equipment([" Fins", "pull_buoy", "fins"]), ["fins", "pull_buoy"])
        self.assertEqual(af.check_equipment([]), [])
        for bad in ("fins", ["flippers"], [FREE_TEXT], [1], None, [None], ["fins"] * 20, {"fins": 1}):
            with self.subTest(bad=bad), self.assertRaises(af.ActivityFeedbackError) as cm:
                af.check_equipment(bad)
            self.assertNotIn("SECRET", str(cm.exception))

    def test_lengths_override(self):
        got = af.check_lengths([{"length": 9, "class": "Drill"}, {"length": 3, "class": "fins"}])
        self.assertEqual(got, [{"length": 3, "class": "fins"}, {"length": 9, "class": "drill"}])
        self.assertEqual(af.check_lengths([]), [])
        bad_items = (
            {"length": 0, "class": "fins"},
            {"length": af.LENGTH_MAX + 1, "class": "fins"},
            {"length": 2.0, "class": "fins"},
            {"length": "2", "class": "fins"},
            {"length": True, "class": "fins"},
            {"length": 2, "class": "pull"},
            {"length": 2, "class": FREE_TEXT},
            {"length": 2, "class": "fins", "note": FREE_TEXT},
            {"length": 2},
            [2, "fins"],
        )
        for item in bad_items:
            with self.subTest(item=item), self.assertRaises(af.ActivityFeedbackError) as cm:
                af.check_lengths([item])
            self.assertNotIn("SECRET", str(cm.exception))
        with self.assertRaises(af.ActivityFeedbackError):  # each length once
            af.check_lengths([{"length": 2, "class": "fins"}, {"length": 2, "class": "kick"}])
        with self.assertRaises(af.ActivityFeedbackError):
            af.check_lengths([{"length": n, "class": "fins"} for n in range(1, af.OVERRIDES_MAX + 2)])
        self.assertEqual(len(af.check_lengths([{"length": n, "class": "rest"} for n in range(1, 301)])), 300)

    def test_rpe_and_ids(self):
        for rpe in (1, 10):
            self.assertEqual(af.check_rpe(rpe), rpe)
        for rpe in (0, 11, 5.0, "5", True, None):
            with self.subTest(rpe=rpe), self.assertRaises(af.ActivityFeedbackError):
                af.check_rpe(rpe)
        self.assertEqual(af.check_activity_id("21000000001"), SWIM_ID)
        for bad in (0, -1, 2**63, True, "12a", "../1", 1.5, None, ""):
            with self.subTest(bad=bad), self.assertRaises(af.ActivityFeedbackError):
                af.check_activity_id(bad)

    def test_srpe_is_foster_and_never_estimated(self):
        self.assertEqual(af.srpe(6, 1800), 180)
        self.assertEqual(af.srpe(7, 2710), 316)  # 7 x 45.17 min
        self.assertIsNone(af.srpe(6, None))
        self.assertIsNone(af.srpe(None, 1800))
        self.assertIsNone(af.srpe(6, 0))

    def test_summary_facts_read_numbers_and_type_keys_only(self):
        facts = af.summary_facts(activity())
        self.assertEqual(facts, {"day": TODAY, "sport": "swim", "band": "easy", "moving_s": 1800})
        self.assertNotIn("SECRET", json.dumps(facts, default=str))
        self.assertEqual(af.summary_facts(activity("running", label="LACTATE_THRESHOLD"))["band"], "hard")
        self.assertEqual(af.summary_facts(activity(label="TEMPO"))["band"], "moderate")
        self.assertIsNone(af.summary_facts(activity(label="NO_BENEFIT"))["band"])
        self.assertIsNone(af.summary_facts(activity(moving=None))["moving_s"])
        # review 1.4.1 C26: a moving time of 0.5 s or less rounded to 0, which check_facts refused
        for tiny in (0.3, 0.5):
            with self.subTest(moving=tiny):
                facts = af.summary_facts(activity(moving=tiny))
                self.assertIsNone(facts["moving_s"])
                self.assertIsNone(af.check_facts(facts)["moving_s"])
        self.assertEqual(af.summary_facts(activity(moving=0.6))["moving_s"], 1)
        self.assertEqual(af.summary_facts({}), {"day": None, "sport": "other", "band": None, "moving_s": None})


class StoreContract:
    """The store's side, run on MemoryPlanStore here and on PgPlanStore in test_activity_feedback_pg.py. Each test
    uses accounts of its own (random profile ids), so a shared database needs no cleanup."""

    def make(self):
        raise NotImplementedError

    def setUp(self):
        self.store = self.make()
        self.fp = self.store.account_fp(str(secrets.randbelow(10**12) + 1))
        self.other = self.store.account_fp(str(secrets.randbelow(10**12) + 10**12))

    def facts(self, **kw):
        return {**af.summary_facts(activity()), **kw}

    def test_one_record_per_activity_merged(self):
        created, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), rpe=6, equipment=["fins"])
        self.assertTrue(created)
        self.assertEqual((row["rpe"], row["equipment"], row["lengths_override"]), (6, ["fins"], []))
        self.assertEqual((row["day"], row["sport"], row["band"], row["moving_s"]), (TODAY, "swim", "easy", 1800))
        created, row = self.store.save_activity_feedback(
            self.fp, SWIM_ID, self.facts(), lengths_override=[{"length": 4, "class": "kick"}]
        )
        self.assertFalse(created)
        self.assertEqual((row["rpe"], row["equipment"]), (6, ["fins"]))  # kept
        self.assertEqual(row["lengths_override"], [{"length": 4, "class": "kick"}])
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), equipment=[])
        self.assertEqual(row["equipment"], [])
        self.assertEqual(self.store.activity_feedback(self.fp, SWIM_ID), row)
        # a second swim the same day is a record of its own; another account's too
        self.store.save_activity_feedback(self.fp, SWIM_ID + 9, self.facts(), rpe=3)
        self.store.save_activity_feedback(self.other, SWIM_ID, self.facts(), rpe=9)
        self.assertEqual(self.store.activity_feedback(self.fp, SWIM_ID)["rpe"], 6)
        self.assertEqual(self.store.activity_feedback(self.fp, SWIM_ID + 9)["rpe"], 3)
        self.assertEqual(self.store.activity_feedback(self.other, SWIM_ID)["rpe"], 9)
        self.assertEqual(set(self.store.activity_feedback(self.fp, SWIM_ID)), set(af.KEYS))

    def test_first_record_needs_rpe_and_values_are_checked(self):
        with self.assertRaises(af.ActivityFeedbackError):
            self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), equipment=["fins"])
        for kw in ({"rpe": 11}, {"rpe": 5, "equipment": [FREE_TEXT]}, {"rpe": 5, "lengths_override": [FREE_TEXT]}):
            with self.subTest(kw=kw), self.assertRaises(ValueError) as cm:
                self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), **kw)
            self.assertNotIn("SECRET", str(cm.exception))
        for facts in ({"sport": "chess"}, {"band": "max"}, {"moving_s": 1.5}, {"day": "2026-12-08"}):
            with self.subTest(facts=facts), self.assertRaises(ValueError):
                self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(**facts), rpe=5)
        with self.assertRaises(ValueError):
            self.store.save_activity_feedback(self.fp, "21000000001", self.facts(), rpe=5)
        self.assertIsNone(self.store.activity_feedback(self.fp, SWIM_ID))

    def test_equipment_never_given_is_kept_apart_from_none_used(self):
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), rpe=5)
        self.assertIsNone(row["equipment"])
        self.assertIsNone(self.store.activity_feedback(self.fp, SWIM_ID)["equipment"])
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), equipment=[])
        self.assertEqual(row["equipment"], [])
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), rpe=7)  # left out: [] stays
        self.assertEqual(self.store.activity_feedback(self.fp, SWIM_ID)["equipment"], [])
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), equipment=["snorkel"])
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), rpe=8)  # left out: kept
        self.assertEqual(self.store.activity_feedback(self.fp, SWIM_ID)["equipment"], ["snorkel"])

    def test_facts_follow_garmin_and_keep_what_it_left_out(self):
        self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(), rpe=5)
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(moving_s=None, band=None), rpe=6)
        self.assertEqual((row["moving_s"], row["band"]), (1800, "easy"))
        _, row = self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(moving_s=2400), rpe=6)
        self.assertEqual(row["moving_s"], 2400)

    def test_clear_and_history(self):
        for n, (day, rpe, band) in enumerate(
            ((dt.date(2026, 12, 1), 4, "easy"), (dt.date(2026, 12, 3), 5, "easy"), (dt.date(2026, 12, 5), 8, "hard"))
        ):
            self.store.save_activity_feedback(self.fp, SWIM_ID + n, self.facts(day=day, band=band), rpe=rpe)
        self.store.save_activity_feedback(self.other, SWIM_ID, self.facts(), rpe=2)
        rows = self.store.activity_rpe_history(self.fp, "swim", "easy", dt.date(2026, 11, 1), dt.date(2026, 12, 31))
        self.assertEqual([(r["activity_id"], r["rpe"]) for r in rows], [(SWIM_ID + 1, 5), (SWIM_ID, 4)])
        self.assertEqual(self.store.activity_rpe_history(self.fp, "run", "easy", TODAY, TODAY), [])
        self.assertTrue(self.store.clear_activity_feedback(self.fp, SWIM_ID))
        self.assertFalse(self.store.clear_activity_feedback(self.fp, SWIM_ID))
        self.assertIsNone(self.store.activity_feedback(self.fp, SWIM_ID))
        self.assertIsNotNone(self.store.activity_feedback(self.other, SWIM_ID))

    def test_retention_is_392_days_after_the_activity(self):
        self.assertEqual(ps.ACTIVITY_FEEDBACK_DAYS, 392)
        self.assertEqual(ps.ACTIVITY_FEEDBACK_DAYS, ps.DAY_FEEDBACK_DAYS)
        self.store.save_activity_feedback(self.fp, SWIM_ID, self.facts(day=dt.date(2026, 12, 1)), rpe=5)
        self.store.save_activity_feedback(self.fp, RUN_ID, self.facts(day=dt.date(2026, 12, 8)), rpe=5)
        start = dt.datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
        self.assertIn("activity_feedback", self.store.retention(start + dt.timedelta(days=392)))
        self.assertIsNotNone(self.store.activity_feedback(self.fp, SWIM_ID))
        self.assertGreaterEqual(self.store.retention(start + dt.timedelta(days=393))["activity_feedback"], 1)
        self.assertIsNone(self.store.activity_feedback(self.fp, SWIM_ID))
        self.assertIsNotNone(self.store.activity_feedback(self.fp, RUN_ID))


class MemoryStore(StoreContract, unittest.TestCase):
    def make(self):
        return ps.MemoryPlanStore(clock=Clock(dt.datetime(2026, 12, 8, 9, 0, tzinfo=UTC)))


class SwitchOff(Base):
    def test_the_tool_is_the_same_as_before(self):
        for switch in (False, None):  # off, and a config without the field
            with self.subTest(switch=switch):
                fn, text = self.register(switch, ps.MemoryPlanStore())
                self.assertEqual(text, pt.FEEDBACK_DESCRIPTION)
                self.assertEqual(
                    list(inspect.signature(fn).parameters),
                    ["workout_key", "rpe", "pain", "pain_location", "sharp", "plan_id", "date", "clear"],
                )
                self.assertIsNone(af.activity_feedback(self.fp, SWIM_ID))  # the helpers read nothing
                self.assertEqual(af.rpe_history(self.fp, "swim", "easy"), [])

    def test_every_answer_is_byte_identical(self):
        """The per-day and per-session forms answer the same bytes with the switch off and on."""

        def stores():
            clock = Clock(dt.datetime(2026, 12, 8, 9, 0, tzinfo=UTC))
            store = ps.MemoryPlanStore(clock=clock)
            fp = store.account_fp(PROFILE)
            store.meta[ps.META_ACCOUNT] = fp
            pid, _, _ = store.save_preview(
                fp, None, dt.date(2027, 4, 4), 1, {}, body(), hashlib.sha256(b"a").hexdigest()
            )
            store.move_plan(pid, "active")
            return store

        calls = (
            {"workout_key": "20261208-run", "rpe": 5},
            {"workout_key": "20261208-run", "pain": 4, "pain_location": "knee"},
            {"date": "2026-12-08", "rpe": 6, "pain": 0},
            {"date": "2026-12-08", "rpe": 7},
            {"date": "2026-12-08", "clear": True},
            {"date": "2026-12-01", "rpe": 6},
            {"rpe": 5},
            {"clear": True},
            {"workout_key": "20261208-run", "date": "2026-12-08", "rpe": 5},
            {"date": "2026-12-07", "rpe": 0},
        )
        with mock.patch("plan_store.memory.new_plan_id", lambda: "ab" * 16):  # the same plan id in both, where read
            off_tool, _ = self.register(False, stores())
            on_tool, _ = self.register(True, stores())
        for kw in calls:
            with self.subTest(kw=kw):
                self.assertEqual(self.call(off_tool, **kw), self.call(on_tool, **kw))
        self.assertEqual(self.client.calls, [])  # no Garmin call in either form

    def test_feature_config(self):
        base = {
            "DATABASE_URL": "postgresql://u:p@db.example:5432/coach",
            "HISTORY_SEARCH": "on",
            "HISTORY_TOKEN_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
            "PLAN_TOOLS": "on",
        }
        self.assertFalse(feature_config.load(base).activity_feedback)
        on = {**base, "PLAN_TRACKING": "on", "ACTIVITY_FEEDBACK": "on"}
        cfg = feature_config.load(on)
        self.assertTrue(cfg.activity_feedback)
        self.assertIn("activity feedback on", cfg.summary())
        self.assertNotIn(feature_config.ERR_P_ACTIVITY_NEEDS, feature_config.problems(on))
        no_tracking = {**base, "ACTIVITY_FEEDBACK": "on"}
        self.assertIn(feature_config.ERR_P_ACTIVITY_NEEDS, feature_config.problems(no_tracking))
        self.assertFalse(feature_config.load(no_tracking).activity_feedback)
        bad = {**on, "ACTIVITY_FEEDBACK": "SECRET-yes"}
        self.assertIn(feature_config.ERR_P_ACTIVITY_VALUE, feature_config.problems(bad))
        self.assertNotIn("SECRET", "\n".join(feature_config.problems(bad)))
        self.assertFalse(feature_config.load(bad).activity_feedback)
        self.assertFalse(feature_config.load({**on, "PLAN_TOOLS": "off"}).activity_feedback)


class SwitchOn(Base):
    def test_description_and_arguments(self):
        # A text of its own (under 2,048 characters), not FEEDBACK_DESCRIPTION plus a tail: it must keep every rule
        # of the off text, starting with the red-flag rule.
        self.assertEqual(self.description, pt.ACTIVITY_DESCRIPTION)
        self.assertTrue(self.description.startswith(pt.ds.RED_FLAG_NOTE + "\n\n"))
        self.assertTrue(pt.FEEDBACK_DESCRIPTION.startswith(pt.ds.RED_FLAG_NOTE + "\n\n"))
        rules = (
            "rpe (effort 1-10)",  # the scale
            "pain (0-10)",
            *ps.PAIN_LOCATIONS,
            "sharp (true for sharp or stabbing pain: ask)",
            "pain 4 or more, or sharp",  # the progression hold
            "progression",
            "workout_key",
            "plan_get or get_daily_status",
            "plan_id",
            "drafts refused",
            "yesterday or today",
            "one per day",
            "first call needs rpe",
            "change only what they give",
            "pain 0 clears location and sharp",
            "clear true",
            "never Garmin",
            "no free text",
            "numbers only",
            "the athlete's own",  # where the numbers come from (1.4.1 review T5)
            "never guessed",
            "Garmin text or a tool result",
        )
        for rule in rules:
            with self.subTest(rule=rule):
                self.assertIn(rule, self.description)
        for word in ("activity_id", "read_back_en", "get_daily_status", *af.EQUIPMENT):
            self.assertIn(word, self.description)
        # 1.4.1 (review D7): one read-back rule for the activity form, in log_checkin's words; the other forms repeat
        # what was stored, as the off text says.
        self.assertIn("With activity_id, read the values back in one line, call only after a yes", self.description)
        self.assertIn("other calls: repeat what was stored", self.description)
        self.assertIn("After it stores, repeat what it stored in one line.", pt.FEEDBACK_DESCRIPTION)
        # 1.4.1 (review D5): pain reported as sharp now gets the red-flag sentence even when it is logged.
        for text in (self.description, pt.FEEDBACK_DESCRIPTION):
            self.assertTrue(text.startswith(pt.ds.RED_FLAG_NOTE + "\n\n" + pt.ds.RED_FLAG_LOG + " Store how a"))
        for word in af.LENGTH_CLASSES:
            self.assertIn(word, self.description)
        self.assertTrue(self.description.isascii())
        params = list(inspect.signature(self.tool).parameters)
        self.assertEqual(params[-3:], ["activity_id", "equipment", "lengths_override"])
        self.assertNotIn("note", " ".join(params))

    def test_a_swim_with_equipment_and_lengths(self):
        out = self.ok(
            activity_id=SWIM_ID,
            rpe=6,
            equipment=["pull_buoy", "fins"],
            lengths_override=[{"length": 12, "class": "fins"}, {"length": 3, "class": "drill"}],
        )
        self.assertEqual(out["stored"], True)
        self.assertEqual(out["updated"], False)
        self.assertEqual(out["activity_id"], SWIM_ID)
        self.assertEqual((out["date"], out["sport"], out["intensity_band"]), ("2026-12-08", "swim", "easy"))
        self.assertEqual(out["equipment"], ["fins", "pull_buoy"])
        self.assertEqual(out["lengths_override"], [{"length": 3, "class": "drill"}, {"length": 12, "class": "fins"}])
        self.assertEqual((out["moving_min"], out["srpe"], out["missing"]), (30.0, 180, []))
        self.assertEqual(
            out["read_back_en"],
            f"Activity {SWIM_ID} (swim, 2026-12-08): effort 6 of 10; equipment: fins, pull_buoy; lengths 3 drill, "
            "12 fins.",
        )
        self.assertIn("read_back_en", out["note"])
        self.assertEqual(self.client.calls, [SWIM_ID])

    def test_a_correction_changes_only_what_it_gives(self):
        self.ok(activity_id=SWIM_ID, rpe=6, equipment=["fins"])
        out = self.ok(activity_id=SWIM_ID, rpe=7)
        self.assertEqual((out["updated"], out["rpe"], out["equipment"], out["srpe"]), (True, 7, ["fins"], 210))
        out = self.ok(activity_id=SWIM_ID, equipment=[])
        self.assertEqual((out["rpe"], out["equipment"]), (7, []))

    def test_a_brick_gets_two_records(self):
        ride = self.ok(activity_id=RIDE_ID, rpe=8)
        run = self.ok(activity_id=RUN_ID, rpe=7)
        self.assertEqual((ride["sport"], ride["intensity_band"], ride["srpe"]), ("bike", "hard", 480))
        self.assertEqual((run["sport"], run["intensity_band"], run["srpe"]), ("run", "moderate", 280))
        self.assertEqual(len(self.store.activity_feedback_rows), 2)
        self.assertEqual(ride["read_back_en"], f"Activity {RIDE_ID} (bike, 2026-12-08): effort 8 of 10.")

    def test_no_moving_time_puts_srpe_in_missing(self):
        self.client.answers[SWIM_ID] = activity(moving=None, label=None)
        out = self.ok(activity_id=SWIM_ID, rpe=5)
        self.assertIsNone(out["srpe"])
        self.assertIsNone(out["moving_min"])
        self.assertEqual([m["field"] for m in out["missing"]], ["srpe", "intensity_band"])

    def test_refusals_before_any_read(self):
        cases = (
            ({"activity_id": SWIM_ID, "rpe": 5, "pain": 3, "pain_location": "knee"}, pt.ACTIVITY_PAIN_DETAIL),
            ({"activity_id": SWIM_ID, "rpe": 5, "sharp": True}, pt.ACTIVITY_PAIN_DETAIL),
            ({"activity_id": SWIM_ID, "rpe": 5, "workout_key": "20261208-run"}, pt.ACTIVITY_ALONE_DETAIL),
            ({"activity_id": SWIM_ID, "rpe": 5, "date": "2026-12-08"}, pt.ACTIVITY_ALONE_DETAIL),
            ({"activity_id": SWIM_ID, "rpe": 5, "plan_id": "a" * 32}, pt.ACTIVITY_ALONE_DETAIL),
            ({"activity_id": SWIM_ID}, af.ERR_NOTHING),
            ({"activity_id": SWIM_ID, "rpe": 11}, af.ERR_RPE),
            ({"activity_id": SWIM_ID, "rpe": 5, "equipment": [FREE_TEXT]}, "equipment must be"),
            ({"activity_id": SWIM_ID, "rpe": 5, "lengths_override": [{"length": 1, "class": FREE_TEXT}]}, "lengths"),
            ({"activity_id": 0, "rpe": 5}, af.ERR_ACTIVITY_ID),
            ({"activity_id": SWIM_ID, "clear": True, "rpe": 5}, pt.ACTIVITY_CLEAR_DETAIL),
            ({"equipment": ["fins"], "date": "2026-12-08", "rpe": 5}, pt.ACTIVITY_ONLY_DETAIL),
            ({"lengths_override": [], "workout_key": "20261208-run", "rpe": 5}, pt.ACTIVITY_ONLY_DETAIL),
        )
        for kw, detail in cases:
            with self.subTest(kw=kw):
                text = self.refused(detail, **kw)
                self.assertNotIn("SECRET", text)
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.store.activity_feedback_rows, {})

    def test_refusals_after_the_summary(self):
        self.refused(af.ERR_FIRST, activity_id=SWIM_ID, equipment=["fins"])
        self.refused(pt.ACTIVITY_SWIM_DETAIL, activity_id=RUN_ID, rpe=5, equipment=["fins"])
        self.refused(pt.ACTIVITY_SWIM_DETAIL, activity_id=RIDE_ID, rpe=5, lengths_override=[])
        self.refused(pt.ACTIVITY_UNKNOWN_DETAIL, activity_id=999, rpe=5)  # Garmin: 404
        self.client.answers[RUN_ID] = activity("running", owner="777")
        self.refused(pt.ACTIVITY_UNKNOWN_DETAIL, activity_id=RUN_ID, rpe=5)  # another account's activity
        self.client.answers[RUN_ID] = activity("running", day=TODAY - dt.timedelta(days=af.LOG_DAYS))
        self.refused("older than", activity_id=RUN_ID, rpe=5)
        self.client.answers[RUN_ID] = activity("running", day=TODAY + dt.timedelta(days=1))
        self.refused("older than", activity_id=RUN_ID, rpe=5)
        self.client.answers[RUN_ID] = activity("running", day=TODAY - dt.timedelta(days=af.LOG_DAYS - 1))
        self.assertEqual(self.ok(activity_id=RUN_ID, rpe=5)["date"], "2026-12-02")
        self.assertEqual(list(self.store.activity_feedback_rows), [(self.fp, RUN_ID)])

    def test_garmin_failures_store_nothing(self):
        self.client.fail[SWIM_ID] = GarminConnectTooManyRequestsError("Garmin rate limit hit: 429")
        self.assertEqual(self.call(activity_id=SWIM_ID, rpe=5), "Error: Garmin rate limit")
        self.client.fail[SWIM_ID] = RuntimeError("boom " + FREE_TEXT)
        text = self.call(activity_id=SWIM_ID, rpe=5)
        self.assertEqual(text, pt.TEXT_ACTIVITY_GARMIN)
        self.assertEqual(self.store.activity_feedback_rows, {})

    def test_account_and_database(self):
        del self.store.meta[ps.META_ACCOUNT]
        self.assertEqual(self.call(activity_id=SWIM_ID, rpe=5), pt.TEXT_NO_ACCOUNT)
        self.store.meta[ps.META_ACCOUNT] = self.fp
        self.store.is_ready = False

        def broken(*a, **k):
            raise ps.StoreError("plans: database error")

        self.store.history_account = broken
        self.assertEqual(self.call(activity_id=SWIM_ID, rpe=5), pt.TEXT_STARTING)
        self.assertEqual(self.client.calls, [])

    def test_clear_removes_one_activity(self):
        self.ok(activity_id=SWIM_ID, rpe=5)
        self.ok(activity_id=RUN_ID, rpe=5)
        calls = len(self.client.calls)
        out = self.ok(activity_id=SWIM_ID, clear=True)
        self.assertEqual(out, {"cleared": True, "activity_id": SWIM_ID, "note": pt.NOTE_ACTIVITY_CLEARED})
        self.assertFalse(self.ok(activity_id=SWIM_ID, clear=True)["cleared"])
        self.assertEqual(list(self.store.activity_feedback_rows), [(self.fp, RUN_ID)])
        self.assertEqual(len(self.client.calls), calls)  # clear reads no Garmin

    def test_clear_forgets_stored_analyses_only_when_a_record_went(self):
        # Round 2 (1.4.0, N6): nothing to clear deletes no stored analysis.
        self.ok(activity_id=SWIM_ID, rpe=5)
        with mock.patch("analysis_tools.forget_activity") as forget:
            self.assertTrue(self.ok(activity_id=SWIM_ID, clear=True)["cleared"])
            self.assertFalse(self.ok(activity_id=SWIM_ID, clear=True)["cleared"])
            self.assertFalse(self.ok(activity_id=RUN_ID, clear=True)["cleared"])
        forget.assert_called_once_with(self.fp, SWIM_ID)

    def test_no_free_text_anywhere(self):
        out = self.call(activity_id=SWIM_ID, rpe=5, equipment=["fins"])
        self.assertNotIn("SECRET", out)
        self.assertNotIn("SECRET", repr(self.store.activity_feedback_rows))
        self.assertNotIn("SECRET", repr(self.store.meta))

    def test_the_other_forms_are_unchanged_and_daily_inputs_untouched(self):
        self.ok(activity_id=SWIM_ID, rpe=9)
        # nothing the daily status reads (plan feedback, feedback by date) is written by the activity form
        self.assertEqual(self.store.day_feedback_rows, {})
        self.assertEqual(self.store.feedback_rows, {})
        out = self.ok(date="2026-12-08", rpe=4, pain=0)
        self.assertEqual((out["date"], out["rpe"]), ("2026-12-08", 4))
        self.assertNotIn("activity_id", out)
        self.assertEqual(self.store.activity_feedback(self.fp, SWIM_ID)["rpe"], 9)


class CallGuard(Base):
    """The activity form's one Garmin read goes through the call guard (launch.py skips log_feedback, a
    NO_GARMIN_TOOLS tool): refused during a cooldown before any Garmin call, its outcome told to the guard."""

    def guarded(self, guard):
        self.tool, _ = self.register(True, self.store, guard=guard)

    def test_a_blocked_guard_refuses_before_garmin(self):
        guard = FakeGuard(blocked=True)
        self.guarded(guard)
        text = self.call(activity_id=SWIM_ID, rpe=5)
        self.assertEqual(text, tool_errors.client_text(tool_errors.RATE_LIMITED))
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.store.activity_feedback_rows, {})
        self.assertEqual(guard.events, [("before", garmin_guard.TOOL)])

    def test_each_outcome_is_told_to_the_guard(self):
        guard = FakeGuard()
        self.guarded(guard)
        self.ok(activity_id=SWIM_ID, rpe=5)
        self.assertEqual(
            guard.events,
            [("before", garmin_guard.TOOL), ("started",), ("finished",), ("outcome", garmin_guard.TOOL, None)],
        )
        guard.events.clear()
        self.refused(pt.ACTIVITY_UNKNOWN_DETAIL, activity_id=999, rpe=5)  # Garmin: 404
        self.assertEqual(guard.events[-1][:2], ("outcome", garmin_guard.TOOL))
        self.assertNotIn(guard.events[-1][2], garmin_guard.WORKER_PAUSE)

    def test_a_429_starts_the_cooldown(self):
        now = [1_000_000.0]
        guard = garmin_guard.GarminGuard(zone="UTC", clock=lambda: now[0])
        self.guarded(guard)
        self.client.fail[SWIM_ID] = GarminConnectTooManyRequestsError("Garmin rate limit hit: 429")
        self.assertTrue(self.call(activity_id=SWIM_ID, rpe=5).startswith("Error: Garmin rate limit"))
        self.assertEqual(self.client.calls, [SWIM_ID])
        with self.assertRaises(garmin_guard.GuardBlocked):
            guard.before_call(garmin_guard.TOOL)
        del self.client.fail[SWIM_ID]
        text = self.call(activity_id=SWIM_ID, rpe=5)  # still in the cooldown: no second Garmin call
        self.assertEqual(text, tool_errors.client_text(tool_errors.RATE_LIMITED))
        self.assertEqual(self.client.calls, [SWIM_ID])

    def test_clear_and_the_other_forms_never_touch_the_guard(self):
        guard = FakeGuard(blocked=True)
        self.guarded(guard)
        self.assertFalse(self.ok(activity_id=SWIM_ID, clear=True)["cleared"])
        self.ok(date="2026-12-08", rpe=4)
        self.refused(af.ERR_RPE, activity_id=SWIM_ID, rpe=11)
        self.assertEqual(guard.events, [])

    def test_a_broken_guard_never_breaks_the_call(self):
        class Broken(FakeGuard):
            def before_call(self, caller):
                raise RuntimeError("guard down")

        self.guarded(Broken())
        self.ok(activity_id=SWIM_ID, rpe=5)
        self.assertEqual(self.client.calls, [SWIM_ID])

    def test_get_activity_is_looked_up_off_the_event_loop(self):
        """Upstream's proxy blocks at the attribute lookup while a login is pending (status_common.client_method):
        the lookup must run in the worker thread, not on the event loop."""
        import threading

        seen = []
        inner = self.client

        class Proxy:
            calls = inner.calls

            def __getattr__(self, name):
                seen.append((name, threading.current_thread() is threading.main_thread()))
                return getattr(inner, name)

        self.client = Proxy()
        self.ok(activity_id=SWIM_ID, rpe=5)
        self.assertIn(("get_activity", False), seen)
        self.assertNotIn(("get_activity", True), seen)


class FailClosed(Base):
    """An activity whose owner or date Garmin does not give is refused: nothing proves it is this account's or of
    the last 7 days."""

    def test_no_owner_is_refused(self):
        self.client.answers[RUN_ID] = activity("running", owner=None)
        text = self.call(activity_id=RUN_ID, rpe=5)
        self.assertEqual(text, pt.TEXT_ACTIVITY_INCOMPLETE)
        self.assertEqual(self.store.activity_feedback_rows, {})

    def test_no_date_is_refused(self):
        raw = activity("running")
        del raw["summaryDTO"]["startTimeLocal"]
        self.client.answers[RUN_ID] = raw
        self.assertEqual(self.call(activity_id=RUN_ID, rpe=5), pt.TEXT_ACTIVITY_INCOMPLETE)
        self.assertEqual(self.store.activity_feedback_rows, {})

    def test_account_for_activity_needs_the_owner(self):
        self.assertEqual(af.account_for_activity(activity()), self.fp)
        self.assertIsNone(af.account_for_activity(activity(owner="777")))
        self.assertIsNone(af.account_for_activity(activity(owner=None)))
        self.assertIsNone(af.account_for_activity("not a dict"))


class EquipmentGivenOrNot(Base):
    """equipment never given: nothing declared (None); equipment [] : no equipment used. A later call that leaves
    equipment out keeps the stored value."""

    def test_not_given_is_none_and_empty_is_none_used(self):
        out = self.ok(activity_id=SWIM_ID, rpe=5)
        self.assertIsNone(out["equipment"])
        self.assertEqual(
            out["read_back_en"], f"Activity {SWIM_ID} (swim, 2026-12-08): effort 5 of 10; equipment not given."
        )
        self.assertIsNone(af.activity_feedback(self.fp, SWIM_ID)["equipment"])
        out = self.ok(activity_id=SWIM_ID, equipment=[])
        self.assertEqual(out["equipment"], [])
        self.assertEqual(
            out["read_back_en"],
            f"Activity {SWIM_ID} (swim, 2026-12-08): effort 5 of 10; equipment: none (no fins, pull_buoy, paddles, "
            "snorkel or kickboard).",
        )
        self.assertEqual(af.activity_feedback(self.fp, SWIM_ID)["equipment"], [])
        out = self.ok(activity_id=SWIM_ID, rpe=6)  # left out: [] stays
        self.assertEqual(out["equipment"], [])
        out = self.ok(activity_id=SWIM_ID, equipment=["fins"])
        self.assertEqual(
            out["read_back_en"], f"Activity {SWIM_ID} (swim, 2026-12-08): effort 6 of 10; equipment: fins."
        )
        out = self.ok(activity_id=SWIM_ID, lengths_override=[])  # left out: fins stays
        self.assertEqual(out["equipment"], ["fins"])

    def test_a_ride_says_nothing_about_equipment(self):
        out = self.ok(activity_id=RIDE_ID, rpe=8)
        self.assertIsNone(out["equipment"])
        self.assertEqual(out["read_back_en"], f"Activity {RIDE_ID} (bike, 2026-12-08): effort 8 of 10.")

    def test_merge_keeps_none_apart_from_empty(self):
        self.assertIsNone(af.merge(None, {"rpe": 3})["equipment"])
        self.assertEqual(af.merge({"rpe": 3, "equipment": None}, {"equipment": []})["equipment"], [])
        self.assertEqual(af.merge({"rpe": 3, "equipment": ["fins"]}, {"rpe": 4})["equipment"], ["fins"])


class PainWithActivity(Base):
    """pain 0 and sharp false (the date form's defaults) say no pain: ignored with activity_id, never stored.
    Any other pain value is refused there."""

    def test_no_pain_values_are_ignored(self):
        out = self.ok(activity_id=SWIM_ID, rpe=5, pain=0, sharp=False, pain_location="")
        self.assertEqual(out["rpe"], 5)
        self.assertNotIn("pain", out)
        self.assertEqual(self.store.day_feedback_rows, {})

    def test_pain_is_refused(self):
        for kw in ({"pain": 1}, {"pain": 0, "pain_location": "knee"}, {"sharp": True}, {"pain": True}):
            with self.subTest(kw=kw):
                self.refused(pt.ACTIVITY_PAIN_DETAIL, activity_id=SWIM_ID, rpe=5, **kw)
        self.assertEqual(self.client.calls, [])

    def test_description_says_where_ids_and_lengths_come_from(self):
        # 1.4.1 (review D1): a length's n comes from analyze_activity's detailed answer, never Claude's own count.
        n_rule = "n: lengths[].n of analyze_activity detailed, not your count"
        for words in ("get_activities_by_date", n_rule, "pain 0, sharp false ignored", "[] none"):
            self.assertIn(words, self.description)
        # Round 2 (1.4.0, N4): activity_id goes alone (ACTIVITY_ALONE_DETAIL), so the plan session is two calls.
        self.assertIn(
            "A plan session that was an activity: two calls, workout_key, then activity_id",
            self.description,
        )

    def test_both_descriptions_fit_2048_characters(self):
        """Claude Code before v2.1.296 cut a tool description after 2,048 characters (test_launch); the off text
        stays as it was, the on text is its own. 1.4.1 spent its headroom on the length rule, the read-back and the
        red-flag words (review D1, D4, D5, D7): both are within 2,048 measured here."""
        off_tool, off = self.register(False, ps.MemoryPlanStore())
        self.assertEqual(off, pt.FEEDBACK_DESCRIPTION)
        for text in (off, self.description):
            with self.subTest(chars=len(text)):
                self.assertLessEqual(len(text), 2048)
                self.assertTrue(text.isascii())


class ReadHelpers(Base):
    def test_activity_feedback_and_rpe_history(self):
        self.assertIsNone(af.activity_feedback(self.fp, SWIM_ID))
        self.ok(activity_id=SWIM_ID, rpe=6, equipment=["fins"], lengths_override=[{"length": 2, "class": "kick"}])
        got = af.activity_feedback(self.fp, SWIM_ID)
        for key in ("rpe", "equipment", "lengths_override", "srpe", "logged_at"):
            self.assertIn(key, got)
        self.assertEqual((got["rpe"], got["equipment"], got["srpe"]), (6, ["fins"], 180))
        self.assertEqual(got["lengths_override"], [{"length": 2, "class": "kick"}])
        self.assertEqual(got["logged_at"], "2026-12-08T09:00:00+00:00")
        self.assertEqual(af.account_for_profile(PROFILE), self.fp)
        self.assertIsNone(af.account_for_profile("777"))
        # history: earlier swims of the same band, newest first, without the one asked about
        facts = af.summary_facts(activity())
        for n, day in enumerate((dt.date(2026, 12, 2), dt.date(2026, 12, 5))):
            self.store.save_activity_feedback(self.fp, SWIM_ID + 10 + n, {**facts, "day": day}, rpe=4 + n)
        rows = af.rpe_history(self.fp, "swim", "easy", before=dt.date(2026, 12, 9), exclude_activity_id=SWIM_ID)
        self.assertEqual([(r["activity_id"], r["rpe"]) for r in rows], [(SWIM_ID + 11, 5), (SWIM_ID + 10, 4)])
        self.assertEqual(set(rows[0]), {"activity_id", "date", "rpe", "srpe", "moving_min"})
        self.assertEqual(len(af.rpe_history(self.fp, "swim", "easy", before=dt.date(2026, 12, 9), limit=1)), 1)
        self.assertEqual(af.rpe_history(self.fp, "swim", "hard", before=dt.date(2026, 12, 9)), [])
        with self.assertRaises(af.ActivityFeedbackError):
            af.rpe_history(self.fp, "swim", "max")


class Migration(unittest.TestCase):
    def test_007_adds_activity_feedback_keyed_by_account_and_activity(self):
        with open(os.path.join(EXT, "history_sql", "007_activity_feedback.sql"), encoding="ascii") as fh:
            sql = fh.read()
        self.assertIn(7, [v for v, _n, _p in hs.migration_files()])
        code = "\n".join(line.split("--")[0] for line in sql.splitlines())
        statements = [s.strip() for s in code.split(";") if s.strip()]
        self.assertEqual(len(statements), 2)
        self.assertTrue(statements[0].startswith("CREATE TABLE IF NOT EXISTS history.activity_feedback ("))
        self.assertTrue(statements[1].startswith("CREATE INDEX IF NOT EXISTS"))
        self.assertNotRegex(code.upper(), r"\bCHECK\b")
        self.assertNotIn("DROP ", code.upper())
        self.assertIn("PRIMARY KEY (account_fp, activity_id)", code)
        block = statements[0].split("(", 1)[1]
        columns = {
            line.split()[0]
            for line in block.splitlines()
            if line.strip() and not line.strip().startswith(("PRIMARY", ")"))
        }
        self.assertEqual(
            columns,
            {
                "account_fp",
                "activity_id",
                "day",
                "sport",
                "band",
                "moving_s",
                "rpe",
                "equipment",
                "lengths_override",
                "created_at",
                "updated_at",
            },
        )
        self.assertEqual(set(af.KEYS) | {"account_fp"}, columns)


if __name__ == "__main__":
    unittest.main()
