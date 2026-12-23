"""Tests for plan_review_week on a day a red flag was logged (1.4.6): it says red_flag_note and offers no swap for today.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_plan_review_red_flag.py

Standard library only. A module of its own: test_plan_review_tools.py is over the line limit.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import unittest
from unittest import mock

import daily_status as ds
import plan_activate
import plan_review as pr
import plan_review_tools as prt
import plan_store as ps
import plan_tools as pt
import plan_writes as pw
import red_flag_days as rfd
import test_plan_review as runs
import test_plan_review_sports as sports
import test_plan_review_tools as cases

NOTE = ds.RED_FLAG_DAY_EN["pain",]


class RedFlagDay(unittest.TestCase):
    """The threshold day of test_plan_review_tools.RedDay (2027-12-14), through plan_review_week."""

    def setUp(self):
        self.flow = flow = cases.RedDay("test_apply_eases_only_todays_workout")
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow._quiet_feedback()
        flow.today = dt.date(2027, 12, 14)
        flow.clock.advance(days=8)

    def review(self, level):
        self.flow.level = level
        return self.flow.review(week_start="2027-11-29")

    def test_no_swap_and_the_note(self):
        before = self.review(("red", ("rest",)))  # red by its data: the swap, and nothing new in the answer
        self.assertEqual([c["rule"] for c in before["changes"]], ["A8"])
        self.assertNotIn("red_flag_note", before)
        self.assertNotIn(prt.NOTE_RED_FLAG, before["note"])
        out = self.review(("red", ("rest",), NOTE))  # logged later that day: the stored proposal goes too
        self.assertEqual((out["red_flag_note"], out["changes"]), (NOTE, []))
        self.assertIn(prt.NOTE_RED_FLAG, out["note"])
        self.assertIsNone(out["apply"]["token"])
        self.assertEqual((out["metrics"]["today_level"], out["metrics"]["today_caps"]), ("red", ["rest"]))
        self.assertEqual(out["rules_version"], before["rules_version"])
        self.assertLess(list(out).index("red_flag_note"), list(out).index("changes"))


class LoggedAfterTheReview(unittest.TestCase):
    """1.4.6, third pass: an A8 swap proposed (or accepted) before the red flag was logged does not go through after it."""

    setUp = RedFlagDay.setUp
    review = RedFlagDay.review

    def propose(self):
        out = self.review(("green", ("no_hard",)))
        self.assertEqual([c["rule"] for c in out["changes"]], ["A8"])
        return out["apply"]["token"], ",".join(out["apply"]["change_ids"])

    def mark(self, source=rfd.SOURCE_DATE):
        flow = self.flow
        flow.store.mark_red_flag(flow.store.account_fp("123456"), source, flow.today, flow.today)

    def writes(self):
        return [c for c in self.flow.garmin.calls if c[0] in ("POST", "PUT", "DELETE")]

    def version(self):
        return self.flow.store.get_plan(self.flow.store.account_fp("123456"), self.flow.pid)["latest_version"]

    def accept(self, ids):
        return json.loads(cases.run(self.flow.plans.preview(plan_id=self.flow.pid, accept_changes=ids)))

    def test_the_earlier_token_writes_nothing(self):
        token, ids = self.propose()
        self.mark()
        before, asked = self.writes(), len(self.flow.confirm_calls)
        out = self.flow.apply(token, ids)
        self.assertEqual((out["status"], out["reason"], out["red_flag_note"]), ("refused", "red_flag", NOTE))
        self.assertLess(list(out).index("red_flag_note"), list(out).index("note"))
        self.assertEqual((self.writes(), self.version()), (before, 1))
        self.assertEqual(len(self.flow.confirm_calls), asked)  # refused before the form
        self.assertEqual({c["status"] for c in self.flow.store.changes_of(self.flow.pid, [ids])}, {"proposed"})

    def test_a_flag_logged_while_the_form_was_open(self):
        token, ids = self.propose()
        before = self.writes()

        async def confirm(ctx, **summary):
            self.mark()
            return "accepted"

        self.flow.writes._confirm = confirm
        self.assertEqual(self.flow.apply(token, ids)["red_flag_note"], NOTE)
        self.assertEqual((self.writes(), self.version()), (before, 1))

    def test_marks_that_cannot_be_read_write_nothing(self):
        token, ids = self.propose()
        before = self.writes()
        with (
            mock.patch.object(self.flow.store, "red_flag_held", side_effect=ps.StoreError("down SECRET")),
            self.assertLogs("garmin_ext.plans", "WARNING") as logs,
        ):
            text = cases.run(self.flow.writes.apply(self.flow.pid, token, ids))
            accepted = cases.run(self.flow.plans.preview(plan_id=self.flow.pid, accept_changes=ids))
        self.assertIn("nothing was written", text)
        self.assertTrue(accepted.startswith("No data"), accepted)
        self.assertEqual((self.writes(), self.version()), (before, 1))
        self.assertNotIn("SECRET", "".join(logs.output))

    def test_a_done_token_still_replays(self):
        token, ids = self.propose()
        self.assertEqual(self.flow.apply(token, ids)["status"], "done")
        self.mark()
        self.assertTrue(self.flow.apply(token, ids)["replayed"])
        self.assertEqual(self.review(("green", ()))["changes"], [])  # applied: left out all the same

    def test_accept_changes_refuses_it(self):
        _token, ids = self.propose()
        self.mark(rfd.SOURCE_SYMPTOMS)
        out = self.accept(ids)
        self.assertEqual((list(out)[1], out["red_flag_note"]), ("red_flag_note", ds.RED_FLAG_DAY_EN["symptoms",]))
        self.assertEqual([(r["change_id"], r["rule"]) for r in out["changes"]["refused"]], [(ids, "red_flag")])
        self.assertEqual((out["stored"]["changed"], self.version()), (False, 1))
        self.assertIn(pt.NOTE_RED_FLAG_TODAY, out["note"])

    def test_an_accepted_one_is_left_out_of_the_review_and_of_the_next_version(self):
        _token, ids = self.propose()
        self.assertEqual(self.accept(ids)["changes"]["applied"], [ids])
        self.assertEqual([c["change_id"] for c in self.review(("green", ("no_hard",)))["changes"]], [ids])
        self.mark()
        out = self.review(("green", ("no_hard",)))
        self.assertEqual((out["red_flag_note"], out["changes"]), (NOTE, []))
        self.assertEqual([r["rule"] for r in self.accept(ids)["changes"]["refused"]], ["red_flag"])


class Commit(unittest.TestCase):
    """1.4.6, last pass: plan_commit writes no session of today on a red-flag day; the later days stay possible."""

    TODAY = dt.date(2027, 12, 14)
    mark = LoggedAfterTheReview.mark
    writes = LoggedAfterTheReview.writes

    def setUp(self):
        self.flow = flow = cases.RedDay("test_apply_eases_only_todays_workout")
        flow.COMMIT_DAYS = 3  # nothing of this week is on Garmin yet
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow.today = self.TODAY
        flow.clock.advance(days=8)

    def preview(self, days=4):
        args = {**cases.tpt.ARGS, "plan_id": self.flow.pid}
        return json.loads(cases.run(self.flow.plans.preview(**args, commit_days=days)))["commit"]

    def commit(self, token):
        return json.loads(cases.run(self.flow.writes.commit(self.flow.pid, token)))

    def written(self, out):
        return [w["date"] for w in out["written"]]

    def test_a_token_from_before_the_flag(self):
        got = self.preview()
        self.assertEqual(got["dates"][0], "2027-12-14")
        self.assertNotIn("red_flag_note", got)
        self.mark()
        before, asked = self.writes(), len(self.flow.confirm_calls)
        out = self.commit(got["token"])
        self.assertEqual((out["status"], out["reason"], out["red_flag_note"]), ("refused", "red_flag", NOTE))
        self.assertLess(list(out).index("red_flag_note"), list(out).index("note"))
        self.assertEqual((self.writes(), len(self.flow.confirm_calls)), (before, asked))
        # the way on: a new preview's token holds the later days only
        again = self.preview()
        self.assertEqual((list(again)[0], again["red_flag_note"]), ("red_flag_note", NOTE))
        self.assertEqual(again["dates"], got["dates"][1:])
        done = self.commit(again["token"])
        self.assertEqual((done["status"], self.written(done)), ("done", got["dates"][1:]), done)

    def test_a_flag_logged_while_the_form_was_open(self):
        token, before = self.preview()["token"], self.writes()

        async def confirm(ctx, **summary):
            self.mark()
            return "accepted"

        self.flow.writes._confirm = confirm
        self.assertEqual(self.commit(token)["red_flag_note"], NOTE)
        self.assertEqual(self.writes(), before)

    def test_a_token_that_is_only_today(self):
        token = self.preview(days=1)["token"]
        self.mark()
        self.assertEqual(self.commit(token)["reason"], "red_flag")
        got = self.preview(days=1)
        self.assertEqual((got["token"], got["why"], got["ops"]), (None, pw.WHY_ONLY_TODAY, []))

    def test_an_accepted_swap_from_before_the_flag(self):
        """The reviewed third pass's open way: accepted in plan_preview, written by plan_commit after the flag."""
        self.flow._quiet_feedback()
        self.flow.level = ("green", ("no_hard",))
        ids = self.flow.review(week_start="2027-11-29")["changes"][0]["change_id"]
        token = LoggedAfterTheReview.accept(self, ids)["commit"]["token"]
        self.mark()
        before = self.writes()
        self.assertEqual(self.commit(token)["reason"], "red_flag")
        self.assertEqual(self.writes(), before)

    def test_what_is_already_there_or_later_goes_through(self):
        got = self.preview(days=9)
        first = self.commit(got["token"])  # the write budget ends this call: today's session is written
        self.assertEqual((first["status"], self.written(first)[0]), ("partial", "2027-12-14"))
        self.mark()
        done = self.commit(got["token"])
        self.assertNotEqual(done["status"], "refused", done)
        self.assertNotIn("2027-12-14", self.written(done))

    def test_a_token_of_the_day_before_leaves_today_alone_as_before(self):
        self.flow.today = self.TODAY - dt.timedelta(days=1)
        token = self.preview()["token"]
        self.flow.today = self.TODAY
        self.mark()
        out = self.commit(token)
        self.assertEqual([k["date"] for k in out["kept"] if k["reason"] == "today"], ["2027-12-14"])
        self.assertNotIn("2027-12-14", self.written(out))

    def test_marks_that_cannot_be_read(self):
        token, before = self.preview()["token"], self.writes()
        down = mock.patch.object(self.flow.store, "red_flag_held", side_effect=ps.StoreError("down SECRET"))
        with down, self.assertLogs("garmin_ext.plans", "WARNING") as logs:
            self.assertIn("nothing was written", cases.run(self.flow.writes.commit(self.flow.pid, token)))
            self.assertIsNone(self.preview()["token"])
        self.assertEqual(self.writes(), before)
        self.assertNotIn("SECRET", "".join(logs.output))
        self.assertEqual(self.written(self.commit(token))[0], "2027-12-14")  # no flag: as before

    def test_deletes_stay_possible(self):
        self.commit(self.preview()["token"])
        self.mark()
        got = json.loads(cases.run(self.flow.writes.cancel(self.flow.pid)))
        self.assertEqual([k["date"] for k in got["kept"] if k["reason"] == "today"], ["2027-12-14"])
        out = json.loads(cases.run(self.flow.writes.cancel(self.flow.pid, got["cancel"]["token"])))
        self.assertIn(out["status"], ("done", "partial"))
        self.assertTrue(out["deleted"])

    def test_a_replaced_workout_of_today_left_on_garmin_is_still_deleted(self):
        old = {"op": "delete", "key": "20271214-run~abcd1234", "date": "2027-12-14"}
        new = {"op": "create", "key": "20271214-run", "date": "2027-12-14", "dto_hash": "b" * 64}
        rows = [{"workout_key": "20271214-run", "date_local": self.TODAY, "state": "scheduled", "dto_hash": "a" * 64}]
        self.assertEqual(pw.without_today([new, old], rows, self.TODAY), [])  # the workout to be replaced stays
        rows.append({**rows[0], "workout_key": old["key"]})
        self.assertEqual(pw.without_today([new, old], rows, self.TODAY), [old])
        self.assertFalse(pw.writes_today(new, {**rows[0], "linked_activity_id": 5}, self.TODAY))


class Activate(unittest.TestCase):
    """plan_activate changes only this server's database: it works on a red-flag day and says the note first."""

    def setUp(self):
        self.flow = flow = cases.Flow("test_review_proposes_and_nothing_changes_until_approved")
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        self.svc = plan_activate.ActivateService(lambda: flow.store, lambda: flow.today)

    mark = LoggedAfterTheReview.mark

    def start(self):
        return json.loads(self.svc.activate(self.flow.pid, 1))

    def test_the_note_comes_first(self):
        plain = self.start()
        self.assertEqual(list(plain), ["plan_id", "version", "status", "changed", "note"])
        self.mark()
        self.assertEqual(self.start(), {"red_flag_note": NOTE, **plain})
        self.assertEqual(list(self.start())[0], "red_flag_note")
        with (
            mock.patch.object(self.flow.store, "red_flag_held", side_effect=ps.StoreError("down")),
            self.assertLogs("garmin_ext.plans", "WARNING"),
        ):
            self.assertEqual(self.start(), {"unchecked_note": ds.UNCHECKED_NOTE_EN, **plain})

    def test_a_new_version_is_followed(self):
        ids = ",".join(c["change_id"] for c in self.flow.review()["changes"])
        version = LoggedAfterTheReview.accept(self, ids)["stored"]["version"]
        self.mark()
        out = json.loads(self.svc.activate(self.flow.pid, version))
        self.assertEqual((out["red_flag_note"], out["changed"], out["version"]), (NOTE, True, version))


class LaterDays(unittest.TestCase):
    """The changes of later days go through on a red-flag day, by both ways, and the swap of today beside them does not."""

    def setUp(self):
        self.flow = flow = cases.Flow("test_review_proposes_and_nothing_changes_until_approved")
        flow.setUp()
        self.addCleanup(flow.doCleanups)

    mark = LoggedAfterTheReview.mark
    accept = LoggedAfterTheReview.accept

    def swap(self):
        """A stored swap of today's session, as A8 proposes one."""
        flow = self.flow
        row = flow.store.changes_of(flow.pid)[0]
        cid = "c" + "a" * 16
        flow.store.changes[cid] = {
            **row,
            "change_id": cid,
            "rule": "A8",
            "kind": "easy_today",
            "status": "approved",
            "to_value": {"edits": [{"op": "easy_day", "date": flow.today.isoformat()}]},
        }
        return cid

    def test_a_token_for_later_days_is_written(self):
        out = self.flow.review()
        self.mark()
        done = self.flow.apply(out["apply"]["token"], ",".join(out["apply"]["change_ids"]))
        self.assertEqual(done["status"], "done", done)

    def test_accept_takes_the_later_ones_and_refuses_todays(self):
        ids = self.flow.review()["apply"]["change_ids"]
        self.mark()
        plain = self.accept(",".join(ids))
        self.assertEqual(sorted(plain["changes"]["accepted"]), sorted(ids))
        self.assertNotIn("red_flag_note", plain)
        cid = self.swap()
        for row in self.flow.store.versions.values():
            row["body"].pop("kind", None)  # as a plan stored by an older release
        out = self.accept(",".join([*ids, cid]))
        self.assertEqual((list(out)[0], out["red_flag_note"]), ("red_flag_note", NOTE))
        self.assertIn((cid, "red_flag"), [(r["change_id"], r["rule"]) for r in out["changes"]["refused"]])
        self.assertNotIn(cid, out["changes"]["accepted"])


class EveryReview(unittest.TestCase):
    """1.4.6, second pass: the marks are read whatever session today has; the daily status is not."""

    def setUp(self):
        self.flow = flow = cases.Flow("test_review_proposes_and_nothing_changes_until_approved")
        flow.setUp()  # pain 5 and easy RPE 6 two weeks running: A4 and A6; today has no session A8 looks at
        self.addCleanup(flow.doCleanups)
        flow.review_svc._daily_level = self.no_daily

    async def no_daily(self, client, day):
        self.fail("the daily status is read only for a session A8 can ease")

    def mark(self, source=rfd.SOURCE_CHECKIN, days=0):
        day = self.flow.today - dt.timedelta(days=days)
        self.flow.store.mark_red_flag(self.flow.store.account_fp("123456"), source, day, day)

    def test_the_note_comes_first_and_no_advice_beside_it(self):
        before = self.flow.review()
        self.assertNotIn("red_flag_note", before)
        self.assertIn("physiotherapist or doctor", json.dumps(before))
        self.mark()
        out = self.flow.review()
        self.assertEqual((list(out)[1], out["red_flag_note"]), ("red_flag_note", NOTE))
        self.assertIn(prt.NOTE_RED_FLAG, out["note"])
        self.assertNotIn("physiotherapist or doctor", json.dumps(out))
        self.assertEqual([c for c in out["changes"] if "advice" in c], [])
        self.assertTrue(out["changes"])  # what eases later days stays
        kept = [c["change_id"] for c in before["changes"] if c["kind"] not in ("pain_advice", "threshold_retest")]
        self.assertEqual([c["change_id"] for c in out["changes"]], kept)

    def test_symptoms_and_both_are_named(self):
        self.mark(rfd.SOURCE_SYMPTOMS)
        self.assertEqual(self.flow.review()["red_flag_note"], ds.RED_FLAG_DAY_EN["symptoms",])
        self.mark(rfd.SOURCE_DATE)
        self.assertEqual(self.flow.review()["red_flag_note"], ds.RED_FLAG_DAY_EN["pain", "symptoms"])

    def test_yesterdays_is_over(self):
        plain = self.flow.review()
        self.mark(days=1)
        out = self.flow.review()
        for answer in (plain, out):
            answer.pop("apply")  # a new token each time
        self.assertEqual(out, plain)

    def test_marks_that_cannot_be_read_are_said(self):
        with (
            mock.patch.object(self.flow.store, "red_flag_held", side_effect=ps.StoreError("down SECRET")),
            self.assertLogs("garmin_ext.plans", "WARNING") as logs,
        ):
            out = self.flow.review()
        self.assertEqual((list(out)[1], out["unchecked_note"]), ("unchecked_note", ds.UNCHECKED_NOTE_EN))
        self.assertIn(prt.NOTE_UNCHECKED, out["note"])
        self.assertNotIn("SECRET", "".join(logs.output))

    def test_a_change_that_is_only_advice_waits(self):
        """pain_advice and A5's threshold retest change no session: they are advice, and not for today."""
        got = []
        real = pr.review_plan

        def with_advice(*args):
            review = real(*args)
            got.append(len(review["changes"]))
            only = {
                **review["changes"][0],
                "change_id": pr.change_id(*args[:1], args[2], "A5", "retest"),
                "kind": "threshold_retest",
                "edits": [],
            }
            review["changes"].append({**only, "advice": "A 30-minute time trial."})
            return review

        with mock.patch.object(prt.pr, "review_plan", with_advice):
            self.assertIn("time trial", json.dumps(self.flow.review()))
            self.mark()
            out = self.flow.review()
        self.assertEqual(len(out["changes"]), got[-1])
        self.assertNotIn("time trial", json.dumps(out))

    def test_the_description_names_both_notes(self):
        for text in (prt.DESCRIPTION, prt.DESCRIPTION + prt.DESCRIPTION_APPLY):
            self.assertIn("Say red_flag_note or unchecked_note first, word for word", text)
            self.assertLess(len(text), 2048)


class Reader(unittest.TestCase):
    def test_the_default_reader_hands_the_note_on(self):
        async def build(client, date):
            return {"level": "red", "red_flag_note": NOTE, "caps": [{"cap": "rest", "source": ds.RED_FLAG_LOGGED}]}

        with mock.patch.object(prt.ds, "build_daily_status", build):
            got = asyncio.run(prt.default_daily_level(object(), dt.date(2027, 12, 14)))
        self.assertEqual(got, ("red", ("rest",), NOTE))
        self.assertEqual((prt.daily_today_of(got), prt.red_flag_note_of(got)), (("red", ("rest",)), NOTE))
        for other in (("red", ("rest",)), "red", None, ("red", (), None)):
            self.assertIsNone(prt.red_flag_note_of(other))


class EverySport(unittest.TestCase):
    """A run, a ride and a swim of today: A8 as before without a red flag, nothing with one."""

    CASES = (
        (runs.Review, "test_a8_red_day_with_quality_today"),
        (sports.SportReview, "test_a8_red_day_with_quality_today"),
        (sports.SwimReview, "test_a8_red_day_with_quality_today"),
    )

    def test_a8_is_silent(self):
        for cls, name in self.CASES:
            with self.subTest(cls=cls.__name__):
                case = cls(name)
                case.setUp()
                self.addCleanup(case.doCleanups)
                swaps = 0
                for n in range(7):  # the quality day and the long run's
                    case.today = runs.NEXT + dt.timedelta(days=n)
                    health = pr.Health(today_level="red", today_caps=("rest",))
                    plain = [c for c in case.review(health=health)["changes"] if c["rule"] == "A8"]
                    swaps += len(plain)
                    out = case.review(health=dataclasses.replace(health, red_flag=True))
                    self.assertEqual([c for c in out["changes"] if c["rule"] == "A8"], [])
                self.assertGreater(swaps, 0)


if __name__ == "__main__":
    unittest.main()
