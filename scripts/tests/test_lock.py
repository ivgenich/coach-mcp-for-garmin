"""Tests for scripts/lock.py, the generator of the hash-pinned requirements files.

Standard library only; no network and no pip run: PyPI's answers and pip's resolve are stand-ins. That the
generator reproduces the committed files is checked by running it (`scripts/lock.sh --check`), which needs PyPI.
"""

import datetime
import importlib.util
import os
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
ROOT = os.path.dirname(SCRIPTS)


def load():
    spec = importlib.util.spec_from_file_location("lock_under_test", os.path.join(SCRIPTS, "lock.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


lock = load()


def wheel(name, digit):
    return {
        "filename": name,
        "packagetype": "bdist_wheel",
        "digests": {"sha256": digit * 64},
        "upload_time_iso_8601": "2026-01-01T00:00:00.000000Z",
    }


def sdist(name, digit):
    return {**wheel(name, digit), "packagetype": "sdist"}


class WheelChoice(unittest.TestCase):
    def test_kind_of_a_wheel_for_python_3_14(self):
        cases = {
            ("cp314", "cp314"): "cp",
            ("cp310", "abi3"): "abi3",
            ("cp314", "abi3"): "abi3",
            ("py3", "none"): "pure",
            ("py2.py3", "none"): "pure",
            ("cp315", "abi3"): "",
            ("cp312", "cp312"): "",
            ("cp315", "cp315"): "",
            ("pp314", "pypy314_pp80"): "",
            ("cp314", "cp314t"): "",
            ("py2", "none"): "",
        }
        for (py, abi), want in cases.items():
            with self.subTest(py=py, abi=abi):
                self.assertEqual(lock.wheel_kind(py.split("."), abi.split(".")), want)

    def test_platform_scopes(self):
        cases = {
            "any": (True, True, True),
            "macosx_11_0_arm64": (True, True, True),
            "manylinux2014_x86_64": (True, True, True),
            "manylinux_2_28_aarch64": (True, True, True),
            "manylinux2014_s390x": (False, True, True),
            "musllinux_1_2_x86_64": (False, False, True),
            "win_amd64": (False, False, True),
        }
        for plat, want in cases.items():
            with self.subTest(plat=plat):
                self.assertEqual(tuple(lock.platform_in_scope([plat], s) for s in ("image", "posix", "all")), want)
        # A wheel with several platform tags fits when one of them does.
        self.assertTrue(lock.platform_in_scope(["manylinux1_i686", "manylinux_2_28_x86_64"], "image"))

    def test_hashes_are_the_installable_wheels_in_scope_sorted(self):
        files = [
            wheel("pkg-1.0-cp314-cp314-manylinux2014_x86_64.manylinux_2_17_x86_64.whl", "c"),
            wheel("pkg-1.0-cp314-cp314-macosx_11_0_arm64.whl", "a"),
            wheel("pkg-1.0-cp314-cp314-manylinux2014_s390x.whl", "d"),
            wheel("pkg-1.0-cp314-cp314-win_amd64.whl", "e"),
            wheel("pkg-1.0-cp313-cp313-macosx_11_0_arm64.whl", "f"),
            wheel("pkg-1.0-py3-none-any.whl", "b"),
            sdist("pkg-1.0.tar.gz", "9"),
        ]
        self.assertEqual(lock.wanted_hashes(files, "image"), ["a" * 64, "b" * 64, "c" * 64])
        self.assertEqual(lock.wanted_hashes(files, "posix"), ["a" * 64, "b" * 64, "c" * 64, "d" * 64])
        self.assertEqual(lock.wanted_hashes(files, "all"), ["a" * 64, "b" * 64, "c" * 64, "d" * 64, "e" * 64])

    def test_abi3_wheels_count_only_when_no_wheel_is_built_for_3_14(self):
        abi3 = [
            wheel("pkg-1.0-cp310-abi3-manylinux2014_x86_64.whl", "1"),
            wheel("pkg-1.0-cp310-abi3-manylinux2014_i686.whl", "2"),
        ]
        own = [wheel("pkg-1.0-cp314-cp314-manylinux2014_x86_64.whl", "3")]
        self.assertEqual(lock.wanted_hashes(abi3, "posix"), ["1" * 64, "2" * 64])
        self.assertEqual(lock.wanted_hashes(abi3 + own, "posix"), ["3" * 64])  # also not the i686 abi3 wheel

    def test_a_version_without_a_wheel_gets_its_sdist(self):
        files = [sdist("fitparse-1.2.0.tar.gz", "7"), wheel("fitparse-1.2.0-cp311-cp311-win_amd64.whl", "8")]
        self.assertEqual(lock.wanted_hashes(files, "image"), ["7" * 64])
        with self.assertRaisesRegex(ValueError, "no wheel for Python 3.14 and no sdist"):
            lock.wanted_hashes(files[1:], "image")

    def test_a_wheel_name_with_a_build_tag(self):
        self.assertEqual(
            lock.wheel_tags("pkg-1.0-1-cp312-cp312-manylinux2014_x86_64.whl"),
            (["cp312"], ["cp312"], ["manylinux2014_x86_64"]),
        )
        self.assertIsNone(lock.wheel_tags("pkg-1.0.tar.gz"))


class Text(unittest.TestCase):
    def test_the_header_is_the_leading_comment_lines(self):
        text = "# one\n#\n# two\na==1 \\\n    --hash=sha256:" + "0" * 64 + "\n# not a header\n"
        header, body = lock.split_header(text)
        self.assertEqual(header, "# one\n#\n# two\n")
        self.assertEqual(header + body, text)
        self.assertEqual(lock.split_header("# only\n"), ("# only\n", ""))

    def test_pins_are_read_with_normalised_names(self):
        text = "Typing_Extensions==4.16.0 \\\n    --hash=sha256:x\nmcp==2.3.0\n# c==1\npsycopg-binary==3.3.8 --hash=sha256:y\n"
        self.assertEqual(lock.pins_of(text), {"typing-extensions": "4.16.0", "mcp": "2.3.0", "psycopg-binary": "3.3.8"})

    def test_the_body_is_ordered_by_the_packages_own_names_and_written_normalised(self):
        pins = {
            "typing-extensions": ("4.16.0", "typing_extensions"),
            "typing-inspection": ("0.4.5", "typing-inspection"),
            "pyjwt": ("2.15.1", "PyJWT"),
        }
        hashes = {"typing-extensions": ["b" * 64], "typing-inspection": ["c" * 64], "pyjwt": ["a" * 64, "d" * 64]}
        self.assertEqual(
            lock.body_text(pins, hashes, False),
            (
                "pyjwt==2.15.1 \\\n    --hash=sha256:" + "a" * 64 + " \\\n    --hash=sha256:" + "d" * 64 + "\n"
                "typing-inspection==0.4.5 \\\n    --hash=sha256:" + "c" * 64 + "\n"
                "typing-extensions==4.16.0 \\\n    --hash=sha256:" + "b" * 64 + "\n"
            ),
        )
        self.assertEqual(
            lock.body_text({"a": ("1", "a")}, {"a": ["e" * 64]}, True), "a==1 --hash=sha256:" + "e" * 64 + "\n"
        )

    def test_the_dockerfiles_offline_recheck_list(self):
        with open(os.path.join(ROOT, "Dockerfile"), encoding="utf-8") as handle:
            found = lock.dockerfile_requirements(handle.read())
        names = [lock.norm(lock.re.split(r"[=<>!~]", item, maxsplit=1)[0]) for item in found]
        self.assertEqual(names, ["python-dotenv", "garminconnect", "requests", "fitparse", "mcp"])
        with open(os.path.join(ROOT, "constraints.txt"), encoding="utf-8") as handle:
            pinned = lock.pins_of(handle.read())
        # The Dockerfile's exact pins are constraints.txt's (pin-drift checks it too): lock.py resolves this list.
        for item in found:
            if "==" in item:
                name, version = item.split("==")
                self.assertEqual(pinned[lock.norm(name)], version, item)
        with self.assertRaisesRegex(ValueError, "list was not found"):
            lock.dockerfile_requirements("FROM python\nRUN pip install x\n")


class Recipes(unittest.TestCase):
    def test_every_recipe_names_a_file_of_the_repository(self):
        self.assertEqual(set(lock.ORDER), set(lock.RECIPES) | set(lock.PIP_COMPILE))
        for name, recipe in lock.RECIPES.items():
            with self.subTest(name=name):
                self.assertTrue(os.path.isfile(os.path.join(ROOT, recipe["file"])), recipe["file"])
                self.assertIn(recipe["scope"], ("image", "posix", "all"))
                for other in recipe.get("minus", ()):
                    self.assertIn(other, lock.RECIPES)
        for out_rel, in_rel in lock.PIP_COMPILE.values():
            self.assertTrue(os.path.isfile(os.path.join(ROOT, out_rel)), out_rel)
            self.assertTrue(os.path.isfile(os.path.join(ROOT, in_rel)), in_rel)

    def test_every_hashed_file_in_the_repository_has_a_recipe(self):
        """A new hash-pinned file that lock.sh does not know would be regenerated by hand again."""
        covered = {r["file"] for r in lock.RECIPES.values()} | {out for out, _ in lock.PIP_COMPILE.values()}
        found = set()
        for folder in ("config", ".github", "evals", "scripts"):
            for name in os.listdir(os.path.join(ROOT, folder)):
                rel = f"{folder}/{name}"
                if name.endswith(".txt") and os.path.isfile(os.path.join(ROOT, rel)):
                    with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
                        if "--hash=sha256:" in handle.read():
                            found.add(rel)
        self.assertEqual(found, covered)

    def build(self, name, resolved, files, upgrade=False, uploaded="2026-01-01T00:00:00.000000Z"):
        """build_hashed() with pip's resolve and PyPI replaced; returns (text, the resolve's arguments)."""
        seen = {}

        def fake_resolve(requirements, constraint_files, extra, work):
            texts = []
            for path in constraint_files:
                with open(path, encoding="utf-8") as handle:
                    texts.append(handle.read())
            seen.update(requirements=requirements, constraints=texts, extra=extra)
            return dict(resolved)

        class FakePyPI:
            def files(self, pkg, version):
                return files[(pkg, version)]

            def uploaded(self, pkg, version):
                return datetime.datetime.fromisoformat(uploaded.replace("Z", "+00:00"))

        with tempfile.TemporaryDirectory() as work, mock.patch.object(lock, "resolve", fake_resolve):
            text = lock.build_hashed(name, FakePyPI(), work, upgrade, datetime.date(2026, 12, 1))
        return text, seen

    def test_the_key_file_is_one_package_at_the_constraints_pin_without_dependencies(self):
        pkg = "garmin-connect-personal-api-python"
        with open(os.path.join(ROOT, "constraints.txt"), encoding="utf-8") as handle:
            version = lock.pins_of(handle.read())[pkg]
        text, seen = self.build(
            "key", {pkg: (version, pkg)}, {(pkg, version): [wheel(f"x-{version}-py3-none-any.whl", "a")]}
        )
        self.assertEqual(seen["requirements"], [f"{pkg}=={version}"])
        self.assertIn("--no-deps", seen["extra"])
        self.assertTrue(text.endswith(f"{pkg}=={version} --hash=sha256:{'a' * 64}\n"))
        self.assertTrue(text.startswith("#"))  # the header is kept

    def test_the_fuzz_file_is_atheris_resolved_for_linux_from_any_machine(self):
        """atheris has wheels for Linux x86_64 only (no macOS wheel): its resolve names that platform, so a Mac
        locks it too, and constraints.txt has no say (atheris is in no other file). Only the cp314 wheel."""
        name = "atheris-3.1.0-cp314-cp314-manylinux2014_x86_64.manylinux_2_17_x86_64.whl"
        files = {("atheris", "3.1.0"): [wheel(name, "a"), wheel(name.replace("cp314", "cp315"), "b")]}
        text, seen = self.build("fuzz", {"atheris": ("3.1.0", "atheris")}, files)
        self.assertEqual(seen["requirements"], ["atheris"])
        self.assertEqual(seen["extra"], lock.LINUX_TARGET)
        self.assertEqual(seen["constraints"], ["atheris==3.1.0\n"])  # the file's own pin, not constraints.txt
        self.assertTrue(text.endswith(f"atheris==3.1.0 \\\n    --hash=sha256:{'a' * 64}\n"))

    def test_a_plain_run_holds_the_files_own_versions_and_an_upgrade_applies_the_cooldown(self):
        resolved = {"coverage": ("7.0", "coverage")}
        files = {("coverage", "7.0"): [wheel("coverage-7.0-py3-none-any.whl", "a")]}
        _, seen = self.build("test", resolved, files)
        self.assertEqual(len(seen["constraints"]), 2)  # constraints.txt and the file's own pins
        self.assertRegex(seen["constraints"][1], r"(?m)^hypothesis==\S+$")
        self.assertNotIn("--uploaded-prior-to", seen["extra"])
        _, seen = self.build("test", resolved, files, upgrade=True)
        self.assertEqual(len(seen["constraints"]), 1)
        self.assertEqual(seen["extra"][-2:], ("--uploaded-prior-to", "2026-11-17T00:00:00Z"))

    def test_a_pin_of_constraints_txt_wins_over_the_files_own(self):
        """Moving a pin in constraints.txt is how a package of the core file is bumped: the file's old pin of
        it must not be passed to pip as a second, conflicting constraint."""
        with open(os.path.join(ROOT, "constraints.txt"), encoding="utf-8") as handle:
            pinned = lock.pins_of(handle.read())
        resolved = {"requests": (pinned["requests"], "requests")}
        files = {("requests", pinned["requests"]): [wheel("requests-1-py3-none-any.whl", "a")]}
        old_core = (
            "# header\nrequests==0.0.1 \\\n    --hash=sha256:"
            + "0" * 64
            + "\nleftover==9 \\\n    --hash=sha256:"
            + "1" * 64
            + "\n"
        )
        real_read = lock.read
        with mock.patch.object(
            lock, "read", lambda rel: old_core if rel == lock.RECIPES["core"]["file"] else real_read(rel)
        ):
            text, seen = self.build("core", resolved, files)
        self.assertEqual(len(seen["constraints"]), 2)
        self.assertNotIn("requests", seen["constraints"][1])  # only constraints.txt speaks for it
        self.assertEqual(seen["constraints"][1], "leftover==9\n")
        self.assertIn(f"requests=={pinned['requests']} ", text)
        self.assertTrue(text.startswith("# header\n"))

    def test_packages_another_file_installs_are_left_out(self):
        with open(os.path.join(ROOT, "config", "requirements-core.txt"), encoding="utf-8") as handle:
            core = lock.pins_of(handle.read())
        resolved = {"requests": (core["requests"], "requests"), "newpkg": ("1.0", "newpkg")}
        files = {("newpkg", "1.0"): [wheel("newpkg-1.0-py3-none-any.whl", "a")]}
        text, _ = self.build("telemetry", resolved, files)
        self.assertEqual(lock.pins_of(lock.split_header(text)[1]), {"newpkg": "1.0"})

    def test_the_history_file_leaves_orjson_out(self):
        """orjson (langsmith's optional fast JSON) is dropped from the resolve on purpose; a resolve without it
        gets a note, so a stale entry is seen."""
        self.assertIn("orjson", lock.RECIPES["history"]["left_out"])
        with open(os.path.join(ROOT, "config", "requirements-history.txt"), encoding="utf-8") as handle:
            own = lock.pins_of(handle.read())
        self.assertNotIn("orjson", own)
        tok = own["tokenizers"]
        resolved = {"langsmith": ("0.15.0", "langsmith"), "orjson": ("3.13.0", "orjson")}
        files = {
            ("langsmith", "0.15.0"): [wheel("langsmith-0.15.0-py3-none-any.whl", "a")],
            ("tokenizers", tok): [wheel(f"tokenizers-{tok}-cp39-abi3-macosx_11_0_arm64.whl", "b")],
        }
        with mock.patch.object(lock, "say") as say:
            text, _ = self.build("history", resolved, files)
        self.assertEqual(lock.pins_of(lock.split_header(text)[1]), {"langsmith": "0.15.0", "tokenizers": tok})
        self.assertEqual(say.call_args_list, [])
        with mock.patch.object(lock, "say") as say:
            self.build("history", {"langsmith": ("0.15.0", "langsmith")}, files)
        self.assertIn("orjson is left out on purpose but the resolve no longer has it", say.call_args.args[0])

    def test_a_young_pin_is_reported_not_refused(self):
        resolved = {"coverage": ("7.0", "coverage")}
        files = {("coverage", "7.0"): [wheel("coverage-7.0-py3-none-any.whl", "a")]}
        young = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3)).isoformat()
        with mock.patch.object(lock, "say") as say:
            self.build("test", resolved, files, uploaded=young)
        (note,) = [call.args[0] for call in say.call_args_list]
        self.assertRegex(
            note,
            r"^NOTE: config/requirements-test.txt: coverage==7.0 was uploaded [23] days ago, "
            r"inside the 14-day cooldown",
        )

    def test_a_package_pypi_cannot_serve_fails_with_its_name(self):
        with self.assertRaisesRegex(ValueError, r"requirements-test.txt: coverage==7.0: PyPI lists no wheel"):
            self.build(
                "test",
                {"coverage": ("7.0", "coverage")},
                {("coverage", "7.0"): [wheel("coverage-7.0-cp39-cp39-win32.whl", "a")]},
            )


class Compiled(unittest.TestCase):
    def test_pip_compile_never_reuses_the_files_old_hashes(self):
        """A pin edited by hand in a pip-compile file must get its new version's hashes, not keep the old ones."""
        seen = {}

        def fake_run(cmd, cwd, **_kwargs):
            seen["cmd"] = cmd
            with open(os.path.join(cwd, lock.PIP_COMPILE["ci"][0]), "w", encoding="utf-8") as handle:
                handle.write("compiled\n")
            return mock.Mock(returncode=0, stderr="")

        with (
            tempfile.TemporaryDirectory() as work,
            mock.patch.object(lock.shutil, "which", return_value="/fake/pip-compile"),
            mock.patch.object(lock.subprocess, "run", side_effect=fake_run),
        ):
            self.assertEqual(lock.build_compiled("ci", work, upgrade=False), "compiled\n")
        self.assertIn("--no-reuse-hashes", seen["cmd"])
        for arg in lock.PIP_COMPILE_ARGS:
            self.assertIn(arg, seen["cmd"])


class CommandLine(unittest.TestCase):
    def test_unknown_names_are_refused(self):
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            lock.main(["nosuch"])

    def test_another_python_is_refused(self):
        with mock.patch.object(lock.sys, "version_info", (3, 11, 0)), mock.patch.object(lock, "say") as say:
            self.assertEqual(lock.main(["--check", "key"]), 2)
        self.assertIn("Python 3.14", say.call_args.args[0])

    def test_check_reports_a_difference_and_writes_nothing(self):
        rel = lock.RECIPES["key"]["file"]
        with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
            before = handle.read()
        with (
            mock.patch.object(lock.sys, "version_info", (3, lock.PYTHON_MINOR, 0)),
            mock.patch.object(lock, "say") as say,
            mock.patch.object(lock, "build_hashed", return_value=before + "x==1\n"),
        ):
            self.assertEqual(lock.main(["--check", "key"]), 1)
        with (
            mock.patch.object(lock.sys, "version_info", (3, lock.PYTHON_MINOR, 0)),
            mock.patch.object(lock, "say"),
            mock.patch.object(lock, "build_hashed", return_value=before),
        ):
            self.assertEqual(lock.main(["--check", "key"]), 0)
        self.assertIn(f"DIFFERS: {rel}", [call.args[0] for call in say.call_args_list])
        with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), before)

    def test_a_failed_file_fails_the_run(self):
        with (
            mock.patch.object(lock.sys, "version_info", (3, lock.PYTHON_MINOR, 0)),
            mock.patch.object(lock, "say") as say,
            mock.patch.object(lock, "build_hashed", side_effect=ValueError("no network")),
        ):
            self.assertEqual(lock.main(["key"]), 1)
        self.assertIn("FAIL: config/garmin-key-client.txt: no network", [call.args[0] for call in say.call_args_list])


if __name__ == "__main__":
    unittest.main()
