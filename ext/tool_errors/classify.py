"""Sorting a failure into its group: KnownFailure, the ordered table, classify_text() for a failure text and
classify_exception() for an exception."""

import re
from typing import Any

import text_hygiene

from tool_errors.texts import (
    _clean_detail,
    _safe_str,
    _type_name,
    BAD_INPUT,
    BOTH_DATES_DETAIL,
    DATE_DETAIL,
    DETAIL_UNKNOWN_TOOL,
    ECHO_FAILURE_PREFIXES,
    FAILURE_RE,
    GARMIN_400_DETAIL,
    GENERIC_DETAIL,
    INTERNAL,
    LIMIT_DETAIL,
    LOGIN,
    NO_DATA,
    NUMBER_DETAIL,
    ORDER_DETAIL,
    PLAIN_FAILURE_PREFIXES,
    RANGE_DETAIL,
    RANGE_MAX_DETAIL,
    RANGE_VALUE_DETAIL,
    RATE_LIMITED,
    TEXT_FORMAT_DETAIL,
    UNAVAILABLE,
    UPSTREAM_HINTS,
    validation_detail,
)


_I = re.IGNORECASE


class KnownFailure(Exception):
    """Base of the failures whose text this repository wrote and the table can read (status_common's
    BadArgument, NoData and SystemicFailure subclass it). classify_exception() gives them the full table."""

    __module__ = "tool_errors"  # log lines name it module.Class (log_privacy): the same in every file of the package


# --- the table, top to bottom ----------------------------------------------------------------------------

_L1 = re.compile(
    r"garmin login|garmin-mcp-auth|garmin authentication failed|authentication failed"
    r"|authenticationerror|not authenticated|unauthori[sz]ed|refresh token|token exchange failed"
    r"|api error 401(?!\d)|\(401\)|mfa required",
    _I,
)

_TABLE = (
    (_L1, LOGIN, None),
    (
        re.compile(
            r"rate limit|toomanyrequests|too many requests|api error 429(?!\d)|\(429\)|returned 429(?!\d)"
            r"|429 in json",
            _I,
        ),
        RATE_LIMITED,
        None,
    ),
    (re.compile(r"api error 404(?!\d)|\(404\)", _I), NO_DATA, None),
    (re.compile(r"api error (?:403|5\d\d)(?!\d)|\((?:403|5\d\d)\)", _I), UNAVAILABLE, None),
    (re.compile(r"api error 400(?!\d)|\(400\)", _I), BAD_INPUT, GARMIN_400_DETAIL),
    (re.compile(r"\bunknown tool:", _I), BAD_INPUT, DETAIL_UNKNOWN_TOOL),
    (re.compile(r"date range too large \(\d+ days?\)\. maximum is (\d{1,4}) days", _I), BAD_INPUT, RANGE_MAX_DETAIL),
    (re.compile(r"cannot be more than one year before", _I), BAD_INPUT, RANGE_DETAIL),
    (re.compile(r"must be on or after start_date|start ?date cannot be after end ?date", _I), BAD_INPUT, ORDER_DETAIL),
    (
        re.compile(r"provide both start_date and end_date|must either provide all parameters or no parameters", _I),
        BAD_INPUT,
        BOTH_DATES_DETAIL,
    ),
    (
        re.compile(
            r"yyyy-mm-dd|invalid date format|invalid (?:start_?date|end_?date|cdate|date)\b"
            r"|day is out of range for month|month must be in 1\.\.12",
            _I,
        ),
        BAD_INPUT,
        DATE_DETAIL,
    ),
    (re.compile(r"text_format must be", _I), BAD_INPUT, TEXT_FORMAT_DETAIL),
    (re.compile(r"limit cannot exceed (\d{1,6})", _I), BAD_INPUT, LIMIT_DETAIL),
    (
        re.compile(
            r"invalid literal for int\(\)|must be an integer|must be a positive integer|must be a number"
            r"|must be a whole number, got: ",
            _I,
        ),  # garminconnect 0.3.18+: an id such as 1.9
        BAD_INPUT,
        NUMBER_DETAIL,
    ),
    (
        re.compile(r"must be positive|must be non-negative|must be between|must be one of|must be an int in", _I),
        BAD_INPUT,
        RANGE_VALUE_DETAIL,
    ),
    (re.compile(r"\binvalid input\b", _I), BAD_INPUT, GENERIC_DETAIL),
    (
        re.compile(
            r"no data received from server|not found or missing geopoints|fewer than two points with elevation"
            r"|empty fit download|no data from garmin|\bno data:",
            _I,
        ),
        NO_DATA,
        None,
    ),
    (
        re.compile(
            r"connection error|did not return within|did not answer|timed out|timeout|max retries exceeded"
            r"|failed to establish a new connection|name resolution|nodename nor servname"
            r"|name or service not known|connection refused|connection reset|connection aborted"
            r"|remote end closed|network is unreachable|service unavailable|bad gateway|gateway time-?out"
            r"|garmin connect server error"  # upstream's proxy for a 5xx (#456), when no status follows
            # The same failures as the raw client raises them, with no "Connection error:" in front (the
            # plan's writes and the course read use it): a broken or cut answer, a TLS failure, and a
            # 200 whose body is no JSON (requests' JSONDecodeError; json's own is this server's bug and
            # never reaches the table).
            r"|connection broken|chunkedencodingerror|incompleteread|incomplete read|contentdecodingerror"
            r"|protocolerror|sslerror|certificate verify failed|\bssl: |jsondecodeerror"
            r"|expecting value: line \d+ column \d+",
            _I,
        ),
        UNAVAILABLE,
        None,
    ),
)

# Texts this repository or upstream writes for a bad argument, recognised by how they start (re.match on the
# lstripped text), before row L1. The last two rows read this module's own bad-input text back,
# so a client text classifies to its own group and detail.
_ANCHORED = (
    (re.compile(r"(?:error: )?date must be", _I), DATE_DETAIL),
    (re.compile(r"invalid date format:", _I), DATE_DETAIL),
    (re.compile(r"date range too large \(\d+ days?\)\. maximum is (\d{1,4}) days", _I), RANGE_MAX_DETAIL),
    (re.compile(r"date range too large", _I), RANGE_DETAIL),
    (re.compile(r"(?:error: )?text_format must be", _I), TEXT_FORMAT_DETAIL),
    (re.compile(r"(?:error: )?end_date must be on or after start_date", _I), ORDER_DETAIL),
    (re.compile(r"(?:error: )?provide both start_date and end_date", _I), BOTH_DATES_DETAIL),
    (
        re.compile(r"(?:error: )?invalid input: ([ -~]{1,200}?)\. fix the arguments and call the tool again\.", _I),
        None,
    ),  # the detail is the captured text
    (re.compile(r"(?:error: )?invalid input:", _I), GENERIC_DETAIL),
)

_HINTS_RE = re.compile("|".join(re.escape(h) for h in UPSTREAM_HINTS), _I)
# Caller values echoed in error texts. A quoted value (a Python repr) after one of these lead-ins becomes '?':
# ", got 'x'" (status_common, weekly_status, daily_status), int() and date parsing messages, and upstream's
# "Invalid <field> 'x'" forms. After ", got: " (garminconnect) and "Unknown tool: " (the SDK) the value is not
# quoted and may hold line breaks, so the rest of the text becomes "?" (every such text puts its own words before
# the echo, and each link of an exception chain is prepared on its own). Only the copy the table reads changes.
_QUOTED_ECHO_RE = re.compile(
    r"(, got |invalid literal for int\(\) with base \d+: |isoformat string: |time data "
    r"|could not convert string to float: |\binvalid [a-z_]+ )"
    r"(?:'(?:[^'\\]|\\.?)*(?:'|\Z)|\"(?:[^\"\\]|\\.?)*(?:\"|\Z))",
    _I,
)
_TAIL_ECHO_RE = re.compile(r"(, got: |\bunknown tool: ).*", _I | re.S)
_UNKNOWN_TOOL_START_RE = re.compile(r"unknown tool:", _I)
# The FIT tools' first step is int(activity_id): a numeric id comes back as digits, which pick no group, and any
# other id fails there, with int()'s own words at the end of the text. Such a text is bad input, whatever the
# caller's id before the colon says.
_INT_FAILURE_WORDS = ("invalid literal for int() with base ", "for integer string conversion")

_TEXT_MAX = 4000  # classify_text() reads at most this much
_LINK_TEXT_MAX = 2000  # each exception message in a chain text is cut to this
_CHAIN_MAX = 6
# garmin_personal_api is Garmin's official Personal API client (key mode): an exception of it that slips
# past key_mode's mapping is still read by the table.
_GARMIN_MODULES = (
    "garminconnect",
    "garth",
    "requests",
    "urllib3",
    "httpx",
    "httpcore",
    "curl_cffi",
    "garmin_personal_api",
)


def _attr(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception:  # noqa: BLE001 - an odd object's attribute: a failure text must not fail
        return default


def mask_echoes(text):
    """`text` with the caller's values it quotes blanked ("got '?'", "unknown tool: ?"): a bad-input log line
    (review 1.4.1 E4: arguments are never logged)."""
    text = _QUOTED_ECHO_RE.sub(r"\1'?'", text)
    return _TAIL_ECHO_RE.sub(r"\1?", text)


def _prepare(text):
    """The copy of `text` the table reads: upstream's network hint removed, caller echoes blanked."""
    return mask_echoes(_HINTS_RE.sub("", text))


def _with_number(detail, m):
    if "{n}" not in detail:
        return detail
    try:
        return detail.format(n=str(int(m.group(1))))  # int() also reads non-ASCII digits; str() writes ASCII
    except (ValueError, TypeError, IndexError):
        return detail.split(":")[0]  # "the date range is too long", "limit is too large"


def _anchored(prepared):
    head = prepared.lstrip()
    for rx, detail in _ANCHORED:
        m = rx.match(head)
        if m:
            if detail is None:
                return BAD_INPUT, _clean_detail(m.group(1))
            return BAD_INPUT, _with_number(detail, m)
    return None


# The status the library puts in front of Garmin's own words: garminconnect's Client writes "API Error NNN"
# (then " - " and a message from the answer's body), its wrappers "<label> client error (NNN): ...", and its
# profile loads "... (HTTP NNN)" and "...: HTTP NNN". Upstream's _GarminProxy (#456) puts "Garmin rejected the
# request (HTTP NNN)" in front of a 4xx other than 401 and 429, with the library's own status. The first one in a
# text is the library's (or upstream's copy of it); a number further on may be Garmin's.
# This repository's own texts with a status in them (key mode's "... (HTTP 403 for this activity)") are not
# among these: their words are ours and pick the group as before.
_STATUS_TEXT_RE = re.compile(
    r"\bapi error (\d{3})(?!\d)|\bclient error \((\d{3})\)"
    r"|\b(?:token rejected|rate limited) \(http (\d{3})\)"
    r"|\bgarmin rejected the request \(http (\d{3})\)"
    r"|\bfailed to retrieve [a-z ]{1,40}: http (\d{3})(?!\d)",
    _I,
)


def _status_group(status):
    """(group, detail) for an HTTP status of a failed Garmin request, or None for a status that is no failure
    (below 400) or no status. 427 is the non-standard status Garmin's sign-in also uses for "too many"."""
    if not text_hygiene.is_int(status) or not 400 <= status <= 599:
        return None
    if status == 400:
        return BAD_INPUT, GARMIN_400_DETAIL
    if status == 401:
        return LOGIN, None
    if status == 404:
        return NO_DATA, None
    if status in (427, 429):
        return RATE_LIMITED, None
    if status == 403 or status >= 500:
        return UNAVAILABLE, None
    return INTERNAL, None


def _text_status(prepared):
    m = _STATUS_TEXT_RE.search(prepared)
    return int(next(g for g in m.groups() if g)) if m else None


def _response_status(chain: Any) -> Any:
    """The HTTP status of the answer an exception of the chain carries (requests' and garminconnect's
    `response.status_code`, or a `status_code` of its own), outermost first; None when none does."""
    for link in chain:
        for holder in (_attr(link, "response"), link):
            status = _attr(holder, "status_code") if holder is not None else None
            if text_hygiene.is_int(status) and 100 <= status <= 599:
                return status
    return None


def _table(prepared):
    by_status = _status_group(_text_status(prepared))
    if by_status is not None:
        return by_status
    for rx, group, detail in _TABLE:
        m = rx.search(prepared)
        if m:
            return group, (_with_number(detail, m) if detail is not None else None)
    return INTERNAL, None


def is_failure_text(text) -> bool:
    """True for an answer text that reports a failure: it starts "Error: " or "Error <words>: " (FAILURE_RE, on
    the first 210 characters after leading space), or with one of PLAIN_FAILURE_PREFIXES (upstream answers
    those without "Error") or ECHO_FAILURE_PREFIXES. False for a non-str, empty text, JSON, "No ... found" and
    "Errors: none"."""
    if not isinstance(text, str):
        return False
    head = text.lstrip()
    return (
        FAILURE_RE.match(head[:210]) is not None
        or head.startswith(PLAIN_FAILURE_PREFIXES)
        or head.startswith(ECHO_FAILURE_PREFIXES)
    )


def _int_echo_failure(text):
    """True for a FIT tool's text whose caller id failed int() (read in full: the words come last)."""
    return text.lstrip().startswith(ECHO_FAILURE_PREFIXES) and any(word in text for word in _INT_FAILURE_WORDS)


_LONG_ID_RE = re.compile(r"[0-9]{100}")  # no Garmin id is near this long (they have about 11 digits)


def _long_id_echo(text):
    """True for a FIT tool's text whose caller id starts with 100 or more digits. int() accepts such an id (up to
    4,300 digits, and any length before Python 3.10.7), so the id reaches Garmin and Garmin's words land after it:
    past classify_text()'s window, where no group could be read."""
    head = text.lstrip()
    return any(
        head.startswith(prefix) and _LONG_ID_RE.match(head, len(prefix)) is not None for prefix in ECHO_FAILURE_PREFIXES
    )


def classify_text(text) -> tuple:
    """(group, detail or None) for a failure text. The detail is set for bad_input only. A FIT tool's text whose
    caller id failed int(), or is a number of 100 or more digits, is (BAD_INPUT, NUMBER_DETAIL) whatever the id
    and the words after it say. Otherwise reads the first 4,000
    characters, removes UPSTREAM_HINTS, blanks caller echoes, tries the anchored bad-input rows, then the
    table top to bottom; no match -> (INTERNAL, None). A non-str -> (INTERNAL, None)."""
    if not isinstance(text, str):
        return INTERNAL, None
    if _int_echo_failure(text) or _long_id_echo(text):
        return BAD_INPUT, NUMBER_DETAIL
    prepared = _prepare(text[:_TEXT_MAX])
    return _anchored(prepared) or _table(prepared)


# --- exceptions --------------------------------------------------------------------------------------


def _chain(exc: Any) -> list[BaseException]:
    """exc, then each __cause__ (else __context__ when not suppressed); at most 6 links, stops on a repeat."""
    chain: list[BaseException] = []
    seen = set()
    link = exc
    while isinstance(link, BaseException) and id(link) not in seen and len(chain) < _CHAIN_MAX:
        seen.add(id(link))
        chain.append(link)
        nxt = _attr(link, "__cause__")
        if nxt is None and not _attr(link, "__suppress_context__", False):
            nxt = _attr(link, "__context__")
        link = nxt
    return chain


def _mro(exc):
    mro = _attr(type(exc), "__mro__", ())
    return mro if isinstance(mro, tuple) else ()


def _named(exc: Any, name: str) -> bool:
    return any(_attr(cls, "__name__") == name for cls in _mro(exc))


def _is_wrapper(exc):
    """A ToolError (any class of that name in the MRO, so the SDK's UnexpectedToolError too) raised from another
    exception: the adapter's ToolError(str(exc)) and the SDK's "Error executing tool ..." wrappers."""
    return _named(exc, "ToolError") and _attr(exc, "__cause__") is not None


def _eligible(exc):
    """True when the table may read the failure: a KnownFailure, an OSError (ConnectionError, the builtin
    TimeoutError), any class named TimeoutError, a class from garminconnect, garth, requests, urllib3, httpx,
    httpcore or curl_cffi, or a ToolError with no cause."""
    if isinstance(exc, (KnownFailure, OSError)):
        return True
    for cls in _mro(exc):
        if _attr(cls, "__name__") == "TimeoutError":
            return True
        module = _attr(cls, "__module__")
        if isinstance(module, str) and module.startswith(_GARMIN_MODULES):
            return True
    return _named(exc, "ToolError") and _attr(exc, "__cause__") is None


def _validation_errors(exc):
    errors = _attr(exc, "errors")
    try:
        return errors(include_url=False, include_input=False)
    except TypeError:
        try:
            return errors()
        except Exception:  # noqa: BLE001 - an odd errors() method: no field detail
            return []
    except Exception:  # noqa: BLE001 - an odd errors() method: no field detail
        return []


def _message(exc):
    return _safe_str(exc)[:_LINK_TEXT_MAX]


def classify_exception(exc) -> tuple:
    """(group, detail or None, root, chain text) for an exception that reached the tool-call override.

    The chain is `exc`, then each __cause__, else __context__ when it is not suppressed (at most 6 links,
    stopping on a repeat); `root` is its last link; the chain text joins "<Type>: <message>" of every link with
    " <- " (each message cut to 2,000 characters). In order:
    1. a link that is a pydantic ValidationError (duck-typed) -> (BAD_INPUT, validation_detail(its errors)), and
       the chain text is "ValidationError: <that detail>": pydantic's message holds the rejected values, which are
       the caller's data and never go to the log;
    2. `root` is a ToolError with no cause and no unsuppressed context whose text starts "Unknown tool:" ->
       (BAD_INPUT, DETAIL_UNKNOWN_TOOL);
    3. the origin (the first link that is not a ToolError wrapper with a cause) is table-eligible and its message
       starts like a bad-argument text (the anchored rows) -> that bad_input detail;
    4. the origin is table-eligible and the failure has an HTTP status (an exception's response.status_code,
       else the first status the library wrote into the chain text) -> the status's group, whatever the words
       of Garmin's answer;
    5. row L1 matches the chain text -> LOGIN, whatever the types;
    6. the origin is table-eligible (_eligible) -> the table over the chain text; otherwise INTERNAL.
    Echoes and UPSTREAM_HINTS are removed from the copy the rows read, link by link; the returned chain text is
    the original. Anything that is not an exception -> (INTERNAL, None, exc, "<Type>: <text>")."""
    chain = _chain(exc)
    if not chain:
        return INTERNAL, None, exc, f"{_type_name(exc)}: {_safe_str(exc)[:_LINK_TEXT_MAX]}"
    root = chain[-1]
    messages = [_message(link) for link in chain]
    names = [_type_name(link) for link in chain]
    text = " <- ".join(f"{name}: {msg}" for name, msg in zip(names, messages))

    for link in chain:
        if _type_name(link) == "ValidationError" and callable(_attr(link, "errors")):
            detail = validation_detail(_validation_errors(link))
            return BAD_INPUT, detail, root, f"ValidationError: {detail}"

    if (
        _named(root, "ToolError")
        and _attr(root, "__cause__") is None
        and (_attr(root, "__suppress_context__", False) or _attr(root, "__context__") is None)
        and _UNKNOWN_TOOL_START_RE.match(messages[-1].lstrip())
    ):
        return BAD_INPUT, DETAIL_UNKNOWN_TOOL, root, text

    origin_index = next((i for i, link in enumerate(chain) if not _is_wrapper(link)), len(chain) - 1)
    origin = chain[origin_index]
    prepared = [_prepare(msg) for msg in messages]
    eligible = _eligible(origin)
    if eligible:
        hit = _anchored(prepared[origin_index])
        if hit:
            return hit[0], hit[1], root, text
    matching = " <- ".join(f"{name}: {msg}" for name, msg in zip(names, prepared))
    if eligible:
        status = _response_status(chain)
        by_status = _status_group(status if status is not None else _text_status(matching))
        if by_status is not None:
            return by_status[0], by_status[1], root, text
    if _L1.search(matching):
        return LOGIN, None, root, text
    if eligible:
        group, detail = _table(matching)
        return group, detail, root, text
    return INTERNAL, None, root, text
