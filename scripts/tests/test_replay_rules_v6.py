"""Tests for scripts/replay-rules-v6.py: the counts over made-up check-ins, "too few" and no value in the output.

python3 -B -m unittest discover -s scripts/tests -t scripts/tests -p test_replay_rules_v6.py
"""

import contextlib
import datetime
import importlib.util
import io
import json
import os
import tempfile
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "replay-rules-v6.py")
spec = importlib.util.spec_from_file_location("replay_rules_v6", SCRIPT)
replay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(replay)

START = datetime.date(2027, 1, 1)


def row(n, **answers):
    empty = {"feel": None, "legs": None, "symptoms": None, "pain": None, "pain_location": None, "sharp": None}
    return {"date": (START + datetime.timedelta(days=n)).isoformat(), **empty, **answers}


def answer(*rows):
    return json.dumps({"days": 90, "checkins": list(rows), "kept_days": 90, "note": "n"})


class Counts(unittest.TestCase):
    def counts(self, *rows, until=None):
        return replay.replay(replay.records(answer(*rows)), until)

    def test_a_symptom_carries_until_a_check_in_ends_it(self):
        got = self.counts(
            row(0, symptoms="chest_fever_aches"), row(1, feel=4), row(4, symptoms="none"), row(24, feel=4)
        )
        # days 1 to 3 carry; day 0 is version 5's own cap; day 4 answers symptoms and ends it
        want = {
            "days": 25,
            "with_checkin": 4,
            "own_cap": 1,
            "carried": 3,
            "carried_no_checkin": 2,
            "stricter": 3,
            "run": 3,
        }
        self.assertEqual(got, want)

    def test_a_carry_expires_after_seven_days(self):
        got = self.counts(row(0, symptoms="nose_throat"), until=START + datetime.timedelta(days=20))
        self.assertEqual((got["days"], got["carried"], got["run"]), (21, 7, 7))

    def test_a_carried_cap_beside_a_stricter_own_one_is_not_stricter(self):
        pain = {"pain": 5, "pain_location": "knee", "sharp": False}
        got = self.counts(row(0, **pain), row(1, symptoms="chest_fever_aches"))
        self.assertEqual((got["carried"], got["stricter"]), (1, 0))

    def test_none_stored(self):
        self.assertEqual(set(self.counts().values()), {0})


class Output(unittest.TestCase):
    def run_it(self, text, *args):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch("sys.stdin", io.StringIO(text)),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = replay.main(["-", *args])
        return code, out.getvalue(), err.getvalue()

    def test_counts_only_and_too_few(self):
        rows = (row(0, symptoms="chest_fever_aches"), row(2, pain=7, pain_location="knee", sharp=True))
        code, out, err = self.run_it(answer(*rows))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("days replayed: 3, with a check-in: 2", out)
        self.assertIn("too few: 3 days are under 20", out)
        for word in ("2027", "chest", "fever", "knee", "sharp", "symptom", "pain", "7"):
            self.assertNotIn(word, out)
        self.assertNotIn("too few", self.run_it(answer(*rows), "--until", "2027-01-20")[1])

    def test_bad_input_is_a_fixed_text(self):
        for text in ("SECRET", "[]", '{"checkins": 5}', answer({"date": "SECRET"}), answer(row(0, pain="SECRET"))):
            with self.subTest(text=text):
                code, out, err = self.run_it(text)
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("SECRET", err)
        self.assertEqual(self.run_it(answer(row(0)), "--until", "2026-01-01")[0], 2)

    def test_a_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "c.json")
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(replay.main([path]), 2)
            self.assertIn("FileNotFoundError", err.getvalue())
            with open(path, "w", encoding="utf-8") as f:
                f.write(answer(row(0, feel=3)))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(replay.main([path]), 0)
        self.assertIn("days replayed: 1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
