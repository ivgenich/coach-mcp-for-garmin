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
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import sysconfig
import tempfile
import urllib.error
import urllib.request

# release_identity.py and the cichecks package sit beside this script: found also when the script is
# loaded by path (the tests do).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from release_identity import NOREPLY, is_noreply, is_utc  # noqa: F401 - re-exported
from cichecks.common import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    COMPOSE_CADDY,
    COMPOSE_HISTORY,
    CONSTRAINTS,
    DOCKERFILE,
    FEATURE_REQUIREMENTS,
    IMAGE,
    ROOT,
    TEST_REQUIREMENTS,
    UPSTREAM,
    UPSTREAM_URL,
    constraints,
    dockerfile_ref,
    finish,
    git_files,
    hashed_pins,
    read,
    say,
)
from cichecks.install import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    EXPECTED_CONFLICTS,
    cmd_install_full,
    cmd_pip_check,
    cmd_verify_env,
    dockerfile_installs,
    dockerfile_sha256,
    pip_output,
    run_pip_steps,
)
from cichecks.licenses import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    LICENSES,
    TEST_LICENSES,
    cmd_licenses,
    license_ids,
    metadata_families,
)
from cichecks.pins import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    CI_SMOKE,
    DEBIAN_PINS_BASE,
    WORKFLOW,
    build_pin_problems,
    caddy_pin_problems,
    cmd_pin_drift,
    debian_pin_problems,
    dockerfile_debian_pins,
    feature_pin_problems,
    pgvector_pin_problems,
    test_pin_problems,
)
from cichecks.vulns import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    AUDIT_IGNORES,
    IMAGE_SCAN_IGNORES,
    UV_LOCK,
    audit_files,
    cmd_audit,
    cmd_image_scan,
    image_scan_exceptions,
    uv_lock_pins,
)
from cichecks.text import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    CLAIMS_ALLOW,
    claims_hits,
    claims_problems,
    cmd_claims,
    cmd_text_scan,
    dashboard_problems,
)
from cichecks.version import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    MCPB_URL,
    PYPROJECT,
    SERVER_JSON,
    cmd_identity,
    cmd_image_tags,
    cmd_version,
    compose_image_pins,
    identity_problems,
    image_tags,
    local_install_pins,
    pyproject_problems,
    pyproject_version,
    read_identity,
    read_version,
    release_problems,
    repo_image_pins,
    repo_local_install_pins,
    server_json_problems,
)
from cichecks.sizes import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    CEILING_EXEMPT,
    SIZE_CEILING,
    cmd_complexity,
    cmd_mypy_loose,
    mypy_loose_config,
    mypy_loose_files,
    mypy_strict_files,
    ratchet_problems,
    size_exempt,
    size_limits,
    size_measured,
)
from cichecks.compose import (  # noqa: F401 - re-exported: the tests load this script as ci_checks
    cmd_compose,
    compose_file_line,
    compose_problems,
    history_problems,
    source_problems,
)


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
