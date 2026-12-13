"""The Garmin request path guard and the argument checks before Garmin (security fix, 25 Nov 2026).

launch.py installs the guard on garminconnect's Client in full mode (patch()) and runs the argument checks in
call_tool(); worker_garmin.py installs the same guard before its first full-mode client. Standard library,
tool_errors and wire only, so the rules are testable without upstream; garminconnect is imported only by the hook
check and the install.

Argument checks: upstream tools that put a caller value into a Garmin path with too little checking:
get_workout_by_id takes any id holding "-" for a UUID and builds "workout-service/fbt-adaptive/<id>";
get_vo2max_trend checks its dates with date.fromisoformat() only, which on Python 3.12 also accepts
"20261101/x", "20261101?x" or "20261101#x", and puts the raw strings in its "<metrics url>/<start>/<end>"
path. call_tool() runs these checks first, before the call guard and before Garmin; a failing one is a plain
bad-input answer. The path guard (check_garmin_path) stays the backstop for every other path. One row per
tool: {argument: (check, bad-input detail)}; a missing argument is left to the SDK's own validation.

Path guard: garminconnect's Client._run_request builds f"{connectapi}/{path.lstrip('/')}" (0.3.19 and later
in Client._resolve_url, which it calls) and requests
(urllib3) then removes dot segments, so a caller value that reaches a path
("x-/../../../userprofile-service/...", from upstream's get_workout_by_id) reads ANOTHER Garmin API with the
owner's token. Every Garmin API call of garminconnect (connectapi, download, request, post, put, delete, and
Garmin's wrappers around them) goes through Client._run_request, so install_path_guard() wraps it at class
level: upstream re-creates clients on login, and each new instance gets the guard. The rules mirror
key_mode.KeyModeClient.connectapi (_PATH_BAD): no control characters or whitespace but a plain space, no
"%", "#", "\\", "//", and no dot segment: a segment that is "." or "..", or only dots, also when ";" and
more follows them ("..;x": some servers read a path parameter off before they resolve the segment) or
spaces surround them. Unlike key mode, a space, non-ASCII LETTERS and ".." INSIDE a segment pass:
garminconnect puts the owner's display name in some paths (usersummary/daily/<name>, prs/<name>), and a name
such as "My Name", "Ívar" or "first..last" must keep working; requests percent-encodes the first two, and
none of them can change the path's structure (only a whole segment of dots is resolved, by urllib3 and by
servers alike). A display name that does hold a refused character makes every such call bad input:
display_name_problem() says which, for one warning at start-up. Any other non-ASCII character (a full-width dot or slash, a lookalike) is refused. Query
parameters passed as params= are not part of the path and stay untouched; a "?" in the path itself is refused
(garminconnect 0.3.10 and later pass every query as params= and refuse one in a path themselves).

Percent-escapes: garminconnect 0.3.10 and later percent-encode the display name before it enters a path
("My%20Name", "%C3%8Dvar"), so an escape is read as the character it stands for: the rules above run on the
decoded path. An escape that stands for a refused character is therefore refused like the character ("%2e%2e",
"%23", "%5c", "%0a", "%25"); "%2f" is refused too, because an escaped slash can only be an attempt to hide one;
and an escape that is not valid UTF-8, or a "%" that starts no escape, refuses the path.

Method allowlist (check_garmin_request, in the same hook and in launch's tracing hook): GET, the GraphQL read
query, and nothing else unless allow_plan_writes() admitted the plan's workout writes (PLAN_WRITES=on).
"""

from __future__ import annotations

import datetime
import inspect
import json
import re
import unicodedata
import urllib.parse
from typing import Any, Callable, Iterable, Optional

import tool_errors
import wire

# --- Argument checks before Garmin ----------------------------------------------------------------------------
_WORKOUT_ID_RE = re.compile(
    r"[1-9][0-9]{0,18}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.ASCII | re.IGNORECASE
)
_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", re.ASCII)
_ID_MAX = 10**19 - 1  # the most digits a string id may have (19), so both forms take the same ids


def _workout_id_ok(value):
    """A positive int (not bool, at most 19 digits), or a str: such a number without a sign or leading zero,
    or a canonical UUID (8-4-4-4-12 hex)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 < value <= _ID_MAX
    return isinstance(value, str) and _WORKOUT_ID_RE.fullmatch(value) is not None


def _iso_date_ok(value):
    """A str written YYYY-MM-DD in ASCII digits that is a real calendar date."""
    if not isinstance(value, str) or _ISO_DATE_RE.fullmatch(value) is None:
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


_PLAN_ID_RE = re.compile(r"[0-9a-f]{32}", re.ASCII)


def _plan_id_ok(value):
    """Empty (the latest plan), or 32 lower-case hex characters (plan_store's plan ids)."""
    return isinstance(value, str) and (value == "" or _PLAN_ID_RE.fullmatch(value) is not None)


_COURSE_ID_RE = wire.COURSE_ID_RE


def _course_id_ok(value):
    """Empty or "0" (no course), or a Garmin course id: a positive int (not bool) or its digits as a str (at most
    15, no sign or leading zero); plan_preview puts it into the course read's path."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0 <= value < 10**15
    return isinstance(value, str) and (value in ("", "0") or _COURSE_ID_RE.fullmatch(value) is not None)


_WORKOUT_KEY_RE = wire.SESSION_KEY_RE
# plan_store.PAIN_LOCATIONS (test_plan_tracking checks they agree); "" means none.
PAIN_LOCATIONS = frozenset(
    {
        "",
        "none",
        "foot",
        "ankle",
        "achilles",
        "calf",
        "shin",
        "knee",
        "hamstring",
        "quad",
        "hip",
        "glute",
        "lower_back",
        "other",
        "shoulder",
        "neck",
        "elbow",
        "wrist",
        "upper_back",
    }
)


def _workout_key_ok(value):
    """A plan session key such as 20261206-run (plan_store.SESSION_KEY_RE)."""
    return isinstance(value, str) and _WORKOUT_KEY_RE.fullmatch(value) is not None


def _small_int_ok(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _pain_location_ok(value):
    return isinstance(value, str) and value in PAIN_LOCATIONS


_TOKEN_RE = wire.TOKEN_RE


def _token_ok(value, prefix):
    """A plan token (plan_store: ct1. commit, at1. apply, xt1. cancel) that starts with `prefix`."""
    return isinstance(value, str) and _TOKEN_RE.fullmatch(value) is not None and value.startswith(prefix + "1.")


def _commit_token_ok(value):
    return _token_ok(value, "ct")


def _cancel_token_ok(value):
    """Empty (plan_cancel then previews and issues a token) or a cancel token."""
    return value == "" or _token_ok(value, "xt")


def _apply_token_ok(value):
    return _token_ok(value, "at")


_CHANGE_ID_RE = wire.CHANGE_ID_RE
MAX_CHANGE_IDS = wire.MAX_CHANGE_IDS


def _change_ids_ok(value, empty=False):
    """Change ids from plan_review_week (c and 16 hex), 1 to MAX_CHANGE_IDS separated by commas; empty only
    where the argument is optional (plan_preview's accept_changes)."""
    if not isinstance(value, str):
        return False
    ids = [p.strip() for p in value.replace(";", ",").split(",") if p.strip()]
    if not ids:
        return empty and not value.strip()
    return len(ids) <= MAX_CHANGE_IDS and all(_CHANGE_ID_RE.fullmatch(i) for i in ids)


def _optional_date_ok(value):
    return value == "" or _iso_date_ok(value)


# plan_preview's overrides (plan_engine.OVERRIDE_KINDS and plan_tools.parse_overrides; test_deep_config_paths
# checks the kinds, the fields and the limits agree). Keys are checked by their shape only: plan_tools checks the
# session-key format. 1.2: the v4 fields sport, minutes (a ride) and m (a swim) are known here too (before, an edit
# naming them, or a cap_long with minutes or m, was refused here with a detail that named no argument).
OVERRIDE_KINDS = frozenset({"move", "swap", "rest", "easy", "cap_week_km", "long_run_day", "cap_km", "cap_long"})
_OVERRIDE_FIELDS = frozenset({"kind", "key", "date", "date_b", "week_start", "km", "weekday", "sport", "minutes", "m"})
_OVERRIDE_SIZES = (("km", 300), ("minutes", 1000), ("m", 20000))  # plan_tools.parse_overrides' limits
_OVERRIDE_SPORTS = frozenset({"run", "bike", "swim"})
_OVERRIDE_KEY_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}", re.ASCII)
# plan_tools._WEEKDAY_NAMES (test_deep_config_paths checks they agree): three letters, the full English name
# and the usual longer abbreviations, nothing else. Until 1.2.2 this check read the first three letters only,
# so "sunny" passed here and was refused later, by plan_tools.
WEEKDAY_NAMES = frozenset(
    {
        "mon",
        "monday",
        "tue",
        "tues",
        "tuesday",
        "wed",
        "weds",
        "wednesday",
        "thu",
        "thur",
        "thurs",
        "thursday",
        "fri",
        "friday",
        "sat",
        "saturday",
        "sun",
        "sunday",
    }
)
MAX_OVERRIDES = 20  # plan_tools.MAX_OVERRIDES
MAX_OVERRIDES_CHARS = 8000
# The bad-input details: each names the argument and what is wrong (plan_tools.parse_overrides' own words).
OVERRIDES_DETAIL = "overrides must be a JSON list of edits"
OVERRIDES_TEXT_DETAIL = "overrides must be text: a JSON list of edits written as a string"
OVERRIDES_LONG_DETAIL = f"overrides must be a JSON list of edits of at most {MAX_OVERRIDES_CHARS} characters"
OVERRIDES_COUNT_DETAIL = f"overrides takes at most {MAX_OVERRIDES} edits"
OVERRIDE_FIELDS_DETAIL = "an override needs a known kind and only the fields named in the tool description"
OVERRIDE_KEY_DETAIL = "an override key is a session's key, for example 20261206-run"
OVERRIDE_WEEKDAY_DETAIL = "an override weekday must be a weekday name: mon, tue, wed, thu, fri, sat or sun"
OVERRIDE_SPORT_DETAIL = "an override sport must be run, bike or swim"
CAP_LONG_DETAIL = (
    "a cap_long override needs km (minutes for a ride, m for a swim) and the long session's date (or its key)"
)


def _number_ok(value, top):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and 0 <= value <= top


def _override_problem(o):
    """The bad-input detail for one edit, or None when it passes."""
    if not isinstance(o, dict):
        return OVERRIDES_DETAIL
    # a kind or sport that is a JSON list or object is refused by name, not by a TypeError (unhashable) that the
    # launch check turned into its generic answer (release review T4)
    if set(o) - _OVERRIDE_FIELDS or not isinstance(o.get("kind"), str) or o["kind"] not in OVERRIDE_KINDS:
        return OVERRIDE_FIELDS_DETAIL
    key = o.get("key")
    if key not in (None, "") and not (isinstance(key, str) and _OVERRIDE_KEY_RE.fullmatch(key)):
        return OVERRIDE_KEY_DETAIL
    for name in ("date", "date_b", "week_start"):
        if o.get(name) not in (None, "") and not _iso_date_ok(o[name]):
            return f"an override {name} must be a date written YYYY-MM-DD"
    for name, top in _OVERRIDE_SIZES:
        if o.get(name) is not None and not _number_ok(o[name], top):
            return f"an override {name} must be a number from 0 to {top}"
    weekday = o.get("weekday")
    if weekday not in (None, "") and not (isinstance(weekday, str) and weekday.strip().lower() in WEEKDAY_NAMES):
        return OVERRIDE_WEEKDAY_DETAIL
    if o.get("sport") is not None and (not isinstance(o["sport"], str) or o["sport"] not in _OVERRIDE_SPORTS):
        return OVERRIDE_SPORT_DETAIL
    if o["kind"] == "cap_long" and (
        all(o.get(name) is None for name, _top in _OVERRIDE_SIZES) or not (o.get("date") or key)
    ):
        return CAP_LONG_DETAIL
    return None


def overrides_problem(value):
    """The bad-input detail for plan_preview's overrides, or None when they pass: blank (no edits), or a JSON
    list of at most MAX_OVERRIDES edits, each a known kind with only the known fields: ISO dates, km a number from
    0 to 300 (minutes 0 to 1000, m 0 to 20000), a weekday name, a key of lower-case letters, digits and dashes,
    sport run, bike or swim; cap_long needs km, minutes or m and a date or key."""
    if not isinstance(value, str):  # a JSON list sent as a list, not as the text the tool takes
        return OVERRIDES_TEXT_DETAIL
    if len(value) > MAX_OVERRIDES_CHARS:
        return OVERRIDES_LONG_DETAIL
    if not value.strip():
        return None
    try:
        raw = json.loads(value)
    except (ValueError, RecursionError):  # deep nesting: refused, not an error
        return OVERRIDES_DETAIL
    if not isinstance(raw, list):
        return OVERRIDES_DETAIL
    if len(raw) > MAX_OVERRIDES:
        return OVERRIDES_COUNT_DETAIL
    return next((p for p in map(_override_problem, raw) if p is not None), None)


def _overrides_ok(value):
    return overrides_problem(value) is None


# The plan tools' bad-input details (1.2): each names its argument and the reason ("Invalid input" says which
# argument to fix, the server instructions promise).
PLAN_ID_DETAIL = "plan_id must be empty or a plan id from plan_preview or plan_get (32 lowercase hex characters)"
RACE_DATE_DETAIL = "race_date must be a real calendar date written YYYY-MM-DD"
WEEK_START_DETAIL = "week_start must be empty or a real calendar date written YYYY-MM-DD"
COURSE_ID_DETAIL = "course_id must be empty or a course id from get_courses (digits only)"
ACCEPT_DETAIL = (
    f"accept_changes must be change_ids from plan_review_week (c and 16 hex characters), at most "
    f"{MAX_CHANGE_IDS}, separated by commas"
)
CHANGE_IDS_DETAIL = (
    f"change_ids must be change_ids from plan_review_week (c and 16 hex characters), 1 to "
    f"{MAX_CHANGE_IDS}, separated by commas"
)
COMMIT_TOKEN_DETAIL = "commit_token must be the commit token from plan_preview (ct1. and 32 characters)"
CANCEL_TOKEN_DETAIL = "cancel_token must be empty or the cancel token from plan_cancel (xt1. and 32 characters)"
APPLY_TOKEN_DETAIL = "apply_token must be the apply token from plan_review_week (at1. and 32 characters)"
WORKOUT_KEY_DETAIL = (
    "workout_key must be empty or a session key from plan_get or get_daily_status, for example 20261206-run"
)
FEEDBACK_DATE_DETAIL = "date must be empty or a real calendar date written YYYY-MM-DD (yesterday or today)"
CLEAR_DETAIL = "clear must be true or false"
RPE_DETAIL = "rpe must be a whole number from 1 to 10"
PAIN_DETAIL = "pain must be a whole number from 0 to 10"
PAIN_LOCATION_DETAIL = "pain_location must be empty or one of the locations named in the tool description"
SHARP_DETAIL = "sharp must be true or false"
VERSION_DETAIL = "version must be a whole number from 1 to 1000000 (0: not given)"
ACTION_DETAIL = "action must be start, stop or empty"


ARGUMENT_CHECKS: dict[str, dict[str, tuple[Callable[[Any], bool], Any]]] = {
    "get_workout_by_id": {"workout_id": (_workout_id_ok, tool_errors.GENERIC_DETAIL)},
    "get_vo2max_trend": {
        "start_date": (_iso_date_ok, tool_errors.DATE_DETAIL),
        "end_date": (_iso_date_ok, tool_errors.DATE_DETAIL),
    },
    # The plan tools put one caller value into a Garmin path, plan_preview's course_id (the course read); it and
    # their other ids and dates are refused here, before the call guard counts a call. Each plan tool's detail
    # names the argument; a detail may be a function of the value (overrides: what is wrong with them).
    # 1.2.2: race_date may be empty (a fitness plan has none; plan_tools says so when a race plan lacks it)
    "plan_assess": {"race_date": (_optional_date_ok, RACE_DATE_DETAIL)},
    "plan_preview": {
        "race_date": (_optional_date_ok, RACE_DATE_DETAIL),
        "plan_id": (_plan_id_ok, PLAN_ID_DETAIL),
        "course_id": (_course_id_ok, COURSE_ID_DETAIL),
        "overrides": (_overrides_ok, overrides_problem),
        "accept_changes": (lambda v: _change_ids_ok(v, empty=True), ACCEPT_DETAIL),
    },
    "plan_get": {"plan_id": (_plan_id_ok, PLAN_ID_DETAIL)},
    # log_feedback (PLAN_TRACKING=on) writes only the app's database; its values are checked here first too.
    # 1.2.5: workout_key may be empty when date names the day instead (plan_tools says which one it needs).
    "log_feedback": {
        "workout_key": (lambda v: v == "" or _workout_key_ok(v), WORKOUT_KEY_DETAIL),
        "rpe": (lambda v: _small_int_ok(v, 1, 10), RPE_DETAIL),
        "pain": (lambda v: _small_int_ok(v, 0, 10), PAIN_DETAIL),
        "pain_location": (_pain_location_ok, PAIN_LOCATION_DETAIL),
        "sharp": (lambda v: isinstance(v, bool), SHARP_DETAIL),
        "plan_id": (_plan_id_ok, PLAN_ID_DETAIL),
        "date": (_optional_date_ok, FEEDBACK_DATE_DETAIL),
        "clear": (lambda v: isinstance(v, bool), CLEAR_DETAIL),
    },
    # plan_activate (PLAN_TRACKING=on) writes only the app's database: plan_id, version (0: not given) and action.
    "plan_activate": {
        "plan_id": (_plan_id_ok, PLAN_ID_DETAIL),
        "version": (lambda v: _small_int_ok(v, 0, 1_000_000), VERSION_DETAIL),
        "action": (lambda v: isinstance(v, str) and v in ("", "start", "stop"), ACTION_DETAIL),
    },
    "plan_commit": {"plan_id": (_plan_id_ok, PLAN_ID_DETAIL), "commit_token": (_commit_token_ok, COMMIT_TOKEN_DETAIL)},
    "plan_cancel": {"plan_id": (_plan_id_ok, PLAN_ID_DETAIL), "cancel_token": (_cancel_token_ok, CANCEL_TOKEN_DETAIL)},
    # Stage 4: the weekly review (PLAN_TRACKING=on) and its Garmin write (PLAN_WRITES=on too).
    "plan_review_week": {
        "plan_id": (_plan_id_ok, PLAN_ID_DETAIL),
        "week_start": (_optional_date_ok, WEEK_START_DETAIL),
    },
    "plan_apply_changes": {
        "plan_id": (_plan_id_ok, PLAN_ID_DETAIL),
        "apply_token": (_apply_token_ok, APPLY_TOKEN_DETAIL),
        "change_ids": (_change_ids_ok, CHANGE_IDS_DETAIL),
    },
}


def refused_argument(name, arguments):
    """(argument name, bad-input detail) for the first argument of tool `name` that fails its check in
    ARGUMENT_CHECKS, or None. Arguments that are absent, and tools without a row, are not checked here. A detail
    that is a function is called with the value (its text never echoes the value)."""
    checks = ARGUMENT_CHECKS.get(name)
    if not checks or not isinstance(arguments, dict):
        return None
    for argument, (check, detail) in checks.items():
        if argument in arguments and not check(arguments[argument]):
            return argument, (detail(arguments[argument]) if callable(detail) else detail)
    return None


def _schema_types(prop):
    """The JSON types a property's schema allows: its "type" (a name or a list) and those of anyOf/oneOf."""
    if not isinstance(prop, dict):
        return set()
    found = prop.get("type")
    types = (
        {found}
        if isinstance(found, str)
        else {t for t in found if isinstance(t, str)}
        if isinstance(found, list)
        else set()
    )
    for key in ("anyOf", "oneOf"):
        for part in prop.get(key) or ():
            types |= _schema_types(part)
    return types


def bool_number_argument(schema, arguments):
    """(argument name, bad-input detail) for the first argument given a JSON true or false whose schema allows an
    integer or a number and no boolean, or None (review 1.4.1 E3: the SDK's argument model reads true as 1 before
    the tool runs, so a tool cannot refuse it itself). The name comes from the schema, never the value."""
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict) or not isinstance(arguments, dict):
        return None
    for argument, value in arguments.items():
        if isinstance(value, bool) and argument in props:
            types = _schema_types(props[argument])
            if types & {"integer", "number"} and "boolean" not in types:
                return argument, f"{argument} must be a number, not true or false"
    return None


# --- Garmin request path guard ----------------------------------------------------------------------------------
_PATH_REFUSED_PARTS = ("%", "#", "\\", "//", "?")
_ESCAPED_SLASH_RE = re.compile(r"%2f", re.IGNORECASE)
PATH_REFUSED_TEXT = "Invalid input: a Garmin request path was refused (it is not a plain API path)"


class GarminPathRefused(tool_errors.KnownFailure, ValueError):
    """A Garmin API path the guard refused before any request left. Its fixed text starts "Invalid input:"
    (never the path, which is caller data), so tool_errors puts it in the bad-input group whether it arrives
    raised, wrapped by garminconnect ("Connection error: Invalid input: ...") or as an upstream tool's
    "Error ...: ..." answer: never a Garmin failure, never a guard cooldown."""

    def __init__(self):
        super().__init__(PATH_REFUSED_TEXT)


def _dot_segment(segment):
    """True for a segment a client or a server may resolve instead of reading as a name: "." and "..", any
    longer run of dots, and each of those with spaces around it or with ";" and anything after it ("..;",
    "..;x=1": a path parameter, which some servers cut off before they resolve the segment). ".." inside a
    name ("first..last", "..b", "a..") is no such segment."""
    core = segment.split(";", 1)[0].strip(" ")
    return bool(core) and set(core) == {"."}


def _without_dot_segments(route):
    """`route` with "." and ".." segments resolved (RFC 3986 5.2.4, as urllib3 does before sending)."""
    out: list[str] = []
    for segment in route.split("/"):
        if segment == ".":
            continue
        if segment == "..":
            if out:
                out.pop()
            continue
        out.append(segment)
    return "/".join(out)


def _unescaped(path):
    """`path` with its percent-escapes decoded once, or None when it has an escaped slash or an escape that is
    not UTF-8. A "%" that starts no escape, and "%25", stay a "%" in the result (which the rules refuse)."""
    if "%" not in path:
        return path
    if _ESCAPED_SLASH_RE.search(path):
        return None
    try:
        return urllib.parse.unquote(path, errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None


def garmin_path_ok(path):
    """True when `path` is a plain Garmin API path the guard lets through (see the rules above)."""
    if not isinstance(path, str) or not path or not path.isprintable():
        return False
    path = _unescaped(path)
    if not path or not path.isprintable():
        return False
    # Non-ASCII: letters and combining accents only ("E" + U+0301 is how some systems write "É").
    if any(
        (ch.isspace() and ch != " ") or (not ch.isascii() and not (ch.isalpha() or unicodedata.combining(ch)))
        for ch in path
    ):
        return False
    if any(bad in path for bad in _PATH_REFUSED_PARTS):
        return False
    if any(_dot_segment(segment) for segment in path.split("/")):
        return False
    return _without_dot_segments(path) == path


_NAME_PROBLEMS = (
    ("%", "a percent sign"),
    ("#", "a hash sign"),
    ("?", "a question mark"),
    ("/", "a slash"),
    ("\\", "a backslash"),
)


def display_name_problem(name: object) -> Optional[str]:
    """Why the guard refuses a path that holds the display name `name` (percent-encoded, as garminconnect 0.3.10
    and later put it there), in words that never quote the name; None when such a path passes, or `name` is
    no text."""
    if not isinstance(name, str) or not name:
        return None
    if garmin_path_ok("x/" + urllib.parse.quote(name, safe="") + "/y"):
        return None
    found = [words for char, words in _NAME_PROBLEMS if char in name]
    if not found and _dot_segment(name):
        found = ["only dots"]
    return " and ".join(found) or "a character that is no letter, digit or plain punctuation"


def check_garmin_path(path):
    """Raise GarminPathRefused unless garmin_path_ok(path)."""
    if not garmin_path_ok(path):
        raise GarminPathRefused()


# --- Method allowlist (training-plan writes) -----------------------------------------------------------------
# Only reads leave: GET, and POST to the GraphQL gateway with a body whose query starts with "query" (the calendar
# read; no mutation channel). With PLAN_WRITES=on, launch.main() calls allow_plan_writes() and plan_writes may
# also create, schedule, unschedule and delete workouts on exactly these workout-service paths; --plan-cleanup
# allows only the two deletes. The history worker never allows a write.
GRAPHQL_PATH = "graphql-gateway/graphql"
_ID = r"[1-9][0-9]{0,18}"
WRITE_PATHS = {
    "create": ("POST", re.compile(r"workout-service/workout", re.ASCII)),
    "schedule": ("POST", re.compile(rf"workout-service/schedule/{_ID}", re.ASCII)),
    "unschedule": ("DELETE", re.compile(rf"workout-service/schedule/{_ID}", re.ASCII)),
    "delete": ("DELETE", re.compile(rf"workout-service/workout/{_ID}", re.ASCII)),
}
_ALLOWED_WRITES: dict[str, frozenset[str]] = {"kinds": frozenset()}
METHOD_REFUSED_TEXT = "a Garmin request was refused: this server sends only reads and the plan's own workout writes"


class GarminMethodRefused(RuntimeError):
    """A Garmin request whose method and path the allowlist does not admit (fixed text, never the path)."""

    def __init__(self):
        super().__init__(METHOD_REFUSED_TEXT)


def allow_plan_writes(kinds: Iterable[str]) -> None:
    """Admit the WRITE_PATHS of `kinds` (a subset of create, schedule, unschedule, delete) from now on in this
    process; an empty set admits none again. ValueError for an unknown kind."""
    kinds = frozenset(kinds)
    if kinds - set(WRITE_PATHS):
        raise ValueError("garmin_paths: unknown write kind")
    _ALLOWED_WRITES["kinds"] = kinds


def allowed_write_kinds():
    """The write kinds this process admits (empty unless PLAN_WRITES=on or --plan-cleanup)."""
    return _ALLOWED_WRITES["kinds"]


# A GraphQL body's strings ("..." with escapes, """block""") and comments (# to the line end), cut out before the
# keyword check so a quoted word neither hides nor fakes an operation. A comment ends at "\r", "\n" or "\r\n"
# (GraphQL's LineTerminator), and so does a plain string.
_GRAPHQL_NOISE = re.compile(r'"""(?:\\"""|[^"]|"(?!""))*"""|"(?:\\.|[^"\\\n\r])*"|#[^\n\r]*')
_GRAPHQL_WRITE_WORD = re.compile(r"\b(?:mutation|subscription)\b")
_GRAPHQL_KEYS = frozenset({"query", "variables", "operationName"})


def graphql_read_ok(body):
    """True for a GraphQL request body that can only read: a dict with a string query that starts with
    "query", no mutation or subscription keyword outside its strings and comments, no operationName (one
    anonymous query, as every call here sends it) and no other keys."""
    if not isinstance(body, dict) or set(body) - _GRAPHQL_KEYS or body.get("operationName") not in (None, ""):
        return False
    query = body.get("query")
    if not isinstance(query, str):
        return False
    bare = _GRAPHQL_NOISE.sub(" ", query)
    return bare.lstrip().startswith("query") and not _GRAPHQL_WRITE_WORD.search(bare)


# Request bodies requests sends other than `json` (it sends `data` or `files` instead of `json` when given both),
# so a non-GET request carrying one is refused: the only body checked, and so the only one sent, is `json`.
_UNCHECKED_BODIES = ("data", "files")


def garmin_method_ok(method, path, kwargs=None):
    """True for GET, a GraphQL read query (graphql_read_ok), or a write the allowed kinds admit (compared on
    path.lstrip("/")). A non-GET request carrying `data` or `files` is refused."""
    verb = str(method).upper()
    if verb == "GET":
        return True
    if any((kwargs or {}).get(name) is not None for name in _UNCHECKED_BODIES):
        return False
    route = path.lstrip("/") if isinstance(path, str) else ""
    if verb == "POST" and route == GRAPHQL_PATH:
        return graphql_read_ok((kwargs or {}).get("json"))
    for kind in _ALLOWED_WRITES["kinds"]:
        want, pattern = WRITE_PATHS[kind]
        if verb == want and pattern.fullmatch(route):
            return True
    return False


def check_garmin_request(method, path, kwargs=None):
    """check_garmin_path(path), then GarminMethodRefused unless garmin_method_ok()."""
    check_garmin_path(path)
    if not garmin_method_ok(method, path, kwargs):
        raise GarminMethodRefused()


def path_guarded_run_request(original):
    """garminconnect Client._run_request with check_garmin_request() first (the path, then the method
    allowlist); params= and the rest pass as given."""

    def _run_request(self, method, path, *args, **kwargs):
        check_garmin_request(method, path, kwargs)
        return original(self, method, path, *args, **kwargs)

    _run_request._coach_path_guard = True  # type: ignore[attr-defined]  # a marker on the wrapper
    _run_request.__wrapped__ = original  # type: ignore[attr-defined]
    return _run_request


def path_guard_installed(fn):
    """True when `fn` or any function it wraps (__wrapped__, as the tracing hook wraps) is the path guard."""
    for _ in range(8):
        if fn is None:
            return False
        if getattr(fn, "_coach_path_guard", False):
            return True
        fn = getattr(fn, "__wrapped__", None)
    return False


# The functions of garminconnect that may touch the session API calls are sent on: the one that makes it and
# the one hook the guard wraps. check_path_guard_hook() fails when any other function under
# garminconnect.client or garminconnect.api does (a new transport path would leave the guard, the method
# allowlist and the one-request accounting behind without a failing import).
SESSION_USERS = frozenset(
    {
        ("garminconnect.client", "Client.__init__"),
        ("garminconnect.client.transport", "ApiTransportMixin._run_request"),
        ("garminconnect.client", "Client._run_request"),
    }
)  # 0.3.2's layout
# `<receiver>.request(...)` calls that are the library's own guarded API (Client.request, which goes through
# _run_request), by the receiver's source text.
_GUARDED_RECEIVERS = frozenset({"self", "self.client"})
PATH_BYPASS_ERROR = (
    "launch: garminconnect has a function that sends a request outside Client._run_request "
    "({where}); the Garmin path guard does not see it and needs a look"
)


def _session_uses(function):
    """What `function`'s source does with a session: "_api_session" when it names that attribute, and
    "<receiver>.request" for each call of a `request` method on anything but the guarded receivers. [] for a
    function without Python source of its own (a builtin, a slot wrapper)."""
    import ast
    import textwrap

    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    except TypeError:
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "_api_session":
            found.append("_api_session")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "request"
            and ast.unparse(node.func.value) not in _GUARDED_RECEIVERS
        ):
            found.append(ast.unparse(node.func.value) + ".request")
    return found


def _library_functions(garminconnect):
    """Every function of the installed garminconnect that could send an API request: the module-level
    functions and the methods (of each class and its bases) of garminconnect, garminconnect.client,
    garminconnect.api and their submodules, each once, under this repository's own wrappers."""
    import sys
    import types

    seen, out = set(), []
    prefixes = (garminconnect.__name__ + ".client", garminconnect.__name__ + ".api")
    modules = [garminconnect] + [
        module
        for name, module in sorted(sys.modules.items())
        if module is not None and (name in prefixes or name.startswith(tuple(prefix + "." for prefix in prefixes)))
    ]

    def add(function):
        function = inspect.unwrap(function)
        # The library's own code only: a function this repository (or a test) put on one of its classes is
        # not what a library upgrade brings.
        if (
            isinstance(function, types.FunctionType)
            and (function.__module__ or "").startswith(garminconnect.__name__)
            and id(function) not in seen
        ):
            seen.add(id(function))
            out.append(function)

    for module in modules:
        for value in list(vars(module).values()):
            if isinstance(value, type) and (value.__module__ or "").startswith(garminconnect.__name__):
                for klass in value.__mro__[:-1]:
                    for member in list(vars(klass).values()):
                        member = getattr(member, "__func__", member)  # staticmethod, classmethod
                        member = getattr(member, "fget", member) or member  # property
                        if callable(member):
                            add(member)
            elif isinstance(value, types.FunctionType):
                add(value)
    return out


def check_no_other_transport():
    """RuntimeError (PATH_BYPASS_ERROR, naming the function) when a function of the installed garminconnect
    other than SESSION_USERS names `_api_session` or calls a session's `request` itself."""
    import garminconnect

    for function in _library_functions(garminconnect):
        where = (function.__module__, function.__qualname__)
        if where in SESSION_USERS:
            continue
        uses = _session_uses(function)
        if uses:
            raise RuntimeError(PATH_BYPASS_ERROR.format(where=f"{where[0]}:{where[1]} uses {uses[0]}"))


PATH_HOOK_ERROR = (
    "launch: garminconnect no longer sends every API call through Client._run_request(method, "
    "path, ...) building the URL from the path; the Garmin path guard needs a new hook"
)
_CLIENT_CALLERS = ("connectapi", "download", "request", "post", "put", "delete")
_URL_FROM_PATH = "{path.lstrip('/')}"


def client_attr(cls, name):
    """The function `cls` uses for `name`, as its class body holds it: the first class along cls.__mro__ that
    defines it (garminconnect 0.3.2 defines the request methods on Client itself, 0.3.19 and later on mixins
    Client is built from). KeyError when no class does."""
    for klass in cls.__mro__:
        if name in vars(klass):
            return vars(klass)[name]
    raise KeyError(name)


def _library_source(cls, name):
    """(function, source) of `cls`'s `name` under every wrapper: this repo's own (the path guard, tracing) and
    garminconnect's error decorator all set __wrapped__."""
    function = inspect.unwrap(client_attr(cls, name))
    return function, inspect.getsource(function)


def check_path_guard_hook():
    """RuntimeError unless the installed garminconnect still builds every API URL in
    Client._run_request(self, method, path, ...) from `path` (itself, or in Client._resolve_url(path), which it
    then calls: 0.3.19 and later), and its API methods (Client.connectapi, download, request, post, put,
    delete, directly or through Client._api_call; Garmin.connectapi and download through them) still call it.
    A garminconnect bump that moved this would leave the guard installed on a method nothing calls; launch's
    patch() and worker_garmin.selfcheck() run this at build time (Dockerfile), so the build fails instead.
    That is a positive match only, so check_no_other_transport() then reads every function of the library:
    one that reaches the API session, or calls a session's request(), outside the hook fails the same way."""
    try:
        import garminconnect
        from garminconnect import client as gc_client

        cls = gc_client.Client
        hook, source = _library_source(cls, "_run_request")
        params = list(inspect.signature(hook).parameters)[:3]
        builds_url = _URL_FROM_PATH in source
        if not builds_url and "self._resolve_url(path)" in source:
            builds_url = _URL_FROM_PATH in _library_source(cls, "_resolve_url")[1]
        callers = [_library_source(cls, name)[1] for name in _CLIENT_CALLERS]
        if any("self._api_call(" in text for text in callers):
            through = "self._run_request(" in _library_source(cls, "_api_call")[1]
        else:
            through = False
        wrappers = {name: _library_source(garminconnect.Garmin, name)[1] for name in ("connectapi", "download")}
    except (ImportError, KeyError, AttributeError, OSError, TypeError, ValueError) as exc:
        raise RuntimeError(PATH_HOOK_ERROR) from exc
    if (
        params != ["self", "method", "path"]
        or not builds_url
        or not all("self._run_request(" in text or (through and "self._api_call(" in text) for text in callers)
        or not all(f"self.client.{name}(" in text for name, text in wrappers.items())
    ):
        raise RuntimeError(PATH_HOOK_ERROR)
    try:
        check_no_other_transport()
    except (ImportError, KeyError, AttributeError, OSError, ValueError, SyntaxError) as exc:
        raise RuntimeError(PATH_HOOK_ERROR) from exc


def install_path_guard() -> None:
    """Wrap garminconnect's Client._run_request with the path guard (idempotent, also under the tracing
    wrapper). The wrapper is set on Client itself, which shadows a mixin's method for every Client and leaves
    the mixin class alone. Raises RuntimeError when the hook moved (check_path_guard_hook())."""
    check_path_guard_hook()
    from garminconnect import client as gc_client

    cls = gc_client.Client
    current = client_attr(cls, "_run_request")
    if not path_guard_installed(current):
        cls._run_request = path_guarded_run_request(current)
