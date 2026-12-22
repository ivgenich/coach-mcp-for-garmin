"""Tests for scripts/release-check.py on temp git repositories.

A fake gitleaks is put first on PATH unless a test needs the real one. git
runs with the user's and the system's git config ignored. Fake data only.
"""

import contextlib
import io
import os
import re
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import livefakes

ALL_IDS = ["R1", "R2", "R3", "R4", "R6", "R7", "R8", "R9", "R10", "R11", "R12", "R13", "R14"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = livefakes.temp_dir(self)
        self.bin = os.path.join(self.tmp, "bin")
        livefakes.write_fake_gitleaks(self.bin, 0)
        self.repo = livefakes.good_repo(os.path.join(self.tmp, "repo"))
        self.deny = os.path.join(self.tmp, "denylist.txt")
        self.write_deny(["Jane Example", "jane@example.org"])

    def write_deny(self, entries):
        with open(self.deny, "w") as f:
            f.write("\n".join(entries) + "\n\n")

    def env(self, path=None):
        env = livefakes.git_env()
        env["PATH"] = (path if path is not None else self.bin) + os.pathsep + os.environ.get("PATH", "")
        return env

    def rc(self, *extra, deny=True, env=None, version="1.0.0"):
        args = ["--version", version, "--repo", self.repo.path] + (["--denylist", self.deny] if deny else [])
        before = self.repo.state()
        code, out = livefakes.run_script(
            livefakes.RELEASE_CHECK, args + list(extra), env=env or self.env(), timeout=120
        )
        self.assertEqual(self.repo.state(), before, "release-check changed the repository")
        return code, out

    def status(self, out, rid):
        m = re.search(rf"^(PASS|FAIL|SKIP|INFO) {rid} ", out, re.M)
        return m.group(1) if m else None

    def assertOnlyFails(self, out, *ids):
        for rid in ALL_IDS:
            want = "FAIL" if rid in ids else "PASS"
            self.assertEqual(self.status(out, rid), want, f"{rid}\n{out}")
        self.assertIn("RESULT: FAIL", out)


class GoodRepoTest(Base):
    def test_pass_then_tag(self):
        code, out = self.rc()
        self.assertEqual(code, 0, out)
        for rid in ALL_IDS:
            self.assertEqual(self.status(out, rid), "PASS", out)
        self.assertIn("PASS R1 version: ext/version.py VERSION is 1.0.0", out)
        self.assertRegex(out, r"(?m)^INFO R15 evals gate: report only: no full baseline is committed")
        self.assertIn(
            f'PASS R2 changelog: "## [Unreleased]" and "## [1.0.0] - {self.repo.head_utc_day()}" '
            "(the UTC date of HEAD's commit)",
            out,
        )
        self.assertRegex(out, r"PASS R3 git: on branch main, working tree clean, HEAD [0-9a-f]{7}\n")
        self.assertIn("PASS R4 tag: v1.0.0 does not exist yet", out)
        self.assertIn("INFO R5 remotes: 0 (this script never pushes)", out)
        self.assertIn(
            "PASS R6 identity: repo-local user.email is a GitHub noreply address; every author and "
            "committer email in 2 commits is one too; every date offset in the 2 commits of HEAD's "
            "history is +0000",
            out,
        )
        self.assertIn(
            "PASS R7 tracked files: .gitignore, LICENSE, README.md, CHANGELOG.md, SECURITY.md present; "
            "nothing of the forbidden kinds",
            out,
        )
        self.assertIn("PASS R8 secrets: gitleaks 8.30.1 found nothing in the HEAD tree or the history", out)
        self.assertIn(
            "PASS R9 personal details: 2 denylist entries, 0 hits in the HEAD tree, commit metadata and history", out
        )
        self.assertIn("PASS R10 modes: 3 scripts are executable in the index", out)
        self.assertRegex(
            out, r"PASS R14 bundle: server.json names the release's coach-mcp-for-garmin.mcpb, sha256 [0-9a-f]{64}\n"
        )
        self.assertTrue(out.rstrip().endswith("RESULT: PASS (ready to tag v1.0.0)"), out)
        code, out = self.rc("--expect-tag")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL R4 tag: v1.0.0 does not exist", out)
        self.repo.git("tag", "-a", "v1.0.0", "-m", "coach-mcp-for-garmin 1.0.0")
        code, out = self.rc()
        self.assertIn("FAIL R4 tag: v1.0.0 already exists", out)
        code, out = self.rc("--expect-tag")
        self.assertEqual(code, 0, out)
        self.assertIn("PASS R4 tag: v1.0.0 is annotated and points at HEAD", out)
        self.assertIn("RESULT: PASS (v1.0.0 is annotated on HEAD; ready to push the tag)", out)

    def test_lightweight_tag(self):
        self.repo.git("tag", "v1.0.0")
        code, out = self.rc("--expect-tag")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL R4 tag: v1.0.0 is a lightweight tag", out)

    def test_tag_on_other_commit(self):
        self.repo.git("tag", "-a", "v1.0.0", "-m", "x", "HEAD~1")
        code, out = self.rc("--expect-tag")
        self.assertIn("FAIL R4 tag: v1.0.0 does not point at HEAD", out)

    def test_no_denylist_not_ready(self):
        code, out = self.rc(deny=False)
        self.assertEqual(code, 1, out)
        self.assertIn("SKIP R9 personal details: no --denylist given (run it before tagging)", out)
        self.assertIn("RESULT: NOT READY", out)

    def test_bad_version_arg(self):
        code, out = self.rc(version="1.0")
        self.assertEqual(code, 2, out)


class FailureTest(Base):
    def test_version_mismatch(self):
        code, out = self.rc(version="1.0.1")
        self.assertIn("FAIL R1 version: ext/version.py VERSION is 1.0.0, not 1.0.1", out)
        self.assertEqual(self.status(out, "R2"), "FAIL")

    def test_version_file_forms(self):
        cases = [
            ('"""Version."""\nVERSION = "1.0.0"\n', "PASS"),
            ('raise SystemExit("imported")\nVERSION = "1.0.0"\n', "PASS"),
            ('VERSION = "1.0.0"\nVERSION = "1.0.0"\n', "FAIL"),
            ("VERSION = 100\n", "FAIL"),
            ('VERSION = "1.0"\n', "FAIL"),
            ("X = 1\n", "FAIL"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.repo.write("ext/version.py", text)
                self.repo.commit("v")
                self.repo.sync_changelog()
                code, out = self.rc()
                self.assertEqual(self.status(out, "R1"), want, out)
                self.assertNotIn("imported", out)

    def test_changelog(self):
        day = self.repo.head_utc_day()
        cases = [
            (f"# Changelog\n\n## [1.0.0] - {day}\n", 'no line "## [Unreleased]"'),
            ("## [Unreleased]\n\n## [1.0.0] - 2000-01-02\n", "has the date 2000-01-02, not"),
            (f"## [Unreleased]\n\n## [1.0.0] - {day} [YANKED]\n", "[YANKED]"),
            (f"## [Unreleased]\n\n## [0.9.0] - {day}\n## [1.0.0] - {day}\n", "is not"),
            ("## [Unreleased]\n", "no release heading"),
        ]
        for text, needle in cases:
            with self.subTest(needle=needle):
                self.repo.write("CHANGELOG.md", text)
                self.repo.commit("c")
                text = text.replace(day, self.repo.head_utc_day())
                self.repo.write("CHANGELOG.md", text)
                self.repo.git("commit", "-q", "-a", "--amend", "--no-edit", "--allow-empty")
                code, out = self.rc()
                self.assertEqual(self.status(out, "R2"), "FAIL", out)
                self.assertIn(needle, out)

    def test_dirty_tree_and_branch(self):
        self.repo.write("new.txt", "x\n")
        code, out = self.rc()
        self.assertIn("FAIL R3 git: 1 uncommitted or untracked paths", out)
        self.repo.remove("new.txt")
        self.repo.git("checkout", "-q", "-b", "other")
        code, out = self.rc()
        self.assertIn("FAIL R3 git: not on branch main", out)

    def test_remote_branch_email_ignored(self):
        # A remote-tracking branch (Dependabot's, committed by GitHub) is not released as it is.
        base = self.repo.git("rev-parse", "HEAD").strip()
        self.repo.git("checkout", "-q", "-b", "bot")
        self.repo.write("bot.txt", "b\n")
        self.repo.commit("bot", env={"GIT_COMMITTER_EMAIL": "bot@example.net"})
        bot = self.repo.git("rev-parse", "HEAD").strip()
        self.repo.git("checkout", "-q", "main")
        self.repo.git("branch", "-q", "-D", "bot")
        self.repo.git("update-ref", "refs/remotes/origin/bot", bot)
        self.assertEqual(self.repo.git("rev-parse", "HEAD").strip(), base)
        code, out = self.rc()
        self.assertEqual(self.status(out, "R6"), "PASS", out)

    def test_non_noreply_email(self):
        self.repo.write("a.txt", "a\n")
        self.repo.commit("a", env={"GIT_AUTHOR_EMAIL": "person@example.net"})
        code, out = self.rc()
        self.assertIn("FAIL R6 identity: 1 of 3 commits carry an email that is not a GitHub noreply address", out)
        self.assertNotIn("person@example.net", out)
        self.repo.git("config", "--local", "user.email", "person@example.net")
        code, out = self.rc()
        self.assertIn("repo-local user.email is not a GitHub noreply address", out)
        self.assertNotIn("person@example.net", out)

    def test_forbidden_files(self):
        for rel in (
            ".env",
            "x.sqlite",
            "__pycache__/a.pyc",
            "tunnel.env",
            "prod.env",
            "garmin_tokens.base64",
            "garmin-key/token.json",
            ".env.local",
            "deep/tokens/x.json",
            "a.token",
            ".DS_Store",
        ):
            with self.subTest(rel=rel):
                repo = livefakes.good_repo(os.path.join(self.tmp, "r-" + str(abs(hash(rel)))))
                repo.write(rel, "fake\n")
                repo.git("add", "-f", rel)
                repo.git("commit", "-q", "-m", "add")
                repo.sync_changelog()
                self.repo = repo
                code, out = self.rc()
                self.assertEqual(self.status(out, "R7"), "FAIL", out)
                self.assertIn(rel, out)

    def test_claude_local_settings(self):
        # Claude Code's per-person settings, at any depth; a shared .claude/settings.json is fine.
        for rel in (".claude/settings.local.json", "ext/.claude/settings.local.json"):
            with self.subTest(rel=rel):
                repo = livefakes.good_repo(os.path.join(self.tmp, "r-" + str(abs(hash(rel)))))
                repo.write(rel, "{}\n")
                repo.write(".claude/settings.json", "{}\n")
                repo.git("add", "-f", rel, ".claude/settings.json")
                repo.git("commit", "-q", "-m", "add")
                repo.sync_changelog()
                self.repo = repo
                code, out = self.rc()
                self.assertEqual(self.status(out, "R7"), "FAIL", out)
                self.assertIn("1 of the forbidden kinds: " + rel, out)
                self.assertNotIn(".claude/settings.json", out)

    def test_gitlink(self):
        # A nested repository or a submodule (mode 160000): `git add` of an agent worktree records one, and
        # the tree then points at a commit nobody can fetch.
        nested = livefakes.GitRepo(os.path.join(self.repo.path, ".claude", "worktrees", "agent-x"))
        nested.write("x.txt", "fake\n")
        nested.commit("nested")
        self.repo.git("add", ".claude/worktrees/agent-x")
        self.repo.commit("gitlink")
        self.repo.sync_changelog()
        self.assertIn("160000 ", self.repo.git("ls-files", "-s", ".claude"))
        code, out = self.rc()
        self.assertIn("1 gitlinks (a submodule or a nested repository, mode 160000): .claude/worktrees/agent-x", out)
        self.assertOnlyFails(out, "R7")

    def test_env_example_and_missing_required(self):
        code, out = self.rc()
        self.assertEqual(self.status(out, "R7"), "PASS")  # .env.example is tracked in good_repo
        self.repo.git("rm", "-q", "SECURITY.md")
        self.repo.commit("rm")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R7 tracked files: missing SECURITY.md", out)

    def test_the_compose_files_name_this_releases_images(self):
        image = "ghcr.io/ivgenich/coach-mcp-for-garmin"

        def write(app="1.0.0", history="1.0.0"):
            self.repo.write(
                "compose.yaml",
                "# ghcr.io/in/a-comment:latest\nservices:\n  app:\n    image: ${COACH_IMAGE:-%s:%s}\n" % (image, app),
            )
            self.repo.write(
                "compose.history.yaml",
                "x-history-image: &history-image ${COACH_HISTORY_IMAGE:-%s-history:%s}\n" % (image, history),
            )
            self.repo.commit("compose")
            self.repo.sync_changelog()
            return self.rc()

        code, out = self.rc()
        self.assertIn("PASS R11 images: compose.yaml and compose.history.yaml name the published images at 1.0.0", out)
        code, out = write()
        self.assertEqual(code, 0, out)
        self.assertIn("PASS R11 images: compose.yaml and compose.history.yaml name the published images at 1.0.0", out)
        code, out = write(app="0.9.9")
        self.assertIn(
            "FAIL R11 images: compose.yaml names %s:0.9.9, not ${COACH_IMAGE:-%s:1.0.0}" % (image, image), out
        )
        self.assertOnlyFails(out, "R11")
        for bad in ("latest", "1.0", "1.0.0-rc.1"):
            with self.subTest(history=bad):
                code, out = write(history=bad)
                self.assertIn("FAIL R11 images: compose.history.yaml names %s-history:%s" % (image, bad), out)
                self.assertOnlyFails(out, "R11")
        # A fixed name is refused too: COACH_IMAGE must be able to pin a digest.
        self.repo.write("compose.yaml", "services:\n  app:\n    image: %s:1.0.0\n" % image)
        self.repo.write("compose.history.yaml", "x: ${COACH_HISTORY_IMAGE:-%s-history:1.0.0}\n" % image)
        self.repo.commit("fixed")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertOnlyFails(out, "R11")

    def test_a_missing_compose_file_fails(self):
        # A moved or renamed compose file would otherwise be released with its image never looked at (scan V3-N03).
        self.repo.git("rm", "-q", "compose.history.yaml")
        self.repo.commit("rm")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R11 images: compose.history.yaml is not in the HEAD tree", out)
        self.assertOnlyFails(out, "R11")
        self.repo.git("rm", "-q", "compose.yaml")
        self.repo.commit("rm")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn(
            "FAIL R11 images: compose.yaml is not in the HEAD tree; compose.history.yaml is not in the HEAD tree", out
        )
        self.assertOnlyFails(out, "R11")

    def test_a_missing_template_fails(self):
        self.repo.git("rm", "-q", "deploy/railway/TEMPLATES.md")
        self.repo.commit("rm")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R12 templates: deploy/railway/TEMPLATES.md is not in the HEAD tree", out)
        self.assertOnlyFails(out, "R12")

    def test_script_mode(self):
        self.repo.write("scripts/new.sh", "#!/bin/sh\n", 0o644)
        self.repo.commit("s")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R10 modes: 1 scripts are not executable in the index: scripts/new.sh", out)
        self.assertOnlyFails(out, "R10")


class CommitIdTest(Base):
    """R13: a tracked file names only commits of HEAD's history. A branch commit id does not survive the squash
    (scan finding 9 of 1.2.4: docs/evals.md's before/after procedure named one)."""

    def branch_commit(self):
        self.repo.git("checkout", "-q", "-b", "feature")
        # R13 reads a word as a commit id only with a letter and a digit in it (HEX_WORD_RE), so an id whose
        # first 7 characters are all digits (about 1 in 25) would never be found: commit again until it has both.
        for n in range(50):
            self.repo.write("feature.txt", f"x{n}\n")
            self.repo.commit("feature")
            sha = self.repo.git("rev-parse", "HEAD").strip()
            if re.search(r"[a-f]", sha[:7]) and re.search(r"[0-9]", sha[:7]):
                break
        self.repo.git("checkout", "-q", "main")
        return sha

    def test_a_branch_commit_id_fails_and_a_release_commit_id_passes(self):
        branch = self.branch_commit()
        released = self.repo.git("rev-parse", "HEAD~1").strip()
        self.repo.write("docs/evals.md", f"# Evals\n\nRun before on `{branch[:7]}` and after.\n")
        # Outside ext/: a change there changes the .mcpb bundle, which R14 checks.
        self.repo.write(
            "lab/notes.py",
            f"# fixed after {released[:9]} (the release before)\n"
            "UUID = '0f8fad5b-d9cb-469f-a165-70867728950e'  # not a commit here\n"
            f"PIN = '{'ab' * 32}'  # a sha256, too long to be an id\n",
        )
        self.repo.commit("docs")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn(
            f"FAIL R13 commit ids: 1 tracked line names a commit outside HEAD's history (a branch "
            f"commit id does not survive the squash; name the release or describe the change): "
            f"docs/evals.md:3 ({branch[:7]})",
            out,
        )
        self.assertOnlyFails(out, "R13")
        self.repo.write("docs/evals.md", "# Evals\n\nRun before on the v0.9.0 tag and after.\n")
        self.repo.commit("docs")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertEqual(code, 0, out)
        self.assertIn("PASS R13 commit ids: every commit id a tracked file names is in HEAD's history", out)


class KnownWebMergeTest(Base):
    """R6 exempts exactly the commits in KNOWN_WEB_MERGES, by full id, and nothing else."""

    WEB_MERGE = "61e69215e49dc451c275cfd652b9dfca521cc0b8"
    API_MERGE = "c952cad9f25ff199a44b95340d6b5b885cf4caa3"

    def setUp(self):
        super().setUp()
        self.mod = load_release_check()

    def test_set_holds_only_the_release_1_2_0_and_1_2_3_merges(self):
        self.assertEqual(self.mod.KNOWN_WEB_MERGES, frozenset({self.WEB_MERGE, self.API_MERGE}))

    def test_count_bad_mail(self):
        ok = "a@users.noreply.github.com"
        person = "person@example.net"
        other = "f" * 40
        count = self.mod.count_bad_mail
        self.assertEqual(count([f"{self.WEB_MERGE}\0{person}\0{person}"]), 0)
        self.assertEqual(count([f"{other}\0{person}\0{ok}"]), 1)
        self.assertEqual(count([f"{other}\0{ok}\0{person}"]), 1)
        self.assertEqual(count([f"{other}\0{ok}\0{ok}"]), 0)
        # A short id or a prefix of the exempt id is not the exempt commit.
        self.assertEqual(count([f"{self.WEB_MERGE[:7]}\0{person}\0{person}"]), 1)
        self.assertEqual(count([f"{self.WEB_MERGE}\0{person}\0{person}", f"{other}\0{person}\0{person}"]), 1)

    def r6_in_process(self, known):
        args = ["--version", "1.0.0", "--repo", self.repo.path, "--denylist", self.deny]
        buf = io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env(), clear=True),
            mock.patch.object(self.mod, "KNOWN_WEB_MERGES", frozenset(known)),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            try:
                self.mod.main(args)
            except SystemExit:
                pass
        return buf.getvalue()

    def test_exempt_commit_passes_and_others_fail(self):
        self.repo.write("web.txt", "w\n")
        self.repo.commit(
            "web merge", env={"GIT_AUTHOR_EMAIL": "person@example.net", "GIT_COMMITTER_EMAIL": "person@example.net"}
        )
        web = self.repo.git("rev-parse", "HEAD").strip()
        out = self.r6_in_process({web})
        self.assertEqual(self.status(out, "R6"), "PASS", out)
        out = self.r6_in_process(set())
        self.assertIn("FAIL R6 identity: 1 of 3 commits carry an email", out)
        # The same address on another commit still fails while the first one stays exempt.
        self.repo.write("again.txt", "a\n")
        self.repo.commit("again", env={"GIT_AUTHOR_EMAIL": "person@example.net"})
        out = self.r6_in_process({web})
        self.assertIn("FAIL R6 identity: 1 of 4 commits carry an email", out)
        self.assertNotIn("person@example.net", out)

    def test_r9_skips_only_the_identity_of_an_exempt_commit(self):
        person = {
            "GIT_AUTHOR_NAME": "Person Example",
            "GIT_AUTHOR_EMAIL": "person@example.net",
            "GIT_COMMITTER_NAME": "Person Example",
            "GIT_COMMITTER_EMAIL": "person@example.net",
        }
        self.write_deny(["person@example.net", "Person Example", "Zq Secret Word"])
        self.repo.write("web.txt", "w\n")
        self.repo.commit("web merge", env=person)
        web = self.repo.git("rev-parse", "HEAD").strip()
        out = self.r6_in_process({web})
        self.assertEqual(self.status(out, "R9"), "PASS", out)
        out = self.r6_in_process(set())
        self.assertIn(
            "FAIL R9 personal details: entry #1 found in commit metadata; entry #2 found in commit metadata", out
        )
        # The exempt commit's message and diff are still read.
        self.repo.write("web2.txt", "Zq Secret Word\n")
        self.repo.commit("web merge 2, thanks Person Example", env=person)
        web2 = self.repo.git("rev-parse", "HEAD").strip()
        out = self.r6_in_process({web, web2})
        self.assertIn("FAIL R9 personal details: entry #2 found in commit metadata; entry #3 found in", out)
        # The same identity on a commit that is not exempt still fails.
        self.repo.remove("web2.txt")
        self.repo.commit("again", env=person)
        out = self.r6_in_process({web, web2})
        self.assertIn("entry #1 found in commit metadata", out)
        for value in ("person@example.net", "person example", "zq secret word"):
            self.assertNotIn(value, out.lower())


class DateTest(Base):
    def test_utc_day_not_local_day(self):
        when = "2026-11-18T05:00:00+14:00"
        self.repo.write("CHANGELOG.md", "## [Unreleased]\n\n## [1.0.0] - 2026-11-17\n")
        self.repo.commit("late", env={"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
        code, out = self.rc()
        self.assertEqual(self.status(out, "R2"), "PASS", out)
        self.assertIn(
            "FAIL R6 identity: 1 of 3 commits of HEAD's history carry a local time zone offset; commit with TZ=UTC", out
        )
        self.assertNotIn("+1400", out)
        self.repo.write("CHANGELOG.md", "## [Unreleased]\n\n## [1.0.0] - 2026-11-18\n")
        self.repo.git(
            "commit", "-q", "-a", "--amend", "--no-edit", env={"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
        )
        code, out = self.rc()
        self.assertEqual(self.status(out, "R2"), "FAIL", out)

    def test_local_zone_commit_and_tag(self):
        self.repo.write("a.txt", "a\n")
        self.repo.commit("tokyo", env={"TZ": "Asia/Tokyo"})
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn(
            "FAIL R6 identity: 1 of 4 commits of HEAD's history carry a local time zone offset; commit with TZ=UTC", out
        )
        self.assertNotIn("+0900", out)

    def test_tag_zone_and_tagger(self):
        self.repo.git("tag", "-a", "v1.0.0", "-m", "x", env={"TZ": "Asia/Tokyo"})
        code, out = self.rc("--expect-tag")
        self.assertIn("the tag carries a local time zone offset; tag with TZ=UTC", out)
        self.assertEqual(code, 1)
        self.repo.git("tag", "-d", "v1.0.0")
        self.repo.git("tag", "-a", "v1.0.0", "-m", "x", env={"GIT_COMMITTER_EMAIL": "tagger@example.net"})
        code, out = self.rc("--expect-tag")
        self.assertIn("the tag's tagger email is not a GitHub noreply address", out)
        self.assertNotIn("tagger@example.net", out)


class OffsetScopeTest(Base):
    """Offsets are checked only after the newest release tag, or after --since / the baseline."""

    def old_local_commit(self):
        self.repo.write("old.txt", "old\n")
        self.repo.commit("old local", env={"TZ": "Asia/Tokyo"})

    def test_only_commits_after_the_previous_tag(self):
        self.old_local_commit()
        self.repo.git("tag", "-a", "v0.9.0", "-m", "0.9.0")
        self.repo.write("new.txt", "new\n")
        self.repo.commit("new")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertEqual(code, 0, out)
        self.assertRegex(
            out,
            r"PASS R6 identity: .* every date offset in the [12] commits since v0\.9\.0 is "
            r"\+0000\n",
        )
        # the release tag itself is not the previous tag
        self.repo.git("tag", "-a", "v1.0.0", "-m", "1.0.0")
        code, out = self.rc("--expect-tag")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"since v0\.9\.0 is \+0000; the tag's tagger too\n")
        self.repo.git("tag", "-d", "v1.0.0")
        self.repo.write("late.txt", "late\n")
        self.repo.commit("late local", env={"TZ": "Asia/Tokyo"})
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertRegex(out, r"FAIL R6 identity: 1 of [23] commits since v0\.9\.0 carry a local time zone offset")
        self.assertOnlyFails(out, "R6")

    def test_since_commit(self):
        self.old_local_commit()
        base = self.repo.git("rev-parse", "HEAD").strip()
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertEqual(self.status(out, "R6"), "FAIL", out)
        code, out = self.rc("--since", base)
        self.assertEqual(code, 0, out)
        self.assertIn(f"commits after commit {base[:7]} is +0000", out)
        code, out = self.rc("--since", base + "^")
        self.assertEqual(self.status(out, "R6"), "FAIL", out)

    def test_bad_since(self):
        for since in ("0" * 40, "--all", "no-such-ref"):
            with self.subTest(since=since):
                code, out = self.rc(f"--since={since}")
                self.assertEqual(code, 2, out)
                self.assertIn("release-check: --since is not a commit in HEAD's history", out)

    def test_baseline_is_a_full_commit_id(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("release_check", livefakes.RELEASE_CHECK)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertRegex(mod.BASELINE, r"^[0-9a-f]{40}$")


class DenylistTest(Base):
    def test_hits(self):
        secret_name = "Zq" + "Example Person"
        self.write_deny(["other entry", secret_name.upper()])
        # in the HEAD tree
        self.repo.write("README.md", f"# test\nby {secret_name}\n")
        self.repo.commit("readme")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R9 personal details: entry #2 found in README.md (HEAD tree)", out)
        self.assertNotIn(secret_name.lower(), out.lower())
        # only in history
        self.repo.write("README.md", "# test\n")
        self.repo.commit("clean")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R9 personal details: entry #2 found in history", out)
        self.assertNotIn(secret_name.lower(), out.lower())

    def test_commit_message_and_file_name(self):
        name = "Zq" + "Hidden Name"
        self.write_deny([name])
        self.repo.write("x.txt", "x\n")
        self.repo.commit(f"thanks {name}")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R9 personal details: entry #1 found in commit metadata", out)
        self.assertNotIn(name.lower(), out.lower())
        self.write_deny(["zqfile"])
        self.repo.write("docs/zqfile.md", "x\n")
        self.repo.commit("f")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("entry #1 found in a file name (HEAD tree)", out)
        self.assertNotIn("zqfile", out.lower())

    def test_denylist_inside_repo(self):
        inside = os.path.join(self.repo.path, "deny.txt")
        with open(inside, "w") as f:
            f.write("x\n")
        code, out = livefakes.run_script(
            livefakes.RELEASE_CHECK,
            ["--version", "1.0.0", "--repo", self.repo.path, "--denylist", inside],
            env=self.env(),
        )
        self.assertEqual(code, 2, out)
        self.assertIn("release-check: keep the denylist outside the repository", out)

    def test_noreply_address_no_hit(self):
        self.write_deny(["Jane Example", "someone-else"])
        code, out = self.rc()
        self.assertEqual(self.status(out, "R9"), "PASS", out)


class HistoryOkTest(Base):
    """A denylist line `history-ok:VALUE`: a value that an old release's commits hold (and the next release
    removed) passes; a new copy after the previous release tag fails, as an unmarked entry fails on any copy."""

    def setUp(self):
        super().setUp()
        self.value = "Zq" + "Old Device 7"
        self.repo.write("old_test.py", f"DEVICE = {self.value!r}\n")
        self.repo.commit("old release")
        self.old = self.repo.git("rev-parse", "HEAD").strip()
        self.repo.git("tag", "-a", "v0.9.0", "-m", "0.9.0")
        self.repo.write("old_test.py", "DEVICE = 'made-up'\n")  # the removal's diff holds the value too
        self.repo.commit("made-up values")
        self.repo.git("tag", "-a", "v0.9.1", "-m", "0.9.1")
        self.repo.write("new.txt", "new\n")
        self.repo.commit("new work")
        self.repo.sync_changelog()
        self.write_deny(["Jane Example", "history-ok:" + self.value.upper()])

    def r9(self, *extra):
        code, out = self.rc(*extra)
        self.assertNotIn(self.value.lower(), out.lower())
        return code, out

    def test_the_old_tagged_copy_passes_and_an_unmarked_entry_still_fails(self):
        code, out = self.r9()
        self.assertEqual(code, 0, out)
        self.assertIn(
            "PASS R9 personal details: 2 denylist entries, 0 hits in the HEAD tree, commit metadata and "
            "history (1 history-ok: searched only in the commits since v0.9.1)",
            out,
        )
        self.write_deny(["Jane Example", self.value])
        code, out = self.r9()
        self.assertIn("FAIL R9 personal details: entry #2 found in history", out)
        self.assertOnlyFails(out, "R9")

    def test_a_new_copy_in_the_head_tree_or_a_later_commit_fails(self):
        self.repo.write("docs/again.md", f"device {self.value}\n")
        self.repo.commit("again")
        self.repo.sync_changelog()
        code, out = self.r9()
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in docs/again.md (HEAD tree)", out)
        self.assertOnlyFails(out, "R9")
        self.repo.remove("docs/again.md")  # gone from the tree, still in a commit after v0.9.1
        self.repo.commit("gone")
        self.repo.sync_changelog()
        code, out = self.r9()
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in history", out)
        self.assertOnlyFails(out, "R9")

    def test_a_new_copy_on_another_branch_or_in_metadata_fails(self):
        self.repo.git("checkout", "-q", "-b", "side")
        self.repo.write("side.txt", f"{self.value}\n")
        self.repo.commit("side work")
        self.repo.git("checkout", "-q", "main")
        code, out = self.r9()
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in history", out)
        self.repo.git("branch", "-q", "-D", "side")
        self.assertEqual(self.r9()[0], 0)
        self.repo.git("tag", "-a", "v0.9.2", "-m", f"thanks {self.value}")
        code, out = self.r9()
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in tag metadata", out)
        self.repo.git("tag", "-d", "v0.9.2")
        self.repo.git("commit", "-q", "--allow-empty", "-m", f"about {self.value}")
        self.repo.sync_changelog()
        code, out = self.r9()
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in commit metadata", out)

    def test_the_scope_is_the_previous_tag_or_since_else_the_whole_history(self):
        code, out = self.r9("--since", self.old + "^")
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in history", out)
        code, out = self.r9("--since", self.old)
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in history", out)  # the removal
        code, out = self.r9("--since", self.repo.git("rev-parse", "v0.9.1^{commit}").strip())
        self.assertEqual(self.status(out, "R9"), "PASS", out)
        for t in ("v0.9.0", "v0.9.1"):
            self.repo.git("tag", "-d", t)
        code, out = self.r9()  # no release tag and no baseline here: the whole history
        self.assertIn("FAIL R9 personal details: entry #2 (history-ok) found in history", out)

    def test_a_prefix_with_no_value_is_refused(self):
        self.write_deny(["Jane Example", "history-ok:   "])
        code, out = self.rc()
        self.assertEqual(code, 2, out)
        self.assertIn("release-check: denylist entry #2 has nothing after history-ok:", out)

    def test_a_prefix_written_another_way_is_refused(self):
        """Read as a plain value, `History-OK:VALUE` would never match anything, and R9 would pass without looking
        for VALUE at all."""
        for line in ("History-OK:" + self.value, "history ok:" + self.value, "historyok: " + self.value):
            with self.subTest(n=len(line)):
                self.write_deny(["Jane Example", line])
                code, out = self.r9()
                self.assertEqual(code, 2, out)
                self.assertIn(
                    "release-check: denylist entry #2 starts like history-ok: but not exactly: write the "
                    "prefix as history-ok:",
                    out,
                )


class GitleaksTest(Base):
    def test_missing(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        git_dir = os.path.dirname(shutil.which("git"))
        code, out = self.rc(env=self.env(path=empty + os.pathsep + git_dir) | {"PATH": empty + os.pathsep + git_dir})
        self.assertIn("FAIL R8 secrets: gitleaks is not installed (brew install gitleaks)", out)
        self.assertOnlyFails(out, "R8")

    def test_finding(self):
        planted = "AKIA" + "Z" * 16
        livefakes.write_fake_gitleaks(
            self.bin, 1, {"RuleID": "aws-access-token", "File": "x.txt", "Secret": planted, "Match": planted}
        )
        code, out = self.rc()
        self.assertIn("FAIL R8 secrets: gitleaks found something (", out)
        self.assertIn("aws-access-token in x.txt", out)
        self.assertNotIn(planted, out)
        self.assertEqual(code, 1)

    def test_real_gitleaks(self):
        exe = shutil.which("gitleaks")
        if exe is None or exe.startswith(self.tmp):
            if livefakes.require_upstream():
                self.fail("needs gitleaks on PATH (REQUIRE_UPSTREAM=1)")
            self.skipTest("needs gitleaks on PATH")
        code, out = self.rc(env=self.env(path=os.path.dirname(exe)))
        self.assertEqual(self.status(out, "R8"), "PASS", out)
        self.assertEqual(code, 0, out)


def load_release_check():
    import importlib.util

    spec = importlib.util.spec_from_file_location("release_check", livefakes.RELEASE_CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RENDER_OK = """services:
  - type: web
    runtime: image
    image:
      url: ghcr.io/ivgenich/coach-mcp-for-garmin:1.0.0
    envVars:
      - key: GARMIN_AUTH
        value: full
      - key: OWNER_SECRET
        generateValue: true
"""
FLY_OK = '[build]\n  image = "ghcr.io/ivgenich/coach-mcp-for-garmin:1.0.0"\n[env]\n  GARMIN_AUTH = "full"\n'
COOLIFY_OK = """services:
  app:
    image: ghcr.io/ivgenich/coach-mcp-for-garmin:1.0.0
    environment:
      OWNER_SECRET: ${SERVICE_PASSWORD_64_OWNERSECRET}
      EDGE_CLIENT_IP_HEADER: X-Real-IP
"""
RAILWAY_OK = """Image `ghcr.io/ivgenich/coach-mcp-for-garmin:1.0.0`.

| Variable | Value | Notes |
|---|---|---|
| `GARMIN_AUTH` | `full` | |
| `OWNER_SECRET` | `${{secret(48, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")}}` | |
| `HISTORY_TOKEN_KEY` | `${{app.HISTORY_TOKEN_KEY}}` | |
"""
GOOD = {
    "render.yaml": RENDER_OK,
    "fly.toml": FLY_OK,
    "deploy/coolify/compose.yaml": COOLIFY_OK,
    "deploy/railway/TEMPLATES.md": RAILWAY_OK,
}


class TemplateTest(unittest.TestCase):
    """R12: the deploy templates name the release's image and set nothing a template must not set."""

    def setUp(self):
        self.rc = load_release_check()

    def problems(self, rel, text, version="1.0.0"):
        return self.rc.template_problems(rel, text, version)

    def test_good_templates_pass(self):
        for rel, text in GOOD.items():
            with self.subTest(rel=rel):
                self.assertEqual(self.problems(rel, text), [])

    def test_the_image_version(self):
        for rel, text in GOOD.items():
            with self.subTest(rel=rel):
                self.assertEqual(self.problems(rel, text, "1.0.1"), [f"{rel} names the image at 1.0.0, not 1.0.1"])
                for tag in ("latest", "1.0"):
                    self.assertEqual(
                        self.problems(rel, text.replace(":1.0.0", ":" + tag)),
                        [f"{rel} names the image at {tag}, not 1.0.0"],
                    )
                self.assertEqual(
                    self.problems(rel, text.replace(":1.0.0", "")), [f"{rel} names the image at (no tag), not 1.0.0"]
                )

    def test_forbidden_settings(self):
        rows = {
            "render.yaml": "      - key: {name}\n        value: x\n",
            "fly.toml": '  {name} = "x"\n',
            "deploy/coolify/compose.yaml": "      {name}: x\n",
            "deploy/railway/TEMPLATES.md": "| `{name}` | `x` | |\n",
        }
        for name in (
            "MCP_BEARER_TOKEN",
            "ALLOWED_REDIRECT_URIS",
            "ALLOWED_ORIGINS",
            "ORIGIN_CHECK",
            "PLAN_WRITES",
            "GARMIN_PERSONAL_API_KEY",
            "SETUP_PAGE",
            "EDGE_CLIENT_IP_HEADER",
            "GARMIN_EMAIL",
            "GARMIN_PASSWORD_FILE",
        ):
            for rel, row in rows.items():
                with self.subTest(name=name, rel=rel):
                    text = GOOD[rel] + row.format(name=name)
                    self.assertIn(f"{rel} sets {name}, which a template must not set", self.problems(rel, text))
        # Coolify's own X-Real-IP is the one exception; any other header there is refused.
        self.assertEqual(
            self.problems("deploy/coolify/compose.yaml", COOLIFY_OK.replace("X-Real-IP", "CF-Connecting-IP")),
            ["deploy/coolify/compose.yaml sets EDGE_CLIENT_IP_HEADER, which a template must not set"],
        )

    def test_a_literal_secret_is_refused_without_showing_it(self):
        literal = "TEST-ONLY-" + "x7Kq" * 8
        cases = {
            "render.yaml": RENDER_OK.replace("generateValue: true", f"value: {literal}"),
            "fly.toml": FLY_OK + f'  OWNER_SECRET = "{literal}"\n',
            "deploy/coolify/compose.yaml": COOLIFY_OK.replace("${SERVICE_PASSWORD_64_OWNERSECRET}", literal),
            "deploy/railway/TEMPLATES.md": RAILWAY_OK.replace("${{app.HISTORY_TOKEN_KEY}}", literal),
        }
        for rel, text in cases.items():
            with self.subTest(rel=rel):
                problems = self.problems(rel, text)
                self.assertTrue(any("is not the platform's generator" in p for p in problems), problems)
                self.assertNotIn(literal, " ".join(problems))

    def test_railway_secret_needs_its_alphabet(self):
        text = RAILWAY_OK.replace(
            '${{secret(48, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")}}', "${{secret(48)}}"
        )
        problems = self.problems("deploy/railway/TEMPLATES.md", text)
        self.assertIn("deploy/railway/TEMPLATES.md calls secret() without naming its alphabet", problems)

    def test_owner_secret_must_be_generated(self):
        for rel in ("render.yaml", "deploy/coolify/compose.yaml", "deploy/railway/TEMPLATES.md"):
            with self.subTest(rel=rel):
                text = (
                    "\n".join(
                        line
                        for line in GOOD[rel].splitlines()
                        if "OWNER_SECRET" not in line and "generateValue" not in line
                    )
                    + "\n"
                )
                self.assertIn(f"{rel} does not generate OWNER_SECRET", self.problems(rel, text))

    def test_comments_do_not_count(self):
        text = RENDER_OK + "# - key: MCP_BEARER_TOKEN\n# ghcr.io/ivgenich/coach-mcp-for-garmin:latest\n"
        self.assertEqual(self.problems("render.yaml", text), [])

    def test_this_repository_s_templates_pass_at_the_compose_version(self):
        # The templates move with compose.yaml's image tag (docs/maintenance.md, Release).
        with open(os.path.join(ROOT, "compose.yaml"), encoding="utf-8") as f:
            pinned = re.search(
                r"\$\{COACH_IMAGE:-ghcr\.io/ivgenich/coach-mcp-for-garmin:(\d+\.\d+\.\d+)\}", f.read()
            ).group(1)
        ok, detail = self.rc.check_templates(ROOT, pinned)
        self.assertTrue(ok, detail)
        self.assertIn("4 deploy templates", detail)

    def test_r12_in_a_release_run(self):
        repo = livefakes.good_repo(os.path.join(livefakes.temp_dir(self), "repo"))
        ok, detail = self.rc.check_templates(repo.path, "1.0.0")
        self.assertEqual(
            (ok, detail), (True, "4 deploy templates name the images at 1.0.0 and set nothing they must not")
        )

    def test_a_missing_template_is_a_problem(self):
        # deploy/railway/TEMPLATES.md is read by no other test: R12 is its only guard (scan V3-N03).
        repo = livefakes.good_repo(os.path.join(livefakes.temp_dir(self), "repo"))
        for rel in self.rc.TEMPLATE_FILES:
            os.remove(os.path.join(repo.path, rel))
            ok, detail = self.rc.check_templates(repo.path, "1.0.0")
            with self.subTest(rel=rel):
                self.assertFalse(ok)
                self.assertIn(f"{rel} is not in the HEAD tree", detail)


class StaticTest(unittest.TestCase):
    def test_python310_and_usage(self):
        import ast

        with open(livefakes.RELEASE_CHECK, encoding="utf-8") as f:
            text = f.read()
        ast.parse(text, feature_version=(3, 10))
        self.assertIn(
            "python3 scripts/release-check.py --version 1.0.0 [--denylist FILE] [--expect-tag] [--since COMMIT]", text
        )
        self.assertNotRegex(text, r"\b(push|commit|tag -a)\b.*check=True")


class BundleTest(Base):
    """R14: server.json names the .mcpb bundle that the HEAD tree's scripts/build-mcpb.py builds."""

    def test_a_changed_bundle_file_fails_until_server_json_follows(self):
        self.repo.write("ext/launch.py", "x = 1\n")
        self.repo.commit("ext")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R14 bundle: server.json's mcpb fileSha256 is ", out)
        self.assertIn("run scripts/build-mcpb.py --write-server-json and commit", out)
        self.assertOnlyFails(out, "R14")
        livefakes.write_bundle_files(self.repo, "1.0.0")
        self.repo.commit("server.json")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertEqual(code, 0, out)

    def test_another_release_url_or_no_script_fails(self):
        with open(os.path.join(self.repo.path, "server.json"), encoding="utf-8") as f:
            text = f.read()
        self.repo.write("server.json", text.replace("/v1.0.0/", "/v0.9.0/"))
        self.repo.commit("url")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R14 bundle: server.json's mcpb identifier must be https://github.com/", out)
        self.repo.remove("scripts/build-mcpb.py")
        self.repo.commit("no script")
        self.repo.sync_changelog()
        code, out = self.rc()
        self.assertIn("FAIL R14 bundle: scripts/build-mcpb.py is not in the HEAD tree", out)


if __name__ == "__main__":
    unittest.main()
