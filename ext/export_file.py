"""The plan export's file: written with mode 600, read back from a file or stdin (plan_export.py's own part of the
format is its tables). Every text is fixed: never a value.

The packed form (1.4.5, --packed) is the same JSON for the way through `railway ssh`, where a terminal may cut a
line of several megabytes, add carriage returns or never pass the end of the input on:

    coach-mcp-packed 1 begin LINES SHA256     how many lines follow, and the SHA-256 of the gzip bytes they hold
    base64 of the gzip bytes                  76 characters a line
    coach-mcp-packed 1 end                    the reader stops here, without waiting for the end of the input

A copy with a line missing or changed is refused by the count or the checksum. _read takes both forms.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import re
import zlib
from typing import Any, Dict, List, Optional

FORMAT = "coach-mcp-plans"
MAX_FILE_BYTES = 200_000_000
PACKED = "coach-mcp-packed 1"
PACKED_END = PACKED + " end"
_BEGIN = re.compile(re.escape(PACKED) + r" begin ([0-9]{1,8}) ([0-9a-f]{64})", re.ASCII)
_LINE = 76
_DATA = re.compile(r"[A-Za-z0-9+/]{1,%d}={0,2}" % _LINE, re.ASCII)


class ImportRefused(ValueError):
    """The file or the database does not allow the import (a fixed text, never a value); nothing changed."""

    __module__ = "plan_export"  # log lines name it module.Class (log_privacy)


class _FileProblem(Exception):
    """The file could not be read or written (an OSError's class name only)."""

    __module__ = "plan_export"


def _write(path: str, text: str) -> None:
    """The file with mode 600 from its creation (a file already there is replaced and set to 600)."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), 0o600)
            fh.write(text)
    except OSError as exc:
        raise _FileProblem(type(exc).__name__) from None


def pack(text: str) -> str:
    """`text` in the packed form (module docstring), ending in a newline. The same text gives the same lines."""
    data = gzip.compress(text.encode("utf-8"), mtime=0)
    code = base64.b64encode(data).decode("ascii")
    lines = [code[i : i + _LINE] for i in range(0, len(code), _LINE)]
    head = f"{PACKED} begin {len(lines)} {hashlib.sha256(data).hexdigest()}"
    return "\n".join([head, *lines, PACKED_END]) + "\n"


def unpack(text: str) -> Optional[str]:
    """The text a packed copy in `text` holds, whatever lines stand around it; None when there is none.
    ImportRefused when it is not whole."""
    lines = [line.strip() for line in text.splitlines()]
    starts = [i for i, line in enumerate(lines) if _BEGIN.fullmatch(line)]
    if not starts:
        return None
    begin = _BEGIN.fullmatch(lines[starts[0]])
    assert begin is not None
    rest = lines[starts[0] + 1 :]
    if len(starts) > 1 or PACKED_END not in rest:
        raise ImportRefused("plans file: the packed copy has no end, or there are two")
    body: List[str] = [line for line in rest[: rest.index(PACKED_END)] if _DATA.fullmatch(line)]
    if len(body) != int(begin[1]):
        raise ImportRefused("plans file: the packed copy lost lines on the way")
    try:
        data = base64.b64decode("".join(body), validate=True)
    except ValueError:
        data = b""
    if hashlib.sha256(data).hexdigest() != begin[2]:
        raise ImportRefused("plans file: the packed copy changed on the way (checksum)")
    try:
        reader = zlib.decompressobj(wbits=31)
        out = reader.decompress(data, MAX_FILE_BYTES + 1)
        if len(out) > MAX_FILE_BYTES:
            raise ImportRefused("plans file: too large")
        return out.decode("utf-8")
    except (zlib.error, UnicodeDecodeError):
        raise ImportRefused("plans file: the packed copy is not readable") from None


def _lines(stream: Any) -> str:
    """The stream's text up to a packed copy's end line, else all of it (at most MAX_FILE_BYTES + 1 characters)."""
    parts, size = [], 0
    while size <= MAX_FILE_BYTES:
        line = stream.readline(MAX_FILE_BYTES + 1 - size)
        if not line:
            break
        parts.append(line)
        size += len(line)
        if line.strip() == PACKED_END:
            break
    return "".join(parts)


def _read(path: str, stdin: Any) -> Any:
    try:
        if path == "-":
            text = _lines(stdin)
        else:
            with open(path, encoding="utf-8") as fh:
                text = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise _FileProblem(type(exc).__name__) from None
    except UnicodeDecodeError:
        raise ImportRefused("plans file: not UTF-8 text") from None
    if len(text) > MAX_FILE_BYTES:
        raise ImportRefused("plans file: too large")
    unpacked = unpack(text)
    if unpacked is not None:
        text = unpacked
    try:
        return json.loads(text)
    except ValueError:
        pass
    # The export's one line among other lines (a terminal between the server and the file adds a count line).
    found = [doc for doc in (_json_line(line) for line in text.splitlines()) if doc is not None]
    if len(found) == 1:
        return found[0]
    raise ImportRefused("plans file: not JSON")


def _json_line(line: str) -> Optional[Dict[str, Any]]:
    """The export document a line holds (carriage returns ignored), else None."""
    line = line.strip("\r")
    if not line.startswith("{"):
        return None
    try:
        doc = json.loads(line)
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and doc.get("format") == FORMAT else None
