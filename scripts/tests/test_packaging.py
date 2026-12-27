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
import types
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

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
        self.assertEqual(
            entries, {"coach-garmin": "main", "coach-mcp-for-garmin": "main", "coach-garmin-login": "login_main"}
        )
        module = load("coach_garmin_under_test", "packaging/coach_garmin/__init__.py")
        for func in entries.values():
            self.assertTrue(callable(getattr(module, func)))
        self.assertEqual(module.EXT, os.path.join(ROOT, "packaging", "coach_garmin", "ext"))
        self.assertEqual(module.SOURCE_ROOT, ROOT)

    def test_the_bundle_checkbox_turns_on_the_local_database(self):
        """The bundle's local_db checkbox arrives as LOCAL_DB=true or false (docs/local-database.md)."""
        module = load("coach_garmin_checkbox_test", "packaging/coach_garmin/__init__.py")
        plans = {"PLAN_TOOLS": "on", "PLAN_TRACKING": "on", "ACTIVITY_FEEDBACK": "on"}
        cases = [
            # full mode: the database, the check-in, the stored analyses and the plans; never PLAN_WRITES.
            (
                {"GARMIN_AUTH": "full", "LOCAL_DB": "true"},
                {"GARMIN_AUTH": "full", "LOCAL_DB": "on", "CHECKIN": "on", "ANALYSIS_STORE": "on", **plans},
            ),
            # key mode has no plan tools.
            (
                {"GARMIN_AUTH": " key ", "LOCAL_DB": "True"},
                {"GARMIN_AUTH": " key ", "LOCAL_DB": "on", "CHECKIN": "on", "ANALYSIS_STORE": "on"},
            ),
            # A switch already set keeps its value.
            (
                {"GARMIN_AUTH": "full", "LOCAL_DB": "true", "CHECKIN": "off"},
                {"GARMIN_AUTH": "full", "LOCAL_DB": "on", "CHECKIN": "off", "ANALYSIS_STORE": "on", **plans},
            ),
            ({"GARMIN_AUTH": "full", "LOCAL_DB": "false"}, {"GARMIN_AUTH": "full", "LOCAL_DB": "off"}),
            # The server's own values, and none, are left for its own check.
            ({"LOCAL_DB": "on"}, {"LOCAL_DB": "on"}),
            ({"LOCAL_DB": "/tmp/x.db"}, {"LOCAL_DB": "/tmp/x.db"}),
            ({"LOCAL_DB": "yes"}, {"LOCAL_DB": "yes"}),
            ({}, {}),
        ]
        for env, want in cases:
            with self.subTest(env=env):
                got = dict(env)
                module.local_db_checkbox(got)
                self.assertEqual(got, want)
                self.assertNotIn("PLAN_WRITES", got)
        # The switches it turns on are the ones the server reads, and the server accepts them all together.
        ext = os.path.join(ROOT, "ext")
        sys.path.insert(0, ext)
        self.addCleanup(sys.path.remove, ext)
        import feature_config

        for auth in ("full", "key"):
            with self.subTest(auth=auth):
                # An absolute home on this system ("/home/x" has no drive on Windows).
                home = os.path.join(os.path.abspath(os.sep), "home", "x")
                env = {"GARMIN_AUTH": auth, "LOCAL_DB": "true", "HOME": home}
                module.local_db_checkbox(env)
                self.assertEqual(feature_config.problems(env), [])
                self.assertTrue(feature_config.load(env).local_db)

    def test_coach_garmin_starts_the_server_as_a_local_install(self):
        """main() runs launch.main(local_install=True) over stdio: the login error names coach-garmin-login. A
        plain launch.py over stdio (the eval harness) keeps the hosted server's texts (ext/tests/test_launch.py)."""
        module = load("coach_garmin_main_test", "packaging/coach_garmin/__init__.py")
        calls = []
        fake = types.ModuleType("launch")
        fake.main = lambda *a, **k: calls.append((a, k))
        clock = types.SimpleNamespace(check_report_tz=lambda environ: ["REPORT_TZ is not set: x"])
        with (
            mock.patch.dict(sys.modules, {"launch": fake, "status_common": clock}),
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(module, "_ext_on_path"),
            mock.patch.object(sys, "stderr", io.StringIO()),
            mock.patch.object(sys, "stdout", io.StringIO()),
        ):
            os.environ.pop("GARMIN_MCP_TRANSPORT", None)
            module.main()
            self.assertEqual(os.environ["GARMIN_MCP_TRANSPORT"], "stdio")
            # stderr is reworded; stdout, the MCP protocol, is left as it is.
            self.assertIsInstance(sys.stderr, module.Reworded)
            self.assertIsInstance(sys.stdout, io.StringIO)
            self.assertIn("coach-garmin: REPORT_TZ is not set", sys.stderr.getvalue())  # said, and started all the same
        self.assertEqual(calls, [((), {"local_install": True})])

    def test_upstream_wording_names_this_projects_command(self):
        """1.4.2: what upstream's login and server print names coach-garmin-login and Claude, not
        garmin-mcp-auth and "your MCP client"; vendor/ itself is unchanged."""
        module = load("coach_garmin_wording_test", "packaging/coach_garmin/__init__.py")
        out = io.StringIO()
        stream = module.Reworded(out)
        print("1. Add the server to your MCP client (e.g., Claude Desktop)", file=stream)
        print("\nRun 'garmin-mcp-auth --force-reauth' to re-authenticate.", file=stream)
        print("  3. Restart your MCP client\n", file=stream)
        stream.writelines(["Garmin MCP Pre-Authentication Tool\n"])
        text = out.getvalue()
        self.assertIn("Add Coach MCP for Garmin to Claude (docs/local-install.md, step 2)", text)
        self.assertIn("Run 'coach-garmin-login --force-reauth'", text)
        self.assertIn("3. Restart Claude\n", text)
        self.assertIn("Coach MCP for Garmin: Garmin login", text)
        self.assertEqual(stream.getvalue(), text)  # anything else goes to the wrapped stream
        # Every string upstream's login and server can print, reworded, keeps neither phrase.
        vendor = os.path.join(ROOT, "vendor", "garmin_mcp")
        seen = 0
        for name in ("auth_cli.py", "__init__.py", "token_utils.py"):
            source = read(os.path.join(vendor, name))
            for literal in re.findall(r'(?:f?"((?:[^"\\\n]|\\.)*)")', source):
                if "garmin-mcp-auth" in literal or "MCP client" in literal or "Garmin MCP" in literal:
                    seen += 1
                    with self.subTest(literal=literal):
                        after = module.reword(literal)
                        self.assertNotIn("garmin-mcp-auth", after)
                        self.assertNotRegex(after, r"(to|your) MCP client|Garmin MCP (server|Pre-)")
        self.assertGreater(seen, 10)
        # The epilog of --help is one triple-quoted string: every example line names this command.
        epilog = re.search(r'epilog="""(.*?)"""', read(os.path.join(vendor, "auth_cli.py")), re.S).group(1)
        self.assertNotIn("garmin-mcp-auth", module.reword(epilog))
        self.assertIn("coach-garmin-login --verify", module.reword(epilog))

    def test_coach_garmin_login_rewords_both_streams(self):
        module = load("coach_garmin_login_test", "packaging/coach_garmin/__init__.py")
        printed = []
        fake_cli = types.ModuleType("garmin_mcp.auth_cli")

        def upstream_main():
            print("Run 'garmin-mcp-auth' without --verify to authenticate.")
            print("Run: garmin-mcp-auth", file=sys.stderr)
            printed.append((sys.stdout, sys.stderr))

        fake_cli.main = upstream_main
        fake_pkg = types.ModuleType("garmin_mcp")
        fake_compat = types.ModuleType("mcp2_compat")
        fake_compat.register_finder = lambda: None
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(
                sys.modules, {"garmin_mcp": fake_pkg, "garmin_mcp.auth_cli": fake_cli, "mcp2_compat": fake_compat}
            ),
            mock.patch.object(module, "_ext_on_path"),
            mock.patch.object(sys, "stdout", out),
            mock.patch.object(sys, "stderr", err),
        ):
            module.login_main()
        self.assertEqual(out.getvalue(), "Run 'coach-garmin-login' without --verify to authenticate.\n")
        self.assertEqual(err.getvalue(), "Run: coach-garmin-login\n")

    def test_the_login_without_a_terminal_says_so(self):
        module = load("coach_garmin_eof_test", "packaging/coach_garmin/__init__.py")
        cli = types.SimpleNamespace(main=mock.Mock(side_effect=EOFError))
        compat = types.SimpleNamespace(register_finder=lambda: None)
        fakes = {"garmin_mcp": types.ModuleType("garmin_mcp"), "garmin_mcp.auth_cli": cli, "mcp2_compat": compat}
        with mock.patch.dict(sys.modules, fakes), mock.patch.object(module, "_ext_on_path"):
            with mock.patch.object(module, "reword_streams"), self.assertRaises(SystemExit) as stop:
                module.login_main()
        self.assertIn("run it in a terminal", str(stop.exception.code))

    def test_from_the_sources_ext_and_vendor_go_on_the_path(self):
        """Run from a checkout or the .mcpb folder (no coach_garmin/ext/): ROOT/ext, and ROOT/vendor when
        garmin_mcp is not installed."""
        module = load("coach_garmin_path_test", "packaging/coach_garmin/__init__.py")
        saved = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), saved))
        wanted = [os.path.join(ROOT, "ext"), os.path.join(ROOT, "vendor")]
        sys.path[:] = [p for p in sys.path if p not in wanted]
        with mock.patch.object(module.importlib.util, "find_spec", return_value=None):
            module._ext_on_path()
        self.assertEqual(sys.path[:2], wanted)
        main = read(os.path.join(ROOT, "packaging", "coach_garmin", "__main__.py"))
        self.assertIn("from coach_garmin import main", main)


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

    def test_ci_compares_vendor_with_the_pinned_archive(self):
        # Security review X4: the test above trusts UPSTREAM.json, a file of the same commit; CI's --check does not.
        workflow = read(os.path.join(ROOT, ".github", "workflows", "local-install.yml"))
        self.assertIn("\npermissions:\n  contents: read\n", workflow)
        job = workflow.split("\n  local-install:\n", 1)[1]
        self.assertIn("run: python -B scripts/vendor-upstream.py --check\n", job)
        self.assertNotIn("permissions:", job)  # the workflow's own: contents: read
        self.assertNotIn("secrets.", job)

    def test_a_release_waits_for_the_local_install_checks_too(self):
        job = read(os.path.join(ROOT, ".github", "workflows", "release-image.yml")).split("\n  ci-passed:\n", 1)[1]
        self.assertIn("for workflow in ci.yml local-install.yml; do", job)
        self.assertIn('if [ "$waiting" = 0 ]; then exit 0; fi', job)  # both passed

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
                "coach_garmin/__main__.py",
                "coach_garmin/config/enabled-tools.txt",
                "coach_garmin/config/enabled-tools-key.txt",
            },
        )
        self.assertIn("coach-garmin = coach_garmin:main", self.entry_points)
        self.assertIn("coach-mcp-for-garmin = coach_garmin:main", self.entry_points)
        self.assertIn("coach-garmin-login = coach_garmin:login_main", self.entry_points)


def committed_tree(dest):
    """Extract `git archive HEAD` into DEST with build-mcpb's own helper; False outside a git checkout."""
    if not shutil.which("git") or tracked("ext") is None:
        return False
    load("build_mcpb_tree", "scripts/build-mcpb.py").extract_ref("HEAD", dest)
    return True


class Bundle(unittest.TestCase):
    """scripts/build-mcpb.py: the .mcpb is the same bytes on every build, holds what the server needs and a
    manifest that fits the v0.4 schema and the server's settings."""

    def setUp(self):
        self.bm = load("build_mcpb_under_test", "scripts/build-mcpb.py")
        self.template = json.loads(read(os.path.join(ROOT, "packaging", "mcpb", "manifest.json")))

    def fake_tree(self, tmp):
        for rel, text in (
            ("pyproject.toml", '[project]\nversion = "1.2.3"\n'),
            ("uv.lock", "version = 1\n"),
            ("LICENSE", "MIT\n"),
            ("NOTICE", "notice\n"),
            ("packaging/coach_garmin/__init__.py", ""),
            ("packaging/mcpb/manifest.json", json.dumps(self.template)),
            ("ext/version.py", 'VERSION = "1.2.3"\n'),
            ("ext/launch.py", "x = 1\n"),
            ("ext/README.md", "notes\n"),
            ("ext/tests/test_x.py", "t\n"),
            ("ext/__pycache__/launch.cpython-312.pyc", "\0"),
            ("config/enabled-tools.txt", "get_stats\n"),
            ("config/enabled-tools-key.txt", "get_stats\n"),
            ("config/requirements-core.txt", "x\n"),
            ("vendor/garmin_mcp/__init__.py", ""),
            ("vendor/UPSTREAM.json", "{}\n"),
            ("README.md", "readme\n"),
        ):
            path = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

    def test_the_same_bytes_with_the_files_the_server_needs(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fake_tree(tmp)
            data, version = self.bm.bundle(tmp)
            again, _ = self.bm.bundle(tmp)
            # Another file time does not change the bytes.
            os.utime(os.path.join(tmp, "ext", "launch.py"), (1, 1))
            self.assertEqual(self.bm.bundle(tmp)[0], data)
        self.assertEqual((data, version), (again, "1.2.3"))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            names = [i.filename for i in infos]
            built = json.loads(z.read("manifest.json"))
        self.assertEqual(
            names,
            [
                "LICENSE",
                "NOTICE",
                "config/enabled-tools-key.txt",
                "config/enabled-tools.txt",
                "ext/launch.py",
                "ext/version.py",
                "manifest.json",
                "packaging/coach_garmin/__init__.py",
                "pyproject.toml",
                "uv.lock",
                "vendor/garmin_mcp/__init__.py",
            ],
        )
        for info in infos:
            with self.subTest(name=info.filename):
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(info.external_attr >> 16, 0o100644)
        self.assertEqual(built, {**self.template, "version": "1.2.3"})

    def test_a_missing_file_or_another_version_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.fake_tree(tmp)
            with open(os.path.join(tmp, "pyproject.toml"), "w", encoding="utf-8") as f:
                f.write('[project]\nversion = "1.2.4"\n')
            with self.assertRaises(ValueError):
                self.bm.bundle(tmp)
            with open(os.path.join(tmp, "pyproject.toml"), "w", encoding="utf-8") as f:
                f.write('[project]\nversion = "1.2.3"\n')
            os.remove(os.path.join(tmp, "uv.lock"))
            with self.assertRaises(ValueError):
                self.bm.bundle(tmp)

    def test_the_committed_tree_builds_and_holds_no_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            if not committed_tree(tmp):
                self.skipTest("needs git and a checkout")
            data, version = self.bm.bundle(tmp)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            built = json.loads(z.read("manifest.json"))
        self.assertEqual(built["version"], version)
        self.assertIn("ext/launch.py", names)
        self.assertIn("vendor/garmin_mcp/LICENSE", names)
        self.assertIn("packaging/coach_garmin/__main__.py", names)
        self.assertIn(built["server"]["entry_point"], names)
        self.assertFalse([n for n in names if n.startswith("ext/tests/") or n == "ext/README.md"])
        self.assertFalse([n for n in names if n.startswith((".venv/", "server/lib/", "server/venv/"))])

    def test_the_manifest_fits_the_schema_and_the_server(self):
        manifest = {**self.template, "version": "1.2.3"}
        try:
            import jsonschema
        except ImportError:
            jsonschema = None
        if jsonschema is not None:
            schema = json.loads(read(os.path.join(HERE, "mcpb-manifest-v0.4.schema.json")))
            jsonschema.validate(manifest, schema)
        self.assertEqual(manifest["manifest_version"], "0.4")
        self.assertEqual(manifest["server"]["type"], "uv")
        config = manifest["server"]["mcp_config"]
        self.assertEqual(config["command"], "uv")
        # Exactly uv.lock's packages (--frozen), each checked by its hash, on the image's Python (3.14), from the
        # bundle's own folder. The project itself is not built (security review X5): pyproject.toml's
        # `[tool.uv] package = false` makes it virtual in uv.lock, so no build backend runs (hatchling and its
        # dependencies are in no lock). `uv run` has no --no-install-project (uv 0.13.13 refuses it). The server
        # runs from the bundle's sources (the manifest's entry_point), which find ext/ and vendor/ beside
        # packaging/.
        self.assertEqual(
            config["args"],
            [
                "run",
                "--frozen",
                "--python",
                "3.14",
                "--directory",
                "${__dirname}",
                "python",
                manifest["server"]["entry_point"],
            ],
        )
        self.assertRegex(table(read(PYPROJECT), "tool.uv"), r"(?m)^package = false$")
        self.assertRegex(
            read(UV_LOCK), r'(?m)^name = "coach-mcp-for-garmin"\nversion = "[^"]+"\nsource = \{ virtual = "\." \}$'
        )
        self.assertEqual(manifest["server"]["entry_point"], "packaging/coach_garmin/__main__.py")
        self.assertEqual(manifest["compatibility"]["runtimes"]["python"], ">=3.12")
        # Every variable is a real setting, filled from a user_config entry of the same name; only the key and
        # the local database are optional, and only the key is secret. GARMIN_AUTH has no default, as in the
        # server and server.json.
        example = read(os.path.join(ROOT, ".env.example"))
        users = manifest["user_config"]
        for name, value in config["env"].items():
            with self.subTest(name=name):
                self.assertRegex(example, r"(?m)^#? ?%s=" % name)
                self.assertEqual(value, "${user_config.%s}" % name.lower())
        self.assertEqual(set(users), {name.lower() for name in config["env"]})
        self.assertTrue(users["garmin_personal_api_key"]["sensitive"])
        self.assertFalse(users["garmin_personal_api_key"]["required"])
        self.assertNotIn("default", users["garmin_auth"])
        self.assertTrue(users["garmin_auth"]["required"] and users["report_tz"]["required"])
        self.assertEqual(
            [k for k, v in users.items() if v.get("sensitive")], ["garmin_personal_api_key"], "only the key is secret"
        )
        # The local database is a checkbox, off unless ticked (docs/local-install.md); the launcher turns its
        # true or false into LOCAL_DB's on or off.
        local = users["local_db"]
        self.assertEqual((local["type"], local["required"], local["default"]), ("boolean", False, False))
        self.assertEqual(local["title"], "Keep plans, check-ins and analyses on this computer")

    def test_server_json_must_name_the_release_file_and_its_hash(self):
        sha = "a" * 64
        url = self.bm.RELEASE_URL.format(version="1.2.3")
        self.assertEqual(load("ci_checks_for_url", "scripts/ci-checks.py").MCPB_URL, self.bm.RELEASE_URL)
        self.assertEqual(
            url, "https://github.com/ivgenich/coach-mcp-for-garmin/releases/download/v1.2.3/coach-mcp-for-garmin.mcpb"
        )
        good = {"packages": [{"registryType": "oci"}, {"registryType": "mcpb", "identifier": url, "fileSha256": sha}]}
        self.assertEqual(self.bm.server_json_problems(json.dumps(good), "1.2.3", sha), [])
        (problem,) = self.bm.server_json_problems(json.dumps(good), "1.2.3", "b" * 64)
        self.assertIn("run scripts/build-mcpb.py --write-server-json", problem)
        (problem,) = self.bm.server_json_problems(json.dumps(good), "1.2.4", sha)
        self.assertIn("identifier must be", problem)
        (problem,) = self.bm.server_json_problems(json.dumps({"packages": []}), "1.2.3", sha)
        self.assertIn("one mcpb package", problem)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "server.json")
            old = self.bm.RELEASE_URL.format(version="1.2.2")
            text = '{\n  "packages": [\n    {"identifier": "%s",\n     "fileSha256": "%s"}\n  ]\n}\n' % (old, "0" * 64)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            self.bm.write_server_json(path, "1.2.3", sha)
            self.assertEqual(read(path), text.replace(old, url).replace("0" * 64, sha))
            with open(path, "w", encoding="utf-8") as f:
                f.write("{}")
            with self.assertRaises(ValueError):
                self.bm.write_server_json(path, "1.2.3", sha)


FAKE_SERVER = """
import json, sys
tools = json.loads(sys.argv[1])
mode = sys.argv[2]
if mode == "exit":
    sys.exit(3)
for line in sys.stdin:
    msg = json.loads(line)
    if mode == "noise":
        print("hello from print()", flush=True)
    if msg.get("method") == "initialize":
        info = {"name": "coach-mcp-for-garmin", "version": "1.2.3"}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"serverInfo": info}}), flush=True)
    elif msg.get("method") == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": tools}}), flush=True)
"""


class StdioProbe(unittest.TestCase):
    """scripts/ci-stdio-probe.py against a stand-in server: the names, the hints and a server that fails."""

    def setUp(self):
        self.sp = load("ci_stdio_probe_under_test", "scripts/ci-stdio-probe.py")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.server = os.path.join(tmp.name, "server.py")
        with open(self.server, "w", encoding="utf-8") as f:
            f.write(FAKE_SERVER)
        self.list = os.path.join(tmp.name, "tools.txt")
        with open(self.list, "w", encoding="utf-8") as f:
            f.write("# tools\nget_stats\nget_activities  # a comment\n")

    def run_probe(self, tools, mode="ok", version="1.2.3"):
        cmd = [sys.executable, "-I", self.server, json.dumps(tools), mode]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = self.sp.main(["--tools", self.list, "--version", version, "--timeout", "30", "--", *cmd])
        return code, out.getvalue()

    def tool(self, name, read_only=True):
        return {"name": name, "annotations": {"readOnlyHint": read_only}}

    def test_the_listed_names_and_read_only_hints_pass(self):
        code, out = self.run_probe([self.tool("get_stats"), self.tool("get_activities")])
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("PASS "), 4)

    def test_a_ctx_property_in_an_input_schema_fails(self):
        # H1 of 1.4.2: on Python 3.14 plan_commit listed ctx and ran without the confirmation round.
        bad = dict(self.tool("get_activities"), inputSchema={"type": "object", "properties": {"ctx": {}}})
        code, out = self.run_probe([self.tool("get_stats"), bad])
        self.assertEqual(code, 1)
        self.assertIn("no input schema has a ctx property; has: get_activities", out)

    def test_another_list_a_write_tool_or_another_version_fails(self):
        for tools, version, want in (
            ([self.tool("get_stats")], "1.2.3", "missing get_activities"),
            ([self.tool("get_stats"), self.tool("get_activities"), self.tool("x")], "1.2.3", "not expected x"),
            ([self.tool("get_stats"), self.tool("get_activities", False)], "1.2.3", "not: get_activities"),
            ([self.tool("get_stats"), {"name": "get_activities"}], "1.2.3", "not: get_activities"),
            ([self.tool("get_stats"), self.tool("get_activities")], "1.2.4", "FAIL serverInfo"),
        ):
            with self.subTest(want=want):
                code, out = self.run_probe(tools, version=version)
                self.assertEqual(code, 1)
                self.assertIn(want, out)

    def test_the_bundle_command_comes_from_its_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = {
                "server": {"mcp_config": {"command": "uv", "args": ["run", "--directory", "${__dirname}", "x"]}}
            }
            with open(os.path.join(tmp, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f)
            self.assertEqual(self.sp.mcpb_command(tmp), ["uv", "run", "--directory", os.path.abspath(tmp), "x"])

    def test_a_server_that_exits_or_prints_to_stdout_fails(self):
        code, out = self.run_probe([], mode="exit")
        self.assertEqual(code, 1)
        self.assertIn("exited (status 3)", out)
        code, out = self.run_probe([self.tool("get_stats"), self.tool("get_activities")], mode="noise")
        self.assertEqual(code, 1)
        self.assertIn("not JSON", out)


if __name__ == "__main__":
    unittest.main()
