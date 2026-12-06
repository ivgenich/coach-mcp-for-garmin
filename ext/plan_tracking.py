"""Tracking the plan's own sessions against finished activities (PLAN_TRACKING=on, Stage 3).

The plan tracked is the account's active plan (plan_store.tracked_plan); a draft is never tracked, so
without an active plan nothing is stored and the readers answer None. Tracking works on the plan's own
sessions (date, sport, role) without any Garmin write. A Garmin workout id on a
session's row (Stage 2) is only an optional link, through which Garmin's own associatedActivityId wins.

Rules (fixed; docs/training-plan.md "Tracking"):
- Matching is status_common.match_completion_pairs with one day early or late (MAX_EARLY_DAYS,
  MAX_LATE_DAYS) and not_before = the plan's activation (its creation for a row without one), so an activity from before
  the plan never completes one of its sessions. Each activity completes at most one session (an id listed
  twice counts once; a brick's multisport activity its ride and its run); the most sessions are completed
  and, of those ways, the most on their own day.
- On one day the bigger run is offered first (by distance, then time, not by start time), so a warm-up jog
  before a long run does not turn the long run partial; of two sessions on one day the long or quality one
  is offered the run first, and a run too short for it goes to the easy one when it is a full run for that
  (the two swap runs when each is a full run for the other's session).
- v4: a session pairs only with activities of its own sport (session_sport: its "sport", else its key's slot):
  a run, the brick run (-brick) included, with a run; a ride with a ride (indoor and virtual ones too); a swim
  with a pool or open-water swim; a triathlon race with Garmin's multisport activity, and a brick recorded
  as one multisport activity settles the day's -bike and -brick together (_multisport_bricks). A run moves
  to another session of the day only when that session is of its sport. Two sessions on a day are settled each on its
  own, and an activity of the sport of another session planned that day never counts toward `replaced`.
- A matched run under PARTIAL_SHARE (80%) of the planned distance or of the planned time is `partial`;
  otherwise `done` (exactly 80% is done: _under_share compares exactly); a day early or late adds
  `_early` / `_late`.
- A session left without a run is settled only when the data covers its whole window (its early day is in
  the data, its late day too and is over): then it is `replaced` when other sports that day add up to
  REPLACED_SHARE (80%) of its planned time, else `missed`. get_daily_status's two days never settle one;
  get_weekly_status's 14 days do, except from a failed activity search (activities None: nothing) or from
  the days a full page may lack (cut: only from the day after its oldest activity).
- A stored done, partial or replaced link stays as it is when its activity is not in the data being matched
  (a later refresh with fewer days never undoes it) or started before not_before.

The links are written to plan_workouts (plan_store.save_links: a session without a Garmin row gets a
`local` row) by refresh_links(), which get_daily_status calls with yesterday's and today's activities,
get_weekly_status with its 14 days and plan_review_week (Stage 4) with a week's: best effort, it never raises
and logs only a fixed text with the exception's type. It returns the plan state it read and wrote (a
PlanState, or None without a plan), which today_plan(), ours_by_garmin_id(), recent_pain() and week_counts()
take as `state=` so one report reads the plan (and its feedback) once; without it they read the stored links
back themselves. None raises. recent_pain() gives get_daily_status the logged pain behind its pain cap, and
recent_day_pain() (daily status rules v4, 1.2.5) the pain logged by date (log_feedback's date form, any session
that is not a plan session), which needs no plan. week_feedback_by_date() (1.2.5) gives get_weekly_status the
week's effort and pain logged by date; it needs no plan, and no weekly rule reads it.
Nothing here logs a value from Garmin, the store or the caller.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import threading
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import plan_sports
import plan_store as ps
import status_common as sc

LOG = logging.getLogger("garmin_ext.plans")

MAX_EARLY_DAYS = 1
MAX_LATE_DAYS = 1
PARTIAL_SHARE = 0.80
REPLACED_SHARE = 0.80
# Sessions tracked: every role of the plan's own sessions. A B race (a triathlon) is not one the matcher could pair.
UNTRACKED_ROLES = frozenset({"b_race"})
SPORT = "run"  # a session without a sport (every session of a run plan); v4: a session's own "sport" wins
SPORTS = ("run", "bike", "swim")
# v4: a session without a "sport" takes it from its key's slot (plan_sports.session_sport): -bike rides, -swim
# swims; -run, -race, -b and the brick run (-brick) are runs. A triathlon race (sport "tri" or "triathlon") pairs
# with Garmin's multisport activity.
TRI = "tri"
TRI_SPORTS = frozenset({"tri", "triathlon"})
TRI_TYPE_KEYS = frozenset({"multi_sport", "multisport", "triathlon"})
DONE = ("done", "done_early", "done_late")
PARTIAL = ("partial", "partial_early", "partial_late")
SETTLED_POSITIVE = DONE + PARTIAL + ("replaced",)
MOVED = ("done_early", "done_late", "partial_early", "partial_late")
# Offered a same-day run before the other sessions of that day (plan_engine's long, race and quality roles).
FIRST_ROLES = frozenset({"long", "race", "threshold", "intervals", "mp"})
# get_daily_status' pain cap (recent_pain, recent_day_pain): pain at or above this, or sharp pain. The same number
# as log_feedback's progression_hold (plan_tools.HOLD_PAIN) and the weekly review's A6 (plan_review.REVIEW_RULES["pain"]).
PAIN_CAP = 4

_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {}
# The failure a best-effort reader expects: the plan database did not answer. Anything else it catches is
# logged as an ERROR with the place it was raised (status_common.log_soft_failure).
_EXPECTED = (ps.StoreError,)


def _soft(text: str, exc: BaseException, expected: Tuple[type, ...] = _EXPECTED) -> None:
    sc.log_soft_failure(LOG, text, exc, expected)


# --- configuration (plan_tools.register) ----------------------------------------------------------------------


def configure(store_factory: Optional[Callable[[], Optional[ps.PlanStore]]]) -> None:
    """Turn tracking on (a function giving the PlanStore) or off (None). plan_tools.register calls it when
    PLAN_TRACKING=on; the status reports then add the plan through configured_store()."""
    with _LOCK:
        if store_factory is None:
            _STATE.pop("factory", None)
        else:
            _STATE["factory"] = store_factory


def configured_store() -> Optional[ps.PlanStore]:
    """The PlanStore when tracking is on, else None. Never raises."""
    with _LOCK:
        factory: Optional[Callable[[], Optional[ps.PlanStore]]] = _STATE.get("factory")
    if factory is None:
        return None
    try:
        return factory()
    except Exception as exc:  # noqa: BLE001 - tracking is best effort: the factory is the caller's
        _soft("plans: the plan store is not available for tracking", exc)
        return None


def account_fp(store: Optional[ps.PlanStore], profile_id: Any) -> Optional[str]:
    """The account fingerprint for a Garmin profile id, or None (no id, or the database did not answer)."""
    if store is None or profile_id is None or isinstance(profile_id, bool):
        return None
    try:
        return str(store.account_fp(profile_id))
    except Exception as exc:  # noqa: BLE001 - the report goes on without the plan; a bug is logged as an error
        _soft("plans: no account for tracking", exc, (ps.StoreError, ValueError))
        return None


# --- the plan's sessions ----------------------------------------------------------------------------------------


def plan_sessions(body: Any) -> List[Dict[str, Any]]:
    """The tracked sessions of a stored plan body: key, date, role, km, minutes, dto_hash; by date."""
    out = []
    weeks = body.get("weeks") if isinstance(body, dict) else None
    for week in weeks if isinstance(weeks, list) else []:
        for s in week.get("sessions") or [] if isinstance(week, dict) else []:
            if not isinstance(s, dict) or s.get("role") in UNTRACKED_ROLES:
                continue
            try:
                day = dt.date.fromisoformat(str(s.get("date")))
                key = ps.check_workout_key(s.get("key"))
            except ValueError:
                continue
            role = s.get("role")
            if not isinstance(role, str):
                continue
            km = sc.num(s.get("km"))
            minutes = sc.num(s.get("minutes"))
            text = json.dumps(s, sort_keys=True, separators=(",", ":"), default=str)
            out.append(
                {
                    "key": key,
                    "date": day,
                    "role": role,
                    "km": km,
                    "minutes": minutes,
                    "dto_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "sport": session_sport(s, key),
                    "hard_or_long": bool(s.get("hard_or_long")),
                }
            )
    return sorted(out, key=lambda x: (x["date"], x["key"]))


def session_sport(session: Mapping[str, Any], key: str) -> str:
    """A stored session's sport: its own "sport" (run, bike, swim; tri or triathlon: TRI), else its key's slot
    (plan_sports.SLOT_SPORT; any other slot, the brick run's included, is a run)."""
    slot = plan_sports.key_slot(key)
    sport = plan_sports.session_sport(session, slot)
    if sport in SPORTS:
        return sport
    if sport in TRI_SPORTS:
        return TRI
    return plan_sports.session_sport({}, slot)  # a sport this module does not track: its key's slot


def _activity_sport(type_key: Any) -> str:
    """status_common.completion_sport (indoor and virtual rides are rides, pool and open water swims swims), and
    Garmin's multisport (triathlon) activity TRI."""
    if isinstance(type_key, str) and type_key.strip().lower() in TRI_TYPE_KEYS:
        return TRI
    return sc.completion_sport(type_key)


def _not_before(plan: Mapping[str, Any], tz: dt.tzinfo) -> Optional[dt.datetime]:
    """The plan's activation (its creation for a row without one) as a naive local time."""
    moment = plan.get("activated_at") or plan.get("created_at")
    if not isinstance(moment, dt.datetime):
        return None
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(tz).replace(tzinfo=None)


def _int_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and 0 < value < 2**63:
        return value
    if isinstance(value, str) and value.isdigit() and len(value) < 19:
        return int(value) or None
    return None


def _parts(item: Mapping[str, Any]) -> Optional[FrozenSet[str]]:
    """The sports (run, bike, swim) of a multisport activity's legs from Garmin's childTypes (transitions and
    other types left out), or None when the list item does not give them."""
    types = item.get("childTypes")
    if not isinstance(types, list) or not types:
        return None
    return frozenset(g for g in (sc.sport_group(t) for t in types if isinstance(t, str)) if g in SPORTS)


def normalize_activities(activities: Any, tz: dt.tzinfo) -> List[Dict[str, Any]]:
    """Garmin activity-list items -> {id, date, start, sport, distance_m, duration_s, parts}, by start time
    (parts: a multisport activity's leg sports, _parts; None otherwise). An activity id listed twice (a list
    page repeated) counts once: its first item."""
    out = []
    seen: Set[int] = set()
    for a in activities if isinstance(activities, list) else []:
        if not isinstance(a, dict):
            continue
        aid = _int_id(a.get("activityId"))
        day, start = sc.activity_times(a, tz)
        if aid is None or day is None or aid in seen:
            continue
        seen.add(aid)
        distance = sc.num(a.get("distance"))
        duration = sc.num(a.get("duration")) or sc.num(a.get("movingDuration"))
        sport = _activity_sport(sc.dig(a, "activityType", "typeKey"))
        out.append(
            {
                "id": aid,
                "date": day,
                "start": start,
                "sport": sport,
                "distance_m": distance if distance is not None and distance > 0 else None,
                "duration_s": duration if duration is not None and duration > 0 else None,
                "parts": _parts(a) if sport == TRI else None,
            }
        )
    return sorted(
        out, key=lambda x: (x["start"] or dt.datetime(x["date"].year, x["date"].month, x["date"].day), x["id"])
    )


def garmin_links(scheduled: Any) -> Dict[int, int]:
    """Garmin workout id -> associatedActivityId from calendar entries (ds.schedule_entries)."""
    out = {}
    for e in scheduled if isinstance(scheduled, list) else []:
        if not isinstance(e, dict):
            continue
        wid, aid = _int_id(e.get("workoutId")), _int_id(e.get("associatedActivityId"))
        if wid is not None and aid is not None:
            out[wid] = aid
    return out


def _under_share(done: float, planned: float, share: float) -> bool:
    """done < share * planned, read exactly: both sides at millisecond (millimetre) precision and the share
    in whole percent, so exactly 80% of the planned value is not under it (0.8 * 48 * 60 in floating point
    is 2304.0000000000005, above 38:24)."""
    return round(done * 1000) * 100 < round(share * 100) * round(planned * 1000)


def _partial(session: Mapping[str, Any], act: Mapping[str, Any]) -> bool:
    """Under PARTIAL_SHARE of the planned distance or of the planned time; a ride (v4) by its minutes only."""
    km, minutes = session.get("km"), session.get("minutes")
    if session.get("sport", SPORT) == "bike":
        km = None
    if km and act.get("distance_m") is not None and _under_share(act["distance_m"], km * 1000, PARTIAL_SHARE):
        return True
    return bool(
        minutes and act.get("duration_s") is not None and _under_share(act["duration_s"], minutes * 60, PARTIAL_SHARE)
    )


def _shifted(base: str, gap: int) -> str:
    return base + ("_early" if gap < 0 else "_late" if gap > 0 else "")


def _start_of(act: Mapping[str, Any]) -> dt.datetime:
    day = act["date"]
    return act.get("start") or dt.datetime(day.year, day.month, day.day)


def _size_order(act: Mapping[str, Any]) -> Tuple[Any, ...]:
    """Activities by day, then the biggest run first (distance, then time), then start and id."""
    return (act["date"], -(act.get("distance_m") or 0.0), -(act.get("duration_s") or 0.0), _start_of(act), act["id"])


def _session_order(s: Mapping[str, Any]) -> Tuple[Any, ...]:
    """Sessions by day, the long and quality ones first, then the bigger one, then the key."""
    return (
        s["date"],
        0 if s.get("role") in FIRST_ROLES else 1,
        -(s.get("km") or 0.0),
        -(s.get("minutes") or 0.0),
        s["key"],
    )


def _settles(session: Mapping[str, Any], first: dt.date, last: dt.date, today: Optional[dt.date]) -> bool:
    """The data first..last covers the session's whole window and its late day is over (first: the first
    day the data covers whole)."""
    late = session["date"] + dt.timedelta(days=MAX_LATE_DAYS)
    return (
        session["date"] - dt.timedelta(days=MAX_EARLY_DAYS) >= first
        and late <= last
        and (today is None or late < today)
    )


def compute_links(
    sessions: Sequence[Mapping[str, Any]],
    rows: Iterable[Mapping[str, Any]],
    activities: Sequence[Mapping[str, Any]],
    garmin: Mapping[int, int],
    *,
    first: dt.date,
    last: dt.date,
    not_before: Optional[dt.datetime],
    today: Optional[dt.date] = None,
    whole_from: Optional[dt.date] = None,
) -> List[Dict[str, Any]]:
    """The links to store (plan_store.check_link items), pure. activities are normalize_activities() items
    covering the days first..last; rows the stored links (plan_store.links); garmin from garmin_links();
    today the local date (a session is settled missed or replaced only once its late day is over; None:
    no such check); whole_from the first day the activities surely cover whole when that is after first
    (a list that may be cut; dt.date.max: none, a failed search), so no session is settled from days the
    data may lack."""
    settle_first = max(first, whole_from) if whole_from is not None else first
    stored = {r["workout_key"]: r for r in rows}
    by_id = {a["id"]: a for a in activities}
    acts = sorted((a for a in activities if first <= a["date"] <= last), key=_size_order)
    in_data = {a["id"] for a in acts}
    lo, hi = first - dt.timedelta(days=MAX_EARLY_DAYS), last + dt.timedelta(days=MAX_LATE_DAYS)

    def keeps(row: Optional[Mapping[str, Any]]) -> bool:
        """A stored positive link this data cannot redo: its activity is not in it, or predates not_before."""
        if not row or row.get("link_status") not in SETTLED_POSITIVE:
            return False
        aid = row.get("linked_activity_id")
        if aid not in in_data:
            return True
        return not_before is not None and _start_of(by_id[aid]) < not_before

    candidates = sorted(
        (s for s in sessions if lo <= s["date"] <= hi and not keeps(stored.get(s["key"]))), key=_session_order
    )
    keys = {s["key"] for s in candidates}
    taken = {
        r.get("linked_activity_id")
        for k, r in stored.items()
        if k not in keys and r.get("link_status") in SETTLED_POSITIVE
    }
    acts = [a for a in acts if a["id"] not in taken]
    sched = []
    for s in candidates:
        wid = (stored.get(s["key"]) or {}).get("garmin_workout_id")
        sched.append(
            {
                "date": s["date"].isoformat(),
                "sport": s.get("sport", SPORT),
                "activity_id": garmin.get(wid) if wid is not None else None,
            }
        )
    pairs = sc.match_completion_pairs(
        sched,
        [{"date": a["date"].isoformat(), "start": a["start"], "sport": a["sport"], "id": a["id"]} for a in acts],
        max_early_days=MAX_EARLY_DAYS,
        max_late_days=MAX_LATE_DAYS,
        not_before=not_before,
    )
    _hand_to_the_fitting_session(candidates, sched, pairs, acts)
    used = {acts[p[0]]["id"] for p in pairs if p is not None and p[0] is not None}
    bricks = _multisport_bricks(candidates, pairs, acts, used, not_before)
    out = []
    for s, pair, item in zip(candidates, pairs, sched):
        status: Optional[str] = None
        linked: Optional[int] = None
        if s["key"] in bricks:
            status, linked = bricks[s["key"]]
        elif pair is not None and pair[0] is None:
            status, linked = "done", item["activity_id"]
        elif pair is not None and pair[0] is not None:
            act = acts[pair[0]]
            base = "partial" if _partial(s, act) else "done"
            # Garmin's own link names the session: no early or late label, whatever the dates say.
            status = base if item["activity_id"] is not None else _shifted(base, pair[1])
            linked = act["id"]
        elif _settles(s, settle_first, last, today):
            # v4: of another sport than the session's, and not the sport of another planned session that day (a
            # ride on a day with a run and a planned ride is that ride's, not the run's replacement)
            mine = s.get("sport", SPORT)
            planned = {x.get("sport", SPORT) for x in sessions if x["date"] == s["date"] and x["key"] != s["key"]}
            others = [
                a
                for a in acts
                if a["date"] == s["date"]
                and a["sport"] != mine
                and a["sport"] not in planned
                and a["id"] not in used
                and a["duration_s"]
                and (not_before is None or _start_of(a) >= not_before)
            ]
            total = sum(a["duration_s"] for a in others)
            if s.get("minutes") and others and not _under_share(total, s["minutes"] * 60, REPLACED_SHARE):
                best = max(others, key=lambda a: (a["duration_s"], -a["id"]))
                status, linked = "replaced", best["id"]
                used.add(best["id"])
            else:
                status = "missed"
        row = stored.get(s["key"])
        if status is None and row is not None and row.get("link_status") not in DONE + PARTIAL:
            # Not settled by this data: a stored missed or replaced stays (only a matched run changes it).
            status, linked = row.get("link_status"), row.get("linked_activity_id")
        if status is None and row is None:
            continue
        out.append(
            {
                "workout_key": s["key"],
                "date_local": s["date"],
                "role": s["role"],
                "dto_hash": s["dto_hash"],
                "linked_activity_id": linked,
                "link_status": status,
            }
        )
    return sorted(out, key=lambda x: (x["date_local"], x["workout_key"]))


def _multisport_bricks(
    candidates: Sequence[Mapping[str, Any]],
    pairs: Sequence[Optional[Tuple[Optional[int], int]]],
    acts: Sequence[Mapping[str, Any]],
    used: Set[int],
    not_before: Optional[dt.datetime],
) -> Dict[str, Tuple[str, int]]:
    """v4: a brick recorded as one Garmin multisport activity (the watch's multisport or triathlon profile).
    The day's brick run (-brick) and its ride (the day's -bike session), those of them the matcher left without
    an activity, pair together with one unused multisport activity from a day before to a day after (the
    nearest day first, then the one holding more of them, then the longest): `partial` when it lasted under
    PARTIAL_SHARE of their planned minutes together, else `done`, with `_early` / `_late` as any match. When
    Garmin lists the activity's legs (childTypes) it pairs only the sessions whose sport is among them (a brick
    stopped after the ride: the ride, judged on its own minutes; the run stays unpaired, so missed) and none
    when it holds neither. Session key -> (status, activity id); the activities paired are added to `used`."""
    out: Dict[str, Tuple[str, int]] = {}
    for n, brick in enumerate(candidates):
        if plan_sports.key_slot(brick["key"]) != "brick":
            continue
        group = [
            m
            for m, s in enumerate(candidates)
            if s["date"] == brick["date"]
            and pairs[m] is None
            and (m == n or (s.get("sport", SPORT) == "bike" and plan_sports.key_slot(s["key"]) == "bike"))
        ]
        if not group:
            continue
        fits = []
        for a in acts:
            if (
                a["sport"] != TRI
                or a["id"] in used
                or not -MAX_EARLY_DAYS <= (a["date"] - brick["date"]).days <= MAX_LATE_DAYS
                or (not_before is not None and _start_of(a) < not_before)
            ):
                continue
            # its legs, when Garmin lists them, pick the sessions it holds: a brick stopped after the ride
            # (childTypes cycling only) pairs with the ride, and the run is left to the missed path
            held = [m for m in group if a.get("parts") is None or candidates[m].get("sport", SPORT) in a["parts"]]
            if held:
                fits.append((a, held))
        if not fits:
            continue
        act, held = min(
            fits,
            key=lambda f: (
                abs((f[0]["date"] - brick["date"]).days),
                -len(f[1]),
                -(f[0]["duration_s"] or 0.0),
                f[0]["id"],
            ),
        )
        planned = sum(float(candidates[m].get("minutes") or 0.0) for m in held)
        short = bool(
            planned and act["duration_s"] is not None and _under_share(act["duration_s"], planned * 60, PARTIAL_SHARE)
        )
        status = _shifted("partial" if short else "done", (act["date"] - brick["date"]).days)
        for m in held:
            out[candidates[m]["key"]] = (status, act["id"])
        used.add(act["id"])
    return out


def _hand_to_the_fitting_session(
    candidates: Sequence[Mapping[str, Any]],
    sched: Sequence[Mapping[str, Any]],
    pairs: List[Optional[Tuple[Optional[int], int]]],
    acts: Sequence[Mapping[str, Any]],
) -> None:
    """In place: a run matched (not Garmin-linked) to a session it is too short for moves to a session of
    the same day, at the same day gap, for which it is a full run: an unmatched one (two sessions, one run),
    or one whose own run is a full run for the first session (the two swap). Same day, so every gap and the
    matcher's count stay as they are."""
    for n, pair in enumerate(pairs):
        if pair is None or pair[0] is None or sched[n]["activity_id"] is not None:
            continue
        act = acts[pair[0]]
        if not _partial(candidates[n], act):
            continue
        for m, other in enumerate(candidates):
            if (
                m == n
                or sched[m]["activity_id"] is not None
                or other["date"] != candidates[n]["date"]
                or other.get("sport", SPORT) != candidates[n].get("sport", SPORT)
                or _partial(other, act)
            ):
                continue
            mine = pairs[m]
            if mine is None:
                pairs[m], pairs[n] = pair, None
                break
            if mine[0] is not None and not _partial(candidates[n], acts[mine[0]]):
                pairs[m], pairs[n] = pair, mine
                break


# --- store access (best effort) ---------------------------------------------------------------------------------


class PlanState:
    """One read of the tracked plan: the plan row, its sessions and its stored links by key; its feedback rows
    once a reader has read them (_feedback_rows: None until then), so one report reads them once."""

    __slots__ = ("plan", "sessions", "rows", "feedback")

    def __init__(self, plan: Dict[str, Any], sessions: List[Dict[str, Any]], rows: Dict[str, Dict[str, Any]]):
        self.plan, self.sessions, self.rows = plan, sessions, rows
        self.feedback: Optional[List[Dict[str, Any]]] = None


# Readers' default: read the plan state from the store (no state handed over).
_READ = object()


def _today(zone: dt.tzinfo) -> dt.date:
    return dt.datetime.now(dt.timezone.utc).astimezone(zone).date()


def whole_from(activities: Sequence[Mapping[str, Any]], cut: bool) -> Optional[dt.date]:
    """The first day a newest-first activity page surely holds whole: None when the page is complete, else
    the day after its oldest item (that day may have lost activities; no item: dt.date.max, none)."""
    if not cut:
        return None
    oldest = min((a["date"] for a in activities), default=None)
    return oldest + dt.timedelta(days=1) if oldest is not None and oldest < dt.date.max else dt.date.max


def refresh_plan(
    store: ps.PlanStore,
    plan: Mapping[str, Any],
    activities: Any,
    scheduled: Any,
    *,
    first: dt.date,
    last: dt.date,
    tz: Optional[dt.tzinfo] = None,
    today: Optional[dt.date] = None,
    rows: Optional[List[Dict[str, Any]]] = None,
    cut: bool = False,
) -> List[Dict[str, Any]]:
    """Match one stored plan (tracked_plan's row) against Garmin activities covering first..last and store
    the links; returns them. activities None: the activity search failed, so nothing is settled missed or
    replaced (Garmin's own links and the stored links still count). cut: the list is one full newest-first
    page that may lack the oldest days (nothing is settled from them). today: the local date (default: now
    in tz). rows: the plan's stored links when already read. Raises plan_store errors (refresh_links is the
    never-raising form)."""
    zone = tz or sc.zone()
    version_row = plan.get("version_row") or {}
    sessions = plan_sessions(version_row.get("body"))
    if not sessions:
        return []
    acts = normalize_activities(activities, zone)
    whole = dt.date.max if activities is None else whole_from(acts, cut)
    links = compute_links(
        sessions,
        store.links(plan["plan_id"]) if rows is None else rows,
        acts,
        garmin_links(scheduled),
        first=first,
        last=last,
        not_before=_not_before(plan, zone),
        today=today or _today(zone),
        whole_from=whole,
    )
    if links:
        store.save_links(plan["plan_id"], int(version_row.get("version") or plan["current_version"]), links)
    return links


def refresh_links(
    store: Optional[ps.PlanStore],
    account_fp: Optional[str],
    day: dt.date,
    activities: Any,
    scheduled: Any,
    *,
    first: Optional[dt.date] = None,
    last: Optional[dt.date] = None,
    tz: Optional[dt.tzinfo] = None,
    today: Optional[dt.date] = None,
    cut: bool = False,
) -> Optional[PlanState]:
    """Refresh the tracked plan's links from Garmin activities covering first..last (default: the day
    before `day` and `day`, as get_daily_status reads them; None: the search failed, and cut: a full page,
    as refresh_plan) and calendar entries (ds.schedule_entries, may be None). Returns the plan state with the links as refreshed (for the readers' state=), the state as
    read when the refresh failed after reading it, or None (no plan, or it could not be read). Best effort:
    never raises."""
    if store is None or not account_fp:
        return None
    state = None
    try:
        state = _plan_state(store, account_fp)
        if state is None:
            return None
        links = refresh_plan(
            store,
            state.plan,
            activities,
            scheduled,
            first=first or day - dt.timedelta(days=1),
            last=last or day,
            tz=tz,
            today=today,
            rows=list(state.rows.values()),
            cut=cut,
        )
        for link in links:
            row = dict(state.rows.get(link["workout_key"]) or {"state": ps.LOCAL_STATE, "garmin_workout_id": None})
            row.update(link)
            state.rows[link["workout_key"]] = row
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan links were not refreshed", exc)
    return state


def _plan_state(store: Optional[ps.PlanStore], account_fp: Optional[str]) -> Optional[PlanState]:
    if store is None or not account_fp:
        return None
    plan = store.tracked_plan(account_fp)
    if plan is None or not plan.get("version_row"):
        return None
    sessions = plan_sessions(plan["version_row"].get("body"))
    rows = {r["workout_key"]: r for r in store.links(plan["plan_id"])}
    return PlanState(plan, sessions, rows)


def _state(store: Optional[ps.PlanStore], account_fp: Optional[str], state: Any) -> Optional[PlanState]:
    """The state handed over (None: no plan), else read now."""
    if state is _READ:
        return _plan_state(store, account_fp)
    return state if isinstance(state, PlanState) else None


def _feedback_rows(store: Optional[ps.PlanStore], state: PlanState) -> List[Dict[str, Any]]:
    """The plan's feedback rows, read from the store on the first call for this state and kept on it."""
    if state.feedback is None:
        if store is None:  # a state handed over without its store: the reader answers as for a failed read
            raise ps.StoreError("plans: no plan store")
        state.feedback = list(store.feedback(state.plan["plan_id"]))
    return state.feedback


def main_session(sessions: Sequence[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    """The one session a day's `plan` shows (v4): the hard or long one, else the run, else the first (sessions
    in plan_sessions' order). None for no session."""
    hard = [s for s in sessions if s.get("hard_or_long") or s.get("role") in FIRST_ROLES]
    runs = [s for s in sessions if s.get("sport", SPORT) == SPORT]
    for found in (hard, runs, list(sessions)):
        if found:
            return found[0]
    return None


def _session_view(s: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    return {
        "workout_key": s["key"],
        "role": s["role"],
        "sport": s.get("sport", SPORT),
        "planned_km": s["km"],
        "planned_min": int(s["minutes"]) if s["minutes"] is not None else None,
        "link_status": (rows.get(s["key"]) or {}).get("link_status"),
    }


# 1.2.2: a fitness plan's block that ends within this many days of the report's day is said (block_ends)
BLOCK_ENDS_DAYS = 7
BLOCK_ENDS_TEXT = (
    "The plan's block ends on {end}: plan_preview with its plan_id and the same arguments plans the next block."
)


def block_ends(body: Any, day: dt.date) -> Optional[str]:
    """The hint for an active fitness plan (its stored body: inputs.goal fitness, fitness.end_date) whose block's
    last day is `day` or within BLOCK_ENDS_DAYS days after it: BLOCK_ENDS_TEXT with the day. None for any other
    plan, a block that ends later or is over, and a body that does not say."""
    if not isinstance(body, Mapping):
        return None
    inputs, fitness = body.get("inputs"), body.get("fitness")
    if not isinstance(inputs, Mapping) or inputs.get("goal") != "fitness" or not isinstance(fitness, Mapping):
        return None
    try:
        end = dt.date.fromisoformat(str(fitness.get("end_date")))
    except ValueError:
        return None
    return BLOCK_ENDS_TEXT.format(end=end.isoformat()) if 0 <= (end - day).days <= BLOCK_ENDS_DAYS else None


def today_plan(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """Today's session of the tracked plan: {workout_key, date, role, sport, planned_km, planned_min,
    link_status, feedback_due, feedback_for}. A day of the plan without a run gives role "rest" and None
    session fields. feedback_for is the key of yesterday's or today's done or partial session that has no
    feedback yet (feedback_due: there is one). On a day with more than one session (v4: a swim and a run, a
    brick's ride and run) the session fields are main_session()'s and `plans` lists every session of the day
    ({workout_key, role, sport, planned_km, planned_min, link_status}, by key); a day with one session or none
    has no `plans`. A fitness plan whose block ends within BLOCK_ENDS_DAYS days adds block_ends (block_ends()).
    None without a plan, outside its weeks, or on a failure.
    state: refresh_links()'s answer (None: no plan), else the plan is read here."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        plan, sessions, rows = got.plan, got.sessions, got.rows
        body = plan["version_row"].get("body") or {}
        weeks = [w for w in body.get("weeks") or [] if isinstance(w, dict)]
        starts = [str(w.get("start")) for w in weeks]
        ends = [str(w.get("end")) for w in weeks]
        if not weeks or not min(starts) <= day.isoformat() <= max(ends):
            return None
        given = {r["workout_key"] for r in _feedback_rows(store, got)}
        due = [
            s["key"]
            for s in sessions
            if day - dt.timedelta(days=1) <= s["date"] <= day
            and (rows.get(s["key"]) or {}).get("link_status") in DONE + PARTIAL
            and s["key"] not in given
        ]
        todays = [s for s in sessions if s["date"] == day]
        today = main_session(todays)
        out: Dict[str, Any] = {
            "workout_key": None,
            "date": day.isoformat(),
            "role": "rest",
            "sport": None,
            "planned_km": None,
            "planned_min": None,
            "link_status": None,
        }
        if today is not None:
            out.update(_session_view(today, rows))
        out["feedback_due"] = bool(due)
        out["feedback_for"] = due[-1] if due else None
        if len(todays) > 1:  # v4: only on a day with more than one session, so run plans keep their answers
            out["plans"] = [_session_view(s, rows) for s in todays]
        hint = block_ends(body, day)
        if hint is not None:  # 1.2.2: only then, so every other plan keeps its answer
            out["block_ends"] = hint
        return out
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: today's plan session could not be read", exc)
        return None


def day_sessions(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> List[Dict[str, Any]]:
    """Every session of the tracked plan on `day` for get_daily_status' recommendation (1.2.0 app test 9a):
    {workout_key, role, sport, hard_or_long, link_status, garmin_workout_id} (garmin_workout_id None while the
    session has no Garmin workout: plan writes off, or not committed). [] without a plan or on a failure.
    state: refresh_links()'s answer (None: no plan), else the plan is read here."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return []
        return [
            {
                "workout_key": s["key"],
                "role": s["role"],
                "sport": s.get("sport", SPORT),
                "hard_or_long": bool(s.get("hard_or_long")),
                "link_status": (got.rows.get(s["key"]) or {}).get("link_status"),
                "garmin_workout_id": _int_id((got.rows.get(s["key"]) or {}).get("garmin_workout_id")),
            }
            for s in got.sessions
            if s["date"] == day and s["role"] not in UNTRACKED_ROLES
        ]
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the day's plan sessions could not be read", exc)
        return []


def ours_by_garmin_id(
    store: Optional[ps.PlanStore], account_fp: Optional[str], workout_ids: Iterable[Any], *, state: Any = _READ
) -> Dict[int, Dict[str, Any]]:
    """Garmin workout id -> {workout_key, role} for the tracked plan's current workouts among workout_ids
    (a retired `key~hash` row, a replaced day's old workout, is not the plan's any more)."""
    try:
        wanted = {i for i in (_int_id(w) for w in workout_ids or []) if i is not None}
        got = _state(store, account_fp, state) if wanted else None
        if got is None:
            return {}
        return {
            int(r["garmin_workout_id"]): {"workout_key": r["workout_key"], "role": r["role"]}
            for r in got.rows.values()
            if r.get("garmin_workout_id") in wanted and "~" not in str(r.get("workout_key"))
        }
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan's Garmin workouts could not be read", exc)
        return {}


def _done_on(session: Mapping[str, Any], rows: Mapping[str, Mapping[str, Any]]) -> dt.date:
    """The day a session was done: its planned date, a day earlier or later when its link says so."""
    status = str((rows.get(session["key"]) or {}).get("link_status") or "")
    shift = -1 if status.endswith("_early") else 1 if status.endswith("_late") else 0
    planned: dt.date = session["date"]
    return planned + dt.timedelta(days=shift)


def _hard_or_long(session: Mapping[str, Any]) -> bool:
    return bool(session.get("hard_or_long")) or session.get("role") in FIRST_ROLES


def _hard_left(got: PlanState, day: dt.date) -> bool:
    """True when a session of `day` that is hard or long (main_session's test) is not done or partly done yet."""
    return any(
        t["date"] == day
        and _hard_or_long(t)
        and (got.rows.get(t["key"]) or {}).get("link_status") not in DONE + PARTIAL
        for t in got.sessions
    )


def recent_pain(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """The plan feedback behind get_daily_status' pain cap (daily status rules v3 and v4): of the plan's sessions
    planned or done (a day early or late, by its link) on `day` or the day before, the one whose feedback has pain
    of PAIN_CAP or more or sharp pain, the highest pain first (then sharp, then the latest date). {workout_key,
    date, role, sport, pain, pain_location, sharp, hard_left}: hard_left is True when a session of `day` that
    is hard or long (main_session's test) is not done or partly done yet. None without such feedback, without
    a plan, or on a failure. state: as for today_plan. recent_day_pain() reads the feedback by date."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        window = (day - dt.timedelta(days=1), day)
        by_key = {s["key"]: s for s in got.sessions}
        found = []
        for row in _feedback_rows(store, got):
            s = by_key.get(row.get("workout_key"))
            pain = sc.num(row.get("pain"))
            sharp = bool(row.get("sharp"))
            if s is None or not ((pain is not None and pain >= PAIN_CAP) or sharp):
                continue
            if s["date"] in window or _done_on(s, got.rows) in window:
                found.append((pain if pain is not None else -1, sharp, s["date"], s["key"], s, row))
        if not found:
            return None
        pain, sharp, _date, _key, s, row = max(found, key=lambda x: x[:4])
        return {
            "workout_key": s["key"],
            "date": s["date"].isoformat(),
            "role": s["role"],
            "sport": s.get("sport", SPORT),
            "pain": int(pain) if pain >= 0 else None,
            "pain_location": row.get("pain_location"),
            "sharp": sharp,
            "hard_left": _hard_left(got, day),
        }
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan's feedback could not be read", exc)
        return None


def recent_day_pain(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """The feedback by date behind get_daily_status' pain cap (daily status rules v4, 1.2.5): of the records
    log_feedback stored by date for `day` or the day before, the one with pain of PAIN_CAP or more or sharp pain,
    the highest pain first (then sharp, then the later date), as recent_pain() picks among plan sessions.
    {date, pain, pain_location, sharp, hard_left}: hard_left as recent_pain's, from the active plan's sessions of
    `day` (False without a plan). It needs no plan. None without such a record, without a store or an account,
    or on a failure. state: as for today_plan (None: no plan)."""
    if store is None or not account_fp:
        return None
    try:
        first = day - dt.timedelta(days=1)
        found = []
        for row in store.day_feedback(account_fp, first, day):
            when = row.get("day")
            pain = sc.num(row.get("pain"))
            sharp = bool(row.get("sharp"))
            if not isinstance(when, dt.date) or not first <= when <= day:
                continue
            if (pain is not None and pain >= PAIN_CAP) or sharp:
                found.append((pain if pain is not None else -1, sharp, when, row))
        if not found:
            return None
        pain, sharp, when, row = max(found, key=lambda x: x[:3])
        got = _state(store, account_fp, state)
        return {
            "date": when.isoformat(),
            "pain": int(pain) if pain >= 0 else None,
            "pain_location": row.get("pain_location"),
            "sharp": sharp,
            "hard_left": _hard_left(got, day) if got is not None else False,
        }
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the feedback by date could not be read", exc)
        return None


def feedback_by_date_summary(rows: Iterable[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """The week's feedback by date as numbers: days (records), rpe_max, pain_days (pain above 0), pain_max,
    pain_4_or_sharp_days (pain PAIN_CAP or more, or sharp) and by_day ({date, rpe, pain, pain_location, sharp}
    by date; the location is from the fixed list). None without a record."""
    by_day = [
        {
            "date": r["day"].isoformat(),
            "rpe": int(r["rpe"]) if sc.num(r.get("rpe")) is not None else None,
            "pain": int(r.get("pain") or 0),
            "pain_location": str(r.get("pain_location") or "none"),
            "sharp": bool(r.get("sharp")),
        }
        for r in sorted(rows, key=lambda r: r["day"])
        if isinstance(r.get("day"), dt.date)
    ]
    if not by_day:
        return None
    rpes = [d["rpe"] for d in by_day if d["rpe"] is not None]
    return {
        "days": len(by_day),
        "rpe_max": max(rpes) if rpes else None,
        "pain_days": sum(d["pain"] > 0 for d in by_day),
        "pain_max": max(d["pain"] for d in by_day),
        "pain_4_or_sharp_days": sum(d["pain"] >= PAIN_CAP or d["sharp"] for d in by_day),
        "by_day": by_day,
    }


def week_feedback_by_date(
    store: Optional[ps.PlanStore], account_fp: Optional[str], week_start: dt.date
) -> Optional[Dict[str, Any]]:
    """feedback_by_date_summary() of the account's feedback by date in the 7 days from week_start (1.2.5).
    It needs no plan. None without a record, without a store or an account, or on a failure."""
    if store is None or not account_fp:
        return None
    try:
        rows = store.day_feedback(account_fp, week_start, week_start + dt.timedelta(days=6))
        return feedback_by_date_summary(rows)
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the feedback by date could not be read", exc)
        return None


def _race_days(body: Mapping[str, Any], day: dt.date) -> List[Dict[str, Any]]:
    """The plan's A race and B races on `day` or later: {race: A or B, date, kind (B only), days_to}."""
    out: List[Dict[str, Any]] = []
    race = body.get("race")
    entries = [("A", race)] if isinstance(race, Mapping) else []
    entries += [("B", b) for b in body.get("b_races") or [] if isinstance(b, Mapping)]
    for label, entry in entries:
        try:
            date = dt.date.fromisoformat(str(entry.get("date")))
        except ValueError:
            continue
        if date >= day:
            item: Dict[str, Any] = {"race": label, "date": date.isoformat(), "days_to": (date - day).days}
            if label == "B" and isinstance(entry.get("kind"), str):
                item["kind"] = entry["kind"]
            out.append(item)
    return sorted(out, key=lambda r: (r["date"], r["race"]))


def _last_pain(store: Optional[ps.PlanStore], got: PlanState, day: dt.date) -> Optional[Dict[str, Any]]:
    """The latest feedback up to `day` with pain above 0 or sharp pain: {date (the day the session was done),
    workout_key, pain, sharp, progression_hold (pain of PAIN_CAP or more, or sharp: log_feedback's test)}."""
    by_key = {s["key"]: s for s in got.sessions}
    found = []
    for row in _feedback_rows(store, got):
        s = by_key.get(row.get("workout_key"))
        pain = sc.num(row.get("pain"))
        sharp = bool(row.get("sharp"))
        if s is None or not ((pain is not None and pain > 0) or sharp):
            continue
        done = _done_on(s, got.rows)
        if done <= day:
            found.append((done, s["key"], pain, sharp))
    if not found:
        return None
    done, key, pain, sharp = max(found, key=lambda x: (x[0], x[1]))
    return {
        "date": done.isoformat(),
        "workout_key": key,
        "pain": int(pain) if pain is not None else None,
        "sharp": sharp,
        "progression_hold": sharp or (pain is not None and pain >= PAIN_CAP),
    }


def plan_context(
    store: Optional[ps.PlanStore], account_fp: Optional[str], day: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """1.2.4: where `day` sits in the tracked plan, for get_daily_status' plan_context (facts the stored plan
    and its feedback hold; no rule): {week, weeks (the plan's last week number), phase, week_kind, races
    (_race_days), block_end and days_to_block_end (a fitness plan), last_pain (_last_pain)}. None without a
    plan, outside its weeks, or on a failure. state: as for today_plan."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        body = got.plan["version_row"].get("body") or {}
        weeks = [w for w in body.get("weeks") or [] if isinstance(w, dict)]
        current = next((w for w in weeks if str(w.get("start")) <= day.isoformat() <= str(w.get("end"))), None)
        if current is None:
            return None
        numbers = [w["week"] for w in weeks if isinstance(w.get("week"), int) and not isinstance(w.get("week"), bool)]
        out: Dict[str, Any] = {
            "week": current.get("week"),
            "weeks": max(numbers) if numbers else None,
            "phase": current.get("phase"),
            "week_kind": current.get("kind"),
            "races": _race_days(body, day),
        }
        fitness = body.get("fitness")
        if isinstance(fitness, Mapping):
            try:
                end = dt.date.fromisoformat(str(fitness.get("end_date")))
            except ValueError:
                pass
            else:
                out["block_end"], out["days_to_block_end"] = end.isoformat(), (end - day).days
        out["last_pain"] = _last_pain(store, got, day)
        return out
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan context could not be read", exc)
        return None


def _counts(statuses: List[Any]) -> Dict[str, Any]:
    return {
        "planned": len(statuses),
        "done": sum(st in DONE for st in statuses),
        "partial": sum(st in PARTIAL for st in statuses),
        "replaced": statuses.count("replaced"),
        "missed": statuses.count("missed"),
        "open": statuses.count(None),
        "moved": sum(st in MOVED for st in statuses),
    }


def _sport_order(sport: str) -> Tuple[int, str]:
    """Swim, bike, run (the race's order), then any other (a triathlon race) by name."""
    order = ("swim", "bike", "run")
    return (order.index(sport), "") if sport in order else (len(order), sport)


def week_counts(
    store: Optional[ps.PlanStore], account_fp: Optional[str], week_start: dt.date, *, state: Any = _READ
) -> Optional[Dict[str, Any]]:
    """The tracked plan's sessions in the 7 days from week_start by stored link: planned, done, partial,
    replaced, missed, open (not settled yet) and moved (done or partial a day early or late). A multisport
    plan (v4: its sessions are of more than one sport) adds by_sport: the same counts per sport with sessions
    that week (swim, bike, run, then a triathlon race as "tri"). A fitness plan whose block ends in that week
    or within BLOCK_ENDS_DAYS days after it adds block_ends (block_ends()). None without a plan, without
    sessions that week, or on a failure. state: as for today_plan."""
    try:
        got = _state(store, account_fp, state)
        if got is None:
            return None
        sessions, rows = got.sessions, got.rows
        end = week_start + dt.timedelta(days=6)
        week = [s for s in sessions if week_start <= s["date"] <= end]
        if not week:
            return None
        out = _counts([(rows.get(s["key"]) or {}).get("link_status") for s in week])
        sports = sorted({s.get("sport", SPORT) for s in sessions}, key=_sport_order)
        if len(sports) > 1:  # v4: a multisport plan only, so single-sport plans keep their answers
            out["by_sport"] = {
                sport: _counts(
                    [(rows.get(s["key"]) or {}).get("link_status") for s in week if s.get("sport", SPORT) == sport]
                )
                for sport in sports
                if any(s.get("sport", SPORT) == sport for s in week)
            }
        hint = block_ends((got.plan.get("version_row") or {}).get("body"), week_start) or block_ends(
            (got.plan.get("version_row") or {}).get("body"), end
        )
        if hint is not None:
            out["block_ends"] = hint
        return out
    except Exception as exc:  # noqa: BLE001 - never fails the report; a bug is logged as an error
        _soft("plans: the plan's week could not be read", exc)
        return None


def _zone_or_utc() -> dt.tzinfo:
    """REPORT_TZ (the server refuses to start without it); UTC where it is unset (a test)."""
    try:
        return sc.zone()
    except ValueError:
        return dt.timezone.utc


def _as_of(value: Any, tz: dt.tzinfo) -> Optional[str]:
    if not isinstance(value, dt.datetime):
        return None
    local = value.astimezone(tz) if value.tzinfo is not None else value
    return local.strftime("%Y-%m-%dT%H:%M")


def stored_links(store: ps.PlanStore, plan_id: str, tz: Optional[dt.tzinfo] = None) -> Dict[str, Any]:
    """plan_get's view: {links: [{key, date, status, as_of}], feedback: [{key, rpe, pain, pain_location,
    sharp}]}, each list only when it has rows. Raises plan_store errors."""
    out: Dict[str, Any] = {}
    rows = [r for r in store.links(plan_id) if r.get("link_checked_at") is not None]
    zone = (tz or _zone_or_utc()) if rows else dt.timezone.utc
    links = [
        {
            "key": r["workout_key"],
            "date": r["date_local"].isoformat() if isinstance(r["date_local"], dt.date) else str(r["date_local"]),
            "status": r["link_status"],
            "as_of": _as_of(r.get("link_checked_at"), zone),
        }
        for r in rows
    ]
    if links:
        out["links"] = links
    feedback = [
        {
            "key": r["workout_key"],
            "rpe": r["rpe"],
            "pain": r["pain"],
            "pain_location": r["pain_location"],
            "sharp": bool(r["sharp"]),
        }
        for r in store.feedback(plan_id)
    ]
    if feedback:
        out["feedback"] = feedback
    return out
