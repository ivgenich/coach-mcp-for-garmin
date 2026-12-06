"""Tests for the parallel run of scripts/ci-unittest.py: the deal of modules to worker slots and shards,
and what a worker that fails, crashes or hangs does to the run.

Standard library only; no network. The run tests write small throwaway test modules into a temporary
folder and run them through real worker processes.
"""

import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def load():
    spec = importlib.util.spec_from_file_location(
        "ci_unittest_parallel_under_test", os.path.join(ROOT, "scripts", "ci-unittest.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cu = load()


def units(n, suite="ext"):
    return [(suite, f"test_m{i:03d}") for i in range(n)]


def loads(slots, timings):
    return [sum(timings[cu.unit_key(u)] for u in slot) for slot in slots]


def printed(fn, *args, github=False, **kwargs):
    """fn(*args, **kwargs) and the lines it printed, run with GITHUB_ACTIONS=true or with it unset."""
    out = io.StringIO()
    with mock.patch.dict(os.environ), redirect_stdout(out):
        os.environ.pop("GITHUB_ACTIONS", None)
        if github:
            os.environ["GITHUB_ACTIONS"] = "true"
        result = fn(*args, **kwargs)
    return result, out.getvalue().splitlines()


class Deal(unittest.TestCase):
    def setUp(self):
        self.units = units(40) + units(5, "scripts/tests")
        # Uneven on purpose: a few long modules and many short ones.
        self.timings = {
            cu.unit_key(u): float((i * 37) % 11 + (60 if i % 13 == 0 else 1)) for i, u in enumerate(self.units)
        }

    def test_every_unit_lands_in_exactly_one_slot(self):
        for bins in (1, 2, 3, 4, 7, 10, 45, 60):
            with self.subTest(bins=bins):
                slots = cu.deal(self.units, self.timings, bins)
                self.assertEqual(len(slots), bins)
                self.assertEqual(sorted(u for slot in slots for u in slot), sorted(self.units))

    def test_the_same_input_gives_the_same_deal(self):
        first = cu.deal(self.units, self.timings, 4)
        again = cu.deal(list(self.units), dict(reversed(list(self.timings.items()))), 4)
        self.assertEqual(first, again)

    def test_a_slot_keeps_its_units_in_run_order(self):
        order = {u: i for i, u in enumerate(self.units)}
        for slot in cu.deal(self.units, self.timings, 4):
            self.assertEqual(slot, sorted(slot, key=order.__getitem__))

    def test_the_slots_are_balanced_by_the_recorded_seconds(self):
        slots = cu.deal(self.units, self.timings, 4)
        got = loads(slots, self.timings)
        # Longest-first onto the least loaded slot: no slot is more than one module above the lightest.
        self.assertLessEqual(max(got) - min(got), max(self.timings.values()))
        # And far better than a deal by count alone would be on these numbers.
        self.assertLess(max(got), 1.15 * sum(got) / 4)

    def test_a_module_the_file_does_not_know_counts_as_the_median_one_and_is_named(self):
        a, b, c, new = (("ext", "test_" + n) for n in ("a", "b", "c", "new"))
        timings = {"ext/test_a": 10.0, "ext/test_b": 6.0, "ext/test_c": 1.0}
        # test_new weighs 6 (the median): it joins test_b, and test_c then fits beside test_a. Weighed
        # as nothing it would have joined test_b and test_c.
        slots, lines = printed(cu.deal, [a, b, c, new], timings, 2)
        self.assertEqual(slots, [[a, c], [b, new]])
        note = (
            "ext/test_new has no recorded seconds for this leg: the deal weighs it as the median module "
            "(6.0s). Add its row to scripts/ci-unittest-timings.json from the CI job's log "
            '(group "Seconds per module on this runner")'
        )
        self.assertEqual(lines, ["ci-unittest: NOTE: " + note])
        # On GitHub Actions the same text is also a warning annotation on the run.
        self.assertEqual(
            printed(cu.deal, [a, b, c, new], timings, 2, github=True)[1],
            ["ci-unittest: NOTE: " + note, "::warning title=ci-unittest timings::" + note],
        )

    def test_a_deal_of_known_modules_or_a_quiet_one_names_nothing(self):
        self.assertEqual(printed(cu.deal, self.units, self.timings, 4, github=True)[1], [])
        self.assertEqual(printed(cu.deal, self.units, {}, 4, quiet=True, github=True)[1], [])

    def test_no_timings_at_all_deals_by_count_and_names_the_first_modules(self):
        slots, lines = printed(cu.deal, self.units, {}, 4)
        self.assertEqual(sorted(map(len, slots)), [11, 11, 11, 12])
        self.assertEqual(len(lines), cu.UNTIMED_SHOWN + 1)
        self.assertIn(
            "ext/test_m000 has no recorded seconds for this leg: the deal weighs it as the median "
            f"module ({cu.DEFAULT_SECONDS:.1f}s)",
            lines[0],
        )
        self.assertEqual(
            lines[-1],
            f"ci-unittest: NOTE: and {45 - cu.UNTIMED_SHOWN} more modules have no recorded seconds for this leg",
        )
        # GitHub shows at most 10 warning annotations of a step and drops the rest: the line for the rest
        # must be one of the 10, whether 10 modules or more have no seconds.
        for count in (10, 11, 45):
            with self.subTest(untimed=count):
                lines = printed(cu.deal, self.units, {cu.unit_key(u): 2.0 for u in self.units[count:]}, 4, github=True)[
                    1
                ]
                warnings = [line for line in lines if line.startswith("::warning ")]
                self.assertLessEqual(len(warnings), 10)
                self.assertIn(
                    f"::warning title=ci-unittest timings::and {count - cu.UNTIMED_SHOWN} more modules", warnings[-1]
                )

    def test_units_that_must_stay_together_share_a_slot(self):
        group = [self.units[3], self.units[17], self.units[40], ("ext", "test_not_here")]
        for bins in (2, 4, 10):
            slots = cu.deal(self.units, self.timings, bins, (group,))
            home = [slot for slot in slots if self.units[3] in slot]
            self.assertEqual(len(home), 1)
            self.assertLessEqual(set(group[:3]), set(home[0]))
            self.assertEqual(sorted(u for slot in slots for u in slot), sorted(self.units))

    def test_a_unit_listed_twice_or_no_bins_is_an_error(self):
        with self.assertRaises(ValueError):
            cu.deal(self.units + self.units[:1], self.timings, 2)
        with self.assertRaises(ValueError):
            cu.deal(self.units, self.timings, 0)


class Shards(unittest.TestCase):
    def test_the_shards_together_are_every_module_exactly_once(self):
        all_units = units(31) + units(4, "scripts/tests")
        timings = {cu.unit_key(u): 1.0 + i % 7 for i, u in enumerate(all_units)}
        for n in (1, 2, 3, 5):
            for jobs in (1, 4):
                with self.subTest(shards=n, jobs=jobs):
                    seen = [
                        u for i in range(1, n + 1) for slot in cu.plan(all_units, timings, jobs, (i, n)) for u in slot
                    ]
                    self.assertEqual(sorted(seen), sorted(all_units))

    def test_a_shard_is_the_same_every_time_and_uses_at_most_jobs_slots(self):
        all_units = units(31)
        timings = {cu.unit_key(u): 1.0 + i % 7 for i, u in enumerate(all_units)}
        first = cu.plan(all_units, timings, 4, (2, 3))
        self.assertEqual(first, cu.plan(all_units, timings, 4, (2, 3)))
        self.assertEqual(len(first), 4)
        self.assertTrue(all(first))

    def test_more_jobs_than_modules_leaves_no_empty_slot(self):
        self.assertEqual(printed(cu.plan, units(3), {}, 8)[0], [[u] for u in units(3)])
        self.assertEqual(printed(cu.plan, [], {}, 8), ([[]], []))

    def test_a_shard_names_each_module_with_no_recorded_seconds_once(self):
        all_units = units(6)
        timings = {cu.unit_key(u): 2.0 for u in all_units[:4]}
        for i in (1, 2):
            _, lines = printed(cu.plan, all_units, timings, 4, (i, 2))
            self.assertEqual([line.split(": ")[2].split()[0] for line in lines], ["ext/test_m004", "ext/test_m005"])
        self.assertEqual(printed(cu.shard_gaps, all_units, timings, 2), ([], []))

    def test_the_real_modules_each_land_once_with_the_checked_in_timings(self):
        real = cu.all_units()
        self.assertGreater(len(real), 100)
        self.assertIn(("scripts/tests", "test_ci_unittest_parallel"), real)
        for leg in ("stdlib", "full", "database"):
            timings = cu.load_timings(cu.TIMINGS, leg)
            for jobs in (1, 4, 10):
                slots = printed(cu.plan, real, timings, jobs)[0]
                self.assertEqual(sorted(u for slot in slots for u in slot), sorted(real))
            seen = [u for i in (1, 2, 3) for slot in printed(cu.plan, real, timings, 4, (i, 3))[0] for u in slot]
            self.assertEqual(sorted(seen), sorted(real))

    def test_a_long_module_is_cut_into_parts_and_each_part_lands_once(self):
        real = cu.all_units()
        for leg in ("stdlib", "full", "database"):
            timings = cu.load_timings(cu.TIMINGS, leg)
            cut = cu.split_units(real, timings)
            self.assertGreater(len(cut), len(real), leg)  # the timings name modules over SPLIT_SECONDS
            for jobs, shard in ((4, None), (10, None), (4, (1, 2)), (4, (2, 2))):
                with self.subTest(leg=leg, jobs=jobs, shard=shard):
                    slots = printed(cu.plan, cut, timings, jobs, shard)[0]
                    self.assertEqual(len([u for slot in slots for u in slot]), len({u for slot in slots for u in slot}))
            seen = sorted(u for i in (1, 2) for slot in printed(cu.plan, cut, timings, 4, (i, 2))[0] for u in slot)
            self.assertEqual(seen, sorted(cut))
            # The parts of a module are all its parts: 0..of-1, each once.
            parts = {}
            for u in cut:
                if len(u) == 4:
                    parts.setdefault(u[:2], []).append(u[2:])
            for module, got in parts.items():
                of = got[0][1]
                self.assertEqual(got, [(i, of) for i in range(of)], module)
            self.assertEqual(sorted({u[:2] for u in cut}), sorted(real))

    def test_how_many_parts(self):
        units_ = [("ext", "test_" + n) for n in ("short", "edge", "over", "long", "huge", "new", "db")]
        timings = {
            "ext/test_short": 3.0,
            "ext/test_edge": cu.SPLIT_SECONDS,
            "ext/test_over": cu.SPLIT_SECONDS + 1,
            "ext/test_long": 3.5 * cu.SPLIT_SECONDS,
            "ext/test_huge": 1000 * cu.SPLIT_SECONDS,
            "ext/test_db": 5 * cu.SPLIT_SECONDS,
        }
        cut = cu.split_units(units_, timings, [("ext", "test_db")])
        count = {u[1]: (u[3] if len(u) == 4 else 1) for u in cut}
        self.assertEqual(
            count,
            {
                "test_short": 1,
                "test_edge": 1,
                "test_over": 2,
                "test_long": 4,
                "test_huge": cu.MAX_PARTS,
                "test_new": 1,
                "test_db": 1,
            },
        )
        self.assertEqual(cu.unit_key(("ext", "test_over", 1, 2)), "ext/test_over")
        self.assertEqual(cu.unit_label(("ext", "test_over", 1, 2)), "ext/test_over[2/2]")
        # A part weighs its share of the module: two parts of a 31-second module fit beside each other.
        self.assertAlmostEqual(
            cu.expected_seconds([u for u in cut if u[1] == "test_over"], timings), cu.SPLIT_SECONDS + 1
        )

    def test_database_modules_are_found_by_what_they_read(self):
        found = cu.database_units(cu.all_units())
        self.assertIn(("ext", "test_jobqueue"), found)
        self.assertNotIn(("ext", "test_version"), found)


class Timings(unittest.TestCase):
    def test_the_checked_in_file_has_a_table_of_seconds_for_each_leg(self):
        with open(cu.TIMINGS, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(set(data), {"database", "full", "stdlib"})
        self.assertEqual(set(data), set(cu.TIMINGS_SOURCES))
        for leg, table in data.items():
            self.assertGreater(len(table), 100, leg)
            for key, seconds in table.items():
                self.assertRegex(key, r"^(ext|scripts/tests)/test\w+$")
                self.assertIsInstance(seconds, (int, float))
                self.assertGreater(seconds, 0)
            self.assertEqual(cu.load_timings(cu.TIMINGS, leg), table)

    def test_each_table_has_a_row_for_every_test_module_and_no_other(self):
        # A module with no row runs, weighed as the median one, and the split goes off unnoticed (twelve
        # modules had no row before 1.2.4). Each line names the module and where its row comes from.
        gaps = cu.timings_gaps(cu.TIMINGS)
        if gaps:
            self.fail(
                "scripts/ci-unittest-timings.json does not fit the test modules discovery finds:\n" + "\n".join(gaps)
            )

    def test_a_missing_or_stale_row_is_named_with_where_its_seconds_come_from(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "t.json")
        units_ = [("ext", "test_a"), ("scripts/tests", "test_new")]
        rows = {"ext/test_a": 1.0, "scripts/tests/test_new": 2.0}
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"stdlib": rows, "full": {"ext/test_a": 1.0, "ext/test_gone": 3.0}, "fulll": rows}, f)
        source = (
            'from the log of the "{}" job of a CI run, group "Seconds per module on this runner '
            '(the {} table of scripts/ci-unittest-timings.json)"'
        )
        self.assertEqual(
            cu.timings_gaps(path, units_),
            [
                "'fulll' is no table the runner reads (stdlib, full, database): delete it",
                'the full table has no row for scripts/tests/test_new: add "scripts/tests/test_new": <seconds> '
                + source.format("tests (full)", "full"),
                "the full table has a row for ext/test_gone, which is no test module now: delete the row",
                "the database table is missing: copy it whole " + source.format("tests (postgres)", "database"),
            ],
        )
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"stdlib": rows, "full": rows, "database": rows}, f)
        self.assertEqual(cu.timings_gaps(path, units_), [])
        for text in ("not json", "[1, 2]"):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            (line,) = cu.timings_gaps(path, units_)
            self.assertRegex(line, r"^(cannot read the timings file: |the timings file is not a JSON object)")

    def test_each_table_comes_from_a_ci_job_that_prints_it_also_when_a_test_failed(self):
        # The lines above send the reader to these jobs and groups. A failed test stops the step, so the
        # step keeps the run's exit status, prints the group and only then fails.
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            workflow = f.read()
        for table, job in cu.TIMINGS_SOURCES.items():
            with self.subTest(table=table):
                start = workflow.index(f"\n    name: {job}\n")
                end = workflow.find("\n  tests-", start + 1)
                step = workflow[start : end if end != -1 else len(workflow)]
                step = step[step.index("scripts/ci-unittest.py") :]
                self.assertIn('--write-timings "$RUNNER_TEMP/timings.json" || code=$?\n', step)
                self.assertIn(
                    f'echo "::group::Seconds per module on this runner (the {table} table of '
                    'scripts/ci-unittest-timings.json)"\n',
                    step,
                )
                self.assertIn(
                    'cat "$RUNNER_TEMP/timings.json" || true\n          echo "::endgroup::"\n          exit "$code"\n',
                    step,
                )

    def test_a_missing_or_broken_file_is_no_timings(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "t.json")
        self.assertEqual(cu.load_timings(path, "stdlib"), {})
        for text in ("not json", "[1, 2]", '{"stdlib": {"ext/test_a": "fast", "ext/test_b": 2}}'):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.assertEqual(cu.load_timings(path, "stdlib"), {"ext/test_b": 2.0} if "fast" in text else {})

    def test_the_database_table_lies_over_the_full_one(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "t.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "full": {"ext/test_a": 1.0, "ext/test_pg": 0.1},
                    "database": {"ext/test_pg": 40.0},
                    "stdlib": {"ext/test_a": 2.0},
                },
                f,
            )
        self.assertEqual(cu.load_timings(path, "database"), {"ext/test_a": 1.0, "ext/test_pg": 40.0})
        self.assertEqual(cu.load_timings(path, "full"), {"ext/test_a": 1.0, "ext/test_pg": 0.1})
        with mock.patch.dict(os.environ, {cu.DATABASE_ENV: "postgresql://x"}):
            self.assertEqual((cu.timings_table(True), cu.timings_table(False)), ("database", "stdlib"))
        with mock.patch.dict(os.environ):
            os.environ.pop(cu.DATABASE_ENV, None)
            self.assertEqual(cu.timings_table(True), "full")

    def test_writing_keeps_the_other_leg_and_rounds(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "t.json")
        cu.write_timings(path, "full", {"ext/test_a": 12.345})
        cu.write_timings(path, "stdlib", {"ext/test_b": 0.004, "ext/test_a": 1.26})
        cu.write_timings(path, "stdlib", {"ext/test_c": 3.0})
        with open(path, encoding="utf-8") as f:
            self.assertEqual(
                json.load(f),
                {"full": {"ext/test_a": 12.3}, "stdlib": {"ext/test_a": 1.3, "ext/test_b": 0.1, "ext/test_c": 3.0}},
            )


class Modules(unittest.TestCase):
    def test_the_modules_are_the_files_discovery_loads(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        for path in (
            "test_b.py",
            "test_a.py",
            "helper.py",
            "test-bad-name.py",
            "test_notes.txt",
            "pkg/__init__.py",
            "pkg/test_c.py",
            "pkg/test_a.py",
            "plain/test_d.py",
        ):
            os.makedirs(os.path.dirname(os.path.join(tmp, path)), exist_ok=True)
            with open(os.path.join(tmp, path), "w", encoding="utf-8") as f:
                f.write("")
        self.assertEqual(cu.test_modules(tmp), ["test_a", "test_b", "test_c"])


class CommandLine(unittest.TestCase):
    def test_the_options(self):
        args = cu.parse_args(["--jobs", "3", "--shard", "2/5", "--module-timeout", "7.5"])
        self.assertEqual((args.jobs, args.shard, args.module_timeout), (3, (2, 5), 7.5))
        self.assertIsNone(cu.parse_args([]).jobs)
        self.assertEqual(cu.parse_args([]).module_timeout, cu.MODULE_TIMEOUT)

    def test_a_bad_value_is_a_usage_error(self):
        for argv in (
            ["--jobs", "0"],
            ["--shard", "0/3"],
            ["--shard", "4/3"],
            ["--shard", "x"],
            ["--module-timeout", "0"],
            ["--suite", "nope"],
            ["extra"],
        ):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                cu.parse_args(argv)
            self.assertEqual(raised.exception.code, 2)

    def test_jobs_1_runs_each_suite_whole_and_more_jobs_run_workers(self):
        with (
            mock.patch.object(cu, "preflight", return_value=[]),
            mock.patch.object(cu, "run_serial", return_value=0) as serial,
            mock.patch.object(cu, "run_parallel", return_value=0) as parallel,
            mock.patch.object(cu, "cpu_count", return_value=6),
        ):
            cu.main(["--jobs", "1"])
            self.assertEqual((serial.call_count, parallel.call_count), (1, 0))
            cu.main([])
            self.assertEqual((serial.call_count, parallel.call_count), (1, 1))
            self.assertEqual(parallel.call_args.args[2], 6)
            cu.main(["--jobs", "1", "--shard", "1/2"])  # a shard is dealt, so it runs through a worker
            self.assertEqual((serial.call_count, parallel.call_count), (1, 2))


OK = """
import os
import tempfile
import unittest


class Ok(unittest.TestCase):
    def test_one(self):
        pass

    def test_the_worker_has_a_temporary_folder_of_its_own(self):
        tmp = tempfile.gettempdir()
        self.assertTrue(tmp.endswith(".tmp") and "ciu-" in tmp, tmp)
        self.assertEqual(os.environ["TMPDIR"], tmp)
        with open(os.path.join(tmp, "left-behind"), "w") as f:  # the runner removes the folder
            f.write(tmp)
"""
ALSO_OK = "import unittest\n\n\nclass Also(unittest.TestCase):\n    def test_two(self):\n        pass\n"
FAILS = (
    "import unittest\n\n\nclass Bad(unittest.TestCase):\n    def test_bad(self):\n"
    "        print('printed before failing')\n        self.assertEqual('left', 'right')\n"
)
CRASHES = (
    "import os\nimport unittest\n\n\nclass Crash(unittest.TestCase):\n    def test_crash(self):\n        os._exit(7)\n"
)
HANGS = (
    "import time\nimport unittest\n\n\nclass Hang(unittest.TestCase):\n    def test_hang(self):\n"
    "        time.sleep(120)\n"
)
SKIPS = (
    "import unittest\n\n\nclass Skip(unittest.TestCase):\n"
    "    @unittest.skip('needs hypothesis')\n    def test_allowed(self):\n        pass\n\n"
    "    @unittest.skip('not in the mood')\n    def test_not_allowed(self):\n        pass\n"
)
ALLOWED_SKIP = (
    "import unittest\n\n\nclass Skip(unittest.TestCase):\n"
    "    @unittest.skip('needs hypothesis')\n    def test_allowed(self):\n        pass\n"
)
BROKEN_IMPORT = "import a_module_that_does_not_exist_anywhere\n"
# A failure, an error and a class fixture's error, and then the process dies (or hangs) in a later test.
FAILS_THEN = (
    "import os\nimport time\nimport unittest\n\n\n"
    "class A(unittest.TestCase):\n    def test_1_bad(self):\n        self.assertEqual(1, 2, 'one is not two')\n\n"
    "    def test_2_raises(self):\n        raise KeyError('lost')\n\n\n"
    "class B(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n        raise RuntimeError('fixture')\n\n"
    "    def test_3(self):\n        pass\n\n\n"
    "class C(unittest.TestCase):\n    def test_4_ends(self):\n        %s\n"
)
# test_1 stops the run (as an interrupt does): test_2 is loaded and never starts.
STOPS = (
    "import unittest\n\n\nclass Stop(unittest.TestCase):\n"
    "    def test_1(self):\n        self._outcome.result.stop()\n\n    def test_2(self):\n        pass\n"
)
# One skip for the whole class, raised by its fixture: unittest starts none of its tests.
CLASS_SKIP = (
    "import unittest\n\n\nclass Skipped(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n"
    "        raise unittest.SkipTest('needs hypothesis')\n\n    def test_1(self):\n        pass\n\n"
    "    def test_2(self):\n        pass\n"
)
LEAKS = """
import threading
import unittest


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        threading.Thread(target=threading.Event().wait, name="fixture-leak", daemon=True).start()

    def test_one(self):
        pass
"""


class Run(unittest.TestCase):
    """run_parallel over a throwaway suite: the counts add up across workers, and one bad worker fails
    the run without hiding the others."""

    def run_parallel(self, modules, jobs=2, timeout=60.0, timings=None, helpers=None, start="", **kwargs):
        """helpers: {file name: source} put in the working directory; start: the suite's folder under it."""
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        os.makedirs(os.path.join(tmp, start), exist_ok=True)
        for name, source in modules.items():
            with open(os.path.join(tmp, start, f"test_cup_{name}.py"), "w", encoding="utf-8") as f:
                f.write(source)
        for name, source in (helpers or {}).items():
            with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                f.write(source)
        if timings is not None:
            with open(os.path.join(tmp, "timings.json"), "w", encoding="utf-8") as f:
                json.dump({"stdlib": timings}, f)
        out = io.StringIO()
        suite = (os.path.join(tmp, start) if start else tmp, tmp)
        with (
            mock.patch.object(cu, "SUITES", {"tmp": suite}),
            mock.patch.object(cu, "REQUIRED", {"tmp"}),
            redirect_stdout(out),
            redirect_stderr(io.StringIO()),
        ):
            code = cu.run_parallel(
                False, "stdlib", jobs, timeout=timeout, timings_path=os.path.join(tmp, "timings.json"), **kwargs
            )
        return code, out.getvalue()

    def test_a_long_module_runs_in_parts_in_two_workers_and_every_test_runs_once(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        source = (
            "import os\nimport unittest\n\n\nclass Five(unittest.TestCase):\n"
            "    @classmethod\n    def setUpClass(cls):\n        cls.ready = True\n\n"
            + "".join(
                f"    def test_{n}(self):\n        self.assertTrue(self.ready)\n"
                f"        open(os.path.join({tmp!r}, '{n}-' + str(os.getpid())), 'w').close()\n\n"
                for n in "abcde"
            )
        )
        path = os.path.join(tmp, "written.json")
        code, out = self.run_parallel(
            {"long": source}, timings={"tmp/test_cup_long": 1.5 * cu.SPLIT_SECONDS}, write_to=path
        )
        self.assertEqual(code, 0, out)
        self.assertIn("1 of 1 modules in 2 workers", out)
        self.assertIn("worker 1/2: 1 modules, ran 3 in", out)  # tests a, c, e
        self.assertIn("worker 2/2: 1 modules, ran 2 in", out)  # tests b, d
        self.assertIn(": ran 5, failures 0, errors 0, skipped 0 (allowed 0, unexpected 0): PASS", out)
        ran = sorted(name for name in os.listdir(tmp) if "-" in name)
        self.assertEqual([name[0] for name in ran], list("abcde"))  # each test once
        self.assertEqual(len({name[2:] for name in ran}), 2)  # in two processes
        self.assertEqual(
            {name[2:] for name in ran if name[0] in "ace"}.isdisjoint({name[2:] for name in ran if name[0] in "bd"}),
            True,
        )
        with open(path, encoding="utf-8") as f:  # one number for the module: the sum of its parts
            self.assertEqual(list(json.load(f)["stdlib"]), ["tmp/test_cup_long"])

    def test_a_worker_imports_from_the_working_directory_as_python_m_has_it(self):
        # The ext suite's layout: the tests in tests/, the modules they test in the working directory.
        uses = (
            "import unittest\n\nimport cup_helper\n\n\nclass Uses(unittest.TestCase):\n"
            "    def test_it(self):\n        self.assertEqual(cup_helper.VALUE, 7)\n"
        )
        code, out = self.run_parallel({"a": uses, "b": OK}, helpers={"cup_helper.py": "VALUE = 7\n"}, start="tests")
        self.assertEqual(code, 0, out)
        self.assertIn(": ran 3, failures 0, errors 0", out)  # OK has two tests

    def test_clean_modules_pass_and_their_counts_add_up(self):
        code, out = self.run_parallel({"a": OK, "b": ALSO_OK, "c": ALLOWED_SKIP})
        self.assertEqual(code, 0, out)
        self.assertIn("3 of 3 modules in 2 workers", out)
        self.assertIn("stdlib leg, tmp, python", out)
        self.assertIn(": ran 4, failures 0, errors 0, skipped 1 (allowed 1, unexpected 0): PASS", out)
        self.assertIn("ci-unittest: tmp: allowed skip x1: needs hypothesis", out)
        self.assertTrue(out.rstrip().endswith("ci-unittest: stdlib leg: PASS"), out)
        self.assertNotIn("output:", out)  # a clean worker's output is not printed

    def test_one_worker_gives_the_same_counts(self):
        code, out = self.run_parallel({"a": OK, "b": ALSO_OK, "c": ALLOWED_SKIP}, jobs=1)
        self.assertEqual(code, 0, out)
        self.assertIn("3 of 3 modules in 1 workers", out)
        self.assertIn(": ran 4, failures 0, errors 0, skipped 1 (allowed 1, unexpected 0): PASS", out)

    def test_a_failing_test_fails_the_run_and_its_workers_output_is_printed(self):
        code, out = self.run_parallel({"a": OK, "b": FAILS})
        self.assertEqual(code, 1, out)
        self.assertIn(": ran 3, failures 1, errors 0, skipped 0 (allowed 0, unexpected 0): FAIL (tests failed)", out)
        self.assertIn("FAIL: test_bad (test_cup_b.Bad", out)
        self.assertIn("AssertionError: 'left' != 'right'", out)
        self.assertIn("printed before failing", out)
        self.assertTrue(out.rstrip().endswith("ci-unittest: stdlib leg: FAIL (tmp)"), out)

    def test_a_module_that_cannot_be_imported_fails_the_run(self):
        code, out = self.run_parallel({"a": OK, "b": BROKEN_IMPORT})
        self.assertEqual(code, 1, out)
        self.assertIn("errors 1", out)
        self.assertIn("a_module_that_does_not_exist_anywhere", out)

    def test_a_worker_that_crashes_fails_the_run_and_names_the_module(self):
        code, out = self.run_parallel({"a": OK, "b": CRASHES})
        self.assertEqual(code, 1, out)
        self.assertIn("CRASHED: the worker ended with exit status 7 in test_cup_b", out)
        self.assertIn("did not finish: test_cup_b", out)
        # The other worker's tests still count; the crashed worker's are lost, and the suite says why.
        self.assertIn(
            ": ran 2, failures 0, errors 0, skipped 0 (allowed 0, unexpected 0): FAIL (1 worker crashed)", out
        )

    def test_a_crash_in_a_shared_worker_names_the_modules_it_never_reached(self):
        code, out = self.run_parallel({"a": CRASHES, "b": OK, "c": ALSO_OK}, jobs=1)
        self.assertEqual(code, 1, out)
        self.assertIn("did not finish: test_cup_a, test_cup_b, test_cup_c", out)
        self.assertIn("FAIL (1 worker crashed; no tests ran)", out)

    def test_what_failed_before_a_crash_is_kept_printed_and_counted(self):
        code, out = self.run_parallel({"a": OK, "b": FAILS_THEN % "os._exit(7)"})
        self.assertEqual(code, 1, out)
        self.assertIn("CRASHED: the worker ended with exit status 7 in test_cup_b", out)
        self.assertIn("before that, FAIL: test_cup_b.A.test_1_bad\n", out)
        self.assertIn("AssertionError: 1 != 2 : one is not two", out)  # the traceback unittest never got to print
        self.assertIn("before that, ERROR: test_cup_b.A.test_2_raises\n", out)
        self.assertIn("KeyError: 'lost'", out)
        self.assertIn("before that, ERROR: setUpClass (test_cup_b.B)\n", out)
        self.assertIn(
            ": ran 2, failures 1, errors 2, skipped 0 (allowed 0, unexpected 0): FAIL (1 worker crashed; tests failed)",
            out,
        )

    def test_what_failed_before_a_timeout_is_kept_too(self):
        code, out = self.run_parallel({"a": OK, "b": FAILS_THEN % "time.sleep(600)"}, timeout=3.0)
        self.assertEqual(code, 1, out)
        self.assertIn("TIMEOUT: test_cup_b ran over 3 seconds; the worker was killed", out)
        self.assertIn("before that, FAIL: test_cup_b.A.test_1_bad\n", out)
        self.assertIn("failures 1, errors 2,", out)
        self.assertIn("FAIL (1 worker timed out; tests failed)", out)

    def test_a_failure_of_a_worker_that_finishes_is_counted_once(self):
        code, out = self.run_parallel({"a": OK, "b": FAILS_THEN % "pass"})
        self.assertEqual(code, 1, out)
        self.assertNotIn("before that", out)
        self.assertIn(": ran 5, failures 1, errors 2, skipped 0 (allowed 0, unexpected 0): FAIL (tests failed)", out)

    def test_a_loaded_test_that_never_starts_fails_the_run(self):
        code, out = self.run_parallel({"a": OK, "b": STOPS})
        self.assertEqual(code, 1, out)
        self.assertIn("ci-unittest: tmp: LOADED BUT NOT RUN: test_cup_b.Stop.test_2\n", out)
        self.assertIn(
            ": ran 3, failures 0, errors 0, skipped 0 (allowed 0, unexpected 0): FAIL (1 loaded tests did not run)", out
        )

    def test_one_skip_for_a_whole_class_accounts_for_its_tests(self):
        code, out = self.run_parallel({"a": OK, "b": CLASS_SKIP})
        self.assertEqual(code, 0, out)
        self.assertNotIn("LOADED BUT NOT RUN", out)
        self.assertIn("skipped 1 (allowed 1, unexpected 0): PASS", out)

    def test_the_parts_of_a_module_must_add_up_to_the_module(self):
        done = {"status": "done"}
        self.assertEqual(
            cu.part_gaps([dict(done, loaded={"m": [9, 5], "n": [2, 2]}), dict(done, loaded={"m": [9, 4]})], True), []
        )
        self.assertEqual(
            cu.part_gaps([dict(done, loaded={"m": [9, 5]}), dict(done, loaded={"m": [9, 3]})], True),
            ["m: discovery loads 9 tests, the workers ran parts of 8"],
        )
        self.assertEqual(
            cu.part_gaps([dict(done, loaded={"m": [9, 5]}), dict(done, loaded={"m": [8, 4]})], True),
            ["m: its workers loaded different numbers of tests (8, 9)"],
        )
        # One shard of several holds only some parts; a worker that did not finish reported nothing.
        self.assertEqual(cu.part_gaps([dict(done, loaded={"m": [9, 5]})], False), [])
        self.assertEqual(
            cu.part_gaps([dict(done, loaded={"m": [9, 5]}), {"status": "crashed", "loaded": {}}], True), []
        )

    def test_a_worker_that_leaves_no_coverage_data_fails_the_run(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        base = os.path.join(tmp, ".coverage")
        with mock.patch.object(cu, "coverage_base", return_value=base):
            code, out = self.run_parallel({"a": OK, "b": ALSO_OK})
        self.assertEqual(code, 1, out)
        self.assertIn("NO COVERAGE DATA: the worker finished but left no data file beside " + base, out)
        self.assertIn(
            ": ran 3, failures 0, errors 0, skipped 0 (allowed 0, unexpected 0): "
            "FAIL (2 workers left no coverage data)",
            out,
        )
        with (
            mock.patch.object(cu, "coverage_base", return_value=base),
            mock.patch.object(cu, "coverage_data_left", return_value=True) as left,
        ):
            code, out = self.run_parallel({"a": OK, "b": ALSO_OK})
        self.assertEqual(code, 0, out)
        self.assertEqual([call.args[0] for call in left.call_args_list], [base, base])
        # A worker that crashed is reported as crashed, not as a missing data file.
        with (
            mock.patch.object(cu, "coverage_base", return_value=base),
            mock.patch.object(cu, "coverage_data_left", return_value=True),
        ):
            code, out = self.run_parallel({"a": CRASHES})
        self.assertIn("FAIL (1 worker crashed; no tests ran)", out)

    def test_which_file_a_measured_worker_must_leave(self):
        self.assertIsNone(cu.coverage_base({}))
        self.assertIsNone(cu.coverage_base({"COVERAGE_FILE": "/x/.coverage"}))  # not under coverage
        self.assertEqual(
            cu.coverage_base({"COVERAGE_PROCESS_CONFIG": "[run]", "COVERAGE_FILE": "/x/.coverage"}), "/x/.coverage"
        )
        self.assertEqual(cu.coverage_base({"COVERAGE_PROCESS_START": "pyproject.toml"}), os.path.abspath(".coverage"))
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        base = os.path.join(tmp, ".coverage")
        # The names coverage 7.17 writes (measured in the full leg's venv), and the older shape.
        for name in (
            ".coverage",
            ".coverage.Host-Name_local.pid1234.Xyc6S51x.HNQIp837rWOh",
            ".coverage.host.412.Xx",
            "other.host.pid41.Xx.y",
            ".coverage.host.pid5.5",
        ):
            open(os.path.join(tmp, name), "w").close()
        self.assertTrue(cu.coverage_data_left(base, 1234))
        self.assertTrue(cu.coverage_data_left(base, 412))
        self.assertTrue(cu.coverage_data_left(base, 5))
        for pid in (41, 123, 12345, 4, 234):
            self.assertFalse(cu.coverage_data_left(base, pid), pid)
        self.assertFalse(cu.coverage_data_left(os.path.join(tmp, "none", ".coverage"), 1234))

    def test_a_module_over_its_time_limit_fails_the_run_and_the_worker_is_killed(self):
        code, out = self.run_parallel({"a": OK, "b": HANGS}, timeout=3.0)
        self.assertEqual(code, 1, out)
        self.assertIn("TIMEOUT: test_cup_b ran over 3 seconds; the worker was killed", out)
        self.assertIn("did not finish: test_cup_b", out)
        self.assertIn("FAIL (1 worker timed out)", out)
        self.assertIn(": ran 2,", out)

    def test_a_skip_the_leg_does_not_allow_fails_the_run(self):
        code, out = self.run_parallel({"a": OK, "b": SKIPS})
        self.assertEqual(code, 1, out)
        self.assertIn("ci-unittest: tmp: UNEXPECTED SKIP test_cup_b.Skip.test_not_allowed: not in the mood", out)
        self.assertIn("skipped 2 (allowed 1, unexpected 1): FAIL (1 unexpected skips)", out)

    def test_a_thread_a_fixture_leaves_in_a_worker_fails_the_run(self):
        code, out = self.run_parallel({"a": OK, "b": LEAKS})
        self.assertEqual(code, 1, out)
        self.assertIn("LEAKED THREAD after the last test (a class or module fixture's): 'fixture-leak'", out)
        self.assertIn("FAIL (1 threads leaked by fixtures)", out)

    def test_a_suite_with_no_tests_fails(self):
        code, out = self.run_parallel({})
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL (no tests ran)", out)

    def test_a_suite_with_no_test_module_fails_in_a_shard_too(self):
        for shard in ((1, 1), (1, 2), (2, 2)):
            with self.subTest(shard=shard):
                code, out = self.run_parallel({}, shard=shard)
                self.assertEqual(code, 1, out)
                self.assertIn("ci-unittest: tmp: no test module (test*.py) found in the suite", out)
                self.assertIn("FAIL (no tests ran)", out)
                self.assertNotIn("this shard holds no module", out)

    def test_a_shard_without_a_module_of_a_suite_says_so_and_passes(self):
        first, second = tempfile.mkdtemp(prefix="ci-unittest-test-"), tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, first)
        self.addCleanup(shutil.rmtree, second)
        for folder, name, source in ((first, "a", OK), (second, "b", ALSO_OK)):
            with open(os.path.join(folder, f"test_cup_{name}.py"), "w", encoding="utf-8") as f:
                f.write(source)
        ran = {}
        for i in (1, 2):
            out = io.StringIO()
            with (
                mock.patch.object(cu, "SUITES", {"one": (first, first), "two": (second, second)}),
                mock.patch.object(cu, "REQUIRED", {"one", "two"}),
                redirect_stdout(out),
                redirect_stderr(io.StringIO()),
            ):
                code = cu.run_parallel(False, "stdlib", 2, shard=(i, 2), timings_path=os.path.join(first, "none.json"))
            out = out.getvalue()
            self.assertEqual(code, 0, out)
            (empty,) = [line for line in out.splitlines() if "this shard holds no module of the suite" in line]
            (passed,) = [line for line in out.splitlines() if ": ran 0, " in line]
            self.assertTrue(passed.endswith("PASS"), out)
            ran[empty.split(":")[1].strip()] = i
        self.assertEqual(sorted(ran), ["one", "two"])  # each suite is empty in one shard and runs in the other

    def test_a_deal_whose_shards_miss_or_repeat_a_unit_fails_the_run(self):
        all_units = [("tmp", "test_cup_a"), ("tmp", "test_cup_b")]
        self.assertEqual(cu.shard_gaps(all_units, {}, 2), [])
        self.assertEqual(cu.shard_gaps(all_units, {}, 5), [])
        real = cu.deal

        def lossy(units_, timings, bins, together=(), quiet=False):
            dealt = real(units_, timings, bins, together, quiet)
            return [[u for u in part if u[1] != "test_cup_b"] for part in dealt] if bins == 2 else dealt

        with mock.patch.object(cu, "deal", lossy):
            self.assertEqual(cu.shard_gaps(all_units, {}, 2), ["tmp/test_cup_b is in no shard"])
            code, out = self.run_parallel({"a": OK, "b": ALSO_OK}, shard=(1, 2))
        self.assertEqual(code, 1, out)
        self.assertIn("ci-unittest: stdlib leg: tmp/test_cup_b is in no shard", out)
        self.assertIn("stdlib leg: FAIL (the shards", out)

        def everywhere(units_, timings, bins, together=(), quiet=False):
            return [list(units_)] * bins

        with mock.patch.object(cu, "deal", everywhere):
            self.assertEqual(
                cu.shard_gaps(all_units, {}, 2), ["tmp/test_cup_a is in 2 shards", "tmp/test_cup_b is in 2 shards"]
            )

    def test_a_shard_runs_only_its_modules_and_the_shards_run_them_all(self):
        modules = {"a": OK, "b": ALSO_OK, "c": ALSO_OK.replace("Also", "Third")}
        ran = 0
        for i in (1, 2):
            code, out = self.run_parallel(modules, shard=(i, 2))
            self.assertEqual(code, 0, out)
            self.assertIn(f"shard {i}/2", out)
            ran += int(out.split(": ran ")[1].split(",")[0])
        self.assertEqual(ran, 4)

    def test_the_seconds_per_module_are_written_when_asked(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "written.json")
        code, out = self.run_parallel({"a": OK, "b": ALSO_OK}, write_to=path)
        self.assertEqual(code, 0, out)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(sorted(json.load(f)["stdlib"]), ["tmp/test_cup_a", "tmp/test_cup_b"])

    def test_listing_the_deal_runs_nothing(self):
        code, out = self.run_parallel({"a": OK, "b": CRASHES}, list_only=True)
        self.assertEqual(code, 0, out)
        self.assertIn("worker 1/2", out)
        self.assertIn("tmp/test_cup_b", out)
        self.assertNotIn("ran ", out)


class Stopped(unittest.TestCase):
    def test_a_run_that_is_terminated_takes_its_workers_with_it(self):
        tmp = tempfile.mkdtemp(prefix="ci-unittest-test-")
        self.addCleanup(shutil.rmtree, tmp)
        mark = os.path.join(tmp, "worker.pid")
        with open(os.path.join(tmp, "test_cup_waits.py"), "w", encoding="utf-8") as f:
            f.write(
                "import os\nimport time\nimport unittest\n\n\nclass Waits(unittest.TestCase):\n"
                f"    def test_waits(self):\n        open({mark!r}, 'w').write(str(os.getpid()))\n"
                "        time.sleep(120)\n"
            )
        # A parent of its own: the same script, with the throwaway folder as its only suite.
        code = (
            "import importlib.util, sys\n"
            f"spec = importlib.util.spec_from_file_location('cu', {os.path.join(ROOT, 'scripts', 'ci-unittest.py')!r})\n"
            "cu = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(cu)\n"
            f"cu.SUITES = {{'tmp': ({tmp!r}, {tmp!r})}}\ncu.REQUIRED = {{'tmp'}}\n"
            f"sys.exit(cu.run_parallel(False, 'stdlib', 2, timings_path={os.path.join(tmp, 'none.json')!r}))\n"
        )
        parent = subprocess.Popen(
            [sys.executable, "-B", "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        self.addCleanup(parent.wait)
        self.addCleanup(parent.kill)
        deadline = time.monotonic() + 30
        while not (os.path.exists(mark) and os.path.getsize(mark)) and time.monotonic() < deadline:
            time.sleep(0.05)
        with open(mark, encoding="utf-8") as f:
            worker = int(f.read())
        parent.send_signal(signal.SIGTERM)
        self.assertEqual(parent.wait(30), 128 + signal.SIGTERM)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(worker, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            os.kill(worker, signal.SIGKILL)
            self.fail("the worker outlived the run")


if __name__ == "__main__":
    unittest.main()
