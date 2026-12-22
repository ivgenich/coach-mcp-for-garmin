"""Tests for launch.py: the one-line log records and uvicorn's log split (launch_logging.py, re-exported by
launch.py).

    cd ext && python -m unittest discover -s tests -t tests -p test_launch_logging.py

Shared helpers: test_launch_support.py.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.metadata
import importlib.util
import io
import logging
import os
import secrets
import types
import unittest
from unittest import mock

import tool_errors
import feature_config

from test_launch_support import fake_db_url, fake_modules, keep_uvicorn_log_config, load_launch, RealServerCase, Stubs


class OneLineLogRecords(unittest.TestCase):
    """Live test R1 (17 Nov 2026): on Railway the SDK's rich handler wrapped
    each record at 80 columns, so live-check.py found no sign-in line. Every
    record must stay one line, also after the SDK's own logging setup."""

    def setUp(self):
        self.launch = load_launch(self, Stubs().modules)
        root = logging.getLogger()
        saved = (list(root.handlers), root.level)

        def restore():
            root.handlers[:] = saved[0]
            root.setLevel(saved[1])

        self.addCleanup(restore)
        root.handlers[:] = []

    def emit(self, setup_twice=False):
        err = io.StringIO()
        long_host = "example-mcp-production-" + "x" * 40 + ".up.railway.app"
        with contextlib.redirect_stderr(err), mock.patch.dict(os.environ, {"COLUMNS": "80"}):
            self.launch._configure_logging()
            if setup_twice:
                self.launch._configure_logging()
            try:  # what MCPServer() does when upstream's main() builds it
                from mcp.server.mcpserver.utilities.logging import configure_logging
            except ImportError:
                pass
            else:
                configure_logging("INFO")
            logging.getLogger("garmin_ext.auth").info("sign-in: on, issuer https://%s, static bearer on", long_host)
        return err.getvalue().splitlines(), long_host

    def test_a_long_record_is_one_plain_line(self):
        lines, host = self.emit()
        self.assertEqual(lines, [f"INFO garmin_ext.auth: sign-in: on, issuer https://{host}, static bearer on"])
        self.assertEqual([type(h).__name__ for h in logging.getLogger().handlers], ["_LineHandler"])
        self.assertEqual(logging.getLogger().level, logging.INFO)

    def test_setting_up_twice_adds_no_second_handler(self):
        lines, _ = self.emit(setup_twice=True)
        self.assertEqual(len(lines), 1)

    def test_a_rich_handler_already_there_is_replaced(self):
        class RichHandler(logging.Handler):  # stands in for rich.logging.RichHandler
            def emit(self, record):
                raise AssertionError("the rich handler wrote a record")

        logging.getLogger().addHandler(RichHandler())
        lines, _ = self.emit()
        self.assertEqual(len(lines), 1)
        self.assertEqual([type(h).__name__ for h in logging.getLogger().handlers], ["_LineHandler"])

    def test_garminconnect_records_and_registered_secrets_never_reach_the_output(self):
        """garminconnect logs a failed call with the display name in the path and Garmin's
        answer, with a traceback; after _configure_logging() each such record is one fixed line, and a
        registered secret in any record reads <redacted>."""
        names = ("garminconnect", "garminconnect.client", "garth")
        saved = {n: (list(logging.getLogger(n).handlers), logging.getLogger(n).propagate) for n in names}

        def restore():
            for n, (handlers, propagate) in saved.items():
                logging.getLogger(n).handlers[:] = handlers
                logging.getLogger(n).propagate = propagate

        self.addCleanup(restore)
        secret = "canary-app-registered-secret"
        tool_errors.register_secret(secret)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.launch._configure_logging()
            path = "/usersummary-service/usersummary/daily/canary-display-name"
            try:
                raise ConnectionError('API Error 500 - {"note": "canary garmin body"}')
            except ConnectionError as exc:
                logging.getLogger("garminconnect").exception("API call failed for path '%s': %s", path, exc)
            logging.getLogger("garminconnect.client").warning("%s failed", path)
            logging.getLogger("garmin_ext.auth").warning("a line with %s", secret)
        out = err.getvalue()
        for leak in ("canary-display-name", "canary garmin body", "usersummary", "Traceback", secret):
            self.assertNotIn(leak, out)
        self.assertEqual(out.count("garmin library: one "), 2, out)
        self.assertIn("WARNING garmin_ext.auth: a line with <redacted>", out)

    def split_run(self, transport):
        """(stdout lines, stderr lines) of one INFO and one WARNING record with that transport."""
        secret = "canary-split-registered-secret"
        tool_errors.register_secret(secret)
        out, err = io.StringIO(), io.StringIO()
        env = {"GARMIN_MCP_TRANSPORT": transport} if transport else {}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, env):
            if not transport:
                os.environ.pop("GARMIN_MCP_TRANSPORT", None)
            self.launch._configure_logging()
            logging.getLogger("garmin_ext.auth").info("sign-in: on %s", secret)
            logging.getLogger("garmin_ext.auth").warning("rate limited")
        return out.getvalue().splitlines(), err.getvalue().splitlines()

    def test_on_the_network_info_goes_to_stdout_and_warnings_to_stderr(self):
        # Railway marks every stderr line as an error.
        out, err = self.split_run("streamable-http")
        self.assertEqual(out, ["INFO garmin_ext.auth: sign-in: on <redacted>"])
        self.assertEqual(err, ["WARNING garmin_ext.auth: rate limited"])

    def test_on_stdio_every_line_stays_on_stderr(self):
        # stdout carries the MCP protocol there.
        for transport in ("stdio", None):
            out, err = self.split_run(transport)
            self.assertEqual(out, [], transport)
            self.assertEqual(
                err,
                ["INFO garmin_ext.auth: sign-in: on <redacted>", "WARNING garmin_ext.auth: rate limited"],
                transport,
            )

    def test_a_role_run_sets_up_its_logging_first(self):
        order = []
        module = types.SimpleNamespace(
            configure_logging=lambda: order.append("logging"), main=lambda: order.append("main") or 0
        )
        fake_modules(self, worker=module)
        self.assertEqual(
            self.launch._run_role(
                feature_config.load({"HISTORY_SEARCH": "on", "ROLE": "worker", "DATABASE_URL": fake_db_url()})
            ),
            0,
        )
        self.assertEqual(order, ["logging", "main"])


class TracebackPrivacy(unittest.TestCase):
    """Security review S9: an internal error's line and traceback hold no Garmin path, query string or quoted
    Garmin value (the review's tb_leak.py cases), through the filter every root handler gets."""

    NAME = "Jane%20Doe-Runner"
    NOTE = "Morning run with a coach note from Garmin"

    def records(self, log, exc_info, logger=None):
        import log_privacy

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(log_privacy.SecretFilter())
        logger = logger or logging.getLogger("garmin_ext.test_s9")
        logger.addHandler(handler)
        self.addCleanup(setattr, logger, "propagate", logger.propagate)
        logger.propagate = False
        self.addCleanup(logger.removeHandler, handler)
        log(logger, exc_info)
        return stream.getvalue()

    def garmin_failure(self):
        class HTTPError(Exception):
            pass

        class GarminConnectConnectionError(Exception):
            pass

        url = f"https://connectapi.garmin.com/usersummary-service/usersummary/daily/{self.NAME}?calendarDate=2026-12-09"
        try:
            try:
                raise HTTPError(f"409 Client Error: Conflict for url: {url}")
            except HTTPError as e:
                raise GarminConnectConnectionError(f"API Error 409 - {e}") from e
        except GarminConnectConnectionError as exc:
            return exc

    def test_a_garmin_path_in_the_chain_is_cut_to_its_service(self):
        exc = self.garmin_failure()
        group, _detail, _root, text = tool_errors.classify_exception(exc)
        out = self.records(
            lambda log, e: log.error(
                "tool error: ref=%s tool=%s group=internal: %s",
                "deadbeef",
                "get_stats",
                tool_errors.redact_internal(text),
                exc_info=e,
            ),
            exc,
        )
        self.assertIn("Traceback (most recent call last):", out)
        self.assertIn("The above exception was the direct cause of the following exception:", out)
        self.assertIn("test_launch_logging.py", out)  # the frames stay
        self.assertIn("usersummary-service/", out)
        for leak in (self.NAME, "Jane", "calendarDate", "2026-12-09"):
            self.assertNotIn(leak, out)

    def test_a_quoted_garmin_value_is_hidden_and_a_field_name_kept(self):
        import status_common

        try:
            float(self.NOTE)
        except ValueError as exc:
            _group, _detail, _root, text = tool_errors.classify_exception(exc)
            out = self.records(
                lambda log, e: status_common._log_failure("activities", "internal", "cafebabe", text, e),
                exc,
                status_common.log,
            )
        self.assertNotIn("coach note", out)
        self.assertIn("ValueError: could not convert string to float: '\u2026'", out)
        try:
            {}["dailySleepDTO"]
        except KeyError as exc:
            out = self.records(lambda log, e: log.error("x", exc_info=e), exc)
        self.assertIn("KeyError: 'dailySleepDTO'", out)

    def test_a_registered_secret_is_still_hidden_and_the_chain_ends(self):
        import log_privacy

        secret = "TEST-ONLY-" + os.urandom(12).hex()
        a = RuntimeError(f"token {secret}")
        b = ValueError("second")
        a.__context__, b.__context__ = b, a  # a loop
        with tool_errors.secret_scope(secret):
            out = self.records(lambda log, e: log.error("x", exc_info=e), a)
        self.assertNotIn(secret, out)
        self.assertIn("<redacted>", out)
        self.assertLessEqual(out.count("RuntimeError"), log_privacy._CHAIN_LIMIT)


@unittest.skipUnless(importlib.util.find_spec("uvicorn") is not None, "needs uvicorn")
class UvicornLogSplit(unittest.TestCase):
    """uvicorn's own INFO lines on stdout with a network transport, its warnings on stderr; never on stdio."""

    def setUp(self):
        from uvicorn import config as uvicorn_config

        self.launch = load_launch(self, Stubs().modules)
        self.config = uvicorn_config.LOGGING_CONFIG
        keep_uvicorn_log_config(self)
        loggers = [logging.getLogger(n) for n in ("uvicorn", "uvicorn.error", "uvicorn.access")]
        state = [(lg, list(lg.handlers), lg.level, lg.propagate, lg.disabled) for lg in loggers]

        def restore():
            for lg, handlers, level, propagate, disabled in state:
                lg.handlers[:] = handlers
                lg.setLevel(level)
                lg.propagate, lg.disabled = propagate, disabled

        self.addCleanup(restore)

    def lines(self):
        """(stdout, stderr) of one INFO and one WARNING line on uvicorn.error after uvicorn's own dictConfig."""
        import uvicorn

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            # Config() runs uvicorn's dictConfig; its plain StreamHandler binds sys.stderr then.
            uvicorn.Config(app=None, log_level="info")
            logging.getLogger("uvicorn.error").info("Started server process [1]")
            logging.getLogger("uvicorn.error").warning("something to look at")
        return out.getvalue(), err.getvalue()

    def test_network_transport_splits(self):
        for transport in ("streamable-http", " SSE "):
            with self.subTest(transport=transport):
                self.assertTrue(self.launch._split_uvicorn_logs(transport))
        out, err = self.lines()
        self.assertIn("Started server process [1]", out)
        self.assertNotIn("something to look at", out)
        self.assertIn("something to look at", err)
        self.assertNotIn("Started server process", err)

    def test_an_asgi_traceback_gets_the_filter(self):
        # Security review X2: uvicorn.error does not propagate, so its handler needs the filter of its own.
        self.assertTrue(self.launch._split_uvicorn_logs("streamable-http"))
        import uvicorn

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            uvicorn.Config(app=None, log_level="info")
            note = "Morning run with a coach note from Garmin"  # a variable: the frame's source line stays in
            try:
                float(note)
            except ValueError:
                logging.getLogger("uvicorn.error").exception("Exception in ASGI application")
        self.assertIn("Exception in ASGI application", err.getvalue())
        self.assertIn("ValueError: could not convert string to float: '\u2026'", err.getvalue())
        self.assertNotIn("coach note", out.getvalue() + err.getvalue())

    def test_stdio_does_not(self):
        for transport in ("stdio", None, " STDIO "):
            with self.subTest(transport=transport):
                self.assertFalse(self.launch._split_uvicorn_logs(transport))
        self.assertEqual(self.config["handlers"]["default"]["stream"], "ext://sys.stderr")
        out, err = self.lines()
        self.assertEqual(out, "")
        self.assertIn("Started server process [1]", err)


if __name__ == "__main__":
    unittest.main()


class SecretsRegisteredLater(unittest.TestCase):
    """A value registered after every module was imported is hidden in a log line: log_privacy's filter asks
    tool_errors (has_secrets(), _redact_secrets()) at each record and never keeps a copy of the registry, which
    register_secret() and secret_scope() replace whole."""

    def setUp(self):
        saved = (tool_errors.registered_secrets(), dict(tool_errors._SCOPED))
        self.addCleanup(
            lambda: (
                tool_errors._restore_secrets(saved[0]),
                tool_errors._SCOPED.clear(),
                tool_errors._SCOPED.update(saved[1]),
            )
        )
        tool_errors._restore_secrets(())  # none registered, as right after import

    def line(self, value):
        import log_privacy

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(log_privacy.SecretFilter())
        logger = logging.getLogger("garmin_ext.test_registered_later")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(setattr, logger, "propagate", logger.propagate)
        logger.propagate = False
        logger.warning("a line with %s", value)
        return stream.getvalue()

    def test_a_value_registered_after_import_is_hidden(self):
        value = "later-" + secrets.token_hex(12)
        self.assertFalse(tool_errors.has_secrets())
        self.assertIn(value, self.line(value))
        tool_errors.register_secret(value)
        self.assertTrue(tool_errors.has_secrets())
        self.assertEqual(self.line(value), "a line with <redacted>\n")

    def test_a_scoped_value_is_hidden_only_inside_its_block(self):
        value = "scoped-" + secrets.token_hex(12)
        with tool_errors.secret_scope(value):
            self.assertEqual(self.line(value), "a line with <redacted>\n")
        self.assertFalse(tool_errors.has_secrets())
        self.assertIn(value, self.line(value))


class UnreadableRecords(unittest.TestCase):
    """Review 1.4.5 (C1): a record whose format does not fit its arguments, or whose argument cannot be printed,
    is written as one fixed line. logging's own error report would print the message, the arguments and the
    chained traceback as given, past the filter."""

    def setUp(self):
        saved = (tool_errors.registered_secrets(), dict(tool_errors._SCOPED))
        self.addCleanup(
            lambda: (
                tool_errors._restore_secrets(saved[0]),
                tool_errors._SCOPED.clear(),
                tool_errors._SCOPED.update(saved[1]),
            )
        )
        tool_errors._restore_secrets(())
        self.value = "TEST-ONLY-" + secrets.token_hex(12)

    def output(self, call, guarded=True):
        import log_privacy

        handler = log_privacy.LevelStreamHandler("%(levelname)s %(message)s")
        if guarded:
            log_privacy.guard_handler(handler)
        logger = logging.getLogger("garmin_ext.test_unreadable")
        saved = (list(logger.handlers), logger.propagate, logger.level)
        logger.handlers[:], logger.propagate = [handler], False
        logger.setLevel(logging.INFO)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                call(logger)
        finally:
            logger.handlers[:], logger.propagate = saved[0], saved[1]
            logger.setLevel(saved[2])
        return out.getvalue() + err.getvalue()

    def cases(self):
        value = self.value  # the wrong formats below are the point: ruff's PLE1205 and PLE1206 are silenced

        class Unprintable:
            def __str__(self):
                raise RuntimeError("no text for " + value)

        def in_an_except_block(log):
            try:
                raise ValueError("boom " + value)
            except ValueError:
                log.exception("bad %d", "x")

        return {
            "wrong placeholder": (lambda log: log.warning("bad format %d items", value), "TypeError"),
            "too few arguments": (lambda log: log.warning("two %s %s", value), "TypeError"),  # noqa: PLE1206
            "value in the message, one argument too many": (lambda log: log.warning("has " + value, "x"), "TypeError"),
            "no placeholder": (lambda log: log.info("plain", value), "TypeError"),  # noqa: PLE1205
            "wrong placeholder with an exception": (in_an_except_block, "TypeError"),
            "argument that cannot be printed": (lambda log: log.warning("v=%s", Unprintable()), "RuntimeError"),
        }

    def check(self):
        for name, (call, error) in self.cases().items():
            with self.subTest(name):
                out = self.output(call)
                self.assertNotIn(self.value, out)
                self.assertNotIn("Traceback", out)
                self.assertNotIn("Logging error", out)
                level = "INFO" if name == "no placeholder" else "ERROR" if "exception" in name else "WARNING"
                self.assertEqual(
                    out,
                    f"{level} log privacy: one {level} line of garmin_ext.test_unreadable could not be read"
                    f" and was hidden ({error})\n",
                )

    def test_with_a_registered_secret_nothing_of_the_record_is_written(self):
        tool_errors.register_secret(self.value)
        self.assertEqual(self.output(lambda log: log.warning("ok %s", self.value)), "WARNING ok <redacted>\n")
        self.check()

    def test_with_no_secret_registered_the_arguments_are_not_written_either(self):
        self.assertFalse(tool_errors.has_secrets())
        self.assertEqual(self.output(lambda log: log.warning("ok %s", 7)), "WARNING ok 7\n")
        self.check()

    def test_a_handler_without_the_filter_reports_one_fixed_line(self):
        for name, (call, error) in self.cases().items():
            with self.subTest(name):
                out = self.output(call, guarded=False)
                self.assertEqual(out, f"log privacy: one log line could not be written ({error})\n")

    def test_a_logger_name_that_is_not_ascii_is_not_written(self):
        import log_privacy

        record = logging.LogRecord("caf\u00e9 " + self.value, logging.WARNING, __file__, 1, "%d", ("x",), None)
        self.assertTrue(log_privacy.SecretFilter().filter(record))
        self.assertEqual(
            record.getMessage(),
            "log privacy: one WARNING line of a logger could not be read and was hidden (TypeError)",
        )


class StdioFullModeLogging(RealServerCase):
    """Security review X2: the default local install (stdio, full mode, no switch) sets up the same log handler
    as every other start, so an internal error's traceback goes through SecretFilter and safe_traceback, and
    nothing but the protocol reaches stdout. Before 1.4.1's fix the SDK's rich handler printed the exception's
    own text (a Garmin value)."""

    def setUp(self):
        super().setUp()
        root = logging.getLogger()
        saved = (list(root.handlers), root.level)

        def restore():
            root.handlers[:] = saved[0]
            root.setLevel(saved[1])

        self.addCleanup(restore)
        root.handlers[:] = []
        for name in FEATURE_SWITCHES:
            os.environ.pop(name, None)

    def test_the_root_handler_has_the_filter_and_writes_to_stderr(self):
        self.serve()
        root = logging.getLogger()
        self.assertEqual(
            [(type(h).__name__, [type(f).__name__ for f in h.filters]) for h in root.handlers],
            [("_LineHandler", ["SecretFilter"])],
        )
        out, err = io.StringIO(), io.StringIO()
        note = "Morning run with a coach note from Garmin"
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                float(note)
            except ValueError:  # a logger the case does not silence, as garmin_ext is
                logging.getLogger("coach_test_x2").exception("tool error: ref=cafebabe tool=get_stats")
        self.assertEqual(out.getvalue(), "")
        self.assertIn("ValueError: could not convert string to float: '\u2026'", err.getvalue())
        self.assertNotIn("coach note", err.getvalue())


FEATURE_SWITCHES = (
    "LOCAL_DB",
    "CHECKIN",
    "PLAN_TOOLS",
    "PLAN_TRACKING",
    "HISTORY_SEARCH",
    "ANALYSIS_STORE",
    "SKILLS",
    "TRACING",
    "ACTIVITY_FEEDBACK",
    "DATABASE_URL",
)
