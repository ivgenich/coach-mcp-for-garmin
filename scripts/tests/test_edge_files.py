"""Static checks of the files around the server: the Caddyfile, scripts/deploy.sh,
scripts/test-connector.sh, compose.yaml, the ignore files, .env.example, and the
docs (README.md, docs/, SECURITY.md, CHANGELOG.md, ext/README.md, recipes/).

    python -m unittest discover -s scripts/tests -t scripts/tests -p "test_edge_files*.py" -v

Standard library only. When a caddy binary is found, `caddy validate` and
`caddy adapt` also run on the Caddyfile (neither starts a listener); without
one those tests are skipped. deploy.sh never runs: its new_owner_secret and
public_origin functions are taken out with a regex and run on their own
with bash, so no railway command can run. Only one test binds ports: with a
caddy binary, CaddyRun starts Caddy and a stub upstream on 127.0.0.1. Nothing
here uses the network. A generated secret is compared in memory and never printed.
The docs checks read Markdown as text: every relative link and anchor
resolves, the must-keep texts are where the docs say, and the docs agree
with the config files they describe (tool lists, .env.example, RULES_VERSION,
VERSION, the pinned garminconnect).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

# The support module sits beside this file: found also when the file is run by path (ci-local.sh --changed).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_edge_files_support import (
    AGENTS_MD,
    COMPOSE,
    ROOT,
    code_lines,
    read,
)

DOCKERIGNORE = os.path.join(ROOT, ".dockerignore")
GITIGNORE = os.path.join(ROOT, ".gitignore")
RAILWAYIGNORE = os.path.join(ROOT, ".railwayignore")
NOTICE = os.path.join(ROOT, "NOTICE")
CADDY_LICENSE = os.path.join(ROOT, "licenses", "caddy", "LICENSE")
# The git blob id of caddyserver/caddy's LICENSE at each Caddy tag the Dockerfile has pinned. A Caddy bump adds
# its tag here: check the blob id at the new tag (docs/maintenance.md), re-vendor the file if it changed.
CADDY_LICENSE_BLOBS = {"2.11.9": "d645695673349e3947e8e5ae42332d0ac3164cd7"}


class ImageLicenses(unittest.TestCase):
    """The image carries Caddy's license (vendored for the Dockerfile's caddy tag) and this project's LICENSE and
    NOTICE, and NOTICE names Caddy."""

    def caddy_tag(self):
        dockerfile = read(os.path.join(ROOT, "Dockerfile"))
        tags = re.findall(r"^FROM caddy:([0-9][^@\s]*)@sha256:[0-9a-f]{64} AS caddy$", dockerfile, re.M)
        self.assertEqual(len(tags), 1, tags)
        return tags[0]

    def test_the_dockerfile_copies_the_three_files(self):
        text = read(os.path.join(ROOT, "Dockerfile"))
        for line in (
            "COPY licenses/caddy/LICENSE /usr/share/licenses/caddy/LICENSE",
            "COPY LICENSE /usr/share/licenses/coach-mcp-for-garmin/LICENSE",
            "COPY NOTICE /usr/share/licenses/coach-mcp-for-garmin/NOTICE",
        ):
            with self.subTest(line=line):
                self.assertRegex(text, r"(?m)^" + re.escape(line) + r"$")
        # the caddy license goes in after the binary it belongs to
        self.assertLess(
            text.index("COPY --from=caddy /usr/bin/caddy /usr/bin/caddy"), text.index("COPY licenses/caddy/LICENSE ")
        )

    def test_the_vendored_caddy_license_is_the_one_of_the_pinned_tag(self):
        tag = self.caddy_tag()
        self.assertIn(
            tag,
            CADDY_LICENSE_BLOBS,
            f"the Dockerfile pins caddy {tag}: check caddyserver/caddy's LICENSE at v{tag}, re-vendor "
            "licenses/caddy/LICENSE if it changed, and add the tag and its blob id to CADDY_LICENSE_BLOBS",
        )
        with open(CADDY_LICENSE, "rb") as f:
            data = f.read()
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
        self.assertEqual(blob, CADDY_LICENSE_BLOBS[tag])
        self.assertTrue(data.decode("ascii").strip().startswith("Apache License"))

    def test_notice_names_caddy_at_the_pinned_version(self):
        notice = read(NOTICE)
        self.assertTrue(notice.startswith("Coach MCP for Garmin (coach-mcp-for-garmin)\n"))
        self.assertIn(f"Caddy {self.caddy_tag()} (https://github.com/caddyserver/caddy)", notice)
        self.assertIn("Apache License 2.0", notice)
        self.assertIn("Copyright 2015 Matthew Holt and The\nCaddy Authors", notice)
        self.assertIn("/usr/share/licenses/caddy/LICENSE", notice)
        self.assertIn("/usr/share/licenses/coach-mcp-for-garmin/", notice)
        self.assertTrue(read(os.path.join(ROOT, "LICENSE")).startswith("MIT License"))


class DockerfileFeatures(unittest.TestCase):
    """The tracing pins always install; the history pins only with the build argument HISTORY=1."""

    def test_install_lines(self):
        text = read(os.path.join(ROOT, "Dockerfile"))
        self.assertIn("ARG HISTORY=0", text)
        self.assertIn("RUN pip install --require-hashes --no-deps -r /tmp/requirements-telemetry.txt", text)
        self.assertIn(
            'if [ "$HISTORY" = 1 ]; then pip install --require-hashes --no-deps -r /tmp/requirements-history.txt; fi',
            text,
        )
        self.assertLess(text.index("ARG HISTORY=0"), text.index('if [ "$HISTORY" = 1 ]'))
        for name in ("requirements-telemetry.txt", "requirements-history.txt"):
            with self.subTest(name=name):
                self.assertIn(f"COPY config/{name} /tmp/{name}", text)

    def test_pip_leaves_the_image_after_the_last_install(self):
        text = read(os.path.join(ROOT, "Dockerfile"))
        joined = text.replace("\\\n", " ")
        runs = [" ".join(line.split()) for line in joined.splitlines() if line.startswith("RUN ")]
        (gone,) = [i for i, run in enumerate(runs) if "pip uninstall --yes pip" in run]
        # `python -m pip`: ci-checks.py install-full replays only the steps that start with `pip`.
        self.assertTrue(
            runs[gone].startswith("RUN python -m pip uninstall --yes pip setuptools wheel && rm -rf "), runs[gone]
        )
        self.assertIn("/ensurepip", runs[gone])
        self.assertIn("if python -c 'import pip' 2>/dev/null; then", runs[gone])
        self.assertFalse([run for run in runs[gone + 1 :] if re.search(r"\bpip (install|uninstall)\b", run)])
        self.assertTrue([run for run in runs[:gone] if "requirements-telemetry.txt" in run])
        smoke = read(os.path.join(ROOT, "scripts", "ci-smoke.sh"))
        self.assertNotIn("-m pip", smoke)
        self.assertIn('verify-env --freeze "$WORK/freeze.txt" >', smoke)

    def test_core_packages_install_by_hash_then_the_list_is_checked_offline(self):
        text = read(os.path.join(ROOT, "Dockerfile"))
        self.assertIn("COPY config/requirements-core.txt /tmp/requirements-core.txt", text)
        joined = text.replace("\\\n", " ")
        (run,) = [line for line in joined.splitlines() if "requirements-core.txt" in line and line.startswith("RUN ")]
        steps = [" ".join(step.split()) for step in run[4:].split("&&")]
        # The build backends by hash first; both source builds (upstream, fitparse) without build isolation, so
        # pip fetches no unhashed backend; the backends leave again before the offline re-check.
        self.assertIn("COPY config/requirements-build.txt /tmp/requirements-build.txt", text)
        # First of all, the build stops unless GARMIN_MCP_SHA256 is 64 hex characters: empty, it would leave
        # `#sha256=` in the URL (scripts/ci-checks.py SHA256_GUARD has the exact form). --require-hashes on the
        # upstream install makes pip refuse that too.
        self.assertTrue(steps.pop(0).startswith('if [ "${#GARMIN_MCP_SHA256}" -ne 64 ] || '), run)
        self.assertEqual(steps[0], "pip install --require-hashes --no-deps -r /tmp/requirements-build.txt")
        self.assertTrue(
            steps[1].startswith('pip install --require-hashes --no-deps --no-build-isolation "garmin-mcp @ '), steps[1]
        )
        self.assertEqual(
            steps[2:6],
            [
                "pip install --require-hashes --no-deps --no-build-isolation -r /tmp/requirements-core.txt",
                "pip install --require-hashes --no-deps -r /tmp/garmin-key-client.txt",
                "pip uninstall --yes -r /tmp/requirements-build.txt",
                "export PIP_NO_INDEX=1",
            ],
        )
        self.assertTrue(steps[6].startswith("pip install -c /tmp/constraints.txt --require-hashes "), steps[6])
        self.assertEqual(len(steps), 7)

    def test_core_lock_matches_constraints(self):
        pins = {}
        for line in read(os.path.join(ROOT, "constraints.txt")).splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                name, version = line.split("==")
                pins[name.lower().replace("_", "-")] = version
        locked = {}
        text = read(os.path.join(ROOT, "config", "requirements-core.txt")).replace("\\\n", " ")
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            words = line.split()
            name, version = words[0].split("==")
            self.assertTrue(
                words[1:] and all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", w) for w in words[1:]), words[0]
            )
            locked[name] = version
        self.assertEqual(len(locked), 41)
        for name, version in locked.items():
            with self.subTest(name=name):
                self.assertEqual(pins.get(name), version)
        others = set(tool_names_of(os.path.join(ROOT, "config", "requirements-telemetry.txt")))
        others.add("garmin-connect-personal-api-python")
        self.assertEqual(set(pins) - set(locked), others)

    def test_glibc_is_installed_again_at_the_debian_fix_first(self):
        """The base image's glibc is older than Debian's security fix: the first RUN installs exactly its two
        packages again, at its one fixed version, from the suites the base image lists, and leaves no apt lists
        behind (scripts/ci-checks.py pin-drift ties the pins to the base digest). python:3.14.11-slim has
        openssl's fix already, so openssl's pins of 1.4.1 are gone (1.4.2)."""
        text = read(os.path.join(ROOT, "Dockerfile"))
        runs = [" ".join(line.split()) for line in text.replace("\\\n", " ").splitlines() if line.startswith("RUN ")]
        apt = [run for run in runs if "apt-get" in run or "dpkg" in run]
        self.assertEqual(apt, runs[:1], apt)  # one apt step, before every pip step
        found = re.fullmatch(
            r"RUN apt-get update && apt-get install --yes --no-install-recommends "
            r"libc-bin=(\S+) libc6=(\S+) "
            r"&& rm -rf /var/lib/apt/lists/\*",
            apt[0],
        )
        self.assertIsNotNone(found, apt[0])
        self.assertEqual(len(set(found.groups())), 1, found.groups())  # glibc
        self.assertLess(text.index("\nFROM python:"), text.index("\nRUN apt-get update"))
        for other in ("sources.list", "--target-release", "--allow-downgrades", "apt-get upgrade"):
            with self.subTest(other=other):
                self.assertNotIn(other, text)

    def test_base_images_are_pinned_by_digest(self):
        froms = [line for line in read(os.path.join(ROOT, "Dockerfile")).splitlines() if line.startswith("FROM ")]
        self.assertEqual(len(froms), 2)
        self.assertRegex(froms[0], r"^FROM caddy:\d+\.\d+\.\d+@sha256:[0-9a-f]{64} AS caddy$")
        self.assertRegex(froms[1], r"^FROM python:\d+\.\d+\.\d+-slim@sha256:[0-9a-f]{64}$")

    def test_users_and_the_data_folder(self):
        text = read(os.path.join(ROOT, "Dockerfile"))
        for needle in (
            "useradd --system --uid 10001 --gid app",
            "useradd --system --uid 10002 --gid caddy",
            "install -d -o app -g app -m 0700 /data",
            "setpriv --reuid=app --regid=app --init-groups --no-new-privs -- true",
        ):
            with self.subTest(needle=needle):
                self.assertIn(needle, text)
        # The container itself starts as root: entrypoint.sh drops to app and caddy per program.
        self.assertNotRegex(text, r"(?m)^USER ")


def tool_names_of(path):
    """The package names of a hashed requirements file."""
    names = []
    for line in read(path).replace("\\\n", " ").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            names.append(line.split()[0].split("==")[0].lower())
    return names


def service_lines(code, name):
    """The stripped code lines of one compose service (indented under `  <name>:`)."""
    out, inside, indent = [], False, 0
    for line in code:
        width = len(line) - len(line.lstrip())
        if re.match(r"^\s+%s:\s*$" % re.escape(name), line) and not inside:
            inside, indent = True, width
            continue
        if inside:
            if width <= indent:
                break
            out.append(line.strip())
    return out


class ComposeFile(unittest.TestCase):
    """DEPLOY N1: compose.yaml publishes no port, keeps the tunnel token in the tunnel, and checks /healthz."""

    def setUp(self):
        self.code = code_lines(read(COMPOSE))
        self.stripped = [line.strip() for line in self.code]

    def test_no_port_is_published(self):
        for line in self.stripped:
            with self.subTest(line=line):
                self.assertFalse(line.startswith("ports:"))
                self.assertNotIn("network_mode", line)

    def test_env_files_and_fixed_values(self):
        self.assertIn("env_file: .env", service_lines(self.code, "app"))
        self.assertIn("env_file: tunnel.env", service_lines(self.code, "tunnel"))
        for line in self.code:
            self.assertNotIn("TUNNEL_TOKEN", line)
        self.assertIn('PORT: "8080"', self.stripped)
        self.assertIn("EDGE_CLIENT_IP_HEADER: CF-Connecting-IP", self.stripped)

    def test_health_check_and_volume(self):
        (test,) = [line for line in self.stripped if line.startswith("test:")]
        self.assertIn("/healthz", test)
        self.assertNotIn("/readyz", test)
        self.assertIn("- coach-data:/data", self.stripped)
        self.assertIn("condition: service_healthy", self.stripped)

    def test_cloudflared_is_pinned_and_quiet(self):
        images = [line for line in self.code if re.match(r"^\s*image: cloudflare/cloudflared", line)]
        self.assertEqual(len(images), 1)
        self.assertRegex(images[0], r"^\s*image: cloudflare/cloudflared:\d{4}\.\d+\.\d+@sha256:[0-9a-f]{64}$")
        text = "\n".join(self.code)
        self.assertIn("--no-autoupdate", text)
        self.assertNotIn("--loglevel", text)


# Claude Code's local files: one person's settings and the agent worktrees (whole copies of the repository).
CLAUDE_LOCAL = (".claude/settings.local.json", ".claude/worktrees/agent-x/ext/launch.py")
ROOT_TOOL_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    "pyproject.toml",
    "server.json",
    "glama.json",
    ".editorconfig",
    ".gitattributes",
)
CLAUDE_SETTINGS = os.path.join(ROOT, ".claude", "settings.json")


def ignore_lines(path):
    return [line.strip() for line in read(path).splitlines() if line.strip() and not line.lstrip().startswith("#")]


def dockerignore_hides(patterns, path):
    """Whether .dockerignore patterns leave `path` (or a folder above it) out of the build context."""

    def regex(pattern):
        out, i = "", 0
        while i < len(pattern):
            if pattern.startswith("**/", i):
                out, i = out + "(?:.*/)?", i + 3
            elif pattern.startswith("**", i):
                out, i = out + ".*", i + 2
            elif pattern[i] == "*":
                out, i = out + "[^/]*", i + 1
            elif pattern[i] == "?":
                out, i = out + "[^/]", i + 1
            else:
                out, i = out + re.escape(pattern[i]), i + 1
        return re.compile(out)

    parts = path.split("/")
    prefixes = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]
    hidden = False
    for pattern in patterns:
        negate = pattern.startswith("!")
        compiled = regex(pattern.lstrip("!").strip().strip("/"))
        if any(compiled.fullmatch(prefix) for prefix in prefixes):
            hidden = not negate
    return hidden


class GlamaJson(unittest.TestCase):
    """glama.json: the Glama listing's maintainers (Glama's schema has that one field). The owner claims the
    listing with it, so it names the repository's owner and nothing else."""

    def test_it_names_the_owner(self):
        with open(os.path.join(ROOT, "glama.json"), encoding="utf-8") as f:
            entry = json.load(f)
        with open(os.path.join(ROOT, "server.json"), encoding="utf-8") as f:
            owner = json.load(f)["repository"]["url"].split("github.com/", 1)[1].split("/")[0]
        self.assertEqual(entry, {"$schema": "https://glama.ai/mcp/schemas/server.json", "maintainers": [owner]})
        self.assertIn("`glama.json`", read(AGENTS_MD))


class IgnoreFiles(unittest.TestCase):
    """DEPLOY N7: tunnel tokens and Garmin credentials stay out of git and the image; key mode ships."""

    def test_dockerignore(self):
        lines = ignore_lines(DOCKERIGNORE)
        for needed in (
            "compose.yaml",
            "compose.caddy.yaml",
            "compose.history.yaml",
            "config/edge.Caddyfile",
            "tunnel.env",
            "**/*.env",
            "**/*garmin_tokens.base64*",
            "**/garmin-key/",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, lines)
        self.assertTrue(dockerignore_hides(lines, "compose.yaml"))
        self.assertTrue(dockerignore_hides(lines, "config/edge.Caddyfile"))
        self.assertTrue(dockerignore_hides(lines, "data/garmin-key/token.json"))
        for hidden in ("evals/runs/x.json", "evals/README.md", "dashboards/grafana/x.json", ".ruff_cache/x"):
            with self.subTest(hidden=hidden):
                self.assertTrue(dockerignore_hides(lines, hidden))
        # Root files for tools and coding agents: the image never reads them.
        for hidden in ROOT_TOOL_FILES:
            with self.subTest(hidden=hidden):
                self.assertTrue(dockerignore_hides(lines, hidden))
        for shipped in (
            "config/requirements-core.txt",
            "config/enabled-tools.txt",
            "Caddyfile",
            "entrypoint.sh",
            "LICENSE",
            "NOTICE",
            "licenses/caddy/LICENSE",
        ):
            with self.subTest(shipped=shipped):
                self.assertFalse(dockerignore_hides(lines, shipped))
        for shipped in ("ext/key_mode.py", "ext/version.py", "ext/history_sql/001_history_store.sql"):
            with self.subTest(shipped=shipped):
                self.assertFalse(dockerignore_hides(lines, shipped))
        # ext/ is copied whole: its tests and their fixtures stay out of the build context. (A made-up fixture
        # name: naming a real golden here would make the changed-tests picker choose only this test for it.)
        # The fuzz harness (ext/tests/fuzz/) is test code too.
        for hidden in (
            "ext/tests/test_launch.py",
            "ext/tests/fixtures/plan/example.json",
            "ext/tests/fuzz/fuzz_atheris.py",
            "ext/README.md",
        ):
            with self.subTest(hidden=hidden):
                self.assertTrue(dockerignore_hides(lines, hidden))
        # Claude Code's folder: the agent worktrees are whole copies of the repository (about 1.5 GB on a
        # maintainer's machine), and settings.local.json is one person's.
        for hidden in CLAUDE_LOCAL:
            with self.subTest(hidden=hidden):
                self.assertTrue(dockerignore_hides(lines, hidden))

    def test_lab_never_ships(self):
        # The model lab (datasets, bundles, reports, MLflow runs) stays out of the image and the Railway upload.
        for path in (DOCKERIGNORE, RAILWAYIGNORE):
            lines = ignore_lines(path)
            for hidden in (
                "lab/evaluate.py",
                "lab/data/test.jsonl",
                "lab/dist/bundle.zip",
                "lab/reports/summary.md",
                "lab/cloud/mlruns/0/meta.yaml",
                "mlruns/0/meta.yaml",
            ):
                with self.subTest(file=os.path.basename(path), hidden=hidden):
                    self.assertTrue(dockerignore_hides(lines, hidden))
            for shipped in ("ext/launch.py", "config/enabled-tools.txt"):
                with self.subTest(file=os.path.basename(path), shipped=shipped):
                    self.assertFalse(dockerignore_hides(lines, shipped))
        # No server module imports the lab.
        ext_dir = os.path.join(ROOT, "ext")
        for name in sorted(os.listdir(ext_dir)):
            if name.endswith(".py") and not name.startswith("test_"):
                with self.subTest(module=name):
                    self.assertIsNone(
                        re.search(r"^\s*(?:from|import)\s+lab\b", read(os.path.join(ext_dir, name)), re.M)
                    )

    def test_gitignore(self):
        lines = ignore_lines(GITIGNORE)
        for needed in (
            "tunnel.env",
            "*garmin_tokens.base64*",
            "garmin-key/",
            ".claude/settings.local.json",
            ".claude/worktrees/",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, lines)
        # Not the whole folder: a shared .claude/settings.json or .claude/agents/ stays committable.
        for whole in (".claude", ".claude/", "/.claude", "/.claude/", ".claude/*", ".claude/**"):
            with self.subTest(whole=whole):
                self.assertNotIn(whole, lines)

    def test_railwayignore(self):
        """`railway up` leaves Claude Code's folder out of the upload (gitignore syntax, any depth)."""
        lines = ignore_lines(RAILWAYIGNORE)
        self.assertIn(".claude/", lines)
        for hidden in CLAUDE_LOCAL + ("AGENTS.md", "CLAUDE.md"):
            with self.subTest(hidden=hidden):
                self.assertTrue(dockerignore_hides(lines, hidden))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_railway_uploads_only_what_the_build_reads(self):
        """`railway up` sends the committed files .railwayignore leaves in, and the build reads only the Dockerfile's
        COPY sources (less what .dockerignore leaves out): 8 of its 11 MB were tests, fixtures, scripts and docs
        (scan F5-05). Every other committed file stays out of the upload, and nothing the build reads does."""
        listed = subprocess.run(["git", "-C", ROOT, "ls-files", "-z"], capture_output=True, text=True, check=False)
        if listed.returncode != 0:
            self.skipTest("not a git checkout")
        files = [f for f in listed.stdout.split("\0") if f]
        railway, docker = ignore_lines(RAILWAYIGNORE), ignore_lines(DOCKERIGNORE)
        dockerfile = read(os.path.join(ROOT, "Dockerfile"))
        sources = [s.rstrip("/") for s in re.findall(r"(?m)^COPY (?!--from=)(\S+) \S+$", dockerfile)]
        self.assertIn("ext", sources)

        def read_by_build(path):
            if path in ("Dockerfile", ".dockerignore"):
                return True
            return not dockerignore_hides(docker, path) and any(path == s or path.startswith(s + "/") for s in sources)

        uploaded = {f for f in files if not dockerignore_hides(railway, f)}
        # Railway's own ignore files: a manual `railway up` from a clone reads .gitignore as well.
        own = {".railwayignore", ".gitignore"}
        self.assertEqual(sorted(f for f in uploaded - own if not read_by_build(f)), [])
        self.assertEqual(sorted(f for f in files if read_by_build(f) and f not in uploaded), [])

    def test_agent_settings(self):
        """The committed Claude Code settings: UTC commits, and the Read tool kept away from the secrets
        (but not from the committed template .env.example: a deny rule has no exceptions). No identity."""
        text = read(CLAUDE_SETTINGS)
        settings = json.loads(text)
        self.assertEqual(settings["env"], {"TZ": "UTC"})
        deny = settings["permissions"]["deny"]
        for needed in (
            "Read(./.env)",
            "Read(./**/*.env)",
            "Read(./tunnel.env)",
            "Read(./tokens/**)",
            "Read(./backups/**)",
            "Read(./garmin-key/**)",
            "Read(./**/*.token)",
            "Read(./**/*.secret)",
            "Read(./**/garmin_tokens*)",
        ):
            with self.subTest(needed=needed):
                self.assertIn(needed, deny)
        for rule in deny:
            with self.subTest(rule=rule):
                self.assertNotRegex(rule, r"\.env\*|\.env\.")
        self.assertNotRegex(text, r"@|/Users/|/home/")
        self.assertEqual(read(os.path.join(ROOT, "CLAUDE.md")), "@AGENTS.md\n")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_gitignore_as_git_reads_it(self):
        """git itself, in a throwaway repository holding only this .gitignore (no global excludes file,
        no system or user config): the local files are ignored, the shared ones are not."""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(GITIGNORE, os.path.join(tmp, ".gitignore"))
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": tmp,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
            }
            subprocess.run(["git", "init", "-q", tmp], env=env, check=True, capture_output=True, timeout=60)

            def ignored(path):
                proc = subprocess.run(
                    [
                        "git",
                        "-C",
                        tmp,
                        "-c",
                        "core.excludesFile=" + os.devnull,
                        "check-ignore",
                        "--no-index",
                        "-q",
                        path,
                    ],
                    env=env,
                    capture_output=True,
                    timeout=60,
                )
                self.assertIn(proc.returncode, (0, 1), proc.stderr)
                return proc.returncode == 0

            # the caches local test and lint runs leave, at the root and under ext/ (where the tests run)
            caches = (
                ".hypothesis/unicode_data/x",
                "ext/.hypothesis/examples/x",
                ".mypy_cache/3.10/x.json",
                ".ruff_cache/0.1/x",
                ".coverage",
                "ext/.coverage",
            )
            for path in CLAUDE_LOCAL + ("CLAUDE.local.md",) + caches:
                with self.subTest(ignored=path):
                    self.assertTrue(ignored(path))
            for path in (
                ".claude/settings.json",
                ".claude/agents/reviewer.md",
                ".claude/commands/x.md",
                "pyproject.toml",
            ):
                with self.subTest(kept=path):
                    self.assertFalse(ignored(path))


if __name__ == "__main__":
    unittest.main()
