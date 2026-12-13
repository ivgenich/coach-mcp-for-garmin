"""Tests for feature_config.py: the tracing and history-search settings and their --check-config lines.

    cd ext && python -m unittest discover -s tests -t tests -p "test_feature_config*.py" -v

Standard library only. Every secret here is a fake made at run time.
"""

from __future__ import annotations

import base64
import secrets
import unittest
from unittest import mock

import feature_config as fc

FULL = {"GARMIN_AUTH": "full"}
KEY = {"GARMIN_AUTH": "key"}


def fake_key():
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def db_url(password=None):
    password = password or "TEST-ONLY-" + secrets.token_urlsafe(12)
    return f"postgresql://postgres:{password}@postgres.railway.internal:5432/railway"


def history_env(**changes):
    env = {**FULL, "HISTORY_SEARCH": "on", "DATABASE_URL": db_url(), "HISTORY_TOKEN_KEY": fake_key()}
    env.update(changes)
    return {k: v for k, v in env.items() if v is not None}


def tracing_env(**changes):
    env = {"TRACING": "on", "OTEL_EXPORTER_OTLP_ENDPOINT": "https://otlp.example.com/otlp"}
    env.update(changes)
    return {k: v for k, v in env.items() if v is not None}


class Defaults(unittest.TestCase):
    def test_nothing_set_is_both_off_and_valid(self):
        self.assertEqual(fc.problems({}), [])
        cfg = fc.load({})
        self.assertEqual(cfg, fc.FeatureConfig())
        self.assertFalse(cfg.tracing or cfg.history or cfg.history_forget)
        self.assertEqual(cfg.role, "app")
        self.assertEqual(cfg.summary(), "")
        self.assertFalse(cfg.any_on)

    def test_off_spelled_out_and_case_and_spaces(self):
        env = {"TRACING": " OFF ", "HISTORY_SEARCH": "Off", "ROLE": " App "}
        self.assertEqual(fc.problems(env), [])
        self.assertEqual(fc.load(env).role, "app")

    def test_a_bad_switch_value_is_one_line_and_counts_as_off(self):
        for name, line in (("TRACING", fc.ERR_T1), ("HISTORY_SEARCH", fc.ERR_H1)):
            for value in ("yes", "1", "true", "onn"):
                with self.subTest(name=name, value=value):
                    self.assertEqual(fc.problems({name: value}), [line])
                    cfg = fc.load({name: value})
                    self.assertFalse(cfg.tracing or cfg.history)

    def test_off_ignores_the_features_other_settings(self):
        env = {
            "OTEL_EXPORTER_OTLP_ENDPOINT": "ftp://x",
            "OTEL_EXPORTER_OTLP_HEADERS": "\x01",
            "OTEL_SERVICE_NAME": "x",
            "WORKER_CONCURRENCY": "99",
            "HISTORY_TOKEN_KEY": "short",
            "DATABASE_URL": "mysql://x",
        }
        self.assertEqual(fc.problems(env), [])
        cfg = fc.load(env)
        self.assertFalse(cfg.tracing)
        self.assertIn(fc.NOTE_TRACING_OFF_SETTINGS, cfg.notes)

    def test_features_off_ignores_values_the_old_server_ignored(self):
        """With both features off, settings the server before them never read refuse nothing."""
        for env in (
            {"OTEL_SDK_DISABLED": "maybe"},
            {"ROLE": "web"},
            {"ROLE": "scheduler", "TRACING": "off"},
            {"HISTORY_FORGET": "no"},
            {"HISTORY_FORGET": "true", "HISTORY_SEARCH": "off"},
            {"OTEL_SDK_DISABLED": "1", "ROLE": "x", "HISTORY_FORGET": "0"},
            {"OTEL_EXPORTER_OTLP_TRACES_HEADERS": "a=b", "OTEL_EXPORTER_OTLP_TIMEOUT": "5"},
        ):
            with self.subTest(env=env):
                self.assertEqual(fc.problems(env), [])
                cfg = fc.load(env)
                self.assertEqual((cfg.role, cfg.history_forget, cfg.tracing), ("app", False, False))
        # ROLE=worker or enqueue still needs history on; the checks come back with each feature on.
        self.assertEqual(fc.problems({"ROLE": "worker"}), [fc.ERR_H5.format(role="worker")])
        self.assertEqual(fc.problems(tracing_env(OTEL_SDK_DISABLED="maybe")), [fc.ERR_T6])
        self.assertEqual(fc.problems(history_env(ROLE="web")), [fc.ERR_H4])
        self.assertEqual(fc.problems(history_env(HISTORY_FORGET="no")), [fc.ERR_H6])


class Tracing(unittest.TestCase):
    def test_on_with_an_https_endpoint(self):
        cfg = fc.load(tracing_env())
        self.assertEqual(fc.problems(tracing_env()), [])
        self.assertTrue(cfg.tracing)
        self.assertEqual(cfg.otlp_endpoint, "https://otlp.example.com/otlp")
        self.assertEqual(cfg.summary(), "tracing on")

    def test_endpoint_required(self):
        self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_ENDPOINT=None)), [fc.ERR_T2])
        self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_ENDPOINT=" ")), [fc.ERR_T2])

    def test_endpoint_shape(self):
        for bad in (
            "http://otlp.example.com",
            "otlp.example.com",
            "https://",
            "https://user:pw@h.example.com",
            "https://h.example.com/?x=1",
            "https://h.example.com/#x",
            "https://h.example.com:0",
            "https://h .example.com",
            "ftp://h.example.com",
        ):
            with self.subTest(bad=bad):
                self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_ENDPOINT=bad)), [fc.ERR_T3])
        for good in (
            "http://127.0.0.1:4318",
            "http://localhost:4318",
            "http://[::1]:4318",
            "https://otlp-gateway-prod-eu-west-2.grafana.net/otlp",
        ):
            with self.subTest(good=good):
                self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_ENDPOINT=good)), [])

    def test_loopback_http_is_refused_on_railway(self):
        env = tracing_env(OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:4318", RAILWAY_SERVICE_ID="abc")
        self.assertEqual(fc.problems(env), [fc.ERR_T3])

    def test_headers_shape_and_never_echoed(self):
        secret = "TEST-ONLY-" + secrets.token_urlsafe(24)
        self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_HEADERS=f"Authorization=Basic%20{secret}")), [])
        for bad in (secret, f"Authorization={secret}\x01", "=x", "a=", "bad name=x", "a" * 2049 + "=x"):
            with self.subTest(bad=bad[:20]):
                lines = fc.problems(tracing_env(OTEL_EXPORTER_OTLP_HEADERS=bad))
                self.assertEqual(lines, [fc.ERR_T4])
                self.assertNotIn(secret, "".join(lines))

    def test_the_check_and_the_exporter_read_headers_the_same_way(self):
        """The header name "X_Scope_OrgID" used to pass the check but telemetry.parse_headers() returned {} for it, so
        every header was dropped and the export went unauthenticated. One rule now (parse_header_pairs): every
        HTTP token name passes both; anything else is refused by the check (ERR_T4), never dropped."""
        example = "Authorization=Basic%20abc,X_Scope_OrgID=tenant1"
        self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_HEADERS=example)), [])
        self.assertEqual(fc.parse_header_pairs(example), {"Authorization": "Basic abc", "X_Scope_OrgID": "tenant1"})
        for good in ("x-scope-orgid=1", "X.Custom~Name!=v", "a=b,,c=d"):
            with self.subTest(good=good):
                self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_HEADERS=good)), [])
                self.assertTrue(fc.parse_header_pairs(good))
        for bad in ("a b=c", "a(b)=c", "a:b=c", "a%20b=c", "a=b%0Ac", "a=b%7F", "n" * 65 + "=v", ","):
            with self.subTest(bad=bad):
                self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_HEADERS=bad)), [fc.ERR_T4])
                self.assertFalse(fc.parse_header_pairs(bad))

    def test_refused_otel_variables(self):
        env = tracing_env(OTEL_SERVICE_NAME="x", OTEL_RESOURCE_ATTRIBUTES="a=b", OTEL_PYTHON_LOG_CORRELATION="true")
        lines = fc.problems(env)
        self.assertEqual(
            lines,
            [
                fc.ERR_T5.format(name="OTEL_RESOURCE_ATTRIBUTES"),
                fc.ERR_T5.format(name="OTEL_SERVICE_NAME"),
                fc.ERR_T5.format(name="OTEL_PYTHON_LOG_CORRELATION"),
            ],
        )
        # Off: not refused (nothing reads them).
        self.assertEqual(fc.problems({"OTEL_SERVICE_NAME": "x"}), [])

    def test_every_otlp_exporter_variable_but_endpoint_and_headers_is_refused(self):
        names = (
            "OTEL_EXPORTER_OTLP_TRACES_HEADERS",
            "OTEL_EXPORTER_OTLP_METRICS_HEADERS",
            "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
            "OTEL_EXPORTER_OTLP_PROTOCOL",
            "OTEL_EXPORTER_OTLP_TIMEOUT",
            "OTEL_EXPORTER_OTLP_CERTIFICATE",
        )
        env = tracing_env(OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic%20abc", **{n: "x" for n in names})
        self.assertEqual(fc.problems(env), [fc.ERR_T5.format(name=n) for n in sorted(names)])
        self.assertEqual(fc.problems(tracing_env(OTEL_EXPORTER_OTLP_HEADERS="a=b")), [])
        lines = fc.problems(tracing_env(**{"OTEL_EXPORTER_OTLP_\x1b": "x"}))
        self.assertEqual(lines, [fc.ERR_T5.format(name="OTEL_EXPORTER_OTLP_*")])

    def test_a_refused_name_that_is_not_printable_is_not_shown(self):
        lines = fc.problems(tracing_env(**{"OTEL_PYTHON_\x1b[31m": "x"}))
        self.assertEqual(lines, [fc.ERR_T5.format(name="OTEL_PYTHON_*")])

    def test_sdk_disabled_is_a_hard_off(self):
        cfg = fc.load(tracing_env(OTEL_SDK_DISABLED="true"))
        self.assertFalse(cfg.tracing)
        self.assertIsNone(cfg.otlp_endpoint)
        self.assertIn(fc.NOTE_SDK_DISABLED, cfg.notes)
        self.assertEqual(fc.problems(tracing_env(OTEL_SDK_DISABLED="maybe")), [fc.ERR_T6])
        self.assertTrue(fc.load(tracing_env(OTEL_SDK_DISABLED="false")).tracing)


class History(unittest.TestCase):
    def test_on_with_a_database(self):
        env = history_env()
        self.assertEqual(fc.problems(env), [])
        cfg = fc.load(env)
        self.assertTrue(cfg.history and cfg.database_url_set and cfg.history_token_key_set)
        self.assertEqual(cfg.database_url, env["DATABASE_URL"])
        self.assertEqual(len(cfg.history_token_key), 32)
        self.assertEqual(cfg.summary(), "history search on")

    def test_secrets_never_in_repr(self):
        env = history_env(**tracing_env(OTEL_EXPORTER_OTLP_HEADERS="Authorization=Basic%20" + "Q" * 40))
        cfg = fc.load(env)
        text = repr(cfg)
        for value in (env["DATABASE_URL"], env["HISTORY_TOKEN_KEY"], "Q" * 40):
            self.assertNotIn(value, text)

    def test_database_required(self):
        self.assertEqual(fc.problems(history_env(DATABASE_URL=None)), [fc.ERR_H2])

    def test_database_url_shape_never_echoed(self):
        password = "TEST-ONLY-" + secrets.token_urlsafe(12)
        for bad in (
            f"mysql://u:{password}@h/db",
            f"postgresql://u:{password}@/db",
            f"postgresql://u:{password}@h",
            f"postgresql://u:{password}@h:99999/db",
            f"postgresql://u:{password} @h/db",
            password,
        ):
            with self.subTest(bad=bad.replace(password, "<pw>")):
                lines = fc.problems(history_env(DATABASE_URL=bad))
                self.assertEqual(lines, [fc.ERR_H3])
                self.assertNotIn(password, "".join(lines))
                self.assertFalse(fc.load(history_env(DATABASE_URL=bad)).database_url_set)
        self.assertEqual(fc.problems(history_env(DATABASE_URL="postgres://u:p@h/db")), [])

    def test_roles(self):
        self.assertEqual(fc.load(history_env(ROLE="worker")).role, "worker")
        self.assertEqual(fc.load(history_env(ROLE=" ENQUEUE ")).role, "enqueue")
        self.assertEqual(fc.problems(history_env(ROLE="scheduler")), [fc.ERR_H4])
        self.assertEqual(fc.problems({"ROLE": "worker"}), [fc.ERR_H5.format(role="worker")])
        self.assertEqual(fc.problems({"ROLE": "enqueue"}), [fc.ERR_H5.format(role="enqueue")])

    def test_token_key_needed_in_full_mode_only(self):
        self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=None)), [fc.ERR_H8])
        self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=None, ROLE="worker")), [fc.ERR_H8])
        self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=None, ROLE="enqueue")), [])
        self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=None, **KEY)), [])

    def test_token_key_shape(self):
        raw = secrets.token_bytes(32)
        for good in (
            base64.urlsafe_b64encode(raw).decode(),
            base64.b64encode(raw).decode(),
            base64.urlsafe_b64encode(raw).decode().rstrip("="),
        ):
            with self.subTest(good=good[:4]):
                self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=good)), [])
                self.assertEqual(fc.load(history_env(HISTORY_TOKEN_KEY=good)).history_token_key, raw)
        for bad in ("short", base64.b64encode(secrets.token_bytes(16)).decode(), "!" * 44):
            with self.subTest(bad=bad[:4]):
                lines = fc.problems(history_env(HISTORY_TOKEN_KEY=bad))
                self.assertEqual(lines, [fc.ERR_H7])
                self.assertNotIn(bad, "".join(lines))

    def test_token_key_in_hex(self):
        # Railway's template makes secret(64, "0123456789abcdef"); `openssl rand -hex 32` gives the same shape.
        raw = secrets.token_bytes(32)
        for good in (raw.hex(), raw.hex().upper()):
            with self.subTest(good=good[:4]):
                self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=good)), [])
                self.assertEqual(fc.load(history_env(HISTORY_TOKEN_KEY=good)).history_token_key, raw)
        mixed = raw.hex()[:32] + raw.hex()[32:].upper()
        for bad in (raw.hex()[:62], raw.hex() + "00", "g" + raw.hex()[1:], mixed if mixed != raw.hex() else "x"):
            with self.subTest(bad=bad[:4]):
                lines = fc.problems(history_env(HISTORY_TOKEN_KEY=bad))
                self.assertEqual(lines, [fc.ERR_H7])
                self.assertNotIn(bad, "".join(lines))
        for weak in (bytes(32).hex(), (b"ab" * 16).hex(), bytes(range(32)).hex()):
            with self.subTest(weak=weak[:4]):
                self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=weak)), [fc.ERR_H12])
        self.assertIn("or in hex (64 characters", fc.ERR_H7)

    def test_a_weak_token_key_is_refused_without_showing_it(self):
        for raw in (bytes(32), b"a" * 32, bytes(range(8)) * 4, bytes(range(15)) + bytes(17)):
            bad = base64.b64encode(raw).decode()
            with self.subTest(distinct=len(set(raw))):
                lines = fc.problems(history_env(HISTORY_TOKEN_KEY=bad))
                self.assertEqual(lines, [fc.ERR_H12])
                self.assertNotIn(bad, "".join(lines))
                self.assertIsNone(fc.load(history_env(HISTORY_TOKEN_KEY=bad)).history_token_key)
        good = bytes(range(16)) + bytes(16)  # 16 different byte values: the lowest accepted
        self.assertEqual(fc.problems(history_env(HISTORY_TOKEN_KEY=base64.b64encode(good).decode())), [])

    def test_typed_counting_and_repeated_keys_are_refused(self):
        """A typed phrase, the bytes 0..31 and a repeated block passed the 16-distinct-bytes test.
        The rule (weak_key) is the one worker_garmin.parse_token_key uses."""
        block = bytes.fromhex("9f3c51e2a87d06b4c2e95f1a3d7b08c6")
        for raw in (
            b"0123456789abcdefghijklmnopqrstuv",
            b"my-secret-password-is-hunter2!!!",
            bytes(range(32)),
            block * 2,
        ):
            bad = base64.b64encode(raw).decode()
            with self.subTest(raw=raw[:4]):
                self.assertTrue(fc.weak_key(raw))
                lines = fc.problems(history_env(HISTORY_TOKEN_KEY=bad))
                self.assertEqual(lines, [fc.ERR_H12])
                self.assertNotIn(bad, "".join(lines))
                self.assertIsNone(fc.load(history_env(HISTORY_TOKEN_KEY=bad)).history_token_key)
        for _ in range(50):
            raw = secrets.token_bytes(32)
            self.assertFalse(fc.weak_key(raw))
            self.assertEqual(
                fc.load(history_env(HISTORY_TOKEN_KEY=base64.b64encode(raw).decode())).history_token_key, raw
            )

    def test_forget(self):
        self.assertTrue(fc.load(history_env(HISTORY_FORGET="yes")).history_forget)
        self.assertTrue(fc.load(history_env(HISTORY_FORGET=" YES ")).history_forget)
        self.assertEqual(fc.problems(history_env(HISTORY_FORGET="true")), [fc.ERR_H6])
        # With history off it still forgets, if there is a database.
        env = {"HISTORY_FORGET": "yes", "DATABASE_URL": db_url()}
        self.assertEqual(fc.problems(env), [])
        cfg = fc.load(env)
        self.assertTrue(cfg.history_forget and cfg.database_url_set and not cfg.history)
        self.assertIn(fc.NOTE_HISTORY_OFF_DATABASE, cfg.notes)
        self.assertEqual(fc.problems({"HISTORY_FORGET": "yes"}), [fc.ERR_H10])
        self.assertEqual(cfg.summary(), "HISTORY_FORGET=yes")

    def test_worker_concurrency(self):
        self.assertEqual(fc.load(history_env()).worker_concurrency, 1)
        self.assertEqual(fc.load(history_env(WORKER_CONCURRENCY="4")).worker_concurrency, 4)
        for bad in ("0", "5", "-1", "two", "1.5"):
            with self.subTest(bad=bad):
                self.assertEqual(fc.problems(history_env(WORKER_CONCURRENCY=bad)), [fc.ERR_H9])

    def test_every_line_in_order(self):
        env = {"TRACING": "on", "HISTORY_SEARCH": "on", "ROLE": "x", "HISTORY_FORGET": "no", **FULL}
        self.assertEqual(fc.problems(env), [fc.ERR_T2, fc.ERR_H4, fc.ERR_H6, fc.ERR_H2, fc.ERR_H8])

    def test_every_group_in_order(self):
        """One bad value in each group: the lines come in _parse's fixed order, group by group (the order is part
        of --check-config's output)."""
        bad = "maybe"
        env = {
            "TRACING": bad,
            "HISTORY_SEARCH": "on",
            "ROLE": "x",
            "DATABASE_URL": "x",
            "CHECKIN": bad,
            "ANALYSIS_STORE": bad,
            "HISTORY_FORGET": bad,
            "HISTORY_TOKEN_KEY": "zz",
            "WORKER_CONCURRENCY": "two",
            "PLAN_TOOLS": bad,
            "PLAN_WRITES": bad,
            "PLAN_TRACKING": bad,
            "ACTIVITY_FEEDBACK": bad,
            "CHECKIN_FORM": bad,
            "SKILLS": bad,
        }
        want = [fc.ERR_T1, fc.ERR_H4, fc.ERR_C1, fc.ERR_A1, fc.ERR_H6, fc.ERR_H3, fc.ERR_H7, fc.ERR_H9]
        want += [fc.ERR_P1, fc.ERR_P2, fc.ERR_P_TRACKING_VALUE, fc.ERR_P_ACTIVITY_VALUE, fc.ERR_C5, fc.ERR_S1]
        self.assertEqual(fc.problems(env), want)
        tracing = {
            "TRACING": "on",
            "OTEL_SDK_DISABLED": bad,
            "OTEL_EXPORTER_OTLP_HEADERS": "no-equals",
            "OTEL_PYTHON_X": "1",
            "LOCAL_DB": "relative/path",
            "CHECKIN": "on",
            "ANALYSIS_STORE": "on",
            "HISTORY_FORGET": "yes",
            "PLAN_TOOLS": "on",
        }
        self.assertEqual(
            fc.problems(tracing),
            [
                fc.ERR_T6,
                fc.ERR_T2,
                fc.ERR_T4,
                fc.ERR_T5.format(name="OTEL_PYTHON_X"),
                fc.ERR_L1,
                fc.ERR_C2,
                fc.ERR_A2,
                fc.ERR_H10,
                fc.ERR_P3,
            ],
        )


class Plans(unittest.TestCase):
    def test_off_by_default(self):
        cfg = fc.load(history_env())
        self.assertFalse(cfg.plan_tools or cfg.plan_writes)
        self.assertEqual(fc.problems(history_env(PLAN_TOOLS="off", PLAN_WRITES="off")), [])

    def test_on_with_history_in_full_mode(self):
        env = history_env(PLAN_TOOLS="on")
        self.assertEqual(fc.problems(env), [])
        cfg = fc.load(env)
        self.assertTrue(cfg.plan_tools)
        self.assertFalse(cfg.plan_writes)
        self.assertEqual(cfg.summary(), "history search on, plan tools on")
        self.assertEqual(cfg.notes, ())

    def test_writes_need_plan_tools(self):
        cfg = fc.load(history_env(PLAN_TOOLS="on", PLAN_WRITES="on"))
        self.assertTrue(cfg.plan_writes)
        self.assertIn(fc.NOTE_PLAN_WRITES, cfg.notes)
        self.assertEqual(cfg.summary(), "history search on, plan tools on, plan writes on")
        self.assertEqual(fc.problems(history_env(PLAN_WRITES="on")), [fc.ERR_P5])
        self.assertFalse(fc.load(history_env(PLAN_WRITES="on")).plan_writes)

    def test_tracking_needs_plan_tools(self):
        self.assertFalse(fc.load(history_env(PLAN_TOOLS="on")).plan_tracking)
        cfg = fc.load(history_env(PLAN_TOOLS="on", PLAN_TRACKING="on"))
        self.assertTrue(cfg.plan_tracking)
        self.assertEqual(cfg.summary(), "history search on, plan tools on, plan tracking on")
        self.assertEqual(fc.problems(history_env(PLAN_TRACKING="on")), [fc.ERR_P_TRACKING_NEEDS])
        self.assertFalse(fc.load(history_env(PLAN_TRACKING="on")).plan_tracking)
        self.assertEqual(
            fc.problems(history_env(PLAN_TOOLS="on", PLAN_TRACKING="TEST-ONLY")), [fc.ERR_P_TRACKING_VALUE]
        )
        self.assertFalse(fc.load(history_env(PLAN_TOOLS="on", PLAN_TRACKING="on", GARMIN_AUTH="key")).plan_tracking)
        self.assertEqual(fc.problems(history_env(PLAN_TOOLS="off", PLAN_TRACKING="off")), [])

    def test_rules(self):
        self.assertEqual(fc.problems({**FULL, "PLAN_TOOLS": "yes"}), [fc.ERR_P1])
        self.assertEqual(fc.problems(history_env(PLAN_TOOLS="on", PLAN_WRITES="1")), [fc.ERR_P2])
        self.assertEqual(fc.problems({**FULL, "PLAN_TOOLS": "on"}), [fc.ERR_P3])
        self.assertEqual(fc.problems(history_env(PLAN_TOOLS="on", GARMIN_AUTH="key")), [fc.ERR_P4])
        self.assertEqual(fc.problems(history_env(PLAN_TOOLS="on", ROLE="worker")), [fc.ERR_P6])
        self.assertEqual(fc.problems(history_env(PLAN_TOOLS="on", ROLE="enqueue")), [fc.ERR_P6])
        for env in (
            {**FULL, "PLAN_TOOLS": "on"},
            history_env(PLAN_TOOLS="on", GARMIN_AUTH="key"),
            history_env(PLAN_TOOLS="on", ROLE="worker"),
        ):
            self.assertFalse(fc.load(env).plan_tools)

    def test_lines_never_hold_values(self):
        for line in fc.problems({**FULL, "PLAN_TOOLS": "TEST-ONLY-secret", "PLAN_WRITES": "TEST-ONLY-x"}):
            self.assertNotIn("TEST-ONLY", line)


class Checkin(unittest.TestCase):
    """CHECKIN (1.3.0): off by default; on needs DATABASE_URL only (not HISTORY_SEARCH), ROLE=app, either mode."""

    def test_off_by_default(self):
        for env in ({}, {"CHECKIN": "off"}, {"CHECKIN": " OFF "}, {"CHECKIN": ""}, {"DATABASE_URL": db_url()}):
            with self.subTest(env=sorted(env)):
                self.assertEqual(fc.problems(env), [])
                self.assertFalse(fc.load(env).checkin)
        self.assertFalse(fc.FeatureConfig().checkin)

    def test_on_with_a_database_only(self):
        for mode in (FULL, KEY):
            env = {**mode, "CHECKIN": "On", "DATABASE_URL": db_url()}
            with self.subTest(mode=mode["GARMIN_AUTH"]):
                self.assertEqual(fc.problems(env), [])
                cfg = fc.load(env)
                self.assertTrue(cfg.checkin)
                self.assertFalse(cfg.history)
                self.assertTrue(cfg.database_url_set)
                self.assertEqual(cfg.summary(), "check-in on")
                self.assertNotIn("TEST-ONLY", repr(cfg))
        # With history search too, and beside the plan switches (independent of them).
        env = history_env(CHECKIN="on", PLAN_TOOLS="on", PLAN_TRACKING="on")
        self.assertEqual(fc.problems(env), [])
        self.assertEqual(fc.load(env).summary(), "history search on, plan tools on, plan tracking on, check-in on")

    def test_needs_a_database_and_the_app_role(self):
        self.assertEqual(fc.problems({"CHECKIN": "on"}), [fc.ERR_C2])
        self.assertFalse(fc.load({"CHECKIN": "on"}).checkin)
        bad = {"CHECKIN": "on", "DATABASE_URL": "mysql://TEST-ONLY-x@h/db"}
        self.assertEqual(fc.problems(bad), [fc.ERR_H3])
        self.assertFalse(fc.load(bad).checkin)
        for role in ("worker", "enqueue"):
            with self.subTest(role=role):
                env = history_env(CHECKIN="on", ROLE=role)
                self.assertEqual(fc.problems(env), [fc.ERR_C3])
                self.assertFalse(fc.load(env).checkin)

    def test_a_bad_value_is_one_line_without_the_value(self):
        for value in ("yes", "1", "true", "TEST-ONLY-secret"):
            with self.subTest(value=value[:4]):
                lines = fc.problems({"CHECKIN": value, "DATABASE_URL": db_url()})
                self.assertEqual(lines, [fc.ERR_C1])
                self.assertFalse(fc.load({"CHECKIN": value, "DATABASE_URL": db_url()}).checkin)
                self.assertNotIn("TEST-ONLY", "".join(lines))

    def test_the_form_switch_is_on_by_default(self):
        """CHECKIN_FORM (1.4.2, review R1 F5): unset or blank is on, off turns the confirm form off; any other value
        is ERR_C5 (a fixed line, never the value) and counts as on."""
        on = {**FULL, "CHECKIN": "on", "DATABASE_URL": db_url()}
        for value in (None, "", " ", "on", " ON "):
            env = dict(on) if value is None else {**on, "CHECKIN_FORM": value}
            with self.subTest(value=value):
                self.assertEqual(fc.problems(env), [])
                self.assertTrue(fc.load(env).checkin_form)
                self.assertEqual(fc.load(env).summary(), "check-in on")
        self.assertTrue(fc.FeatureConfig().checkin_form)
        for value in ("off", " Off "):
            env = {**on, "CHECKIN_FORM": value}
            self.assertEqual(fc.problems(env), [])
            self.assertFalse(fc.load(env).checkin_form)
            self.assertEqual(fc.load(env).summary(), "check-in on, check-in form off")
        for value in ("no", "false", "0", "TEST-ONLY-secret"):
            with self.subTest(value=value[:4]):
                lines = fc.problems({**on, "CHECKIN_FORM": value})
                self.assertEqual(lines, [fc.ERR_C5])
                self.assertNotIn("TEST-ONLY", "".join(lines))
                self.assertTrue(fc.load({**on, "CHECKIN_FORM": value}).checkin_form)
        # Checked even with the check-in off, as SKILLS is: a typo shows before the switch is turned on.
        self.assertEqual(fc.problems({"CHECKIN_FORM": "maybe"}), [fc.ERR_C5])
        self.assertEqual(fc.load({"CHECKIN_FORM": "off"}).summary(), "")

    def test_texts_are_fixed_and_ascii(self):
        for line in (fc.ERR_C1, fc.ERR_C2, fc.ERR_C3, fc.ERR_C4, fc.ERR_C5):
            self.assertTrue(line.isascii() and line.isprintable())
        self.assertEqual(fc.CHECKIN_PACKAGES, ("psycopg",))

    def test_the_database_hint_names_no_host_and_no_value(self):
        self.assertNotIn("Railway", fc.ERR_C2)
        self.assertNotIn("${{", fc.ERR_C2)
        self.assertLessEqual(len(fc.ERR_C2), 120)


class LocalDb(unittest.TestCase):
    """LOCAL_DB (1.4.1): a local install's SQLite file in place of Postgres, over stdio only, never beside
    DATABASE_URL or HISTORY_SEARCH, never with PLAN_WRITES; the hosted setups' lines stay as they were."""

    HOME = {"HOME": "/home/runner"}
    ALL = {
        "PLAN_TOOLS": "on",
        "PLAN_TRACKING": "on",
        "ACTIVITY_FEEDBACK": "on",
        "CHECKIN": "on",
        "ANALYSIS_STORE": "on",
    }

    def test_off_by_default(self):
        for env in ({}, {"LOCAL_DB": "off"}, {"LOCAL_DB": " OFF "}, {"LOCAL_DB": ""}):
            with self.subTest(env=sorted(env)):
                self.assertEqual(fc.problems(env), [])
                self.assertIsNone(fc.load(env).local_db)
        self.assertIsNone(fc.FeatureConfig().local_db)

    def test_on_turns_on_the_plans_check_ins_and_analyses_without_postgres(self):
        env = {**FULL, **self.HOME, **self.ALL, "LOCAL_DB": "on"}
        self.assertEqual(fc.problems(env), [])
        cfg = fc.load(env)
        self.assertEqual(cfg.local_db, "/home/runner/.local/share/coach-mcp/coach.db")
        self.assertEqual(
            (cfg.plan_tools, cfg.plan_tracking, cfg.activity_feedback, cfg.checkin, cfg.analysis_store),
            (True, True, True, True, True),
        )
        self.assertFalse(cfg.history or cfg.database_url_set or cfg.plan_writes)
        self.assertEqual(
            cfg.summary(),
            "plan tools on, plan tracking on, activity feedback on, check-in on, analysis store on, local database on",
        )
        self.assertNotIn("runner", repr(cfg))  # the path names the user: never in a startup line
        stdio = {**env, "GARMIN_MCP_TRANSPORT": " STDIO "}
        self.assertEqual((fc.problems(stdio), fc.load(stdio).local_db), ([], cfg.local_db))

    def test_check_ins_and_analyses_in_key_mode_but_plans_need_full_mode(self):
        env = {**KEY, **self.HOME, "LOCAL_DB": "on", "CHECKIN": "on", "ANALYSIS_STORE": "on"}
        self.assertEqual(fc.problems(env), [])
        self.assertTrue(fc.load(env).checkin and fc.load(env).analysis_store)
        self.assertEqual(fc.problems({**env, "PLAN_TOOLS": "on"}), [fc.ERR_P4])

    def test_the_file_path(self):
        cases = {
            "/data/coach.db": "/data/coach.db",
            "~/coach.db": "/home/runner/coach.db",
            " /a b/c.db ": "/a b/c.db",
        }
        for raw, path in cases.items():
            with self.subTest(raw=raw):
                env = {**self.HOME, "LOCAL_DB": raw}
                self.assertEqual((fc.problems(env), fc.load(env).local_db), ([], path))
        for raw in ("coach.db", "./coach.db", "~other/x.db", "/a\nb.db", "/" + "a" * 1100, "yes"):
            with self.subTest(raw=raw[:12]):
                env = {**self.HOME, "LOCAL_DB": raw}
                self.assertEqual(fc.problems(env), [fc.ERR_L1])
                self.assertIsNone(fc.load(env).local_db)

    def test_the_file_path_on_windows(self):
        """Review 1.4.1 C6: ~ came from HOME only, which Windows does not set, so the doc's own example
        LOCAL_DB=~/coach/coach.db was refused there. Simulated with ntpath and os.name nt."""
        import ntpath
        import types

        fake = types.SimpleNamespace(name="nt", path=ntpath, environ={}, sep="\\")
        win = {"USERPROFILE": r"C:\Users\ann", "GARMIN_AUTH": "full", "REPORT_TZ": "UTC"}
        with mock.patch.object(fc, "os", fake):
            for raw in ("~/coach/coach.db", r"~\coach\coach.db"):
                with self.subTest(raw=raw):
                    errors = []
                    self.assertEqual(fc._local_db({**win, "LOCAL_DB": raw}, errors), r"C:\Users\ann\coach\coach.db")
                    self.assertEqual(errors, [])
            errors = []
            self.assertIsNone(fc._local_db({**win, "USERPROFILE": "", "LOCAL_DB": "~/coach.db"}, errors))
            self.assertEqual(errors, [fc.ERR_L1])
        no_home = {"USERPROFILE": "/Users/ann", "GARMIN_AUTH": "full", "REPORT_TZ": "UTC", "LOCAL_DB": "~/coach.db"}
        self.assertEqual((fc.problems(no_home), fc.load(no_home).local_db), ([], "/Users/ann/coach.db"))
        self.assertEqual(fc.load({**no_home, "HOME": "/home/b"}).local_db, "/home/b/coach.db")

    def test_the_default_folder(self):
        path = fc.default_local_path
        self.assertEqual(path({"XDG_DATA_HOME": "/x", "HOME": "/h"}), "/x/coach-mcp/coach.db")
        self.assertEqual(path({"XDG_DATA_HOME": "rel", "HOME": "/h"}), "/h/.local/share/coach-mcp/coach.db")
        self.assertIsNone(path({}))
        self.assertIsNone(path({"HOME": "relative"}))
        self.assertEqual(fc.problems({"LOCAL_DB": "on"}), [fc.ERR_L4])
        self.assertIsNone(fc.load({"LOCAL_DB": "on"}).local_db)

    def test_only_over_stdio_and_never_on_a_platform(self):
        for extra in (
            {"GARMIN_MCP_TRANSPORT": "streamable-http"},
            {"GARMIN_MCP_TRANSPORT": "sse"},
            {"RAILWAY_ENVIRONMENT_ID": "x"},
            {"RENDER": "true", "RENDER_SERVICE_ID": "x"},
            {"FLY_APP_NAME": "x", "FLY_MACHINE_ID": "y"},
        ):
            with self.subTest(extra=sorted(extra)):
                env = {**FULL, **self.HOME, **self.ALL, **extra, "LOCAL_DB": "on"}
                lines = fc.problems(env)
                self.assertIn(fc.ERR_L2, lines)
                self.assertIn(fc.ERR_P3, lines)  # no database at all then: the hosted lines, as before
                self.assertIn(fc.ERR_C2, lines)
                cfg = fc.load(env)
                self.assertFalse(cfg.local_db or cfg.plan_tools or cfg.checkin or cfg.analysis_store)

    def test_never_beside_postgres(self):
        for extra in ({"DATABASE_URL": db_url()}, {"HISTORY_SEARCH": "on", "DATABASE_URL": db_url()}):
            with self.subTest(extra=sorted(extra)):
                env = {**KEY, **self.HOME, **extra, "LOCAL_DB": "on"}
                self.assertIn(fc.ERR_L3, fc.problems(env))
                self.assertIsNone(fc.load(env).local_db)

    def test_plan_writes_are_refused(self):
        env = {**FULL, **self.HOME, "LOCAL_DB": "on", "PLAN_TOOLS": "on", "PLAN_WRITES": "on"}
        self.assertEqual(fc.problems(env), [fc.ERR_L5])
        cfg = fc.load(env)
        self.assertTrue(cfg.plan_tools)
        self.assertFalse(cfg.plan_writes)
        self.assertNotIn(fc.NOTE_PLAN_WRITES, cfg.notes)

    def test_hosted_lines_are_unchanged(self):
        self.assertEqual(fc.problems({**FULL, "PLAN_TOOLS": "on"}), [fc.ERR_P3])
        self.assertEqual(fc.problems({"CHECKIN": "on"}), [fc.ERR_C2])
        self.assertEqual(fc.problems({"ANALYSIS_STORE": "on"}), [fc.ERR_A2])

    def test_texts_are_fixed_and_ascii(self):
        for line in (fc.ERR_L1, fc.ERR_L2, fc.ERR_L3, fc.ERR_L4, fc.ERR_L5, fc.ERR_L6):
            self.assertTrue(line.isascii() and line.isprintable())


class Secrets(unittest.TestCase):
    def test_secret_values_cover_each_form(self):
        password = "TEST-ONLY-pw%2F" + secrets.token_urlsafe(8)
        token = "glc_" + secrets.token_urlsafe(30)
        basic = base64.b64encode(f"123456:{token}".encode()).decode()
        key = fake_key()
        env = history_env(
            DATABASE_URL=db_url(password),
            HISTORY_TOKEN_KEY=key,
            **tracing_env(OTEL_EXPORTER_OTLP_HEADERS=f"Authorization=Basic%20{basic}"),
        )
        values = fc.secret_values(fc.load(env))
        for needed in (
            env["DATABASE_URL"],
            password,
            password.replace("%2F", "/"),
            basic,
            f"123456:{token}",
            token,
            f"Basic%20{basic}",
            f"Basic {basic}",
        ):
            with self.subTest(needed=needed[:12]):
                self.assertIn(needed, values)
        self.assertTrue(any(v.rstrip("=") == key.rstrip("=") for v in values))

    def test_a_hex_key_is_redacted_from_log_lines_in_either_case(self):
        import logging

        import log_privacy
        import tool_errors

        raw = secrets.token_bytes(32)
        for given in (raw.hex(), raw.hex().upper(), base64.b64encode(raw).decode()):
            with self.subTest(given=given[:4]):
                saved = tool_errors.registered_secrets()
                self.addCleanup(tool_errors._restore_secrets, saved)
                for value in fc.secret_values(fc.load(history_env(HISTORY_TOKEN_KEY=given))):
                    tool_errors.register_secret(value)
                for shown in (
                    raw.hex(),
                    raw.hex().upper(),
                    base64.b64encode(raw).decode(),
                    base64.urlsafe_b64encode(raw).decode(),
                ):
                    record = logging.LogRecord("t", logging.INFO, __file__, 1, "key %s here", (shown,), None)
                    log_privacy.SecretFilter().filter(record)
                    self.assertNotIn(shown, record.getMessage())
                    self.assertIn("<redacted>", record.getMessage())
                tool_errors._restore_secrets(saved)

    def test_nothing_set_has_no_secret(self):
        self.assertEqual(fc.secret_values(fc.load({})), [])

    def test_take_secrets(self):
        env = {"DATABASE_URL": "x", "OTEL_EXPORTER_OTLP_HEADERS": "y", "HISTORY_TOKEN_KEY": "z", "KEEP": "1"}
        fc.take_secrets(env)
        self.assertEqual(env, {"KEEP": "1"})


class Serves(unittest.TestCase):
    """The serves_* properties hold each tool group's full condition, so a hand-built FeatureConfig with one switch
    and not the switches it needs serves nothing extra (launch.allowed_tools reads them)."""

    def test_each_needs_every_part(self):
        cfg = fc.FeatureConfig
        app_writes = dict(plan_writes=True, plan_tools=True, history=True)
        self.assertTrue(cfg(**app_writes).serves_plan_writes)
        for broken in (
            dict(app_writes, plan_tools=False),
            dict(app_writes, history=False),
            dict(app_writes, role="worker"),
            dict(app_writes, local_db="/x.db"),
            dict(plan_writes=True),
        ):
            with self.subTest(broken=broken):
                self.assertFalse(cfg(**broken).serves_plan_writes)
        self.assertTrue(cfg(plan_tools=True, local_db="/x.db").serves_plan_tools)
        self.assertFalse(cfg(plan_tools=True).serves_plan_tools)
        self.assertFalse(cfg(plan_tracking=True, history=True).serves_tracking)
        self.assertTrue(cfg(plan_tracking=True, plan_tools=True, history=True).serves_tracking)
        for name, field in (
            ("serves_history_tools", "history"),
            ("serves_checkin", "checkin"),
            ("serves_analysis", "analysis_store"),
        ):
            with self.subTest(name=name):
                self.assertTrue(getattr(cfg(**{field: True}), name))
                self.assertFalse(getattr(cfg(**{field: True}, role="worker"), name))
                self.assertFalse(getattr(cfg(), name))


class NeverRaises(unittest.TestCase):
    def test_odd_mappings(self):
        class Broken(dict):
            def get(self, *a, **k):
                raise RuntimeError("boom")

        self.assertEqual(fc.load(Broken()), fc.FeatureConfig())
        self.assertEqual(fc.problems(Broken()), ["the feature settings could not be checked: RuntimeError"])


if __name__ == "__main__":
    unittest.main()
