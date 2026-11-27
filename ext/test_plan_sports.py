"""plan_sports: the sport registry and the session-key slots the engine and plan_store share (rules v4).

Standard library only.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import unittest

import garmin_paths
import plan_engine as pe
import plan_sports as sp
import plan_store as ps

D = dt.date


class Registry(unittest.TestCase):
    def test_sports_units_slots_and_groups(self):
        self.assertEqual({k: (v.unit, v.slot, v.group) for k, v in sp.SPORTS.items()},
                         {"run": ("m", "run", "land"), "bike": ("s", "bike", "land"), "swim": ("m", "swim", "water")})
        for name, spec in sp.SPORTS.items():
            self.assertEqual(spec.sport, name)
            self.assertEqual(sp.slot_of(name), spec.slot)
            self.assertEqual(sp.sport_of_slot(spec.slot), name)
        with self.assertRaises(ValueError):
            sp.spec("rowing")
        with self.assertRaises(ValueError):
            sp.sport_of_slot("w03")

    def test_slots_and_their_sports(self):
        self.assertEqual(sp.SESSION_SLOTS, ("run", "race", "b", "bike", "swim", "brick"))
        self.assertEqual(set(sp.SLOT_SPORT), set(sp.SESSION_SLOTS))
        self.assertEqual(sp.sport_of_slot("brick"), "run")
        self.assertIsNone(sp.sport_of_slot("race"))
        self.assertIsNone(sp.sport_of_slot("b"))

    def test_spacing_groups(self):
        self.assertTrue(sp.spaced_together("run", "bike"))
        self.assertTrue(sp.spaced_together("swim", "swim"))
        self.assertFalse(sp.spaced_together("run", "swim"))
        self.assertFalse(sp.spaced_together("bike", "swim"))


class Keys(unittest.TestCase):
    def test_every_slot_makes_a_key_the_store_takes(self):
        day = D(2028, 1, 9)
        self.assertIs(pe.SESSION_SLOTS, sp.SESSION_SLOTS)
        for slot in sp.SESSION_SLOTS:
            key = pe.session_key(day, slot)
            self.assertEqual(key, f"20280109-{slot}")
            self.assertTrue(ps.key_ok(key), key)
            self.assertTrue(ps.key_ok(key + "~0123abcd", retired=True), key)
            self.assertTrue(garmin_paths._workout_key_ok(key), key)
        with self.assertRaises(ValueError):
            pe.session_key(day, "walk")
        for bad in ("20280109-walk", "20280109-bikes", "20280109-", "2028019-run"):
            self.assertFalse(ps.key_ok(bad), bad)

    def test_the_key_patterns_name_exactly_the_slots(self):
        alternation = "(" + "|".join(sp.SESSION_SLOTS) + ")"
        self.assertEqual(ps.SESSION_KEY_RE.pattern, "[0-9]{8}-" + alternation)
        self.assertTrue(ps.WORKOUT_KEY_RE.pattern.startswith("[0-9]{8}-" + alternation))


class SessionSport(unittest.TestCase):
    def test_a_run_never_writes_its_sport(self):
        paces = pe.Paces(None, None, pe.RULES)
        run = pe.make_session("20280109-run", D(2028, 1, 9), "easy", pe.Meters(8000.0), paces, pe.RULES)
        self.assertEqual(run.sport, "run")
        self.assertTrue(run.is_run)
        self.assertNotIn("sport", pe.session_json(run, paces))
        ride = dataclasses.replace(run, key="20280109-bike", sport="bike")
        self.assertFalse(ride.is_run)
        self.assertEqual(pe.session_json(ride, paces)["sport"], "bike")

    def test_a_stored_session_keeps_its_sport(self):
        paces = pe.Paces(None, None, pe.RULES)
        ride = dataclasses.replace(pe.make_session("20280109-bike", D(2028, 1, 9), "easy", pe.Meters(8000.0), paces,
                                                   pe.RULES), sport="bike")
        back = pe.history_session(pe.session_json(ride, paces))
        self.assertIsNotNone(back)
        self.assertEqual(back.sport, "bike")
        raw = dict(pe.session_json(ride, paces), sport="rowing")
        self.assertIsNone(pe.history_session(raw))

    def test_the_inputs_echo_new_fields_only_when_given(self):
        base = pe.PlanInputs(race_date=D(2028, 3, 5))
        self.assertNotIn("sport", base.echo())
        self.assertNotIn("distance_m", base.echo())
        custom = dataclasses.replace(base, race_distance="custom", distance_m=15000.0)
        self.assertEqual(custom.echo()["distance_m"], 15000.0)
        self.assertEqual(custom.rules_distance, "10k")
        self.assertEqual(custom.race_m, 15000.0)


if __name__ == "__main__":
    unittest.main()
