#!/usr/bin/env python3
"""Copy upstream garmin_mcp into vendor/garmin_mcp/ for the local install's package (docs/local-install.md).

    python3 -B scripts/vendor-upstream.py            # download, check, rewrite vendor/
    python3 -B scripts/vendor-upstream.py --check    # download, check, compare; write nothing

The local install (uvx, the .mcpb bundle) is a wheel built from this repository. It cannot depend on
upstream's own package: upstream caps mcp<2 and pins garminconnect==0.3.2, and uv refuses that next to
mcp==2.3.0 (constraints.txt says why the image overrides both). So the wheel carries upstream's code,
exactly the commit the image installs: the Dockerfile's GARMIN_MCP_REF, in GitHub's archive whose
SHA-256 is the Dockerfile's GARMIN_MCP_SHA256. This script downloads that archive, refuses other
bytes, and copies src/garmin_mcp/ and upstream's LICENSE (MIT) into vendor/garmin_mcp/. It writes
vendor/UPSTREAM.json with the ref, the archive's SHA-256 and the SHA-256 of every copied file;
scripts/tests/test_packaging.py (Vendor) checks offline that both values equal the Dockerfile's and that
the files on disk are exactly those. That test cannot tell an edited file whose line in UPSTREAM.json was
edited too: CI's local-install job runs --check, which compares vendor/ with the archive itself. Run it
after every GARMIN_MCP_REF bump. Standard library only.
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCKERFILE = os.path.join(ROOT, "Dockerfile")
VENDOR = os.path.join(ROOT, "vendor")
PACKAGE = "garmin_mcp"
RECORD = os.path.join(VENDOR, "UPSTREAM.json")
REPOSITORY = "https://github.com/Taxuspt/garmin_mcp"
ARCHIVE_URL = REPOSITORY + "/archive/{ref}.tar.gz"
MAX_ARCHIVE = 50 * 1024 * 1024


def dockerfile_pins(text: str) -> tuple[str, str]:
    """(GARMIN_MCP_REF, GARMIN_MCP_SHA256) from the Dockerfile's ARG lines. ValueError when either is missing
    or malformed."""
    ref = re.findall(r"(?m)^ARG GARMIN_MCP_REF=([0-9a-f]{40})$", text)
    sha = re.findall(r"(?m)^ARG GARMIN_MCP_SHA256=([0-9a-f]{64})$", text)
    if len(ref) != 1 or len(sha) != 1:
        raise ValueError(
            "the Dockerfile must have one ARG GARMIN_MCP_REF=<40 hex> and one ARG GARMIN_MCP_SHA256=<64 hex>"
        )
    return ref[0], sha[0]


def extract(archive: bytes, ref: str) -> dict[str, bytes]:
    """{path under vendor/: bytes} from GitHub's archive of REF: garmin_mcp/<file> for every regular file of
    src/garmin_mcp/ (no caches), and garmin_mcp/LICENSE. ValueError for an archive of another layout or
    with a member that is not a plain relative path."""
    top = f"garmin_mcp-{ref}/"
    src = top + "src/garmin_mcp/"
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar.getmembers():
            name = member.name
            if name.startswith("/") or ".." in name.split("/") or not (name + "/").startswith(top):
                raise ValueError(f"unexpected member in the archive: {name[:120]!r}")
            if not member.isfile():
                continue
            if name == top + "LICENSE":
                rel = f"{PACKAGE}/LICENSE"
            elif name.startswith(src) and "__pycache__" not in name and not name.endswith(".pyc"):
                rel = PACKAGE + "/" + name[len(src) :]
            else:
                continue
            f = tar.extractfile(member)
            if f is None:
                continue
            files[rel] = f.read()
    if f"{PACKAGE}/__init__.py" not in files or f"{PACKAGE}/LICENSE" not in files:
        raise ValueError("the archive has no src/garmin_mcp/__init__.py or no LICENSE")
    return files


def record(ref: str, sha: str, files: dict[str, bytes]) -> dict:
    return {
        "repository": REPOSITORY,
        "ref": ref,
        "archive_sha256": sha,
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(files.items())},
    }


def on_disk(vendor: str = VENDOR) -> dict[str, str]:
    """{path under vendor/: sha256} of every file in vendor/garmin_mcp/ (caches left out)."""
    found = {}
    base = os.path.join(vendor, PACKAGE)
    for folder, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for name in sorted(names):
            if name.endswith(".pyc"):
                continue
            path = os.path.join(folder, name)
            rel = os.path.relpath(path, vendor).replace(os.sep, "/")
            with open(path, "rb") as f:
                found[rel] = hashlib.sha256(f.read()).hexdigest()
    return found


def download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as r:  # the URL is GitHub's https archive, built above
        data = r.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise ValueError("the archive is larger than 50 MB")
    return data


def write(files: dict[str, bytes], entry: dict, vendor: str = VENDOR) -> None:
    target = os.path.join(vendor, PACKAGE)
    os.makedirs(vendor, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=vendor) as tmp:
        new = os.path.join(tmp, PACKAGE)
        for rel, data in files.items():
            path = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        if os.path.isdir(target):
            shutil.rmtree(target)
        os.replace(new, target)
    with open(os.path.join(vendor, "UPSTREAM.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(entry, f, indent=2)
        f.write("\n")


def main(argv=None, fetch=download, vendor: str = VENDOR, dockerfile: str = DOCKERFILE) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true", help="compare with vendor/ and write nothing")
    args = parser.parse_args(argv)
    try:
        with open(dockerfile, encoding="utf-8") as f:
            ref, sha = dockerfile_pins(f.read())
        archive = fetch(ARCHIVE_URL.format(ref=ref))
        got = hashlib.sha256(archive).hexdigest()
        if got != sha:
            print(f"vendor-upstream: the archive's SHA-256 is {got}, the Dockerfile says {sha}", file=sys.stderr)
            return 1
        files = extract(archive, ref)
    except (OSError, ValueError, tarfile.TarError) as e:
        print(f"vendor-upstream: {e}", file=sys.stderr)
        return 1
    entry = record(ref, sha, files)
    if args.check:
        try:
            with open(os.path.join(vendor, "UPSTREAM.json"), encoding="utf-8") as f:
                current = json.load(f)
        except (OSError, ValueError) as e:
            print(f"vendor-upstream: cannot read vendor/UPSTREAM.json: {e}", file=sys.stderr)
            return 1
        if current != entry or on_disk(vendor) != entry["files"]:
            print(
                "vendor-upstream: vendor/ differs from upstream at the Dockerfile's ref: run the script",
                file=sys.stderr,
            )
            return 1
        print(f"vendor-upstream: vendor/ is upstream at {ref[:12]} ({len(files)} files)")
        return 0
    write(files, entry, vendor)
    print(f"vendor-upstream: wrote {len(files)} files of upstream at {ref[:12]} to vendor/{PACKAGE}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
