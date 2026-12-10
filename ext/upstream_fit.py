"""Bounds on upstream's FIT reader, the one behind get_activity_fit_data (security review S3, 1.4.1).

Upstream's _parse_fit (garmin_mcp/activity_analysis.py) reads Garmin's activity download with zipfile.read,
gzip.decompress and fitparse.FitFile, with no cap on size, time or messages: a crafted 3 MB file of one-byte
records took 25 s and 950 MB, on the tool loop every upstream tool shares. This repository does not edit upstream,
so install() replaces two module names that _parse_fit looks up at call time:

- _extract_fit_bytes: analyze_fit.fit_bytes, which reads at most analyze_fit.MAX_FIT_BYTES (8 MB) of the ZIP
  entry, the gzip stream or the raw file, whatever a header claims;
- fitparse: a stand-in whose FitFile keeps no message it has read (fitparse keeps every one in a list it never
  trims), and stops after MAX_MESSAGES messages or DEADLINE_S seconds.

Each stop raises analyze_fit.FitUnreadable with a fixed text, never the file's bytes. Upstream's own `except`
around _parse_fit answers it as {"error": <that text>, ...}. check() fails the Dockerfile's patch() when an
upstream bump moves either name.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import time
from typing import Any, Optional

import analyze_fit

# A 24-hour ride with a record each second is 86,400 records; with heart-rate variability logged, about as many
# hrv messages again. 300,000 leaves room for that and stops a file of tiny crafted records early.
MAX_MESSAGES = 300_000
# analyze_fit's own deadline: fitparse decodes about 12,000 messages a second.
DEADLINE_S = 20.0
_CLOCK_EVERY = 256
TOO_MANY = "the activity file has too many messages"
TOO_SLOW = "the activity file took too long to read"
_MODULE = "garmin_mcp.activity_analysis"
_ERROR = (
    "upstream_fit: garmin_mcp.activity_analysis._parse_fit no longer reads the file through the module names "
    "_extract_fit_bytes and fitparse.FitFile; update ext/upstream_fit.py for this upstream version"
)


class _BoundedFitparse:
    """Stands in for the fitparse module inside upstream's activity_analysis: FitFile is bounded, every other
    name is fitparse's own."""

    def __init__(self, fitparse: Any, max_messages: int, deadline_s: float) -> None:
        self._fitparse = fitparse
        self.FitFile = bounded_fitfile(fitparse, max_messages, deadline_s)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fitparse, name)


def bounded_fitfile(fitparse: Any, max_messages: int = MAX_MESSAGES, deadline_s: float = DEADLINE_S) -> Any:
    """A fitparse.FitFile subclass that keeps no message it has read and raises FitUnreadable past
    `max_messages` messages or `deadline_s` seconds after it was made."""

    class BoundedFitFile(fitparse.FitFile):  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._bound_read = 0
            self._bound_deadline = time.monotonic() + deadline_s
            super().__init__(*args, **kwargs)

        def _parse_message(self) -> Any:
            self._bound_read += 1
            if self._bound_read > max_messages:
                raise analyze_fit.FitUnreadable(TOO_MANY)
            if self._bound_read % _CLOCK_EVERY == 1 and time.monotonic() > self._bound_deadline:
                raise analyze_fit.FitUnreadable(TOO_SLOW)
            message = super()._parse_message()
            self._messages.clear()
            return message

    return BoundedFitFile


def _module() -> Optional[Any]:
    try:
        return importlib.import_module(_MODULE)
    except ImportError:
        return None


def check(module: Optional[Any] = None) -> None:
    """Raise RuntimeError unless upstream's _parse_fit still calls the module function _extract_fit_bytes and
    the module name fitparse's FitFile, the two names install() replaces. Read from the source, so it holds after
    install() too. Nothing to check when upstream has no activity_analysis."""
    module = module if module is not None else _module()
    if module is None:
        return
    try:
        tree = ast.parse(inspect.getsource(module))
    except (OSError, TypeError, SyntaxError) as exc:
        raise RuntimeError(_ERROR) from exc
    parsers = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_parse_fit"]
    if len(parsers) != 1:
        raise RuntimeError(_ERROR)
    names = set()
    for node in ast.walk(parsers[0]):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            names.add(node.func.id)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "fitparse"
        ):
            names.add("fitparse." + node.func.attr)
    if not {"_extract_fit_bytes", "fitparse.FitFile"} <= names or not callable(
        getattr(module, "_extract_fit_bytes", None)
    ):
        raise RuntimeError(_ERROR)


def install(module: Optional[Any] = None) -> bool:
    """Bound upstream's FIT reader (idempotent). False when upstream has no activity_analysis."""
    module = module if module is not None else _module()
    if module is None:
        return False
    module._extract_fit_bytes = analyze_fit.fit_bytes
    fitparse = getattr(module, "fitparse", None)
    if fitparse is not None and not isinstance(fitparse, _BoundedFitparse):
        module.fitparse = _BoundedFitparse(fitparse, MAX_MESSAGES, DEADLINE_S)
    return True
