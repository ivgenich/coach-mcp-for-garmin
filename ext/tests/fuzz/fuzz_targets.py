"""Fuzz targets: bytes from outside the server reach its parsers, and each target checks a property.

Each target is `check_<name>(data: bytes) -> None` and takes any bytes. It runs the code under test and asserts
what that code promises, not only that it did not crash: an AssertionError, or any exception the code does not
document, is a finding. No clock, no randomness, no file or network access: the same bytes give the same result.

    origin_header  auth_config.normal_origin: the Origin header that /mcp and the setup page check
    free_text      text_hygiene: names and notes typed in Garmin Connect
    tool_answer    text_hygiene.clean_tool_answer: an upstream tool's JSON answer
    log_redact     tool_errors.redact, redact_internal and log_privacy.SecretFilter: a failure text and a log record with a secret

Standard library only, and no atheris here: ext/tests/test_fuzz_targets.py runs every target on its seed corpus
(ext/tests/fixtures/fuzz/<name>/) and on fixed-seed random inputs in every test run, and fuzz_atheris.py runs
one under atheris (CI's fuzz job). The ext modules are imported by name, so ext/ must be on sys.path (the tests
run from ext/; fuzz_atheris.py adds it).
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import auth_config
import log_privacy
import text_hygiene as th
import tool_errors

# Characters text_hygiene drops wherever they stand (its module text): C0 and C1 controls and DEL (tab and the
# line breaks become a space), the line and paragraph separators, the bidi controls, zero-width space, word
# joiner, soft hyphen, BOM, surrogates and the noncharacters U+FFFE and U+FFFF. ZWJ, ZWNJ, VS15 and VS16 are
# not here: they stay where readable text needs them.
DROPPED = re.compile(
    "[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b\u200e\u200f\u2028\u2029\u202a-\u202e\u2060\u2066-\u2069"
    "\ufeff\ud800-\udfff\ufffe\uffff]"
)
# A markdown inline link or image opener: "[text](". clean_free_text leaves none.
LINK_OPENER = re.compile(r"\[[^\[\]]*\]\(")
# An autolink: "<", a scheme of 2 to 32 characters, ":" and no space before the ">" (CommonMark 6.5; a "<" too,
# for "<HR:<150>"). Only workout notation, a word and a training target, may keep that shape. Written apart from text_hygiene's patterns.
AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9+.\-]{1,31}):([^\s>]*)>")
NOTATION_WORD = re.compile(
    r"(?:max|lt)?(?:hr|hrr|hrmax|ftp|cp|css|rpe|pace|power|watts?|cadence|spm|rpm|swolf|sets?|reps?|rest|zone|z\d)"
    r"|tempo|easy|laps?|if|tss|np|lt[12]?|vo2(?:max)?|km|threshold|steady|interval|recovery|warm-?up|cool-?down"
)
# What such a value may be made of: a number or a zone in it, and "/" only before a unit. No "//", "@", "?" or "#".
NOTATION_VALUE = re.compile(r"[<>]?(?=[^/]*[0-9])[0-9a-z.,:;%()x*+\-_~=]{1,40}(?:/[0-9]{0,4}[a-z]{1,4})?")
# Schemes a phone or a computer opens, whatever the value: never notation.
OPENED = frozenset(
    "tel sms smsto mms mailto whatsapp facetime skype callto sip sips geo maps tg viber slack vscode intent market "
    "shortcuts file data javascript vbscript zoommtg spotify".split()
)
DEFAULT_PORTS = {"http": 80, "https": 443}
# JSON nesting well inside what json.loads and json.dumps take on Python 3.10 and 3.12.
DEEP = 400

# Made-up secrets for the log_redact target, never real ones. They hold no character of the texts redact()
# writes into a line ("<redacted>", "<email>", "ApiKey", "Bearer", "rate limit -", "/", "?", the ellipsis),
# so a secret in its output can only come from its input.
FUZZ_SECRETS = ("FUZZ_ONLY_7QX9W", "FUZZ_ONLY_LONG_QX7W9ZJU3VQX7W9ZJU3VQX7W9ZJU3V")
# Characters text_hygiene drops between two ASCII letters or digits. The log_redact target plants one inside
# a secret: redact() must still hide it ("a zero-width character cannot split a token"). "" plants it whole.
SPLITTERS = ("", "\u200b", "\u00ad", "\u2060", "\ufeff", "\u202e", "\u2066", "\x00", "\x1b", "\x7f", "\u200d")
# redact()'s limit, picked by the top 3 bits of the first byte. 0 and 1 are legal and give "" and the ellipsis.
LIMITS = (2000, 0, 1, 8, 40, 120, 300, 2000)


# --- origin_header ------------------------------------------------------------------------------------------


def _origin_of(raw: str) -> Tuple[str, str, int]:
    """(scheme, host, port) as urlsplit reads `raw`; an IP address host in its normal form."""
    parts = urlsplit(raw)
    host = parts.hostname or ""
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        pass
    return parts.scheme, host, parts.port or DEFAULT_PORTS.get(parts.scheme, 0)


def check_origin_header(data: bytes) -> None:
    """auth_config.normal_origin on the bytes read as an Origin header (latin-1, as owner_auth.OriginCheck reads
    it) and as a setting (UTF-8). It never raises. It gives None, or the same origin in its one spelling:
    scheme://host[:port], lowercase, no default port, no user info, path,
    query or fragment. That spelling gives itself back, and a value with a space or a control character is
    never accepted."""
    for raw in (data.decode("latin-1"), data.decode("utf-8", "surrogateescape")):
        got = auth_config.normal_origin(raw)
        if got is None:
            continue
        assert isinstance(got, str), type(got)
        assert len(raw) <= auth_config.MAX_REDIRECT_LEN, len(raw)
        assert not any(ch <= " " or ch == "\x7f" for ch in raw), ascii(raw)
        parts = urlsplit(got)
        assert parts.scheme in DEFAULT_PORTS and got.startswith(parts.scheme + "://"), ascii(got)
        assert "@" not in parts.netloc and not (parts.path or parts.query or parts.fragment), ascii(got)
        port = parts.port
        assert port is None or (0 < port <= 65535 and port != DEFAULT_PORTS[parts.scheme]), ascii(got)
        assert got == got.lower() and "%" not in got, ascii(got)
        assert _origin_of(got) == _origin_of(raw), (ascii(raw), ascii(got))
        assert auth_config.normal_origin(got) == got, ascii(got)


# --- free_text ------------------------------------------------------------------------------------------


def _is_notation(word: str, value: str) -> bool:
    """A training word with a target or nothing after it, or another word with a short target that is no bare number. A
    full-width character of the value reads as its plain one, as in clean_free_text."""
    value = unicodedata.normalize("NFKC", value)
    if NOTATION_WORD.fullmatch(word):
        return not value or NOTATION_VALUE.fullmatch(value) is not None
    clear = len(value) <= 16 and re.search(r"[0-9][a-z%/]|z[0-9]", value) is not None
    return clear and word.isalnum() and word not in OPENED and NOTATION_VALUE.fullmatch(value) is not None


def _autolinks(text: str) -> List[str]:
    """The autolinks a markdown client would make of `text`, workout notation left out."""
    return [m.group() for m in AUTOLINK.finditer(text) if not _is_notation(m.group(1).lower(), m.group(2).lower())]


def check_free_text(data: bytes) -> None:
    """text_hygiene's text functions on the bytes after the first, read as UTF-8 (a bad byte becomes a lone
    surrogate, which must be dropped too). The first byte is the cap (0 to 255). None raises; what they give
    holds no character of DROPPED; clean_text leaves no run of spaces and no space at either end; a capped
    value is at most the cap; clean_free_text leaves no link opener and no autolink; each one is idempotent."""
    cap = data[0] if data else th.NAME_MAX
    text = data[1:].decode("utf-8", "surrogateescape")
    clean = th.clean_text(text)
    capped = th.clean_text(text, cap)
    free = th.clean_free_text(text, cap)
    stripped = th.strip_invisible(text)
    linkless = th.neutralize_links(text)
    name = th.name_or_none(text)
    assert name is None or (isinstance(name, str) and 0 < len(name) <= th.NAME_MAX), ascii(name)
    for got in (clean, capped, free, stripped, linkless, name or ""):
        assert isinstance(got, str), type(got)
    for got in (clean, capped, free, stripped, name or ""):
        assert DROPPED.search(got) is None, ascii(got)
    for got in (clean, capped):
        assert "  " not in got and got == got.strip(" "), ascii(got)
    assert len(capped) <= cap and len(free) <= cap, (cap, ascii(capped), ascii(free))
    assert LINK_OPENER.search(free) is None, ascii(free)
    assert not _autolinks(free) and not _autolinks(linkless), (ascii(free), ascii(linkless))
    assert th.clean_text(clean) == clean, ascii(clean)
    assert th.clean_text(capped, cap) == capped, ascii(capped)
    assert th.clean_free_text(free, cap) == free, ascii(free)
    assert th.strip_invisible(stripped) == stripped, ascii(stripped)
    assert th.neutralize_links(linkless) == linkless, ascii(linkless)


# --- tool_answer ----------------------------------------------------------------------------------------


def _depth(tree: Any) -> int:
    """How many dicts and lists deep `tree` goes, counted without recursion."""
    deepest, stack = 0, [(tree, 1)]
    while stack:
        node, level = stack.pop()
        if isinstance(node, (dict, list)):
            deepest = max(deepest, level)
            stack.extend((child, level + 1) for child in (node.values() if isinstance(node, dict) else node))
    return deepest


def _dumped_key(key: str) -> str:
    """A key as a JSON dump and reload give it back. clean_tool_answer leaves keys alone, but the dump writes a
    lone surrogate as an escape, and the reload joins a high one with the low one right after it into one
    character. Text read from Garmin never holds such a pair (json.loads has joined it already); the fuzz input
    does, since its undecodable bytes are read as lone low surrogates (CI fuzz finding, rc-1.2.5)."""
    return json.loads(json.dumps(key))


def _same_tree(old: Any, new: Any, dumped: bool = True) -> None:
    """`new` is `old` with only its strings cleaned: the same types, keys in the same order (when `new` was dumped
    and read back, each as a JSON dump and reload give it back: _dumped_key), the same list lengths and other values; a string under a free-text
    key is clean_free_text() of the old one with that key's cap, any other string neutralize_markup() of its
    strip_invisible(), cut at VALUE_MAX when it holds a space (a list item counts under its list's key), and no cleaned string holds "](" (full-width
    too). Walked with a stack: a deep tree never hits the recursion limit."""
    stack: List[Tuple[Any, Any, Optional[str]]] = [(old, new, None)]
    while stack:
        a, b, key = stack.pop()
        assert type(a) is type(b), (type(a), type(b))
        if isinstance(a, dict):
            if dumped:  # keys joined into one keep the first place and the last value, as json.loads does
                a = {_dumped_key(k): v for k, v in a.items()}
            assert list(a) == list(b), "keys changed"
            stack.extend((a[k], b[k], k) for k in a)
        elif isinstance(a, list):
            assert len(a) == len(b), "list length changed"
            stack.extend((x, y, key) for x, y in zip(a, b))
        elif isinstance(a, str):
            if th.is_free_text_key(key):
                assert b == th.clean_free_text(a, th.free_text_cap(key)), (key, ascii(a), ascii(b))
            else:
                whole = th.neutralize_markup(th.strip_invisible(a))
                long = len(whole) > th.VALUE_MAX and " " in whole
                assert b == (th.cap(whole, th.VALUE_MAX) if long else whole), (key, ascii(a), ascii(b))
            if dumped:  # a cleaned string holds no inline-link opener: no markdown link or image is left
                assert "](" not in b.translate(th._FULLWIDTH), (key, ascii(b))
                assert not _autolinks(b), (key, ascii(b))
        else:
            assert a == b or (a != a and b != b), (a, b)  # NaN is not equal to itself


def check_tool_answer(data: bytes) -> None:
    """text_hygiene.clean_tool_answer on the bytes read as UTF-8. It never raises. Text that is not a JSON
    object or array comes back as the same object, and so does an answer with nothing to clean. A cleaned
    answer is ASCII JSON with the same tree and only its strings cleaned (_same_tree), on one line when the
    original had none, and cleaning it again gives the same object back."""
    text = data.decode("utf-8", "surrogateescape")
    out = th.clean_tool_answer(text)
    assert isinstance(out, str), type(out)
    body = text.lstrip(" \t\n\r")
    try:
        old = json.loads(text) if body[:1] in ("{", "[") else None
    except RecursionError:
        return  # nested past the parser's limit: clean_tool_answer gives up on it too, and it did not raise
    except ValueError:
        old = None
    if old is None:
        assert out is text, "text that is not a JSON object or array was changed"
        return
    if out is text:
        # Given back as it was: then nothing in it needed cleaning. Past DEEP levels the parser or the dump
        # may give up on a tree (and must not raise), so a deeper one is not held to that.
        if _depth(old) <= DEEP:
            _same_tree(old, old, dumped=False)
        return
    assert out.isascii(), "a cleaned answer is dumped with ensure_ascii"
    assert "\n" in text or "\n" not in out, "a one-line answer was dumped on several lines"
    _same_tree(old, json.loads(out))
    assert th.clean_tool_answer(out) is out, "cleaning a cleaned answer changed it"


# --- log_redact ---------------------------------------------------------------------------------------------


def check_log_redact(data: bytes) -> None:
    """tool_errors.redact and log_privacy.SecretFilter, with FUZZ_SECRETS registered for the call
    (secret_scope). The first 4 bytes say where to plant a secret in the text (the rest, read as UTF-8) and
    how: byte 0 picks the secret (bit 0), a SPLITTERS character to put inside it (bits 1-4) and the limit
    (bits 5-7, LIMITS); bytes 1-2 are the position in the text and byte 3 where the secret is split. The log
    record gets the text in two arguments, split inside the secret, so only the formatted message holds it.
    Neither raises; no registered secret is left in the line or in the record's message; the line is at
    most the limit, on one line, and holds no character of DROPPED. A second record holds the same arguments
    under a format that does not fit them: its message is log_privacy's fixed line."""
    head, body = data[:4].ljust(4, b"\0"), data[4:]
    secret = FUZZ_SECRETS[head[0] & 1]
    splitter = SPLITTERS[((head[0] >> 1) & 0xF) % len(SPLITTERS)]
    limit = LIMITS[head[0] >> 5]
    text = body.decode("utf-8", "surrogateescape")
    at = int.from_bytes(head[1:3], "big") % (len(text) + 1)
    cut = 1 + head[3] % (len(secret) - 1)
    before, after = text[:at] + secret[:cut], splitter + secret[cut:] + text[at:]
    with tool_errors.secret_scope(*FUZZ_SECRETS):
        line = tool_errors.redact(before + after, limit)
        internal = tool_errors.redact_internal(before + after, limit)
        record = logging.LogRecord("garmin_ext.fuzz", logging.ERROR, __file__, 1, "%s%s", (before, after), None)
        log_privacy.SecretFilter().filter(record)
        message = record.getMessage()
        # The same two arguments under a format that does not fit them: the record becomes one fixed line.
        bad = logging.LogRecord("garmin_ext.fuzz", logging.ERROR, __file__, 1, "%d", (before, after), None)
        log_privacy.SecretFilter().filter(bad)
        unreadable = bad.getMessage()
    assert isinstance(line, str) and len(line) <= limit, (limit, ascii(line))
    assert DROPPED.search(line) is None, ascii(line)
    assert isinstance(internal, str) and len(internal) <= limit and DROPPED.search(internal) is None, ascii(internal)
    for known in FUZZ_SECRETS:
        assert known not in line, ascii(line)
        assert known not in internal, ascii(internal)
        assert known not in message, ascii(message)
    assert unreadable == log_privacy.UNREADABLE_LINE % ("ERROR", "garmin_ext.fuzz", "TypeError"), ascii(unreadable)


TARGETS: Dict[str, Callable[[bytes], None]] = {
    "origin_header": check_origin_header,
    "free_text": check_free_text,
    "tool_answer": check_tool_answer,
    "log_redact": check_log_redact,
}
