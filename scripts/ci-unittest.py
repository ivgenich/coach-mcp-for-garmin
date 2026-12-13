#!/usr/bin/env python3
"""Run the unit tests and fail on any skip the leg does not allow.

    python -B scripts/ci-unittest.py                      # stdlib leg, one worker per CPU
    python -B scripts/ci-unittest.py --jobs 1             # one process per suite, as before 1.2.2
    REQUIRE_UPSTREAM=1 python -B scripts/ci-unittest.py   # full leg

Standard library only; Python 3.10 or newer. Two suites:

    ext            the tests in ext/tests/ that
                   `cd ext && python -m unittest discover -s tests -t tests` runs
    scripts/tests  the tests `python -m unittest discover -s scripts/tests -t scripts/tests`
                   runs from the repository root

A suite runs in its working directory with that directory on sys.path, as
`python -m` puts it there: the ext tests import the server modules from ext/.

Workers. The test modules (test*.py files) are dealt to --jobs worker slots
(default: the CPU count), each module to exactly one slot. The deal is
deterministic: longest module first onto the least loaded slot, by the seconds
recorded in scripts/ci-unittest-timings.json for this leg. A module the file
does not know counts as the median one, and the run names it in a NOTE (on
GitHub Actions also in a ::warning:: annotation). The Timings tests in
scripts/tests/test_ci_unittest_parallel.py fail until each table has a row for
every module and none for a module that is gone; the rows come from the CI
jobs' logs (TIMINGS_SOURCES), which print them also when a test failed. A slot
runs its modules of one suite in one child process, in name order, with a
temporary folder of its own (TMPDIR). A module recorded as longer than 30
seconds is cut into parts (every N-th test of it), so that the longest module
is not the shortest possible run; the parts are dealt like modules, each test
still to exactly one slot. A module that reads COACH_TEST_DATABASE_URL shares
one database with the others that do: when the variable is set they all go to
one slot, whole.

    --jobs N              worker slots; 1 runs each suite whole in one process
    --shard I/N           run only part I of N of the modules (the same deal, so
                          the N parts together are every module exactly once;
                          the run checks that, and says so when its part holds
                          no module of a suite; a suite with no module at all
                          fails in every part)
    --module-timeout S    kill a worker whose current module has run S seconds
                          (default 600) and fail the run
    --timings FILE        read the recorded seconds from FILE
    --write-timings FILE  write this run's seconds per module into FILE (this
                          leg's table only, or the "database" table when
                          COACH_TEST_DATABASE_URL is set in the full leg; run
                          with --jobs 1 for clean numbers; nothing is written
                          when a worker did not finish)
    --list                print the deal and exit

A worker's output is kept in a file and printed only when something in it
failed. A worker that crashes, is killed by a signal or times out fails the
run and names the module it was in and the modules it never reached; the
failures and errors it had before that are kept (it writes each one down as
it happens) and are printed and counted.

Every loaded test must run: a worker compares the tests it loaded with the
tests that started (a skip counts as started), the parts of a module cut in
parts must add up to the module, and a test that was loaded and never started
fails the run. Under coverage (`coverage run` with patch = subprocess, as the
full leg runs) every worker that finished must also have left its coverage
data file, or the run fails before the data is combined.

Then every skip is sorted by its reason.

stdlib leg (REQUIRE_UPSTREAM unset or not "1"): a Python without mcp and
upstream garmin_mcp. A skip passes only when its reason says what the test
needs (STDLIB_REASON). Any other skip fails the run.

full leg (REQUIRE_UPSTREAM=1): upstream garmin_mcp, the mcp version that
constraints.txt pins, hypothesis (config/requirements-test.txt) and, once
constraints.txt pins it, Garmin's Personal API client at its pin must be
installed, and a caddy binary must be found (CADDY or PATH). A skip passes only when its suite, test id and reason are
all in FULL_ALLOWED, or when it is an optional feature's skip (OPTIONAL) and
that feature is not required. Any other skip fails the run: nothing that
needs upstream, mcp 2.x or caddy may skip silently.

The optional features (tracing, history search) have packages the image's
default pins leave out (config/requirements-telemetry.txt,
config/requirements-history.txt) and Postgres tests that need a database.
Their skips pass in the full leg unless the feature is required:

    REQUIRE_TELEMETRY=1   the OpenTelemetry SDK must be installed; its skips fail
    REQUIRE_HISTORY=1     psycopg and LangChain must be installed; their skips fail
    REQUIRE_DATABASE=1    COACH_TEST_DATABASE_URL must be set; its skips fail

Every leg also checks test isolation (IsolationResult): a thread a test
started that is still alive after its cleanups (after a short grace join), or
a handler it left on the root logger, fails that test; such a thread used to
log into the next test's capture and flake it. A thread a class or module
fixture leaves behind fails the suite once all its tests have run.

Exit status: 0 when every test passed, every loaded test ran, every skip is
allowed, nothing leaked and every worker finished (with its coverage data,
under coverage); 1 otherwise; 2 for a bad command line.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import contextlib
import fnmatch
import importlib.metadata
import importlib.util
import json
import logging
import math
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "ext")
CONSTRAINTS = os.path.join(ROOT, "constraints.txt")
# Garmin's Personal API client (key mode). It needs Python 3.12, so the stdlib
# leg never has it; the full leg must have it at its pin once one exists.
KEY_CLIENT = "garmin-connect-personal-api-python"

# name: (folder discovery starts in and imports from, working directory; it is on sys.path too)
SUITES = {
    "ext": (os.path.join(EXT, "tests"), EXT),
    "scripts/tests": (os.path.join(ROOT, "scripts", "tests"), ROOT),
}
REQUIRED = {"ext"}  # a missing folder fails the run; any other is a note

# The only skips the full leg allows: (suite, test id, reason), all exact.
FULL_ALLOWED = {
    # skipIf(HAVE_UPSTREAM): this test covers the path without upstream. The
    # stdlib leg runs it.
    (
        "ext",
        "test_daily_status.EndToEnd.test_without_upstream_workouts_are_unstructured_guesses",
        "covers the plain-python path",
    ),
    # The full legs have neither uv nor hatchling (the Dockerfile's replay uninstalls the build backends):
    # CI's local-install job builds the wheel and runs these with REQUIRE_WHEEL=1, where a skip fails.
    ("scripts/tests", "test_packaging.Wheel.test_ext_without_its_tests", "needs uv or hatchling to build the wheel"),
    (
        "scripts/tests",
        "test_packaging.Wheel.test_tool_lists_upstream_and_the_commands",
        "needs uv or hatchling to build the wheel",
    ),
    # Linux runners have case-sensitive disks; macOS (the default APFS) runs it.
    (
        "scripts/tests",
        "test_deploy_script.DeployScriptUploadsTheCommit.test_a_folder_reached_by_another_case_of_its_name_deploys",
        "needs a case-insensitive disk for the temporary folder",
    ),
}

# An optional feature's skip, by its reason: (the variable that requires the feature, reason pattern).
# A reason naming COACH_TEST_DATABASE_URL is the database's, whatever else it names (checked first).
OPTIONAL = {
    "database": ("REQUIRE_DATABASE", re.compile(r"^needs .*\bCOACH_TEST_DATABASE_URL\b")),
    "telemetry": ("REQUIRE_TELEMETRY", re.compile(r"^needs (the )?(opentelemetry|telemetry)", re.I)),
    "history": (
        "REQUIRE_HISTORY",
        re.compile(r"^needs (the )?(history packages|psycopg|langchain|onnxruntime|numpy|tokenizers|pgvector)", re.I),
    ),
}
# What a required feature needs: modules that must import, or a variable that must be set.
REQUIRED_MODULES = {
    "telemetry": ("opentelemetry.sdk", "opentelemetry.exporter.otlp.proto.http"),
    "history": ("psycopg", "langchain_core", "langchain_postgres"),
}
DATABASE_ENV = "COACH_TEST_DATABASE_URL"

# The parallel run. Seconds per module, by table: {"stdlib": {"ext/test_x": 1.2, ...}, "full": {...},
# "database": {...}}, the last for the full leg with COACH_TEST_DATABASE_URL set (the Postgres tests run
# instead of skipping). Each table has a row for every test module (timings_gaps).
TIMINGS = os.path.join(ROOT, "scripts", "ci-unittest-timings.json")
# Where each table's rows come from: the job of .github/workflows/ci.yml that writes them (--write-timings)
# and prints them in its log, in the group "Seconds per module on this runner".
TIMINGS_SOURCES = {"stdlib": "tests (stdlib)", "full": "tests (full)", "database": "tests (postgres)"}
DEFAULT_SECONDS = 1.0  # a module's weight when the timings file knows no module at all
# The modules with no recorded seconds a deal names, one line for the rest: GitHub shows 10 warnings of a step.
UNTIMED_SHOWN = 9
# A module recorded as longer than this is cut into parts of about this long, at most MAX_PARTS: its
# tests are dealt in turn (the 1st to part 1, the 2nd to part 2, ...), so two workers can share it.
SPLIT_SECONDS = 30.0
MAX_PARTS = 8
# A worker whose current module has run this long is killed. No module or part of one is recorded over
# SPLIT_SECONDS (30), and a loaded machine doubles that; 10 minutes is a hang, not a slow day.
MODULE_TIMEOUT = 600.0
POLL_SECONDS = 0.05

# The skips the stdlib leg allows: a reason that names what the test needs ("needs hypothesis" among
# them: the stdlib leg has no hypothesis). The full and history legs install hypothesis, so there that
# skip matches neither FULL_ALLOWED nor OPTIONAL and fails the run.
STDLIB_REASON = re.compile(r"^(needs .+|garmin_mcp not installed|no caddy binary found|root ignores file modes)$")

# Isolation: how long the threads a test left running get, in all, to finish before they count as leaked.
GRACE_SECONDS = 2.0
# What a test may leave behind. Keep both lists short and say why: a test stops and joins what it
# started in its cleanups (addCleanup runs before the check). Threads and handlers that were there before
# the test started are never counted (whoever started a pool owns it).
#
# Process-wide threads a module keeps for the life of the process, started by whichever test uses them
# first: (module, the attribute path to the one Thread allowed now). Only the current one is allowed; a
# replaced one still alive is a leak.
SINGLETON_THREADS = (
    # mcp2_compat's tool loop: one asyncio loop on a daemon thread for every async tool, by design.
    ("mcp2_compat", ("_tool_loop", "thread")),
    # langchain-postgres: PGEngine.from_connection_string starts one class-wide asyncio loop on a daemon
    # thread for the process (history_retrieval caches one engine per database), and that loop's default
    # executor keeps its worker threads ("asyncio_N") for reuse. Only those exact objects are ignored.
    ("langchain_postgres.v2.engine", ("PGEngine", "_default_thread")),
    ("langchain_postgres.v2.engine", ("PGEngine", "_default_loop", "_default_executor", "_threads")),
)
# Handlers a library puts on the root logger, by module and class name.
IGNORED_HANDLERS = (
    # mcp's MCPServer()/FastMCP() calls logging.basicConfig(handlers=[RichHandler(...)]) when the root
    # logger has none: the server's own stderr handler, added again whenever a test cleared the root.
    ("rich.logging", "RichHandler"),
)


def ignored_thread(thread) -> bool:
    for module, path in SINGLETON_THREADS:
        obj = sys.modules.get(module)
        for name in path:
            obj = getattr(obj, name, None)
        if obj is thread or (isinstance(obj, (set, frozenset, list, tuple)) and thread in obj):
            return True
    return False


def ignored_handler(handler) -> bool:
    return (type(handler).__module__, type(handler).__qualname__) in IGNORED_HANDLERS


def leaked_threads(before, grace: float = GRACE_SECONDS) -> list:
    """The threads alive now that were not in before (a set of Thread objects) and are not ignored,
    after joining them for up to grace seconds in all."""
    deadline = time.monotonic() + grace
    leaked = []
    for thread in threading.enumerate():
        if thread in before or thread is threading.current_thread() or ignored_thread(thread):
            continue
        if isinstance(thread, threading._DummyThread):  # started outside threading
            # A raw _thread thread that called current_thread(): threading can neither join it nor tell
            # when it ends (the dummy entry outlives it), so it is skipped instead of crashing the run.
            continue
        thread.join(max(0.0, deadline - time.monotonic()))
        if thread.is_alive():
            leaked.append(thread)
    return leaked


def describe(thread) -> str:
    return f"{thread.name!r} ({'daemon' if thread.daemon else 'non-daemon'}, target {_target(thread)})"


def _target(thread) -> str:
    target = getattr(thread, "_target", None)
    if target is None:
        return type(thread).__name__ + ".run"
    return getattr(target, "__qualname__", None) or repr(target)


class IsolationResult(unittest.TextTestResult):
    """A TextTestResult that fails a test which leaves a thread running or a handler on the root logger.

    The check runs in stopTest, after tearDown and every cleanup, so a test that stops what it started in
    its cleanups passes. A leaked handler is also taken off the root logger so later tests do not
    inherit it; a leaked thread cannot be stopped from here and is reported once."""

    grace = GRACE_SECONDS

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reported_threads = set()  # every thread a test was failed for
        self.started: list[str] = []  # the id of every test that started (a skipped one starts too)
        self._threads_before = set()
        self._handlers_before = []

    def startTest(self, test):
        self.started.append(test.id())
        self._threads_before = set(threading.enumerate())
        self._handlers_before = list(logging.getLogger().handlers)
        super().startTest(test)

    def stopTest(self, test):
        problems = []
        threads = leaked_threads(self._threads_before, self.grace)
        self.reported_threads.update(threads)
        if threads:
            problems.append(
                f"left {len(threads)} thread(s) running after its cleanups: "
                + ", ".join(describe(t) for t in threads)
                + "; stop and join them in the test's cleanups"
            )
        root = logging.getLogger()
        handlers = [h for h in root.handlers if h not in self._handlers_before and not ignored_handler(h)]
        if handlers:
            for h in handlers:
                root.removeHandler(h)
            problems.append(
                f"left {len(handlers)} handler(s) on the root logger: "
                + ", ".join(repr(h) for h in handlers)
                + "; remove them in the test's cleanups"
            )
        if problems:
            msg = f"isolation: {test.id()} " + "; it also ".join(problems)
            self.addFailure(test, (AssertionError, AssertionError(msg), None))
        super().stopTest(test)


def pinned(dist: str) -> str | None:
    """The version constraints.txt pins for dist (text after '#' ignored; names compared as pip does)."""
    want = re.sub(r"[-_.]+", "-", dist).lower()
    try:
        with open(CONSTRAINTS, encoding="utf-8") as f:
            for line in f:
                m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)", line.split("#", 1)[0].strip())
                if m and re.sub(r"[-_.]+", "-", m.group(1)).lower() == want:
                    return m.group(2)
    except OSError:
        return None
    return None


def installed(dist: str) -> str | None:
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def required_features() -> set[str]:
    """The optional features this run requires (REQUIRE_TELEMETRY / REQUIRE_HISTORY / REQUIRE_DATABASE = 1)."""
    return {name for name, (var, _) in OPTIONAL.items() if os.environ.get(var) == "1"}


def optional_feature(reason: str) -> str | None:
    """The optional feature a skip reason belongs to, or None. A reason naming COACH_TEST_DATABASE_URL is
    the database's ("needs psycopg and COACH_TEST_DATABASE_URL": REQUIRE_HISTORY=1 already makes psycopg
    importable, so only the database can be missing)."""
    found = [name for name, (_, rx) in OPTIONAL.items() if rx.search(reason)]
    return found[0] if found else None


def _importable(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def feature_problems(required: set[str]) -> list[str]:
    """Problems with the environment for the required features; [] when it fits."""
    problems = []
    for name in sorted(required):
        if name == "database":
            if not os.environ.get(DATABASE_ENV):
                problems.append(f"REQUIRE_DATABASE=1 but {DATABASE_ENV} is not set")
            continue
        missing = [m for m in REQUIRED_MODULES[name] if not _importable(m)]
        if missing:
            problems.append(f"{OPTIONAL[name][0]}=1 but {', '.join(missing)} cannot be imported")
    return problems


def preflight(full: bool) -> list[str]:
    """Problems with the environment for this leg; [] when it fits."""
    problems = feature_problems(required_features())
    has_upstream = importlib.util.find_spec("garmin_mcp") is not None
    mcp = installed("mcp")
    client = installed(KEY_CLIENT)
    if full:
        want = pinned("mcp")
        if not has_upstream:
            problems.append("REQUIRE_UPSTREAM=1 but upstream garmin_mcp is not installed")
        if not _importable("hypothesis"):
            # The property tests skip without it ("needs hypothesis"): only the stdlib leg allows that.
            problems.append("REQUIRE_UPSTREAM=1 but hypothesis is not installed (config/requirements-test.txt)")
        if want is None:
            problems.append("cannot read the mcp pin from constraints.txt")
        elif mcp != want:
            problems.append(f"REQUIRE_UPSTREAM=1 but mcp is {mcp or 'not installed'} (constraints.txt pins {want})")
        want = pinned(KEY_CLIENT)
        if want is not None and client != want:
            problems.append(
                f"REQUIRE_UPSTREAM=1 but {KEY_CLIENT} is {client or 'not installed'} (constraints.txt pins {want})"
            )
    elif has_upstream or mcp is not None or client is not None:
        problems.append(
            f"the stdlib leg needs a Python without mcp, upstream garmin_mcp and {KEY_CLIENT} "
            "(set REQUIRE_UPSTREAM=1 for the full leg)"
        )
    return problems


def skip_allowed(name: str, test_id: str, reason: str, full: bool, required: set[str]) -> bool:
    """Whether this leg allows the skip of test_id in suite name (see the module docstring)."""
    if full:
        feature = optional_feature(reason)
        return (name, test_id, reason) in FULL_ALLOWED or (feature is not None and feature not in required)
    return bool(STDLIB_REASON.match(reason))


def verdict(
    name: str,
    full: bool,
    leg: str,
    ran: int,
    failures: int,
    errors: int,
    unexpected_successes: int,
    skipped: list,
    fixture_leaks: int,
    problems: tuple = (),
    expected: bool = True,
) -> int:
    """Sort the skips of suite name (pairs of test id and reason), print them and the suite's one-line
    result; 1 when the suite failed, else 0. problems are the runner's own (a worker that crashed);
    expected is False when no module of the suite was due to run here (another shard has them)."""
    allowed, unexpected = [], []
    required = required_features()
    for test_id, reason in skipped:
        ok = skip_allowed(name, test_id, reason, full, required)
        (allowed if ok else unexpected).append((test_id, reason))

    by_reason = collections.Counter(reason for _, reason in allowed)
    for reason, n in sorted(by_reason.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"ci-unittest: {name}: allowed skip x{n}: {reason}")
    for test_id, reason in unexpected:
        print(f"ci-unittest: {name}: UNEXPECTED SKIP {test_id}: {reason}")

    bad = list(problems)
    if ran == 0 and expected:
        bad.append("no tests ran")
    elif ran == 0 and not bad and not skipped:
        print(f"ci-unittest: {name}: this shard holds no module of the suite; its modules run in the other shards")
    if failures or errors or unexpected_successes:
        bad.append("tests failed")
    if unexpected:
        bad.append(f"{len(unexpected)} unexpected skips")
    if fixture_leaks:
        bad.append(f"{fixture_leaks} threads leaked by fixtures")
    print(
        f"ci-unittest: {leg} leg, {name}, python {sys.version.split()[0]}: ran {ran}, "
        f"failures {failures}, errors {errors}, "
        f"skipped {len(skipped)} (allowed {len(allowed)}, unexpected {len(unexpected)}): "
        + ("FAIL (" + "; ".join(bad) + ")" if bad else "PASS"),
        flush=True,
    )
    return 1 if bad else 0


def enter(cwd: str) -> None:
    """Work in a suite's working directory with it first on sys.path, as `cd <cwd> && python -m unittest`
    has it (discovery then puts the suite's folder before it)."""
    os.chdir(cwd)
    if cwd not in sys.path:
        sys.path.insert(0, cwd)


def run_suite(name: str, full: bool, leg: str) -> int:
    """Run one suite whole in this process (--jobs 1: the parent starts one process per suite)."""
    start, cwd = SUITES[name]
    enter(cwd)
    suite = unittest.TestLoader().discover(start_dir=start, top_level_dir=start)
    loaded = [test.id() for test in _tests(suite)]
    baseline = set(threading.enumerate())  # after discovery: a module-level pool belongs to its module
    result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1, resultclass=IsolationResult).run(suite)
    missing = not_run(loaded, result)
    for line in not_run_lines(name, missing):
        print(line)
    # What a class or module fixture left running (a test's own leaks were reported, and are not again).
    fixture_leaks = leaked_threads(baseline | result.reported_threads)
    for t in fixture_leaks:
        print(f"ci-unittest: {name}: LEAKED THREAD after the last test (a class or module fixture's): {describe(t)}")
    return verdict(
        name,
        full,
        leg,
        result.testsRun,
        len(result.failures),
        len(result.errors),
        len(result.unexpectedSuccesses),
        [(test.id(), reason) for test, reason in result.skipped],
        len(fixture_leaks),
        (f"{len(missing)} loaded tests did not run",) if missing else (),
    )


def _tests(suite):
    """Every test of a loaded suite, in the order it runs."""
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _tests(item)
        else:
            yield item


def fixture_scopes(result) -> list[str]:
    """The classes and modules whose setUpClass or setUpModule raised (an error, or SkipTest: one skip for
    the whole scope). unittest records that once and starts none of the scope's tests: they are accounted
    for by that one entry, which fails the run or is sorted with the skips."""
    scopes = []
    for test, _ in list(result.errors) + list(result.skipped):
        m = re.fullmatch(r"(?:setUpClass|setUpModule) \((.+)\)", test.id())
        if m:
            scopes.append(m.group(1) + ".")
    return scopes


def not_run(loaded: list[str], result) -> list[str]:
    """The ids of the loaded tests that never started, each as often as it is missing. A test starts when it
    runs or is skipped. The tests of a scope whose fixture raised are left out (fixture_scopes); what is
    left is a test the run lost: one it never reached, or one a part of a module dropped."""
    scopes = tuple(fixture_scopes(result))
    missing = collections.Counter(loaded) - collections.Counter(result.started)
    return sorted(test_id for test_id in missing.elements() if not (scopes and test_id.startswith(scopes)))


NOT_RUN_SHOWN = 20


def not_run_lines(name: str, missing: list[str]) -> list[str]:
    lines = [f"ci-unittest: {name}: LOADED BUT NOT RUN: {test_id}" for test_id in missing[:NOT_RUN_SHOWN]]
    if len(missing) > NOT_RUN_SHOWN:
        lines.append(f"ci-unittest: {name}: LOADED BUT NOT RUN: and {len(missing) - NOT_RUN_SHOWN} more")
    return lines


# --- the parallel run: the deal -------------------------------------------------------------------------


def test_modules(start: str) -> list[str]:
    """The test modules discovery loads from start: every test*.py file there and in its packages, by
    name without ".py", sorted, each once (a worker loads a name with discovery's own pattern, so two
    files of one name in different packages are one unit and both run)."""
    names = set()

    def walk(folder: str) -> None:
        for entry in sorted(os.listdir(folder)):
            path = os.path.join(folder, entry)
            if os.path.isfile(path):
                if fnmatch.fnmatch(entry, "test*.py") and entry[:-3].isidentifier():
                    names.add(entry[:-3])
            elif os.path.isdir(path) and os.path.isfile(os.path.join(path, "__init__.py")):
                walk(path)

    walk(start)
    return sorted(names)


def all_units(suites: dict | None = None) -> list[tuple[str, str]]:
    """Every (suite, module) there is to run, in suite then name order."""
    suites = SUITES if suites is None else suites
    return [
        (name, module) for name, (start, _) in suites.items() if os.path.isdir(start) for module in test_modules(start)
    ]


def unit_key(unit: tuple) -> str:
    """The timings key of a unit: (suite, module), or (suite, module, part, of) for a part of one."""
    return f"{unit[0]}/{unit[1]}"


def unit_label(unit: tuple) -> str:
    return unit_key(unit) + (f"[{unit[2] + 1}/{unit[3]}]" if len(unit) == 4 else "")


def split_units(units: list, timings: dict[str, float], whole: tuple = ()) -> list:
    """units with every module recorded over SPLIT_SECONDS cut into parts: (suite, module, part, of) for
    part 0..of-1. The modules in whole are never cut. A part holds every of-th test of the module."""
    keep = set(whole)
    out: list = []
    for unit in units:
        of = 1 if unit in keep else min(MAX_PARTS, math.ceil(timings.get(unit_key(unit), 0.0) / SPLIT_SECONDS))
        out.extend((*unit, part, of) for part in range(of)) if of > 1 else out.append(unit)
    return out


def timings_table(full: bool) -> str:
    """The timings table this run reads and writes: its leg's, or "database" for a run with a database."""
    if not full:
        return "stdlib"
    return "database" if os.environ.get(DATABASE_ENV) else "full"


def load_timings(path: str, table: str) -> dict[str, float]:
    """The recorded seconds per "suite/module" in table; {} when the file is missing or not as expected.
    The "database" table lies over the "full" one: a module it has no row for weighs as in the full leg."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        found = dict(data.get("full", {})) if table == "database" else {}
        found.update(data.get(table, {}))
        return {str(k): float(v) for k, v in found.items() if isinstance(v, (int, float)) and v >= 0}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def timings_gaps(path: str = TIMINGS, units: list | None = None) -> list[str]:
    """Why the timings file does not fit the test modules ([] when it does): each table of TIMINGS_SOURCES
    must have a row for every module of units (default: all_units()) and none for a module that is gone.
    Each line names the table and the module, and where the module's seconds come from."""
    keys = [unit_key(u) for u in (all_units() if units is None else units)]
    known = set(keys)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        return [f"cannot read the timings file: {e}"]
    if not isinstance(data, dict):
        return ["the timings file is not a JSON object of tables"]
    lines = [
        f"{table!r} is no table the runner reads ({', '.join(TIMINGS_SOURCES)}): delete it"
        for table in data
        if table not in TIMINGS_SOURCES
    ]
    for table, job in TIMINGS_SOURCES.items():
        source = (
            f'from the log of the "{job}" job of a CI run, group "Seconds per module on this runner '
            f'(the {table} table of scripts/ci-unittest-timings.json)"'
        )
        rows = data.get(table)
        if not isinstance(rows, dict):
            lines.append(f"the {table} table is missing: copy it whole {source}")
            continue
        lines += [
            f'the {table} table has no row for {key}: add "{key}": <seconds> {source}'
            for key in keys
            if key not in rows
        ]
        lines += [
            f"the {table} table has a row for {key}, which is no test module now: delete the row"
            for key in rows
            if key not in known
        ]
    return lines


def database_units(units: list, suites: dict | None = None) -> list:
    """The units whose file reads COACH_TEST_DATABASE_URL: with a database they share its tables."""
    suites = SUITES if suites is None else suites
    found = []
    for name, module in units:
        for folder, _, files in os.walk(suites[name][0]):
            if module + ".py" in files:
                with open(os.path.join(folder, module + ".py"), encoding="utf-8", errors="replace") as f:
                    if DATABASE_ENV in f.read():
                        found.append((name, module))
                        break
    return found


def untimed_lines(keys: list[str], fallback: float) -> list[str]:
    """What a deal prints for the modules (timings keys) it has no seconds for: a NOTE for each of the first
    UNTIMED_SHOWN and one for the rest, and on GitHub Actions each also as a ::warning:: annotation."""
    texts = [
        f"{key} has no recorded seconds for this leg: the deal weighs it as the median module "
        f"({fallback:.1f}s). Add its row to scripts/ci-unittest-timings.json from the CI job's log "
        '(group "Seconds per module on this runner")'
        for key in keys[:UNTIMED_SHOWN]
    ]
    if len(keys) > UNTIMED_SHOWN:
        texts.append(f"and {len(keys) - UNTIMED_SHOWN} more modules have no recorded seconds for this leg")
    github = os.environ.get("GITHUB_ACTIONS") == "true"
    lines = []
    for text in texts:
        lines.append(f"ci-unittest: NOTE: {text}")
        if github:
            lines.append(f"::warning title=ci-unittest timings::{text}")
    return lines


def deal(units: list, timings: dict[str, float], bins: int, together: tuple = (), quiet: bool = False) -> list[list]:
    """Deal units into bins lists, longest first onto the least loaded bin (ties: the lower bin). Each
    list in together is dealt as one item, so its units share a bin. The same input gives the same deal;
    every unit lands in exactly one bin; each bin keeps the order of units. A unit with no seconds in
    timings weighs as the median known one, and is named (untimed_lines) unless quiet."""
    if bins < 1:
        raise ValueError("bins must be at least 1")
    order = {unit: i for i, unit in enumerate(units)}
    if len(order) != len(units):
        raise ValueError("a unit is listed twice")
    known = [timings[unit_key(u)] for u in units if unit_key(u) in timings]
    fallback = statistics.median(known) if known else DEFAULT_SECONDS
    if not quiet:
        untimed = dict.fromkeys(unit_key(u) for u in units if unit_key(u) not in timings)
        for line in untimed_lines(list(untimed), fallback):
            print(line, flush=True)

    def weight(unit) -> float:
        return timings.get(unit_key(unit), fallback) / (unit[3] if len(unit) == 4 else 1)

    grouped: set = set()
    items = []
    for group in together:
        members = sorted({u for u in group if u in order and u not in grouped}, key=order.__getitem__)
        if members:
            grouped.update(members)
            items.append(members)
    items.extend([u] for u in units if u not in grouped)
    items.sort(key=lambda members: (-sum(map(weight, members)), order[members[0]]))

    loads = [0.0] * bins
    dealt: list[list] = [[] for _ in range(bins)]
    for members in items:
        target = min(range(bins), key=lambda i: (loads[i], i))
        loads[target] += sum(map(weight, members))
        dealt[target].extend(members)
    return [sorted(b, key=order.__getitem__) for b in dealt]


def plan(
    units: list, timings: dict[str, float], jobs: int, shard: tuple[int, int] | None = None, together: tuple = ()
) -> list[list]:
    """The worker slots for this run: the units of the shard (part I of N, or all), dealt to at most jobs
    slots; no slot is empty unless there is nothing to run. A unit with no recorded seconds is named once."""
    if shard is not None:
        units = deal(units, timings, shard[1], together)[shard[0] - 1]
    slots = deal(units, timings, max(1, min(jobs, len(units))), together, quiet=shard is not None)
    return [slot for slot in slots if slot] or [[]]


def expected_seconds(slot: list, timings: dict[str, float]) -> float:
    return sum(timings.get(unit_key(u), 0.0) / (u[3] if len(u) == 4 else 1) for u in slot)


# --- the parallel run: one worker -----------------------------------------------------------------------


def _module_of(test) -> str:
    """The test module a test belongs to (a module that failed to import is named by its test method)."""
    if type(test).__module__ == "unittest.loader":  # _FailedTest
        return getattr(test, "_testMethodName", "unittest.loader").rsplit(".", 1)[-1]
    return type(test).__module__.rsplit(".", 1)[-1]


class WorkerResult(IsolationResult):
    """IsolationResult that also says which module is running (for the parent's timeout) and how long
    each took."""

    note = staticmethod(lambda module: None)  # set by run_worker
    events: str | None = None  # the file each failure is written to as it happens; set by run_worker

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.seconds: dict[str, float] = {}
        self._module: str | None = None
        self._since = time.monotonic()
        self._written = {"failures": 0, "errors": 0, "unexpectedSuccesses": 0}

    def _write_events(self) -> None:
        """Append what failed since the last call to the events file: the parent reads it when this
        process never writes its result (a crash or a timeout would otherwise take the failures along)."""
        if self.events is None:
            return
        lines = []
        for kind, done in self._written.items():
            found = getattr(self, kind)
            for entry in found[done:]:
                test, text = entry if isinstance(entry, tuple) else (entry, "")
                lines.append(json.dumps({"kind": kind, "id": test.id(), "text": text}))
            self._written[kind] = len(found)
        if lines:
            with open(self.events, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
                f.flush()
                os.fsync(f.fileno())

    def _switch(self, module: str | None) -> None:
        now = time.monotonic()
        if self._module is not None:
            self.seconds[self._module] = self.seconds.get(self._module, 0.0) + now - self._since
        self._module, self._since = module, now
        if module is not None:
            self.note(module)

    def startTest(self, test):
        self._write_events()  # a class or module fixture's error, recorded between two tests
        module = _module_of(test)
        if module != self._module:
            self._switch(module)
        super().startTest(test)

    def stopTest(self, test):
        super().stopTest(test)
        self._write_events()

    def stopTestRun(self):
        super().stopTestRun()
        self._write_events()
        self._switch(None)


def run_worker(spec_path: str) -> int:
    """Run the modules a spec file lists (one suite's) in this process and write the result file. The
    parent reads the progress file to know the module in hand. spec["parts"] names the modules this
    worker runs only parts of: {module: [of, [part, ...]]}."""
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)
    name, start, modules = spec["name"], spec["start"], spec["modules"]

    def note(what: str) -> None:
        with open(spec["progress"], "a", encoding="utf-8") as f:
            f.write(what + "\n")

    enter(spec["cwd"])
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    seconds = {}
    counts = {}  # module: [the tests discovery loads from it, the tests of them this worker runs]
    for module in modules:
        note(module)
        began = time.monotonic()
        loaded = loader.discover(start_dir=start, pattern=module + ".py", top_level_dir=start)
        whole = loaded.countTestCases()
        if module in spec.get("parts", {}):
            of, mine = spec["parts"][module]
            loaded = unittest.TestSuite(t for i, t in enumerate(_tests(loaded)) if i % of in mine)
        counts[module] = [whole, loaded.countTestCases()]
        suite.addTests(loaded)
        seconds[module] = time.monotonic() - began
    loaded_ids = [test.id() for test in _tests(suite)]
    baseline = set(threading.enumerate())  # after loading: a module-level pool belongs to its module
    WorkerResult.note = staticmethod(note)
    WorkerResult.events = spec.get("events")
    result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1, resultclass=WorkerResult).run(suite)
    note("(after the last test)")
    fixture_leaks = leaked_threads(baseline | result.reported_threads)
    for t in fixture_leaks:
        print(f"ci-unittest: {name}: LEAKED THREAD after the last test (a class or module fixture's): {describe(t)}")
    for module, took in result.seconds.items():
        seconds[module] = seconds.get(module, 0.0) + took
    out = {
        "ran": result.testsRun,
        "failures": [test.id() for test, _ in result.failures],
        "errors": [test.id() for test, _ in result.errors],
        "unexpected_successes": len(result.unexpectedSuccesses),
        "skipped": [[test.id(), reason] for test, reason in result.skipped],
        "fixture_leaks": len(fixture_leaks),
        "seconds": seconds,
        "loaded": counts,
        "not_run": not_run(loaded_ids, result),
    }
    sys.stdout.flush()
    sys.stderr.flush()
    with open(spec["result"] + ".tmp", "w", encoding="utf-8") as f:
        json.dump(out, f)
    os.replace(spec["result"] + ".tmp", spec["result"])
    note("(exit)")
    return 0


# --- the parallel run: the parent -----------------------------------------------------------------------

_LIVE: set = set()  # the worker processes running now (killed when the run is interrupted)
_PRINT = threading.Lock()


def _kill(proc) -> None:
    """Kill a worker and everything it started (it leads a process group of its own)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError):
        proc.kill()
    proc.wait()


def _last_line(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().split("\n")
    except OSError:
        return None
    return lines[-2] if len(lines) > 1 else None  # the last whole line


def coverage_base(env=None) -> str | None:
    """The coverage data file the workers write beside (each its own, with a suffix), or None when this
    run is not measured. `coverage run` with `patch = subprocess` puts COVERAGE_PROCESS_CONFIG into the
    environment its child processes inherit (COVERAGE_PROCESS_START is the older, hand-set way); the data
    file is COVERAGE_FILE, or .coverage in the folder the run started in."""
    env = os.environ if env is None else env
    if not (env.get("COVERAGE_PROCESS_CONFIG") or env.get("COVERAGE_PROCESS_START")):
        return None
    return os.path.abspath(env.get("COVERAGE_FILE") or ".coverage")


def coverage_data_left(base: str, pid: int) -> bool:
    """Whether the process pid left a coverage data file (parallel = true): BASE.<host>.pid<pid>.X<random>x
    and a suffix in coverage 7.17, BASE.<host>.<pid>.<random> in older ones."""
    folder, name = os.path.split(base)
    try:
        entries = os.listdir(folder or ".")
    except OSError:
        return False
    mine = re.compile(re.escape(name) + r"\..*\.(?:pid)?" + str(int(pid)) + r"\..+")
    return any(mine.fullmatch(entry) for entry in entries)


def read_events(path: str) -> list[dict]:
    """The failures a worker wrote down as they happened (see WorkerResult): whole lines only."""
    found = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f.read().split("\n")[:-1]:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("kind") in ("failures", "errors", "unexpectedSuccesses"):
                    found.append(event)
    except OSError:
        pass
    return found


def run_task(task: dict, timeout: float) -> dict:
    """Run one worker process (a slot's modules of one suite) to its end, its timeout or its crash.
    The outcome: the worker's result (see run_worker) plus status ("done", "timeout", "crashed"), detail,
    wall (seconds), unfinished (the modules that did not finish), early (what failed before a worker that
    never wrote its result ended) and coverage (False when a measured worker left no data file)."""
    os.makedirs(task["tmp"], exist_ok=True)
    spec = {k: task[k] for k in ("name", "start", "cwd", "modules", "parts", "progress", "result", "events")}
    with open(task["spec"], "w", encoding="utf-8") as f:
        json.dump(spec, f)
    env = dict(os.environ, TMPDIR=task["tmp"], TEMP=task["tmp"], TMP=task["tmp"])
    began = time.monotonic()
    with open(task["log"], "wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-B", os.path.abspath(__file__), "--worker", task["spec"]],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,
        )
    _LIVE.add(proc)
    status, detail = "done", ""
    current, since, size = None, began, -1
    try:
        while True:
            code = proc.poll()
            try:
                now_size = os.path.getsize(task["progress"])
            except OSError:
                now_size = -1
            if now_size != size:
                size, since = now_size, time.monotonic()
                current = _last_line(task["progress"]) or current
            if code is not None:
                break
            if time.monotonic() - since > timeout:
                _kill(proc)
                status = "timeout"
                detail = f"{current or 'the worker start'} ran over {timeout:g} seconds; the worker was killed"
                break
            time.sleep(POLL_SECONDS)
    finally:
        if proc.poll() is None:
            _kill(proc)
        _LIVE.discard(proc)

    outcome = {
        "ran": 0,
        "failures": [],
        "errors": [],
        "unexpected_successes": 0,
        "skipped": [],
        "fixture_leaks": 0,
        "seconds": {},
        "loaded": {},
        "not_run": [],
        "early": [],
    }
    try:
        with open(task["result"], encoding="utf-8") as f:
            outcome.update(json.load(f))
        finished = True
    except (OSError, ValueError):
        finished = False
    if not finished:
        # No result: what the worker wrote down before it ended still counts, and is printed by run_slot.
        early = read_events(task["events"])
        outcome["early"] = early
        outcome["failures"] = [e.get("id", "?") for e in early if e["kind"] == "failures"]
        outcome["errors"] = [e.get("id", "?") for e in early if e["kind"] == "errors"]
        outcome["unexpected_successes"] = sum(e["kind"] == "unexpectedSuccesses" for e in early)
    current = _last_line(task["progress"]) or current
    if status == "done" and (proc.returncode != 0 or not finished):
        status = "crashed"
        how = f"signal {-proc.returncode}" if proc.returncode < 0 else f"exit status {proc.returncode}"
        detail = f"the worker ended with {how} in {current or 'its start'}"
    modules = task["modules"]
    unfinished = []
    if not finished:  # with a result every test ran: the worker hung or died on its way out
        unfinished = modules[modules.index(current) :] if current in modules else list(modules)
    base = task.get("coverage")
    measured = base is None or status != "done" or coverage_data_left(base, proc.pid)
    outcome.update(
        status=status, detail=detail, wall=time.monotonic() - began, unfinished=unfinished, coverage=measured
    )
    return outcome


def _task_failed(outcome: dict) -> bool:
    return bool(
        outcome["status"] != "done"
        or outcome["failures"]
        or outcome["errors"]
        or outcome["unexpected_successes"]
        or outcome["fixture_leaks"]
        or outcome["not_run"]
        or not outcome["coverage"]
    )


def run_slot(index: int, tasks: list, timeout: float, total: int) -> list:
    """Run a slot's tasks one after another; print each one's line, and its output when it failed."""
    outcomes = []
    for task in tasks:
        outcome = run_task(task, timeout)
        outcomes.append(outcome)
        failed = _task_failed(outcome)
        with _PRINT:
            if failed:
                print(f"ci-unittest: {task['name']}: worker {index + 1}/{total}: output:", flush=True)
                try:
                    with open(task["log"], encoding="utf-8", errors="replace") as f:
                        sys.stdout.write(f.read())
                except OSError as e:
                    print(f"(no output file: {e})")
                print()
            if outcome["status"] != "done":
                print(
                    f"ci-unittest: {task['name']}: worker {index + 1}/{total}: "
                    f"{outcome['status'].upper()}: {outcome['detail']}"
                )
                if outcome["unfinished"]:
                    print(
                        f"ci-unittest: {task['name']}: worker {index + 1}/{total}: did not finish: "
                        + ", ".join(outcome["unfinished"])
                    )
                kinds = {"failures": "FAIL", "errors": "ERROR", "unexpectedSuccesses": "UNEXPECTED SUCCESS"}
                for event in outcome["early"]:  # unittest prints these at the end, which never came
                    print(
                        f"ci-unittest: {task['name']}: worker {index + 1}/{total}: before that, "
                        f"{kinds[event['kind']]}: {event.get('id', '?')}"
                    )
                    if event.get("text"):
                        print(str(event["text"]).rstrip("\n"))
            for line in not_run_lines(task["name"], outcome["not_run"]):
                print(line)
            if not outcome["coverage"]:
                print(
                    f"ci-unittest: {task['name']}: worker {index + 1}/{total}: NO COVERAGE DATA: the worker "
                    f"finished but left no data file beside {task.get('coverage')}"
                )
            print(
                f"ci-unittest: {task['name']}: worker {index + 1}/{total}: {len(task['modules'])} modules, "
                f"ran {outcome['ran']} in {outcome['wall']:.1f}s: " + ("FAIL" if failed else "ok"),
                flush=True,
            )
    return outcomes


def write_timings(path: str, table: str, seconds: dict[str, float]) -> None:
    """Put this run's seconds per module into the file's table (the other tables stay)."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    rows = dict(data.get(table, {}))
    rows.update({k: max(0.1, round(v, 1)) for k, v in seconds.items()})
    data[table] = dict(sorted(rows.items()))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(data.items())), f, indent=1)
        f.write("\n")


@contextlib.contextmanager
def _stop_on_signals():
    """While the workers run, SIGTERM and SIGHUP end the run as Ctrl-C does (the workers lead process
    groups of their own, so the signal does not reach them: the run must kill them). Main thread only."""

    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    saved = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                saved[getattr(signal, name)] = signal.signal(getattr(signal, name), stop)
    try:
        yield
    finally:
        for signum, handler in saved.items():
            signal.signal(signum, handler)


def shard_gaps(units: list, timings: dict[str, float], shards: int, together: tuple = ()) -> list[str]:
    """Why the SHARDS parts of the deal are not every unit exactly once ([] when they are): the check a
    sharded run makes of the deal it is one part of."""
    held = collections.Counter(u for part in deal(units, timings, shards, together, quiet=True) for u in part)
    lines = [f"{unit_label(u)} is in no shard" for u in units if not held[u]]
    lines += [f"{unit_label(u)} is in {n} shards" for u, n in held.items() if n > 1]
    return lines


def part_gaps(outcomes: list, whole_run: bool) -> list[str]:
    """Why the workers' counts of loaded tests do not fit together ([] when they do). Every worker that
    loaded a module must have found the same number of tests in it, and in a run of every module
    (WHOLE_RUN: no shard) the tests the workers took of it must add up to that number."""
    found: dict[str, list] = {}
    if any(o["status"] != "done" for o in outcomes):
        whole_run = False  # a worker that did not finish reported no counts: the sum is not known
    for o in outcomes:
        if o["status"] == "done":
            for module, (total, mine) in o["loaded"].items():
                found.setdefault(module, []).append((total, mine))
    lines = []
    for module, rows in sorted(found.items()):
        totals = sorted({total for total, _ in rows})
        took = sum(mine for _, mine in rows)
        if len(totals) > 1:
            lines.append(f"{module}: its workers loaded different numbers of tests ({', '.join(map(str, totals))})")
        elif whole_run and took != totals[0]:
            lines.append(f"{module}: discovery loads {totals[0]} tests, the workers ran parts of {took}")
    return lines


def worker_problems(name: str, outcomes: list, whole_run: bool) -> tuple:
    """The runner's own reasons to fail suite NAME, from its workers' outcomes: workers that crashed or
    timed out, loaded tests that never started, parts that do not add up (printed here), and measured
    workers that left no coverage data."""
    problems = []
    for status in ("crashed", "timeout"):
        n = sum(o["status"] == status for o in outcomes)
        if n:
            problems.append(f"{n} worker{'s' if n > 1 else ''} {'timed out' if status == 'timeout' else status}")
    n = sum(len(o["not_run"]) for o in outcomes)
    if n:
        problems.append(f"{n} loaded tests did not run")
    for line in part_gaps(outcomes, whole_run):
        print(f"ci-unittest: {name}: {line}")
        problems.append("the parts of a module do not add up")
    n = sum(not o["coverage"] for o in outcomes)
    if n:
        problems.append(f"{n} worker{'s' if n > 1 else ''} left no coverage data")
    return tuple(dict.fromkeys(problems))


def slot_tasks_for(slots: list, work: str, measured: str | None) -> list[list[dict]]:
    """Each slot's tasks: one worker process per suite the slot holds modules of, with its files in WORK."""
    slot_tasks = []
    for i, slot in enumerate(slots):
        tasks = []
        for n, name in enumerate(SUITES):
            mine = [u for u in slot if u[0] == name]
            if mine:
                base = os.path.join(work, f"w{i + 1}-{n}")
                parts: dict = {}
                for u in mine:
                    if len(u) == 4:
                        parts.setdefault(u[1], [u[3], []])[1].append(u[2])
                tasks.append(
                    {
                        "name": name,
                        "start": SUITES[name][0],
                        "cwd": SUITES[name][1],
                        "modules": list(dict.fromkeys(u[1] for u in mine)),
                        "parts": parts,
                        "spec": base + ".spec.json",
                        "log": base + ".log",
                        "progress": base + ".progress",
                        "result": base + ".result.json",
                        "events": base + ".events",
                        "coverage": measured,
                        "tmp": base + ".tmp",
                    }
                )
        slot_tasks.append(tasks)
    return slot_tasks


def run_parallel(
    full: bool,
    leg: str,
    jobs: int,
    shard: tuple[int, int] | None = None,
    timeout: float = MODULE_TIMEOUT,
    timings_path: str = TIMINGS,
    write_to: str | None = None,
    list_only: bool = False,
) -> int:
    """Deal the modules to worker slots, run the slots side by side and add up what they report."""
    failed = []
    for name, (start, _) in SUITES.items():
        if not os.path.isdir(start):
            if name in REQUIRED:
                print(f"ci-unittest: {name}: the folder is missing")
                failed.append(name)
            else:
                print(f"ci-unittest: {name}: not present, nothing to run")
    modules = all_units()
    table = timings_table(full)
    timings = load_timings(timings_path, table)
    together = (database_units(modules),) if os.environ.get(DATABASE_ENV) else ()
    units = split_units(modules, timings, *together)
    slots = plan(units, timings, jobs, shard, together)
    # A suite that is there must have test modules, in every shard's run too: "another shard has them" is
    # only true when there are any. And the shards must hold every unit exactly once between them.
    empty = [
        name for name, (start, _) in SUITES.items() if os.path.isdir(start) and not any(m[0] == name for m in modules)
    ]
    for name in empty:
        print(f"ci-unittest: {name}: no test module (test*.py) found in the suite")
    uncovered = shard_gaps(units, timings, shard[1], together) if shard else []
    for line in uncovered:
        print(f"ci-unittest: {leg} leg: {line}")
    if uncovered:
        failed.append("the shards")
    part = f", shard {shard[0]}/{shard[1]}" if shard else ""
    count = len({u[:2] for slot in slots for u in slot})
    print(
        f"ci-unittest: {leg} leg{part}: {count} of {len(modules)} modules in {len(slots)} workers "
        f"(recorded: {sum(expected_seconds(s, timings) for s in slots):.0f}s in all, "
        f"{max(expected_seconds(s, timings) for s in slots):.0f}s in the longest worker)",
        flush=True,
    )
    if list_only:
        for i, slot in enumerate(slots):
            print(
                f"worker {i + 1}/{len(slots)} ({expected_seconds(slot, timings):.0f}s): "
                + " ".join(unit_label(u) for u in slot)
            )
        return 1 if failed or empty else 0

    measured = coverage_base()
    work = tempfile.mkdtemp(prefix="ciu-")
    began = time.monotonic()
    try:
        slot_tasks = slot_tasks_for(slots, work, measured)
        with _stop_on_signals(), concurrent.futures.ThreadPoolExecutor(max_workers=len(slots)) as pool:
            futures = [pool.submit(run_slot, i, tasks, timeout, len(slots)) for i, tasks in enumerate(slot_tasks)]
            try:
                done = [f.result() for f in futures]
            except BaseException:  # Ctrl-C or a signal: no worker may outlive the run
                for f in futures:
                    f.cancel()
                for proc in list(_LIVE):
                    _kill(proc)
                raise
    finally:
        shutil.rmtree(work, ignore_errors=True)

    seconds = {}
    for name in SUITES:
        if not os.path.isdir(SUITES[name][0]):
            continue
        outcomes = [o for tasks, outs in zip(slot_tasks, done) for t, o in zip(tasks, outs) if t["name"] == name]
        for o in outcomes:
            for module, took in o["seconds"].items():  # a module cut into parts: the sum of its parts
                seconds[f"{name}/{module}"] = seconds.get(f"{name}/{module}", 0.0) + took
        problems = worker_problems(name, outcomes, shard is None)
        code = verdict(
            name,
            full,
            leg,
            sum(o["ran"] for o in outcomes),
            sum(len(o["failures"]) for o in outcomes),
            sum(len(o["errors"]) for o in outcomes),
            sum(o["unexpected_successes"] for o in outcomes),
            [tuple(s) for o in outcomes for s in o["skipped"]],
            sum(o["fixture_leaks"] for o in outcomes),
            problems,
            expected=bool(outcomes) or shard is None or name in empty,
        )
        if code:
            failed.append(name)
    if write_to:
        if all(o["status"] == "done" for outs in done for o in outs):
            write_timings(write_to, table, seconds)
            print(f"ci-unittest: {leg} leg: wrote {len(seconds)} timings to {write_to} (table {table!r})")
        else:  # a killed worker's seconds are not what its modules take
            print(f"ci-unittest: {leg} leg: no timings written (a worker did not finish)")
    slowest = sorted(seconds.items(), key=lambda kv: -kv[1])[:5]
    print(
        f"ci-unittest: {leg} leg: {time.monotonic() - began:.1f}s; slowest: "
        + ", ".join(f"{k} {v:.1f}s" for k, v in slowest),
        flush=True,
    )
    print(f"ci-unittest: {leg} leg: " + (f"FAIL ({', '.join(failed)})" if failed else "PASS"))
    return 1 if failed else 0


def run_serial(leg: str) -> int:
    """--jobs 1: each suite whole, in one child process of its own, as its owner runs it."""
    failed = []
    for name, (start, _) in SUITES.items():
        if not os.path.isdir(start):
            if name in REQUIRED:
                print(f"ci-unittest: {name}: the folder is missing")
                failed.append(name)
            else:
                print(f"ci-unittest: {name}: not present, nothing to run")
            continue
        sys.stdout.flush()
        child = subprocess.Popen([sys.executable, "-B", os.path.abspath(__file__), "--suite", name])
        code = child.wait()
        measured = coverage_base()
        if code == 0 and measured is not None and not coverage_data_left(measured, child.pid):
            print(
                f"ci-unittest: {name}: NO COVERAGE DATA: the suite's process finished but left no data file "
                f"beside {measured}"
            )
            code = 1
        if code != 0:
            failed.append(name)
    print(f"ci-unittest: {leg} leg: " + (f"FAIL ({', '.join(failed)})" if failed else "PASS"))
    return 1 if failed else 0


def cpu_count() -> int:
    try:
        return len(os.sched_getaffinity(0)) or 1  # the CPUs this process may use (Linux)
    except AttributeError:
        return os.cpu_count() or 1


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _seconds(text: str) -> float:
    value = float(text)
    if not value > 0:
        raise argparse.ArgumentTypeError("must be more than 0")
    return value


def _shard(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d+)/(\d+)", text)
    if not m or not 1 <= int(m.group(1)) <= int(m.group(2)):
        raise argparse.ArgumentTypeError("write I/N with 1 <= I <= N, for example 2/3")
    return int(m.group(1)), int(m.group(2))


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ci-unittest.py",
        usage="[REQUIRE_UPSTREAM=1] [REQUIRE_TELEMETRY=1] [REQUIRE_HISTORY=1] [REQUIRE_DATABASE=1] "
        "python -B scripts/ci-unittest.py [--jobs N] [--shard I/N] [--module-timeout SECONDS] "
        "[--timings FILE] [--write-timings FILE] [--list]",
        description="Run the unit tests and fail on any skip the leg does not allow.",
    )
    parser.add_argument(
        "--jobs",
        "-j",
        type=_positive,
        default=None,
        metavar="N",
        help="worker slots (default: the CPU count); 1 runs each suite whole in one process",
    )
    parser.add_argument("--shard", type=_shard, default=None, metavar="I/N", help="run only part I of N of the modules")
    parser.add_argument(
        "--module-timeout",
        type=_seconds,
        default=MODULE_TIMEOUT,
        metavar="SECONDS",
        help="kill a worker whose current module has run this long (default %(default)g)",
    )
    parser.add_argument("--timings", default=TIMINGS, metavar="FILE", help="the recorded seconds per module")
    parser.add_argument(
        "--write-timings", default=None, metavar="FILE", help="write this run's seconds per module into FILE"
    )
    parser.add_argument("--list", action="store_true", help="print the deal and exit")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--suite", choices=sorted(SUITES), help=argparse.SUPPRESS)  # a --jobs 1 child
    group.add_argument("--worker", metavar="SPEC", help=argparse.SUPPRESS)  # a parallel run's child
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    full = os.environ.get("REQUIRE_UPSTREAM") == "1"
    leg = "full" if full else "stdlib"
    if args.suite:
        return run_suite(args.suite, full, leg)
    if args.worker:
        return run_worker(args.worker)

    problems = preflight(full)
    for p in problems:
        print(f"ci-unittest: {leg} leg: {p}", file=sys.stderr)
    if problems:
        return 1

    jobs = args.jobs or cpu_count()
    if jobs == 1 and not (args.shard or args.write_timings or args.list):
        return run_serial(leg)
    return run_parallel(full, leg, jobs, args.shard, args.module_timeout, args.timings, args.write_timings, args.list)


if __name__ == "__main__":
    sys.exit(main())
