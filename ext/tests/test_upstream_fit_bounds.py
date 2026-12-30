"""Tests for upstream_fit's bounds on the time a file's records cover and on the work of R-R values matched to laps
(1.4.10); the older bounds' tests are in test_analyze_activity.py. The tests of upstream's own reader need upstream
garmin_mcp and mcp 2.x:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_upstream_fit_bounds.py -v
"""

import datetime as dt
import struct
import types
import unittest
from unittest import mock

import analyze_fit
import upstream_fit
from test_analyze_support import crc16
from test_launch_support import HAVE_UPSTREAM

START = 1_100_000_000  # FIT seconds
DAY = dt.datetime(2026, 12, 1)
HOUR = dt.timedelta(hours=1)


class Message:
    def_mesg = fields = ()

    def __init__(self, name, **values):
        self.name, self.values = name, values

    def get_value(self, name):
        return self.values.get(name)


def record(when, power=200):
    return Message("record", timestamp=when, power=power)


def read(messages, **bounds):
    """Count `messages` as the bounded reader does while it reads a file; its FitUnreadable text, or None."""

    class FitFile:
        def __init__(self):
            self._messages, self.left = [], list(messages)

        def _parse_message(self):
            return self.left.pop(0)

    reader = upstream_fit.bounded_fitfile(types.SimpleNamespace(FitFile=FitFile), **bounds)()
    try:
        while reader.left:
            reader._parse_message()
    except analyze_fit.FitUnreadable as exc:
        return str(exc)
    return None


class TimeBetweenRecords(unittest.TestCase):
    def test_the_time_is_bounded_in_a_file_with_power(self):
        hours = [record(DAY + i * HOUR) for i in range(5)]
        self.assertIsNone(read(hours, max_curve_s=14_400))
        self.assertEqual(read(hours, max_curve_s=14_399), upstream_fit.TOO_LONG)

    def test_power_in_any_record_counts_the_whole_file(self):
        hours = [record(DAY + i * HOUR, None) for i in range(5)]
        self.assertIsNone(read(hours, max_curve_s=0))
        self.assertEqual(read(hours + [record(DAY + 4 * HOUR)], max_curve_s=14_399), upstream_fit.TOO_LONG)

    def test_a_long_gap_counts_as_an_hour_and_a_step_back_as_nothing(self):
        times = [record(DAY), record(DAY + 1_000 * HOUR), record(DAY)]
        self.assertIsNone(read(times, max_curve_s=3_601))
        self.assertEqual(read(times, max_curve_s=3_600), upstream_fit.TOO_LONG)

    def test_a_number_upstream_reads_as_a_date(self):
        with mock.patch.object(upstream_fit, "dt", wraps=dt) as clock:
            clock.datetime = type("Reads8Digits", (dt.datetime,), {})  # Python 3.10 reads "2026-12-01" only
            clock.datetime.fromisoformat = staticmethod(lambda text: dt.datetime.strptime(text, "%Y%m%d"))
            self.assertEqual(read([record(20261201), record(20261202)], max_curve_s=3_600), upstream_fit.TOO_LONG)
        self.assertIsNone(read([record(5), record(4_000)], max_curve_s=0))

    def test_real_activities_pass(self):
        # A week with a record every 5 seconds, and 200 stops of an hour or more on a tour.
        self.assertLess(7 * 86_400, upstream_fit.MAX_CURVE_S)
        self.assertLess(200 * 3_601, upstream_fit.MAX_CURVE_S)


class RrValuesAndLaps(unittest.TestCase):
    @staticmethod
    def file(when):
        return [record(when), Message("hrv", time=[0.8] * 100), Message("lap")]

    def test_values_without_a_real_date_weigh_more(self):
        self.assertIsNone(read(self.file(DAY), max_lap_work=101))
        self.assertIsNone(read(self.file(77), max_lap_work=601))
        self.assertEqual(read(self.file(77), max_lap_work=600), upstream_fit.TOO_LARGE)
        # upstream keeps the time of the last record that has one
        untimed = self.file(77)
        untimed.insert(1, record(None))
        self.assertEqual(read(untimed, max_lap_work=600), upstream_fit.TOO_LARGE)

    def test_the_values_given_to_the_hrv_numbers_are_bounded_for_each_file(self):
        module = types.SimpleNamespace(_compute_hrv_metrics=len)
        module._parse_fit = lambda raw, include_records: {
            "laps": [module._compute_hrv_metrics([0.8] * 100) for _ in range(raw)]
        }
        upstream_fit.install(module)
        once = module._compute_hrv_metrics
        upstream_fit.install(module)
        self.assertIs(module._compute_hrv_metrics, once)
        with mock.patch.object(upstream_fit, "MAX_HRV_VALUES", 1_000):
            for _ in range(3):  # the count starts again with each file
                self.assertEqual(module._parse_fit(10), {"laps": [100] * 10})
            with self.assertRaises(analyze_fit.FitUnreadable) as got:
                module._parse_fit(11)
        self.assertEqual(str(got.exception), upstream_fit.TOO_LARGE)


def fit(body):
    out = struct.pack("<BBHI4sH", 14, 0x20, 2132, len(body), b".FIT", 0) + body
    return out + struct.pack("<H", crc16(out))


def powered(count, gap):
    """`count` records with power, `gap` seconds apart."""
    body = struct.pack("<BBBHB", 0x40, 0, 0, 20, 2) + bytes((253, 4, 0x86, 7, 2, 0x84))
    return fit(body + b"".join(struct.pack("<BIH", 0, START + i * gap, 200) for i in range(count)))


def overlapping(laps, messages, start=START):
    """One record, `messages` x 100 R-R values and `laps` laps that all cover the whole file."""
    body = struct.pack("<BBBHB", 0x40, 0, 0, 20, 1) + bytes((253, 4, 0x86))
    body += struct.pack("<BBBHB", 0x41, 0, 0, 78, 1) + bytes((0, 200, 0x84))
    body += struct.pack("<BBBHB", 0x42, 0, 0, 19, 2) + bytes((2, 4, 0x86, 7, 4, 0x86))
    body += struct.pack("<BI", 0, start) + struct.pack("<B100H", 1, *([800] * 100)) * messages
    return fit(body + struct.pack("<BII", 2, start, 3_600_000) * laps)


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp on mcp 2.x")
class UpstreamsReader(unittest.TestCase):
    def setUp(self):
        self.upstream = upstream_fit._module()
        for name in ("_extract_fit_bytes", "fitparse", "_parse_fit", "_compute_hrv_metrics"):
            self.addCleanup(setattr, self.upstream, name, getattr(self.upstream, name))
        upstream_fit.install(self.upstream)

    def test_records_an_hour_apart_stop_in_the_read(self):
        with self.assertRaises(analyze_fit.FitUnreadable) as got:
            self.upstream._parse_fit(powered(400, 3_601), include_records=False)
        self.assertEqual(str(got.exception), upstream_fit.TOO_LONG)
        curve = self.upstream._parse_fit(powered(20, 3_601), include_records=False)["power_duration_curve"]
        self.assertEqual(curve["5s"], 40)

    def test_laps_that_overlap_stop(self):
        with mock.patch.object(upstream_fit, "MAX_HRV_VALUES", 5_000):
            laps = self.upstream._parse_fit(overlapping(4, 10), include_records=False)["laps"]
            self.assertEqual([lap["hrv"]["rr_count"] for lap in laps], [1_000] * 4)
            with self.assertRaises(analyze_fit.FitUnreadable) as got:
                self.upstream._parse_fit(overlapping(5, 10), include_records=False)
        self.assertEqual(str(got.exception), upstream_fit.TOO_LARGE)


if __name__ == "__main__":
    unittest.main()
