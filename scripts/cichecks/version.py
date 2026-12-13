"""version, image-tags and identity: one version across the repository, the release image's tags, and
the release commit's identity.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess

from release_identity import NOREPLY, is_noreply, is_utc

from cichecks.common import (
    COMPOSE,
    COMPOSE_HISTORY,
    HISTORY_IMAGE,
    IMAGE,
    ROOT,
    finish,
    read,
    say,
)


VERSION_FILE = os.path.join(ROOT, "ext", "version.py")
# Project metadata only (nothing builds the repository as a package); its [project].version equals VERSION_FILE's.
PYPROJECT = os.path.join(ROOT, "pyproject.toml")
# The MCP Registry entry (docs/maintenance.md, Release): its version and its image's tag equal VERSION_FILE's.
SERVER_JSON = os.path.join(ROOT, "server.json")
# The Claude Desktop bundle a release carries (scripts/build-mcpb.py), as server.json names it.
MCPB_URL = "https://github.com/ivgenich/coach-mcp-for-garmin/releases/download/v{version}/coach-mcp-for-garmin.mcpb"
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
# A release tag: vX.Y.Z, each number without a leading zero (v01.02.03 is not the release v1.2.3).
STABLE_TAG = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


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
