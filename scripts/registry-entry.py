#!/usr/bin/env python3
"""The checks around publishing server.json to the MCP Registry (.github/workflows/registry.yml).

    python3 -B scripts/registry-entry.py check --tag vX.Y.Z --bundle FILE
        the tag is vX.Y.Z and equals server.json's version; its mcpb package names this release's file, and FILE
        (the release's own coach-mcp-for-garmin.mcpb) has the SHA-256 written there
    python3 -B scripts/registry-entry.py listed [--wait SECONDS] [--output FILE]
        asks the registry whether this version is listed. listed=true or listed=false goes to --output (GitHub's
        step output). With --wait it asks again until the version is listed, and fails when it is not by then.

Both read server.json from this checkout and exit 1 with one ::error:: line when something is wrong. A version that
is listed with another bundle than server.json's is an error too: a published version cannot be changed. An answer
of the registry other than 200 or 404 is never taken for "not listed". Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "https://registry.modelcontextprotocol.io/v0/servers"
RELEASES = "https://github.com/ivgenich/coach-mcp-for-garmin/releases/download"
BUNDLE = "coach-mcp-for-garmin.mcpb"
POLL_S = 10
_TAG = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", re.ASCII)


class Problem(Exception):
    """What is wrong, in one line."""


def load_entry(root=ROOT):
    with open(os.path.join(root, "server.json"), encoding="utf-8") as f:
        return json.load(f)


def bundle_sha(entry):
    """The SHA-256 of an entry's one mcpb package."""
    found = [p for p in entry.get("packages") or [] if p.get("registryType") == "mcpb"]
    if len(found) != 1:
        raise Problem(f"the entry has {len(found)} mcpb packages, not one")
    return found[0].get("fileSha256")


def check(entry, tag, bundle):
    """The tag, server.json and the release's bundle belong together; the version."""
    if not _TAG.fullmatch(tag):
        raise Problem("the ref is not a release tag vX.Y.Z")
    version = tag[1:]
    if entry.get("version") != version:
        raise Problem(f"server.json has version {entry.get('version')}, the tag is {tag}")
    want = bundle_sha(entry)
    url = f"{RELEASES}/{tag}/{BUNDLE}"
    if not any(p.get("identifier") == url for p in entry["packages"]):
        raise Problem(f"server.json does not name {url}")
    with open(bundle, "rb") as f:
        got = hashlib.sha256(f.read()).hexdigest()
    if got != want:
        raise Problem(f"the release's {BUNDLE} has SHA-256 {got}, server.json says {want}")
    return version


def fetch(url):
    """(status, body) of a GET; a network failure is a Problem."""
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "registry-entry"})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (OSError, ValueError) as exc:
        raise Problem(f"the registry did not answer ({type(exc).__name__})") from None


def is_listed(entry, get=fetch):
    """Whether the registry lists this version, with this bundle."""
    name, version = entry["name"], entry["version"]
    status, body = get(f"{API}/{urllib.parse.quote(name, safe='')}/versions/{urllib.parse.quote(version, safe='')}")
    if status == 404:
        return False
    if status != 200:
        raise Problem(f"the registry answered HTTP {status}")
    try:
        server = json.loads(body)["server"]
        same = (server["name"], server["version"]) == (name, version)
    except (ValueError, KeyError, TypeError):
        raise Problem("the registry's answer is not a server entry") from None
    if not same:
        raise Problem("the registry answered with another server or version")
    if bundle_sha(server) != bundle_sha(entry):
        raise Problem(f"{version} is listed with another bundle, and a published version cannot be changed")
    return True


def wait_listed(entry, seconds, get=fetch, sleep=time.sleep, clock=time.monotonic):
    """is_listed(), asked again for up to `seconds`; a passing failure of the registry is asked again too."""
    end = clock() + seconds
    while True:
        try:
            if is_listed(entry, get):
                return
            why = "the registry does not list it"
        except Problem as exc:
            why = str(exc)
        if clock() + POLL_S > end:
            raise Problem(f"not confirmed after publishing: {why}")
        sleep(POLL_S)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("check")
    one.add_argument("--tag", required=True)
    one.add_argument("--bundle", required=True)
    two = sub.add_parser("listed")
    two.add_argument("--wait", type=int, default=0)
    two.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        entry = load_entry()
        if args.command == "check":
            print(f"server.json, the tag and the release's bundle agree: {check(entry, args.tag, args.bundle)}")
            return 0
        if args.wait:
            wait_listed(entry, args.wait)
            found = True
        else:
            found = is_listed(entry)
        print(f"{entry['name']} {entry['version']}: {'listed' if found else 'not listed yet'}")
        if args.output:
            with open(args.output, "a", encoding="utf-8") as f:
                f.write(f"listed={'true' if found else 'false'}\n")
        return 0
    except Problem as exc:
        print(f"::error::{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
