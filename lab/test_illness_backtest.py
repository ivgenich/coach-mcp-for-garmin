"""lab/illness_backtest.py on a synthetic athlete with planted illnesses (no real data): the rules find what was
planted, the baseline never reads the morning itself or a later day, missing inputs are counted with their
reasons, the rules file is checked, and no raw value reaches the report or the terminal."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import random
import stat
import tempfile
import unittest
from unittest import mock

import backtest as bt
import history_extract as hx
import illness_backtest as ib

START = dt.date(2026, 3, 1)
DAYS = 150
CHECKINS_FROM = 60  # the last 90 days have check-ins, as the store keeps them
ACCOUNT = "cd" * 16
SENTINEL_RESP = 98.76  # a breathing rate no count or date can show: it must never reach the report


def d(i):
    return START + dt.timedelta(days=i)


def numbers(rng, **over):
    n = dict.fromkeys(hx.DAY_FIELDS)
    n.update(
        mode="full",
        rhr=rng.randint(48, 51),
        resp_sleep_avg=round(rng.uniform(14.0, 14.6), 1),
        spo2_avg=rng.randint(95, 97),
        hrv=rng.randint(56, 64),
        missing=[],
    )
    n.update(over)
    return n


# The planted days, by index: what changes on each.
ILL_A = range(78, 84)  # resting HR and breathing rate up; chest_fever_aches on days 80-84
ILL_B = range(109, 112)  # resting HR up and SpO2 down, breathing rate missing; nose_throat on days 110-112
ALONE = (40, 95)  # resting HR and breathing rate up on one morning, no illness after (40 has no check-in)


def athlete():
    """150 days: no row on day 50, an empty day 51, resting HR up with SpO2 missing on day 130 (no illness
    after), the sentinel on day 20."""
    rng = random.Random(11)
    days, checkins = [], []
    for i in range(DAYS):
        if i == 50:
            continue
        over: dict = {}
        if i in ILL_A or i in ALONE:
            over.update(rhr=57, resp_sleep_avg=16.2)
        if i in ILL_B:
            over.update(rhr=56, spo2_avg=92, resp_sleep_avg=None)
        if i == 108:
            over["resp_sleep_avg"] = None
        if i == 130:
            over.update(rhr=57, spo2_avg=None)
        if i == 20:
            over["resp_sleep_avg"] = SENTINEL_RESP
        row = {"account_fp": ACCOUNT, "day": d(i).isoformat(), "empty": i == 51, "numbers": numbers(rng, **over)}
        if i == 51:
            row["numbers"] = dict.fromkeys(hx.DAY_FIELDS)
        days.append(row)
        if i >= CHECKINS_FROM:
            symptoms = "chest_fever_aches" if 80 <= i <= 84 else "nose_throat" if 110 <= i <= 112 else "none"
            checkins.append({"account_fp": ACCOUNT, "day": d(i).isoformat(), "feel": 3, "symptoms": symptoms})
    return {"days": days, "checkins": checkins}


def export_lines(tables):
    return [json.dumps({"format": bt.EXPORT_FORMAT, "table": t, "rows": rows}) for t, rows in tables.items()]


def report_of(tables=None, **kw):
    return ib.illness_backtest(bt.read_export(export_lines(tables or athlete())), ACCOUNT, **kw)


def stored(tables=None):
    return bt.by_day((tables or athlete())["days"], None)


def fire_days(report, rule):
    out = []
    for text in report["rules"][rule]["fire_dates"]:
        a, _, b = text.partition("..")
        first, last = dt.date.fromisoformat(a), dt.date.fromisoformat(b or a)
        out += [(first + dt.timedelta(days=k) - START).days for k in range((last - first).days + 1)]
    return out


class Detection(unittest.TestCase):
    def setUp(self):
        self.report = report_of()

    def test_breathing_rule_finds_the_first_illness_and_misses_the_second(self):
        s = self.report["rules"]["rhr_resp"]["labels"]["any"]
        self.assertEqual(s["episodes"], 2)
        self.assertEqual(s["found"], [{"onset": d(80).isoformat(), "lead_days": 2}])
        self.assertEqual(s["missed_onsets"], [d(110).isoformat()])
        self.assertEqual(s["false_alarm_starts"], [d(95).isoformat()])
        self.assertEqual((s["hits"], s["false_alarms"], s["unlabelled_runs"]), (1, 1, 1))  # day 40 has no label
        self.assertEqual(s["ppv_runs"]["k"], 1)
        self.assertEqual(s["ppv_runs"]["n"], 2)

    def test_spo2_rule_finds_the_second_illness_only(self):
        s = self.report["rules"]["rhr_spo2"]["labels"]["any"]
        self.assertEqual(s["found"], [{"onset": d(110).isoformat(), "lead_days": 1}])
        self.assertEqual(s["missed_onsets"], [d(80).isoformat()])
        self.assertEqual(s["false_alarms"], 0)

    def test_either_rule_finds_both(self):
        s = self.report["rules"]["rhr_resp_or_spo2"]["labels"]["any"]
        self.assertEqual([f["onset"] for f in s["found"]], [d(80).isoformat(), d(110).isoformat()])
        self.assertEqual(s["lead_days_median"], 1.5)

    def test_two_mornings_fire_on_the_second_and_skip_lone_days(self):
        self.assertEqual(fire_days(self.report, "rhr_resp_2d"), list(range(79, 84)))
        s = self.report["rules"]["rhr_resp_2d"]["labels"]["any"]
        self.assertEqual(s["found"], [{"onset": d(80).isoformat(), "lead_days": 1}])
        self.assertEqual(s["false_alarms"], 0)

    def test_fire_counts_and_days_while_ill(self):
        r = self.report["rules"]["rhr_only"]
        self.assertEqual(fire_days(self.report, "rhr_only"), [40, *ILL_A, 95, *ILL_B, 130])
        self.assertEqual(r["fire_runs"], 5)
        self.assertEqual(r["labels"]["any"]["fire_days_while_ill"], 4 + 2)  # 80-83 and 110-111

    def test_chest_only_ignores_the_nose_throat_illness(self):
        s = self.report["rules"]["rhr_spo2"]["labels"]["chest_fever_aches"]
        self.assertEqual(s["episodes"], 1)
        self.assertEqual(s["found"], [])
        # Without nose_throat as a label, the run before day 110 is a false alarm there.
        self.assertEqual(s["false_alarm_starts"], [d(109).isoformat()])

    def test_labels_summary(self):
        self.assertEqual(self.report["labelled_days"], DAYS - CHECKINS_FROM)
        self.assertEqual(self.report["symptom_days"], 5 + 3)
        self.assertEqual(self.report["labelled_from"], d(CHECKINS_FROM).isoformat())


class NoLookAhead(unittest.TestCase):
    def test_a_morning_reads_only_itself_and_the_days_before(self):
        days = stored()
        rng = random.Random(3)
        for i in range(0, DAYS, 3):
            day = d(i)
            past = {k: v for k, v in days.items() if k <= day}
            future = dict(past)
            for j in range(i + 1, i + 30):  # wild later days: nothing may change
                future[d(j)] = {"empty": False, "numbers": numbers(rng, rhr=90, resp_sleep_avg=30.0, spo2_avg=80)}
            for name, rule in ib.RULES.items():
                want = ib.rule_on(past, day, rule, ib.PARAMS)
                self.assertEqual(ib.rule_on(days, day, rule, ib.PARAMS), want, (name, i))
                self.assertEqual(ib.rule_on(future, day, rule, ib.PARAMS), want, (name, i))

    def test_the_baseline_leaves_the_morning_out(self):
        days = stored()
        day = d(90)
        base = ib.baseline(days, day, "rhr", ib.PARAMS)
        changed = dict(days)
        changed[day] = {"empty": False, "numbers": {"rhr": 200}}
        self.assertEqual(ib.baseline(changed, day, "rhr", ib.PARAMS), base)
        self.assertTrue(ib.rule_on(changed, day, ib.RULES["rhr_only"], ib.PARAMS)[0])

    def test_the_baseline_window_is_the_days_before(self):
        days = {d(i): {"numbers": {"rhr": 50 if i < 10 else 60}} for i in range(40)}
        params = dict(ib.PARAMS, baseline_days=5, baseline_min_days=5)
        self.assertEqual(ib.baseline(days, d(10), "rhr", params), 50)
        self.assertEqual(ib.baseline(days, d(15), "rhr", params), 60)


class Missing(unittest.TestCase):
    def setUp(self):
        self.report = report_of()

    def test_reasons_and_dates(self):
        m = self.report["rules"]["rhr_spo2"]["missing_inputs"]
        self.assertEqual(m["no_row"]["dates"], [d(50).isoformat()])
        self.assertEqual(m["empty_day"]["dates"], [d(51).isoformat()])
        self.assertEqual(m["rhr_baseline_short"]["dates"], [f"{d(0).isoformat()}..{d(13).isoformat()}"])
        self.assertIn(d(130).isoformat(), m["spo2_missing"]["dates"])

    def test_a_settled_answer_needs_no_missing_input(self):
        # Day 130: resting HR up, breathing rate normal, SpO2 missing: "breathing" is settled False and runs,
        # "SpO2" and "either" cannot run.
        days = stored()
        self.assertEqual(ib.rule_on(days, d(130), ib.RULES["rhr_resp"], ib.PARAMS), (False, []))
        self.assertEqual(ib.rule_on(days, d(130), ib.RULES["rhr_resp_or_spo2"], ib.PARAMS), (None, ["spo2_missing"]))
        # Resting HR normal and SpO2 missing: "and" is settled False, so the rule ran.
        days[d(120)] = {"empty": False, "numbers": dict(days[d(120)]["numbers"], spo2_avg=None)}
        self.assertEqual(ib.rule_on(days, d(120), ib.RULES["rhr_spo2"], ib.PARAMS), (False, []))

    def test_unknowns(self):
        self.assertIsNone(ib._all([True, None]))
        self.assertFalse(ib._all([None, False]))
        self.assertTrue(ib._any([None, True]))
        self.assertIsNone(ib._any([False, None]))
        # Day 109: resting HR up, SpO2 down, breathing rate missing: "either" fires, "breathing" cannot run.
        days = stored()
        self.assertEqual(ib.rule_on(days, d(109), ib.RULES["rhr_resp_or_spo2"], ib.PARAMS), (True, []))
        self.assertEqual(ib.rule_on(days, d(109), ib.RULES["rhr_resp"], ib.PARAMS), (None, ["resp_missing"]))

    def test_counts_add_up(self):
        for r in self.report["rules"].values():
            self.assertEqual(r["evaluated"] + r["not_evaluated"], r["mornings"])
            self.assertEqual(r["mornings"], DAYS)

    def test_no_checkins_means_no_hits_and_unlabelled_alerts(self):
        tables = athlete()
        tables["checkins"] = []
        s = report_of(tables)["rules"]["rhr_resp"]["labels"]["any"]
        self.assertEqual((s["episodes"], s["hits"], s["false_alarms"]), (0, 0, 0))
        self.assertEqual(s["unlabelled_runs"], 3)
        self.assertIsNone(s["ppv_runs"]["rate"])

    def test_no_days(self):
        report = report_of({"days": [], "checkins": []})
        self.assertEqual(report["stored_days"], 0)
        self.assertEqual(report["rules"]["rhr_only"]["mornings"], 0)
        self.assertIn("Illness watch backtest", ib.render_md(report))


class RulesFile(unittest.TestCase):
    def test_defaults(self):
        params, rules = ib.load_rules(None)
        self.assertEqual(params, ib.PARAMS)
        self.assertEqual(rules, ib.RULES)

    def test_overrides_mark_the_version(self):
        params, rules = ib.load_rules({"params": {"rhr_rise_bpm": 6}, "rules": {"mine": {"also": "spo2", "days": 2}}})
        self.assertEqual((params["rhr_rise_bpm"], params["version"]), (6, "custom"))
        self.assertEqual(rules, {"mine": {"also": "spo2", "days": 2}})
        report = report_of(params=params, rules=rules)
        self.assertEqual(list(report["rules"]), ["mine"])

    def test_refused(self):
        for raw in (
            {"params": {"unknown": 1}},
            {"params": {"rhr_rise_bpm": "4"}},
            {"params": {"rhr_rise_bpm": True}},
            {"params": {"lead_days": 2.5}},
            {"params": {"baseline_days": 10, "baseline_min_days": 20}},
            {"rules": {}},
            {"rules": {"x": {"also": "hrv"}}},
            {"rules": {"x": {"days": 3}}},
            {"rules": {"bad name": {}}},
            {"other": 1},
        ):
            with self.assertRaises(ib.RulesError, msg=raw):
                ib.load_rules(raw)


class Cli(unittest.TestCase):
    def run_main(self, argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if stdin is not None:
                with mock.patch("sys.stdin", io.StringIO(stdin)):
                    code = ib.main(argv)
            else:
                code = ib.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_from_stdin_writes_counts_and_dates_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "report")
            code, printed, _ = self.run_main(["-", "--out", out], stdin="\n".join(export_lines(athlete())))
            self.assertEqual(code, 0)
            if os.name == "posix":  # security review X12: the dates of illness episodes, owner-only
                self.assertEqual(stat.S_IMODE(os.stat(out).st_mode), 0o700)
                for name in ("illness.md", "illness.json"):
                    self.assertEqual(stat.S_IMODE(os.stat(os.path.join(out, name)).st_mode), 0o600, name)
            with open(os.path.join(out, "illness.md"), encoding="utf-8") as fh:
                md = fh.read()
            with open(os.path.join(out, "illness.json"), encoding="utf-8") as fh:
                js = fh.read()
        self.assertIn("rhr_resp_or_spo2", md)
        self.assertEqual(json.loads(js)["format"], ib.FORMAT)
        for text in (md, js, printed):
            self.assertNotIn(str(SENTINEL_RESP), text)
            self.assertNotIn("16.2", text)  # a planted breathing rate
        self.assertIn("148 stored days", printed)

    def test_rules_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "rules.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"rules": {"x": {"also": "nope"}}}, fh)
            export = os.path.join(tmp, "history.jsonl")
            with open(export, "w", encoding="utf-8") as fh:
                fh.write("\n".join(export_lines(athlete())))
            code, _, err = self.run_main([export, "--out", os.path.join(tmp, "r"), "--rules", path])
        self.assertEqual(code, 2)
        self.assertIn("rule x", err)

    def test_out_inside_the_repository_is_refused(self):
        code, _, err = self.run_main(["-", "--out", os.path.join(bt.REPO, "lab", "x")], stdin="")
        self.assertEqual(code, 2)
        self.assertIn("outside the repository", err)


if __name__ == "__main__":
    unittest.main()
