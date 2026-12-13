"""lab/backtest.py on a synthetic athlete (no real data): the replay matches the history replay, coverage says
which days could not be replayed and why, the counts and intervals, the illness rule, and no raw value leaks."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import random
import re
import stat
import tempfile
import unittest
from unittest import mock

import backtest as bt
import history_extract as hx

START = dt.date(2026, 6, 1)
DAYS = 100
SENTINEL = 98765  # an HRV value no count can equal: it must never reach the report or the terminal
ACCOUNT = "ab" * 16


def d(i):
    return START + dt.timedelta(days=i)


def numbers(rng, **over):
    n = dict.fromkeys(hx.DAY_FIELDS)
    hrv = rng.randint(56, 64)
    n.update(
        mode="full",
        hrv=hrv,
        hrv_7d=60,
        hrv_balanced_low=50,
        rhr=rng.randint(48, 51),
        rhr_7d=50,
        sleep_seconds=rng.randint(7 * 3600, 8 * 3600),
        missing=[],
    )
    n.update(over)
    return n


def athlete():
    """100 days: short sleep on days 10-11, sleep missing on day 20, no row on day 25, an empty day 26, the
    sentinel on day 33, an illness on days 60-64 (resting HR up, HRV down from day 58), check-ins from day 30."""
    rng = random.Random(7)
    days, checkins = [], []
    for i in range(DAYS):
        if i == 25:
            continue
        over = {}
        if i in (10, 11):
            over["sleep_seconds"] = 5 * 3600
        if i == 20:
            over["sleep_seconds"] = None
        if i == 33:
            over.update(hrv=SENTINEL, hrv_7d=SENTINEL - 5)
        if 58 <= i <= 63:
            over.update(rhr=58, rhr_7d=52, hrv=44, hrv_7d=52)
        row = {"account_fp": ACCOUNT, "day": d(i).isoformat(), "empty": i == 26, "numbers": numbers(rng, **over)}
        if i == 26:
            row["numbers"] = dict.fromkeys(hx.DAY_FIELDS)
        days.append(row)
        if i >= 30:
            symptoms = "chest_fever_aches" if 60 <= i <= 64 else "none"
            feel = 2 if 59 <= i <= 64 or i in (11, 40) else 4
            c = {"account_fp": ACCOUNT, "day": d(i).isoformat(), "feel": feel, "legs": "normal", "symptoms": symptoms}
            c.update(pain=None, sharp=None)
            if i == 45:
                c.update(feel=None, symptoms=None)  # asked nothing that day: unknown, never "none"
            checkins.append(c)
    feedback = [{"account_fp": ACCOUNT, "day": d(70).isoformat(), "pain": 6, "sharp": False}]
    return {"days": days, "checkins": checkins, "day_feedback": feedback, "plan_feedback": []}


def export_lines(tables):
    return [json.dumps({"format": bt.EXPORT_FORMAT, "table": t, "rows": rows}) for t, rows in tables.items()]


def report_of(tables=None):
    return bt.backtest(bt.read_export(export_lines(tables or athlete())), ACCOUNT)


class Replay(unittest.TestCase):
    def test_flags_match_the_history_replay_on_every_day(self):
        export = bt.read_export(export_lines(athlete()))
        days = bt.by_day(export["days"], ACCOUNT)
        for day, rec in bt.replay(days).items():
            prev = days.get(day - dt.timedelta(days=1), {}).get("numbers")
            prev2 = days.get(day - dt.timedelta(days=2), {}).get("numbers")
            want = set(hx.day_flags(days[day]["numbers"], prev, prev2)["flags"])
            got = {f for f, s in rec["flags"].items() if s == "fired"}
            self.assertEqual(got, want, day)

    def test_planted_days_fire(self):
        days = bt.by_day(athlete()["days"], None)
        rec = bt.replay(days)
        self.assertEqual(rec[d(10)]["flags"]["short_sleep"], "fired")
        self.assertEqual(rec[d(11)]["flags"]["sleep_debt"], "fired")
        self.assertEqual(rec[d(60)]["flags"]["high_rhr"], "fired")
        self.assertEqual(rec[d(60)]["flags"]["low_readiness"], "not_run")
        self.assertNotIn(d(26), rec)  # an empty day is not replayed


class Coverage(unittest.TestCase):
    def test_gaps_and_reasons(self):
        cov = report_of()["coverage"]
        self.assertEqual(cov["days_in_range"], DAYS)
        self.assertEqual(cov["no_stored_row"], [d(25).isoformat()])
        self.assertEqual(cov["empty_days"], [d(26).isoformat()])
        self.assertIn(d(20).isoformat(), cov["missing_inputs"]["recovery.sleep_hours"]["dates"])
        # The day after a missing night has no "previous night", the day after a missing row neither.
        self.assertIn(d(21).isoformat(), cov["missing_inputs"]["recovery.sleep_hours_prev"]["dates"])
        self.assertEqual(set(cov["flags_never_replayable"]), set(bt.NOT_STORED))
        self.assertEqual(cov["replayed_fully"] + cov["replayed_in_part"] + cov["not_replayed"], DAYS)

    def test_no_days(self):
        rep = bt.backtest(bt.read_export([]))
        self.assertEqual(rep["coverage"]["days_in_range"], 0)
        self.assertIn("nothing could be replayed", bt.render_md(rep))
        self.assertEqual(rep["illness"]["any"]["alerts"], 0)

    def test_ranges(self):
        got = bt.ranges([d(3), d(1), d(2), d(7), d(9), d(10)])
        self.assertEqual(got, [f"{d(1)}..{d(3)}", f"{d(7)}", f"{d(9)}..{d(10)}"])


class Counts(unittest.TestCase):
    def test_wilson(self):
        self.assertIsNone(bt.wilson(0, 0))
        self.assertEqual(bt.wilson(0, 10), (0.0, 0.2775))
        self.assertEqual(bt.wilson(5, 10), (0.2366, 0.7634))
        lo, hi = bt.wilson(10, 10)
        self.assertEqual(hi, 1.0)
        self.assertAlmostEqual(lo, 0.7225, places=4)

    def test_outcome_counts_only_known_days(self):
        rep = report_of()
        flags = rep["flags"]
        # check-ins from day 30 to 99 with feel answered on all but day 45: 69 known same-day feel marks.
        feel = flags["any_flag"]["outcomes"]["feel_low"]
        self.assertEqual(feel["when_fired"]["n"] + feel["when_quiet"]["n"], 69)
        self.assertEqual(rep["checkin_days"], 70)
        self.assertEqual(rep["checkin_labels"], 69)
        high = flags["high_rhr"]["outcomes"]["symptoms"]["when_fired"]
        self.assertGreaterEqual(high["k"], 4)
        self.assertTrue(high["few"])
        pain = flags["any_flag"]["outcomes"]["next_pain"]
        self.assertEqual(pain["when_fired"]["n"] + pain["when_quiet"]["n"], 1)  # only day 69 has a next-day pain record

    def test_rows_are_the_replayable_flags_and_any(self):
        rows = list(report_of()["flags"])
        self.assertEqual(rows, [f for f in bt.FLAGS if f not in bt.NOT_STORED] + [bt.ANY_FLAG])


def hand_count_athlete():
    """40 flat days with alerts on days 30 and 35; symptoms on day 32 only; check-ins on days 28-39."""
    rng = random.Random(1)
    days = []
    for i in range(40):
        n = numbers(rng, rhr=50, hrv=60)
        if i in (30, 35):
            n.update(rhr=56, hrv=48)
        days.append({"account_fp": ACCOUNT, "day": d(i).isoformat(), "empty": False, "numbers": n})
    checkins = [
        {"account_fp": ACCOUNT, "day": d(i).isoformat(), "symptoms": "nose_throat" if i == 32 else "none"}
        for i in range(28, 40)
    ]
    return {"days": days, "checkins": checkins}


class Illness(unittest.TestCase):
    def test_planted_episode_is_found(self):
        ill = report_of()["illness"]["chest_fever_aches"]
        self.assertEqual(ill["episodes"], 1)
        self.assertEqual(ill["episodes_detected"]["k"], 1)
        self.assertGreaterEqual(ill["hits"], 1)
        self.assertEqual(ill["alerts"], ill["hits"] + ill["false_alarms"])
        self.assertEqual(ill["ppv"]["n"], ill["alerts"])

    def test_no_alert_without_a_baseline(self):
        days = bt.by_day(athlete()["days"], None)
        self.assertIsNone(bt.illness_alert(days, d(5)))  # fewer than 14 days before it
        self.assertFalse(bt.illness_alert(days, d(40)))
        self.assertTrue(bt.illness_alert(days, d(58)))

    def test_hand_count(self):
        """30 flat days, then alerts on days 30 and 35; symptoms on day 32 only; check-ins on days 28-39."""
        rep = report_of(hand_count_athlete())
        anyill = rep["illness"]["any"]
        self.assertEqual((anyill["alerts"], anyill["hits"], anyill["false_alarms"]), (2, 1, 1))
        self.assertEqual((anyill["alert_runs"], anyill["alert_run_hits"]), (2, 1))
        # days 25-38 have a known check-in in the 3 days after; day 32 is inside the illness: 13 days
        self.assertEqual(anyill["days_scored"], 13)
        self.assertEqual(anyill["false_alarms_per_100_days"], round(100 / 13, 2))
        self.assertEqual(anyill["episodes"], 1)
        self.assertEqual(anyill["episodes_detected"]["k"], 1)
        chest = rep["illness"]["chest_fever_aches"]
        self.assertEqual((chest["hits"], chest["false_alarms"], chest["episodes"]), (0, 2, 0))

    def test_only_alerts_before_an_illness_count_and_runs_merge(self):
        """Alerts on days 30-31 before symptoms on days 33-35, alerts on days 34-35 inside them, and a false
        run on days 40-42; check-ins on days 28-49."""
        rng = random.Random(2)
        days = []
        for i in range(50):
            n = numbers(rng, rhr=50, hrv=60)
            if i in (30, 31, 34, 35, 40, 41, 42):
                n.update(rhr=56, hrv=48)
            days.append({"account_fp": ACCOUNT, "day": d(i).isoformat(), "empty": False, "numbers": n})
        checkins = [
            {"account_fp": ACCOUNT, "day": d(i).isoformat(), "symptoms": "nose_throat" if 33 <= i <= 35 else "none"}
            for i in range(28, 50)
        ]
        ill = report_of({"days": days, "checkins": checkins})["illness"]["any"]
        # days 34-35 are inside the illness: never an alert, never a hit
        self.assertEqual((ill["alerts"], ill["hits"], ill["false_alarms"]), (5, 2, 3))
        self.assertEqual((ill["alert_runs"], ill["alert_run_hits"]), (2, 1))
        self.assertEqual((ill["ppv_runs"]["k"], ill["ppv_runs"]["n"]), (1, 2))
        self.assertEqual(ill["episodes_detected"]["k"], 1)

    def test_an_alert_on_the_first_symptom_day_finds_nothing(self):
        rng = random.Random(3)
        days = []
        for i in range(40):
            n = numbers(rng, rhr=50, hrv=60)
            if i == 32:
                n.update(rhr=56, hrv=48)
            days.append({"account_fp": ACCOUNT, "day": d(i).isoformat(), "empty": False, "numbers": n})
        checkins = [
            {"account_fp": ACCOUNT, "day": d(i).isoformat(), "symptoms": "nose_throat" if i == 32 else "none"}
            for i in range(28, 40)
        ]
        ill = report_of({"days": days, "checkins": checkins})["illness"]["any"]
        self.assertEqual((ill["alerts"], ill["hits"], ill["episodes_detected"]["k"]), (0, 0, 0))

    def test_an_episode_the_rule_could_not_score_is_left_out(self):
        """10 stored days (no 14-day baseline, so no day can be scored) and one chest_fever_aches day on day 7: the
        episode is not scorable, not a missed one (1.3.1 review)."""
        rng = random.Random(4)
        days = [
            {"account_fp": ACCOUNT, "day": d(i).isoformat(), "empty": False, "numbers": numbers(rng)} for i in range(10)
        ]
        checkins = [
            {"account_fp": ACCOUNT, "day": d(i).isoformat(), "symptoms": "chest_fever_aches" if i == 7 else "none"}
            for i in range(10)
        ]
        rep = report_of({"days": days, "checkins": checkins})
        ill = rep["illness"]["chest_fever_aches"]
        self.assertEqual((ill["days_scored"], ill["episodes"], ill["episodes_not_scorable"]), (0, 1, 1))
        self.assertEqual((ill["episodes_detected"]["k"], ill["episodes_detected"]["n"]), (0, 0))
        self.assertIn("| chest_fever_aches | 0 | 0 | 0 | - | - | 0 | - | - | 1 |", bt.render_md(rep))

    def test_an_episode_counts_when_one_day_before_it_was_scored(self):
        # test_hand_count's athlete: day 31 is scored, so the episode on day 32 counts (and was found)
        anyill = report_of(hand_count_athlete())["illness"]["any"]
        self.assertEqual((anyill["episodes"], anyill["episodes_not_scorable"]), (1, 0))
        self.assertEqual((anyill["episodes_detected"]["k"], anyill["episodes_detected"]["n"]), (1, 1))
        # with days 29-31 not stored, no day before it can be scored
        sparse = hand_count_athlete()
        sparse["days"] = [r for r in sparse["days"] if r["day"] not in {d(i).isoformat() for i in (29, 30, 31)}]
        anyill = report_of(sparse)["illness"]["any"]
        self.assertEqual((anyill["episodes"], anyill["episodes_not_scorable"]), (1, 1))
        self.assertEqual(anyill["episodes_detected"]["n"], 0)

    def test_alert_runs(self):
        self.assertEqual(bt.alert_runs([d(5), d(1), d(2), d(4)]), [[d(1), d(2)], [d(4), d(5)]])
        self.assertEqual(bt.alert_runs([]), [])

    def test_episode_spans(self):
        sym = {d(1): "nose_throat", d(3): "nose_throat", d(4): "none", d(5): "nose_throat", d(9): "nose_throat"}
        checkins = {k: {"symptoms": v} for k, v in sym.items()}
        self.assertEqual(bt.episode_spans(checkins, bt.ILLNESS_SYMPTOMS), [(d(1), d(3)), (d(5), d(5)), (d(9), d(9))])

    def test_episodes_join_one_unknown_day(self):
        sym = {d(1): "nose_throat", d(3): "chest_fever_aches", d(4): "none", d(5): "nose_throat"}
        checkins = {k: {"symptoms": v} for k, v in sym.items()}
        self.assertEqual(bt.episodes(checkins, bt.ILLNESS_SYMPTOMS), [d(1), d(5)])


class Privacy(unittest.TestCase):
    def test_no_raw_value_in_the_report(self):
        rep = report_of()
        text = json.dumps(rep) + bt.render_md(rep)
        self.assertNotIn(str(SENTINEL), text)
        self.assertNotIn(str(SENTINEL - 5), text)
        self.assertNotIn(ACCOUNT, text)

    def test_cli_writes_two_files_and_prints_counts_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "history.jsonl")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write("\n".join(export_lines(athlete())) + "\n")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = bt.main([src, "--out", os.path.join(tmp, "report")])
            self.assertEqual(code, 0, err.getvalue())
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "report"))), ["backtest.json", "backtest.md"])
            if os.name == "posix":  # security review X12: owner-only, an old file too
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(tmp, "report")).st_mode), 0o700)
                for name in ("backtest.json", "backtest.md"):
                    path = os.path.join(tmp, "report", name)
                    self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600, name)
                os.chmod(path, 0o644)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(bt.main([src, "--out", os.path.join(tmp, "report")]), 0)
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertNotIn(str(SENTINEL), out.getvalue())
            with open(os.path.join(tmp, "report", "backtest.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["format"], bt.FORMAT)

    def test_cli_refuses_an_out_folder_in_the_repository(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = bt.main(["missing.jsonl", "--out", os.path.join(bt.REPO, "lab", "data", "bt")])
        self.assertEqual(code, 2)
        self.assertIn("outside the repository", err.getvalue())

    def test_out_under_the_main_repository_of_a_worktree_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            main = os.path.realpath(tmp)
            with mock.patch.object(bt, "_git_common_dir", return_value=os.path.join(main, ".git")):
                self.assertTrue(bt._inside_repo(os.path.join(main, "report")))
                self.assertTrue(bt._inside_repo(os.path.join(bt.REPO, "report")))
                self.assertFalse(bt._inside_repo(os.path.join(os.path.dirname(main), "elsewhere")))
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = bt.main(["missing.jsonl", "--out", os.path.join(main, "report")])
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(os.path.join(main, "report")))

    def test_another_letter_case_of_a_root_is_refused(self):
        # 1.3.1 review: on a case-insensitive volume (macOS by default) realpath keeps the letter case typed, so
        # the same folder in other letters passed a string comparison.
        with tempfile.TemporaryDirectory() as tmp:
            main = os.path.join(os.path.realpath(tmp), "MainRepo")
            os.mkdir(main)
            other = os.path.join(os.path.realpath(tmp), "mainrepo")
            if not os.path.exists(other):
                self.skipTest("a case-sensitive volume: another letter case is another folder")
            with mock.patch.object(bt, "_git_common_dir", return_value=os.path.join(main, ".git")):
                self.assertTrue(bt._inside_repo(os.path.join(other, "report")))
                self.assertTrue(bt._inside_repo(os.path.join(other, "new", "report")))
                self.assertTrue(bt._inside_repo(other))
                self.assertTrue(bt._inside_repo(os.path.join(bt.REPO.swapcase(), "report")))
                self.assertFalse(bt._inside_repo(os.path.join(os.path.realpath(tmp), "mainrepo2", "report")))
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = bt.main(["missing.jsonl", "--out", os.path.join(other, "report")])
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(os.path.join(main, "report")))

    def test_the_real_common_dir_is_a_root(self):
        common = bt._git_common_dir()
        if common is None:
            self.skipTest("not a git checkout")
        self.assertIn(os.path.dirname(os.path.realpath(common)), bt._repo_roots())


class Export(unittest.TestCase):
    def test_bad_lines_are_refused_without_their_text(self):
        with self.assertRaises(bt.ExportError) as cm:
            bt.read_export(['{"hrv": 61'])
        self.assertNotIn("61", str(cm.exception))
        with self.assertRaises(bt.ExportError):
            bt.read_export(['{"table": "days", "rows": []}'])

    def test_missing_tables_read_as_empty(self):
        export = bt.read_export(export_lines({"days": athlete()["days"]}))
        self.assertEqual(export["checkins"], [])
        self.assertEqual(bt.backtest(export)["tables"], ["days"])

    def test_two_accounts_need_a_choice(self):
        tables = athlete()
        other = dict(tables["days"][0], account_fp="cd" * 16)
        export = bt.read_export(export_lines({"days": tables["days"] + [other]}))
        with self.assertRaises(bt.ExportError):
            bt.pick_account(export, None)
        self.assertEqual(bt.pick_account(export, "cd"), "cd" * 16)

    def test_an_account_prefix_that_matches_nothing_is_refused(self):
        tables = athlete()
        other = dict(tables["days"][0], account_fp="cd" * 16)
        export = bt.read_export(export_lines({"days": tables["days"] + [other]}))
        with self.assertRaises(bt.ExportError) as cm:
            bt.pick_account(export, "ef")
        self.assertNotIn("ab", str(cm.exception))
        with self.assertRaises(bt.ExportError):
            bt.pick_account(bt.read_export(export_lines(athlete())), "ef")  # one account, the wrong prefix

    def test_the_sql_only_reads_the_fields_the_backtest_uses(self):
        with open(os.path.join(bt.HERE, "backtest_export.sql"), encoding="utf-8") as fh:
            sql = fh.read()
        code = "\n".join(line for line in sql.splitlines() if not line.startswith("--"))
        self.assertIsNone(re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|COPY)\b", code, re.I))
        for table in bt.TABLES:
            self.assertIn(f"'table', '{table}'", code)
        self.assertNotIn("pain_location", code)


if __name__ == "__main__":
    unittest.main()
