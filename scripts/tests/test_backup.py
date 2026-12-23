"""scripts/backup.py against a fake Railway CLI: a stand-in for the server's export and import that speaks the real
file format (ext/export_file.py). No network, no real `railway`; every id and number is made up. The way through the
real launch.py and Postgres is ext/tests/test_plan_export_checkins.py's.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

try:
    import resource
except ImportError:  # not on Windows
    resource = None

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPT = os.path.join(ROOT, "scripts", "backup.py")
LINKED = os.path.realpath(ROOT)
SECRET = "postgresql://u:pw-not-real@drill/db"

# FAKE_MODE: ok, old (a server before 1.4.5: no --packed, no packed import), cut (a line is lost on the way),
# down (railway ssh fails), refuse (the import refuses), dropped (the rows are in, then the connection breaks), failed. The terminal echoes what it is sent, as a real one can.
FAKE = r"""#!/usr/bin/env python3
import io, json, os, sys
sys.path.insert(0, os.environ["FAKE_EXT"])
import export_file as ef
mode, args, box = os.environ["FAKE_MODE"], sys.argv[1:], os.environ["FAKE_BOX"]
if args == ["status", "--json"]:
    if mode == "nostatus":
        sys.exit("Unauthorized")
    nodes = [{"node": {"id": "id-" + n, "name": n}} for n in ("coach-app", "worker")]
    print(json.dumps({"id": "p1", "name": "my-coach", "services": {"edges": nodes}}))
    sys.exit()
with open(os.path.join(box, "log"), "a") as f:
    f.write(json.dumps({"args": args, "cwd": os.getcwd(), "env": "BACKUP_DATABASE_URL" in os.environ}) + "\n")
if "--database-url-stdin" in args:
    with open(os.path.join(box, "address"), "w") as f:
        f.write(sys.stdin.readline())
if mode == "down":
    sys.exit("Failed to connect: secret-looking text")
if "--export-plans" in args:
    with open(os.path.join(box, "doc.json")) as f:
        text = json.dumps(json.load(f)) + "\n"
    if "--packed" in args and mode == "old":
        sys.exit("usage: launch.py --export-plans FILE | --import-plans FILE [--rebind-account]   (FILE - is stdout or stdin)")
    lines = (ef.pack(text) if "--packed" in args else text).splitlines()
    if mode == "cut":
        del lines[3]
    sys.stdout.write("\r\n".join(["Connected", *lines, "plans export: wrote plans 1"]) + "\r\n")
else:
    data = sys.stdin.read()
    sys.stdout.write(data.replace("\n", "\r\n"))
    if mode == "old":
        print("plans file: not JSON")
    elif mode == "dropped":
        sys.exit("connection closed")
    elif mode == "failed":
        print("plans import: failed (StoreError)")
    elif mode == "refuse":
        print("import: this database has another fingerprint salt: run it again with --rebind-account")
    else:
        with open(os.path.join(box, "imported.json"), "w") as f:
            json.dump(ef._read("-", io.StringIO(data)), f)
        print("plans import: added plans 1 of 1, checkins 1 of 1")
"""


def document():
    salt, fp, plan = "a1" * 32, "b2" * 32, "c3" * 16
    when = "2026-12-01T07:30:00+00:00"
    return {
        "format": "coach-mcp-plans",
        "format_version": 1,
        "meta": {"fp_salt": salt, "plan_install_tag": None, "account_fp": None},
        "plans": [
            {
                "plan_id": plan,
                "account_fp": fp,
                "status": "active",
                "current_version": 0,
                "race_date": "2027-03-07",
                "created_at": when,
                "updated_at": when,
                "activated_at": when,
                "ended_at": None,
            }
        ],
        "plan_versions": [],
        "plan_workouts": [],
        "plan_feedback": [],
        "plan_changes": [],
        "checkins": [
            {
                "account_fp": fp,
                "day": "2026-12-20",
                "feel": 2,
                "legs": "sore",
                "symptoms": None,
                "pain": 7,
                "pain_location": "knee",
                "sharp": True,
                "created_at": when,
                "updated_at": when,
            }
        ],
    }


class Backup(unittest.TestCase):
    def setUp(self):
        self.box = tempfile.mkdtemp(prefix="backup-test-")
        self.addCleanup(shutil.rmtree, self.box, True)
        self.folder = os.path.join(self.box, "exports")
        os.mkdir(os.path.join(self.box, "bin"))
        fake = os.path.join(self.box, "bin", "railway")
        with open(fake, "w", encoding="utf-8") as f:
            f.write(FAKE.replace("/usr/bin/env python3", sys.executable, 1))
        os.chmod(fake, 0o755)
        self.put(document())
        self.link("id-coach-app")

    def link(self, service, folder=LINKED):
        """The Railway CLI's own file of folder links, as `railway link` writes it."""
        os.makedirs(os.path.join(self.box, ".railway"), exist_ok=True)
        links = {folder: {"project": "p1", "service": service}} if folder else {}
        with open(os.path.join(self.box, ".railway", "config.json"), "w", encoding="utf-8") as f:
            json.dump({"projects": links, "user": {"token": "secret-looking"}}, f)

    def put(self, doc):
        with open(os.path.join(self.box, "doc.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f)

    def run_it(self, *args, mode="ok", limit=None, **env):
        p = subprocess.run(
            [sys.executable, "-B", SCRIPT, *args],
            cwd=self.box,
            env={
                "PATH": os.path.join(self.box, "bin") + os.pathsep + "/usr/bin:/bin",
                "HOME": self.box,
                "DEPLOY_EXPORT_DIR": self.folder,
                "FAKE_MODE": mode,
                "FAKE_BOX": self.box,
                "FAKE_EXT": os.path.join(ROOT, "ext"),
                "PYTHONDONTWRITEBYTECODE": "1",
                **env,
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            preexec_fn=(lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))) if limit else None,
        )
        out = p.stdout + p.stderr
        for private in ("a1a1a1", "b2b2b2", "c3c3c3", "knee", "pw-not-real", "secret-looking", "coach-mcp-packed"):
            self.assertNotIn(private, out)
        return p.returncode, out

    def calls(self):
        with open(os.path.join(self.box, "log"), encoding="utf-8") as f:
            return [json.loads(line) for line in f]  # of `railway ssh`

    def saved(self):
        return os.listdir(self.folder) if os.path.isdir(self.folder) else []

    def test_it_saves_a_private_file_the_import_takes(self):
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        self.assertIn("Saved: plans 1, plan_versions 0", out)
        self.assertIn("checkins 1", out)
        (name,) = self.saved()
        self.assertRegex(name, r"^plans-\d{8}T\d{6}Z\.json$")
        path = os.path.join(self.folder, name)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), document())
        call = self.calls()[0]
        self.assertEqual(call["args"][:2], ["ssh", "--"], "no name: the CLI takes the service the clone is linked to")
        self.assertEqual(os.path.realpath(call["cwd"]), os.path.realpath(ROOT), "the clone's own link")
        rc, out = self.run_it("restore", path)
        self.assertEqual(rc, 0, out)
        self.assertEqual(
            out.splitlines(),
            [
                'Railway project "my-coach", service "coach-app" (this clone\'s link)',
                "plans import: added plans 1 of 1, checkins 1 of 1",
            ],
        )
        with open(os.path.join(self.box, "imported.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), document())

    def test_it_names_the_install_before_it_asks_it(self):
        parent = os.path.dirname(os.path.realpath(ROOT))
        for args, env, link, first in (
            ((), {}, {}, 'service "coach-app" (this clone\'s link)'),
            (("--service", "worker"), {"DEPLOY_SERVICE": "x"}, {}, 'service "worker" (named by --service)'),
            ((), {"DEPLOY_SERVICE": "worker"}, {}, 'service "worker" (named by DEPLOY_SERVICE)'),
            ((), {}, {"folder": parent}, f'service "coach-app" (the link of {parent}: this clone has none)'),
        ):
            with self.subTest(first):
                self.link("id-coach-app", **link)
                rc, out = self.run_it(*args, **env)
                self.assertEqual(rc, 0, out)
                self.assertEqual(out.splitlines()[0], 'Railway project "my-coach", ' + first)
        self.link("id-coach-app")
        rc, out = self.run_it(mode="nostatus")  # the names are a help, not a condition
        self.assertEqual(rc, 0, out)
        self.assertIn("Railway project not read, service not read (this clone's link)", out)

    def test_no_answer_says_what_to_do_for_the_way_the_service_was_chosen(self):
        for args, env, link, words in (
            ((), {}, {}, 'the service "coach-app" this clone is linked to: when that is not the app, add --service'),
            ((), {}, {"service": None}, "this clone is linked to a project, but to no service: add --service"),
            ((), {}, {"folder": None}, "this clone is linked to no Railway project: run `railway link`"),
            (("--service", "worker"), {}, {}, 'is "worker", named by --service, the app\'s service?'),
            ((), {"DEPLOY_SERVICE": "worker"}, {}, 'is "worker", named by DEPLOY_SERVICE, the app\'s service?'),
            (
                ("--service", "ap"),
                {},
                {},
                'the project has no service "ap", named by --service: it has coach-app, worker',
            ),
        ):
            with self.subTest(words):
                self.link(**{"service": "id-coach-app", **link})
                rc, out = self.run_it(*args, mode="down", **env)
                self.assertEqual(rc, 1)
                self.assertIn(words, out)
                self.assertIn("Nothing was saved.", out)

    def test_a_service_id_is_a_service_of_the_project(self):
        rc, out = self.run_it("--service", "id-worker", mode="down")
        self.assertEqual(rc, 1)
        self.assertIn('service "worker" (named by --service)', out)
        self.assertIn('is "worker", named by --service, the app\'s service?', out)
        self.assertNotIn("has no service", out)
        self.assertEqual(self.calls()[0]["args"][2], "id-worker")

    def test_a_backup_with_nothing_in_it_says_so(self):
        empty = {k: [] if isinstance(v, list) else v for k, v in document().items()}
        self.put(empty)
        rc, out = self.run_it()
        self.assertEqual(rc, 0, out)
        self.assertIn("This backup holds no plans, no feedback and no check-ins.", out)
        self.assertNotIn("This backup holds no", (self.put(document()), self.run_it())[1][1])

    def test_an_older_server_gives_the_plain_export(self):
        old = document()
        del old["checkins"]
        self.put(old)
        rc, out = self.run_it(mode="old")
        self.assertEqual(rc, 0, out)
        self.assertIn("older than 1.4.5: this backup has no check-ins", out)
        self.assertEqual(len(self.saved()), 1)
        rc, out = self.run_it("restore", os.path.join(self.folder, self.saved()[0]), mode="old")
        self.assertEqual(rc, 1)
        self.assertIn("deploy 1.4.5 or later first", out)

    def test_nothing_is_kept_of_a_copy_that_is_not_whole(self):
        for mode, words in (("cut", "lost lines on the way"), ("down", "no answer of the server")):
            rc, out = self.run_it(mode=mode)
            self.assertEqual(rc, 1, out)
            self.assertIn(words, out)
            self.assertIn("Nothing was saved.", out)
        bad = document()
        bad["checkins"][0]["feel"] = 9
        self.put(bad)
        rc, out = self.run_it()
        self.assertEqual(rc, 1)
        self.assertIn("checkins row 1: feel is not valid", out)
        self.assertEqual(self.saved(), [])

    def test_a_refused_restore_says_why_and_passes_the_flag(self):
        self.run_it()
        path = os.path.join(self.folder, self.saved()[0])
        rc, out = self.run_it("restore", path, mode="refuse")
        self.assertEqual(rc, 1)
        self.assertIn("another fingerprint salt", out)
        self.assertIn("Nothing was restored.", out)
        self.assertEqual(self.run_it("restore", path, "--rebind-account")[0], 0)
        self.assertEqual(self.calls()[-1]["args"][-3:], ["--import-plans", "-", "--rebind-account"])
        sent = len(self.calls())
        with open(path, "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertEqual(self.run_it("restore", path)[0], 1)
        self.assertEqual(self.run_it("restore", path + ".missing")[0], 1)
        self.assertEqual(len(self.calls()), sent, "a bad file is never sent")

    def test_a_broken_connection_is_not_called_nothing_restored(self):
        self.run_it()
        path = os.path.join(self.folder, self.saved()[0])
        for mode in ("dropped", "failed"):
            rc, out = self.run_it("restore", path, mode=mode)
            self.assertEqual(rc, 1)
            self.assertIn("It is not known whether the rows were restored: run it again", out)
            self.assertNotIn("Nothing was restored", out)

    @unittest.skipUnless(resource, "needs file size limits")
    def test_a_full_disk_leaves_no_file(self):
        doc = document()
        doc["plans"][0]["ended_at"] = None
        doc["meta"]["padding"] = "x" * 4000
        self.put(doc)
        rc, out = self.run_it(limit=2000)  # the write fails part of the way, as on a full disk
        self.assertEqual(rc, 1, out)
        self.assertIn("cannot write the backup (OSError)", out)
        self.assertEqual(self.saved(), [])

    def test_the_folder_option_works_as_the_docstring_says(self):
        other = os.path.join(self.box, "other")
        for args in (("--dir", other), ("save", "--dir", other + "2")):
            self.assertEqual(self.run_it(*args)[0], 0)
            self.assertEqual(len(os.listdir(args[-1])), 1)
        self.assertEqual(self.saved(), [])

    def test_the_drill_database_and_the_service(self):
        rc, out = self.run_it("--service", "app2", BACKUP_DATABASE_URL=SECRET)
        self.assertEqual(rc, 0, out)
        self.assertEqual(
            self.run_it("restore", os.path.join(self.folder, self.saved()[0]), BACKUP_DATABASE_URL=SECRET)[0], 0
        )
        for call in self.calls():  # on stdin only: `ps` shows a command line, here and on the server
            self.assertNotIn("pw-not-real", json.dumps(call))
            self.assertEqual(call["args"][-1], "--database-url-stdin")
            self.assertFalse(call["env"])
        with open(os.path.join(self.box, "address"), encoding="utf-8") as f:
            self.assertEqual(f.read(), SECRET + "\n")
        self.assertEqual(self.calls()[0]["args"][2], "app2")
        self.assertEqual(self.run_it(DEPLOY_SERVICE="app3")[0], 0)
        self.assertEqual(self.calls()[-1]["args"][:4], ["ssh", "--service", "app3", "--"])
        rc, out = self.run_it(BACKUP_DATABASE_URL=" ")
        self.assertEqual((rc, len(self.calls())), (1, 3), "an address that was not found never means the live database")
        self.assertIn("set but empty", out)

    def test_a_folder_inside_the_clone_is_refused(self):
        rc, out = self.run_it("save", "--dir", os.path.join(ROOT, "no-such-exports"))
        self.assertEqual(rc, 1)
        self.assertIn("inside this clone", out)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "no-such-exports")))
        self.assertFalse(os.path.exists(os.path.join(self.box, "log")), "the server is not asked")
        self.assertIn("RAILWAY_TOKEN is set", self.run_it(RAILWAY_TOKEN="x")[1])


class OldPython(unittest.TestCase):
    def test_python_3_9_stops_with_one_line_before_any_server_module(self):
        import runpy
        from unittest import mock

        before = list(sys.path)
        with mock.patch.object(sys, "version_info", (3, 9, 6, "final", 0)), self.assertRaises(SystemExit) as stop:
            runpy.run_path(SCRIPT, run_name="backup_under_test")
        self.assertEqual(stop.exception.code, "backup.py needs Python 3.10 or newer; this is Python 3.9")
        self.assertEqual(sys.path, before)  # it stopped before the path and the imports


if __name__ == "__main__":
    unittest.main()
