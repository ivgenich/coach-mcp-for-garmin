"""The averages get_sleep_summary_range's answer gets from the server (tool_answers._add_sleep_averages, 1.4.9), and the
notes that keep a review of several weeks or workouts to a few calls. Synthetic nights only."""

import datetime as dt
import json
import unittest

import tool_answers as ta
import weekly_status

TOOL = "get_sleep_summary_range"
END = dt.date(2026, 3, 18)


def night(day, hours, score=70):
    entry = {"date": day.isoformat(), "sleep_seconds": round(hours * 3600), "sleep_hours": hours}
    return entry if score is None else {**entry, "sleep_score": score}


def answer(nights, days):
    start = END - dt.timedelta(days=days - 1)
    return {
        "start_date": start.isoformat(),
        "end_date": END.isoformat(),
        "nights_requested": days,
        "nights_returned": len(nights),
        "nights": nights,
    }


def served(obj):
    return json.loads(ta.add_to_answer(TOOL, json.dumps(obj, indent=2)))


class SleepAverages(unittest.TestCase):
    def test_three_weeks_give_the_range_and_each_week(self):
        hours = [8.0] * 7 + [7.0] * 7 + [5.5, 6.5, 6.0, 6.0, 6.0, 6.0, 6.0]
        first = END - dt.timedelta(days=20)
        nights = [night(first + dt.timedelta(days=i), h, 60 + i) for i, h in enumerate(hours)]
        out = served(answer(nights, 21))
        keys = list(out)
        self.assertEqual(keys[keys.index("nights_returned") + 1], "averages")
        self.assertEqual(out["nights"], nights)  # the nights stay as upstream gave them
        weeks = out["averages"]["weeks"]
        self.assertEqual(
            [(w["start"], w["end"], w["nights"], w["avg_h"], w["avg_hhmm"], w["nights_under_6h"]) for w in weeks],
            [
                ("2026-02-26", "2026-03-04", 7, 8.0, "8:00", 0),
                ("2026-03-05", "2026-03-11", 7, 7.0, "7:00", 0),
                ("2026-03-12", "2026-03-18", 7, 6.0, "6:00", 1),
            ],
        )
        self.assertEqual(out["averages"]["range"]["avg_h"], 7.0)
        self.assertEqual(out["averages"]["range"]["avg_score"], 70)

    def test_a_week_has_the_weekly_status_figures(self):
        hours = [7.13, 5.99, 6.0, 7.46, 8.2, 6.61, 7.77]
        nights = [night(END - dt.timedelta(days=6 - i), h) for i, h in enumerate(hours)]
        got = served(answer(nights, 7))["averages"]
        self.assertNotIn("weeks", got)
        weekly = weekly_status.sleep_section([{"hours": n["sleep_seconds"] / 3600, "score": 70} for n in nights])
        self.assertEqual(got["range"], {"start": "2026-03-12", "end": "2026-03-18", **weekly})

    def test_the_oldest_week_may_be_shorter_and_an_empty_one_has_no_average(self):
        nights = [night(END - dt.timedelta(days=i), 7.0) for i in range(3)]
        weeks = served(answer(nights, 10))["averages"]["weeks"]
        self.assertEqual(
            [(w["start"], w["end"], w["nights"], w["avg_h"]) for w in weeks][0][:3], ("2026-03-09", "2026-03-11", 0)
        )
        self.assertIsNone(weeks[0]["avg_h"])
        self.assertEqual(weeks[1]["nights"], 3)

    def test_a_night_with_no_sleep_time_or_score_counts_only_where_it_has_a_value(self):
        nights = [night(END, 7.0, None), night(END - dt.timedelta(days=1), 6.0, 80)]
        nights += [{"date": "2026-03-16", "resting_heart_rate_bpm": 48}, night(dt.date(2026, 3, 15), 0)]
        got = served(answer(nights, 7))["averages"]["range"]
        self.assertEqual((got["nights"], got["avg_h"], got["avg_score"]), (2, 6.5, 80))

    def test_an_answer_that_cannot_be_read_stays_as_it_is(self):
        good = answer([night(END, 7.0)], 7)
        for broken in (
            {**good, "nights": "none"},
            {**good, "nights": []},
            {**good, "nights": [7]},
            {**good, "nights": [{**night(END, 7.0), "sleep_seconds": "25200"}]},
            {**good, "nights": [{**night(END, 7.0), "date": "18 March"}]},
            {**good, "end_date": None},
            {**good, "averages": {"upstream": 1}},
        ):
            text = json.dumps(broken)
            with self.subTest(text=text[:120]):
                self.assertEqual(ta.add_to_answer(TOOL, text), text)
        for text in ("No sleep data found between 2026-03-12 and 2026-03-18.", "Invalid date format"):
            self.assertEqual(ta.add_to_answer(TOOL, text), text)


class FewCalls(unittest.TestCase):
    """The first full run on Sonnet 5.6 took 4 calls for three weeks of sleep and 7 to 18 for five runs."""

    def test_the_notes_say_what_is_enough(self):
        self.assertIn("One call is enough", ta.TOOL_NOTES[TOOL])
        for tool in ("get_activities", "get_activities_by_date"):
            self.assertIn("compare_periods call are enough", ta.TOOL_NOTES[tool])

    def test_analyze_activity_is_for_one_workout(self):
        import analyze_activity

        tools = []

        class App:
            def tool(self):
                return lambda fn: tools.append(fn) or fn

        analyze_activity.register_tools(App(), lambda: None)
        self.assertIn(
            "for several, get_activities and one compare_periods are enough", " ".join(tools[0].__doc__.split())
        )


if __name__ == "__main__":
    unittest.main()
