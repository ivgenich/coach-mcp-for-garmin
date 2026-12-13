"""The swim planner's inputs: the pool, the threshold pace, speeds, the recorded swims and the input checks."""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
import statistics
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_engine as pe

from plan_swim.rules import SPORT, TEXT_NO_SWIM_DAY, YARD_M, swim_rules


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


def estimate_threshold(
    swims: Sequence[pe.SwimActivity], today: dt.date, rules: Mapping[str, Any] = pe.RULES
) -> Tuple[Optional[float], int]:
    """(threshold pace in s per 100 m, or None; the pool swims it used): the median of the `fastest` fastest paces
    per 100 m (moving time) of the pool swims of at least min_m in the last `weeks` weeks, x factor. None with fewer
    than min_swims such swims. Open-water swims never count (their distance is a GPS estimate)."""
    e = swim_rules(rules)["estimate"]
    first = today - dt.timedelta(days=7 * int(e["weeks"]))
    paces = sorted(
        100.0 * s.moving_s / s.meters
        for s in swims
        if s.pool and first <= s.date <= today and s.meters >= float(e["min_m"]) and s.moving_s > 0
    )
    if len(paces) < int(e["min_swims"]):
        return None, len(paces)
    fastest = paces[: int(e["fastest"])]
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
    if (
        not set(i.swim_days) <= set(range(7))
        or not set(i.rest_days) <= set(range(7))
        or not set(i.run_days) <= set(range(7))
    ):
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
