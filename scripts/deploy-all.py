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
on: a service is not deployed again while the deployment this command made there from this commit is still the newest
and live. One made since, from the dashboard say, is replaced, for what it runs is not known.

The names come from DEPLOY_SERVICE, DEPLOY_WORKER_SERVICE and DEPLOY_SCHEDULER_SERVICE, as for deploy.sh. No
variable of a service is read by this command, and it shows the server's address as <server>; deploy.sh, whose output
stands between, prints that address (never a secret). DEPLOY_WAIT_S (default 900) is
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
# Railway's deployment states. COMPLETED (it ran and exited with 0) is in its docs, not in the CLI 5.70's own list.
LIVE = ("SUCCESS", "SLEEPING")
NEVER_LIVE = ("FAILED", "SKIPPED")  # the deployment before it goes on running
GONE = ("CRASHED", "COMPLETED", "REMOVED", "REMOVING")  # it was live and is not any more, and the older one is gone
DEPLOYED = "deployed"
UNDONE = "deploy-failed"  # deploy.sh's last_deploy reads it too: the deploy recorded before it never went live
MADE = "deployment"  # the id of the Railway deployment that the deploy recorded before it made
OVERRIDE = "freeze-override"
OUTSIDE_TIMEOUT_S = 300  # the most scripts/test-connector.sh gets for its answer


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

    def rows(self):
        """The record's lines for this project, each as its fields."""
        try:
            with open(self.path, encoding="utf-8") as f:
                rows = [line.rstrip("\n").split("\t") for line in f]
        except FileNotFoundError:
            return []
        return [row for row in rows if len(row) >= 7 and row[2] == self.project]

    def deploys(self, service):
        """[(commit, release tag, deployment id or "")], oldest first, less those that never went live."""
        out = []
        for _time, event, _project, name, commit, tag, note in (row[:7] for row in self.rows()):
            if name != service:
                continue
            if event == DEPLOYED:
                out.append((commit, tag, ""))
            elif out and out[-1][0] == commit and event == UNDONE:
                out.pop()
            elif out and out[-1][0] == commit and event == MADE:
                out[-1] = (commit, tag, note)
        return out

    def overridden(self, commit):
        """deploy.sh used a freeze override for this commit."""
        return any(row[1] == OVERRIDE and row[4] == commit for row in self.rows())

    def add(self, event, service, deploy, note=""):
        """One line about the deploy (commit, tag, ...) that deploy.sh recorded last."""
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write("\t".join([now, event, self.project, service, deploy[0], deploy[1], note]) + "\n")
        except OSError as exc:
            raise Stop(f"could not write the deploy record ({type(exc).__name__})") from None


class Service:
    def __init__(self, target, variable, default, flags):
        self.target, self.variable, self.flags = target, variable, flags
        self.name = os.environ.get(variable) or default
        self.live = LIVE + (("COMPLETED",) if target == "scheduler" else ())  # it exits after each run
        self.checked = ""
        self.made = ""  # the id of the deployment that this command made there from this commit
        self.tried = False  # this run uploaded to it, or may have
        self.seen = None  # deployments() at the last look()

    def deployments(self):
        """[(id, status)], newest first."""
        text = run("railway", "deployment", "list", "--service", self.name, "--limit", "10", "--json")
        rows = as_json(text, "the deployments")
        try:
            rows = sorted(rows, key=lambda row: row["createdAt"], reverse=True)
            # A status the CLI does not know is printed as Other("NAME").
            return [(str(row["id"]), re.sub(r'^Other\("(\w+)"\)$', r"\1", str(row["status"]))) for row in rows]
        except (KeyError, TypeError):
            raise Stop("could not read the deployments (another Railway CLI version?)") from None

    def newest(self):
        """(id, status) of its newest deployment; ("", "") when it has none."""
        return (self.deployments() or [("", "")])[0]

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

    def recorded(self, service):
        """The record's last deploy there, when it is of this commit; else None."""
        last = self.record.deploys(service.name)[-1:]
        return last[0] if last and last[0][0] == self.commit else None

    def one(self, service):
        """Deploy one service, unless its newest deployment is this command's of this commit, and wait for it."""
        before, status = service.newest()
        last = self.recorded(service)
        if last and before and last[2] == before and status not in self.ended(service):
            print(f"\n=== {service.target} ({service.name}): deployed from this commit already", flush=True)
            before, service.made = "", last[2]
        else:
            print(f"\n=== {service.target} ({service.name}): deploying", flush=True)
            command = ["bash", os.path.join(ROOT, "scripts", "deploy.sh"), *service.flags, *self.passed_on]
            try:
                code = subprocess.run(command, cwd=ROOT).returncode
            except KeyboardInterrupt:  # the upload may have begun: the way back must name this service
                service.tried = True
                raise
            if code:
                try:
                    service.tried = service.newest()[0] != before
                except Stop:
                    service.tried = True
                raise Stop(f"deploy.sh stopped for the {service.target} (its reason is above)")
            service.tried = True
        status = self.wait_live(service, before)
        if status not in service.live:
            last = self.recorded(service)
            if last and status in NEVER_LIVE:
                self.record.add(UNDONE, service.name, last)
            raise Stop(f"the {service.target}'s new deployment is {status}: see its log in the Railway dashboard")
        print(f"The {service.target} is live.", flush=True)

    @staticmethod
    def ended(service):
        return [status for status in NEVER_LIVE + GONE if status not in service.live]

    def wait_live(self, service, before):
        """The status of the deployment after `before` once it is live or has ended."""
        end = time.monotonic() + self.wait_s
        newest, status = before, ""
        while True:
            try:
                newest, status = service.newest()
            except Stop:  # one question that failed does not end a long wait
                pass
            if newest and newest != before:
                last = self.recorded(service)
                if last and not last[2]:
                    self.record.add(MADE, service.name, last, newest)
                service.made = service.made or newest
                if newest != service.made:
                    raise Stop(f"another deployment of the {service.target} was started meanwhile")
                if status in service.live or status in self.ended(service):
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
            raise Stop(f"it runs {clean(got.get('version'))}, not {self.version}")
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
        try:
            done = subprocess.run(
                ["bash", os.path.join(ROOT, "scripts", "test-connector.sh"), url],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=OUTSIDE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            raise Stop(f"from outside: the connector test did not answer in {OUTSIDE_TIMEOUT_S} s") from None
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
        self.look()
        for service in self.services:
            newest, status = (service.seen or [("", "not known")])[0]
            if newest != service.made or status not in service.live:
                service.checked = ""
                raise Stop(f"the {service.target} changed during the checks: its newest deployment is {status.lower()}")

    def look(self):
        """What Railway lists now, once for everything that is said about it; None when it does not answer."""
        for service in self.services:
            try:
                service.seen = service.deployments()
            except Stop:
                service.seen = None

    def runs(self, service):
        """(the deploy that runs there, what to say about it), from the last look(): None when it is not known."""
        if service.seen is None:
            return None, "not known (Railway did not answer)"
        waiting = 0  # the deployments that are not live yet, or never were: the one before them runs
        for _id, status in service.seen:
            if status in service.live or status in self.ended(service) and status not in NEVER_LIVE:
                break
            waiting += 1
        else:
            return None, "not known (no live deployment)"
        there, status = service.seen[waiting]
        if status not in service.live:
            return None, f"not known, perhaps nothing ({status.lower()})"
        newer = [seen[0] for seen in service.seen[:waiting]]
        deploys = [deploy for deploy in self.record.deploys(service.name) if deploy[2] not in newer or not deploy[2]]
        known = [deploy for deploy in deploys if deploy[2] == there]
        if known:
            return known[-1], f"{known[-1][1]} ({known[-1][0][:12]})"
        if deploys and not deploys[-1][2]:  # made by deploy.sh alone, which keeps no id
            return deploys[-1], f"{deploys[-1][1]} ({deploys[-1][0][:12]}), by the record alone"
        return None, "not known (a deployment this record does not have)"

    def table(self):
        lines = []
        for service in self.services:
            newest = (service.seen or [("", "not known")])[0][1].lower()
            line = (
                f"  {service.target:<10} {self.runs(service)[1]:<44} newest deployment: {newest:<10} {service.checked}"
            )
            lines.append(line.rstrip())
        return "\n".join(lines)

    def to_go_back(self, service):
        """This commit runs there, or may: it was tried there and what runs is not known, or not settled."""
        deploy, _words = self.runs(service)
        if deploy:
            settled = service.seen[0][1] in (*service.live, *NEVER_LIVE)
            return deploy[0] == self.commit or service.tried and not settled
        return service.tried or bool(self.recorded(service))

    def way_back(self):
        """The commands that put those services back on their last deploy of another commit."""
        lines, at = [], None
        override = self.record.overridden(self.commit) and "--freeze-override" in self.passed_on
        for service in filter(self.to_go_back, self.services):
            older = [d for d in self.record.deploys(service.name) if d[0] != self.commit]
            if not older:
                lines.append(
                    f"  (the {service.target} has no earlier deploy in the record: docs/updates.md, Roll back)"
                )
                continue
            commit, tag, _id = older[-1]
            release = re.fullmatch(r"v[0-9.]+", tag)
            if commit != at:
                lines.append(f"  git checkout {tag if release else commit}")
                at = commit
            flags = [] if release else ["--not-a-release"]
            if override:
                flags += ["--freeze-override", shlex.quote(f"go back from {self.version}")]
            lines.append("  " + service.deploy_command(*flags))
        if lines and override:
            lines.append("These commands override the pre-race freeze, as this run did, and each override is recorded.")
        return lines

    def explain(self, why):
        """What to read when it stopped."""
        names = [f"{s.variable}={shlex.quote(s.name)}" for s in self.services if os.environ.get(s.variable)]
        again = " ".join([*names, "python3 scripts/deploy-all.py", *map(shlex.quote, self.passed_on)])
        self.look()
        back = self.way_back()
        print(f"\nStopped: {why}.\n\nWhat runs now, by the deploy record and Railway:\n{self.table()}")
        print(f"\nTo go on, once the cause is fixed (what is live from this commit is not deployed again):\n  {again}")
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
