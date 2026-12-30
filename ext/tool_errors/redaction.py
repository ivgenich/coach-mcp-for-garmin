"""The server log's form of a failure text: redact() and redact_internal(), and the exact secret values they always
hide (register_secret(), secret_scope(); read through registered_secrets() and has_secrets())."""

import contextlib
import re
import threading

import text_hygiene

from tool_errors.texts import _safe_str


# Log redaction, applied in this order. Notes on the patterns, each one tested:
# - pattern 2: the key may end a longer name (oauth_token, di_refresh_token, accessToken), a backslash may
#   escape the quotes, and the value runs to a space, a quote or & , ; < > (a password may hold "!" or "@");
# - pattern 3: an address starts where a run of address characters starts, so a long run with no "@" is read
#   once, not once per position (a per-position form took 32 s for 100,000 characters).
# The first row hides a Personal API key in Garmin's "Authorization: ApiKey <key>" header form, and row 3's
# names gain api_?key (GARMIN_PERSONAL_API_KEY=..., "apiKey": "...").
# Row 5 hides the value of an "Authorization: Basic <value>" header (also "Authorization=Basic%20<value>", the
# header's name after an underscore, HTTP_AUTHORIZATION, and a (name, value) pair); the
# next row's names also hold passwd, pwd and api-key ("x-api-key: ..."), for a secret in someone else's error text;
# the row before the emails hides the password of a "scheme://user:password@host" address.
# Two rows come first, for paths and URLs. A Garmin request path keeps its service only ("/usersummary-service/…"):
# the rest can hold the account's display name (garminconnect puts it in a dozen paths, percent-encoded, so never
# with a space, quote or bracket) and the dates asked for, and the tool's name in the same line says what failed.
# Any other URL or path loses its query string ("?…"). Both start only where a path starts (a slash after no path
# character), so a long path is read once, not once per slash.
_ELLIPSIS = text_hygiene.ELLIPSIS
_REDACT = (
    (
        re.compile(r"/([a-z][a-z0-9]*(?:-[a-z0-9]+)*-(?:service|gateway))(?=[/?])[^\s\"'<>()\[\]{},;]*"),
        r"/\1/" + _ELLIPSIS,
    ),
    (
        re.compile(r"(?<![\w.~%/:-])((?:https?://[\w.-]+(?::\d+)?)?/[\w.~%/-]*)\?[^\s\"'<>()\[\]{}]*"),
        r"\1?" + _ELLIPSIS,
    ),
    (re.compile(r"(?i)\bapikey\s+[^\s\"'&,;<>]+"), "ApiKey <redacted>"),
    (re.compile(r"(?i)\bbearer\s+[\w.~+/=-]+"), "Bearer <redacted>"),
    (
        re.compile(
            r"(?i)(?<![^\W_])(authorization(?:\\?[\"']?\s*[:=]|\\?[\"']\s*,)\s*(?:b?\\?[\"'])?basic)(?:\s+|%20)"
            r"[^\s\"'&,;<>]+"
        ),
        r"\1 <redacted>",
    ),
    (
        re.compile(
            r"(?i)(access_token|refresh_token|id_token|client_secret|password|passwd|pwd|secret|token|api[_-]?key)"
            r"(\\?[\"']?\s*[:=]\s*\\?[\"']?)([^\s\"'&,;<>]+)"
        ),
        r"\1\2<redacted>",
    ),
    (re.compile(r"(://[^\s\"'/:@<>]{0,128}:)[^\s\"'/@<>]+@"), r"\1<redacted>@"),
    (re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "<email>"),
    (re.compile(r"[A-Za-z0-9_\-.~+=]{40,}"), "<redacted>"),
    (re.compile(r"(?i)rate limit:"), "rate limit -"),
)
_SPACES_RE = re.compile(" {2,}")
# No secret the patterns know holds one of these (pattern 2's value stops at them). When redact() cuts its input,
# everything after the last of them goes: it may be the start of a secret the patterns no longer recognise.
_CUT_STOPS = (" ", '"', "'", "&", ",", ";", "<", ">")
# Exact secret values redact() always hides (register_secret()), longest first. A tuple swapped whole under a lock,
# so redact() reads it without one.
_SECRETS: tuple[str, ...] = ()
_SECRET_MIN = 8
_SECRETS_LOCK = threading.Lock()
_SCOPED: dict = {}  # value -> how many open secret_scope() blocks hold it (never a value registered for good)


def register_secret(value) -> None:
    """From now on redact() replaces every occurrence of `value` (an exact str) with "<redacted>", before its
    patterns run (launch registers the Personal API key, which no generic pattern may catch). A value
    that is not a str or is shorter than 8 characters is ignored (it would hide ordinary words). Never raises."""
    global _SECRETS
    if not isinstance(value, str) or len(value) < _SECRET_MIN:
        return
    with _SECRETS_LOCK:
        _SCOPED.pop(value, None)  # held by a secret_scope() block: registered for good from now on
        if value not in _SECRETS:
            _SECRETS = tuple(sorted(_SECRETS + (value,), key=len, reverse=True))


@contextlib.contextmanager
def secret_scope(*values):
    """Register `values` for redaction while the block runs, then forget them: the setup page's Garmin email,
    password and Personal API key, which must be hidden from any line written during a login and must not stay
    in memory afterwards. A value register_secret() already holds for good stays registered; a value two
    blocks hold is forgotten when the last one ends. Values that are not a str or are shorter than 8
    characters are ignored, as in register_secret() (an MFA code: nothing may log it at all). Never raises."""
    global _SECRETS
    mine = []
    with _SECRETS_LOCK:
        for value in values:
            if not isinstance(value, str) or len(value) < _SECRET_MIN or value in mine:
                continue
            if value in _SCOPED:
                _SCOPED[value] += 1
            elif value in _SECRETS:
                continue  # registered for good: not ours to remove
            else:
                _SCOPED[value] = 1
                _SECRETS = tuple(sorted(_SECRETS + (value,), key=len, reverse=True))
            mine.append(value)
    try:
        yield
    finally:
        with _SECRETS_LOCK:
            for value in mine:
                if value not in _SCOPED:
                    continue  # register_secret() took it over meanwhile
                _SCOPED[value] -= 1
                if _SCOPED[value] <= 0:
                    del _SCOPED[value]
                    _SECRETS = tuple(s for s in _SECRETS if s != value)


def registered_secrets() -> tuple[str, ...]:
    """The values redact() hides now (register_secret(), secret_scope()), longest first. Other modules and tests
    read them here, never as tool_errors._SECRETS: that name is rebound on every change."""
    return _SECRETS


def has_secrets() -> bool:
    """True when a value is registered (log_privacy's filter has nothing to hide without one)."""
    return bool(_SECRETS)


def _restore_secrets(saved) -> None:
    """Tests only: put back the values registered_secrets() gave before the test."""
    global _SECRETS
    with _SECRETS_LOCK:
        _SECRETS = tuple(saved)


def _redact_secrets(line: str) -> str:
    # The name says "redact": CodeQL's clear-text logging query reads a call named like "hide_secrets" as a
    # secret, and flagged every log line the redacted text reached (code-scanning alerts #53, #54).
    for value in _SECRETS:
        if value in line:
            line = line.replace(value, "<redacted>")
    return line


def redact(text, limit=2000) -> str:
    """One log line for an original failure text: str(text) cut to 4 x `limit` + 256 characters (the line is
    at most `limit` long, so a multi-megabyte argument costs no more than a short one), text_hygiene.
    strip_invisible() (controls, line breaks and bidi become spaces or vanish, so a zero-width character cannot
    split a token), runs of spaces collapsed, every registered secret (register_secret()) replaced with
    "<redacted>", the _REDACT patterns in order (a Garmin request path cut to its service, the query string of
    any other URL or path, "ApiKey <key>", bearer tokens, key=value secrets, email addresses, long tokens;
    "rate limit:" becomes "rate limit -"), runs of spaces collapsed again,
    trimmed, then cut to `limit` (2000 when it is not an int) with an ellipsis. When the input was cut, the text
    after the last space, quote or & , ; < > becomes the ellipsis (all of it when there is none), so no part of a
    secret the patterns no longer recognise reaches the line, even in a body with no spaces. A Garmin request
    path keeps its service ("/usersummary-service/…": the rest can hold the display name and dates), and any
    other URL or path its address without the query ("?…"). Linear time. Never raises."""
    limit = limit if text_hygiene.is_int(limit) else 2000
    line = _safe_str(text)
    bound = 4 * max(limit, 0) + 256
    clipped = len(line) > bound
    line = text_hygiene.strip_invisible(line[:bound] if clipped else line)
    line = _SPACES_RE.sub(" ", line)
    line = _redact_secrets(line)
    if clipped:
        stop = max(line.rfind(ch) for ch in _CUT_STOPS)
        line = line[: stop + 1] + text_hygiene.ELLIPSIS
    for rx, repl in _REDACT:
        line = rx.sub(repl, line)
    line = _SPACES_RE.sub(" ", line).strip(" ")
    return text_hygiene.cap(line, limit)


# A quoted literal in an exception text: Python's own messages quote the value they could not read
# ("could not convert string to float: '<Garmin text>'"). No length bound, and a backslash escape counts as part of
# the literal, so Python's repr of a value holding both quote kinds ('Tom\'s "easy" run') is one literal (security
# review X6). A ' after a letter or digit is an apostrophe and opens nothing (Can't read 'x'), but for a prefix (b'x');
# a ' before one closes nothing ('Tom's run'). A literal with no end was cut, by redact() or by Python itself (int()
# quotes at most 200 characters), and runs to the end of the text.
_OPEN_RE = re.compile(r"(?:(?<!\w)|(?<=\b[bBrRuUfF])|(?<=\b[bBrRfF][bBrRfF]))'|\"")
_REST_RE = {
    "'": re.compile(r"((?:[^'\\]|\\.|'(?=\w))*)'", re.DOTALL),
    '"': re.compile(r"((?:[^\"\\]|\\.)*)\"", re.DOTALL),
}
_FIELD_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
# A field-name-shaped literal is kept only where Python names a key, an attribute, a module or a type, never a
# value: a one-word value (a display name such as 'Dvorak') looks the same (X6). The text just before it:
_KEEP_BEFORE_RE = re.compile(
    r"(?:KeyError: |has no attribute |module |type object |argument of type |instances of |\) for [^:'\"]{1,8}: )$"
)
_HIDDEN = "'" + text_hygiene.ELLIPSIS + "'"
_KEEP_AFTER = " object"  # 'NoneType' object is not subscriptable / has no attribute ...
_AND = "' and "  # the second type of "instances of 'str' and 'NoneType'", when the first was kept
# Unquoted Garmin values a text may still hold: an id of 7 digits or more, a coordinate (4 or more decimals). An
# underscore (activity_123...) and a full stop at the end of a sentence do not make it another word.
_LONG_NUMBER_RE = re.compile(r"(?<![^\W_])(?<!\.)-?(?:\d{7,}(?:\.\d+)?|\d+\.\d{4,})(?![^\W_]|\.\d)")


def _hide_literals(line: str) -> str:
    """Every quoted literal as '…', but an empty one and a name Python quotes. Linear: a literal without its closing
    quote ends the scan."""
    out, at, kept_end = [], 0, -1
    while (opened := _OPEN_RE.search(line, at)) is not None:
        start = opened.start()
        out.append(line[at:start])
        rest = _REST_RE[opened.group()].match(line, opened.end())
        if rest is None:
            out.append(_HIDDEN)
            return "".join(out)
        inner, at = rest.group(1), rest.end()
        keep = not inner or (
            _FIELD_NAME_RE.fullmatch(inner) is not None
            and (
                _KEEP_BEFORE_RE.search(line, max(0, start - 24), start) is not None
                or line.startswith(_KEEP_AFTER, at)
                or (kept_end >= 0 and line[kept_end - 1 : start] == _AND)
            )
        )
        out.append(line[start:at] if keep else _HIDDEN)
        kept_end = at if keep and inner else -1
    out.append(line[at:])
    return "".join(out)


def redact_internal(text, limit=2000) -> str:
    """The line and the traceback of an internal error, where the text comes from an exception that may quote a
    Garmin value (security review S9, X6): redact() with room for 4 x `limit` (so a quoted literal is whole
    before the cut), then every non-empty quoted literal becomes '…' unless it is field-name shaped (a letter or
    _, then letters, digits or _, at most 64) where Python names a key, an attribute, a module or a type
    (KeyError: 'dailySleepDTO', 'NoneType' object has no attribute 'get'; a KeyError passed as the exception
    itself too). Then an unquoted number of 7 or more digits or with 4 or more decimals (an id, a coordinate)
    becomes …, and the line is cut to `limit`. A literal left open by a cut, redact()'s or Python's own, is hidden
    from its opening quote on. A one-word value (could not convert string to float: 'Dvorak') is hidden; a name
    in unquoted text is not. Never raises."""
    limit = limit if text_hygiene.is_int(limit) else 2000
    try:
        prefix = "KeyError: " if isinstance(text, KeyError) else ""
        line = _hide_literals(prefix + redact(text, 4 * max(limit, 0) + 256))
        line = _LONG_NUMBER_RE.sub(text_hygiene.ELLIPSIS, line)
        if len(line) - len(prefix) > limit:  # the second pass closes a '…' or a name the cut left open
            line = _hide_literals(text_hygiene.cap(line, max(limit + len(prefix) - 3, 1)))
        return text_hygiene.cap(line[len(prefix) :], limit)
    except Exception:  # noqa: BLE001 - never raises
        return ""
