"""Completion by size (DONE_BY_SIZE, status_common/completion.py, 1.4.5): the switch, the rule in the daily and the
weekly status, and that the default answers are what they were.

    cd ext && python3 -m unittest discover -s tests -t tests -p test_done_by_size.py

Standard library only (the property tests need Hypothesis).
"""

from __future__ import annotations

import datetime as dt
import itertools
import os
import random
import unittest
from unittest import mock

from test_daily_status_support import (
    build,
    DAY,
    entry,
    hard_today,
    setUpModule as setUpModule,
    stable,
    tearDownModule as tearDownModule,
)
from test_hyp_support import given, HAVE_HYPOTHESIS, HealthCheck, NEEDS_HYPOTHESIS, settings, st

import daily_status as ds
import status_common as sc
import weekly_status as ws

LOG = "garmin_ext.status"
START, END = dt.date(2026, 3, 16), dt.date(2026, 3, 22)
ON, OFF = {"DONE_BY_SIZE": "on"}, {"DONE_BY_SIZE": ""}
NO_VALUES = (None, 0, -5, "4500", True, [], {}, float("nan"), float("inf"))


def activity(minutes=None, km=None, sport="running", day=DAY, clock="07:00:00", aid=None):
    return {
        "activityId": aid,
        "startTimeLocal": f"{day} {clock}",
        "activityType": {"typeKey": sport},
        "duration": minutes * 60 if minutes is not None else None,
        "distance": km * 1000 if km is not None else None,
    }


def planned(name, minutes=None, km=None, sport="running", **kw):
    return entry(name, sport, minutes * 60 if minutes else None, km * 1000 if km else None, **kw)


def legacy_mark_completed(workouts, entries, activities):
    """daily_status.mark_completed of 1.4.4, word for word."""
    scheduled = [
        {
            "date": e.get("scheduleDate"),
            "sport": w.get("sport")
            if w.get("sport") in ("run", "bike", "swim")
            else sc.completion_sport(e.get("workoutType")),
            "activity_id": sc.path_int_id(e.get("associatedActivityId")),
        }
        for e, w in zip(entries, workouts)
    ]
    for w, done in zip(workouts, sc.match_completions(scheduled, activities)):
        w["completed"] = bool(done)


class Case(unittest.TestCase):
    def setUp(self):
        sc.completion._SAID.clear()
        self.addCleanup(sc.completion._SAID.clear)

    def marked(self, entries, activities, env=ON):
        """{name: completed} through the daily report's own functions."""
        workouts = [ds.classify_workout(e, None) for e in entries]
        with mock.patch.dict(os.environ, env):
            ds.mark_completed(workouts, entries, ds.completion_activities(activities))
        return {w["name"]: w["completed"] for w in workouts}

    def code(self, entries, activities, level, env):
        workouts = [ds.classify_workout(e, None) for e in entries]
        with mock.patch.dict(os.environ, env):
            ds.mark_completed(workouts, entries, ds.completion_activities(activities))
        return ds.recommend(level, [{"level": "yellow"}] * 2, workouts)


class Setting(Case):
    def test_only_on_turns_it_on_and_says_so_once(self):
        with self.assertLogs(LOG, "INFO") as logs:
            self.assertEqual([sc.done_by_size({"DONE_BY_SIZE": v}) for v in ("on", " ON ", "On")], [True] * 3)
        self.assertEqual([(r.levelname, r.getMessage()) for r in logs.records], [("INFO", sc.DONE_BY_SIZE_INFO_ON)])

    def test_off_is_silent(self):
        with self.assertNoLogs(LOG, "INFO"):
            self.assertFalse(sc.done_by_size({}))
            self.assertFalse(sc.done_by_size({"DONE_BY_SIZE": ""}))
            self.assertFalse(sc.done_by_size({"DONE_BY_SIZE": " Off "}))

    def test_a_wrong_value_is_off_with_one_warning_that_does_not_quote_it(self):
        with self.assertLogs(LOG, "INFO") as logs:
            self.assertEqual([sc.done_by_size({"DONE_BY_SIZE": v}) for v in ("yes", "1", "true")], [False] * 3)
        self.assertEqual([(r.levelname, r.getMessage()) for r in logs.records], [("WARNING", sc.DONE_BY_SIZE_WARN_BAD)])


class DailyRule(Case):
    def test_a_short_commute_leaves_the_intervals_open(self):
        day = [planned("VO2 intervals 5x4", 75, sport="cycling")]
        ride = [activity(7, 1.9, "cycling")]
        self.assertEqual(self.marked(day, ride, OFF), {"VO2 intervals 5x4": True})
        self.assertEqual(self.marked(day, ride), {"VO2 intervals 5x4": False})
        self.assertEqual(self.code(day, ride, "yellow", OFF), "done_today")
        self.assertEqual(self.code(day, ride, "yellow", ON), "zone2_or_shorten")

    def test_the_easy_run_completes_the_easy_run(self):
        day = [planned("Tempo 8k", 45, 8), planned("Easy 30", 30, 5)]
        run = [activity(30, 5)]
        self.assertEqual(self.marked(day, run, OFF), {"Tempo 8k": True, "Easy 30": False})
        for entries in (day, day[::-1]):
            self.assertEqual(self.marked(entries, run), {"Tempo 8k": False, "Easy 30": True})
        self.assertEqual(self.code(day, run, "red", OFF), "shorten")
        self.assertEqual(self.code(day, run, "red", ON), "short_zone2_or_rest")

    def test_an_extra_short_run_does_not_push_the_easy_run_onto_the_tempo(self):
        day = [planned("Tempo 8k", 45, 8), planned("Easy 30", 30, 5)]
        self.assertEqual(self.marked(day, [activity(30, 5), activity(20, 3)]), {"Tempo 8k": False, "Easy 30": True})
        self.assertEqual(self.marked(day, [activity(44, 8), activity(31, 5)]), {"Tempo 8k": True, "Easy 30": True})

    def test_half_is_enough_and_there_is_no_upper_limit(self):
        for minutes, done in ((29.9, False), (30, True), (60, True), (240, True)):
            with self.subTest(minutes=minutes):
                self.assertEqual(self.marked([planned("Run", 60)], [activity(minutes)]), {"Run": done})

    def test_time_is_compared_first_and_distance_without_it(self):
        self.assertEqual(self.marked([planned("Run", 60, 10)], [activity(50, 4)]), {"Run": True})
        self.assertEqual(self.marked([planned("Run", 60, 10)], [activity(20, 9)]), {"Run": False})
        self.assertEqual(
            self.marked([planned("Swim", None, 2, "swimming")], [activity(50, 0.9, "lap_swimming")]), {"Swim": False}
        )
        self.assertEqual(
            self.marked([planned("Swim", None, 2, "swimming")], [activity(50, 1.0, "lap_swimming")]), {"Swim": True}
        )

    def test_the_size_from_the_workouts_details_counts(self):
        e = planned("Run")
        w = dict(ds.classify_workout(e, None), minutes=75)
        with mock.patch.dict(os.environ, ON):
            ds.mark_completed([w], [e], ds.completion_activities([activity(7)]))
        self.assertFalse(w["completed"])

    def test_no_planned_size_keeps_todays_rule(self):
        self.assertEqual(self.marked([planned("Run")], [activity(7, 1)]), {"Run": True})
        self.assertEqual(self.marked([planned("Run")], [activity()]), {"Run": True})
        # an indoor ride without a distance, a workout with nothing else
        self.assertEqual(
            self.marked([planned("Ride", None, 40, "cycling")], [activity(90, 0, "cycling")]), {"Ride": True}
        )

    def test_a_known_fit_goes_before_an_unknown_one(self):
        day = [planned("Tempo"), planned("Easy 30", 30)]
        self.assertEqual(self.marked(day, [activity(30)]), {"Tempo": False, "Easy 30": True})

    def test_equally_close_leaves_the_hard_one_open(self):
        for day in itertools.permutations([planned("Tempo", 40), planned("Steady", 40)]):
            self.assertEqual(self.marked(day, [activity(40)]), {"Tempo": False, "Steady": True})

    def test_values_that_are_no_size(self):
        for value in NO_VALUES:
            with self.subTest(value=value):
                bad = dict(activity(), duration=value, distance=value)
                self.assertEqual(self.marked([planned("Run", 60, 10)], [bad]), {"Run": False})
                self.assertEqual(self.marked([planned("Run", 60, 10)], [dict(bad, distance=9000)]), {"Run": True})
                odd = entry("Run", "running", value, value)
                self.assertEqual(self.marked([odd], [activity(7, 1)]), {"Run": True})

    def test_garmins_link_wins_and_its_activity_is_not_used_again(self):
        day = [planned("Tempo", 60, associatedActivityId=5), planned("Easy", 10)]
        self.assertEqual(self.marked(day, [activity(7, aid=5)]), {"Tempo": True, "Easy": False})
        self.assertEqual(self.marked(day, []), {"Tempo": True, "Easy": False})

    def test_two_parts_are_not_added_up_but_the_bigger_half_completes(self):
        day = [planned("Run", 60)]
        self.assertEqual(self.marked(day, [activity(15), activity(45)]), {"Run": True})
        self.assertEqual(self.marked(day, [activity(30), activity(30)]), {"Run": True})
        self.assertEqual(self.marked(day, [activity(20), activity(20), activity(20)]), {"Run": False})

    def test_sport_and_date_still_count(self):
        self.assertEqual(self.marked([planned("Run", 30)], [activity(30, sport="cycling")]), {"Run": False})
        self.assertEqual(self.marked([planned("Run", 30, date="2026-03-19")], [activity(30)]), {"Run": False})
        gym = [planned("Gym", 40, sport="strength_training")]
        self.assertEqual(self.marked(gym, [activity(40, sport="walking")]), {"Gym": False})
        self.assertEqual(self.marked(gym, [activity(40, sport="strength_training")]), {"Gym": True})


def random_day(rnd):
    size = lambda: rnd.choice((None, 0, -60, "x", 420, 1800, 2700, 4500))  # noqa: E731
    sports = ("running", "cycling", "lap_swimming", "yoga", None)
    entries = [
        entry(name, rnd.choice(sports), size(), size(), associatedActivityId=rnd.choice((None, None, None, 1)))
        for name in rnd.sample(("Tempo 8k", "Easy 30", "VO2 intervals", "Long run"), rnd.randint(0, 4))
    ]
    acts = [
        dict(activity(sport=rnd.choice(sports), aid=rnd.choice((None, i + 1))), duration=size(), distance=size())
        for i in range(rnd.randint(0, 4))
    ]
    return entries, acts


class OffChangesNothing(Case):
    def test_the_daily_answer_is_byte_identical_over_varied_days(self):
        rnd = random.Random(145)
        differs = 0
        for n in range(60):
            entries, acts = random_day(rnd)
            client = hard_today()
            client.data["schedule"]["data"]["workoutScheduleSummariesScalar"] = entries
            client.data[f"activities:{DAY}"] = acts
            fmt = rnd.choice(("", "markdown"))
            with mock.patch.object(ds.report, "mark_completed", legacy_mark_completed):
                before = stable(build(client, text_format=fmt))
            for value in ("", "off", "wrong"):
                with self.subTest(n=n, value=value), mock.patch.dict(os.environ, {"DONE_BY_SIZE": value}):
                    self.assertEqual(stable(build(client, text_format=fmt)), before)
            with mock.patch.dict(os.environ, ON):
                differs += stable(build(client, text_format=fmt)) != before
        self.assertGreater(differs, 5)  # the days do reach the rule

    def test_the_weekly_plan_reads_no_size(self):
        rnd = random.Random(146)
        for n in range(200):
            entries, acts = random_day(rnd)
            for e in entries:
                e["scheduleDate"] = f"2026-03-{rnd.randint(16, 22)}"
            for a in acts:
                a["startTimeLocal"] = f"2026-03-{rnd.randint(16, 22)} 07:00:00"
            bare = [dict(e, estimatedDurationInSecs=None, estimatedDistanceInMeters=None) for e in entries]
            with self.subTest(n=n), mock.patch.dict(os.environ, OFF):
                self.assertEqual(weekly(entries, acts), weekly(bare, acts))


class NotApplied(Case):
    DAY_PLAN = [planned("Tempo 8k", 45, 8), planned("Easy 30", 30, 5)]

    def test_one_line_per_date_when_the_answer_would_differ(self):
        with self.assertLogs(LOG, "INFO") as logs:
            for _ in range(3):
                self.marked(self.DAY_PLAN, [activity(30, 5)], OFF)
        self.assertEqual(
            [r.getMessage() for r in logs.records],
            [f"done by size, not applied: report {DAY}: 2 of 2 planned workouts would change"],
        )

    def test_no_line_when_it_would_not(self):
        with self.assertNoLogs(LOG, "INFO"):
            self.marked(self.DAY_PLAN, [activity(45, 8), activity(30, 5)], OFF)
            self.marked(self.DAY_PLAN, [], OFF)
            self.marked([], [activity(30, 5)], OFF)

    def test_a_failure_of_the_comparison_never_fails_the_answer(self):
        with mock.patch.object(sc, "match_sized_completions", side_effect=KeyError("x")):
            with self.assertLogs(LOG, "ERROR"):
                self.assertEqual(
                    self.marked(self.DAY_PLAN, [activity(30, 5)], OFF), {"Tempo 8k": True, "Easy 30": False}
                )


def weekly(entries, acts):
    schedule = ws.parse_schedule({"data": {"workoutScheduleSummariesScalar": entries}}, START, END)
    return ws.plan_section(schedule, ws.parse_activities(acts, dt.timezone.utc), START, END)


class WeeklyRule(Case):
    def counts(self, entries, acts, env=ON):
        with mock.patch.dict(os.environ, env):
            plan = weekly(entries, acts)
        return plan["completed"], plan["on_planned_day"]

    def test_a_short_ride_does_not_count(self):
        day = [planned("VO2", 75, sport="cycling")]
        self.assertEqual(self.counts(day, [activity(7, 1.9, "cycling")], OFF), (1, 1))
        self.assertEqual(self.counts(day, [activity(7, 1.9, "cycling")]), (0, 0))
        self.assertEqual(self.counts(day, [activity(70, 30, "cycling")]), (1, 1))
        self.assertEqual(
            self.counts([dict(day[0], associatedActivityId=9)], [activity(7, sport="cycling", aid=9)]), (1, 1)
        )

    def test_moved_sessions_still_count_as_many_as_possible(self):
        week = [planned("A", 40, date="2026-03-17"), planned("B", 40, date="2026-03-18")]
        runs = [activity(40, day="2026-03-16"), activity(40, day="2026-03-17")]
        self.assertEqual(self.counts(week, runs), self.counts(week, runs, OFF))
        self.assertEqual(self.counts(week, runs)[0], 2)


sizes = st.sampled_from([None, 0, -1, "x", 400, 900, 1700, 1800, 2700, 3600, 4500]) | st.floats(1, 20000)
links = st.none() | st.none() | st.integers(1, 5)
sports = st.sampled_from(("run", "run", "run", "bike", None))
days = st.sampled_from((DAY, DAY, DAY, "2026-03-19", None, "not-a-date"))
sized_workouts = st.lists(
    st.fixed_dictionaries(
        {"date": days, "sport": sports, "activity_id": links, "seconds": sizes, "meters": sizes, "hard": st.booleans()}
    ),
    max_size=5,
)
sized_activities = st.lists(
    st.fixed_dictionaries({"date": days, "sport": sports, "id": links, "seconds": sizes, "meters": sizes}), max_size=6
)
PROPS = dict(
    max_examples=300, deadline=None, derandomize=True, database=None, suppress_health_check=[HealthCheck.too_slow]
)


@unittest.skipUnless(HAVE_HYPOTHESIS, NEEDS_HYPOTHESIS)
class SizeProperties(unittest.TestCase):
    @settings(**PROPS)
    @given(sized_workouts, sized_activities)
    def test_never_more_done_than_todays_rule(self, scheduled, acts):
        strict, today = sc.match_sized_completions(scheduled, acts), sc.match_completions(scheduled, acts)
        self.assertEqual(len(strict), len(scheduled))
        self.assertLessEqual(sum(strict), sum(today))
        for done, w in zip(strict, scheduled):
            if w["activity_id"] is not None:
                self.assertTrue(done)

    @settings(**PROPS)
    @given(sized_workouts, sized_activities, st.integers(0, 2), st.integers(0, 2))
    def test_the_weekly_count_is_never_higher(self, scheduled, acts, early, late):
        def count(fits):
            pairs = sc.match_completion_pairs(scheduled, acts, max_early_days=early, max_late_days=late, fits=fits)
            return sum(p is not None for p in pairs)

        self.assertLessEqual(count(lambda w, a: sc.size_misfit(w, a) is not None), count(None))

    @settings(**PROPS)
    @given(sized_workouts, sized_activities, st.randoms(use_true_random=False))
    def test_input_order_does_not_matter(self, scheduled, acts, rnd):
        def answer(workouts, activities):
            done = sc.match_sized_completions(workouts, activities)
            return sorted((repr(sorted(w.items(), key=str)), d) for w, d in zip(workouts, done))

        shuffled, others = list(scheduled), list(acts)
        rnd.shuffle(shuffled)
        rnd.shuffle(others)
        self.assertEqual(answer(shuffled, others), answer(scheduled, acts))


if __name__ == "__main__":
    unittest.main()
