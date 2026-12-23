"""Tests for scripts/ci-data-probe.py without the server: the date shift, the values the logs must not hold,
the hook folder, the hook itself in a child Python over a stand-in garmin_mcp, the answer checks, and the
CI wiring (ci.yml's local-install job, scripts/ci-smoke.sh's data leg). The real server runs in CI (and by
hand: CONTRIBUTING.md). Standard library only.
"""

import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PROBE = os.path.join(ROOT, "scripts", "ci-data-probe.py")


def load():
    spec = importlib.util.spec_from_file_location("ci_data_probe", PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class Shift(unittest.TestCase):
    def setUp(self):
        self.p = load()

    def test_dates_in_keys_and_strings_and_epoch_milliseconds_move_ids_do_not(self):
        state = {
            "get_stats": {"2026-03-18": {"calendarDate": "2026-03-18", "userProfileId": 71000001}},
            "activities": [{"startTimeLocal": "2026-03-17 07:00:00", "activityId": 8880101, "ok": True}],
            "sleep": {"sleepStartTimestampGMT": 1773781860000, "note": "on 2026-03-01T06:00:00.0"},
        }
        out = self.p.shift(state, 10)
        self.assertEqual(list(out["get_stats"]), ["2026-03-28"])
        self.assertEqual(out["get_stats"]["2026-03-28"], {"calendarDate": "2026-03-28", "userProfileId": 71000001})
        self.assertEqual(
            out["activities"][0], {"startTimeLocal": "2026-03-27 07:00:00", "activityId": 8880101, "ok": True}
        )
        self.assertEqual(out["sleep"]["sleepStartTimestampGMT"], 1773781860000 + 10 * 86_400_000)
        self.assertEqual(out["sleep"]["note"], "on 2026-03-11T06:00:00.0")
        self.assertEqual(self.p.shift(state, 0), state)

    def test_a_year_and_month_boundary(self):
        self.assertEqual(self.p.shift("2026-12-30", 3), "2027-01-02")
        self.assertEqual(self.p.shift("12026-12-300", 3), "12026-12-300")  # not a date


class LogValues(unittest.TestCase):
    def setUp(self):
        self.p = load()

    def test_names_notes_and_long_ids_are_collected(self):
        state = {
            "responses": {
                "a": [{"activityName": "Pool Swim", "activityId": 8880101, "description": "5 x 6 min"}],
                "b": {"userProfileId": 71000001, "workoutId": 12, "activityName": "Run", "sport": "running"},
            }
        }
        self.assertEqual(self.p.secrets_of(state), ["5 x 6 min", "71000001", "8880101", "Pool Swim"])

    def test_the_fixture_gives_the_swim_the_account_and_the_workouts(self):
        found = self.p.secrets_of(self.p.load_state())
        for value in ("8880101", "71000001", "Pool Swim", "Easy aerobic run"):
            with self.subTest(value=value):
                self.assertIn(value, found)

    def test_judge_needs_no_error_and_each_wanted_text(self):
        self.assertEqual(self.p.judge("t", '{"rules_version":5}', False, ['"rules_version"'])[0], True)
        ok, detail = self.p.judge("t", '{"x":1}', False, ['"rules_version"'])
        self.assertFalse(ok)
        self.assertIn("lacks '\"rules_version\"'", detail)
        self.assertFalse(self.p.judge("t", "Error: Garmin login missing", True)[0])
        self.assertFalse(self.p.judge("t", "Traceback (most recent call last)", False)[0])

    def test_grep_names_only_the_number_of_values_found(self):
        with tempfile.TemporaryDirectory() as hook:
            with open(os.path.join(hook, "secrets.json"), "w", encoding="utf-8") as f:
                json.dump(["Pool Swim", "8880101"], f)
            ((ok, detail),) = self.p.grep_results("INFO tool=get_activities\n", hook, "the log")
            self.assertTrue(ok, detail)
            ((ok, detail),) = self.p.grep_results("INFO name=Pool Swim\n", hook, "the log")
            self.assertFalse(ok)
            self.assertIn("1 found", detail)
            self.assertNotIn("Pool Swim", detail)
            self.assertEqual(self.p._redact("a Pool Swim b", hook), "a <fixture value> b")


class HookFolder(unittest.TestCase):
    def setUp(self):
        self.p = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.today = dt.date(2027, 1, 29)
        self.hook = self.p.prepare(self.tmp.name, today=self.today)

    def test_files_and_modes(self):
        for rel in (
            "sitecustomize.py",
            "coach_data_probe.py",
            "state.json",
            "secrets.json",
            "coach_probe_evals/__init__.py",
            "coach_probe_evals/garmin_writes.py",
            "coach_probe_evals/harness/__init__.py",
            "coach_probe_evals/harness/fake_garmin.py",
            "coach_probe_evals/harness/state.py",
        ):
            with self.subTest(rel=rel):
                path = os.path.join(self.hook, rel)
                self.assertTrue(os.path.isfile(path))
                if os.name == "posix":
                    self.assertEqual(os.stat(path).st_mode & 0o777, 0o644)
        with open(os.path.join(self.hook, "sitecustomize.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "import coach_data_probe\n\ncoach_data_probe.install()\n")

    def test_the_fixture_day_is_today(self):
        with open(os.path.join(self.hook, "state.json"), encoding="utf-8") as f:
            state = json.load(f)
        self.assertIn(self.today.isoformat(), state["responses"]["get_stats"])
        self.assertNotIn("2026-03-18", json.dumps(state))
        swims = [a for a in state["responses"]["get_activity"].values() if isinstance(a, dict)]
        self.assertTrue(any(str(a.get("activityId")) == self.p.SWIM_ID for a in swims))

    def test_the_day_is_kept_and_one_fault_is_set(self):
        # L5 of 1.4.2: the checks want the prepared day, not the clock's; the error path has its own fault.
        self.assertEqual(self.p.prepared_day(self.hook), self.today)
        with open(os.path.join(self.hook, "state.json"), encoding="utf-8") as f:
            state = json.load(f)
        self.assertEqual(state["faults"], {"get_activity_hr_in_timezones": "internal"})
        self.assertNotIn(self.p.FAULTED[0], {c[0] for c in self.p.read_calls(self.today)[0]})
        failed = [(False, "x")]
        self.assertIn("crossed 00:00 UTC", self.p.crossed_midnight(failed, self.today)[-1][1])
        self.assertEqual(self.p.crossed_midnight([(True, "x")], self.today), [(True, "x")])

    def test_prepare_again_replaces_only_its_own_folder(self):
        # R4-14 of 1.4.2: a "hook" folder the probe did not write is never removed.
        self.p.prepare(self.tmp.name, today=self.today)  # its own: replaced
        with tempfile.TemporaryDirectory() as work:
            other = os.path.join(work, "hook")
            os.makedirs(other)
            with open(os.path.join(other, "keep.txt"), "w", encoding="utf-8") as f:
                f.write("mine")
            with self.assertRaises(SystemExit):
                self.p.prepare(work, today=self.today)
            self.assertTrue(os.path.isfile(os.path.join(other, "keep.txt")))

    def test_an_empty_value_list_fails_the_log_check(self):
        with open(os.path.join(self.hook, "secrets.json"), "w", encoding="utf-8") as f:
            json.dump([], f)
        ((ok, detail),) = self.p.grep_results("INFO anything\n", self.hook, "the log")
        self.assertFalse(ok, detail)

    def test_a_ctx_property_fails(self):
        good = {"name": "a", "inputSchema": {"properties": {"date": {}}}}
        bad = {"name": "log_checkin", "inputSchema": {"properties": {"ctx": {}}}}
        self.assertTrue(self.p.ctx_result(1, [good, {"name": "b"}])[0])
        ok, detail = self.p.ctx_result(2, [good, bad])
        self.assertFalse(ok)
        self.assertIn("has: log_checkin", detail)

    def _child(self, env_state, check_first):
        """A child Python with the hook folder and a stand-in garmin_mcp on PYTHONPATH: what its login returns."""
        stub = os.path.join(self.tmp.name, "stub")
        os.makedirs(os.path.join(stub, "garmin_mcp"), exist_ok=True)
        with open(os.path.join(stub, "garmin_mcp", "__init__.py"), "w", encoding="utf-8") as f:
            f.write(
                textwrap.dedent(
                    """
                    class _PendingGarminClient:
                        def start(self, login):
                            self.client = login()
                    """
                )
            )
        code = textwrap.dedent(
            f"""
            import importlib.util
            if {check_first!r}:
                assert importlib.util.find_spec("garmin_mcp") is not None  # the local install's check, no import
            import garmin_mcp
            pending = garmin_mcp._PendingGarminClient()
            pending.start(lambda: "the real login")
            print(type(pending.client).__name__ if not isinstance(pending.client, str) else pending.client)
            """
        )
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", self.p.STATE_ENV)}
        env["PYTHONPATH"] = os.pathsep.join([self.hook, stub])
        if env_state:
            env[self.p.STATE_ENV] = os.path.join(self.hook, "state.json")
        done = subprocess.run(
            [sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=60, check=False
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip(), done.stderr

    def test_the_hook_puts_the_fake_under_the_login_even_after_a_find_spec(self):
        out, err = self._child(env_state=True, check_first=True)
        self.assertEqual(out, "RecordingClient")
        self.assertIn(self.p.HOOK_NOTE, err)

    def test_without_the_state_variable_the_hook_does_nothing(self):
        out, err = self._child(env_state=False, check_first=False)
        self.assertEqual(out, "the real login")
        self.assertNotIn(self.p.HOOK_NOTE, err)


class Wiring(unittest.TestCase):
    def test_the_local_install_job_runs_the_data_path_for_uvx_and_the_bundle_on_three_systems(self):
        ci = read(".github", "workflows", "ci.yml")
        job = ci[ci.index("  local-install:\n") : ci.index("  upstream-lag:\n")]
        self.assertIn("os: [ubuntu-24.04, macos-15, windows-2025]", job)
        self.assertNotIn("continue-on-error", job)  # a failure on any of the three stops a release
        self.assertIn(
            'python -B scripts/ci-data-probe.py stdio --work "$RUNNER_TEMP/data-uvx" -- uvx --python 3.14 --from . coach-garmin',
            job,
        )
        self.assertIn("-- uvx --python 3.12 --from . coach-garmin", job)  # the oldest Python the package takes
        self.assertIn(
            'python -B scripts/ci-data-probe.py stdio --work "$RUNNER_TEMP/data-mcpb" --mcpb "$RUNNER_TEMP/mcpb/unpacked"',
            job,
        )
        # The data steps come after the list probes of the same command.
        self.assertLess(job.index("ci-stdio-probe.py"), job.index("data-uvx"))
        self.assertLess(job.index('--mcpb "$RUNNER_TEMP/mcpb/unpacked"\n'), job.index("data-mcpb"))

    def test_the_smoke_test_has_a_data_leg_with_the_hook_mounted_read_only(self):
        smoke = read("scripts", "ci-smoke.sh")
        leg = smoke[smoke.index("# --- 4b. the data path") : smoke.index("# --- 5. key mode")]
        for needle in (
            'scripts/ci-data-probe.py prepare --work "$WORK/data"',
            '-v "$WORK/data/hook:/opt/data-probe:ro" -e PYTHONPATH=/opt/data-probe',
            "-e COACH_DATA_PROBE_STATE=/opt/data-probe/state.json",
            'scripts/ci-data-probe.py http --work "$WORK/data" --url "$BASE/mcp"',
            'scripts/ci-data-probe.py logs --work "$WORK/data" "$WORK/data.log"',
            'docker rm -f "$DATA"',
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, leg)

    def test_the_mcpb_runs_on_the_images_python(self):
        manifest = json.loads(read("packaging", "mcpb", "manifest.json"))
        args = manifest["server"]["mcp_config"]["args"]
        ci = read(".github", "workflows", "ci.yml")
        full = re.search(r'(?m)^  FULL_PYTHON: "(\d+\.\d+)\.\d+"', ci).group(1)
        self.assertEqual(args[args.index("--python") + 1], full)


if __name__ == "__main__":
    unittest.main()
