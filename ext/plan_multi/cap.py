"""The combined load cap (rule 12) of a multisport plan: MultiPlan and its cuts."""

from __future__ import annotations

import dataclasses
import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import plan_bike as pb
import plan_engine as pe

from plan_multi.rules import MULTI_RULES, SPORT_ORDER
from plan_multi.layout import MultiLayout
from plan_multi.planners import SportPlanner


# --- the combined load cap (rule 12) ---------------------------------------------------------------------------


@dataclasses.dataclass
class _Cut:
    sport: str
    week: pe.Week
    session: pe.Session
    new: pe.Session


class MultiPlan:
    """A multisport plan as built: the planners, the shared week grid, the bricks and the combined load model."""

    def __init__(
        self,
        inputs: pe.PlanInputs,
        snap: pe.Snapshot,
        rules: Mapping[str, Any],
        planners: Dict[str, SportPlanner],
        layout: MultiLayout,
        preset_name: Optional[str],
    ) -> None:
        self.inputs, self.snap, self.rules = inputs, snap, rules
        self.planners = planners
        self.layout = layout
        self.preset = preset_name
        self.bricks: List[pe.Session] = []
        self.warnings: List[Dict[str, Any]] = []
        self.missing: List[str] = []
        self.assumptions: List[Dict[str, Any]] = []
        self.model: Optional[pe.LoadModel] = None
        self.held: List[Tuple[dt.date, float]] = []
        self.cuts: List[Dict[str, Any]] = []
        self.race: Optional[pe.Session] = None
        # 1.2: the plan's B windows (every B race some planned sport plans around) and their sessions, one each
        self.windows: List[pe.BWindow] = []
        self.b_sessions: List[pe.Session] = []
        # 1.2 overrides (apply_overrides): applied and refused, and the brick runs a rest removed (the load cap
        # still counts them as built, as each planner's cap_ghosts)
        self.applied: List[Dict[str, Any]] = []
        self.refused: List[Dict[str, Any]] = []
        self.applied_overrides: List[pe.Override] = []
        self.brick_ghosts: List[pe.Session] = []
        # each sport's placed volume per week before the edits (apply_overrides; pe.volume_after_passes)
        self.before_edits: Dict[str, Dict[dt.date, float]] = {}
        # each day's long (or easy) run or ride before the edits, by (day, role)
        self.before_long: Dict[str, Dict[Tuple[dt.date, str], Any]] = {}
        self.grid: List[pe.Week] = []

    # loads -------------------------------------------------------------------------------------------------
    def planner_of(self, s: pe.Session) -> SportPlanner:
        return self.planners[s.sport]

    def minutes(self, s: pe.Session) -> float:
        if s.key.endswith("-brick"):
            return float(pb.ride_seconds(s)) / 60.0  # a timed step: its seconds, as a ride's
        return self.planner_of(s).minutes(s)

    def load(self, s: pe.Session) -> float:
        model = self.model
        if model is None or not s.counts or s.history:
            return 0.0
        rate = model.lpm.get(s.sport, model.lpm.get("all"))
        return self.minutes(s) * rate if rate is not None else 0.0

    def all_sessions(self) -> List[Tuple[str, pe.Week, pe.Session]]:
        out: List[Tuple[str, pe.Week, pe.Session]] = []
        for sport, p in self.planners.items():
            for w in p.weeks:
                for s in w.sessions:
                    if s.sport == sport and s.role not in ("race", "b_race"):
                        out.append((sport, w, s))
        return out

    def day_loads(self) -> Dict[dt.date, float]:
        model = self.model
        if model is None:
            return {}
        loads: Dict[dt.date, float] = dict(model.actual)
        for d, v in model.fixed.items():
            loads[d] = loads.get(d, 0.0) + v
        today = self.snap.today
        counted: List[pe.Session] = []
        for sport, _w, s in self.all_sessions():
            # a session a reduce-only override changed counts as it was built (the planner's cap_as), so such an
            # override never makes the cap cut another session
            ctx = self.planners[sport].ctx
            built = ctx.cap_as.get(s.key) if ctx is not None else None
            counted.append(dataclasses.replace(built, date=s.date) if built is not None else s)
        for p in self.planners.values():  # and one it removed too (the planner's cap_ghosts)
            if p.ctx is not None:
                counted += [g for _gw, g in p.ctx.cap_ghosts.values() if g.sport == p.sport]
        for s in counted + self.bricks + self.brick_ghosts:
            if s.date > today:
                loads[s.date] = loads.get(s.date, 0.0) + self.load(s)
        rate = model.lpm.get("all")
        for bw in self.windows:  # 1.2: a B race's estimated minutes x the all-sport rate (plan_engine's rule)
            if bw.race.date > today and rate is not None:
                loads[bw.race.date] = (
                    loads.get(bw.race.date, 0.0) + pe.b_race_minutes(bw.race, model, self.rules) * rate
                )
        return loads

    def planned_near(self, day: dt.date) -> bool:
        """True when a planned session after today (any sport, a brick run, or one an edit removed, which the cap
        still counts as built) is in the acute window ending on `day`: a day the cap can act on. A day over the
        limit with none is the recorded load's, the calendar's or a B race's (acwr_unplanned), not a floor."""
        lo = day - dt.timedelta(days=int(self.rules["acwr"]["acute_days"]) - 1)
        today = self.snap.today
        dates = [s.date for _sp, _w, s in self.all_sessions() if s.counts and not s.history]
        dates += [s.date for s in self.bricks + self.brick_ghosts]
        dates += [
            g.date
            for p in self.planners.values()
            if p.ctx is not None
            for _gw, g in p.ctx.cap_ghosts.values()
            if g.sport == p.sport
        ]
        return any(today < d and lo <= d <= day for d in dates)

    # cuts --------------------------------------------------------------------------------------------------
    def _week_of(self, sport: str, start: dt.date) -> Optional[pe.Week]:
        return next((w for w in self.planners[sport].weeks if w.start == start), None)

    def _room_ok(self, p: SportPlanner, w: pe.Week, s: pe.Session, new: pe.Session) -> bool:
        a = self.rules["acwr"]
        planned = sum(p.measure(x) for x in w.sessions if x.counts and x.sport == p.sport)
        after = planned - p.measure(s) + p.measure(new)
        if after < float(a["min_keep_of_target"]) * (p.target(w) - pe.calendar_credit_of(w, p.sport)) - 1e-6:
            return False
        rest = [new if x is s else x for x in w.sessions]
        return p.easy_share_ok(rest) or not p.easy_share_ok(w.sessions)

    def best_cut(self, start: dt.date, day: dt.date) -> Optional[_Cut]:
        """The cut for `day` (in its week, rule 12's order): an easy session shorter (a strides run's easy body
        too, as a plan of runs only cuts it: owner's Claude-app test, 4), the largest load first (ties: run, bike,
        swim); then a quality session one rep shorter (runs and rides); then a reduced week's long session 5% of
        its week's target shorter. Each keeps its sport's floors, its week at least min_keep_of_target x its
        target and its easy share. A strides run is shortened, never dropped (down to the easy minimum), so a run
        week's q1_to_strides warning still names a strides run the plan has (pe.q1_strides_after_cuts is not
        needed here)."""
        a = self.rules["acwr"]
        cut_rules = MULTI_RULES["cut"]
        lo = day - dt.timedelta(days=int(a["acute_days"]) - 1)
        cands: List[Tuple[pe.Week, SportPlanner, pe.Session]] = []
        for sport in SPORT_ORDER:
            if sport not in self.planners:
                continue
            w = self._week_of(sport, start)
            if w is None:
                continue
            ctx = self.planners[sport].ctx
            for s in w.sessions:
                # never a session a reduce-only override changed (pe.cap_may_cut: the cap counts it as built)
                if s.sport == sport and ctx is not None and pe.cap_may_cut(s, ctx) and lo <= s.date <= day:
                    cands.append((w, self.planners[sport], s))

        def rank(item: Tuple[pe.Week, SportPlanner, pe.Session]) -> Tuple[float, int, str]:
            return (-self.load(item[2]), SPORT_ORDER.index(item[1].sport), item[2].key)

        steps = {
            "run": float(cut_rules["run_easy_m"]),
            "bike": float(cut_rules["bike_easy_s"]),
            "swim": float(cut_rules["swim_easy_m"]),
        }
        for w, p, s in sorted(cands, key=rank):
            if s.role in ("easy", "technique") or (s.role == "strides" and p.sport == "run"):
                new = p.shorter(s, steps[p.sport], p.easy_floor(s))
                if new is not None and self._room_ok(p, w, s, new):
                    return _Cut(p.sport, w, s, new)
        for w, p, s in sorted(cands, key=rank):
            if s.role in pe.QUALITY_ROLES + pb.QUALITY_ROLES and p.sport != "swim":
                new = p.fewer_reps(s)
                if new is not None and self._room_ok(p, w, s, new):
                    return _Cut(p.sport, w, s, new)
        for w, p, s in sorted(cands, key=rank):
            # a reduced week's long session only: a normal week's is what the next weeks' long-session step counts
            # from, and those weeks are already placed
            if s.role == "long" and w.kind != "normal":
                if p.ctx is not None and any(bw.race.date > s.date for bw in p.ctx.windows):
                    continue  # 1.2: a later long session's B-race limit (rule 7) counts from it as placed
                new = p.shorter(s, float(cut_rules["long_share"]) * p.target(w), p.long_floor(w, s))
                if new is not None and self._room_ok(p, w, s, new):
                    return _Cut(p.sport, w, s, new)
        return None

    def apply(self, cut: _Cut, day: dt.date, ratio: float) -> None:
        pe.apply_cut(cut.week, cut.session, cut.new, day, ratio, self.planners[cut.sport].measure)

    def combined_cap(self, grid: Sequence[pe.Week]) -> None:
        """Rule 12 over every sport: while the model is enforced and a day of a week (after today, before the
        race) is above the limit, the best cut for the highest such day; held when none is left. The days before
        the grid's first week (week 0: the rest of this week) too, cutting the planners' week-0 sessions (fuzz
        cluster D: ratios() and the acwr_cap check count them, so a runner's first easy rides of a triathlon, or a
        long calendar session of a low-volume athlete there, failed the check with no cut and no acwr_floor)."""
        model = self.model
        if model is None or not model.enforced:
            return
        limit = float(self.rules["acwr"]["max"])
        today, race = self.snap.today, self.inputs.race_date
        spans: List[Tuple[dt.date, List[dt.date]]] = []
        if grid and grid[0].start > today:
            start0 = pe.monday(today)
            spans.append(
                (
                    start0,
                    [d for d in pe.Week(0, start0, "base", "week0").days() if today < d < min(race, grid[0].start)],
                )
            )
        spans += [(g.start, [d for d in g.days() if today < d < race]) for g in grid]
        for start, days in spans:
            for _ in range(600):
                loads = self.day_loads()
                over = [
                    (d, r)
                    for d in days
                    for r in [pe.acwr_on(d, loads, self.rules)]
                    if r is not None and r > limit + 1e-9
                ]
                if not over:
                    break
                for d, r in sorted(over, key=lambda x: (-x[1], x[0])):
                    cut = self.best_cut(start, d)
                    if cut is not None:
                        self.apply(cut, d, r)
                        break
                else:
                    # owner's second live test F8: a day with no planned session in its window was held as a
                    # floor ("nothing left to cut"); it is acwr_unplanned now (multi_acwr), as in a plan of one sport
                    self.held += [x for x in over if self.planned_near(x[0])]
                    break

    def ratios(self) -> List[Tuple[dt.date, float]]:
        loads = self.day_loads()
        out = []
        d = self.snap.today + dt.timedelta(days=1)
        end = self.inputs.race_date
        if self.inputs.goal != "race":  # 1.2.2: a fitness plan's days end with its block, not at its horizon
            import plan_fitness

            end = plan_fitness.block_end(self.inputs) + dt.timedelta(days=1)
        while d < end:
            r = pe.acwr_on(d, loads, self.rules)
            if r is not None:
                out.append((d, r))
            d += dt.timedelta(days=1)
        return out
