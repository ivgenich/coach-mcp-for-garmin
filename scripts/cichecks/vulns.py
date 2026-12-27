"""audit and image-scan: known vulnerabilities in the pinned packages (pip-audit) and in the image (grype)."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile

from cichecks.common import (
    BUILD_REQUIREMENTS,
    CONSTRAINTS,
    FEATURE_REQUIREMENTS,
    ROOT,
    TEST_REQUIREMENTS,
    finish,
    read,
    say,
)


# Advisories pip-audit may skip: (id, review-by date, reason). After the date
# the audit fails until someone reviews the entry and moves the date. None now: PYSEC-2026-3467
# (garminconnect<=0.3.4 wrote its token file with mode 0644) was skipped until 1.2.1 and is closed by the
# garminconnect pin of 1.2.2.
AUDIT_IGNORES: tuple[tuple[str, str, str], ...] = ()

# Image scan findings (grype, fixable High or Critical) the image-scan command may let pass: (id, review-by
# date, reason). The date is at most IMAGE_SCAN_REVIEW_DAYS ahead; after it the scan fails until someone
# reviews the entry: a bump that fixes it (then remove the entry) or a new date. docs/maintenance.md, "Image
# scan findings". All are in the Go binary /usr/bin/caddy (its modules or the Go standard library it was built
# with), and the image copies the official binary unchanged. Checked 2026-12-27: caddy 2.11.9 (2026-11-05, built
# with go 1.27.3) is still the newest release; caddy's master branch has the module fixes (compress 1.20.3, x/net
# 0.65.0) but no release carries them. The reasons were checked in caddy 2.11.9's source against the Caddyfile.
# The entries let the scan pass up to their date, 2027-03-01. Look for a Caddy release once a month all the same, and
# bump Caddy as soon as one carries the fixes; else move the date (at most IMAGE_SCAN_REVIEW_DAYS from that day).
IMAGE_SCAN_IGNORES: tuple[tuple[str, str, str], ...] = (
    (
        "CVE-2026-116591",
        "2027-03-01",
        "GO-2026-6865, github.com/klauspost/compress 1.20.1 in /usr/bin/caddy (fixed in 1.20.2): a panic when "
        "decoding a two-block frame. The image's Caddyfile has no encode directive and decodes no request or "
        "response body; remove once a caddy release carries 1.20.2 or later.",
    ),
    (
        "CVE-2026-78661",
        "2027-03-01",
        "GO-2026-6860, golang.org/x/net 0.60.0 in /usr/bin/caddy (fixed in 0.62.0): slow HTML parsing of many "
        "short text runs. The image's Caddyfile parses no HTML (no templates, no markdown); remove once a caddy "
        "release carries x/net 0.62.0 or later.",
    ),
    (
        "CVE-2026-97044",
        "2027-03-01",
        "GO-2026-7051, golang.org/x/net 0.60.0 and the Go 1.27.3 standard library in /usr/bin/caddy (fixed in 0.64.0 "
        "and 1.27.5): slow IDNA conversion of a long invalid host name. Caddy converts host names of its own "
        "configuration and of TLS certificates; the image's Caddyfile matches no host, has auto_https off and one "
        "upstream, 127.0.0.1. Remove once a caddy release carries both fixes.",
    ),
    (
        "CVE-2026-97047",
        "2027-03-01",
        "GO-2026-7052, the Go 1.27.3 standard library in /usr/bin/caddy (fixed in 1.27.5): a malicious backend that "
        "answers with very many trailers. The only backend is this image's own server on 127.0.0.1, which sends no "
        "trailers; remove once a caddy release is built with Go 1.27.5 or later.",
    ),
    (
        "CVE-2026-97048",
        "2027-03-01",
        "GO-2026-7037, the Go 1.27.3 standard library in /usr/bin/caddy (fixed in 1.27.5): excessive allocations when "
        "parsing a crafted Content-Type or Content-Disposition. Caddy's proxy parses only the Content-Type of the "
        "answers of this image's own server, never a request's, and parses no form; remove once a caddy release is "
        "built with Go 1.27.5 or later.",
    ),
    (
        "CVE-2026-97050",
        "2027-03-01",
        "GO-2026-7038, the Go 1.27.3 standard library in /usr/bin/caddy (fixed in 1.27.5): crafted JSON costs CPU and "
        "memory in encoding/json. Caddy reads JSON only as its own configuration, and the image's Caddyfile has admin "
        "off; no request body is decoded. Remove once a caddy release is built with Go 1.27.5 or later.",
    ),
)
# 90 since 1.4.8 (30 before): caddy went 52 days without a release, and a date that ends in a week without a deploy
# stops every build for a finding nobody can fix yet.
IMAGE_SCAN_REVIEW_DAYS = 90
# From this many days before its date an entry warns (image_scan_ending()); every run and the Monday one show it.
IMAGE_SCAN_WARN_DAYS = 7
IMAGE_SCAN_BLOCKING = ("Critical", "High")
IMAGE_SCAN_SEVERITIES = ("Critical", "High", "Medium", "Low", "Negligible", "Unknown")
# The other pinned requirements files the audit reads, one run each. None of them is in the image's packages,
# but each installs code: the CI tools (pip-audit itself among them), the eval harness (in the job that holds
# ANTHROPIC_API_KEY), scripts/lock.sh's tools, the image build's backends (as root, before its two source
# builds), the lab's cloud notebook (pinned without hashes) and CI's fuzz job (atheris).
# config/requirements-core.txt and config/garmin-key-client.txt need no run: constraints.txt pins all of them at
# the same versions.
AUDIT_MORE_REQUIREMENTS = (
    os.path.join(ROOT, ".github", "ci-requirements.txt"),
    os.path.join(ROOT, "evals", "requirements.txt"),
    os.path.join(ROOT, "scripts", "lock-tools.txt"),
    BUILD_REQUIREMENTS,
    os.path.join(ROOT, "lab", "cloud", "requirements-notebook.txt"),
    os.path.join(ROOT, "config", "requirements-fuzz.txt"),
)
# The local install's lock (pyproject.toml's pins, uv.lock): its PyPI packages are audited as one more run, from
# a requirements file written for the run. Most are constraints.txt's; colorama, pywin32 and tzdata are pinned
# for Windows only and are in no requirements file (security review X13).
UV_LOCK = os.path.join(ROOT, "uv.lock")
_UV_LOCK_PACKAGE_RE = re.compile(
    r'(?m)^\[\[package\]\]\nname = "([A-Za-z0-9][A-Za-z0-9._-]*)"\nversion = "([^"\s]+)"\n'
    r'source = \{ registry = "https://pypi\.org/simple" \}'
)


def audit_files() -> list[str]:
    """The files the audit reads, in its order: constraints.txt, FEATURE_REQUIREMENTS, TEST_REQUIREMENTS and
    AUDIT_MORE_REQUIREMENTS."""
    return [CONSTRAINTS] + [path for path, _ in FEATURE_REQUIREMENTS] + [TEST_REQUIREMENTS, *AUDIT_MORE_REQUIREMENTS]


def uv_lock_pins(text: str) -> list[str]:
    """`name==version` of every PyPI package of uv.lock's text (the project itself, built from its folder, is
    not one), in the lock's order. ValueError when there is none: the lock's layout changed."""
    pins = [f"{name}=={version}" for name, version in _UV_LOCK_PACKAGE_RE.findall(text)]
    if not pins:
        raise ValueError("uv.lock lists no PyPI package in the layout this check reads")
    return pins


def cmd_audit(args) -> int:
    """pip-audit on audit_files(), one run per file: pip-audit refuses to mix a file without hashes
    (constraints.txt) with hash-pinned ones in one run; then one run on uv.lock's packages (uv_lock_pins(),
    written to a file for the run). Any run that fails or writes no report fails the step. A finding fails unless AUDIT_IGNORES names it (by id or alias) and its review date has not
    passed; an exception that matches nothing any more fails too, so none lingers."""
    problems, reasons = [], {}
    for vuln, review_by, reason in AUDIT_IGNORES:
        reasons[vuln] = reason
        if dt.date.fromisoformat(review_by) < dt.date.today():
            problems.append(f"the exception for {vuln} passed its review date {review_by}: review it ({reason})")
    dependencies, failed_runs = [], []
    with tempfile.TemporaryDirectory(prefix="ci-audit-") as tmp:
        runs = [(path, os.path.relpath(path, ROOT)) for path in audit_files()]
        try:
            lock_pins = uv_lock_pins(read(UV_LOCK))
        except (OSError, ValueError) as e:
            problems.append(f"uv.lock: not audited: {e}")
        else:
            lock_file = os.path.join(tmp, "uv-lock-requirements.txt")
            with open(lock_file, "w", encoding="utf-8") as f:
                f.write("".join(pin + "\n" for pin in lock_pins))
            runs.append((lock_file, "uv.lock"))
        for i, (path, label) in enumerate(runs):
            report = os.path.join(tmp, f"audit-{i}.json")
            cmd = [
                sys.executable,
                "-m",
                "pip_audit",
                "--requirement",
                path,
                "--no-deps",
                "--disable-pip",
                "--strict",
                "--progress-spinner",
                "off",
                "--format",
                "json",
                "--output",
                report,
            ]
            say("audit: pip-audit " + " ".join(shlex.quote(c) for c in cmd[3:-2]))
            rc = subprocess.run(cmd, check=False).returncode
            try:
                data = json.loads(read(report))
            except (OSError, ValueError):
                problems.append(f"pip-audit wrote no report for {label} (exit status {rc}); see above")
                continue
            dependencies += data.get("dependencies", [])
            if rc != 0:
                failed_runs.append((label, rc))
    used, findings, audited = set(), set(), 0
    for dep in dependencies:
        if dep.get("skip_reason"):
            problems.append(f"{dep.get('name')}: not audited: {dep['skip_reason']}")
            continue
        audited += 1
        for v in dep.get("vulns", []):
            ids = {v.get("id"), *(v.get("aliases") or [])}
            line = (
                f"{dep.get('name')} {dep.get('version')}: {v.get('id')} "
                f"({', '.join(sorted(v.get('aliases') or [])) or 'no alias'}); "
                f"fixed in {', '.join(v.get('fix_versions') or []) or 'no release yet'}"
            )
            if line in findings:
                continue  # pip-audit can list one finding twice
            findings.add(line)
            hit = sorted(ids & set(reasons))
            if hit:
                used.update(hit)
                say(f"audit: reviewed exception {hit[0]}: {line}")
            else:
                problems.append(f"known vulnerability: {line}")
    for vuln in sorted(set(reasons) - used):
        problems.append(f"the exception for {vuln} matches no finding any more: remove it from AUDIT_IGNORES")
    if failed_runs and not findings and not problems:
        problems += [
            f"pip-audit exited with status {rc} on {path} and no finding; see above" for path, rc in failed_runs
        ]
    say(f"audit: pinned packages audited: {audited}; findings: {len(findings)}")
    return finish("audit", problems)


def image_scan_exceptions(today: dt.date) -> tuple[dict[str, str], list[str]]:
    """IMAGE_SCAN_IGNORES as {id: reason}, and the problems with the entries themselves: a review date that
    passed, lies more than IMAGE_SCAN_REVIEW_DAYS ahead, or is no date."""
    reasons, problems = {}, []
    for vuln, review_by, reason in IMAGE_SCAN_IGNORES:
        reasons[vuln] = reason
        try:
            when = dt.date.fromisoformat(review_by)
        except ValueError:
            problems.append(f"the exception for {vuln} has no review date YYYY-MM-DD ({review_by!r})")
            continue
        if when < today:
            problems.append(f"the exception for {vuln} passed its review date {review_by}: review it ({reason})")
        elif (when - today).days > IMAGE_SCAN_REVIEW_DAYS:
            problems.append(
                f"the exception for {vuln} is dated {review_by}, more than {IMAGE_SCAN_REVIEW_DAYS} "
                "days ahead: review it sooner"
            )
    return reasons, problems


def image_scan_ending(today: dt.date) -> list[str]:
    """A line for each review date of IMAGE_SCAN_IGNORES that is at most IMAGE_SCAN_WARN_DAYS ahead, naming its
    entries: the day after it the scan fails, a release's too. A date that passed is image_scan_exceptions()'."""
    ending: dict[dt.date, list[str]] = {}
    for vuln, review_by, _ in IMAGE_SCAN_IGNORES:
        try:
            when = dt.date.fromisoformat(review_by)
        except ValueError:
            continue  # image_scan_exceptions() fails on it
        if 0 <= (when - today).days <= IMAGE_SCAN_WARN_DAYS:
            ending.setdefault(when, []).append(vuln)
    return [
        f"{len(ids)} exception(s) end on {when} ({(when - today).days} day(s) left), then the scan fails: review "
        f"{', '.join(sorted(ids))} in scripts/cichecks/vulns.py"
        for when, ids in sorted(ending.items())
    ]


def image_scan_warn(lines: list[str]) -> None:
    """The lines in the log, as annotations on GitHub Actions, and in the job summary."""
    for line in lines:
        say(f"image-scan: warning: {line}")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::warning title=image scan exceptions end soon::{line}", flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if lines and path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(f"- warning: {line}" for line in lines) + "\n\n")
        except OSError as e:
            say(f"image-scan: cannot write the job summary: {e}")


def image_scan_report(path: str) -> tuple[list, str]:
    """The matches of one grype JSON report and a problem ("" when none): a report that is missing, is not
    JSON, or has no `matches` list and `descriptor` fails closed."""
    try:
        data = json.loads(read(path))
    except (OSError, ValueError) as e:
        return [], f"cannot read the grype report {path}: {e}"
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("matches"), list)
        or not isinstance(data.get("descriptor"), dict)
    ):
        return [], f"{path} is no grype JSON report (no matches list and descriptor)"
    return data["matches"], ""


def image_scan_finding(match) -> tuple[str, set[str], str, bool]:
    """One grype match: its line, its ids (the vulnerability's and the related ones), its severity, and whether
    a fixed version exists."""
    vuln = match.get("vulnerability") or {}
    art = match.get("artifact") or {}
    fix = vuln.get("fix") or {}
    ids = {vuln.get("id")} | {r.get("id") for r in match.get("relatedVulnerabilities") or []}
    severity = vuln.get("severity") or "Unknown"
    fixable = fix.get("state") == "fixed"
    line = (
        f"{art.get('name')} {art.get('version')} ({art.get('type')}): {vuln.get('id')} {severity}; "
        f"fixed in {', '.join(fix.get('versions') or []) or 'no release yet'}"
    )
    return line, {i for i in ids if i}, severity, fixable


def image_scan_summary(counts: dict[tuple[str, bool], int], blocking: list[str], excepted: list[str]) -> None:
    """A short table for the GitHub job summary, when GITHUB_STEP_SUMMARY names a file."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    rows = ["### Image scan (grype)", "", "| Severity | Fixed version exists | No fix |", "| --- | --- | --- |"]
    rows += [
        f"| {sev} | {counts.get((sev, True), 0)} | {counts.get((sev, False), 0)} |"
        for sev in IMAGE_SCAN_SEVERITIES
        if counts.get((sev, True)) or counts.get((sev, False))
    ]
    rows += [""] + [f"- fails: {line}" for line in blocking] + [f"- reviewed exception: {line}" for line in excepted]
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n\n")
    except OSError as e:
        say(f"image-scan: cannot write the job summary: {e}")


def cmd_image_scan(args) -> int:
    """grype's JSON reports of the images (one per image, --by-cve): a High or Critical finding with a fixed
    version fails unless IMAGE_SCAN_IGNORES names it; findings repeated across reports count once. An exception
    whose date is near warns and does not fail."""
    reasons, problems = image_scan_exceptions(dt.date.today())
    seen, counts, used = set(), {}, set()
    blocking, excepted, unfixed = [], [], []
    for path in args.reports:
        matches, problem = image_scan_report(path)
        if problem:
            problems.append(problem)
            continue
        for match in matches:
            line, ids, severity, fixable = image_scan_finding(match)
            if line in seen:
                continue
            seen.add(line)
            counts[(severity, fixable)] = counts.get((severity, fixable), 0) + 1
            if severity not in IMAGE_SCAN_BLOCKING:
                continue
            if not fixable:
                unfixed.append(line)
                continue
            hit = sorted(ids & set(reasons))
            if hit:
                used.update(hit)
                excepted.append(line)
                say(f"image-scan: reviewed exception {hit[0]}: {line}")
            else:
                blocking.append(line)
                problems.append(f"known fixable vulnerability: {line}")
    for vuln in sorted(set(reasons) - used):
        problems.append(
            f"the exception for {vuln} matches no fixable High or Critical finding any more: "
            "remove it from IMAGE_SCAN_IGNORES"
        )
    for line in sorted(unfixed):
        say(f"image-scan: no fix yet (information): {line}")
    say(
        "image-scan: findings by severity (fixed version exists / no fix): "
        + ", ".join(
            f"{sev} {counts.get((sev, True), 0)}/{counts.get((sev, False), 0)}" for sev in IMAGE_SCAN_SEVERITIES
        )
    )
    say(f"image-scan: {len(args.reports)} report(s), {len(seen)} distinct findings")
    image_scan_summary(counts, blocking, excepted)
    image_scan_warn(image_scan_ending(dt.date.today()))
    return finish("image-scan", problems)
