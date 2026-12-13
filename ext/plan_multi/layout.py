"""The multisport week layout: MultiLayout (one class, moved whole; listed in scripts/ci-structure.json), FreeWeek and lay_out_weeks."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import itertools
import math
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

import plan_bike as pb
import plan_engine as pe
import plan_ride as pr
import plan_sports
import plan_tri

from plan_multi.rules import MULTI_RULES, _defaulted


# --- the week layout ---------------------------------------------------------------------------------------------


class FreeWeek(pe.PlanError):
    """A week had no layout at all after weeks before it were laid out under max_hard_days_in_a_row (D-hard):
    those weeks (`weeks`, their Mondays) are laid out again without the limit (lay_out_weeks). A PlanError with
    the week's reason where nothing catches it."""

    __module__ = "plan_multi"  # log lines name it module.Class (log_privacy): the same in every file of the package

    def __init__(self, message: str, weeks: Tuple[dt.date, ...]) -> None:
        super().__init__(message)
        self.weeks = weeks


def lay_out_weeks(make: Callable[[Set[dt.date]], "MultiLayout"]) -> "MultiLayout":
    """make(free_weeks), again with weeks freed of max_hard_days_in_a_row (FreeWeek) for each week that had no
    layout: the week before it, then every week before it; so the limit never fails a plan the weeks laid out
    without it fit (PlanError then, as before D-hard). D-hard: a deload laid its long swim on Sunday to keep
    Monday off the weekend's long ride and long run, and the next week, whose only swim day for the long swim
    was Monday, had none: the plan failed no_week_layout."""
    free: Set[dt.date] = set()
    while True:
        try:
            return make(free)
        except FreeWeek as e:
            free.update(e.weeks)


def long_pair_allowed(i: pe.PlanInputs) -> bool:
    """The plans whose long ride and long run may be on adjacent days, the long ride first (plan_tri's long_pair,
    the one exception to the hard-day spacing): a triathlon, and (1.2.2, owner's decision 6) a fitness plan that
    schedules runs and rides, so its default long ride is on Saturday before Sunday's long run and not midweek.
    A race plan with a supporting sport keeps its long sessions a day apart."""
    return i.sport == "tri" or (i.goal != "race" and {"run", "bike"} <= set(i.sports))


def run_first_given(i: pe.PlanInputs, brick: bool) -> bool:
    """A triathlon whose athlete chose a long_run_day the day before the long ride's day they gave (long_ride_day,
    or brick_day in a brick week): the long pair may then be the long run, then the long ride (with its brick),
    as asked (warning long_run_before_ride); the default layout is the long ride, then the long run."""
    ride = i.brick_day if brick and i.brick_day is not None else i.long_ride_day
    return i.sport == "tri" and ride is not None and i.long_run_day + 1 == ride


class MultiLayout:
    """The week layouts of a multisport plan and the day book every planner reads while it places (the
    pe.Context.layout / BikePlan / plan_swim hooks): which day holds each sport's long and quality sessions,
    and which days are still free for an easy session of a sport (at most 2 sessions a day counting the
    calendar, the sessions placed so far and the layout's slots of the sports still to place; one per sport).

    B races (1.2): sport_weeks holds each sport's own week grid (its B weeks are those of the B races that shape
    it, D5) and windows each sport's B windows. A sport's long and quality slots never go on its window days,
    its B weeks plan no quality session, and every B race of the plan is a calendar session on its day (a
    triathlon one as a brick: no hard session of any sport the day before or after)."""

    def __init__(
        self,
        inputs: pe.PlanInputs,
        snap: pe.Snapshot,
        weeks: Sequence[pe.Week],
        quality: Mapping[str, int],
        preset_name: Optional[str],
        opens_after: dt.date,
        no_long: Iterable[str] = (),
        sport_weeks: Optional[Mapping[str, Sequence[pe.Week]]] = None,
        windows: Optional[Mapping[str, Sequence[pe.BWindow]]] = None,
        b_races: Sequence[pe.BRace] = (),
        soft_weeks: Optional[Mapping[str, Iterable[dt.date]]] = None,
        soft_quality: Optional[Mapping[str, Iterable[dt.date]]] = None,
        past: Sequence[pe.Week] = (),
        first_opens: Optional[dt.date] = None,
        technique_weeks: Optional[Mapping[str, Iterable[dt.date]]] = None,
        quality_cap: Optional[Mapping[str, Mapping[dt.date, int]]] = None,
        hard_counts: Optional[Mapping[str, Mapping[dt.date, int]]] = None,
        free_weeks: Iterable[dt.date] = (),
    ) -> None:
        self.inputs = inputs
        # D-hard: the weeks laid out without max_hard_days_in_a_row from the start (lay_out_weeks: a week whose
        # layout under the limit left the next week none at all, even without the limit)
        self.free_weeks: Set[dt.date] = set(free_weeks)
        # 5.1 (owner's Claude-app test): the hard quality sessions each week's kinds give a sport's planner (the
        # run's assign_quality: a base week of strides and one threshold run holds one): the layout gives the
        # sport no more hard slots than that, so the day it could not fill goes to another sport's session
        self.hard_counts: Dict[str, Dict[dt.date, int]] = {s: dict(d) for s, d in (hard_counts or {}).items()}
        # owner's second live test (N1): the most quality sessions of a sport a week holds, where its planner
        # placed fewer on the slots an earlier layout gave it (a ride too small beside the long ride): the slot
        # it could not fill is no hard day of the layout, so another sport's quality session may take it
        self.quality_cap: Dict[str, Dict[dt.date, int]] = {s: dict(d) for s, d in (quality_cap or {}).items()}
        # an anchored rebuild: the day the plan was first built opened after (first_opens); its weeks over by today
        # (past) and its current week are laid out again as then, only for the turns' state (_turn_state), so the
        # quality run and swim keep their turns where the stored plan had them
        self.first_opens = opens_after if first_opens is None else first_opens
        # the weeks whose quality kinds for a sport hold no hard session but still take its slot (a triathlon's
        # base-week technique swim): such a week never takes a turn from another sport's hard session (turn_order)
        self.soft_quality: Dict[str, Set[dt.date]] = {s: set(ds) for s, ds in (soft_quality or {}).items()}
        # 1.2.0 final review V1-3: the weeks whose quality kinds for a sport are a technique swim only, which the
        # swim planner places on any free swim day with or without the layout's slot: a slot stepped down there
        # takes nothing away, so quality_reduced does not count the week
        self.technique_weeks: Dict[str, Set[dt.date]] = {s: set(ds) for s, ds in (technique_weeks or {}).items()}
        # the weeks whose quality kinds for a sport are no hard session (a run base week's strides): no hard slot
        self.soft_weeks: Dict[str, Set[dt.date]] = {s: set(ds) for s, ds in (soft_weeks or {}).items()}
        self.sport_weeks: Dict[str, Dict[dt.date, pe.Week]] = {
            s: {w.start: w for w in ws} for s, ws in (sport_weeks or {}).items()
        }
        self.windows: Dict[str, List[pe.BWindow]] = {s: list(ws) for s, ws in (windows or {}).items()}
        self.window_days: Dict[str, Set[dt.date]] = {
            s: {d for bw in ws for d in bw.days()} for s, ws in self.windows.items()
        }
        self.b_races = tuple(b_races)
        self.no_long = set(no_long)  # sports whose planner never has a long session (a sprint's swim)
        self.snap = snap
        self.preset = preset_name
        self.quality = dict(quality)
        self.opens_after = opens_after
        self.sports = tuple(s for s in plan_tri.TRI_SPORTS if s in inputs.sports)
        self.layouts: Dict[dt.date, plan_tri.WeekLayout] = {}
        # 1.2.3 review (E4): each week with blocked dates laid out as if nothing were blocked (_free_layout), for
        # the run planner's dry week of blocked_run_dropped (without_blocked); never a placed session's layout
        self.free_layouts: Dict[dt.date, Optional[plan_tri.WeekLayout]] = {}
        # each laid-out week's (brick, the hard sessions of the Sunday before) as its search had them
        # (counterfactual_slots)
        self.searched: Dict[dt.date, Tuple[bool, Tuple[plan_tri.FixedSession, ...]]] = {}
        self.brick_min: Dict[dt.date, int] = {}
        self.week_quality: Dict[dt.date, Dict[str, int]] = {}
        # the slots a week's sport had before quality_cap held it (quality_not_kept counts them)
        self.size_capped: Dict[str, Dict[dt.date, int]] = {}
        self.reduced: Dict[str, List[str]] = {}
        # every week a sport's count stepped down in: week -> (the count asked, the sessions fewer), for the
        # numbers quality_reduced says; given_reduced: the weeks a supporting sport's count the athlete gave
        # stepped down so the race's own sport kept one quality session (rules v5, _search)
        self.reduced_by: Dict[str, Dict[str, Tuple[int, int]]] = {}
        self.given_reduced: Dict[str, List[str]] = {}
        # the quality_reduced warnings given_reduced said, per sport: build_combined recounts them from the
        # sessions placed (_recount_given_reduced)
        self.given_said: Dict[str, Dict[str, Any]] = {}
        self.long_dropped: Dict[str, List[str]] = {}
        self.b_long_dropped: Dict[str, List[str]] = {}  # 1.2: the same in a B race's weeks
        self.support_long_dropped: Dict[str, List[str]] = {}  # a supporting sport's long session yielded
        self.partial_reduced: Dict[str, List[str]] = {}  # the same in a rebuild's current week (after today)
        self.partial_long_dropped: Dict[str, List[str]] = {}
        self.tight_long_dropped: Dict[str, List[str]] = {}  # a triathlon week no layout fits with every long
        # release review F1: the same in a week with blocked dates (their days hold no slot: _allowed)
        self.blocked_reduced: Dict[str, List[str]] = {}
        self.blocked_long_dropped: Dict[str, List[str]] = {}
        # fuzz cluster A: the same where every day of the sport in the week is blocked (no slot day at all)
        self.blocked_out_reduced: Dict[str, List[str]] = {}
        self.blocked_out_long: Dict[str, List[str]] = {}
        # verifier of final7 (V2-F1): a rebuild's current week whose days after today hold no day of the sport
        self.partial_out_long: Dict[str, List[str]] = {}
        self.partial_out_reduced: Dict[str, List[str]] = {}  # 1.2.2 review: the same for its quality sessions
        self.run_first: List[str] = []  # weeks whose long run is the day before the long ride (run_ride_pair)
        # D-hard: the days of each run of more than max_hard_days_in_a_row hard days a week's layout makes because
        # no layout fit without one (warning hard_days_relaxed)
        self.hard_relaxed: List[Tuple[dt.date, ...]] = []
        self.moved: Dict[str, List[str]] = {}  # weeks whose long session is not on the day asked (_asked_long_days)
        self.grid: Dict[dt.date, pe.Week] = {w.start: w for w in weeks}
        self.reserved: Dict[dt.date, Set[str]] = {}
        self.taken: Dict[dt.date, Dict[str, int]] = {}
        self.done: Set[str] = set()
        self.cal: Dict[dt.date, int] = {}
        self.ceilings: Dict[str, float] = {}
        self.ramp_at: Dict[dt.date, float] = {}  # a triathlon's ramp (set_ramp, week_ceiling)
        self.long_caps: Dict[str, float] = {}
        self.run_keep: Set[dt.date] = set()  # days the swims and rides leave a slot on for an easy run
        # 1.2.0 app test: the brick weeks no layout fit a run quality session in (the defaulted run count stepped
        # down in _search), told in a warning (brick_run_quality) instead of weeks without a hard run and no word
        self.brick_weeks: List[str] = []
        # 1.2.0 owner decision (brick-week quality): a normal week that holds the quality session of one defaulted
        # sport but not of another gives it to the sport that had none in the previous normal week (turn_order).
        # last_quality: each sport's hard quality sessions in the layout of the last normal week; turns: the weeks
        # a sport stepped down for another's turn, and turn_to the sports that took it (said in quality_reduced
        # and brick_run_quality)
        self.last_quality: Dict[str, int] = {}
        # rules v5 (C6): each sport's (hard quality slots its normal weeks asked of the layout, slots they got)
        # since its last deload; a deload after normal weeks that asked and got none holds none either
        # (deload_hold: the deloads held so, read by _counts; warning quality_reduced names them)
        self.block_quality: Dict[str, Tuple[int, int]] = {}
        self.deload_hold: Dict[str, Set[dt.date]] = {}
        self._asked: Dict[str, int] = {}  # the counts the last search started from (_counts)
        self._brick_stood = False  # the last search's brick run stands for the run's quality session
        self.turns: Dict[str, List[str]] = {}
        self.turn_to: Dict[str, Set[str]] = {}
        # the triathlon preset's peak split per sport (build_combined): what a capped ceiling's warning says
        self.ceiling_notes: Dict[str, str] = {}
        # the sports whose triathlon ceiling is the preset's share of its peak week (split_peak limited_by
        # "share", not the sport's history): their leg's peak check is held to that ceiling (multi_feasibility)
        self.share_held: Set[str] = set()
        self.b_cal: Dict[dt.date, int] = {}  # the B races' share of cal (without_calendar keeps it)
        for b in self.b_races:  # a B race takes a session of its day (the sports it shapes plan none there)
            self.b_cal[b.date] = self.b_cal.get(b.date, 0) + 1
        self.cal = dict(self.b_cal)
        for f in snap.fixed:
            if not f.own:
                self.cal[f.date] = self.cal.get(f.date, 0) + 1
        phase_index: Dict[str, int] = {}
        prev_hard: Tuple[plan_tri.FixedSession, ...] = ()
        past_index: Dict[str, int] = {}
        past_hard: Tuple[plan_tri.FixedSession, ...] = ()
        for w in past:
            if w.kind != "week0":
                past_hard = self._turn_state(w, self._brick_of(w, past_index), past_hard)
        for w in weeks:
            if w.kind == "week0":
                continue
            brick = self._brick_of(w, phase_index)
            self.searched[w.start] = (brick > 0, prev_hard)  # the counterfactual check re-runs the search
            self._hold_deload(w)
            if any(d in self.inputs.blocked_dates for d in w.days()):
                self.free_layouts[w.start] = self._free_layout(w, brick > 0, prev_hard)
            try:
                layout, q = self._search(w, brick > 0, prev_hard)
            except pe.PlanError as e:
                # the week before laid out without the limit first; then every week before (the plan as it was
                # laid out before D-hard, from where this week's days were a fact of the weeks before)
                before = w.start - dt.timedelta(days=7)
                if before in self.layouts and before not in self.free_weeks:
                    raise FreeWeek(str(e), (before,)) from e
                earlier = tuple(d for d in self.layouts if d not in self.free_weeks)
                if earlier:
                    raise FreeWeek(str(e), earlier) from e
                raise
            run_at, ride_at = layout.long_days.get("run"), layout.long_days.get("bike")
            if run_at is not None and ride_at == run_at + 1:
                self.run_first.append(w.start.isoformat())
            for sport, want in self._asked_long_days(brick > 0).items():
                if layout.long_days.get(sport, want) != want:
                    self.moved.setdefault(sport, []).append(w.start.isoformat())
            self.layouts[w.start] = layout
            self.week_quality[w.start] = q
            if w.start > self.opens_after:
                self._note_turn(w, q)
            else:  # a rebuild's current week, open only after today: its turn as the whole week had it, after
                # the last week over by today (its Sunday's hard sessions, past_hard: with no Monday rest the
                # replay got a free hard Monday the stored plan did not have, and the weeks left swapped turns)
                self._turn_state(w, brick, past_hard)
            if brick and layout.brick_day is not None:
                self.brick_min[w.start] = brick
            for d, slot, _kind in layout.sessions():
                day = w.start + dt.timedelta(days=d)
                self.reserved.setdefault(day, set()).add("run" if slot == "brick" else slot)
            prev_hard = self._last_hard(w, layout)

    def _brick_of(self, w: pe.Week, phase_index: Dict[str, int]) -> int:
        """The brick run's minutes in week w (0: no brick), counting the week in phase_index."""
        brick = 0
        land = self.week_of("bike", w)  # the brick's week: the rides' (the runs' too: D5 groups them)
        if (
            self.inputs.sport == "tri"
            and self.preset is not None
            and {"bike", "run"} <= set(self.sports)
            and land.kind == "normal"
        ):
            brick = plan_tri.brick_run(
                land.phase, self.preset, phase_index.get(land.phase, 0), phase_index.get("build", 0)
            )
        if land.kind == "normal":
            phase_index[land.phase] = phase_index.get(land.phase, 0) + 1
        return brick

    def _note_turn(self, w: pe.Week, q: Mapping[str, int]) -> None:
        """last_quality after normal week w laid out with the quality counts q (turn_order), and each sport's
        block_quality (C6): a normal week of the sport adds what it asked and got, its deload starts a new block."""
        for s in self.sports:
            kind = self.week_of(s, w).kind
            if kind == "deload":
                self.block_quality.pop(s, None)
            elif (
                kind == "normal"
                and w.start not in self.soft_quality.get(s, ())
                and w.start not in self.soft_weeks.get(s, ())
            ):
                asked, got = self.block_quality.get(s, (0, 0))
                # a brick week's brick run stands for the run quality session it has no room for
                stood = 1 if s == "run" and self._brick_stood else 0
                self.block_quality[s] = (asked + int(self._asked.get(s, 0)), got + int(q.get(s, 0)) + stood)
        if w.kind != "normal":
            return
        for s in self.sports:  # a sport's own B week says nothing about its turn
            if self.week_of(s, w).kind == "normal":
                self.last_quality[s] = 0 if w.start in self.soft_quality.get(s, ()) else int(q.get(s, 0))

    _TURN_BOOKS = (
        "brick_weeks",
        "reduced",
        "long_dropped",
        "b_long_dropped",
        "support_long_dropped",
        "partial_reduced",
        "partial_long_dropped",
        "tight_long_dropped",
        "blocked_reduced",
        "blocked_long_dropped",
        "blocked_out_reduced",
        "blocked_out_long",
        "partial_out_long",
        "turns",
        "turn_to",
        "partial_out_reduced",
        "reduced_by",
        "given_reduced",
    )

    def _turn_state(
        self, w: pe.Week, brick: int, prev_hard: Tuple[plan_tri.FixedSession, ...]
    ) -> Tuple[plan_tri.FixedSession, ...]:
        """Week w laid out as the plan first built it (every day open after first_opens), only for last_quality:
        an anchored rebuild's weeks over by today and its current week. Nothing else is kept (no layout, no
        warning); a week that has no layout now leaves the state as it was. Returns w's last-day hard sessions."""
        books = {k: copy.deepcopy(getattr(self, k)) for k in self._TURN_BOOKS}
        opens, self.opens_after = self.opens_after, self.first_opens
        self._hold_deload(w)
        try:
            layout, q = self._search(w, brick > 0, prev_hard)
        except pe.PlanError:
            return ()
        finally:
            self.opens_after = opens
            for k, v in books.items():
                setattr(self, k, v)
        self._note_turn(w, q)
        return self._last_hard(w, layout)

    def _hold_deload(self, w: pe.Week) -> None:
        """Rules v5 (C6): book in deload_hold each sport whose own week w is a deload after normal weeks (since
        its last deload) that asked the layout for a hard quality slot and got none in any of them: the deload
        holds none either. Before, the deload, with one run quality session fewer, had room for the swim's
        threshold set the build weeks never had: a 10K with swims swam its only quality swims in its deloads,
        which then held as many hard and long days as a build week."""
        for s in self.sports:
            asked, got = self.block_quality.get(s, (0, 0))
            if self.week_of(s, w).kind == "deload" and asked > 0 and got == 0:
                self.deload_hold.setdefault(s, set()).add(w.start)

    def _last_hard(self, w: pe.Week, layout: plan_tri.WeekLayout) -> Tuple[plan_tri.FixedSession, ...]:
        """The hard sessions of the layout's Saturday and Sunday, the next week's days -2 and -1 (D5 reads Sunday,
        max_hard_run both)."""
        return tuple(
            self._hard_on(layout, 5, w.start + dt.timedelta(days=5))
            + self._hard_on(layout, 6, w.start + dt.timedelta(days=6))
        )

    def week_of(self, sport: str, w: pe.Week) -> pe.Week:
        """Grid week w as `sport`'s own grid has it (its kind and phase: the B weeks of its own B races)."""
        return self.sport_weeks.get(sport, {}).get(w.start, w)

    def calendar_takes(self, w: pe.Week) -> Tuple[Dict[str, int], Set[str]]:
        """D-cal (1.2.0 app test 1.5): week w's hard calendar sessions per sport (each takes one of the sport's
        quality slots) and the sports whose calendar holds a long session that week (no long slot: it is the
        week's long session). The size rule (plan_engine.calendar_long's 0.8 x the long target) is the sport
        planner's, which knows the target; the layout reads the classification only."""
        hard: Dict[str, int] = {}
        longs: Set[str] = set()
        for f in self.snap.fixed:
            if f.own or not w.start <= f.date <= w.end or f.sport not in self.sports:
                continue
            if f.hard:
                hard[f.sport] = hard.get(f.sport, 0) + 1
            if f.long:
                longs.add(f.sport)
        return hard, longs

    # the search --------------------------------------------------------------------------------------------
    def _counts(self, w: pe.Week, brick: bool) -> Dict[str, int]:
        q: Dict[str, int] = {}
        for s in self.sports:
            n = int(self.quality.get(s, 0))
            kind = self.week_of(s, w).kind
            if kind == "b_race":
                n = 0
            elif w.start in self.soft_weeks.get(s, ()):
                # release review RL-2: a week whose quality is strides only takes no hard layout slot (the run
                # planner lays the strides on any free day); a count the athlete gave kept that slot and dropped
                # every long session of a 70.3's week 1 instead
                n = 0
            elif kind == "race" and self.inputs.sport != "tri" and s != self.inputs.sport:
                # release review RL-1: a supporting sport plans no quality session in the A race week (a half
                # with rides got its first hard ride of the plan, 3 x 3 min at 106-120% FTP, 3 days before the race)
                n = 0
            elif kind != "normal" and not (kind == "taper" and s == self.inputs.sport):
                n = min(1, n)  # the race's own sport (not a triathlon) keeps its count in the taper, as alone
            if brick and s == "run" and _defaulted(self.inputs)["run"]:
                n = min(n, int(MULTI_RULES["brick_week_run_quality"]))
            if w.start in self.quality_cap.get(s, {}):
                n = min(n, self.quality_cap[s][w.start])
            if w.start in self.hard_counts.get(s, {}):
                n = min(n, self.hard_counts[s][w.start])
            if w.start in self.deload_hold.get(s, ()):  # C6: no quality the normal weeks before it had none of
                n = 0
            q[s] = min(n, int(plan_tri.RULES["triathlon"]["layout"]["max_quality_per_sport"]))
        cal_hard = self.calendar_takes(w)[0]  # D-cal: a hard calendar session is one of the sport's quality sessions
        return {s: max(0, n - cal_hard.get(s, 0)) for s, n in q.items()}

    def _allowed(self, sport: str, w: pe.Week) -> Tuple[int, ...]:
        """The weekdays of week w a slot (long or quality session) of `sport` may take: its days, not a day of
        one of its B windows (rule 7: easy sessions only there) nor a blocked date (release review F1: a slot
        laid on a blocked date was dropped by the sport's planner with no word, so a single blocked day took a
        triathlon's quality session and the plan failed quality_said)."""
        bdays = self.window_days.get(sport, set())
        return tuple(
            d
            for d in self._allowed_days(sport, w.start)
            if w.start + dt.timedelta(days=d) not in bdays
            and w.start + dt.timedelta(days=d) not in self.inputs.blocked_dates
        )

    def _spec(
        self,
        w: pe.Week,
        q: Mapping[str, int],
        brick: bool,
        prev_hard: Tuple[plan_tri.FixedSession, ...],
        pin: Mapping[str, int],
        drop: Tuple[str, ...] = (),
        guard: bool = False,
        hard_run: Optional[int] = None,
    ) -> plan_tri.WeekSpec:
        i = self.inputs
        race_week = w.start <= i.race_date <= w.end
        tri = i.sport == "tri"
        long_day: Dict[str, int] = {}
        if "bike" in self.sports:
            if brick and i.brick_day is not None:
                long_day["bike"] = i.brick_day
            elif i.long_ride_day is not None:
                long_day["bike"] = i.long_ride_day
        if "run" in self.sports and i.long_run_day != 6:
            long_day["run"] = i.long_run_day
        if "swim" in self.sports and i.long_swim_day != 6:
            long_day["swim"] = i.long_swim_day
        if not tri:  # the race's own sport: its day comes as the pin only, so the last attempt (no pin) searches
            long_day.pop(i.sport, None)  # every day (its long session takes another day before the plan fails)
        elif not pin:  # a triathlon's last attempt: every long day searched, long_ride_day, brick_day,
            long_day.clear()  # long_run_day and long_swim_day included (before a long session drops)
        allowed = {s: self._allowed(s, w) for s in self.sports}
        cal_long = self.calendar_takes(w)[1]  # D-cal: a long calendar session is the sport's long session
        longs = tuple(
            s
            for s in self.sports
            if not race_week and allowed[s] and s not in self.no_long and s not in drop and s not in cal_long
        )
        for s, d in pin.items():
            if s not in long_day and d in allowed.get(s, ()):
                long_day[s] = d
        long_day = {s: d for s, d in long_day.items() if s in longs}
        fixed: List[plan_tri.FixedSession] = list(prev_hard)
        two = dt.timedelta(days=2)  # the days around the week: D5 reads the next one, max_hard_run both
        for f in self.snap.fixed:
            if not f.own and w.start - two <= f.date <= w.end + two:
                sport = f.sport if f.sport in plan_tri.TRI_SPORTS else "other"
                fixed.append(plan_tri.FixedSession(f.date, sport, f.hard or f.long))
        nxt = self._next_long_guard(w) if guard else None
        if nxt is not None:
            fixed.append(nxt)
        if w.start - two <= i.race_date <= w.end + two:
            race_sport = "bike" if i.sport == "tri" else i.sport
            fixed.append(plan_tri.FixedSession(i.race_date, race_sport, True, brick=i.sport == "tri"))
        for b in self.b_races:  # 1.2: a B race as the A race is (a triathlon one as a brick)
            if w.start - two <= b.date <= w.end + two:
                b_tri = b.kind not in plan_sports.SPORTS
                fixed.append(plan_tri.FixedSession(b.date, "bike" if b_tri else b.kind, True, brick=b_tri))
        return plan_tri.WeekSpec(
            week_start=w.start,
            sports=self.sports,
            quality={s: n for s, n in q.items() if n and allowed[s]},
            long_sports=longs,
            long_day=long_day,
            brick=brick and "bike" in longs and "run" in longs,
            rest_days=tuple(i.rest_days),
            allowed_days={s: allowed[s] for s in self.sports},
            fixed=tuple(fixed),
            long_pair=long_pair_allowed(i),
            first=None if tri else i.sport,
            run_ride_pair=tri
            and run_first_given(i, brick)
            and long_day.get("run") == i.long_run_day
            and long_day.get("bike") == i.long_run_day + 1,
            max_hard_run=int(MULTI_RULES["max_hard_days_in_a_row"]) if hard_run is None else hard_run,
        )

    def _asked_long_days(self, brick: bool) -> Dict[str, int]:
        """The long days the athlete set that the layout's last attempt may move: in a triathlon long_ride_day (or
        brick_day in a brick week), long_run_day and long_swim_day when given (not Sunday); in another plan of
        several sports the race sport's own day (_preferred_long_day)."""
        i = self.inputs
        if i.sport != "tri":
            return {i.sport: self._preferred_long_day(i.sport)}
        out: Dict[str, int] = {}
        ride = i.brick_day if brick and i.brick_day is not None else i.long_ride_day
        if ride is not None and "bike" in self.sports:
            out["bike"] = ride
        if i.long_run_day != 6 and "run" in self.sports:
            out["run"] = i.long_run_day
        if i.long_swim_day != 6 and "swim" in self.sports:
            out["swim"] = i.long_swim_day
        return out

    def _pin_options(self, pin: Dict[str, int], dropped: Tuple[str, ...]) -> List[Dict[str, int]]:
        """An attempt's long-day pins as _search tries them: `pin`; in a fitness plan of runs and rides whose
        athlete gave no long_ride_day (owner's decision 6), first `pin` with the long ride on its default day,
        Saturday, where it may sit the day before Sunday's long run (long_pair_allowed). The same quality
        counts and long sessions are tried with and without it, so Saturday never costs a session."""
        i = self.inputs
        if (
            i.goal == "race"
            or not long_pair_allowed(i)
            or i.long_ride_day is not None
            or "bike" in pin
            or "bike" in dropped
        ):
            return [pin]
        return [{**pin, "bike": pr.DEFAULT_LONG_RIDE_DAY}, pin]

    def _next_long_guard(self, w: pe.Week) -> Optional[plan_tri.FixedSession]:
        """Another plan of several sports whose race sport keeps its long session on Monday: next Monday's long
        session as a hard calendar session on day 7, so no hard session of this week (a supporting long ride on
        Sunday, or this week's own long session moved there) takes the day before it and leaves next week's long
        session no day. None in a triathlon, when the race sport's day is not Monday or next week has no long
        session there (no next week, the race week, the sport's B week, Monday not open to it)."""
        i = self.inputs
        if i.sport == "tri" or self._preferred_long_day(i.sport) != 0:
            return None
        nxt = self.grid.get(w.start + dt.timedelta(days=7))
        if (
            nxt is None
            or nxt.start <= i.race_date <= nxt.end
            or self.week_of(i.sport, nxt).kind == "b_race"
            or 0 not in self._allowed(i.sport, nxt)
        ):
            return None
        return plan_tri.FixedSession(nxt.start, i.sport, True)

    def _search(
        self, w: pe.Week, brick: bool, prev_hard: Tuple[plan_tri.FixedSession, ...]
    ) -> Tuple[plan_tri.WeekLayout, Dict[str, int]]:
        """The week's layout. A triathlon: first with the long ride on its preferred day (Saturday, unless
        long_ride_day or brick_day sets one), then with every long day searched. Each tries the quality counts
        from the most sessions down: the defaults' counts step down, the fewest sessions fewer first and, among
        as few, in the MULTI_RULES ladder's order (swim, run, bike); a quality count the athlete gave never
        changes. In a week with calendar sessions, then without one long session (the ladder's order), then
        without any.

        Another plan of several sports (a run race with rides): the race's own sport comes first. Its long
        session on its preferred day (the long run Sunday or long_run_day, the long ride Saturday or
        long_ride_day, the long swim Sunday or long_swim_day) and its quality sessions are kept while the
        supporting sports yield: their defaulted quality sessions step down, then their long sessions drop
        (warning long_dropped); only then the race's own sport steps down (last in the ladder) and its long
        session takes any day. Rules v5 (the owner's decision): before the race's own sport steps down to no
        quality session at all, a supporting sport's count the athlete gave steps down too (as few sessions as
        fit, a supporting long session yielding first), so the race's own sport keeps one quality session a
        week; given_reduced books those weeks. A count given for the race's own sport still never changes;
        1.2.3: when it is given, the supporting sports' given counts yield as well, after every attempt that
        keeps them (the plan failed there: neither count could step down).

        Nothing fits: PlanError no_week_layout and the reason."""
        i = self.inputs
        defaulted = _defaulted(i)
        base = self._counts(w, brick)
        self._asked, self._brick_stood = dict(base), False
        tri = i.sport == "tri"
        plain = [s for s in MULTI_RULES["ladder"] if tri or s != i.sport]
        order = self.turn_order(plain, w) + ([] if tri else [i.sport])
        brick_run = brick and bool(defaulted.get("run"))  # a brick week whose run count is the default
        # an anchored rebuild's current week, open only after today: what is left of it holds what fits (every
        # count may step down there and every long session drop: the week's first days are already past)
        partial = w.start <= self.opens_after
        # a week with blocked dates: their days hold no slot (_allowed), so every count may step down there and
        # every long session drop, as in a rebuild's current week (warnings quality_reduced and long_dropped
        # name the blocked dates)
        blocked = not partial and any(d in i.blocked_dates for d in w.days())
        ladder = [s for s in order if (defaulted.get(s) or partial or blocked) and base.get(s, 0) > 0]
        race_at = ladder.index(i.sport) if not tri and i.sport in ladder else None
        # rules v5 (owner's decision, 1.2.2 review): the race's own sport keeps one quality session a week. A
        # supporting sport's count the athlete gave (bike_quality 2 beside a run race) never stepped down, so
        # the race's own defaulted count went to none in every week the two did not fit. Such a count now
        # yields (`yielding`: the given counts of the supporting sports, last in the ladder) before the race's
        # own sport loses its last quality session; given_reduced books it and quality_reduced says it
        # 1.2.3: a count given for the race's own sport as well (quality_per_week 1 with bike_quality 2: the
        # race's own sport is not in the ladder) left the week nothing to step down, and a week the counts did
        # not fit failed the plan (no_week_layout). The supporting sports' given counts yield there too, after
        # every attempt that keeps them; the race's own given count never changes
        own_given = race_at is None and not tri and i.goal == "race" and not partial and not blocked
        yielding = (
            [s for s in plain if s in self.sports and s not in ladder and base.get(s, 0) > 0]
            if race_at is not None or own_given
            else []
        )
        ladder = ladder + yielding
        n_own = len(ladder) - len(yielding)

        def cut_key(c: Tuple[int, ...]) -> Tuple[int, ...]:
            race_cut = c[race_at] if race_at is not None else 0
            given_cut = sum(n for s, n in zip(ladder, c) if not defaulted.get(s))  # a partial or blocked week
            return (given_cut, race_cut, sum(c), *(-x for x in c))

        every_cut = sorted(itertools.product(*[range(base[s] + 1) for s in ladder]), key=cut_key)
        cuts = [c for c in every_cut if not any(c[n_own:])]
        yield_cuts = [c for c in every_cut if any(c[n_own:])]  # a supporting sport's given count steps down
        pins: List[Dict[str, int]] = []
        if tri:
            if "bike" in self.sports:
                pins.append({"bike": pr.DEFAULT_LONG_RIDE_DAY})
        else:
            pins.append({i.sport: self._preferred_long_day(i.sport)})
        reason = ""
        drops: List[Tuple[str, ...]] = [()]
        shaped = {
            s
            for s in self.sports
            if self.week_of(s, w).kind == "b_race" or any(w.start <= d <= w.end for d in self.window_days.get(s, ()))
        }
        if shaped or partial or blocked:  # 1.2: a B week: without the long sessions of the sports the B race
            # shapes first, then any, two, all (a rebuild's current week, a blocked one: in the ladder's order)
            longs = sorted(
                (s for s in MULTI_RULES["ladder"] if s in self.sports),
                key=lambda s: (s not in shaped, MULTI_RULES["ladder"].index(s)),
            )
            drops += (
                [(s,) for s in longs] + [c for c in itertools.combinations(longs, 2) if len(longs) > 2] + [tuple(longs)]
            )
        elif any(not f.own and w.start <= f.date <= w.end for f in self.snap.fixed):
            longs = [s for s in MULTI_RULES["ladder"] if s in self.sports]
            # two of three before all (D-hard: hard calendar days on Monday, Wednesday and Friday leave a 70.3's
            # week one day for a long session, Sunday's long ride, and dropping one at a time went to none)
            drops += (
                [(s,) for s in longs] + [c for c in itertools.combinations(longs, 2) if len(longs) > 2] + [tuple(longs)]
            )
        tight: Set[Tuple[str, ...]] = set()
        most = int(MULTI_RULES["max_hard_days_in_a_row"])
        limits = (0,) if w.start in self.free_weeks else (most, most + 1, 0)
        if tri and not any(base.get(s, 0) and not defaulted.get(s) for s in self.sports):
            # a triathlon week that fits with no long day (few days, a brick): one long session drops, in the
            # ladder's order (swim, run, bike), then all, before the plan fails (warning long_dropped); never for
            # a quality count the athlete gave (that fails plainly)
            longs = [s for s in MULTI_RULES["ladder"] if s in self.sports]
            tight = {d for d in [(s,) for s in longs] + [tuple(longs)] if d not in drops}
            drops += [d for d in [(s,) for s in longs] + [tuple(longs)] if d in tight]
        support = [s for s in MULTI_RULES["ladder"] if s in self.sports and s != i.sport]
        yields: List[Tuple[str, ...]] = [()] + [(s,) for s in support] + ([tuple(support)] if len(support) > 1 else [])
        # (drop, pin, cut, the supporting sports' long sessions the attempt drops beyond `drops`, guard)
        attempts: List[Tuple[Tuple[str, ...], Dict[str, int], Tuple[int, ...], Tuple[str, ...], bool]] = []
        # a race sport's long session on Monday: every attempt first keeps this week's Sunday clear of hard
        # sessions for next Monday's (_next_long_guard), else a supporting long ride there, or this week's long
        # session moved there, would leave next week's no day (and so on, week after week)
        for guard in [True, False] if self._next_long_guard(w) is not None else [False]:
            for drop in drops:
                if tri:
                    attempts += [(drop, pin, cut, (), guard) for pin in pins + [{}] for cut in cuts]
                    continue
                # the race's own sport: its long session on its day first (as its own planner keeps it), then on
                # any day; at each, its quality sessions as many as fit only after the supporting sports have
                # yielded their quality sessions and then their long sessions
                for pin in pins + [{}]:
                    stages = (
                        [cuts]
                        if race_at is None
                        else [[c for c in cuts if c[race_at] == n] for n in range(base[i.sport] + 1)]
                    )
                    if yield_cuts and race_at is not None:
                        # before the race's own sport has none left: the given counts step down while the race's
                        # own sport keeps one or more, the fewest sessions first (cut_key; each cut a stage of
                        # its own, so a supporting long session yields before the given count loses one more)
                        stages[-1:-1] = [[c] for c in yield_cuts if c[race_at] < base[i.sport]]
                    elif yield_cuts:  # the race's own count given: the given supporting counts step down last
                        stages += [[c] for c in yield_cuts]
                    for among in stages:
                        for gone in yields:
                            both = tuple(s for s in MULTI_RULES["ladder"] if s in drop or s in gone)
                            extra = tuple(s for s in gone if s not in drop)
                            attempts += [
                                (both, option, cut, extra, guard)
                                for cut in among
                                for option in self._pin_options(pin, both)
                            ]
        # D-hard (owner's Claude-app test): every attempt keeps a third hard day in a row out first; only when
        # none fits, the attempts again with one day more in a row, then without the limit (warning
        # hard_days_relaxed names the days), never no_week_layout for it. A free week (lay_out_weeks) is laid out
        # without it, as before D-hard
        seen: Set[Tuple[Tuple[str, ...], Tuple[Tuple[str, int], ...], Tuple[int, ...], bool, int]] = set()
        for hard_run, drop, pin, cut, extra, guard in [(h, *a) for h in limits for a in attempts]:
            mark = (drop, tuple(sorted(pin.items())), cut, guard, hard_run)
            if mark in seen:
                continue
            seen.add(mark)
            q = dict(base)
            for sport, n in zip(ladder, cut):
                q[sport] -= n
            spec = self._spec(w, q, brick, prev_hard, pin, drop, guard, hard_run)
            res = plan_tri.week_layout_candidates(spec)
            if (
                res.layout is None
                and "swim" in (spec.long_sports or ())
                and (spec.quality.get("bike") or spec.quality.get("run"))
            ):
                # before a session steps down or drops: the long swim on a land quality session's day
                shared = plan_tri.week_layout_candidates(dataclasses.replace(spec, swim_share=True))
                res = shared if shared.layout is not None else res
            if res.layout is not None:
                if hard_run != most:
                    self._note_hard_runs(w, spec, res.layout)
                kept = {s for s, n in zip(ladder, cut) if not n}
                for sport, n in zip(ladder, cut):
                    if n and base.get(sport, 0) > 0:
                        self.reduced_by.setdefault(sport, {})[w.start.isoformat()] = (int(base[sport]), int(n))
                    if n and sport in yielding:
                        self.given_reduced.setdefault(sport, []).append(w.start.isoformat())
                        continue
                    took = (
                        {
                            t
                            for t in kept
                            if sport in plain
                            and t in plain
                            and plain.index(t) < plain.index(sport)
                            and order.index(t) > order.index(sport)
                        }
                        if n
                        else set()
                    )
                    if took:  # the ladder would have stepped those down first: they had no quality last week
                        self.turns.setdefault(sport, []).append(w.start.isoformat())
                        self.turn_to.setdefault(sport, set()).update(took)
                    if n and sport == "run" and brick_run and not partial and res.layout.brick_day is not None:
                        self.brick_weeks.append(w.start.isoformat())  # said in the answer (brick_run_quality)
                        self._brick_stood = True
                    elif n and not partial and not blocked and w.start in self.technique_weeks.get(sport, ()):
                        pass  # V1-3: the technique swim needs no slot and is placed anyway: nothing fewer
                    elif n:
                        (
                            self.partial_reduced if partial else self.blocked_reduced if blocked else self.reduced
                        ).setdefault(sport, []).append(w.start.isoformat())
                for sport in drop:
                    book = (
                        self.partial_long_dropped
                        if partial
                        else self.support_long_dropped
                        if sport in extra
                        else self.blocked_long_dropped
                        if blocked
                        else self.tight_long_dropped
                        if drop in tight
                        else self.b_long_dropped
                        if shaped
                        else self.long_dropped
                    )
                    book.setdefault(sport, []).append(w.start.isoformat())
                if blocked:  # fuzz cluster A: a sport every day of which is blocked in the week has no slot
                    self._note_blocked_out(w, q, drop)  # in the spec at all, so no cut or drop said it
                if partial:  # V2-F1: the same for a sport with no day left after today in a rebuild's week
                    self._note_partial_out(w, q, drop)
                return res.layout, q
            reason = reason or str(res.reason)
        raise pe.PlanError(f"{reason} (week {w.number}, starting {w.start.isoformat()})")

    def _note_hard_runs(self, w: pe.Week, spec: plan_tri.WeekSpec, layout: plan_tri.WeekLayout) -> None:
        """Book in hard_relaxed the days of each run of more than max_hard_days_in_a_row hard days the week's
        layout (found without that limit) makes, the calendar's and the days around the week counted."""
        limit = int(MULTI_RULES["max_hard_days_in_a_row"])
        mine = {d for d, _slot, _kind in layout.sessions()}
        hard = mine | {(f.date - w.start).days for f in spec.fixed if f.hard or f.brick}
        for first, last in plan_tri.hard_runs(hard, mine, limit):
            self.hard_relaxed.append(tuple(w.start + dt.timedelta(days=d) for d in range(first, last + 1)))

    def _note_blocked_out(self, w: pe.Week, q: Mapping[str, int], drop: Tuple[str, ...]) -> None:
        """Book in blocked_out_reduced and blocked_out_long a sport whose days of week w are all blocked dates (no
        slot day left: _allowed), whose quality count q or long session (not the race week, not dropped by the
        attempt) the spec then left out without a cut or drop. Without this a holiday week planned no session of
        the sport and no warning named it (quality_said failed: no commit token)."""
        race_week = w.start <= self.inputs.race_date <= w.end
        stamp = w.start.isoformat()
        for s in self.sports:
            if self._allowed(s, w):
                continue
            if q.get(s, 0):
                self.blocked_out_reduced.setdefault(s, []).append(stamp)
            if not race_week and s not in self.no_long and s not in drop:
                self.blocked_out_long.setdefault(s, []).append(stamp)

    def _note_partial_out(self, w: pe.Week, q: Mapping[str, int], drop: Tuple[str, ...]) -> None:
        """Book in partial_out_long a sport with no day of its own left after today in a rebuild's current week
        (_allowed is empty: its days are up to today), so the spec had no long slot for it and no drop said so
        (verifier of final7, V2-F1: a rebuild on a Thursday of a plan whose swim days are Wednesday and Thursday
        planned no long swim that week and no warning said why; long_said failed and the preview had no commit
        token). build_combined says it (long_dropped, "this week ...") unless a long session up to today, kept
        from the stored plan, already stands in the week."""
        race_week = w.start <= self.inputs.race_date <= w.end
        for s in self.sports:
            if self._allowed(s, w):
                continue
            # 1.2.2 review: the same for its quality sessions (a rebuild on the Saturday of a week whose run days
            # are Tuesday and Saturday planned no quality run and no warning said why: quality_said failed)
            if q.get(s, 0):
                self.partial_out_reduced.setdefault(s, []).append(w.start.isoformat())
            if not race_week and s not in self.no_long and s not in drop:
                self.partial_out_long.setdefault(s, []).append(w.start.isoformat())

    def turn_order(self, ladder: Sequence[str], w: pe.Week) -> List[str]:
        """The ladder's sports in the order they step down in week w (1.2.0 owner decision, brick-week quality).
        In a normal week a sport that had no hard quality session in the previous normal week (last_quality 0:
        its quality stepped down there, or it was strides or a technique swim only) steps down after the others,
        unless its own quality this week is no hard session either (soft_quality). So when a week holds one
        defaulted sport's quality session but not another's, the two take turns week by week instead of the
        ladder's first sport losing it in every such week: with the default days a triathlon's build weeks hold a
        quality run or a quality swim beside the long sessions, the quality ride and the brick, not both, and the
        quality swim was gone for the whole plan. Only the MULTI_RULES "turns" sports (swim, run) trade places;
        ties keep the ladder's order (swim, run, bike), and so does a deload, taper or race week (its quality swim
        is a short or technique one) on the layout's grid or on the own grid (week_of) of the run or the swim: a
        one-sport B race moves that sport's deload, and a week the layout's grid has as normal but the run's own
        grid as a deload gave the run's quality session to the swim's turn."""
        out = list(ladder)
        if w.kind != "normal" or any(
            self.week_of(s, w).kind != "normal" for s in MULTI_RULES["turns"] if s in self.sports
        ):
            return out
        slots = [k for k, s in enumerate(out) if s in MULTI_RULES["turns"]]
        turned = sorted(
            (out[k] for k in slots),
            key=lambda s: self.last_quality.get(s, 1) == 0 and w.start not in self.soft_quality.get(s, ()),
        )
        for k, s in zip(slots, turned):
            out[k] = s
        return out

    def _preferred_long_day(self, sport: str) -> int:
        """The weekday `sport`'s long session tries first: long_run_day (when it is not a run day, the nearest
        run day, as the run planner alone takes it: pe.long_run_weekday), long_ride_day (else Saturday) or
        long_swim_day."""
        i = self.inputs
        if sport == "run":
            return pe.long_run_weekday(i)
        if sport == "bike":
            return i.long_ride_day if i.long_ride_day is not None else pr.DEFAULT_LONG_RIDE_DAY
        return i.long_swim_day

    def _hard_on(self, layout: plan_tri.WeekLayout, weekday: int, day: dt.date) -> List[plan_tri.FixedSession]:
        out: List[plan_tri.FixedSession] = []
        if layout.brick_day == weekday:
            out.append(plan_tri.FixedSession(day, "bike", True, brick=True))
            return out
        for d, slot, _kind in layout.sessions():
            if d == weekday:
                out.append(plan_tri.FixedSession(day, "run" if slot == "brick" else slot, True))
        return out

    # the planners' hooks -----------------------------------------------------------------------------------
    def _used(self, day: dt.date, sport: str) -> int:
        taken = self.taken.get(day, {})
        pending = {s for s in self.reserved.get(day, set()) if s not in self.done and s != sport}
        return self.cal.get(day, 0) + sum(taken.values()) + len(pending)

    @contextlib.contextmanager
    def without_calendar(self) -> Iterator[None]:
        """The day book with no calendar session counted on any day (the B races still are), for the run
        planner's dry runs of a week (plan_engine._capacity, _clean_week: what the week would place without its
        calendar items, rule 2's credit). 1.2.0 live test A3: the dry runs cleared the run planner's own fixed
        sessions but still read this day book, laid out with the calendar, so a calendar week's capacity was what
        it placed, its shortfall was no credit, and the run targets of a 10K with swims grew from it for the
        whole plan, well under the same plan's runs alone."""
        saved = self.cal
        self.cal = dict(self.b_cal)
        try:
            yield
        finally:
            self.cal = saved

    def _free_layout(
        self, w: pe.Week, brick: bool, prev_hard: Tuple[plan_tri.FixedSession, ...]
    ) -> Optional[plan_tri.WeekLayout]:
        """Week w's layout with no blocked dates, searched as the week is (the same state: the weeks before it,
        their turns and holds) on a copy whose books the search may write (reduced, given_reduced, ...): this
        layout plans nothing and says nothing. None when no layout fits."""
        clone = copy.copy(self)
        for name, value in vars(self).items():
            if isinstance(value, (dict, list, set)) and name not in ("sport_weeks", "grid", "free_layouts"):
                setattr(clone, name, copy.deepcopy(value))
        clone.inputs = dataclasses.replace(self.inputs, blocked_dates=())
        try:
            return clone._search(w, brick, prev_hard)[0]
        except pe.PlanError:
            return None

    @contextlib.contextmanager
    def without_blocked(self, w: pe.Week) -> Iterator[None]:
        """Week w's layout as if nothing were blocked (free_layouts), for the run planner's dry week of
        blocked_run_dropped (plan_engine.fill_week): 1.2.3 review (E4), the dry week kept the layout laid out
        around the blocked dates, so the warning named the blocked date itself (it held an easy run in that dry
        week) and missed the easy run the moved session took. Its day book (taken) is the free layout's too, see
        _book_free_layout. Outside it, the layout the week is planned on."""
        saved, free = self.layouts.get(w.start), self.free_layouts.get(w.start)
        reserved = {d: self.reserved.pop(d) for d in w.days() if d in self.reserved}
        taken = {d: dict(self.taken[d]) for d in w.days() if d in self.taken}
        if free is not None and saved is not None and free.sessions() != saved.sessions():
            self._book_free_layout(w, saved, free)
        if free is not None:
            self.layouts[w.start] = free
            for wd, slot, _kind in free.sessions():
                self.reserved.setdefault(w.start + dt.timedelta(days=wd), set()).add("run" if slot == "brick" else slot)
        try:
            yield
        finally:
            for d in w.days():
                self.reserved.pop(d, None)
            self.reserved.update(reserved)
            for d in w.days():
                self.taken.pop(d, None)
            self.taken.update(taken)
            if saved is not None:
                self.layouts[w.start] = saved

    def _book_free_layout(self, w: pe.Week, used: plan_tri.WeekLayout, free: plan_tri.WeekLayout) -> None:
        """Week w's day book (taken) moved from the layout the week is planned on (`used`) to the free one, for
        without_blocked, which restores it: one session off each day of a `used` slot of a sport already placed
        (a brick counts as the run, as in reserved) and one on each day of a `free` slot. 1.2.3 review: the book
        kept the swims and rides placed on `used`, so the dry week's runs avoided their days, not the free
        layout's, and the warning named runs the week without blocked dates does not have (an olympic triathlon
        blocked on a Friday named two 10.1 km runs, one on a day with no run). Clearing the week's book instead
        loses the sessions the free layout keeps where they are (a blocked rest day named a run that stays)."""
        for wd, slot, _kind in used.sessions():
            sport = "run" if slot == "brick" else slot
            book = self.taken.get(w.start + dt.timedelta(days=wd), {})
            if sport in self.done and book.get(sport, 0) > 0:
                book[sport] -= 1
        for wd, slot, _kind in free.sessions():
            sport = "run" if slot == "brick" else slot
            if sport in self.done:
                book = self.taken.setdefault(w.start + dt.timedelta(days=wd), {})
                book[sport] = book.get(sport, 0) + 1

    def easy_ok(self, sport: str, day: dt.date) -> bool:
        """A day still free for a session of `sport` (an easy one, or its own layout slot). On a run_keep day an
        easy swim or ride (placed before the runs) takes no more than the one slot the run leaves."""
        if self.taken.get(day, {}).get(sport, 0) or self._used(day, sport) >= 2:
            return False
        if sport == "run" or day not in self.run_keep or sport in self.reserved.get(day, set()):
            return True
        return self._used(day, sport) < 1

    def takes_run_day(self, sport: str, day: dt.date) -> bool:
        """Whether an easy session of `sport` on `day` (placed before the runs) leaves the runs no room there for an
        easy run: a run day of the plan that holds no run session yet (laid out or placed) and would then hold two
        sessions. Re-review of the owner's second live test (N2): the easy ride a triathlon's long ride gave way
        to took a Wednesday that held the quality swim, beside a Sunday that held the long run only, and the run
        lost its Wednesday easy run every normal week (its easy runs stopped at the easy cap)."""
        if sport == "run" or "run" not in self.sports or "run" in self.done:
            return False
        start = pe.monday(day)
        if (day - start).days not in self._allowed_days("run", start):
            return False
        if "run" in self.reserved.get(day, set()) or self.taken.get(day, {}).get("run", 0):
            return False
        return self._used(day, sport) + 1 >= 2

    def _allowed_days(self, sport: str, start: dt.date) -> Tuple[int, ...]:
        i = self.inputs
        days = set(i.run_days if sport == "run" else i.bike_days or i.run_days if sport == "bike" else i.swim_days)
        days -= set(i.rest_days)
        return tuple(sorted(d for d in days if self.opens_after < start + dt.timedelta(days=d) < i.race_date))

    def keep_run_days(
        self, weeks: Sequence[pe.Week], peak_m: float, easy_cap_m: float, rules: Mapping[str, Any]
    ) -> None:
        """run_keep: in each week, as many run days as the run's easy runs need beside its long run and quality
        sessions (the long share; each easy run at most the run planner's easy cap; the target taken at the run's
        peak ceiling x the week's factor: deload, taper, race week). The days kept are those the other sports
        want least (calendar and layout sessions there, plus the other planned sports allowed there; ties: the
        later day); not a run layout day or the brick day."""
        factor = {
            "normal": 1.0,
            "deload": float(rules["deload_factor"]),
            "taper": float(rules["taper_factor"]),
            "race": float(rules["race_week_factor"]),
        }
        if easy_cap_m <= 0:
            return
        for w in weeks:
            layout = self.layouts.get(w.start)
            if layout is None or (w.kind not in factor and w.kind != "b_race"):
                continue
            if w.kind == "b_race":  # the runs' B week: its days' window factors, as the run planner's target
                fs = [
                    next(
                        (f for bw in self.windows.get("run", ()) for f in [bw.factor(d, rules)] if f is not None), None
                    )
                    for d in w.days()
                ]
                fac = sum(1.0 if f is None else f for f in fs) / 7.0
            else:
                fac = factor[w.kind]
            est = peak_m * fac
            if "run" in layout.long_days:
                est -= est * float(self.inputs.long_share)
            est -= easy_cap_m * len(layout.quality_days.get("run", ()))
            need = max(0, math.ceil(est / easy_cap_m - 1e-9))
            scored = []
            for wd in self._allowed_days("run", w.start):
                day = w.start + dt.timedelta(days=wd)
                here = self.reserved.get(day, set())
                if "run" in here or layout.brick_day == wd or self._used(day, "run") >= 2:
                    continue
                others = sum(
                    1 for s in self.sports if s != "run" and s not in here and wd in self._allowed_days(s, w.start)
                )
                scored.append((self._used(day, "run") + others, -wd, day))
            self.run_keep |= {day for _score, _wd, day in sorted(scored)[:need]}

    def ceiling_cap(self, sport: str) -> Optional[float]:
        return self.ceilings.get(sport)

    def set_ramp(self, weeks: Sequence[pe.Week]) -> None:
        """1.2.0 live test B4: a triathlon's weekly ceilings ramp from each sport's start to its peak (the
        preset's split) over the normal weeks up to the first normal week of the peak phase (else the last
        normal week): the k-th of those K weeks may reach start + (peak - start) x k / K. The whole grid counts,
        a rebuild's past weeks included, so a rebuild ramps as the plan first built did."""
        normal = sorted({w.start: w for w in weeks if w.kind == "normal"}.values(), key=lambda w: w.start)
        if not normal:
            return
        k = next((n + 1 for n, w in enumerate(normal) if w.phase == "peak"), len(normal))
        self.ramp_at = {w.start: min(1.0, (n + 1) / k) for n, w in enumerate(normal)}

    def week_ceiling(self, sport: str, w: pe.Week, start: float, ceiling: float) -> float:
        """Normal week w's own ceiling of `sport` on the ramp (set_ramp); the plan's ceiling without one."""
        del sport  # one ramp for every sport, each from its own start to its own peak
        f = self.ramp_at.get(w.start)
        if f is None or ceiling <= start:
            return ceiling
        return start + (ceiling - start) * f

    def long_cap(self, sport: str) -> Optional[float]:
        return self.long_caps.get(sport)

    def _days(self, w: pe.Week, sport: str) -> Tuple[Optional[dt.date], List[dt.date]]:
        layout = self.layouts.get(w.start)
        if layout is None:
            return None, []
        long_wd = layout.long_days.get(sport)
        long_day = w.start + dt.timedelta(days=long_wd) if long_wd is not None else None
        q = [w.start + dt.timedelta(days=d) for d in layout.quality_days.get(sport, ())]
        return long_day, q

    def place(self, w: pe.Week, ctx: pe.Context) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
        """The run planner's place_week in a multisport plan: the layout's long-run day and quality days."""
        long_day, q_days = self._days(w, "run")
        gap = int(ctx.rules["last_quality_days_before_race"])
        if long_day is not None and not (w.long_target > 0 and ctx.runnable(long_day)):
            if w.long_target > 0:
                ctx.warnings.append(
                    {
                        "id": "long_dropped",
                        "dates": [w.start.isoformat(), w.end.isoformat()],
                        "detail": pe._FALLBACK_TEXT["long_dropped"],
                    }
                )
            long_day = None
        hard_q = [x for x in w.quality if pe.hard_quality(x)]
        days = [d for d in q_days if ctx.runnable(d) and (ctx.inputs.race_date - d).days >= gap]
        placed: List[Tuple[str, dt.date]] = list(zip(hard_q, days))
        lost = [d for d in q_days if d not in days][: max(0, len(hard_q) - len(placed))]
        if lost:  # release review F1: a layout day the run cannot take is said, not a week without quality
            ctx.warnings.append(_lost_quality_warning(w, "run", lost, ctx.inputs.race_date, gap))
        used = {d for _q, d in placed} | ({long_day} if long_day else set())
        for x in [x for x in w.quality if x == "strides"][:1]:
            spot = next(
                (d for d in w.days() if ctx.runnable(d) and d not in used and ctx.window_factor(d) is None), None
            )  # not in a B window (rule 7)
            if spot is not None:
                placed.append((x, spot))
        return long_day, placed

    def place_bike(
        self, bp: pr.BikePlan, w: pe.Week, quality: Sequence[str], want_long: bool
    ) -> Tuple[Optional[dt.date], List[Tuple[str, dt.date]]]:
        long_day, q_days = self._days(w, "bike")
        gap = int(pb.RULES["last_quality_days_before_race"])
        if long_day is not None and not (want_long and bp.rideable(long_day)):
            if want_long:
                bp.ctx.warnings.append(
                    {
                        "id": "long_dropped",
                        "dates": [w.start.isoformat(), w.end.isoformat()],
                        "detail": pr._FALLBACK_TEXT["long_dropped"],
                    }
                )
            long_day = None
        days = [d for d in q_days if bp.rideable(d) and (bp.inputs.race_date - d).days >= gap]
        lost = [d for d in q_days if d not in days][: max(0, len(quality) - len(days))]
        if lost:  # release review F1: as the run's (place)
            bp.ctx.warnings.append(_lost_quality_warning(w, "bike", lost, bp.inputs.race_date, gap))
        return long_day, list(zip(quality, days))

    def swim_days(self, w: pe.Week) -> Tuple[Optional[dt.date], List[dt.date]]:
        return self._days(w, "swim")

    def record(self, sport: str, sessions: Iterable[pe.Session]) -> None:
        """A planner is done: its sessions take their days."""
        self.done.add(sport)
        for s in sessions:
            if s.role in ("race", "b_race") or s.history:
                continue
            day = self.taken.setdefault(s.date, {})
            day[s.sport] = day.get(s.sport, 0) + 1


def _lost_quality_warning(
    w: pe.Week, sport: str, lost: Sequence[dt.date], race_date: dt.date, gap: int
) -> Dict[str, Any]:
    """quality_dropped for the week layout's quality days of `sport` its planner cannot take (release review
    F1): a day under the last-quality gap before the race, or one no longer open to the sport (blocked, a rest
    day, the calendar's). Before, the session was left out with no word and quality_said failed."""
    what = {"run": "run quality session", "bike": "quality ride", "swim": "quality swim"}[sport]
    why = [
        f"{d.isoformat()} is under {gap} days before the race"
        if (race_date - d).days < gap
        else f"{d.isoformat()} is not open for it (blocked, a rest day or the calendar's)"
        for d in lost
    ]
    return {
        "id": "quality_dropped",
        "dates": [w.start.isoformat()] + [d.isoformat() for d in lost],
        "detail": f"no {what} on the week layout's day for it: " + "; ".join(why),
    }
