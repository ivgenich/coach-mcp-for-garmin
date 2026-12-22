"""Tests for scripts/ci-checks.py's dependency checks: the hashed feature files and the Debian pins in
pin-drift, the licence table (licenses), the audit and image-scan.
"""

from __future__ import annotations

import datetime as dt
import email.message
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
    CADDY,
    HASH,
    ROOT,
    load,
    patch_cc,
)


def meta(expression=None, license=None, classifiers=()):
    m = email.message.Message()
    if expression:
        m["License-Expression"] = expression
    if license:
        m["License"] = license
    for c in classifiers:
        m["Classifier"] = c
    return m


class FeatureFiles(unittest.TestCase):
    def setUp(self):
        self.cc = load()
        self.tmp = tempfile.mkdtemp(prefix="ci-checks-test-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def check(self, files, pins, licenses=None):
        with (
            patch_cc(self.cc, "FEATURE_REQUIREMENTS", files),
            patch_cc(self.cc, "LICENSES", licenses if licenses is not None else {"alpha": "MIT", "beta": "Apache-2.0"}),
            redirect_stdout(io.StringIO()),
        ):
            return self.cc.feature_pin_problems(pins)

    def test_the_repo_files_pass(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(self.cc.feature_pin_problems(self.cc.constraints()), [])

    def test_hashed_pins_reads_continued_lines(self):
        path = self.write("r.txt", f"# comment\nalpha==1.0 \\\n    {HASH} \\\n    {HASH}\nBeta_x==2.0b1 {HASH}\n")
        self.assertEqual(self.cc.hashed_pins(path), ({"alpha": "1.0", "beta-x": "2.0b1"}, []))

    def test_unhashed_or_loose_lines_fail(self):
        path = self.write("r.txt", f"alpha==1.0\nbeta>=2 {HASH}\ngamma==1 --hash=md5:abc\n")
        pins, problems = self.cc.hashed_pins(path)
        self.assertEqual(pins, {})
        self.assertEqual(len(problems), 4, problems)  # three bad lines, then "no pins"
        self.assertTrue(problems[-1].endswith(": no pins"))

    def test_a_version_that_differs_from_constraints_fails(self):
        path = self.write("t.txt", f"alpha==1.0 {HASH}\nbeta==2.0 {HASH}\n")
        problems = self.check([(path, False)], {"alpha": "1.1"})
        self.assertEqual(len(problems), 1)
        self.assertIn("alpha==1.0 but constraints.txt pins 1.1", problems[0])

    def test_a_whole_file_must_be_in_constraints(self):
        path = self.write("t.txt", f"alpha==1.0 {HASH}\nbeta==2.0 {HASH}\n")
        problems = self.check([(path, True)], {"alpha": "1.0"})
        self.assertEqual(len(problems), 1)
        self.assertIn("beta==2.0, which constraints.txt does not pin", problems[0])

    def test_two_files_must_agree(self):
        one = self.write("one.txt", f"alpha==1.0 {HASH}\nbeta==2.0 {HASH}\n")
        two = self.write("two.txt", f"alpha==1.1 {HASH}\n")
        problems = self.check([(one, False), (two, False)], {})
        self.assertEqual(len(problems), 1)
        self.assertIn("two.txt pins alpha==1.1 but", problems[0])

    def test_licence_table_must_match_the_pins(self):
        path = self.write("t.txt", f"alpha==1.0 {HASH}\ngamma==3 {HASH}\n")
        problems = self.check([(path, False)], {}, {"alpha": "MIT", "beta": "MIT"})
        self.assertEqual(len(problems), 2, problems)
        self.assertIn("gamma has no reviewed licence in LICENSES", problems[0])
        self.assertIn("LICENSES lists beta, which no feature requirements file pins", problems[1])


class Licenses(unittest.TestCase):
    def setUp(self):
        self.cc = load()

    def test_ids_and_families(self):
        self.assertEqual(self.cc.license_ids("MPL-2.0 AND (Apache-2.0 OR MIT)"), {"mpl-2.0", "apache-2.0", "mit"})
        self.assertEqual(self.cc.metadata_families(meta("LGPL-3.0-only")), {"lgpl"})
        self.assertEqual(self.cc.metadata_families(meta(license="Modified BSD License")), {"bsd"})
        self.assertEqual(
            self.cc.metadata_families(
                meta(classifiers=["License :: OSI Approved :: Apache Software License", "Topic :: Permit"])
            ),
            {"apache"},
        )
        self.assertEqual(self.cc.metadata_families(meta(license="GNU General Public License v3")), {"gpl"})
        self.assertEqual(self.cc.metadata_families(meta()), set())

    def run_cmd(self, licenses, installed):
        import importlib.metadata as md

        def distribution(name):
            if name not in installed:
                raise md.PackageNotFoundError(name)
            return mock.Mock(metadata=installed[name])

        out = io.StringIO()
        with (
            patch_cc(self.cc, "LICENSES", licenses),
            mock.patch.object(md, "distribution", distribution),
            redirect_stdout(out),
        ):
            code = self.cc.cmd_licenses(None)
        return code, out.getvalue()

    def test_the_repo_table_passes(self):
        code, out = self.run_cmd(self.cc.LICENSES, {})
        self.assertEqual(code, 0, out)
        self.assertEqual(self.cc.LICENSES["protobuf"], "BSD-3-Clause")

    def test_a_licence_outside_the_allowed_set_fails(self):
        code, out = self.run_cmd({"alpha": "GPL-3.0-only"}, {})
        self.assertEqual(code, 1)
        self.assertIn("alpha: licence gpl-3.0-only is neither allowed nor a reviewed exception", out)

    def test_installed_metadata_that_disagrees_fails(self):
        code, out = self.run_cmd(
            {"alpha": "MIT", "beta": "Apache-2.0"}, {"alpha": meta("AGPL-3.0-only"), "beta": meta(license="Apache 2.0")}
        )
        self.assertEqual(code, 1)
        self.assertIn("alpha: the installed metadata declares agpl", out)
        self.assertNotIn("beta:", out.replace("reviewed exception", ""))


class Audit(unittest.TestCase):
    @staticmethod
    def stub(seen, codes=None, vulns=None):
        def run(cmd, check=False):
            seen.append(cmd)
            i = len(seen) - 1
            dep = {"name": f"x{i}", "version": "1", "vulns": (vulns or {}).get(i, [])}
            with open(cmd[cmd.index("--output") + 1], "w", encoding="utf-8") as f:
                json.dump({"dependencies": [dep]}, f)
            return mock.Mock(returncode=(codes or {}).get(i, 0))

        return run

    def audit(self, cc, run):
        out = io.StringIO()
        with (
            mock.patch.object(cc.subprocess, "run", run),
            patch_cc(cc, "AUDIT_IGNORES", ()),
            redirect_stdout(out),
        ):
            code = cc.cmd_audit(None)
        return code, out.getvalue()

    def test_pip_audit_reads_constraints_the_feature_and_test_files_one_run_each(self):
        """pip-audit refuses to mix the unhashed constraints.txt with the hash-pinned feature and test
        files in one run ("does not contain a hash"), so each file is a run of its own."""
        cc = load()
        seen, lock_files = [], []

        def run(cmd, check=False):
            path = cmd[cmd.index("--requirement") + 1]
            if os.path.basename(path) == "uv-lock-requirements.txt":
                lock_files.append(cc.read(path))  # read while the run's folder is still there
            return self.stub(seen)(cmd, check)

        code, _ = self.audit(cc, run)
        self.assertEqual(code, 0)
        files = [[c[i + 1] for i, a in enumerate(c) if a == "--requirement"] for c in seen]
        # The last run is uv.lock's packages, from a file written for it (security review X13).
        self.assertEqual(os.path.basename(files[-1][0]), "uv-lock-requirements.txt")
        pins = lock_files[0].splitlines()
        self.assertEqual(pins, cc.uv_lock_pins(cc.read(cc.UV_LOCK)))
        for name in ("colorama", "pywin32", "tzdata", "garminconnect", "mcp"):
            self.assertTrue([p for p in pins if p.startswith(name + "==")], name)
        self.assertFalse([p for p in pins if p.startswith("coach-mcp-for-garmin==")])  # the project is not on PyPI
        self.assertEqual(
            [[os.path.relpath(f, ROOT) for f in run] for run in files[:-1]],
            [
                ["constraints.txt"],
                ["config/requirements-telemetry.txt"],
                ["config/requirements-history.txt"],
                ["config/requirements-test.txt"],
                [".github/ci-requirements.txt"],
                ["evals/requirements.txt"],
                ["scripts/lock-tools.txt"],
                ["config/requirements-build.txt"],
                ["lab/cloud/requirements-notebook.txt"],
                ["config/requirements-fuzz.txt"],
            ],
        )

    def test_an_unreadable_lock_fails_the_audit(self):
        cc = load()
        self.assertRaises(ValueError, cc.uv_lock_pins, "version = 1\n")
        seen = []
        with patch_cc(cc, "UV_LOCK", os.path.join(ROOT, "missing-uv.lock")):
            code, out = self.audit(cc, self.stub(seen))
        self.assertEqual(code, 1)
        self.assertIn("uv.lock: not audited", out)
        self.assertEqual(len(seen), len(cc.audit_files()))  # the files still run

    def test_every_pinned_requirements_file_is_audited(self):
        """A file of `name==version` pins that git tracks is audited, unless constraints.txt pins all of it at
        the same versions (the image's hashed core file and Garmin's key client, which verify-env holds to it).
        The CI tools, the eval harness, the lock tools, the image's build backends and the lab notebook were
        once left out (scan F2-02); the fuzz job's atheris came in with the job."""
        cc = load()
        tracked = subprocess.run(
            ["git", "ls-files", "-z", "*.txt"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split("\0")
        pin = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*==", re.M)
        pinned = set()
        for rel in filter(None, tracked):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                if pin.search(f.read()):
                    pinned.add(rel)
        audited = {os.path.relpath(path, ROOT) for path in cc.audit_files()}
        covered = {"config/requirements-core.txt", "config/garmin-key-client.txt"}
        self.assertEqual(pinned - audited, covered)

        def pins_of(path):
            found = re.findall(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;#]+)", cc.read(path), re.M)
            return {re.sub(r"[-_.]+", "-", name).lower(): version for name, version in found}

        want = pins_of(cc.CONSTRAINTS)
        for rel in sorted(covered):
            with self.subTest(rel):
                own = pins_of(os.path.join(ROOT, rel))
                self.assertTrue(own)
                self.assertEqual({name: v for name, v in own.items() if want.get(name) != v}, {})

    def test_no_advisory_is_skipped(self):
        """PYSEC-2026-3467 (garminconnect 0.3.4 and older) was skipped until 1.2.1; the pin of 1.2.2 closes it,
        so the audit has no exception left and that advisory would fail it like any other."""
        cc = load()
        self.assertEqual(tuple(cc.AUDIT_IGNORES), ())
        vuln = {
            "id": "PYSEC-2026-3467",
            "aliases": ["CVE-2026-54447", "GHSA-wjhr-76vg-2hvc"],
            "fix_versions": ["0.3.5"],
        }
        out = io.StringIO()
        with (
            mock.patch.object(cc.subprocess, "run", self.stub([], codes={0: 1}, vulns={0: [vuln]})),
            redirect_stdout(out),
        ):
            code = cc.cmd_audit(None)
        self.assertEqual(code, 1)
        self.assertIn("known vulnerability: x0 1: PYSEC-2026-3467", out.getvalue())

    def test_a_reviewed_exception_is_used_dated_and_removed_when_stale(self):
        cc = load()
        vuln = {"id": "PYSEC-0000-1", "aliases": ["CVE-0000-1"], "fix_versions": []}

        def audit(ignores, vulns):
            out = io.StringIO()
            with (
                mock.patch.object(cc.subprocess, "run", self.stub([], vulns=vulns)),
                patch_cc(cc, "AUDIT_IGNORES", ignores),
                redirect_stdout(out),
            ):
                return cc.cmd_audit(None), out.getvalue()

        code, out = audit((("CVE-0000-1", "2999-01-01", "reviewed"),), {0: [vuln]})
        self.assertEqual(code, 0, out)
        self.assertIn("reviewed exception CVE-0000-1", out)
        code, out = audit((("CVE-0000-1", "2000-01-01", "reviewed"),), {0: [vuln]})
        self.assertEqual(code, 1, out)
        self.assertIn("passed its review date 2000-01-01", out)
        code, out = audit((("CVE-0000-1", "2999-01-01", "reviewed"),), {})
        self.assertEqual(code, 1, out)
        self.assertIn("matches no finding any more: remove it from AUDIT_IGNORES", out)

    def test_any_failed_run_or_finding_fails_the_step(self):
        cc = load()
        code, out = self.audit(cc, self.stub([], codes={1: 1}))
        self.assertEqual(code, 1)
        self.assertIn("requirements-telemetry.txt", out)
        vuln = {"id": "PYSEC-0000-1", "aliases": [], "fix_versions": ["2"]}
        code, out = self.audit(cc, self.stub([], codes={2: 1}, vulns={2: [vuln]}))
        self.assertEqual(code, 1)
        self.assertIn("known vulnerability: x2 1: PYSEC-0000-1", out)


BASE = "sha256:" + "5" * 64


class DebianPins(unittest.TestCase):
    """pin-drift: the Debian packages the Dockerfile pins on top of the python base image were chosen for that
    base's digest (DEBIAN_PINS_BASE); a moved digest fails until someone looks whether the pins can go."""

    def setUp(self):
        self.cc = load()

    def dockerfile(
        self,
        digest=BASE,
        run="RUN apt-get update \\\n    && apt-get install --yes --no-install-recommends "
        "\\\n        libssl3t64=3.5.10-1~deb13u1 \\\n        openssl=3.5.10-1~deb13u1 \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n",
    ):
        return f"FROM {CADDY} AS caddy\n\nFROM python:3.12.16-slim@{digest}\n\n{run}\nRUN pip install -r /x\n"

    def test_the_pins_are_read_from_apt_get_install_only(self):
        self.assertEqual(
            self.cc.dockerfile_debian_pins(self.dockerfile()),
            {"libssl3t64": "3.5.10-1~deb13u1", "openssl": "3.5.10-1~deb13u1"},
        )
        self.assertEqual(
            self.cc.dockerfile_debian_pins(self.dockerfile(run="RUN apt-get -y install a=1 b\n")), {"a": "1"}
        )
        self.assertEqual(self.cc.dockerfile_debian_pins(self.dockerfile(run="# apt-get install a=1\nENV X=1\n")), {})

    def test_the_base_the_pins_were_made_for(self):
        self.assertEqual(self.cc.debian_pin_problems(self.dockerfile(), BASE), [])
        moved = "sha256:" + "6" * 64
        (problem,) = self.cc.debian_pin_problems(self.dockerfile(moved), BASE)
        self.assertIn(f"the python base image is now {moved}", problem)
        self.assertIn("(libssl3t64=3.5.10-1~deb13u1, openssl=3.5.10-1~deb13u1) were made for " + BASE, problem)
        self.assertIn("remove the Dockerfile's apt-get RUN and empty DEBIAN_PINS_BASE", problem)
        (problem,) = self.cc.debian_pin_problems(self.dockerfile(), "")
        self.assertIn("were made for no base", problem)

    def test_no_pins_need_no_base(self):
        self.assertEqual(self.cc.debian_pin_problems(self.dockerfile(run=""), ""), [])
        (problem,) = self.cc.debian_pin_problems(self.dockerfile(run=""), BASE)
        self.assertIn("pins no Debian package any more: set DEBIAN_PINS_BASE", problem)
        (problem,) = self.cc.debian_pin_problems("FROM python:3.12.16-slim\n", "")
        self.assertIn("cannot read one 'FROM python:<tag>@sha256:<digest>' line", problem)

    def test_the_repository_pins_no_debian_package_now(self):
        # the python:3.14.11-slim of 19 Dec 2026 has the glibc and shadow fixes itself (1.4.4)
        text = self.cc.read(self.cc.DOCKERFILE)
        self.assertEqual(self.cc.DEBIAN_PINS_BASE, "")
        self.assertEqual(self.cc.dockerfile_debian_pins(text), {})
        self.assertEqual(self.cc.debian_pin_problems(text, self.cc.DEBIAN_PINS_BASE), [])

    def test_pin_drift_fails_when_a_base_is_recorded_but_nothing_is_pinned(self):
        out = io.StringIO()
        with (
            patch_cc(self.cc, "DEBIAN_PINS_BASE", "sha256:" + "0" * 64),
            mock.patch.object(self.cc.sys, "argv", ["ci-checks.py", "pin-drift"]),
            redirect_stdout(out),
        ):
            code = self.cc.main()
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn("pins no Debian package any more: set DEBIAN_PINS_BASE", out.getvalue())


def grype_match(
    vid, severity="High", state="fixed", versions=("2.0",), related=(), name="pkg", version="1.0", kind="deb"
):
    return {
        "vulnerability": {"id": vid, "severity": severity, "fix": {"state": state, "versions": list(versions)}},
        "relatedVulnerabilities": [{"id": r} for r in related],
        "artifact": {"name": name, "version": version, "type": kind},
    }


class ImageScan(unittest.TestCase):
    """image-scan: grype's reports fail on a fixable High or Critical, unless a dated exception names it."""

    def setUp(self):
        self.cc = load()
        self.tmp = tempfile.mkdtemp(prefix="ci-image-scan-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.today = dt.date.today()

    def report(self, matches, name="r.json"):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "matches": matches,
                    "descriptor": {"name": "grype", "version": "0.122.1"},
                    "source": {"type": "image"},
                },
                f,
            )
        return path

    def day(self, days):
        return (self.today + dt.timedelta(days=days)).isoformat()

    def scan(self, *paths, ignores=(), summary=None):
        out = io.StringIO()
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_STEP_SUMMARY"}
        if summary:
            env["GITHUB_STEP_SUMMARY"] = summary
        with (
            patch_cc(self.cc, "IMAGE_SCAN_IGNORES", ignores),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(self.cc.sys, "argv", ["ci-checks.py", "image-scan", *paths]),
            redirect_stdout(out),
        ):
            code = self.cc.main()
        return code, out.getvalue()

    def test_the_repository_exceptions_are_dated_within_the_window(self):
        reasons, problems = self.cc.image_scan_exceptions(self.today)
        self.assertEqual(problems, [])
        for vuln, review_by, reason in self.cc.IMAGE_SCAN_IGNORES:
            with self.subTest(vuln=vuln):
                self.assertTrue(reason.strip())
                self.assertRegex(review_by, r"^\d{4}-\d{2}-\d{2}$")

    def test_ci_scans_the_published_images_also_after_a_failed_step(self):
        # 21 Dec 2026: a finding in the built images skipped the Monday scan of what users pull.
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml"), encoding="utf-8") as f:
            workflow = f.read()
        step = workflow.split('- name: "Known vulnerabilities in the published images (grype, :latest)"\n', 1)[1]
        self.assertRegex(
            step.split("\n", 1)[0],
            r"^        if: \$\{\{ !cancelled\(\) && \(github\.event_name == 'schedule' \|\| .*\) \}\}$",
        )

    def test_a_fixable_high_or_critical_fails(self):
        for severity in ("High", "Critical"):
            with self.subTest(severity=severity):
                code, out = self.scan(self.report([grype_match("CVE-0000-1", severity)]))
                self.assertEqual(code, 1, out)
                self.assertIn(f"known fixable vulnerability: pkg 1.0 (deb): CVE-0000-1 {severity}; fixed in 2.0", out)

    def test_an_unfixed_high_passes_and_is_listed(self):
        for state in ("not-fixed", "wont-fix", "unknown"):
            with self.subTest(state=state):
                code, out = self.scan(self.report([grype_match("CVE-0000-2", "High", state, versions=())]))
                self.assertEqual(code, 0, out)
                self.assertIn("no fix yet (information): pkg 1.0 (deb): CVE-0000-2 High; fixed in no release yet", out)

    def test_a_fixable_medium_passes_and_is_counted(self):
        code, out = self.scan(self.report([grype_match("CVE-0000-3", "Medium")]))
        self.assertEqual(code, 0, out)
        self.assertIn("Medium 1/0", out)

    def test_an_exception_by_its_id_or_a_related_id_passes(self):
        match = grype_match("CVE-0000-4", related=("GHSA-aaaa-bbbb-cccc", "GO-0000-4"), kind="go-module")
        for vuln in ("CVE-0000-4", "GHSA-aaaa-bbbb-cccc"):
            with self.subTest(vuln=vuln):
                code, out = self.scan(self.report([match]), ignores=((vuln, self.day(10), "reviewed"),))
                self.assertEqual(code, 0, out)
                self.assertIn(f"reviewed exception {vuln}: pkg 1.0 (go-module): CVE-0000-4 High", out)

    def test_an_expired_far_or_unused_exception_fails(self):
        path = self.report([grype_match("CVE-0000-5")])
        code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(-1), "reviewed"),))
        self.assertEqual(code, 1, out)
        self.assertIn(f"passed its review date {self.day(-1)}", out)
        code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(31), "reviewed"),))
        self.assertEqual(code, 1, out)
        self.assertIn("more than 30 days ahead", out)
        code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(30), "reviewed"),))
        self.assertEqual(code, 0, out)
        code, out = self.scan(self.report([]), ignores=(("CVE-0000-5", self.day(5), "reviewed"),))
        self.assertEqual(code, 1, out)
        self.assertIn("matches no fixable High or Critical finding any more: remove it from IMAGE_SCAN_IGNORES", out)
        # an exception for a finding that has no fix any more is unused too
        unfixed = self.report([grype_match("CVE-0000-5", state="not-fixed", versions=())], "u.json")
        code, out = self.scan(unfixed, ignores=(("CVE-0000-5", self.day(5), "reviewed"),))
        self.assertEqual(code, 1, out)

    def test_an_exception_that_ends_within_a_week_warns_and_passes(self):
        path = self.report([grype_match("CVE-0000-5")])
        for days, warns in ((8, False), (7, True), (6, True), (0, True)):
            with self.subTest(days=days):
                summary = os.path.join(self.tmp, f"warn-{days}.md")
                with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
                    code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(days), "reviewed"),), summary=summary)
                self.assertEqual(code, 0, out)
                line = f"1 exception(s) end on {self.day(days)} ({days} day(s) left), then the scan fails"
                self.assertEqual(f"\n::warning title=image scan exceptions end soon::{line}" in out, warns, out)
                with open(summary, encoding="utf-8") as f:
                    self.assertEqual(f"- warning: {line}" in f.read(), warns)
        # One day past: the failure says it, not the warning.
        code, out = self.scan(path, ignores=(("CVE-0000-5", self.day(-1), "reviewed"),))
        self.assertEqual(code, 1, out)
        self.assertNotIn("then the scan fails", out)

    def test_a_missing_unreadable_or_foreign_report_fails(self):
        bad = os.path.join(self.tmp, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("{not json")
        foreign = os.path.join(self.tmp, "foreign.json")
        with open(foreign, "w", encoding="utf-8") as f:
            json.dump({"dependencies": []}, f)
        for path in (os.path.join(self.tmp, "missing.json"), bad, foreign):
            with self.subTest(path=os.path.basename(path)):
                code, out = self.scan(self.report([]), path)
                self.assertEqual(code, 1, out)
                self.assertIn(path, out)

    def test_the_same_finding_in_two_reports_counts_once(self):
        a = self.report([grype_match("CVE-0000-6")], "a.json")
        b = self.report([grype_match("CVE-0000-6")], "b.json")
        code, out = self.scan(a, b)
        self.assertEqual(code, 1, out)
        self.assertEqual(out.count("known fixable vulnerability: pkg 1.0 (deb): CVE-0000-6 High"), 1)
        self.assertIn("2 report(s), 1 distinct findings", out)

    def test_the_job_summary_gets_a_table(self):
        summary = os.path.join(self.tmp, "summary.md")
        code, _ = self.scan(
            self.report([grype_match("CVE-0000-7", "Critical"), grype_match("CVE-0000-8", "Low")]), summary=summary
        )
        self.assertEqual(code, 1)
        with open(summary, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("| Critical | 1 | 0 |", text)
        self.assertIn("| Low | 1 | 0 |", text)
        self.assertIn("- fails: pkg 1.0 (deb): CVE-0000-7 Critical; fixed in 2.0", text)


if __name__ == "__main__":
    unittest.main()
