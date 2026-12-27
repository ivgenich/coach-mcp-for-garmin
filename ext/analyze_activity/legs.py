"""A multisport activity (a triathlon, a brick on the watch's multisport profile). Garmin records it as one parent
activity with a child activity per leg; the parent's laps are legs or cross them, so they are never compared as reps.
The answer lists the legs with their ids, and each leg is analysed by its own id."""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

import garmin_lists as gl
import status_common as sc

from analyze_activity.laps import _miss, _pos, _r, activity_facts
from analyze_activity.rules import LEGS_MAX, Missing

NO_LEGS_TEXT = "Garmin named no legs for this multisport activity; find each leg's own activity id in Garmin Connect"
SETS_TEXT = "a multisport activity has no sets of its own: analyse each leg by its id"
LEG_UNREAD_TEXT = "Garmin did not give this leg"
MORE_LEGS_TEXT = f"only the first {LEGS_MAX} legs were read"


def _meta(activity: Any) -> Dict[str, Any]:
    meta = activity.get("metadataDTO") if isinstance(activity, dict) else None
    return meta if isinstance(meta, dict) else {}


def is_multisport(activity: Any) -> bool:
    """True for Garmin's multisport parent, by its type key or its own mark (isMultiSportParent)."""
    if not isinstance(activity, dict):
        return False
    return (
        activity.get("isMultiSportParent") is True
        or _meta(activity).get("isMultiSportParent") is True
        or sc.is_multisport_type(activity_facts(activity)["type"])
    )


def leg_ids(activity: Any) -> List[int]:
    """The legs' activity ids in Garmin's order (metadataDTO.childIds, or childIds beside it), each once; [] when
    Garmin names none or one of them is no id."""
    raw = _meta(activity).get("childIds")
    if not isinstance(raw, list) and isinstance(activity, dict):
        raw = activity.get("childIds")
    ids = [sc.path_int_id(value) for value in raw] if isinstance(raw, list) else []
    known = [i for i in ids if i is not None]
    return list(dict.fromkeys(known)) if len(known) == len(ids) else []


def leg_calls(client: Any, activity: Any) -> Dict[str, sc.Call]:
    """One activity call per leg (at most LEGS_MAX), by the name read_legs() looks for."""
    return {f"leg_{i}": sc.call(sc.client_method(client, "get_activity"), i) for i in leg_ids(activity)[:LEGS_MAX]}


def read_legs(activity: Any, results: Mapping[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The legs as leg_calls() got them: {"id", "activity" (Garmin's answer, or None)}."""
    return [{"id": i, "activity": sc.data_of(results.get(f"leg_{i}"))} for i in leg_ids(activity)[:LEGS_MAX]]


def _row(number: int, leg: Mapping[str, Any], missing: Missing) -> Dict[str, Any]:
    row: Dict[str, Any] = {"leg": number, "id": leg["id"]}
    activity = leg.get("activity")
    if not isinstance(activity, dict) or gl.absent(activity):
        _miss(missing, f"legs.{number}", LEG_UNREAD_TEXT)
        return row
    facts = activity_facts(activity)
    totals = facts["totals"]
    row.update(type=facts["type"], sport=facts["sport"], start_local=facts["start_local"])
    for key in ("duration_min", "distance_km", "distance_m", "avg_hr", "avg_power", "np"):
        if key in totals:
            row[key] = totals[key]
    summary = activity.get("summaryDTO")
    speed = _pos(summary.get("averageSpeed")) if facts["sport"] == "bike" and isinstance(summary, dict) else None
    if speed is not None:
        row["avg_speed_kmh"] = _r(speed * 3.6, 1)
    return row


def legs_part(inputs: Mapping[str, Any], missing: Missing) -> Optional[List[Dict[str, Any]]]:
    """The answer's "legs", with what is missing noted; None without any."""
    _miss(missing, "sets", SETS_TEXT)
    legs = inputs.get("legs") or []
    if not legs:
        _miss(missing, "legs", NO_LEGS_TEXT)
        return None
    if len(leg_ids(inputs.get("activity"))) > len(legs):
        _miss(missing, "legs", MORE_LEGS_TEXT)
    return [_row(number, leg, missing) for number, leg in enumerate(legs, 1)]
