"""Tests for scripts/deploy.sh's release check, pre-race freeze and deploy record.

Stdlib only; no network and no real `railway`: deploy.sh runs in test_deploy_script.py's sandbox (a
temporary git clone with the fake Railway CLI first on PATH). Each case builds its own git history:
commits, vX.Y.Z tags and an origin/main ref, as `git fetch` would leave them in a clone.

The race dates file and the deploy record live in a second temporary folder, outside the clone
(DEPLOY_RACE_DATES, DEPLOY_RECORD). Race dates are written relative to today. No case may find a
race date in the script's output or in the record.
"""

import datetime
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_deploy_script as base

FULL = "GARMIN_AUTH=full\nREPORT_TZ=Europe/London\nOWNER_SECRET=" + base.fake_secret() + "\n"
APP = base.SERVICE


class Clone:
    """One sandbox clone with private race dates and record files, run more than once."""

    def __init__(self, extra=None, history=()):
        self.box = base._Sandbox(FULL, {"FAKE_HC": "1", **(extra or {})}, release=False)
        self.root = self.box.root
        self.private = tempfile.mkdtemp(prefix="deploy-guard-private-")
        self.dates_path = os.path.join(self.private, "race-dates")
        self.record_path = os.path.join(self.private, "state", "deploys.log")
        self.box.env["DEPLOY_RACE_DATES"] = self.dates_path
        self.box.env["DEPLOY_RECORD"] = self.record_path
        self.dates = []
        if history:
            self._services(history)

    def _services(self, names):
        """Adds services named `names` to the fake project."""
        path = self.box.log_path + ".state"
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        for name in names:
            state["services"].append({"id": "s-" + name, "name": name})
        with open(path, "w", encoding="utf-8") as f:
            json.dump(state, f)

    def git(self, *args):
        base.sandbox_git(self.root, *args)

    def head(self):
        return subprocess.run(
            [base.GIT, "-C", self.root, "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()

    def commit(self, rel, text="changed\n"):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
        self.git("add", rel)
        self.git("commit", "-q", "-m", "change " + rel)
        return self.head()

    def release(self, tag, main=True):
        """Tags HEAD (annotated) and, with main, moves origin/main to it."""
        self.git("tag", "-a", "-m", tag, tag)
        if main:
            self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def races(self, *offsets, text=None):
        """Writes the dates file: one race `offset` days from today a line, or `text` as it is."""
        today = datetime.date.today()
        self.dates = [(today + datetime.timedelta(days=d)).isoformat() for d in offsets]
        body = text if text is not None else "# my races\n\n" + "".join(d + "  race\n" for d in self.dates)
        with open(self.dates_path, "w", encoding="utf-8") as f:
            f.write(body)

    def record(self):
        """The record's lines after its header, split at tabs."""
        if not os.path.exists(self.record_path):
            return []
        with open(self.record_path, encoding="utf-8") as f:
            text = f.read()
        return [line.split("\t") for line in text.splitlines() if line and not line.startswith("#")]

    def run(self, *args):
        """Runs deploy.sh; returns the exit status, stdout and stderr, and the fake CLI's log of this run."""
        before = len(self.box.log())
        p = subprocess.run(
            [base.BASH, self.box.script, *args],
            env=self.box.env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return p.returncode, p.stdout + p.stderr, self.box.log()[before:]

    def close(self):
        self.box.close()
        shutil.rmtree(self.private, ignore_errors=True)


@unittest.skipUnless(base.BASH and base.GIT, "needs bash and git on PATH")
class _Case(unittest.TestCase):
    maxDiff = None

    def clone(self, **kw):
        c = Clone(**kw)
        self.addCleanup(c.close)
        return c

    def check(self, cond, out, log, c=None):
        record = "" if c is None else "\nrecord:\n" + "\n".join("\t".join(r) for r in c.record())
        self.assertTrue(cond, "output:\n" + out[-2000:] + "\nlog:\n" + log[-1500:] + record)
        if c is not None:
            saved = ""
            if os.path.exists(c.record_path):
                with open(c.record_path, encoding="utf-8") as f:
                    saved = f.read()
            for date in c.dates:
                self.assertNotIn(date, out)
                self.assertNotIn(date, saved)


class ReleaseCheck(_Case):
    def test_a_release_on_main_deploys_and_is_recorded(self):
        c = self.clone()
        c.release("v9.9.9")
        rc, out, log = c.run()
        self.check(
            rc == 0 and "Release v9.9.9 (on origin/main)." in out and "up --ci --service " + APP in log, out, log
        )
        self.check("(v9.9.9, commit " in out, out, log)
        (line,) = c.record()
        self.assertEqual(line[1:], ["deployed", "p1", APP, c.head(), "v9.9.9", ""])
        self.assertRegex(line[0], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        # Only the owner can read the record and its folder.
        self.assertEqual(stat.S_IMODE(os.stat(c.record_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(c.record_path)).st_mode), 0o700)

    def test_a_commit_that_is_not_a_release_stops_before_any_railway_call(self):
        c = self.clone()
        c.release("v9.9.9")
        c.commit("ext/server.py")
        c.git("update-ref", "refs/remotes/origin/main", "HEAD")
        rc, out, log = c.run()
        self.check(
            rc == 1
            and "is not a release: no release tag (vX.Y.Z) points at it" in out
            and "--not-a-release" in out
            and "Nothing was changed." in out
            and log == ""
            and c.record() == [],
            out,
            log,
        )

    def test_not_a_release_deploys_with_the_flag_and_records_it(self):
        c = self.clone()
        c.release("v9.9.9")
        c.commit("ext/server.py")
        rc, out, log = c.run("--not-a-release")
        self.check(rc == 0 and "Deploying it anyway (--not-a-release)" in out and "up --ci" in log, out, log)
        self.check("(not a release, commit " in out, out, log)
        (line,) = c.record()
        self.assertEqual(line[4:6], [c.head(), "not-a-release"])

    def test_a_tag_that_is_not_on_origin_main_is_not_a_release(self):
        c = self.clone()
        c.release("v9.9.9")
        c.commit("ext/server.py")
        c.release("v9.9.10", main=False)  # tagged on a branch, never merged
        rc, out, log = c.run()
        self.check(rc == 1 and "its tag v9.9.10 is not on origin/main here" in out and log == "", out, log)

    def test_a_clone_without_origin_main_cannot_check(self):
        c = self.clone()
        c.release("v9.9.9", main=False)
        rc, out, log = c.run()
        self.check(rc == 1 and "no origin/main to check it against" in out and log == "", out, log)

    def test_only_a_plain_version_tag_counts(self):
        c = self.clone()
        for tag in ("v9.9.9-rc1", "9.9.9", "rc-9.9.9"):
            c.git("tag", tag)
        c.git("update-ref", "refs/remotes/origin/main", "HEAD")
        rc, out, log = c.run()
        self.check(rc == 1 and "no release tag (vX.Y.Z) points at it" in out and log == "", out, log)

    def test_a_lightweight_tag_is_not_a_release(self):
        """Releases get an annotated tag; a lightweight one is made by hand, by mistake."""
        c = self.clone()
        c.git("tag", "v9.9.9")
        c.git("update-ref", "refs/remotes/origin/main", "HEAD")
        rc, out, log = c.run()
        self.check(rc == 1 and "v9.9.9 is a lightweight tag" in out and log == "" and c.record() == [], out, log)
        # An annotated tag next to it is the release.
        c.git("tag", "-a", "-m", "v9.9.8", "v9.9.8")
        rc, out, log = c.run()
        self.check(rc == 0 and "Release v9.9.8 (on origin/main)." in out, out, log)

    def test_an_older_release_still_on_main_deploys(self):
        """A rollback: an older release is an ancestor of origin/main."""
        c = self.clone()
        c.release("v9.9.8")
        c.commit("ext/server.py")
        c.release("v9.9.9")
        c.git("checkout", "-q", "v9.9.8")
        rc, out, log = c.run()
        self.check(rc == 0 and "Release v9.9.8 (on origin/main)." in out and "up --ci" in log, out, log)

    def test_not_a_release_on_a_release_says_it_is_not_needed(self):
        c = self.clone()
        c.release("v9.9.9")
        rc, out, log = c.run("--not-a-release")
        self.check(rc == 0 and "--not-a-release is not needed" in out and c.record()[0][5] == "v9.9.9", out, log)


class PreRaceFreeze(_Case):
    def deployed(self, c, *args):
        rc, out, log = c.run(*args)
        self.check(rc == 0 and "up --ci" in log, out, log, c)
        return out

    def test_no_dates_file_means_no_guard_said_once(self):
        c = self.clone()
        c.release("v9.9.9")
        out = self.deployed(c)
        self.assertEqual(out.count("No race dates file"), 1, out)
        self.assertIn("the pre-race freeze is not checked", out)

    def test_a_far_race_is_off_and_the_date_is_never_shown(self):
        c = self.clone()
        c.release("v9.9.9")
        c.races(40, 200)
        out = self.deployed(c)
        self.assertIn("Pre-race freeze: off.", out)

    def test_the_window_is_ten_days_before_through_race_day(self):
        c = self.clone()
        c.release("v9.9.9")
        for offset in (0, 10):  # no deploy recorded yet: in the window that stops it
            with self.subTest(offset=offset):
                c.races(offset)
                rc, out, log = c.run()
                self.check(rc == 1 and "Pre-race freeze: on" in out and log == "", out, log, c)
                self.check("no deploy of " + APP + " is recorded on this computer" in out, out, log, c)
        for offset in (11, -1):
            with self.subTest(offset=offset):
                c.races(offset)
                self.assertIn("Pre-race freeze: off.", self.deployed(c))

    def test_in_the_freeze_docs_and_ci_changes_deploy_and_server_changes_stop(self):
        c = self.clone()
        c.release("v9.9.9")
        self.deployed(c)
        c.races(5)
        # Same commit again (a variable change, say): nothing differs.
        out = self.deployed(c)
        self.assertIn("Last deploy of " + APP + " recorded here: v9.9.9", out)
        for rel in (
            "docs/a.md",
            "recipes/r.md",
            "evals/e.py",
            "lab/l.py",
            ".github/workflows/ci.yml",
            "scripts/ci-checks.py",
            "scripts/cichecks/common.py",
            "scripts/split-check.py",
            "scripts/split_served.py",
            "scripts/tests/test_x.py",
            "ext/tests/test_y.py",
            "CHANGELOG.md",
        ):
            c.commit(rel)
        c.release("v9.9.10")
        out = self.deployed(c)
        self.assertIn("in docs, recipes, evals, lab or the CI files: allowed", out)
        served = c.head()
        for rel in ("ext/server.py", "Dockerfile", "config/enabled-tools.txt", "scripts/deploy-helper.sh"):
            c.commit(rel)
        c.commit("docs/b.md")
        c.release("v9.9.11")
        rc, out, log = c.run()
        self.check(
            rc == 1
            and "In the pre-race freeze: 4 file(s) outside docs" in out
            and all("      " + rel in out for rel in ("ext/server.py", "Dockerfile", "config/enabled-tools.txt"))
            and "docs/b.md" not in out
            and "--freeze-override" in out
            and log == "",
            out,
            log,
            c,
        )
        self.assertEqual(c.record()[-1][4], served)

    def test_a_rename_out_of_a_free_folder_counts(self):
        c = self.clone()
        c.commit("docs/tool.py")
        c.release("v9.9.9")
        self.deployed(c)
        c.races(3)
        os.makedirs(os.path.join(c.root, "ext"))
        c.git("mv", "docs/tool.py", "ext/tool.py")
        c.git("commit", "-q", "-m", "move")
        c.release("v9.9.10")
        rc, out, log = c.run()
        self.check(rc == 1 and "      ext/tool.py" in out and log == "", out, log, c)

    def test_the_override_deploys_and_records_the_reason(self):
        c = self.clone()
        c.release("v9.9.9")
        self.deployed(c)
        c.races(2)
        c.commit("ext/server.py")
        c.release("v9.9.10")
        out = self.deployed(c, "--freeze-override", "login fix,\tcannot\nwait ")
        self.assertIn("Freeze override, recorded in " + c.record_path + ": login fix, cannot wait", out)
        override, deployed = c.record()[-2:]
        self.assertEqual(override[1:], ["freeze-override", "p1", APP, c.head(), "v9.9.10", "login fix, cannot wait"])
        self.assertEqual(deployed[1:6], ["deployed", "p1", APP, c.head(), "v9.9.10"])
        # Override and record order: the override line is written before the upload.
        self.assertLess(c.record().index(override), c.record().index(deployed))

    def test_the_override_is_not_recorded_outside_the_freeze(self):
        c = self.clone()
        c.release("v9.9.9")
        out = self.deployed(c, "--freeze-override=not needed")
        self.assertIn("--freeze-override is not used outside the freeze", out)
        self.assertEqual([r[1] for r in c.record()], ["deployed"])

    def test_a_record_that_cannot_be_written_stops_an_override(self):
        c = self.clone()
        c.release("v9.9.9")
        c.races(1)
        c.box.env["DEPLOY_RECORD"] = os.devnull + "/deploys.log"
        rc, out, log = c.run("--freeze-override", "urgent")
        self.check(rc == 1 and "Could not record the freeze override" in out and log == "", out, log, c)

    def test_a_deploy_record_that_cannot_be_written_is_a_warning_outside_the_freeze(self):
        c = self.clone()
        c.release("v9.9.9")
        c.box.env["DEPLOY_RECORD"] = os.devnull + "/deploys.log"
        rc, out, log = c.run()
        self.check(rc == 0 and "Could not write the deploy record" in out and "up --ci" in log, out, log)

    def test_a_line_that_is_not_a_date_counts_as_in_the_freeze_and_is_never_shown(self):
        c = self.clone()
        c.release("v9.9.9")
        c.races(text="2027-13-45 secret race name\n")
        rc, out, log = c.run()
        self.check(rc == 1 and "a line in it is not a date" in out and "secret race name" not in out, out, log, c)
        self.assertNotIn("2027-13-45", out)
        rc, out, log = c.run("--freeze-override", "dates file broken")
        self.check(rc == 0 and "up --ci" in log, out, log, c)

    def test_a_file_without_dates_means_no_guard(self):
        c = self.clone()
        c.release("v9.9.9")
        c.races(text="# no races this year\n\n")
        out = self.deployed(c)
        self.assertIn("The race dates file names no date: the pre-race freeze is not checked.", out)

    def test_a_dates_file_inside_the_clone_is_refused(self):
        c = self.clone()
        c.release("v9.9.9")
        inside = os.path.join(c.root, "notes", "race-dates")
        os.makedirs(os.path.dirname(inside))
        with open(inside, "w", encoding="utf-8") as f:
            f.write("2099-01-01\n")
        c.box.env["DEPLOY_RACE_DATES"] = inside
        rc, out, log = c.run()
        self.check(rc == 1 and "inside this clone" in out and "2099" not in out and log == "", out, log)

    def test_a_last_deploy_that_is_not_in_this_clone_stops_in_the_freeze(self):
        c = self.clone()
        c.release("v9.9.9")
        os.makedirs(os.path.dirname(c.record_path))
        with open(c.record_path, "w", encoding="utf-8") as f:
            f.write("2026-01-01T00:00:00Z\tdeployed\tp1\t%s\t%s\tv0.0.1\t\n" % (APP, "ab" * 20))
        c.races(4)
        rc, out, log = c.run()
        self.check(rc == 1 and "is not in this clone (git fetch origin)" in out and log == "", out, log, c)

    def test_another_projects_or_services_record_does_not_count(self):
        c = self.clone()
        c.release("v9.9.9")
        os.makedirs(os.path.dirname(c.record_path))
        with open(c.record_path, "w", encoding="utf-8") as f:
            f.write("2026-01-01T00:00:00Z\tdeployed\tp-other\t%s\t%s\tv9.9.9\t\n" % (APP, c.head()))
            f.write("2026-01-01T00:00:00Z\tdeployed\tp1\tworker\t%s\tv9.9.9\t\n" % c.head())
        c.races(4)
        rc, out, log = c.run()
        self.check(rc == 1 and "no deploy of " + APP + " is recorded" in out, out, log, c)

    def test_a_first_deploy_is_not_checked(self):
        c = self.clone(extra={"FAKE_UNLINKED": "1", "GARMIN_AUTH": "full", "REPORT_TZ": "Europe/London"})
        c.release("v9.9.9")
        c.races(1)
        out = self.deployed(c)
        self.assertIn("Not checked: the " + APP + " service is new", out)
        self.assertEqual(c.record()[0][2:4], ["p-new", APP])

    def test_the_script_never_reads_the_dates_but_through_the_checker(self):
        """The dates file is opened in one place, whose errors go nowhere."""
        with open(base.DEPLOY, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(text.count('"$RACE_DATES"'), 1)
        self.assertRegex(text, r"""' "\$RACE_DATES" "\$REPO_DIR" "\$FREEZE_DAYS" 2>/dev/null\n""")


class HistoryServices(_Case):
    def test_worker_and_scheduler_deploy_the_commit_and_are_recorded_apart(self):
        c = self.clone(history=("worker", "scheduler"))
        c.release("v9.9.9")
        rc, out, log = c.run("--worker")
        self.check(
            rc == 0 and "up --ci --service worker --path-as-root " in log and "variable set" not in log, out, log
        )
        self.check("Release v9.9.9" in out and "worker deployment as live (v9.9.9" in out, out, log)
        rc, out, log = c.run("--scheduler")
        self.check(rc == 0 and "up --detach --service scheduler --path-as-root " in log, out, log)
        self.assertEqual([r[3] for r in c.record()], ["worker", "scheduler"])
        self.assertEqual({r[5] for r in c.record()}, {"v9.9.9"})

    def test_each_service_has_its_own_freeze_check(self):
        c = self.clone(history=("worker", "scheduler"))
        c.release("v9.9.9")
        rc, out, log = c.run()  # the app only
        self.check(rc == 0, out, log)
        c.races(6)
        rc, out, log = c.run("--worker")
        self.check(rc == 1 and "no deploy of worker is recorded" in out and log == "", out, log, c)
        rc, out, log = c.run("--worker", "--freeze-override", "first worker deploy")
        self.check(rc == 0 and "up --ci --service worker" in log, out, log, c)
        self.assertEqual(
            [r[1:4] for r in c.record()][-2:], [["freeze-override", "p1", "worker"], ["deployed", "p1", "worker"]]
        )

    def test_the_release_check_covers_them(self):
        c = self.clone(history=("worker",))
        c.release("v9.9.9")
        c.commit("ext/worker.py")
        rc, out, log = c.run("--worker")
        self.check(rc == 1 and "is not a release" in out and log == "", out, log)

    def test_a_missing_service_or_link_stops(self):
        c = self.clone()
        c.release("v9.9.9")
        rc, out, log = c.run("--scheduler")
        self.check(rc == 1 and "no service named scheduler" in out and "up " not in log, out, log)
        c = self.clone(extra={"FAKE_UNLINKED": "1"})
        c.release("v9.9.9")
        rc, out, log = c.run("--worker")
        self.check(rc == 1 and "not linked to a Railway project" in out and "up " not in log, out, log)

    def test_the_service_names_can_be_changed(self):
        """DEPLOY_WORKER_SERVICE and DEPLOY_SCHEDULER_SERVICE name the services, as DEPLOY_SERVICE names the app."""
        c = self.clone(history=("worker", "scheduler", "coach-mcp-worker", "coach-mcp-scheduler"))
        c.release("v9.9.9")
        c.box.env["DEPLOY_WORKER_SERVICE"] = "coach-mcp-worker"
        c.box.env["DEPLOY_SCHEDULER_SERVICE"] = "coach-mcp-scheduler"
        rc, out, log = c.run("--worker")
        self.check(rc == 0 and "up --ci --service coach-mcp-worker --path-as-root " in log, out, log)
        self.check("Service: coach-mcp-worker" in out and "--service worker " not in log, out, log)
        rc, out, log = c.run("--scheduler")
        self.check(rc == 0 and "up --detach --service coach-mcp-scheduler --path-as-root " in log, out, log)
        self.assertEqual([r[3] for r in c.record()], ["coach-mcp-worker", "coach-mcp-scheduler"])
        # The freeze looks up each service's deploys by its own name.
        c.commit("ext/worker.py")
        c.release("v9.9.10")
        c.races(3)
        rc, out, log = c.run("--worker")
        self.check(
            rc == 1 and "Last deploy of coach-mcp-worker recorded here: v9.9.9" in out and log == "", out, log, c
        )
        # Without the variables the defaults count again: worker and scheduler.
        del c.box.env["DEPLOY_WORKER_SERVICE"], c.box.env["DEPLOY_SCHEDULER_SERVICE"]
        rc, out, log = c.run("--worker")
        self.check(rc == 1 and "no deploy of worker is recorded" in out and log == "", out, log, c)

    def test_a_missing_service_names_the_variable(self):
        c = self.clone(history=("coach-mcp-worker",))
        c.release("v9.9.9")
        for args, var, name in (
            (("--worker",), "DEPLOY_WORKER_SERVICE", "worker"),
            (("--scheduler",), "DEPLOY_SCHEDULER_SERVICE", "scheduler"),
        ):
            with self.subTest(var=var):
                rc, out, log = c.run(*args)
                self.check(
                    rc == 1
                    and "no service named " + name + "." in out
                    and "re-run with " + var + "='<its name>' in front" in out
                    and "up " not in log
                    and c.record() == [],
                    out,
                    log,
                )
        c.box.env["DEPLOY_SCHEDULER_SERVICE"] = "coach-mcp-scheduler"
        rc, out, log = c.run("--scheduler")
        self.check(rc == 1 and "no service named coach-mcp-scheduler." in out and "up " not in log, out, log)


class ExportAfterTheGuards(_Case):
    """The plan export (1.2.5, with HISTORY_SEARCH=on) runs only after the release check and the pre-race
    freeze passed: a deploy they refuse calls no `railway ssh ... --export-plans`."""

    def history_clone(self):
        c = self.clone()
        with open(c.box.env["FAKE_VARS"], "a", encoding="utf-8") as f:
            f.write("HISTORY_SEARCH=on\n")
        c.box.env["DEPLOY_EXPORT_DIR"] = os.path.join(c.private, "exports")
        return c

    def test_a_refused_deploy_exports_nothing(self):
        c = self.history_clone()
        rc, out, log = c.run()
        self.check(rc == 1 and "is not a release" in out and "--export-plans" not in log, out, log, c)
        c.release("v9.9.9")
        # Past the checks the export runs (the fake server has none, so without a terminal it stops).
        rc, out, log = c.run()
        self.check(rc == 1 and "--export-plans" in log and "The plan export did not work" in out, out, log, c)
        c.box.env["DEPLOY_EXPORT"] = "off"
        rc, out, log = c.run()  # the record now knows v9.9.9
        self.check(rc == 0 and "up --ci" in log and "--export-plans" not in log, out, log, c)
        del c.box.env["DEPLOY_EXPORT"]
        c.commit("ext/server.py")
        c.release("v9.9.10")
        c.races(3)
        rc, out, log = c.run()
        self.check(rc == 1 and "In the pre-race freeze" in out and "--export-plans" not in log, out, log, c)


class Staging(_Case):
    def test_a_tar_that_stops_reading_early_does_not_fail_the_copy(self):
        """bsdtar may exit 0 at the archive's end marker while git still writes the padding.

        git then dies of SIGPIPE, which pipefail took for a failed copy ("disk full?"), at random.
        This tar stops reading after 10 KB of a 2 MB archive, so the race always happens.
        """
        c = self.clone(history=("worker",))
        c.commit("big.txt", "a" * (2 * 1024 * 1024))
        c.release("v9.9.9")
        tar = os.path.join(c.root, "bin", "tar")
        with open(tar, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nhead -c 10240 >/dev/null\nexit 0\n")
        os.chmod(tar, 0o755)
        for args, up in (((), "up --ci --service " + APP), (("--worker",), "up --ci --service worker")):
            with self.subTest(args=args):
                rc, out, log = c.run(*args)
                self.check(rc == 0 and "Could not unpack" not in out and up in log, out, log)


class Arguments(_Case):
    def test_wrong_combinations_print_the_usage(self):
        c = self.clone()
        for args in (
            ("--worker", "--scheduler"),
            ("--worker", "--rotate-token"),
            ("--scheduler", "--set-garmin-key"),
            ("--freeze-override",),
            ("--freeze-override", "  \t "),
            ("--freeze-override=",),
            ("--release",),
        ):
            with self.subTest(args=args):
                rc, out, log = c.run(*args)
                self.check(rc == 2 and "usage:" in out and log == "", out, log)

    def test_a_bad_service_name_is_refused_before_any_railway_call(self):
        c = self.clone(history=("worker", "scheduler"))
        c.release("v9.9.9")
        for var, args in (
            ("DEPLOY_SERVICE", ()),
            ("DEPLOY_WORKER_SERVICE", ("--worker",)),
            ("DEPLOY_SCHEDULER_SERVICE", ("--scheduler",)),
        ):
            for bad in ("-zq", "--service", "zq\tb", "zq\nb", " zq", "zq ", "\x1b[31mzq", "zq" * 51):
                with self.subTest(var=var, bad=bad):
                    c.box.env[var] = bad
                    rc, out, log = c.run(*args)
                    self.check(
                        rc == 1
                        and var + " is not a usable Railway service name" in out
                        and "Nothing was changed." in out
                        and log == ""
                        and c.record() == [],
                        out,
                        log,
                    )
                    self.assertNotIn("zq", out)  # a refused name is never shown
            del c.box.env[var]
        # An empty variable is the default name, and a long but fine one passes the check.
        c.box.env["DEPLOY_WORKER_SERVICE"] = ""
        rc, out, log = c.run("--worker")
        self.check(rc == 0 and "up --ci --service worker " in log, out, log)
        c.box.env["DEPLOY_WORKER_SERVICE"] = "w" * 100
        rc, out, log = c.run("--worker")
        self.check(rc == 1 and "no service named " + "w" * 100 + "." in out and "up " not in log, out, log)

    def test_a_history_service_named_like_the_app_is_refused(self):
        c = self.clone(history=("worker", "scheduler"))
        c.release("v9.9.9")
        for var, flag in (("DEPLOY_WORKER_SERVICE", "--worker"), ("DEPLOY_SCHEDULER_SERVICE", "--scheduler")):
            with self.subTest(var=var):
                c.box.env[var] = APP
                before = c.record()
                rc, out, log = c.run(flag)
                self.check(
                    rc == 1 and var + " names the app's service" in out and log == "" and c.record() == before, out, log
                )
                # The app's own deploy does not use the variable.
                rc, out, log = c.run()
                self.check(rc == 0 and "up --ci --service " + APP in log, out, log)
                del c.box.env[var]

    def test_the_header_names_every_new_flag_and_variable(self):
        with open(base.DEPLOY, encoding="utf-8") as f:
            head = f.read().split("set -euo pipefail", 1)[0]
        for word in (
            "--worker",
            "--scheduler",
            "--not-a-release",
            "--freeze-override",
            "DEPLOY_RACE_DATES",
            "DEPLOY_RECORD",
            "DEPLOY_WORKER_SERVICE",
            "DEPLOY_SCHEDULER_SERVICE",
        ):
            with self.subTest(word=word):
                self.assertIn(word, head)
        self.assertTrue(re.search(r"10 days before a race", head.replace("\n# ", " ")))


if __name__ == "__main__":
    unittest.main()
