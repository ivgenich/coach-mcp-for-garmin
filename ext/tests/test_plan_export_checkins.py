"""plan_export from 1.4.5: the morning check-ins in the file, and the packed form for the way through `railway ssh`
(export_file.py): on MemoryPlanStore, through a real terminal, and with COACH_TEST_DATABASE_URL as the owner runs it,
launch.py --export-plans and --import-plans on Postgres. Every id, salt and number here is made up.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import random
import re
import subprocess
import sys
import threading
import unittest

try:
    import pty

except ImportError:  # not on Windows
    pty = None

import checkin
import checkin_store as cs
import export_file as ef
import history_store as hs
import plan_export as pe
import plan_store as ps
import test_plan_export as base

TODAY = dt.datetime.now(dt.timezone.utc).date()
FULL = {"feel": 2, "legs": "sore", "symptoms": "nose_throat", "pain": 4, "pain_location": "knee", "sharp": False}
PARTLY = {"feel": 5}  # the other fields stay null: "not answered"


def days_ago(n):
    return TODAY - dt.timedelta(days=n)


def with_checkins(rows=None):
    """A season (test_plan_export.fill) on a memory store that also holds check-ins; the store and the account."""
    store = base.memory_store()
    fp = base.fill(store)[0]
    beside = cs.MemoryCheckinStore()
    for n, given in (rows or {1: FULL, 2: PARTLY}).items():
        beside.save(fp, days_ago(n), given)
    store.checkin_rows = beside.rows
    return store, fp


def empty_store():
    store = base.memory_store()
    store.checkin_rows = {}
    return store


class CheckinsInTheFile(unittest.TestCase):
    def test_they_come_back_as_they_were(self):
        store, fp = with_checkins()
        doc = json.loads(json.dumps(pe.export_data(store)))
        self.assertEqual([r["day"] for r in doc["checkins"]], [days_ago(2).isoformat(), days_ago(1).isoformat()])
        self.assertEqual({k: doc["checkins"][1][k] for k in checkin.FIELDS}, FULL)
        self.assertIsNone(doc["checkins"][0]["pain"], "not answered stays apart from pain 0")
        target = empty_store()
        self.assertEqual(pe.import_data(target, doc)["checkins"], (2, 2))
        self.assertEqual(base.without_time(pe.export_data(target)), base.without_time(doc))
        target.checkin_rows[(fp, days_ago(1))]["feel"] = 3  # corrected after the export
        self.assertEqual(pe.import_data(target, doc)["checkins"], (0, 2))
        self.assertEqual(target.checkin_rows[(fp, days_ago(1))]["feel"], 3)

    def test_a_file_of_an_older_server_still_imports(self):
        store, _fp = with_checkins()
        doc = pe.export_data(store)
        del doc["checkins"]
        target = empty_store()
        counts = pe.import_data(target, doc)
        self.assertEqual(counts["plans"], (2, 2))
        self.assertNotIn("checkins", counts)
        self.assertEqual(target.checkin_rows, {})

    def test_none_past_its_90_days_is_written_or_read(self):
        store, fp = with_checkins()
        edge, past = days_ago(checkin.CHECKIN_DAYS - 1), days_ago(checkin.CHECKIN_DAYS + 2)
        for day in (edge, past):
            store.checkin_rows[(fp, day)] = {**store.checkin_rows[(fp, days_ago(1))], "day": day}
        doc = pe.export_data(store)
        self.assertEqual([r["day"] for r in doc["checkins"]][0], edge.isoformat())
        self.assertEqual(len(doc["checkins"]), 3)
        doc["checkins"].append({**doc["checkins"][0], "day": past.isoformat()})  # a file kept for a while
        target = empty_store()
        self.assertEqual(pe.import_data(target, doc)["checkins"], (3, 4))
        self.assertNotIn((fp, past), target.checkin_rows)

    def test_another_accounts_check_ins_do_not_move(self):
        store, fp = with_checkins()
        other = store.account_fp(base.OTHER)
        store.checkin_rows[(other, days_ago(1))] = dict(store.checkin_rows[(fp, days_ago(1))])
        store.meta[ps.META_ACCOUNT] = fp
        doc = pe.export_data(store)
        target = empty_store()
        own = target.account_fp(base.PROFILE)
        target.meta[ps.META_ACCOUNT] = own
        self.assertEqual(pe.import_data(target, doc, rebind=True)["checkins"], (2, 3))
        self.assertEqual({key[0] for key in target.checkin_rows}, {own})

    def test_a_bad_check_in_is_refused_without_its_value(self):
        store, _fp = with_checkins()
        doc = pe.export_data(store)
        for col, value, words in (
            ("feel", 6, "feel is not valid"),
            ("legs", "wobbly", "legs is not valid"),
            ("day", "2026-13-01", "day is not valid"),
            ("sharp", None, "pain, its place and sharp do not fit"),
            ("pain", 0, "pain, its place and sharp do not fit"),
        ):
            bad = json.loads(json.dumps(doc))
            bad["checkins"][1][col] = value
            with self.subTest(col=col), self.assertRaises(pe.ImportRefused) as cm:
                pe.import_data(empty_store(), bad)
            self.assertEqual(str(cm.exception), f"plans file: checkins row 2: {words}")

    def test_a_database_without_the_table_refuses_them(self):
        store, _fp = with_checkins()
        target = base.memory_store()
        with self.assertRaises(pe.ImportRefused) as cm:
            pe.import_data(target, pe.export_data(store))
        self.assertEqual(str(cm.exception), pe.NO_CHECKIN_TABLE)
        self.assertEqual(target.plans, {})


def noisy_text(size):
    """About `size` characters of JSON that does not compress to nothing."""
    rng = random.Random(7)
    return json.dumps({"format": pe.FORMAT, "x": [rng.randrange(10**9) for _ in range(size // 11)]})


class Packed(unittest.TestCase):
    def refused(self, text, words):
        with self.assertRaises(pe.ImportRefused) as cm:
            ef.unpack(text)
        self.assertIn(words, str(cm.exception))

    def test_short_lines_that_come_back(self):
        text = noisy_text(300_000)
        packed = ef.pack(text)
        self.assertEqual(packed, ef.pack(text), "the same text, the same lines")
        self.assertLess(max(map(len, packed.splitlines())), 100)
        self.assertLess(len(packed), len(text))
        self.assertEqual(ef.unpack(packed), text)
        around = "Connected.\r\n" + packed.replace("\n", "\r\n") + "plans export: wrote plans 2\r\n"
        self.assertEqual(ef.unpack(around), text)
        self.assertIsNone(ef.unpack(text))

    def test_a_copy_that_is_not_whole_is_refused(self):
        lines = ef.pack(noisy_text(20_000)).splitlines()
        self.refused("\n".join(lines[:-1]), "no end")
        self.refused("\n".join(lines[:5] + lines[6:]), "lost lines")
        self.refused("\n".join([*lines[:5], lines[5][:-4], *lines[6:]]), "checksum")
        self.refused("\n".join([*lines[:5], lines[6], lines[5], *lines[7:]]), "checksum")
        self.refused("\n".join(lines + lines), "there are two")

    def test_the_reader_stops_at_the_end_line(self):
        # A terminal does not pass the end of the input on: what follows the end line is never waited for.
        doc = {"format": pe.FORMAT}
        stream = io.StringIO(ef.pack(json.dumps(doc)) + "not read\n")
        self.assertEqual(ef._read("-", stream), doc)
        self.assertEqual(stream.read(), "not read\n")

    @unittest.skipUnless(pty, "needs a pseudo-terminal")
    def test_it_passes_a_terminal_that_cuts_a_long_line(self):
        # The terminal stands for the one `railway ssh` may put between: a line over its limit is cut there.
        text = noisy_text(200_000)
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import export_file as ef\n"
            "print('ready', flush=True)\n"
            "try: print('read', len(ef._read('-', sys.stdin)['x']), flush=True)\n"
            "except ef.ImportRefused as exc: print('refused', exc, flush=True)\n"
        )
        main, far = pty.openpty()
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", code, base.EXT], stdin=far, stdout=subprocess.PIPE, text=True
        )
        os.close(far)
        echo = threading.Thread(target=self.drain, args=(main,), daemon=True)  # what the terminal echoes
        try:
            echo.start()
            self.assertEqual(child.stdout.readline(), "ready\n")
            data = ef.pack(text).encode()
            while data:
                data = data[os.write(main, data[:512]) :]
            self.assertEqual(child.stdout.readline(), f"read {len(json.loads(text)['x'])}\n")
            self.assertEqual(child.wait(timeout=30), 0)
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
            os.close(main)

    @staticmethod
    def drain(fd):
        try:
            while os.read(fd, 65536):
                pass
        except OSError:
            pass

    def test_the_command_packs_and_reads_it(self):
        store, _fp = with_checkins()
        out, stdout = io.StringIO(), io.StringIO()
        env = {"DATABASE_URL": "postgresql://u:pw@h/db"}
        args = ["--export-plans", "-", "--packed"]
        self.assertEqual(pe.cli(env, args, build_store=lambda dsn: store, out=out, stdout=stdout), 0)
        self.assertIn("checkins 2", out.getvalue())
        self.assertTrue(stdout.getvalue().startswith(ef.PACKED + " begin "))
        target, out = empty_store(), io.StringIO()
        rc = pe.cli(
            env,
            ["--import-plans", "-"],
            build_store=lambda dsn: target,
            migrate=lambda dsn: None,
            out=out,
            stdin=io.StringIO(stdout.getvalue()),
        )
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("checkins 2 of 2", out.getvalue())
        for args in (["--export-plans", "f", "--packed"], ["--import-plans", "-", "--packed"]):
            self.assertEqual(pe.cli(env, args, build_store=lambda dsn: store, out=io.StringIO()), 2, args)


class AnotherDatabase(unittest.TestCase):
    """--database-url-stdin: the restore drill's database, with no address on a command line."""

    def run_cli(self, args, stdin, store):
        self.asked, out, stdout = [], io.StringIO(), io.StringIO()
        rc = pe.cli(
            {"DATABASE_URL": "postgresql://live/db"},
            args,
            build_store=lambda dsn: self.asked.append(dsn) or store,
            migrate=self.asked.append,
            out=out,
            stdout=stdout,
            stdin=io.StringIO(stdin),
        )
        return rc, out.getvalue(), stdout.getvalue()

    def test_the_first_line_is_the_address_and_the_rest_the_file(self):
        store, _fp = with_checkins()
        url = "postgresql://drill/db"
        rc, _out, packed = self.run_cli(["--export-plans", "-", "--packed", "--database-url-stdin"], url + "\n", store)
        self.assertEqual((rc, self.asked), (0, [url]))
        target = empty_store()
        rc, out, _ = self.run_cli(["--import-plans", "-", "--database-url-stdin"], url + "\n" + packed, target)
        self.assertEqual((rc, self.asked), (0, [url, url]), out)
        self.assertEqual(len(target.checkin_rows), 2)

    def test_without_an_address_the_live_database_is_not_asked(self):
        for stdin in ("", "\n"):
            rc, out, _ = self.run_cli(["--export-plans", "-", "--database-url-stdin"], stdin, empty_store())
            self.assertEqual((rc, out, self.asked), (1, "plans export: no database address on stdin\n", []))


@unittest.skipUnless(base.DB_URL and base.HAVE_PSYCOPG, base.PG_SKIP)
class OnPostgres(unittest.TestCase):
    def launch(self, *args, stdin=None):
        p = subprocess.run(
            [sys.executable, "-B", os.path.join(base.EXT, "launch.py"), *args],
            env={**os.environ, "DATABASE_URL": base.DB_URL},
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        return p

    def test_export_empty_the_database_import_and_export_again(self):
        history = hs.PgHistoryStore(base.DB_URL)
        history.forget_all()
        self.addCleanup(history.forget_all)
        history.migrate()
        fp = base.fill(ps.PgPlanStore(base.DB_URL))[0]
        beside = cs.PgCheckinStore(base.DB_URL)
        beside.save(fp, days_ago(1), FULL)
        beside.save(fp, days_ago(2), PARTLY)
        first = self.launch("--export-plans", "-", "--packed").stdout
        history.forget_all()
        added = self.launch("--import-plans", "-", stdin=first).stderr
        self.assertRegex(added, r"plans import: added plans 2 of 2, .*checkins 2 of 2")
        second = self.launch("--export-plans", "-", "--packed").stdout
        docs = [base.without_time(json.loads(ef.unpack(text))) for text in (first, second)]
        self.assertEqual(docs[0], docs[1])
        self.assertEqual(beside.account_fp(base.PROFILE), fp)
        self.assertEqual([r["feel"] for r in beside.checkins(fp, days_ago(9), TODAY)], [2, 5])
        again = self.launch("--import-plans", "-", stdin=first).stderr
        self.assertEqual(set(re.findall(r" (\d+) of", again)), {"0"})


if __name__ == "__main__":
    unittest.main()
