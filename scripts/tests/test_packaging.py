"""The local install's package (docs/local-install.md): pyproject.toml, uv.lock, packaging/ and vendor/.

Standard library only, no network. Python 3.10 has no tomllib, so pyproject.toml and uv.lock are read with
regular expressions (ci-checks.py reads pyproject.toml's version the same way).
"""

import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
ROOT = os.path.dirname(SCRIPTS)
PYPROJECT = os.path.join(ROOT, "pyproject.toml")
UV_LOCK = os.path.join(ROOT, "uv.lock")
CONSTRAINTS = os.path.join(ROOT, "constraints.txt")
# The image's packages: upstream's dependencies with mcp 2.x, and Garmin's Personal API client.
IMAGE_FILES = ("config/requirements-core.txt", "config/garmin-key-client.txt")
# The wheel test builds with uv (UV names it, else uv on PATH) or else with hatchling in this Python. With
# REQUIRE_WHEEL=1 (CI's local-install job) a missing builder fails the test instead of skipping it.
REQUIRE_WHEEL = os.environ.get("REQUIRE_WHEEL") == "1"
# Packages the image (Linux) never installs, pinned in pyproject.toml for Windows only.
WINDOWS_ONLY = {"colorama", "pywin32", "tzdata"}


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def table(text, name):
    """The body of the TOML table [name], up to the next table header."""
    m = re.search(r"(?ms)^\[" + re.escape(name) + r"\]\n(.*?)(?=^\[)", text + "\n[")
    return m.group(1) if m else ""


def dependencies(text=None):
    """{name: (version, marker)} of [project].dependencies: each entry is "name==version" or
    "name==version; marker"."""
    project = table(text if text is not None else read(PYPROJECT), "project")
    block = re.search(r"(?ms)^dependencies = \[\n(.*?)^\]", project)
    deps = {}
    for line in block.group(1).splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r'"([A-Za-z0-9._-]+)==([^;" ]+)(?:; ([^"]+))?",', line)
        if m is None:
            raise AssertionError(f"not an exact pin: {line}")
        deps[norm(m.group(1))] = (m.group(2), m.group(3))
    return deps


def pins(path):
    """{name: version} of the name==version lines of a requirements or constraints file."""
    found = {}
    for line in read(path).splitlines():
        m = re.match(r"([A-Za-z0-9._-]+)==([^\s\\;]+)", line)
        if m:
            found[norm(m.group(1))] = m.group(2)
    return found


def lock_versions():
    """{name: version} of uv.lock's packages."""
    return {
        norm(name): version
        for name, version in re.findall(r'(?m)^\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"', read(UV_LOCK))
    }


class Dependencies(unittest.TestCase):
    """pyproject.toml lists exactly the image's packages at constraints.txt's versions, and uv.lock agrees."""

    def test_the_image_packages_at_their_pins(self):
        deps = dependencies()
        image = {}
        for rel in IMAGE_FILES:
            image.update(pins(os.path.join(ROOT, rel)))
        constraints = pins(CONSTRAINTS)
        self.assertEqual(sorted(set(deps) - WINDOWS_ONLY), sorted(image))
        for name, (version, marker) in sorted(deps.items()):
            with self.subTest(name=name):
                if name in WINDOWS_ONLY:
                    self.assertEqual(marker, "sys_platform == 'win32'")
                    continue
                self.assertIsNone(marker)
                self.assertEqual(version, constraints[name], "pyproject.toml must use constraints.txt's version")
                self.assertEqual(version, image[name])

    def test_uv_lock_has_each_pin(self):
        locked = lock_versions()
        for name, (version, _) in sorted(dependencies().items()):
            with self.subTest(name=name):
                self.assertEqual(locked.get(name), version, "uv.lock is stale: run `uv lock`")
        project = re.search(r'(?m)^requires-python = "([^"]+)"$', read(UV_LOCK))
        self.assertEqual(project.group(1), ">=3.12")
        # The project's own version too: a release bump reruns `uv lock` (docs/maintenance.md, "Release").
        version = re.search(r'(?m)^version = "([^"]+)"$', table(read(PYPROJECT), "project")).group(1)
        self.assertEqual(locked.get("coach-mcp-for-garmin"), version, "uv.lock is stale: run `uv lock`")

    def test_a_loose_or_odd_pin_is_refused(self):
        for bad in ('"mcp>=2.3.0",', '"mcp==2.3.0" ,', "'mcp==2.3.0',"):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                dependencies(f"[project]\ndependencies = [\n  {bad}\n]\n")

    def test_the_commands_exist(self):
        scripts = table(read(PYPROJECT), "project.scripts")
        entries = dict(re.findall(r'(?m)^([a-z-]+) = "coach_garmin:([a-z_]+)"$', scripts))
        self.assertEqual(entries, {"coach-garmin": "main", "coach-garmin-login": "login_main"})
        module = load("coach_garmin_under_test", "packaging/coach_garmin/__init__.py")
        for func in entries.values():
            self.assertTrue(callable(getattr(module, func)))
        self.assertEqual(module.EXT, os.path.join(ROOT, "packaging", "coach_garmin", "ext"))


class Vendor(unittest.TestCase):
    """vendor/garmin_mcp/ is upstream at the Dockerfile's commit, unchanged (scripts/vendor-upstream.py)."""

    def setUp(self):
        self.vu = load("vendor_upstream_under_test", "scripts/vendor-upstream.py")

    def test_the_record_is_the_dockerfiles_commit_and_the_files_match(self):
        ref, sha = self.vu.dockerfile_pins(read(os.path.join(ROOT, "Dockerfile")))
        entry = json.loads(read(os.path.join(ROOT, "vendor", "UPSTREAM.json")))
        self.assertEqual(entry["ref"], ref, "GARMIN_MCP_REF moved: run scripts/vendor-upstream.py")
        self.assertEqual(entry["archive_sha256"], sha)
        self.assertEqual(entry["repository"], self.vu.REPOSITORY)
        self.assertEqual(self.vu.on_disk(), entry["files"], "vendor/garmin_mcp/ differs from upstream's files")
        self.assertIn("garmin_mcp/LICENSE", entry["files"])
        self.assertIn("garmin_mcp/auth_cli.py", entry["files"])

    def archive(self, ref, members):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, data in members:
                info = tarfile.TarInfo(name)
                if data is None:
                    info.type = tarfile.DIRTYPE
                    tar.addfile(info)
                else:
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def good(self, ref):
        top = f"garmin_mcp-{ref}"
        return [
            (top, None),
            (f"{top}/LICENSE", b"MIT"),
            (f"{top}/README.md", b"readme"),
            (f"{top}/src/garmin_mcp/__init__.py", b"x = 1\n"),
            (f"{top}/src/garmin_mcp/sub/a.py", b"a = 1\n"),
            (f"{top}/src/garmin_mcp/__pycache__/x.pyc", b"\0"),
            (f"{top}/tests/test_x.py", b"t"),
        ]

    def test_extract_copies_the_package_and_the_licence_only(self):
        ref = "a" * 40
        files = self.vu.extract(self.archive(ref, self.good(ref)), ref)
        self.assertEqual(
            files,
            {"garmin_mcp/LICENSE": b"MIT", "garmin_mcp/__init__.py": b"x = 1\n", "garmin_mcp/sub/a.py": b"a = 1\n"},
        )

    def test_extract_refuses_another_layout(self):
        ref = "a" * 40
        top = f"garmin_mcp-{ref}"
        for members in (
            self.good(ref) + [(f"{top}/../evil.py", b"x")],
            self.good(ref) + [("/etc/evil", b"x")],
            self.good(ref) + [("other/file", b"x")],
            [m for m in self.good(ref) if not m[0].endswith("LICENSE")],
            [m for m in self.good(ref) if not m[0].endswith("__init__.py")],
        ):
            with self.subTest(members=[m[0] for m in members][-1]), self.assertRaises(ValueError):
                self.vu.extract(self.archive(ref, members), ref)

    def test_main_checks_the_hash_writes_and_compares(self):
        ref = "b" * 40
        archive = self.archive(ref, self.good(ref))
        sha = hashlib.sha256(archive).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            dockerfile = os.path.join(tmp, "Dockerfile")
            vendor = os.path.join(tmp, "vendor")
            with open(dockerfile, "w", encoding="utf-8") as f:
                f.write(f"ARG GARMIN_MCP_REF={ref}\nARG GARMIN_MCP_SHA256={'0' * 64}\n")
            urls = []

            def fetch(url):
                urls.append(url)
                return archive

            def run(args):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    return self.vu.main(args, fetch=fetch, vendor=vendor, dockerfile=dockerfile)

            # Other bytes than the Dockerfile's hash: nothing is written.
            self.assertEqual(run([]), 1)
            self.assertFalse(os.path.exists(vendor))
            self.assertEqual(urls, [f"https://github.com/Taxuspt/garmin_mcp/archive/{ref}.tar.gz"])
            with open(dockerfile, "w", encoding="utf-8") as f:
                f.write(f"ARG GARMIN_MCP_REF={ref}\nARG GARMIN_MCP_SHA256={sha}\n")
            self.assertEqual(run(["--check"]), 1)
            self.assertEqual(run([]), 0)
            entry = json.loads(read(os.path.join(vendor, "UPSTREAM.json")))
            self.assertEqual((entry["ref"], entry["archive_sha256"]), (ref, sha))
            self.assertEqual(self.vu.on_disk(vendor), entry["files"])
            self.assertEqual(run(["--check"]), 0)
            # A file changed by hand fails the check.
            with open(os.path.join(vendor, "garmin_mcp", "__init__.py"), "a", encoding="utf-8") as f:
                f.write("y = 2\n")
            self.assertEqual(run(["--check"]), 1)

    def test_dockerfile_pins_wants_one_of_each(self):
        with self.assertRaises(ValueError):
            self.vu.dockerfile_pins("ARG GARMIN_MCP_REF=abc\n")


def tracked(prefix):
    """The committed files under PREFIX (git ls-files), or None outside a git checkout."""
    if not shutil.which("git"):
        return None
    r = subprocess.run(["git", "-C", ROOT, "ls-files", "-z", "--", prefix], capture_output=True, text=True, check=False)
    return [f for f in r.stdout.split("\0") if f] if r.returncode == 0 else None


def build_wheel(out):
    """Build the wheel into OUT; the path of the .whl, or None when no builder is here."""
    uv = os.environ.get("UV") or shutil.which("uv")
    if uv:
        cmd = [uv, "build", "--wheel", "--out-dir", out, ROOT]
    elif importlib.util.find_spec("hatchling") is not None:
        code = "import sys, hatchling.build as b; print(b.build_wheel(sys.argv[1]))"
        cmd = [sys.executable, "-c", code, out]
    else:
        return None
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False, timeout=600)
    if r.returncode != 0:
        raise AssertionError(f"the wheel build failed: {(r.stderr or r.stdout)[-2000:]}")
    (name,) = [n for n in os.listdir(out) if n.endswith(".whl")]
    return os.path.join(out, name)


class Wheel(unittest.TestCase):
    """The built wheel holds exactly ext/ (no tests), the tool lists, upstream's code and the commands."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        path = build_wheel(cls.tmp.name)
        cls.missing = path is None
        if path is None:
            if REQUIRE_WHEEL:
                raise AssertionError("REQUIRE_WHEEL=1 but neither uv nor hatchling is here")
            return
        with zipfile.ZipFile(path) as z:
            cls.names = z.namelist()
            cls.entry_points = next(z.read(n).decode() for n in cls.names if n.endswith(".dist-info/entry_points.txt"))
        cls.files = [n for n in cls.names if ".dist-info/" not in n]

    def setUp(self):
        # Skipped per test, not in setUpClass, so scripts/ci-unittest.py's FULL_ALLOWED can name each test.
        if self.missing:
            self.skipTest("needs uv or hatchling to build the wheel")

    def test_ext_without_its_tests(self):
        ext = sorted(n[len("coach_garmin/") :] for n in self.files if n.startswith("coach_garmin/ext/"))
        self.assertIn("ext/launch.py", ext)
        self.assertIn("ext/mcp2_compat.py", ext)
        for name in self.names:
            with self.subTest(name=name):
                self.assertNotIn("/tests/", "/" + name)
                self.assertNotIn("__pycache__", name)
                self.assertFalse(name.endswith(".pyc"))
        committed = tracked("ext")
        if committed is not None:
            want = sorted(f for f in committed if not f.startswith("ext/tests/") and f != "ext/README.md")
            self.assertEqual(ext, want)

    def test_tool_lists_upstream_and_the_commands(self):
        self.assertIn("coach_garmin/__init__.py", self.files)
        self.assertIn("coach_garmin/config/enabled-tools.txt", self.files)
        self.assertIn("coach_garmin/config/enabled-tools-key.txt", self.files)
        upstream = sorted(n for n in self.files if n.startswith("garmin_mcp/"))
        entry = json.loads(read(os.path.join(ROOT, "vendor", "UPSTREAM.json")))
        self.assertEqual(upstream, sorted(entry["files"]))
        tops = {n.split("/", 1)[0] for n in self.files}
        self.assertEqual(tops, {"coach_garmin", "garmin_mcp"})
        self.assertEqual(
            {n for n in self.files if n.startswith("coach_garmin/") and not n.startswith("coach_garmin/ext/")},
            {
                "coach_garmin/__init__.py",
                "coach_garmin/config/enabled-tools.txt",
                "coach_garmin/config/enabled-tools-key.txt",
            },
        )
        self.assertIn("coach-garmin = coach_garmin:main", self.entry_points)
        self.assertIn("coach-garmin-login = coach_garmin:login_main", self.entry_points)


if __name__ == "__main__":
    unittest.main()
