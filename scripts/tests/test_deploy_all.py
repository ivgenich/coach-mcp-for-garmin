"""scripts/deploy-all.py: one command for the app, the worker and the scheduler. It runs the real deploy.sh in
test_deploy_guard.py's clone, with the fake Railway CLI, which here also keeps a list of deployments and answers for
ext/deploy_probe.py. No network and no real `railway`; every id and secret is made up at run time.
"""

import json
import os
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_deploy_guard as guard
import test_deploy_script as base

ROOT = base.ROOT
SECRET_VALUE = "postgresql-" + base.fake_secret()
URL = "https://coach.example.test"

# Wraps the fake CLI. FATES: {service: [status of its next deployments]} (default SUCCESS); a status "A>B" is A the
# first time it is asked for, then B. VERSIONS: {service: version its probe says}. Both are files, so a test can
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
    n = len(rows)
    rows.append({"service": service(), "id": "d%%d" %% n, "createdAt": "2026-12-22T10:%%02d:00Z" %% n, "status": status})
    save("deployments", rows)
    code = 1 if "--ci" in args and status != "SUCCESS" else code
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
        self.assertIn("the scheduler's new deployment ended as FAILED", out)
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
        self.assertIn("Stopped: the worker: it runs 9.9.8, not 9.9.9 (", out)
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


if __name__ == "__main__":
    unittest.main()
