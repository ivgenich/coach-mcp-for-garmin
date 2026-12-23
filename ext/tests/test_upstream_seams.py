"""Tests for the build-time checks on what this repo reads from upstream's insides (1.4.5): the walks through its
client wrappers and the drift of a FIT file. Need upstream garmin_mcp and mcp 2.x:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_upstream_seams.py -v
"""

import unittest
from unittest import mock

import feature_startup
import plan_writes
import weekly_status as ws
from test_launch_support import HAVE_UPSTREAM


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp on mcp 2.x")
class ClientWalks(unittest.TestCase):
    def test_both_walks_reach_the_library_client(self):
        from garmin_mcp import courses

        before = getattr(courses, "garmin_client", None)
        feature_startup.check_client_walks()
        self.assertIs(getattr(courses, "garmin_client", None), before)

    def test_a_renamed_attribute_fails_the_check(self):
        import garmin_mcp

        class Renamed:
            def __init__(self, client, timeout=None):
                self._inner = client

            def __getattr__(self, name):
                return Renamed(getattr(self._inner, name)) if name == "client" else getattr(self._inner, name)

        with mock.patch.object(garmin_mcp, "_GarminProxy", Renamed):
            with self.assertRaisesRegex(RuntimeError, "raw_client.* no longer reaches"):
                feature_startup.check_client_walks()
            with mock.patch.object(plan_writes, "raw_client", lambda proxy: proxy._inner.client):
                with self.assertRaisesRegex(RuntimeError, "app_garmin_client.* no longer reaches"):
                    feature_startup.check_client_walks()

        class RenamedPending(garmin_mcp._PendingGarminClient):
            def __init__(self, timeout):
                self._timeout, self._garmin = timeout, None

        with mock.patch.object(garmin_mcp, "_PendingGarminClient", RenamedPending):
            with self.assertRaisesRegex(RuntimeError, "_PendingGarminClient no longer reaches"):
                feature_startup.check_client_walks()


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp on mcp 2.x")
class WeeklyDrift(unittest.TestCase):
    def test_the_probe_file_reads_as_minus_ten(self):
        from garmin_mcp.activity_analysis import _parse_fit

        self.assertEqual(
            _parse_fit(ws.report._drift_probe(), include_records=False)["session"]["hr_drift"]["hr_drift_pct"], -10.0
        )
        ws.selfcheck()

    def test_a_moved_key_or_a_turned_sign_fails(self):
        from garmin_mcp import activity_analysis

        for session in ({}, {"hr_drift": {"drift": -10.0}}, {"hr_drift": {"hr_drift_pct": 10.0}}):
            with self.subTest(session=session):
                with mock.patch.object(activity_analysis, "_parse_fit", lambda *a, **k: {"session": session}):
                    with self.assertRaisesRegex(RuntimeError, "hr_drift_pct"):
                        ws.selfcheck()


if __name__ == "__main__":
    unittest.main()
