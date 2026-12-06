"""lab/testsets/: every hand-written test row still holds against the engine (lab/testsets/check_testset.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("check_testset", os.path.join(HERE, "testsets", "check_testset.py"))
ct = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ct)


class TestSet(unittest.TestCase):
    def test_every_row_holds(self):
        files = ct.default_files()
        self.assertTrue(files, "no lab/testsets/*.jsonl")
        failures, summary = ct.check(files)
        self.assertEqual(failures, [], "\n".join(failures))
        self.assertGreater(summary["rows"], 0)
        self.assertEqual(set(summary["case"]), {"G5", "G7"})

    def test_bad_rows_are_caught(self):
        base = {
            "lang": "en",
            "persona": "p",
            "category": "c",
            "request": "r",
            "implied": [],
            "why": "w",
            "source": "ai_persona",
            "case": "G5",
        }
        rows = [
            dict(base, id="x1", kind="doable", expected=[{"kind": "cap_long", "date": "2027-12-12", "km": 30}]),
            dict(base, id="x2", kind="doable", expected=[{"kind": "rest", "date": "2027-11-24"}]),
            dict(base, id="x3", kind="refuse", expected=[], implied=[{"kind": "rest", "date": "2027-12-08"}]),
            dict(base, id="x4", kind="agent_only", expected=[{"kind": "rest", "date": "2027-12-08"}]),
            dict(base, id="x4", kind="maybe", expected=[], case="G1"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "bad.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("".join(json.dumps(r) + "\n" for r in rows))
            failures, _summary = ct.check([path])
        text = "\n".join(failures)
        for needle in (
            "x1: the engine refuses expected",
            "x2:",
            "x3: implied",
            "x4: a agent_only row",
            "id 'x4' is used 2 times",
            "not in ('G5', 'G7')",
        ):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
