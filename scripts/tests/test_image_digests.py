"""Tests for config/image-digests.txt and scripts/setup.sh's pull by a recorded digest.

Standard library only; no Docker and no network: setup.sh runs against test_setup_script.py's fake docker,
with `docker image inspect`, `docker pull` and `docker tag` answered by a wrapper of this file.
"""

import os
import re
import shutil
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_setup_script as setup

IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"
LINE = re.compile(r"(" + re.escape(IMAGE) + r"(?:-history)?):(\d+\.\d+\.\d+)@sha256:[0-9a-f]{64}")
DIGEST = "sha256:" + "ab" * 32
# pull, tag and image inspect are logged and answered here; everything else goes to the fake docker.
# FAKE_HAVE: the RepoDigests `docker image inspect` prints (empty: the image is not here). FAKE_PULL_FAIL=1.
WRAPPER = """#!/bin/sh
case "$1" in
pull) echo "docker $*" >>"$FAKE_LOG"; [ "$FAKE_PULL_FAIL" != 1 ]; exit ;;
tag) echo "docker $*" >>"$FAKE_LOG"; exit 0 ;;
image) echo "docker $*" >>"$FAKE_LOG"; [ -n "$FAKE_HAVE" ] || exit 1; echo "$FAKE_HAVE"; exit 0 ;;
esac
exec "$(dirname "$0")/docker-fake" "$@"
"""


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class DigestFile(unittest.TestCase):
    def test_every_line_is_a_pinned_line_of_one_of_the_two_images_once(self):
        seen = set()
        for line in read(os.path.join(ROOT, "config", "image-digests.txt")).splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            m = LINE.fullmatch(line)
            self.assertTrue(m, line)
            self.assertNotIn(m.group(1, 2), seen, line)
            seen.add(m.group(1, 2))

    def test_the_release_steps_name_the_file(self):
        text = read(os.path.join(ROOT, "docs", "maintenance.md"))
        self.assertTrue("`config/image-digests.txt` on `main`" in text, "docs/maintenance.md: no release step for it")
        # The lines are the release run's own "pinned:" lines.
        self.assertIn(
            'echo "- pinned: \\`$NAME:$VERSION@$DIGEST\\`"',
            read(os.path.join(ROOT, ".github", "workflows", "release-image.yml")),
        )


@unittest.skipUnless(setup.BASH, "needs bash on PATH")
class PullByDigest(unittest.TestCase):
    install = setup.SetupScript.install
    history = setup.SetupScript.history
    check = setup.SetupScript.check
    HISTORY_UP = setup.SetupScript.HISTORY_UP

    def setUp(self):
        self.box = setup.Sandbox()
        self.addCleanup(self.box.close)
        os.rename(os.path.join(self.box.bindir, "docker"), os.path.join(self.box.bindir, "docker-fake"))
        self.box.write_exe("docker", WRAPPER)
        for name in ("compose.yaml", "compose.history.yaml"):  # setup.sh reads the image's name from them
            shutil.copy(os.path.join(ROOT, name), self.box.path(name))
        self.key = setup.fake_key()
        self.token = setup.fake_token()
        self.answers = {
            "SETUP_NONINTERACTIVE": "1",
            "SETUP_HOST": setup.HOST,
            "SETUP_AUTH": "key",
            "SETUP_TZ": "Europe/London",
            "SETUP_KEY": self.key,
            "SETUP_TUNNEL_TOKEN": self.token,
        }
        compose = read(os.path.join(ROOT, "compose.yaml"))
        self.version = re.search(re.escape(IMAGE) + r":(\d+\.\d+\.\d+)\}", compose).group(1)

    def record(self, *lines):
        os.makedirs(self.box.path("config"), exist_ok=True)
        with open(self.box.path("config", "image-digests.txt"), "w", encoding="utf-8") as f:
            f.write("# a comment\n" + "".join(line + "\n" for line in lines))

    def test_no_file_and_no_line_pull_by_the_tag_as_before(self):
        for lines in (None, (), (f"{IMAGE}:0.0.1@{DIGEST}", f"{IMAGE}-history:{self.version}@{DIGEST}")):
            with self.subTest(lines=lines):
                if lines is not None:
                    self.record(*lines)
                self.box.clear_log()
                rc, out, log = self.install()
                self.check(rc == 0, out, log)
                self.assertNotIn("docker pull", log)
                self.assertNotIn("docker tag", log)
                self.assertNotIn("digest", out)
                self.assertIn("docker compose up -d --build --remove-orphans", log)

    def test_a_malformed_digest_is_no_digest(self):
        self.record(f"{IMAGE}:{self.version}@sha256:abc", f"{IMAGE}:{self.version}@")
        rc, out, log = self.install()
        self.check(rc == 0, out, log)
        self.assertNotIn("docker pull", log)

    def test_a_recorded_digest_is_pulled_and_tagged_before_compose_starts(self):
        self.record(f"{IMAGE}-history:{self.version}@sha256:{'cd' * 32}", f"{IMAGE}:{self.version}@{DIGEST}")
        rc, out, log = self.install()
        self.check(rc == 0, out, log)
        self.assertIn(f"Pulling the image by the digest recorded for it ({DIGEST})", out)
        pull, tag = f"docker pull --quiet {IMAGE}@{DIGEST}", f"docker tag {IMAGE}@{DIGEST} {IMAGE}:{self.version}"
        self.assertIn(pull, log)
        self.assertLess(log.index(pull), log.index(tag))
        self.assertLess(log.index(tag), log.index("docker compose up -d --build --remove-orphans"))

    def test_history_search_pulls_the_history_image(self):
        self.record(f"{IMAGE}-history:{self.version}@sha256:{'cd' * 32}", f"{IMAGE}:{self.version}@{DIGEST}")
        rc, out, log = self.history()
        self.check(rc == 0, out, log)
        self.assertIn(f"docker pull --quiet {IMAGE}-history@sha256:{'cd' * 32}", log)
        self.assertNotIn(f"docker pull --quiet {IMAGE}@", log)

    def test_an_image_already_here_at_that_digest_is_not_pulled(self):
        self.record(f"{IMAGE}:{self.version}@{DIGEST}")
        rc, out, log = self.install(FAKE_HAVE=f"{IMAGE}@{DIGEST}")
        self.check(rc == 0, out, log)
        self.assertNotIn("docker pull", log)
        self.assertIn("The image is here already, at the digest recorded for it", out)

    def test_a_failed_pull_stops_before_compose(self):
        self.record(f"{IMAGE}:{self.version}@{DIGEST}")
        rc, out, log = self.install(FAKE_PULL_FAIL="1")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"Could not pull {IMAGE}@{DIGEST}", out)
        self.assertNotIn("compose up", log)

    def test_a_build_and_an_image_line_of_your_own_are_left_alone(self):
        self.record(f"{IMAGE}:{self.version}@{DIGEST}")
        rc, out, log = self.install(SETUP_SOURCE="build")
        self.check(rc == 0, out, log)
        self.assertNotIn("docker pull", log)
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write(f"COACH_IMAGE={IMAGE}:{self.version}\n")
        self.box.clear_log()
        rc, out, log = self.install(SETUP_SOURCE="image")
        self.check(rc == 0, out, log)
        self.assertNotIn("docker pull", log)


if __name__ == "__main__":
    unittest.main()
