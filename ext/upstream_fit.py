"""Bounds on upstream's FIT reader, the one behind get_activity_fit_data (security review S3, 1.4.1).

Upstream's _parse_fit (garmin_mcp/activity_analysis.py) reads Garmin's activity download with zipfile.read,
gzip.decompress and fitparse.FitFile, with no cap on size, time or messages: a crafted 3 MB file of one-byte
records took 25 s and 950 MB, on the tool loop every upstream tool shares. This repository does not edit upstream,
so install() replaces module names that _parse_fit looks up at call time:

- _extract_fit_bytes: analyze_fit.fit_bytes, which reads at most analyze_fit.MAX_FIT_BYTES (8 MB) of the ZIP
  entry, the gzip stream or the raw file, whatever a header claims;
- fitparse: a stand-in whose FitFile keeps no message it has read (fitparse keeps every one in a list it never
  trims), and stops after MAX_MESSAGES messages or DEADLINE_S seconds, and once the file holds more than MAX_ROWS
  session, lap, event and record messages or more than MAX_RR_VALUES R-R values (security review X3: upstream
  keeps a dict for each such message and a tuple for each R-R value, so a file inside the message cap still took
  about 1 GB), or once laps x (records + R-R values) passes MAX_LAP_WORK (review 1.4.1 C10: after the read,
  upstream matches each lap without avg_power against every record with power and each lap against every R-R
  value; a 0.8 MB file of 10,000 laps and 100,000 records kept the tool loop busy 56 s), or once the time its
  records cover passes MAX_CURVE_S (upstream's power curve keeps a number for each of those seconds);

wraps _compute_hrv_metrics, so one file's laps hand it at most MAX_HRV_VALUES R-R values in all (laps that overlap
hand it the same values again and again);

and wraps _parse_fit itself (get_activity_fit_data calls it by its module name): with include_records,
the answer's `records` and `rr_intervals_seconds` keep at most MAX_ANSWER_ROWS entries each, evenly spaced over the
activity, and `records_sampled` / `rr_intervals_sampled` say so ({"every", "kept", "total"}); every other list of the
answer (`laps`, `shifts`, a multisport file's `sessions`, one a later upstream adds) keeps at most MAX_ANSWER_ROWS
the same way (`laps_sampled`, `sessions_sampled`, ...).

Each stop raises analyze_fit.FitUnreadable with a fixed text, never the file's bytes. Upstream's own `except`
around _parse_fit answers it as {"error": <that text>, ...}. check() fails the Dockerfile's patch() when an
upstream bump moves any of these names.

Upstream's tools run on mcp2_compat's tool loop, a thread of its own, not on the server's event loop: a long
parse holds up the next upstream tool call (they run one at a time by design), never the sign-in or /healthz.
"""

from __future__ import annotations

import ast
import datetime as dt
import importlib
import inspect
import threading
import time
from typing import Any, Optional, Tuple

import analyze_fit

# A 24-hour ride with a record each second is 86,400 records; with heart-rate variability logged, about as many
# hrv messages again. 300,000 leaves room for that and stops a file of tiny crafted records early.
MAX_MESSAGES = 300_000
# What upstream keeps in memory (security review X3): a dict of about 20 values for each session, lap, event and
# record message, and a tuple for each R-R value it accepts (0.2 to 3 s). The 24-hour ride above has 86,400
# records and, at 100 beats a minute, 144,000 R-R values; at these caps upstream's lists stay near 400 MB.
MAX_ROWS = 120_000
MAX_RR_VALUES = 300_000
# Upstream's per-lap loops after the read: about 56 ns a step, so 50,000,000 steps is about 3 s. A 24-hour run with
# a record a second, R-R values at 100 beats a minute and a lap each km is 200 x 230,400 = 46,000,000.
MAX_LAP_WORK = 50_000_000
# An R-R value whose record has no real date (a small number in place of the time) costs upstream about 5 times as
# much per lap: it reads the time as text again in each step. It counts as this many values in MAX_LAP_WORK.
UNDATED_RR_WEIGHT = 6
# Upstream's power curve makes one number per second between the first and the last record, at most _GAP_CAP_S for a
# gap, about 50 bytes each: 1,000,000 is about 50 MB and half a second. That is 11 days without a stop.
MAX_CURVE_S = 1_000_000
_GAP_CAP_S = 3_601
# What upstream's _compute_hrv_metrics may read for one file: every R-R value once for the file and once for its lap
# is 2 x MAX_RR_VALUES; the rest is room for laps that overlap a little.
MAX_HRV_VALUES = 3 * MAX_RR_VALUES
_ROW_MESSAGES = frozenset({"session", "lap", "event", "record"})
_RR_LOW, _RR_HIGH = 0.2, 3.0  # the R-R values upstream keeps, in seconds
# include_records: at most this many records and R-R intervals each in an answer (a 1-hour ride has 3,600 records,
# and each is about 350 characters of JSON).
MAX_ANSWER_ROWS = 1_000
# analyze_fit's own deadline: fitparse decodes about 12,000 messages a second.
DEADLINE_S = 20.0
_CLOCK_EVERY = 256
TOO_MANY = "the activity file has too many messages"
TOO_MANY_ROWS = "the activity file has too many records"
TOO_LARGE = "the activity file has too many laps for its records to be read in time"
TOO_LONG = "the activity file covers too much time to be read"
TOO_SLOW = "the activity file took too long to read"
_MODULE = "garmin_mcp.activity_analysis"
_ERROR = (
    "upstream_fit: garmin_mcp.activity_analysis._parse_fit no longer reads the file through the module names "
    "_extract_fit_bytes, fitparse.FitFile and _compute_hrv_metrics, or get_activity_fit_data no longer calls "
    "_parse_fit by its module name; update ext/upstream_fit.py for this upstream version"
)
# The note beside a cut list is "<its key>_sampled", but for this one.
_NOTE_KEYS = {"rr_intervals_seconds": "rr_intervals_sampled"}


class _BoundedFitparse:
    """Stands in for the fitparse module inside upstream's activity_analysis: FitFile is bounded, every other
    name is fitparse's own."""

    def __init__(self, fitparse: Any, max_messages: int, deadline_s: float) -> None:
        self._fitparse = fitparse
        self.FitFile = bounded_fitfile(fitparse, max_messages, deadline_s, MAX_ROWS, MAX_RR_VALUES, MAX_LAP_WORK)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fitparse, name)


def _rr_values(message: Any) -> int:
    """How many R-R values of an hrv message upstream keeps (its `time` field, one value or an array)."""
    try:
        value = message.get_value("time")
    except Exception:  # noqa: BLE001 - a message fitparse could not name: nothing kept
        return 0
    values = value if isinstance(value, (list, tuple)) else (value,)
    return sum(1 for v in values if isinstance(v, (int, float)) and _RR_LOW < v < _RR_HIGH)


def _record_time(message: Any) -> Tuple[Optional[dt.datetime], Optional[bool]]:
    """(the record's time as upstream reads it, whether it is a real date, None without a time). fitparse leaves a small number as it is,
    and upstream reads its digits as text: 20240101 is a day."""
    try:
        value = message.get_value("timestamp")
    except Exception:  # noqa: BLE001 - as in _rr_values
        return None, None
    if value is None or isinstance(value, dt.datetime):
        return value, None if value is None else True
    try:
        when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None, False
    return when.astimezone(dt.timezone.utc).replace(tzinfo=None) if when.tzinfo else when, False


def _has_power(message: Any) -> bool:
    try:
        return message.get_value("power") is not None
    except Exception:  # noqa: BLE001 - as in _rr_values
        return False


def bounded_fitfile(
    fitparse: Any,
    max_messages: int = MAX_MESSAGES,
    deadline_s: float = DEADLINE_S,
    max_rows: int = MAX_ROWS,
    max_rr_values: int = MAX_RR_VALUES,
    max_lap_work: int = MAX_LAP_WORK,
    max_curve_s: int = MAX_CURVE_S,
) -> Any:
    """A fitparse.FitFile subclass that keeps no message it has read and raises FitUnreadable past
    `max_messages` messages, `deadline_s` seconds after it was made, `max_rows` session, lap, event and record
    messages, `max_rr_values` R-R values, `max_lap_work` for laps x (records + R-R values), or, in a file with
    power, `max_curve_s` seconds between its records (a gap counts as at most _GAP_CAP_S, as in upstream)."""

    class BoundedFitFile(fitparse.FitFile):  # type: ignore[misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._bound_read = 0
            self._bound_rows = 0
            self._bound_rr = 0
            self._bound_laps = 0
            self._bound_records = 0
            self._bound_rr_work = 0
            self._bound_curve_s = 0.0
            self._bound_power = False
            self._bound_last: Optional[dt.datetime] = None
            self._bound_dated = True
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
            self._count(message)
            return message

        def _count(self, message: Any) -> None:
            if not hasattr(message, "def_mesg") or not hasattr(message, "fields"):
                return  # a definition message, or the end of the file
            name = getattr(message, "name", None)
            if name in _ROW_MESSAGES:
                self._bound_rows += 1
                if self._bound_rows > max_rows:
                    raise analyze_fit.FitUnreadable(TOO_MANY_ROWS)
                if name == "lap":
                    self._bound_laps += 1
                elif name == "record":
                    self._bound_records += 1
                    self._count_time(message)
            elif name == "hrv":
                values = _rr_values(message)
                self._bound_rr += values
                self._bound_rr_work += values if self._bound_dated else values * UNDATED_RR_WEIGHT
                if self._bound_rr > max_rr_values:
                    raise analyze_fit.FitUnreadable(TOO_MANY_ROWS)
            else:
                return
            if self._bound_laps * (self._bound_records + self._bound_rr_work) > max_lap_work:
                raise analyze_fit.FitUnreadable(TOO_LARGE)

        def _count_time(self, message: Any) -> None:
            when, dated = _record_time(message)
            if dated is not None:  # upstream gives the R-R values the time of the last record that has one
                self._bound_dated = dated
            if when is not None:
                if self._bound_last is not None:
                    gap = (when - self._bound_last).total_seconds()
                    self._bound_curve_s += min(max(gap, 0.0), _GAP_CAP_S)
                self._bound_last = when
            self._bound_power = self._bound_power or _has_power(message)
            if self._bound_power and self._bound_curve_s > max_curve_s:
                raise analyze_fit.FitUnreadable(TOO_LONG)

    return BoundedFitFile


def sample_answer(result: Any, max_rows: Optional[int] = None) -> Any:
    """Cut every list at the top of the answer (`records`, `rr_intervals_seconds`, `laps`, `shifts`, `sessions`, ...)
    to at most `max_rows` entries: every n-th entry, so the series still spans the whole activity, with {"every",
    "kept", "total"} under "<key>_sampled" (`rr_intervals_sampled` for the R-R values). Anything else passes
    unchanged; `analyzed_session_index` keeps counting in the file's own sessions."""
    if not isinstance(result, dict):
        return result
    max_rows = MAX_ANSWER_ROWS if max_rows is None else max_rows
    for key, rows in list(result.items()):
        if isinstance(rows, list) and len(rows) > max_rows:
            every = -(-len(rows) // max_rows)
            kept = rows[::every]
            result[key] = kept
            result[_NOTE_KEYS.get(key, f"{key}_sampled")] = {"every": every, "kept": len(kept), "total": len(rows)}
    return result


_hrv_read = threading.local()  # .values: the R-R values _compute_hrv_metrics was given for the file being read


def bounded_hrv(compute: Any) -> Any:
    """Upstream's _compute_hrv_metrics, which raises FitUnreadable once one file's calls were given more than
    MAX_HRV_VALUES values (idempotent, as bounded_parse, which starts the count for each file)."""
    if getattr(compute, "coach_bounded", False):
        return compute

    def _compute_hrv_metrics(rr_intervals_s: Any) -> Any:
        _hrv_read.values = getattr(_hrv_read, "values", 0) + len(rr_intervals_s)
        if _hrv_read.values > MAX_HRV_VALUES:
            raise analyze_fit.FitUnreadable(TOO_LARGE)
        return compute(rr_intervals_s)

    _compute_hrv_metrics.coach_bounded = True  # type: ignore[attr-defined]
    _compute_hrv_metrics.__wrapped__ = compute  # type: ignore[attr-defined]
    return _compute_hrv_metrics


def bounded_parse(parse: Any) -> Any:
    """Upstream's _parse_fit with sample_answer() on what it returns, with or without include_records (laps and
    shifts are in every answer; idempotent: a wrapped one is returned)."""
    if getattr(parse, "coach_bounded", False):
        return parse

    def _parse_fit(fit_bytes: Any, include_records: bool = False) -> Any:
        _hrv_read.values = 0
        return sample_answer(parse(fit_bytes, include_records=include_records))

    _parse_fit.coach_bounded = True  # type: ignore[attr-defined]
    _parse_fit.__wrapped__ = parse  # type: ignore[attr-defined]
    return _parse_fit


def _module() -> Optional[Any]:
    try:
        return importlib.import_module(_MODULE)
    except ImportError:
        return None


def check(module: Optional[Any] = None) -> None:
    """Raise RuntimeError unless upstream's _parse_fit still calls the module function _extract_fit_bytes and
    _compute_hrv_metrics and the module name fitparse's FitFile, the names install() replaces. Read from the source, so it holds after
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
    if not {"_extract_fit_bytes", "_compute_hrv_metrics", "fitparse.FitFile"} <= names or not all(
        callable(getattr(module, name, None)) for name in ("_extract_fit_bytes", "_compute_hrv_metrics")
    ):
        raise RuntimeError(_ERROR)
    tools = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "get_activity_fit_data"
    ]
    if len(tools) != 1 or not any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_parse_fit"
        for node in ast.walk(tools[0])
    ):
        raise RuntimeError(_ERROR)


def install(module: Optional[Any] = None) -> bool:
    """Bound upstream's FIT reader (idempotent). False when upstream has no activity_analysis."""
    module = module if module is not None else _module()
    if module is None:
        return False
    module._extract_fit_bytes = analyze_fit.fit_bytes
    parse = getattr(module, "_parse_fit", None)
    if callable(parse):
        module._parse_fit = bounded_parse(parse)
    compute = getattr(module, "_compute_hrv_metrics", None)
    if callable(compute):
        module._compute_hrv_metrics = bounded_hrv(compute)
    fitparse = getattr(module, "fitparse", None)
    if fitparse is not None and not isinstance(fitparse, _BoundedFitparse):
        module.fitparse = _BoundedFitparse(fitparse, MAX_MESSAGES, DEADLINE_S)
    return True
