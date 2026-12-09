"""Test support for analyze_activity: a fake Garmin client over the synthetic fixtures in fixtures/analyze/, a
stand-in for upstream's workout curation, and a small FIT writer for key mode (the activity file the fake serves).

Every fixture is synthetic, shaped like Garmin's answers; none holds real data (docs/evals.md).
"""

from __future__ import annotations

import copy
import io
import json
import os
import struct
import zipfile
from typing import Any, Dict, List, Optional

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "analyze")
NAMES = ("swim_pool", "ride_zwift_linked", "ride_zwift_unlinked", "run_intervals", "run_steady")


def fixture(name: str) -> Dict[str, Any]:
    with open(os.path.join(FIXTURES, name + ".json"), encoding="utf-8") as fh:
        return json.load(fh)


class NoDataError(Exception):
    """Stands in for garminconnect's 404 (tool_errors groups it as no data by its text)."""

    __module__ = "garminconnect.exceptions"


class FakeClient:
    """Answers the calls analyze_activity makes from a fixture's "responses"; records every call."""

    garmin_connect_activities = "/activitylist-service/activities/search/activities"

    def __init__(self, data: Dict[str, Any], fit: Optional[bytes] = None, fail: Optional[Dict[str, Exception]] = None):
        self.r = data["responses"]
        self.fit = fit
        self.fail = fail or {}
        self.calls: List[str] = []

    def _go(self, name: str) -> None:
        self.calls.append(name)
        if name in self.fail:
            raise self.fail[name]

    def _get(self, name: str) -> Any:
        if name not in self.r:
            raise NoDataError("Garmin Connect API error 404")
        return copy.deepcopy(self.r[name])

    def get_activity(self, activity_id: Any) -> Any:
        self._go("get_activity")
        return self._get("get_activity")

    def get_activity_splits(self, activity_id: Any) -> Any:
        self._go("get_activity_splits")
        return self._get("get_activity_splits")

    def download_activity(self, activity_id: Any, dl_fmt: Any = None) -> Any:
        self._go("download_activity")
        if self.fit is None:
            raise NoDataError("Garmin Connect API error 404")
        return self.fit

    def query_garmin_graphql(self, query: Any) -> Any:
        self._go("query_garmin_graphql")
        return self.r.get("query_garmin_graphql") or {"data": {"workoutScheduleSummariesScalar": []}}

    def get_workout_by_id(self, workout_id: Any) -> Any:
        self._go("get_workout_by_id")
        workouts = self.r.get("get_workout_by_id") or {}
        if str(workout_id) not in workouts:
            raise NoDataError("Garmin Connect API error 404")
        return copy.deepcopy(workouts[str(workout_id)])

    def get_cycling_ftp(self) -> Any:
        self._go("get_cycling_ftp")
        return copy.deepcopy(self.r.get("get_cycling_ftp") or {})

    def get_lactate_threshold(self) -> Any:
        self._go("get_lactate_threshold")
        return copy.deepcopy(self.r.get("get_lactate_threshold") or {})

    def get_sleep_data(self, day: str) -> Any:
        self._go("get_sleep_data")
        return copy.deepcopy(self.r.get("get_sleep_data") or {"dailySleepDTO": {"calendarDate": None}})

    def get_training_readiness(self, day: str) -> Any:
        self._go("get_training_readiness")
        return copy.deepcopy(self.r.get("get_training_readiness") or [])

    def connectapi(self, path: str, params: Optional[Dict[str, Any]] = None, **kwargs: Any) -> Any:
        self._go("connectapi")
        p = params or {}
        start, end = p.get("startDate", ""), p.get("endDate", "9999")
        out = [
            a
            for a in self.r.get("activities") or []
            if start <= str(a.get("startTimeLocal"))[:10] <= end
            and (p.get("activityType") != "swimming" or "swim" in a["activityType"]["typeKey"])
        ]
        return copy.deepcopy(out)


# --- upstream's workout curation, the fields analyze_activity reads (garmin_mcp.workouts) -------------------


def curate_step(step: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"order": step.get("stepOrder"), "type": (step.get("stepType") or {}).get("stepTypeKey")}
    end = (step.get("endCondition") or {}).get("conditionTypeKey")
    if end:
        out["end_condition"] = end
    if step.get("endConditionValue"):
        out["end_condition_value"] = step["endConditionValue"]
    target = (step.get("targetType") or {}).get("workoutTargetTypeKey")
    if target and target != "no.target":
        out["target_type"] = target
        if step.get("targetValueOne") is not None:
            out["target_value_low"] = step["targetValueOne"]
        if step.get("targetValueTwo") is not None:
            out["target_value_high"] = step["targetValueTwo"]
        unit = step.get("targetValueUnit")
        if isinstance(unit, dict) and unit.get("unitKey"):
            out["target_value_unit"] = unit["unitKey"]
    if step.get("type") == "RepeatGroupDTO":
        out["repeat_count"] = step.get("numberOfIterations")
        out["steps"] = [curate_step(s) for s in step.get("workoutSteps") or []]
    return {k: v for k, v in out.items() if v is not None}


def curate(workout: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": workout.get("workoutId"),
        "sport": (workout.get("sportType") or {}).get("sportTypeKey"),
        "segments": [
            {"order": seg.get("segmentOrder"), "steps": [curate_step(s) for s in seg.get("workoutSteps") or []]}
            for seg in workout.get("workoutSegments") or []
        ],
    }


def upstream(module: str, name: str) -> Any:
    return curate if (module, name) == ("workouts", "_curate_workout_details") else None


# --- a small FIT writer ------------------------------------------------------------------------------------------

_CRC = [0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
        0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400]  # fmt: skip


def crc16(data: bytes, crc: int = 0) -> int:
    for byte in data:
        tmp = _CRC[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC[byte & 0xF]
        tmp = _CRC[crc & 0xF]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _CRC[(byte >> 4) & 0xF]
    return crc


# base types: (FIT code, struct format, invalid value)
_T = {"enum": (0x00, "B", 0xFF), "u8": (0x02, "B", 0xFF), "u16": (0x84, "H", 0xFFFF), "u32": (0x86, "I", 0xFFFFFFFF)}
# message number -> [(field number, field name, base type, scale)]
_MSGS = {
    0: [(0, "type", "enum", 1), (1, "manufacturer", "u16", 1)],
    18: [(5, "sport", "enum", 1), (44, "pool_length", "u16", 100), (46, "pool_length_unit", "enum", 1)],
    19: [
        (254, "message_index", "u16", 1),
        (7, "total_elapsed_time", "u32", 1000),
        (8, "total_timer_time", "u32", 1000),
        (9, "total_distance", "u32", 100),
        (110, "enhanced_avg_speed", "u32", 1000),
        (15, "avg_heart_rate", "u8", 1),
        (16, "max_heart_rate", "u8", 1),
        (19, "avg_power", "u16", 1),
        (71, "wkt_step_index", "u16", 1),
        (35, "first_length_index", "u16", 1),
        (32, "num_lengths", "u16", 1),
    ],
    101: [
        (254, "message_index", "u16", 1),
        (4, "total_timer_time", "u32", 1000),
        (5, "total_strokes", "u16", 1),
        (7, "swim_stroke", "enum", 1),
        (12, "length_type", "enum", 1),
    ],
    27: [
        (254, "message_index", "u16", 1),
        (1, "duration_type", "enum", 1),
        (2, "duration_value", "u32", 1),
        (3, "target_type", "enum", 1),
        (5, "custom_target_value_low", "u32", 1),
        (6, "custom_target_value_high", "u32", 1),
        (7, "intensity", "enum", 1),
    ],
    23: [(0, "device_index", "u8", 1), (1, "device_type", "u8", 1)],
}


def fit_file(messages: List[Any]) -> bytes:
    """[(message number, {field name: value})] -> FIT bytes. Each message number gets one local type."""
    body = io.BytesIO()
    local: Dict[int, int] = {}
    for number, values in messages:
        fields = _MSGS[number]
        if number not in local:
            local[number] = len(local) % 16
            body.write(struct.pack("<BBBHB", 0x40 | local[number], 0, 0, number, len(fields)))
            for fnum, _name, kind, _scale in fields:
                code, fmt, _inv = _T[kind]
                body.write(struct.pack("<BBB", fnum, struct.calcsize(fmt), code))
        body.write(struct.pack("<B", local[number]))
        for _fnum, name, kind, scale in fields:
            _code, fmt, invalid = _T[kind]
            value = values.get(name)
            body.write(struct.pack("<" + fmt, invalid if value is None else int(round(value * scale))))
    data = body.getvalue()
    header = struct.pack("<BBHI4s", 14, 0x20, 2132, len(data), b".FIT")
    header += struct.pack("<H", crc16(header))
    out = header + data
    return out + struct.pack("<H", crc16(out))


_INTENSITY = {"warmup": 2, "cooldown": 3, "recovery": 4, "rest": 1, "interval": 5}
_STROKE = {"FREESTYLE": 0, "BACKSTROKE": 1, "BREASTSTROKE": 2, "BUTTERFLY": 3, "DRILL": 4}


def _fit_steps(workout: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A Garmin workout DTO as FIT workout_step rows: a repeat group's steps, then its repeat step."""
    rows: List[Dict[str, Any]] = []

    def walk(steps: List[Dict[str, Any]]) -> None:
        for s in steps:
            if s.get("type") == "RepeatGroupDTO":
                first = len(rows)
                walk(s.get("workoutSteps") or [])
                rows.append({"duration_type": 6, "duration_value": first, "target_value": s["numberOfIterations"]})
                continue
            end = (s.get("endCondition") or {}).get("conditionTypeKey")
            row: Dict[str, Any] = {"intensity": _INTENSITY.get((s.get("stepType") or {}).get("stepTypeKey"), 0)}
            if end == "time":
                row.update(duration_type=0, duration_value=s["endConditionValue"] * 1000)
            elif end == "distance":
                row.update(duration_type=1, duration_value=s["endConditionValue"] * 100)
            else:
                row.update(duration_type=5)
            target = (s.get("targetType") or {}).get("workoutTargetTypeKey")
            lo, hi = s.get("targetValueOne"), s.get("targetValueTwo")
            if target == "power.zone" and lo and hi:
                row.update(target_type=4, custom_target_value_low=lo + 1000, custom_target_value_high=hi + 1000)
            elif target == "pace.zone" and lo and hi:
                row.update(target_type=0, custom_target_value_low=lo * 1000, custom_target_value_high=hi * 1000)
            else:
                row.update(target_type=2)
            rows.append(row)

    for seg in workout.get("workoutSegments") or []:
        walk(seg.get("workoutSteps") or [])
    return rows


def fit_from_fixture(data: Dict[str, Any], strap: bool = False, steps: bool = True, zipped: bool = True) -> bytes:
    """The activity file a watch would write for the fixture's laps (and its workout's steps)."""
    r = data["responses"]
    msgs: List[Any] = [(0, {"type": 4, "manufacturer": 1})]
    if strap:
        msgs.append((23, {"device_index": 1, "device_type": 120}))
    workouts = r.get("get_workout_by_id") or {}
    if steps and workouts:
        for i, row in enumerate(_fit_steps(next(iter(workouts.values())))):
            msgs.append((27, dict(row, message_index=i)))
    count = 0
    for i, lap in enumerate(r["get_activity_splits"]["lapDTOs"]):
        lengths = lap.get("lengthDTOs") or []
        row = {
            "message_index": i,
            "total_elapsed_time": lap.get("duration"),
            "total_timer_time": lap.get("duration"),
            "total_distance": lap.get("distance"),
            "enhanced_avg_speed": lap.get("averageMovingSpeed") or lap.get("averageSpeed"),
            "avg_heart_rate": lap.get("averageHR"),
            "max_heart_rate": lap.get("maxHR"),
            "avg_power": lap.get("averagePower"),
            "wkt_step_index": lap.get("wktStepIndex"),
        }
        if lengths:
            row.update(first_length_index=count, num_lengths=len(lengths))
        msgs.append((19, row))
        for length in lengths:
            active = bool(length.get("distance"))
            msgs.append(
                (
                    101,
                    {
                        "message_index": count,
                        "total_timer_time": length.get("duration"),
                        "total_strokes": length.get("totalNumberOfStrokes") if active else None,
                        "swim_stroke": _STROKE.get(length.get("swimStroke") or "") if active else None,
                        "length_type": 1 if active else 0,
                    },
                )
            )
            count += 1
    if "swim" in r["get_activity"]["activityTypeDTO"]["typeKey"]:
        msgs.append((18, {"sport": 5, "pool_length": 25.0, "pool_length_unit": 0}))
    raw = fit_file(msgs)
    if not zipped:
        return raw
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("9100000000_ACTIVITY.fit", raw)
    return buf.getvalue()
