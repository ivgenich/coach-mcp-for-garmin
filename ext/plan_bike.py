"""The bike half of the plan rules v4 (1.2.0, step B): rules, the ride library and its targets. Pure, standard library.

plan_multi builds a plan for a bike A race (a gran fondo, a time trial, a long ride) with these pieces; the run
planner (plan_engine) never imports this module. A ride is a plan_engine.Session with sport "bike", no distance
(0 m) and timed steps: its volume is counted in seconds (plan_sports: unit "s") and shown in minutes.

Targets (decision D1 of the multisport plan): with a cycling FTP from Garmin, % of FTP (Garmin's power.zone target
with a percent range, spike S1); without one, the cycling heart-rate zone (the watch's own cycling zones, by zone
number) when a cycling threshold heart rate or cycling zones are set; else no target, and "ftp" is listed missing.

The library (RULES "sessions"):

| role      | structure                                | % FTP    | HR zone |
|-----------|------------------------------------------|----------|---------|
| easy      | 45-90 min                                | 56-75    | 2       |
| long      | as the week's long-ride target           | 56-75    | 2       |
| sweetspot | 2-3 x 12-20 min, 5 min easy between      | 88-94    | 3       |
| threshold | 2 x 15-20 min, 5 min easy between        | 95-105   | 4       |
| intervals | 3-5 x 4 min, 4 min easy between          | 106-120  | 5       |

A quality ride has a 15 min warm-up and a 10 min cool-down at the easy target; its work stays inside its dose cap
(a share of the week's minutes), so 80% of the week's time stays easy. A taper or race-week ride is a short one
("<role>_short": 2 x 10 min, or 3 x 3 min of intervals).
"""

from __future__ import annotations

import copy
import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_engine as pe

SPORT = "bike"
QUALITY_ROLES = ("sweetspot", "threshold", "intervals")
EASY_ROLES = ("easy",)

RULES: Dict[str, Any] = {
    # the weekly ride time: s0 = the mean of the last 4 full weeks; the weeks grow by plan_engine's growth_max,
    # deload, taper and race-week factors; never above max(1.3 x the biggest week of the last 8, s0 + 3 h)
    "v0_weeks": 4,
    "history_weeks": 8,
    "peak_ceiling": {"of_max_week": 1.3, "over_v0_s": 10800},
    # a new sport: under 1 h a week, the plan starts at 1:30 and grows by 30 min a normal week (warning sport_new)
    "min_v0_s": 3600, "start_v0_s": 5400, "new_step_s": 1800,
    # the long ride: <= min(max(0.45 x the week, the longest ride of the last 8 weeks), the last normal week's
    # long ride + 20 min, the event's cap, max_long_ride_min); with no ride of 45 min or more, it steps from 1 h
    "long_share": 0.45, "long_step_s": 1200, "long_start_s": 3600,
    # the event's long-ride cap: a distance under 100 km 4 h, under 150 km 5 h, else 6 h; an event given by its
    # duration only (no distance): under 3:30 4 h, under 5:30 5 h, else 6 h
    "long_cap_by_km": [[100.0, 14400], [150.0, 18000]], "long_cap_by_s": [[12600, 14400], [19800, 18000]],
    "long_cap_max_s": 21600,
    # no long ride within 14 days of the A race above 0.80 x the peak long ride
    "late_long_days": 14, "late_long_of_peak": 0.80,
    "easy_min_s": 2700, "easy_max_s": 5400, "round_s": 300,
    "warmup_s": 900, "cooldown_s": 600,
    # quality work per ride, at most this share of the week's ride time
    "dose_caps": {"sweetspot": 0.11, "threshold": 0.09, "intervals": 0.07},
    "sessions": {"sweetspot": {"reps": [3, 2], "rep_s": [1200, 960, 720], "rest_s": 300},
                 "threshold": {"reps": [2], "rep_s": [1200, 900], "rest_s": 300},
                 "intervals": {"reps": [5, 4, 3], "rep_s": [240], "rest_s": 240}},
    "short": {"sweetspot": [2, 600, 300], "threshold": [2, 600, 300], "intervals": [3, 180, 180]},
    # an ACWR cut (rule 12) takes reps off down to these
    "min_reps": {"sweetspot": 2, "threshold": 1, "intervals": 3},
    "power_pct": {"easy": [56, 75], "long": [56, 75], "sweetspot": [88, 94], "threshold": [95, 105],
                  "intervals": [106, 120]},
    "hr_zone": {"easy": 2, "long": 2, "sweetspot": 3, "threshold": 4, "intervals": 5},
    # the quality kinds by phase (as the run's quality_mix: base, the first half of its weeks the first entry)
    "quality_mix": {"base": [["sweetspot"], ["sweetspot", "threshold"]],
                    "build": [["sweetspot", "threshold"], ["threshold", "intervals"]],
                    "peak": [["threshold", "sweetspot"]], "taper": [["threshold_short"]],
                    "race": [["intervals_short"]]},
    "easy_share_min": 0.80,
    "last_quality_days_before_race": 3,
    "feasibility": {"min_weeks": 6, "min_v0_s": 7200, "min_long_of_event": 0.6, "min_peak_of_event": 1.5},
    # the inputs: a bike event of 20 to 400 km, or a duration from 0:30 to 17:00; a long-ride limit of 1 to 6 h
    "event_km": [20.0, 400.0], "event_s": [1800, 61200], "max_long_ride_min": [60, 360],
    "acwr_cut_step": 0.05,
}


# --- targets ----------------------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Targets:
    """How the rides' steps are targeted: "power" (% FTP), "hr" (the watch's cycling heart-rate zones) or
    "none"."""

    mode: str
    ftp_w: Optional[int] = None

    def of(self, band: Optional[str]) -> Optional[Tuple[str, Any]]:
        """("power_pct", [low, high]) or ("hr_zone", n) for a step's band, None for no target."""
        if band is None or self.mode == "none":
            return None
        if self.mode == "power":
            lo, hi = RULES["power_pct"][band]
            return "power_pct", [int(lo), int(hi)]
        return "hr_zone", int(RULES["hr_zone"][band])


def targets_of(snap: pe.Snapshot) -> Targets:
    """D1: % FTP with a cycling FTP, else cycling heart-rate zones with a cycling threshold heart rate or zones,
    else none."""
    if snap.ftp_w:
        return Targets("power", int(snap.ftp_w))
    if snap.bike_lthr or snap.bike_hr_zones:
        return Targets("hr")
    return Targets("none")


def target_text(t: Optional[Tuple[str, Any]]) -> Optional[str]:
    if t is None:
        return None
    if t[0] == "power_pct":
        return f"{t[1][0]}-{t[1][1]}% FTP"
    return f"HR zone {t[1]}"


# --- rides --------------------------------------------------------------------------------------------------------

def floor_s(seconds: float) -> float:
    step = float(RULES["round_s"])
    return float(math.floor(seconds / step + 1e-9) * step)


def ride_steps(role: str, seconds: float) -> Tuple[pe.Step, ...]:
    """An easy or long ride: one timed step at its band."""
    return (pe.Step("interval", "time", float(seconds), role),)


def quality_steps(role: str, reps: int, rep_s: float, rest_s: float) -> Tuple[pe.Step, ...]:
    warm = pe.Step("warmup", "time", float(RULES["warmup_s"]), "easy")
    cool = pe.Step("cooldown", "time", float(RULES["cooldown_s"]), "easy")
    work = pe.Step("interval", "time", float(rep_s), role)
    if reps == 1:
        return (warm, work, cool)
    return (warm, pe.Step("repeat", times=reps, children=(work, pe.Step("recovery", "time", float(rest_s), None))),
            cool)


def quality_work(role: str, week_s: float, short: bool = False) -> Optional[Tuple[int, float, float]]:
    """(reps, rep seconds, rest seconds) of a quality ride in a week of `week_s` ride seconds, its work inside
    the role's dose cap; the most work that fits, then the most reps. None when the week is too small for it. A
    short ride (taper, race week) is its fixed short form when that fits the cap."""
    cap = float(week_s) * float(RULES["dose_caps"][role])
    if short:
        reps, rep_s, rest_s = (int(x) for x in RULES["short"][role])
        return (reps, float(rep_s), float(rest_s)) if reps * rep_s <= cap + 1e-6 else None
    spec = RULES["sessions"][role]
    best: Optional[Tuple[float, int, float]] = None
    for reps in spec["reps"]:
        for rep_s in spec["rep_s"]:
            work = float(reps) * float(rep_s)
            if work <= cap + 1e-6 and (best is None or (work, reps) > (best[0], best[1])):
                best = (work, int(reps), float(rep_s))
    return None if best is None else (best[1], best[2], float(spec["rest_s"]))


def make_ride(key: str, day: dt.date, role: str, seconds: float = 0.0,
              work: Optional[Tuple[int, float, float]] = None) -> pe.Session:
    """A ride: an easy or long one of `seconds`, a quality one from its work (reps, rep s, rest s)."""
    if role in QUALITY_ROLES and work is not None:
        steps = quality_steps(role, work[0], work[1], work[2])
    else:
        steps = ride_steps(role, seconds)
    return pe.Session(key, day, role, pe.Meters(0.0), steps, sport=SPORT)


def ride_seconds(s: pe.Session) -> float:
    """A ride's planned seconds (its timed steps); 0 for one without steps."""
    def walk(steps: Sequence[pe.Step], times: int) -> float:
        total = 0.0
        for st in steps:
            if st.kind == "repeat":
                total += walk(st.children, times * st.times)
            elif st.end == "time":
                total += float(st.value) * times
        return total
    return walk(s.steps, 1)


def quality_seconds(s: pe.Session) -> float:
    """The seconds of a ride's work steps at a quality band."""
    def walk(steps: Sequence[pe.Step], times: int) -> float:
        total = 0.0
        for st in steps:
            if st.kind == "repeat":
                total += walk(st.children, times * st.times)
            elif st.kind == "interval" and st.band in QUALITY_ROLES and st.end == "time":
                total += float(st.value) * times
        return total
    return walk(s.steps, 1)


def reps_of(s: pe.Session) -> Tuple[int, float, float]:
    """(reps, rep seconds, rest seconds) of a quality ride."""
    for st in s.steps:
        if st.kind == "repeat":
            rest = next((c.value for c in st.children if c.kind == "recovery"), 0.0)
            work = next(c for c in st.children if c.kind == "interval")
            return st.times, float(work.value), float(rest)
        if st.kind == "interval":
            return 1, float(st.value), 0.0
    return 0, 0.0, 0.0


# --- the event -------------------------------------------------------------------------------------------------

def ride_speed(snap: pe.Snapshot) -> Optional[float]:
    """The recorded rides' mean speed (m/s): their metres over their seconds (indoor and virtual rides with a
    distance included); None without a ride with a distance."""
    meters = seconds = 0.0
    for a in snap.activity_load:
        if a.sport == SPORT and a.meters > 0 and a.seconds > 0 and a.date <= snap.today:
            meters += float(a.meters)
            seconds += float(a.seconds)
    return meters / seconds if seconds > 0 else None


def event_seconds(inputs: pe.PlanInputs, snap: pe.Snapshot) -> Tuple[Optional[float], Optional[str]]:
    """(the A race's estimated seconds, how): the goal time when given (the event's duration), else its distance
    at the recorded rides' mean speed; (None, None) when neither is known."""
    if inputs.goal_time_s:
        return float(inputs.goal_time_s), "the goal time"
    speed = ride_speed(snap)
    if inputs.distance_m and speed:
        return float(inputs.distance_m) / speed, f"{round(float(inputs.distance_m) / 1000.0, 1)} km at the " \
                                                 f"recorded rides' mean speed {round(speed * 3.6, 1)} km/h"
    return None, None


def long_cap_s(inputs: pe.PlanInputs, event_s: Optional[float]) -> float:
    """The event's long-ride cap (RULES long_cap_by_km, else long_cap_by_s), at most max_long_ride_min."""
    cap = float(RULES["long_cap_max_s"])
    if inputs.distance_m:
        race_km = float(inputs.distance_m) / 1000.0
        cap = next((float(c) for limit, c in RULES["long_cap_by_km"] if race_km < float(limit)), cap)
    elif event_s:
        cap = next((float(c) for limit, c in RULES["long_cap_by_s"] if event_s < float(limit)), cap)
    if inputs.max_long_ride_min is not None:
        cap = min(cap, float(inputs.max_long_ride_min) * 60.0)
    return cap


# --- the answer ------------------------------------------------------------------------------------------------

def minutes(seconds: float) -> int:
    return int(round(float(seconds) / 60.0))


def step_json(st: pe.Step, targets: Targets) -> Dict[str, Any]:
    if st.kind == "repeat":
        return {"type": "repeat", "times": st.times, "steps": [step_json(c, targets) for c in st.children]}
    out: Dict[str, Any] = {"type": st.kind, "time_s": int(round(st.value))}
    t = targets.of(st.band)
    if t is not None:
        out[t[0]] = t[1]
    elif st.band:
        out["target"] = st.band
    return out


def structure_text(s: pe.Session, targets: Targets) -> str:
    def one(st: pe.Step) -> str:
        if st.kind == "repeat":
            return f"{st.times} x (" + ", ".join(one(c) for c in st.children) + ")"
        what = {"warmup": "warm-up", "cooldown": "cool-down", "recovery": "easy spin"}.get(st.kind, st.band or "ride")
        text = target_text(targets.of(st.band)) if st.kind != "recovery" else None
        return f"{minutes(st.value)} min {what}" + (f" at {text}" if text else "")
    return ", ".join(one(st) for st in s.steps)


def session_json(s: pe.Session, targets: Targets, race_km: Optional[float] = None) -> Dict[str, Any]:
    """A ride as the answer shows it: plan_engine.session_json's keys, km null (a race: its distance), minutes
    from the steps, "target" the main step's target text, and sport "bike"."""
    if s.raw is not None:
        return copy.deepcopy(dict(s.raw))
    secs = ride_seconds(s)
    main = next((st for st in pe._leaves(s.steps) if st.kind == "interval"), None)
    out: Dict[str, Any] = {
        "key": s.key, "date": s.date.isoformat(), "weekday": pe.WEEKDAYS[s.date.weekday()], "role": s.role,
        "km": race_km if s.role == "race" else None, "minutes": minutes(secs) if secs > 0 else None, "pace": None,
        "target": target_text(targets.of(main.band)) if main is not None and s.role != "race" else None,
        "hard_or_long": s.hard_or_long, "structure": structure_text(s, targets) if s.steps else s.note,
        "steps": [step_json(st, targets) for st in s.steps], "sport": SPORT}
    if s.advice:
        out["note"] = s.advice
    return out


# --- sample data (tests and selfcheck) --------------------------------------------------------------------------

def sample_rides(today: dt.date, week_h: Sequence[float], *, speed_kmh: float = 27.0, lpm: float = 1.2,
                 garmin_gap: float = 0.03, run_min: float = 0.0
                 ) -> Tuple[Tuple[pe.ActivityLoad, ...], Tuple[pe.GarminLoad, ...]]:
    """Representative recorded rides for the full weeks before today's (oldest first, hours a week): Tuesday and
    Thursday 20% each (Thursday indoors, no distance), Saturday 40%, Sunday 20%, at speed_kmh; an optional weekly
    run; and Garmin's acute/chronic on the check days, the model's ratio raised by garmin_gap."""
    acts: List[pe.ActivityLoad] = []
    first = pe.monday(today) - dt.timedelta(days=7 * len(week_h))
    for i, h in enumerate(week_h):
        start = first + dt.timedelta(days=7 * i)
        for offset, share, outdoor in ((1, 0.2, True), (3, 0.2, False), (5, 0.4, True), (6, 0.2, True)):
            secs = float(h) * 3600.0 * share
            meters = secs * speed_kmh / 3.6 if outdoor else 0.0
            acts.append(pe.ActivityLoad(start + dt.timedelta(days=offset), SPORT, pe.Seconds(secs),
                                        round(secs / 60.0 * lpm, 1), pe.Meters(meters)))
        if run_min:
            acts.append(pe.ActivityLoad(start + dt.timedelta(days=2), "run", pe.Seconds(run_min * 60.0),
                                        round(run_min * 1.5, 1), pe.Meters(run_min * 60.0 * 2.8)))
    daily: Dict[dt.date, float] = {}
    for a in acts:
        daily[a.date] = daily.get(a.date, 0.0) + a.load
    garmin = []
    for back in pe.RULES["acwr"]["check_days_ago"]:
        day = today - dt.timedelta(days=int(back))
        acute = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(7))
        chronic = sum(daily.get(day - dt.timedelta(days=k), 0.0) for k in range(28)) / 4
        if chronic > 0:
            garmin.append(pe.GarminLoad(day, round(acute + garmin_gap * chronic, 1), round(chronic, 1)))
    return tuple(acts), tuple(garmin)


def sample_snapshot(today: dt.date, week_h: Sequence[float], longest_h: float, *, ftp_w: Optional[int] = None,
                    lthr: Optional[int] = None, zones: bool = False, loads: Optional[Mapping[str, Any]] = None,
                    fixed: Sequence[pe.FixedSession] = ()) -> pe.Snapshot:
    """A Snapshot of a cyclist: hours a week (oldest first), the longest ride (h), FTP or cycling LTHR; loads:
    sample_rides() keyword arguments, None for no recorded training load (the rides' history still counts)."""
    acts, garmin = sample_rides(today, week_h, **dict(loads or {})) if loads is not None else ((), ())
    return pe.Snapshot(today=today, bike_week_s=tuple(pe.Seconds(h * 3600.0) for h in week_h),
                       bike_week_rides=(4,) * len(week_h), longest_ride_8w_s=pe.Seconds(longest_h * 3600.0),
                       ftp_w=ftp_w, bike_lthr=lthr, bike_hr_zones=zones, activity_load=acts, garmin_load=garmin,
                       fixed=tuple(fixed))
