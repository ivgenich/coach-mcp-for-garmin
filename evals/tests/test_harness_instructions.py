"""The eval server's texts are the real server's (1.4.5).

For every set of switches the cases use, this starts ext/launch.py as an install does: its own process, the
switches as environment variables, MCP over stdio, no patch anywhere. It then compares the server instructions with
the ones evals/harness serves for the same switches, byte for byte, and the listed tools with their descriptions
and arguments.

Why it exists: the harness used to switch features on by patching, and from the first tracked case until 1.4.5 it
served "No tool changes any data." beside log_feedback, a text no real server sends with PLAN_TRACKING=on
(docs/evals-report.md).

The real process has an empty home folder, no Garmin login and a database address nobody listens on, so nothing
leaves the machine: a server lists its tools before any login. Needs upstream garmin-mcp on mcp 2.x; the hosted
switch sets (plan writes, history) also need the history packages.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

from evals import cases as cases_mod
from evals.harness import load_state, start_server
from evals.harness import history as history_fixture
from evals.harness import plans as plan_fixture

from .test_harness import HAVE_UPSTREAM, NEEDS_UPSTREAM, REPO

START_S = 60.0
LAUNCH = os.path.join(REPO, "ext", "launch.py")
# Nobody listens on port 1: the hosted server starts, and its database threads fail in the background.
DEAD_DATABASE = "postgresql://eval:TEST-ONLY@127.0.0.1:1/eval"
PLAN_NOW, DAILY_NOW, TZ = "2026-11-23T09:00", "2026-03-18T06:30", "Europe/London"
KEPT_ENV = ("PATH", "SYSTEMROOT", "TMPDIR", "TEMP", "LANG", "LC_ALL")


def switches(case):
    """The case's settings as the switches a real server has: which data a fixture stores does not matter here."""
    return {
        "mode": case.mode,
        "history": case.history != "off",
        "plan": case.plan != "off",
        "tracking": case.plan in plan_fixture.TRACKED_FIXTURES,
        "activity": case.plan in plan_fixture.ACTIVITY_FIXTURES,
        "writes": case.writes != "off",
        "checkin": case.checkin != "off",
        "analysis": case.analysis != "off",
    }


def environment(sw, folder):
    """The environment variables of a real install with these switches, its home in `folder`."""
    env = {name: os.environ[name] for name in KEPT_ENV if name in os.environ}
    env.update(HOME=folder, REPORT_TZ=TZ, GARMIN_AUTH=sw["mode"], GARMIN_MCP_TRANSPORT="stdio")
    env.update(PYTHONDONTWRITEBYTECODE="1", GARMINTOKENS=os.path.join(folder, "no-login"))
    if sw["mode"] == "key":
        env["GARMIN_PERSONAL_API_KEY"] = "EVAL-ONLY-" + base64.urlsafe_b64encode(os.urandom(24)).decode()
        env["GARMIN_KEY_TOKEN_CACHE"] = os.path.join(folder, "garmin-key", "token.json")
    if sw["history"] or sw["writes"]:
        env["HISTORY_SEARCH"], env["DATABASE_URL"] = "on", DEAD_DATABASE
        env["HISTORY_TOKEN_KEY"] = base64.b64encode(os.urandom(32)).decode()
    elif sw["plan"] or sw["checkin"] or sw["analysis"]:
        env["LOCAL_DB"] = os.path.join(folder, "coach.db")
    names = {
        "plan": "PLAN_TOOLS",
        "tracking": "PLAN_TRACKING",
        "activity": "ACTIVITY_FEEDBACK",
        "writes": "PLAN_WRITES",
        "checkin": "CHECKIN",
        "analysis": "ANALYSIS_STORE",
    }
    env.update({variable: "on" for key, variable in names.items() if sw[key]})
    return env


def real_server(sw):
    """(instructions, {tool name: tool}) as the real server gives them over stdio."""
    with tempfile.TemporaryDirectory(prefix="eval-real-", ignore_cleanup_errors=True) as folder:
        errors = open(os.path.join(folder, "stderr.txt"), "w+", encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-B", LAUNCH],
            env=environment(sw, folder),
            cwd=folder,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            text=True,
            encoding="utf-8",
        )
        assert proc.stdin and proc.stdout
        stop = threading.Timer(START_S, proc.kill)
        stop.start()
        try:

            def ask(number, method, params):
                proc.stdin.write(
                    json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}) + "\n"
                )
                proc.stdin.flush()
                for line in proc.stdout:
                    message = json.loads(line)
                    if message.get("id") == number:
                        return message["result"]
                errors.seek(0)
                raise AssertionError(f"the real server ended before it answered {method}: {errors.read()[-2000:]}")

            client = {"name": "eval-test", "version": "0"}
            hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}
            instructions = ask(1, "initialize", hello)["instructions"]
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            tools = ask(2, "tools/list", {})["tools"]
        finally:
            stop.cancel()
            proc.kill()
            proc.wait()
            with contextlib.suppress(OSError):
                proc.stdin.close()
            proc.stdout.close()
            errors.close()
        return instructions, {tool["name"]: tool for tool in tools}


def eval_server(case):
    """(instructions, {tool name: tool}) as evals/harness serves them for `case`'s switches."""
    now = DAILY_NOW if case.plan == "off" or case.plan in plan_fixture.ACTIVITY_FIXTURES else PLAN_NOW
    world = "plan_2026_11_23" if now == PLAN_NOW else "daily_2026_03_18"
    analysis = "off" if case.analysis == "off" else "empty"  # "swims" needs a world with a swim; the texts do not
    with start_server(
        case.mode,
        load_state(world),
        now,
        TZ,
        history=case.history,
        plan=case.plan,
        writes="on" if case.writes != "off" else "off",
        checkin=case.checkin,
        analysis=analysis,
    ) as srv:
        return srv.instructions, {tool["name"]: tool for tool in srv.tools}


def by_switches():
    """{switch set: {plan fixture: one case}} over every case of evals/cases."""
    found: dict = {}
    for case in cases_mod.load_cases(os.path.join(REPO, "evals", "cases")):
        found.setdefault(tuple(switches(case).items()), {}).setdefault((case.plan, case.history), case)
    return found


@unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
class SameTextsAsTheRealServer(unittest.TestCase):
    maxDiff = None

    def test_every_switch_set_the_cases_use(self):
        seen_tracking = False
        for key, examples in by_switches().items():
            sw = dict(key)
            hosted = sw["history"] or sw["writes"]
            if hosted and not history_fixture.available():
                continue  # the evals and history venvs run these
            instructions, tools = real_server(sw)
            for (plan, history), case in examples.items():
                with self.subTest(case=case.id, plan=plan, history=history, on=[k for k, v in key if v is True]):
                    got, listed = eval_server(case)
                    self.assertEqual(got, instructions)
                    # A hosted real server lists the history tools too; the harness only for a `history` fixture.
                    extra = set(cases_mod.HISTORY_TOOLS) if hosted and not sw["history"] else set()
                    self.assertEqual(set(listed), set(tools) - extra)
                    for name, tool in listed.items():
                        self.assertEqual(tool["description"], tools[name]["description"], name)
                        self.assertEqual(tool["input_schema"], tools[name]["inputSchema"], name)
                    if sw["tracking"]:
                        seen_tracking = True
                        self.assertIn("log_feedback", listed)
                        self.assertIn("log_feedback", got.split("\n\n")[0])
                        self.assertNotIn("No tool changes any data.", got)
        self.assertTrue(seen_tracking, "no tracked case was compared")

    def test_every_plan_fixture_of_the_harness_is_used_by_a_case(self):
        used = {plan for examples in by_switches().values() for plan, _history in examples}
        self.assertEqual(used, set(plan_fixture.FIXTURES), "a plan mode no case uses is compared with nothing")


if __name__ == "__main__":
    unittest.main()
