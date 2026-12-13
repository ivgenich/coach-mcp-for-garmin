"""The served worlds of scripts/split-check.py served: which server, over which fake Garmin, answers what.

Imported by split-check.py's child, in a venv with mcp 2.x and upstream garmin-mcp (the history venv also
serves search_history). Each world is one evals.harness.start_server(...) run; its tools/list and instructions
are recorded, then each call's answer, masked and hashed. A call may name an earlier answer's value with
"$<label>.<key>.<key>" (plan_get on the plan_id plan_preview stored). The plan calls take the golden plans'
inputs (ext/tests/fixtures/plan/g*.json), every date moved by whole weeks so each plan starts in the plan
world's week: same weekdays, same shape, inside the engine's horizon.
"""

from __future__ import annotations

import datetime as dt
import glob
import json
import os

PLAN_TODAY = dt.date(2026, 11, 23)  # the plan world's Monday (evals/fixtures/base/plan_2026_11_23.json)

# (name, start_server keyword arguments, base, overlays, now, tz, calls: [(label, tool, args)])
WORLDS = [
    (
        "daily",
        {"analysis": "swims", "checkin": "empty"},
        "daily_2026_03_18",
        ["swim_today", "checkin_profile_id"],
        "2026-03-18T09:30",
        "Europe/Athens",
        [
            ("daily", "get_daily_status", {}),
            ("daily_yesterday", "get_daily_status", {"date": "2026-03-17", "include_sources": True}),
            ("weekly", "get_weekly_status", {}),
            ("swim", "analyze_activity", {"activity_id": "8880101"}),
            (
                "trend",
                "get_metric_trend",
                {
                    "metric": "swim_strokes_per_25m",
                    "sport": "swim",
                    "start_date": "2025-12-18",
                    "end_date": "2026-03-18",
                },
            ),
            ("checkin", "log_checkin", {"feel": 4, "legs": "fresh"}),
            ("checkin_pain", "log_checkin", {"pain": 4, "pain_location": "knee", "sharp": False}),
            ("checkins", "get_checkins", {}),
            ("daily_after_checkin", "get_daily_status", {}),
            ("bad_date", "get_daily_status", {"date": "18 March"}),
        ],
    ),
    (
        "courses",
        {},
        "daily_2026_03_18",
        ["courses"],
        "2026-03-18T06:30",
        "Europe/Athens",
        [
            ("course1", "get_course_profile", {"course_id": 78000001}),
            ("course2", "get_course_profile", {"course_id": 78000002, "include_profile": False}),
            ("course3", "get_course_profile", {"course_id": 78000003, "min_grade_pct": 5.0}),
            (
                "compare",
                "compare_periods",
                {
                    "start_date": "2026-03-09",
                    "end_date": "2026-03-15",
                    "compare_start_date": "2026-03-02",
                    "compare_end_date": "2026-03-08",
                },
            ),  # fmt: skip
            ("compare_run", "compare_periods", {"start_date": "2026-02-16", "end_date": "2026-03-15", "sport": "run"}),
        ],
    ),
    (
        "weekly",
        {},
        "weekly_2026_03_01",
        [],
        "2026-03-08T18:00",
        "Europe/Athens",
        [
            ("weekly", "get_weekly_status", {}),
            ("weekly_earlier", "get_weekly_status", {"end_date": "2026-02-28", "include_sources": True}),
        ],
    ),
    (
        "key",
        {},
        "daily_2026_03_18",
        ["daily_yellow"],
        "2026-03-18T06:30",
        "Europe/Athens",
        [("daily", "get_daily_status", {}), ("weekly", "get_weekly_status", {})],
    ),
    (
        "history",
        {"history": "athlete"},
        "daily_2026_03_18",
        [],
        "2026-11-23T09:00",
        "Europe/London",
        [
            ("search", "search_history", {"flags": "short_nights", "order": "newest"}),
            ("search_swim", "search_history", {"sport": "swim"}),
            ("similar", "find_similar_weeks", {}),
        ],
    ),
    (
        "plan_tracked",
        {"plan": "tracked", "checkin": "empty"},
        "plan_2026_11_23",
        [],
        "2026-11-23T07:00",
        "Europe/London",
        [
            ("daily", "get_daily_status", {}),
            ("weekly", "get_weekly_status", {}),
            ("review", "plan_review_week", {}),
            ("checkin", "log_checkin", {"legs": "sore"}),
            ("checkins", "get_checkins", {}),
        ],
    ),
    ("plan", {"plan": "memory"}, "plan_2026_11_23", [], "2026-11-23T07:00", "Europe/London", "golden"),
    (
        "plan_writes",
        {"plan": "memory", "writes": "on"},
        "plan_2026_11_23",
        [],
        "2026-11-23T07:00",
        "Europe/London",
        [
            (
                "preview",
                "plan_preview",
                {
                    "race_date": "2027-03-05",
                    "goal_time": "3:52:00",
                    "b_races": "2027-02-05:tri_half",
                    "run_days": "tue,wed,thu,sat,sun",
                    "long_run_day": "sun",
                    "commit_days": 7,
                },
            ),  # fmt: skip
            ("get", "plan_get", {"plan_id": "$preview.stored.plan_id"}),
        ],
    ),
]
MODES = {"key": "key"}
# plan_preview's arguments that are text although the engine's inputs hold numbers.
TEXT_ARGS = ("swim_quality", "max_long_swim_m", "swim_threshold")  # the world's server mode, else "full"


def _shift(value, days):
    """VALUE with every ISO date in it moved by DAYS (dates in strings, lists and dicts)."""
    if isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-":
        try:
            return (dt.date.fromisoformat(value) + dt.timedelta(days=days)).isoformat()
        except ValueError:
            return value
    if isinstance(value, list):
        return [_shift(v, days) for v in value]
    if isinstance(value, dict):
        return {k: _shift(v, days) for k, v in value.items()}
    return value


def _clock(seconds):
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def plan_args(plan):
    """plan_preview's arguments for a golden plan's inputs (the engine's names to the tool's)."""
    start = dt.date.fromisoformat(plan["weeks"][0]["start"])
    inputs = _shift(plan["inputs"], (PLAN_TODAY - start).days // 7 * 7)
    args = {}
    for key, value in inputs.items():
        if value in (None, [], "") or key in ("long_share",):
            continue
        if key == "goal_time_s":
            args["goal_time"] = _clock(int(value))
        elif key == "distance_m":
            args["distance_km"] = str(value / 1000)
        elif key == "pool_length_m":
            args["pool_length"] = {25.0: "25m", 50.0: "50m", 22.86: "25yd"}.get(float(value), str(value))
        elif key == "b_races":
            args["b_races"] = ",".join(f"{r['date']}:{r['kind']}" for r in value)
        elif key == "overrides":
            args["overrides"] = json.dumps(value)
        elif key == "sport_hours":
            args["sport_hours"] = ",".join(f"{k}:{v}" for k, v in sorted(value.items()))
        elif key == "end_date":
            args["weeks"] = len(plan["weeks"])
        elif key in TEXT_ARGS:
            args[key] = str(value)
        elif isinstance(value, list):
            args[key] = ",".join(str(v) for v in value)
        else:
            args[key] = value
    return args


def golden_calls(root):
    calls = []
    for path in sorted(glob.glob(os.path.join(root, "ext", "tests", "fixtures", "plan", "g*.json"))):
        with open(path, encoding="utf-8") as f:
            golden = json.load(f)
        name = os.path.basename(path)[:-5]
        args = plan_args(golden["plan"])
        calls.append((f"{name}_assess", "plan_assess", args))
        calls.append((f"{name}_preview", "plan_preview", args))
        calls.append((f"{name}_get", "plan_get", {"plan_id": f"${name}_preview.stored.plan_id"}))
    return calls


def _resolve(args, answers):
    out = {}
    for key, value in args.items():
        if isinstance(value, str) and value.startswith("$"):
            label, *path = value[1:].split(".")
            found = answers.get(label)
            for part in path:
                found = found.get(part) if isinstance(found, dict) else None
            value = found if found is not None else ""
        out[key] = value
    return out


def snapshot(root, mask, sha):
    """{"tools": {world: [...]}, "instructions": {world: sha}, "answers": {world/label: {...}}}."""
    from evals import harness

    tools, instructions, answers = {}, {}, {}
    for name, extra, base, overlays, now, tz, calls in WORLDS:
        if calls == "golden":
            calls = golden_calls(root)
        state = harness.load_state(base, overlays, {})
        with harness.start_server(MODES.get(name, "full"), state, now, tz, **extra) as srv:
            tools[name] = srv.tools
            instructions[name] = sha(srv.instructions)
            parsed = {}
            for label, tool, args in calls:
                outcome = srv.call(tool, _resolve(args, parsed))
                try:
                    parsed[label] = json.loads(outcome.text)
                except ValueError:
                    parsed[label] = None
                text = mask(outcome.text)
                answers[f"{name}/{label}/{tool}"] = {"error": outcome.is_error, "sha256": sha(text), "text": text}
    return {"tools": tools, "instructions": instructions, "answers": answers}
