"""The bike half of the plan rules v7 (since v4 step B, 1.2.0): rules, the ride library and its targets. Pure, standard library.

plan_ride builds a plan for a bike A race (a gran fondo, a time trial, a long ride) with these pieces; a run plan
never loads this module (plan_engine reads its RULES only for a bike plan's what-if, through _planner). A ride is
a plan_engine.Session with sport "bike", no distance (0 m) and timed steps: its volume is counted in seconds
(plan_sports: unit "s") and shown in minutes.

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
    "min_v0_s": 3600,
    "start_v0_s": 5400,
    "new_step_s": 1800,
    # the long ride: <= min(max(0.45 x the week, the longest ride of the last 8 weeks), the last normal week's
    # long ride + 20 min, the event's cap, max_long_ride_min); with no ride of 45 min or more, it steps from 1 h;
    # long_event_share (1.2.0 app test): the event's duration counts in the first part up to this share of the week
    "long_share": 0.45,
    "long_event_share": 0.60,
    "long_step_s": 1200,
    "long_start_s": 3600,
    # the event's long-ride cap: a distance under 100 km 4 h, under 150 km 5 h, else 6 h; an event given by its
    # duration only (no distance): under 3:30 4 h, under 5:30 5 h, else 6 h
    "long_cap_by_km": [[100.0, 14400], [150.0, 18000]],
    "long_cap_by_s": [[12600, 14400], [19800, 18000]],
    "long_cap_max_s": 21600,
    # no long ride within 14 days of the A race above 0.80 x the peak long ride
    "late_long_days": 14,
    "late_long_of_peak": 0.80,
    "easy_min_s": 2700,
    "easy_max_s": 5400,
    "round_s": 300,
    "warmup_s": 900,
    "cooldown_s": 600,
    # quality work per ride, at most this share of the week's ride time
    "dose_caps": {"sweetspot": 0.11, "threshold": 0.09, "intervals": 0.07},
    "sessions": {
        "sweetspot": {"reps": [3, 2], "rep_s": [1200, 960, 720], "rest_s": 300},
        "threshold": {"reps": [2], "rep_s": [1200, 900], "rest_s": 300},
        "intervals": {"reps": [5, 4, 3], "rep_s": [240], "rest_s": 240},
    },
    "short": {"sweetspot": [2, 600, 300], "threshold": [2, 600, 300], "intervals": [3, 180, 180]},
    # an ACWR cut (rule 12) takes reps off down to these
    "min_reps": {"sweetspot": 2, "threshold": 1, "intervals": 3},
    "power_pct": {
        "easy": [56, 75],
        "long": [56, 75],
        "sweetspot": [88, 94],
        "threshold": [95, 105],
        "intervals": [106, 120],
    },
    "hr_zone": {"easy": 2, "long": 2, "sweetspot": 3, "threshold": 4, "intervals": 5},
    # the quality kinds by phase (as the run's quality_mix: base, the first half of its weeks the first entry)
    "quality_mix": {
        "base": [["sweetspot"], ["sweetspot", "threshold"]],
        "build": [["sweetspot", "threshold"], ["threshold", "intervals"]],
        "peak": [["threshold", "sweetspot"]],
        "taper": [["threshold_short"]],
        "race": [["intervals_short"]],
    },
    "easy_share_min": 0.80,
    "last_quality_days_before_race": 3,
    "feasibility": {"min_weeks": 6, "min_v0_s": 7200, "min_long_of_event": 0.6, "min_peak_of_event": 1.5},
    # the inputs: a bike event of 20 to 400 km, or a duration from 0:30 to 17:00; a long-ride limit of 1 to 6 h
    "event_km": [20.0, 400.0],
    "event_s": [1800, 61200],
    "max_long_ride_min": [60, 360],
    "acwr_cut_step": 0.05,
    # v4 (step E): an easy ride inside a B race's window (its mini-taper and recovery days) is at most 60 min
    "b_window_easy_max_s": 3600,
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
    return (
        warm,
        pe.Step("repeat", times=reps, children=(work, pe.Step("recovery", "time", float(rest_s), None))),
        cool,
    )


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


def make_ride(
    key: str, day: dt.date, role: str, seconds: float = 0.0, work: Optional[Tuple[int, float, float]] = None
) -> pe.Session:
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
        return (
            float(inputs.distance_m) / speed,
            f"{round(float(inputs.distance_m) / 1000.0, 1)} km at the "
            f"recorded rides' mean speed {round(speed * 3.6, 1)} km/h",
        )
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
    if s.role == "b_race":  # v4 (step E): a B race of any sport, as the run and swim plans show it
        return {
            "key": s.key,
            "date": s.date.isoformat(),
            "weekday": pe.WEEKDAYS[s.date.weekday()],
            "role": s.role,
            "km": 0.0,
            "minutes": None,
            "pace": None,
            "hard_or_long": True,
            "structure": s.note,
            "steps": [],
        }
    secs = ride_seconds(s)
    main = next((st for st in pe._leaves(s.steps) if st.kind == "interval"), None)
    out: Dict[str, Any] = {
        "key": s.key,
        "date": s.date.isoformat(),
        "weekday": pe.WEEKDAYS[s.date.weekday()],
        "role": s.role,
        "km": race_km if s.role == "race" else None,
        "minutes": minutes(secs) if secs > 0 else None,
        "pace": None,
        "target": target_text(targets.of(main.band)) if main is not None and s.role != "race" else None,
        "hard_or_long": s.hard_or_long,
        "structure": structure_text(s, targets) if s.steps else s.note,
        "steps": [step_json(st, targets) for st in s.steps],
        "sport": SPORT,
    }
    if s.advice:
        out["note"] = s.advice
    return out


# --- B races (v4, step E) ----------------------------------------------------------------------------------------
# A B race the rides are planned around (plan_engine.b_race_blocks: a run, bike or triathlon B race) has the run
# plan's window (plan_engine.b_windows: its mini-taper days before it, its recovery days after it): no long or
# quality ride inside it, easy rides there at most b_window_easy_max_s, no ride on the race day; a B week's ride
# time is the window factors' share of the last normal week (as a run plan's B week). Rule 7 for the long ride: one
# 5-13 days before a B race at most 0.70 x the peak long ride so far; the first one after it at most the kind's
# long_after_of_peak (0.60 after a full-distance triathlon, which also waits 10 days).


def b_ref_s(weeks: Sequence[pe.Week], day: dt.date, race_date: dt.date, longest: float) -> float:
    """Rule 7's reference for a long ride on `day`: the longest long ride of a normal week dated before `day` and
    at least late_long_days before the A race; before one, the longest of the 8 weeks' longest ride and the long
    rides before `day`."""
    longs = [(s, w.kind) for w in weeks for s in w.sessions if s.role == "long" and s.sport == SPORT and s.date < day]
    peak = [
        ride_seconds(s)
        for s, kind in longs
        if kind == "normal" and (race_date - s.date).days >= int(RULES["late_long_days"])
    ]
    if peak:
        return max(peak)
    return max([float(longest)] + [ride_seconds(s) for s, _k in longs])


def b_window_side_s(
    rules: Mapping[str, Any], bw: pe.BWindow, day: dt.date, long_days: Sequence[dt.date]
) -> Optional[str]:
    """Rule 7's dates for a long ride on `day` around the B race of `bw` (b_long_limit_s's windows): "before"
    5-13 days before the B race (of any kind), "after" after it when no long ride of `long_days` (the plan's long
    rides, the one on `day` left out) lies between the race and `day`, None outside both."""
    lo, hi = (int(x) for x in rules["b_race"]["long_before_days"])
    before = (bw.race.date - day).days
    if lo <= before <= hi:
        return "before"
    if before < 0 and not any(bw.race.date < d < day for d in long_days):
        return "after"
    return None


def b_long_limit_s(
    ctx: pe.Context, day: dt.date, weeks: Sequence[pe.Week], ref: float, skip: Optional[pe.Session] = None
) -> Tuple[Optional[float], Optional[pe.BRace]]:
    """(the longest the long ride on `day` may be, or None; the B race it is too soon after, or None)."""
    br = ctx.rules["b_race"]
    limit: Optional[float] = None
    soon: Optional[pe.BRace] = None
    longs = (
        [s.date for w in weeks for s in w.sessions if s.role == "long" and s.sport == SPORT and s is not skip]
        if ctx.windows
        else []
    )
    for bw in ctx.windows:
        b = bw.race
        before = (b.date - day).days
        side = b_window_side_s(ctx.rules, bw, day, longs)
        if side == "before":
            f = float(br["long_before_of_peak"])
        elif side == "after":
            f = float(br["long_after_of_peak"][b.kind])
            if soon is None and -before < int(br["long_after_min_days"][b.kind]):
                soon = b
        else:
            continue
        if ref > 0:
            limit = ref * f if limit is None else min(limit, ref * f)
    return limit, soon


def b_long_reason_s(ctx: pe.Context, day: dt.date, weeks: Sequence[pe.Week]) -> str:
    """The B race rule 7 holds the long ride on `day` for, as warning text ("6 days before the run B race on
    2028-04-23", "the first long ride after the olympic triathlon B race on ..."): of the B races b_long_limit_s
    reads for the day, the one with the smaller share of the peak; "" when none does. As the run's
    plan_engine.b_long_reason (1.2.0 app test: "held around a B race" named neither the race nor the rule)."""
    br = ctx.rules["b_race"]
    best: Optional[Tuple[float, str]] = None
    longs = [s.date for w in weeks for s in w.sessions if s.role == "long" and s.sport == SPORT] if ctx.windows else []
    for bw in ctx.windows:
        b = bw.race
        before = (b.date - day).days
        what = f"{pe.B_KIND_TEXT.get(b.kind, b.kind)} B race on {b.date.isoformat()}"
        side = b_window_side_s(ctx.rules, bw, day, longs)
        if side == "before":
            f, text = float(br["long_before_of_peak"]), f"{before} days before the {what}"
        elif side == "after":
            f, text = float(br["long_after_of_peak"][b.kind]), f"the first long ride after the {what}"
        else:
            continue
        if best is None or f < best[0]:
            best = (f, text)
    return best[1] if best is not None else ""


def b_window_problems(
    ctx: pe.Context, weeks: Sequence[pe.Week], longest: float, last_normal_of: Mapping[int, float], eps: float
) -> List[str]:
    """The b_windows invariant of a bike plan: no ride on a B race day, only easy rides (at most
    b_window_easy_max_s) in a window, rule 7's long rides, and a B week's ride time at most its factor x the last
    normal week (last_normal_of: week number -> the last normal week's base before it)."""
    out: List[str] = []
    race_date = ctx.inputs.race_date
    for w in weeks:
        for s in w.sessions:
            if s.history or s.sport != SPORT or s.role in ("race", "b_race"):
                continue
            if ctx.b_race_on(s.date) is not None:
                out.append(f"{s.date.isoformat()}: a ride on a B race day")
            elif ctx.window_factor(s.date) is not None:
                if s.role != "easy":
                    out.append(f"{s.date.isoformat()}: {s.role} ride in a B window")
                elif ride_seconds(s) > float(RULES["b_window_easy_max_s"]) + eps:
                    out.append(
                        f"{s.date.isoformat()}: {minutes(ride_seconds(s))} min in a B window > "
                        f"{minutes(float(RULES['b_window_easy_max_s']))} min"
                    )
            if s.role == "long":
                limit, soon = b_long_limit_s(ctx, s.date, weeks, b_ref_s(weeks, s.date, race_date, longest), skip=s)
                if soon is not None:
                    out.append(
                        f"{s.date.isoformat()}: a long ride {(s.date - soon.date).days} days after {pe.a_an(soon.kind)}"
                    )
                if limit is not None and ride_seconds(s) > limit + eps:
                    out.append(
                        f"{s.date.isoformat()}: long ride {minutes(ride_seconds(s))} min around a B race > "
                        f"{minutes(limit)} min"
                    )
        if w.kind == "b_race" and not w.history and w.number in last_normal_of:
            planned = sum(ride_seconds(s) for s in w.sessions if s.counts and s.sport == SPORT)
            if planned > last_normal_of[w.number] * w.factor + eps:
                out.append(
                    f"week {w.number}: "
                    + pe.over_text(planned / 60.0, last_normal_of[w.number] * w.factor / 60.0, "min")
                )
    return out


# --- sample data (tests and selfcheck) --------------------------------------------------------------------------


def sample_rides(
    today: dt.date,
    week_h: Sequence[float],
    *,
    speed_kmh: float = 27.0,
    lpm: float = 1.2,
    garmin_gap: float = 0.03,
    run_min: float = 0.0,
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
            acts.append(
                pe.ActivityLoad(
                    start + dt.timedelta(days=offset),
                    SPORT,
                    pe.Seconds(secs),
                    round(secs / 60.0 * lpm, 1),
                    pe.Meters(meters),
                )
            )
        if run_min:
            acts.append(
                pe.ActivityLoad(
                    start + dt.timedelta(days=2),
                    "run",
                    pe.Seconds(run_min * 60.0),
                    round(run_min * 1.5, 1),
                    pe.Meters(run_min * 60.0 * 2.8),
                )
            )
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


def sample_snapshot(
    today: dt.date,
    week_h: Sequence[float],
    longest_h: float,
    *,
    ftp_w: Optional[int] = None,
    lthr: Optional[int] = None,
    zones: bool = False,
    loads: Optional[Mapping[str, Any]] = None,
    fixed: Sequence[pe.FixedSession] = (),
) -> pe.Snapshot:
    """A Snapshot of a cyclist: hours a week (oldest first), the longest ride (h), FTP or cycling LTHR; loads:
    sample_rides() keyword arguments, None for no recorded training load (the rides' history still counts)."""
    acts, garmin = sample_rides(today, week_h, **dict(loads or {})) if loads is not None else ((), ())
    return pe.Snapshot(
        today=today,
        bike_week_s=tuple(pe.Seconds(h * 3600.0) for h in week_h),
        bike_week_rides=(4,) * len(week_h),
        longest_ride_8w_s=pe.Seconds(longest_h * 3600.0),
        ftp_w=ftp_w,
        bike_lthr=lthr,
        bike_hr_zones=zones,
        activity_load=acts,
        garmin_load=garmin,
        fixed=tuple(fixed),
    )
