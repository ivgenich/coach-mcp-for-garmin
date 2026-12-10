"""plan_store: one contract suite on MemoryPlanStore and, with COACH_TEST_DATABASE_URL, on PgPlanStore.

Standard library only for the memory leg; the Postgres leg needs psycopg and a Postgres (CI's pgvector
service), where history_store's migrations create the plan tables (003).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import importlib.util
import os
import re
import time
import unittest

import garmin_paths
import history_store as hs
import plan_store as ps

DB_URL = os.environ.get("COACH_TEST_DATABASE_URL", "").strip()
HAVE_PSYCOPG = importlib.util.find_spec("psycopg") is not None
PG_SKIP = "needs psycopg and COACH_TEST_DATABASE_URL (Postgres with pgvector)"
RACE = dt.date(2027, 3, 5)
EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test


def h(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Clock:
    def __init__(self):
        self.now = dt.datetime(2026, 11, 25, 8, 0, tzinfo=dt.timezone.utc)

    def __call__(self):
        return self.now


class StoreContract:
    """Every PlanStore passes these."""

    def make(self):
        raise NotImplementedError

    def later(self):
        raise NotImplementedError

    def set_meta(self, key, value):
        raise NotImplementedError

    def test_meta_keys_are_history_stores(self):
        self.assertEqual(
            (ps.META_SALT, ps.META_ACCOUNT, ps.META_MISMATCH), (hs.META_SALT, hs.META_ACCOUNT, hs.META_MISMATCH)
        )

    def setUp(self):
        self.store = self.make()
        self.fp = self.store.account_fp("123456")

    def save(self, plan_id=None, content="a", fp=None, race=RACE):
        return self.store.save_preview(
            fp or self.fp,
            plan_id,
            race,
            1,
            {"race_date": race.isoformat()},
            {"weeks": [], "content": content},
            h(content),
        )

    def test_fingerprint_is_stable_and_one_way(self):
        self.assertRegex(self.fp, r"^[0-9a-f]{64}$")
        self.assertEqual(self.store.account_fp(123456), self.fp)
        self.assertNotEqual(self.store.account_fp("654321"), self.fp)
        self.assertNotIn("123456", self.fp)

    def test_first_preview_makes_a_draft(self):
        pid, version, changed = self.save()
        self.assertRegex(pid, r"^[0-9a-f]{32}$")
        self.assertEqual((version, changed), (1, True))
        row = self.store.get_plan(self.fp, pid)
        self.assertEqual(row["status"], "draft")
        self.assertEqual(row["current_version"], 1)
        self.assertEqual(row["version_row"]["body"]["content"], "a")
        self.assertEqual(row["version_row"]["rules_version"], 1)

    def test_same_content_stores_nothing_new(self):
        pid, _, _ = self.save()
        self.assertEqual(self.save(pid), (pid, 1, False))
        pid2, version, changed = self.save(pid, "b")
        self.assertEqual((pid2, version, changed), (pid, 2, True))
        self.assertEqual(self.store.get_plan(self.fp, pid)["version_row"]["body"]["content"], "b")

    def test_same_content_stores_a_missing_basis_once(self):
        # a plan stored before plan_basis: the first rebuild with the same weeks stores its basis on that version
        # (no new version), and a later basis never replaces it
        pid, _, _ = self.save()
        body = {"weeks": [], "content": "a", "basis": {"km0_m": 40000.0}}
        self.assertEqual(
            self.store.save_preview(self.fp, pid, RACE, 1, {"race_date": RACE.isoformat()}, body, h("a")),
            (pid, 1, False),
        )
        row = self.store.get_plan(self.fp, pid)["version_row"]
        self.assertEqual(row["body"]["basis"], {"km0_m": 40000.0})
        self.assertEqual((row["body"]["content"], row["content_hash"]), ("a", h("a")))
        body["basis"] = {"km0_m": 1.0}
        self.assertEqual(
            self.store.save_preview(self.fp, pid, RACE, 1, {"race_date": RACE.isoformat()}, body, h("a")),
            (pid, 1, False),
        )
        self.assertEqual(self.store.get_plan(self.fp, pid)["version_row"]["body"]["basis"], {"km0_m": 40000.0})

    def test_same_content_keeps_the_draft_alive(self):
        pid, _, _ = self.save()
        before = self.store.get_plan(self.fp, pid)["updated_at"]
        self.later()
        self.assertEqual(self.save(pid), (pid, 1, False))
        self.assertGreater(self.store.get_plan(self.fp, pid)["updated_at"], before)

    def test_plans_are_read_per_account(self):
        other = self.store.account_fp("654321")
        mine, _, _ = self.save(content="a")
        self.assertIsNone(self.store.get_plan(other))
        self.assertIsNone(self.store.get_plan(other, mine))
        theirs, _, _ = self.save(content="b", fp=other)
        self.assertEqual(self.store.get_plan(other)["plan_id"], theirs)
        self.assertEqual(self.store.get_plan(self.fp)["plan_id"], mine)
        self.assertIsNone(self.store.get_plan(self.fp, theirs))
        self.assertEqual(self.store.get_plan(self.fp, mine)["account_fp"], self.fp)
        with self.assertRaises(ValueError):
            self.store.get_plan("short")

    def test_history_account(self):
        self.assertIsNone(self.store.history_account())
        self.set_meta(hs.META_ACCOUNT, self.fp)
        self.assertEqual(self.store.history_account(), self.fp)
        self.set_meta(hs.META_MISMATCH, "yes")
        self.assertIsNone(self.store.history_account())
        self.set_meta(hs.META_MISMATCH, "no")
        self.assertEqual(self.store.history_account(), self.fp)
        self.set_meta(hs.META_ACCOUNT, "not-a-fingerprint")
        self.assertIsNone(self.store.history_account())

    def test_latest_open_plan_without_an_id(self):
        self.assertIsNone(self.store.get_plan(self.fp))
        first, _, _ = self.save(content="x")
        latest = self.store.get_plan(self.fp)
        self.assertEqual(latest["plan_id"], first)

    def test_unknown_or_foreign_plan(self):
        pid, _, _ = self.save()
        with self.assertRaises(ps.PlanNotFound):
            self.save("0" * 32, "c")
        with self.assertRaises(ps.PlanNotFound):
            self.save(pid, "c", fp=self.store.account_fp("999"))
        self.assertIsNone(self.store.get_plan(self.fp, "f" * 32))

    def test_values_are_checked_before_any_sql(self):
        for args in (
            ("short", None, RACE, 1, {}, {}, h("a")),
            (self.fp, "not-hex", RACE, 1, {}, {}, h("a")),
            (self.fp, None, "2027-03-05", 1, {}, {}, h("a")),
            (self.fp, None, RACE, 0, {}, {}, h("a")),
            (self.fp, None, RACE, True, {}, {}, h("a")),
            (self.fp, None, RACE, 1, [], {}, h("a")),
            (self.fp, None, RACE, 1, {}, {"x": float("nan")}, h("a")),
            (self.fp, None, RACE, 1, {}, {}, "abc"),
        ):
            with self.subTest(args=str(args)[:60]):
                with self.assertRaises(ValueError) as cm:
                    self.store.save_preview(*args)
                self.assertNotIn("not-hex", str(cm.exception))
        with self.assertRaises(ValueError):
            self.store.account_fp("")
        with self.assertRaises(ValueError):
            self.store.account_fp(True)

    def test_workouts_empty_in_stage_1(self):
        pid, _, _ = self.save()
        self.assertEqual(self.store.workouts(pid), [])
        self.assertEqual(self.store.live_workouts(), 0)

    def test_install_tag_is_kept(self):
        tag = self.store.install_tag()
        self.assertRegex(tag, r"^[0-9a-f]{8}$")
        self.assertEqual(self.store.install_tag(), tag)

    def test_retention_keeps_fresh_drafts(self):
        pid, _, _ = self.save()
        self.assertEqual(self.store.retention()["plans"], 0)
        self.assertIsNotNone(self.store.get_plan(self.fp, pid))

    def test_ready(self):
        self.assertTrue(self.store.ready())

    # --- Stage 3: tracking links and feedback ---

    def link(self, key="20261202-run", day=dt.date(2026, 12, 1), status="done", activity=101, role="easy"):
        return {
            "workout_key": key,
            "date_local": day,
            "role": role,
            "dto_hash": h(key),
            "linked_activity_id": activity,
            "link_status": status,
        }

    def test_tracked_plan_is_the_accounts_active_plan(self):
        self.assertIsNone(self.store.tracked_plan(self.fp))
        first, _, _ = self.save(content="x")
        other = self.store.account_fp("654321")
        foreign, _, _ = self.save(content="y", fp=other)
        self.assertIsNone(self.store.tracked_plan(self.fp))  # a draft is never tracked
        self.assertEqual(self.store.get_plan(self.fp)["plan_id"], first)  # plan_get still gives it
        self.store.move_plan(first, "active")
        self.store.move_plan(foreign, "active")
        self.assertEqual(self.store.tracked_plan(self.fp)["plan_id"], first)
        self.assertEqual(self.store.tracked_plan(self.fp)["version_row"]["body"]["content"], "x")
        self.assertEqual(self.store.tracked_plan(other)["plan_id"], foreign)
        with self.assertRaises(ValueError):
            self.store.tracked_plan("not-a-fingerprint")

    def test_links_are_upserted_as_local_rows(self):
        pid, _, _ = self.save()
        self.assertEqual(self.store.links(pid), [])
        self.assertEqual(
            self.store.save_links(
                pid, 1, [self.link(), self.link("20300220-run", dt.date(2026, 12, 6), "missed", None, "long")]
            ),
            2,
        )
        rows = {r["workout_key"]: r for r in self.store.links(pid)}
        self.assertEqual(rows["20261202-run"]["state"], ps.LOCAL_STATE)
        self.assertEqual(
            (rows["20261202-run"]["link_status"], rows["20261202-run"]["linked_activity_id"]), ("done", 101)
        )
        self.assertIsNone(rows["20261202-run"]["garmin_workout_id"])
        self.assertIsNotNone(rows["20261202-run"]["link_checked_at"])
        self.assertEqual(rows["20300220-run"]["link_status"], "missed")
        self.store.save_links(pid, 2, [self.link(day=dt.date(2026, 12, 2), status="partial_late", activity=102)])
        rows = {r["workout_key"]: r for r in self.store.links(pid)}
        self.assertEqual(
            (
                rows["20261202-run"]["link_status"],
                rows["20261202-run"]["linked_activity_id"],
                rows["20261202-run"]["date_local"],
                rows["20261202-run"]["version"],
            ),
            ("partial_late", 102, dt.date(2026, 12, 2), 2),
        )
        self.assertEqual(self.store.live_workouts(), 0)
        self.assertEqual(len(self.store.workouts(pid)), 2)

    def test_link_values_are_checked_before_any_sql(self):
        pid, _, _ = self.save()
        bad = [
            dict(workout_key="x; drop"),
            dict(date_local="2026-12-01"),
            dict(role="Easy run"),
            dict(dto_hash="nothex"),
            dict(linked_activity_id=-1),
            dict(linked_activity_id=True),
            dict(link_status="great"),
        ]
        for change in bad:
            with self.subTest(change=change):
                with self.assertRaises(ValueError) as cm:
                    self.store.save_links(pid, 1, [{**self.link(), **change}])
                self.assertNotIn("drop", str(cm.exception))
        with self.assertRaises(ValueError):
            self.store.save_links(pid, 0, [self.link()])
        with self.assertRaises(ps.PlanNotFound):
            self.store.save_links("a" * 32, 1, [self.link()])
        self.assertEqual(self.store.links(pid), [])

    def test_feedback_is_upserted(self):
        pid, _, _ = self.save()
        self.assertTrue(self.store.save_feedback(pid, "20261202-run", 4, 0, "none", False))
        self.assertFalse(self.store.save_feedback(pid, "20261202-run", 6, 3, "calf", True))
        self.assertTrue(self.store.save_feedback(pid, "20261203-run", 7, 0, "none", False))
        rows = self.store.feedback(pid)
        self.assertEqual(
            [(r["workout_key"], r["rpe"], r["pain"], r["pain_location"], r["sharp"]) for r in rows],
            [("20261202-run", 6, 3, "calf", True), ("20261203-run", 7, 0, "none", False)],
        )
        for args in (
            ("20261202-run", 0, 0, "none", False),
            ("20261202-run", 5, 11, "none", False),
            ("20261202-run", 5, 1, "left knee", False),
            ("20261202-run", 5, 1, "knee", "yes"),
            ("bad key", 5, 0, "none", False),
            ("20261202-run", True, 0, "none", False),
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError) as cm:
                    self.store.save_feedback(pid, *args)
                self.assertNotIn("left knee", str(cm.exception))
        with self.assertRaises(ps.PlanNotFound):
            self.store.save_feedback("a" * 32, "20261202-run", 4, 0, "none", False)

    def test_a_preview_of_an_active_plan_is_a_proposal(self):
        # 1.1.1: adopt=False on an active plan stores the version without moving current_version; the same
        # content again stores nothing; adopt_version makes it current; an accepted change (adopt=True) moves it
        pid, v1, _ = self.save(content="a")
        self.store.move_plan(pid, "active")
        self.assertEqual(
            self.store.save_preview(
                self.fp,
                pid,
                RACE,
                1,
                {"race_date": RACE.isoformat()},
                {"weeks": [], "content": "b"},
                h("b"),
                adopt=False,
            ),
            (pid, 2, True),
        )
        row = self.store.get_plan(self.fp, pid)
        self.assertEqual((row["current_version"], row["latest_version"], row["version_row"]["version"]), (1, 2, 1))
        self.assertEqual(
            self.store.save_preview(
                self.fp,
                pid,
                RACE,
                1,
                {"race_date": RACE.isoformat()},
                {"weeks": [], "content": "b"},
                h("b"),
                adopt=False,
            ),
            (pid, 2, False),
        )
        self.assertEqual(
            self.store.save_preview(
                self.fp,
                pid,
                RACE,
                1,
                {"race_date": RACE.isoformat()},
                {"weeks": [], "content": "a"},
                h("a"),
                adopt=False,
            ),
            (pid, 1, False),
        )
        self.assertEqual(self.store.tracked_plan(self.fp)["current_version"], 1)
        self.assertFalse(self.store.adopt_version(pid, 1))
        self.assertTrue(self.store.adopt_version(pid, 2))
        self.assertFalse(self.store.adopt_version(pid, 2))
        row = self.store.get_plan(self.fp, pid)
        self.assertEqual((row["current_version"], row["latest_version"], row["version_row"]["version"]), (2, 2, 2))
        with self.assertRaises(ps.PlanNotFound):
            self.store.adopt_version(pid, 9)
        self.assertEqual(self.save(pid, content="c")[1:], (3, True))  # adopt=True (an accepted change)
        self.assertEqual(self.store.get_plan(self.fp, pid)["current_version"], 3)
        # a draft's preview is current at once, adopt or not; adopt_version leaves a draft alone
        draft, _v, _c = self.save(content="d")
        self.assertEqual(
            self.store.save_preview(
                self.fp,
                draft,
                RACE,
                1,
                {"race_date": RACE.isoformat()},
                {"weeks": [], "content": "e"},
                h("e"),
                adopt=False,
            ),
            (draft, 2, True),
        )
        self.assertEqual(self.store.get_plan(self.fp, draft)["current_version"], 2)

    def test_feedback_on_every_sports_key(self):
        # v4: a ride, a swim and a brick run take feedback like a run, with the swim and bike pain locations
        pid, _, _ = self.save()
        for key, loc in (
            ("20261202-bike", "neck"),
            ("20261203-swim", "shoulder"),
            ("20261202-brick", "calf"),
            ("20261204-swim", "upper_back"),
            ("20261205-bike", "wrist"),
            ("20261206-swim", "elbow"),
        ):
            with self.subTest(key=key):
                self.assertTrue(self.store.save_feedback(pid, key, 5, 2, loc, False))
        self.assertEqual(len(self.store.feedback(pid)), 6)
        with self.assertRaises(ValueError):
            self.store.save_feedback(pid, "20261202-tri", 5, 0, "none", False)

    def test_a_multisport_day_is_stored_and_a_crowded_day_refused(self):
        def body(sessions):
            return {"weeks": [{"sessions": [{"key": k, "date": d} for k, d in sessions]}]}

        ok = body(
            [
                ("20261202-bike", "2026-12-02"),
                ("20261202-brick", "2026-12-02"),
                ("20261203-swim", "2026-12-03"),
                ("20261203-run", "2026-12-03"),
            ]
        )
        pid, version, changed = self.store.save_preview(self.fp, None, RACE, 4, {}, ok, h("multi"))
        self.assertEqual((version, changed), (1, True))
        for sessions in (
            [("20261202-bike", "2026-12-02"), ("20261202-brick", "2026-12-02"), ("20261202-swim", "2026-12-02")],
            [("20261202-run", "2026-12-02"), ("20261202-brick", "2026-12-02")],
            [("20261202-swim", "2026-12-02"), ("20261202-swim", "2026-12-02")],
        ):
            with self.subTest(sessions=sessions):
                with self.assertRaisesRegex(ValueError, r"^plans: a day holds too many sessions \(2026-12-02: "):
                    self.store.save_preview(self.fp, pid, RACE, 4, {}, body(sessions), h(str(sessions)))
        self.assertEqual(self.store.get_plan(self.fp, pid)["current_version"], 1)

    def test_feedback_update_keeps_the_fields_not_given(self):
        # 1.1.1: a correction of one value ("the effort was 8") keeps a logged pain, so the review still sees it
        pid, _, _ = self.save()

        def row():
            r = self.store.feedback(pid)[0]
            return (r["rpe"], r["pain"], r["pain_location"], r["sharp"])

        self.assertTrue(self.store.save_feedback(pid, "20261202-run", 4, 5, "knee", True))
        self.assertFalse(self.store.save_feedback(pid, "20261202-run", rpe=8))
        self.assertEqual(row(), (8, 5, "knee", True))
        self.assertFalse(self.store.save_feedback(pid, "20261202-run", sharp=False))
        self.assertEqual(row(), (8, 5, "knee", False))
        self.assertFalse(self.store.save_feedback(pid, "20261202-run", pain=0))  # pain 0 clears the location
        self.assertEqual(row(), (8, 0, "none", False))
        for kw in ({}, {"pain": 2}, {"pain_location": "calf"}, {"sharp": True}):  # not a whole record
            with self.subTest(kw=kw):
                with self.assertRaises(ps.FeedbackError):
                    self.store.save_feedback(pid, "20261202-run", **kw)
        self.assertEqual(row(), (8, 0, "none", False))
        with self.assertRaises(ps.FeedbackError):  # a first record needs rpe
            self.store.save_feedback(pid, "20261203-run", pain=2, pain_location="calf")
        self.assertEqual(len(self.store.feedback(pid)), 1)

    # --- 1.2.5: effort and pain by date (log_feedback's date form, any session that is not a plan session) ---

    def day_rows(self, fp=None, first=dt.date(2026, 12, 1), last=dt.date(2026, 12, 31)):
        return [
            (r["day"], r["rpe"], r["pain"], r["pain_location"], r["sharp"])
            for r in self.store.day_feedback(fp or self.fp, first, last)
        ]

    def test_day_feedback_is_one_row_per_account_and_day(self):
        d1, d2 = dt.date(2026, 12, 5), dt.date(2026, 12, 6)
        other = self.store.account_fp("654321")
        self.assertTrue(self.store.save_day_feedback(self.fp, d1, 6, 0, "none", False))
        self.later()
        self.assertFalse(self.store.save_day_feedback(self.fp, d1, 7))
        self.assertTrue(self.store.save_day_feedback(self.fp, d2, 4, 5, "knee", True))
        self.assertTrue(self.store.save_day_feedback(other, d1, 9, 2, "calf", False))
        self.assertEqual(self.day_rows(), [(d1, 7, 0, "none", False), (d2, 4, 5, "knee", True)])
        self.assertEqual(self.day_rows(other), [(d1, 9, 2, "calf", False)])
        self.assertEqual(self.day_rows(first=d2, last=d2), [(d2, 4, 5, "knee", True)])
        self.assertEqual(self.day_rows(first=d1 - dt.timedelta(days=1), last=d1 - dt.timedelta(days=1)), [])
        row = self.store.day_feedback(self.fp, d1, d1)[0]
        self.assertEqual(set(row), {"day", "rpe", "pain", "pain_location", "sharp", "created_at", "updated_at"})
        self.assertGreater(row["updated_at"], row["created_at"])
        # a plan's feedback is apart: none of these rows is a plan session's
        pid, _, _ = self.save()
        self.assertEqual(self.store.feedback(pid), [])

    def test_day_feedback_merges_like_a_sessions(self):
        day = dt.date(2026, 12, 6)
        self.assertTrue(self.store.save_day_feedback(self.fp, day, 4, 5, "knee", True))
        self.assertFalse(self.store.save_day_feedback(self.fp, day, rpe=8))  # a logged pain stays
        self.assertEqual(self.day_rows(), [(day, 8, 5, "knee", True)])
        self.assertFalse(self.store.save_day_feedback(self.fp, day, pain=0))  # pain 0 clears the location and sharp
        self.assertEqual(self.day_rows(), [(day, 8, 0, "none", False)])
        for kw in ({}, {"pain": 2}, {"pain_location": "calf"}, {"sharp": True}):  # not a whole record
            with self.subTest(kw=kw):
                with self.assertRaises(ps.FeedbackError):
                    self.store.save_day_feedback(self.fp, day, **kw)
        with self.assertRaises(ps.FeedbackError):  # a first record needs rpe
            self.store.save_day_feedback(self.fp, day + dt.timedelta(days=1), pain=2, pain_location="calf")
        self.assertEqual(self.day_rows(), [(day, 8, 0, "none", False)])

    def test_one_wrong_day_is_cleared(self):
        d1, d2 = dt.date(2026, 12, 5), dt.date(2026, 12, 6)
        other = self.store.account_fp("654321")
        self.store.save_day_feedback(self.fp, d1, 6)
        self.store.save_day_feedback(self.fp, d2, 5, 3, "calf", False)
        self.store.save_day_feedback(other, d1, 7)
        self.assertTrue(self.store.clear_day_feedback(self.fp, d1))
        self.assertFalse(self.store.clear_day_feedback(self.fp, d1))  # nothing left to clear
        self.assertEqual(self.day_rows(), [(d2, 5, 3, "calf", False)])
        self.assertEqual(self.day_rows(other), [(d1, 7, 0, "none", False)])  # another account's day stays

    def test_day_feedback_values_are_checked_before_any_sql(self):
        day = dt.date(2026, 12, 6)
        for args in (
            ("x" * 64, day, 5),
            (self.fp, "2026-12-06", 5),
            (self.fp, dt.datetime(2026, 12, 6, 7, 0), 5),
            (self.fp, day, 11),
            (self.fp, day, 5, 2, "Calf", False),
            (self.fp, day, 5, 2, "my knee SECRET-1", False),
            (self.fp, day, 5, 0, "none", "yes"),
        ):
            with self.subTest(args=args[1:]):
                with self.assertRaises(ValueError) as cm:
                    self.store.save_day_feedback(*args)
                self.assertNotIn("SECRET", str(cm.exception))
        for bad in ((self.fp, "2026-12-06"), ("x", day)):
            with self.subTest(clear=bad[1]):
                with self.assertRaises(ValueError):
                    self.store.clear_day_feedback(*bad)
        with self.assertRaises(ValueError):
            self.store.day_feedback(self.fp, "2026-12-01", day)
        self.assertEqual(self.day_rows(), [])


class WriteContract(StoreContract):
    """Stage 2: tokens and workout rows, on every PlanStore."""

    def test_token_round_trip(self):
        pid, version, _ = self.save()
        ops = {"kind": "commit", "ops": [{"op": "create", "key": "20261202-run", "date": "2026-12-02"}]}
        token, expires = self.store.issue_token(pid, version, "commit", ops)
        self.assertRegex(token, r"^ct1\.[A-Za-z0-9_-]{32}$")
        self.assertGreater(expires, self.store.now())
        row = self.store.token_row(token, pid, "commit")
        self.assertEqual((row["status"], row["version"], row["ops"]), ("issued", version, ops))
        self.assertEqual(row["ops_hash"], ps.ops_digest(ops))
        self.assertEqual(row["token_hash"], ps.token_hash(token))
        with self.assertRaises(ps.TokenRefused):
            self.store.token_row("ct1." + "B" * 32, pid, "commit")
        self.store.claim_token(token)
        row = self.store.token_row(token, pid, "commit")
        self.assertEqual(row["status"], "running")
        self.assertGreater(row["expires_at"], expires)
        self.store.finish_token(token, "done", {"status": "done", "written": []})
        row = self.store.token_row(token, pid, "commit")
        self.assertEqual((row["status"], row["result"]), ("done", {"status": "done", "written": []}))
        self.assertIsNotNone(row["done_at"])

    def test_a_claim_never_reopens_a_finished_token(self):
        """claim_token claims an issued, running or partial token only: a token another call finished meanwhile
        keeps its status and stored answer (scan F1-03), the same on both stores."""
        pid, version, _ = self.save()
        token, _ = self.store.issue_token(pid, version, "commit", {"ops": []})
        self.assertTrue(self.store.claim_token(token))
        self.store.finish_token(token, "partial", {"status": "partial", "written": []})
        self.assertTrue(self.store.claim_token(token))
        self.assertEqual(self.store.token_row(token, pid, "commit")["status"], "running")
        self.store.finish_token(token, "done", {"status": "done", "written": [{"key": "20261202-run"}]})
        self.assertFalse(self.store.claim_token(token))
        row = self.store.token_row(token, pid, "commit")
        self.assertEqual(
            (row["status"], row["result"]), ("done", {"status": "done", "written": [{"key": "20261202-run"}]})
        )

    def test_workout_rows_of_every_slot(self):
        # v4: a ride, a swim and a brick run are stored rows like a run (the sport is read from the key)
        pid, version, _ = self.save()
        keys = ["20261202-bike", "20261202-brick", "20261203-swim", "20261203-run", "20261204-bike~abcdef01-2"]
        for key in keys:
            self.store.put_workout(
                pid,
                {
                    "workout_key": key,
                    "version": version,
                    "date_local": dt.date(2026, 12, 2),
                    "role": "easy",
                    "dto_hash": h(key),
                    "state": "scheduled",
                    "garmin_workout_id": 100 + len(key),
                    "garmin_schedule_id": None,
                },
            )
        self.assertEqual(sorted(r["workout_key"] for r in self.store.write_rows(pid)), sorted(keys))

    def test_workout_rows_and_plan_moves(self):
        pid, version, _ = self.save()
        row = {
            "workout_key": "20261202-run",
            "version": version,
            "date_local": dt.date(2026, 12, 2),
            "role": "easy",
            "dto_hash": h("dto"),
            "state": "pending",
        }
        self.store.put_workout(pid, row)
        self.store.put_workout(pid, {**row, "state": "scheduled", "garmin_workout_id": 11, "garmin_schedule_id": 12})
        self.store.put_workout(pid, {**row, "workout_key": "20261202-run~abcdef01", "state": "deleted"})
        rows = {r["workout_key"]: r for r in self.store.write_rows(pid)}
        self.assertEqual(rows["20261202-run"]["garmin_workout_id"], 11)
        self.assertEqual(rows["20261202-run"]["state"], "scheduled")
        self.assertIsNone(rows["20261202-run"]["linked_activity_id"])
        self.assertIsNotNone(rows["20261202-run"]["state_changed_at"])
        self.assertEqual(len(self.store.all_write_rows()), 2)
        self.assertEqual(self.store.live_workouts(), 1)
        self.store.move_plan(pid, "active")
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "active")
        other, _, _ = self.save(content="b")
        with self.assertRaises(ps.PlanConflict):
            self.store.move_plan(other, "active")
        self.store.move_plan(pid, "cancelled")
        plan = self.store.get_plan(self.fp, pid)
        self.assertEqual(plan["status"], "cancelled")
        self.assertIsNotNone(plan["ended_at"])
        self.store.move_plan(other, "active")

    def test_a_plan_whose_race_passed_is_finished_and_blocks_nothing(self):
        race = dt.date(2026, 11, 1)
        old, _, _ = self.save(content="x", race=race)
        self.store.move_plan(old, "active")
        new, _, _ = self.save(content="y")
        with self.assertRaises(ps.PlanConflict):
            self.store.move_plan(new, "active")  # no day: the plain check
        with self.assertRaises(ps.PlanConflict):
            self.store.move_plan(new, "active", today=race)  # race day itself: not passed yet
        self.store.move_plan(new, "active", today=race + dt.timedelta(days=1))
        ended = self.store.get_plan(self.fp, old)
        self.assertEqual(ended["status"], "finished")
        self.assertIsNotNone(ended["ended_at"])
        self.assertEqual(self.store.get_plan(self.fp, new)["status"], "active")
        self.assertEqual(self.store.get_plan(self.fp)["plan_id"], new)
        self.assertEqual(self.store.finish_past(RACE), 0, "the new plan's race is still ahead")
        self.assertEqual(self.store.finish_past(RACE + dt.timedelta(days=1)), 1)
        self.assertEqual(self.store.get_plan(self.fp, new)["status"], "finished")
        self.assertIsNone(self.store.get_plan(self.fp), "a finished plan is not open")
        self.assertEqual(self.store.finish_past(RACE + dt.timedelta(days=1)), 0)
        # Kept 392 days after it ended, then dropped with its rows.
        ended_at = self.store.get_plan(self.fp, old)["ended_at"]
        self.assertEqual(
            self.store.retention(ended_at + dt.timedelta(days=ps.ENDED_DAYS) - dt.timedelta(hours=1))["plans"], 0
        )
        self.assertGreaterEqual(self.store.retention(ended_at + dt.timedelta(days=ps.ENDED_DAYS, hours=1))["plans"], 1)
        self.assertIsNone(self.store.get_plan(self.fp, old))

    def test_a_finished_plan_is_a_draft_again_only_with_reopen_since(self):
        """1.2.2 (a fitness plan's next block, plan_tools): save_preview with reopen_since stores the next version
        of a finished plan whose stored day is on or after that day, and the plan is a draft again; without
        it, or with a later day, a finished plan is no open plan, as before; a cancelled plan never is."""
        end = dt.date(2026, 11, 1)
        pid, _, _ = self.save(content="x", race=end)
        self.store.move_plan(pid, "active")
        self.assertEqual(self.store.finish_past(end + dt.timedelta(days=1)), 1)

        def again(since=None, plan_id=pid):
            later = end + dt.timedelta(days=84)
            return self.store.save_preview(
                self.fp,
                plan_id,
                later,
                1,
                {"race_date": later.isoformat()},
                {"weeks": [], "content": "y"},
                h("y"),
                reopen_since=since,
            )

        with self.assertRaises(ps.PlanNotFound):
            again()
        with self.assertRaises(ps.PlanNotFound):
            again(end + dt.timedelta(days=1))
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "finished")
        with self.assertRaises(ValueError):
            again("2026-11-01")
        self.assertEqual(again(end), (pid, 2, True))
        row = self.store.get_plan(self.fp, pid)
        self.assertEqual(
            (row["status"], row["current_version"], row["ended_at"], row["race_date"]),
            ("draft", 2, None, end + dt.timedelta(days=84)),
        )
        self.store.move_plan(pid, "active")  # and it starts again like any draft
        self.assertEqual(self.store.get_plan(self.fp, pid)["status"], "active")
        gone, _, _ = self.save(content="z", race=end)
        self.store.move_plan(gone, "cancelled")
        with self.assertRaises(ps.PlanNotFound):
            again(end, gone)
        other = self.store.account_fp("654321")
        with self.assertRaises(ps.PlanNotFound):
            self.store.save_preview(other, pid, end, 1, {}, {"weeks": []}, h("o"), reopen_since=end)

    def test_finish_past_only_touches_active_plans_of_the_account(self):
        race = dt.date(2026, 11, 1)
        draft, _, _ = self.save(content="d", race=race)
        other_fp = self.store.account_fp("654321")
        foreign, _, _ = self.save(content="f", fp=other_fp, race=race)
        self.store.move_plan(foreign, "active")
        self.assertEqual(self.store.finish_past(race + dt.timedelta(days=1), self.fp), 0)
        self.assertEqual(self.store.get_plan(self.fp, draft)["status"], "draft")
        self.assertEqual(self.store.get_plan(other_fp, foreign)["status"], "active")
        with self.assertRaises(ValueError):
            self.store.finish_past("2026-11-02")

    def test_live_workouts_from_a_day_counts_what_cleanup_deletes(self):
        pid, version, _ = self.save()
        day = dt.date(2026, 12, 2)
        for key, state, wid, when in (
            ("20261202-run", "scheduled", 11, day),
            ("20261205-run", "scheduled", 12, day - dt.timedelta(days=1)),  # past
            ("20300213-run", "unscheduled", 13, day),
            ("20300214-run", "deleted", 14, day),
            ("20300215-run", "unknown", None, day),  # no id
            ("20300216-run", "scheduled", 16, day),  # linked
            ("20261202-run~abcdef01-2", "scheduled", 15, day),
        ):
            self.store.put_workout(
                pid,
                {
                    "workout_key": key,
                    "version": version,
                    "date_local": when,
                    "role": "easy",
                    "dto_hash": h(key),
                    "state": state,
                    "garmin_workout_id": wid,
                },
            )
        self.store.save_links(pid, version, [self.link(key="20300216-run", day=day, activity=77)])
        self.assertEqual(self.store.live_workouts(on_or_after=day), 3)
        self.assertEqual(self.store.live_workouts(on_or_after=day + dt.timedelta(days=1)), 0)
        with self.assertRaises(ValueError):
            self.store.live_workouts(on_or_after="2026-12-02")

    def test_tracked_plan_prefers_the_active_one(self):
        active, _, _ = self.save(content="x")
        self.save(content="y")
        self.store.move_plan(active, "active")
        self.save(content="z")
        self.assertEqual(self.store.tracked_plan(self.fp)["plan_id"], active)
        self.store.move_plan(active, "cancelled")  # the drafts left are not tracked
        self.assertIsNone(self.store.tracked_plan(self.fp))

    def test_a_garmin_row_keeps_its_state_and_date(self):
        pid, _, _ = self.save()
        self.store.put_workout(
            pid,
            {
                "workout_key": "20261202-run",
                "version": 1,
                "date_local": dt.date(2026, 12, 1),
                "role": "easy",
                "dto_hash": h("dto"),
                "state": "scheduled",
                "garmin_workout_id": 9001,
            },
        )
        self.store.save_links(pid, 2, [self.link(day=dt.date(2026, 12, 3))])
        row = self.store.links(pid)[0]
        self.assertEqual(
            (row["state"], row["date_local"], row["version"], row["link_status"], row["garmin_workout_id"]),
            ("scheduled", dt.date(2026, 12, 1), 1, "done", 9001),
        )
        self.assertEqual(self.store.live_workouts(), 1)

    def test_a_commit_takes_over_a_local_row_and_keeps_its_link(self):
        pid, _, _ = self.save()
        self.store.save_links(pid, 1, [self.link(status="done_early", activity=55)])
        self.store.put_workout(
            pid,
            {
                "workout_key": "20261202-run",
                "version": 2,
                "date_local": dt.date(2026, 12, 2),
                "role": "easy",
                "dto_hash": h("dto"),
                "state": "pending",
            },
        )
        row = self.store.write_rows(pid)[0]
        self.assertEqual(
            (row["state"], row["version"], row["date_local"], row["link_status"], row["linked_activity_id"]),
            ("pending", 2, dt.date(2026, 12, 2), "done_early", 55),
        )
        self.assertEqual(len(self.store.write_rows(pid)), 1)

    # --- Stage 4: plan_changes -------------------------------------------------------------------------------

    def change(self, n, kind="repeat_volume", km=40.0):
        return {
            "change_id": "c%016x" % n,
            "kind": kind,
            "from_value": {"value": {"km": 50.0}, "rule": "A1"},
            "to_value": {"value": {"km": km}, "edits": [{"op": "cap_week", "week_start": "2026-12-07", "km": km}]},
            "reason": "You ran 60% of this week's due km.",
            "evidence": {"metric": "completion_pct", "value": 60.0, "threshold": 70},
        }

    def test_changes_round_trip_and_move_forward_only(self):
        pid, _, _ = self.save()
        week = dt.date(2026, 11, 30)
        rows = self.store.save_changes(pid, week, [self.change(1), self.change(2, "early_deload")])
        self.assertEqual(
            [(r["change_id"], r["status"]) for r in rows], [("c%016x" % 1, "proposed"), ("c%016x" % 2, "proposed")]
        )
        self.assertEqual(rows[0]["to_value"]["edits"][0]["km"], 40.0)
        self.assertEqual((rows[0]["week_start"], rows[0]["kind"]), (week, "repeat_volume"))
        self.assertEqual(self.store.set_change_status(pid, ["c%016x" % 1], "approved"), 1)
        self.assertEqual(self.store.set_change_status(pid, ["c%016x" % 1], "proposed"), 0)  # never back
        self.assertEqual(self.store.set_change_status(pid, ["c%016x" % 1, "c%016x" % 9], "applied"), 1)
        # A review again: the applied one keeps its values; a proposed one not proposed again is removed.
        rows = self.store.save_changes(pid, week, [self.change(1, km=30.0), self.change(3)])
        self.assertEqual(
            [(r["change_id"], r["status"]) for r in rows], [("c%016x" % 1, "applied"), ("c%016x" % 3, "proposed")]
        )
        self.assertEqual(rows[0]["to_value"]["value"]["km"], 40.0)
        self.assertEqual([r["change_id"] for r in self.store.changes_of(pid, ["c%016x" % 3])], ["c%016x" % 3])
        self.assertEqual(self.store.changes_of(pid, week_start=dt.date(2026, 12, 7)), [])
        other, _, _ = self.save(content="b", fp=self.store.account_fp("999"))
        self.assertEqual(self.store.set_change_status(other, ["c%016x" % 3], "approved"), 0)
        self.assertEqual(self.store.changes_of(other), [])

    def test_changes_are_checked(self):
        pid, _, _ = self.save()
        week = dt.date(2026, 11, 30)
        for bad in (
            {**self.change(1), "kind": "raise_volume"},
            {**self.change(1), "change_id": "x1"},
            {**self.change(1), "reason": "bad\nline"},
            {**self.change(1), "to_value": {"x": "y" * 9000}},
        ):
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(ValueError):
                self.store.save_changes(pid, week, [bad])
        with self.assertRaises(ValueError):
            self.store.set_change_status(pid, ["c%016x" % 1], "rejected")
        with self.assertRaises(ps.PlanNotFound):
            self.store.save_changes("f" * 32, week, [self.change(1)])
        self.assertEqual(self.store.changes_of(pid), [])


class MemoryStore(WriteContract, unittest.TestCase):
    def make(self):
        self.clock = Clock()
        return ps.MemoryPlanStore(clock=self.clock)

    def test_feedback_goes_with_its_plan(self):
        pid, _, _ = self.save()
        self.store.save_feedback(pid, "20261202-run", 4, 0, "none", False)
        self.store.set_status(pid, "cancelled")
        self.clock.now += dt.timedelta(days=ps.ENDED_DAYS + 1)
        self.store.retention()
        self.assertEqual(self.store.feedback_rows, {})

    def later(self):
        self.clock.now += dt.timedelta(minutes=1)

    def set_meta(self, key, value):
        self.store.meta[key] = value

    def test_retention_drops_old_drafts_and_ended_plans(self):
        old, _, _ = self.save(content="old")
        self.clock.now += dt.timedelta(days=ps.DRAFT_DAYS + 1)
        fresh, _, _ = self.save(content="fresh")
        ended, _, _ = self.save(content="ended")
        self.store.set_status(ended, "cancelled")
        self.store.tokens["t"] = {"plan_id": fresh, "expires_at": self.clock.now - dt.timedelta(days=8)}
        out = self.store.retention()
        self.assertEqual(out, {"plans": 1, "tokens": 1, "day_feedback": 0, "activity_feedback": 0})
        self.assertIsNone(self.store.get_plan(self.fp, old))
        self.assertIsNotNone(self.store.get_plan(self.fp, ended))
        self.clock.now += dt.timedelta(days=ps.ENDED_DAYS + 1)
        self.store.retention()
        self.assertIsNone(self.store.get_plan(self.fp, ended))

    def test_day_feedback_is_kept_392_days_after_its_day(self):
        # D7 (1.2.5): like an ended plan, 392 days; HISTORY_FORGET drops the schema with it
        day = self.clock.now.date()
        self.store.save_day_feedback(self.fp, day, 5)
        self.store.save_day_feedback(self.fp, day + dt.timedelta(days=1), 6)
        self.assertEqual(ps.DAY_FEEDBACK_DAYS, ps.ENDED_DAYS)
        self.clock.now += dt.timedelta(days=ps.DAY_FEEDBACK_DAYS)
        self.assertEqual(self.store.retention()["day_feedback"], 0)
        self.clock.now += dt.timedelta(days=1)
        self.assertEqual(self.store.retention()["day_feedback"], 1)
        self.assertEqual(
            [r["day"] for r in self.store.day_feedback(self.fp, day, day + dt.timedelta(days=9))],
            [day + dt.timedelta(days=1)],
        )

    def test_set_status_checks_the_value(self):
        pid, _, _ = self.save()
        with self.assertRaises(ValueError):
            self.store.set_status(pid, "running")
        self.store.set_status(pid, "active")
        self.assertEqual(self.store.get_plan(self.fp)["status"], "active")

    def test_live_workouts_counts_only_live_states(self):
        pid, _, _ = self.save()
        self.store.workout_rows[(pid, "20300220-run")] = {
            "workout_key": "20300220-run",
            "state": "scheduled",
            "date_local": RACE,
        }
        self.store.workout_rows[(pid, "20261202-run")] = {
            "workout_key": "20261202-run",
            "state": "deleted",
            "date_local": RACE,
        }
        self.assertEqual(self.store.live_workouts(), 1)
        self.assertEqual([r["workout_key"] for r in self.store.workouts(pid)], ["20261202-run", "20300220-run"])


class Helpers(unittest.TestCase):
    def test_module_doc_says_accepted_changes_are_a_proposal(self):
        # security review N-2: after B-2 plan_preview(accept_changes) stores a proposal (adopt=False); the module
        # docstring said an accepted review change makes a version current
        doc = " ".join((ps.__doc__ or "").split())
        self.assertNotIn("accepted review change (adopt=True) makes a version current", doc)
        self.assertIn("plan_preview(accept_changes) version is a proposal", doc)

    def test_day_session_problems(self):
        def body(*sessions):
            return {"weeks": [{"sessions": [dict(s) for s in sessions]}]}

        def s(key, date=None):
            return {"key": key, **({"date": date} if date else {})}

        self.assertEqual(
            ps.day_session_problems(
                body(s("20261202-bike"), s("20261202-brick"), s("20261203-swim"), s("20261203-run"), s("20261204-race"))
            ),
            [],
        )
        self.assertEqual(
            ps.day_session_problems(body(s("20261202-run"), s("20261202-brick"))),
            ["2026-12-02: more than one run (a brick run counts as the day's run)"],
        )
        self.assertEqual(
            ps.day_session_problems(body(s("20261202-swim"), s("20261202-bike"), s("20261202-brick"))),
            ["2026-12-02: more than 2 sessions"],
        )
        # counted by the key's day: a moved session (its key kept) next to a fresh one on one date is stored
        self.assertEqual(ps.day_session_problems(body(s("20261202-run"), s("20261203-run", "2026-12-02"))), [])
        self.assertEqual(
            ps.day_session_problems(body(s("20261202-run", "2026-12-05"), s("20261202-brick"))),
            ["2026-12-02: more than one run (a brick run counts as the day's run)"],
        )
        self.assertEqual(
            ps.day_session_problems(body(s("20261202-run"), s("20261202-run")))[0],
            "2026-12-02: a session key appears twice",
        )
        # old keys, foreign shapes and empty bodies are not this check's business
        for odd in (
            {},
            {"weeks": None},
            {"weeks": [{"sessions": [s("w03-long"), s("w03-long"), s("w03-e1"), "x", None]}]},
            [],
            None,
        ):
            self.assertEqual(ps.day_session_problems(odd), [])
        ps.check_day_sessions(body(s("20261202-bike"), s("20261202-brick")))
        with self.assertRaisesRegex(ValueError, "too many sessions"):
            ps.check_day_sessions(body(s("20261202-run"), s("20261202-brick")))

    def test_every_slot_is_a_key_and_a_store_key(self):
        import plan_sports

        for slot in plan_sports.SESSION_SLOTS:
            self.assertTrue(ps.key_ok(f"20261202-{slot}"), slot)
            self.assertTrue(ps.key_ok(f"20261202-{slot}~abcdef12-2"), slot)
            self.assertIsNotNone(garmin_paths._WORKOUT_KEY_RE.fullmatch(f"20261202-{slot}"), slot)
        for bad in ("20261202-tri", "20261202-brickx", "20261302-bike", "20261202-Bike"):
            self.assertFalse(ps.key_ok(bad), bad)

    def test_fingerprint_matches_history_store(self):
        salt = "11" * 32
        self.assertEqual(ps.fingerprint(salt, " 42 "), hs.fingerprint(salt, "42"))
        self.assertEqual(ps.META_SALT, hs.META_SALT)

    def test_memory_store_shares_the_salt_rule(self):
        store = ps.MemoryPlanStore()
        store.meta[ps.META_SALT] = "22" * 32
        self.assertEqual(store.account_fp("7"), hs.fingerprint("22" * 32, "7"))

    def test_check_plan_id(self):
        self.assertEqual(ps.check_plan_id("a" * 32), "a" * 32)
        for bad in ("A" * 32, "a" * 31, None, 5, "a" * 32 + "\n"):
            with self.assertRaises(ValueError):
                ps.check_plan_id(bad)

    def test_for_history_store(self):
        attached = ps.MemoryPlanStore()
        mem = hs.MemoryHistoryStore()
        self.assertIsNone(ps.for_history_store(mem))
        mem.plan_store = attached
        self.assertIs(ps.for_history_store(mem), attached)

    def test_pg_store_hides_the_url(self):
        if not HAVE_PSYCOPG:
            self.skipTest("needs psycopg")
        self.assertEqual(repr(ps.PgPlanStore("postgresql://u:secret@h/db")), "PgPlanStore()")
        with self.assertRaises(ValueError):
            ps.PgPlanStore(" ")


class SweepRetention(unittest.TestCase):
    """history_jobs.sweep runs the plans' retention beside the history's; a failure never stops it."""

    def test_the_attached_store_is_swept(self):
        import history_jobs

        clock = Clock()
        plans = ps.MemoryPlanStore(clock=clock)
        fp = plans.account_fp("1")
        pid, _, _ = plans.save_preview(fp, None, RACE, 1, {}, {}, h("x"))
        clock.now += dt.timedelta(days=ps.DRAFT_DAYS + 1)
        history = hs.MemoryHistoryStore()
        history.plan_store = plans
        history_jobs._plan_retention(history)
        self.assertIsNone(plans.get_plan(fp, pid))

    def test_the_sweep_finishes_a_plan_whose_race_passed(self):
        import history_jobs

        plans = ps.MemoryPlanStore(clock=Clock())
        fp = plans.account_fp("1")
        pid, _, _ = plans.save_preview(fp, None, RACE, 1, {}, {}, h("x"))
        plans.move_plan(pid, "active")
        history = hs.MemoryHistoryStore()
        history.plan_store = plans
        history_jobs._plan_retention(history, RACE)
        self.assertEqual(plans.get_plan(fp, pid)["status"], "active")
        history_jobs._plan_retention(history, RACE + dt.timedelta(days=1))
        self.assertEqual(plans.get_plan(fp, pid)["status"], "finished")

    def test_a_failure_is_logged_with_its_type_only(self):
        import history_jobs

        class Broken:
            def retention(self):
                raise ps.StoreError("plans: database error TEST-ONLY")

        history = hs.MemoryHistoryStore()
        history.plan_store = Broken()
        with self.assertLogs("garmin_ext.history", "WARNING") as logs:
            history_jobs._plan_retention(history)
        self.assertEqual(logs.output, ["WARNING:garmin_ext.history:plans: retention skipped (StoreError)"])


class Migration(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(EXT, "history_sql", "003_training_plans.sql"), encoding="ascii") as fh:
            self.sql = fh.read()

    def test_creates_every_stage_table_without_checks(self):
        for table in ("plans", "plan_versions", "plan_workouts", "plan_tokens", "plan_feedback", "plan_changes"):
            self.assertIn(f"CREATE TABLE IF NOT EXISTS history.{table} (", self.sql)
        code = "\n".join(line.split("--")[0] for line in self.sql.splitlines())
        self.assertNotRegex(code.upper(), r"\bCHECK\b")
        self.assertNotIn("DROP ", code.upper())

    def test_states_in_code_match_the_comment(self):
        comment = re.search(r"-- state: ([a-z, \n-]+?)\.\n", self.sql).group(1)
        states = [s.strip(" -\n") for s in comment.replace("\n--", " ").split(",")]
        self.assertEqual(tuple(states), ps.WORKOUT_STATES)

    def test_memory_history_store_migrates_it(self):
        self.assertIn(3, [v for v, _n, _p in hs.migration_files()])

    def test_004_is_a_no_op_that_keeps_its_version(self):
        """004 once converted week-numbered session keys that no release stored (1.2.4 removed it): the file stays,
        so version 4 stays taken, and runs nothing but SELECT 1."""
        with open(os.path.join(EXT, "history_sql", "004_date_session_keys.sql"), encoding="ascii") as fh:
            sql = fh.read()
        self.assertIn(4, [v for v, _n, _p in hs.migration_files()])
        code = [s.strip() for s in "\n".join(line.split("--")[0] for line in sql.splitlines()).split(";")]
        self.assertEqual([s for s in code if s], ["SELECT 1"])

    def test_005_adds_day_feedback_keyed_by_account_and_day(self):
        """1.2.5: one table, history.day_feedback, one row per account and date, with plan_feedback's value columns
        (numbers and the fixed location list) and nothing else; no CHECK, no DROP, nothing else changed."""
        with open(os.path.join(EXT, "history_sql", "005_day_feedback.sql"), encoding="ascii") as fh:
            sql = fh.read()
        self.assertIn(5, [v for v, _n, _p in hs.migration_files()])
        code = "\n".join(line.split("--")[0] for line in sql.splitlines())
        statements = [s.strip() for s in code.split(";") if s.strip()]
        self.assertEqual(len(statements), 1)
        self.assertTrue(statements[0].startswith("CREATE TABLE IF NOT EXISTS history.day_feedback ("))
        self.assertNotRegex(code.upper(), r"\bCHECK\b")
        self.assertNotIn("DROP ", code.upper())
        self.assertIn("PRIMARY KEY (account_fp, day)", code)

        def columns(text, table):
            block = text.split(f"CREATE TABLE IF NOT EXISTS history.{table} (", 1)[1].split(");", 1)[0]
            return {
                line.split()[0]: " ".join(line.split()[1:]).rstrip(",")
                for line in block.splitlines()
                if line.strip() and not line.strip().startswith("PRIMARY")
            }

        day, plan = (
            columns(code, "day_feedback"),
            columns("\n".join(line.split("--")[0] for line in self.sql.splitlines()), "plan_feedback"),
        )
        self.assertEqual(
            set(day), {"account_fp", "day", "rpe", "pain", "pain_location", "sharp", "created_at", "updated_at"}
        )
        for name in ("rpe", "pain", "pain_location", "sharp", "created_at", "updated_at"):
            self.assertEqual(day[name], plan[name], name)


@unittest.skipUnless(DB_URL and HAVE_PSYCOPG, PG_SKIP)
class PostgresStore(WriteContract, unittest.TestCase):
    def make(self):
        history = hs.PgHistoryStore(DB_URL)
        history.forget_all()
        history.migrate()
        self.addCleanup(history.forget_all)
        self.history = history
        return ps.PgPlanStore(DB_URL)

    def later(self):
        time.sleep(0.01)  # updated_at is the transaction's now()

    def set_meta(self, key, value):
        self.history.meta_set(key, value)

    def test_not_ready_before_migration(self):
        hs.PgHistoryStore(DB_URL).forget_all()
        self.assertFalse(self.store.ready())
        with self.assertRaises(ps.StoreError) as cm:
            self.save()
        self.assertNotIn("secret", str(cm.exception))

    def test_retention_on_the_callers_connection(self):
        pid, _, _ = self.save()
        with self.store.transaction() as conn:
            self.assertEqual(
                self.store.retention(conn=conn), {"plans": 0, "tokens": 0, "day_feedback": 0, "activity_feedback": 0}
            )
        future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=ps.DRAFT_DAYS + 1)
        self.assertEqual(self.store.retention(future)["plans"], 1)
        self.assertIsNone(self.store.get_plan(self.fp, pid))

    def test_day_feedback_retention(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        self.store.save_day_feedback(self.fp, today, 5)
        self.assertEqual(self.store.retention()["day_feedback"], 0)
        later = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=ps.DAY_FEEDBACK_DAYS + 2)
        self.assertEqual(self.store.retention(later)["day_feedback"], 1)
        self.assertEqual(self.store.day_feedback(self.fp, today, today), [])

    def test_history_forget_drops_the_day_feedback(self):
        day = dt.date(2026, 12, 6)
        self.store.save_day_feedback(self.fp, day, 5, 4, "knee", True)
        self.history.forget_all()  # HISTORY_FORGET=yes: the schema goes, this table with it
        self.history.migrate()
        self.assertEqual(self.store.day_feedback(self.fp, day, day), [])


class ProtocolIsComplete(unittest.TestCase):
    def test_both_stores_have_every_protocol_method_with_its_parameters(self):
        """PlanStore lists every public method the two stores share, with the same parameters (names, order,
        kinds, defaults): what a caller typed with the Protocol may call exists on both."""
        import inspect

        def public(cls):
            """The public methods, the inherited ones too (PgPlanStore's transaction is pg_store.PgStore's); not
            a class held as an attribute (PgStore.ERROR)."""
            return {
                n
                for k in cls.__mro__
                if k is not object
                for n, v in vars(k).items()
                if callable(v) and not n.startswith("_") and not isinstance(v, type)
            }

        def params(fn):
            return [(p.name, p.kind, p.default) for p in inspect.signature(fn).parameters.values()]

        proto = public(ps.PlanStore)
        # 1.2.5: save_day_feedback, day_feedback, clear_day_feedback; 1.4.0: save_activity_feedback,
        # activity_feedback, activity_rpe_history, clear_activity_feedback
        self.assertEqual(len(proto), 35)
        stores = (ps.MemoryPlanStore, ps.PgPlanStore)
        for cls in stores:
            self.assertEqual(proto - public(cls), set(), cls.__name__)
            for name in sorted(proto):
                self.assertEqual(
                    params(getattr(cls, name)), params(getattr(ps.PlanStore, name)), f"{cls.__name__}.{name}"
                )
        # a method both stores have is in the Protocol; one store's own extras are these
        self.assertEqual(public(stores[0]) & public(stores[1]) - proto, set())
        self.assertEqual(public(ps.MemoryPlanStore) - proto, {"set_status"})
        self.assertEqual(public(ps.PgPlanStore) - proto, {"transaction"})


class _FakeDriverError(Exception):
    """Stands in for psycopg.Error: a message with a row value, and a SQLSTATE."""

    sqlstate = None


class QueryCanceled(_FakeDriverError):
    sqlstate = "57014"


class _FakeDriver:
    Error = _FakeDriverError

    def __init__(self, connect_error=None, run_error=None):
        self.connect_error, self.run_error = connect_error, run_error

    def connect(self, *_a, **_k):
        if self.connect_error is not None:
            raise self.connect_error
        driver = self

        class Cursor:
            description = None

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def execute(self, _sql, _params=None):
                raise driver.run_error

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def cursor(self):
                return Cursor()

            def close(self):
                pass

        return Conn()


class ActivityFeedbackLock(unittest.TestCase):
    def test_a_first_save_locks_the_activity_before_it_reads(self):
        # review 1.4.1 C25: SELECT ... FOR UPDATE locks nothing while no row exists, so two first saves of one
        # activity both merged against "no row". The activity's advisory lock comes first now.
        store = object.__new__(ps.PgPlanStore)
        store._Jsonb = lambda v: v
        seen = []
        stored = (5, dt.date(2026, 12, 1), "run", None, 1800, 6, None, "[]", None, None)

        def rows(conn, sql, params=None):
            seen.append((sql, params))
            return [(True, *stored)] if sql.startswith("INSERT") else []

        store._rows = rows
        store.transaction = contextlib.nullcontext
        facts = {"day": dt.date(2026, 12, 1), "sport": "run", "band": None, "moving_s": 1800}
        store.save_activity_feedback("a" * 64, 5, facts, rpe=6)
        self.assertEqual([sql.split()[0] for sql, _p in seen], ["SELECT", "SELECT", "INSERT"])
        self.assertIn("pg_advisory_xact_lock", seen[0][0])
        self.assertEqual(seen[0][1], ("a" * 64 + ":5",))
        self.assertIn("FOR UPDATE", seen[1][0])


class DatabaseCause(unittest.TestCase):
    """A driver error becomes StoreError with the fixed text; only its SQLSTATE and class name are kept and
    logged, never its message (which can hold row values), the SQL or the URL."""

    SECRET = "SECRET-ROW-VALUE"

    def store(self, **kw):
        store = object.__new__(ps.PgPlanStore)
        store._dsn, store._psycopg = "postgresql://u:SECRET-URL@h/db", _FakeDriver(**kw)
        return store

    def check(self, call, text, label, sqlstate, cause):
        with self.assertLogs("garmin_ext.plans", level="WARNING") as logs:
            with self.assertRaises(ps.StoreError) as raised:
                call()
        err = raised.exception
        self.assertEqual((str(err), err.sqlstate, err.cause, err.label()), (text, sqlstate, cause, label))
        self.assertIsNone(err.__cause__)
        self.assertTrue(err.__suppress_context__)
        self.assertEqual([r.getMessage() for r in logs.records], [f"{text} ({label})"])
        for line in logs.output:
            self.assertNotIn("SECRET", line)

    def test_a_statement_error_keeps_sqlstate_and_class_name_only(self):
        store = self.store(run_error=QueryCanceled(f"canceling statement; row {self.SECRET}"))

        def call():
            with store.transaction() as conn:
                store._rows(conn, "SELECT %s", (self.SECRET,))

        self.check(call, "plans: database error", "StoreError 57014 QueryCanceled", "57014", "QueryCanceled")

    def test_a_connection_error_has_no_sqlstate(self):
        store = self.store(connect_error=_FakeDriverError(f"could not connect to {self.SECRET}"))

        def call():
            with store.transaction():
                pass

        self.check(
            call, "plans: cannot connect to the database", "StoreError _FakeDriverError", None, "_FakeDriverError"
        )

    def test_a_sqlstate_that_is_not_five_code_characters_is_dropped(self):
        class Odd(_FakeDriverError):
            sqlstate = "57014; " + "SECRET"

        store = self.store(run_error=Odd("x"))

        def call():
            with store.transaction() as conn:
                store._rows(conn, "SELECT 1")

        self.check(call, "plans: database error", "StoreError Odd", None, "Odd")

    def test_an_error_without_a_driver_cause_has_neither(self):
        err = ps.StoreError("x: y")
        self.assertEqual((err.sqlstate, err.cause, err.label()), (None, None, "StoreError"))


class _RecordingDriver:
    """A driver that records every connect's arguments and every statement, and answers each statement with the
    next of `answers` (rows, or None for a statement that returns none)."""

    Error = _FakeDriverError

    def __init__(self, answers=()):
        self.connects, self.statements, self.answers = [], [], list(answers)

    def connect(self, *args, **kwargs):
        self.connects.append((args, kwargs))
        driver = self

        class Cursor:
            description = None

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def execute(self, sql, params=None):
                driver.statements.append((sql, params))
                self.rows = driver.answers.pop(0) if driver.answers else None
                self.description = None if self.rows is None else ("value",)

            def fetchall(self):
                return self.rows

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def cursor(self):
                return Cursor()

            def close(self):
                pass

        return Conn()


class EveryPgStore(unittest.TestCase):
    """The four Postgres stores connect with the same limits under their own name, turn a driver error into their
    own fixed texts on their own logger, and set the account salt with one statement. Runs without Postgres."""

    DSN = "postgresql://u:SECRET-URL@h/db"

    def stores(self):
        import analysis_store
        import checkin_store

        return (
            (ps.PgPlanStore, "garmin_ext.plans", "plans", "coach-mcp-plans", ps.StoreError),
            (hs.PgHistoryStore, "garmin_ext.history", "history", "coach-mcp-history", hs.StoreError),
            (checkin_store.PgCheckinStore, "garmin_ext.checkin", "check-in", "coach-mcp-checkin", ps.StoreError),
            (analysis_store.PgAnalysisStore, "garmin_ext.analysis", "analysis", "coach-mcp-analysis", ps.StoreError),
        )

    def make(self, cls, driver):
        store = object.__new__(cls)
        store._dsn, store._psycopg = self.DSN, driver
        return store

    def test_connect_rows_and_errors(self):
        import jobqueue

        for cls, logger, prefix, app, error in self.stores():
            with self.subTest(store=cls.__name__):
                self.assertNotIn("SECRET", repr(self.make(cls, _RecordingDriver())))
                driver = _RecordingDriver([[(1, "a")], None])
                store = self.make(cls, driver)
                with store.transaction() as conn:
                    self.assertEqual(store._rows(conn, "SELECT %s", (1,)), [(1, "a")])
                    self.assertEqual(store._rows(conn, "SELECT 1"), [])
                want = {
                    "connect_timeout": jobqueue.CONNECT_TIMEOUT_S,
                    "application_name": app,
                    "options": jobqueue.pg_options(jobqueue.STATEMENT_TIMEOUT_MS),
                }
                if cls is hs.PgHistoryStore:
                    want["autocommit"] = False
                self.assertEqual(driver.connects, [((self.DSN,), want)])
                self.assertEqual(driver.statements, [("SELECT %s", (1,)), ("SELECT 1", None)])
                for kw, text in (
                    ({"run_error": QueryCanceled("x")}, f"{prefix}: database error"),
                    ({"connect_error": _FakeDriverError("x")}, f"{prefix}: cannot connect to the database"),
                ):
                    failing = self.make(cls, _FakeDriver(**kw))
                    with self.assertLogs(logger, level="WARNING") as logs, self.assertRaises(error) as raised:
                        with failing.transaction() as conn:
                            failing._rows(conn, "SELECT 1")
                    self.assertIs(type(raised.exception), error)
                    self.assertEqual(str(raised.exception), text)
                    self.assertEqual(len(logs.records), 1)
                    self.assertTrue(logs.records[0].getMessage().startswith(text + " (StoreError "))

    def test_the_account_salt_is_one_statement_for_every_store(self):
        seen = set()
        for cls, *_rest in self.stores():
            if cls is hs.PgHistoryStore:  # its salt goes through meta_setdefault (the worker's account check)
                continue
            with self.subTest(store=cls.__name__):
                driver = _RecordingDriver([[("ab" * 32,)]])
                fp = self.make(cls, driver).account_fp(12345)
                self.assertEqual(fp, ps.fingerprint("ab" * 32, "12345"))
                [(sql, params)] = driver.statements
                self.assertEqual((params[0], params[2]), ("fp_salt", "fp_salt"))
                seen.add(sql)
        driver = _RecordingDriver([[("v",)]])
        self.assertEqual(self.make(hs.PgHistoryStore, driver).meta_setdefault("fp_salt", "x"), "v")
        seen.add(driver.statements[0][0])
        self.assertEqual(len(seen), 1, seen)
        self.assertIn("ON CONFLICT (key) DO NOTHING RETURNING value", seen.pop())

    def test_one_migration_lock(self):
        import analysis_store
        import checkin_store
        import jobqueue

        self.assertEqual(
            {
                hs.MIGRATE_LOCK_ID,
                checkin_store.MIGRATE_LOCK_ID,
                analysis_store.MIGRATE_LOCK_ID,
                jobqueue.MIGRATE_LOCK_ID,
            },
            {0x636F6163},
        )
        for cls in (checkin_store.PgCheckinStore, analysis_store.PgAnalysisStore):
            with self.subTest(store=cls.__name__):
                driver = _RecordingDriver()
                self.make(cls, driver).migrate()
                self.assertIn(("SELECT pg_advisory_xact_lock(%s)", (0x636F6163,)), driver.statements)


if __name__ == "__main__":
    unittest.main()
