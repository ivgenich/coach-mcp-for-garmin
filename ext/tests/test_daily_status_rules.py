"""Tests for daily_status: the flags, the level and its reason, the recommendation, and what "missing" lists."""

from __future__ import annotations

import unittest

from test_daily_status_support import (
    DAY,
    DONE_EASY,
    DONE_HARD,
    EASY,
    FakeClient,
    HARD,
    HAVE_UPSTREAM,
    KeyModeClient,
    NEXT,
    OK_TREND,
    PAIN,
    PREV,
    PREV2,
    build,
    default_data,
    flag,
    load,
    recovery,
    setUpModule as setUpModule,
    tearDownModule as tearDownModule,
)

import daily_status as ds


def rules(rec=None, ld=None, today=(), trend=OK_TREND):
    today = None if today is None else list(today)
    flags, missing = ds.evaluate_rules(rec or recovery(), ld or load(), today, trend)
    return [f["id"] for f in flags], missing, flags


# --- rules --------------------------------------------------------------------


class Flags(unittest.TestCase):
    def test_baseline_has_no_flags_and_nothing_missing(self):
        ids, missing, _ = rules()
        self.assertEqual(ids, [])
        self.assertEqual(missing, [])

    def test_low_hrv_at_threshold(self):
        self.assertEqual(rules(recovery(hrv=50, hrv_7d=60))[0], ["low_hrv"])
        self.assertEqual(rules(recovery(hrv=51, hrv_7d=60))[0], [])

    def test_high_rhr_at_threshold(self):
        self.assertEqual(rules(recovery(rhr=53, rhr_7d=48))[0], ["high_rhr"])
        self.assertEqual(rules(recovery(rhr=52, rhr_7d=48))[0], [])

    def test_short_sleep_below_six_hours(self):
        self.assertEqual(rules(recovery(sleep_hours=5.99))[0], ["short_sleep"])
        self.assertEqual(rules(recovery(sleep_hours=6.0))[0], [])

    def test_sleep_debt_supersedes_short_sleep(self):
        ids, _, flags = rules(recovery(sleep_hours=5.99, sleep_hours_prev=5.99))
        self.assertEqual(ids, ["sleep_debt"])
        self.assertEqual(flags[0]["level"], "red")
        self.assertEqual(rules(recovery(sleep_hours=5.99, sleep_hours_prev=6.0))[0], ["short_sleep"])

    def test_short_sleep_still_fires_when_previous_night_missing(self):
        ids, missing, _ = rules(recovery(sleep_hours=4.5, sleep_hours_prev=None))
        self.assertEqual(ids, ["short_sleep"])
        self.assertEqual(missing, ["recovery.sleep_hours_prev"])

    def test_low_readiness_below_forty(self):
        self.assertEqual(rules(recovery(readiness=39))[0], ["low_readiness"])
        self.assertEqual(rules(recovery(readiness=40))[0], [])

    def test_load_spike_from_garmin_status(self):
        for status in ("HIGH", "VERY_HIGH"):
            ids, missing, flags = rules(ld=load(acwr_status=status, acwr=1.0))
            self.assertEqual(ids, ["load_spike"], status)
            self.assertIn("HIGH", flags[0]["label_en"])
            self.assertEqual(missing, [])
        # A status short of HIGH never makes a spike, whatever the ratio.
        self.assertEqual(rules(ld=load(acwr_status="OPTIMAL", acwr=2.0))[0], ["load_rising"])
        self.assertEqual(rules(ld=load(acwr_status="LOW", acwr=0.4))[0], [])

    def test_load_rising_fires_with_a_status_present(self):
        # Garmin always sends a status: the ratio alone decides load_rising.
        self.assertEqual(rules(ld=load(acwr_status="OPTIMAL", acwr=1.31))[0], ["load_rising"])
        self.assertEqual(rules(ld=load(acwr_status="OPTIMAL", acwr=1.3))[0], [])
        ids, missing, flags = rules(ld=load(acwr_status="OPTIMAL", acwr=None))
        self.assertEqual((ids, missing), ([], ["load.acwr"]))
        # A spike suppresses it and then needs no ratio.
        ids, _, flags = rules(ld=load(acwr_status="HIGH", acwr=1.4))
        self.assertEqual((ids, flags[0]["level"]), (["load_spike"], "red"))
        self.assertEqual(rules(ld=load(acwr_status="VERY_HIGH", acwr=None))[:2], (["load_spike"], []))
        self.assertEqual(rules(ld=load(acwr_status="OPTIMAL", acwr=1.4))[2][0]["level"], "yellow")

    def test_ratio_rules_only_when_status_missing(self):
        cases = [(1.3, []), (1.31, ["load_rising"]), (1.5, ["load_rising"]), (1.51, ["load_spike"])]
        for acwr, expected in cases:
            ids, missing, _ = rules(ld=load(acwr_status=None, acwr=acwr))
            self.assertEqual(ids, expected, acwr)
            self.assertEqual(missing, ["load.acwr_status"])

    def test_load_spike_suppresses_load_rising(self):
        ids, _, flags = rules(ld=load(acwr_status=None, acwr=1.8))
        self.assertEqual(ids, ["load_spike"])
        self.assertIn("1.5", flags[0]["label_en"])

    def test_load_rules_skipped_without_status_and_ratio(self):
        ids, missing, _ = rules(ld=load(acwr_status=None, acwr=None))
        self.assertEqual(ids, [])
        self.assertEqual(missing, ["load.acwr_status", "load.acwr"])

    def test_recovery_incomplete_only_on_hard_day(self):
        self.assertEqual(rules(recovery(recovery_hours=6.0), today=[HARD])[0], ["recovery_incomplete"])
        self.assertEqual(rules(recovery(recovery_hours=5.9), today=[HARD])[0], [])
        self.assertEqual(rules(recovery(recovery_hours=20.0), today=[EASY])[0], [])
        self.assertEqual(rules(recovery(recovery_hours=20.0), today=[EASY, HARD])[0], ["recovery_incomplete"])

    def test_completed_workouts_do_not_make_the_day_hard(self):
        self.assertEqual(rules(recovery(recovery_hours=20.0), today=[DONE_HARD])[0], [])
        self.assertEqual(rules(recovery(recovery_hours=20.0), today=[DONE_HARD, EASY])[0], [])
        self.assertEqual(rules(recovery(recovery_hours=20.0), today=[DONE_EASY, HARD])[0], ["recovery_incomplete"])

    def test_recovery_incomplete_skipped_without_input(self):
        ids, missing, _ = rules(recovery(recovery_hours=None), today=[HARD])
        self.assertEqual((ids, missing), ([], ["recovery.recovery_hours"]))
        ids, missing, _ = rules(recovery(recovery_hours=20.0), today=None)
        self.assertEqual((ids, missing), ([], ["today"]))

    def test_hrv_low_trend_needs_three_days_below(self):
        below = [(48, 50), (47, 50), (49, 50)]
        ids, _, flags = rules(recovery(hrv_7d=48), trend=below)
        self.assertEqual(ids, ["hrv_low_trend"])
        self.assertEqual(flags[0]["level"], "red")
        # Equal to balancedLow is not below it.
        self.assertEqual(rules(recovery(hrv_7d=48), trend=[(48, 50), (50, 50), (49, 50)])[0], [])
        # The report day's own value comes from the status fields.
        self.assertEqual(rules(recovery(hrv_7d=55), trend=below)[0], [])

    def test_hrv_low_trend_skipped_when_a_day_is_missing(self):
        ids, missing, _ = rules(recovery(hrv_7d=48), trend=[(48, 50), (47, 50), None])
        self.assertEqual((ids, missing), ([], ["hrv_trend.d-2"]))
        ids, missing, _ = rules(recovery(hrv_7d=48, hrv_range=None), trend=[None, (47, 50), (49, 50)])
        self.assertEqual((ids, missing), ([], ["recovery.hrv_range"]))
        rec = recovery(hrv_7d=48, hrv_range={"low_upper": None, "balanced_low": None, "balanced_upper": None})
        self.assertEqual(rules(rec, trend=[None, (47, 50), (49, 50)])[1], ["recovery.hrv_range.balanced_low"])

    def test_rule_with_missing_input_is_skipped_not_counted(self):
        ids, missing, _ = rules(recovery(rhr=None, hrv=None, readiness=None))
        self.assertEqual(ids, [])
        self.assertEqual(missing, ["recovery.hrv", "recovery.rhr", "recovery.readiness"])

    def test_labels_state_thresholds(self):
        expected = {
            "low_hrv": "10",
            "hrv_low_trend": "3",
            "high_rhr": "5",
            "short_sleep": "6",
            "sleep_debt": "6",
            "low_readiness": "40",
            "load_rising": "1.3",
            "recovery_incomplete": "6",
        }
        for flag_id, number in expected.items():
            self.assertIn(number, ds.flag_label(flag_id), flag_id)
        self.assertEqual(ds.flag_label("short_sleep"), "Short sleep: under 6 h")
        self.assertEqual(ds.flag_label("low_readiness"), "Low readiness: Training Readiness below 40")
        self.assertEqual(ds.flag_label("load_spike", by_status=True), "Load spike: ACWR status HIGH or VERY_HIGH")
        self.assertEqual(
            ds.flag_label("recovery_incomplete"), "Recovery not finished: 6 h or more on a hard or long day"
        )
        self.assertIn("1.5", ds.flag_label("load_spike"))


class LevelAndRecommendation(unittest.TestCase):
    def test_level_counting(self):
        rec = recovery()
        self.assertEqual(ds.level_of([], rec), "green")
        self.assertEqual(ds.level_of([flag("short_sleep")], rec), "yellow")
        self.assertEqual(ds.level_of([flag("short_sleep"), flag("low_hrv")], rec), "yellow")
        self.assertEqual(ds.level_of([flag("short_sleep"), flag("low_hrv"), flag("high_rhr")], rec), "red")
        self.assertEqual(ds.level_of([flag("sleep_debt")], rec), "red")

    def test_incomplete_only_without_sleep_and_readiness(self):
        empty = recovery(sleep_hours=None, readiness=None)
        self.assertEqual(ds.level_of([], empty), "incomplete")
        self.assertEqual(ds.level_of([flag("high_rhr")], empty), "incomplete")
        self.assertEqual(ds.level_of([flag("load_spike")], empty), "red")
        self.assertEqual(ds.level_of([], recovery(sleep_hours=None)), "green")
        self.assertEqual(ds.level_of([], recovery(readiness=None)), "green")

    def test_recommendation_table(self):
        y1 = [flag("short_sleep")]
        y2 = [flag("short_sleep"), flag("low_hrv")]
        y3 = [flag("short_sleep"), flag("low_hrv"), flag("high_rhr")]
        red = [flag("sleep_debt")]
        cases = [
            ("green", [], [HARD], "as_planned"),
            ("green", [], [EASY], "as_planned"),
            ("yellow", y1, [HARD], "as_planned_may_stop"),
            ("yellow", y1, [EASY], "as_planned"),
            ("yellow", y2, [EASY, HARD], "zone2_or_shorten"),
            ("yellow", y2, [EASY], "as_planned"),
            ("red", red, [HARD], "short_zone2_or_rest"),
            ("red", red, [EASY], "shorten"),
            ("red", y3, [HARD], "short_zone2_or_rest"),
            ("red", y3, [EASY, EASY], "shorten"),
            ("red", red, [], "no_planned_workout"),
            ("incomplete", [], [], "no_planned_workout"),
            ("incomplete", [], [HARD], "no_recovery_data"),
            # Calendar unreadable: the cautious hard-day column.
            ("yellow", y1, None, "as_planned_may_stop"),
            ("red", red, None, "short_zone2_or_rest"),
            # Everything planned is done, whatever the level.
            ("green", [], [DONE_EASY], "done_today"),
            ("red", red, [DONE_HARD], "done_today"),
            ("incomplete", [], [DONE_HARD, DONE_EASY], "done_today"),
            # Only the workouts still ahead decide the column.
            ("yellow", y1, [DONE_HARD, EASY], "as_planned"),
            ("yellow", y2, [DONE_EASY, HARD], "zone2_or_shorten"),
            ("red", red, [DONE_HARD, EASY], "shorten"),
            ("incomplete", [], [DONE_HARD, EASY], "no_recovery_data"),
        ]
        for level, flags, today, expected in cases:
            with self.subTest(level=level, flags=len(flags), today=today):
                self.assertEqual(ds.recommend(level, flags, today), expected)
                self.assertIn(expected, ds.RECOMMENDATION_EN)

    def test_english_wording(self):
        self.assertEqual(ds.RECOMMENDATION_EN["no_planned_workout"], "No workout planned today.")
        self.assertEqual(ds.recommendation_en("done_today", [DONE_EASY]), "Today's workout is already done.")
        self.assertEqual(
            ds.recommendation_en("done_today", [DONE_EASY, DONE_HARD]), "Today's workouts are already done."
        )
        self.assertEqual(ds.recommendation_en("as_planned", [EASY, HARD]), "Train as planned.")
        self.assertEqual(
            ds.recommendation_en("as_planned_may_stop", [EASY]), "Train as planned; stop if it doesn't feel right."
        )
        self.assertEqual(
            ds.LEVEL_EN, {"green": "Green", "yellow": "Yellow", "red": "Red", "incomplete": "Incomplete data"}
        )

    def test_pain_cap_table(self):
        # Rules v3: (the table's code, level, today, the plan's hard session left today) -> the capped code.
        cases = [
            # A hard or long session left today: nothing above Zone 2.
            ("as_planned", "green", [HARD], False, "zone2_or_shorten"),
            ("as_planned_may_stop", "yellow", [HARD], False, "zone2_or_shorten"),
            ("zone2_or_shorten", "yellow", [HARD], False, "zone2_or_shorten"),
            ("short_zone2_or_rest", "red", [HARD], False, "short_zone2_or_rest"),
            ("no_recovery_data", "incomplete", [HARD], False, "zone2_or_shorten"),
            ("as_planned_may_stop", "yellow", None, False, "zone2_or_shorten"),  # calendar unknown: hard
            ("as_planned", "green", [DONE_HARD, HARD], False, "zone2_or_shorten"),
            # Only easy sessions left: an easy session is no hard session, the code stays.
            ("as_planned", "green", [EASY], False, "as_planned"),
            ("as_planned", "green", [DONE_HARD, EASY], False, "as_planned"),
            ("shorten", "red", [EASY], False, "shorten"),
            ("no_recovery_data", "incomplete", [EASY], False, "no_recovery_data"),
            ("no_planned_workout", "green", [], False, "no_planned_workout"),
            ("done_today", "green", [DONE_HARD], False, "done_today"),
            # The plan's own hard or long session still to do today counts too (not on the Garmin calendar).
            ("no_planned_workout", "green", [], True, "zone2_or_shorten"),
            ("no_planned_workout", "red", [], True, "short_zone2_or_rest"),
            ("as_planned", "green", [EASY], True, "zone2_or_shorten"),
            ("shorten", "red", [EASY], True, "short_zone2_or_rest"),
            ("done_today", "yellow", [DONE_EASY], True, "zone2_or_shorten"),
        ]
        for code, level, today, plan_hard, expected in cases:
            with self.subTest(code=code, level=level, today=today, plan_hard=plan_hard):
                self.assertEqual(ds.pain_capped(code, level, today, plan_hard), expected)

    def test_pain_cap_threshold_is_log_feedbacks(self):
        import plan_review
        import plan_tools
        import plan_tracking

        self.assertEqual(ds.PAIN_CAP_THRESHOLD, plan_tools.HOLD_PAIN)
        self.assertEqual(plan_tracking.PAIN_CAP, plan_tools.HOLD_PAIN)
        self.assertEqual(plan_review.REVIEW_RULES["pain"], plan_tools.HOLD_PAIN)
        self.assertIn("see a physiotherapist or doctor", ds.PAIN_CAP_ADVICE_EN)
        # Rules v4: the advice for pain logged by date says the same, names no plan session, and asks to tell the
        # coach, as log_feedback's note for that pain does.
        self.assertIn("see a physiotherapist or doctor", ds.PAIN_CAP_ADVICE_BY_DATE_EN)
        self.assertNotIn("plan session", ds.PAIN_CAP_ADVICE_BY_DATE_EN)
        self.assertIn("tell the coach", ds.PAIN_CAP_ADVICE_BY_DATE_EN)
        self.assertIn("tell the coach", plan_tools.NOTE_DAY_PAIN)

    def test_stronger_pain_over_every_pair(self):
        """Rules v4: of a plan session's pain and a record by date, stronger_pain keeps one: the higher pain, then
        sharp, then the later date; a tie keeps the plan session's. Either alone is returned as it is. Every pair
        of pain 0-10, sharp and two dates."""
        days = ("2026-12-01", "2026-12-02")
        items = [(p, sh, d) for p in range(11) for sh in (False, True) for d in days]
        self.assertIsNone(ds.stronger_pain(None, None))
        for pain, sharp, date in items:
            plan = ds.pain_cap_out({"workout_key": "k", "date": date, "pain": pain, "sharp": sharp})
            by_date = ds.day_pain_out({"date": date, "pain": pain, "sharp": sharp, "pain_location": "knee"})
            self.assertIs(ds.stronger_pain(plan, None), plan)
            self.assertIs(ds.stronger_pain(None, by_date), by_date)
            self.assertIs(ds.stronger_pain(plan, by_date), plan)  # a tie: the plan session's
            for other in items:
                theirs = ds.day_pain_out({"date": other[2], "pain": other[0], "sharp": other[1]})
                got = ds.stronger_pain(plan, theirs)
                self.assertIs(got, theirs if other > (pain, sharp, date) else plan, other)

    def test_day_pain_out_names_no_session(self):
        out = ds.day_pain_out(
            {"date": PREV, "pain": 5, "pain_location": "calf", "sharp": 1, "hard_left": 0, "workout_key": "x"}
        )
        self.assertEqual(
            out,
            {
                "source": "logged_by_date",
                "workout_key": None,
                "date": PREV,
                "role": None,
                "sport": None,
                "pain": 5,
                "pain_location": "calf",
                "sharp": True,
                "hard_left": False,
            },
        )
        self.assertIsNone(ds.day_pain_out(None))
        self.assertIsNone(ds.day_pain_out("pain"))
        self.assertEqual(ds.pain_cap_out(dict(PAIN))["source"], "plan_session")


class MissingEveryNull(unittest.TestCase):
    def nulls(self, out):
        """Every null field under the data sections, walked like missing_paths."""
        found = []

        def walk(value, path):
            if value is None:
                found.append(path)
            elif isinstance(value, dict):
                for k, v in value.items():
                    walk(v, f"{path}.{k}")

        for section in ds.MISSING_SECTIONS:
            walk(out.get(section), section)
        return found

    def test_spo2_null_is_listed(self):
        data = default_data()
        del data[f"sleep:{DAY}"]["wellnessSpO2SleepSummaryDTO"]
        out = build(FakeClient(data))
        self.assertEqual((out["recovery"]["spo2_avg"], out["recovery"]["spo2_min"]), (None, None))
        self.assertEqual(out["missing"][-2:], ["recovery.spo2_avg", "recovery.spo2_min"])

    def test_future_date_lists_every_null(self):
        out = build(date=NEXT)
        for path in (
            "recovery.body_battery",
            "recovery.stress_avg",
            "recovery.rem_min",
            "recovery.deep_min",
            "recovery.awake_min",
            "recovery.sleep_end_local",
            "recovery.body_battery_wake",
        ):
            self.assertIn(path, out["missing"])
        # Null by design: not listed. The timestamps are null with their values, which are listed.
        for path in ("recovery.readiness_latest", "recovery.readiness_at", "recovery.recovery_hours_at"):
            self.assertNotIn(path, out["missing"])
        self.assertIn("recovery.readiness", out["missing"])
        expected = set(self.nulls(out)) - ds.NULL_BY_DESIGN - set(ds.COMPANION_FIELDS)
        self.assertEqual(expected - set(out["missing"]), set())
        self.assertEqual(len(out["missing"]), len(set(out["missing"])))

    def test_old_entries_keep_their_order_first(self):
        out = build(FakeClient(fail={f"stats:{DAY}": RuntimeError("x"), f"hrv:{PREV2}": RuntimeError("x")}))
        text_part = [p for p in ds.TEXT_FIELDS if ds._path_value(out, p) is None]
        self.assertEqual(out["missing"][: len(text_part)], text_part)
        self.assertLess(out["missing"].index("hrv_trend.d-2"), out["missing"].index("recovery.body_battery"))
        self.assertLess(out["missing"].index("recovery.rhr_delta"), out["missing"].index("recovery.body_battery"))

    def test_unneeded_thresholds_are_not_listed(self):
        out = build()
        self.assertIsNone(out["thresholds_athlete"]["ftp_w"])
        self.assertEqual(
            out["missing"],
            [] if HAVE_UPSTREAM else ["today[0].structured", "tomorrow[0].structured", "tomorrow[1].structured"],
        )

    def test_key_mode_leaves_out_its_by_design_nulls(self):
        out = build(KeyModeClient(), date=DAY, key_mode=True)
        for path in ds.KEY_MODE_NULL:
            self.assertIsNone(ds._path_value(out, path), path)
            self.assertNotIn(path, out["missing"])
        for path in ("recovery.readiness", "recovery.recovery_hours", "load.acwr", "load.acwr_status", "today"):
            self.assertIn(path, out["missing"])
        # The same nulls in full mode (a failed source) are listed.
        full = build(FakeClient(fail={f"training_status:{DAY}": RuntimeError("x")}))
        for path in ("load.acute", "load.chronic", "load.acwr_percent"):
            self.assertIn(path, full["missing"])


class LevelReason(unittest.TestCase):
    def test_each_branch(self):
        rec, empty = recovery(), recovery(sleep_hours=None, readiness=None)
        cases = [
            # flags (as given), recovery -> (level, code, flags)
            ([], rec, ("green", "no_flags", [])),
            (["short_sleep"], rec, ("yellow", "yellow_flags", ["short_sleep"])),
            (["recovery_incomplete", "low_hrv"], rec, ("yellow", "yellow_flags", ["low_hrv", "recovery_incomplete"])),
            (
                ["low_readiness", "short_sleep", "low_hrv"],
                rec,
                ("red", "three_yellow_flags", ["low_hrv", "short_sleep", "low_readiness"]),
            ),
            (["load_spike", "short_sleep", "sleep_debt"], rec, ("red", "red_flag", ["sleep_debt", "load_spike"])),
            ([], empty, ("incomplete", "no_sleep_or_readiness", [])),
            (["high_rhr"], empty, ("incomplete", "no_sleep_or_readiness", [])),
            # a red flag wins over missing data
            (["hrv_low_trend", "high_rhr"], empty, ("red", "red_flag", ["hrv_low_trend"])),
        ]
        for ids, r, (level, code, counted) in cases:
            with self.subTest(ids=ids, recovery=r is rec):
                flags = [flag(i) for i in ids]
                self.assertEqual(ds.level_and_reason(flags, r), (level, {"code": code, "flags": counted}))
                self.assertEqual(ds.level_of(flags, r), level)

    def test_in_the_answer(self):
        out = build()
        self.assertEqual(list(out)[7:10], ["level_en", "level_reason", "recommendation"])
        self.assertEqual(out["level_reason"], {"code": "no_flags", "flags": []})
        # a hard session today with 8.5 h of recovery left: one yellow flag
        data = default_data()
        data["schedule"]["data"]["workoutScheduleSummariesScalar"][1]["scheduleDate"] = DAY
        out = build(FakeClient(data))
        self.assertEqual(out["level"], "yellow")
        self.assertEqual(out["level_reason"], {"code": "yellow_flags", "flags": ["recovery_incomplete"]})
        self.assertNotIn("level_reason", build(probe=True))


class RulesChecked(unittest.TestCase):
    """rules_checked (1.4.5): how many of the rules had their values. No flag, level or recommendation reads it."""

    EMPTY = {key: None for key in recovery()}
    NO_LOAD = {"acwr": None, "acwr_status": None}

    def checked(self, rec, ld, today, trend=OK_TREND):
        in_range = []
        flags, _ = ds.evaluate_rules(rec, ld, today, trend, in_range=in_range)
        return ds.rules_checked(flags, in_range, today)

    def test_a_full_day_checks_every_rule_that_applies(self):
        for today, of in (([HARD], 9), ([EASY], 8), ([DONE_HARD], 8), ([], 8)):
            with self.subTest(today=today):
                self.assertEqual(
                    self.checked(recovery(), load(), today),
                    {"checked": of, "of": of, "not_checked": [], "low": False},
                )

    def test_an_unknown_calendar_leaves_the_recovery_rule_unchecked(self):
        out = self.checked(recovery(), load(), None)
        self.assertEqual((out["checked"], out["of"], out["not_checked"]), (8, 9, ["recovery_incomplete"]))

    def test_a_rule_that_fired_or_gave_way_to_a_stronger_flag_was_checked(self):
        debt = self.checked(recovery(sleep_hours=5, sleep_hours_prev=5), load(), [EASY])
        spike = self.checked(recovery(), load(acwr=None, acwr_status="HIGH"), [EASY])
        for out in (debt, spike):
            self.assertEqual((out["checked"], out["not_checked"]), (8, []))

    def test_low_is_under_half(self):
        three = {**self.EMPTY, "sleep_hours": 7.0, "sleep_hours_prev": 7.0, "rhr": 48, "rhr_7d": 48}
        out = self.checked(three, self.NO_LOAD, [], None)
        self.assertEqual((out["checked"], out["of"], out["low"]), (3, 8, True))
        out = self.checked({**three, "readiness": 70}, self.NO_LOAD, [], None)
        self.assertEqual((out["checked"], out["of"], out["low"]), (4, 8, False))

    def test_a_green_day_on_one_night_says_so(self):
        data = {f"sleep:{DAY}": default_data()[f"sleep:{DAY}"]}
        out = build(FakeClient(data), text_format="markdown")
        self.assertEqual((out["level"], out["flags"]), ("green", []))  # the level stays
        self.assertEqual((out["rules_checked"]["checked"], out["rules_checked"]["low"]), (1, True))
        self.assertEqual(out["rules_checked"]["not_checked"][0], "low_hrv")
        self.assertIn("- Data: only 1 of 8 rules had their values", out["text"].splitlines())
        full = build(text_format="markdown")
        self.assertFalse(full["rules_checked"]["low"])
        self.assertNotIn("Data: only", full["text"])
        self.assertNotIn("rules_checked", build(probe=True))

    def test_a_normal_key_mode_day_is_not_low(self):
        out = build(KeyModeClient(), key_mode=True, text_format="markdown")
        self.assertEqual((out["rules_checked"]["checked"], out["rules_checked"]["of"]), (5, 9))
        self.assertNotIn("Data: only", out["text"])
