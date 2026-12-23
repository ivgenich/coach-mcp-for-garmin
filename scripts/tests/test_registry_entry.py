"""Tests for publishing server.json to the MCP Registry: scripts/registry-entry.py and .github/workflows/registry.yml.

Standard library only, no network: the registry's answers are made up here, and the workflow is read as text, as
test_release_image.py does.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import test_ci_compose as text
import test_release_image as release

WORKFLOW = os.path.join(ROOT, ".github", "workflows", "registry.yml")
_spec = importlib.util.spec_from_file_location("registry_entry", os.path.join(ROOT, "scripts", "registry-entry.py"))
entry_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(entry_script)
Problem = entry_script.Problem
CONTENT = b"a bundle"
SHA = hashlib.sha256(CONTENT).hexdigest()


def entry(version="9.8.7", sha=SHA):
    url = f"{entry_script.RELEASES}/v{version}/{entry_script.BUNDLE}"
    return {
        "name": "io.github.ivgenich/coach-mcp-for-garmin",
        "version": version,
        "packages": [
            {"registryType": "oci", "identifier": f"ghcr.io/x:{version}"},
            {"registryType": "mcpb", "identifier": url, "fileSha256": sha},
        ],
    }


def answer(status, server=None):
    return lambda url: (status, json.dumps({"server": server}).encode())


class Check(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bundle = os.path.join(folder.name, "b.mcpb")
        with open(self.bundle, "wb") as f:
            f.write(CONTENT)

    def refused(self, words, *args):
        with self.assertRaises(Problem) as cm:
            entry_script.check(*args)
        self.assertIn(words, str(cm.exception))

    def test_a_release_that_belongs_together_passes(self):
        self.assertEqual(entry_script.check(entry(), "v9.8.7", self.bundle), "9.8.7")

    def test_what_does_not_belong_together_is_refused(self):
        self.refused("version 9.8.7, the tag is v9.8.8", entry(), "v9.8.8", self.bundle)
        for tag in ("main", "9.8.7", "v9.8.7-rc.1", "v9.8.7\n", "v09.8.7"):
            with self.subTest(tag=tag):
                self.refused("not a release tag", entry(), tag, self.bundle)
        self.refused("server.json says", entry(sha="0" * 64), "v9.8.7", self.bundle)
        other = entry()
        other["packages"][1]["identifier"] = f"{entry_script.RELEASES}/v9.8.6/{entry_script.BUNDLE}"
        self.refused("does not name", other, "v9.8.7", self.bundle)
        self.refused("0 mcpb packages", {**entry(), "packages": []}, "v9.8.7", self.bundle)

    def test_this_repositorys_entry_has_the_shape_the_check_reads(self):
        real = entry_script.load_entry()
        self.assertRegex(entry_script.bundle_sha(real), r"^[0-9a-f]{64}$")
        with self.assertRaises(Problem) as cm:  # every check before the bundle's hash passes
            entry_script.check(real, "v" + real["version"], self.bundle)
        self.assertIn("has SHA-256", str(cm.exception))


class Listed(unittest.TestCase):
    def test_listed_and_not_listed(self):
        self.assertTrue(entry_script.is_listed(entry(), answer(200, entry())))
        self.assertFalse(entry_script.is_listed(entry(), answer(404)))

    def test_the_question_names_the_server_and_the_version(self):
        asked = []
        entry_script.is_listed(entry(), lambda url: asked.append(url) or (404, b""))
        self.assertEqual(
            asked, [entry_script.API + "/io.github.ivgenich%2Fcoach-mcp-for-garmin/versions/9.8.7"], "one name, escaped"
        )

    def test_an_unclear_answer_is_never_not_listed(self):
        for get in (
            answer(500),
            answer(429),
            answer(200),
            lambda url: (200, b"<html>"),
            answer(200, entry("9.8.6")),
            answer(200, entry(sha="0" * 64)),
        ):
            with self.assertRaises(Problem):
                entry_script.is_listed(entry(), get)

    def test_waiting_asks_again_and_gives_up(self):
        now = [0.0]
        answers = [answer(404), answer(502), answer(200, entry())]

        def get(url):
            return (answers.pop(0) if len(answers) > 1 else answers[0])(url)

        def sleep(seconds):
            now[0] += seconds

        entry_script.wait_listed(entry(), 60, get, sleep, lambda: now[0])
        self.assertEqual(now[0], 2 * entry_script.POLL_S)
        with self.assertRaises(Problem) as cm:
            entry_script.wait_listed(entry(), 30, answer(404), sleep, lambda: now[0])
        self.assertIn("does not list it", str(cm.exception))

    def test_the_command_writes_the_step_output(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "out")
            for found, status in (("true", True), ("false", False)):
                with (
                    mock.patch.object(entry_script, "is_listed", return_value=status),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(entry_script.main(["listed", "--output", path]), 0)
                with open(path, encoding="utf-8") as f:
                    self.assertEqual(f.read().splitlines()[-1], "listed=" + found)
            out = io.StringIO()
            with (
                mock.patch.object(entry_script, "is_listed", side_effect=Problem("no")),
                contextlib.redirect_stdout(out),
            ):
                self.assertEqual(entry_script.main(["listed", "--output", path]), 1)
            self.assertEqual(out.getvalue(), "::error::no\n")


class Workflow(unittest.TestCase):
    def setUp(self):
        self.jobs = release.jobs(WORKFLOW)
        self.job = "\n".join(self.jobs["publish"])

    def test_it_runs_on_a_published_release_and_by_hand_only(self):
        on = text.blocks(text.read(WORKFLOW), 0)["on"]
        self.assertEqual(on, ["  release:", "    types: [published]", "  workflow_dispatch:"])
        self.assertIn("    if: startsWith(github.ref, 'refs/tags/v') && !github.event.release.prerelease", self.job)

    def test_least_rights_behind_the_release_environment(self):
        self.assertEqual(list(self.jobs), ["publish"])
        self.assertEqual(text.blocks(text.read(WORKFLOW), 0)["permissions"], ["  contents: read"])
        rights = {k: v for k, v in release.permissions(self.jobs["publish"]).items() if not k.startswith("#")}
        self.assertEqual(rights, {"contents": "read", "id-token": "write"})
        self.assertIn("\n    environment: release\n", self.job)
        self.assertNotIn("secrets.", text.read(WORKFLOW))
        self.assertIn("persist-credentials: false", self.job)

    def test_actions_and_the_publisher_are_pinned(self):
        for use in release.uses(WORKFLOW):
            self.assertRegex(use, release.PINNED)
        code = text.read(WORKFLOW)
        self.assertRegex(code, r'(?m)^  PUBLISHER_VERSION: "\d+\.\d+\.\d+"$')
        self.assertRegex(code, r"(?m)^  PUBLISHER_SHA256: [0-9a-f]{64}$")
        self.assertLess(self.job.index("sha256sum -c -"), self.job.index("tar -xzf"), "checked before it is unpacked")

    def test_the_order_and_a_listed_version_is_left_alone(self):
        steps = release.steps(self.jobs["publish"])
        order = [
            "checkout@",
            "registry-entry.py check",
            "registry-entry.py listed --output",
            "sha256sum",
            "publish server.json",
            "--wait",
        ]
        self.assertEqual(len(steps), len(order))
        for step, words in zip(steps, order):
            self.assertIn(words, step)
        for step in steps[3:]:
            self.assertIn("if: steps.before.outputs.listed == 'false'", step)
        for step in steps:  # nothing from the event is pasted into a shell line
            self.assertNotRegex(re.sub(r"(?s)^.*?run: ", "", step) if "run: " in step else "", r"\$\{\{")


if __name__ == "__main__":
    unittest.main()
