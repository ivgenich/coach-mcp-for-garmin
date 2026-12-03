"""Fitness plan (release 1.2.2): a training plan with no race. Standard library only.

The athlete picks the sports (any of run, bike, swim) and the hours a week they want to reach. The plan is a block
of weeks (FITNESS_RULES block_weeks) that grows each sport from its recent history toward its share of the target
under the race plans' safety rules, then holds there; deloads go on. It has no taper, no peak, no race week and
no race session, and it is training only: hours, km, minutes and metres, nothing about the body or food.

Nothing is planned here. The coordinator of the multisport plans (plan_multi.build_combined) builds every fitness
plan, of one sport too, with each sport's own planner, the shared week layout and the combined load cap. This
module gives it:

- the block's weeks (skeleton: base weeks, then build weeks, the race plans' deload cadence, no race week);
- each sport's weekly ceiling, its share of the target hours in the sport's own unit (split, set_ceilings);
- the rules a block changes (fitness_rules), the inputs' checks and echo, the answer's `fitness` block, its
  feasibility, what-if variants and invariants.

PlanInputs.race_date of a fitness plan is no race: it is the block's last day + horizon_days (horizon), far enough
after the block that no rule "N days before the race" reaches a week of it. The echo and the answer give end_date.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_sports

GOAL = "fitness"
# a fitness plan that is over (finished the day after its block's last day) can still be continued by
# plan_preview with its plan_id for this many days after that last day; later a new plan is started
CONTINUE_DAYS = 28
# the fitness rules' own version (hashed into content_hash beside RULES_VERSION, answered as fitness.rules)
FITNESS_RULES_VERSION = 1

FITNESS_RULES: Dict[str, Any] = {
    # a block's length in weeks (the `weeks` input) and its default
    "block_weeks": 12, "block_weeks_range": [4, 24],
    # race_date = the block's last day + this: at least every planner's late_long_days and last-quality gap, so
    # none of those rules sees a week of the block (test_plan_fitness checks it against the three rule sets)
    "horizon_days": 14,
    # the first weeks of the plan's grid are base weeks (strides, sweet spot and technique for quality: nothing at
    # or above threshold), the rest build weeks
    "base_weeks": 4,
    # target_hours: all planned sports together, hours a week; each planned sport's share at least and at most
    "target_hours": [1.0, 14.0],
    "sport_hours_min": 1.0,
    "sport_hours_max": {"run": 8.0, "bike": 12.0, "swim": 6.0},
    # the most swimming a week whatever the history and the share asked for (owner's decision 5). Until then a
    # fitness plan's swims had a supporting swim's limit, 4 x the 1500 m it is sized for (6000 m), so a swimmer
    # who asked for more hours of swimming was told target_capped at 6000 m. The long swim's cap (1.1 x the
    # longest recent swim, 1500 to 4200 m) and the weekly growth cap are unchanged
    "swim_week_max_m": 12000.0,
    # the default split: each planned sport's share of the planned sports' recent hours (the mean of the last
    # km0_weeks weeks), no sport under this share or under sport_hours_min (a new sport gets it) and none over
    # its sport_hours_max; equal shares with no history at all
    "split_min_share": 0.15,
    # a runner under this many km a week (none recorded too) starts there: two runs of the easy minimum
    "run_start_km": 8.0,
    # quality sessions a week per sport: at most this (the default: plan_multi MULTI_RULES support_quality, 1)
    "quality_max": 1,
    # the sport a fitness plan leads with (its long session is laid out first and its quality session steps
    # down last): the first planned of these
    "lead_order": ["run", "bike", "swim"],
    # what-if: the target this many hours lower and higher
    "what_if_hours": 1.0,
    # a sport's share of the target in its own unit is whole 100 m of running or swimming, whole minutes of
    # riding; a week is at the target from the target less this (the weeks' own rounding: km, min, m)
    "reached_slack": {"run": 0.1, "bike": 1.0, "swim": 100.0},
}

# the invariants of a race plan that have no meaning without a race (never listed for a fitness plan)
RACE_ONLY_INVARIANTS = ("a_taper", "peak_long_timing", "last_quality", "b_windows", "b_race_days")
RACE_ONLY_ASSUMPTIONS = ("event_duration", "race_estimate", "tri_preset")
# `missing` entries that name a race's number (the runs' marathon pace is not planned: no marathon-pace run; the
# event's duration and the goal checks belong to a race)
RACE_ONLY_MISSING = ("marathon_pace", "event_duration", "goal_vs_threshold", "goal_vs_prediction")
# plan_assess' per-sport history without the lead sport's race numbers (Garmin's race prediction, the event's time)
RACE_ONLY_HISTORY = ("prediction", "event_minutes")
UNIT = {"run": "km", "bike": "min", "swim": "m"}
SPEED_FROM = {"easy": "the middle of your easy pace band", "recent": "your recent mean",
              "assumed": "assumed: no recorded speed"}
ORDER = ("swim", "bike", "run")   # plan_sports as the tools store it (plan_tri.TRI_SPORTS)

TEXT_SPORTS = "a fitness plan needs plan_sports: run, bike or swim, each once (for example run,bike)"
TEXT_HOURS = ("a fitness plan needs target_hours, the hours a week to reach over the planned sports: from "
              "{lo:g} to {hi:g}")
TEXT_RACE_FIELDS = ("a fitness plan has no race: leave out race_date, race_distance, distance_km, goal_time, "
                    "b_races, course_id, tri_preset, legs and brick_day")
TEXT_SPORT_HOURS = ("sport_hours gives hours a week for every planned sport and no other (for example "
                    "run:2,bike:3), each at least {lo:g}, at most {run:g} for run, {bike:g} for bike and "
                    "{swim:g} for swim")
TEXT_SUM = "sport_hours must add up to target_hours (or leave target_hours out)"
TEXT_QUALITY = ("a fitness plan plans at most {n} quality session a week per sport: quality_per_week, "
                "bike_quality and swim_quality are 0 or {n}")
TEXT_WEEKS = "weeks (the block's length) must be a whole number from {lo} to {hi}"


# the longest long run of a fitness plan: the cap of the distance its runs are sized for (plan_multi MULTI_RULES
# support_run_distance, a 10K: 20 km; test_plan_fitness holds the two together)
RUN_LONG_MAX_KM = 20.0


def horizon(end: dt.date) -> dt.date:
    """PlanInputs.race_date of a block that ends on `end` (a Sunday)."""
    return end + dt.timedelta(days=int(FITNESS_RULES["horizon_days"]))


def block_end(i: pe.PlanInputs) -> dt.date:
    """The block's last day (the answer's end_date)."""
    return i.race_date - dt.timedelta(days=int(FITNESS_RULES["horizon_days"]))


def end_for(today: dt.date, weeks: int) -> dt.date:
    """The last day (a Sunday) of a block of `weeks` weeks planned today: week 1 is next week (week1_start), the
    days left of this week are the plan's week 0."""
    return pe.week1_start(today) + dt.timedelta(days=7 * int(weeks) - 1)


def lead_sport(sports: Sequence[str]) -> str:
    return next(str(s) for s in FITNESS_RULES["lead_order"] if s in sports)


def lead_fields(sports: Sequence[str]) -> Dict[str, Any]:
    """The PlanInputs fields the coordinator reads as "the race's own sport" in a fitness plan: the lead sport
    with the distance every supporting sport is sized for (plan_multi MULTI_RULES: a 10K's rules for the runs, a
    60 km ride's for the rides, 1500 m for the swims), so a sport is planned the same whether it leads or not."""
    import plan_multi as pm

    lead = lead_sport(sports)
    if lead == "run":
        return {"sport": "run", "race_distance": str(pm.MULTI_RULES["support_run_distance"]), "distance_m": None}
    return {"sport": lead, "race_distance": "custom",
            "distance_m": float(pm.MULTI_RULES["support_bike_m" if lead == "bike" else "support_swim_m"])}


def make_inputs(end: dt.date, sports: Sequence[str], target_hours: Optional[float] = None,
                sport_hours: Sequence[Tuple[str, float]] = (), **fields: Any) -> pe.PlanInputs:
    """A fitness plan's PlanInputs: the block's last day, the planned sports, the target (or the athlete's own
    split, whose sum is then the target) and any other input a plan of several sports takes (days, quality
    counts, long days, limits, blocked dates, overrides). Not checked: check_inputs does that."""
    ordered = tuple(s for s in ORDER if s in sports) + tuple(s for s in sports if s not in ORDER)
    given = {str(s): float(h) for s, h in sport_hours}
    hours = tuple((s, given[s]) for s in ORDER if s in given) + tuple((s, h) for s, h in given.items()
                                                                      if s not in ORDER)
    total = target_hours if target_hours is not None else (math.fsum(h for _s, h in hours) if hours else None)
    lead = lead_fields(ordered) if ordered and all(s in plan_sports.SPORTS for s in ordered) else {}
    return run_numbers(pe.PlanInputs(race_date=horizon(end), goal=GOAL, plan_sports=ordered,
                                     target_hours=float(total) if total is not None else None, sport_hours=hours,
                                     **{**lead, **fields}))


def run_numbers(i: pe.PlanInputs) -> pe.PlanInputs:
    """A fitness plan's inputs with max_long_km as the plan uses it, at most RUN_LONG_MAX_KM, so the inputs echo
    shows that (1.2.2 review: it showed the race plans' default 32 beside long runs of at most 20 km). The
    quality count stays as it came: the default (2, not in quality_given) is what lets the week layout step it
    down, and echo shows it as the 1 a week the plan plans (run_quality_from_echo reads it back)."""
    return dataclasses.replace(i, max_long_km=min(float(i.max_long_km), RUN_LONG_MAX_KM))


def _run_quality_default(i: pe.PlanInputs) -> bool:
    return "run" not in i.quality_given and i.quality_per_week == 2   # plan_multi._defaulted


def run_quality_from_echo(raw: Mapping[str, Any]) -> int:
    """PlanInputs.quality_per_week of a stored fitness echo: the default (2) for the default's echo (1, not in
    quality_given) and for a plan without runs, else the count echoed."""
    value = raw.get("quality_per_week")
    if value is None or ("run" not in (raw.get("quality_given") or ()) and int(value) == int(
            FITNESS_RULES["quality_max"])):
        return 2
    return int(value)


# --- the inputs: checks, echo ------------------------------------------------------------------------------------

def check_inputs(i: pe.PlanInputs) -> None:
    """A fitness plan's inputs (PlanError with a fixed text), then every planned sport's own checks."""
    import plan_multi as pm

    fr = FITNESS_RULES
    if i.goal != GOAL:
        raise pe.PlanError("goal must be race or fitness")
    sports = i.plan_sports
    if not sports or any(s not in plan_sports.SPORTS for s in sports) or len(set(sports)) != len(sports):
        raise pe.PlanError(TEXT_SPORTS)
    lead = lead_fields(sports)
    if (i.goal_time_s is not None or i.b_races or i.course_id is not None or i.tri_preset is not None
            or i.legs_m is not None or i.brick_day is not None
            or any(getattr(i, k) != v for k, v in lead.items())):
        raise pe.PlanError(TEXT_RACE_FIELDS)
    lo, hi = (float(x) for x in fr["target_hours"])
    if i.target_hours is None or not math.isfinite(i.target_hours) or not lo <= i.target_hours <= hi:
        raise pe.PlanError(TEXT_HOURS.format(lo=lo, hi=hi))
    s_lo, s_max = float(fr["sport_hours_min"]), fr["sport_hours_max"]
    if i.sport_hours:
        given = dict(i.sport_hours)
        if len(given) != len(i.sport_hours) or set(given) != set(sports) or not all(
                math.isfinite(h) and s_lo <= h <= float(s_max[s]) for s, h in given.items()):
            raise pe.PlanError(TEXT_SPORT_HOURS.format(lo=s_lo, **s_max))
        if abs(math.fsum(given.values()) - i.target_hours) > 0.051:
            raise pe.PlanError(TEXT_SUM)
    elif i.target_hours < s_lo * len(sports) - 1e-9:
        raise pe.PlanError(f"target_hours must be at least {s_lo * len(sports):g} for {len(sports)} sports "
                           f"(each sport at least {s_lo:g} a week)")
    elif len(sports) == 1 and i.target_hours > float(s_max[sports[0]]) + 1e-9:
        raise pe.PlanError(f"target_hours for {sports[0]} alone is at most {float(s_max[sports[0]]):g}")
    q_max = int(fr["quality_max"])
    counts = {"run": i.quality_per_week if "run" in i.quality_given else 0, "bike": i.bike_quality or 0,
              "swim": i.swim_quality if "swim" in i.quality_given else 0}
    if any(n > q_max for n in counts.values()) or any(s not in sports for s in i.quality_given):
        raise pe.PlanError(TEXT_QUALITY.format(n=q_max))
    if block_end(i).weekday() != 6:
        raise pe.PlanError("a fitness block ends on a Sunday")
    # the block's length is checked where today is known (plan_tools); skeleton refuses a block that is over
    pm.check_combined(i)


# the race fields of PlanInputs.echo a fitness plan's echo leaves out (it has no race)
_RACE_ECHO = ("race_date", "race_distance", "goal_time_s", "b_races", "sport", "distance_m", "course_id",
              "tri_preset", "legs_m", "brick_day")


def echo(i: pe.PlanInputs, race_echo: Mapping[str, Any]) -> Dict[str, Any]:
    """A fitness plan's inputs as JSON (PlanInputs.echo hands over its own): the goal, the block's last day, the
    target and the split when the athlete gave one; no race field."""
    out: Dict[str, Any] = {"goal": i.goal, "end_date": block_end(i).isoformat(), "target_hours": i.target_hours}
    if i.sport_hours:
        out["sport_hours"] = {s: h for s, h in i.sport_hours}
    out.update({k: v for k, v in race_echo.items() if k not in _RACE_ECHO})
    # 1.2.2 review: the runs' two numbers as the plan uses them, in a plan with runs only (the echo showed the
    # race plans' defaults, quality_per_week 2 and max_long_km 32.0, beside 1 quality run a week and long runs
    # of at most 20 km): the default count reads 1 (run_quality_from_echo), max_long_km is run_numbers'
    if "run" not in i.plan_sports:
        for k in ("quality_per_week", "max_long_km"):
            out.pop(k, None)
    elif _run_quality_default(i):
        out["quality_per_week"] = int(FITNESS_RULES["quality_max"])
    return out


def echo_fields(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """The PlanInputs fields a stored fitness echo holds in place of the race fields (plan_review.inputs_from_echo):
    goal, race_date (the horizon of end_date), the lead sport's fields, target_hours and sport_hours.
    KeyError or ValueError for an echo that is no fitness echo."""
    sports = tuple(str(x) for x in raw.get("plan_sports") or ())
    if raw.get("goal") != GOAL or not sports or any(s not in plan_sports.SPORTS for s in sports):
        raise ValueError("not a fitness plan's inputs")
    hours = raw.get("sport_hours")
    return {"goal": GOAL, "race_date": horizon(dt.date.fromisoformat(str(raw["end_date"]))),
            "target_hours": float(raw["target_hours"]),
            "sport_hours": tuple((s, float(hours[s])) for s in ORDER if s in hours)
            if isinstance(hours, Mapping) else (),
            **lead_fields(sports)}


def is_fitness(plan_or_inputs: Any) -> bool:
    """A stored plan body, an answer or an inputs echo of a fitness plan."""
    if not isinstance(plan_or_inputs, Mapping):
        return False
    inputs = plan_or_inputs.get("inputs")
    return plan_or_inputs.get("goal") == GOAL or (isinstance(inputs, Mapping) and inputs.get("goal") == GOAL)


# --- the block's weeks --------------------------------------------------------------------------------------------

def skeleton(inputs: pe.PlanInputs, today: dt.date, rules: Mapping[str, Any], first: Optional[dt.date] = None,
             ) -> Tuple[List[pe.Week], List[pe.BWindow], List[Dict[str, Any]]]:
    """plan_engine.skeleton for a fitness block: the weeks from `first` to the block's last week, the first
    base_weeks of the grid base weeks and the rest build weeks, a deload after every normal_weeks_before_deload
    normal weeks (the race plans' cadence); no peak, taper or race week and no B window. The grid depends only on
    its first week, so a block planned again later (plan_preview with its plan_id) keeps its weeks and goes on."""
    first = first or pe.week1_start(today)
    end = block_end(inputs)
    last = pe.monday(end)
    if end <= today or last < first:
        raise pe.PlanError("the block must end after this week")
    n = (last - first).days // 7 + 1
    base = int(rules["fitness"]["base_weeks"])
    limit = int(rules["normal_weeks_before_deload"])
    weeks: List[pe.Week] = []
    run = 0
    for k in range(n):
        kind = "normal"
        if run >= limit:
            kind, run = "deload", 0
        else:
            run += 1
        weeks.append(pe.Week(k + 1, first + dt.timedelta(days=7 * k), "base" if k < base else "build", kind))
    return weeks, [], []


# --- the split: each sport's share of the target, in its own unit ---------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Split:
    """hours: each planned sport's target hours a week; basis: given | history | even | single (one sport);
    recent: its recent hours a week (the mean of the last km0_weeks weeks); ceiling: the target in the sport's
    own unit (run and swim metres, bike seconds) at the speed the split used (speed: m/s, None for the bike;
    speed_from: easy, the middle of the plan's easy-run band | recent, the recorded mean | assumed, a fallback
    with nothing recorded)."""
    hours: Dict[str, float]
    basis: str
    recent: Dict[str, float]
    ceiling: Dict[str, float]
    speed: Dict[str, Optional[float]]
    speed_from: Dict[str, str]


def _speeds(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any]
            ) -> Tuple[Dict[str, Optional[float]], Dict[str, str]]:
    """The speed that turns each sport's hours into its unit. The runs: the middle of the easy band the plan
    will show (most of the plan's running is easy, so a week at the target takes about the target's time), else
    the recorded mean run speed, else plan_tri's fallback. The swims: the recorded mean swim speed, else the
    fallback. Rides are timed."""
    import plan_multi as pm
    import plan_swim
    import plan_tri

    fb = plan_tri.RULES["triathlon"]["fallback"]
    out: Dict[str, Optional[float]] = {"bike": None}
    src: Dict[str, str] = {}
    easy: Optional[float] = None
    if "run" in inputs.plan_sports and snap.lt_speed_mps:
        try:
            ctx = pe.context(pm.sub_inputs(inputs, "run"), start_snapshot(inputs, snap, rules)[0],
                             pm._run_rules(rules))
            easy = ctx.paces.mid("easy")
        except pe.PlanError:
            easy = None
    run = pm._run_speed(snap)
    out["run"], src["run"] = ((float(easy), "easy") if easy else (float(run), "recent") if run
                              else (float(fb["run_mps"]), "assumed"))
    swim = plan_swim.mean_speed(snap)
    out["swim"], src["swim"] = ((float(swim), "recent") if swim
                                else (100.0 / float(fb["swim_pace_s_per_100m"]), "assumed"))
    return out, src


def split(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Split:
    """Each planned sport's target hours: the athlete's own split (sport_hours), else the target shared by the
    sports' recent hours, else equally (no history at all); a shared split gives no sport under split_min_share
    of the target or under sport_hours_min, and none over its sport_hours_max (_shared)."""
    import plan_multi as pm

    fr = FITNESS_RULES
    sports = inputs.plan_sports
    total = float(inputs.target_hours or 0.0)
    recent = {s: pm._recent_hours(snap, rules, (s,)) for s in sports}
    if inputs.sport_hours:
        hours, basis = {s: float(h) for s, h in inputs.sport_hours}, "given"
    elif len(sports) == 1:
        hours, basis = {sports[0]: total}, "single"
    else:
        basis = "history" if math.fsum(recent.values()) > 0 else "even"
        low = max(float(fr["split_min_share"]) * total, float(fr["sport_hours_min"]))
        hours = _shared(total, recent, {s: low for s in sports},
                        {s: float(fr["sport_hours_max"][s]) for s in sports})
    speed, speed_from = _speeds(inputs, snap, rules)
    step = {"run": 100.0, "bike": 60.0, "swim": 100.0}   # whole 100 m, whole minutes
    ceiling = {s: round(hours[s] * 3600.0 * (speed[s] or 1.0) / step[s]) * step[s] for s in sports}
    return Split(hours, basis, recent, ceiling, {s: speed[s] for s in sports},
                 {s: speed_from[s] for s in sports if s in speed_from})


def _shared(total: float, weights: Mapping[str, float], low: Mapping[str, float], high: Mapping[str, float]
            ) -> Dict[str, float]:
    """`total` shared by `weights` (equally when they are all 0), each share held between its `low` and `high`:
    a share under its floor takes the floor and one over its limit the limit, and the others share what is left
    by their weights again. check_inputs keeps the floors and limits within the total."""
    fixed: Dict[str, float] = {}
    free = set(weights)
    while free:
        left = total - math.fsum(fixed.values())
        w_sum = math.fsum(weights[s] for s in free)
        given = {s: left * (weights[s] / w_sum if w_sum > 0 else 1.0 / len(free)) for s in free}
        out_of = {s for s in free if given[s] < low[s] - 1e-9} or {s for s in free if given[s] > high[s] + 1e-9}
        if not out_of:
            fixed.update(given)
            break
        for s in out_of:
            fixed[s] = min(max(given[s], low[s]), high[s])
        free -= out_of
    spare = total - math.fsum(fixed.values())   # every sport fixed before the total was shared out
    room = {s: (high[s] - fixed[s]) if spare > 0 else (fixed[s] - low[s]) for s in fixed}
    if abs(spare) > 1e-9 and math.fsum(room.values()) > 0:
        fixed = {s: fixed[s] + spare * room[s] / math.fsum(room.values()) for s in fixed}
    return {s: fixed[s] for s in weights}


def _amount(sport: str, value: float) -> str:
    if sport == "run":
        return f"{pe.km(pe.Meters(value))} km"
    if sport == "bike":
        return f"{pb.minutes(value)} min"
    return f"{int(round(value / 100.0) * 100)} m"


def _pace(sport: str, speed: Optional[float]) -> str:
    if sport == "run" and speed:
        return f"{pe.pace_text(speed)}/km"
    if sport == "swim" and speed:
        s = int(round(100.0 / speed))
        return f"{s // 60}:{s % 60:02d}/100 m"
    return ""


def fitness_rules(rules: Mapping[str, Any], inputs: pe.PlanInputs, sp: Split) -> Dict[str, Any]:
    """The rules a fitness block is built under: the given rules with "fitness" (the block's own numbers:
    base_weeks, each sport's ceiling in its unit, from the split `sp`, and the note its capped warning says) and
    a run base phase of strides only (no threshold run before the build weeks). Every other number is the race
    plans'."""
    out = dict(rules)
    notes = {}
    for s in inputs.plan_sports:
        at = _pace(s, sp.speed[s])
        notes[s] = (f"your fitness target for the {pe.CALENDAR_NOUN[s]}s, {round(sp.hours[s], 1):g} h of "
                    f"{round(float(inputs.target_hours or 0.0), 1):g} h a week"
                    + (f" (at {at})" if at else ""))
    out["fitness"] = {"base_weeks": int(FITNESS_RULES["base_weeks"]), "ceilings": dict(sp.ceiling),
                      "notes": notes, "swim_week_max_m": float(FITNESS_RULES["swim_week_max_m"])}
    mix = dict(out["quality_mix"])
    mix["base"] = [["strides"]]
    out["quality_mix"] = mix
    by = {}
    for name, own in (out.get("by_distance") or {}).items():
        own = dict(own)
        if "quality_mix" in own:
            own["quality_mix"] = {**own["quality_mix"], "base": [["strides"]]}
        by[name] = own
    out["by_distance"] = by
    return out


def set_ceilings(layout: Any, rules: Mapping[str, Any], weeks: Sequence[pe.Week]) -> None:
    """plan_multi.build_combined's hook: each sport's weekly ceiling is its share of the target (its planner
    keeps max(start, min(its own ceiling, this)): never under the start, never over its own history's ceiling),
    and a ride is at most a supporting ride's cap. No ramp: a sport grows by its growth cap and then holds."""
    import plan_multi as pm

    del weeks
    fit = rules["fitness"]
    for sport, cap in fit["ceilings"].items():
        if float(cap) > 0:
            layout.ceilings[sport] = float(cap)
            layout.ceiling_notes[sport] = str(fit["notes"][sport])
    if "bike" in layout.inputs.sports:
        layout.long_caps.setdefault("bike", float(pm.MULTI_RULES["support_long_ride_s"]))


# --- the plan ---------------------------------------------------------------------------------------------------

def build(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES, *,
          what_if_runs: bool = True, born: Optional[dt.date] = None,
          history: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The fitness plan for `inputs` on `snap` as a JSON-ready dict (plan_engine.build_plan hands over): the
    coordinator's plan under fitness_rules, with `fitness` in place of `race` and `b_races`, its own feasibility,
    invariants and what-if variants."""
    import plan_multi as pm

    check_inputs(inputs)
    sp = split(inputs, snap, rules)
    fr = fitness_rules(rules, inputs, sp)
    planned_from, new = start_snapshot(inputs, snap, rules)
    plan = pm.build_combined(inputs, planned_from, fr, born=born, history=history)
    plan["_check"]["multi"].snap = snap   # the recorded weeks (plan_assess' history), not the run start
    plan["warnings"] = new + list(plan["warnings"])
    out = finish(plan, inputs, sp, fr)
    out["what_if"] = what_if(inputs, snap, out, rules, born, history) if what_if_runs else []
    return out


def start_snapshot(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any]
                   ) -> Tuple[pe.Snapshot, List[Dict[str, Any]]]:
    """The snapshot the plan is built from, and the warning that says so: a runner whose recent weeks (the mean
    of the last km0_weeks) are under run_start_km, none recorded too, starts at run_start_km a week (two runs of
    the easy minimum), as a new rider or swimmer starts at the planner's own start (warning sport_new). Under
    that, the run planner has no week to plan (a 3 km week holds no 4 km run), and the coordinator's own start
    for a new runner beside a race, 15 km a week, is more than a fitness plan asks of one."""
    n = int(rules["km0_weeks"])
    recent = [float(x) for x in list(snap.week_m)[-n:]]
    mean = math.fsum(recent) / len(recent) if recent else 0.0
    start = float(FITNESS_RULES["run_start_km"]) * 1000.0
    if "run" not in inputs.plan_sports or mean >= start:
        return snap, []
    said = {"id": "sport_new", "dates": [], "detail": (
        f"under {pe.km(pe.Meters(start)):g} km of running a week recorded ({pe.km(pe.Meters(mean)):g} km): the "
        f"runs start at {pe.km(pe.Meters(start)):g} km a week")}
    weeks = tuple([pe.Meters(start)] * int(rules["history_weeks"]))
    return dataclasses.replace(snap, week_m=weeks, week_runs=tuple([2] * len(weeks))), [said]


def finish(plan: Dict[str, Any], inputs: pe.PlanInputs, sp: Split, fr: Mapping[str, Any]) -> Dict[str, Any]:
    """The coordinator's plan as a fitness plan's answer: `fitness` in place of `race` and `b_races`, its own
    warnings, assumption, feasibility and invariants, the load cap's answer without B race fields, and the
    content_hash with the fitness rules' version."""
    plan.pop("race", None)
    plan.pop("b_races", None)
    mp = plan["_check"]["multi"]
    block = fitness_block(plan, inputs, sp, mp)
    out: Dict[str, Any] = {}
    for k, v in plan.items():   # `fitness` where a race plan has `race`
        out[k] = v
        if k == "rules_version":
            out["fitness"] = block
    out["warnings"] = pe._dedupe(list(out["warnings"]) + fitness_warnings(block, inputs, sp))
    # no race: the lead sport's planner still names the event it is sized for (a 60 km ride's duration)
    out["assumptions"] = [a for a in out.get("assumptions") or [] if a.get("id") not in RACE_ONLY_ASSUMPTIONS] \
        + assumptions(inputs, sp)
    out["missing"] = [m for m in out.get("missing") or [] if m not in RACE_ONLY_MISSING]
    out["feasibility"] = feasibility(block, out["warnings"])
    acwr = out.get("acwr")
    if isinstance(acwr, dict):   # the load cap's answer without its B race fields
        acwr = {k: v for k, v in acwr.items() if k != "b_races"}
        if isinstance(acwr.get("rules"), Mapping):
            acwr["rules"] = {k: v for k, v in acwr["rules"].items() if k != "b_race_minutes"}
        out["acwr"] = acwr
    out["content_hash"] = pe.content_hash(pe.RULES_VERSION, {**out["inputs"], "fitness_rules": FITNESS_RULES_VERSION},
                                          out["weeks"])
    inner = out["_check"]["invariants"]
    out["_check"]["invariants"] = lambda _plan, _rules, _as_built: invariants(
        inner(_plan, fr, _as_built), _plan, inputs, sp, mp)
    inv = [{k: v for k, v in x.items() if k != "problems"} for x in out["_check"]["invariants"](out, fr, True)]
    out["invariants"] = {"ok": all(x["ok"] for x in inv), "failed": [x for x in inv if not x["ok"]],
                         "checked": [x["id"] for x in inv if not x.get("not_enforced")],
                         "not_enforced": [{"id": x["id"], "detail": x["detail"]} for x in inv
                                          if x.get("not_enforced")],
                         "held": [{"id": x["id"], "days": len(x["held"]),
                                   "detail": "above the limit with nothing left to cut: " + "; ".join(x["held"][:5])}
                                  for x in inv if x.get("held")]}
    return out


def _sport_weeks(plan: Mapping[str, Any], sport: str) -> List[Tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """(week, {target, planned, long}) of every week but week 0 in the sport's unit: the runs' from the week's
    own target_km, planned_km and long_km, a ride's or swim's from its "sports" entry."""
    out: List[Tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    for w in plan["weeks"]:
        if w.get("kind") == "week0":
            continue
        if sport == "run":
            out.append((w, {"target": w.get("target_km"), "planned": w.get("planned_km"), "long": w.get("long_km")}))
            continue
        v = (w.get("sports") or {}).get(sport)
        if isinstance(v, Mapping):
            out.append((w, v))
    return out


def _in_unit(sport: str, value: float) -> float:
    """A ceiling (run and swim metres, bike seconds) in the unit the weeks show (km, min, m)."""
    if sport == "run":
        return float(pe.km(pe.Meters(value)))
    if sport == "bike":
        return float(pb.minutes(value))
    return float(int(round(value)))


def fitness_block(plan: Mapping[str, Any], inputs: pe.PlanInputs, sp: Split, mp: Any) -> Dict[str, Any]:
    """The answer's `fitness`: the target, the block and per sport the target (hours and the sport's unit), the
    recent hours, the start, what the block's weeks reach and the first week at the target (None: not in this
    block; then weeks_more, the fewest further weeks the growth cap and the deloads need)."""
    g = float(mp.rules["growth_max"])   # every sport's weekly growth cap (assign_targets_for)
    cadence = int(mp.rules["normal_weeks_before_deload"])
    by: Dict[str, Any] = {}
    for sport in pe_sport_order(inputs.plan_sports):
        target = _in_unit(sport, sp.ceiling[sport])
        rows = _sport_weeks(plan, sport)
        normal = [(w, v) for w, v in rows if w.get("kind") == "normal"]
        peak = max((float(v["target"] or 0.0) for _w, v in normal), default=0.0)
        start = _start_of(sport, mp)
        level = target - float(FITNESS_RULES["reached_slack"][sport]) - 1e-9
        reached = next((int(w["week"]) for w, v in normal if float(v["target"] or 0.0) >= level), None)
        if start is not None and start >= level:
            reached = 0   # at the target (or over it) before the block: it holds from week 1
        entry: Dict[str, Any] = {
            "target_hours": round(sp.hours[sport], 2), "unit": UNIT[sport], "target": target,
            "recent_hours": round(sp.recent[sport], 2), "start": start, "block_peak": peak,
            "reached_week": reached}
        fixed = fixed_cap(sport, mp.rules)
        if reached is None and fixed is not None and target > fixed + 1e-9:
            entry["capped_at"] = fixed   # no later block reaches the target either
            # 1.2.3 app test: a block that ends under the cap too says how far it is from the cap (the weeks
            # grow toward it), with the weeks more counted against it
            level = fixed - float(FITNESS_RULES["reached_slack"][sport]) - 1e-9
            if peak >= level or (start is not None and start >= level):
                level = 0.0   # the block reaches the cap: nothing more to say
        if reached is None and 0 < peak < level and _short_at_end(sport, mp):
            entry["held"] = True   # its days hold no more: no number of further weeks reaches the target
        elif reached is None and 0 < peak < level:
            normals = max(1, int(math.ceil(math.log(max(level / peak, 1.0)) / math.log(1.0 + g) - 1e-9)))
            entry["weeks_more"] = normals + (normals - 1) // cadence
        if reached is None:   # target_beyond_block's "its biggest week plans": what the sessions add up to
            entry["block_planned"] = max((float(v.get("planned") or 0.0) for _w, v in rows), default=0.0)
        by[sport] = entry
    end = block_end(inputs)
    weeks = [w for w in plan["weeks"] if w.get("kind") != "week0"]
    hours = [round(math.fsum(float(s.get("minutes") or 0.0) for s in w.get("sessions") or []) / 60.0, 1)
             for w in weeks]
    return {"rules": FITNESS_RULES_VERSION, "target_hours": inputs.target_hours, "split": sp.basis,
            "end_date": end.isoformat(), "weeks": len(weeks), "planned_hours": hours, "by_sport": by}


def _short_at_end(sport: str, mp: Any) -> bool:
    """The block's last normal week of `sport` placed less than its target and counts as that (its base, what
    the next normal week grows from, is under its target): the sport's days hold no more (one swim day and the
    longest swim the plan allows), so the growth cap is not what holds it and more weeks do not help. A week
    short only by a leftover under the sport's shortest session with a day still free counts at its target."""
    p = mp.planners.get(sport)
    last = next((w for w in reversed(getattr(p, "weeks", ())) if w.kind == "normal" and not w.history), None)
    if last is None:
        return False
    if sport == "run":
        return float(last.base) < float(last.target) - 100.0
    v = last.volumes.get(sport)   # a week that places its target has exactly that base (assign_targets_for)
    return v is not None and float(v.base) < float(v.target) - 1e-6


def fixed_cap(sport: str, rules: Mapping[str, Any]) -> Optional[float]:
    """The most a fitness plan plans of a sport in a week whatever the history, in the unit the weeks show; None
    without one. Swims: swim_week_max_m (12,000 m; plan_swim.ceiling_cap_m reads it from the block's rules). Runs
    and rides have no such limit: their ceilings come from the athlete's own recent weeks."""
    del rules
    return float(FITNESS_RULES["swim_week_max_m"]) if sport == "swim" else None


def pe_sport_order(sports: Sequence[str]) -> List[str]:
    return [s for s in plan_sports.SPORTS if s in sports]


def _start_of(sport: str, mp: Any) -> Optional[float]:
    p = mp.planners.get(sport)
    if p is None:
        return None
    b = p.basis()
    if sport == "run":
        return float(pe.km(pe.Meters(float(b["km0_m"]))))
    if sport == "bike":
        return float(pb.minutes(float(b["v0_s"])))
    return float(int(round(float(b.get("v0_m", b.get("v0_raw_m", 0.0))))))


def fitness_warnings(block: Mapping[str, Any], inputs: pe.PlanInputs, sp: Split) -> List[Dict[str, Any]]:
    """target_beyond_block: a sport whose target this block does not reach, with what it reaches and the fewest
    weeks more; target_at_start: a sport already at its target or over it (it holds its start, never less)."""
    out: List[Dict[str, Any]] = []
    del inputs
    for sport, e in block["by_sport"].items():
        noun = pe.CALENDAR_NOUN[sport]
        unit = e["unit"]
        capped = e.get("capped_at") is not None
        if capped:
            out.append({"id": "target_capped", "dates": [], "detail": (
                f"the {noun}s' target of {e['target']:g} {unit} a week ({round(sp.hours[sport], 1):g} h) is over "
                f"the most a fitness plan plans of them in a week, {e['capped_at']:g} {unit}: the {noun}s grow "
                f"toward that and hold there; give the other sports more of the hours (sport_hours)")})
        if e["reached_week"] is None and (not capped or e.get("weeks_more") or e.get("held")):
            # 1.2.3 app test: a capped sport whose block ends under the cap says it too, against the cap
            goal = (f"{e['capped_at']:g} {unit} a week, the most a fitness plan plans of them," if capped else
                    f"their target of {e['target']:g} {unit} a week ({round(sp.hours[sport], 1):g} h)")
            out.append({"id": "target_beyond_block", "dates": [block["end_date"]], "detail": (
                f"the {noun}s do not reach {goal} in this block: its biggest week plans "
                f"{e.get('block_planned', e['block_peak']):g} {unit}; "
                + (f"the {noun} days of the last weeks hold no more than they plan (volume_capped names the "
                   f"weeks and what holds them), so more weeks alone do not reach "
                   f"{'it' if capped else 'the target'}: another {noun} day a week leaves room" if e.get("held") else
                   f"each sport grows by its weekly growth cap and never past its own ceiling from your recent "
                   f"weeks, with a deload every {int(pe.RULES['normal_weeks_before_deload']) + 1}th week"
                   + (f"; at least {e['weeks_more']} more week(s) after it" if e.get("weeks_more") else "")
                   + ". Preview the plan again when the block ends: the next block starts from the weeks you did"))})
        elif e["reached_week"] == 0 and e["start"] is not None and e["start"] > e["target"]:
            out.append({"id": "target_at_start", "dates": [], "detail": (
                f"your recent {noun}s ({e['start']:g} {unit} a week) are already over the target's {noun} share "
                f"({e['target']:g} {unit}, {round(sp.hours[sport], 1):g} h): the plan holds your recent volume, "
                f"it never plans a normal week under the start")})
    return out


def assumptions(inputs: pe.PlanInputs, sp: Split) -> List[Dict[str, Any]]:
    """fitness_split: how the target hours were shared and the speed that turned each share into km or metres."""
    parts = []
    for sport in pe_sport_order(inputs.plan_sports):
        at = _pace(sport, sp.speed[sport])
        parts.append(f"{sport} {round(sp.hours[sport], 1):g} h = {_amount(sport, sp.ceiling[sport])}"
                     + (f" at {at} ({SPEED_FROM[sp.speed_from[sport]]})" if at else ""))
    how = {"given": " shared as you gave them", "even": " shared equally (no recent activity of the planned sports)",
           "history": f" shared by your recent weeks' hours per sport, no sport under "
                      f"{int(round(100 * float(FITNESS_RULES['split_min_share'])))}% or "
                      f"{float(FITNESS_RULES['sport_hours_min']):g} h", "single": ""}[sp.basis]
    return [{"id": "fitness_split", "detail": (
        f"{round(float(inputs.target_hours or 0.0), 1):g} h a week{how}: " + "; ".join(parts))}]


def feasibility(block: Mapping[str, Any], warnings: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """A fitness plan's verdict: feasible when every sport reaches its target in the block (or is at it),
    ambitious when one does not (the next block goes on) or a sport is new; never unrealistic: the plan only
    plans what the safety rules allow."""
    checks: List[Dict[str, Any]] = []
    for sport, e in block["by_sport"].items():
        checks.append({"id": "target_reached", "sport": sport, "level": "warn", "ok": e["reached_week"] is not None,
                       # 1.2.3 app test: a capped sport's limit is the cap the weeks grow toward, not its target
                       "value": e["block_peak"], "limit": min(e["target"], e.get("capped_at") or e["target"])})
    if any(w["id"] == "sport_new" for w in warnings):
        checks.append({"id": "base_min", "level": "warn", "ok": False, "value": None, "limit": None})
    failed = [c for c in checks if not c["ok"]]
    return {"verdict": "ambitious" if failed else "feasible", "checks": checks, "missing": []}


# --- invariants -----------------------------------------------------------------------------------------------

def invariants(inner: Sequence[Mapping[str, Any]], plan: Mapping[str, Any], inputs: pe.PlanInputs, sp: Split,
               mp: Any) -> List[Dict[str, Any]]:
    """The coordinator's invariants without the race-only ones (a taper, the peak long session's timing, the last
    quality session before the race, the B windows), then the fitness plan's own:
    fitness.no_race (no race or B race session, no taper, race or B week, phases base and build only, no session
    after end_date), fitness.block (the deload cadence of the block's own grid) and fitness.target (no week of a
    sport targets or plans more than the larger of its start and its share of the target)."""
    out = [dict(x) for x in inner
           if str(x["id"]).rsplit(".", 1)[-1] not in RACE_ONLY_INVARIANTS]
    end = block_end(inputs).isoformat()
    race: List[str] = []
    for w in plan["weeks"]:
        if w.get("kind") not in ("normal", "deload", "week0"):
            race.append(f"week {w.get('week')}: kind {w.get('kind')}")
        if w.get("kind") != "week0" and w.get("phase") not in ("base", "build"):
            race.append(f"week {w.get('week')}: phase {w.get('phase')}")
        for s in w.get("sessions") or []:
            if s.get("role") in ("race", "b_race") or str(s.get("key", "")).endswith(("-race", "-b")):
                race.append(f"{s.get('key')}: a race session")
            if str(s.get("date")) > end:
                race.append(f"{s.get('key')}: after the block's last day {end}")
    for k in ("race", "b_races", "race_pacing"):
        if k in plan:
            race.append(f"the answer has {k}")
    cad: List[str] = []
    run = 0
    limit = int(mp.rules["normal_weeks_before_deload"])
    for w in plan["weeks"]:
        if w.get("kind") == "week0":
            continue
        run = run + 1 if w.get("kind") == "normal" else 0
        if run > limit:
            cad.append(f"week {w.get('week')}: {run} normal weeks in a row")
    over: List[str] = []
    slack = {"run": 0.1, "bike": 5.0, "swim": 100.0}
    for sport in pe_sport_order(inputs.plan_sports):
        cap = max(_in_unit(sport, sp.ceiling[sport]), _start_of(sport, mp) or 0.0)
        for w, v in _sport_weeks(plan, sport):
            if w.get("history"):
                continue
            n = max(1, sum(1 for s in w.get("sessions") or [] if _sport_of(s) == sport))
            for name, value, eps in (("targets", v.get("target"), slack[sport]),
                                     ("plans", v.get("planned"), slack[sport] * n)):
                if value is not None and float(value) > cap + eps + 1e-6:
                    over.append(f"week {w.get('week')}: {name} {float(value):g} {UNIT[sport]} of {sport}, over "
                                f"{cap:g} {UNIT[sport]}")

    def item(rule: str, problems: List[str]) -> Dict[str, Any]:
        return {"id": rule, "ok": not problems, "detail": "; ".join(problems[:5]), "problems": problems}

    return out + [item("fitness.no_race", race), item("fitness.block", cad), item("fitness.target", over)]


def _sport_of(s: Mapping[str, Any]) -> str:
    return plan_sports.session_sport(s)


# --- what-if and assess ---------------------------------------------------------------------------------------

def what_if(inputs: pe.PlanInputs, snap: pe.Snapshot, base: Mapping[str, Any], rules: Mapping[str, Any],
            born: Optional[dt.date], history: Optional[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The variants of a fitness plan: the target what_if_hours lower and higher (the athlete's own split scaled
    with it), each with what the block then reaches per sport and its verdict. A variant the inputs' limits
    refuse is left out."""
    del base
    out: List[Dict[str, Any]] = []
    step = float(FITNESS_RULES["what_if_hours"])
    total = float(inputs.target_hours or 0.0)
    for name, hours in ((f"hours_minus_{step:g}", total - step), (f"hours_plus_{step:g}", total + step)):
        scaled = tuple((s, round(h * hours / total, 2)) for s, h in inputs.sport_hours) if total > 0 else ()
        other = dataclasses.replace(inputs, target_hours=round(math.fsum(h for _s, h in scaled), 2) if scaled
                                    else hours, sport_hours=scaled, overrides=())
        try:
            plan = build(other, snap, rules, what_if_runs=False, born=born, history=history)
        except pe.PlanError:
            continue
        out.append({"variant": name, "target_hours": other.target_hours,
                    "verdict": plan["feasibility"]["verdict"],
                    "by_sport": {s: {"unit": e["unit"], "target": e["target"], "block_peak": e["block_peak"],
                                     "reached_week": e["reached_week"]}
                                 for s, e in plan["fitness"]["by_sport"].items()},
                    "invariants_ok": bool(plan["invariants"]["ok"])})
    return out


def assess(inputs: pe.PlanInputs, snap: pe.Snapshot, rules: Mapping[str, Any] = pe.RULES) -> Dict[str, Any]:
    """plan_assess' numbers for a fitness plan: the target and its split, per sport the recorded history, the
    start and what the block would reach, and the verdict. No race field."""
    import plan_multi as pm

    check_inputs(inputs)
    missing: List[str] = []
    per_sport: Dict[str, Any] = {}
    block: Dict[str, Any] = {"rules": FITNESS_RULES_VERSION, "target_hours": inputs.target_hours,
                             "end_date": block_end(inputs).isoformat()}
    feas: Dict[str, Any] = {"verdict": "ambitious", "checks": [], "missing": []}
    notes: List[Dict[str, Any]] = []
    n: Optional[int] = None
    try:
        plan = build(inputs, snap, rules, what_if_runs=False)
        block, feas, notes = plan["fitness"], plan["feasibility"], plan["assumptions"]
        n = int(block["weeks"])
        mp = plan["_check"]["multi"]
        per_sport = {sport: {**{k: v for k, v in pm.sport_history(mp, sport).items() if k not in RACE_ONLY_HISTORY},
                             **entry} if sport in mp.planners else entry
                     for sport, entry in plan["summary"]["by_sport"].items()}
        missing = list(plan["missing"])
    except pe.PlanError as exc:
        missing.append(f"plan: {exc}")
    return {"kind": "plan_assessment", "rules_version": pe.RULES_VERSION, "fitness": block, "weeks": n,
            "per_sport": per_sport, "assumptions": notes, "acwr": snap.acwr, "feasibility": feas,
            "missing": sorted(set(missing + list(feas.get("missing") or [])))}
