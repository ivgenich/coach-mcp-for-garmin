"""analyze_activity's reader of an activity's own FIT file (key mode, where Garmin's splits are not served).

Garmin's Personal API gives the original activity file (download_activity, a ZIP with one .fit file). This module
reads only what analyze_activity needs from it with fitparse, into the same shape analyze_activity builds from
Garmin's splits in full mode:

- laps: duration, distance, speed, power, heart rate, the workout step number and the lengths of a pool swim;
- the workout's steps, when the watch ran a workout (the file then carries them), as curated steps
  ({type, end_condition, end_condition_value, target_type, target_value_low/high, target_value_unit}) so
  daily_status.step_ranges reads them as it reads a calendar workout;
- the pool length, and whether a heart-rate strap was paired (a device_info row of type heart_rate).

It never reads names, notes, positions or device serial numbers. It is not upstream's _parse_fit, which reads
much more and is private to upstream.
"""

from __future__ import annotations

import gzip
import importlib
import io
import lzma
import math
import time
import zipfile
import zlib
from typing import Any, Dict, List, Mapping, Optional, Tuple

# A FIT file this size is beyond any activity (a 24-hour ride with power, heart rate and GPS each second is about
# 5 MB); a bigger one (or a ZIP entry claiming it) is not read. fitparse decodes about 12,000 messages a second,
# so this cap also bounds the time a parse takes (security review M2).
MAX_FIT_BYTES = 8 * 1024 * 1024
MAX_LAPS = 1000
MAX_LENGTHS = 5000
MAX_STEPS = 200
# FIT's heart-rate strap device type (ANT+ device type 120).
_HR_DEVICE_TYPE = 120
_INTENSITY_STEP_TYPE = {
    "active": "interval",
    "interval": "interval",
    "rest": "rest",
    "warmup": "warmup",
    "cooldown": "cooldown",
    "recovery": "recovery",
}
# Newer FIT profiles add intensity values fitparse 1.2.0's profile does not name: it gives the number.
_INTENSITY_NUMBERS = {4: "recovery", 5: "interval", 6: "other", 7: "active"}
_STROKES = {"freestyle", "backstroke", "breaststroke", "butterfly", "drill", "mixed", "im"}
# The only messages parse() reads; fitparse still decodes the others (records) but none is kept.
_NAMES = ("lap", "length", "workout_step", "session", "device_info")
# parse() looks at the clock every this many messages fitparse decodes.
_CLOCK_EVERY = 256
# Every way a damaged or odd archive fails to open (truncated gzip: EOFError; bad deflate data: zlib.error; an
# encrypted ZIP: RuntimeError, whose text names the entry; an unknown ZIP method: NotImplementedError; bzip2 or
# lzma entries: OSError, lzma.LZMAError). They all become the one fixed FitUnreadable text (security review L1).
_ARCHIVE_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    EOFError,
    zlib.error,
    RuntimeError,
    NotImplementedError,
    OSError,
    ValueError,
    lzma.LZMAError,
)


class FitUnreadable(ValueError):
    """The file is not a FIT file fitparse can read (a fixed text, never the file's bytes)."""


class FitTooSlow(FitUnreadable):
    """The read ran past its deadline: a busy machine, not a bad file, so the history worker tries it again."""


def fit_bytes(raw: Any) -> bytes:
    """The FIT bytes of Garmin's download: a ZIP (its first .fit entry), gzip or raw FIT."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise FitUnreadable("no activity file")
    data = bytes(raw)
    if data[:2] == b"PK":
        try:
            return _zip_entry(data)
        except FitUnreadable:
            raise
        except _ARCHIVE_ERRORS:
            raise FitUnreadable("unreadable archive") from None
    if data[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
                out = gz.read(MAX_FIT_BYTES + 1)
        except _ARCHIVE_ERRORS:
            raise FitUnreadable("unreadable archive") from None
        if len(out) > MAX_FIT_BYTES:
            raise FitUnreadable("activity file too large")
        return out
    if len(data) > MAX_FIT_BYTES:
        raise FitUnreadable("activity file too large")
    return data


def _zip_entry(data: bytes) -> bytes:
    """The first .fit entry of a ZIP, read no further than MAX_FIT_BYTES whatever its header claims."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = [i for i in zf.infolist() if i.filename.lower().endswith(".fit")]
        if not names or names[0].file_size > MAX_FIT_BYTES:
            raise FitUnreadable("no readable .fit file in the archive")
        with zf.open(names[0]) as fh:
            out = fh.read(MAX_FIT_BYTES + 1)
    if len(out) > MAX_FIT_BYTES:
        raise FitUnreadable("activity file too large")
    return out


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value: Any) -> Optional[str]:
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def _intensity(value: Any) -> Optional[str]:
    if isinstance(value, int) and not isinstance(value, bool):
        return _INTENSITY_NUMBERS.get(value)
    return _text(value)


def _target_kind(value: Any) -> Optional[str]:
    """power, speed or heart_rate (the 3 s, 10 s, 30 s and lap variants count as their kind), else None."""
    text = _text(value) or ""
    for kind in ("power", "speed", "heart_rate"):
        if text == kind or text.startswith(kind + "_"):
            return kind
    return None


def _target(values: Mapping[str, Any]) -> Dict[str, Any]:
    """A FIT workout step's target as curated target fields (power with FIT's +1000 W offset, heart rate with
    its +100 bpm offset; below the offset the value is a percent of FTP or of max HR)."""
    kind = _target_kind(values.get("target_type"))

    def pair(*names: str) -> Optional[Tuple[float, float]]:
        for low_name, high_name in ((f"{n}_low", f"{n}_high") for n in names):
            low, high = _num(values.get(low_name)), _num(values.get(high_name))
            if low is not None and high is not None and low > 0 and high > 0:
                return low, high
        return None

    if kind == "power":
        got = pair("custom_target_power", "custom_target_value")
        if got is None:
            return {}
        if got[0] > 1000 and got[1] > 1000:
            return {"target_type": "power.zone", "target_value_low": got[0] - 1000, "target_value_high": got[1] - 1000}
        return {
            "target_type": "power.zone",
            "target_value_low": got[0],
            "target_value_high": got[1],
            "target_value_unit": "percent",
        }
    if kind == "speed":
        got = pair("custom_target_speed", "custom_target_value")
        if got is None:
            return {}
        if got[0] > 100 or got[1] > 100:  # fitparse left the raw mm/s
            got = (got[0] / 1000.0, got[1] / 1000.0)
        return {"target_type": "pace.zone", "target_value_low": got[0], "target_value_high": got[1]}
    if kind == "heart_rate":
        got = pair("custom_target_heart_rate", "custom_target_value")
        if got is None:
            return {}
        if got[0] > 100 and got[1] > 100:
            return {
                "target_type": "heart.rate.zone",
                "target_value_low": got[0] - 100,
                "target_value_high": got[1] - 100,
            }
        return {
            "target_type": "heart.rate.zone",
            "target_value_low": got[0],
            "target_value_high": got[1],
            "target_value_unit": "percent",
        }
    return {}


def _step(values: Mapping[str, Any]) -> Dict[str, Any]:
    duration = _text(values.get("duration_type"))
    if duration and duration.startswith("repeat"):
        return {"type": "repeat"}
    step: Dict[str, Any] = {"type": _INTENSITY_STEP_TYPE.get(_intensity(values.get("intensity")) or "", "interval")}
    if duration == "time":
        step["end_condition"] = "time"
        value = _num(values.get("duration_time")) or _num(values.get("duration_value"))
        if value is not None and value > 1000 and values.get("duration_time") is None:
            value /= 1000.0  # raw milliseconds
        step["end_condition_value"] = value
    elif duration == "distance":
        step["end_condition"] = "distance"
        value = _num(values.get("duration_distance")) or _num(values.get("duration_value"))
        if value is not None and values.get("duration_distance") is None:
            value /= 100.0  # raw centimetres
        step["end_condition_value"] = value
    else:
        step["end_condition"] = "lap.button"
    step.update(_target(values))
    return step


def _pos(value: Any) -> Optional[float]:
    """A number above 0, else None: a lap's speed, power and heart rate as the splits give them (0 is no value)."""
    v = _num(value)
    return v if v is not None and v > 0 and math.isfinite(v) else None


def _lap(values: Mapping[str, Any], n: int) -> Dict[str, Any]:
    speed = _pos(values.get("enhanced_avg_speed")) or _pos(values.get("avg_speed"))
    index = values.get("wkt_step_index")
    return {
        "n": n,
        "seconds": _num(values.get("total_timer_time")) or _num(values.get("total_elapsed_time")),
        "meters": _num(values.get("total_distance")),
        "speed": speed,
        "power": _pos(values.get("avg_power")),
        "hr": _pos(values.get("avg_heart_rate")),
        "hr_max": _pos(values.get("max_heart_rate")),
        "step_index": int(index) if isinstance(index, int) and not isinstance(index, bool) and index >= 0 else None,
        "intensity": _intensity(values.get("intensity")),
        "first_length": values.get("first_length_index"),
        "num_lengths": values.get("num_lengths"),
        "lengths": [],
    }


def _streaming_file(fitparse: Any, data: bytes, deadline: Optional[float]) -> Any:
    """A fitparse FitFile that keeps no message it has read (FitFile appends every message, a long ride's
    hundreds of thousands of records, to a list it never trims) and stops with FitUnreadable once
    time.monotonic() passes `deadline` (security review M2)."""

    class _Streaming(fitparse.FitFile):  # type: ignore[misc]
        read = 0

        def _parse_message(self) -> Any:
            self.read += 1
            if deadline is not None and self.read % _CLOCK_EVERY == 1 and time.monotonic() > deadline:
                raise FitTooSlow("the activity file took too long to read")
            message = super()._parse_message()
            self._messages.clear()
            return message

    return _Streaming(io.BytesIO(data))


def parse(raw: Any, deadline: Optional[float] = None) -> Dict[str, Any]:
    """{"laps", "steps", "pool_length_m", "hr_strap"} from Garmin's activity download. FitUnreadable when fitparse
    cannot read it (or is not installed), or when time.monotonic() passes `deadline` before it is read."""
    data = fit_bytes(raw)
    try:
        fitparse = importlib.import_module("fitparse")  # the image's dependency (upstream's FIT tool uses it too)
    except ImportError:
        raise FitUnreadable("fitparse is not installed") from None
    laps: List[Dict[str, Any]] = []
    lengths: List[Dict[str, Any]] = []
    steps: List[Dict[str, Any]] = []
    pool_m: Optional[float] = None
    strap = False
    try:
        for message in _streaming_file(fitparse, data, deadline).get_messages(name=_NAMES):
            name = getattr(message, "name", None)
            try:
                values = message.get_values()
            except Exception:  # noqa: BLE001 - a broken message is skipped
                continue
            if name == "lap" and len(laps) < MAX_LAPS:
                laps.append(_lap(values, len(laps) + 1))
            elif name == "length" and len(lengths) < MAX_LENGTHS:
                lengths.append(_length(values, len(lengths) + 1))
            elif name == "workout_step" and len(steps) < MAX_STEPS:
                steps.append(_step(values))
            elif name == "session":
                pool = _num(values.get("pool_length"))
                if pool is not None and pool > 0:
                    # FIT's pool_length is metres whatever the unit (pool_length_unit only says how the watch
                    # shows it): 25 yd is 22.86, 50 yd 45.72. Never converted again (review C3).
                    pool_m = round(pool, 2)
            elif name == "device_info":
                kind = values.get("antplus_device_type")
                if kind == "heart_rate" or kind == _HR_DEVICE_TYPE or values.get("device_type") == _HR_DEVICE_TYPE:
                    strap = True
    except FitUnreadable:
        raise
    except Exception:  # noqa: BLE001 - any fitparse failure is an unreadable file
        raise FitUnreadable("unreadable activity file") from None
    for length in lengths:
        length["meters"] = pool_m if length["active"] else 0.0
    _attach_lengths(laps, lengths)
    for lap in laps:
        lap.pop("first_length", None)
        lap.pop("num_lengths", None)
    return {"laps": laps, "steps": steps, "pool_length_m": pool_m, "hr_strap": strap}


def _length(values: Mapping[str, Any], n: int) -> Dict[str, Any]:
    """One length message; n counts every length of the file from 1, rest (idle) lengths too."""
    stroke = _text(values.get("swim_stroke"))
    active = _text(values.get("length_type")) != "idle"
    return {
        "n": n,
        "seconds": _num(values.get("total_timer_time")) or _num(values.get("total_elapsed_time")),
        "strokes": _num(values.get("total_strokes")) if active else None,
        "stroke": stroke if active and stroke in _STROKES else None,
        "active": active,
        "hr": _num(values.get("avg_heart_rate")),
    }


def _attach_lengths(laps: List[Dict[str, Any]], lengths: List[Dict[str, Any]]) -> None:
    """Each lap's lengths by its first_length_index and num_lengths (FIT's own link). The ranges must rise and
    not overlap (a lap whose range starts before the previous lap's end gets none), and at most MAX_LENGTHS
    lengths are attached in all: a crafted file cannot make the laps copy the same lengths again and again
    (security review M2)."""
    end = 0
    attached = 0
    for lap in laps:
        first, count = lap.get("first_length"), lap.get("num_lengths")
        if not isinstance(first, int) or not isinstance(count, int) or isinstance(first, bool) or first < 0:
            continue
        if count <= 0 or first < end or first >= len(lengths):
            continue
        take = lengths[first : first + min(count, MAX_LENGTHS - attached)]
        if not take:
            break
        lap["lengths"] = [dict(x) for x in take]
        end = first + count
        attached += len(take)
