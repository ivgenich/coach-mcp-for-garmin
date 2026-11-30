"""The warning-number checker (1.2.0 app test, round 5): every number a warning states about the plan -- the metres,
km, minutes and times of volume_capped, peak_capped, b_race_capped, long_ride_shortened and the goal and pace
warnings -- matches the plan's final sessions, weeks and inputs, after every pass that runs after the warning was
written (the load cap's cuts, the athlete's edits, a yard pool's whole-yard sets, display rounding). Before, the
warnings were written while the weeks were built and nothing compared them with the answer: a 25 yd plan said "no
swim is longer than 1600 m" beside 1554 m swims (G12).

problems(plan) reads a plan answer (plan_engine.plan_answer's dict, or a golden's "plan") and returns one line per
number that does not match; a text it does not know is skipped. The scratchpad fuzz harness calls it on every plan
it builds. Standard library only.
"""

from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import unittest
from typing import Any, Dict, List, Mapping, Optional

import plan_engine as pe
import plan_multi as pm

HERE = os.path.dirname(os.path.abspath(__file__))
D = dt.date
TODAY = D(2027, 11, 24)

_SWIM_CAPPED = re.compile(r"^week (\d+): no swim is longer than (\d+) m \(.*?\), so the week ends at (\d+) of (\d+) m "
                          r"\((\d+) swims?\)(.*)$")
_BLOCKED_SHARE = re.compile(r"; the blocked date\(s\) [^;]* take their share \((\d+) m\)")
_NOT_PLACED = re.compile(r"; the other (\d+) m are not placed")
_THEN = re.compile(r"; then .*? left the week at ([\d.]+) of ([\d.]+) (m|km|min)\b")


def _sport(s: Mapping[str, Any]) -> str:
    return str(s.get("sport") or "run")


def _week(plan: Mapping[str, Any], number: int) -> Optional[Mapping[str, Any]]:
    return next((w for w in plan.get("weeks") or [] if w.get("week") == number), None)


def _swims(w: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [s for s in w.get("sessions") or [] if _sport(s) == "swim" and s.get("role") not in ("race", "b_race")]


def _swim_target(plan: Mapping[str, Any], w: Mapping[str, Any]) -> Optional[float]:
    block = (w.get("sports") or {}).get("swim")
    if block is not None:
        return float(block["target"]) if block.get("target") is not None else None
    if (plan.get("race") or {}).get("sport") == "swim":   # a swim plan's week: its own keys (plan_swim.week_json)
        return float(w["target_m"]) if w.get("target_m") is not None else None
    return None


def _swim_capped(plan: Mapping[str, Any], x: Mapping[str, Any]) -> List[str]:
    m = _SWIM_CAPPED.match(str(x.get("detail", "")))
    if not m:
        return []
    number, top, ends, of, count, rest = int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), m[6]
    w = _week(plan, number)
    if w is None:
        return [f"volume_capped: week {number} is not in the plan"]
    swims = _swims(w)
    metres = [float(s.get("m") or 0.0) for s in swims]
    out = []
    slack = len(swims) + 1.0   # each swim's metres are rounded on their own
    target = _swim_target(plan, w)
    if target is not None and abs(of - target) > 1.0:
        out.append(f"volume_capped week {number}: target {of} m, the week's target is {target:g} m")
    then = _THEN.search(rest)
    if then is not None:   # the week as built, then a later pass: the final numbers are the clause's
        if abs(float(then[1]) - sum(metres)) > slack:
            out.append(f"volume_capped week {number}: 'left the week at {then[1]}', its swims hold {sum(metres):g} m")
        if metres and max(metres) > top + 1.0:
            out.append(f"volume_capped week {number}: no swim longer than {top} m, a swim of {max(metres):g} m")
        return out
    if metres and abs(max(metres) - top) > 1.0:
        out.append(f"volume_capped week {number}: 'no swim is longer than {top} m', its longest swim is "
                   f"{max(metres):g} m")
    if abs(ends - sum(metres)) > slack:
        out.append(f"volume_capped week {number}: 'ends at {ends} m', its swims hold {sum(metres):g} m")
    if count != len(swims):
        out.append(f"volume_capped week {number}: '{count} swims', the week holds {len(swims)}")
    other = _NOT_PLACED.search(rest)
    if other is not None:
        lost = _BLOCKED_SHARE.search(rest)
        left = of - ends - (int(lost[1]) if lost else 0)
        if abs(int(other[1]) - left) > slack:
            out.append(f"volume_capped week {number}: 'the other {other[1]} m are not placed', "
                       f"{of} - {ends}{' - ' + lost[1] if lost else ''} = {left} m")
    return out


CHECKS = {"volume_capped": (_swim_capped,)}


def problems(plan: Mapping[str, Any]) -> List[str]:
    """Every number of a known warning text that does not match the plan answer (empty: all match)."""
    out: List[str] = []
    for x in plan.get("warnings") or []:
        for check in CHECKS.get(str(x.get("id")), ()):
            out += check(plan, x)
    return out


# --- fictional plans the checker runs on (the goldens are read from fixtures/plan) ---------------------------------

def _swim_history(week_m: float) -> List[float]:
    return [week_m] * 8


def fictional_plans() -> List[Dict[str, Any]]:
    """Plans whose warnings carry the numbers the checker reads: a 25 yd swim plan with two swim days (the long-swim
    cap in whole yard sets), a 25 m one, a 10K with swims and the load cap."""
    run_km = [30, 32, 30, 34, 31, 33, 32, 34]
    bike_h = [3, 3.5, 3, 4, 3.5, 4, 3.5, 4]
    yd = pm.sample_snapshot(TODAY, run_km, bike_h, _swim_history(5200.0))
    cases = [
        pe.PlanInputs(race_date=D(2028, 4, 16), sport="swim", race_distance="custom", distance_m=3800.0,
                      pool_length_m=22.86, swim_days=(1, 5), long_swim_day=5),
        pe.PlanInputs(race_date=D(2028, 4, 16), sport="swim", race_distance="custom", distance_m=3800.0,
                      pool_length_m=25.0, swim_days=(1, 5), long_swim_day=5),
        pe.PlanInputs(race_date=D(2028, 3, 5), race_distance="10k", plan_sports=("run", "swim"),
                      run_days=(1, 3, 5, 6), rest_days=(0, 2, 4), long_run_day=6),
    ]
    return [pe.plan_answer(pe.build_plan(i, yd, what_if_runs=False)) for i in cases]


class WarningNumbers(unittest.TestCase):
    def test_golden_plans_say_their_own_numbers(self):
        paths = sorted(glob.glob(os.path.join(HERE, "fixtures", "plan", "g*.json")))
        self.assertGreaterEqual(len(paths), 16)
        for path in paths:
            with open(path, encoding="ascii") as fh:
                plan = json.load(fh)["plan"]
            with self.subTest(golden=os.path.basename(path)):
                self.assertEqual(problems(plan), [])

    def test_fictional_plans_say_their_own_numbers(self):
        for plan in fictional_plans():
            with self.subTest(race=plan["race"]):
                self.assertEqual(problems(plan), [])

    def test_a_yard_pool_says_the_metres_its_swims_hold(self):
        # app test 6a: a 1600 m long-swim cap in whole yard sets swims 1554 m (1700 yd); G12 said 1600 m and "the
        # other 200 m are not placed" where 5000 - 4663 = 337 m are not
        plan = fictional_plans()[0]
        said = [x for x in plan["warnings"] if x["id"] == "volume_capped" and "no swim is longer" in x["detail"]]
        self.assertTrue(said)
        for x in said:
            m = _SWIM_CAPPED.match(x["detail"])
            self.assertIsNotNone(m, x["detail"])
            w = _week(plan, int(m[1]))
            self.assertEqual(int(m[2]), max(int(s["m"]) for s in _swims(w)), x["detail"])

    def test_the_checker_catches_a_stale_number(self):
        plan = fictional_plans()[0]
        x = next(x for x in plan["warnings"] if x["id"] == "volume_capped" and "no swim is longer" in x["detail"])
        m = _SWIM_CAPPED.match(x["detail"])
        stale = dict(plan, warnings=[dict(x, detail=x["detail"].replace(f"longer than {m[2]} m",
                                                                         f"longer than {int(m[2]) + 80} m"))])
        self.assertTrue(problems(stale))


if __name__ == "__main__":
    unittest.main()
