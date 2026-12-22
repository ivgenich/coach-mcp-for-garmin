"""deploy_probe: what a service says about itself after a deploy. Standard library only; the store is a stand-in."""

import contextlib
import json
import os
import subprocess
import sys
import unittest

import deploy_probe as dp
import history_store as hs
import version

NEWEST = hs.migration_files()[-1][0]
ON = {"HISTORY_SEARCH": "on", "DATABASE_URL": "postgresql://u:pw@h/db"}


class Store:
    def __init__(self, newest):
        self.newest = newest

    @contextlib.contextmanager
    def transaction(self):
        yield None

    def _rows(self, _c, _sql):
        if isinstance(self.newest, Exception):
            raise self.newest
        return [(self.newest,)]


class Probe(unittest.TestCase):
    def test_the_schema(self):
        self.assertEqual(dp.schema(ON, lambda dsn: Store(NEWEST)), [NEWEST, NEWEST])
        self.assertEqual(dp.schema(ON, lambda dsn: Store(3)), [3, NEWEST])
        for nothing in (None, RuntimeError("could not connect to h")):
            self.assertEqual(dp.schema(ON, lambda dsn, n=nothing: Store(n)), [None, NEWEST])
        self.assertIsNone(dp.schema({**ON, "HISTORY_SEARCH": "off"}))
        self.assertIsNone(dp.schema({"HISTORY_SEARCH": "on"}))

    def test_the_address(self):
        for env, want in (
            ({"PUBLIC_URL": " https://Coach.example.com:443/ "}, "https://coach.example.com"),
            ({"RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"}, "https://x.up.railway.app"),
            ({"PUBLIC_URL": "https://a.example", "RAILWAY_PUBLIC_DOMAIN": "x.up.railway.app"}, "https://a.example"),
            ({"PUBLIC_URL": "https://user:pw@a.example"}, None),
            ({"PUBLIC_URL": "a secret pasted here"}, None),
            ({}, None),
        ):
            self.assertEqual(dp.public_url(env), want)

    def test_run_by_path_it_prints_one_line_and_no_setting(self):
        env = {**os.environ, **ON, "OWNER_SECRET": "not-to-be-seen", "DATABASE_URL": "postgresql://u:pw@127.0.0.1:1/db"}
        path = os.path.join(os.path.dirname(os.path.abspath(dp.__file__)), "deploy_probe.py")
        p = subprocess.run([sys.executable, "-B", path], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertTrue(p.stdout.startswith('{"probe": "coach-mcp"'), "deploy-all.py looks for this start")
        got = json.loads(p.stdout)
        self.assertEqual((got["version"], got["schema"]), (version.VERSION, [None, NEWEST]))
        self.assertNotIn("pw", p.stdout)
        self.assertNotIn("not-to-be-seen", p.stdout)


if __name__ == "__main__":
    unittest.main()
