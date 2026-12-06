"""The swim planner (plan rules v7; since v4 step C, 1.2.0): a plan to a swim A race, built by fixed, versioned rules.

Pure and standard library only, like plan_engine. plan_multi.build_multi hands a swim A race here; the answer has
the run plan's shape (plan_engine.build_plan), and docs/training-plan.md ("Plan rules v4", the swim part) says the
rules in words. SWIM_RULES holds every number.

- Volume in metres per week; the start is the mean of the last 4 full weeks of swims (every recorded swim, pool
  and open water); the weeks, phases, deloads, B weeks, taper and race week are the run plan's (skeleton) with the
  run's growth, deload, taper and race-week factors (plan_engine.assign_targets_for). A swimmer under min_v0_m
  starts at start_v0_m and grows by new_step_m a week (warning sport_new). Peak ceiling: the larger of 1.3 x the
  biggest week of the last 8 and the start + 6 km, at most 4 x the race distance (never under the start).
- The long swim (one continuous swim): in a normal week at most the larger of 0.40 x the week and the longest
  swim of the last 8 weeks, the last normal week's long swim + 400 m, the race distance x 1.1 (a supporting
  swim: the longest recent swim x 1.1, at least 1500 m) and 4200 m (and max_long_swim_m); none under 1500 m. Reduced weeks scale the peak long swim; within 14 days of the race no long
  swim above 0.80 x the peak one.
- Sessions (in the pool's unit: a 25 yd pool's sets are in yards, their steps in metres, as Garmin takes them,
  status_common.step_distance_m): easy 4-8 x 200 (x 400 in a big week); technique: drills (50s) and 100s;
  threshold 8-15 x 100 at the threshold pace (down to 6 x 100 when the dose cap holds fewer), 10-15 s rest; intervals 8-12 x 100 (or x 50 in a small week)
  faster than threshold, 20 s rest; long continuous; warm-up and cool-down around each set.
- Threshold pace (estimate_threshold): the median of the three fastest paces per 100 m (moving time) of the pool
  swims of 800 m or more in the last 8 weeks, x 0.97, labelled an estimate (assumption swim_threshold_estimated);
  fewer than two such swims: no threshold ("swim_threshold" in missing; sessions carry distance, structure and
  RPE only). The swim_threshold input overrides it. Open-water swims count toward the volume, not the pace.
- Hard-day spacing (D5): a hard or long swim never on the day after or before another hard or long swim (the
  plan's, a fixed calendar swim, the A race); runs and rides do not count against swims.
- Load cap (rule 12): a swim's minutes (from the threshold, else the recent mean swim speed) x the swim load per
  minute (else the all-sport one, warning load_rate_fallback); cuts take an easy swim shorter (not under 1500 m),
  a quality swim's easy part or one rep, the long swim (not under the last normal week's), then drop an easy swim,
  never the week under 0.6 x its target.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import math
import statistics
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import plan_engine as pe
import plan_sport_overrides as pso
import plan_sports

SPORT = "swim"
SPEC = plan_sports.spec(SPORT)
YARD_M = 0.9144
EPS = 1.0   # metres of rounding slack in the invariants

SWIM_RULES: Dict[str, Any] = {
    "distance_m": [400.0, 10000.0],           # the A race's distance
    "goal_s_per_100m": [50, 300],             # the goal times check_inputs accepts, per 100 m of the race
    "threshold_s_per_100m": [50, 240],        # the swim_threshold input
    "history_weeks": 8,
    "v0_weeks": 4,
    "min_v0_m": 2000.0, "start_v0_m": 2000.0, "new_step_m": 500.0,
    "peak_ceiling": {"of_max_week": 1.3, "over_v0_m": 6000.0, "of_race": 4.0},
    "long_share": 0.40, "long_step_m": 400.0, "long_min_m": 1500.0, "long_of_race": 1.1, "long_max_m": 4200.0,
    "late_long_days": 14, "late_long_of_peak": 0.80,
    "last_quality_days_before_race": 2,
    "dose_caps": {"threshold": 0.18, "intervals": 0.10},   # of the week's metres
    "easy_share_min": 0.70,                                # of the week's metres
    # each phase's quality kinds (as the run's quality_mix: base, build and peak in turn; taper and race week the
    # first); swim_quality takes the first ones; a deload keeps the first, a B week none
    "quality_mix": {"base": [["technique", "threshold"]], "build": [["threshold", "intervals"]],
                    "peak": [["threshold", "intervals"]], "taper": [["threshold_short"]],
                    "race": [["intervals_short"]]},
    "session_min_m": 1200.0,
    # live test A9: the race week's swims are short openers (at least this, easy reps of 100 when 200s do not fit),
    # placed on the days nearest the race
    "race_week_session_min_m": 800.0,
    "warmup_u": [[2500, 400], [1800, 300], [0, 200]],      # (session at least, warm-up), in pool units
    "cooldown_u": [[1500, 200], [0, 100]],
    "easy": {"reps": [4, 8], "rep_u": 200, "big_rep_u": 400, "small_rep_u": 100, "rest_s": 15},
    "technique": {"drill_u": 50, "drill_reps": [4, 8], "drill_share": 0.4, "rep_u": 100, "reps": [4, 10],
                  "rest_s": 15},
    # min_reps (1.2.0 live test): a week whose dose cap holds fewer than 8 x 100 takes the set down to 6 x 100
    # (a swimmer of 3400-4400 m a week) instead of a technique swim
    "threshold": {"rep_u": 100, "reps": [8, 15], "min_reps": 6, "rest_s": [15, 10], "rest_10_from_reps": 11},
    "intervals": {"rep_u": [100, 50], "reps": [8, 12], "rest_s": 20},
    # pace targets as fractions of the threshold speed; the speeds of steps without a target are for the time
    # estimates only (of the threshold speed, else of the recent mean swim speed: "of_mean")
    "bands_of_threshold": {"threshold": [0.98, 1.02], "intervals": [1.03, 1.08]},
    "speed_of_threshold": {"easy": 0.85, "long": 0.88, "drill": 0.70, "race": 0.95},
    "speed_of_mean": {"easy": 1.0, "long": 1.0, "drill": 0.80, "threshold": 1.08, "intervals": 1.12, "race": 1.05},
    "fallback_speed_mps": 0.70,                            # no threshold and no recorded swim speed (2:23/100 m)
    "speed_limits_mps": [0.4, 2.5],
    "estimate": {"min_m": 800.0, "weeks": 8, "fastest": 3, "factor": 0.97, "min_swims": 2},
    "pool_lengths_m": [25.0, 50.0, 22.86],                 # 25 m, 50 m, 25 yd
    "max_long_swim_m": [1500.0, 4200.0],                   # the max_long_swim_m input
    # rule 12's floors: an easy swim not under this, the week not under min_keep_of_target (acwr) x its target
    "floor_m": 1500.0,
    "rpe": {"easy": "3-4", "technique": "3-4", "long": "4-5", "threshold": "7", "intervals": "8", "race": "9"},
    "feasibility": {"min_weeks": 6, "min_v0_of_race": 1.0, "min_peak_of_race": 2.5, "min_long_of_race": 0.8,
                    "max_goal_of_threshold": [[1500.0, 1.03], [10000.0, 1.0]]},
}
EASY_SWIMS = ("easy", "technique")
QUALITY_SWIMS = ("threshold", "intervals")
TEXT_NO_SWIM_DAY = "no swim day is left once the rest days are taken out"


def swim_rules(rules: Mapping[str, Any]) -> Mapping[str, Any]:
    """The swim rules: rules["by_sport"]["swim"] when the rules carry them, else SWIM_RULES."""
    own = (rules.get("by_sport") or {}).get(SPORT)
    return own if isinstance(own, Mapping) else SWIM_RULES


# --- the pool, the threshold and the speeds ---------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class SwimSetup:
    """A swim plan's pool and speeds: the pool's length (metres) and unit, the threshold speed (m/s, or None) and
    where it came from (input | estimate | None), the recent mean swim speed (m/s, or None)."""

    pool_length_m: float
    threshold_mps: Optional[float]
    threshold_source: Optional[str]
    mean_mps: Optional[float]
    goal_mps: Optional[float] = None

    @property
    def yards(self) -> bool:
        return abs(self.pool_length_m - 25 * YARD_M) < 0.01

    @property
    def unit_m(self) -> float:
        """Metres per pool unit (a yard pool's sets are in yards)."""
        return YARD_M if self.yards else 1.0

    @property
    def unit(self) -> str:
        return "yd" if self.yards else "m"

    @property
    def pool_units(self) -> float:
        return round(self.pool_length_m / self.unit_m, 2)

    @property
    def pace_per(self) -> str:
        """The distance a pace is given per: "100 yd" in a yard pool (its sets are in yards, so the swimmer reads
        the clock per 100 yd; owner's second live test F10), else "100 m"."""
        return f"100 {self.unit}"


def setup_of_ctx(ctx: pe.Context) -> SwimSetup:
    """A swim plan's SwimSetup (plan_engine.Context.swim)."""
    setup = ctx.swim
    if not isinstance(setup, SwimSetup):
        raise pe.PlanError("plan_swim: not a swim plan")
    return setup


def pace_text(speed: float, unit_m: float = 1.0) -> str:
    """m/s -> "m:ss" per 100 m (per 100 yd with unit_m YARD_M)."""
    seconds = int(round(100.0 * unit_m / speed))
    return f"{seconds // 60}:{seconds % 60:02d}"


def band_text(band: Optional[Tuple[float, float]], unit_m: float = 1.0) -> Optional[str]:
    """(slow, fast) m/s -> "1:38-1:42" per 100 m (per 100 yd with unit_m YARD_M; fast first)."""
    if band is None:
        return None
    return f"{pace_text(band[1], unit_m)}-{pace_text(band[0], unit_m)}"


def band(name: Optional[str], setup: SwimSetup, rules: Mapping[str, Any]) -> Optional[Tuple[float, float]]:
    """A step's pace target in m/s (slow, fast; 3 decimals): threshold and intervals only, from the threshold speed;
    the race step from the goal (+-1.5%). None without one or outside the speed limits."""
    sr = swim_rules(rules)
    lo_lim, hi_lim = (float(x) for x in sr["speed_limits_mps"])
    if name == "race":
        if setup.goal_mps is None:
            return None
        lo, hi = setup.goal_mps * 0.985, setup.goal_mps * 1.015
    elif name in sr["bands_of_threshold"] and setup.threshold_mps is not None:
        f_lo, f_hi = (float(x) for x in sr["bands_of_threshold"][name])
        lo, hi = setup.threshold_mps * f_lo, setup.threshold_mps * f_hi
    else:
        return None
    if lo < lo_lim or hi > hi_lim:
        return None
    return round(lo, 3), round(hi, 3)


def speed(name: Optional[str], setup: SwimSetup, rules: Mapping[str, Any]) -> float:
    """A step's speed for the time estimates (m/s): its band's middle, else a share of the threshold speed, else of
    the recent mean swim speed, else fallback_speed_mps."""
    sr = swim_rules(rules)
    b = band(name, setup, rules)
    if b is not None:
        return (b[0] + b[1]) / 2
    key = name or "easy"
    if setup.threshold_mps is not None:
        if key in sr["bands_of_threshold"]:
            f_lo, f_hi = (float(x) for x in sr["bands_of_threshold"][key])
            return setup.threshold_mps * (f_lo + f_hi) / 2
        return setup.threshold_mps * float(sr["speed_of_threshold"].get(key, sr["speed_of_threshold"]["easy"]))
    base = setup.mean_mps or float(sr["fallback_speed_mps"])
    return base * float(sr["speed_of_mean"].get(key, 1.0))


def estimate_threshold(swims: Sequence[pe.SwimActivity], today: dt.date,
                       rules: Mapping[str, Any] = pe.RULES) -> Tuple[Optional[float], int]:
    """(threshold pace in s per 100 m, or None; the pool swims it used): the median of the `fastest` fastest paces
    per 100 m (moving time) of the pool swims of at least min_m in the last `weeks` weeks, x factor. None with fewer
    than min_swims such swims. Open-water swims never count (their distance is a GPS estimate)."""
    e = swim_rules(rules)["estimate"]
    first = today - dt.timedelta(days=7 * int(e["weeks"]))
    paces = sorted(100.0 * s.moving_s / s.meters for s in swims
                   if s.pool and first <= s.date <= today and s.meters >= float(e["min_m"]) and s.moving_s > 0)
    if len(paces) < int(e["min_swims"]):
        return None, len(paces)
    fastest = paces[:int(e["fastest"])]
    return float(round(statistics.median(fastest) * float(e["factor"]))), len(paces)


def common_pool(swims: Sequence[pe.SwimActivity], rules: Mapping[str, Any] = pe.RULES) -> Optional[float]:
    """The most common pool length (metres) of the recent pool swims, as the nearest of 25 m, 50 m and 25 yd
    (the longer pool on a tie); None without a pool swim with a length."""
    known = [float(x) for x in swim_rules(rules)["pool_lengths_m"]]
    counts: Dict[float, int] = {}
    for s in swims:
        if s.pool and s.pool_length_m and s.pool_length_m > 0:
            nearest = min(known, key=lambda k: (abs(k - float(s.pool_length_m or 0.0)), -k))
            counts[nearest] = counts.get(nearest, 0) + 1
    if not counts:
        return None
    return max(counts, key=lambda k: (counts[k], k))


def swim_history(snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Tuple[List[float], float, int]:
    """(metres per full week of the last history weeks, oldest first; the longest swim; the swims) from every
    recorded swim (pool and open water), else from the activity list's swims with a distance."""
    n = int(swim_rules(rules)["history_weeks"])
    first = pe.monday(snap.today) - dt.timedelta(days=7 * n)
    items = [(s.date, float(s.meters)) for s in snap.swims if s.meters > 0]
    if not items:
        items = [(a.date, float(a.meters)) for a in snap.activity_load if a.sport == SPORT and a.meters > 0]
    week_m = [0.0] * n
    longest = 0.0
    count = 0
    for day, meters in items:
        index = (day - first).days // 7
        if 0 <= index < n:
            week_m[index] += meters
            count += 1
        if first <= day < snap.today:
            longest = max(longest, meters)
    return week_m, longest, count


def mean_speed(snap: pe.Snapshot) -> Optional[float]:
    """The recorded swims' mean speed (metres over moving seconds), else the activity list's; None without one."""
    m = math.fsum(s.meters for s in snap.swims if s.meters > 0 and s.moving_s > 0)
    secs = math.fsum(s.moving_s for s in snap.swims if s.meters > 0 and s.moving_s > 0)
    if secs <= 0:
        m = math.fsum(float(a.meters) for a in snap.activity_load if a.sport == SPORT and a.meters > 0)
        secs = math.fsum(float(a.seconds) for a in snap.activity_load if a.sport == SPORT and a.meters > 0)
    return round(m / secs, 3) if secs > 0 else None


# --- inputs -----------------------------------------------------------------------------------------------------

def goal_bounds(inputs: pe.PlanInputs, rules: Mapping[str, Any] = pe.RULES) -> Tuple[int, int]:
    lo, hi = (float(x) for x in swim_rules(rules)["goal_s_per_100m"])
    per = float(inputs.race_m) / 100.0
    return int(round(lo * per)), int(round(hi * per))


def check_inputs(i: pe.PlanInputs, rules: Mapping[str, Any] = pe.RULES) -> None:
    """A swim A race's input checks (PlanError with a fixed text)."""
    sr = swim_rules(rules)
    lo_d, hi_d = (float(x) for x in sr["distance_m"])
    if i.race_distance != "custom" or i.distance_m is None or not math.isfinite(i.distance_m):
        raise pe.PlanError("a swim A race needs its distance (distance_km)")
    if not lo_d - 1e-6 <= i.distance_m <= hi_d + 1e-6:
        raise pe.PlanError(f"a swim's distance must be from {lo_d / 1000:g} to {hi_d / 1000:g} km")
    if not set(i.swim_days) <= set(range(7)) or not set(i.rest_days) <= set(range(7)) \
            or not set(i.run_days) <= set(range(7)):
        raise pe.PlanError("swim_days and rest_days are weekdays")
    if not set(i.swim_days) - set(i.rest_days):
        raise pe.PlanError(TEXT_NO_SWIM_DAY)
    if i.long_swim_day not in range(7):
        raise pe.PlanError("long_swim_day must be a weekday")
    if not 0 <= i.swim_quality <= 2:
        raise pe.PlanError("swim_quality must be 0, 1 or 2")
    lo_l, hi_l = (float(x) for x in sr["max_long_swim_m"])
    if not lo_l <= i.max_long_swim_m <= hi_l:
        raise pe.PlanError(f"max_long_swim_m must be from {lo_l:g} to {hi_l:g}")
    lo_t, hi_t = (float(x) for x in sr["threshold_s_per_100m"])
    if i.swim_threshold_s is not None and not lo_t <= i.swim_threshold_s <= hi_t:
        raise pe.PlanError("swim_threshold must be from 0:50 to 4:00 per 100 m")
    if i.pool_length_m is not None and not any(abs(i.pool_length_m - float(p)) < 0.01 for p in sr["pool_lengths_m"]):
        raise pe.PlanError("pool_length must be 25m, 50m or 25yd")
    lo, hi = goal_bounds(i, rules)
    if i.goal_time_s is not None and not lo <= i.goal_time_s <= hi:
        raise pe.PlanError(f"goal_time must be from {pe.hms(lo)} to {pe.hms(hi)}")
    for b in i.b_races:
        if b.kind not in pe.B_RACE_KINDS:
            raise pe.PlanError(pe.TEXT_B_RACE_KIND)
    for o in i.overrides:
        if o.kind not in pe.OVERRIDE_KINDS:
            raise pe.PlanError("unknown override kind")
    if i.easy_band_slowdown:
        raise pe.PlanError("easy_band_slowdown is for run plans")


# --- sessions ---------------------------------------------------------------------------------------------------

def _pick(table: Sequence[Sequence[float]], size: float) -> float:
    return float(next(v for at, v in table if size >= float(at)))


def _units(meters: float, setup: SwimSetup, step: float = 100.0) -> float:
    """Metres -> whole pool units, rounded down to `step`."""
    return math.floor(meters / setup.unit_m / step + 1e-9) * step


def _m(units: float, setup: SwimSetup) -> float:
    return round(units * setup.unit_m, 2)


def _st(kind: str, units: float, setup: SwimSetup, band_name: Optional[str]) -> pe.Step:
    return pe.Step(kind, "distance", _m(units, setup), band_name)


def _rest(seconds: float) -> pe.Step:
    return pe.Step("rest", "time", float(seconds), None)


def _wrap(size_u: float, main_u: float) -> Tuple[float, float, float]:
    """(warm-up, cool-down, what is left of size_u for the main set and its easy part), in pool units."""
    sr = SWIM_RULES
    wu, cd = _pick(sr["warmup_u"], size_u), _pick(sr["cooldown_u"], size_u)
    return wu, cd, size_u - wu - cd - main_u


def easy_steps(size_u: float, setup: SwimSetup, rules: Mapping[str, Any],
               small: bool = False) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, 4-8 x 200 with short rests, cool-down; what the reps leave goes to the warm-up (up to 300). x 400
    only in a big session: when 8 x 200 and the warm-up's 300 cannot hold its main set and it holds at least 5 x
    400, more than 8 x 200 (1.2.0 app test: a 2300 m easy swim was 4 x 400, the metres of 8 x 200, from 100 more
    than 8 x 200). small (a race week's opener): x 100 when 4 x 200 does not fit. None when the session is too
    small for 4 reps."""
    e = swim_rules(rules)["easy"]
    wu, cd, main = _wrap(size_u, 0.0)
    lo, hi = (int(x) for x in e["reps"])
    rep, big = float(e["rep_u"]), float(e["big_rep_u"])
    if main > hi * rep + 300 and int(main // big) * big > hi * rep:
        rep = big
    if small and int(main // rep) < lo:
        rep = float(e.get("small_rep_u", rep))
    n = min(hi, int(main // rep))
    if n < lo:
        return None
    left = main - n * rep
    wu += left if left <= 300 else 0.0
    steps = [_st("warmup", wu, setup, "easy"),
             pe.Step("repeat", times=n, children=(_st("interval", rep, setup, "easy"), _rest(float(e["rest_s"]))))]
    if left > 300:   # what 8 reps cannot hold: one continuous easy swim after them
        steps.append(_st("interval", left, setup, "easy"))
    return tuple(steps) + (_st("cooldown", cd, setup, "easy"),)


def long_steps(size_u: float, setup: SwimSetup) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, one continuous swim at the long swim's effort, cool-down: every swim has a warm-up and a
    cool-down (the docs' swim library; 1.2.0 app test: long swims were one continuous swim). The session is
    `size_u` as before; the warm-up and cool-down are the easy swims' (_wrap), the rest is the continuous swim.
    None for no metres."""
    if size_u <= 0:
        return None
    wu, cd, main = _wrap(size_u, 0.0)
    if main <= 0:   # pragma: no cover - a swim is at least 1200 m, its warm-up and cool-down at most 600
        return (_st("interval", size_u, setup, "long"),)
    return (_st("warmup", wu, setup, "easy"), _st("interval", main, setup, "long"), _st("cooldown", cd, setup, "easy"))


def technique_steps(size_u: float, setup: SwimSetup, rules: Mapping[str, Any]) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, 4-8 x 50 drills, 4-10 x 100 easy, short rests, cool-down; the rest to the warm-up."""
    t = swim_rules(rules)["technique"]
    wu, cd, main = _wrap(size_u, 0.0)
    d_lo, d_hi = (int(x) for x in t["drill_reps"])
    r_lo, r_hi = (int(x) for x in t["reps"])
    drill_u, rep_u = float(t["drill_u"]), float(t["rep_u"])
    drills = max(d_lo, min(d_hi, int(main * float(t["drill_share"]) // drill_u)))
    reps = min(r_hi, int((main - drills * drill_u) // rep_u))
    if reps < r_lo:
        return None
    left = main - drills * drill_u - reps * rep_u
    wu += left if left <= 300 else 0.0
    rest = float(t["rest_s"])
    steps = [_st("warmup", wu, setup, "easy"),
             pe.Step("repeat", times=drills, children=(_st("interval", drill_u, setup, "drill"), _rest(rest))),
             pe.Step("repeat", times=reps, children=(_st("interval", rep_u, setup, "easy"), _rest(rest)))]
    if left > 300:   # what the sets cannot hold: one continuous easy swim after them
        steps.append(_st("interval", left, setup, "easy"))
    return tuple(steps) + (_st("cooldown", cd, setup, "easy"),)


def quality_steps(role: str, size_u: float, cap_u: float, setup: SwimSetup, rules: Mapping[str, Any],
                  short: bool = False) -> Optional[Tuple[pe.Step, ...]]:
    """Warm-up, an easy part (what the set leaves of the session), the set, cool-down. threshold: 8-15 x 100 at
    threshold pace, 15 s rest (10 s from 11 reps), down to min_reps (6) x 100 when the dose cap or the session
    holds fewer than 8; intervals: 8-12 x 100 faster than threshold (x 50 when the dose cap holds 100s under 8),
    20 s rest. The set's work at most cap_u (the dose cap); short: the fewest reps (the taper and race week).
    None when even the smallest set does not fit. Live-test B1 (test_plan_live_tri.SwimThresholdAtTheHeldStart: a
    synthetic triathlete at 4420 m a week, targets the start in whole 100 m, 4400 m: a dose cap of 792 m) had no
    threshold swim in the whole plan."""
    sr = swim_rules(rules)
    q = sr[role]
    lo, hi = (int(x) for x in q["reps"])
    least = int(q.get("min_reps", lo))
    reps_rest: Optional[Tuple[float, int, float]] = None
    for rep in ((float(q["rep_u"]),) if role == "threshold" else tuple(float(x) for x in q["rep_u"])):
        n = lo if short else min(hi, int(cap_u // rep))
        if n * rep > cap_u + 1e-9 or n < lo:
            n = min(lo, int((cap_u + 1e-9) // rep))   # the dose cap holds fewer: down to least
        if n >= least and n * rep <= cap_u + 1e-9:
            if role == "threshold":
                rest = float(q["rest_s"][1] if n >= int(q["rest_10_from_reps"]) else q["rest_s"][0])
            else:
                rest = float(q["rest_s"])
            reps_rest = (rep, n, rest)
            break
    if reps_rest is None:
        return None
    rep, n, rest = reps_rest
    while True:
        wu, cd, easy = _wrap(size_u, n * rep)
        if easy >= 0 or n <= least:
            break
        n -= 1
    if easy < 0:
        return None
    steps: List[pe.Step] = [_st("warmup", wu, setup, "easy")]
    if easy > 0:
        steps.append(_st("interval", easy, setup, "easy"))
    steps.append(pe.Step("repeat", times=n, children=(_st("interval", rep, setup, role), _rest(rest))))
    steps.append(_st("cooldown", cd, setup, "easy"))
    return tuple(steps)


def session_m(steps: Sequence[pe.Step]) -> float:
    total = 0.0
    for st in steps:
        if st.kind == "repeat":
            total += st.times * session_m(st.children)
        elif st.end == "distance":
            total += st.value
    return round(total, 2)


def step_seconds(st: pe.Step, setup: SwimSetup, rules: Mapping[str, Any]) -> float:
    if st.kind == "repeat":
        return st.times * math.fsum(step_seconds(c, setup, rules) for c in st.children)
    if st.end == "time":
        return float(st.value)
    return float(st.value) / speed(st.band, setup, rules)


def swim_seconds(s: pe.Session, setup: SwimSetup, rules: Mapping[str, Any]) -> float:
    """A swim's estimated time (s): its steps at their speeds, rests included."""
    return math.fsum(step_seconds(st, setup, rules) for st in s.steps)


def make_swim(day: dt.date, role: str, steps: Tuple[pe.Step, ...], key: Optional[str] = None) -> pe.Session:
    return pe.Session(key or pe.session_key(day, SPEC.slot), day, role, pe.Meters(session_m(steps)), steps,
                      sport=SPORT)


def build_session(day: dt.date, role: str, size_m: float, ctx: pe.Context, cap_m: float = 0.0,
                  short: bool = False, key: Optional[str] = None, small: bool = False) -> Optional[pe.Session]:
    """A swim of `role` of about size_m metres on `day` (None: it does not fit). small: a race week's easy opener
    (easy_steps' x 100)."""
    setup = setup_of_ctx(ctx)
    rules = ctx.rules
    size_u = _units(size_m, setup)
    steps: Optional[Tuple[pe.Step, ...]]
    if role == "long":
        steps = long_steps(size_u, setup)
    elif role == "technique":
        steps = technique_steps(size_u, setup, rules)
    elif role in QUALITY_SWIMS:
        steps = quality_steps(role, size_u, _units(cap_m, setup, 50.0), setup, rules, short)
    else:
        steps = easy_steps(size_u, setup, rules, small)
    return make_swim(day, role, steps, key) if steps else None


def race_session(inputs: pe.PlanInputs) -> pe.Session:
    d = inputs.race_date
    return pe.Session(pe.session_key(d, "race"), d, "race", inputs.race_m,
                      (pe.Step("interval", "distance", float(inputs.race_m), "race"),), sport=SPORT)


# --- placement --------------------------------------------------------------------------------------------------

def _fixed_swim(ctx: pe.Context, day: dt.date) -> bool:
    return any(f.sport == SPORT for f in ctx.fixed.get(day, ()))


def calendar_swims_text(ctx: pe.Context, w: pe.Week) -> str:
    """For a dropped swim's warning: the week's swim days that hold a swim on the Garmin calendar (a fixed session
    the plan keeps and plans around), or "". 1.2.0 app test: week 1's Tuesday and Thursday swims were dropped
    because the club's swims were on the calendar those days, and the warning did not say so."""
    days = [d for d in w.days() if d.weekday() in ctx.inputs.swim_days and _fixed_swim(ctx, d)]
    if not days:
        return ""
    return "; swims on the calendar on " + ", ".join(d.isoformat() for d in days) + " take those days (kept as they are)"


# what a week layout's slot holds, in words (layout_long_text): (slot, kind) as plan_tri.WeekLayout.sessions gives it
_LAYOUT_WORDS = {("run", "long"): "the long run", ("bike", "long"): "the long ride",
                 ("run", "quality"): "a run quality session", ("bike", "quality"): "a quality ride",
                 ("bike", "brick_ride"): "the brick ride", ("brick", "brick"): "the brick run"}


def layout_long_text(w: pe.Week, ctx: pe.Context) -> str:
    """long_swim_dropped's reason in a plan of several sports whose week layout gives week w no long-swim day: the
    layout's (owner's second live test F9: a 5K with swims, the rest days not given, so tue, thu and sat, left the
    swims Sunday only, which held the long run; the warning blamed a hard swim, a blocked date or a B window, none
    of which the week had, and nothing said the swims had one day or which argument gives them more)."""
    i = ctx.inputs
    swim_wd = sorted(set(i.swim_days) - set(i.rest_days))
    names = ", ".join(pe.WEEKDAYS[d] for d in swim_wd)
    layout = getattr(ctx.layout, "layouts", {}).get(w.start)
    held = [f"{_LAYOUT_WORDS[(slot, kind)]} on {pe.WEEKDAYS[d]}" for d, slot, kind in
            (layout.sessions() if layout is not None else ()) if d in swim_wd and (slot, kind) in _LAYOUT_WORDS]
    if len(swim_wd) == 1:
        rest = ", ".join(pe.WEEKDAYS[d] for d in sorted(set(i.rest_days))) or "none"
        given = ", ".join(pe.WEEKDAYS[d] for d in sorted(set(i.swim_days)))
        default = tuple(i.swim_days) == pe.PlanInputs(race_date=i.race_date).swim_days
        return (f"no day for the long swim: the swims have one day a week ({names}), the swim days ({given}"
                f"{', the default' if default else ''}) less the rest days ({rest}), and the week layout gives it to "
                f"{', '.join(held) or 'another session'} (one hard session a day); give swim_days with more days, "
                f"or other rest_days, for a long swim")
    return (f"no day for the long swim: the week layout fits it on none of the swim days ({names})"
            + (f": they hold {', '.join(held)}" if held else "")
            + " (one hard session a day and the hard-day spacing)")


def open_day(ctx: pe.Context, day: dt.date, after: Optional[dt.date] = None) -> bool:
    """A swim day of the plan, blocked or not: a swim day that is not a rest day, the race day, a B race day or a
    day with a fixed swim or with two fixed sessions (at most two sessions a day), after `after` (default today)
    and before the race."""
    i = ctx.inputs
    return (day.weekday() in i.swim_days and day.weekday() not in i.rest_days and not _fixed_swim(ctx, day)
            and len(ctx.fixed.get(day, ())) < 2 and day != i.race_date and ctx.b_race_on(day) is None
            and (after or ctx.opens_after or ctx.snapshot.today) < day < i.race_date
            and (ctx.layout is None or ctx.layout.easy_ok(SPORT, day)))


def swimmable(ctx: pe.Context, day: dt.date) -> bool:
    return open_day(ctx, day) and day not in ctx.inputs.blocked_dates


def swim_day_refusal(ctx: pe.Context, day: dt.date) -> Optional[Tuple[str, Any, Any]]:
    """Why an override may not put a swim on `day` by the swim's own day rules, or None (the edits'
    plan_sport_overrides day check). Live test B10: open_day also folds in the other sports' sessions of a plan of
    several sports (fixed own sessions and the layout's free days), and a move refused for those read as
    not_a_swim_day on a swim day; they are left to the plan-wide rules (one_hard_per_day, max_sessions_per_day),
    which name them. The calendar's own sessions still count: at most two sessions a day."""
    i = ctx.inputs
    if (day.weekday() not in i.swim_days or day.weekday() in i.rest_days or day in i.blocked_dates
            or _fixed_swim(ctx, day) or day == i.race_date or ctx.b_race_on(day) is not None
            or not (ctx.opens_after or ctx.snapshot.today) < day < i.race_date):
        return ("not_a_swim_day", day.isoformat(),
                "a swim day that is not a rest day, a blocked date, a race day or a day with a fixed swim")
    if sum(1 for f in ctx.fixed.get(day, ()) if not f.own) >= 2:
        return ("max_sessions_per_day", day.isoformat(), "at most two sessions a day: the calendar holds two")
    return None


def fixed_hard_swim(ctx: pe.Context, day: dt.date) -> bool:
    return any(f.sport == SPORT and (f.hard or f.long) for f in ctx.fixed.get(day, ()))


def hard_days(weeks: Sequence[pe.Week], ctx: pe.Context) -> Set[dt.date]:
    """D5: the days with a hard or long swim (the plan's, a fixed calendar swim) and the A race day."""
    days = {s.date for w in weeks for s in w.sessions if s.sport == SPORT and s.hard_or_long and s.role != "b_race"}
    days |= {d for d in ctx.fixed if fixed_hard_swim(ctx, d)}
    days.add(ctx.inputs.race_date)
    return days


def long_day_options(w: pe.Week, ctx: pe.Context) -> List[dt.date]:
    """The long swim's days, best first: the long-swim day, then the other swim days nearest to it (the later of
    two equally near)."""
    pref = w.start + dt.timedelta(days=ctx.inputs.long_swim_day)
    days = [w.start + dt.timedelta(days=k) for k in sorted(set(ctx.inputs.swim_days) - set(ctx.inputs.rest_days))]
    return sorted(days, key=lambda d: (abs((d - pref).days), -d.toordinal()))


def free_long_day(w: pe.Week, ctx: pe.Context, hard: Set[dt.date],
                  carried: Sequence[pe.Session] = (), near_ok: bool = False) -> Optional[dt.date]:
    """The day fill_week puts week w's long swim on without a week layout: the first of long_day_options that is
    open, not blocked, not taken by a carried session, outside a B window, not next to a hard swim and (D-cal,
    unless near_ok) not within CALENDAR_LONG_GAP_DAYS of another week's long calendar swim."""
    used = {s.date for s in carried}
    sw = w.volumes.get(SPORT)
    long_m = float(sw.long_target) if sw is not None else 0.0
    return next((d for d in long_day_options(w, ctx) if open_day(ctx, d) and d not in used
                 and d not in ctx.inputs.blocked_dates and not _window(ctx, d) and pe._adjacent_ok(d, hard)
                 and (near_ok or pe.near_calendar_long(ctx.fixed, SPORT, d, w, long_m) is None)), None)


def planned_long_day(w: pe.Week, ctx: pe.Context, hard: Optional[Set[dt.date]] = None,
                     carried: Sequence[pe.Session] = ()) -> dt.date:
    """The day week w's long swim is planned on, which decides whether it is late (within late_long_days of the
    race): a multisport plan's layout day (fill_week places it there), else the day fill_week picks
    (free_long_day, with the hard days so far), else the first of long_day_options. With the preferred day in
    its place, a 70.3 first-timer's long swim laid on a Tuesday 17 days out did not count as the peak (its Sunday
    was 12 days out), and the next week's 1500 m long swim 10 days out was not held to 0.80 x that peak:
    swim.peak_long_timing failed and the plan got no token (review 1.2.0 F7). A swim plan's long swim moved off
    its preferred day by a blocked day or a hard swim next to it failed the same way (both directions: judged
    late on a day 13 days out, swum 14 days out and the peak; or judged on time, swum 13 days out)."""
    laid: Optional[dt.date] = ctx.layout.swim_days(w)[0] if ctx.layout is not None else None
    if laid is not None:
        return laid
    free = free_long_day(w, ctx, hard, carried) if hard is not None and ctx.layout is None else None
    return free if free is not None else long_day_options(w, ctx)[0]


def quality_kinds(weeks: Sequence[pe.Week], ctx: pe.Context) -> None:
    """Each week's quality kinds (SWIM_RULES quality_mix, as the run's assign_quality)."""
    layout = ctx.layout
    turns = getattr(layout, "week_quality", None)

    def slots(w: pe.Week) -> int:   # the week layout's quality swims (a plan of one sport: 1)
        return int(turns.get(w.start, {}).get(SPORT, 1)) if isinstance(turns, Mapping) else 1

    for w, q in zip(weeks, kinds_by_week(weeks, ctx.rules, ctx.inputs.swim_quality, slots)):
        w.quality = q


def kinds_by_week(weeks: Sequence[pe.Week], rules: Mapping[str, Any], swim_quality: int,
                  slots: Optional[Callable[[pe.Week], int]] = None) -> List[Tuple[str, ...]]:
    """quality_kinds' kinds per week, in order, without setting them (plan_multi reads which weeks' quality swim
    is a technique swim only).

    One quality swim a week (swim_quality 1, a triathlon's default): a normal build or peak week takes the phase's
    threshold and interval kinds in turn, as a plan of several sports rotates its one quality run (owner's second
    live test N6: every build and peak week of a triathlon swam the same threshold set). The turn moves on only in
    a week whose layout holds a quality swim (`slots`, default 1), so a swim that takes turns with the run week by
    week still rotates. Base weeks keep technique; deloads, taper and race week their first kind."""
    mix = swim_rules(rules)["quality_mix"]
    seen = {"base": 0, "build": 0, "peak": 0}
    turn = 0
    out: List[Tuple[str, ...]] = []
    for w in weeks:
        q: Tuple[str, ...] = ()
        if w.phase in seen:
            entries = mix[w.phase]
            q = tuple(entries[seen[w.phase] % len(entries)])
            seen[w.phase] += 1
            kinds = list(dict.fromkeys(k for group in entries for k in group if k in QUALITY_SWIMS))
            if swim_quality == 1 and w.phase != "base" and w.kind == "normal" and len(kinds) > 1:
                q = (kinds[turn % len(kinds)],)
                turn += int((slots(w) if slots is not None else 1) > 0)
        elif w.kind in ("taper", "race"):
            q = tuple(mix[w.kind][0])
        if w.kind == "deload":
            q = q[:1]
        if w.kind == "b_race":
            q = ()
        out.append(q[:max(0, swim_quality)])
    return out


def _window(ctx: pe.Context, day: dt.date) -> bool:
    return ctx.window_factor(day) is not None


def deload_long_m(w: pe.Week, ctx: pe.Context, long_m: float, done: bool, no_day: bool = False) -> float:
    """The long swim of deload week w (5.6, owner's Claude-app test): the deload factor can take the long swim
    under long_min_m (a supporting swim's 1600 m long swim x 0.75 is 1200 m), and the week then planned no long
    swim and no word. When the plan's normal weeks hold a long swim (the reduced week scales one, long_ref, of at
    least long_min_m) the deload's long swim is long_min_m if the week's metres allow it (its target at least
    twice that: the long swim at most half the week); else it is dropped with the true reason
    (long_swim_dropped). Other weeks and a week whose long swim is already swum (a rebuild, `done`) keep
    `long_m`; a week the layout gives no long-swim day (`no_day`) gets long_min_m, so fill_week's own
    long_swim_dropped names the layout's reason."""
    sr = swim_rules(ctx.rules)
    low = float(sr["long_min_m"])
    sw = w.volumes[SPORT]
    if w.kind != "deload" or done or long_m >= low or float(sw.long_ref) < low - EPS:
        return long_m
    if no_day:
        return low
    late = (ctx.inputs.race_date - w.end).days < int(sr["late_long_days"])
    if float(sw.target) >= 2.0 * low - EPS and not late:
        sw.long_target = pe.Meters(low)
        return low
    why = (f"within {sr['late_long_days']} days of the race a long swim is at most {sr['late_long_of_peak']:g} x "
           f"the peak long swim" if late else f"the week's {int(sw.target)} m are under twice that")
    ctx.warnings.append({"id": "long_swim_dropped", "dates": [w.start.isoformat()], "detail": (
        f"week {w.number}: the deload's long swim ({int(long_m)} m) is under the {int(low)} m long-swim minimum, "
        f"and {why}: easy swims instead")})
    return long_m


def _race_sessions(w: pe.Week, ctx: pe.Context, carried: Sequence[pe.Session]) -> None:
    """The week's race sessions, for fill_week: the A race in the race week and each B race on its day."""
    if w.kind == "race":
        w.sessions.append(race_session(ctx.inputs))
    for d in w.days():
        b = ctx.b_race_on(d)
        if b is not None and not any(s.role == "b_race" and s.date == d for s in carried):   # a rebuild after it
            w.sessions.append(pe.Session(pe.session_key(d, "b"), d, "b_race", pe.Meters(0.0), (), b.kind))


def fill_week(w: pe.Week, ctx: pe.Context, hard: Set[dt.date], carried: Sequence[pe.Session] = (),
              longest: float = 0.0) -> Tuple[float, int, float]:
    """Places week w's swims (its SportWeek's target and long target): the long swim on the first of its days that
    is open, outside a B window and not next to another hard swim; the quality swims on open days, earliest first,
    not next to a hard swim and at least last_quality_days_before_race before the race; easy swims on the other
    days. The week's volume is split evenly over its swims (the long one at its target; an easy swim on a B window
    day takes its window share, _window_sizes), each at least
    session_min_m (fewer swims in a small week: the easy ones go first) and at most week_cap_m(ctx, long target,
    longest) (the rest is not placed: warning volume_capped when the week ends short of its target). The race week
    places its swims latest first, each at least race_week_session_min_m (short openers, the last one or two days
    before the race; live test A9). (volume counted as placed
    with the blocked days' share, sessions, long swim metres) for assign_targets_for."""
    sr = swim_rules(ctx.rules)
    sw = w.volumes[SPORT]
    w.sessions = sorted(list(carried), key=lambda s: (s.date, s.key))
    used = {s.date for s in w.sessions}
    taken = math.fsum(float(s.distance) for s in w.sessions if s.counts)
    _race_sessions(w, ctx, carried)
    nominal = [d for d in w.days() if open_day(ctx, d) and d not in used]
    days = [d for d in nominal if d not in ctx.inputs.blocked_dates]
    target = float(sw.target) - taken
    # D-cal (1.2.0 app test 1.5): the calendar's long swim is the week's long swim (its share of the week stays off
    # the other swims and counts as placed: cal_credit), each hard calendar swim one of its quality swims
    cal = pe.calendar_stand_ins(ctx.fixed, SPORT, w, float(sw.long_target))
    laid_long: Optional[dt.date] = None
    laid_q: Optional[List[dt.date]] = None   # a multisport plan's week layout: the hard swims' days
    if ctx.layout is not None:
        laid_long, laid_q = ctx.layout.swim_days(w)
    # fuzz cluster R1: a rebuild on or after the long swim's day carries it (swum or due today); the rest of the
    # week plans no second one (it did: two long swims, the week over its growth cap), as the bike and run planners
    done_long = next((float(s.distance) for s in carried if s.role == "long" and s.sport == SPORT), None)
    # 5.6's deload long swim only in a week without a long calendar swim: a deload's long target under long_min_m
    # (its long_ref at least that) has the calendar's long swim stand in for it, as a normal week's (the merged
    # 5.6 and D-cal placed a 1500 m long swim beside the calendar's: calendar_counted, synthetic fuzz)
    long_m = (deload_long_m(w, ctx, float(sw.long_target), done_long is not None,
                            laid_q is not None and laid_long is None) if cal.long is None else float(sw.long_target))
    sized = float(sw.long_target) >= float(sr["long_min_m"]) or (
        w.kind == "deload" and float(sw.long_ref) >= float(sr["long_min_m"]) - EPS)
    cal_credit = 0.0
    if cal.long is not None and sized and not any(s.role == "long" and s.sport == SPORT for s in carried):
        cal_credit = min(float(sw.long_target), max(0.0, target))
        target -= cal_credit
        ctx.warnings.append(pe.calendar_long_warning(SPORT, cal.longs, cal_credit))
    long_credit = cal_credit
    # C1: every calendar swim of the week counts toward its metres (pe.calendar_credit), not only a long one's
    # share: the plan's own swims take what is left (a swim without metres: its share of the swim days)
    i = ctx.inputs
    bound = ctx.opens_after or ctx.snapshot.today
    swim_days_now = [d for d in w.days() if d.weekday() in i.swim_days and d.weekday() not in i.rest_days
                     and bound < d < i.race_date and ctx.b_race_on(d) is None]
    cal_vol, cal_counted = pe.calendar_credit(ctx.fixed, SPORT, w, bound, i.race_date, float(sw.long_target),
                                              float(sw.target) / max(1, len(swim_days_now)))
    if cal_vol > cal_credit:
        cal_extra = min(max(0.0, target), cal_vol - cal_credit)
        target -= cal_extra
        cal_credit += cal_extra
    sw.cal_credit = cal_credit
    if not nominal and target > 0 and w.kind == "normal" and ctx.layout is not None and any(
            d.weekday() in ctx.inputs.swim_days and d.weekday() not in ctx.inputs.rest_days
            and (ctx.opens_after or ctx.snapshot.today) < d < ctx.inputs.race_date and not _fixed_swim(ctx, d)
            for d in w.days()):
        # 1.2.0 app test: the week layout gave every swim day to another sport (a brick week's long ride on the
        # one swim day): said, not a week without swims and no word
        ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()], "detail": (
            f"week {w.number}: no swim this week: the week's other sessions take its swim days (one session "
            f"of each kind a day, the hard-day spacing); another swim day leaves room")})
    long_day: Optional[dt.date] = None
    long_gone = False
    if cal_credit > long_credit and not long_credit and long_m > target - EPS:
        # C1: the long swim fits in what the calendar's swims leave, or there is none (calendar_volume says so)
        if target < float(sr["long_min_m"]) - EPS:
            long_gone = long_m >= float(sr["long_min_m"])
            long_m = 0.0
        else:
            long_m = math.floor(target / 100.0 + 1e-9) * 100.0
    if long_m >= float(sr["long_min_m"]) and done_long is None and not long_credit:
        long_day = free_long_day(w, ctx, hard, carried) if laid_q is None else (
            laid_long if laid_long in days else None)
        near = pe.near_calendar_long(ctx.fixed, SPORT, long_day, w, long_m) if long_day is not None else None
        if near is None and long_day is None and laid_q is None:
            # D-cal: the long swim's free days are all near another week's long calendar swim
            near = next((f for f in (pe.near_calendar_long(ctx.fixed, SPORT, d, w, long_m)
                                     for d in long_day_options(w, ctx) if d in days) if f is not None), None)
            if near is not None and free_long_day(w, ctx, hard, carried, near_ok=True) is None:
                near = None   # no day for it even without the calendar's long swim: long_swim_dropped says why
        if near is not None:   # said: calendar_long, not long_swim_dropped
            ctx.warnings.append(pe.calendar_near_warning(SPORT, near, w))
            long_day = None
        elif long_day is None and days:
            why = (layout_long_text(w, ctx) if laid_q is not None and laid_long is None else
                   "no open swim day for the long swim (next to another hard swim, blocked or in a B window)"
                   if pe.has_race(ctx.rules) else
                   "no open swim day for the long swim (next to another hard swim or blocked)")
            ctx.warnings.append({"id": "long_swim_dropped", "dates": [w.start.isoformat()],
                                 "detail": f"week {w.number}: {why}" + calendar_swims_text(ctx, w)})
    plan: Dict[dt.date, str] = {}
    if long_day is not None:
        plan[long_day] = "long"
        hard.add(long_day)
    lost = blocked_share(target, long_m if long_day is not None else 0.0, len(nominal), len(days))
    room = target - lost
    race_gap = int(sr["last_quality_days_before_race"])
    # live test A9: the race week's swims go on the days nearest the race (latest first), each at least the race
    # week's shorter minimum, so a 2000 m race week holds two openers, the last one or two days before the race,
    # not one swim on its Tuesday and nothing for four days
    race_week = w.kind == "race"
    session_min = float(sr["race_week_session_min_m" if race_week else "session_min_m"])
    quality = list(w.quality)
    if cal.hard:   # D-cal: each hard calendar swim takes one of the week's hard quality swims
        cal_kinds, cal_used = pe.calendar_quality_left(
            quality, cal.hard, lambda q: (q[:-len("_short")] if q.endswith("_short") else q) in QUALITY_SWIMS)
        quality = list(cal_kinds)
        if cal_used:
            ctx.warnings.append(pe.calendar_quality_warning(SPORT, cal_used))
    for c in carried:   # a rebuild in the week: a kind swum already (up to today) is not planned again
        done = next((q for q in quality if c.role in (q, q[:-len("_short")] if q.endswith("_short") else q)), None)
        if (done is None and c.sport == SPORT and c.role == "threshold" and "intervals" in quality
                and "threshold" not in quality):
            done = "intervals"   # N6: the week's interval turn, swum as the threshold set its dose cap held
        if done is not None:
            quality.remove(done)
    if laid_q is not None:   # the layout's hard swims: the first of the week's hard kinds, as many as it has days
        slots = len(laid_q)
        kept: List[str] = []
        for q in quality:
            if (q[:-len("_short")] if q.endswith("_short") else q) in QUALITY_SWIMS:
                if slots <= 0:
                    continue
                slots -= 1
            kept.append(q)
        quality = kept
    for q in quality:
        role = q[:-len("_short")] if q.endswith("_short") else q
        is_hard = role in QUALITY_SWIMS
        pool = days if laid_q is None or not is_hard else [d for d in laid_q if d in days]
        if laid_q is not None and not is_hard:
            pool = [d for d in days if d not in laid_q]
        day = next((d for d in (pool[::-1] if race_week else pool) if d not in plan and not _window(ctx, d)
                    and (not is_hard or (pe._adjacent_ok(d, hard) and d not in hard
                                         and (ctx.inputs.race_date - d).days >= race_gap))), None)
        if day is None:
            ctx.warnings.append({"id": "swim_quality_dropped", "dates": [w.start.isoformat()],
                                 "detail": f"week {w.number}: no open swim day for the {role} swim (next to a hard "
                                           + ("swim, blocked, in a B window or too close to the race)"
                                              if pe.has_race(ctx.rules) else "swim or blocked)")
                                           + calendar_swims_text(ctx, w)})
            continue
        plan[day] = q
        if is_hard:
            hard.add(day)
    rest = [d for d in days if d not in plan][::-1 if race_week else 1]
    others = room - (long_m if long_day is not None else 0.0)
    keep = sorted(plan.items())
    n_max = max(0, int(others // session_min))
    # rule 2 (1.2.0 app test): a leftover under the shortest swim, with a swim day still free, is no shortfall
    slack = others if n_max == 0 and 0 < others and rest else 0.0
    extra = [k for k in keep if k[1] != "long"]
    while len(extra) > n_max and extra:   # too small a week for every quality swim: the last ones go
        drop = extra.pop()
        del plan[drop[0]]
        hard.discard(drop[0])
        dropped = drop[1][:-len("_short")] if drop[1].endswith("_short") else drop[1]
        if dropped in QUALITY_SWIMS:   # release review F1: said, not a week without a quality swim and no word
            ctx.warnings.append({"id": "swim_quality_dropped", "dates": [w.start.isoformat()], "detail": (
                f"week {w.number}: too small a week for the {dropped} swim beside the long swim (every swim at "
                f"least {int(float(sr['session_min_m']))} m)")})
    n_easy = max(0, min(len(rest), n_max - len(extra)))
    for d in rest[:n_easy]:
        plan[d] = "easy"
    share = window_shares(plan, ctx)
    size = _window_sizes(share, others, session_min)
    each = max(size.values(), default=0.0)   # a full day's swim: the quality swims' (never on a window day)
    # Few swim days: no swim longer than the plan's long swim may be (easy_cap_m) nor, in a week with a long swim,
    # than that long swim (week_cap_m, rule 1 of the swims: the long swim caps every swim of its week); the rest is
    # not placed (reported by volume_capped, never moved to another day), and the quality swims' dose caps are
    # shares of the metres the week can hold instead of its target. What only the week's long
    # swim holds back (`withheld`) counts as placed for the chain, as a blocked day's share does: the long swim's
    # step limits the other swims, not the weeks after (else a week of two swim days shrank every week after it).
    wide = easy_cap_m(ctx, longest)
    # rule 1 in a week with no long swim (a deload, a taper week, a week whose long swim found no day; not the race
    # week's openers): the last long swim, at this week's share of that week's target
    # D-cal: a week whose long swim is the calendar's keeps rule 1 at its long-swim target (else its other swims
    # took the long swim's metres and one easy swim could pass the daily report's long-swim time: cross_engine)
    last = (None if long_day is not None or long_credit or done_long is not None or race_week
            else last_long_m(w, ctx))
    top = (week_cap_m(ctx, long_m, longest) if long_day is not None or long_credit
           else week_cap_m(ctx, done_long, longest) if done_long is not None
           else week_cap_m(ctx, last, longest) if last is not None else wide)
    dose_of = float(sw.target)
    capped = each > top + EPS
    withheld = 0.0
    windowed: List[str] = []   # the window days' swims held to their share of the capped full day's
    spill = 0.0   # the metres the cap holds back (said by volume_capped)
    free_left = False   # a swim day of the week left free
    if capped:   # a window day's swim keeps its share of the capped full day's (never under the shortest swim)
        held = {d: min(m, max(top * share[d], min(session_min, m))) for d, m in size.items()}
        withheld = math.fsum(max(0.0, min(m, wide) - held[d]) for d, m in size.items())
        windowed = [d.isoformat() for d in sorted(held) if held[d] < min(size[d], top) - EPS]
        # rule 1 of the swims (owner decision for 1.2.0): the metres the week's long swim holds back would go to
        # another easy swim on a free swim day. The split above already gives a swim to every free swim day the
        # week's metres allow at session_min each (n_max), so a week that leaves a swim day free holds back less
        # than one more swim (every held swim is at least session_min, top at least long_min_m): those metres
        # are not placed, and volume_capped says so with their numbers, as when no swim day is free
        spill = math.fsum(m - held[d] for d, m in size.items())
        free_left = any(x not in plan for x in days)
        if free_left:
            # 1.2.2 review: those metres are a leftover under the shortest swim with a swim day still free, so
            # no shortfall for the chain either (rule 2, as `slack` above when no swim fits beside the long
            # one). They were: a swimmer of 2000-2299 m a week (under two swims of session_min) was planned
            # one swim cut at the cap (1500 m), the next week grew from that cut swim, never reached two
            # swims, and the whole block stayed at one 1500 m swim a week
            slack += max(0.0, spill - withheld)
        # the dose caps are shares of the metres the week's swims hold under the few-swim-days cap (easy_cap_m),
        # before rule 1's hold (what the long swim holds back still counts as placed for the chain), but never so
        # large that the week's quality work at its caps leaves under easy_share_min of the metres it swims easy
        # (_keep_easy_share would then take a quality swim out; a yard pool's swims round down to whole 100 yd).
        # Verifier of final6: a share of the held metres
        # alone (two swims of at most a 1600 m long swim, 18% of 3200 m = 576 m) took the smallest threshold set
        # (6 x 100) and interval set (8 x 50) out of every two-swim week, so a triathlon block lost its quality
        # swims to technique swims
        setup = setup_of_ctx(ctx)   # the metres the swims will hold, rounded down to whole 100 pool units
        swum = math.fsum(_m(_units(x, setup), setup) for x in
                         ([long_m] if long_day is not None else []) + list(held.values()))
        kinds = {q[:-len("_short")] if q.endswith("_short") else q for q in plan.values()} & set(QUALITY_SWIMS)
        caps_q = dict(sr["dose_caps"])
        if "threshold" not in kinds:   # N6: an interval set the cap cannot hold is swum as the threshold set
            caps_q["intervals"] = max(float(caps_q.get("intervals", 0.0)), float(caps_q.get("threshold", 0.0)))
        share_q = math.fsum(float(caps_q.get(k, 0.0)) for k in kinds)
        room = swum * (1.0 - float(sr["easy_share_min"])) / share_q if share_q > 0.0 else math.inf
        before = (long_m if long_day is not None else 0.0) + math.fsum(min(m, wide) for m in size.values())
        dose_of = min(dose_of, max(swum, min(before, room)))
        each, size = top, held
    placed_long = done_long or 0.0
    for d in sorted(plan):
        q = plan[d]
        role = q[:-len("_short")] if q.endswith("_short") else q
        if role == "long":
            s = build_session(d, "long", long_m, ctx)
        else:
            s = build_session(d, role, size[d], ctx, cap_m=dose_of * float(sr["dose_caps"].get(role, 0.0)),
                              short=q.endswith("_short"), small=race_week)
            if s is None and q == "intervals" and "threshold" not in plan.values():
                # N6: a build or peak week whose interval set its dose cap cannot hold (10%) swims the threshold set
                # (18%) instead of a technique swim, as before the quality swim took the two kinds in turn
                s = build_session(d, "threshold", size[d], ctx, cap_m=dose_of * float(sr["dose_caps"]["threshold"]))
            if s is None and role in QUALITY_SWIMS:   # too small for the set: technique, else easy
                hard.discard(d)
                s = (build_session(d, "technique", size[d], ctx)
                     or build_session(d, "easy", size[d], ctx, small=race_week))
                ctx.warnings.append({"id": "swim_quality_downgraded", "dates": [d.isoformat()], "detail": (
                    f"week {w.number}: the week is too small for the smallest {role} set (its dose cap "
                    f"{int(float(sr['dose_caps'][role]) * 100)}% of {int(dose_of)} m, or the swim's "
                    f"{int(size[d])} m): " + (f"{pe.a_an(s.role)} swim instead"
                                              if s is not None else "no swim"))})
            elif s is None:
                s = build_session(d, "easy", size[d], ctx, small=race_week)
        if s is None:
            continue
        if s.role == "long":
            placed_long = float(s.distance)
        w.sessions.append(s)
    _keep_easy_share(w, ctx, hard, each, carried)
    w.sessions.sort(key=lambda s: (s.date, s.key))
    got = math.fsum(float(s.distance) for s in w.sessions if s.counts and s.sport == SPORT) + lost + cal_credit
    n_got = sum(1 for s in w.sessions if s.counts and s.sport == SPORT)
    held_by_long = long_day is not None or done_long is not None or last is not None or bool(long_credit)
    # short of the target beyond the rounding, or (rule 1) metres the week's long swim holds back that no free
    # swim day took, a 100 m step or more: said with their numbers even within the rounding slack
    if capped and (got < float(sw.target) - 100.0 * max(1, n_got) or (held_by_long and spill >= 100.0 - EPS)):
        why = ("the week's long swim is its longest swim" if long_day is not None or done_long is not None else
               # C14 (1.2.2): "the week has no long swim: the last one, at this week's share of its week, is its
               # longest swim" could not be read
               "the week has no long swim of its own, so its swims stop at the last long swim before it, scaled "
               "to this week's metres"
               if last is not None else "the long-swim cap or the longest recent swim")
        # app test 6a: the numbers of the swims as built. A yard pool builds whole yard sets, so a 1600 m cap
        # swims 1554 m (1700 yd): G12 said "no swim is longer than 1600 m" and "the other 200 m are not placed"
        # (the cap's arithmetic) beside 1554 m swims and 337 m not placed
        top_built = max((float(s.distance) for s in w.sessions if s.counts and s.sport == SPORT), default=top)
        unplaced = float(sw.target) - got
        rest_why = ""
        if held_by_long and spill > EPS and unplaced >= 0.5:   # rule 1: the metres no swim took, with their numbers
            # verifier of final6 (F5): a swim day the athlete gave that the week's other sessions, a calendar swim
            # or a B race took is named, not "no free swim day" as if they had given none
            i = ctx.inputs
            gone = [d.isoformat() for d in w.days() if d.weekday() in i.swim_days and d.weekday() not in i.rest_days
                    and d not in i.blocked_dates and (ctx.opens_after or ctx.snapshot.today) < d < i.race_date
                    and d not in days and d not in used]
            rest_why = (f"; the other {int(round(unplaced))} m are not placed: " +
                        (f"under the shortest swim ({int(session_min)} m)" if free_left else
                         "no other swim day is open for another easy swim (the week's other sessions"
                         + (", a calendar swim or a B race take " if pe.has_race(ctx.rules) else
                            " or a calendar swim take ") + f"{', '.join(gone)})" if gone else
                         "no free swim day for another easy swim"))
        # owner's second live test F3: the metres the week swims, not with the blocked dates' share (`got`, which
        # the volume chain counts as placed, so a week said it ended at more metres than it swims); that share is
        # said on its own
        blocked = sorted(d.isoformat() for d in w.days() if d in ctx.inputs.blocked_dates and d in nominal)
        ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()],
                             "detail": f"week {w.number}: no swim is longer than {int(round(top_built))} m "
                                       f"({why}), so the week ends at {int(round(got - lost - cal_credit))} of "
                                       f"{int(round(float(sw.target)))} m ({n_got} swim{'' if n_got == 1 else 's'})"
                                       + (f"; the blocked date(s) {', '.join(blocked)} take their share "
                                          f"({int(round(lost))} m)" if lost > EPS and blocked else "")
                                       + (f"; the easy swim(s) on {', '.join(windowed)}, in a B race's window, "
                                          f"take their share of a full day's swim" if windowed else "")
                                       # D-cal: the calendar's share before the metres not placed, which are
                                       # the target less the swims and that share
                                       + (f"; the long swim on the calendar on {cal.long.date.isoformat()} "
                                          f"stands in for the week's long swim ({int(round(long_credit))} m)"
                                          if cal.long is not None and long_credit else "")
                                       + (f"; the other swims on the calendar take "
                                          f"{int(round(cal_credit - long_credit))} m" if cal_credit > long_credit
                                          else "")
                                       + rest_why})
    sw.credit = float(max(0.0, min(float(sw.target) - got - withheld, target * calendar_share(w, ctx) + slack)))
    if (ctx.layout is not None and w.kind == "normal" and not capped and nominal
            and got + withheld + sw.credit < float(sw.target) - 100.0 * max(1, n_got)):
        _say_days_taken(w, ctx, nominal)
    _check_short_week(w, ctx, (lost, [d for d in nominal if d not in days]), slack, others, (len(days), len(plan)),
                      got, cal_credit)
    if cal_credit > long_credit + EPS:
        ctx.warnings.append(pe.calendar_volume_warning(
            SPORT, cal_counted, cal_vol, float(sw.target), long_gone))
    _close_week(sw, blocked_share(target, 0.0, len(nominal), len(days)) - lost, got, withheld)
    return got + withheld + sw.credit, n_got, placed_long


def _close_week(sw: pe.SportWeek, more: float, got: float, withheld: float) -> None:
    """fill_week's last step: SportWeek.withheld, and SportWeek.credit with the blocked days counted at an even
    share of the target (`more`: that share less blocked_share's), the metres the week would have swum there,
    up to its target. The smaller share beside a long swim sizes this week's other swims only, so the weeks
    after grow as before (1.2.3: counted at the smaller share, a blocked week whose swims stayed as they were
    lowered the next ones, and a week after it lost a swim it held)."""
    sw.credit += float(max(0.0, min(more, float(sw.target) - got - withheld - sw.credit)))
    sw.withheld = float(withheld)


def last_long_m(w: pe.Week, ctx: pe.Context) -> Optional[float]:
    """Rule 1 of the swims in a week with no long swim of its own: the long swim its swims stop at, the last long
    swim before it (the latest earlier week of ctx.all_weeks, placed already) scaled by this week's share of
    that week's target (never above 1), or None when no earlier week has a long swim (a sprint's weeks, a plan
    whose first weeks are too small for one). Verifier of final6 (F1): such a week kept its swims' uncapped
    sizes, so a deload swam more than the build weeks around it, its swims longer than their long swims (a fictional
    swimmer: 3 x 1800 m beside build weeks of 3 x 1600 m)."""
    target = float(w.volumes[SPORT].target)
    for x in reversed(ctx.all_weeks):
        if x.start >= w.start:
            continue
        longs = [float(s.distance) for s in x.sessions if s.sport == SPORT and s.role == "long" and s.counts]
        if longs:
            own = x.volumes.get(SPORT)
            ref = float(own.target) if own is not None else 0.0
            return max(longs) * (min(1.0, target / ref) if ref > 0.0 else 1.0)
    return None


def window_shares(plan: Mapping[dt.date, str], ctx: pe.Context) -> Dict[dt.date, float]:
    """Each of the week's swims other than the long one (fill_week's `plan`): its share of a full day's swim. Rule
    7 per day, as the run's easy days: an easy swim on a B window day takes the day's factor (mini-taper 0.6,
    recovery 0.5), relative to the week's largest (so with every swim on a window day of one factor, each takes
    a full day's); every other swim 1 (the quality swims never go on a window day). Owner's second live test F5:
    the metres were split evenly, so the day before a B race got the week's largest easy swim, the long swim three
    days before the race)."""
    weight = {d: (ctx.window_factor(d) or 1.0) if r == "easy" else 1.0 for d, r in plan.items() if r != "long"}
    top = max(weight.values(), default=1.0)
    return {d: f / top for d, f in weight.items()}


def _window_sizes(weight: Mapping[dt.date, float], others: float, session_min: float) -> Dict[dt.date, float]:
    """The metres of each swim of `weight` (window_shares), `others` in all, by their shares, but never under the
    shortest swim (session_min: such a window day takes it, the others share the rest by their shares; fill_week
    plans no more swims than others holds at session_min each). Without window days the split is even."""
    fixed: Dict[dt.date, float] = {}
    while True:
        free = [d for d in weight if d not in fixed]
        left = others - math.fsum(fixed.values())
        total = math.fsum(weight[d] for d in free)
        out = {d: left * weight[d] / total for d in free} if total > 0 else {}
        low = [d for d in free if out[d] < session_min - EPS and weight[d] < 1.0]
        if not low:
            return {**out, **fixed}
        for d in low:
            fixed[d] = min(session_min, left / len(free))


def blocked_share(target: float, long_m: float, n_nominal: int, n_open: int) -> float:
    """The metres of a week's swim target its blocked swim days take: n_nominal swim days, n_open of them not
    blocked, each an even share. 1.2.3 app test: a long swim (long_m) on an open day that holds more than an even
    share leaves the other days less, so a blocked day's share is then of what the other swims hold (the target
    less the long swim, over the other days), as a blocked run day's share is of the easy km (plan_engine): a
    third of a 70.3 week's 4500 m took more than the other swims had beside a 2000 m long swim, and the week kept
    its long swim alone. A long swim under an even share keeps the even share (never a larger one)."""
    if not n_nominal or n_open >= n_nominal:
        return 0.0
    each = target / n_nominal
    if long_m > 0 and n_nominal > 1:
        each = min(each, max(0.0, target - long_m) / (n_nominal - 1))
    return each * (n_nominal - n_open)


def _check_short_week(w: pe.Week, ctx: pe.Context, blocked: Tuple[float, Sequence[dt.date]], slack: float,
                      others: float, counts: Tuple[int, int], got: float, cal_credit: float) -> None:
    """fill_week's last check: a normal week that swims under its target beyond the rounding says why
    (_say_short_week). 1.2.3: so does a deload that swims nothing (a blocked date's share left the deload's
    smaller target under the shortest swim, or the weeks before it swam nothing: the week had no swim and no
    warning named it). counts: the week's swim days that are not blocked and the swims laid on them; got: the
    metres counted as placed, the blocked days' share and the calendar's (cal_credit) included; blocked: that
    share (blocked_share) and the blocked days that held a swim day of the week (not a rest day)."""
    lost = blocked[0]
    target = float(w.volumes[SPORT].target)
    n_got = sum(1 for s in w.sessions if s.counts and s.sport == SPORT)
    if w.kind == "normal" and got - lost < target - 100.0 * max(1, n_got):
        _say_short_week(w, ctx, blocked, slack, counts[0], counts[1], got - lost - cal_credit)
    elif w.kind == "deload" and n_got == 0 and not w.sessions and cal_credit <= EPS:
        _say_short_week(w, ctx, blocked, slack or max(0.0, others), counts[0], counts[1], 0.0)


def _say_short_week(w: pe.Week, ctx: pe.Context, blocked: Tuple[float, Sequence[dt.date]], slack: float,
                    n_days: int, n_swims: int, swum: float) -> None:
    """volume_capped for a normal week that swims under its target with no other warning that says why (none of
    pe.HOLD_WARNINGS dated in the week). The Hypothesis properties found two (1.2.0 release review checks): a
    blocked swim day whose share left the week's other day under the shortest swim (a week of no swims), and a
    week whose one open swim day held the long swim, the rest of the target with no day. growth_cap then failed
    with no warning that said why, and the plan had no commit token."""
    days = {d.isoformat() for d in w.days()}
    if any(str(x.get("id")) in pe.HOLD_WARNINGS and days & set(x.get("dates") or []) for x in ctx.warnings):
        return
    sr = swim_rules(ctx.rules)
    target = float((w.volumes.get(SPORT) or pe.SportWeek()).target)
    why: List[str] = []
    lost = blocked[0]
    if lost > EPS:   # 1.2.3 app test: the blocked swim days, not a blocked rest day beside them
        named = sorted(d.isoformat() for d in blocked[1])
        why.append(f"the blocked date(s) {', '.join(named)} take their share ({int(round(lost))} m)")
    if slack > EPS:
        why.append(f"the {int(round(slack))} m left is under the shortest swim ({int(float(sr['session_min_m']))} m)")
    if n_days == 0 and ctx.opens_after is not None and w.start <= ctx.opens_after <= w.end:
        # verifier of final7 (V2-F1): a rebuild's current week whose swim days are all up to today
        why.append("no swim this week after today: the week's swim days are up to today")
    elif n_days == 0 and lost > EPS:
        # 1.2.3 review: with every swim day blocked this said "the week's 0 open swim day(s) each hold a swim"
        why.append("every swim day of the week is blocked")
    elif n_days and n_swims >= n_days and not slack > EPS:
        why.append(f"the week's {n_days} open swim day(s) each hold a swim already (one swim a day)")
    if target <= EPS:   # a deload of weeks that swam nothing
        ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()], "detail": (
            f"week {w.number}: no swim this week: a deload swims a share of the normal weeks before it, and they "
            f"planned no swim")})
        return
    if not why:
        why.append("its swims are at their sizes")
    ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()], "detail": (
        f"week {w.number}: swims {int(round(swum))} of {int(round(target))} m: " + "; ".join(why)
        + ", so the week ends below its target")})


def _say_days_taken(w: pe.Week, ctx: pe.Context, nominal: Sequence[dt.date]) -> None:
    """volume_capped for a normal week of a plan of several sports that ends short of its swim target because
    the week's other sessions take some of its swim days (release review F4: a 7000 m/week swimmer with two swim
    days placed one 1600 m long swim a week, the other swim day holding an easy run and the long ride; the
    growth_cap check then failed with no warning that said why, and the plan had no commit token)."""
    i = ctx.inputs
    swim_days = [d for d in w.days() if d.weekday() in i.swim_days and d.weekday() not in i.rest_days
                 and not _fixed_swim(ctx, d) and d not in i.blocked_dates and ctx.b_race_on(d) is None
                 and (ctx.opens_after or ctx.snapshot.today) < d < i.race_date]
    if len(nominal) >= len(swim_days):
        return
    taken = [d.isoformat() for d in swim_days if d not in nominal]
    ctx.warnings.append({"id": "volume_capped", "dates": [w.start.isoformat()], "detail": (
        f"week {w.number}: swims on {len(nominal)} of the week's {len(swim_days)} swim days: the week's other "
        f"sessions take {', '.join(taken)} (at most two sessions a day, one of each sport), so the week ends below "
        f"its target; another swim day leaves room")})


def calendar_share(w: pe.Week, ctx: pe.Context) -> float:
    """The share of week w's swim days the calendar takes beyond its blocked dates (1.2.0 app test, rule 2): a
    swim day of the plan (not a rest day, before the race, not a B race day) that holds a fixed swim of the
    calendar or two fixed sessions. What the week loses to them is no shortfall, as a run week's calendar items
    are not (plan_engine.calendar_week); a blocked date's share is fill_week's `lost`."""
    i = ctx.inputs
    bound = ctx.opens_after or ctx.snapshot.today
    nominal = [d for d in w.days() if d.weekday() in i.swim_days and d.weekday() not in i.rest_days
               and bound < d < i.race_date and ctx.b_race_on(d) is None]
    # C1: a fixed swim's day no longer: its metres count toward the week (pe.calendar_credit, cal_credit)
    lost = [d for d in nominal if d not in i.blocked_dates
            and not any(f.sport == SPORT and not f.own for f in ctx.fixed.get(d, ()))
            and sum(1 for f in ctx.fixed.get(d, ()) if not f.own) >= 2]
    return len(lost) / len(nominal) if nominal else 0.0


def _keep_easy_share(w: pe.Week, ctx: pe.Context, hard: Set[dt.date], each: float,
                     carried: Sequence[pe.Session]) -> None:
    """Rule 4 in a week too small for its quality swims' work (a blocked or taken day leaves a quality swim
    nearly alone, so its threshold or interval metres pass 1 - easy_share_min of the week): the week's own
    quality swims become technique swims (else easy) at their size, the last first, until the share holds
    (warning swim_quality_downgraded). The carried swims (stored, today and earlier) never change."""
    sr = swim_rules(ctx.rules)
    while not _hard_share_ok(w.sessions, ctx.rules):
        own = [s for s in w.sessions if s.sport == SPORT and s.role in QUALITY_SWIMS
               and all(s is not c for c in carried)]
        if not own:
            return
        s = own[-1]
        new = build_session(s.date, "technique", each, ctx, key=s.key) or build_session(s.date, "easy", each, ctx,
                                                                                           key=s.key)
        w.sessions = [x for x in w.sessions if x is not s] + ([new] if new is not None else [])
        hard.discard(s.date)
        ctx.warnings.append({"id": "swim_quality_downgraded", "dates": [s.date.isoformat()], "detail": (
            f"week {w.number}: its {s.role} work would be over {int(round(100 * (1 - float(sr['easy_share_min']))))}% "
            f"of the week's metres (a blocked or taken swim day): " +
            (f"{pe.a_an(new.role)} swim instead" if new is not None else "no swim"))})


def week0(ctx: pe.Context, v0: float) -> Optional[pe.Week]:
    """The rest of this week (no week 0 on a Sunday or when week 1 starts today): easy swims on its open swim days,
    each the start volume's share of one swim day (at least session_min_m), and never longer than a week's long
    swim (long_share of the start volume, at least session_min_m), as the run's week 0 keeps its easy runs under
    easy_max: with one open swim day the whole week's metres went into one easy swim the day after today, and
    its load broke the cap (rule 12) where no cut could reach it. Rule 1 of the swims too, in a plan with long
    swims: none longer than week_cap_m of the plan's first long swim may be (long_share of the start volume, at
    most long_cap_m; verifier of final6 F1: week 0 swam 2 x 2300 m before week 1's 1600 m long swim)."""
    today = ctx.snapshot.today
    if today.weekday() == 6 or pe.week1_start(today) == today:
        return None
    w = pe.Week(0, pe.monday(today), "base", "week0")
    w.volumes[SPORT] = pe.SportWeek(unit=SPEC.unit)
    days = [d for d in w.days() if swimmable(ctx, d)]
    sr = swim_rules(ctx.rules)
    per = v0 / max(1, len(set(ctx.inputs.swim_days) - set(ctx.inputs.rest_days)))
    per = min(per, max(float(sr["long_share"]) * v0, float(sr["session_min_m"])))
    if long_cap_m(ctx) >= float(sr["long_min_m"]):   # rule 1: none longer than the plan's first long swim may be
        per = min(per, week_cap_m(ctx, min(float(sr["long_share"]) * v0, long_cap_m(ctx))))
    if days and per >= float(sr["session_min_m"]):
        w.sessions = [s for s in (build_session(d, "easy", per, ctx) for d in days) if s is not None]
    w.volumes[SPORT].target = math.fsum(float(s.distance) for s in w.sessions)
    return w


# --- the load cap (rule 12) -------------------------------------------------------------------------------------

def session_load(s: pe.Session, ctx: pe.Context) -> float:
    """A planned swim's load: its estimated minutes x the swim load per minute (else the all-sport one)."""
    model = ctx.load
    if model is None or not s.counts or ctx.swim is None:
        return 0.0
    rate = model.lpm.get(SPORT, model.lpm.get("all"))
    if rate is None:
        return 0.0
    return swim_seconds(s, ctx.swim, ctx.rules) / 60.0 * rate


def load_model(snap: pe.Snapshot, ctx: pe.Context) -> pe.LoadModel:
    """plan_engine's load model with the swim's own condition: enforced while it tracks Garmin's ratio on enough
    check days and there is a swim (else all-sport) load per minute."""
    model = pe.load_model(snap, ctx)
    a = ctx.rules["acwr"]
    tol, need = float(a["track_tolerance"]), int(a["min_checks"])
    exact = []
    for g in sorted(snap.garmin_load, key=lambda x: x.date, reverse=True):
        m, garmin = pe.acwr_on(g.date, model.actual, ctx.rules), pe._ratio(g.acute, g.chronic)
        if m is not None and garmin is not None:
            exact.append(abs(m - garmin))
    close = sum(1 for gap in exact if gap <= tol + 1e-9)
    reason: Optional[str] = None
    if SPORT not in model.lpm and "all" not in model.lpm:
        reason = "no recorded activity with a Garmin training load, so planned swims have no load"
    elif len(model.checks) < need:
        reason = (f"Garmin's acute and chronic load were read on {len(model.checks)} of the check days (at least "
                  f"{need} needed), so the model could not be compared with Garmin's")
    elif close < need:
        reason = (f"the model is within {tol} of Garmin's ratio on {close} of {len(model.checks)} check days (at "
                  f"least {need} needed), so the planned ratio is only reported")
    has_rate = SPORT in model.lpm or "all" in model.lpm
    deciding = sorted(exact)[need - 1] if has_rate and len(exact) >= need else None
    return dataclasses.replace(model, enforced=reason is None, reason=reason, deciding_gap=deciding)


def _cap_days(weeks: Sequence[pe.Week], ctx: pe.Context, days: Optional[List[dt.date]] = None
              ) -> List[Tuple[dt.date, float, pe.Week]]:
    return pe.acwr_cap_days(weeks, ctx, days)


def _hard_share_ok(sessions: Sequence[pe.Session], rules: Mapping[str, Any]) -> bool:
    hard, total = week_hard_m(sessions)
    return not pe.easy_share_over(hard, total, float(swim_rules(rules)["easy_share_min"]))


def week_hard_m(sessions: Sequence[pe.Session]) -> Tuple[float, float]:
    """(metres of threshold and intervals work, all metres) of a week's swims."""
    hard = total = 0.0
    for s in sessions:
        if not s.counts or s.sport != SPORT:
            continue
        total += float(s.distance)
        for st, times in _leaves(s.steps):
            if st.kind == "interval" and st.band in QUALITY_SWIMS and st.end == "distance":
                hard += st.value * times
    return hard, total


def _leaves(steps: Sequence[pe.Step], times: int = 1) -> List[Tuple[pe.Step, int]]:
    out: List[Tuple[pe.Step, int]] = []
    for st in steps:
        if st.kind == "repeat":
            out += _leaves(st.children, times * st.times)
        else:
            out.append((st, times))
    return out


def _shorter(s: pe.Session, w: pe.Week, ctx: pe.Context, cut: float, long_ok: bool) -> Optional[pe.Session]:
    """Session s cut by about `cut` metres (an easy swim not under floor_m; a quality swim's easy part, else one rep
    fewer; the long swim, long_ok only, not under 0.6 x it as built nor a normal week's long_ref), or None."""
    sr = swim_rules(ctx.rules)
    setup = setup_of_ctx(ctx)
    if s.role in EASY_SWIMS:
        new_m = max(float(sr["floor_m"]), float(s.distance) - cut)
        new = build_session(s.date, s.role, new_m, ctx, key=s.key)
    elif s.role == "long" and long_ok:
        built = float(w.acwr_ops[s.key][1]) if s.key in w.acwr_ops else float(s.distance)
        low = max(float(ctx.rules["acwr"]["min_keep_of_target"]) * built, float(sr["long_min_m"]))
        if w.kind == "normal":
            low = max(low, float(w.volumes[SPORT].long_ref))
        # rule 1 of the swims: the long swim stays the week's longest swim (a cut of the window may leave the
        # week's other swims outside it as they were)
        low = max([low] + [float(x.distance) for x in w.sessions if x.sport == SPORT and x.counts
                           and x is not s and x.role != "long"])
        new = build_session(s.date, "long", max(low, float(s.distance) - cut), ctx, key=s.key)
    elif s.role in QUALITY_SWIMS:
        easy = [st for st in s.steps if st.kind == "interval" and st.band == "easy"]
        rep = next((st for st in s.steps if st.kind == "repeat"), None)
        if easy:
            left = max(0.0, _units(easy[0].value - cut, setup))
            steps = tuple(st for st in s.steps if st is not easy[0]) if left <= 0 else tuple(
                _st("interval", left, setup, "easy") if st is easy[0] else st for st in s.steps)
        elif rep is not None and rep.times - 1 >= int(sr[s.role]["reps"][0]):
            steps = tuple(dataclasses.replace(st, times=st.times - 1) if st is rep else st for st in s.steps)
        else:
            return None
        new = make_swim(s.date, s.role, steps, s.key)
    else:
        return None
    if new is None or new.distance >= s.distance - 1.0:
        return None
    return new


def week_cuts(weeks: Sequence[pe.Week], ctx: pe.Context, day: dt.date, owner: pe.Week,
              long_ok: bool) -> List[Tuple[pe.Week, pe.Session, Optional[pe.Session]]]:
    """The cuts of week `owner` that lower the planned ratio on `day`, best first: its swims in the 7 days ending on
    `day` (after today), never the week under 0.6 x its target nor its work above 30% of its metres; shorter swims
    first (the largest share of its length first), then dropping an easy swim (not the week's first, only while
    another easy swim stays)."""
    a = ctx.rules["acwr"]
    today = ctx.snapshot.today
    lo = day - dt.timedelta(days=int(a["acute_days"]) - 1)
    w = owner
    target = float(w.volumes[SPORT].target)
    planned = math.fsum(float(s.distance) for s in w.sessions if s.counts and s.sport == SPORT)
    room = planned - float(a["min_keep_of_target"]) * (target - w.volumes[SPORT].cal_credit)
    cut = math.floor(min(float(a["cut_step"]) * target, room) / 100.0 + 1e-9) * 100.0
    shorter: List[Tuple[Tuple[float, str], pe.Session, pe.Session]] = []
    drops: List[Tuple[Tuple[float, str], pe.Session]] = []
    swims = [s for s in w.sessions if s.counts and s.sport == SPORT]
    for s in swims:
        if not today < s.date or not lo <= s.date <= day or s.history:
            continue
        if cut >= 100.0:
            new = _shorter(s, w, ctx, cut, long_ok)
            if new is not None and s.distance - new.distance <= room + EPS:
                rest = [new if x is s else x for x in w.sessions]
                if _hard_share_ok(rest, ctx.rules) or not _hard_share_ok(w.sessions, ctx.rules):
                    shorter.append(((-(s.distance - new.distance) / s.distance, s.key), s, new))
        if s.role in EASY_SWIMS and s.distance <= room + EPS \
                and sum(1 for x in swims if x.role in EASY_SWIMS) >= 2 and s.date > min(x.date for x in swims):
            rest = [x for x in w.sessions if x is not s]
            if _hard_share_ok(rest, ctx.rules) or not _hard_share_ok(w.sessions, ctx.rules):
                drops.append(((float(s.distance), s.key), s))
    out: List[Tuple[pe.Week, pe.Session, Optional[pe.Session]]] = [(w, s, n) for _k, s, n in sorted(shorter, key=lambda x: x[0])]
    return out + [(w, s, None) for _k, s in sorted(drops, key=lambda x: x[0])]


def _owned_days(w: pe.Week, ctx: pe.Context, built: bool) -> List[dt.date]:
    days = [w.start + dt.timedelta(days=i) for i in range(13 if built else 7)]
    return [d for d, _r, owner in _cap_days(ctx.all_weeks, ctx, days) if owner is w]


def enforce(w: pe.Week, ctx: pe.Context, built: bool = False) -> None:
    """Rule 12 for week w's swims (plan_engine.enforce_acwr's loop with week_cuts)."""
    model = ctx.load
    w.acwr_held = False
    if model is None or not model.enforced or w.history:
        return
    limit = float(ctx.rules["acwr"]["max"])
    for _ in range(400):
        over = [(d, r) for d, r, owner in _cap_days(ctx.all_weeks, ctx, _owned_days(w, ctx, built))
                if r > limit + 1e-9]
        if not over:
            return
        for d, r in sorted(over, key=lambda x: (-x[1], x[0])):
            options = week_cuts(ctx.all_weeks, ctx, d, w, not built)
            if options:
                cw, s, new = options[0]
                pe._apply_cut(cw, s, new, d, r)
                break
        else:
            w.acwr_held = True
            return


def acwr_held(weeks: Sequence[pe.Week], ctx: pe.Context) -> Tuple[List[Tuple[dt.date, float, pe.Week]], List[str]]:
    """plan_engine.acwr_held with the swims' cap days and cuts."""
    return pe.acwr_held(weeks, ctx, cap_days=lambda: _cap_days(weeks, ctx),
                        cuts_left=lambda d, owner: week_cuts(weeks, ctx, d, owner, False))


def acwr_answer(weeks: Sequence[pe.Week], ctx: pe.Context) -> Dict[str, Any]:
    """The answer's "acwr" block (plan_engine.acwr_answer's shape, cuts in metres) and its warnings."""
    model = ctx.load
    a = ctx.rules["acwr"]
    rules_echo = {k: a[k] for k in sorted(a)}
    assert model is not None
    loads = pe.day_loads(weeks, ctx)
    top: Optional[Tuple[float, dt.date]] = None
    over: List[dt.date] = []
    over_r: List[Tuple[dt.date, float]] = []
    for w in weeks:
        for d in pe._report_days(w, ctx):
            r = pe.acwr_on(d, loads, ctx.rules)
            if r is None:
                continue
            if top is None or r > top[0] + 1e-12:
                top = (r, d)
            if r > float(a["max"]) + 1e-9:
                over.append(d)
                over_r.append((d, r))
    cuts = []
    for w in weeks:
        if not w.acwr_ops or w.acwr_first is None:
            continue
        taken = math.fsum(op[1] - op[2] for op in w.acwr_ops.values())
        cut = {"week": w.number, "from_m": int(round(w.acwr_from[0])), "to_m": int(round(w.acwr_from[0] - taken)),
               "date": w.acwr_first[0].isoformat(), "ratio": round(w.acwr_first[1], 2)}
        cuts.append(cut)
        parts = ", ".join(f"{op[0]} {op[3].isoformat()} " + ("dropped" if op[2] <= 0 else
                                                             f"{int(round(op[1]))} -> {int(round(op[2]))} m")
                          for _k, op in sorted(w.acwr_ops.items(), key=lambda x: (x[1][3], x[0])))
        ctx.warnings.append({"id": "acwr_cut", "dates": [w.start.isoformat()],
                             "detail": f"swim metres cut from {cut['from_m']} to {cut['to_m']} m ({parts}): the "
                                       f"planned acute:chronic ratio reached {cut['ratio']} on {cut['date']} "
                                       f"(limit {a['max']})"})
    model.cuts = cuts
    cap_top: Optional[Tuple[float, dt.date]] = None
    held: List[Tuple[dt.date, float, pe.Week]] = []
    if model.enforced:
        cap_days = _cap_days(weeks, ctx)
        for d, r, _o in cap_days:
            if cap_top is None or r > cap_top[0] + 1e-12:
                cap_top = (r, d)
        unplanned = pe.acwr_unplanned_warning(over_r, (d for d, _r, _o in cap_days), a["max"], "swim",
                                              pe.has_race(ctx.rules))
        if unplanned is not None:
            ctx.warnings.append(unplanned)
        edited = pe.acwr_edited_warning(over_r, cap_days, a["max"], ctx, "swim")
        if edited is not None:
            ctx.warnings.append(edited)
        held, _bad = acwr_held(weeks, ctx)
        for w in weeks:
            days = [(d, r) for d, r, owner in held if owner is w]
            if days:
                ctx.warnings.append({"id": "acwr_floor", "dates": [d.isoformat() for d, _r in days],
                                     "detail": f"the planned acute:chronic ratio stays above {a['max']} (up to "
                                               f"{round(max(r for _d, r in days), 2)}) with nothing of week "
                                               f"{w.number} left to cut for it (easy swims at "
                                               f"{int(swim_rules(ctx.rules)['floor_m'])} m, quality swims at their "
                                               f"fewest reps, the long swim not under the last normal week's, one "
                                               f"easy swim and the week's first swim kept, the week not under "
                                               f"{a['min_keep_of_target']} x its target)"
                                               + pe.acwr_calendar_clause(
                                                   (f for fs in ctx.fixed.values() for f in fs),
                                                   (d for d, _r in days), int(a["acute_days"]))})
    else:
        ctx.warnings.append({"id": "acwr_not_enforced", "dates": [], "detail": str(model.reason)})
    # review R2 (1.2.2): acwr_marginal, as a run or bike plan says it (a swim plan never did)
    gap = model.deciding_gap
    if gap is not None and abs(gap - float(a["track_tolerance"])) <= float(a["marginal_band"]) + 1e-9:
        ctx.warnings.append({"id": "acwr_marginal", "dates": [],
                             "detail": f"the cap is {'enforced' if model.enforced else 'not enforced'} by a small "
                                       f"margin: the deciding check's gap between the model's and Garmin's ratio is "
                                       f"{round(gap, 3)} against the {a['track_tolerance']} tolerance"})
    if not model.enforced and over:
        ctx.warnings.append({"id": "acwr_high", "dates": [d.isoformat() for d in over],
                             "detail": f"the planned acute:chronic ratio passes {a['max']} on {len(over)} "
                                       f"days (up to {round(top[0], 2) if top else None}); not enforced"})
    b_loads = []
    rate = model.lpm.get("all")
    for bw in ctx.windows:
        mins = pe.b_race_minutes(bw.race, model, ctx.rules)
        b_loads.append({"date": bw.race.date.isoformat(), "kind": bw.race.kind, "minutes": int(round(mins)),
                        "load": int(round(mins * rate)) if rate is not None else None})
    return {"enforced": model.enforced, "reason": model.reason, "rules": rules_echo,
            "load_per_min": {k: round(v, 3) for k, v in model.lpm.items()},
            "checks": model.checks, "b_races": b_loads, "cuts": cuts,
            "planned_max": {"ratio": round(top[0], 2), "date": top[1].isoformat()} if top else None,
            "days_over": len(over),
            "cap_max": {"ratio": round(cap_top[0], 2), "date": cap_top[1].isoformat()} if cap_top else None,
            "held": [{"date": d.isoformat(), "ratio": round(r, 2)} for d, r, _o in held]}


# --- the plan ---------------------------------------------------------------------------------------------------

@dataclasses.dataclass
class _Start:
    v0: float          # the volume the weeks grow from (start_v0_m for a new swimmer)
    v0_raw: float      # the recorded start (mean of the last weeks)
    longest: float
    biggest: float
    ceiling: float
    new: bool


def _start(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any],
           basis: Optional[Mapping[str, Any]]) -> _Start:
    sr = swim_rules(rules)
    week_m, longest, _n = swim_history(snap, rules)
    recent = week_m[-int(sr["v0_weeks"]):]
    v0_raw = math.fsum(recent) / len(recent) if recent else 0.0
    biggest = max(week_m, default=0.0)
    if isinstance(basis, Mapping) and basis.get("sport") == SPORT and pe._number(basis.get("v0_m")) is not None:
        # fuzz cluster R2: a stored 0.0 (no swims recorded) is a start, not a missing one (`or` made it v0_m, the
        # new-sport start, and the rebuild lost sport_new and grew 10% a week instead of the new-sport step)
        raw = pe._number(basis.get("v0_raw_m"))
        v0_raw = float(basis["v0_m"]) if raw is None else raw
        longest = float(pe._number(basis.get("longest_m")) or 0.0)
        biggest = float(pe._number(basis.get("biggest_m")) or 0.0)
    new = v0_raw < float(sr["min_v0_m"])
    v0 = float(sr["start_v0_m"]) if new else v0_raw
    pc = sr["peak_ceiling"]
    ceiling = max(float(pc["of_max_week"]) * biggest, v0 + float(pc["over_v0_m"]))
    ceiling = max(v0, min(ceiling, ceiling_cap_m(inputs, rules)))
    if isinstance(basis, Mapping) and basis.get("sport") == SPORT and pe._number(basis.get("ceiling_m")):
        ceiling = float(basis["ceiling_m"])
    return _Start(v0, v0_raw, longest, biggest, float(pe._floor_m(ceiling)), new)


def ceiling_cap_m(inputs: pe.PlanInputs, rules: Mapping[str, Any]) -> float:
    """The most swimming a week whatever the history: peak_ceiling of_race x the race (a supporting swim: the
    1500 m it is sized for, so 6000 m); a fitness plan (1.2.2, owner's decision 5), which has no race: its own
    weekly limit (plan_fitness FITNESS_RULES swim_week_max_m, handed over in rules "fitness")."""
    fit = rules.get("fitness")
    if isinstance(fit, Mapping) and fit.get("swim_week_max_m"):
        return float(fit["swim_week_max_m"])
    return float(swim_rules(rules)["peak_ceiling"]["of_race"]) * float(inputs.race_m)


def setup_of(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any], warnings: List[Dict[str, Any]],
             missing: List[str], assumptions: List[Dict[str, Any]]) -> SwimSetup:
    pool = inputs.pool_length_m or common_pool(snap.swims, rules) or 25.0
    if inputs.pool_length_m is None:
        assumptions.append({"id": "pool_length", "detail": (
            f"training pool {pool:g} m, the most common pool of the recent swims" if common_pool(snap.swims, rules)
            else "training pool 25 m (no pool length in the recent swims)")})
    threshold: Optional[float] = None
    source: Optional[str] = None
    if inputs.swim_threshold_s is not None:
        threshold, source = 100.0 / float(inputs.swim_threshold_s), "input"
    else:
        pace, used = estimate_threshold(snap.swims, snap.today, rules)
        if pace is not None:
            threshold, source = 100.0 / pace, "estimate"
            e = swim_rules(rules)["estimate"]
            assumptions.append({"id": "swim_threshold_estimated", "detail": (
                f"threshold pace {pace_text(threshold)}/100 m estimated from {used} pool swims of "
                f"{int(e['min_m'])} m or more in the last {e['weeks']} weeks (the median of the {e['fastest']} "
                f"fastest paces x {e['factor']}); give swim_threshold to override it")})
        else:
            missing.append("swim_threshold")
    mean = mean_speed(snap)
    if threshold is None and mean is None:   # 1.2.0 app test: a fallback speed is named in the assumptions
        assumptions.append({"id": "swim_speed_assumed", "detail": (
            f"swim minutes (and their load) at {pace_text(float(swim_rules(rules)['fallback_speed_mps']))}/100 m, an "
            f"assumed pace: no swim threshold and no recorded swim with a time; give swim_threshold to set it")})
    goal = float(inputs.race_m) / inputs.goal_time_s if inputs.goal_time_s else None
    corrected = corrected_goal_s(inputs, threshold, rules)
    if goal is not None and corrected is not None:
        # owner's second live test F7: a goal the threshold check rejects raced its race step at that goal (a
        # fictional 1500 m in 0:24:00 on a 2:00/100 m threshold at 1:36/100 m, 25% over the threshold); it now
        # races at the corrected goal feasibility answers, as a run goal out of reach does (live test A6)
        warnings.append({"id": "goal_beyond_feasible", "dates": [], "detail": (
            f"goal pace {pace_text(goal)}/100 m is out of reach (faster than the goal check accepts, "
            f"{goal_limit(float(inputs.race_m), rules):g} x the threshold speed): the race step uses the corrected "
            f"goal {pe.hms(corrected)} ({pace_text(float(inputs.race_m) / corrected)}/100 m)")})
        goal = float(inputs.race_m) / corrected
    return SwimSetup(float(pool), threshold, source, mean, goal)


def goal_limit(race_m: float, rules: Mapping[str, Any]) -> float:
    """The fastest goal speed goal_vs_threshold accepts, as a share of the threshold speed (by the race's length)."""
    table = swim_rules(rules)["feasibility"]["max_goal_of_threshold"]
    return next(float(v) for at, v in table if race_m <= float(at) + 1e-6)


def corrected_goal_s(inputs: pe.PlanInputs, threshold_mps: Optional[float], rules: Mapping[str, Any]) -> Optional[int]:
    """The corrected goal (s) for a goal goal_vs_threshold rejects: the race at the fastest speed it accepts, up to
    the whole minute (1.2.0 live test A11); None for a goal it accepts, no goal or no threshold."""
    if not inputs.goal_time_s or not threshold_mps:
        return None
    race = float(inputs.race_m)
    limit = goal_limit(race, rules)
    if round((race / inputs.goal_time_s) / threshold_mps, 3) <= limit:
        return None
    return int(math.ceil(race / (limit * threshold_mps) / 60.0) * 60)


def long_limit(ctx: pe.Context, start: _Start) -> Callable[[pe.Week, float, float], float]:
    sr = swim_rules(ctx.rules)
    cap = long_cap_m(ctx)

    def limit(w: pe.Week, target: float, step_ref: float) -> float:
        ref = max(step_ref, float(sr["long_min_m"]) - float(sr["long_step_m"]))
        return min(max(float(sr["long_share"]) * target, start.longest), ref + float(sr["long_step_m"]), cap)
    return limit


def long_held(ctx: pe.Context, start: _Start, weeks: Sequence[pe.Week]) -> Optional[Dict[str, Any]]:
    """The swims' long_held (pe.long_held, D-long): the long swim's cap and the longest recent swim."""
    cap = long_cap_m(ctx)
    limits: List[Tuple[Optional[float], str]] = [(cap, f"the long swim's cap ({int(round(cap))} m: {long_cap_terms(ctx)})"),
        (float(start.longest), f"your longest swim of the last 8 weeks ({int(round(start.longest))} m): a long "
                               f"swim is never shorter than it while the week allows it")]
    return pe.long_held([w for w in weeks if not w.history], SPORT, "swim metres", lambda v: f"{int(round(v))} m",
                        lambda x: float(x.distance), lambda w: float(w.volumes[SPORT].target), limits,
                        int(pe.RULES["long_held_weeks"]), 100.0)


def supporting(ctx: pe.Context) -> bool:
    """The swims of a run or bike race's plan (plan_sports holds swim): no swim race of their own."""
    main = getattr(ctx.layout, "inputs", None)
    # 1.2.2: every swim of a fitness plan (no race at all), a plan of swims alone too
    return main is not None and (main.sport not in (SPORT, "tri") or main.goal != "race")


def support_long_cap_m(rules: Mapping[str, Any], longest: float, max_long_swim_m: float) -> float:
    """L2 (1.2.0 decision, best practice): a supporting swim's long-swim cap comes from the athlete's history, not
    a fixed race: 1.1 x the longest swim of the last 8 weeks, at most 4200 m, never under the 1500 m long-swim
    minimum (a swimmer with no long swim recently still gets one of 1500 m), then at most max_long_swim_m. It
    replaces the 1500 m "race" (MULTI_RULES support_swim_m) that capped every supporting long swim at 1650 m, so
    a swimmer of 2000 m swims planned 1600 m long swims; the weekly ceiling still uses that 1500 m."""
    sr = swim_rules(rules)
    cap = max(float(sr["long_min_m"]), min(float(sr["long_of_race"]) * float(longest), float(sr["long_max_m"])))
    return min(cap, float(max_long_swim_m))


def long_cap_m(ctx: pe.Context) -> float:
    sr = swim_rules(ctx.rules)
    if supporting(ctx):
        return support_long_cap_m(ctx.rules, float(ctx.longest), float(ctx.inputs.max_long_swim_m))
    return min(float(ctx.inputs.race_m) * float(sr["long_of_race"]), float(sr["long_max_m"]),
               float(ctx.inputs.max_long_swim_m))


def long_cap_terms(ctx: pe.Context) -> str:
    """The terms of long_cap_m, for the warnings that name the cap."""
    if supporting(ctx):
        return (f"1.1 x your longest swim of the last 8 weeks ({int(round(float(ctx.longest)))} m), at least 1500 m, "
                f"at most 4200 m and max_long_swim_m")
    return "1.1 x the race, at most 4200 m and max_long_swim_m"


def easy_cap_m(ctx: pe.Context, longest: float = 0.0) -> float:
    """The longest easy, technique or quality swim of a planned week, as the run's easy runs stop at easy_max: the
    long-swim cap (long_cap_m) or the longest recent swim (`longest`, the basis's longest_m), whichever is longer,
    and at least long_min_m. Without it a week with few swim days put its metres into one easy swim longer than
    any recent swim and up to three times the long swim (review 1.2.0 F2)."""
    return max(long_cap_m(ctx), float(longest), float(swim_rules(ctx.rules)["long_min_m"]))


def week_cap_m(ctx: pe.Context, long_m: float, longest: float = 0.0) -> float:
    """The longest easy, technique or quality swim of a week whose long swim's target is `long_m`: easy_cap_m, but
    no longer than the week's long swim (at least long_min_m), so the long swim is the week's longest swim and its
    steps (long_step_m a week) hold for every swim (review 1.2.0 MS-5: a novice full-distance triathlete got a
    4100 m threshold swim beside a 2800 m long swim). Owner decision for 1.2.0 (rule 1 of the swims): a strong
    swimmer whose recent swims were longer no longer keeps swims longer than the long swim (a fictional 1.5 km
    plan: 2400 m technique and threshold swims beside a 1600 m long swim); fill_week reports what that holds
    back (volume_capped), it does not move it."""
    floor = max(float(long_m), float(swim_rules(ctx.rules)["long_min_m"]))
    return min(easy_cap_m(ctx, longest), floor)


def _history_weeks(history: Optional[Mapping[str, Any]], today: dt.date
                   ) -> Tuple[Dict[dt.date, pe.Week], List[pe.Session], Optional[Mapping[str, Any]]]:
    """A rebuilt plan's stored weeks that ended by today (start -> history Week), its sessions of today's week up to
    today, and its stored basis."""
    if not isinstance(history, Mapping):
        return {}, [], None
    basis = history.get("basis")
    basis_weeks = basis.get("weeks") if isinstance(basis, Mapping) else None
    past: Dict[dt.date, pe.Week] = {}
    carried: List[pe.Session] = []
    for raw in history.get("weeks") or []:
        w = pe.history_week(raw, None)
        if w is None:
            continue
        w.sessions = [stored_swim(x) for x in w.sessions]
        own = basis_weeks.get(w.start.isoformat()) if isinstance(basis_weeks, Mapping) else None
        sw = pe.SportWeek(unit=SPEC.unit)
        sports = raw.get("sports") if isinstance(raw, Mapping) else None
        mine = sports.get(SPORT) if isinstance(sports, Mapping) else None
        if isinstance(mine, Mapping):
            sw.target = float(pe._number(mine.get("target")) or 0.0)
        if isinstance(own, Mapping):
            sw.base = float(pe._number(own.get("base_m")) or 0.0)
        w.volumes[SPORT] = sw
        if w.end <= today:
            past[w.start] = w
        else:
            carried += [s for s in w.sessions if s.date <= today]
    return past, carried, basis if isinstance(basis, Mapping) else None


def stored_swim(s: pe.Session) -> pe.Session:
    """A stored quality swim (pe.history_session) with its steps' bands as planned. The stored JSON gives a pace
    target only to the work (step_json: an easy step has neither speed_mps nor target), and history_session bands
    an untargeted interval step by the session's role, so a stored intervals swim's 600 m easy part read as
    intervals work: a rebuild after it doubled the week's hard metres and failed easy_share (review 1.2.0
    TOOLS-3). An interval step with no speed_mps and no target is easy again; any other swim is unchanged."""
    raw = s.raw.get("steps") if isinstance(s.raw, Mapping) else None
    if s.sport != SPORT or s.role not in QUALITY_SWIMS or not isinstance(raw, list):
        return s
    steps = _rebanded(s.steps, raw)
    return dataclasses.replace(s, steps=steps) if steps is not None else s


def _rebanded(steps: Sequence[pe.Step], raw: Sequence[Any]) -> Optional[Tuple[pe.Step, ...]]:
    """`steps` (read from `raw` by pe.history_session) with an untargeted interval step easy; None when the two
    do not line up (then nothing changes)."""
    entries = [r for r in raw if isinstance(r, Mapping)]
    if len(entries) != len(steps):
        return None
    out: List[pe.Step] = []
    for st, r in zip(steps, entries):
        if st.kind == "repeat":
            inner = r.get("steps")
            kids = _rebanded(st.children, inner if isinstance(inner, list) else [])
            if kids is None:
                return None
            out.append(dataclasses.replace(st, children=kids))
        elif st.kind == "interval" and st.band in QUALITY_SWIMS and "speed_mps" not in r and "target" not in r:
            out.append(dataclasses.replace(st, band="easy"))
        else:
            out.append(st)
    return tuple(out)


def build(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
          what_if_runs: bool = True, born: Optional[dt.date] = None,
          history: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The swim plan for `inputs` on `snap` (plan_engine.build_plan's answer shape). born and history as there: a
    rebuilt plan keeps its week grid, its stored weeks that ended by today and today's swims up to today, and its
    volume chain goes on from its stored start (basis)."""
    check_inputs(inputs, rules)
    parts = swim_weeks(inputs, snap, rules, born=born, history=history)
    del what_if_runs
    swim_placed = pe.placed_of(SPORT, lambda s: float(s.distance))
    before = {w.start: swim_placed(w) for w in parts.weeks} if inputs.overrides else {}
    applied, refused = (pso.apply(parts.weeks, parts.ctx, swim_ops(parts.ctx, parts.start)) if inputs.overrides
                        else ([], []))
    pe.volume_after_passes(parts.ctx.warnings, parts.weeks, SPORT, swim_placed, before, lambda w: (
        f"{int(round(swim_placed(w)))} of {int(round(float((w.volumes.get(SPORT) or pe.SportWeek()).target)))} m"), 0.5)
    return answer(inputs, snap, rules, parts.ctx, parts.weeks, parts.start, parts.setup, parts.assumptions, refused,
                  applied)


@dataclasses.dataclass
class SwimParts:
    """The swim planner's result (swim_weeks): its context, every week placed and capped, its start, pool and
    threshold setup and assumptions."""
    ctx: pe.Context
    weeks: List[pe.Week]
    start: "_Start"
    setup: SwimSetup
    assumptions: List[Dict[str, Any]]


def swim_weeks(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
               born: Optional[dt.date] = None, history: Optional[Mapping[str, Any]] = None,
               layout: Optional[Any] = None) -> SwimParts:
    """The swim planner: a swim plan's weeks, or the swims of a multisport plan (layout: plan_multi's week
    layout; its ceiling cap and the combined load cap then apply instead of the swim's own)."""
    sr = swim_rules(rules)
    today = snap.today
    warnings: List[Dict[str, Any]] = []
    missing: List[str] = []
    assumptions: List[Dict[str, Any]] = []
    past, carried, basis = _history_weeks(history, today)
    start = _start(inputs, snap, rules, basis)
    note: Optional[str] = None   # 1.2.0 app test: what holds a ceiling a triathlon's peak split lowered
    if layout is not None and layout.ceiling_cap(SPORT) is not None:
        if float(layout.ceiling_cap(SPORT)) < start.ceiling:
            note = layout.ceiling_notes.get(SPORT)
        start.ceiling = float(pe._floor_m(max(start.v0, min(start.ceiling, float(layout.ceiling_cap(SPORT))))))
    setup = setup_of(inputs, snap, rules, warnings, missing, assumptions)
    fixed: Dict[dt.date, List[pe.FixedSession]] = {}
    for f in snap.fixed:
        fixed.setdefault(f.date, []).append(f)
    ctx = pe.Context(inputs, snap, rules, pe.Paces(None, None, rules), pe.Meters(start.v0), pe.Meters(start.longest),
                     [], fixed, warnings, missing)
    ctx.swim = setup
    ctx.layout = layout
    if start.new:
        warnings.append({"id": "sport_new", "dates": [], "detail": (
            f"under {int(sr['min_v0_m'])} m of swimming a week recently ({int(round(start.v0_raw))} m): the plan "
            f"starts at {int(sr['start_v0_m'])} m and grows by {int(sr['new_step_m'])} m a normal week")})
    if inputs.long_swim_day not in set(inputs.swim_days) - set(inputs.rest_days):
        if inputs.long_swim_day_given:   # verifier of final6 (F6): a given Sunday too, not only another day
            warnings.append({"id": "long_swim_day_not_a_swim_day", "dates": [], "detail": (
                f"the long-swim day ({pe.WEEKDAYS[inputs.long_swim_day]}) is not a swim day: the long swims go on "
                f"the nearest swim day")})
        else:   # owner's second live test N8: a warning about a day the athlete never gave read as their mistake
            assumptions.append({"id": "long_swim_day", "detail": (
                "no long_swim_day given, and the default (sun) is not one of the swim days: the long swims go on "
                "another swim day")})
    first = pe.week1_start(min(born, today)) if born is not None else None
    anchored = first is not None and first <= pe.monday(today)
    ctx.born = min(born, today) if born is not None else today
    # a rebuild keeps the stored plan's B races up to today (plan_preview takes only later ones), as a run plan's
    weeks, windows, sk_warn = pe.skeleton(pe.with_history_b_races(inputs, history, today), today, rules,
                                          first=first if anchored else None)
    ctx.windows = windows
    warnings.extend(sk_warn)
    quality_kinds(weeks, ctx)
    if anchored:
        ctx.opens_after = today
    for i, w in enumerate(weeks):
        if w.start in past:
            old = past[w.start]
            weeks[i] = old
            old.number, old.phase, old.kind = w.number, w.phase, w.kind
        elif w.end <= today:
            w.history = True
    if anchored:   # plan_review's accepted swim caps (place() cuts a rebuilt week to its cap)
        caps = pso.review_caps(history, SPORT)
        for w in weeks:
            if w.start in caps:
                own = w.volumes.setdefault(SPORT, pe.SportWeek(unit=SPEC.unit))
                own.review_cap, own.review_from = caps[w.start]
    w0 = None if anchored else week0(ctx, start.v0)
    all_weeks = ([w0] if w0 is not None else []) + weeks
    ctx.all_weeks = all_weeks
    ctx.load = load_model(snap, ctx)
    if layout is not None:
        ctx.load.enforced = False
    if SPORT not in ctx.load.lpm and "all" in ctx.load.lpm:
        warnings.append({"id": "load_rate_fallback", "dates": [], "detail": (
            "no recorded swim with a Garmin training load: planned swims count at the all-sport load per minute")})
    hard: Set[dt.date] = {s.date for w in weeks if w.history for s in w.sessions if s.hard_or_long}
    hard |= {s.date for s in carried if s.hard_or_long}
    hard |= {d for d in fixed if fixed_hard_swim(ctx, d)} | {inputs.race_date}
    if w0 is not None:
        enforce(w0, ctx)

    def place(w: pe.Week) -> Tuple[float, int, float]:
        if w.history:
            got = math.fsum(float(s.distance) for s in w.sessions if s.counts and s.sport == SPORT)
            longs = [float(s.distance) for s in w.sessions if s.role == "long" and s.sport == SPORT]
            return got, len(w.sessions), max(longs, default=0.0)
        mine = [s for s in carried if w.start <= s.date <= w.end]
        got, n_got, _long = fill_week(w, ctx, hard, mine, start.longest)
        if w.volumes[SPORT].review_cap is not None:   # plan_review's cap: the weeks after grow from the week as cut
            got = max(0.0, got - w.volumes[SPORT].credit - pso.apply_review_cap(w, ctx, swim_ops(ctx, start)))
            w.volumes[SPORT].credit = 0.0   # the cap is the week's size, not a shortfall rule 2 forgives
        enforce(w, ctx)   # rule 12: an ACWR cut is no shortfall, the weeks after grow from the volume before it
        longs = [float(s.distance) for s in w.sessions if s.role == "long" and s.sport == SPORT]
        return got, n_got, max(longs, default=0.0)

    capped = pe.assign_targets_for(
        SPEC, weeks, rules, start=start.v0, ceiling=start.ceiling, longest=start.longest,
        race_date=inputs.race_date,
        long_day=lambda w: planned_long_day(w, ctx, hard, [s for s in carried if w.start <= s.date <= w.end]),
        long_limit=long_limit(ctx, start), window_factor=ctx.window_factor, place=place,
        late_days=int(sr["late_long_days"]), late_of_peak=float(sr["late_long_of_peak"]),
        new_step=float(sr["new_step_m"]) if start.new else None,
        floor=float(rules.get("base_floor_of_km0", 0.0)) * start.v0,
        # 1.2.0 live test B4: a triathlon's ramp from the start to the peak (plan_multi.MultiLayout.week_ceiling)
        week_ceiling=(lambda w: layout.week_ceiling(SPORT, w, start.v0, start.ceiling))
        if layout is not None and hasattr(layout, "week_ceiling") else None)
    if capped is not None and note is not None:
        warnings.append({"id": "peak_capped", "dates": [capped.isoformat()], "detail": (
            f"weekly swim volume held at {int(start.ceiling)} m: {note}"
            + (f", never under the start {int(pe._floor_m(start.v0))} m" if start.ceiling <= start.v0 + EPS else "")
            + "; deloads still apply")})
    elif capped is not None:
        warnings.append({"id": "peak_capped", "dates": [capped.isoformat()],
                         "detail": peak_capped_text(inputs, start, rules, layout)})
    for w in all_weeks:   # week 0 too: it owns the days after it until week 1's first swim
        enforce(w, ctx, built=True)
    return SwimParts(ctx, all_weeks, start, setup, assumptions)


def peak_capped_text(inputs: pe.PlanInputs, start: _Start, rules: Mapping[str, Any], layout: Any) -> str:
    """peak_capped of the swims: the ceiling (_start: the larger of of_max_week x the biggest week and the start +
    over_v0_m, at most of_race x the race distance, never under the start), the term that holds it named first with
    its number. App test 6c: a 10K's supporting swim said "held at 6000 m: the larger of 1.3 x the biggest week of
    the last 8 (5000 m) and the start + 6000 m, at most 4.0 x the race distance" (fictional numbers), the larger
    term far above 6000 m and "the race distance" read as the 10 km run; the race cap held it, at 4.0 x the 1500 m
    a supporting swim plans for."""
    sr = swim_rules(rules)
    pc = sr["peak_ceiling"]
    ceiling = int(start.ceiling)
    larger = max(float(pc["of_max_week"]) * start.biggest, start.v0 + float(pc["over_v0_m"]))
    race_m = int(round(float(inputs.race_m)))
    main = getattr(layout, "inputs", None)
    race = (f"the {race_m} m race" if main is None or main.sport == "swim" else
            f"the {race_m} m swim leg" if main.sport == "tri" else f"the {race_m} m a supporting swim plans for")
    terms = (f"the larger of {pc['of_max_week']} x the biggest week of the last {sr['history_weeks']} "
             f"({int(round(start.biggest))} m) and the start + {int(pc['over_v0_m'])} m")
    race_cap = ceiling_cap_m(inputs, rules)
    # a fitness plan has no race to name: its own weekly limit
    cap = (f"{pc['of_race']} x {race}" if race_cap == float(pc["of_race"]) * float(inputs.race_m) else
           "the most swimming a week a fitness plan plans")
    if start.v0 >= min(larger, race_cap) - EPS:   # never under the start
        held = (f"the start ({cap}, {int(round(race_cap))} m, is under it, and the ceiling is "
                f"never under the start)")
    elif race_cap < larger:   # the race cap holds it
        held = f"{cap}; {terms} would be {int(round(larger))} m"
    else:
        held = f"{terms}, under {cap} ({int(round(race_cap))} m)"
    return f"weekly swim volume held at {ceiling} m: {held}; deloads still apply"


def shown_m(swims: Iterable[pe.Session]) -> int:
    """The metres of `swims` as the answer shows them, each whole (a yard pool's 1700 yd swim is 1554 m, 1554.48
    m before rounding): a week's planned metres are what its swims add up to (app test 6d, as shown_km)."""
    return sum(int(round(float(s.distance))) for s in swims)


def summary(weeks: Sequence[pe.Week]) -> Dict[str, Any]:
    real = [w for w in weeks if w.kind != "week0"]
    planned = [shown_m(s for s in w.sessions if s.counts and s.sport == SPORT) for w in real]
    longs = [float(s.distance) for w in real for s in w.sessions if s.role == "long" and s.sport == SPORT]
    return {"sport": SPORT, "peak_m": int(round(max(planned, default=0.0))),
            "peak_long_m": int(round(max(longs))) if longs else None, "weeks": float(len(real))}


def step_json(st: pe.Step, setup: SwimSetup, rules: Mapping[str, Any]) -> Dict[str, Any]:
    if st.kind == "repeat":
        return {"type": "repeat", "times": st.times, "steps": [step_json(c, setup, rules) for c in st.children]}
    out: Dict[str, Any] = {"type": st.kind}
    if st.end == "distance":
        out["distance_m"] = int(round(st.value)) if setup.unit_m == 1.0 else round(st.value, 2)
        if setup.yards:
            out["distance_yd"] = int(round(st.value / YARD_M))
    else:
        out["time_s"] = int(round(st.value))
    b = band(st.band, setup, rules)
    if b is not None:
        out["speed_mps"] = [b[0], b[1]]
        out["pace_100m"] = band_text(b)
        if setup.yards:   # F10: a yard pool's swimmer reads the clock per 100 yd
            out["pace_100yd"] = band_text(b, YARD_M)
    elif st.band and st.band not in ("easy",):
        out["target"] = st.band
    return out


def structure_text(s: pe.Session, setup: SwimSetup, rules: Mapping[str, Any]) -> str:
    unit = setup.unit

    def one(st: pe.Step) -> str:
        if st.kind == "repeat":
            return f"{st.times} x (" + ", ".join(one(c) for c in st.children) + ")"
        if st.end == "time":
            return f"{int(st.value)} s rest"
        what = {"warmup": "warm-up", "cooldown": "cool-down"}.get(st.kind, st.band or "swim")
        if st.band == "race":
            # app test 8d: the race in its own unit, metres (a 1.5 km race in a 25 yd plan read "1640 yd race"),
            # at its pace per 100 m, and in a yard pool per 100 yd beside it
            b = band(st.band, setup, rules)
            pace = band_text(b, 1.0)
            yd = f" ({band_text(b, YARD_M)}/100 yd)" if setup.yards and pace else ""
            return f"{int(round(st.value))} m {what}" + (f" at {pace}/100 m{yd}" if pace else "")
        size = f"{int(round(st.value / setup.unit_m))} {unit}"
        pace = band_text(band(st.band, setup, rules), setup.unit_m)
        return f"{size} {what}" + (f" at {pace}/{setup.pace_per}" if pace else "")
    return ", ".join(one(st) for st in s.steps)


def session_json(s: pe.Session, setup: SwimSetup, rules: Mapping[str, Any]) -> Dict[str, Any]:
    if s.raw is not None:
        return copy.deepcopy(dict(s.raw))   # a stored session: the caller may change the copy
    if s.role == "b_race":
        return {"key": s.key, "date": s.date.isoformat(), "weekday": pe.WEEKDAYS[s.date.weekday()], "role": s.role,
                "km": 0.0, "minutes": None, "pace": None, "hard_or_long": True, "structure": s.note, "steps": []}
    main = next((st for st, _t in _leaves(s.steps) if st.kind == "interval" and st.band in
                 QUALITY_SWIMS + ("race",)), None)
    out: Dict[str, Any] = {
        "key": s.key, "date": s.date.isoformat(), "weekday": pe.WEEKDAYS[s.date.weekday()], "role": s.role,
        "sport": SPORT, "km": pe.km(s.distance), "m": int(round(s.distance)),
        "minutes": int(round(swim_seconds(s, setup, rules) / 60)),
        "pace": None, "pace_100m": band_text(band(main.band, setup, rules)) if main is not None else None,
        "hard_or_long": s.hard_or_long, "structure": structure_text(s, setup, rules),
        "steps": [step_json(st, setup, rules) for st in s.steps],
        "rpe": swim_rules(rules)["rpe"].get(s.role),
        "pool": {"length": setup.pool_units, "unit": setup.unit},
    }
    if setup.yards:   # F10: per 100 yd beside per 100 m
        out["pace_100yd"] = band_text(band(main.band, setup, rules), YARD_M) if main is not None else None
    return out


def week_json(w: pe.Week, setup: SwimSetup, rules: Mapping[str, Any]) -> Dict[str, Any]:
    if w.raw is not None:
        return copy.deepcopy(dict(w.raw))   # a stored week: the caller may change the copy
    sw = w.volumes.get(SPORT) or pe.SportWeek()
    swims = [s for s in w.sessions if s.sport == SPORT and s.counts]
    longs = [float(s.distance) for s in swims if s.role == "long"]
    return {"week": w.number, "start": w.start.isoformat(), "end": w.end.isoformat(), "phase": w.phase,
            "kind": w.kind, "target_km": 0.0, "planned_km": 0.0, "long_km": None,
            "sports": {SPORT: {"unit": "m", "target": int(round(sw.target)),
                               "planned": shown_m(swims),
                               "long": int(round(max(longs))) if longs else None}},
            "sessions": [session_json(s, setup, rules) for s in w.sessions]}


def race_block(inputs: pe.PlanInputs, setup: Optional[SwimSetup] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"date": inputs.race_date.isoformat(), "sport": SPORT, "distance": inputs.race_distance,
                           "distance_km": round(float(inputs.race_m) / 1000.0, 3),
                           "distance_m": int(round(inputs.race_m)),
                           "goal_time": pe.hms(inputs.goal_time_s) if inputs.goal_time_s else None}
    if inputs.goal_time_s:
        # app test 8c: the pace the race step uses (the corrected goal's when the goal is out of reach, setup_of);
        # it was the goal's, beside a race step at the corrected goal. The goal's own pace is goal_pace_100m then
        given = float(inputs.race_m) / inputs.goal_time_s
        raced = setup.goal_mps if setup is not None and setup.goal_mps else given
        out["race_pace_100m"] = pace_text(raced)
        if setup is not None and setup.yards:
            out["race_pace_100yd"] = pace_text(raced, YARD_M)
        if abs(raced - given) > 1e-9:
            out["goal_pace_100m"] = pace_text(given)
            if setup is not None and setup.yards:
                out["goal_pace_100yd"] = pace_text(given, YARD_M)
    return out


def feasibility(inputs: pe.PlanInputs, n_weeks: Optional[int], v0: Optional[float], peak: Optional[float],
                longest: Optional[float], setup: Optional[SwimSetup], rules: Mapping[str, Any]) -> Dict[str, Any]:
    """Checks that warn or fail; never change the plan. verdict feasible | ambitious | unrealistic."""
    f = swim_rules(rules)["feasibility"]
    race = float(inputs.race_m)
    checks: List[Dict[str, Any]] = []
    missing: List[str] = []

    def check(cid: str, level: str, failed: bool, value: Any, limit: Any) -> None:
        checks.append({"id": cid, "level": level, "ok": not failed, "value": value, "limit": limit})

    if n_weeks is not None:
        check("weeks", "fail", n_weeks < int(f["min_weeks"]), n_weeks, int(f["min_weeks"]))
    if v0 is not None:
        lim = int(round(race * float(f["min_v0_of_race"])))
        check("base_m", "warn", v0 < lim, int(round(v0)), lim)
    if peak is not None:
        lim = int(round(race * float(f["min_peak_of_race"])))
        check("peak_m", "warn", peak < lim, int(round(peak)), lim)
    if longest is not None:
        lim = int(round(race * float(f["min_long_of_race"])))
        check("long_swim_m", "warn" if longest > 0 else "fail", longest < lim, int(round(longest)), lim)
    corrected: Optional[int] = None
    if inputs.goal_time_s:
        if setup is not None and setup.threshold_mps:
            limit = goal_limit(race, rules)
            ratio = round((race / inputs.goal_time_s) / setup.threshold_mps, 3)
            check("goal_vs_threshold", "fail", ratio > limit, ratio, limit)
            # 1.2.0 live test A11: a goal out of reach gets the fastest goal goal_vs_threshold accepts, up to the
            # whole minute (as the run's corrected goal); the race step races at it (setup_of)
            corrected = corrected_goal_s(inputs, setup.threshold_mps, rules)
        else:
            missing.append("goal_vs_threshold")
    failed = [c for c in checks if not c["ok"]]
    verdict = ("unrealistic" if any(c["level"] == "fail" for c in failed) else "ambitious" if failed else "feasible")
    return {"verdict": verdict, "checks": checks, "corrected_goal_s": corrected,
            "corrected_goal": pe.hms(corrected) if corrected else None, "missing": missing}


def basis_of(ctx: pe.Context, weeks: Sequence[pe.Week], start: _Start) -> Dict[str, Any]:
    out_weeks: Dict[str, Any] = {}
    for w in weeks:
        sw = w.volumes.get(SPORT)
        if w.kind == "normal" and sw is not None:
            out_weeks[w.start.isoformat()] = {"base_m": float(sw.base)}
    for key, caps in pso.basis_caps(weeks, SPORT).items():   # plan_review's caps, for the next rebuild
        out_weeks.setdefault(key, {}).update(caps)
    born = ctx.born or ctx.snapshot.today
    return {"born": born.isoformat(), "sport": SPORT, "v0_m": float(start.v0), "v0_raw_m": float(start.v0_raw),
            "longest_m": float(start.longest), "biggest_m": float(start.biggest), "ceiling_m": float(start.ceiling),
            "weeks": out_weeks}


def answer(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any], ctx: pe.Context,
           weeks: List[pe.Week], start: _Start, setup: SwimSetup, assumptions: List[Dict[str, Any]],
           refused: List[Dict[str, Any]], applied: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
    held = long_held(ctx, start, weeks)
    if held is not None:
        ctx.warnings.append(held)
    ctx.warnings.extend(pe.calendar_warnings(snap.fixed, weeks, inputs, ctx.windows, snap.today))
    week_list = [week_json(w, setup, rules) for w in weeks]
    pe.race_sessions_json(week_list, weeks, inputs, ctx.load, rules)
    echo = inputs.echo()
    summ = summary(weeks)
    real = [w for w in weeks if w.kind != "week0"]
    feas = feasibility(inputs, len(real), start.v0_raw, summ["peak_m"], summ["peak_long_m"] or 0.0, setup, rules)
    acwr = acwr_answer(weeks, ctx)
    if ctx.load is not None and not ctx.load.lpm:
        ctx.missing.append("training_load")
    elif ctx.load is not None and not ctx.load.checks:
        ctx.missing.append("garmin_load")
    plan: Dict[str, Any] = {
        "kind": "training_plan", "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs, setup),
        "b_races": [{"date": w.race.date.isoformat(), "kind": w.race.kind,
                     "mini_taper": [w.mini[0].isoformat(), w.mini[-1].isoformat()],
                     "recovery": [w.recovery[0].isoformat(), w.recovery[-1].isoformat()]} for w in ctx.windows],
        "start": {"sport": SPORT, "swim_m0": int(round(start.v0_raw)),
                  "longest_swim_8w_m": int(round(start.longest)) if start.longest else None,
                  "swim_threshold": pace_text(setup.threshold_mps) if setup.threshold_mps else None,
                  "swim_threshold_source": setup.threshold_source,
                  "pool": {"length": setup.pool_units, "unit": setup.unit}},
        "summary": summ,
        "weeks": week_list,
        "warnings": pe._dedupe(ctx.warnings),
        "assumptions": assumptions,
        "feasibility": feas,
        "missing": sorted(set(ctx.missing)),
        "overrides": {"applied": list(applied), "refused": refused},
        "acwr": acwr,
        "inputs": echo,
        "content_hash": pe.content_hash(pe.RULES_VERSION, echo, week_list),
        "_check": {"weeks": weeks, "ctx": ctx, "sport": SPORT,
                   "invariants": invariants_built,
                   "basis": lambda: basis_of(ctx, weeks, start)},
    }
    inv = pe.check_invariants(plan, rules)
    plan["invariants"] = {"ok": all(i["ok"] for i in inv), "failed": [i for i in inv if not i["ok"]],
                          "checked": [i["id"] for i in inv if not i.get("not_enforced")],
                          "not_enforced": [{"id": i["id"], "detail": i["detail"]} for i in inv
                                           if i.get("not_enforced")],
                          "held": [{"id": i["id"], "days": len(i["held"]),
                                    "detail": "above the limit with nothing left to cut: " + "; ".join(i["held"][:5])}
                                   for i in inv if i.get("held")]}
    plan["what_if"] = []
    return plan


# --- invariants -------------------------------------------------------------------------------------------------

def invariant_problems(plan: Mapping[str, Any], rules: Mapping[str, Any] = pe.RULES, *,
                       as_built: bool = True) -> List[Dict[str, Any]]:
    """Every swim rule checked on a finished swim plan: [{id, ok, detail, problems}] in a fixed order. Recomputed
    from the sessions, not from the planner's bookkeeping; the weeks and days a rebuilt plan kept as stored are not
    checked again (they count as neighbours for the hard-day spacing)."""
    weeks: List[pe.Week] = plan["_check"]["weeks"]
    ctx: pe.Context = plan["_check"]["ctx"]
    del as_built
    sr = swim_rules(rules)
    basis = plan["_check"]["basis"]()
    out: List[Dict[str, Any]] = []

    def add(rule: str, problems: List[str]) -> None:
        out.append({"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems})

    def swims(w: pe.Week) -> List[pe.Session]:
        return [s for s in w.sessions if s.sport == SPORT and s.counts]

    def planned(w: pe.Week) -> float:
        return math.fsum(float(s.distance) for s in swims(w))

    growth = 1 + float(rules["growth_max"])
    new = float(basis["v0_raw_m"]) < float(sr["min_v0_m"])
    ceiling = float(basis["ceiling_m"])
    step = float(sr["long_step_m"])
    cap = long_cap_m(ctx)
    last_normal = float(basis["v0_m"])
    peak = 0.0
    run_long = float(basis["longest_m"])
    peak_long = 0.0
    p: Dict[str, List[str]] = {k: [] for k in ("growth_cap", "no_makeup", "deload_depth", "b_windows", "a_taper",
                                               "long_cap", "long_step", "easy_share", "peak_ceiling")}
    prev_reduced = False
    real = [w for w in weeks if w.kind != "week0"]
    for w in real:
        sw = w.volumes.get(SPORT) or pe.SportWeek()
        if w.history:
            if w.kind == "normal" and sw.base > 0:
                last_normal = min(last_normal + float(sr["new_step_m"]) if new else last_normal * growth, sw.base)
                peak = max(peak, last_normal)
            if w.kind == "normal":   # a rebuilt plan's ended week: the next long swim steps from its long swim,
                # as the planner's chain does (else a rebuild after week 3 failed long_step from the start's longest)
                past = [s for s in swims(w) if s.role == "long"]
                if past and (ctx.inputs.race_date - min(s.date for s in past)).days >= int(sr["late_long_days"]):
                    run_long = max(float(s.distance) for s in past)
                    peak_long = max(peak_long, run_long)
            prev_reduced = w.kind != "normal"
            continue
        v = planned(w)
        longs = [float(s.distance) for s in swims(w) if s.role == "long"]
        lmax = max(longs, default=0.0)
        if max(v, float(sw.target)) > ceiling + EPS:
            p["peak_ceiling"].append(f"week {w.number}: {int(max(v, sw.target))} m > {int(ceiling)} m")
        if w.kind == "normal":
            allowed = last_normal + float(sr["new_step_m"]) if new else last_normal * growth
            if v > allowed + EPS:
                p["no_makeup" if prev_reduced else "growth_cap"].append(f"week {w.number}: {int(v)} m > {int(allowed)} m")
            ref = max(run_long, float(sr["long_min_m"]) - step)
            limit = min(max(float(sr["long_share"]) * float(sw.target), float(basis["longest_m"])), ref + step, cap)
            if lmax > limit + EPS:
                p["long_cap"].append(f"week {w.number}: long {int(lmax)} m > {int(limit)} m")
            if lmax > ref + step + EPS:
                p["long_step"].append(f"week {w.number}: long {int(lmax)} m > {int(ref)} m + {int(step)} m")
            if sw.base > max(v, float(sw.target)) + EPS or sw.base > min(allowed, ceiling) + EPS:
                p["growth_cap"].append(f"week {w.number}: grows from {int(sw.base)} m, placed {int(v)} m")
            last_normal = min(min(allowed, ceiling), float(sw.base))
            peak = max(peak, last_normal)
            day = min((s.date for s in swims(w) if s.role == "long"), default=None)
            if day is not None and (ctx.inputs.race_date - day).days >= int(sr["late_long_days"]):
                run_long = lmax
                peak_long = max(peak_long, lmax)
            prev_reduced = False
        else:
            prev_reduced = True
            if w.kind == "deload" and v > last_normal * float(rules["deload_factor"]) + EPS:
                p["deload_depth"].append(f"week {w.number}: "
                                         + pe.over_text(v, last_normal * float(rules["deload_factor"]), "m"))
            if w.kind == "b_race" and v > last_normal * w.factor + EPS:
                p["b_windows"].append(f"week {w.number}: " + pe.over_text(v, last_normal * w.factor, "m"))
            if w.kind in ("taper", "race"):
                f = float(rules["taper_factor" if w.kind == "taper" else "race_week_factor"])
                if w.kind == "race":
                    f *= (ctx.inputs.race_date - w.start).days / 7.0
                if v > (peak or last_normal) * f + EPS:
                    p["a_taper"].append(f"week {w.number}: {int(v)} m > {int((peak or last_normal) * f)} m")
            ref_l = peak_long if peak_long > 0 else min(max(float(sr["long_share"]) * last_normal,
                                                            float(basis["longest_m"])),
                                                        max(run_long, float(sr["long_min_m"]) - step) + step, cap)
            if lmax > ref_l + EPS:
                p["long_step"].append(f"week {w.number}: long {int(lmax)} m in a reduced week")
        hard_m, total = week_hard_m(swims(w))
        if pe.easy_share_over(hard_m, total, float(sr["easy_share_min"])):
            p["easy_share"].append(f"week {w.number}: {round(100 * (1 - hard_m / total))}% easy")
        for s in swims(w):
            if s.role in QUALITY_SWIMS and not s.history:   # a carried swim was checked against its own week
                work = math.fsum(st.value * t for st, t in _leaves(s.steps) if st.kind == "interval" and st.band == s.role)
                capped = float(sw.target) * float(sr["dose_caps"][s.role])
                if work > capped + EPS:
                    p["easy_share"].append(f"{s.key}: {s.role} work {int(work)} m > {int(capped)} m")
    p["growth_cap"] += pe.stalled_weeks(
        [(w, planned(w), planned(w) < float((w.volumes.get(SPORT) or pe.SportWeek()).target) - 100.0 * max(
            1, len(swims(w)))) for w in real if w.kind == "normal" and not w.history], float(basis["v0_m"]), ceiling,
        ctx.warnings, "m", lambda w: calendar_share(w, ctx) > 0 or bool(w.acwr_ops) or w.start <= ctx.snapshot.today)
    add("growth_cap", p["growth_cap"])
    add("no_makeup", p["no_makeup"])
    cad: List[str] = []
    run = 0
    for i, w in enumerate(real):
        run = run + 1 if w.kind == "normal" else 0
        nxt = real[i + 1].kind if i + 1 < len(real) else None
        allowed_n = int(rules["normal_weeks_before_deload"]) + (1 if nxt in pe.NO_DELOAD_BEFORE else 0)
        if run > allowed_n and w.phase not in ("taper", "race"):
            cad.append(f"week {w.number}: {run} normal weeks in a row")
    add("deload_cadence", cad)
    add("deload_depth", p["deload_depth"])

    def swum(x: pe.Week) -> float:
        return math.fsum(float(s.distance) for s in x.sessions if s.counts and s.sport == SPORT)

    def counted(x: pe.Week) -> float:   # the calendar's metres and the blocked days' share (SportWeek.credit)
        v = x.volumes.get(SPORT) or pe.SportWeek()
        return float(v.cal_credit) + float(v.credit) + pe.acwr_taken(x)
    add("deload_lower", pe.deload_lower_problems(
        weeks, ctx, SPORT, swum, counted,
        lambda x: 100.0 * max(1, sum(1 for s in x.sessions if s.counts and s.sport == SPORT)),
        lambda v: f"{int(round(v))} m"))
    add("long_cap", p["long_cap"])
    add("long_step", p["long_step"])
    late: List[str] = []
    days_out = int(sr["late_long_days"])
    for w in real:
        for s in swims(w):
            if s.role != "long" or s.history:
                continue
            if (ctx.inputs.race_date - s.date).days < days_out:
                ref = peak_long if peak_long > 0 else float(basis["longest_m"])
                if ref > 0 and s.distance > ref * float(sr["late_long_of_peak"]) + EPS:
                    late.append(f"{s.date.isoformat()}: {int(s.distance)} m within {days_out} days of the race")
            if ctx.window_factor(s.date) is not None:
                late.append(f"{s.date.isoformat()}: a long swim inside a B window")
    add("peak_long_timing", late)
    add("easy_share", p["easy_share"])
    add("peak_ceiling", p["peak_ceiling"])
    hard = hard_days(weeks, ctx)
    planned_hard = {s.date for w in weeks for s in swims(w) if s.hard_or_long and not s.history}
    pairs = [(d, d + dt.timedelta(days=1)) for d in sorted(hard)
             if d + dt.timedelta(days=1) in hard and (d in planned_hard or d + dt.timedelta(days=1) in planned_hard)]
    add("no_adjacent_hard", [f"{a.isoformat()} and {b.isoformat()}" for a, b in pairs])
    bands: List[str] = []
    lo_lim, hi_lim = (float(x) for x in sr["speed_limits_mps"])
    allowed_bands = {"easy": {"easy"}, "technique": {"easy", "drill"}, "long": {"easy", "long"},
                     "threshold": {"easy", "threshold"}, "intervals": {"easy", "intervals"}, "race": {"race"}}
    for w in weeks:
        for s in w.sessions:
            if s.sport != SPORT or s.history or s.role == "b_race":
                continue
            for st, _t in _leaves(s.steps):
                if st.kind == "rest":
                    continue
                if st.band not in allowed_bands.get(s.role, set()):
                    bands.append(f"{s.key}: {st.band} step in {pe.a_an(s.role)} swim")
                b = band(st.band, setup_of_ctx(ctx), rules)
                if b is not None and not lo_lim <= b[0] <= b[1] <= hi_lim:
                    bands.append(f"{s.key}: {st.band} band outside the speed limits")
            if s.role in QUALITY_SWIMS and setup_of_ctx(ctx).threshold_mps is not None \
                    and band(s.role, setup_of_ctx(ctx), rules) is None and "swim_threshold" not in ctx.missing:
                bands.append(f"{s.key}: {s.role} work without its pace target")
    add("bands_match_roles", bands)
    bw: List[str] = []
    for w in weeks:
        for s in w.sessions:
            if s.sport != SPORT or s.history or s.role in ("race", "b_race"):
                continue
            if ctx.window_factor(s.date) is not None and s.role not in EASY_SWIMS:
                bw.append(f"{s.date.isoformat()}: {s.role} swim in a B window")
            if ctx.b_race_on(s.date) is not None:
                bw.append(f"{s.date.isoformat()}: a swim on a B race day")
    add("b_windows", bw + p["b_windows"])
    add("a_taper", p["a_taper"])
    lq = [f"{s.date.isoformat()}: quality {(ctx.inputs.race_date - s.date).days} days before the race"
          for w in weeks for s in swims(w) if s.role in QUALITY_SWIMS and not s.history
          and 0 <= (ctx.inputs.race_date - s.date).days < int(sr["last_quality_days_before_race"])]
    add("last_quality", lq)
    rd = [f"{s.date.isoformat()}: a swim on a rest day or blocked date" for w in weeks for s in swims(w)
          if not s.history and (s.date.weekday() in ctx.inputs.rest_days or s.date in ctx.inputs.blocked_dates)]
    add("rest_days", rd)
    per_day: Dict[dt.date, int] = {}
    all_day: Dict[dt.date, int] = {}
    keys: Dict[str, int] = {}
    for w in weeks:
        for s in w.sessions:
            keys[s.key] = keys.get(s.key, 0) + 1
            if s.role in ("race", "b_race"):
                continue
            all_day[s.date] = all_day.get(s.date, 0) + 1
            if s.sport == SPORT:
                per_day[s.date] = per_day.get(s.date, 0) + 1
    one = ([f"{d.isoformat()}: {n} swims" for d, n in sorted(per_day.items())
            if n > 1 or (n >= 1 and _fixed_swim(ctx, d))]
           + [f"key {k}: {n} sessions" for k, n in sorted(keys.items()) if n > 1])
    add("one_session_per_sport_per_day", one)
    add("max_sessions_per_day", [f"{d.isoformat()}: {n + len(ctx.fixed.get(d, ()))} sessions"
                                 for d, n in sorted(all_day.items()) if n + len(ctx.fixed.get(d, ())) > 2])
    if ctx.load is None or not ctx.load.enforced:
        reason = ctx.load.reason if ctx.load is not None else None
        out.append({"id": "acwr_cap", "ok": True, "not_enforced": True, "detail": f"not enforced: {reason}"})
    else:
        held, bad = acwr_held(weeks, ctx)
        add("acwr_cap", bad)
        if held:
            out[-1]["held"] = [f"{d.isoformat()}: ratio {round(r, 2)}" for d, r, _o in held]
    # D-cal (1.2.0 app test 1.5): a long calendar swim is the week's long swim
    add("calendar_counted", pe.calendar_counted_problems(
        [w for w in weeks if w.kind != "week0"], (f for fs in ctx.fixed.values() for f in fs),
        lambda w, _s: float(w.volumes[SPORT].long_target) if SPORT in w.volumes else 0.0))
    out.append(pe.long_said([w for w in weeks if w.kind != "week0"], plan.get("warnings") or ctx.warnings, SPORT,
                            small=lambda w: pe.long_rule_small(w, SPORT, float(sr["long_min_m"])),
                            exempt=lambda w: pe._long_exempt(w, ctx, SPORT)))
    return out


# --- assess -----------------------------------------------------------------------------------------------------

def assess(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess for a swim A race: the swim history, the start values, the threshold pace and the feasibility
    of the goal with the peak week and long swim the plan would reach."""
    check_inputs(inputs, rules)
    week_m, longest, _n = swim_history(snap, rules)
    recent = week_m[-int(swim_rules(rules)["v0_weeks"]):]
    v0 = math.fsum(recent) / len(recent) if recent else 0.0
    missing: List[str] = []
    peak = long_m = None
    n: Optional[int] = None
    setup: Optional[SwimSetup] = None
    try:
        plan = build(inputs, snap, rules, what_if_runs=False)
        peak, long_m = plan["summary"]["peak_m"], plan["summary"]["peak_long_m"]
        n = int(plan["summary"]["weeks"] or 0)
        missing = list(plan["missing"])
        setup = plan["_check"]["ctx"].swim
    except pe.PlanError as exc:
        missing.append(f"plan: {exc}")
        first = pe.week1_start(snap.today)
        if inputs.race_date > first:
            n = (pe.monday(inputs.race_date) - first).days // 7 + 1
    feas = feasibility(inputs, n, v0, peak, (long_m or 0.0) if peak is not None else None, setup, rules)
    return {
        "kind": "plan_assessment", "rules_version": pe.RULES_VERSION,
        "race": race_block(inputs),
        "weeks_to_race": n,
        "history": [{"m": int(round(m))} for m in week_m],
        "avg_m_4w": int(round(v0)),
        "longest_swim_8w_m": int(round(longest)) if longest else None,
        "swim_threshold": pace_text(setup.threshold_mps) if setup is not None and setup.threshold_mps else None,
        "swim_threshold_source": setup.threshold_source if setup is not None else None,
        "projected_peak_m": peak, "projected_long_m": long_m,
        "feasibility": feas,
        "missing": sorted(set(missing + feas["missing"])),
    }


# --- overrides (v4, step E: plan_sport_overrides) ------------------------------------------------------------------

def invariants_built(plan: Mapping[str, Any], rules: Mapping[str, Any], as_built: bool = True) -> List[Dict[str, Any]]:
    """invariant_problems with the rules that compare weeks counted on the plan as built (a reduce-only override's
    swims as they were, plan_sport_overrides.merged); as_built False: the plan exactly as it is."""
    if not as_built:
        return invariant_problems(plan, rules)
    chk = plan["_check"]
    return pso.merged(chk["weeks"], chk["ctx"],
                      lambda ws: invariant_problems({**plan, "_check": {**chk, "weeks": ws}}, rules))


def swim_ops(ctx: pe.Context, start: _Start) -> pso.SportOps:
    """What plan_sport_overrides needs to edit a swim plan: sizes in metres (m), the swims rebuilt at a size."""
    sr = swim_rules(ctx.rules)

    def size(s: pe.Session) -> float:
        return float(s.distance)

    def at_most(day: dt.date, role: str, meters: float, key: str) -> Optional[pe.Session]:
        for k in range(20):   # the session's own rounding: the largest one not over `meters`
            # small: a race week's opener (under the shortest swim) keeps its 100s when it is made easy
            new = build_session(day, role, meters - 50.0 * k, ctx, key=key,
                                small=meters < float(sr["session_min_m"]) - EPS)
            if new is not None and float(new.distance) <= meters + EPS:
                return new
        return None

    def resize(s: pe.Session, meters: float) -> Optional[pe.Session]:
        if s.role in QUALITY_SWIMS or meters < float(sr["session_min_m"]) - EPS:
            return None
        return at_most(s.date, s.role, meters, s.key)

    def easy(s: pe.Session) -> Optional[pe.Session]:
        return at_most(s.date, "easy", float(s.distance), s.key)

    def day_ok(s: pe.Session, day: dt.date, w: pe.Week, ignore: Sequence[pe.Session]) -> Optional[pso.Refusal]:
        if not w.start <= day <= w.end:
            return ("move_within_week", day.isoformat(), f"{w.start.isoformat()}..{w.end.isoformat()}")
        if day <= ctx.snapshot.today:
            return ("past_day", day.isoformat(), ctx.snapshot.today.isoformat())
        why = swim_day_refusal(ctx, day)
        if why is not None:
            return why
        if any(x is not s and all(x is not y for y in ignore) and x.date == day and pso.mine(x, ops)
               for x in w.sessions):
            return ("one_session_per_sport_per_day", day.isoformat(),
                    "one swim a day (swap {date, date_b} exchanges two days' swims)")
        return None

    def problems(weeks: List[pe.Week]) -> List[Dict[str, Any]]:
        return invariant_problems({"_check": {"weeks": weeks, "ctx": ctx, "basis": lambda: basis_of(ctx, weeks, start)}},
                                  ctx.rules)

    def reenforce(weeks: List[pe.Week]) -> None:
        for w in weeks:
            enforce(w, ctx, built=True)

    ops = pso.SportOps(SPORT, "m", size, resize, easy, float(sr["session_min_m"]), day_ok, problems, QUALITY_SWIMS,
                       ("easy", "long", "technique"), reenforce, easy_share_min=float(sr["easy_share_min"]))
    return ops


# --- the plan rules on a stored plan (plan_review; plan_engine's "the plan rules on a stored plan") ----------------

def stored_swims(week: Mapping[str, Any]) -> List[pe.Session]:
    """A stored week's swims as a rebuild reads them (pe.history_session, then stored_swim: a quality swim's
    untargeted interval easy), each at its stored metres ("m"; history_session reads the km, rounded to 100 m)."""
    out: List[pe.Session] = []
    for raw in pe.stored_sessions(week, SPORT):
        s = pe.history_session(raw)
        if s is None:
            continue
        m = raw.get("m")
        if isinstance(m, (int, float)) and not isinstance(m, bool):
            s = dataclasses.replace(s, distance=pe.Meters(float(m)))
        out.append(stored_swim(s))
    return out


def stored_swim_steps(plan: Mapping[str, Any], rules: Mapping[str, Any] = pe.RULES
                      ) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """Rule 3's long-swim step on a stored plan's swims, as invariant_problems checks it (pe.long_step_chain in
    metres): from the longest swim of the last 8 weeks, the reference the last normal week's long swim late_long_days
    or more before the race, never under long_min_m - long_step_m. (problems, limits) by week start."""
    sr = swim_rules(rules)
    race_day = pe.stored_race_day(plan)
    chain: List[pe.LongWeek] = []
    for w in pe.stored_weeks(plan):
        longs = [s for s in stored_swims(w) if s.role == "long"]
        lmax = max((float(s.distance) for s in longs), default=None)
        late = bool(longs) and (race_day is None
                                or (race_day - min(s.date for s in longs)).days >= int(sr["late_long_days"]))
        chain.append(pe.LongWeek(str(w.get("start")), str(w.get("kind")), lmax, late, late))
    raw = plan.get("start")
    longest = raw.get("longest_swim_8w_m") if isinstance(raw, dict) else None
    first = float(longest) if isinstance(longest, (int, float)) and not isinstance(longest, bool) else None
    return pe.long_step_chain(chain, float(sr["long_step_m"]), first, EPS,
                              floor=float(sr["long_min_m"]) - float(sr["long_step_m"]))


def stored_swim_problems(plan: Mapping[str, Any], rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Dict[str, str]]:
    """Rules 3 and 9 on a stored plan's swims, and the shortest swim: long_step (stored_swim_steps), session_min (an
    easy, technique or long swim under session_min_m, a race week's under race_week_session_min_m, with 100 m of
    slack: a yard pool's sets round down in yards; the planner builds none) and easy_share (week_hard_m of each
    week's swims, 70% easy). {rule: {week start, or a swim's date: detail}}."""
    sr = swim_rules(rules)
    out: Dict[str, Dict[str, str]] = {"long_step": {}, "session_min": {}, "easy_share": {}}
    for w in pe.stored_weeks(plan):
        if w.get("kind") == "week0":
            continue
        swims = stored_swims(w)
        least = float(sr["race_week_session_min_m" if w.get("kind") == "race" else "session_min_m"]) - 100.0
        for s in swims:
            if s.role in ("easy", "technique", "long") and float(s.distance) < least - 1.0:
                out["session_min"][s.date.isoformat()] = f"{s.date.isoformat()}: {int(round(s.distance))} m"
        hard, total = week_hard_m(swims)
        if pe.easy_share_over(hard, total, float(sr["easy_share_min"])):
            out["easy_share"][str(w.get("start"))] = f"week of {w.get('start')}: {round(100 * (1 - hard / total))}% easy"
    for start, (long, limit) in stored_swim_steps(plan, rules)[0].items():
        out["long_step"][start] = f"week of {start}: long {int(round(long))} m > {int(round(limit))} m"
    return out
