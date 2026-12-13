"""The plan's weeks (plan_engine, rules 1-3 and 7): the multisport weekly-volume chain, Week and its phases, the
B-race windows, the skeleton, Context and the long-run limits.

Pure and standard library only; plan_engine re-exports every name here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_sports
from plan_engine.rules import (
    _floor_m,
    a_an,
    b_race_blocks,
    b_race_runs,
    EPS_M,
    Meters,
    monday,
    PlanError,
    RULES,
    week1_start,
)
from plan_engine.sessions import Paces, Session
from plan_engine.planners import _planner, by_distance, long_run_weekday
from plan_engine.inputs import BRace, FixedSession, Override, PlanInputs, Snapshot

if TYPE_CHECKING:
    from plan_engine.model import LoadModel


# --- multisport: one sport's weekly volume (v4) ---------------------------------------------------------------
# The shared weekly-volume pieces of the sports the run planner does not plan: SportWeek (Week.volumes) and
# assign_targets_for (the one weekly-volume chain of plan_swim's swims and plan_multi's rides).


@dataclasses.dataclass
class SportWeek:
    """v4: one week's volume of a sport other than the run planner's (plan_multi), in the sport's unit
    (plan_sports: "s" for a bike, "m" for a swim): the target, the long session's target, the long session the
    step counts from (normal week) or it scales (reduced week), and the base the next weeks grow from.
    review_cap, review_from: plan_review's accepted cap of the week in the review's unit (minutes for a ride,
    metres for a swim) and the review day: a rebuilt plan cuts the week's days after it to the cap
    (plan_sport_overrides.apply_review_cap), as Week.review_cap does for the runs.
    credit (1.2.0 app test): volume the week counts as placed though it is not (rule 2, no shortfall), as the
    run counts a calendar week's capacity: the share of the sport's days of the week the calendar took (a blocked
    date, a fixed session of the sport, a day on or before the day the plan opens) and a leftover under the
    sport's shortest session with a day of the sport still free. Without it one week the calendar emptied, or one
    leftover too small for another session, held every later week at what that week placed (its one long ride
    and nothing else, week after week)."""

    unit: str = "m"
    target: float = 0.0
    long_target: float = 0.0
    long_ref: float = 0.0
    base: float = 0.0
    review_cap: Optional[float] = None
    review_from: Optional[dt.date] = None
    credit: float = 0.0
    # D-cal (1.2.0 app test 1.5): the long target a long calendar session of the sport stands in for (part of
    # credit for a ride; the load cap's floor is min_keep_of_target x the target less it)
    cal_credit: float = 0.0
    # L1: what the week counts as placed for the chain but did not place or credit (the swims' metres the long swim
    # holds back): not what a deload after it stays under
    withheld: float = 0.0


def assign_targets_for(
    spec: plan_sports.SportSpec,
    weeks: Sequence["Week"],
    rules: Mapping[str, Any],
    *,
    start: float,
    ceiling: float,
    longest: float,
    race_date: dt.date,
    long_day: Callable[["Week"], dt.date],
    long_limit: Callable[["Week", float, float], float],
    window_factor: Callable[[dt.date], Optional[float]],
    place: Callable[["Week"], Tuple[float, int, float]],
    late_days: int,
    late_of_peak: float,
    new_step: Optional[float] = None,
    rounding: float = 100.0,
    round_target: Optional[Callable[[float], float]] = None,
    round_long: Optional[Callable[[float], float]] = None,
    late_cap: Optional[Callable[["Week"], Optional[float]]] = None,
    on_capped: Optional[Callable[["Week"], None]] = None,
    floor: float = 0.0,
    week_ceiling: Optional[Callable[["Week"], float]] = None,
) -> Optional[dt.date]:
    """Rule 2's weekly volumes and rule 3's long-session targets for one sport (Week.volumes[spec.sport]), with
    the same growth, deload, B-week, taper and race-week factors as the run's (assign_targets): a normal week
    grows from the last normal week's base by growth_max (a new sport: by new_step instead), never above
    `ceiling`; a deload x deload_factor of it, a B week by its days' window factors, the taper and race week of
    the peak (the race week pro rata to its days before the race, no long session). long_limit(week, target,
    step_ref) caps a normal week's long session; a reduced week scales the peak long session so far; within
    late_days of the race no long session above late_of_peak x the peak one. place(week) fills the week and
    gives (the volume it counts as placed, its sessions, its long session or 0). Returns the first week the
    ceiling held, or None.

    The one generic chain of every sport but the run (plan_swim, plan_bike through plan_multi). Hooks for a
    sport whose numbers round differently: round_target and round_long (default: down to `rounding` metres for
    a sport counted in metres, to the second otherwise), late_cap(week) (the late-long limit of the week, in
    place of late_of_peak x the peak long session; place() then gives 0 for a long session that must not move
    the step) and on_capped(week) (called on the first week the ceiling holds).

    floor (1.2.0 app test): rule 2's floor of the run (base_floor): a normal week's base is never under `floor`
    (at most the week's own target), so one week the calendar or a fallback emptied does not hold every later
    week far under the athlete's recent volume. The sports pass base_floor_of_km0 x their start.

    week_ceiling(week) (1.2.0 live test B4): a normal week's own ceiling under `ceiling` (a triathlon's ramp from
    the start to the peak, MultiLayout.week_ceiling), never under the last normal week's base, so the build
    spreads over the base and build weeks instead of reaching the peak in the first weeks and holding it."""
    growth = 1 + float(rules["growth_max"])
    last, peak, last_long, peak_long = float(start), 0.0, float(longest), 0.0
    capped: Optional[dt.date] = None
    # L1 (1.2.0 decision): what the week before placed and counts (place's `got`: the sessions and their credit,
    # the calendar's and the blocked days' share) when it was a normal week, else None; a deload stays under it
    prev_got: Optional[float] = None

    def rounded(value: float) -> float:
        return float(_floor_m(value, rounding)) if spec.unit == "m" else float(round(value))

    r_target = round_target or rounded
    r_long = round_long or rounded
    for w in weeks:
        sw = w.volumes.setdefault(spec.sport, SportWeek(unit=spec.unit))
        ref_long = peak_long if peak_long > 0 else float(long_limit(w, last, last_long))
        if late_cap is not None:
            late, cap_late = False, late_cap(w)
        else:
            late = (race_date - long_day(w)).days < late_days
            top = peak_long if peak_long > 0 else max(last_long, float(longest))
            cap_late = top * late_of_peak if late and top > 0 else None
        sw.long_ref = last_long if w.kind == "normal" else ref_long
        if w.kind == "normal":
            target = last + float(new_step) if new_step else last * growth
            over = target > ceiling
            if over:
                target = ceiling
            if week_ceiling is not None and not w.history:
                target = min(target, max(last, float(week_ceiling(w))))
            # 1.2.0 final review V2-3: the ceiling holds the first week whose target (after the ramp) is the
            # ceiling, not the first week growth alone would pass it (the ramp may hold that week far under it)
            if over and target >= ceiling - 1e-6 and capped is None:
                if on_capped is not None:
                    on_capped(w)
                capped = w.start
            target = r_target(target)
            long_t = float(long_limit(w, target, last_long))
        elif w.kind == "deload":
            w.factor = float(rules["deload_factor"])
            target, long_t = last * w.factor, ref_long * w.factor
            if prev_got is not None and not w.history:  # L1: lower than the normal week before it as placed
                target = min(target, max(0.0, prev_got - float(rounding)))
        elif w.kind == "b_race":
            factors = [window_factor(d) for d in w.days()]
            w.factor = sum(1.0 if f is None else f for f in factors) / 7.0
            target, long_t = last * w.factor, ref_long * w.factor
        elif w.kind == "taper":
            w.factor = float(rules["taper_factor"])
            target, long_t = (peak or last) * w.factor, ref_long * w.factor
        else:  # race week: pro rata to its days before the race, no long session
            w.factor = float(rules["race_week_factor"])
            target, long_t = (peak or last) * w.factor * (race_date - w.start).days / 7.0, 0.0
        long_t = min(long_t, target)
        if cap_late is not None:
            long_t = min(long_t, cap_late)
        sw.target, sw.long_target = r_target(target), r_long(long_t)
        got, n_got, placed_long = place(w)
        prev_got = float(got) - float(sw.withheld) if w.kind == "normal" else None
        if w.kind == "normal":
            if not (w.history and sw.base > 0):
                sw.base = sw.target if got >= sw.target - rounding * max(1, n_got) else min(sw.target, got)
                sw.base = max(sw.base, min(sw.target, float(floor)))
            last = sw.base
            peak = max(peak, sw.base)
            if placed_long > 0 and not late:
                last_long = placed_long
                peak_long = max(peak_long, placed_long)
    return capped


# --- the plan's skeleton: weeks, phases, B windows ------------------------------------------------------------


@dataclasses.dataclass
class Week:
    number: int
    start: dt.date
    phase: str  # base, build, peak, taper, race, b_race
    kind: str  # normal, deload, b_race, taper, race, week0
    target: Meters = Meters(0.0)
    long_target: Meters = Meters(0.0)
    # its long-run target as it would be without rule 3's gap (no step after a gap week; a reduced week: its
    # factor of the peak long run without the gap): rule 7's cut counts from it, so a blocked date that lowers a
    # long run rule 7 holds anyway raises no week
    long_full: Meters = Meters(0.0)
    factor: float = 1.0
    long_ref: Meters = Meters(
        0.0
    )  # normal week: the longest long run before it (the 2 km step); reduced week: the long run it scales
    base: Meters = Meters(0.0)  # normal week: the km the next weeks grow from (assign_targets)
    # normal week whose base rule 2's floor lifted: the base before it, what the reduced weeks scale (None: base)
    base_placed: Optional[Meters] = None
    acwr_from: Tuple[float, int] = (0.0, 0)  # (metres, sessions) before an ACWR cut (item 12), 0 without one
    acwr_held: bool = False  # item 12: a ratio stays above the cap and nothing is left to cut
    # item 12: what the cuts changed, key -> [role, metres before, metres now (0: dropped), date], and the first
    # (day, ratio) above the cap that made the week cut
    acwr_ops: Dict[str, List[Any]] = dataclasses.field(default_factory=dict)
    acwr_first: Optional[Tuple[dt.date, float]] = None
    b_cut: float = 0.0  # rule 7: metres a B-race long-run limit took off (not made up, no shortfall)
    # normal week of a multisport plan (release review RL-4): the metres its quality runs are shorter than the easy
    # runs their days would hold, counted toward its base as placed (quality_credit), never toward what deloads scale
    q_credit: float = 0.0
    # D-cal (1.2.0 app test 1.5): the long target the calendar's long run stands in for (no easy run takes it; the
    # load cap's floor is min_keep_of_target x the target less it)
    cal_credit: float = 0.0
    quality: Tuple[str, ...] = ()
    sessions: List[Session] = dataclasses.field(default_factory=list)
    # an existing plan rebuilt: a week that ended by today, the stored version's (raw: its JSON, answered as it
    # is); base_known: its base came with the stored plan (plan_basis), so the weeks after it grow from it
    history: bool = False
    raw: Optional[Dict[str, Any]] = None
    base_known: bool = False
    # plan_review's accepted cap of this week (plan_basis "cap_m", the days after "cap_from" cut to it): a rebuilt
    # week keeps it, and review_cut (the metres it took off) counts as planned, so the weeks after grow from the
    # week at its cut size
    review_cap: Optional[Meters] = None
    review_from: Optional[dt.date] = None
    # rules v5 (owner's decision 4): the easy runs a triathlon's week plans fewer than its free run days and km
    # would hold at the easy minimum (_easy_run_count; 0: none), for the warning fewer_run_days
    easy_runs_fewer: int = 0
    # rules v7 (1.2.4): the free run days of a week left without an easy run because its easy km split over them
    # would be under the easy minimum (fill_week; 0: none), for the warning fewer_run_days of every plan with runs
    # (a triathlon's one names them beside easy_runs_fewer's, plan_multi.fewer_run_days)
    easy_runs_merged: int = 0
    # rule 11: the easy and strides runs a blocked date took off this week, (date, role, metres), as the same
    # week without blocked dates has them (fill_week), for the warning blocked_run_dropped
    blocked_lost: List[Tuple[dt.date, str, float]] = dataclasses.field(default_factory=list)
    # the same week without blocked dates as filled (fill_week), and what the load cap would leave of each run
    # of blocked_lost there when it would cut it: its metres, 0.0 for a run it would drop (_lost_after_cap)
    blocked_dry: Optional[List["Session"]] = None
    blocked_capped: Dict[dt.date, float] = dataclasses.field(default_factory=dict)
    # rule 11: how the week's layout changed around a quality run of blocked_lost dropped with q2_dropped, by that
    # run's date (_quality_moves), said after it in blocked_run_dropped
    blocked_moves: Dict[dt.date, str] = dataclasses.field(default_factory=dict)
    review_cut: float = 0.0
    # v4: the other sports' volumes (plan_multi), sport -> SportWeek; written as "sports" only when not empty
    volumes: Dict[str, "SportWeek"] = dataclasses.field(default_factory=dict)

    @property
    def end(self) -> dt.date:
        return self.start + dt.timedelta(days=6)

    def days(self) -> List[dt.date]:
        return [self.start + dt.timedelta(days=i) for i in range(7)]

    @property
    def reduced(self) -> bool:
        return self.kind != "normal"


def phase_counts(n: int, rules: Mapping[str, Any] = RULES) -> Dict[str, int]:
    taper = 2 if n >= int(rules["taper_weeks"]["n_min_2"]) else 1
    peak = 2 if n >= int(rules["peak_weeks"]["n_min_2"]) else (1 if n >= int(rules["peak_weeks"]["n_min_1"]) else 0)
    rest = max(0, n - taper - peak)
    base = int(rest * float(rules["base_share_of_rest"]) + 0.5)
    return {"base": base, "build": rest - base, "peak": peak, "taper": taper}


@dataclasses.dataclass(frozen=True)
class BWindow:
    race: BRace
    mini: Tuple[dt.date, ...]
    recovery: Tuple[dt.date, ...]

    def factor(self, day: dt.date, rules: Mapping[str, Any]) -> Optional[float]:
        if day == self.race.date:
            return 0.0
        if day in self.mini:
            return float(rules["b_mini_factor"])
        if day in self.recovery:
            return float(rules["b_recovery_factor"])
        return None

    def days(self) -> Tuple[dt.date, ...]:
        return self.mini + (self.race.date,) + self.recovery


def b_windows(
    inputs: PlanInputs, first: dt.date, rules: Mapping[str, Any]
) -> Tuple[List[BWindow], List[Dict[str, Any]]]:
    out, warnings = [], []
    for b in sorted(inputs.b_races, key=lambda r: r.date):
        # only a B race in the A-race week itself (or before week 1) is not planned around; one in the taper
        # week is (its window may reach into the race week; the A taper does not move: b_race_in_taper)
        if not first <= b.date < monday(inputs.race_date):
            warnings.append(
                {
                    "id": "b_race_ignored",
                    "dates": [b.date.isoformat()],
                    "detail": "a B race before week 1 or in the A-race week is not planned around",
                }
            )
            continue
        if not any(b_race_blocks(b.kind, sport) for sport in inputs.sports):  # v4 (step E): D5
            warnings.append(
                {
                    "id": "b_race_other_sport",
                    "dates": [b.date.isoformat()],
                    "detail": f"{a_an(B_KIND_TEXT.get(b.kind, b.kind))} B race does not change the "
                    f"{'/'.join(inputs.sports)} sessions: a swim race shapes only the swims, a "
                    f"run, bike or triathlon race the runs and rides; it is not planned around, "
                    f"so block its date (blocked_dates) to keep that day free",
                }
            )
            continue
        mini_days = (rules.get("b_race_v4") or {}).get("mini_taper_days", {}).get(b.kind, rules["b_mini_taper_days"])
        mini = tuple(b.date - dt.timedelta(days=i) for i in range(int(mini_days), 0, -1))
        rec_days = int(rules["b_recovery_days"].get(b.kind, 6))
        recovery = tuple(b.date + dt.timedelta(days=i) for i in range(1, rec_days + 1))
        out.append(BWindow(b, mini, recovery))
        if b.kind == "tri_full":
            warnings.append(
                {
                    "id": "b_race_long_recovery",
                    "dates": [b.date.isoformat()],
                    "detail": f"a full-distance triathlon: {rec_days} easy days after it",
                }
            )
    return out, warnings


def b_races_answer(windows: Sequence[BWindow]) -> List[Dict[str, Any]]:
    """v4 (step E): the answer's "b_races" (each planned-around B race, its mini-taper and recovery days)."""
    return [
        {
            "date": w.race.date.isoformat(),
            "kind": w.race.kind,
            "mini_taper": [w.mini[0].isoformat(), w.mini[-1].isoformat()],
            "recovery": [w.recovery[0].isoformat(), w.recovery[-1].isoformat()],
        }
        for w in windows
    ]


def windows_for(windows: Sequence[BWindow], sport: str) -> List[BWindow]:
    """v4 (step E): the B windows that shape `sport`'s sessions in a plan of several sports (D5, b_race_blocks)."""
    return [w for w in windows if b_race_blocks(w.race.kind, sport)]


# The week kinds a deload is never placed directly before: a B week (it and its recovery are the easier week), and,
# rules v5 (1.2.2, owner's decision 2), the taper: the reduced week would be followed by the taper's reduced
# weeks, two or more in a row before the race. Such a week is a normal week, so the run of normal weeks before
# it may be one longer (deload_cadence, in every planner, allows it).
NO_DELOAD_BEFORE = ("b_race", "taper")


def skeleton(
    inputs: PlanInputs,
    today: dt.date,
    rules: Mapping[str, Any],
    first: Optional[dt.date] = None,
) -> Tuple[List[Week], List[BWindow], List[Dict[str, Any]]]:
    """The weeks from `first` (default: week 1 of a plan built today) to the race week."""
    if rules.get("fitness") is not None:  # 1.2.2: a fitness plan's block (no taper, peak or race week)
        return _planner("fitness").skeleton(inputs, today, rules, first)
    first = first or week1_start(today)
    last = monday(inputs.race_date)
    if inputs.race_date <= today or last < first:
        raise PlanError("race_date must be after the end of this week")
    n = (last - first).days // 7 + 1
    counts = phase_counts(n, rules)
    phases = (
        ["base"] * counts["base"]
        + ["build"] * counts["build"]
        + ["peak"] * counts["peak"]
        + ["taper"] * (counts["taper"] - 1)
        + ["race"]
    )
    windows, warnings = b_windows(inputs, first, rules)
    bdays = {d for w in windows for d in w.days()}
    weeks = []
    for i, phase in enumerate(phases):
        start = first + dt.timedelta(days=7 * i)
        days = {start + dt.timedelta(days=k) for k in range(7)}
        kind = "normal"
        if phase in ("taper", "race"):
            kind = phase
            if days & bdays:
                warnings.append(
                    {
                        "id": "b_race_in_taper",
                        "dates": [start.isoformat()],
                        "detail": "a B race or its recovery falls in the A taper, which does not move",
                    }
                )
        elif days & bdays:
            kind = "b_race"
            if phase == "peak":
                warnings.append(
                    {
                        "id": "b_race_in_peak",
                        "dates": [start.isoformat()],
                        "detail": "the B race or its recovery takes a peak week",
                    }
                )
        weeks.append(Week(i + 1, start, phase if kind != "b_race" else "b_race", kind))
    # Deloads: after 3 normal weeks; a B week counts as one, so a deload due just before it is skipped, and so
    # is one due in the week before the taper (NO_DELOAD_BEFORE).
    run = 0
    limit = int(rules["normal_weeks_before_deload"])
    for i, w in enumerate(weeks):
        if w.kind != "normal":
            run = 0
            continue
        nxt = weeks[i + 1].kind if i + 1 < len(weeks) else None
        if run >= limit and nxt not in NO_DELOAD_BEFORE:
            w.kind = "deload"
            run = 0
        else:
            run += 1
    return weeks, windows, warnings


# --- the plan --------------------------------------------------------------------------------------------------


@dataclasses.dataclass
class Context:
    inputs: PlanInputs
    snapshot: Snapshot
    rules: Mapping[str, Any]
    paces: Paces
    km0: Meters
    longest: Meters
    windows: List[BWindow]
    fixed: Dict[dt.date, List[FixedSession]]
    warnings: List[Dict[str, Any]]
    missing: List[str]
    peak_long: Meters = Meters(0.0)  # the longest long run placed >= 21 days out (before any override)
    # peak_long as it would be without rule 3's gap (no step after a gap week): rule 7's cut counts from it
    peak_full: Meters = Meters(0.0)
    load: Optional["LoadModel"] = None  # the planned-load model (item 12)
    all_weeks: List["Week"] = dataclasses.field(default_factory=list)  # week 0 and weeks 1.., as placed
    # rule 7's reference, frozen once the plan is built (before any override): (key, date, metres, peak-able)
    # of every long run, so an override that shortens an earlier long run never tightens a later limit
    built_longs: Optional[Tuple[Tuple[str, dt.date, float, bool], ...]] = None
    # an existing plan rebuilt (build_plan(born=...)): this week is planned from the day after this one, as it
    # was first planned; the days up to today are then the stored version's (the caller keeps them). None: today.
    opens_after: Optional[dt.date] = None
    # item 12: the plan as the ratio cap counts it after reduce-only overrides (_cap_sessions): key -> the
    # session before such an override changed it, and key -> (week, session) of the runs such an override removed
    cap_as: Dict[str, "Session"] = dataclasses.field(default_factory=dict)
    cap_ghosts: Dict[str, Tuple["Week", "Session"]] = dataclasses.field(default_factory=dict)
    # the overrides apply_overrides applied, in order (plan_tools stores only these with a plan version)
    applied_overrides: List[Override] = dataclasses.field(default_factory=list)
    # an existing plan rebuilt (build_plan(history=...)): the peak ceiling and biggest week of the plan as first
    # built (plan_ceiling; None: from this snapshot), and the stored version's session key of each day after today
    ceiling: Optional[Tuple[Meters, Meters]] = None
    # 1.2.0 app test: a multisport plan whose triathlon peak split lowered the run ceiling: what holds it (the
    # peak_capped warning says it instead of the run's own rule, which it does not apply)
    ceiling_note: Optional[str] = None
    keys_after: Dict[dt.date, str] = dataclasses.field(default_factory=dict)
    # a plan stored before plan_basis: the stored version's (kind, target km) of each week, which a past week's
    # base is derived from (_derived_base), and the first week plan_review changed (no derivation from it on)
    stored_targets: Dict[dt.date, Tuple[str, float]] = dataclasses.field(default_factory=dict)
    derive_until: Optional[dt.date] = None
    born: Optional[dt.date] = None  # the day the plan counts as first built (its week grid; plan_basis stores it)
    rebuilt: bool = False  # build_plan(history=...): invariants are merged_invariants'
    swim: Optional[Any] = None  # v4 (step C): a swim plan's plan_swim.SwimSetup (pool, threshold, speeds)
    # v4 multisport (step D): plan_multi's week layout when another sport shares the days (None: a single-sport
    # plan, every rule as before). It fixes the long and quality days per week (place_week) and which days are
    # still free for an easy session (open_day: at most 2 sessions a day, one per sport).
    layout: Optional[Any] = None
    # D-long (owner's Claude-app test): a triathlon's run leg. long_need: the most its long run needs for the
    # race (the leg, at most max_long_m and the long run's time cap), which the history floor never passes;
    # long_share_max: the long run's largest share of its week (rules tri_long_share_max). None: a plan alone.
    long_need: Optional[Meters] = None
    long_share_max: Optional[float] = None

    def window_factor(self, day: dt.date) -> Optional[float]:
        for w in self.windows:
            f = w.factor(day, self.rules)
            if f is not None:
                return f
        return None

    def b_race_on(self, day: dt.date) -> Optional[BRace]:
        return next((w.race for w in self.windows if w.race.date == day), None)

    def fixed_hard(self, day: dt.date) -> bool:
        return any(f.hard or f.long for f in self.fixed.get(day, ()))

    def fixed_run(self, day: dt.date) -> bool:
        return any(f.sport == "run" for f in self.fixed.get(day, ()))

    def open_day(self, day: dt.date) -> bool:
        """A run day of the plan, blocked or not."""
        i = self.inputs
        return (
            day.weekday() in i.run_days
            and day.weekday() not in i.rest_days
            and not self.fixed_run(day)
            and day != i.race_date
            and self.b_race_on(day) is None
            and (self.opens_after or self.snapshot.today) < day < i.race_date
            and (self.layout is None or self.layout.easy_ok("run", day))
        )

    def runnable(self, day: dt.date) -> bool:
        return self.open_day(day) and day not in self.inputs.blocked_dates

    def event_hard(self, day: dt.date) -> bool:
        """Hard-or-long days the plan does not place: fixed sessions and the races."""
        return self.fixed_hard(day) or day == self.inputs.race_date or self.b_race_on(day) is not None


def long_time_cap(paces: Paces, rules: Mapping[str, Any], slowdown: float = 0.0) -> Optional[Meters]:
    """long_max_s (3 h; a 10K 1:45, a 5K 1:30) at the long band's slow edge: the slower of 0.70 x LT and the
    slow edge of the band the plan shows (the marathon prediction may anchor it, MP may hold its fast end), at
    that pace or at the pace as shown (whole seconds per km), whichever is slower. So a long run fits its cap
    when run at the slow edge the answer shows (1.2.0 app test: a 10K's 17.7 km at an anchored 6:04/km was
    1:47, over 1:45, as the cap read 0.70 x LT, 5:57/km). From the LT speed even when the band itself is
    outside the speed limits (a slow runner keeps the cap). None without an LT speed. `slowdown`: the plan's
    easy_band_slowdown (plan_review A4), whose long band the answer shows that much slower: the cap reads that
    slow edge, so a long run fits long_max_s at the band shown (1.2.0 app test: A4 kept the long run's km and
    its minutes at the slower band's slow edge went over the cap)."""
    lt = paces.lt
    if lt is None:
        return None
    if slowdown:
        paces = Paces(lt, paces.mp, paces.rules, slowdown, paces.anchored, paces.mp_estimate)
    slow = lt * float(rules["bands_of_lt"]["long"][0])
    raw = paces.raw_band("long")
    if raw is not None:
        slow = min(slow, raw[0])
    pace_s = max(1000.0 / slow, float(round(1000.0 / round(slow, 3))))
    return Meters(float(rules["long_max_s"]) * 1000.0 / pace_s)


def long_floor(ctx: Context) -> Meters:
    """Rule 3's history floor: the longest run of the last 8 weeks; a triathlon's run leg never more than what
    the race needs (Context.long_need, D-long: a 70.3 triathlete whose longest recent run was well over the
    half's 21.1 km had every long run at it, the whole plan long, at most of the week's run km)."""
    if ctx.long_need is None:
        return ctx.longest
    return Meters(min(float(ctx.longest), float(ctx.long_need)))


def long_room(ctx: Context, target: float) -> float:
    """Rule 3's share part of a normal week's long run: the larger of long_share x the week's km and the history
    floor (long_floor); a triathlon's run (D-long) never over max(long_share, tri_long_share_max) x the week."""
    room = max(ctx.inputs.long_share * float(target), float(long_floor(ctx)))
    if ctx.long_share_max is not None:
        room = min(room, max(ctx.inputs.long_share, ctx.long_share_max) * float(target))
    return room


def long_step_start(ctx: Context) -> Meters:
    """Rule 3: the long run the first +2 km step counts from: the longest run of the last 8 weeks (a triathlon's
    run: long_floor), never under the easy minimum (no recorded long run, or a short one, would start the long
    runs under the shortest run the plan plans, and a long run under it is not planned)."""
    return Meters(max(float(long_floor(ctx)), float(ctx.rules["easy_min_km"]) * 1000.0))


def long_cap(ctx: Context, target: Meters, last_long: Meters, step: Optional[float] = None) -> Meters:
    """Rule 3's cap of a normal week's long run; `step` 0: the first normal week after a gap (no growth)."""
    r = ctx.rules
    step_m = float(r["long_step_m"]) if step is None else step
    caps = [long_room(ctx, target), last_long + step_m, max_long_m(ctx)]
    t = long_time_cap(ctx.paces, r, ctx.inputs.easy_band_slowdown)
    if t is not None:
        caps.append(t)
    return Meters(min(caps))


def late_long_limit(
    ctx: Context, day: dt.date, weeks: Optional[Sequence[Week]] = None, skip: Optional[Session] = None
) -> Optional[Meters]:
    """Rule 3: the most a long run on `day` may be when `day` is within 21 days of the A race, else None.
    0.80 x the peak long run; before one (ctx.peak_long 0: no normal week's long run >= 21 days out), 0.80 x
    the longest long run so far: the longest placed before `day` (in `weeks`, default the plan so far; `skip`
    left out) or the longest run of the last 8 weeks, whichever is longer (the long-run step starts from it
    too, and a late long run itself never sets it: it is already under 0.80 x it). None when both are 0."""
    r = ctx.rules
    if (ctx.inputs.race_date - day).days >= int(r["late_long_days"]):
        return None
    ref = float(ctx.peak_long)
    if ref <= 0:
        ref = max(
            [
                float(s.distance)
                for w in (ctx.all_weeks if weeks is None else weeks)
                for s in w.sessions
                if s.role == "long" and s.date < day and s is not skip
            ]
            + [float(ctx.longest)]
        )
    if ref <= 0:
        return None
    return Meters(ref * float(r["late_long_of_peak"]))


def late_full_limit(ctx: Context, day: dt.date) -> Optional[Meters]:
    """late_long_limit for the long run without rule 3's gap (Week.long_full): 0.80 x the peak long run as it
    would be without the gap (ctx.peak_full), so a blocked date that lowers the peak moves no km to the easy
    runs of a late week; late_long_limit itself otherwise."""
    cap = late_long_limit(ctx, day)
    if cap is None or ctx.peak_long <= 0 or ctx.peak_full <= ctx.peak_long + EPS_M:
        return cap
    return Meters(float(ctx.peak_full) * float(ctx.rules["late_long_of_peak"]))


def _longs(weeks: Sequence[Week], ctx: Context) -> Tuple[Tuple[str, dt.date, float, bool], ...]:
    """(key, date, metres, peak-able) of every long run in `weeks`; peak-able: in a normal week, 21 days or
    more before the A race (rule 3's peak long run)."""
    late = int(ctx.rules["late_long_days"])
    return tuple(
        (s.key, s.date, float(s.distance), w.kind == "normal" and (ctx.inputs.race_date - s.date).days >= late)
        for w in weeks
        for s in w.sessions
        if s.role == "long"
    )


def b_long_ref(ctx: Context, day: dt.date, weeks: Sequence[Week], skip: Optional[Session] = None) -> float:
    """Rule 7's long-run reference on `day`, rule 3's peak long run as the plan is built: the longest long run
    of a normal week 21 days or more before the A race placed before `day` (`skip` left out); before one, the
    longest run so far (the longest of the last 8 weeks or a long run placed before `day`). From the plan as
    built (ctx.built_longs) once there is one, else from `weeks`, so the engine and check_invariants agree."""
    longs = ctx.built_longs if ctx.built_longs is not None else _longs(weeks, ctx)
    before = [(m, peak) for key, d, m, peak in longs if d < day and (skip is None or key != skip.key)]
    top = max((m for m, peak in before if peak), default=0.0)
    if top > 0:
        return top
    return max([m for m, _p in before] + [float(ctx.longest)])


def b_last_long(ctx: Context, race_day: dt.date, weeks: Sequence[Week], skip: Optional[Session] = None) -> float:
    """The last long run before `race_day` in `weeks` as they are now (`skip` left out), in metres; before
    any, the longest run of the last 8 weeks. Rule 7's reference after a half-distance triathlon: from the
    plan's real sequence, so an override that shortens that long run lowers the first one after it too."""
    before = [s for w in weeks for s in w.sessions if s.role == "long" and s.date < race_day and s is not skip]
    if not before:
        return float(ctx.longest)
    return float(max(before, key=lambda s: (s.date, s.key)).distance)


def b_first_long_day(ctx: Context, bw: BWindow) -> dt.date:
    """Rule 7: the first long-run day after a B race (the long-run weekday, rule 6) that its kind allows a long
    run on: the first one after its recovery days, and 10 or more days after a full-distance triathlon."""
    return first_long_day_after(ctx.rules, bw, long_run_weekday(ctx.inputs))


def first_long_day_after(rules: Mapping[str, Any], bw: BWindow, long_wd: int) -> dt.date:
    """b_first_long_day with the rules and the long-run weekday given (a stored plan: stored_run_steps)."""
    b = bw.race
    gap = max(1, int(rules["b_race"]["long_after_min_days"][b.kind]))
    first = max(b.date + dt.timedelta(days=gap), (bw.recovery[-1] if bw.recovery else b.date) + dt.timedelta(days=1))
    return first + dt.timedelta(days=(long_wd - first.weekday()) % 7)


def b_window_side(rules: Mapping[str, Any], bw: BWindow, day: dt.date, long_wd: int) -> Optional[str]:
    """Rule 7's dates for a long run on `day` around the B race of `bw` (b_long_limit's and b_long_reason's
    windows): "before" 5-13 days before a B race that races a run (b_race_runs), "after" after the race up to
    the day after its first long-run day after it (b_first_long_day; it may move a day), None outside both."""
    lo, hi = (int(x) for x in rules["b_race"]["long_before_days"])
    before = (bw.race.date - day).days
    if lo <= before <= hi and b_race_runs(bw.race.kind):
        return "before"
    if before < 0 and day <= first_long_day_after(rules, bw, long_wd) + dt.timedelta(days=1):
        return "after"
    return None


def b_long_limit(
    ctx: Context, day: dt.date, weeks: Optional[Sequence[Week]] = None, skip: Optional[Session] = None
) -> Tuple[Optional[Meters], Optional[BRace]]:
    """Rule 7 for a long run on `day`: (the most it may be, or None; the B race it is too soon after, or None).
    A long run 5-13 days before a B race that races a run (b_race_runs: a run B race or a triathlon, not a bike
    one): <= 0.70 x b_long_ref; the first long run after a B race, the one of
    its first long-run day after the recovery days (b_first_long_day; it may move a day: up to the day after
    it), whether or not a long run is placed that day: <= 0.70 x it (0.60 after a full-distance triathlon); a full-distance triathlon's
    long runs under 10 days after it are easy runs (the B race is returned), its first long-run day the first
    one 10 or more days after it; after a half-distance triathlon also <= 0.75 x the last long run before the
    race (b_last_long). Dates only, so the cap always ends and a rebuild applies it the same way; `weeks`
    (default the plan so far, `skip` left out) give the references."""
    br = ctx.rules["b_race"]
    weeks = ctx.all_weeks if weeks is None else weeks
    long_wd = long_run_weekday(ctx.inputs)
    limit: Optional[Meters] = None
    soon: Optional[BRace] = None
    ref: Optional[float] = None
    for bw in ctx.windows:
        b = bw.race
        before = (b.date - day).days
        side = b_window_side(ctx.rules, bw, day, long_wd)
        if side == "before":
            f = float(br["long_before_of_peak"])
        elif side == "after":
            f = float(br["long_after_of_peak"][b.kind])
            if soon is None and -before < int(br["long_after_min_days"][b.kind]):
                soon = b
            of_last = (br.get("long_after_of_last") or {}).get(b.kind)
            if of_last is not None:  # a half-distance triathlon: <= 0.75 x the last long run before it
                last = b_last_long(ctx, b.date, weeks, skip)
                if last > 0:
                    cap = last * float(of_last)
                    limit = Meters(cap if limit is None else min(limit, cap))
        else:
            continue
        if ref is None:
            ref = b_long_ref(ctx, day, weeks, skip)
        if ref > 0:
            limit = Meters(ref * f if limit is None else min(limit, ref * f))
    return limit, soon


B_KIND_TEXT = {
    "tri_full": "full-distance triathlon",
    "tri_half": "half-distance triathlon",
    "tri_olympic": "olympic triathlon",
    "tri_sprint": "sprint triathlon",
    "run": "run",
    "bike": "bike",
    "swim": "swim",
}


def b_long_reason(ctx: Context, day: dt.date) -> str:
    """The B race rule 7 holds a long run on `day` for, as warning text ("6 days before the bike B race on
    2027-02-13", "the first long run after the run B race on 2028-02-06"): of the B races that limit the day
    (b_long_limit's windows), the one with the smaller share of the peak; "" when none does. 1.2.0 app test: a 10K
    plan's long runs 13 and 6 days before its bike B race read "held around a B race" beside a swim B race (not
    planned around, D5), and were taken for the swim race's."""
    br = ctx.rules["b_race"]
    long_wd = long_run_weekday(ctx.inputs)
    best: Optional[Tuple[float, str]] = None
    for bw in ctx.windows:
        b = bw.race
        before = (b.date - day).days
        what = f"{B_KIND_TEXT.get(b.kind, b.kind)} B race on {b.date.isoformat()}"
        side = b_window_side(ctx.rules, bw, day, long_wd)
        if side == "before":
            f, text = float(br["long_before_of_peak"]), f"{before} days before the {what}"
        elif side == "after":
            f, text = float(br["long_after_of_peak"][b.kind]), f"the first long run after the {what}"
        else:
            continue
        if best is None or f < best[0]:
            best = (f, text)
    return best[1] if best is not None else ""


def easy_cap(paces: Paces, rules: Mapping[str, Any]) -> Meters:
    """The longest easy run: 14 km, or 74 minutes at the middle of the easy band when that is shorter."""
    cap = float(rules["easy_max_km"]) * 1000.0
    mid = paces.mid("easy")
    if mid is not None:
        cap = min(cap, mid * float(rules["easy_max_min"]) * 60.0)
    return Meters(cap)


def peak_ceiling(
    snap: Snapshot, km0: Meters, rules: Mapping[str, Any], distance: str = "marathon"
) -> Tuple[Meters, Meters]:
    """(ceiling, biggest week): no weekly target above max(1.3 x the biggest full week of the last 8 weeks,
    km0 + 25 km); a half marathon's own numbers (rules "by_distance") are lower."""
    pc = by_distance(rules, distance, "peak_ceiling")
    biggest = Meters(max(list(snap.week_m)[-int(rules["history_weeks"]) :], default=0.0))
    return Meters(max(float(pc["of_max_week"]) * biggest, km0 + float(pc["over_km0_km"]) * 1000.0)), biggest


def plan_ceiling(ctx: "Context", rules: Optional[Mapping[str, Any]] = None) -> Tuple[Meters, Meters]:
    """peak_ceiling of the plan: a rebuilt plan keeps the one it was first built with (ctx.ceiling), so the
    weeks it planned itself and the athlete then ran never raise it."""
    if ctx.ceiling is not None:
        return ctx.ceiling
    return peak_ceiling(ctx.snapshot, ctx.km0, ctx.rules if rules is None else rules, ctx.inputs.rules_distance)


def max_long_m(ctx: "Context") -> Meters:
    """The longest long run the inputs and the race distance allow (max_long_km, at most the distance's own)."""
    return Meters(
        min(float(ctx.inputs.max_long_km), float(by_distance(ctx.rules, ctx.inputs.rules_distance, "max_long_km")))
        * 1000.0
    )
