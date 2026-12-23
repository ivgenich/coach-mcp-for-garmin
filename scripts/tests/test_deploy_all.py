"""scripts/deploy-all.py: one command for the app, the worker and the scheduler. It runs the real deploy.sh in
test_deploy_guard.py's clone, with the fake Railway CLI, which here also keeps a list of deployments and answers for
ext/deploy_probe.py. No network and no real `railway`; every id and secret is made up at run time.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_deploy_guard as guard
import test_deploy_script as base

ROOT = base.ROOT
SECRET_VALUE = "postgresql-" + base.fake_secret()
URL = "https://coach.example.test"

# Wraps the fake CLI. FATES: {service: [status of its next deployments]} (default SUCCESS); a status "A>B" is A the
# first time it is asked for, then B; with "!" in front, `railway up --ci` says all the same that it went live. As on
# Railway, a deployment that goes live removes the older ones. VERSIONS: {service: version its probe says}. Both are files, so a test can
# change them between two runs.
WRAPPER = (
    r"""#!/usr/bin/env python3
import json, os, subprocess, sys
args, box = sys.argv[1:], os.environ["FAKE_BOX"]
def load(name, default):
    path = os.path.join(box, name)
    return json.load(open(path)) if os.path.exists(path) else default
def save(name, data):
    with open(os.path.join(box, name), "w") as f:
        json.dump(data, f)
def service():
    return args[args.index("--service") + 1]
rows = load("deployments", [])
if args[:2] == ["deployment", "list"]:
    mine = [r for r in rows if r["service"] == service()]
    print(json.dumps([{k: r[k] for k in ("id", "createdAt")} | {"status": r["status"].split(">")[0], "meta": {"x": os.environ["FAKE_PRIVATE"]}} for r in reversed(mine)]))
    for r in mine[-1:]:
        r["status"] = r["status"].split(">")[-1]
    save("deployments", rows)
    sys.exit(0)
if args[0] == "ssh" and args[-1].endswith("deploy_probe.py"):
    print("Connected\r")
    print(json.dumps({"probe": "coach-mcp", "version": load("versions", {}).get(service(), "9.9.9"),
                      "schema": load("schema", [8, 8]), "url": "%s" if service() == "coach-mcp-for-garmin" else None}) + "\r")
    sys.exit(0)
code = subprocess.call([os.path.join(os.path.dirname(os.path.abspath(__file__)), "railway-real")] + args)
if args[0] == "up" and args[1] != "--help":
    fates = load("fates", {})
    status = (fates.get(service()) or ["SUCCESS"]).pop(0)
    save("fates", fates)
    lies, status = status.startswith("!"), status.lstrip("!")
    n = len(rows)
    for r in rows:
        if r["service"] == service() and status in ("SUCCESS", "CRASHED", "COMPLETED", "SUCCESS>CRASHED"):
            r["status"] = "REMOVED"
    rows.append({"service": service(), "id": "d%%d" %% n, "createdAt": "2026-12-22T10:%%02d:00Z" %% n, "status": status})
    save("deployments", rows)
    code = 1 if "--ci" in args and not lies and not status.startswith("SUCCESS") else code
sys.exit(code)
"""
    % URL
)

CONNECTOR = '#!/bin/bash\necho "PASS: $1/healthz"\nif [ -e "$FAKE_BOX/outside-fails" ]; then echo "FAIL: GET $1/readyz returned 503"; exit 1; fi\n'


@unittest.skipUnless(base.BASH and base.GIT, "needs bash and git on PATH")
class DeployAll(unittest.TestCase):
    def setUp(self):
        self.clone = guard.Clone(history=("worker", "scheduler"))
        self.addCleanup(self.clone.close)
        self.box = self.clone.private
        real = os.path.join(self.clone.root, "bin", "railway")
        os.rename(real, real + "-real")
        with open(real, "w", encoding="utf-8") as f:
            f.write(WRAPPER)
        os.chmod(real, 0o755)
        with open(os.path.join(ROOT, "scripts", "deploy-all.py"), encoding="utf-8") as f:
            self.clone.commit("scripts/deploy-all.py", f.read())
        self.clone.commit("scripts/test-connector.sh", CONNECTOR)
        self.clone.commit("ext/version.py", 'VERSION = "9.9.8"\n')
        self.clone.release("v9.9.8")
        self.put("versions", {"coach-mcp-for-garmin": "9.9.8", "worker": "9.9.8"})

    def put(self, name, data):
        with open(os.path.join(self.box, name), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def next_release(self):
        """v9.9.8 is out on all three; v9.9.9 is checked out."""
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        path = os.path.join(self.clone.root, "ext", "version.py")
        with open(path, "w", encoding="utf-8") as f:
            f.write('VERSION = "9.9.9"\n')
        self.clone.git("commit", "-qam", "next")
        self.clone.release("v9.9.9")
        self.put("versions", {})
        os.unlink(self.clone.box.log_path)

    def run_it(self, *args, **env):
        p = subprocess.run(
            [sys.executable, "-B", os.path.join(self.clone.root, "scripts", "deploy-all.py"), *args],
            env={
                **self.clone.box.env,
                "FAKE_BOX": self.box,
                "FAKE_PRIVATE": SECRET_VALUE,
                "DEPLOY_WAIT_S": "2",
                "DEPLOY_CHECK_S": "0",
                **env,
            },
            cwd=self.box,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )
        out = p.stdout + p.stderr
        self.assertNotIn(SECRET_VALUE, out)
        self.assertNotIn("Traceback", out)
        for line in guard.FULL.splitlines():
            if line.startswith("OWNER_SECRET="):
                self.assertNotIn(line.split("=", 1)[1], out)
        return p.returncode, out

    def ups(self):
        """The services uploaded since the last call to next_release(), in order."""
        return re.findall(r"^up --(?:ci|detach) --service (\S+)", self.clone.box.log(), re.M)

    def test_all_three_in_order_then_nothing_twice(self):
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.ups(), ["coach-mcp-for-garmin", "worker", "scheduler"])
        self.assertIn("All three services are on 9.9.8:", out)
        self.assertEqual(len(re.findall(r"v9\.9\.8 \([0-9a-f]{12}\)\s+newest deployment: success", out)), 3, out)
        self.assertIn("runs 9.9.8, migration 8, answers from outside", out)
        self.assertNotIn(URL, out.split("=== checks")[1])
        rc, out = self.run_it()
        self.assertEqual((rc, len(self.ups())), (0, 3), out)
        self.assertEqual(out.count("deployed from this commit already"), 3)

    def test_the_worker_fails_and_the_next_run_goes_on_there(self):
        self.next_release()
        self.put("fates", {"worker": ["FAILED"]})
        rc, out = self.run_it()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.ups(), ["coach-mcp-for-garmin", "worker"], "the scheduler is not touched")
        said = out.split("Stopped: ")[1]
        self.assertRegex(said, r"app +v9\.9\.9 .*\n +worker +v9\.9\.8 .*failed.*\n +scheduler +v9\.9\.8 ")
        self.assertIn("\n  python3 scripts/deploy-all.py\n", said)
        self.assertTrue(said.endswith("\n  git checkout v9.9.8\n  ./scripts/deploy.sh\n"), said)
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.ups(), ["coach-mcp-for-garmin", "worker", "worker", "scheduler"])

    def test_a_scheduler_build_that_fails_is_not_left_in_the_record(self):
        self.next_release()
        self.put("fates", {"scheduler": ["BUILDING>FAILED"]})
        rc, out = self.run_it()
        self.assertEqual(rc, 1, out)
        self.assertIn("the scheduler's new deployment is FAILED", out)
        self.assertRegex(out.split("Stopped: ")[1], r"scheduler +v9\.9\.8 ")
        self.assertTrue(
            out.endswith("  git checkout v9.9.8\n  ./scripts/deploy.sh\n  ./scripts/deploy.sh --worker\n"), out
        )
        # deploy.sh reads the record the same way, so the freeze compares with what really runs.
        self.put("fates", {"scheduler": ["DEPLOYING>SUCCESS"]})
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        self.assertIn("Last deploy of scheduler recorded here: v9.9.8", out)
        self.assertEqual(self.ups()[-2:], ["scheduler", "scheduler"])

    def test_a_slow_scheduler_is_waited_for_by_the_next_run(self):
        self.next_release()
        self.put("fates", {"scheduler": ["BUILDING"]})
        rc, out = self.run_it()
        self.assertEqual(rc, 1, out)
        self.assertIn("is not live after 2 s (building)", out)
        with open(os.path.join(self.box, "deployments"), encoding="utf-8") as f:
            rows = json.load(f)
        rows[-1]["status"] = "SUCCESS"
        self.put("deployments", rows)
        rc, out = self.run_it()
        self.assertEqual((rc, len(self.ups())), (0, 3), out)

    def test_the_checks_after_the_deploys(self):
        self.next_release()
        self.put("versions", {"worker": "9.9.8"})
        rc, out = self.run_it()
        self.assertEqual(rc, 1, out)
        self.assertIn("Stopped: the worker: it runs 9.9.8, not 9.9.9.", out)
        self.assertIn("  ./scripts/deploy.sh --scheduler\n", out)
        self.put("versions", {})
        for schema, words in (([7, 8], "migration 7, not yet 8"), ([None, 8], "database does not answer")):
            self.put("schema", schema)
            self.assertIn(words, self.run_it()[1])
        self.put("schema", None)  # history search is off
        self.assertEqual(self.run_it()[0], 0)
        self.put("outside-fails", 1)
        rc, out = self.run_it()
        self.assertEqual(rc, 1)
        self.assertIn("from outside: FAIL: GET <server>/readyz returned 503", out)
        self.assertNotIn(URL, out)
        self.assertEqual(len(self.ups()), 3, "a check that fails deploys nothing again")

    def test_a_deploy_during_a_rate_limit_says_wait_and_how_to_go_on(self):
        with open(os.path.join(base.ROOT, "scripts", "test-connector.sh"), encoding="utf-8") as f:
            real = f.read()
        self.next_release()
        # The real script, with a curl that answers only /readyz: 503, the login is being tried again.
        curl = """curl() { local out= a; while [ $# -gt 0 ]; do a=$1; shift; [ "$a" = -o ] && { out=$1; shift; }; done
  case "$a" in */readyz) echo '{"status":"failed","garmin_login":"retrying"}' >"$out"; printf 503 ;; */healthz) printf 200 ;; *) printf 000 ;; esac; }
"""
        self.clone.commit("scripts/test-connector.sh", real.replace("set -u\n", "set -u\n" + curl, 1))
        rc, out = self.run_it("--not-a-release")
        self.assertEqual(rc, 1, out)
        self.assertIn("from outside: FAIL: GET /readyz returned 503: Garmin did not answer the server's login", out)
        self.assertIn("run this again", out)
        self.assertIn("python3 scripts/deploy-all.py", out.split("To go on")[1])
        self.assertNotIn("garmin-mcp-auth", out.split("Stopped:")[1])

    def redeploy(self, service, status="SUCCESS"):
        """The owner redeploys the version before from the dashboard, which no record sees."""
        with open(os.path.join(self.box, "deployments"), encoding="utf-8") as f:
            rows = json.load(f)
        for row in rows:
            row["status"] = "REMOVED" if row["service"] == service else row["status"]
        n = len(rows)
        rows.append({"service": service, "id": f"dash{n}", "createdAt": f"2026-12-22T10:{n:02d}:00Z", "status": status})
        self.put("deployments", rows)

    def test_a_crash_is_never_the_old_version_still_running(self):
        # "!": it was live, deploy.sh recorded it, and then it crashed; else deploy.sh itself failed.
        for target, service in (("app", "coach-mcp-for-garmin"), ("worker", "worker")):
            for fate in ("!CRASHED", "CRASHED"):
                with self.subTest(target=target, fate=fate):
                    self.setUp()
                    self.next_release()
                    self.put("fates", {service: [fate]})
                    rc, out = self.run_it()
                    self.assertEqual(rc, 1, out)
                    said = out.split("Stopped: ")[1]
                    status = fate.lstrip("!").lower()
                    self.assertRegex(said, rf"\n  {target} +not known, perhaps nothing \({status}\)")
                    self.assertNotIn("Nothing to go back from", said)
                    flags = "" if target == "app" else " --worker"
                    self.assertTrue(said.endswith(f"\n  ./scripts/deploy.sh{flags}\n"), said)
                    self.assertIn("\n  git checkout v9.9.8\n  ./scripts/deploy.sh\n", said)
        self.assertEqual(self.run_it()[0], 0, "the next run deploys it again")

    def test_a_build_that_fails_leaves_the_old_version(self):
        for target, service in (("app", "coach-mcp-for-garmin"), ("worker", "worker")):
            with self.subTest(target=target):
                self.setUp()
                self.next_release()
                self.put("fates", {service: ["FAILED"]})
                said = self.run_it()[1].split("Stopped: ")[1]
                self.assertRegex(said, rf"\n  {target} +v9\.9\.8 .*failed")
                self.assertEqual("Nothing to go back from" in said, target == "app")

    def test_a_dashboard_rollback_is_never_called_this_version(self):
        self.next_release()
        self.assertEqual(self.run_it()[0], 0)
        for service in ("scheduler", "worker"):
            self.redeploy(service)
            sent = len(self.ups())
            rc, out = self.run_it()
            self.assertEqual((rc, self.ups()[sent:]), (0, [service]), out)
        self.redeploy("scheduler")
        self.put("fates", {"scheduler": ["FAILED"]})
        rc, out = self.run_it()
        self.assertEqual(rc, 1)
        self.assertRegex(out.split("Stopped: ")[1], r"scheduler +not known \(a deployment this record does not have\)")

    def test_going_back_in_the_freeze(self):
        self.next_release()
        self.clone.races(5)
        self.put("fates", {"worker": ["FAILED"]})
        rc, out = self.run_it("--freeze-override", "login fix, now")
        self.assertEqual(rc, 1, out)
        lines = out.split("Roll back):\n")[1].splitlines()
        self.assertEqual(lines[0], "  git checkout v9.9.8")
        self.assertEqual(lines[1], "  ./scripts/deploy.sh --freeze-override 'go back from 9.9.9'")
        self.assertIn("override the pre-race freeze", lines[2])
        self.clone.git("checkout", "-q", "v9.9.8")
        env = {**self.clone.box.env, "FAKE_BOX": self.box, "FAKE_PRIVATE": SECRET_VALUE}
        done = subprocess.run(["bash", "-c", lines[1]], cwd=self.clone.root, env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_an_override_that_was_not_needed_is_not_passed_on(self):
        self.next_release()
        self.put("fates", {"worker": ["FAILED"]})
        out = self.run_it("--freeze-override", "just in case")[1]
        self.assertTrue(out.endswith("\n  git checkout v9.9.8\n  ./scripts/deploy.sh\n"), out)

    def test_a_scheduler_that_has_finished_is_fine_and_an_app_is_not(self):
        self.next_release()
        self.put("fates", {"scheduler": ['BUILDING>Other("COMPLETED")']})
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        self.assertIn("newest deployment: completed", out)
        self.redeploy("worker")
        self.put("fates", {"worker": ["!COMPLETED"]})
        rc, out = self.run_it()
        self.assertEqual(rc, 1, out)
        self.assertRegex(out.split("Stopped: ")[1], r"worker +not known, perhaps nothing \(completed\)")

    def test_a_crash_during_the_checks_is_no_success(self):
        self.next_release()
        self.put("fates", {"scheduler": ["SUCCESS>CRASHED"]})
        rc, out = self.run_it()
        self.assertEqual(rc, 1, out)
        self.assertIn("Stopped: the scheduler changed during the checks: its newest deployment is crashed", out)
        self.assertNotIn("All three services are on", out)

    def test_the_address_in_its_own_lines(self):
        rc, out = self.run_it()
        self.assertEqual(rc, 0)
        self.assertIn("Service URL", out.split("=== checks")[0], "deploy.sh's own output, as the docstring says")
        self.assertNotIn("up.railway.app", out.split("=== checks")[1])
        with open(os.path.join(ROOT, "docs", "history-worker.md"), encoding="utf-8") as f:
            self.assertIn("deploy.sh's own output names that address", " ".join(f.read().split()))

    def test_deploy_shs_own_stops_hold(self):
        self.clone.commit("ext/version.py", "# not a release\n")
        rc, out = self.run_it()
        self.assertEqual((rc, self.ups()), (1, []), out)
        self.assertIn("is not a release", out)
        self.assertIn("Nothing to go back from", out)
        self.clone.races(5)
        rc, out = self.run_it("--not-a-release")
        self.assertEqual((rc, self.ups()), (1, []), out)
        self.assertIn("In the pre-race freeze", out)
        self.assertIn("python3 scripts/deploy-all.py --not-a-release\n", out)
        rc, out = self.run_it("--not-a-release", "--freeze-override", "login fix, now")
        self.assertEqual((rc, len(self.ups())), (0, 3), out)
        with open(self.clone.record_path, encoding="utf-8") as f:
            self.assertEqual(f.read().count("\tlogin fix, now\n"), 3)

    def test_a_missing_service_stops_it_before_anything_changes(self):
        rc, out = self.run_it(DEPLOY_WORKER_SERVICE="my worker")
        self.assertEqual((rc, self.ups()), (1, []), out)
        self.assertIn("no service named my worker (set DEPLOY_WORKER_SERVICE)", out)
        self.assertIn("Nothing was changed.", out)
        self.assertIn("are the same", self.run_it(DEPLOY_WORKER_SERVICE="scheduler")[1])


def load_script():
    spec = importlib.util.spec_from_file_location(
        "deploy_all_under_test", os.path.join(ROOT, "scripts", "deploy-all.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Interrupted(unittest.TestCase):
    """Two ways the script's own child ends early, with the script loaded here and no clone: nothing is run."""

    def setUp(self):
        self.script = load_script()
        self.deploy = object.__new__(self.script.Deploy)  # no git, no Railway CLI
        self.deploy.passed_on, self.deploy.commit = [], "c" * 40
        self.deploy.services = [self.script.Service(*row) for row in self.script.TARGETS]
        self.deploy.record = mock.Mock(**{"deploys.return_value": []})

    def test_ctrl_c_during_the_upload_puts_the_service_on_the_way_back(self):
        app, worker, _scheduler = self.deploy.services
        with (
            mock.patch.object(self.script.Service, "newest", return_value=("d0", "SUCCESS")),
            mock.patch.object(self.script.subprocess, "run", side_effect=KeyboardInterrupt) as ran,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.deploy.one(app)
        self.assertEqual(ran.call_args.args[0][:2], ["bash", os.path.join(ROOT, "scripts", "deploy.sh")])
        self.assertTrue(app.tried)
        self.assertEqual((self.deploy.to_go_back(app), self.deploy.to_go_back(worker)), (True, False))
        self.assertEqual(len(self.deploy.way_back()), 1)  # the app's line, and none for a service not reached

    def test_a_connector_test_that_hangs_is_a_plain_stop(self):
        self.script.OUTSIDE_TIMEOUT_S = 7
        late = subprocess.TimeoutExpired(["bash"], 7)
        with (
            mock.patch.object(self.script.subprocess, "run", side_effect=late) as ran,
            self.assertRaises(self.script.Stop) as stop,
        ):
            self.deploy.check_outside(URL)
        self.assertEqual(ran.call_args.kwargs["timeout"], 7)
        self.assertEqual(str(stop.exception), "from outside: the connector test did not answer in 7 s")
        self.assertIsNone(stop.exception.__cause__)
        self.assertTrue(stop.exception.__suppress_context__)
        self.assertEqual(self.deploy.services[0].checked, "")
        self.assertEqual(load_script().OUTSIDE_TIMEOUT_S, 300)


if __name__ == "__main__":
    unittest.main()
