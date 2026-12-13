#!/usr/bin/env python3
"""CI helper checks for coach-mcp-for-garmin. Standard library only; Python 3.10+.

    python -B scripts/ci-checks.py install-full [--dry-run]
        Install upstream garmin-mcp and the image's packages into this Python
        exactly as the Dockerfile does, every pip step in the Dockerfile's
        order: the hashed build backends (config/requirements-build.txt), the
        upstream tarball at GARMIN_MCP_REF, checked against GARMIN_MCP_SHA256
        (its #sha256= fragment), with --require-hashes --no-deps
        --no-build-isolation, each hashed `pip install --require-hashes
        --no-deps -r <file>` (the file the Dockerfile COPYs there, e.g.
        config/requirements-core.txt), the `pip uninstall` of the build
        backends, and last the `pip install -c constraints.txt
        --require-hashes ...` list with PIP_NO_INDEX=1, which installs nothing. So every package comes in by
        hash, as in the image. All are read from the Dockerfile, so the full
        test leg can never drift from the image.
    python -B scripts/ci-checks.py verify-env [--freeze FILE]
        The installed packages are exactly constraints.txt (plus upstream at
        the Dockerfile's GARMIN_MCP_REF, and pip itself), and `pip check`
        reports only the deliberate conflicts in EXPECTED_CONFLICTS. Without
        options it checks this Python; with --freeze, the image's package
        list in `pip freeze --all` form, without `pip check` (the image has
        no pip, and the live check covers the same packages). A live check
        (no options) also accepts the test-only packages of
        config/requirements-test.txt at exactly their pins (the test legs
        install them after this check); an image's list does not, and it
        must not hold pip, setuptools or wheel either: the Dockerfile
        removes pip, and the audit reads only the pinned files.
    python -B scripts/ci-checks.py pip-check
        `pip check` in this Python reports nothing but the deliberate
        conflicts: EXPECTED_CONFLICTS and EXTRA_EXPECTED_CONFLICTS (tokenizers
        without huggingface-hub and langsmith without orjson, see
        config/requirements-history.txt). For
        the venvs that add the history, test or eval packages with --no-deps
        on top of the image's: verify-env checks only the image's set, and a
        dependency one of those packages caps (langsmith's uuid-utils<1.0)
        would otherwise pass unseen.
    python -B scripts/ci-checks.py text-scan
        No hidden characters (bidirectional controls, zero-width characters,
        other control characters except tab and newline) in any file git
        tracks or would add. Grafana dashboards (dashboards/grafana/*.json)
        name no grafana.net address and hold no "uid" other than a ${DS_*}
        data source variable (an export from the UI carries the stack's).
    python -B scripts/ci-checks.py claims
        No medical or diagnosis wording in the fixed texts the server sends
        to Claude or the user: every string literal of ext/ (tests left
        out: tool descriptions, docstrings, server instructions, answer,
        advice and error texts, the /setup and consent pages; a string
        joined with + is one text), the skills (ext/skills/*/SKILL.md) and
        the recipes. CLAIMS_TERMS (and CLAIMS_TERMS_HE, Hebrew) list the
        words: diagnosis, "abnormal", reading a value as an illness ("can
        mean an illness"), condition names, an injury-risk score, a
        clinical action. A word right after a negation ("not medical
        advice") passes, but not reassurance ("no sign of illness"), and a
        referral ("seek medical care") passes; any other exception is an
        entry in CLAIMS_ALLOW with its reason, and an entry no text uses
        any more fails.
    python -B scripts/ci-checks.py pin-drift
        The Caddy and Python versions CI pins equal the Dockerfile's, and
        compose.caddy.yaml's edge runs the Dockerfile's Caddy image (the same
        tag and digest), and compose.history.yaml's database runs the
        pgvector tag of CI's Postgres tests and scripts/ci-smoke.sh. The
        Debian packages the Dockerfile pins on top of the python base image
        (`apt-get install name=version`) were chosen for that image's digest
        (DEBIAN_PINS_BASE): when the digest moves this fails, until someone
        checks whether the new base has the fix itself and drops the pins. The
        hashed feature files (config/requirements-telemetry.txt and
        config/requirements-history.txt) pin every package with a hash, at
        the version constraints.txt pins when it pins it too (the telemetry
        file must be in constraints.txt whole), and every package of theirs
        has a reviewed licence in LICENSES. The build backends' file
        (config/requirements-build.txt) pins every package with a hash and
        shares none with constraints.txt (the Dockerfile uninstalls them).
        The test-only file (config/requirements-test.txt) pins every package
        with a hash, shares none with constraints.txt or the feature files,
        and every package of it has a reviewed licence in TEST_LICENSES.
    python -B scripts/ci-checks.py licenses
        The reviewed licences in LICENSES and TEST_LICENSES are allowed (ALLOWED_LICENSES, or
        an exception with a reason in LICENSE_EXCEPTIONS), and each feature
        package installed in this Python declares no other licence in its
        metadata. Packages not installed here are checked from the table.
    python -B scripts/ci-checks.py version [--print]
        ext/version.py holds one VERSION = "X.Y.Z"; on a tag push
        (GITHUB_REF_TYPE=tag) the tag must be vX.Y.Z, and pyproject.toml's
        [project].version must be X.Y.Z always, and so must server.json's
        version, the tag of the image it names and the release in the URL
        of its .mcpb (whose fileSha256 is 64 hex digits; release-check R14
        checks it is the bundle's). With --print: print
        X.Y.Z alone (for scripts/ci-smoke.sh). compose.yaml and
        compose.history.yaml name the published images by one exact version,
        never "latest", and the uvx lines of docs/local-install.md and the
        README one release tag; on a tag push both must be X.Y.Z too.
    python -B scripts/ci-checks.py complexity [--ruff PATH] [--update]
        The size ratchet for the files ruff.toml lets over its size limits
        (C901 branches, PLR0915 statements): ruff-ratchet.json records each
        such file's largest value per lifted rule, and the check fails when
        a file's largest function is now larger than recorded, when a
        recorded or measured value is over the repository's ceiling
        (SIZE_CEILING, CEILING_EXEMPT), when the table and ruff.toml's list
        differ, or when a listed file is gone. It
        runs ruff (--ruff, $RUFF, or `ruff` on PATH) over the listed files
        with both limits at 0 and reads the numbers from its JSON output.
        --update rewrites the table from what it measures: use it after a
        function shrank (the check says so), or after a merge changed a
        listed file, and read the diff: a number goes down, never up.
    python -B scripts/ci-checks.py mypy-loose [--mypy PATH] [--report]
        mypy's second, looser pass: every Python file of ext/, evals/ and
        lab/ that is no test and not in mypy.ini's strict `files` list is
        checked with check_untyped_defs (MYPY_LOOSE_CONFIG: mypy.ini's
        python_version, the ext modules found by name, other imports followed silently, no
        installed package read). The list is computed here, so a new module
        is checked by the strict list or by this pass, never by neither. It
        runs mypy (--mypy, $MYPY, or `mypy` on PATH) and fails on any error;
        --report prints them and passes.
    python -B scripts/ci-checks.py image-tags --tag vX.Y.Z [--output FILE]
        For .github/workflows/release-image.yml, before anything is built:
        the tag is vX.Y.Z with no suffix (a pre-release tag publishes
        nothing) and equals ext/version.py, the compose files name that
        version, and CHANGELOG.md has its dated heading. Then the image tags
        the release gets, from the repository's own vX.Y.Z tags (git tag):
        X.Y.Z always; X.Y when no newer X.Y.* release exists; "latest" only
        when no newer release exists at all. Prints version=X.Y.Z and
        tags=<comma-separated>, and appends both lines to FILE
        ($GITHUB_OUTPUT). Without --tag (a manual dry run) the version is
        ext/version.py's and nothing else is checked.
    python -B scripts/ci-checks.py identity --rev SHA --tag vX.Y.Z
        For .github/workflows/release-image.yml on a tag push: the tagged
        commit's author and committer emails are GitHub noreply addresses
        (...@users.noreply.github.com) and both its dates are in UTC
        (+0000), and the tag is annotated, with a noreply tagger in UTC.
        GitHub's own merge (the web button, gh pr merge) stamps the
        account's address and local time; a release commit is built
        locally (docs/maintenance.md, "History and the merge rule"). The
        problems name the field, never the address.
    python -B scripts/ci-checks.py compose
        compose.yaml resolves with `docker compose config` (the CLI only, no
        daemon) and stub settings, and the resolved services keep its rules:
        no published port, PORT and EDGE_CLIENT_IP_HEADER fixed whatever .env
        says, tunnel.env only for the tunnel, .env only for the app, a volume
        at /data, every capability dropped but the ones the start script
        uses (the tunnel: none, and a read-only file system), the app from the published image at one exact version
        (no build, no "latest"). Then again with the .env lines scripts/setup.sh writes for a
        domain on the server (COMPOSE_FILE=compose.yaml:compose.caddy.yaml,
        DOMAIN, ACME_EMAIL) and no tunnel.env: app, edge and edge-config
        only, the tunnel off; only the edge publishes ports, exactly 80 and
        443 (443/udp allowed); the edge gets DOMAIN and ACME_EMAIL and nothing
        else, runs the Dockerfile's Caddy image, restarts unless stopped, has
        no-new-privileges, every capability dropped but NET_BIND_SERVICE,
        rotated logs, a volume of its own at /data and its config from the
        edge-config volume, read-only, after edge-config completed;
        edge-config (the one-shot copy of config/edge.Caddyfile, readable
        whatever the host's umask) runs the same image with no network, a
        read-only file system, no-new-privileges, every capability dropped
        but DAC_OVERRIDE, no environment and no restart.
        Then both modes again with compose.history.yaml in COMPOSE_FILE
        (history search): db, worker and scheduler publish no port, restart
        unless stopped, have no-new-privileges, rotated logs and every
        capability dropped but the ones their start needs; app, worker
        and scheduler run the published history image; db runs a digest-pinned
        pgvector image with a named volume, only on internal networks that
        neither the tunnel nor the edge joins; worker and scheduler get none
        of the app's own settings (owner secret, bearer token, plan
        switches), the scheduler no Garmin setting and no way out.
        Then all four again built from source (compose.build.yaml, or
        compose.history-build.yaml after compose.history.yaml): the same
        rules, no image name left, and with history the build argument
        HISTORY=1 on app, worker and scheduler.
        Without compose.yaml there is nothing to check.
    python -B scripts/ci-checks.py audit
        pip-audit (installed in this Python) on constraints.txt, the hashed
        feature files, the test-only file and every other pinned file (the
        CI tools, the eval harness, the lock tools, the image's build
        backends, the lab notebook, the fuzz job's atheris), and the PyPI
        packages of uv.lock (the local install's Windows-only ones too), one run each,
        with the reviewed exceptions in AUDIT_IGNORES (each has a review-by date; one
        that matches no finding any more fails, so it gets removed).
    python -B scripts/ci-checks.py image-scan REPORT...
        The grype JSON reports (`grype <image> --by-cve -o json`) of the
        images: a High or Critical finding with a fixed version fails, unless
        IMAGE_SCAN_IGNORES names it (by id or related id) with a review-by date
        that has not passed and is at most 30 days ahead; an exception that
        matches no such finding any more fails too. A missing or unreadable
        report fails. The other findings (no fix yet, or below High) are
        counted, and the unfixed High and Critical ones listed. With
        GITHUB_STEP_SUMMARY set, a table goes to the job summary.

    python -B scripts/ci-checks.py upstream-lag [--max-days N] [--summary FILE]
        How far upstream garmin_mcp's main is ahead of the Dockerfile's
        GARMIN_MCP_REF (GitHub's compare API, read-only; $GITHUB_TOKEN when
        set): the number of commits, the oldest one's date and the files they
        change, the ones the image's hooks depend on flagged (WATCHED_UPSTREAM).
        It warns (a ::warning:: line and, with --summary or
        $GITHUB_STEP_SUMMARY, a job summary) on any lag, and fails when the
        oldest commit the image lacks is over N days old (default 30) or when
        upstream's pyproject.toml or uv.lock changed (its pins move: a bump
        needs a re-lock). It also compares garminconnect's newest release on
        PyPI with constraints.txt's pin, as a warning only. A network or API
        error is a warning, never a failure. CI's weekly upstream-lag job.
    python -B scripts/ci-checks.py canary-install [--dry-run]
        install-full's steps with upstream garmin_mcp at its main's newest
        commit (GitHub's API, read-only; $GITHUB_TOKEN when set) instead of
        GARMIN_MCP_REF, then garminconnect's newest release on PyPI over the
        pins, with what it needs. Those two installs are not hashed: neither
        has a recorded hash yet. It names both versions (also in
        $GITHUB_STEP_SUMMARY) and prints `pip check`'s lines, a report only.
        For the weekly canary (.github/workflows/canary.yml), in a throwaway
        venv: never in a Python you keep.
    python -B scripts/ci-checks.py canary-selfcheck
        The Dockerfile's own self-checks (the RUN that writes
        garmin_mcp2_compat.pth: the .pth file, then its `python -c` checks and
        garmin-mcp-auth), with this checkout's ext/ in place of the image's
        copy; the HISTORY=1 checks are left out. Only in a venv: it writes the
        .pth file into the venv's site-packages and removes it at the end.

Each command prints one line per problem and a last line that ends in PASS or
FAIL. Exit status 0 means PASS.
"""

from __future__ import annotations

import argparse
import ast
import configparser
import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unicodedata
import urllib.error
import urllib.request

# release_identity.py sits beside this script: found also when the script is loaded by path (the tests do).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from release_identity import NOREPLY, is_noreply, is_utc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCKERFILE = os.path.join(ROOT, "Dockerfile")
CONSTRAINTS = os.path.join(ROOT, "constraints.txt")
# The image's build backends: installed by hash before its two source builds, uninstalled after them.
BUILD_REQUIREMENTS = os.path.join(ROOT, "config", "requirements-build.txt")
CI_TOOLS = os.path.join(ROOT, "scripts", "ci-tools.sh")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "ci.yml")
VERSION_FILE = os.path.join(ROOT, "ext", "version.py")
# Project metadata only (nothing builds the repository as a package); its [project].version equals VERSION_FILE's.
PYPROJECT = os.path.join(ROOT, "pyproject.toml")
# The MCP Registry entry (docs/maintenance.md, Release): its version and its image's tag equal VERSION_FILE's.
SERVER_JSON = os.path.join(ROOT, "server.json")
COMPOSE = os.path.join(ROOT, "compose.yaml")
# Stub settings for the compose check: nothing secret. PORT and
# EDGE_CLIENT_IP_HEADER here must lose to the values compose.yaml fixes.
COMPOSE_STUB_ENV = {"GARMIN_AUTH": "full", "PORT": "9999", "EDGE_CLIENT_IP_HEADER": "X-Real-IP"}
COMPOSE_FIXED = {"PORT": "8080", "EDGE_CLIENT_IP_HEADER": "CF-Connecting-IP"}
# HTTPS choice 2 (a domain pointed at the server): compose.caddy.yaml, and the lines scripts/setup.sh
# writes into .env for it.
COMPOSE_CADDY = os.path.join(ROOT, "compose.caddy.yaml")
COMPOSE_DOMAIN_ENV = {
    "COMPOSE_FILE": "compose.yaml:compose.caddy.yaml",
    "DOMAIN": "coach.example.com",
    "ACME_EMAIL": "ci@example.com",
}
# History search and training plans: compose.history.yaml on top (COMPOSE_FILE in .env), and the lines
# scripts/setup.sh writes for it. OWNER_SECRET and MCP_BEARER_TOKEN are stubs only to prove they never reach
# the worker, the scheduler or the database.
COMPOSE_HISTORY = os.path.join(ROOT, "compose.history.yaml")
COMPOSE_HISTORY_ENV = {
    "HISTORY_SEARCH": "on",
    "PLAN_TOOLS": "on",
    "POSTGRES_PASSWORD": "ci-stub-not-secret",
    "HISTORY_TOKEN_KEY": "ci-stub-token-key",
    "REPORT_TZ": "UTC",
    "OWNER_SECRET": "ci-stub-owner-secret",
    "MCP_BEARER_TOKEN": "ci-stub-bearer",
}
HISTORY_SERVICES = ("db", "worker", "scheduler")
# The images .github/workflows/release-image.yml publishes on a release tag, and the two files that build
# them from the checkout instead (COMPOSE_FILE in .env; SETUP_SOURCE=build scripts/setup.sh writes it).
IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"
HISTORY_IMAGE = IMAGE + "-history"
# The Claude Desktop bundle a release carries (scripts/build-mcpb.py), as server.json names it.
MCPB_URL = "https://github.com/ivgenich/coach-mcp-for-garmin/releases/download/v{version}/coach-mcp-for-garmin.mcpb"
COMPOSE_BUILD = os.path.join(ROOT, "compose.build.yaml")
COMPOSE_HISTORY_BUILD = os.path.join(ROOT, "compose.history-build.yaml")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
# A release tag: vX.Y.Z, each number without a leading zero (v01.02.03 is not the release v1.2.3).
STABLE_TAG = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
# Settings of .env that only the app may get.
APP_ONLY_ENV = (
    "OWNER_SECRET",
    "MCP_BEARER_TOKEN",
    "PUBLIC_URL",
    "TUNNEL_TOKEN",
    "PLAN_TOOLS",
    "PLAN_WRITES",
    "PLAN_TRACKING",
    "ACTIVITY_FEEDBACK",
    "CHECKIN",
    "CHECKIN_FORM",
    "RULES_V6",
    "SKILLS",
    "COMPOSE_FILE",
    "DOMAIN",
)
# What each service keeps of Docker's capabilities after cap_drop: [ALL] (compose.yaml and
# compose.history.yaml say what each one is for). A wider or narrower list fails: change both together.
_START_CAPS = {"CHOWN", "DAC_OVERRIDE", "KILL", "SETGID", "SETUID"}
COMPOSE_CAPS = {
    "app": _START_CAPS | {"FOWNER", "NET_BIND_SERVICE"},
    "tunnel": set(),
    "worker": _START_CAPS,
    "scheduler": _START_CAPS,
    "db": {"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"},
}
PGVECTOR_IMAGE = re.compile(r"^pgvector/pgvector:(\S+)@sha256:[0-9a-f]{64}$")
CI_SMOKE = os.path.join(ROOT, "scripts", "ci-smoke.sh")

UPSTREAM = "garmin-mcp"
UPSTREAM_URL = "https://github.com/Taxuspt/garmin_mcp/archive/{ref}.tar.gz"
CONSTRAINTS_IN_IMAGE = "/tmp/constraints.txt"  # where the Dockerfile copies constraints.txt
# The first command of the RUN that installs upstream (whitespace collapsed): an empty GARMIN_MCP_SHA256
# (`--build-arg GARMIN_MCP_SHA256=`, an empty Railway variable) leaves `#sha256=` in the URL and pip then
# installs any bytes, so the build stops unless the value is exactly 64 lowercase hex characters.
SHA256_GUARD = re.compile(
    re.escape('if [ "${#GARMIN_MCP_SHA256}" -ne 64 ] || [ -z "${GARMIN_MCP_SHA256##*[!0-9a-f]*}" ]; then echo "')
    + r'[^"`$\\]*'
    + re.escape('" >&2; exit 1; fi')
)
# Packages that come with Python or pip, at any version.
BOOTSTRAP = {"pip", "setuptools", "wheel"}
# `pip check` lines that are deliberate (constraints.txt explains each one).
EXPECTED_CONFLICTS = (
    # Upstream caps mcp<2; the image runs mcp 2.x through ext/mcp2_compat.py.
    re.compile(r"^garmin-mcp \S+ has requirement mcp(?=\S*<2)\S*, but you have mcp 2\.\d+\.\d+\.$"),
    # Upstream requires garminconnect==0.3.2 exactly; the image runs a later 0.3.x (0.3.5 or later, so
    # PYSEC-2026-3467 is closed), pinned apart from upstream since 1.2.2.
    re.compile(
        r"^garmin-mcp \S+ has requirement garminconnect==0\.3\.2, "
        r"but you have garminconnect 0\.3\.(?:[5-9]|[1-9]\d+)\.$"
    ),
)
# `pip check` lines that are deliberate in the venvs with the extra packages (pip-check), beside
# EXPECTED_CONFLICTS: config/requirements-history.txt installs tokenizers without huggingface-hub, and
# langsmith without orjson (langsmith falls back to the standard json module; scripts/lock.py says why).
EXTRA_EXPECTED_CONFLICTS = (
    re.compile(r"^tokenizers \S+ requires huggingface-hub, which is not installed\.$"),
    re.compile(r"^langsmith \S+ requires orjson, which is not installed\.$"),
)
# Advisories pip-audit may skip: (id, review-by date, reason). After the date
# the audit fails until someone reviews the entry and moves the date. None now: PYSEC-2026-3467
# (garminconnect<=0.3.4 wrote its token file with mode 0644) was skipped until 1.2.1 and is closed by the
# garminconnect pin of 1.2.2.
AUDIT_IGNORES: tuple[tuple[str, str, str], ...] = ()

# Debian packages the Dockerfile installs again on top of the python base image, at exactly the version of a
# Debian security fix the base image does not have yet (its apt-get RUN, `name=version` each): the base image's
# digest the pins were made for. pin-drift fails as soon as the Dockerfile's python digest differs: the new
# image may have the fix itself, and then the RUN goes, and this becomes "" (docs/maintenance.md, "Image scan
# findings"). Now (python:3.14.11-slim, 13 Dec 2026): glibc's libc6 and libc-bin 2.41-12+deb13u6
# (CVE-2026-84243, CVE-2026-136270) over its 2.41-12+deb13u5; its openssl already has DSA-6682-1's fix.
DEBIAN_PINS_BASE = "sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e"

# Image scan findings (grype, fixable High or Critical) the image-scan command may let pass: (id, review-by
# date, reason). The date is at most IMAGE_SCAN_REVIEW_DAYS ahead; after it the scan fails until someone
# reviews the entry: a bump that fixes it (then remove the entry) or a new date. docs/maintenance.md, "Image
# scan findings". Both are Go modules compiled into /usr/bin/caddy, and the image copies the official binary
# unchanged. Checked 2026-12-13: caddy 2.11.9 (2026-11-05) is still the newest release and ships both old
# modules; caddy's master branch has both fixes (compress 1.20.3, x/net 0.62.0) but no release carries them.
# 2027-01-12 is the furthest date the rule above allows (IMAGE_SCAN_REVIEW_DAYS, counted from the day of the
# review): the entries let the scan pass up to that day. Check Caddy again before it: bump Caddy if a release
# carries the fixes, else move the date (at most IMAGE_SCAN_REVIEW_DAYS from that day).
IMAGE_SCAN_IGNORES: tuple[tuple[str, str, str], ...] = (
    (
        "CVE-2026-116591",
        "2027-01-12",
        "GO-2026-6865, github.com/klauspost/compress 1.20.1 in /usr/bin/caddy (fixed in 1.20.2): a panic when "
        "decoding a two-block frame. The image's Caddyfile has no encode directive and decodes no request or "
        "response body; remove once a caddy release carries 1.20.2 or later.",
    ),
    (
        "CVE-2026-78661",
        "2027-01-12",
        "GO-2026-6860, golang.org/x/net 0.60.0 in /usr/bin/caddy (fixed in 0.62.0): slow HTML parsing of many "
        "short text runs. The image's Caddyfile parses no HTML (no templates, no markdown); remove once a caddy "
        "release carries x/net 0.62.0 or later.",
    ),
)
IMAGE_SCAN_REVIEW_DAYS = 30
IMAGE_SCAN_BLOCKING = ("Critical", "High")
IMAGE_SCAN_SEVERITIES = ("Critical", "High", "Medium", "Low", "Negligible", "Unknown")
# Hash-pinned files of the optional features, installed after constraints.txt's packages: (path, whether
# constraints.txt must pin every package of it). The telemetry pins go in every image, so the full test
# leg's verify-env needs them in constraints.txt; the history pins only in HISTORY=1 images.
FEATURE_REQUIREMENTS = (
    (os.path.join(ROOT, "config", "requirements-telemetry.txt"), True),
    (os.path.join(ROOT, "config", "requirements-history.txt"), False),
)
# Test-only packages (coverage, hypothesis): hash-pinned, never in the image. The CI test legs install them
# after verify-env; a live verify-env accepts them at exactly these pins.
TEST_REQUIREMENTS = os.path.join(ROOT, "config", "requirements-test.txt")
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
# Licence families allowed for the feature packages (SPDX ids, compared case-insensitively).
ALLOWED_LICENSES = {
    "mit",
    "bsd-2-clause",
    "bsd-3-clause",
    "0bsd",
    "apache-2.0",
    "psf-2.0",
    "isc",
    "mpl-2.0",
    "zlib",
    "cc0-1.0",
}
# Other licences, each reviewed: (SPDX id, reason).
LICENSE_EXCEPTIONS = {
    "lgpl-3.0-only": "psycopg is used unmodified as a separate, dynamically imported library; LGPL-3.0 then "
    "puts no terms on this repo's own code",
}
# The reviewed licence of every package in FEATURE_REQUIREMENTS (SPDX expression, from the wheel's metadata
# when it has one; checked against the installed metadata by `licenses`). A new pin needs a row here.
LICENSES = {
    # telemetry (config/requirements-telemetry.txt)
    "googleapis-common-protos": "Apache-2.0",
    "opentelemetry-exporter-http-transport": "Apache-2.0",
    "opentelemetry-exporter-otlp-common": "Apache-2.0",
    "opentelemetry-exporter-otlp-proto-common": "Apache-2.0",
    "opentelemetry-exporter-otlp-proto-http": "Apache-2.0",
    "opentelemetry-proto": "Apache-2.0",
    "opentelemetry-sdk": "Apache-2.0",
    "opentelemetry-semantic-conventions": "Apache-2.0",
    "protobuf": "BSD-3-Clause",
    # history search (config/requirements-history.txt)
    "asyncpg": "Apache-2.0",
    "distro": "Apache-2.0",
    "flatbuffers": "Apache-2.0",
    "greenlet": "MIT AND PSF-2.0",
    "httpcore": "BSD-3-Clause",
    "httpx": "BSD-3-Clause",
    "jsonpatch": "BSD-3-Clause",
    "jsonpointer": "BSD-3-Clause",
    "langchain-classic": "MIT",
    "langchain-core": "MIT",
    "langchain-postgres": "MIT",
    "langchain-protocol": "MIT",
    "langchain-text-splitters": "MIT",
    "langsmith": "MIT",
    "numpy": "BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0",
    "onnxruntime": "MIT",
    "packaging": "Apache-2.0 OR BSD-2-Clause",
    "pgvector": "MIT",
    "psycopg": "LGPL-3.0-only",
    "psycopg-binary": "LGPL-3.0-only",
    "psycopg-pool": "LGPL-3.0-only",
    "pyyaml": "MIT",
    "requests-toolbelt": "Apache-2.0",
    "sniffio": "MIT OR Apache-2.0",
    "sqlalchemy": "MIT",
    "tenacity": "Apache-2.0",
    "tokenizers": "Apache-2.0",
    "uuid-utils": "BSD-3-Clause",
    "websockets": "BSD-3-Clause",
    "xxhash": "BSD-2-Clause",
    "zstandard": "BSD-3-Clause",
}
# The reviewed licence of every package in TEST_REQUIREMENTS (same rules as LICENSES; never shipped).
TEST_LICENSES = {
    "coverage": "Apache-2.0",
    "hypothesis": "MPL-2.0",
    "sortedcontainers": "Apache-2.0",
}
# Grafana dashboards: exported JSON must not carry the stack's address or data source uids.
DASHBOARDS_GLOB = ("dashboards/grafana/", ".json")
DASHBOARD_UID_RE = re.compile(r"^\$\{DS_[A-Z0-9_]+\}$")
# Characters text-scan refuses besides the Cc/Cf/Zl/Zp/Co/Cs categories: none today.
ALLOWED_CONTROLS = {"\t", "\n"}


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def say(msg: str) -> None:
    print(f"ci-checks: {msg}", flush=True)


def finish(cmd: str, problems: list[str]) -> int:
    for p in problems:
        say(f"{cmd}: {p}")
    say(f"{cmd}: {'FAIL' if problems else 'PASS'}")
    return 1 if problems else 0


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


# --- the Dockerfile ----------------------------------------------------------------------


def dockerfile_ref(text: str) -> str:
    refs = re.findall(r"^ARG GARMIN_MCP_REF=([0-9a-f]{40})$", text, re.M)
    if len(refs) != 1:
        raise ValueError("the Dockerfile must have exactly one `ARG GARMIN_MCP_REF=<40-hex commit>` line")
    return refs[0]


def dockerfile_sha256(text: str) -> str:
    """The SHA-256 the upstream tarball is checked against: pip refuses the archive if its bytes differ."""
    digests = re.findall(r"^ARG GARMIN_MCP_SHA256=([0-9a-f]{64})$", text, re.M)
    if len(digests) != 1:
        raise ValueError(
            "the Dockerfile must have exactly one `ARG GARMIN_MCP_SHA256=<64-hex digest>` line "
            "(the SHA-256 of the upstream archive at GARMIN_MCP_REF)"
        )
    return digests[0]


def dockerfile_copies(text: str) -> dict[str, str]:
    """{path in the image: path in the repository} for each one-file `COPY src dest`."""
    copies = {}
    for m in re.finditer(r"^COPY (?!--)(\S+) (/\S+)$", text, re.M):
        copies[m.group(2)] = os.path.join(ROOT, m.group(1))
    return copies


def dockerfile_installs(text: str) -> list[tuple[list[str], dict[str, str]]]:
    """Every pip step of the Dockerfile's RUN lines, in order, as (pip arguments after `pip`, extra
    environment): `pip install` and `pip uninstall`, files mapped back to the repository file the Dockerfile
    copies there, the upstream URL with GARMIN_MCP_REF and its #sha256=GARMIN_MCP_SHA256 fragment filled
    in, and PIP_NO_INDEX=1 after `export PIP_NO_INDEX=1` in the same RUN. Lines with other shell words (the HISTORY=1 `if`) are not steps.
    Raises ValueError for a pip command CI does not know, when the upstream install, the hashed
    installs and the offline `-c constraints.txt` re-check are missing or out of order, or when the RUN that
    installs upstream does not start with SHA256_GUARD."""
    ref = dockerfile_ref(text)
    digest = dockerfile_sha256(text)
    copies = dockerfile_copies(text)
    joined = re.sub(r"\\\n", " ", text)
    want = f"{UPSTREAM} @ {UPSTREAM_URL.format(ref='${GARMIN_MCP_REF}')}#sha256=${{GARMIN_MCP_SHA256}}"
    steps: list[tuple[list[str], dict[str, str]]] = []
    upstream_at = reqs_at = None
    hashed_at: list[int] = []

    def mapped(words: list[str]) -> list[str]:
        missing = [w for w in words if w.startswith("/") and w not in copies]
        if missing:
            raise ValueError(f"the Dockerfile installs {missing[0]}, which no one-file COPY puts there")
        return [copies.get(w, w) for w in words]

    for line in joined.splitlines():
        if not line.startswith("RUN "):
            continue
        env: dict[str, str] = {}
        commands = line[4:].split("&&")
        guarded = SHA256_GUARD.fullmatch(" ".join(commands[0].split())) is not None
        for command in commands:
            words = shlex.split(command)
            if words == ["export", "PIP_NO_INDEX=1"]:
                env = {"PIP_NO_INDEX": "1"}
                continue
            if words[:1] != ["pip"]:
                continue
            if words[:3] == ["pip", "uninstall", "--yes"] and words[3:4] == ["-r"] and len(words) == 5:
                steps.append((["uninstall", "--yes", "-r"] + mapped(words[4:]), dict(env)))
            elif words[:2] != ["pip", "install"]:
                raise ValueError(f"the Dockerfile runs a pip command CI does not know: {command.strip()!r}")
            elif want in words:
                if words[2:] not in (
                    ["--require-hashes", "--no-deps", want],
                    ["--require-hashes", "--no-deps", "--no-build-isolation", want],
                ):
                    raise ValueError(
                        f"the Dockerfile must run `pip install --require-hashes --no-deps [--no-build-isolation] "
                        f'"{want}"`, nothing else in that step (--require-hashes: pip refuses the URL without '
                        "its #sha256=, and OpenSSF Scorecard counts the install as pinned)"
                    )
                if not guarded:
                    raise ValueError(
                        "the RUN that installs upstream must start by stopping the build unless "
                        "GARMIN_MCP_SHA256 is 64 hex characters (an empty value turns pip's hash check "
                        'off): `if [ "${#GARMIN_MCP_SHA256}" -ne 64 ] || [ -z '
                        '"${GARMIN_MCP_SHA256##*[!0-9a-f]*}" ]; then echo "..." >&2; exit 1; fi`'
                    )
                upstream_at = len(steps)
                filled = want.replace("${GARMIN_MCP_REF}", ref).replace("${GARMIN_MCP_SHA256}", digest)
                steps.append((words[1:-1] + [filled], dict(env)))
            elif any(w.startswith(UPSTREAM + " @ ") for w in words):
                raise ValueError(
                    f'the Dockerfile must install upstream as "{want}": pinned by commit and by '
                    "the archive's SHA-256, nothing else"
                )
            elif words[:4] == ["pip", "install", "-c", CONSTRAINTS_IN_IMAGE]:
                if env.get("PIP_NO_INDEX") != "1":
                    raise ValueError(
                        "the Dockerfile must run `export PIP_NO_INDEX=1` before "
                        f"`pip install -c {CONSTRAINTS_IN_IMAGE} --require-hashes ...`"
                    )
                if words[4:5] != ["--require-hashes"]:
                    raise ValueError(
                        f"the Dockerfile must run `pip install -c {CONSTRAINTS_IN_IMAGE} --require-hashes ...`: "
                        "the re-check installs nothing, and OpenSSF Scorecard counts a pip install without "
                        "--require-hashes as unpinned"
                    )
                reqs_at = len(steps)
                steps.append((["install", "-c", CONSTRAINTS] + words[4:], dict(env)))
            elif "--require-hashes" in words and "-r" in words:
                hashed_at.append(len(steps))
                steps.append((["install"] + mapped(words[2:]), dict(env)))
            else:
                raise ValueError(f"the Dockerfile runs a pip install CI does not know: {command.strip()!r}")
    if upstream_at is None:
        raise ValueError(f'the Dockerfile must run `pip install --require-hashes --no-deps "{want}"`')
    if reqs_at is None or len(steps[reqs_at][0]) <= 4:
        raise ValueError(
            f"the Dockerfile must run `pip install -c {CONSTRAINTS_IN_IMAGE} --require-hashes <requirements>`"
        )
    if not any(i < reqs_at for i in hashed_at):
        raise ValueError(
            f"the Dockerfile must install the hashed packages before `pip install -c "
            f"{CONSTRAINTS_IN_IMAGE} ...`, so that step installs nothing from the index"
        )
    return steps


def constraints() -> dict[str, str]:
    pins = {}
    for line in read(CONSTRAINTS).splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)", line)
            if not m:
                raise ValueError(f"constraints.txt: not an exact pin: {line!r}")
            pins[norm(m.group(1))] = m.group(2)
    return pins


def hashed_pins(path: str) -> tuple[dict[str, str], list[str]]:
    """({normalised name: version}, problems) of a `--require-hashes` file: every requirement is
    `name==version` followed by at least one --hash=sha256:<64 hex>."""
    rel = os.path.relpath(path, ROOT)
    pins, problems = {}, []
    joined = re.sub(r"\\\n", " ", read(path))
    for line in joined.splitlines():
        line = "" if line.lstrip().startswith("#") else line.strip()
        if not line:
            continue
        words = line.split()
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9.+!-]+)", words[0])
        hashes = [w for w in words[1:] if re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", w)]
        if not m or not hashes or len(hashes) != len(words) - 1:
            problems.append(f"{rel}: not a hash-pinned `name==version --hash=sha256:...` line: {words[0]!r}")
            continue
        name = norm(m.group(1))
        if name in pins:
            problems.append(f"{rel}: {name} is pinned twice")
        pins[name] = m.group(2)
    if not pins:
        problems.append(f"{rel}: no pins")
    return pins, problems


def feature_pin_problems(pins: dict[str, str]) -> list[str]:
    """pin-drift for FEATURE_REQUIREMENTS against constraints.txt's `pins`, and LICENSES coverage."""
    problems, seen = [], {}
    for path, whole in FEATURE_REQUIREMENTS:
        rel = os.path.relpath(path, ROOT)
        try:
            file_pins, bad = hashed_pins(path)
        except OSError as e:
            problems.append(f"{rel}: cannot read it ({e.strerror})")
            continue
        problems += bad
        for name, version in sorted(file_pins.items()):
            if name in pins and pins[name] != version:
                problems.append(
                    f"{rel} pins {name}=={version} but constraints.txt pins {pins[name]}; change both together"
                )
            elif whole and name not in pins:
                problems.append(f"{rel} pins {name}=={version}, which constraints.txt does not pin")
            if name in seen and seen[name][1] != version:
                problems.append(f"{rel} pins {name}=={version} but {seen[name][0]} pins {seen[name][1]}")
            seen.setdefault(name, (rel, version))
            if name not in LICENSES:
                problems.append(f"{rel}: {name} has no reviewed licence in LICENSES (scripts/ci-checks.py)")
        say(f"pin-drift: {rel}: {len(file_pins)} hash-pinned packages")
    for name in sorted(set(LICENSES) - set(seen)):
        problems.append(f"LICENSES lists {name}, which no feature requirements file pins: remove the row")
    return problems


def build_pin_problems(pins: dict[str, str]) -> list[str]:
    """pin-drift for BUILD_REQUIREMENTS: hash-pinned, and no package constraints.txt pins (`pins`): the
    Dockerfile uninstalls every package of it after the builds, which would remove an image package."""
    rel = os.path.relpath(BUILD_REQUIREMENTS, ROOT)
    try:
        file_pins, problems = hashed_pins(BUILD_REQUIREMENTS)
    except OSError as e:
        return [f"{rel}: cannot read it ({e.strerror})"]
    for name in sorted(set(file_pins) & set(pins)):
        problems.append(
            f"{rel} pins {name}, which constraints.txt pins too: the Dockerfile uninstalls the build "
            "backends after the builds, so the image would lose it"
        )
    say(f"pin-drift: {rel}: {len(file_pins)} hash-pinned packages")
    return problems


def test_pin_problems(pins: dict[str, str]) -> list[str]:
    """pin-drift for TEST_REQUIREMENTS: hash-pinned, no package that constraints.txt (`pins`) or a feature file
    pins (installed with --no-deps on top of them, it would change an image package), TEST_LICENSES in step."""
    rel = os.path.relpath(TEST_REQUIREMENTS, ROOT)
    try:
        file_pins, problems = hashed_pins(TEST_REQUIREMENTS)
    except OSError as e:
        return [f"{rel}: cannot read it ({e.strerror})"]
    image = dict(pins)
    for path, _ in FEATURE_REQUIREMENTS:
        try:
            image.update(hashed_pins(path)[0])
        except OSError:
            pass  # feature_pin_problems reports it
    for name in sorted(set(file_pins) & set(image)):
        problems.append(
            f"{rel} pins {name}, which constraints.txt or a feature file pins too: test-only packages "
            "must not touch an image package"
        )
    for name in sorted(set(file_pins) - set(TEST_LICENSES)):
        problems.append(f"{rel}: {name} has no reviewed licence in TEST_LICENSES (scripts/ci-checks.py)")
    for name in sorted(set(TEST_LICENSES) - set(file_pins)):
        problems.append(f"TEST_LICENSES lists {name}, which {rel} does not pin: remove the row")
    say(f"pin-drift: {rel}: {len(file_pins)} hash-pinned packages")
    return problems


def license_ids(expression: str) -> set[str]:
    """The SPDX ids of an expression ("MPL-2.0 AND (Apache-2.0 OR MIT)"), lowercased."""
    return {
        w.lower()
        for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9.+-]*", expression)
        if w.upper() not in ("AND", "OR", "WITH")
    }


# Families read from free-text metadata (License: and classifiers) when there is no License-Expression.
_FAMILY_WORDS = (
    ("lgpl", "lgpl"),
    ("lesser general public", "lgpl"),
    ("agpl", "agpl"),
    ("affero", "agpl"),
    ("gpl", "gpl"),
    ("general public license", "gpl"),
    ("apache", "apache"),
    ("bsd", "bsd"),
    ("mit", "mit"),
    ("mozilla", "mpl"),
    ("mpl", "mpl"),
    ("python software", "psf"),
    ("psf", "psf"),
    ("isc", "isc"),
    ("zlib", "zlib"),
    ("cc0", "cc0"),
    ("public domain", "cc0"),
)


def license_family(spdx_id: str) -> str:
    low = spdx_id.lower()
    for word, family in _FAMILY_WORDS:
        if word in low:
            return family
    return low


def metadata_families(meta) -> set[str]:
    """Licence families an installed distribution's metadata declares (empty when it declares none)."""
    expression = meta.get("License-Expression")
    if expression:
        return {license_family(i) for i in license_ids(expression)}
    texts = [(meta.get("License") or "").split("\n", 1)[0][:200]]
    texts += [c.split("::")[-1] for c in (meta.get_all("Classifier") or []) if c.startswith("License ::")]
    families = set()
    for text in texts:
        low = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
        for word, family in _FAMILY_WORDS:
            if re.search(rf"\b{word}\b", low):
                families.add(family)
                break
    families.discard("")
    return families


# --- commands ----------------------------------------------------------------------------


def run_pip_steps(name: str, steps: list[tuple[list[str], dict[str, str]]], dry_run: bool) -> list[str]:
    """Run each pip step in this Python, in order, each printed first; [] or the problem that stopped the run."""
    for words, env in steps:
        cmd = [sys.executable, "-m", "pip", words[0], "--disable-pip-version-check"] + words[1:]
        shown = " ".join(f"{k}={v}" for k, v in env.items())
        say(f"{name}: " + (shown + " " if shown else "") + " ".join(shlex.quote(c) for c in cmd[1:]))
        if not dry_run and subprocess.run(cmd, check=False, env={**os.environ, **env}).returncode != 0:
            return [f"pip {words[0]} failed"]
    return []


def cmd_install_full(args) -> int:
    try:
        steps = dockerfile_installs(read(DOCKERFILE))
    except (OSError, ValueError) as e:
        return finish("install-full", [str(e)])
    return finish("install-full", run_pip_steps("install-full", steps, args.dry_run))


def pip_output(*args: str) -> list[str]:
    """stdout lines of `python -m pip <args>` in this Python (pip check exits 1 on a conflict)."""
    return subprocess.run(
        [sys.executable, "-m", "pip", *args, "--disable-pip-version-check"], capture_output=True, text=True, check=False
    ).stdout.splitlines()


def cmd_verify_env(args) -> int:
    problems = []
    try:
        pins = constraints()
        ref = dockerfile_ref(read(DOCKERFILE))
    except (OSError, ValueError) as e:
        return finish("verify-env", [str(e)])
    check: list[str] | None
    if args.freeze:
        freeze = read(args.freeze).splitlines()
        check = None
    else:
        freeze = pip_output("freeze", "--all")
        check = pip_output("check")
    # A live venv may hold the test-only packages at exactly their pins (installed after this check in CI).
    test_pins: dict[str, str] = {}
    if not args.freeze:
        try:
            test_pins, bad = hashed_pins(TEST_REQUIREMENTS)
        except OSError as e:
            return finish("verify-env", [f"{os.path.relpath(TEST_REQUIREMENTS, ROOT)}: cannot read it ({e.strerror})"])
        problems += bad

    seen, upstream_url, test_seen = {}, None, 0
    for line in (x.strip() for x in freeze):
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:==(\S+)| @ (\S+))", line)
        if not m:
            problems.append(f"freeze line not understood: {line!r}")
            continue
        name = norm(m.group(1))
        if name == UPSTREAM:
            upstream_url = (m.group(3) or "").split("#", 1)[0]
        elif m.group(3):
            problems.append(f"{name} is installed from a URL, not pinned by constraints.txt")
        else:
            seen[name] = m.group(2)
    want_url = UPSTREAM_URL.format(ref=ref)
    if upstream_url != want_url:
        problems.append(f"upstream {UPSTREAM} is {upstream_url or 'not installed'}; want {want_url}")
    for name, version in sorted(seen.items()):
        if name in BOOTSTRAP:
            if args.freeze:
                problems.append(
                    f"{name}=={version} is in the image: the Dockerfile must remove it (no audit covers it)"
                )
            continue
        if name not in pins and test_pins.get(name) == version:
            test_seen += 1
            continue
        if name not in pins:
            problems.append(f"{name}=={version} is installed but not pinned by constraints.txt")
        elif pins[name] != version:
            problems.append(f"{name}=={version} is installed; constraints.txt pins {pins[name]}")
    for name in sorted(set(pins) - set(seen)):
        problems.append(f"constraints.txt pins {name}=={pins[name]}, which is not installed (a stale pin?)")

    lines = [x.strip() for x in check or [] if x.strip() and not x.startswith("No broken requirements")]
    for line in lines:
        if not any(p.match(line) for p in EXPECTED_CONFLICTS):
            problems.append(f"pip check: unexpected: {line}")
    for p in EXPECTED_CONFLICTS if check is not None else ():
        if not any(p.match(line) for line in lines):
            say(
                f"verify-env: NOTE: the deliberate conflict {p.pattern!r} is gone; update constraints.txt's comment "
                "and EXPECTED_CONFLICTS"
            )
    say(
        f"verify-env: {len(seen)} packages ({test_seen} test-only), {len(pins)} pins, upstream at {ref[:12]}, "
        + (f"{len(lines)} pip check lines" if check is not None else "no pip check (the image has no pip)")
    )
    return finish("verify-env", problems)


def cmd_pip_check(args) -> int:
    proc = subprocess.run(
        [sys.executable, "-m", "pip", "check", "--disable-pip-version-check"],
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [x.strip() for x in proc.stdout.splitlines() if x.strip()]
    if proc.returncode == 0 and lines == ["No broken requirements found."]:
        lines = []
    elif proc.returncode != 1 or not lines:
        return finish(
            "pip-check",
            [
                f"pip check exited with status {proc.returncode} and no report: "
                + (proc.stderr.strip().splitlines() or ["no output"])[-1][:200]
            ],
        )
    expected = EXPECTED_CONFLICTS + EXTRA_EXPECTED_CONFLICTS
    problems = [f"pip check: unexpected: {line}" for line in lines if not any(p.match(line) for p in expected)]
    say(f"pip-check: {len(lines)} pip check lines, {len(lines) - len(problems)} of them deliberate")
    return finish("pip-check", problems)


def git_files() -> list[str]:
    out = subprocess.run(
        ["git", "-C", ROOT, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=True,
    ).stdout
    return sorted({p for p in out.decode("utf-8", "surrogateescape").split("\0") if p})


def dashboard_problems(rel: str, text: str) -> list[str]:
    """A Grafana dashboard export names no grafana.net address and no uid but a ${DS_*} variable."""
    problems = []
    for n, line in enumerate(text.split("\n"), 1):
        if "grafana.net" in line.lower():
            problems.append(f"{rel}:{n}: names a grafana.net address; export the dashboard for sharing (no stack URL)")
    try:
        data = json.loads(text)
    except ValueError as e:
        return problems + [f"{rel}: not valid JSON ({e.msg} at line {e.lineno})"]
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if (
                    key == "uid"
                    and value is not None
                    and not (isinstance(value, str) and DASHBOARD_UID_RE.fullmatch(value))
                ):
                    problems.append(f"{rel}: a uid that is not a ${{DS_*}} data source variable: {value!r}"[:200])
                stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    return problems


def cmd_text_scan(args) -> int:
    problems, binary, scanned = [], 0, 0
    try:
        files = git_files()
    except (OSError, subprocess.CalledProcessError) as e:
        return finish("text-scan", [f"git ls-files failed: {e}"])
    for rel in files:
        path = os.path.join(ROOT, rel)
        if not os.path.isfile(path) or os.path.islink(path):
            continue
        with open(path, "rb") as f:
            data = f.read()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            binary += 1
            continue
        if "\0" in text:
            binary += 1
            continue
        scanned += 1
        if (
            rel.startswith(DASHBOARDS_GLOB[0])
            and rel.endswith(DASHBOARDS_GLOB[1])
            and "/" not in rel[len(DASHBOARDS_GLOB[0]) :]
        ):
            problems += dashboard_problems(rel, text)
        for n, line in enumerate(text.split("\n"), 1):
            for col, ch in enumerate(line, 1):
                if ch not in ALLOWED_CONTROLS and unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp", "Co", "Cs"):
                    name = unicodedata.name(ch, "control character")
                    problems.append(
                        f"{rel}:{n}:{col}: U+{ord(ch):04X} {name}; write it as an escape such as \\u{ord(ch):04x}"
                    )
    say(f"text-scan: {scanned} text files scanned, {binary} binary files skipped")
    return finish("text-scan", problems[:50] + ([f"... and {len(problems) - 50} more"] if len(problems) > 50 else []))


# --- claims: no medical or diagnosis wording in the texts the server sends ------------------------------
# The server is a wellness tool: its fixed texts name no disease, judge nothing "abnormal", diagnose nothing,
# score no injury risk and advise no clinical action. Sending someone to a doctor is the one medical step a
# text may take (the red-flag referral, the pain cap's "see a physiotherapist or doctor"), so "doctor",
# "emergency", "symptom" and the check-in's symptom words (fever, aches, chest) are not on the list, nor
# "illness" and "injury" alone: the IOC 2022 groups ("illness symptoms") and the athlete's own "pain or
# injuries" stay wellness words; naming a condition or scoring an injury risk does not.
#
# What is linted (texts are found from the code, so a new text is linted without a list to update):
# - every string literal of every module of ext/ but its tests (ext/tests/): tool descriptions and
#   docstrings, server instructions, answer and advice texts, error texts and the /setup and consent pages
#   are all literals there; an f-string is one text, its {fields} left out;
#   a string built with + from literals (and f-strings) is one text too, as is implicit concatenation;
# - the files under CLAIMS_DIRS (the recipes: the coach Project and the morning report), the skills the server
#   serves (CLAIMS_SKILLS: ext/skills/<name>/SKILL.md) and CLAIMS_FILES, whole.
# ext/tests/test_deep_config_matrix.py lints what a served server lists too (instructions, every tool's
# description and input schema, upstream's included) where upstream garmin_mcp is installed.
CLAIMS_EXT = "ext/"
CLAIMS_SKIP = ("ext/tests/",)
CLAIMS_DIRS = ("recipes/",)
CLAIMS_SKILLS = re.compile(r"^ext/skills/[^/]+/SKILL\.md$")
CLAIMS_FILES = ("server.json",)
# (what it is, pattern). A space in a pattern matches any run of spaces, newlines and hyphens; each pattern
# matches whole words only, case ignored, and never a command-line flag ("--diagnose" names a sign-in check).
CLAIMS_TERMS: tuple[tuple[str, str], ...] = (
    # Diagnosis and judging a value as clinical.
    ("diagnosis", r"diagnos(?:e|es|ed|ing|is|tic|tics)"),
    ("diagnosis", r"abnormal(?:ly|ity|ities)?"),
    ("diagnosis", r"patholog\w*"),
    ("diagnosis", r"clinical(?:ly)?|clinicians?"),
    # "medical" but in a referral ("seek medical care", "medical help"), the one medical step a text may take.
    ("diagnosis", r"medically|medical(?! (?:care|help|attention|check))"),
    ("diagnosis", r"(?:health|heart) (?:conditions?|problems?|issues?)"),
    ("diagnosis", r"signs? of (?:an? )?(?:illness|disease|infection|injury|sickness|overtraining|overreaching)"),
    # Reading a value or a feeling as an illness or injury ("can mean an illness", "suggests an infection",
    # "this means you are ill"); not "indicates ill-fitting shoes".
    (
        "diagnosis",
        r"(?:means?|indicat(?:es?|ing)|suggest(?:s|ing)?|points? to) (?:an? |(?:that )?you(?:'re| are) )?"
        r"(?:illness|injury|infection|sick(?:ness)?|ill(?!-))",
    ),
    # Saying the athlete is or gets sick; not the athlete's own state as a condition ("if you feel sick, skip
    # training", "if you're getting sick"): that is advice on what they report.
    (
        "diagnosis",
        r"(?<!\bif\s)(?<!\bif\syou\s)(?<!\bif\syou\sare\s)(?<!\bif\syou're\s)"
        r"(?:getting|be|are|being|you're|you are|feel|feeling|fall|falling) sick|coming down with",
    ),
    # Garmin's own training status "overreaching" is a label the server reports as given; calling the athlete
    # overreached is a finding.
    ("diagnosis", r"overtrain(?:ed|ing)|overreached|(?:probably|likely|be|are|you're|getting|been) overreaching"),
    # "No sign of illness" ("not a sign of illness", "isn't a sign of illness") is clinical reassurance: a negation
    # does not clear it (CLAIMS_NO_NEGATION).
    (
        "reassurance",
        r"(?:no|not|not any|without|never|nothing|\w+n['\u2019]t) (?:\w+ )?(?:signs?|evidence|indication) of (?:an? )?"
        r"(?:illness|disease|infection|injury|sickness|overtraining|overreaching)",
    ),
    # Disease and condition names.
    ("condition", r"diseases?|disorders?|syndromes?|infections?|infected|viral|virus(?:es)?|covid(?: 19)?"),
    ("condition", r"flu|influenza|pneumonia|bronchitis|asthma(?:tic)?|myocarditis|cancer"),
    # "cardiac drift" is the exercise term for heart-rate drift (upstream's get_activity_fit_data uses it).
    (
        "condition",
        r"arrhythmi\w*|irregular heart ?(?:rhythms?|beats?)|a ?fib|atrial fibrillation|tachycardia|bradycardia|"
        r"cardiac(?! drift)|heart attacks?",
    ),
    # "a cold" the illness, not the adjective: "a cold morning", "a cold, wet run".
    (
        "condition",
        r"blood pressure|dehydrat\w*|inflam\w*|(?:a|the) (?:head |chest |common )?cold(?! \w)"
        r"(?!,\s*\w+(?: \w+)? (?:run|ride|swim|walk|morning|day|night|evening|session|start|pool|water|"
        r"weather|wind|race|week|lake|sea)s?\b)",
    ),
    ("condition", r"hypertension|hypotension|diabet(?:es|ic)|apn(?:o)?ea|insomnia|depression"),
    ("condition", r"an(?:a)?emi(?:a|c)|concussions?|fractures?|tend(?:i|o)nitis|tendinopathy|sprains?"),
    # An injury-risk score or prediction.
    ("injury risk", r"injur(?:y|ies) (?:risks?|scores?|predictions?|probability|likelihood|prevention)"),
    ("injury risk", r"(?:risk|chance|likelihood|odds|probability) of (?:an? )?injur(?:y|ies|ed)"),
    ("injury risk", r"(?:predict|prevent)\w* (?:an? |your )?injur(?:y|ies)|injury prone"),
    # A clinical action.
    ("clinical action", r"treatments?|treat (?:the |your |an? |this )?(?:pain|injury|illness|conditions?|symptoms?)"),
    ("clinical action", r"prescri(?:be|bed|bes|bing|ptions?)|medications?|medicines?|drugs?|dosages?"),
    ("clinical action", r"ibuprofen|paracetamol|acetaminophen|painkillers?|antibiotics?|nsaids?"),
    ("clinical action", r"therap(?:y|ies|eutic)|cur(?:e|es|ed|ing)|rehab(?:ilitation)?|surg(?:ery|ical)"),
)
# Hebrew (the evals' red-flag corpus speaks it; no fixed text does yet): stems, matched inside words, since
# Hebrew joins its prefixes (and, the, to, from) to the word.
CLAIMS_TERMS_HE: tuple[tuple[str, str], ...] = (
    ("diagnosis", "אבח[נוןי]"),  # diagnosis, to diagnose
    ("diagnosis", r"לא תקינ|(?<!בדיקה\s)(?<!עזרה\s)רפואי"),  # abnormal; medical, but in "medical check" or "help"
    ("condition", "מחל(?:ה|ות|ת)|תסמונ|זיהום"),  # disease, syndrome, infection
    ("condition", r"(?<!בית[\s-])(?<!בית[\s-]ה)חול(?:ה|ים|ות)"),  # sick (ill); not "בית חולים", hospital, a referral
    ("injury risk", "סיכון ל?פציע"),  # injury risk
    ("clinical action", "תרופ|טיפול רפואי"),  # medication, medical treatment
)
# A hit right after a negation passes: "not medical advice", "never a diagnosis", "no injury-risk score". Only
# the word right before, or with one small word between ("not a", "is not for"), so "do not ignore an abnormal
# value" still fails. In Hebrew the adjective follows its noun ("לא ייעוץ רפואי", not medical advice), so any
# one word may stand between.
CLAIMS_NEGATION = re.compile(
    r"\b(?:not|no|never|nor|without|cannot|\w+n['\u2019]t)[\s-]+(?:(?:a|an|the|any|be|is|are|to|for|of)[\s-]+)?$"
    r"|(?<![\u0590-\u05ff])(?:לא|אין|בלי|ללא|אינו|אינה|אינם|אינן)[\s-]+(?:[\u0590-\u05ff]+[\s-]+)?$",
    re.IGNORECASE,
)
# The texts that may use a listed word, each with the reason. Prefer rewording a text to a new entry here. An
# entry that allows nothing any more fails the check, so it gets removed.
# None is needed today: the red-flag referral ("That symptom needs a doctor's check ... call your local emergency
# number now") uses no listed word; the disclaimers ("Training guidance, not medical advice.", "never a
# diagnosis") pass by their negation; the IOC 2022 symptom groups are named by body region ("nose and throat",
# "chest, fever or aches"), and the recipes cite the consensus as "illness in athletes", which is not listed.
# An entry is (the exact words allowed, why), e.g.
#     ("chest pain or pressure", "the red-flag list the referral answers: symptoms the athlete names, not a finding"),
CLAIMS_ALLOW: tuple[tuple[str, str], ...] = ()
# The kinds a negation does not clear: "no sign of illness" reassures about a condition, it does not decline one.
CLAIMS_NO_NEGATION = frozenset({"reassurance"})


def claims_pattern(pattern: str) -> str:
    return pattern.replace(" ", r"[\s-]+")


CLAIMS_RE = [
    (what, re.compile(r"(?<!--)\b(?:" + claims_pattern(p) + r")\b", re.IGNORECASE)) for what, p in CLAIMS_TERMS
] + [(what, re.compile(claims_pattern(p))) for what, p in CLAIMS_TERMS_HE]


def claims_hits(text: str, used: set[int] | None = None) -> list[tuple[int, str, str]]:
    """[(offset, word, what)] of each listed word in `text` that no negation and no CLAIMS_ALLOW entry covers;
    the index of each allowlist entry that covered something goes into `used`."""
    for i, (allowed, _) in enumerate(CLAIMS_ALLOW):
        allow = r"[\s-]+".join(re.escape(word) for word in allowed.split())
        text, n = re.subn(allow, lambda m: " " * len(m.group(0)), text, flags=re.IGNORECASE)
        if n and used is not None:
            used.add(i)
    hits = []
    for what, rx in CLAIMS_RE:
        for m in rx.finditer(text):
            if what in CLAIMS_NO_NEGATION or not CLAIMS_NEGATION.search(text[: m.start()]):
                hits.append((m.start(), m.group(0), what))
    # One hit per span: a word inside a longer hit ("overtraining" in "signs of overtraining") is not repeated.
    out: list[tuple[int, str, str]] = []
    for start, word, what in sorted(hits, key=lambda h: (h[0], -len(h[1]))):
        if out and start + len(word) <= out[-1][0] + len(out[-1][1]):
            continue
        out.append((start, word, what))
    return out


def claims_problems(where: str, text: str, line: int = 1, used: set[int] | None = None) -> list[str]:
    """One line per hit: where:line: the word, what it is, and the text around it."""
    out = []
    for offset, word, what in claims_hits(text, used):
        n = line + text.count("\n", 0, offset)
        around = " ".join(text[max(0, offset - 50) : offset + len(word) + 50].split())
        out.append(f"{where}:{n}: {word!r} ({what}): ...{around}...")
    return out


def claims_joined(node: ast.AST) -> list[ast.AST] | None:
    """The string leaves of a chain of + (literals and f-strings only), left to right; None when it is no such
    chain."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = claims_joined(node.left), claims_joined(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return [node]
    return None


def claims_fstring_text(node: ast.JoinedStr) -> str:
    return " ".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str))


def claims_literals(source: str) -> list[tuple[int, str]]:
    """[(line, text)] of every string literal of a Python module, docstrings included; an f-string is one text
    with its fields left out, and so is a chain of literals joined with + (implicit concatenation is one literal
    already)."""
    tree = ast.parse(source)
    parts = set()
    texts = []
    for node in ast.walk(tree):
        leaves = claims_joined(node) if isinstance(node, ast.BinOp) else None
        if leaves and id(node) not in parts:
            text = "".join(claims_fstring_text(v) if isinstance(v, ast.JoinedStr) else v.value for v in leaves)
            texts.append((node.lineno, text))
            for sub in ast.walk(node):
                parts.add(id(sub))
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr) and id(node) not in parts:
            texts.append((node.lineno, claims_fstring_text(node)))
            parts.update(id(v) for v in node.values)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in parts:
            texts.append((node.lineno, node.value))
    return sorted(texts)


def claims_sources(files: list[str]) -> list[str]:
    """The files the claims check reads, of `files` (git's list)."""
    return [
        rel
        for rel in files
        if (rel.startswith(CLAIMS_EXT) and rel.endswith(".py") and not rel.startswith(CLAIMS_SKIP))
        or rel.startswith(CLAIMS_DIRS)
        or CLAIMS_SKILLS.match(rel)
        or rel in CLAIMS_FILES
    ]


def claims_file_problems(rel: str, text: str, used: set[int]) -> list[str]:
    if not rel.endswith(".py"):
        return claims_problems(rel, text, 1, used)
    try:
        literals = claims_literals(text)
    except SyntaxError as e:
        return [f"{rel}: does not parse ({e.msg}, line {e.lineno})"]
    return [p for line, literal in literals for p in claims_problems(rel, literal, line, used)]


def cmd_claims(args) -> int:
    try:
        files = claims_sources(git_files())
    except (OSError, subprocess.CalledProcessError) as e:
        return finish("claims", [f"git ls-files failed: {e}"])
    problems: list[str] = []
    used: set[int] = set()
    for rel in files:
        path = os.path.join(ROOT, rel)
        if os.path.isfile(path) and not os.path.islink(path):
            problems += claims_file_problems(rel, read(path), used)
    for i, (text, _) in enumerate(CLAIMS_ALLOW):
        if i not in used:
            problems.append(f"CLAIMS_ALLOW allows {text!r}, which no text uses any more: remove the entry")
    say(f"claims: {len(files)} files read, {len(CLAIMS_TERMS) + len(CLAIMS_TERMS_HE)} word patterns")
    return finish("claims", problems)


def cmd_pin_drift(args) -> int:
    problems = []
    try:
        docker, tools, workflow = read(DOCKERFILE), read(CI_TOOLS), read(WORKFLOW)
    except OSError as e:
        return finish("pin-drift", [str(e)])
    pairs = (
        (
            "Caddy",
            re.findall(r"^FROM caddy:([^@\s]+)(?:@sha256:[0-9a-f]{64})? AS caddy$", docker, re.M),
            re.findall(r"^caddy\s+(\S+)\s", tools, re.M),
            "scripts/ci-tools.sh",
        ),
        (
            "Python",
            re.findall(r"^FROM python:(\d+\.\d+\.\d+)-slim(?:@sha256:[0-9a-f]{64})?$", docker, re.M),
            re.findall(r"^\s+FULL_PYTHON:\s+\"(\d+\.\d+\.\d+)\"(?:\s+#.*)?$", workflow, re.M),
            ".github/workflows/ci.yml",
        ),
    )
    for what, image, ci, where in pairs:
        if len(set(image)) != 1 or len(set(ci)) != 1:
            problems.append(f"{what}: cannot read one version from the Dockerfile ({image}) and {where} ({ci})")
        elif image[0] != ci[0]:
            problems.append(f"{what}: the Dockerfile uses {image[0]} but {where} pins {ci[0]}; change both together")
        else:
            say(f"pin-drift: {what} {image[0]} in the Dockerfile and {where}")
    if os.path.isfile(COMPOSE_HISTORY):
        try:
            pg = pgvector_pin_problems(read(COMPOSE_HISTORY), workflow, read(CI_SMOKE))
        except OSError as e:
            pg = [str(e)]
        problems += pg
        if not pg:
            say("pin-drift: the pgvector tag in compose.history.yaml, ci.yml and scripts/ci-smoke.sh")
    if os.path.isfile(COMPOSE_CADDY):
        try:
            edge = caddy_pin_problems(docker, read(COMPOSE_CADDY))
        except OSError as e:
            edge = [str(e)]
        problems += edge
        if not edge:
            say("pin-drift: the Caddy image (tag and digest) in the Dockerfile and compose.caddy.yaml")
    deb = debian_pin_problems(docker, DEBIAN_PINS_BASE)
    problems += deb
    if not deb:
        say(
            f"pin-drift: {len(dockerfile_debian_pins(docker))} Debian package(s) pinned on top of the python base "
            "image the pins were made for"
        )
    try:
        pins = constraints()
    except (OSError, ValueError) as e:
        return finish("pin-drift", problems + [str(e)])
    problems += feature_pin_problems(pins)
    problems += build_pin_problems(pins)
    problems += test_pin_problems(pins)
    return finish("pin-drift", problems)


def cmd_licenses(args) -> int:
    import importlib.metadata as md

    problems, checked = [], 0
    for name, expression in sorted({**LICENSES, **TEST_LICENSES}.items()):
        for spdx in sorted(license_ids(expression)):
            if spdx not in ALLOWED_LICENSES and spdx not in LICENSE_EXCEPTIONS:
                problems.append(f"{name}: licence {spdx} is neither allowed nor a reviewed exception")
        try:
            meta = md.distribution(name).metadata
        except md.PackageNotFoundError:
            continue
        checked += 1
        declared = metadata_families(meta)
        reviewed = {license_family(i) for i in license_ids(expression)}
        if declared - reviewed:
            problems.append(
                f"{name}: the installed metadata declares {', '.join(sorted(declared - reviewed))}, "
                f"not in the reviewed {expression!r}; review it and update LICENSES"
            )
    for spdx, reason in sorted(LICENSE_EXCEPTIONS.items()):
        say(f"licenses: reviewed exception {spdx}: {reason}")
    say(
        f"licenses: {len(LICENSES) + len(TEST_LICENSES)} reviewed packages, {checked} installed here and checked against their metadata"
    )
    return finish("licenses", problems)


def read_version() -> tuple[str, str]:
    """(X.Y.Z, "") from ext/version.py's one VERSION literal, or ("", the problem)."""
    try:
        tree = ast.parse(read(VERSION_FILE))
        values = [
            ast.literal_eval(node.value)
            for node in tree.body
            if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["VERSION"]
        ]
    except (OSError, SyntaxError, ValueError) as e:
        return "", f"cannot read VERSION from ext/version.py: {e}"
    if len(values) != 1 or not isinstance(values[0], str) or not re.fullmatch(r"\d+\.\d+\.\d+", values[0]):
        return "", 'ext/version.py must hold exactly one VERSION = "X.Y.Z"'
    return values[0], ""


def pyproject_version(text: str) -> str | None:
    """pyproject.toml's [project].version, read with a regular expression: the stdlib leg runs Python 3.10,
    which has no tomllib (ruff.toml is read the same way). None when the [project] table has no plain
    version = "..." line."""
    m = re.search(r"(?ms)^\[project\][ \t]*$(.*?)(?=^\[|\Z)", text)
    v = re.search(r'(?m)^version\s*=\s*"([^"]*)"\s*(?:#.*)?$', m.group(1)) if m else None
    return v.group(1) if v else None


def pyproject_problems(version: str) -> list[str]:
    """Why pyproject.toml's [project].version is not ext/version.py's VERSION (none when it is)."""
    try:
        found = pyproject_version(read(PYPROJECT))
    except OSError as e:
        return [f"cannot read pyproject.toml: {e.strerror or e}"]
    if found is None:
        return ['pyproject.toml has no version = "X.Y.Z" in its [project] table']
    if found != version:
        return [
            f"pyproject.toml's [project].version is {found}, ext/version.py's VERSION is {version}: bump both "
            "together (docs/maintenance.md, Release)"
        ]
    return []


def server_json_problems(version: str) -> list[str]:
    """Why server.json (the MCP Registry entry) does not describe release VERSION: its version, the tag of
    its one OCI package (IMAGE:X.Y.Z) and the release of its one mcpb package's URL must all be VERSION, and
    that package's fileSha256 must be 64 hex digits (none when they are). Whether the hash is the bundle's is
    release-check R14's (scripts/build-mcpb.py builds the same bytes from a commit)."""
    try:
        with open(SERVER_JSON, encoding="utf-8") as f:
            entry = json.load(f)
    except (OSError, ValueError) as e:
        return [f"cannot read server.json: {getattr(e, 'strerror', None) or e}"]
    problems = []
    if entry.get("version") != version:
        problems.append(
            f"server.json's version is {entry.get('version')}, ext/version.py's VERSION is {version}: "
            "bump both together (docs/maintenance.md, Release)"
        )
    images = [p.get("identifier") for p in entry.get("packages") or [] if p.get("registryType") == "oci"]
    if images != [f"{IMAGE}:{version}"]:
        problems.append(
            f"server.json must name one OCI package, {IMAGE}:{version}; it names "
            f"{', '.join(map(str, images)) or 'none'}"
        )
    bundles = [p for p in entry.get("packages") or [] if p.get("registryType") == "mcpb"]
    if [p.get("identifier") for p in bundles] != [MCPB_URL.format(version=version)]:
        problems.append(
            f"server.json must name one mcpb package, {MCPB_URL.format(version=version)}; it names "
            f"{', '.join(str(p.get('identifier')) for p in bundles) or 'none'}"
        )
    elif not re.fullmatch(r"[0-9a-f]{64}", str(bundles[0].get("fileSha256"))):
        problems.append(
            "server.json's mcpb package needs fileSha256, 64 lowercase hex digits: "
            "run scripts/build-mcpb.py --write-server-json"
        )
    return problems


def compose_image_pins(compose: str, compose_history: str) -> tuple[str, list[str]]:
    """(the version both files pin, problems). compose.yaml's app runs ${COACH_IMAGE:-IMAGE:X.Y.Z} and
    compose.history.yaml's app, worker and scheduler ${COACH_HISTORY_IMAGE:-HISTORY_IMAGE:X.Y.Z}: one exact
    version in both, never "latest" or a bare name, and no other reference to the registry."""
    problems, versions = [], []
    for rel, text, var, image in (
        ("compose.yaml", compose, "COACH_IMAGE", IMAGE),
        ("compose.history.yaml", compose_history, "COACH_HISTORY_IMAGE", HISTORY_IMAGE),
    ):
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        refs = re.findall(r"ghcr\.io/[^\s\"'}]+", code)
        pinned = re.findall(r"\$\{" + var + r":-" + re.escape(image) + r":(\d+\.\d+\.\d+)\}", code)
        if len(pinned) != 1 or len(refs) != 1:
            problems.append(
                f"{rel} must name the published image once, as ${{{var}:-{image}:X.Y.Z}} (an exact "
                f"version, never latest); it has {', '.join(refs) or 'no ghcr.io image'}"
            )
        else:
            versions.append(pinned[0])
    if len(versions) == 2 and versions[0] != versions[1]:
        problems.append(
            f"compose.yaml pins the image at {versions[0]} but compose.history.yaml at {versions[1]}; "
            "change them together"
        )
    return (versions[0] if versions and not problems else ""), problems


def local_install_pins(texts: dict[str, str]) -> tuple[str, list[str]]:
    """(the release the docs' uvx lines install, problems). Each `coach-mcp-for-garmin@vX.Y.Z` and each bundle link
    `coach-mcp-for-garmin/releases/download/vX.Y.Z/` of the given {name: text} (docs/local-install.md and the
    README) must name one and the same version."""
    pin = r"coach-mcp-for-garmin(?:@v|/releases/download/v)(\d+\.\d+\.\d+)\b"
    found = {(name, v) for name, text in texts.items() for v in re.findall(pin, text)}
    versions = sorted({v for _, v in found})
    if len(versions) > 1:
        where = ", ".join(f"{name} v{v}" for name, v in sorted(found))
        return "", [
            f"the uvx lines and bundle links name more than one release ({where}); give them all the same vX.Y.Z"
        ]
    return (versions[0] if versions else ""), []


def repo_local_install_pins() -> tuple[str, list[str]]:
    texts = {}
    for rel in ("README.md", os.path.join("docs", "local-install.md"), os.path.join("docs", "connect-claude.md")):
        try:
            texts[rel] = read(os.path.join(ROOT, rel))
        except OSError:
            continue
    return local_install_pins(texts)


def repo_image_pins() -> tuple[str, list[str]]:
    try:
        return compose_image_pins(read(COMPOSE), read(COMPOSE_HISTORY))
    except OSError as e:
        return "", [f"cannot read the compose files: {e}"]


def cmd_version(args) -> int:
    """ext/version.py holds one VERSION literal X.Y.Z, and pyproject.toml's [project].version and server.json's
    version and image tag are the same; on a tag push the tag is vX.Y.Z, and so is the version of the published
    images the compose files name."""
    version, problem = read_version()
    if problem:
        return finish("version", [problem])
    if args.print:
        print(version)
        return 0
    say(f"version: ext/version.py says {version}")
    pinned, problems = repo_image_pins()
    uvx, uvx_problems = repo_local_install_pins()
    problems = pyproject_problems(version) + server_json_problems(version) + problems + uvx_problems
    if pinned:
        say(f"version: compose.yaml and compose.history.yaml run the published images at {pinned}")
    if os.environ.get("GITHUB_REF_TYPE") == "tag":
        tag = os.environ.get("GITHUB_REF_NAME", "")
        if tag != f"v{version}":
            return finish(
                "version", [f"the tag {tag} is not v{version}; move the tag or fix ext/version.py"] + problems
            )
        if pinned and pinned != version:
            problems.append(
                f"the compose files pin the images at {pinned}, not {version}; a release names its own images"
            )
        if uvx and uvx != version:
            problems.append(f"the docs' uvx lines install v{uvx}, not v{version}; a release names its own tag")
    return finish("version", problems)


def image_tags(version: str, existing: list[str]) -> list[str]:
    """The image tags release VERSION gets, given the repository's tags: X.Y.Z; X.Y unless a newer X.Y.* release
    exists; latest unless a newer release exists at all. Only vX.Y.Z tags count: a pre-release is no release,
    and neither is a tag with a leading zero (v01.02.03). A tag counts whether or not its images were ever
    published: a higher vX.Y.Z tag withholds latest (and its line's X.Y) from this release even if that tag's
    own run failed or was never approved (docs/maintenance.md, "Releasing the images")."""
    mine = tuple(int(x) for x in version.split("."))
    released = {tuple(int(x) for x in m.groups()) for m in map(STABLE_TAG.fullmatch, existing) if m} | {mine}
    tags = [version]
    if mine == max(r for r in released if r[:2] == mine[:2]):
        tags.append(f"{mine[0]}.{mine[1]}")
    if mine == max(released):
        tags.append("latest")
    return tags


def release_problems(tag: str, version: str, pinned: str, pin_problems: list[str], changelog: str) -> list[str]:
    """Why the tag TAG must not publish images: it is not vX.Y.Z, it is not ext/version.py's version, the
    compose files name another version, or CHANGELOG.md has no dated heading for it."""
    if not STABLE_TAG.fullmatch(tag):
        return [
            f"the tag {tag!r} is not vX.Y.Z; only a release tag publishes images (a pre-release tag such as "
            "v1.2.3-rc.1 publishes nothing, and neither does a number with a leading zero)"
        ]
    problems = list(pin_problems)
    if tag != f"v{version}":
        problems.append(f"the tag {tag} is not v{version}; move the tag or fix ext/version.py")
    if pinned and pinned != version:
        problems.append(f"the compose files pin the images at {pinned}, not {version}")
    if not re.search(r"(?m)^## \[" + re.escape(version) + r"\] - \d{4}-\d\d-\d\d$", changelog):
        problems.append(f'CHANGELOG.md has no heading "## [{version}] - YYYY-MM-DD"')
    return problems


def cmd_image_tags(args) -> int:
    version, problem = read_version()
    if problem:
        return finish("image-tags", [problem])
    tags = [version]
    if args.tag is not None:
        pinned, pin_problems = repo_image_pins()
        try:
            changelog = read(CHANGELOG)
        except OSError:
            changelog = ""
        problems = release_problems(args.tag, version, pinned, pin_problems, changelog)
        if problems:
            return finish("image-tags", problems)
        r = subprocess.run(["git", "tag", "--list", "v*"], cwd=ROOT, capture_output=True, text=True, check=False)
        if r.returncode != 0:
            return finish("image-tags", ["git tag --list failed: " + " ".join(r.stderr.split())[:200]])
        tags = image_tags(version, r.stdout.split())
    lines = f"version={version}\ntags={','.join(tags)}\n"
    if args.output:
        with open(args.output, "a", encoding="utf-8") as f:
            f.write(lines)
    for line in lines.splitlines():
        say(f"image-tags: {line}")
    return finish("image-tags", [])


RUFF_TOML = os.path.join(ROOT, "ruff.toml")
RATCHET = os.path.join(ROOT, "ruff-ratchet.json")
# The two size rules, and the setting of ruff.toml that holds each one's limit for every other file.
SIZE_RULES = {"C901": "max-complexity", "PLR0915": "max-statements"}
# The repository's ceiling: no function of a listed file may pass it (every other file keeps ruff.toml's
# lower limits). The largest values in the repository, measured 5 Dec 2026 with ruff 0.17.6: C901 67
# (ext/plan_engine/checks.py's _invariant_problems) and PLR0915 215 (ext/plan_multi.py's _build_combined; 73 / 233
# when the limits came in, 1 Dec 2026). Lower a value when the largest function shrinks (the check says
# so), never raise it. It was ruff-ceiling.toml, a second ruff run, until 1.2.4.
SIZE_CEILING = {"C901": 67, "PLR0915": 215}
# (file, rule) pairs the ceiling leaves out: check_plan, a test's one long list of plan checks (C901 81). It
# is a test, so it is not what the ceiling protects; its statements stay capped.
CEILING_EXEMPT = frozenset({("ext/tests/test_deep_engine_matrix.py", "C901")})


def size_exempt(ruff_toml: str) -> dict[str, list[str]]:
    """{file: the size rules ruff.toml's per-file-ignores lift for it}, for the entries that name one file."""
    body = ruff_toml.split("[lint.per-file-ignores]", 1)
    found = {}
    for line in (body[1] if len(body) == 2 else "").splitlines():
        if line.startswith("["):
            break
        m = re.match(r'^"([^"*?\[]+)"\s*=\s*\[([^\]]*)\]', line)
        rules = [r for r in re.findall(r'"(\w+)"', m.group(2)) if r in SIZE_RULES] if m else []
        if rules:
            found[m.group(1)] = sorted(rules)
    return found


def size_limits(ruff_toml: str) -> dict[str, int]:
    """{rule: ruff.toml's limit for the files not on the list}."""
    return {
        rule: int(m.group(1))
        for rule, key in SIZE_RULES.items()
        if (m := re.search(r"(?m)^" + re.escape(key) + r"\s*=\s*(\d+)\s*$", ruff_toml))
    }


def size_measured(ruff_json: str, root: str) -> dict[str, dict[str, int]]:
    """{file: {rule: the largest value of any function}} from ruff's JSON output of a run with both limits
    at 0 (every function is then reported: "... (N > 0)")."""
    worst: dict[str, dict[str, int]] = {}
    for entry in json.loads(ruff_json):
        m = re.search(r"\((\d+) > 0\)", entry.get("message") or "")
        if entry.get("code") in SIZE_RULES and m:
            rel = os.path.relpath(entry["filename"], root).replace(os.sep, "/")
            rules = worst.setdefault(rel, {})
            rules[entry["code"]] = max(rules.get(entry["code"], 0), int(m.group(1)))
    return worst


def ratchet_problems(
    exempt: dict,
    recorded: dict,
    measured: dict,
    limits: dict,
    ceiling: dict | None = None,
    ceiling_exempt: frozenset = CEILING_EXEMPT,
) -> tuple[list[str], list[str]]:
    """(problems, notes) of the size ratchet: EXEMPT from ruff.toml, RECORDED from ruff-ratchet.json,
    MEASURED now, CEILING the repository's (SIZE_CEILING; CEILING_EXEMPT leaves (file, rule) pairs out).
    A problem: the two lists differ, a file's largest value is above the recorded one, or a recorded or
    measured value is over the ceiling. A note: a value went down (record it), a file now fits ruff.toml's
    limit (take it off the list), or the largest value is below the ceiling (lower the ceiling)."""
    problems, notes = [], []
    how = "python -B scripts/ci-checks.py complexity --update"
    ceiling = SIZE_CEILING if ceiling is None else ceiling
    largest: dict[str, int] = {}
    for rel in sorted(set(exempt) | set(recorded)):
        want, have = exempt.get(rel, []), recorded.get(rel)
        if not isinstance(have, dict) or sorted(have) != want:
            problems.append(
                f"{rel}: ruff.toml lifts {', '.join(want) or 'no size rule'} for it, but ruff-ratchet.json "
                f"records {', '.join(sorted(have)) if isinstance(have, dict) and have else 'nothing'}; "
                f"make them agree ({how})"
            )
            continue
        for rule in want:
            now, was = measured.get(rel, {}).get(rule), have[rule]
            if (rel, rule) not in ceiling_exempt and rule in ceiling:
                over = [v for v in (was, now) if isinstance(v, int) and not isinstance(v, bool) and v > ceiling[rule]]
                if over:
                    problems.append(
                        f"{rel}: {rule} {max(over)} is over the repository's ceiling ({ceiling[rule]}, "
                        "SIZE_CEILING in scripts/ci-checks.py). Split the function; never raise the "
                        "ceiling"
                    )
                if isinstance(now, int):
                    largest[rule] = max(largest.get(rule, 0), now)
            if now is None:
                problems.append(
                    f"{rel}: ruff measured no {rule} value (is the file gone? take it off ruff.toml's "
                    "list and the table)"
                )
            elif not isinstance(was, int) or isinstance(was, bool) or now > was:
                problems.append(
                    f"{rel}: {rule} {now}, recorded {was}: its largest function grew. Split it; a listed "
                    "file may shrink, never grow"
                )
            elif now <= limits.get(rule, -1):
                notes.append(
                    f"{rel}: {rule} {now} fits ruff.toml's limit ({limits[rule]}): take the rule off its "
                    f"line in ruff.toml, then {how}"
                )
            elif now < was:
                notes.append(f"{rel}: {rule} {now}, recorded {was}: lower the record ({how})")
    for rule, top in sorted(largest.items()):
        if top < ceiling[rule]:
            notes.append(
                f"the largest {rule} is {top}, under the ceiling ({ceiling[rule]}): lower SIZE_CEILING's "
                f"{rule} to {top} in scripts/ci-checks.py"
            )
    return problems, notes


def cmd_complexity(args) -> int:
    try:
        ruff_toml = read(RUFF_TOML)
    except OSError as e:
        return finish("complexity", [f"cannot read ruff.toml: {e}"])
    exempt, limits = size_exempt(ruff_toml), size_limits(ruff_toml)
    if not exempt or sorted(limits) != sorted(SIZE_RULES):
        return finish("complexity", ["cannot read the size limits or the list of files over them from ruff.toml"])
    ruff = args.ruff or os.environ.get("RUFF") or shutil.which("ruff")
    if not ruff:
        return finish("complexity", ["no ruff: install it (.github/ci-requirements.txt), or pass --ruff PATH"])
    present = [rel for rel in sorted(exempt) if os.path.isfile(os.path.join(ROOT, rel))]
    # --isolated: no ruff.toml, so no per-file ignore hides a function; both limits at 0 report every one.
    try:
        r = subprocess.run(
            [
                ruff,
                "check",
                "--no-cache",
                "--isolated",
                "--output-format",
                "json",
                "--exit-zero",
                "--select",
                ",".join(SIZE_RULES),
                "--config",
                "lint.mccabe.max-complexity = 0",
                "--config",
                "lint.pylint.max-statements = 0",
                *present,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as e:
        return finish("complexity", [f"cannot run {ruff}: {e.strerror or e}"])
    try:
        measured = size_measured(r.stdout, ROOT) if r.returncode == 0 else None
    except (ValueError, KeyError, TypeError, AttributeError):
        measured = None
    if measured is None:
        return finish("complexity", ["ruff did not answer as expected: " + " ".join(r.stderr.split())[:300]])
    if args.update:
        table = {
            rel: {rule: measured[rel][rule] for rule in rules}
            for rel, rules in sorted(exempt.items())
            if all(rule in measured.get(rel, {}) for rule in rules)
        }
        with open(RATCHET, "w", encoding="utf-8") as f:
            json.dump(table, f, indent=1)
            f.write("\n")
        say(f"complexity: wrote {len(table)} files to ruff-ratchet.json; read the diff (a number goes down, never up)")
    try:
        recorded = json.loads(read(RATCHET))
    except (OSError, ValueError) as e:
        return finish("complexity", [f"cannot read ruff-ratchet.json: {e}"])
    if not isinstance(recorded, dict):
        return finish("complexity", ["ruff-ratchet.json must be an object: {file: {rule: value}}"])
    problems, notes = ratchet_problems(exempt, recorded, measured, limits)
    for note in notes:
        say(f"complexity: note: {note}")
    say(f"complexity: {len(exempt)} files over ruff.toml's size limits, each checked against its recorded values")
    return finish("complexity", problems)


MYPY_INI = os.path.join(ROOT, "mypy.ini")
# The trees the loose pass covers: every Python file there that is not a test (test_*.py, or under a tests/
# folder) and not in mypy.ini's strict `files` list. scripts/ is not covered yet.
MYPY_LOOSE_TREES = ("ext/", "evals/", "lab/")
# The loose pass: the bodies of unannotated functions are checked too (check_untyped_defs), nothing has to
# be annotated. Like mypy.ini it finds the ext modules by name (evals and lab import them so) and follows
# every other import silently; its python_version is mypy.ini's (mypy_loose_config), so the two never differ.
# no_site_packages: the installed packages (upstream, mcp, the eval and lab packages) are never read, so the
# result is the same in CI's lint venv and in a full one; they are Any. No warn_unused_ignores: an ignore a
# strict check needs (no-any-return), or one for a missing import (lab's training packages), is unused here.
# cache_dir: nothing is written into the repository.
MYPY_LOOSE_CONFIG = """[mypy]
python_version = {python_version}
mypy_path = ext
check_untyped_defs = True
ignore_missing_imports = True
follow_imports = silent
no_site_packages = True
warn_redundant_casts = True
cache_dir = /dev/null
"""


def mypy_strict_files(mypy_ini: str) -> list[str]:
    """The `files` of mypy.ini's [mypy] section: the modules the strict check covers."""
    parser = configparser.ConfigParser()
    parser.read_string(mypy_ini)
    files = parser.get("mypy", "files", fallback="")
    return [f.strip() for f in files.replace("\n", ",").split(",") if f.strip()]


def mypy_loose_config(mypy_ini: str) -> str:
    """MYPY_LOOSE_CONFIG with mypy.ini's python_version; ValueError when mypy.ini sets none."""
    parser = configparser.ConfigParser()
    parser.read_string(mypy_ini)
    version = parser.get("mypy", "python_version", fallback="").strip()
    if not re.fullmatch(r"3\.\d+", version):
        raise ValueError(f"mypy.ini's python_version is {version or 'not set'}, not 3.N")
    return MYPY_LOOSE_CONFIG.format(python_version=version)


def mypy_loose_files(tracked: list[str], strict: list[str]) -> list[str]:
    """The files the loose pass checks: the Python files of MYPY_LOOSE_TREES that are no test and not in the
    strict list. So every module there is checked by one of the two, never by neither or both."""
    skip = set(strict)
    out = []
    for rel in tracked:
        parts = rel.split("/")
        if not rel.endswith(".py") or not rel.startswith(MYPY_LOOSE_TREES) or rel in skip:
            continue
        if parts[-1].startswith("test_") or "tests" in parts[:-1]:
            continue
        out.append(rel)
    return sorted(out)


def cmd_mypy_loose(args) -> int:
    try:
        ini = read(MYPY_INI)
        strict = mypy_strict_files(ini)
        config_text = mypy_loose_config(ini)
    except (OSError, configparser.Error, ValueError) as e:
        return finish("mypy-loose", [f"cannot read mypy.ini's files list and python_version: {e}"])
    if not strict:
        return finish("mypy-loose", ["mypy.ini lists no files: the strict list is the loose pass's complement"])
    missing = [rel for rel in strict if not os.path.isfile(os.path.join(ROOT, rel))]
    if missing:
        return finish("mypy-loose", [f"mypy.ini lists {rel}, which does not exist" for rel in missing])
    files = [rel for rel in mypy_loose_files(git_files(), strict) if os.path.isfile(os.path.join(ROOT, rel))]
    mypy = args.mypy or os.environ.get("MYPY") or shutil.which("mypy")
    if not mypy:
        return finish("mypy-loose", ["no mypy: install it (.github/ci-requirements.txt), or pass --mypy PATH"])
    with tempfile.TemporaryDirectory(prefix="mypy-loose-") as tmp:
        config = os.path.join(tmp, "mypy-loose.ini")
        with open(config, "w", encoding="utf-8") as f:
            f.write(config_text)
        try:
            r = subprocess.run(
                [mypy, "--config-file", config, *files], cwd=ROOT, capture_output=True, text=True, check=False
            )
        except OSError as e:
            return finish("mypy-loose", [f"cannot run {mypy}: {e.strerror or e}"])
    errors = [line for line in r.stdout.splitlines() if ": error:" in line]
    for line in r.stdout.splitlines():
        if ": error:" in line or ": note:" in line:
            print(line, flush=True)
    say(
        f"mypy-loose: {len(files)} files of {', '.join(t.rstrip('/') for t in MYPY_LOOSE_TREES)} outside "
        f"mypy.ini's strict list, checked with check_untyped_defs"
    )
    problems = [f"{len(errors)} mypy error(s), listed above"] if errors else []
    if r.returncode not in (0, 1) or (r.returncode == 1 and not errors):
        problems.append("mypy did not answer as expected: " + " ".join((r.stderr or r.stdout).split())[:300])
    if problems and not args.report:
        return finish("mypy-loose", problems)
    for p in problems:
        say(f"mypy-loose: report only: {p}")
    return finish("mypy-loose", [])


def caddy_images(dockerfile: str, compose_caddy: str) -> tuple[list[str], list[str]]:
    """The caddy image references (tag@digest) of the Dockerfile's `FROM ... AS caddy` and of compose.caddy.yaml
    (edge-config and edge: one per service)."""
    return (
        re.findall(r"^FROM (caddy:\S+@sha256:[0-9a-f]{64}) AS caddy$", dockerfile, re.M),
        re.findall(r"^\s+image:\s+(caddy:\S+)\s*$", compose_caddy, re.M),
    )


def caddy_pin_problems(dockerfile: str, compose_caddy: str) -> list[str]:
    """compose.caddy.yaml's edge runs the very Caddy image the Dockerfile copies Caddy from: same tag, same digest."""
    image, edge = caddy_images(dockerfile, compose_caddy)
    if len(image) != 1:
        return [f"cannot read one 'FROM caddy:<tag>@sha256:<digest> AS caddy' line from the Dockerfile ({image})"]
    if len(edge) != 2:
        return [f"cannot read the two caddy images (edge-config, edge) from compose.caddy.yaml ({edge})"]
    for found in sorted(set(edge)):
        if found != image[0]:
            return [
                f"compose.caddy.yaml's edge runs {found} but the Dockerfile pins {image[0]}; "
                "change them together (same tag and digest)"
            ]
    return []


def dockerfile_debian_pins(dockerfile: str) -> dict[str, str]:
    """{name: version} for each `name=version` word of an `apt-get install` in the Dockerfile's RUN lines: the
    Debian packages it installs again on top of the python base image, at a fixed version."""
    pins = {}
    for line in re.sub(r"\\\n", " ", dockerfile).splitlines():
        if not line.startswith("RUN "):
            continue
        for command in line[4:].split("&&"):
            words = command.split()
            if words[:1] != ["apt-get"] or "install" not in words:
                continue
            for word in words[words.index("install") + 1 :]:
                name, eq, version = word.partition("=")
                if eq and not name.startswith("-"):
                    pins[name] = version
    return pins


def debian_pin_problems(dockerfile: str, pinned_base: str) -> list[str]:
    """The Dockerfile's Debian pins were made for the python base image it builds on (DEBIAN_PINS_BASE, its
    digest; "" with no pins). A moved digest fails, as the reminder to check whether the new base has the fix
    itself: then the pins go."""
    pins = dockerfile_debian_pins(dockerfile)
    bases = re.findall(r"^FROM python:\S+@(sha256:[0-9a-f]{64})$", dockerfile, re.M)
    if len(bases) != 1:
        return [f"cannot read one 'FROM python:<tag>@sha256:<digest>' line from the Dockerfile ({bases})"]
    if not pins:
        if pinned_base:
            return [
                'the Dockerfile pins no Debian package any more: set DEBIAN_PINS_BASE in scripts/ci-checks.py to ""'
            ]
        return []
    if bases[0] != pinned_base:
        listed = ", ".join(f"{name}={version}" for name, version in sorted(pins.items()))
        return [
            f"the python base image is now {bases[0]}, but the Dockerfile's Debian pins ({listed}) were made "
            f"for {pinned_base or 'no base'}: if the new image has these versions or later, remove the "
            "Dockerfile's apt-get RUN and empty DEBIAN_PINS_BASE; if not, set DEBIAN_PINS_BASE to the new "
            'digest (docs/maintenance.md, "Image scan findings")'
        ]
    return []


def compose_resolve(
    docker: str, files: dict[str, str], env_text: str, tunnel_env: bool, whole: bool = False
) -> tuple[dict | None, str]:
    """`docker compose config` in a temporary project folder holding copies of FILES ({name: path}) and a
    stub .env, as a user runs it: no -f, so COMPOSE_FILE in .env picks the files. No daemon is used.
    Returns the services, or with WHOLE the whole resolved file (services, networks, volumes)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "COACH_"))}
    env["DOCKER_HOST"] = "unix:///nonexistent/docker.sock"  # proves that no daemon is used
    with tempfile.TemporaryDirectory(prefix="ci-compose-") as tmp:
        for name, path in files.items():
            shutil.copyfile(path, os.path.join(tmp, name))
        with open(os.path.join(tmp, ".env"), "w", encoding="utf-8") as f:
            f.write(env_text)
        if tunnel_env:
            with open(os.path.join(tmp, "tunnel.env"), "w", encoding="utf-8") as f:
                f.write("TUNNEL_TOKEN=ci-placeholder\n")
        r = subprocess.run(
            [docker, "compose", "config", "--format", "json"],
            cwd=tmp,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
    if r.returncode != 0:
        return None, f"docker compose config failed (exit status {r.returncode}): " + " ".join(r.stderr.split())[:300]
    try:
        services = json.loads(r.stdout)["services"]
    except (ValueError, KeyError, TypeError):
        return None, "docker compose config printed no services"
    if not isinstance(services, dict):
        return None, "docker compose config printed no services"
    if whole:
        return json.loads(r.stdout), ""
    return services, ""


def caps_problems(svc: dict, name: str, label: str) -> list[str]:
    """NAME drops every capability and adds back exactly COMPOSE_CAPS[NAME]."""
    want = COMPOSE_CAPS[name]
    if svc.get("cap_drop") == ["ALL"] and set(svc.get("cap_add") or []) == want:
        return []
    return [
        f"{label}: {name}: must drop every capability but {', '.join(sorted(want)) or 'none'} "
        f"(cap_drop {svc.get('cap_drop')!r}, cap_add {svc.get('cap_add')!r})"
    ]


def compose_problems(services: dict, mode: str, edge_image: str | None = None) -> list[str]:
    """The rules of the resolved services. mode "tunnel": compose.yaml alone, app and the Cloudflare tunnel,
    no published port. mode "domain": compose.yaml with compose.caddy.yaml (COMPOSE_FILE in .env), app and
    the Caddy edge; only the edge publishes ports, exactly 80 and 443 (443/udp allowed)."""
    label = f"{mode} mode"
    want = {"app", "tunnel"} if mode == "tunnel" else {"app", "edge", "edge-config"}
    if set(services) != want:
        return [f"{label}: the services are {', '.join(sorted(services)) or 'none'}, not {', '.join(sorted(want))}"]
    problems = []
    for name, svc in sorted(services.items()):
        if name == "edge-config":
            if svc.get("network_mode") != "none":
                problems.append(f"{label}: edge-config: network_mode is {svc.get('network_mode')!r}, not 'none'")
        elif svc.get("network_mode"):
            problems.append(f"{label}: {name}: sets network_mode {svc['network_mode']!r}")
        if name != "edge" and svc.get("ports"):
            way_in = "the tunnel" if mode == "tunnel" else "the edge"
            problems.append(f"{label}: {name}: publishes a port; {way_in} must be the only way in")
    app = services["app"]
    app_env = app.get("environment") or {}
    for key, value in COMPOSE_FIXED.items():
        if app_env.get(key) != value:
            problems.append(
                f"{label}: app: {key} resolves to {app_env.get(key)!r} when .env sets it to "
                f"{COMPOSE_STUB_ENV[key]!r}; compose.yaml must fix it to {value!r}"
            )
    if "TUNNEL_TOKEN" in app_env:
        problems.append(f"{label}: app: gets TUNNEL_TOKEN; tunnel.env must reach the tunnel only")
    if not any(v.get("type") == "volume" and v.get("target") == "/data" for v in app.get("volumes") or []):
        problems.append(f"{label}: app: no named volume mounted at /data")
    problems += caps_problems(app, "app", label)
    if mode == "tunnel":
        problems += caps_problems(services["tunnel"], "tunnel", label)
        if not services["tunnel"].get("read_only"):
            problems.append(f"{label}: tunnel: its file system is not read-only")
        tunnel_env = services["tunnel"].get("environment") or {}
        if "TUNNEL_TOKEN" not in tunnel_env:
            problems.append(f"{label}: tunnel: gets no TUNNEL_TOKEN from tunnel.env")
        leaked = sorted(set(COMPOSE_STUB_ENV) & set(tunnel_env))
        if leaked:
            problems.append(f"{label}: tunnel: gets {', '.join(leaked)} from .env; .env must reach the app only")
        return problems
    edge = services["edge"]
    ports = set()
    for p in edge.get("ports") or []:
        ports.add((p.get("target"), str(p.get("published")), p.get("protocol") or "tcp", p.get("host_ip") or ""))
    allowed = {(80, "80", "tcp", ""), (443, "443", "tcp", "")}
    if not allowed <= ports or ports - allowed - {(443, "443", "udp", "")}:
        shown = ", ".join(f"{h + ':' if h else ''}{pub}:{t}/{proto}" for t, pub, proto, h in sorted(ports, key=str))
        problems.append(
            f"{label}: edge: publishes {shown or 'nothing'}; it must publish exactly 80:80 and 443:443 "
            "(443/udp optional) on every address"
        )
    edge_env = edge.get("environment") or {}
    extra = sorted(set(edge_env) - {"DOMAIN", "ACME_EMAIL"})
    if extra:
        problems.append(
            f"{label}: edge: gets {', '.join(extra)}; only DOMAIN and ACME_EMAIL may reach it "
            "(never env_file: .env, which holds the app's secrets)"
        )
    if edge_env.get("DOMAIN") != COMPOSE_DOMAIN_ENV["DOMAIN"]:
        problems.append(
            f"{label}: edge: DOMAIN resolves to {edge_env.get('DOMAIN')!r}, not .env's {COMPOSE_DOMAIN_ENV['DOMAIN']!r}"
        )
    if edge_image is not None and edge.get("image") != edge_image:
        problems.append(f"{label}: edge: image {edge.get('image')!r} is not the Dockerfile's {edge_image!r}")
    if edge.get("restart") != "unless-stopped":
        problems.append(f"{label}: edge: restart is {edge.get('restart')!r}, not 'unless-stopped'")
    if "no-new-privileges:true" not in (edge.get("security_opt") or []):
        problems.append(f"{label}: edge: no security_opt no-new-privileges:true")
    if edge.get("cap_drop") != ["ALL"] or set(edge.get("cap_add") or []) - {"NET_BIND_SERVICE"}:
        problems.append(
            f"{label}: edge: capabilities: it must drop ALL and add back NET_BIND_SERVICE only "
            f"(cap_drop {edge.get('cap_drop')!r}, cap_add {edge.get('cap_add')!r})"
        )
    logging = edge.get("logging") or {}
    if logging.get("driver") != "json-file" or not (logging.get("options") or {}).get("max-size"):
        problems.append(f"{label}: edge: logs are not rotated (logging: json-file with max-size, like app)")
    volumes = edge.get("volumes") or []
    if any(v.get("source") == "coach-data" for v in volumes):
        problems.append(f"{label}: edge: mounts the app's coach-data volume")
    elif not any(v.get("type") == "volume" and v.get("target") == "/data" for v in volumes):
        problems.append(f"{label}: edge: no named volume of its own at /data for the certificates")
    return problems + edge_config_problems(services, label, edge_image)


def edge_config_problems(services: dict, label: str, edge_image: str | None) -> list[str]:
    """Security review R-1: the edge (root without CAP_DAC_OVERRIDE) reads config/edge.Caddyfile from the
    edge-config volume, where the one-shot edge-config service copied it with mode 0444, so a restrictive
    umask on the host (0640, 0600) cannot stop it. edge-config: the edge's image, no network, read-only,
    no-new-privileges, every capability dropped but DAC_OVERRIDE, no environment, no restart, rotated logs,
    and only the Caddyfile (read-only) and the edge-config volume mounted."""
    problems = []
    edge, copier = services["edge"], services["edge-config"]
    mounts = {v.get("target"): v for v in edge.get("volumes") or []}
    conf = mounts.get("/etc/caddy-edge") or {}
    if conf.get("type") != "volume" or conf.get("source") != "edge-config" or not conf.get("read_only"):
        problems.append(f"{label}: edge: the edge-config volume is not mounted read-only at /etc/caddy-edge")
    if any(v.get("type") == "bind" for v in edge.get("volumes") or []):
        problems.append(
            f"{label}: edge: bind-mounts a host file; a restrictive umask would make it unreadable "
            "(the config comes from edge-config)"
        )
    if "/etc/caddy-edge/Caddyfile" not in (edge.get("command") or []):
        problems.append(f"{label}: edge: the command does not read /etc/caddy-edge/Caddyfile")
    dep = (edge.get("depends_on") or {}).get("edge-config") or {}
    if dep.get("condition") != "service_completed_successfully":
        problems.append(f"{label}: edge: does not wait for edge-config to complete successfully")
    if edge_image is not None and copier.get("image") != edge_image:
        problems.append(f"{label}: edge-config: image {copier.get('image')!r} is not the Dockerfile's {edge_image!r}")
    if copier.get("restart") not in (None, "no"):
        problems.append(f"{label}: edge-config: restart is {copier.get('restart')!r}; it runs once per up")
    if not copier.get("read_only"):
        problems.append(f"{label}: edge-config: the file system is not read-only")
    if "no-new-privileges:true" not in (copier.get("security_opt") or []):
        problems.append(f"{label}: edge-config: no security_opt no-new-privileges:true")
    if copier.get("cap_drop") != ["ALL"] or set(copier.get("cap_add") or []) != {"DAC_OVERRIDE"}:
        problems.append(
            f"{label}: edge-config: capabilities: it must drop ALL and add back DAC_OVERRIDE only "
            f"(cap_drop {copier.get('cap_drop')!r}, cap_add {copier.get('cap_add')!r})"
        )
    if copier.get("environment"):
        problems.append(f"{label}: edge-config: gets {', '.join(sorted(copier['environment']))}; it needs none")
    if not _rotated(copier):
        problems.append(f"{label}: edge-config: logs are not rotated (logging: json-file with max-size, like app)")
    got = sorted((v.get("type"), v.get("target"), bool(v.get("read_only"))) for v in copier.get("volumes") or [])
    want = [("bind", "/source/Caddyfile", True), ("volume", "/edge-config", False)]
    sources = {v.get("target"): v.get("source") or "" for v in copier.get("volumes") or []}
    if (
        got != want
        or not sources.get("/source/Caddyfile", "").endswith("edge.Caddyfile")
        or sources.get("/edge-config") != "edge-config"
    ):
        problems.append(
            f"{label}: edge-config: mounts {got}; it must mount only config/edge.Caddyfile read-only "
            "at /source/Caddyfile and the edge-config volume at /edge-config"
        )
    return problems


def _rotated(svc: dict) -> bool:
    logging = svc.get("logging") or {}
    return logging.get("driver") == "json-file" and bool((logging.get("options") or {}).get("max-size"))


def history_problems(config: dict, mode: str) -> list[str]:
    """The rules of compose.history.yaml on top of a mode (tunnel or domain): db, worker and scheduler publish
    nothing and restart unless stopped, with no-new-privileges and rotated logs (source_problems has where app,
    worker and scheduler come from); db runs a digest-pinned pgvector image on internal networks only, which neither the
    tunnel nor the edge joins, with a named volume of its own; worker and scheduler get none of the app's own
    settings (the owner secret, the bearer token, the plan switches), the scheduler no Garmin setting and no
    way out; the app keeps the bare Postgres password from Caddy."""
    label = f"{mode} mode with history"
    way_in = "tunnel" if mode == "tunnel" else "edge"
    services = config.get("services") or {}
    networks = config.get("networks") or {}
    missing = [n for n in HISTORY_SERVICES if n not in services]
    if missing:
        return [f"{label}: no {', '.join(missing)} service"]
    problems = []
    for name in HISTORY_SERVICES:
        svc = services[name]
        if svc.get("ports"):
            problems.append(f"{label}: {name}: publishes a port; only the app may be reached, through the {way_in}")
        if svc.get("network_mode"):
            problems.append(f"{label}: {name}: sets network_mode {svc['network_mode']!r}")
        if svc.get("restart") != "unless-stopped":
            problems.append(f"{label}: {name}: restart is {svc.get('restart')!r}, not 'unless-stopped'")
        if "no-new-privileges:true" not in (svc.get("security_opt") or []):
            problems.append(f"{label}: {name}: no security_opt no-new-privileges:true")
        if not _rotated(svc):
            problems.append(f"{label}: {name}: logs are not rotated (logging: json-file with max-size, like app)")
        problems += caps_problems(svc, name, label)
        if any(v.get("source") == "coach-data" for v in svc.get("volumes") or []):
            problems.append(f"{label}: {name}: mounts the app's coach-data volume")
        if name != "db":
            leaked = sorted(set(svc.get("environment") or {}) & set(APP_ONLY_ENV))
            if leaked:
                problems.append(f"{label}: {name}: gets {', '.join(leaked)}; only the app may (never env_file: .env)")
    for name, role in (("worker", "worker"), ("scheduler", "enqueue")):
        env = services[name].get("environment") or {}
        if env.get("ROLE") != role or env.get("HISTORY_SEARCH") != "on":
            problems.append(
                f"{label}: {name}: ROLE is {env.get('ROLE')!r} and HISTORY_SEARCH "
                f"{env.get('HISTORY_SEARCH')!r}, not {role!r} and 'on'"
            )
    garmin = sorted(
        k for k in services["scheduler"].get("environment") or {} if k.startswith("GARMIN_") or k == "HISTORY_TOKEN_KEY"
    )
    if garmin:
        problems.append(f"{label}: scheduler: gets {', '.join(garmin)}; it never calls Garmin")
    db = services["db"]
    if not PGVECTOR_IMAGE.match(db.get("image") or ""):
        problems.append(f"{label}: db: image {db.get('image')!r} is not pgvector/pgvector:<tag>@sha256:<digest>")
    extra = sorted(set(db.get("environment") or {}) - {"POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD"})
    if extra:
        problems.append(f"{label}: db: gets {', '.join(extra)}; only POSTGRES_USER, POSTGRES_DB and POSTGRES_PASSWORD")
    if not any(
        v.get("type") == "volume" and v.get("target") == "/var/lib/postgresql/data" for v in db.get("volumes") or []
    ):
        problems.append(f"{label}: db: no named volume at /var/lib/postgresql/data")

    def nets(name: str) -> set:
        return set((services.get(name) or {}).get("networks") or {"default": None})

    for name in ("db", "scheduler"):
        open_nets = sorted(n for n in nets(name) if not (networks.get(n) or {}).get("internal"))
        if open_nets:
            problems.append(f"{label}: {name}: on {', '.join(open_nets)}, which is not internal; it needs no way out")
    shared = sorted(nets("db") & nets(way_in))
    if shared:
        problems.append(
            f"{label}: db: shares {', '.join(shared)} with the {way_in}; only app, worker and scheduler may reach it"
        )
    for name in ("app", "worker", "scheduler"):
        if not nets(name) & nets("db"):
            problems.append(f"{label}: {name}: shares no network with db")
    if (services["app"].get("environment") or {}).get("POSTGRES_PASSWORD") != "":
        problems.append(f"{label}: app: POSTGRES_PASSWORD is not emptied; Caddy would get it from .env")
    for name in ("app", "worker", "scheduler"):
        if "@db:5432/" not in ((services[name].get("environment") or {}).get("DATABASE_URL") or ""):
            problems.append(f"{label}: {name}: DATABASE_URL does not point at the db service")
    return problems


def pgvector_pin_problems(compose_history: str, workflow: str, smoke: str) -> list[str]:
    """compose.history.yaml's db runs the pgvector tag and digest that CI's Postgres tests and scripts/ci-smoke.sh
    use (security review S10: those two had the tag only)."""
    images = re.findall(r"^\s+image:\s+(pgvector/pgvector:\S+)\s*$", compose_history, re.M)
    tags = [i.split(":", 1)[1] for i in images if PGVECTOR_IMAGE.match(i)]
    if len(images) != 1 or len(tags) != 1:
        return [f"cannot read one pgvector/pgvector:<tag>@sha256:<digest> image from compose.history.yaml ({images})"]
    others = {
        ".github/workflows/ci.yml": re.findall(r"^\s+image:\s+pgvector/pgvector:(\S+)\s*$", workflow, re.M),
        "scripts/ci-smoke.sh": re.findall(r"SMOKE_PG_IMAGE:-pgvector/pgvector:([^}\s]+)\}", smoke),
    }
    problems = []
    for where, found in others.items():
        if len(set(found)) != 1:
            problems.append(f"cannot read one pgvector tag from {where} ({found})")
        elif found[0] != tags[0]:
            problems.append(
                f"compose.history.yaml runs pgvector/pgvector:{tags[0]} but {where} uses {found[0]}; "
                "change them together"
            )
    return problems


def source_problems(services: dict, label: str, source: str, history: bool) -> list[str]:
    """Where the project's own containers come from. source "image" (the default): the image the release
    published, by one exact version, and nothing to build: without history the app runs IMAGE, with history
    app, worker and scheduler run HISTORY_IMAGE. source "build" (compose.build.yaml, or
    compose.history-build.yaml after compose.history.yaml): each is built from the checkout and names no
    image, so nothing is pulled in its place; with history the build argument is HISTORY=1."""
    image = HISTORY_IMAGE if history else IMAGE
    problems = []
    for name in ("app", "worker", "scheduler") if history else ("app",):
        svc = services.get(name) or {}
        build = svc.get("build") or {}
        if source == "image":
            if not re.fullmatch(re.escape(image) + r":\d+\.\d+\.\d+", svc.get("image") or ""):
                problems.append(
                    f"{label}: {name}: image {svc.get('image')!r} is not {image}:X.Y.Z (the published "
                    "image at one exact version, never latest)"
                )
            if build:
                problems.append(
                    f"{label}: {name}: has a build; a failed pull would quietly build instead "
                    "(building belongs in compose.build.yaml and compose.history-build.yaml)"
                )
            continue
        if not build:
            problems.append(f"{label}: {name}: not built from the checkout")
        if svc.get("image"):
            problems.append(
                f"{label}: {name}: still names the image {svc['image']!r}; the build file must "
                "reset it (image: !reset null)"
            )
        args = build.get("args") or {}
        if history and str(args.get("HISTORY")) != "1":
            problems.append(f"{label}: {name}: not built with the build argument HISTORY=1")
        if not history and "HISTORY" in args:
            problems.append(f"{label}: {name}: built with HISTORY, without compose.history.yaml")
    return problems


def compose_file_line(mode: str, history: bool, source: str) -> str:
    """The COMPOSE_FILE line scripts/setup.sh writes for that choice ("" for the tunnel alone: no line)."""
    names = ["compose.yaml"]
    if mode == "domain":
        names.append("compose.caddy.yaml")
    if history:
        names.append("compose.history.yaml")
    if source == "build":
        names.append("compose.history-build.yaml" if history else "compose.build.yaml")
    return ":".join(names) if len(names) > 1 else ""


def cmd_compose(args) -> int:
    """compose.yaml resolves without a daemon, alone and with compose.caddy.yaml, compose.history.yaml and the
    two build files, and the resolved services keep the rules of DEPLOY's design (compose_problems,
    history_problems, source_problems)."""
    if not os.path.isfile(COMPOSE):
        say("compose: no compose.yaml, nothing to check")
        return finish("compose", [])
    docker = shutil.which("docker")
    if not docker:
        return finish("compose", ["the docker CLI is not installed (it needs no daemon for this check)"])
    files = {
        os.path.basename(path): path
        for path in (COMPOSE, COMPOSE_CADDY, COMPOSE_HISTORY, COMPOSE_BUILD, COMPOSE_HISTORY_BUILD)
        if os.path.isfile(path)
    }
    edge_image = None
    if "compose.caddy.yaml" in files:
        try:
            image, _ = caddy_images(read(DOCKERFILE), "")
        except OSError as e:
            return finish("compose", [str(e)])
        edge_image = image[0] if len(image) == 1 else None
    stub = "".join(f"{k}={v}\n" for k, v in COMPOSE_STUB_ENV.items())
    problems = []
    for source in ("image", "build"):
        for history in (False, True):
            for mode in ("tunnel", "domain"):
                line = compose_file_line(mode, history, source)
                if any(name not in files for name in (line or "compose.yaml").split(":")):
                    continue
                label = (
                    f"{mode} mode"
                    + (" with history" if history else "")
                    + (", built from source" if source == "build" else "")
                )
                text = stub
                if mode == "domain":
                    # The lines scripts/setup.sh writes, and no tunnel.env at all.
                    text += "".join(f"{k}={v}\n" for k, v in COMPOSE_DOMAIN_ENV.items() if k != "COMPOSE_FILE")
                if history:
                    text += "".join(f"{k}={v}\n" for k, v in COMPOSE_HISTORY_ENV.items())
                if line:
                    # Tunnel mode alone has no line: the other files lie next to compose.yaml, and nothing reads them.
                    text += f"COMPOSE_FILE={line}\n"
                config, error = compose_resolve(docker, files, text, tunnel_env=mode == "tunnel", whole=True)
                if config is None:
                    problems.append(f"{label}: {error}")
                    continue
                services = config["services"]
                base = {k: v for k, v in services.items() if not history or k not in HISTORY_SERVICES}
                found = compose_problems(base, mode, edge_image if mode == "domain" else None)
                if history:
                    found += history_problems(config, mode)
                found += source_problems(services, f"{mode} mode", source, history)
                problems += [
                    p.replace(f"{mode} mode with history:", f"{label}:", 1).replace(f"{mode} mode:", f"{label}:", 1)
                    for p in found
                ]
                say(
                    f"compose: {label}: services {', '.join(sorted(services))}; "
                    f"COMPOSE_FILE={line or '(none)'}, stub settings, no daemon"
                )
    return finish("compose", problems)


def identity_problems(commit: list[str], tagger: list[str] | None, tag: str) -> list[str]:
    """Why a release must not publish from this commit and tag. COMMIT is [author email, committer email, author
    offset, committer offset] of the tagged commit; TAGGER is [tagger email, tagger offset], or None when TAG is
    not an annotated tag. Never echoes an address: the log of a public repository is public."""
    problems = []
    named = [("the commit's author", commit[0], commit[2]), ("the commit's committer", commit[1], commit[3])]
    if tagger is None:
        problems.append(f"the tag {tag} is not an annotated tag (git tag -a), so it names no tagger")
    else:
        named.append((f"the tag {tag}'s tagger", tagger[0], tagger[1]))
    for who, email, offset in named:
        if not is_noreply(email):
            problems.append(f"{who} is not a GitHub noreply address (...{NOREPLY})")
        if not is_utc(offset):
            problems.append(f"{who}'s date is not in UTC (+0000); make release commits and tags with TZ=UTC")
    if problems:
        problems.append(
            'build the release commit locally and fast-forward main (docs/maintenance.md, "History '
            "and the merge rule\"); GitHub's merge stamps the account's address and local time"
        )
    return problems


def read_identity(rev: str, tag: str) -> tuple[list[str], list[str] | None]:
    """(commit fields, tagger fields or None) for identity_problems, from git in ROOT."""

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", ROOT, *args], check=True, capture_output=True, text=True).stdout

    commit = git("log", "-1", "--format=%ae%x00%ce%x00%ad%x00%cd", "--date=format:%z", rev, "--").strip("\n")
    ref = git(
        "for-each-ref", "--format=%(objecttype)%00%(taggeremail)%00%(taggerdate:format:%z)", f"refs/tags/{tag}"
    ).strip("\n")
    fields = ref.split("\0")
    tagger = fields[1:3] if len(fields) == 3 and fields[0] == "tag" else None
    return commit.split("\0"), tagger


def cmd_identity(args) -> int:
    try:
        commit, tagger = read_identity(args.rev, args.tag)
    except (OSError, subprocess.CalledProcessError) as e:
        return finish("identity", [f"cannot read {args.rev} or the tag {args.tag} with git ({type(e).__name__})"])
    if len(commit) != 4:
        return finish("identity", [f"cannot read the commit {args.rev}"])
    if tagger is not None and len(tagger) != 2:
        return finish("identity", [f"cannot read the tag {args.tag}"])
    say(f"identity: the commit {args.rev[:12]} and the tag {args.tag}")
    return finish("identity", identity_problems(commit, tagger, args.tag))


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


# --- upstream lag ------------------------------------------------------------------------

UPSTREAM_REPO = "Taxuspt/garmin_mcp"
UPSTREAM_BRANCH = "main"
# Upstream files the image depends on beyond its tools: ext/ hooks its server module and the tool
# annotations, and the image installs its pyproject's pins (constraints.txt follows uv.lock's versions).
WATCHED_UPSTREAM = ("src/garmin_mcp/__init__.py", "src/garmin_mcp/tool_annotations.py", "pyproject.toml", "uv.lock")
# A change to these fails the check at once: upstream's pins moved, so a bump needs constraints.txt re-checked.
FAIL_ON_UPSTREAM = ("pyproject.toml", "uv.lock")
LAG_MAX_DAYS = 30


def fetch_json(url: str, token: str = "") -> object:
    """GET URL and parse its JSON (GitHub's REST API or PyPI). Raises OSError (urllib's errors) or ValueError."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "coach-mcp-ci-checks"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # The callers build https URLs from constants and the Dockerfile's 40-hex commit, never from input.
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def _when(text: object) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def upstream_lag(
    compare: object, now: dt.datetime, max_days: int = LAG_MAX_DAYS
) -> tuple[list[str], list[str], list[str]]:
    """(report lines, warnings, problems) from GitHub's compare answer for GARMIN_MCP_REF...main. A warning for
    any lag; a problem when the oldest commit the image lacks is over MAX_DAYS old or upstream's pins moved
    (FAIL_ON_UPSTREAM). The oldest commit's date is its committer date (when it reached a branch)."""
    if not isinstance(compare, dict) or not isinstance(compare.get("ahead_by"), int):
        return [], ["could not check upstream: GitHub's compare answer has no ahead_by"], []
    status, ahead, behind = compare.get("status"), compare["ahead_by"], compare.get("behind_by") or 0
    warnings: list[str] = []
    problems: list[str] = []
    if behind:
        warnings.append(
            f"GARMIN_MCP_REF is not on upstream {UPSTREAM_BRANCH} ({status}, {behind} commit(s) of "
            "the pin are not there): check that the pinned commit still exists upstream"
        )
    if not ahead:
        return [f"upstream {UPSTREAM_BRANCH} has no commit the image lacks"], warnings, problems
    dates = [
        d
        for c in compare.get("commits") or []
        if isinstance(c, dict)
        for d in [_when(((c.get("commit") or {}).get("committer") or {}).get("date"))]
        if d
    ]
    files = sorted(
        {
            f.get("filename")
            for f in compare.get("files") or []
            if isinstance(f, dict) and isinstance(f.get("filename"), str)
        }
    )
    watched = [f for f in WATCHED_UPSTREAM if f in files]
    lines = [f"upstream {UPSTREAM_BRANCH} is {ahead} commit(s) ahead of GARMIN_MCP_REF"]
    days = None
    if dates:
        oldest = min(dates)
        days = (now - oldest).days
        lines.append(f"the oldest commit the image lacks is from {oldest.date().isoformat()} ({days} days ago)")
    lines.append(
        f"{len(files)} file(s) changed"
        + (
            f"; the ones the image depends on: {', '.join(watched)}"
            if watched
            else "; none the image's hooks depend on"
        )
    )
    lines += [f"  {f}" + ("  <- watched" if f in watched else "") for f in files]
    warnings.append(
        f"upstream garmin_mcp is {ahead} commit(s) ahead of the image's GARMIN_MCP_REF"
        + (f" (oldest {days} days)" if days is not None else "")
        + (f"; changed: {', '.join(watched)}" if watched else "")
    )
    if days is not None and days > max_days:
        problems.append(
            f"the oldest upstream commit the image lacks is {days} days old (over {max_days}): bump "
            "GARMIN_MCP_REF (docs/maintenance.md, Upstream update)"
        )
    moved = [f for f in FAIL_ON_UPSTREAM if f in files]
    if moved:
        problems.append(
            f"upstream changed {' and '.join(moved)}: its pins moved, so bump GARMIN_MCP_REF with "
            "constraints.txt re-checked (docs/maintenance.md, Upstream update)"
        )
    return lines, warnings, problems


def garminconnect_lag(pin: str | None, pypi: object) -> list[str]:
    """Warnings when PyPI has a garminconnect release newer than constraints.txt's pin (never a failure: it
    moves by hand, with the hook tests and a live login)."""
    latest = (pypi.get("info") or {}).get("version") if isinstance(pypi, dict) else None
    if not pin or not isinstance(latest, str):
        return ["could not compare garminconnect with PyPI"]
    if latest == pin:
        return []
    return [
        f"garminconnect {latest} is on PyPI; constraints.txt pins {pin} (a bump needs the hook tests and a "
        "live login: docs/maintenance.md)"
    ]


def cmd_upstream_lag(args, fetch=fetch_json, now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        ref = dockerfile_ref(read(DOCKERFILE))
        pin: str | None = constraints().get("garminconnect")
    except (OSError, ValueError) as e:
        return finish("upstream-lag", [str(e)])
    say(f"upstream-lag: GARMIN_MCP_REF {ref[:12]}")
    url = f"https://api.github.com/repos/{UPSTREAM_REPO}/compare/{ref}...{UPSTREAM_BRANCH}"
    try:
        compare = fetch(url, os.environ.get("GITHUB_TOKEN", ""))
    except (OSError, ValueError) as e:
        lines, warnings, problems = [], [f"could not check upstream ({type(e).__name__}: {e}); try again later"], []
    else:
        lines, warnings, problems = upstream_lag(compare, now, args.max_days)
    try:
        warnings += garminconnect_lag(pin, fetch("https://pypi.org/pypi/garminconnect/json", ""))
    except (OSError, ValueError) as e:
        warnings.append(f"could not compare garminconnect with PyPI ({type(e).__name__})")
    for line in lines:
        say(f"upstream-lag: {line}")
    for w in warnings:
        print(f"::warning title=upstream lag::{w}", flush=True)
    summary = args.summary or os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(
                "## Upstream garmin_mcp\n\n"
                + "".join(f"- {x}\n" for x in warnings + problems)
                + ("\n```\n" + "\n".join(lines) + "\n```\n" if lines else "")
            )
    return finish("upstream-lag", problems)


# --- canary ------------------------------------------------------------------------------

# The weekly canary (.github/workflows/canary.yml) puts upstream's main and garminconnect's newest release over
# the image's pins. A PyPI version it installs must be a plain release number: no pre-release, no URL.
RELEASE_NUMBER = re.compile(r"\d+(\.\d+)*")
# The Dockerfile's self-check RUN writes this .pth file (every Python process then serves upstream's
# `mcp.server.fastmcp` import from ext/mcp2_compat.py) and runs its checks with ext/ copied to EXT_IN_IMAGE.
COMPAT_PTH = "garmin_mcp2_compat.pth"
EXT_IN_IMAGE = "/opt/garmin-ext"
# The console scripts that RUN calls (upstream's sign-in command: does it start at all).
SELFCHECK_SCRIPTS = ("garmin-mcp-auth",)


def canary_steps(
    steps: list[tuple[list[str], dict[str, str]]], ref: str, garminconnect: str
) -> list[tuple[list[str], dict[str, str]]]:
    """install-full's STEPS with upstream at commit REF instead of GARMIN_MCP_REF and without the #sha256=
    fragment (a new commit's archive has no recorded digest), so also without --require-hashes in that step,
    then garminconnect==GARMINCONNECT from the index over the pins, with whatever that release needs beside
    them."""
    pinned = f"{UPSTREAM} @ "

    def swap(words: list[str]) -> list[str]:
        if not any(w.startswith(pinned) for w in words):
            return words
        url = f"{UPSTREAM} @ {UPSTREAM_URL.format(ref=ref)}"
        return [url if w.startswith(pinned) else w for w in words if w != "--require-hashes"]

    swapped = [(swap(words), env) for words, env in steps]
    return swapped + [(["install", f"garminconnect=={garminconnect}"], {})]


def dockerfile_selfchecks(text: str) -> tuple[str, list[list[str]]]:
    """(the line of the .pth file, the checks) of the Dockerfile's self-check RUN (the one that writes
    COMPAT_PTH), with this checkout's ext/ in place of EXT_IN_IMAGE and this Python in place of `python`: its
    `python -c` checks and the console scripts it runs, in order. The HISTORY=1 checks (inside an `if`; the
    canary has no history packages) and the bytecode compile are left out. Raises ValueError for a command it
    does not know, or when the RUN, the .pth line or a check is missing."""
    ext = os.path.join(ROOT, "ext")
    if "'" in ext:
        raise ValueError("the checkout's path has a ' in it: the checks name ext/ in Python quotes")
    runs = [
        line[4:] for line in re.sub(r"\\\n", " ", text).splitlines() if line.startswith("RUN ") and COMPAT_PTH in line
    ]
    if len(runs) != 1:
        raise ValueError(f"the Dockerfile must have exactly one RUN that writes {COMPAT_PTH}")
    pth = ""
    checks: list[list[str]] = []
    for command in runs[0].split("&&"):
        words = shlex.split(command)
        if words[:2] == ["printf", "%s\\n"] and len(words) > 2 and COMPAT_PTH in command:
            pth = words[2].replace(EXT_IN_IMAGE, ext)
        elif words[:2] == ["python", "-c"] and len(words) == 3:
            checks.append([sys.executable, "-c", words[2].replace(EXT_IN_IMAGE, ext)])
        elif words[:1] == ["if"] or words[:3] == ["python", "-m", "compileall"]:
            continue
        elif words[:1] and words[0] in SELFCHECK_SCRIPTS:
            args = [w for w in words[1:] if not w.startswith(">")]
            checks.append([os.path.join(os.path.dirname(sys.executable), words[0]), *args])
        else:
            raise ValueError(f"the self-check RUN runs a command the canary does not know: {command.strip()[:80]!r}")
    if not pth or not any(c[1:2] == ["-c"] for c in checks):
        raise ValueError(f"the self-check RUN must write {COMPAT_PTH} with printf and run `python -c` checks")
    return pth, checks


def cmd_canary_install(args, fetch=fetch_json) -> int:
    try:
        text = read(DOCKERFILE)
        steps, ref = dockerfile_installs(text), dockerfile_ref(text)
        pin = constraints().get("garminconnect")
    except (OSError, ValueError) as e:
        return finish("canary-install", [str(e)])
    try:
        head = fetch(
            f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/{UPSTREAM_BRANCH}",
            os.environ.get("GITHUB_TOKEN", ""),
        )
        pypi = fetch("https://pypi.org/pypi/garminconnect/json", "")
    except (OSError, ValueError) as e:
        return finish("canary-install", [f"cannot ask GitHub or PyPI ({type(e).__name__}: {e}); run it again later"])
    sha = head.get("sha") if isinstance(head, dict) else None
    version = (pypi.get("info") or {}).get("version") if isinstance(pypi, dict) else None
    problems = []
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        problems.append(f"GitHub's answer for upstream {UPSTREAM_BRANCH} has no commit id")
    if not isinstance(version, str) or not RELEASE_NUMBER.fullmatch(version):
        problems.append("PyPI's answer for garminconnect has no plain release number")
    if problems or not isinstance(sha, str) or not isinstance(version, str):
        return finish("canary-install", problems)
    lines = [
        f"upstream garmin_mcp {UPSTREAM_BRANCH} at {sha[:12]} "
        + ("(the image's own GARMIN_MCP_REF)" if sha == ref else f"(the image pins {ref[:12]})"),
        f"garminconnect {version} from PyPI "
        + ("(constraints.txt's own pin)" if version == pin else f"(constraints.txt pins {pin})"),
    ]
    for line in lines:
        say(f"canary-install: {line}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## Canary\n\n" + "".join(f"- {line}\n" for line in lines))
    problems = run_pip_steps("canary-install", canary_steps(steps, sha, version), args.dry_run)
    if not problems and not args.dry_run:
        # Reported, never a failure: a conflict with a pin is what a bump would meet, and the tests say if it matters.
        for line in pip_output("check"):
            say(f"canary-install: pip check: {line}")
    return finish("canary-install", problems)


def cmd_canary_selfcheck(args) -> int:
    if sys.prefix == sys.base_prefix:
        return finish(
            "canary-selfcheck",
            ["it writes a .pth file into this Python's site-packages: run it in a throwaway venv (python -m venv)"],
        )
    try:
        pth, checks = dockerfile_selfchecks(read(DOCKERFILE))
    except (OSError, ValueError) as e:
        return finish("canary-selfcheck", [str(e)])
    path = os.path.join(sysconfig.get_paths()["purelib"], COMPAT_PTH)
    problems = []
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(pth + "\n")
        # From an empty folder, as the image runs them from /: nothing of the checkout is found by accident.
        with tempfile.TemporaryDirectory(prefix="canary-") as work:
            for argv in checks:
                shown = " ".join([os.path.basename(argv[0]), *argv[1:]])
                shown = shown if len(shown) <= 160 else shown[:157] + "..."
                say(f"canary-selfcheck: {shown}")
                # A console script's own output goes nowhere, as in the Dockerfile (`>/dev/null`): only its exit status counts.
                quiet = subprocess.DEVNULL if argv[1:2] != ["-c"] else None
                code = subprocess.run(argv, cwd=work, check=False, stdout=quiet).returncode
                if code:
                    problems.append(f"exit status {code}: {shown}")
    finally:
        # The test leg that follows runs as CI's full leg does: without the image's .pth file.
        if os.path.exists(path):
            os.remove(path)
    return finish("canary-selfcheck", problems)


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
    version fails unless IMAGE_SCAN_IGNORES names it; findings repeated across reports count once."""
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
    return finish("image-scan", problems)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("install-full")
    s.add_argument("--dry-run", action="store_true", help="print the pip commands only")
    s = sub.add_parser("verify-env")
    s.add_argument("--freeze", help="the image's packages, one `name==version` or `name @ url` a line")
    sub.add_parser("pip-check")
    sub.add_parser("text-scan")
    sub.add_parser("claims")
    sub.add_parser("pin-drift")
    s = sub.add_parser("version")
    s.add_argument("--print", action="store_true", help="print X.Y.Z alone")
    s = sub.add_parser("image-tags")
    s.add_argument("--tag", help="the release tag, vX.Y.Z; without it: a dry run, the version only")
    s.add_argument("--output", help="append version= and tags= to this file ($GITHUB_OUTPUT)")
    sub.add_parser("compose")
    s = sub.add_parser("complexity")
    s.add_argument("--ruff", help="the ruff to run (default: $RUFF, then ruff on PATH)")
    s.add_argument("--update", action="store_true", help="rewrite ruff-ratchet.json from what ruff measures")
    s = sub.add_parser("mypy-loose")
    s.add_argument("--mypy", help="the mypy to run (default: $MYPY, then mypy on PATH)")
    s.add_argument("--report", action="store_true", help="print the errors but pass")
    sub.add_parser("audit")
    sub.add_parser("licenses")
    s = sub.add_parser("upstream-lag")
    s.add_argument(
        "--max-days",
        type=int,
        default=LAG_MAX_DAYS,
        help=f"fail when the oldest commit the image lacks is older (default {LAG_MAX_DAYS})",
    )
    s.add_argument("--summary", help="append a Markdown summary to this file (default: $GITHUB_STEP_SUMMARY)")
    s = sub.add_parser("canary-install")
    s.add_argument("--dry-run", action="store_true", help="ask GitHub and PyPI, print the pip commands only")
    sub.add_parser("canary-selfcheck")
    s = sub.add_parser("image-scan")
    s.add_argument("reports", nargs="+", metavar="REPORT", help="grype JSON reports (grype <image> --by-cve -o json)")
    s = sub.add_parser("identity")
    s.add_argument("--rev", required=True, help="the tagged commit (GITHUB_SHA)")
    s.add_argument("--tag", required=True, help="the release tag, vX.Y.Z")
    args = p.parse_args()
    return {
        "install-full": cmd_install_full,
        "verify-env": cmd_verify_env,
        "pip-check": cmd_pip_check,
        "text-scan": cmd_text_scan,
        "claims": cmd_claims,
        "pin-drift": cmd_pin_drift,
        "version": cmd_version,
        "compose": cmd_compose,
        "image-tags": cmd_image_tags,
        "audit": cmd_audit,
        "licenses": cmd_licenses,
        "complexity": cmd_complexity,
        "mypy-loose": cmd_mypy_loose,
        "upstream-lag": cmd_upstream_lag,
        "canary-install": cmd_canary_install,
        "canary-selfcheck": cmd_canary_selfcheck,
        "image-scan": cmd_image_scan,
        "identity": cmd_identity,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
