"""The plan export's file: written with mode 600, read back from a file or stdin (plan_export.py's own part of the
format is its tables). Every text is fixed: never a value.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, Optional

FORMAT = "coach-mcp-plans"
MAX_FILE_BYTES = 200_000_000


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


def _read(path: str, stdin: Any) -> Any:
    try:
        if path == "-":
            text = stdin.read(MAX_FILE_BYTES + 1)
        else:
            with open(path, encoding="utf-8") as fh:
                text = fh.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise _FileProblem(type(exc).__name__) from None
    except UnicodeDecodeError:
        raise ImportRefused("plans file: not UTF-8 text") from None
    if len(text) > MAX_FILE_BYTES:
        raise ImportRefused("plans file: too large")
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
