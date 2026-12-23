"""deploy.sh's plan export before the upload (1.2.5), against the fake Railway CLI of test_deploy_script.

With HISTORY_SEARCH=on the script runs `launch.py --export-plans -` over `railway ssh` before `railway up`
and keeps the JSON line, mode 600, outside the clone. Here the fake `railway ssh` prints a made-up export
(with the carriage returns and the count line a terminal on the server adds), fails, or hangs until
Ctrl-C. Stdlib only; every id and secret is built at run time.
"""

import json
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unittest

import test_deploy_script as tds

# Wraps the fake CLI: `railway ssh ... --export-plans -` prints FAKE_EXPORT_OUT (or fails with
# FAKE_EXPORT_FAIL=1, or with FAKE_EXPORT_HANG=1 prints half a line and waits until Ctrl-C ends it) and is
# logged; everything else goes to the fake.
WRAPPER = r"""#!/usr/bin/env python3
import os, signal, subprocess, sys, time

args = sys.argv[1:]
if args[:1] == ["ssh"] and "--export-plans" in args:
    with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
        f.write(" ".join(args) + "\n")
    if os.environ.get("FAKE_EXPORT_FAIL"):
        sys.stderr.write("usage: launch.py [--check-config ...]\n")
        sys.exit(1)
    if os.environ.get("FAKE_EXPORT_HANG"):
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        sys.stdout.write('{"format":"coach-mcp-plans","plans":[')
        sys.stdout.flush()
        with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
            f.write("export-hang\n")
        time.sleep(60)
    sys.stdout.write(os.environ.get("FAKE_EXPORT_OUT", ""))
    sys.exit(0)
sys.exit(subprocess.call([os.path.join(os.path.dirname(os.path.abspath(__file__)), "railway-real")] + args))
"""


def export_line(plans=2, feedback=3):
    doc = {
        "format": "coach-mcp-plans",
        "format_version": 1,
        "meta": {"fp_salt": None, "plan_install_tag": None},
        "plans": [{"plan_id": "%032x" % n} for n in range(plans)],
        "plan_versions": [],
        "plan_workouts": [],
        "plan_feedback": [{"n": n} for n in range(feedback)],
        "plan_changes": [],
    }
    return json.dumps(doc, separators=(",", ":"))


@unittest.skipUnless(tds.BASH and tds.GIT, "needs bash and git on PATH")
class PlanExportBeforeUpload(unittest.TestCase):
    def setUp(self):
        self.vars = "GARMIN_AUTH=full\nREPORT_TZ=Europe/London\n" + "OWNER_SECRET=" + tds.fake_secret() + "\n"
        self.out_dir = tempfile.mkdtemp(prefix="plan-exports-")
        self.addCleanup(shutil.rmtree, self.out_dir, True)

    def sandbox(self, history, export_dir, extra):
        vars_text = self.vars + ("HISTORY_SEARCH=on\n" if history else "")
        env = {"DEPLOY_EXPORT_DIR": export_dir or self.out_dir, **extra}
        box = tds._Sandbox(vars_text, env)
        real = os.path.join(box.root, "bin", "railway")
        os.rename(real, real + "-real")
        with open(real, "w", encoding="utf-8") as f:
            f.write(WRAPPER)
        os.chmod(real, 0o755)
        return box

    def run_deploy(self, history=True, export_dir=None, args=(), **extra):
        box = self.sandbox(history, export_dir, extra)
        try:
            env_run = dict(box.env)
            if export_dir == "IN_CLONE":
                env_run["DEPLOY_EXPORT_DIR"] = os.path.join(box.root, "exports")
            p = subprocess.run(
                [tds.BASH, box.script, *args],
                env=env_run,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
            )
            return p.returncode, p.stdout + p.stderr, box.log()
        finally:
            box.close()

    def check(self, cond, out, log):
        self.assertTrue(cond, "output:\n" + out[-1500:] + "\nlog:\n" + log[-1500:])

    def saved(self):
        return [f for f in os.listdir(self.out_dir)]

    def test_history_off_runs_no_export(self):
        rc, out, log = self.run_deploy(history=False)
        self.check(rc == 0 and "--export-plans" not in log and "Plan export" not in out, out, log)
        self.check("up --ci" in log and self.saved() == [], out, log)

    def test_the_export_is_saved_before_the_upload(self):
        noise = "plans export: wrote plans 2, plan_feedback 3\r\n"
        rc, out, log = self.run_deploy(FAKE_EXPORT_OUT=noise + export_line() + "\r\n")
        self.check(rc == 0, out, log)
        ssh = log.index("ssh --service coach-mcp-for-garmin -- python /opt/garmin-ext/launch.py --export-plans -")
        self.check(ssh < log.index("up --ci"), out, log)
        files = self.saved()
        self.check(len(files) == 1 and files[0].startswith("plans-") and files[0].endswith(".json"), out, log)
        path = os.path.join(self.out_dir, files[0])
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), export_line() + "\n")
        self.check(f"Saved the plan export (2 plans, 3 plan_feedback) to {path}" in out, out, log)
        self.assertNotIn('"plan_id"', out, "the file's content is never printed")

    def test_a_full_disk_leaves_no_export_with_its_final_name(self):
        box = self.sandbox(True, None, {"FAKE_EXPORT_OUT": export_line() + "\n"})
        self.addCleanup(box.close)
        wrapper = os.path.join(box.root, "bin", "python3")  # the step that saves the file can write nothing
        with open(wrapper, "w", encoding="utf-8") as f:
            f.write('#!/bin/bash\ncase "$*" in *\'"format") == "coach-mcp-plans"\'*) ulimit -f 0 ;; esac\n')
            f.write(f'exec {shutil.which("python3")} "$@"\n')
        os.chmod(wrapper, 0o755)
        p = subprocess.run(
            [tds.BASH, box.script], env=box.env, stdin=subprocess.DEVNULL, capture_output=True, text=True
        )
        self.check(p.returncode == 1 and "The plan export did not work" in p.stdout, p.stdout + p.stderr, box.log())
        self.assertEqual(self.saved(), [])

    def test_a_failed_export_stops_without_a_terminal(self):
        rc, out, log = self.run_deploy(FAKE_EXPORT_FAIL="1")
        self.check(rc == 1 and "up --ci" not in log, out, log)
        self.check("The plan export did not work" in out and "DEPLOY_EXPORT=off" in out, out, log)
        self.check("Nothing was deployed." in out and self.saved() == [], out, log)

    def test_the_export_runs_before_any_variable_changes(self):
        # Rotated secrets go to Railway only after the export, so the old server answers it with its old ones.
        rc, out, log = self.run_deploy(args=("--rotate-secret", "--rotate-token"), FAKE_EXPORT_OUT=export_line() + "\n")
        self.check(rc == 0 and "variable set OWNER_SECRET --stdin" in log, out, log)
        self.check(log.index("--export-plans") < log.index("variable set"), out, log)

    def test_a_failed_export_changes_no_variable(self):
        # The first deploy of 1.2.5 over 1.2.4: the old server has no export, and nothing is rotated yet.
        rc, out, log = self.run_deploy(args=("--rotate-secret", "--rotate-token"), FAKE_EXPORT_FAIL="1")
        self.check(rc == 1 and "variable set" not in log and "up --ci" not in log, out, log)
        self.check("Nothing was deployed." in out and "Stopped early" not in out, out, log)

    @unittest.skipUnless(hasattr(os, "killpg"), "needs process groups")
    def test_ctrl_c_during_the_export_leaves_no_part_file(self):
        box = self.sandbox(True, None, {"FAKE_EXPORT_HANG": "1"})
        try:
            p = subprocess.Popen(
                [tds.BASH, box.script],
                env=box.env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                deadline = time.monotonic() + 30
                while "export-hang" not in box.log() and p.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertIn("export-hang", box.log())
                self.assertEqual(len([f for f in self.saved() if f.endswith(".part")]), 1)
                os.killpg(p.pid, signal.SIGINT)  # Ctrl-C reaches the whole foreground group
                out = p.communicate(timeout=30)[0].decode(errors="replace")
            finally:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGKILL)
                    p.wait()
            log = box.log()
            self.check(p.returncode != 0 and self.saved() == [], out, log)
            self.check("variable set" not in log and "up --ci" not in log, out, log)
        finally:
            box.close()

    def test_output_without_an_export_line_stops(self):
        rc, out, log = self.run_deploy(FAKE_EXPORT_OUT='{"format": "other"}\nhello\n')
        self.check(rc == 1 and "up --ci" not in log and self.saved() == [], out, log)

    def test_deploy_export_off_skips_it(self):
        rc, out, log = self.run_deploy(DEPLOY_EXPORT="OFF")
        self.check(
            rc == 0 and "--export-plans" not in log and "Plan export skipped (DEPLOY_EXPORT=off)." in out, out, log
        )
        self.check("up --ci" in log, out, log)

    def test_a_folder_inside_the_clone_is_refused(self):
        rc, out, log = self.run_deploy(export_dir="IN_CLONE", FAKE_EXPORT_OUT=export_line() + "\n")
        self.check(rc == 1 and "--export-plans" not in log and "up --ci" not in log, out, log)
        self.check("outside this clone" in out, out, log)


if __name__ == "__main__":
    unittest.main()
