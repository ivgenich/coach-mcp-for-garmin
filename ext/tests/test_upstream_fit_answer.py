"""Tests for upstream_fit.sample_answer(): every list of the FIT answer is bounded (1.4.5). Stdlib only:

cd ext && python3 -m unittest discover -s tests -t tests -p test_upstream_fit_answer.py -v
"""

import json
import unittest

import upstream_fit


class EveryListIsBounded(unittest.TestCase):
    def test_a_file_of_only_sessions(self):
        # MAX_ROWS counts sessions, laps, events and records together, so a crafted file may hold 120,000 sessions.
        sessions = [{"sport": "running", "i": i} for i in range(upstream_fit.MAX_ROWS)]
        parse = upstream_fit.bounded_parse(
            lambda raw, include_records: {"sessions": sessions, "analyzed_session_index": 7, "session": sessions[7]}
        )
        answer = parse(b"")
        self.assertEqual(len(answer["sessions"]), upstream_fit.MAX_ANSWER_ROWS)
        self.assertEqual(answer["sessions_sampled"], {"every": 120, "kept": 1_000, "total": 120_000})
        self.assertEqual((answer["analyzed_session_index"], answer["session"]["i"]), (7, 7))
        self.assertLess(len(json.dumps(answer)), 100_000)

    def test_a_list_a_later_upstream_adds(self):
        answer = upstream_fit.sample_answer({"splits": list(range(2_500)), "note": "x" * 5_000}, max_rows=1_000)
        self.assertEqual(answer["splits_sampled"], {"every": 3, "kept": 834, "total": 2_500})
        self.assertEqual(answer["note"], "x" * 5_000)

    def test_a_real_triathlon_is_unchanged(self):
        answer = {"sessions": [{"sport": s} for s in ("swimming", "transition", "cycling")], "laps": [1, 2]}
        self.assertEqual(upstream_fit.sample_answer(dict(answer)), answer)


if __name__ == "__main__":
    unittest.main()
