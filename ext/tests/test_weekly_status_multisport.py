"""The weekly drift of a leg of a multisport file (1.4.5): upstream analyses one leg of such a file, the only ride
or else the longest leg, so the drift it gives may be another leg's. Needs upstream garmin_mcp and mcp 2.x:

    cd ext && python3 -m unittest discover -s tests -t tests -p test_weekly_status_multisport.py -v
"""

import struct
import unittest

import weekly_status as ws
from test_analyze_support import crc16
from test_launch_support import HAVE_UPSTREAM

START = 1_100_000_000  # FIT seconds
RUN, BIKE = 1, 2


def brick(legs):
    """A FIT file of [(sport, minutes, heart rate of the first half, of the second)] at 200 W, one record each 10 s."""
    session = struct.pack("<BBBHB", 0x41, 0, 0, 18, 4) + bytes((2, 4, 0x86, 7, 4, 0x86, 8, 4, 0x86, 5, 1, 0x00))
    record = struct.pack("<BBBHB", 0x40, 0, 0, 20, 3) + bytes((253, 4, 0x86, 3, 1, 0x02, 7, 2, 0x84))
    body, at = session + record, START
    for sport, minutes, first, second in legs:
        for i in range(minutes * 6):
            body += struct.pack("<BIBH", 0, at + 10 * i, first if i < minutes * 3 else second, 200)
        body += struct.pack("<BIIIB", 1, at, minutes * 60_000, minutes * 60_000, sport)
        at += minutes * 60
    out = struct.pack("<BBHI4sH", 14, 0x20, 2132, len(body), b".FIT", 0) + body
    return out + struct.pack("<H", crc16(out))


class Client:
    def __init__(self, raw):
        self.raw = raw

    def download_activity(self, activity_id, dl_fmt=None):
        return self.raw


def drift(legs, sport, minutes):
    kind = {"run": "running", "bike": "cycling"}[sport]
    return ws._fit_drift(Client(brick(legs)), 1, {"sport": sport, "type": kind, "seconds": minutes * 60.0})


@unittest.skipUnless(HAVE_UPSTREAM, "needs upstream garmin_mcp on mcp 2.x")
class LegOfAMultisportFile(unittest.TestCase):
    BRICK = [(BIKE, 80, 120, 150), (RUN, 100, 150, 150)]  # the ride drifts by -20 %, the run not at all

    def test_the_rides_drift_is_not_given_for_the_run(self):
        got = drift(self.BRICK, "run", 100)
        self.assertIsNone(got["pct"])
        self.assertIsNone(got["variability_index"])

    def test_the_ride_keeps_its_own(self):
        self.assertEqual(drift(self.BRICK, "bike", 80)["pct"], -20.0)

    def test_another_leg_of_the_same_sport_does_not_count(self):
        legs = [(RUN, 70, 120, 150), (RUN, 100, 150, 150)]
        self.assertIsNone(drift(legs, "run", 70)["pct"])
        self.assertEqual(drift(legs, "run", 100)["pct"], 0.0)

    def test_a_leg_of_almost_the_same_duration_does_not_count(self):
        for sport, kind in ((RUN, "run"), (BIKE, "bike")):
            legs = [(sport, 97, 120, 150), (sport, 100, 150, 150)]
            for order in (legs, legs[::-1]):
                with self.subTest(sport=kind, first=order[0][1]):
                    self.assertIsNone(drift(order, kind, 97)["pct"])
                    self.assertEqual(drift(order, kind, 100)["pct"], 0.0)

    def test_legs_that_cannot_be_told_apart_give_no_drift(self):
        self.assertIsNone(drift([(RUN, 100, 120, 150), (RUN, 100, 150, 150)], "run", 100)["pct"])
        # 78 s from the analysed leg, 102 s from the other: too close to call
        self.assertIsNone(drift([(RUN, 97, 120, 150), (RUN, 100, 150, 150)], "run", 98.7)["pct"])

    def test_a_leg_of_another_sport_with_the_same_duration_changes_nothing(self):
        self.assertEqual(drift([(BIKE, 100, 120, 150), (RUN, 100, 150, 150)], "bike", 100)["pct"], -20.0)

    def test_a_single_sport_file_is_as_before(self):
        self.assertEqual(drift([(RUN, 100, 135, 150)], "run", 90)["pct"], -10.0)


if __name__ == "__main__":
    unittest.main()
