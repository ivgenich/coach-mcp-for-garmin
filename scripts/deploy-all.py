#!/usr/bin/env python3
"""Deploy one commit to all three Railway services, the app, the worker and the scheduler, and check the result.

    git checkout vX.Y.Z && python3 scripts/deploy-all.py
        --not-a-release, --freeze-override "reason"    passed on to deploy.sh

It runs scripts/deploy.sh for each service in that order, so deploy.sh's own checks hold: the release check, the
pre-race freeze, the export before the app's upload, the deploy record. After each one it waits until Railway says
that the new deployment is live. Then it checks that the app and the worker run this commit's version, that the
database has its migrations, and that the server answers from outside (scripts/test-connector.sh). The scheduler
runs once a day and exits, so nothing can be asked there: for it, the new deployment being live is the check.

It stops at the first failure and says which service runs what, how to go on and how to go back. Run it again to go
on: a service whose last recorded deploy is this commit, and which is live, is not deployed again.

The names come from DEPLOY_SERVICE, DEPLOY_WORKER_SERVICE and DEPLOY_SCHEDULER_SERVICE, as for deploy.sh. No
variable of a service is read or printed; the server's address is shown as <server>. DEPLOY_WAIT_S (default 900) is
how long it waits for one deployment, DEPLOY_CHECK_S (default 240) for the checks.

Exit code 0: all three are live and checked. 1: stopped, with the reason. 2: usage.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = "/opt/garmin-ext/deploy_probe.py"
TARGETS = (
    ("app", "DEPLOY_SERVICE", "coach-mcp-for-garmin", ()),
    ("worker", "DEPLOY_WORKER_SERVICE", "worker", ("--worker",)),
    ("scheduler", "DEPLOY_SCHEDULER_SERVICE", "scheduler", ("--scheduler",)),
)
LIVE = ("SUCCESS", "SLEEPING")
ENDED = ("FAILED", "CRASHED", "REMOVED", "REMOVING", "SKIPPED")
UNDONE = "deploy-failed"  # deploy.sh's last_deploy reads it too: the deploy recorded before it never went live


class Stop(Exception):
    """Why it stops, in words for the owner."""


def seconds(name, default):
    value = os.environ.get(name, "")
    return int(value) if re.fullmatch(r"[0-9]{1,5}", value) else default


def run(*command, timeout=120):
    """A command's stdout; Stop when it fails. What it printed is not repeated: it may hold more than we want."""
    try:
        done = subprocess.run(command, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise Stop(f"{command[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise Stop(f"`{' '.join(command[:3])}` did not answer") from None
    if done.returncode:
        raise Stop(f"`{' '.join(command[:3])}` failed (network, or an expired `railway login`?)")
    return done.stdout.decode("utf-8", "replace")


def as_json(text, what):
    try:
        return json.loads(text)
    except ValueError:
        raise Stop(f"could not read {what} (a Railway CLI too old for this script?)") from None


class Record:
    """deploy.sh's deploy record, for one project."""

    def __init__(self, project):
        state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
        self.path = os.environ.get("DEPLOY_RECORD") or os.path.join(state, "coach-mcp", "deploys.log")
        self.project = project

    def deploys(self, service):
        """[(commit, release tag)] that went live, oldest first."""
        out = []
        try:
            with open(self.path, encoding="utf-8") as f:
                rows = [line.rstrip("\n").split("\t") for line in f]
        except FileNotFoundError:
            rows = []
        for row in rows:
            if len(row) < 6 or row[2:4] != [self.project, service]:
                continue
            if row[1] == "deployed":
                out.append((row[4], row[5]))
            elif row[1] == UNDONE and out and out[-1][0] == row[4]:
                out.pop()
        return out

    def undo(self, service, commit, tag):
        """deploy.sh recorded this deploy when its upload was queued, and it never went live."""
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(self.path, "a", encoding="utf-8") as f:
            f.write("\t".join([now, UNDONE, self.project, service, commit, tag, ""]) + "\n")


class Service:
    def __init__(self, target, variable, default, flags):
        self.target, self.variable, self.flags = target, variable, flags
        self.name = os.environ.get(variable) or default
        self.checked = ""

    def newest(self):
        """(id, status) of its newest deployment; ("", "") when it has none."""
        text = run("railway", "deployment", "list", "--service", self.name, "--limit", "10", "--json")
        rows = as_json(text, "the deployments")
        try:
            rows = sorted(rows, key=lambda row: row["createdAt"])
            return (str(rows[-1]["id"]), str(rows[-1]["status"])) if rows else ("", "")
        except (KeyError, TypeError):
            raise Stop("could not read the deployments (another Railway CLI version?)") from None

    def deploy_command(self, *more):
        name = [f"{self.variable}={shlex.quote(self.name)}"] if os.environ.get(self.variable) else []
        return " ".join([*name, "./scripts/deploy.sh", *self.flags, *more])


class Deploy:
    def __init__(self, args):
        self.passed_on = ["--not-a-release"] if args.not_a_release else []
        if args.freeze_override is not None:
            self.passed_on += ["--freeze-override", args.freeze_override]
        self.services = [Service(*row) for row in TARGETS]
        self.commit = run("git", "rev-parse", "HEAD").strip()
        found = re.search(r'^VERSION = "([0-9.]+)"$', run("git", "show", "HEAD:ext/version.py"), re.M)
        if not found:
            raise Stop("HEAD has no ext/version.py with a version")
        self.version = found[1]
        self.wait_s, self.check_s = seconds("DEPLOY_WAIT_S", 900), seconds("DEPLOY_CHECK_S", 240)
        self.poll_s = min(10, max(self.wait_s, 1) / 5)
        self.read_project()

    def read_project(self):
        """The linked project's id; Stop, before anything changes, unless it has the three services."""
        project = as_json(run("railway", "status", "--json"), "the linked project")
        try:
            names = [edge["node"]["name"] for edge in project["services"]["edges"]]
            self.record = Record(str(project["id"]))
        except (KeyError, TypeError):
            raise Stop("could not read the linked project (another Railway CLI version?)") from None
        if len({s.name for s in self.services}) != len(self.services):
            raise Stop("two of the three service names are the same")
        for service in self.services:
            if service.name not in names:
                raise Stop(
                    f"the project has no service named {service.name} (set {service.variable}); without a worker and "
                    "a scheduler, deploy the app with ./scripts/deploy.sh"
                )

    def runs_this(self, service):
        """The record says that this commit went live there."""
        return [commit for commit, _tag in self.record.deploys(service.name)[-1:]] == [self.commit]

    def one(self, service):
        """Deploy one service, unless it runs this commit already, and wait until it is live."""
        before, status = service.newest()
        if self.runs_this(service) and status not in ENDED:
            print(f"\n=== {service.target} ({service.name}): deployed from this commit already", flush=True)
            before = ""
        else:
            print(f"\n=== {service.target} ({service.name}): deploying", flush=True)
            command = ["bash", os.path.join(ROOT, "scripts", "deploy.sh"), *service.flags, *self.passed_on]
            code = subprocess.run(command, cwd=ROOT).returncode
            if code:
                raise Stop(f"deploy.sh stopped for the {service.target} (its reason is above)")
        status = self.wait_live(service, before)
        if status in ENDED:
            if self.runs_this(service):
                self.record.undo(service.name, *self.record.deploys(service.name)[-1])
            raise Stop(f"the {service.target}'s new deployment ended as {status}: see its log in the Railway dashboard")
        print(f"The {service.target} is live.", flush=True)

    def wait_live(self, service, before):
        """The status of the deployment after `before` once it is live or has ended."""
        end = time.monotonic() + self.wait_s
        newest, status = before, ""
        while True:
            try:
                newest, status = service.newest()
            except Stop:  # one question that failed does not end a long wait
                pass
            if newest and newest != before and status in LIVE + ENDED:
                return status
            if time.monotonic() >= end:
                raise Stop(
                    f"the {service.target}'s new deployment is not live after {self.wait_s} s "
                    f"({status.lower() if newest != before else 'Railway does not list it'})"
                )
            time.sleep(self.poll_s)

    def probe(self, service):
        """deploy_probe.py's answer on the running service."""
        text = run("railway", "ssh", "--service", service.name, "--", "python", PROBE)
        for line in text.replace("\r", "").split("\n"):
            if line.startswith('{"probe": "coach-mcp"'):
                return as_json(line, "the running version")
        raise Stop("it did not say its version")

    def check_running(self, service):
        """It runs this version, on a database with its migrations; its public address or None."""
        got = self.probe(service)
        if got.get("version") != self.version:
            raise Stop(
                f"it runs {clean(got.get('version'))}, not {self.version} (redeployed from the dashboard? Then delete "
                f"the lines of {service.name} from {self.record.path} and run this again)"
            )
        schema = got.get("schema")
        if schema and schema[0] is None:
            raise Stop("its database does not answer")
        if schema and schema[0] < schema[1]:
            raise Stop(f"its database has migration {schema[0]}, not yet {schema[1]}")
        service.checked = f"runs {self.version}" + (f", migration {schema[0]}" if schema else "")
        return got.get("url")

    def check_outside(self, url):
        """scripts/test-connector.sh on the public address."""
        if not url:
            raise Stop("the app has no public address")
        env = {k: v for k, v in os.environ.items() if k != "MCP_BEARER_TOKEN"}
        done = subprocess.run(
            ["bash", os.path.join(ROOT, "scripts", "test-connector.sh"), url],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if done.returncode:
            failed = [line for line in done.stdout.split("\n") if line.startswith("FAIL")] or ["FAIL: no answer"]
            raise Stop("from outside: " + failed[0].replace(url, "<server>").replace(url[8:], "<server>"))
        self.services[0].checked += ", answers from outside"

    def patiently(self, what, check, *args):
        """check(*args), again until it passes: a new container needs a moment. Stop when the time is up."""
        end = time.monotonic() + self.check_s
        while True:
            try:
                return check(*args)
            except Stop as exc:
                if time.monotonic() >= end:
                    raise Stop(f"{what}: {exc}") from None
            time.sleep(self.poll_s)

    def all(self):
        for service in self.services:
            self.one(service)
        print("\n=== checks", flush=True)
        app, worker, scheduler = self.services
        url = self.patiently("the app", self.check_running, app)
        self.patiently("the worker", self.check_running, worker)
        self.patiently("the app", self.check_outside, url)
        scheduler.checked = "live; it runs once a day, so its version is the deploy record's"

    def table(self):
        lines = []
        for service in self.services:
            last = self.record.deploys(service.name)[-1:]
            runs = f"{last[0][1]} ({last[0][0][:12]})" if last else "not in the deploy record"
            try:
                status = service.newest()[1].lower() or "no deployment"
            except Stop:
                status = "not known"
            line = f"  {service.target:<10} {runs:<32} newest deployment: {status:<10} {service.checked}"
            lines.append(line.rstrip())
        return "\n".join(lines)

    def way_back(self):
        """The commands that put the services on this commit back on what they ran before."""
        lines, at = [], None
        for service in self.services:
            if not self.runs_this(service):
                continue
            older = [d for d in self.record.deploys(service.name) if d[0] != self.commit]
            if not older:
                lines.append(
                    f"  (the {service.target} has no earlier deploy in the record: docs/updates.md, Roll back)"
                )
                continue
            commit, tag = older[-1]
            release = re.fullmatch(r"v[0-9.]+", tag)
            if commit != at:
                lines.append(f"  git checkout {tag if release else commit}")
                at = commit
            lines.append("  " + service.deploy_command(*([] if release else ["--not-a-release"])))
        return lines

    def explain(self, why):
        """What to read when it stopped."""
        names = [f"{s.variable}={shlex.quote(s.name)}" for s in self.services if os.environ.get(s.variable)]
        again = " ".join([*names, "python3 scripts/deploy-all.py", *map(shlex.quote, self.passed_on)])
        back = self.way_back()
        print(f"\nStopped: {why}.\n\nWhat runs now, by the deploy record and Railway:\n{self.table()}")
        print(f"\nTo go on, once the cause is fixed (what is live is not deployed again):\n  {again}")
        if back:
            print("\nOr to go back (first read docs/updates.md, Roll back):\n" + "\n".join(back))
        else:
            print("\nNothing to go back from: no service runs this commit.")


def clean(value):
    return re.sub(r"[^0-9A-Za-z.+-]", "?", str(value))[:40]


def main(argv=None):
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--not-a-release", action="store_true", help="deploy a commit that is no release")
    parser.add_argument("--freeze-override", metavar="REASON", help="deploy in the pre-race freeze; it is recorded")
    args = parser.parse_args(argv)
    try:
        deploy = Deploy(args)
    except Stop as exc:
        print(f"deploy-all: {exc}. Nothing was changed.")
        return 1
    try:
        deploy.all()
    except Stop as exc:
        deploy.explain(exc)
        return 1
    except KeyboardInterrupt:
        deploy.explain("interrupted")
        return 1
    print(f"\nAll three services are on {deploy.version}:\n{deploy.table()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
