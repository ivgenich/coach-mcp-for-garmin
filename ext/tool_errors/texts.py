"""The failure groups and every fixed text a failed tool call answers: the group phrases, the bad-input details
(validation_detail() for pydantic's errors), the client texts (hosted, key mode, local install, plan writes) and
client_text(), the empty-sleep answer, the status reports' source phrases and new_ref() for an internal error."""

import itertools
import json
import re
import secrets

import text_hygiene
import version


LOGIN, RATE_LIMITED, BAD_INPUT, NO_DATA, UNAVAILABLE, INTERNAL = (
    "login",
    "rate_limited",
    "bad_input",
    "no_data",
    "unavailable",
    "internal",
)
GROUPS = (LOGIN, RATE_LIMITED, BAD_INPUT, NO_DATA, UNAVAILABLE, INTERNAL)
IS_ERROR = {LOGIN: True, RATE_LIMITED: True, BAD_INPUT: True, NO_DATA: False, UNAVAILABLE: True, INTERNAL: True}
GROUP_PHRASE = {
    LOGIN: "Garmin login missing or expired",
    RATE_LIMITED: "Garmin rate limit",
    BAD_INPUT: "Invalid input",
    NO_DATA: "No data:",
    UNAVAILABLE: "Garmin Connect did not answer",
    INTERNAL: "Internal server error",
}
# The head may hold colons and runs up to 200 characters, matched lazily, so a caller value before the colon
# cannot hide a failure.
FAILURE_RE = re.compile(r"^Error(?: [^\n]{1,200}?)?: ")
PLAIN_FAILURE_PREFIXES = (
    "Invalid date format:",
    "Date range too large",
    "end_date must be on or after start_date",
    "Provide both start_date and end_date",
    "Unexpected response format",
    "fitparse library is not installed",
)
# Upstream failure texts that write the caller's value before their colon, known by how they start whatever that
# value holds (a long id, a colon, a line break): the FIT tools (UP/activity_analysis.py:1835, :1946).
ECHO_FAILURE_PREFIXES = ("Error downloading FIT data for activity ",)
# Upstream's _GarminProxy adds a hint after the failure; the rows never read one (upstream #456 added the last two,
# after "Garmin rejected the request (HTTP NNN)" and "Garmin Connect server error").
UPSTREAM_HINTS = (
    "Garmin Connect may be unreachable; check your network connection or try again later",
    "Check the request arguments and account permissions",
    "Garmin returned a server error; try again later",
)

# Bad-input details.
DETAIL_UNKNOWN_TOOL = "there is no tool with that name; check the tool list"
DATE_DETAIL = "dates must be real calendar dates written YYYY-MM-DD"
RANGE_MAX_DETAIL = "the date range is too long: at most {n} days"
RANGE_DETAIL = "the date range is too long"
ORDER_DETAIL = "end_date must be on or after start_date"
BOTH_DATES_DETAIL = "give both start_date and end_date, or neither"
TEXT_FORMAT_DETAIL = 'text_format must be empty or "markdown"'
LIMIT_DETAIL = "limit is too large: at most {n}"
NUMBER_DETAIL = "an id, limit or count must be a whole number"
RANGE_VALUE_DETAIL = "an argument is outside its allowed values; check the tool description"
GARMIN_400_DETAIL = "Garmin rejected the request parameters; check them against the tool description"
GENERIC_DETAIL = "check the arguments against the tool description"

DETAIL_MAX = 200  # a longer detail is cut to 197 characters and "..."

# pydantic error type -> the words after the field name.
_PROBLEM_WORDS = {
    "missing": "is required",
    "int_parsing": "must be a whole number",
    "int_type": "must be a whole number",
    "int_from_float": "must be a whole number",
    "float_parsing": "must be a number",
    "float_type": "must be a number",
    "bool_parsing": "must be true or false",
    "bool_type": "must be true or false",
    "string_type": "must be text",
    "date_parsing": "must be a date written YYYY-MM-DD",
    "date_from_datetime_parsing": "must be a date written YYYY-MM-DD",
}
_OTHER_PROBLEM = "has an invalid value"

# Client texts: ASCII, at most 300 characters.
_CLIENT_TEXTS = {
    LOGIN: (
        "Error: Garmin login missing or expired. This server cannot read Garmin data until its owner signs in to "
        "Garmin again: run garmin-mcp-auth on the server, then restart it. Retrying will not help until then."
    ),
    RATE_LIMITED: (
        "Error: Garmin rate limit. Garmin is refusing requests from this server for now. Stop calling "
        "Garmin tools for at least 15 minutes, even if the user asks you to try again: each call can extend "
        "the block. Tell the user to try again in 15 minutes or later."
    ),
    BAD_INPUT: "Error: Invalid input: {detail}. Fix the arguments and call the tool again.",
    NO_DATA: (
        "No data: Garmin has nothing for this request. Check the id or the date (ids come from get_activities, "
        "get_scheduled_workouts or get_courses); repeating the same call will not help."
    ),
    UNAVAILABLE: (
        "Error: Garmin Connect did not answer (a timeout, a network problem or an error on Garmin's side). "
        "Retry this call at most once; if it fails again, stop calling Garmin tools and tell the user. "
        "Try again in a few minutes."
    ),
    INTERNAL: (
        "Error: Internal server error (ref {ref}). Retrying once later may help. If it fails again, tell the "
        "user; the server owner can find the details in the server log under this ref."
    ),
}
# Key mode (GARMIN_AUTH=key) changes two texts only, after their first words: the login remedy is
# a new Personal API key, and the no-data hint names no tool key mode lacks. The other four groups are shared.
_KEY_MODE_TEXTS = {
    LOGIN: (
        "Error: Garmin login missing or expired. This server cannot read Garmin data until its owner makes a new "
        "Personal API key in Garmin Connect and sets it on the server. Retrying will not help until then."
    ),
    NO_DATA: (
        "No data: Garmin has nothing for this request. Check the id or the date (ids come from get_activities "
        "or get_activities_by_date); repeating the same call will not help."
    ),
}
# A local install (coach-garmin or the .mcpb over stdio: Claude starts the server on the user's own computer) has no
# server owner and no garmin-mcp-auth: its login text names coach-garmin-login (full mode) or the server's settings
# in Claude (key mode), same first words. launch.main(local_install=True) turns it on with use_local_texts(); the
# other texts do not change, and a plain stdio launch of launch.py keeps the hosted texts.
_LOCAL_LOGIN_TEXTS = {
    False: (
        "Error: Garmin login missing or expired. Retrying will not help until the user logs in to Garmin again: "
        "run this in a terminal, then restart Claude: uvx --python 3.14 --from "
        f"git+https://github.com/ivgenich/coach-mcp-for-garmin@v{version.VERSION} coach-garmin-login"
    ),
    True: (
        "Error: Garmin login missing or expired. This server cannot read Garmin data until the user makes a new "
        "Personal API key in Garmin Connect and puts it in this server's settings in Claude. Retrying will not "
        "help until then."
    ),
}
_LOCAL = {"on": False}
# Its time zone setting: hosted servers refuse to start without a good one (--check-config); a local install starts, so
# the user reads this in the chat in place of an internal error.
_LOCAL_TIME_ZONE_TEXT = (
    "Error: this server's time zone is missing or not a known name, so this tool cannot tell which day is today. "
    "Retrying will not help. Tell the user to set REPORT_TZ (Time zone in the extension's settings) to a name such as "
    "Europe/London, then restart Claude."
)
_TIME_ZONE_STARTS = ("REPORT_TZ is not set", "REPORT_TZ: unknown time zone")


def local_time_zone_text(text: object) -> str | None:
    """The local install's text for a failure whose own text is status_common's about REPORT_TZ, else None."""
    if not _LOCAL["on"] or not isinstance(text, str):
        return None
    if text.removeprefix("Error: ").removeprefix("Invalid input: ").startswith(_TIME_ZONE_STARTS):
        return _LOCAL_TIME_ZONE_TEXT
    return None


def use_local_texts(on: bool) -> None:
    """Give the local install's login text from now on (launch.main(local_install=True) over stdio)."""
    _LOCAL["on"] = bool(on)


# While the login at the start got no answer and is tried again (login_retry.py), every Garmin tool fails the same way:
# the text says so, and that the login is not the problem. Same first words as UNAVAILABLE's own text.
_START_TEXT = (
    "Error: Garmin Connect did not answer when this server started, so it has no Garmin data yet. The server keeps "
    "trying by itself; nobody has to sign in again. Stop calling Garmin tools for now, and tell the user to ask again "
    "in 15 minutes."
)
# After a 403 or 404: a block of the server's address, which passes, or the login itself, which only a new one fixes.
_START_BLOCKED_TEXT = (
    "Error: Garmin Connect did not answer when this server started (it sent a refusal). The server keeps trying "
    "by itself. If this lasts longer than a day, the owner must sign in to Garmin again. Stop calling Garmin tools "
    "for now, and tell the user to ask again in an hour."
)
_START: dict[str, str | None] = {"text": None}


def use_start_text(on: bool, blocked: bool = False) -> None:
    """Give UNAVAILABLE's text for a server whose login at the start is being tried again (login_retry.py);
    `blocked`: Garmin answered it with a 403 or 404."""
    _START["text"] = (_START_BLOCKED_TEXT if blocked else _START_TEXT) if on else None


# The plan write tools (plan_commit, plan_cancel; PLAN_WRITES=on): a failure that reaches launch's _failure() may
# come after a write landed, so no text says "retry". Every group but bad input (refused before Garmin).
WRITE_SUFFIX = "Some Garmin changes may have been made: call plan_get before calling this tool again."
_WRITE_TEXTS = {
    LOGIN: "Error: Garmin login missing or expired; the server owner must sign in to Garmin again. " + WRITE_SUFFIX,
    RATE_LIMITED: (
        "Error: Garmin rate limit. Stop calling Garmin tools for at least 15 minutes, even if the user asks. "
        + WRITE_SUFFIX
    ),
    NO_DATA: "No data: the plan's write could not run. " + WRITE_SUFFIX,
    UNAVAILABLE: "Error: Garmin Connect did not answer. Do not retry now. " + WRITE_SUFFIX,
    INTERNAL: "Error: Internal server error (ref {ref}); tell the user. " + WRITE_SUFFIX,
}


def write_client_text(group, *, ref=None) -> str:
    """The fixed client text of a failed plan write tool for `group` (any group but BAD_INPUT, whose text stays
    client_text()'s). INTERNAL needs a valid ref like client_text(). ASCII, at most 300 characters."""
    if group == BAD_INPUT or group not in _WRITE_TEXTS:
        return client_text(group, ref=ref)
    if group == INTERNAL:
        if not (isinstance(ref, str) and _REF_RE.fullmatch(ref)):
            raise ValueError("write_client_text(INTERNAL) needs ref: 8 lowercase hex characters from new_ref()")
        return _WRITE_TEXTS[INTERNAL].format(ref=ref)
    return _WRITE_TEXTS[group]


# A date Garmin has no sleep for (for example a night that has not synced yet). Upstream's get_sleep_summary then
# answers an empty JSON object, or one with only nulls, which tells the model nothing; launch answers this instead.
NO_SLEEP_TEXT = (
    "No data: Garmin has no sleep recorded for this date. If the night just ended, the watch may not have "
    "synced yet: sync it in the Garmin Connect app and ask again later. Repeating the call right away "
    "will not help."
)
NO_SLEEP_LOG = "no data from Garmin (empty sleep summary)"
_SLEEP_SUMMARY_MAX = 4000  # upstream's summary is about 350 bytes


def is_empty_sleep_summary(text) -> bool:
    """True when `text` is a get_sleep_summary answer with no value in it: a JSON object that is empty or holds
    only nulls. False for anything else (other JSON, a "No ... found" text, a non-str, a long text). Never raises."""
    if not isinstance(text, str) or len(text) > _SLEEP_SUMMARY_MAX:
        return False
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return False
    return isinstance(data, dict) and all(value is None for value in data.values())


# Source phrases for a status report's sources[*].error.
_SOURCE_PHRASES = {
    LOGIN: "Garmin login missing or expired",
    RATE_LIMITED: "Garmin rate limit",
    BAD_INPUT: "invalid input",
    NO_DATA: "no data from Garmin",
    UNAVAILABLE: "Garmin Connect did not answer",
}
_INTERNAL_PHRASE = "internal error"

_REF_RE = re.compile(r"[0-9a-f]{8}")
_TODAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _safe_str(value):
    if isinstance(value, str):
        return value
    try:
        text = str(value)
    except Exception:  # noqa: BLE001 - str() of an odd object: a failure text must not fail
        text = None
    if isinstance(text, str):
        return text
    return "<unprintable " + _type_name(value) + ">"


def _type_name(value):
    try:
        name = type(value).__name__
    except Exception:  # noqa: BLE001 - an odd object: a failure text must not fail
        name = None
    return name if isinstance(name, str) else "object"


_FIELD_JUNK_RE = re.compile(r"[^A-Za-z0-9_.\[\]]")


def _field(loc):
    parts: list | tuple
    if loc is None:
        parts = ()
    elif isinstance(loc, (list, tuple)):
        parts = loc
    else:
        parts = (loc,)
    name = ".".join(_safe_str(part) for part in itertools.islice(parts, 16))
    name = _FIELD_JUNK_RE.sub("", name)[: text_hygiene.ECHO_MAX]
    return name or "an argument"


def _first_errors(errors):
    if isinstance(errors, (list, tuple)):
        return errors[:3]
    if isinstance(errors, (str, bytes, dict)) or errors is None:
        return ()
    try:
        return list(itertools.islice(iter(errors), 3))
    except Exception:  # noqa: BLE001 - an odd errors object: no field detail
        return ()


def _cut_detail(detail):
    return detail if len(detail) <= DETAIL_MAX else detail[: DETAIL_MAX - 3] + "..."


def validation_detail(errors) -> str:
    """The bad-input detail for pydantic validation errors (a list of dicts from ValidationError.errors()): for at
    most the first 3, "<field> <problem>" joined with "; ". The field is the error's loc joined with "." and
    kept to [A-Za-z0-9_.[]] and 64 characters ("an argument" when empty); the problem comes from the error's type
    (_PROBLEM_WORDS). Never reads "input" or "ctx". No usable error -> GENERIC_DETAIL. Longer than 200 characters ->
    cut to 197 and "...". Any input is accepted."""
    parts = []
    for err in _first_errors(errors):
        if not isinstance(err, dict):
            continue
        try:
            kind = err.get("type")
            problem = _PROBLEM_WORDS.get(kind, _OTHER_PROBLEM) if isinstance(kind, str) else _OTHER_PROBLEM
            parts.append(f"{_field(err.get('loc'))} {problem}")
        except Exception:  # noqa: BLE001 - an odd mapping or loc: skip this error
            continue
    if not parts:
        return GENERIC_DETAIL
    return _cut_detail("; ".join(parts))


_SPACE_RUN_RE = re.compile(r"\s+")


def _clean_detail(detail):
    """A detail made safe for the client text: a str of printable ASCII, single spaces, at most 200 characters;
    GENERIC_DETAIL when nothing is left."""
    if not isinstance(detail, str):
        return GENERIC_DETAIL
    detail = "".join(ch for ch in detail if " " <= ch <= "~")
    detail = _SPACE_RUN_RE.sub(" ", detail).strip()
    return _cut_detail(detail) if detail else GENERIC_DETAIL


def client_text(group, *, ref=None, detail=None, today=None, key_mode=False) -> str:
    """The fixed client text for `group`: ASCII, at most 300 characters.

    BAD_INPUT takes `detail` (one of the *_DETAIL constants, validation_detail(), or the detail classify_text()
    returned; None -> GENERIC_DETAIL; made printable ASCII and cut to 200 characters). With DATE_DETAIL and
    `today` a "YYYY-MM-DD" str, the detail gains ", for example <today> (today)". INTERNAL needs `ref`, 8
    lowercase hex characters from new_ref(). With `key_mode` true (GARMIN_AUTH=key), LOGIN and NO_DATA give
    their key-mode texts (_KEY_MODE_TEXTS, same first words); the other groups do not change. After
    use_local_texts(True), LOGIN gives the local install's text of the mode; while use_start_text(True) holds,
    UNAVAILABLE gives _START_TEXT or _START_BLOCKED_TEXT. Raises ValueError for an unknown
    group or INTERNAL without a valid ref: both are programming errors."""
    if group == LOGIN and _LOCAL["on"]:
        return _LOCAL_LOGIN_TEXTS[bool(key_mode)]
    start = _START["text"]
    if group == UNAVAILABLE and start is not None:
        return start
    if key_mode and isinstance(group, str) and group in _KEY_MODE_TEXTS:
        return _KEY_MODE_TEXTS[group]
    if not isinstance(group, str) or group not in _CLIENT_TEXTS:
        raise ValueError(f"unknown error group: {_safe_str(group)[:40]!r}")
    if group == INTERNAL:
        if not (isinstance(ref, str) and _REF_RE.fullmatch(ref)):
            raise ValueError("client_text(INTERNAL) needs ref: 8 lowercase hex characters from new_ref()")
        return _CLIENT_TEXTS[INTERNAL].format(ref=ref)
    if group == BAD_INPUT:
        detail = GENERIC_DETAIL if detail is None else _clean_detail(detail)
        if detail == DATE_DETAIL and isinstance(today, str) and _TODAY_RE.fullmatch(today):
            detail = f"{DATE_DETAIL}, for example {today} (today)"
        return _CLIENT_TEXTS[BAD_INPUT].format(detail=detail)
    return _CLIENT_TEXTS[group]


def bad_input_text(detail: str) -> str:
    """The bad-input client text for a tool's own validation `detail` (fixed words, never the value)."""
    return client_text(BAD_INPUT, ref=None, detail=detail, today=None, key_mode=False)


def source_phrase(group, ref=None) -> str:
    """The phrase for a status report's sources[*].error. INTERNAL gives "internal error (ref
    <ref>)" with a valid ref and "internal error" without one; an unknown group gives "internal error" too.
    Never raises."""
    if isinstance(group, str):
        if group in _SOURCE_PHRASES:
            return _SOURCE_PHRASES[group]
        if group == INTERNAL and isinstance(ref, str) and _REF_RE.fullmatch(ref):
            return f"{_INTERNAL_PHRASE} (ref {ref})"
    return _INTERNAL_PHRASE


def new_ref() -> str:
    """A fresh ref for an internal error: 8 lowercase hex characters (secrets.token_hex(4))."""
    return secrets.token_hex(4)
