"""Tests for scripts/ci-checks.py version, image-tags and identity."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_ci_checks_support import (
    IMAGE,
    ROOT,
    load,
    patch_cc,
)


class ImagePins(unittest.TestCase):
    """compose_image_pins: both compose files name the published images once, at one exact version."""

    def setUp(self):
        self.cc = load()
        self.compose = "services:\n  app:\n    image: ${COACH_IMAGE:-" + IMAGE + ":1.2.2}\n"
        self.history = "x-history-image: &history-image ${COACH_HISTORY_IMAGE:-" + IMAGE + "-history:1.2.2}\n"

    def test_the_repository_files_pass(self):
        version, problems = self.cc.repo_image_pins()
        self.assertEqual(problems, [])
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")

    def test_one_exact_version_in_both(self):
        self.assertEqual(self.cc.compose_image_pins(self.compose, self.history), ("1.2.2", []))
        version, problems = self.cc.compose_image_pins(self.compose, self.history.replace("1.2.2", "1.2.3"))
        self.assertEqual(version, "")
        self.assertIn("compose.yaml pins the image at 1.2.2 but compose.history.yaml at 1.2.3", problems[0])

    def test_latest_a_floating_tag_a_bare_name_or_no_variable_fail(self):
        for bad in (":latest}", ":1.2}", "}", ":1.2.2-rc.1}", ":1.2.2@sha256:" + "a" * 64 + "}"):
            with self.subTest(tag=bad):
                version, problems = self.cc.compose_image_pins(self.compose.replace(":1.2.2}", bad), self.history)
                self.assertEqual(version, "")
                self.assertIn("compose.yaml must name the published image once", problems[0])
        fixed = "services:\n  app:\n    image: " + IMAGE + ":1.2.2\n"  # COACH_IMAGE could not pin a digest
        self.assertTrue(self.cc.compose_image_pins(fixed, self.history)[1])
        twice = self.compose + "  other:\n    image: ghcr.io/someone/else:1\n"
        self.assertTrue(self.cc.compose_image_pins(twice, self.history)[1])
        # A comment may name the registry; only the file's own lines count.
        self.assertEqual(
            self.cc.compose_image_pins("# ghcr.io/x/y:latest\n" + self.compose, self.history), ("1.2.2", [])
        )


class Identity(unittest.TestCase):
    """identity: the release tag and its commit carry a GitHub noreply identity in UTC (release-image.yml)."""

    NOREPLY = "1+someone@users.noreply.github.com"
    PERSONAL = "someone@example.com"

    def setUp(self):
        self.cc = load()

    def test_a_clean_release_passes(self):
        commit = [self.NOREPLY, self.NOREPLY, "+0000", "+0000"]
        self.assertEqual(self.cc.identity_problems(commit, [f"<{self.NOREPLY}>", "+0000"], "v1.2.4"), [])

    def test_a_personal_address_or_a_local_offset_fails_without_echoing_the_address(self):
        cases = {
            "the commit's author is not": [self.PERSONAL, self.NOREPLY, "+0000", "+0000"],
            "the commit's committer is not": [self.NOREPLY, "noreply@github.com", "+0000", "+0000"],
            "the commit's author's date is not in UTC": [self.NOREPLY, self.NOREPLY, "+0200", "+0000"],
            "the commit's committer's date is not in UTC": [self.NOREPLY, self.NOREPLY, "+0000", "-0500"],
        }
        for want, commit in cases.items():
            with self.subTest(want=want):
                problems = self.cc.identity_problems(commit, [self.NOREPLY, "+0000"], "v1.2.4")
                self.assertEqual(len(problems), 2, problems)
                self.assertIn(want, problems[0])
                self.assertIn("build the release commit locally", problems[1])
                self.assertNotIn(self.PERSONAL, "\n".join(problems))
        ok = [self.NOREPLY, self.NOREPLY, "+0000", "+0000"]
        problems = self.cc.identity_problems(ok, [f"<{self.PERSONAL}>", "+0100"], "v1.2.4")
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("the tag v1.2.4's tagger is not a GitHub noreply address", problems[0])
        self.assertIn("the tag v1.2.4's tagger's date is not in UTC", problems[1])
        self.assertNotIn(self.PERSONAL, "\n".join(problems))

    def test_a_lightweight_tag_fails(self):
        problems = self.cc.identity_problems([self.NOREPLY, self.NOREPLY, "+0000", "+0000"], None, "v1.2.4")
        self.assertIn("the tag v1.2.4 is not an annotated tag", problems[0])

    def test_release_check_shares_the_rule(self):
        """ci-checks.py identity and release-check.py R6 read one rule, scripts/release_identity.py, and neither
        writes its own copy of the address or the offset."""
        rule = self.cc.is_noreply
        self.assertEqual(rule.__module__, "release_identity")
        self.assertTrue(rule(f"<{self.NOREPLY}>") and rule(self.NOREPLY.upper()))
        self.assertFalse(rule(self.PERSONAL))
        self.assertTrue(self.cc.is_utc(" +0000\n"))
        self.assertFalse(self.cc.is_utc("+0100"))
        for name in ("ci-checks.py", "release-check.py"):
            with open(os.path.join(ROOT, "scripts", name), encoding="utf-8") as f:
                code = f.read()
            with self.subTest(script=name):
                self.assertIn("from release_identity import", code)
                self.assertNotIn('NOREPLY = "', code)
                self.assertNotIn(".endswith(NOREPLY)", code)

    @unittest.skipUnless(shutil.which("git"), "needs git on PATH")
    def test_reads_the_commit_and_the_tag_from_git(self):
        with tempfile.TemporaryDirectory() as repo:
            env = {
                **os.environ,
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "TZ": "UTC",
                "GIT_AUTHOR_NAME": "a",
                "GIT_AUTHOR_EMAIL": self.NOREPLY,
                "GIT_AUTHOR_DATE": "2026-12-05T10:00:00+0000",
                "GIT_COMMITTER_NAME": "a",
                "GIT_COMMITTER_EMAIL": self.NOREPLY,
                "GIT_COMMITTER_DATE": "2026-12-05T10:00:00+0200",
            }

            def git(*args):
                return subprocess.run(
                    ["git", "-C", repo, *args], check=True, env=env, capture_output=True, text=True
                ).stdout.strip()

            git("init", "-q")
            git("commit", "-q", "--allow-empty", "-m", "Release 9.9.9")
            git("tag", "-a", "v9.9.9", "-m", "v9.9.9")
            git("tag", "v9.9.8")
            sha = git("rev-parse", "HEAD")
            with patch_cc(self.cc, "ROOT", repo):
                commit, tagger = self.cc.read_identity(sha, "v9.9.9")
                self.assertEqual(commit, [self.NOREPLY, self.NOREPLY, "+0000", "+0200"])
                self.assertEqual(tagger, [f"<{self.NOREPLY}>", "+0200"])
                self.assertEqual(self.cc.read_identity(sha, "v9.9.8")[1], None)
                self.assertEqual(len(self.cc.identity_problems(commit, tagger, "v9.9.9")), 3)


class PyprojectVersion(unittest.TestCase):
    """version: pyproject.toml's [project].version equals ext/version.py's VERSION."""

    def setUp(self):
        self.cc = load()

    def test_the_project_tables_version_is_read_and_no_other(self):
        read = self.cc.pyproject_version
        self.assertEqual(read('[project]\nname = "x"\nversion = "1.2.3"\n\n[tool.coverage.run]\n'), "1.2.3")
        self.assertEqual(read('[project]\nversion = "1.2.3"  # with ext/version.py\n'), "1.2.3")
        # Only the [project] table counts: not a version under another table, nor a commented-out one.
        self.assertIsNone(read('[project]\nname = "x"\n[tool.x]\nversion = "1.2.3"\n'))
        self.assertIsNone(read('[tool.x]\nversion = "9.9.9"\n'))
        self.assertIsNone(read('[project]\n# version = "1.2.3"\n'))
        self.assertIsNone(read('[project.urls]\nversion = "1.2.3"\n'))
        self.assertEqual(read('[tool.x]\nversion = "9.9.9"\n[project]\nversion = "1.2.3"\n'), "1.2.3")

    def test_a_different_or_missing_version_is_a_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pyproject.toml")
            with patch_cc(self.cc, "PYPROJECT", path):
                (problem,) = self.cc.pyproject_problems("1.2.3")
                self.assertIn("cannot read pyproject.toml", problem)
                for text, want in (
                    ('[project]\nversion = "1.2.2"\n', "is 1.2.2, ext/version.py's VERSION is 1.2.3"),
                    ('[project]\nname = "x"\n', "has no version"),
                ):
                    with self.subTest(text=text):
                        with open(path, "w", encoding="utf-8") as f:
                            f.write(text)
                        (problem,) = self.cc.pyproject_problems("1.2.3")
                        self.assertIn(want, problem)
                with open(path, "w", encoding="utf-8") as f:
                    f.write('[project]\nversion = "1.2.3"\n')
                self.assertEqual(self.cc.pyproject_problems("1.2.3"), [])

    def test_the_repository_keeps_them_equal(self):
        version, problem = self.cc.read_version()
        self.assertEqual(problem, "")
        self.assertEqual(self.cc.pyproject_problems(version), [])
        with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as f:
            text = f.read()
        # The local install's package (scripts/tests/test_packaging.py) needs Python 3.12 (garminconnect 0.3.22);
        # the tests and scripts still run on 3.10, and never install it.
        self.assertRegex(text, r'(?m)^requires-python = ">=3\.12"$')


class LocalInstallPins(unittest.TestCase):
    """version: the docs' uvx lines install one release tag, and on a tag push the tagged one."""

    def setUp(self):
        self.cc = load()

    def test_one_version_or_a_problem(self):
        line = "uvx --from git+https://github.com/ivgenich/coach-mcp-for-garmin@v{} coach-garmin"
        self.assertEqual(
            self.cc.local_install_pins({"a": line.format("1.4.1"), "b": line.format("1.4.1")}), ("1.4.1", [])
        )
        self.assertEqual(self.cc.local_install_pins({"a": "no line"}), ("", []))
        pinned, (problem,) = self.cc.local_install_pins({"a": line.format("1.4.1"), "b": line.format("1.4.0")})
        self.assertEqual(pinned, "")
        self.assertIn("a v1.4.1, b v1.4.0", problem)
        # The README's bundle link names the release too: it moves with the uvx lines.
        bundle = "https://github.com/ivgenich/coach-mcp-for-garmin/releases/download/v{}/coach-mcp-for-garmin.mcpb"
        both = {"a": line.format("1.4.1"), "b": bundle.format("1.4.1")}
        self.assertEqual(self.cc.local_install_pins(both), ("1.4.1", []))
        pinned, (problem,) = self.cc.local_install_pins({**both, "b": bundle.format("1.4.0")})
        self.assertEqual(pinned, "")
        self.assertIn("a v1.4.1, b v1.4.0", problem)

    def test_the_repository_names_one_and_a_tag_push_wants_it(self):
        pinned, problems = self.cc.repo_local_install_pins()
        self.assertEqual(problems, [])
        self.assertRegex(pinned, r"^\d+\.\d+\.\d+$")
        version, _ = self.cc.read_version()
        env = {"GITHUB_REF_TYPE": "tag", "GITHUB_REF_NAME": f"v{version}"}
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            patch_cc(self.cc, "repo_local_install_pins", return_value=("9.9.9", [])),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_version(mock.Mock(print=False))
        self.assertEqual(code, 1)
        self.assertIn(f"the docs' uvx lines install v9.9.9, not v{version}", out.getvalue())


class ServerJson(unittest.TestCase):
    """version: server.json (the MCP Registry entry) names the release's version and image; its texts agree with
    the server's serverInfo and with .env.example."""

    def setUp(self):
        self.cc = load()
        with open(os.path.join(ROOT, "server.json"), encoding="utf-8") as f:
            self.entry = json.load(f)

    def write(self, path, entry):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(entry, f)

    def test_a_different_version_or_image_is_a_problem(self):
        bundle = {
            "registryType": "mcpb",
            "identifier": self.cc.MCPB_URL.format(version="1.2.3"),
            "fileSha256": "a" * 64,
        }
        oci = {"registryType": "oci", "identifier": self.cc.IMAGE + ":1.2.3"}
        good = {"version": "1.2.3", "packages": [oci, bundle]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "server.json")
            with patch_cc(self.cc, "SERVER_JSON", path):
                (problem,) = self.cc.server_json_problems("1.2.3")
                self.assertIn("cannot read server.json", problem)
                with open(path, "w", encoding="utf-8") as f:
                    f.write("{")
                (problem,) = self.cc.server_json_problems("1.2.3")
                self.assertIn("cannot read server.json", problem)
                self.write(path, good)
                self.assertEqual(self.cc.server_json_problems("1.2.3"), [])
                for entry, want in (
                    ({**good, "version": "1.2.2"}, "server.json's version is 1.2.2"),
                    (
                        {**good, "packages": [{**oci, "identifier": self.cc.IMAGE + ":1.2.2"}, bundle]},
                        "it names " + self.cc.IMAGE + ":1.2.2",
                    ),
                    (
                        {**good, "packages": [{**oci, "identifier": self.cc.IMAGE + ":latest"}, bundle]},
                        ":latest",
                    ),
                    ({**good, "packages": [bundle]}, "OCI package, " + self.cc.IMAGE + ":1.2.3; it names none"),
                    ({**good, "packages": [oci, oci, bundle]}, "must name one OCI package"),
                    ({**good, "packages": [oci]}, "mcpb package, https://github.com/"),
                    ({**good, "packages": [oci, bundle, bundle]}, "must name one mcpb package"),
                    (
                        {**good, "packages": [oci, {**bundle, "identifier": self.cc.MCPB_URL.format(version="1.2.2")}]},
                        "/v1.2.2/coach-mcp-for-garmin.mcpb",
                    ),
                    ({**good, "packages": [oci, {**bundle, "fileSha256": "A" * 64}]}, "64 lowercase hex"),
                    ({**good, "packages": [oci, {k: v for k, v in bundle.items() if k != "fileSha256"}]}, "fileSha256"),
                ):
                    with self.subTest(want=want):
                        self.write(path, entry)
                        (problem,) = self.cc.server_json_problems("1.2.3")
                        self.assertIn(want, problem)

    def test_the_repository_keeps_it_equal(self):
        version, problem = self.cc.read_version()
        self.assertEqual(problem, "")
        self.assertEqual(self.cc.server_json_problems(version), [])

    def test_the_entry_matches_the_server(self):
        entry = self.entry
        self.assertTrue(entry["$schema"].startswith("https://static.modelcontextprotocol.io/schemas/"))
        self.assertRegex(entry["name"], r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$")
        self.assertLessEqual(len(entry["description"]), 100)
        with open(os.path.join(ROOT, "ext", "launch.py"), encoding="utf-8") as f:
            launch = f.read()
        constants = dict(re.findall(r'(?m)^(SERVER_TITLE|SERVER_URL) = "([^"]*)"$', launch))
        self.assertEqual(entry["title"], constants["SERVER_TITLE"])
        self.assertEqual(entry["websiteUrl"], constants["SERVER_URL"])
        self.assertEqual(entry["repository"], {"url": constants["SERVER_URL"], "source": "github"})
        self.assertEqual(entry["name"], "io.github." + constants["SERVER_URL"].split("github.com/", 1)[1])
        # Every person deploys their own server: there is no shared hosted one, so no remotes, only the image.
        self.assertNotIn("remotes", entry)

    def test_the_variables_are_the_servers(self):
        (package,) = [p for p in self.entry["packages"] if p["registryType"] == "oci"]
        env = {v["name"]: v for v in package["environmentVariables"]}
        with open(os.path.join(ROOT, ".env.example"), encoding="utf-8") as f:
            example = f.read()
        # .env.example's required settings are required here too, and every name here is a real setting.
        required = set(re.findall(r"(?m)^# Required\b(?:[^\n]*\n#[^\n]*)*\n([A-Z_]+)=", example))
        self.assertEqual(required, {"OWNER_SECRET", "GARMIN_AUTH", "REPORT_TZ"})
        for name, var in env.items():
            with self.subTest(name=name):
                self.assertRegex(example, r"(?m)^#? ?%s=" % name)
                if name in required:
                    self.assertTrue(var.get("isRequired"))
        self.assertLessEqual(required, set(env))
        # GARMIN_AUTH has no default: the server refuses to start without it (README, "Garmin modes").
        self.assertNotIn("default", env["GARMIN_AUTH"])
        self.assertEqual(env["GARMIN_AUTH"]["choices"], ["full", "key"])
        self.assertTrue(env["OWNER_SECRET"].get("isSecret"))
        self.assertNotIn("default", env["REPORT_TZ"])

    def test_the_bundle_entry_asks_what_its_manifest_asks(self):
        """The mcpb package: stdio, and the settings the bundle's manifest asks for (packaging/mcpb/manifest.json),
        with the same required and secret marks; GARMIN_AUTH as in the image's entry."""
        (package,) = [p for p in self.entry["packages"] if p["registryType"] == "mcpb"]
        self.assertEqual(package["transport"], {"type": "stdio"})
        self.assertIn("mcp", package["identifier"])
        with open(os.path.join(ROOT, "packaging", "mcpb", "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        users = manifest["user_config"]
        env = {v["name"]: v for v in package["environmentVariables"]}
        self.assertEqual(set(env), set(manifest["server"]["mcp_config"]["env"]))
        for name, var in env.items():
            with self.subTest(name=name):
                self.assertEqual(var["isRequired"], users[name.lower()]["required"])
                self.assertEqual(var.get("isSecret", False), users[name.lower()].get("sensitive", False))
        self.assertEqual(env["GARMIN_AUTH"]["choices"], ["full", "key"])
        self.assertNotIn("default", env["GARMIN_AUTH"])


class ImageTags(unittest.TestCase):
    """image_tags and release_problems: what a release tag publishes, and when it must not."""

    def setUp(self):
        self.cc = load()

    def test_latest_only_for_the_newest_release(self):
        tags = self.cc.image_tags
        self.assertEqual(tags("1.2.2", []), ["1.2.2", "1.2", "latest"])
        self.assertEqual(tags("1.2.2", ["v1.2.2", "v1.2.1", "v1.1.9", "v0.9.0"]), ["1.2.2", "1.2", "latest"])
        # A patch for an older line: its X.Y moves, latest stays on the newer release.
        self.assertEqual(tags("1.1.10", ["v1.1.9", "v1.2.2"]), ["1.1.10", "1.1"])
        # An out-of-order patch below the line's newest: only its own tag.
        self.assertEqual(tags("1.2.1", ["v1.2.2"]), ["1.2.1"])
        # Numbers, not text: 1.10.0 is newer than 1.9.0.
        self.assertEqual(tags("1.10.0", ["v1.9.0"]), ["1.10.0", "1.10", "latest"])
        self.assertEqual(tags("1.9.1", ["v1.10.0"]), ["1.9.1", "1.9"])

    def test_pre_release_and_foreign_tags_do_not_count(self):
        self.assertEqual(
            self.cc.image_tags("1.2.2", ["v1.3.0-rc.1", "v2.0.0-beta", "release-9", "v9", "1.2.9"]),
            ["1.2.2", "1.2", "latest"],
        )

    def test_a_tag_with_a_leading_zero_is_no_release(self):
        # v01.03.00 is not the release 1.3.0: it neither withholds latest nor may publish.
        self.assertEqual(
            self.cc.image_tags("1.2.2", ["v01.03.00", "v1.02.9", "v1.2.09", "v2.00.0"]), ["1.2.2", "1.2", "latest"]
        )
        self.assertEqual(self.cc.image_tags("1.2.2", ["v1.2.10", "v0.0.0", "v10.0.0"]), ["1.2.2"])
        for tag in ("v01.2.2", "v1.02.2", "v1.2.02", "v00.0.1"):
            with self.subTest(tag=tag):
                self.assertIn("is not vX.Y.Z", self.problems(tag, version=tag[1:], pinned=tag[1:])[0])
        self.assertEqual(
            self.problems("v0.0.1", version="0.0.1", pinned="0.0.1", changelog="## [0.0.1] - 2026-12-20\n"), []
        )

    def problems(self, tag, version="1.2.2", pinned="1.2.2", pins=(), changelog="## [1.2.2] - 2026-12-20\n"):
        return self.cc.release_problems(tag, version, pinned, list(pins), changelog)

    def test_a_release_tag_that_fits_passes(self):
        self.assertEqual(self.problems("v1.2.2"), [])

    def test_only_a_plain_version_tag_publishes(self):
        for tag in ("v1.2.2-rc.1", "v1.2", "1.2.2", "v1.2.2.1", "vlatest", "v1.2.2\n", ""):
            with self.subTest(tag=tag):
                problems = self.problems(tag)
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("is not vX.Y.Z", problems[0])

    def test_the_tag_must_be_the_version_everywhere(self):
        self.assertIn("the tag v1.2.3 is not v1.2.2", self.problems("v1.2.3")[0])
        self.assertIn(
            "the compose files pin the images at 1.2.1, not 1.2.2", self.problems("v1.2.2", pinned="1.2.1")[0]
        )
        self.assertEqual(
            self.problems("v1.2.2", pinned="", pins=["compose.yaml must name ..."]), ["compose.yaml must name ..."]
        )
        for changelog in ("", "## [1.2.2] - Unreleased\n", "## [Unreleased]\n## [1.2.1] - 2026-12-01\n"):
            with self.subTest(changelog=changelog):
                self.assertIn(
                    'CHANGELOG.md has no heading "## [1.2.2] - YYYY-MM-DD"',
                    self.problems("v1.2.2", changelog=changelog)[0],
                )

    def test_the_command_refuses_a_tag_that_is_not_this_version(self):
        # The repository as it is: any tag but v<ext/version.py> fails before a single image tag is printed.
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "output")
            r = subprocess.run(
                [
                    shutil.which("python3") or "python3",
                    "-B",
                    os.path.join(ROOT, "scripts", "ci-checks.py"),
                    "image-tags",
                    "--tag",
                    "v0.0.1",
                    "--output",
                    out,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("image-tags: FAIL", r.stdout)
            self.assertFalse(os.path.exists(out))
            # The dry run: the version only, no tag check, never "latest".
            r = subprocess.run(
                [
                    shutil.which("python3") or "python3",
                    "-B",
                    os.path.join(ROOT, "scripts", "ci-checks.py"),
                    "image-tags",
                    "--output",
                    out,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r.returncode, 0, r.stdout)
            with open(out, encoding="utf-8") as f:
                lines = f.read().splitlines()
            self.assertRegex(lines[0], r"^version=\d+\.\d+\.\d+$")
            self.assertEqual(lines[1], "tags=" + lines[0].split("=")[1])


if __name__ == "__main__":
    unittest.main()
