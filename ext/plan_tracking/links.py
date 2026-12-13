"""The plan's sessions and the link computation: which finished activity completes which session (compute_links,
the bricks of a multisport plan), and the helpers the store access shares (whole_from, _today, _READ)."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import plan_sports
import plan_store as ps
import status_common as sc

from plan_tracking.config import (
    DONE,
    FIRST_ROLES,
    MAX_EARLY_DAYS,
    MAX_LATE_DAYS,
    PARTIAL,
    PARTIAL_SHARE,
    REPLACED_SHARE,
    SETTLED_POSITIVE,
    SPORT,
    SPORTS,
    TRI,
    TRI_SPORTS,
    TRI_TYPE_KEYS,
    UNTRACKED_ROLES,
)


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
