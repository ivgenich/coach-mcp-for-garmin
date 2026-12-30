"""get_course_profile: elevation profile and climbs of a Garmin Connect course.

Upstream's get_course_details reports a course's geo point count but none of
the points, so grades can't be worked out from it. This tool reads the same
course, finds its climbs on the server, and can add an elevation profile
thinned to about 500 points.

A course has no timing, so climbs are delimited by distance, unlike the
time-based detection get_activity_fit_data runs on recorded rides. Grade is
taken over an 80 m window (two 20 m grid steps each side of a point) with a
3% threshold; the climb_rule text names the same width.

The analysis functions are pure (standard library only) so the tests run
without garmin_mcp installed; launch.py wires register_tools into upstream.

The course name is typed in Garmin, so it is cleaned where it is read
(text_hygiene.name_or_none). A course longer than 2,000 km gets a fixed text
(TOO_LONG_TEXT): the 20 m grid would otherwise grow with whatever distance a
broken or imported course claims. A negative or non-finite min_grade_pct or
min_gain_m is refused as invalid input before Garmin is called. Otherwise the
tool catches nothing: a Garmin error, and NoData for a course without
elevation, reach launch.py's tool-error wrapper, which answers each with a
fixed text.
"""

import json
import math
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import status_common as sc
import text_hygiene as th

# Resample the course onto a fixed distance grid before taking grades.
_GRID_M = 20.0
# Grade over a window centred on each grid point: two grid steps each side, 80 m in all. climb_rule names
# _GRADE_SPAN_M; changing it changes every course's climbs.
_GRADE_HALF_STEPS = 2
_GRADE_SPAN_M = 2 * _GRADE_HALF_STEPS * _GRID_M
# How far a climb's ends may move to the lowest (start) or highest (end) point.
_GRADE_WINDOW_M = 100.0
_GRADE_CLAMP_PCT = 40.0
# A climb ends once grade stays below the threshold for longer than this.
_FLAT_TOLERANCE_M = 300.0
# Default profile size, and the cap when the caller asks for a finer step.
_PROFILE_TARGET_POINTS = 500
_PROFILE_MAX_POINTS = 2000
# Below this step, 2 decimals of a km (10 m) would give neighbouring points one distance.
_PROFILE_FINE_STEP_M = 10
# The longest course read: 2,000 km keeps the 20 m grid at 100,000 points.
_MAX_COURSE_M = 2_000_000.0
# "No data:", not "Error:": launch.py's wrapper passes an own tool's "No data:" text on as it is, while an
# "Error:" text it does not know becomes "Internal server error".
TOO_LONG_TEXT = "No data: course {course_id} is longer than 2,000 km; get_course_profile reads courses up to 2,000 km."

_EARTH_RADIUS_M = 6371000.0


def _haversine_m(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    lat1, lon1 = math.radians(a["latitude"]), math.radians(a["longitude"])
    lat2, lon2 = math.radians(b["latitude"]), math.radians(b["longitude"])
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, h)))


_POINT_KEYS = ("distance", "latitude", "longitude", "elevation")


def _number(value: Any) -> Optional[float]:
    """The number a course value holds (Garmin's own, or one written as text), or None: a list, a dict, true, an
    infinite value and one past status_common.INT_MAX are none."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and abs(number) <= sc.INT_MAX else None


def _odd(value: Any) -> bool:
    """True for a value that is there and is no number."""
    return value is not None and _number(value) is None


def unreadable_points(geo_points: Sequence[Any]) -> int:
    """How many points are no object, or hold a distance, coordinate or elevation that is no number."""
    return sum(1 for p in geo_points if not isinstance(p, dict) or any(_odd(p.get(key)) for key in _POINT_KEYS))


def _wrong_type(point: Dict[str, Any]) -> bool:
    """True when a value of the point is no number at all; NaN and infinity are a broken upload, not a new shape."""
    odd = [point.get(key) for key in _POINT_KEYS if _odd(point.get(key))]
    return any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in odd)


def _track(geo_points: Sequence[Any]) -> List[Tuple[float, Optional[float]]]:
    """(cumulative distance m, elevation m or None) per point, in the course's order.

    Uses the points' own cumulative "distance" when every point has one, else
    sums great-circle distances, each measured from the last point that had
    coordinates (a point without them is skipped, not a break in the route).
    A point whose distance or coordinates are not finite numbers is dropped;
    an elevation that is not one is None.
    """
    geo_points = [p for p in geo_points if isinstance(p, dict)]
    use_own = bool(geo_points) and all(p.get("distance") is not None for p in geo_points)
    out: List[Tuple[float, Optional[float]]] = []
    dist = 0.0
    prev = None  # the last point with coordinates
    for p in geo_points:
        if use_own:
            own = _number(p["distance"])
            if own is None:
                continue
            dist = own
        elif p.get("latitude") is not None and p.get("longitude") is not None:
            here = {"latitude": _number(p["latitude"]), "longitude": _number(p["longitude"])}
            if here["latitude"] is None or here["longitude"] is None:
                continue
            if prev is not None:
                dist += _haversine_m(prev, here)
            prev = here
        out.append((dist, _number(p.get("elevation"))))
    return out


def _with_elevation(track: Sequence[Tuple[float, Optional[float]]]) -> List[Tuple[float, float]]:
    """The track's points that have an elevation and move the distance forward."""
    out: List[Tuple[float, float]] = []
    for dist, ele in track:
        if ele is None or (out and dist <= out[-1][0]):
            continue
        out.append((dist, ele))
    return out


def _distance_elevation(geo_points: Sequence[Any]) -> List[Tuple[float, float]]:
    """(cumulative distance m, elevation m) per point with an elevation, distance strictly increasing."""
    return _with_elevation(_track(geo_points))


def _resample(points: List[Tuple[float, float]], step_m: float) -> List[Tuple[float, float]]:
    """Linearly interpolate elevation every step_m from the first point to the last."""
    if not points:
        return []
    start, end = points[0][0], points[-1][0]
    n = int((end - start) // step_m)
    out = []
    j = 0
    for k in range(n + 1):
        d = start + k * step_m
        while j + 1 < len(points) - 1 and points[j + 1][0] < d:
            j += 1
        (d0, e0), (d1, e1) = points[j], points[min(j + 1, len(points) - 1)]
        e = e0 if d1 == d0 else e0 + (e1 - e0) * (d - d0) / (d1 - d0)
        out.append((d, e))
    if out[-1][0] < end:
        out.append(points[-1])
    return out


def _grades(grid: List[Tuple[float, float]]) -> List[float]:
    """Grade % at each grid point over a centred _GRADE_SPAN_M window."""
    half = _GRADE_HALF_STEPS
    out = []
    for i in range(len(grid)):
        lo, hi = max(0, i - half), min(len(grid) - 1, i + half)
        span = grid[hi][0] - grid[lo][0]
        g = (grid[hi][1] - grid[lo][1]) / span * 100 if span > 0 else 0.0
        out.append(max(-_GRADE_CLAMP_PCT, min(_GRADE_CLAMP_PCT, g)))
    return out


def _summarize_climb(grid: List[Tuple[float, float]], grades: List[float], start: int, end: int) -> Dict[str, Any]:
    length = grid[end][0] - grid[start][0]
    gain = grid[end][1] - grid[start][1]
    ascent = sum(max(0.0, grid[i + 1][1] - grid[i][1]) for i in range(start, end))
    return {
        "start_km": round(grid[start][0] / 1000, 2),
        "end_km": round(grid[end][0] / 1000, 2),
        "length_m": round(length),
        "start_elevation_m": round(grid[start][1]),
        "end_elevation_m": round(grid[end][1]),
        "elevation_gain_m": round(gain),
        "total_ascent_m": round(ascent),
        "avg_grade_pct": round(gain / length * 100, 1) if length > 0 else None,
        "max_grade_pct": round(max(grades[start : end + 1]), 1),
    }


def detect_climbs(
    grid: List[Tuple[float, float]],
    min_grade_pct: float = 3.0,
    min_gain_m: float = 30.0,
) -> List[Dict[str, Any]]:
    """Climbs on an evenly spaced (distance, elevation) grid.

    A climb opens where grade reaches min_grade_pct and closes once grade has
    stayed below it for more than _FLAT_TOLERANCE_M; shorter dips stay inside.
    Each end then moves to the lowest (start) or highest (end) point within
    one grade window, since the centred window triggers a little late and
    releases a little early. Climbs gaining less than min_gain_m are dropped.
    """
    if len(grid) < 2:
        return []
    grades = _grades(grid)
    step = grid[1][0] - grid[0][0]
    window = max(1, int(round(_GRADE_WINDOW_M / step)))
    tolerance = int(round(_FLAT_TOLERANCE_M / step))

    spans = []
    start = None
    flat = 0
    for i, g in enumerate(grades):
        if start is None:
            if g >= min_grade_pct:
                start, flat = i, 0
        elif g < min_grade_pct:
            flat += 1
            if flat > tolerance:
                spans.append((start, i - flat))
                start = None
        else:
            flat = 0
    if start is not None:
        spans.append((start, len(grid) - 1 - flat))

    climbs = []
    for s, e in spans:
        # Scan outward from the climb so a tie on flat ground keeps the
        # point nearest the climb, not the far end of the window.
        lo = max(0, s - window)
        s = min(range(s, lo - 1, -1), key=lambda k: grid[k][1])
        hi = min(len(grid) - 1, e + window)
        e = max(range(e, hi + 1), key=lambda k: grid[k][1])
        if e <= s:
            continue
        climb = _summarize_climb(grid, grades, s, e)
        if climb["elevation_gain_m"] >= min_gain_m:
            climbs.append(climb)
    return climbs


def _fine_pairs(samples: List[Tuple[float, float]], step: int) -> List[List[float]]:
    """[km to the metre, elevation m] pairs for a step under _PROFILE_FINE_STEP_M, each with its own distance.

    Metres count up from the rounded start, as rounding each half metre by itself could repeat one. When the
    course ends less than a metre past the last step, its end takes that step's place.
    """
    if not samples:
        return []
    first = round(samples[0][0])
    pairs = [[(first + k * step) / 1000, round(e)] for k, (_, e) in enumerate(samples[:-1])]
    return _with_end(pairs, [round(samples[-1][0]) / 1000, round(samples[-1][1])])


def _coarse_pairs(samples: List[Tuple[float, float]], step: int) -> List[List[float]]:
    """[km with 2 decimals, elevation m] pairs for a step of 10 m or more, each with its own distance.

    When the course ends so close to the last step that both round to one distance, its end takes that step's place.
    """
    if not samples:
        return []
    pairs = [[round(d / 1000, 2), round(e)] for d, e in samples]
    if step == _PROFILE_FINE_STEP_M:
        # Count up from the rounded start: rounding each half of 10 m by itself could repeat a distance.
        first = round(pairs[0][0] * 100)
        pairs[:-1] = [[(first + k) / 100, e] for k, (_, e) in enumerate(pairs[:-1])]
    return _with_end(pairs[:-1], pairs[-1])


def _with_end(pairs: List[List[float]], end: List[float]) -> List[List[float]]:
    """The pairs and the course's end, which replaces a last step that is not before it."""
    if pairs and pairs[-1][0] >= end[0]:
        pairs = pairs[:-1]
    return pairs + [end]


def build_profile(points: List[Tuple[float, float]], step_m: int = 0) -> Dict[str, Any]:
    """[km, elevation m] pairs every step_m (0 = auto, about 500 points)."""
    total = points[-1][0] - points[0][0] if points else 0.0
    floor_step = math.ceil(total / _PROFILE_MAX_POINTS) if total else 1
    if step_m and step_m > 0:
        step = max(int(step_m), floor_step)
    else:
        step = max(100, int(math.ceil(total / _PROFILE_TARGET_POINTS / 10) * 10))
    samples = _resample(points, float(step))
    if step < _PROFILE_FINE_STEP_M:
        pairs = _fine_pairs(samples, step)
    else:
        pairs = _coarse_pairs(samples, step)
    return {
        "step_m": step,
        "columns": ["distance_km", "elevation_m"],
        "points": pairs,
    }


def analyze_course(
    data: Dict[str, Any],
    include_profile: bool = True,
    step_m: int = 0,
    min_grade_pct: float = 3.0,
    min_gain_m: float = 30.0,
    activity_names: Optional[Dict[int, str]] = None,
) -> Dict[str, Any]:
    """The tool's result for one /course-service/course/{id} response.

    Raises status_common.NoData (a ValueError) when fewer than two points
    carry an elevation, and CourseTooLong (a NoData) past _MAX_COURSE_M. A few
    points that cannot be read are left out and counted in "missing"; when
    wrong types leave no course, or geoPoints is no list, it raises a plain
    ValueError: Garmin's shape changed, a server error with a log line.
    """
    geo_points = data.get("geoPoints") or []
    if not isinstance(geo_points, list):
        raise ValueError("the course's geoPoints is not a list")
    track = _track(geo_points)
    points = _with_elevation(track)
    unreadable = unreadable_points(geo_points)
    if len(points) < 2 and any(not isinstance(p, dict) or _wrong_type(p) for p in geo_points):
        raise ValueError("the course's points have an unexpected shape")
    if len(points) < 2:
        raise sc.NoData("course has fewer than two points with elevation")
    # The whole course, also where its first or last points have no elevation.
    length_m = max(dist for dist, _ in track) - track[0][0]
    if length_m > _MAX_COURSE_M:
        raise CourseTooLong("course longer than 2000 km")

    grid = _resample(points, _GRID_M)
    climbs = detect_climbs(grid, min_grade_pct=min_grade_pct, min_gain_m=min_gain_m)
    elevations = [e for _, e in points]
    type_pk = data.get("activityTypePk")
    type_pk = None if _odd_key(type_pk) else type_pk
    course_id = data.get("courseId")

    result: Dict[str, Any] = {
        "course_id": None if _odd_key(course_id) else course_id,
        "name": th.name_or_none(data.get("courseName")),
        "activity": (activity_names or {}).get(type_pk, type_pk),  # type: ignore[arg-type]  # None finds no name
        "distance_m": round(length_m),
        "elevation_gain_m": _round_or_none(data.get("elevationGainMeter")),
        "elevation_loss_m": _round_or_none(data.get("elevationLossMeter")),
        "min_elevation_m": round(min(elevations)),
        "max_elevation_m": round(max(elevations)),
        "geo_points_count": len(geo_points),
        "climb_rule": (
            f"starts at >= {min_grade_pct:g}% grade over {_GRADE_SPAN_M:g} m, "
            f"ends after {_FLAT_TOLERANCE_M:g} m below it, kept if it gains >= {min_gain_m:g} m; "
            f"max_grade_pct is the steepest {_GRADE_SPAN_M:g} m; total_ascent_m includes dips' recovery"
        ),
        "climbs_count": len(climbs),
        "climbs": climbs,
    }
    if include_profile:
        result["profile"] = build_profile(points, step_m)
    missing = _course_gaps(data, unreadable, len(geo_points))
    if missing:
        result["missing"] = missing
    return result


def _odd_key(value: Any) -> bool:
    """True for an id or type number that is there and is neither a number Garmin could give nor a text."""
    if value is None or isinstance(value, str):
        return False
    return isinstance(value, bool) or not isinstance(value, int) or abs(value) > sc.INT_MAX


def _course_gaps(data: Dict[str, Any], unreadable: int, total: int) -> List[str]:
    """What the answer lacks because Garmin sent something that could not be read (nothing on a normal course)."""
    out = []
    if unreadable:
        out.append(f"geo_points: {unreadable} of {total} could not be read; the profile and climbs are without them")
    for name, key in (("elevation_gain_m", "elevationGainMeter"), ("elevation_loss_m", "elevationLossMeter")):
        if data.get(key) is not None and _round_or_none(data[key]) is None:
            out.append(name)
    for name, key in (("course_id", "courseId"), ("activity", "activityTypePk")):
        if _odd_key(data.get(key)):
            out.append(name)
    return out


class CourseTooLong(sc.NoData):
    """The course claims more than _MAX_COURSE_M; the tool answers TOO_LONG_TEXT."""


def _round_or_none(value: Any) -> Optional[int]:
    number = sc.num(value)
    return round(number) if number is not None and abs(number) <= sc.INT_MAX else None


def _floor_arg(name: str, value: Any) -> float:
    """min_grade_pct or min_gain_m as a number of 0 or more, or BadArgument: a negative floor makes the whole
    course one climb, and with NaN no climb is found."""
    number = sc.num(value)
    if number is None or number < 0:
        raise sc.BadArgument(
            f"Invalid input: {name} must be a number of 0 or more. Fix the arguments and call the tool again."
        )
    return float(number)


def register_tools(app: Any, get_client: Callable[[], Any], activity_names: Optional[Dict[int, str]] = None) -> Any:
    """Register get_course_profile on upstream's (filtered) app.

    get_client returns upstream's configured Garmin client at call time.
    """

    @app.tool()
    async def get_course_profile(
        course_id: int,
        include_profile: bool = True,
        step_m: int = 0,
        min_grade_pct: float = 3.0,
        min_gain_m: float = 30.0,
    ) -> str:
        """Elevation profile and climbs of a Garmin Connect course, for pacing.

        Returns course totals plus every climb (start/end km, length,
        elevation gain, average grade, steepest 80 m grade). With
        include_profile, adds [distance_km, elevation_m] pairs: about 500
        points by default (one every ~160 m on an 80 km course, ~3k tokens).
        Every number is computed on the server: report the numbers as given
        and do not recompute them.

        Args:
            course_id: ID of the course (from get_courses).
            include_profile: Add the thinned elevation profile. Set false for
                climbs only.
            step_m: Profile spacing in metres; 0 picks one for ~500 points.
                Capped at 2000 points.
            min_grade_pct: Grade at which a climb starts (default 3; 0 or more).
            min_gain_m: Smallest elevation gain reported as a climb (default 30;
                0 or more).
        """
        try:
            min_grade_pct = _floor_arg("min_grade_pct", min_grade_pct)
            min_gain_m = _floor_arg("min_gain_m", min_gain_m)
        except sc.BadArgument as exc:
            return f"Error: {exc}"
        # A Garmin error and NoData propagate to launch.py's tool-error wrapper.
        data = get_client().client.connectapi(f"/course-service/course/{course_id}")
        if not isinstance(data, dict) or not data.get("geoPoints"):
            return f"Error: course {course_id} not found or missing geoPoints."
        try:
            result = analyze_course(
                data,
                include_profile=include_profile,
                step_m=step_m,
                min_grade_pct=min_grade_pct,
                min_gain_m=min_gain_m,
                activity_names=activity_names,
            )
        except CourseTooLong:
            return TOO_LONG_TEXT.format(course_id=int(course_id))
        # Compact: indent=2 would put each profile number on its own line.
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    return app
