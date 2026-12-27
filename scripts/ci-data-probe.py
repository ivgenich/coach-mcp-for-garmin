#!/usr/bin/env python3
"""Call tools with data through the shipped server, over a fake Garmin (CI's local-install and smoke jobs).

    python3 -B scripts/ci-data-probe.py stdio --work DIR -- uvx --python 3.14 --from . coach-garmin
    python3 -B scripts/ci-data-probe.py stdio --work DIR --mcpb UNPACKED_BUNDLE
    python3 -B scripts/ci-data-probe.py prepare --work DIR
    python3 -B scripts/ci-data-probe.py http --work DIR --url http://127.0.0.1:8443/mcp
    python3 -B scripts/ci-data-probe.py logs --work DIR FILE

The list probes (ci-stdio-probe.py, ci-smoke-probe.py) call no tool with data. This one starts the real server
as it ships, from the built wheel (uvx), from the unpacked .mcpb (its manifest's own command) or from the image
(scripts/ci-smoke.sh), and calls tools whose answers come from the eval harness's fake Garmin
(evals/harness/fake_garmin.py) over real stdio or real HTTP.

How the fake gets in, with no change to the shipped code: `prepare` writes a folder with a sitecustomize.py,
a copy of this file, the fake's modules (evals/garmin_writes.py, evals/harness/fake_garmin.py and state.py)
and a state (evals/fixtures: the daily base with the swim and check-in overlays, every date moved so that
the fixture's day is today in UTC). The server runs with PYTHONPATH naming that folder and
COACH_DATA_PROBE_STATE naming the state; Python imports sitecustomize at start, which waits for upstream's
garmin_mcp to load and then makes its background login return the fake client (as the eval harness does in
process). Without COACH_DATA_PROBE_STATE the hook does nothing. GARMINTOKENS points to an empty folder, so no
real login is ever read; the fake answers every Garmin call, so nothing reaches Garmin.

stdio: run 1 calls get_daily_status, get_weekly_status, get_activities, analyze_activity (a pool swim),
log_checkin and get_activity_hr_in_timezones, whose Garmin call fails (the fake's "internal" fault: the error
path's log lines are checked too), with the local database on (LOCAL_DB: a file path, or with --mcpb the bundle's checkbox,
LOCAL_DB=true, which puts the file under XDG_DATA_HOME, or LOCALAPPDATA on Windows). The server is stopped and
started again on the same file, with a client that shows forms: run 2 calls log_checkin, whose form it declines
(nothing may be stored: this needs the request Context), then get_checkins and get_metric_trend, which must
find run 1's check-in and stored swim. In both runs no tool's input schema may have a ctx property. Then the file must be owner-only (not on Windows), and the server's own output on
stderr must hold none of the fixture's names, notes and ids (activity, workout and account).
http (the image, started by ci-smoke.sh with the folder mounted): the four read calls and compare_periods,
with MCP_BEARER_TOKEN from the environment (never printed). logs: FILE (the container's log, written after
the calls) must say the fake was used, and hold none of those values.

Each answer must not be an error and must carry what proves the data went through (rules_version, the swim's
id, its lengths). One line per check (PASS or FAIL); exit status 1 on any FAIL. Standard library only, and
Python 3.10 or newer (the hook runs inside the server's own Python).
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.abc
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import stat
import sys

STATE_ENV = "COACH_DATA_PROBE_STATE"
HOOK_NOTE = "data-probe: the fake Garmin answers this server's Garmin calls"
HOOK_PACKAGE = "coach_probe_evals"
HOOK_MODULE = "coach_data_probe"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(ROOT, "evals", "fixtures")
BASE = "base/daily_2026_03_18.json"
OVERLAYS = ("overlays/swim_today.json", "overlays/checkin_profile_id.json")
ANCHOR = dt.date(2026, 3, 18)  # the base fixture's day ("anchor")
SWIM_ID = "8880101"  # swim_today.json's pool swim, this morning
TZ = "UTC"
CHECKIN = {"feel": 4, "legs": "heavy", "symptoms": "nose_throat"}  # log_checkin takes words of fixed lists
DECLINED_CHECKIN = {"feel": 2, "legs": "fresh"}  # run 2 sends it, and its form is declined: never stored
# The error path: this upstream tool's Garmin call fails as a bug would (the fake's "internal" fault), so the
# server's failure log (with its traceback) is in what the log check reads. No other call uses this method.
FAULTED = ("get_activity_hr_in_timezones", {"activity_id": int(SWIM_ID)})
FAULTS = {FAULTED[0]: "internal"}
FORMS = {"elicitation": {"form": {}}}  # run 2's client shows forms
DAY_FILE = "day.json"
_SITECUSTOMIZE = f"import {HOOK_MODULE}\n\n{HOOK_MODULE}.install()\n"
# Epoch milliseconds (the sleep times): any integer in this range is a moment, never an id.
_MS_RANGE = (1_400_000_000_000, 2_200_000_000_000)
_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
# The fixture values the logs must never hold: names, titles and notes, and the ids that name an activity, a
# workout or the Garmin account.
_TEXT_KEYS = ("activityName", "workoutName", "description", "notes", "courseName", "displayName", "fullName")
_ID_KEYS = ("activityId", "workoutId", "userProfileId", "profileId", "ownerId", "userId")


# --- inside the server: the hook ------------------------------------------------------------------------------


class _AfterImport(importlib.abc.MetaPathFinder):
    """Finds `name` with the rest of sys.meta_path, then runs `then(module)` right after the module's own code.
    It stays in sys.meta_path until then: a find_spec() that never imports (the local install's own check for
    garmin_mcp) must not use it up."""

    def __init__(self, name, then):
        self.name, self.then, self.busy = name, then, False

    def find_spec(self, fullname, path=None, target=None):
        if fullname != self.name or self.busy:
            return None
        self.busy = True
        try:
            spec = importlib.util.find_spec(fullname)
        finally:
            self.busy = False
        if spec is None or spec.loader is None:
            return spec
        spec.loader = _ThenLoader(spec.loader, self)
        return spec


class _ThenLoader(importlib.abc.Loader):
    def __init__(self, real, finder):
        self.real, self.finder = real, finder

    def create_module(self, spec):
        return self.real.create_module(spec)

    def exec_module(self, module):
        self.real.exec_module(module)
        if self.finder in sys.meta_path:
            sys.meta_path.remove(self.finder)
            self.finder.then(module)

    def __getattr__(self, name):  # is_package, get_resource_reader, ...: the real loader's
        return getattr(self.real, name)


def install():
    """sitecustomize's hook: with COACH_DATA_PROBE_STATE set, upstream's background login returns the fake."""
    path = os.environ.get(STATE_ENV)
    if path:
        sys.meta_path.insert(0, _AfterImport("garmin_mcp", lambda module: _use_fake(module, path)))


def _use_fake(garmin_mcp, path):
    from coach_probe_evals.harness import fake_garmin  # the hook folder's copy

    with open(path, encoding="utf-8") as f:
        state = json.load(f)
    client = fake_garmin.RecordingClient(fake_garmin.FakeGarmin(state), fake_garmin.CallLog(state.get("faults"), False))
    start = garmin_mcp._PendingGarminClient.start
    garmin_mcp._PendingGarminClient.start = lambda pending, login: start(pending, lambda: client)
    sys.stderr.write(HOOK_NOTE + "\n")
    sys.stderr.flush()


# --- the hook folder ------------------------------------------------------------------------------------------


def load_state():
    """The fixture state: the base, then each overlay merged in (evals/harness/state.py's rules)."""
    sys.path.insert(0, ROOT)
    try:
        from evals.harness.state import load_state as harness_load
    finally:
        sys.path.remove(ROOT)
    return harness_load(BASE, list(OVERLAYS), {})


def shift(obj, days, key=""):
    """OBJ with every YYYY-MM-DD (in keys and strings) and every epoch-millisecond number moved by DAYS."""
    if isinstance(obj, dict):
        return {shift(k, days): shift(v, days, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [shift(v, days, key) for v in obj]
    if isinstance(obj, str):
        return _DATE_RE.sub(lambda m: (dt.date.fromisoformat(m.group(0)) + dt.timedelta(days)).isoformat(), obj)
    if isinstance(obj, int) and not isinstance(obj, bool) and _MS_RANGE[0] <= obj <= _MS_RANGE[1]:
        return obj + days * 86_400_000
    return obj


def secrets_of(state):
    """The fixture values no log line may hold (strings of 4 or more characters, ids of 6 or more digits)."""
    found = set()

    def walk(obj, key=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, k)
        elif isinstance(obj, list):
            for v in obj:
                walk(v, key)
        elif key in _TEXT_KEYS and isinstance(obj, str) and len(obj.strip()) >= 4:
            found.add(obj.strip())
        elif key in _ID_KEYS and isinstance(obj, (int, str)) and not isinstance(obj, bool) and len(str(obj)) >= 6:
            found.add(str(obj))

    walk(state.get("responses") or {})
    return sorted(found)


def _own_hook(hook):
    """True when HOOK holds the sitecustomize.py that prepare() writes."""
    try:
        with open(os.path.join(hook, "sitecustomize.py"), encoding="utf-8") as f:
            return f.read() == _SITECUSTOMIZE
    except OSError:
        return False


def prepare(work, today=None):
    """Write the hook folder WORK/hook; returns its path. The fixture's day becomes TODAY (default: today in UTC)."""
    today = today or dt.datetime.now(dt.timezone.utc).date()
    hook = os.path.join(work, "hook")
    if os.path.exists(hook):
        # Only a folder this probe wrote before: --work given by mistake must not lose someone's own "hook".
        if not _own_hook(hook):
            raise SystemExit(f"ci-data-probe: {hook} exists and is not this probe's folder; give an empty --work")
        shutil.rmtree(hook)
    harness = os.path.join(hook, HOOK_PACKAGE, "harness")
    os.makedirs(harness)
    for rel, dest in (
        ("evals/garmin_writes.py", os.path.join(hook, HOOK_PACKAGE, "garmin_writes.py")),
        ("evals/harness/fake_garmin.py", os.path.join(harness, "fake_garmin.py")),
        ("evals/harness/state.py", os.path.join(harness, "state.py")),
    ):
        shutil.copyfile(os.path.join(ROOT, rel), dest)
    for folder in (os.path.join(hook, HOOK_PACKAGE), harness):
        with open(os.path.join(folder, "__init__.py"), "w", encoding="utf-8") as f:
            f.write("")
    shutil.copyfile(os.path.abspath(__file__), os.path.join(hook, HOOK_MODULE + ".py"))
    with open(os.path.join(hook, "sitecustomize.py"), "w", encoding="utf-8") as f:
        f.write(_SITECUSTOMIZE)
    state = shift(load_state(), (today - ANCHOR).days)
    state["faults"] = dict(state.get("faults") or {}, **FAULTS)
    with open(os.path.join(hook, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f)
    with open(os.path.join(hook, DAY_FILE), "w", encoding="utf-8") as f:
        json.dump({"day": today.isoformat()}, f)
    with open(os.path.join(hook, "secrets.json"), "w", encoding="utf-8") as f:
        json.dump(secrets_of(state), f)
    # The image's server runs as another user: the folder is mounted read-only, readable by all.
    for folder, _, files in os.walk(hook):
        os.chmod(folder, 0o755)  # noqa: S103  # read-only test data for the container's user, no secret
        for name in files:
            os.chmod(os.path.join(folder, name), 0o644)
    return hook


# --- the checks -----------------------------------------------------------------------------------------------


def today_utc():
    return dt.datetime.now(dt.timezone.utc).date()


def prepared_day(hook):
    """The day `prepare` moved the fixture to: the checks want that day, not the clock's, which may have passed
    00:00 UTC since."""
    with open(os.path.join(hook, DAY_FILE), encoding="utf-8") as f:
        return dt.date.fromisoformat(json.load(f)["day"])


def crossed_midnight(results, day):
    """A failed run that crossed 00:00 UTC says so: the server's today is then a day the fixture lacks."""
    if not all(ok for ok, _ in results) and today_utc() != day:
        results.append((False, f"the run crossed 00:00 UTC (the fixture's day is {day}): run it again"))
    return results


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def judge(name, text, is_error, want=()):
    """(ok, detail) for one answer: not an error, no traceback, and each of WANT in it."""
    missing = [w for w in want if w not in text]
    ok = not is_error and "Traceback" not in text and not missing
    detail = f"{name}: isError {bool(is_error)}, {len(text)} characters"
    if missing:
        detail += f"; lacks {', '.join(repr(w) for w in missing)}"
    if not ok:
        detail += f"; starts {text[:160]!r}"
    return ok, detail


def read_calls(today):
    """The read-only calls every leg makes, and what each answer must hold."""
    week_ago = (today - dt.timedelta(days=6)).isoformat()
    return [
        ("get_daily_status", {}, ['"kind":"daily_status"', '"rules_version"', '"level"', f'"date":"{today}"']),
        ("get_weekly_status", {}, ['"kind":"weekly_status"', '"rules_version"']),
        ("get_activities", {"start": 0, "limit": 10}, [SWIM_ID]),
        (
            "analyze_activity",
            {"activity_id": SWIM_ID},
            ['"kind":"activity_analysis"', '"rules_version"', f'"id":{SWIM_ID}'],
        ),
    ], week_ago


def log_problems(text, secrets):
    """The fixture values TEXT holds (only their number is printed, never the values)."""
    return [s for s in secrets if s in text]


# --- stdio ----------------------------------------------------------------------------------------------------


def _stdio_module():
    spec = importlib.util.spec_from_file_location("ci_stdio_probe", os.path.join(ROOT, "scripts", "ci-stdio-probe.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StdioClient:
    """One server process. With FORMS as capabilities the client shows forms, and declines each one it is
    asked (elicitation/create); `asked` counts them."""

    def __init__(self, probe, cmd, timeout, capabilities=None):
        self.server = probe.Server(cmd)
        self.timeout = timeout
        self.next_id = 1
        self.asked = 0
        self.init = self.request("initialize", probe._initialize(capabilities)["params"])
        self.server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _decline(self, message):
        if message.get("method") == "elicitation/create":
            self.asked += 1
        return {"action": "decline"}

    def request(self, method, params):
        self.next_id += 1
        self.server.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        return self.server.answer(self.next_id, self.timeout, on_request=self._decline)

    def tools(self):
        return (self.request("tools/list", {}).get("result") or {}).get("tools") or []

    def call(self, name, args):
        answer = self.request("tools/call", {"name": name, "arguments": args})
        result = answer.get("result") or {}
        text = "\n".join(b.get("text", "") for b in result.get("content") or [] if b.get("type") == "text")
        if "error" in answer:
            return json.dumps(answer["error"]), True
        return text, bool(result.get("isError"))

    def close(self):
        code = self.server.close()
        return code, "".join(self.server.err)


def db_settings(work, mcpb):
    """(the env of the local database, the file the server must write)."""
    data = os.path.join(work, "data")
    if mcpb:
        # The bundle's checkbox (packaging/coach_garmin: LOCAL_DB=true turns the local switches on). The file
        # goes under XDG_DATA_HOME, or on Windows under %LOCALAPPDATA% (docs/local-database.md).
        env = {"LOCAL_DB": "true", "LOCALAPPDATA" if os.name == "nt" else "XDG_DATA_HOME": data}
        return env, os.path.join(data, "coach-mcp", "coach.db")
    path = os.path.join(data, "coach.db")
    return {"LOCAL_DB": path, "CHECKIN": "on", "ANALYSIS_STORE": "on"}, path


def ctx_result(run, tools):
    """No input schema has a ctx property: one would mean the SDK did not see the Context annotation (1.4.2 on
    Python 3.14), so log_checkin ran without its form and a plan write without its confirmation round."""
    has = sorted(str(t.get("name")) for t in tools if "ctx" in ((t.get("inputSchema") or {}).get("properties") or {}))
    return (not has, f"run {run}: no input schema has a ctx property" + (f"; has: {', '.join(has)}" if has else ""))


def run_stdio(cmd, work, hook, mcpb, timeout):
    results = []
    today = prepared_day(hook)
    tokens = os.path.join(work, "no-garmin-login")
    os.makedirs(tokens, exist_ok=True)
    db_env, db_file = db_settings(work, mcpb)
    for name in (
        "GARMIN_PERSONAL_API_KEY",
        "DATABASE_URL",
        "HISTORY_SEARCH",
        "PLAN_WRITES",
        "XDG_DATA_HOME",
        STATE_ENV,
    ):
        os.environ.pop(name, None)
    os.environ.update(
        {
            "GARMIN_AUTH": "full",
            "REPORT_TZ": TZ,
            "GARMINTOKENS": tokens,
            "PYTHONPATH": os.pathsep.join(p for p in (hook, os.environ.get("PYTHONPATH")) if p),
            STATE_ENV: os.path.join(hook, "state.json"),
            **db_env,
        }
    )
    probe = _stdio_module()
    logs = []
    calls, _ = read_calls(today)
    for run in (1, 2):
        client = None
        try:
            client = StdioClient(probe, cmd, timeout, capabilities=FORMS if run == 2 else None)
            tools = client.tools()
            names = {t.get("name") for t in tools}
            want = {c[0] for c in calls} | {"log_checkin", "get_checkins", "get_metric_trend", FAULTED[0]}
            missing = sorted(want - names)
            results.append(
                (not missing, f"run {run}: {len(names)} tools listed" + (f"; missing {missing}" if missing else ""))
            )
            results.append(ctx_result(run, tools))
            if run == 1:
                for name, args, need in calls:
                    results.append(judge(name, *client.call(name, args), want=need))
                results.append(judge("log_checkin", *client.call("log_checkin", dict(CHECKIN))))
                text, err = client.call(*FAULTED)
                results.append(
                    (
                        bool(err) and "Traceback" not in text,
                        f"{FAULTED[0]} with a failing Garmin call: isError {bool(err)}, {len(text)} characters",
                    )
                )
            else:
                # The form round through the real server: the client shows forms and declines, so nothing is
                # stored. Without the request Context (1.4.2's ctx bug) there is no form and it would be stored.
                text, err = client.call("log_checkin", dict(DECLINED_CHECKIN))
                ok, detail = judge("log_checkin with its form declined", text, err, want=['"stored":false'])
                results.append((ok and client.asked == 1, f"{detail}; forms asked: {client.asked} (want 1)"))
                text, err = client.call("get_checkins", {"days": 3})
                ok, detail = judge(
                    "get_checkins after a restart", text, err, want=[today.isoformat(), '"nose_throat"', '"heavy"']
                )
                kept = '"fresh"' in text
                results.append((ok and not kept, detail + ("; holds the declined check-in" if kept else "")))
                text, err = client.call(
                    "get_metric_trend",
                    {
                        "metric": "swim_strokes_per_25m",
                        "sport": "swim",
                        "start_date": (today - dt.timedelta(days=30)).isoformat(),
                        "end_date": today.isoformat(),
                    },
                )
                want = ['"rules_version"', f'"activity_id":{SWIM_ID}']  # the swim run 1 stored
                results.append(judge("get_metric_trend after a restart", text, err, want=want))
        except (OSError, ValueError) as e:
            results.append((False, f"run {run}: {e}"))
        finally:
            if client is not None:
                code, err = client.close()
                logs.append(err)
                results.append((code == 0, f"run {run}: the server stopped when its input closed (status {code})"))
    log = "".join(logs)
    results.append((HOOK_NOTE in log, "the fake Garmin answered (the hook's line is in the server's stderr)"))
    results.append(
        (os.path.isfile(db_file), f"the local database file is where the docs say ({os.path.relpath(db_file, work)})")
    )
    if os.name == "posix" and os.path.isfile(db_file):
        mode = stat.S_IMODE(os.stat(db_file).st_mode)
        results.append((mode == 0o600, f"the database file is owner-only ({oct(mode)})"))
    if os.path.isfile(db_file):
        copies = stored_copies(db_file)
        results.append((copies > 0, f"get_daily_status kept a copy of the planned workouts ({copies})"))
    results += grep_results(log, hook, "the server's stderr")
    if not all(ok for ok, _ in results):
        sys.stderr.write(_redact(log, hook)[-6000:])
    return crossed_midnight(results, today)


def stored_copies(db_file):
    """How many copies of planned workouts the local database holds (ext/workout_copies.py)."""
    conn = sqlite3.connect(db_file)
    try:
        return conn.execute("SELECT count(*) FROM records WHERE kind = 'workout.copies'").fetchone()[0]
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


def grep_results(log, hook, where):
    with open(os.path.join(hook, "secrets.json"), encoding="utf-8") as f:
        secrets = json.load(f)
    hits = log_problems(log, secrets)
    lines = len(log.splitlines())
    # No values would make the check pass whatever the log holds.
    return [
        (
            bool(secrets) and not hits,
            f"no fixture name, note or id in {where} ({lines} lines, {len(secrets)} values; {len(hits)} found)",
        )
    ]


def _redact(text, hook):
    with open(os.path.join(hook, "secrets.json"), encoding="utf-8") as f:
        for value in json.load(f):
            text = text.replace(value, "<fixture value>")
    return text


# --- http (the image) -----------------------------------------------------------------------------------------


def run_http(url, hook):
    spec = importlib.util.spec_from_file_location("ci_smoke_probe", os.path.join(ROOT, "scripts", "ci-smoke-probe.py"))
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    results = []
    today = prepared_day(hook)
    calls, week_ago = read_calls(today)
    calls = calls + [
        (
            "compare_periods",
            {
                "start_date": week_ago,
                "end_date": today.isoformat(),
                "compare_start_date": (today - dt.timedelta(days=13)).isoformat(),
                "compare_end_date": (today - dt.timedelta(days=7)).isoformat(),
            },
            ['"kind":"period_comparison"'],
        )
    ]
    try:
        session = smoke.Session(url, os.environ["MCP_BEARER_TOKEN"])
        for name, args, need in calls:
            code, result = session.call(name, args)
            text = smoke.text_of(result)
            ok, detail = judge(name, text, result.get("isError") or code != 200, want=need)
            results.append((ok, f"{detail}; HTTP {code}"))
    except (OSError, ValueError, KeyError) as e:
        results.append((False, f"the calls over HTTP: {type(e).__name__}: {e}"))
    return crossed_midnight(results, today)


def run_logs(hook, log_file):
    with open(log_file, encoding="utf-8", errors="replace") as f:
        log = f.read()
    results = [(HOOK_NOTE in log, "the fake Garmin answered (the hook's line is in the log)")]
    return results + grep_results(log, hook, "the log")


# --- main -----------------------------------------------------------------------------------------------------


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="leg", required=True)
    s = sub.add_parser("stdio", help="start the server over stdio twice, call tools, grep its stderr")
    s.add_argument("--work", required=True, help="an empty folder for the hook, the database and a stand-in login")
    s.add_argument("--mcpb", metavar="DIR", help="an unpacked .mcpb: run its manifest's command (instead of --)")
    s.add_argument(
        "--timeout", type=float, default=600.0, help="seconds to wait for each answer (the first start installs)"
    )
    s.add_argument("cmd", nargs=argparse.REMAINDER, help="-- then the command that starts the server")
    s = sub.add_parser("prepare", help="write the hook folder WORK/hook (the image leg mounts it)")
    s.add_argument("--work", required=True)
    s = sub.add_parser("http", help="call tools over HTTP with the static bearer MCP_BEARER_TOKEN")
    s.add_argument("--work", required=True, help="the folder `prepare` wrote")
    s.add_argument("--url", required=True, help="the server's /mcp URL")
    s = sub.add_parser("logs", help="check the server's log, written after the calls (the image: docker logs)")
    s.add_argument("--work", required=True, help="the folder `prepare` wrote")
    s.add_argument("log", help="the log file")
    args = p.parse_args(argv)
    work = os.path.abspath(args.work)
    if args.leg == "prepare":
        print(prepare(work))
        return 0
    if args.leg == "http":
        results = run_http(args.url, os.path.join(work, "hook"))
    elif args.leg == "logs":
        results = run_logs(os.path.join(work, "hook"), args.log)
    else:
        cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
        if args.mcpb:
            cmd = _stdio_module().mcpb_command(args.mcpb)
        if not cmd:
            p.error("give the server's command after --, or --mcpb DIR")
        results = run_stdio(cmd, work, prepare(work), bool(args.mcpb), args.timeout)
    for ok, line in results:
        print(f"{'PASS' if ok else 'FAIL'} {line}", flush=True)
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
