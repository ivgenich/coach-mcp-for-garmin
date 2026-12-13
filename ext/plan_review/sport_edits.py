"""Accepted changes on the rides and the swims: the remade sessions and the per-sport caps."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Mapping, Optional, Tuple

import plan_engine as pe

from plan_review.rules import SPORT_EASY, SPORT_EPS, SPORT_QUALITY, SPORT_UNITS
from plan_review.sessions import _week_of, _weeks, amount_of, session_sport
from plan_review.sport_rules import _steps_time
from plan_review.run_edits import _Refused, _week_for


# --- v4 step E: accepted changes to the rides and the swims ----------------------------------------------------------


def _sport_sessions(week: Mapping[str, Any], sport: str) -> List[Dict[str, Any]]:
    return [
        s
        for s in week.get("sessions") or []
        if isinstance(s, dict) and s.get("role") not in ("race", "b_race") and session_sport(s) == sport
    ]


def _sport_totals(week: Dict[str, Any], sport: str) -> None:
    """The week's sports.<sport> planned and long volume after a patch, in the shape the planner wrote: a
    bike-only plan's ride entry is {target_min, planned_min, long_min}; a triathlon or multisport plan's ride
    entry, like every swim entry, is {unit, target, planned, long}. The keys the entry has are the ones
    updated, and no key is added."""
    own = _sport_sessions(week, sport)
    total = sum(amount_of(s, sport) for s in own)
    longs = [amount_of(s, sport) for s in own if s.get("role") == "long"]
    sports = week.get("sports")
    entry = sports.get(sport) if isinstance(sports, dict) else None
    if isinstance(entry, dict):
        planned_key, long_key = ("planned_min", "long_min") if "planned_min" in entry else ("planned", "long")
        entry[planned_key] = int(round(total))
        entry[long_key] = int(round(max(longs))) if longs else None
    week["sessions"] = sorted(week.get("sessions") or [], key=lambda s: (str(s.get("date")), str(s.get("key"))))


class _Remaker:
    """Builds a shorter ride or swim (or an easy one in place of a quality one) with its planner's own session
    builder, at the targets the stored plan uses: a ride's power or heart-rate targets, a swim's pool and
    threshold."""

    def __init__(self, body: Mapping[str, Any], sport: str) -> None:
        import plan_bike
        import plan_swim

        self.sport = sport
        raw = body.get("start")
        start: Mapping[str, Any] = raw if isinstance(raw, dict) else {}
        self.targets = plan_bike.Targets("none")
        self.setup = plan_swim.SwimSetup(25.0, None, None, None)
        if sport == "bike":
            mode = str(start.get("targets") or "")
            if mode not in ("power", "hr", "none"):
                mode = "none"
                for w in _weeks(body):
                    for s in _sport_sessions(w, "bike"):
                        for st, _t in _steps_time(s.get("steps")):
                            if "power_pct" in st:
                                mode = "power"
                            elif "hr_zone" in st and mode != "power":
                                mode = "hr"
            ftp = start.get("ftp_w")
            self.targets = plan_bike.Targets(
                mode, int(ftp) if isinstance(ftp, int) and not isinstance(ftp, bool) else None
            )
            return
        pool_raw = start.get("pool")
        pool: Mapping[str, Any] = pool_raw if isinstance(pool_raw, dict) else {}
        unit_m = plan_swim.YARD_M if pool.get("unit") == "yd" else 1.0
        length = float(pool.get("length") or 25.0) * unit_m
        threshold = None
        text = start.get("swim_threshold")
        if isinstance(text, str) and ":" in text:
            mm, ss = text.split(":", 1)
            secs = int(mm) * 60 + int(ss)
            threshold = 100.0 / secs if secs > 0 else None
        mean = None
        if threshold is None:
            # the recent mean swim speed the stored swims' minutes were estimated at: the middle of the speeds every
            # stored easy, technique and long swim allows with its minutes rounded (each step at its share of the
            # mean speed, the rests as they are)
            of_mean = plan_swim.SWIM_RULES["speed_of_mean"]
            lo, hi = 0.0, float("inf")
            for w in _weeks(body):
                for s in _sport_sessions(w, "swim"):
                    minutes = s.get("minutes")
                    if (
                        s.get("role") not in ("easy", "technique", "long")
                        or not isinstance(minutes, int)
                        or isinstance(minutes, bool)
                        or minutes < 1
                    ):
                        continue
                    work = rest = 0.0
                    for st, t in _steps_time(s.get("steps")):
                        if st.get("type") == "rest":
                            rest += float(st.get("time_s") or 0.0) * t
                        else:
                            work += float(st.get("distance_m") or 0.0) * t / float(of_mean.get(st.get("target"), 1.0))
                    low_s, high_s = (minutes - 0.5) * 60.0 - rest, (minutes + 0.5) * 60.0 - rest
                    if work > 0 and low_s > 0:
                        lo, hi = max(lo, work / high_s), min(hi, work / low_s)
            if 0 < lo <= hi < float("inf"):
                mean = (lo + hi) / 2
        self.setup = plan_swim.SwimSetup(round(length, 2), threshold, "stored" if threshold else None, mean)

    def make(self, s: Mapping[str, Any], role: str, amount: float) -> Optional[Dict[str, Any]]:
        """Session `s` as `role` of at most `amount` (minutes or metres); None when the planner has no such session
        at that size (an easy or long ride under 45 min, a swim under its smallest set or the 1500 m long swim)."""
        import plan_bike
        import plan_swim

        day = dt.date.fromisoformat(str(s["date"]))
        key = str(s["key"])
        if self.sport == "bike":
            br = plan_bike.RULES
            seconds = plan_bike.floor_s(amount * 60.0)
            if role == "easy":
                seconds = min(seconds, float(br["easy_max_s"]))
            if seconds < float(br["easy_min_s"]):
                return None
            return plan_bike.session_json(plan_bike.make_ride(key, day, role, seconds), self.targets)
        sr = plan_swim.swim_rules(pe.RULES)
        size_u = plan_swim._units(amount + 0.5, self.setup)  # a stored "m" is rounded to the metre
        if size_u <= 0:
            return None
        steps: Optional[Tuple[pe.Step, ...]]
        if role == "long":
            meters = plan_swim._m(size_u, self.setup)
            steps = (
                (plan_swim._st("interval", size_u, self.setup, "long"),)
                if meters >= float(sr["long_min_m"]) - 1.0
                else None
            )
        elif role == "technique":
            steps = plan_swim.technique_steps(size_u, self.setup, pe.RULES)
        else:
            steps = plan_swim.easy_steps(size_u, self.setup, pe.RULES)
            if steps is None:
                steps = plan_swim.technique_steps(size_u, self.setup, pe.RULES)
                role = "technique" if steps else role
            else:
                role = "easy"
        if not steps:
            return None
        out = plan_swim.session_json(plan_swim.make_swim(day, role, steps, key), self.setup, pe.RULES)
        # the smallest swim (sport_patch_problems' slack: a yard pool's sets round down in yards)
        return out if amount_of(out, "swim") >= float(sr["session_min_m"]) - 101.0 else None


def sport_steps(body: Mapping[str, Any], sport: str) -> Tuple[Dict[str, Tuple[float, float]], Dict[str, float]]:
    """The engine's long-session step on a stored plan's rides or swims (plan_ride.stored_ride_steps,
    plan_swim.stored_swim_steps): (problems {week start: (long, limit)}, limits), in minutes or metres."""
    import plan_ride
    import plan_swim

    if sport == "bike":
        problems, limits = plan_ride.stored_ride_steps(body)
        return ({k: (a / 60.0, b / 60.0) for k, (a, b) in problems.items()}, {k: v / 60.0 for k, v in limits.items()})
    return plan_swim.stored_swim_steps(body)


def _sport_long_steps(
    body: Dict[str, Any], sport: str, today: dt.date, base: Optional[Mapping[str, Any]] = None
) -> bool:
    """_keep_long_steps for the rides or swims: each later long session the engine's step rule now holds lower
    (sport_steps: the last normal week's long session that counts + 20 min or + 400 m; rule 7's holds around a B
    race are no reference, rules v5) is built shorter at its limit, in the weeks `base` (the stored plan; default
    `body` as it was) kept the rule in, after today. One that cannot be built shorter stays (the check then refuses
    the change). Only lowers; True when a session changed."""
    kept = set(sport_steps(base if base is not None else body, sport)[0])
    remaker: Optional[_Remaker] = None
    changed = False
    for _ in range(len(_weeks(body)) + 1):
        cut = False
        for start, (_long, limit) in sorted(sport_steps(body, sport)[0].items()):
            week = _week_of(body, start)
            longs = [
                s
                for s in _sport_sessions(week or {}, sport)
                if s.get("role") == "long" and str(s.get("date")) > today.isoformat()
            ]
            if start in kept or week is None or not longs:
                continue
            s = max(longs, key=lambda x: amount_of(x, sport))
            remaker = remaker or _Remaker(body, sport)
            new = remaker.make(s, "long", limit)
            if new is not None and amount_of(new, sport) < amount_of(s, sport):
                week["sessions"][week["sessions"].index(s)] = new
                _sport_totals(week, sport)
                cut = True
            break  # the next week's limit counts from this one: the chain again
        if not cut:
            break
        changed = True
    return changed


def _sport_cap_week(
    body: Dict[str, Any],
    week: Dict[str, Any],
    sport: str,
    limit: float,
    today: dt.date,
    done: Optional[Mapping[str, float]],
) -> bool:
    """_cap_week for one sport in its unit: the sessions up to today count as done (`done`; without it as
    planned), then the easy sessions after today get shorter first (the longest first; dropped under the
    planner's smallest), then the long one, then the quality ones are dropped from the last."""
    remaker = _Remaker(body, sport)
    eps = SPORT_EPS[sport]
    fixed = 0.0
    for s in _sport_sessions(week, sport):
        if str(s["date"]) < today.isoformat():
            fixed += amount_of(s, sport) if done is None else float(done.get(str(s["key"]), 0.0))
        elif str(s["date"]) == today.isoformat():
            fixed += amount_of(s, sport)
    rest = max(limit - fixed, 0.0)
    changed = False
    for _ in range(40):
        future = [s for s in _sport_sessions(week, sport) if str(s["date"]) > today.isoformat()]
        total = sum(amount_of(s, sport) for s in future)
        if total <= rest + eps:
            break
        excess = total - rest
        easies = [s for s in future if s.get("role") in SPORT_EASY[sport]]
        longs = [s for s in future if s.get("role") == "long"]
        quality = [s for s in future if s.get("role") in SPORT_QUALITY[sport]]
        pick = (
            max(easies, key=lambda x: (amount_of(x, sport), str(x["key"])))
            if easies
            else longs[0]
            if longs
            else quality[-1]
            if quality
            else None
        )
        if pick is None:
            break
        sessions = week["sessions"]
        new = (
            None
            if pick.get("role") in SPORT_QUALITY[sport]
            else remaker.make(pick, str(pick["role"]), amount_of(pick, sport) - excess)
        )
        if new is None or amount_of(new, sport) >= amount_of(pick, sport):
            sessions.remove(pick)
        else:
            sessions[sessions.index(pick)] = new
        changed = True
    _sport_totals(week, sport)
    return changed


def _sport_easy(body: Dict[str, Any], week: Dict[str, Any], s: Dict[str, Any], sport: str) -> None:
    """A quality ride or swim becomes an easy one of at most its length (dropped when none fits)."""
    new = _Remaker(body, sport).make(s, "easy", amount_of(s, sport))
    if new is None or amount_of(new, sport) > amount_of(s, sport):
        week["sessions"].remove(s)
    else:
        week["sessions"][week["sessions"].index(s)] = new
    _sport_totals(week, sport)


def _apply_sport_edit(
    body: Dict[str, Any],
    e: Mapping[str, Any],
    today: dt.date,
    done: Optional[Mapping[str, float]],
    stored: Optional[Mapping[str, Any]] = None,
    caps: Optional[Dict[str, float]] = None,
) -> bool:
    """_apply_edit for an edit of the rides or the swims (its "sport"; amounts in that sport's unit). caps: a
    cap_week or cut_week that changed the week records its cap under sport_cap_key (_review_basis stores it)."""
    sport = str(e.get("sport"))
    if sport not in SPORT_UNITS:
        raise _Refused("unknown_sport", sport, None)
    op = e.get("op")
    quality = SPORT_QUALITY[sport]
    if op == "easy_day":
        day = str(e["date"])
        if day < today.isoformat():
            raise _Refused("past_day", day, today.isoformat())
        for w in _weeks(body):
            for s in _sport_sessions(w, sport):
                if str(s.get("date")) == day and s.get("role") in quality:
                    _sport_easy(body, w, s, sport)
                    return True
        return False
    if op not in ("cap_week", "cut_week", "cap_long", "easy_quality"):
        raise _Refused("unknown_edit", op, None)
    week = _week_for(body, str(e.get("week_start")), today)
    if op in ("cap_week", "cut_week"):
        if op == "cap_week":
            limit = float(e["amount"])
        else:
            base = _week_of(stored, str(e.get("week_start"))) if stored is not None else None
            limit = sum(amount_of(s, sport) for s in _sport_sessions(base or week, sport)) * (1 - float(e["share"]))
        longs_before = [s for s in _sport_sessions(week, sport) if s.get("role") == "long"]
        changed = _sport_cap_week(body, week, sport, limit, today, done)
        if changed and caps is not None:
            key = sport_cap_key(sport, str(week.get("start")))
            caps[key] = min(caps.get(key, limit), limit)
        if changed and longs_before != [s for s in _sport_sessions(week, sport) if s.get("role") == "long"]:
            _sport_long_steps(body, sport, today, stored)
        return changed
    if op == "cap_long":
        long = next(
            (s for s in _sport_sessions(week, sport) if s.get("role") == "long" and str(s["date"]) > today.isoformat()),
            None,
        )
        amount = float(e["amount"])
        if long is None or amount >= amount_of(long, sport) - SPORT_EPS[sport]:
            return False
        new = _Remaker(body, sport).make(long, "long", amount)
        if new is None:
            raise _Refused(f"{sport}_long_min", amount, "the planner's shortest long session")
        week["sessions"][week["sessions"].index(long)] = new
        _sport_totals(week, sport)
        _sport_long_steps(body, sport, today, stored)
        return True
    changed = False
    for s in list(_sport_sessions(week, sport)):
        if s.get("role") in quality and str(s["date"]) > today.isoformat():
            _sport_easy(body, week, s, sport)
            changed = True
    return changed


def sport_cap_key(sport: str, start: str) -> str:
    """apply_changes' caps key of a ride or swim cap of the week starting `start` (a run cap's key is `start`)."""
    return f"{sport}@{start}"
