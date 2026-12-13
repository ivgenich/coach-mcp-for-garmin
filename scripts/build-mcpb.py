#!/usr/bin/env python3
"""Build the Claude Desktop bundle coach-mcp-for-garmin.mcpb from a commit (docs/local-install.md).

    python3 -B scripts/build-mcpb.py                       # from HEAD into dist/
    python3 -B scripts/build-mcpb.py --ref v1.4.1 --out DIR
    python3 -B scripts/build-mcpb.py --check-server-json   # also: server.json names this file and its SHA-256
    python3 -B scripts/build-mcpb.py --write-server-json   # set server.json's fileSha256 to this file's

The bundle is a zip of the committed files the server needs (`git archive`, so nothing uncommitted gets
in): pyproject.toml, uv.lock, LICENSE, NOTICE, packaging/coach_garmin/, ext/ without its tests and
README, the two tool lists and vendor/garmin_mcp/, plus manifest.json (packaging/mcpb/manifest.json with
the version of ext/version.py). Claude Desktop starts it with `uv run --frozen ... python
packaging/coach_garmin/__main__.py`, which installs exactly uv.lock's packages, checked by their hashes,
and runs the server from the bundle's files: pyproject.toml's `[tool.uv] package = false` keeps the
project itself out (uv.lock lists it as virtual), so no build backend runs.

The file is the same bytes wherever it is built: entries in name order, stored without compression (zlib
builds differ), one fixed date and mode. So its SHA-256 is known before the release: server.json's mcpb
entry (the MCP Registry) carries it, `--write-server-json` writes it, and release-check R14 and the
release workflow refuse a server.json whose hash is not the bundle of the commit. It writes
coach-mcp-for-garmin.mcpb and coach-mcp-for-garmin.mcpb.sha256 (`sha256sum -c` reads it). Standard
library and git only.
"""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "coach-mcp-for-garmin.mcpb"
TEMPLATE = "packaging/mcpb/manifest.json"
# What the bundle holds, as paths of the tree: whole folders end with "/".
INCLUDE = (
    "pyproject.toml",
    "uv.lock",
    "LICENSE",
    "NOTICE",
    "packaging/coach_garmin/",
    "ext/",
    "config/enabled-tools.txt",
    "config/enabled-tools-key.txt",
    "vendor/garmin_mcp/",
)
EXCLUDE_PREFIXES = ("ext/tests/",)
EXCLUDE_FILES = ("ext/README.md",)
DATE = (1980, 1, 1, 0, 0, 0)
MODE = 0o100644
RELEASE_URL = "https://github.com/ivgenich/coach-mcp-for-garmin/releases/download/v{version}/" + NAME


def tree_version(tree: str) -> str:
    """ext/version.py's VERSION in TREE; ValueError when it is not one X.Y.Z or pyproject.toml differs."""
    with open(os.path.join(tree, "ext", "version.py"), encoding="utf-8") as f:
        found = re.findall(r'(?m)^VERSION = "(\d+\.\d+\.\d+)"$', f.read())
    with open(os.path.join(tree, "pyproject.toml"), encoding="utf-8") as f:
        project = re.findall(r'(?m)^version = "([^"]+)"$', f.read())
    if len(found) != 1:
        raise ValueError('ext/version.py must hold one VERSION = "X.Y.Z"')
    if project[:1] != found:
        raise ValueError(f"pyproject.toml's version is not ext/version.py's {found[0]}")
    return found[0]


def manifest(tree: str, version: str) -> bytes:
    with open(os.path.join(tree, *TEMPLATE.split("/")), encoding="utf-8") as f:
        data = json.load(f)
    data["version"] = version
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def files(tree: str) -> list[str]:
    """The tree's paths the bundle holds, sorted. ValueError when one of INCLUDE is missing."""
    found = []
    for rel in INCLUDE:
        path = os.path.join(tree, *rel.rstrip("/").split("/"))
        if not rel.endswith("/"):
            if not os.path.isfile(path):
                raise ValueError(f"{rel} is not in the tree")
            found.append(rel)
            continue
        if not os.path.isdir(path):
            raise ValueError(f"{rel} is not in the tree")
        for folder, dirs, names in os.walk(path):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in names:
                if name.endswith(".pyc"):
                    continue
                full = os.path.relpath(os.path.join(folder, name), tree).replace(os.sep, "/")
                if full in EXCLUDE_FILES or full.startswith(EXCLUDE_PREFIXES):
                    continue
                found.append(full)
    return sorted(found)


def entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=DATE)
    info.compress_type = zipfile.ZIP_STORED
    info.create_system = 3
    info.external_attr = MODE << 16
    return info


def bundle(tree: str) -> tuple[bytes, str]:
    """(the .mcpb's bytes, its version) for the files of TREE, a checkout or an extracted `git archive`."""
    version = tree_version(tree)
    content = {"manifest.json": manifest(tree, version)}
    for rel in files(tree):
        with open(os.path.join(tree, *rel.split("/")), "rb") as f:
            content[rel] = f.read()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name in sorted(content):
            z.writestr(entry(name), content[name])
    return buf.getvalue(), version


def extract_ref(ref: str, dest: str, repo: str = ROOT) -> None:
    """Extract `git archive REF` into DEST: the committed files only."""
    data = subprocess.run(
        ["git", "-C", repo, "archive", "--format=tar", ref], capture_output=True, check=True, timeout=300
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = [m for m in tar.getmembers() if m.isfile() or m.isdir()]
        if hasattr(tarfile, "data_filter"):
            tar.extractall(dest, members=members, filter="data")
        else:  # pragma: no cover - Python without the extraction filters
            # S202: files and folders only (above), and no name that leaves dest.
            safe = [m for m in members if not m.name.startswith("/") and ".." not in m.name.split("/")]
            tar.extractall(dest, members=safe)  # noqa: S202


def server_json_problems(text: str, version: str, sha: str) -> list[str]:
    """Why server.json's mcpb package is not this bundle: its URL must be the release's file, its fileSha256
    the bundle's."""
    try:
        packages = json.loads(text).get("packages") or []
    except ValueError as e:
        return [f"server.json is not JSON: {e}"]
    found = [p for p in packages if isinstance(p, dict) and p.get("registryType") == "mcpb"]
    if len(found) != 1:
        return [f"server.json must list one mcpb package; it lists {len(found)}"]
    problems = []
    if found[0].get("identifier") != RELEASE_URL.format(version=version):
        problems.append(f"server.json's mcpb identifier must be {RELEASE_URL.format(version=version)}")
    if found[0].get("fileSha256") != sha:
        problems.append(
            f"server.json's mcpb fileSha256 is {found[0].get('fileSha256')}, the bundle's is {sha}: "
            "run scripts/build-mcpb.py --write-server-json and commit"
        )
    return problems


def write_server_json(path: str, version: str, sha: str) -> None:
    """Set the mcpb package's identifier and fileSha256 in place, leaving the rest of the file as it is."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    new, n = re.subn(r'("fileSha256": ")[0-9a-f]{64}(")', r"\g<1>" + sha + r"\g<2>", text)
    new, m = re.subn(
        r'("identifier": ")https://github\.com/[^"]+/releases/download/v[^"/]+/' + re.escape(NAME) + '(")',
        r"\g<1>" + RELEASE_URL.format(version=version) + r"\g<2>",
        new,
    )
    if n != 1 or m != 1:
        raise ValueError("server.json must have one mcpb identifier and one fileSha256 (64 hex) to replace")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(new)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--ref", default="HEAD", help="the commit to build from (default HEAD)")
    p.add_argument("--out", default=os.path.join(ROOT, "dist"), help="the folder to write to (default dist/)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--check-server-json", action="store_true", help="fail unless server.json names this bundle")
    g.add_argument("--write-server-json", action="store_true", help="write this bundle's SHA-256 into server.json")
    args = p.parse_args(argv)
    if args.ref.startswith("-"):
        print("build-mcpb: --ref must be a commit, a branch or a tag", file=sys.stderr)
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix="mcpb-") as tree:
            extract_ref(args.ref, tree)
            data, version = bundle(tree)
            committed = os.path.join(tree, "server.json")
            with open(committed, encoding="utf-8") as f:
                server_json = f.read()
    except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as e:
        print(f"build-mcpb: {e}", file=sys.stderr)
        return 1
    sha = hashlib.sha256(data).hexdigest()
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, NAME), "wb") as f:
        f.write(data)
    with open(os.path.join(args.out, NAME + ".sha256"), "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{sha}  {NAME}\n")
    print(f"build-mcpb: {NAME} {version}, {len(data)} bytes, sha256 {sha}")
    if args.check_server_json:
        problems = server_json_problems(server_json, version, sha)
        for problem in problems:
            print(f"build-mcpb: {problem}", file=sys.stderr)
        return 1 if problems else 0
    if args.write_server_json:
        try:
            write_server_json(os.path.join(ROOT, "server.json"), version, sha)
        except (OSError, ValueError) as e:
            print(f"build-mcpb: {e}", file=sys.stderr)
            return 1
        print("build-mcpb: server.json now names this bundle; commit it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
