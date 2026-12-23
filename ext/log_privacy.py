"""Log privacy for the app, the history worker and the enqueue job: install() once logging has its handlers.

- The Garmin client libraries' own records (loggers "garminconnect" and "garth", with their children) never
  reach the output as written: garminconnect logs a failed call as "API call failed for path
  '/usersummary-service/usersummary/daily/<display name>' (status=...)" with a traceback that quotes Garmin's
  answer (0.3.2: "API call failed for path '...': ... {<Garmin's answer>}"). Each such
  record of WARNING or above becomes one fixed line on the logger "garmin_ext.garmin_library" (its level, the
  library's logger name and the exception class name only); records below WARNING are dropped.
- LevelStreamHandler: one line per record, INFO and below on stdout and WARNING and above on stderr, so a log
  viewer that marks stderr as errors (Railway) shows only real warnings and errors that way.
- Every handler on the root logger gets a filter that replaces each value registered with
  tool_errors.register_secret() with "<redacted>" in the message and the traceback text, and writes a record's
  traceback itself (safe_traceback): the frames as Python prints them (file, line, function, the source line),
  and each exception of the chain as its class and tool_errors.redact_internal() of its text, so a Garmin path,
  query string or quoted Garmin value in an exception's text does not reach the log (security review S9).
- A record that cannot be read (its format does not fit its arguments, or an argument cannot be printed)
  becomes one fixed line: logging's own error report would print its message, arguments and traceback as given.

Standard library only (plus tool_errors from this folder); imports on Python 3.10. Idempotent; never raises.
"""

from __future__ import annotations

import logging
import sys
import traceback
from typing import TextIO

import tool_errors

LIBRARY_LOGGERS = ("garminconnect", "garth")
OUT_LOGGER = "garmin_ext.garmin_library"
# garminconnect 0.3.19 moved the Garmin class from garminconnect/__init__.py into the package garminconnect.api,
# whose modules log a failed call on "garminconnect.api._common": the fixed line keeps naming "garminconnect".
API_LOGGER_PREFIX = "garminconnect.api"
# A record whose format does not fit its arguments (or whose argument cannot be printed): nothing of it is
# written, because logging's own error report prints the message and the arguments unredacted.
UNREADABLE_LINE = "log privacy: one %s line of %s could not be read and was hidden (%s)"
UNWRITTEN_LINE = "log privacy: one log line could not be written (%s)"
HIDDEN_LINE = "garmin library: one %s line of %s was hidden (it may quote a Garmin path or answer)%s"


class LevelStreamHandler(logging.StreamHandler):  # type: ignore[type-arg]  # no [TextIO] before Python 3.11
    """One line per record: below WARNING on stdout, WARNING and above on stderr (split=False: all on stderr).

    The streams are looked up when a record is written (as logging.lastResort does), so a test's
    redirect_stdout/redirect_stderr sees the lines. Each line is flushed, so the two streams keep their order
    as closely as the reader allows. An MCP server on the stdio transport must pass split=False: there stdout
    carries the protocol.
    """

    def __init__(self, fmt: str, split: bool = True):
        logging.Handler.__init__(self)
        self.setFormatter(logging.Formatter(fmt))
        self.split = split

    @property
    def stream(self) -> TextIO:
        return sys.stderr

    def emit(self, record: logging.LogRecord) -> None:
        try:
            out = sys.stdout if self.split and record.levelno < logging.WARNING else sys.stderr
            out.write(self.format(record) + self.terminator)
            out.flush()
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001 - as logging.StreamHandler: report and go on
            self.handleError(record)

    def handleError(self, record: logging.LogRecord) -> None:
        """One fixed line: logging's own report prints the record's message and arguments as given."""
        try:
            sys.stderr.write(UNWRITTEN_LINE % (type(sys.exc_info()[1]).__name__,) + self.terminator)
            sys.stderr.flush()
        except Exception:  # noqa: BLE001 - logging must never fail the caller
            pass


def _exc_name(record: logging.LogRecord) -> str:
    exc = record.exc_info[1] if record.exc_info and len(record.exc_info) > 1 else None
    return f"; exception {type(exc).__name__}" if exc is not None else ""


class _LibraryHandler(logging.Handler):
    """The only handler of a library logger (which no longer propagates): one fixed line per record of WARNING
    and up, on OUT_LOGGER; nothing of the record's message, arguments or traceback."""

    coach_library_handler = True

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self._out = logging.getLogger(OUT_LOGGER)

    def handle(self, record: logging.LogRecord) -> bool:
        if record.levelno < self.level:
            return False
        try:
            name = record.name if isinstance(record.name, str) and record.name.isascii() else "a library"
            if name.startswith(API_LOGGER_PREFIX):
                name = "garminconnect"
            self._out.log(record.levelno, HIDDEN_LINE, record.levelname, name[:64], _exc_name(record))
        except Exception:  # noqa: BLE001 - logging must never fail the caller
            pass
        return True

    def emit(self, record: logging.LogRecord) -> None:  # handle() does the work
        pass


_CAUSE = "\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXT = "\nDuring handling of the above exception, another exception occurred:\n\n"
# Each exception's text in a traceback; the chain is cut after this many exceptions, as a loop guard.
_EXC_TEXT_LIMIT = 500
_CHAIN_LIMIT = 16


def _exc_line(exc: BaseException) -> str:
    kind = type(exc)
    name = (
        kind.__qualname__ if kind.__module__ in ("builtins", "__main__") else f"{kind.__module__}.{kind.__qualname__}"
    )
    text = tool_errors.redact_internal(exc, _EXC_TEXT_LIMIT)
    return f"{name}: {text}\n" if text else f"{name}\n"


def safe_traceback(exc: BaseException) -> str:
    """The traceback Python would print for `exc` and its chain (__cause__, else __context__ unless suppressed),
    oldest first, with each exception's own text through tool_errors.redact_internal(). Frames are kept: they
    hold this program's file names, line numbers, functions and source lines, never a value. Never raises."""
    chain: "list[BaseException]" = []
    seen: "set[int]" = set()
    current: "BaseException | None" = exc
    while current is not None and id(current) not in seen and len(chain) < _CHAIN_LIMIT:
        seen.add(id(current))
        chain.append(current)
        cause = current.__cause__
        current = cause if cause is not None else (None if current.__suppress_context__ else current.__context__)
    parts = []
    for i, item in enumerate(reversed(chain)):
        if i:
            older = chain[len(chain) - i]
            parts.append(_CAUSE if item.__cause__ is older else _CONTEXT)
        if item.__traceback__ is not None:
            parts.append("Traceback (most recent call last):\n")
            parts.extend(traceback.format_list(traceback.extract_tb(item.__traceback__)))
        parts.append(_exc_line(item))
    return "".join(parts).rstrip("\n")


def _hide(record: logging.LogRecord, exc: BaseException) -> None:
    """The record becomes one fixed line: its level, its logger's name and the failure's class name only."""
    name = record.name if isinstance(record.name, str) and record.name.isascii() else "a logger"
    record.msg, record.args = UNREADABLE_LINE, (record.levelname, name[:64], type(exc).__name__)
    record.exc_info = record.exc_text = record.stack_info = None


class SecretFilter(logging.Filter):
    """A handler filter: every registered secret (tool_errors.register_secret) becomes "<redacted>" in the
    record's message and traceback text before the handler formats it, and a record with an exception gets
    safe_traceback() as its traceback text. Never drops a record: one that cannot be read becomes one fixed
    line (UNREADABLE_LINE), with no message, argument or traceback of its own."""

    coach_secret_filter = True

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.exc_info and record.exc_info[1] is not None:
                record.exc_text = safe_traceback(record.exc_info[1])
            try:
                msg = record.getMessage()
            except Exception as exc:  # noqa: BLE001 - fail closed: the handler would print the arguments
                _hide(record, exc)
                return True
            if not tool_errors.has_secrets():
                return True
            hidden = tool_errors._redact_secrets(msg)
            if hidden != msg:
                record.msg, record.args = hidden, ()
            if record.exc_text:
                record.exc_text = tool_errors._redact_secrets(record.exc_text)
            if record.stack_info:
                record.stack_info = tool_errors._redact_secrets(record.stack_info)
        except Exception as exc:  # noqa: BLE001 - fail closed: nothing of an unreadable record is written
            _hide(record, exc)
        return True


_SECRET_FILTER = SecretFilter()


def quiet_libraries() -> None:
    """The library loggers stop propagating and get _LibraryHandler as their only handler (idempotent)."""
    for name in LIBRARY_LOGGERS:
        logger = logging.getLogger(name)
        logger.propagate = False
        if not any(getattr(h, "coach_library_handler", False) for h in logger.handlers):
            logger.handlers[:] = [_LibraryHandler()]


def guard_handler(handler: logging.Handler) -> logging.Handler:
    """SecretFilter on one handler (idempotent); returns the handler."""
    if not any(getattr(f, "coach_secret_filter", False) for f in handler.filters):
        handler.addFilter(_SECRET_FILTER)
    return handler


def guard_root_handlers() -> None:
    """SecretFilter on every handler the root logger has now (idempotent)."""
    for handler in logging.getLogger().handlers:
        guard_handler(handler)


def install() -> None:
    """Both of the above. Call it after the root logger has its handlers (basicConfig, launch's line handler)."""
    try:
        quiet_libraries()
        guard_root_handlers()
    except Exception:  # noqa: BLE001 - never stops a start
        pass
