"""Does this Python's environment still match the evals' locked requirements? scripts/evals.sh runs it
before every command but setup, so a venv built from older pins stops the run with one clear message
instead of failing halfway (or grading with other packages than the lock says).

    python -B -m evals.venv_check      exit 0 when it matches, 1 (with the differences) when it does not

It compares the installed versions with the `name==version` pins of evals/requirements.txt and
config/requirements-history.txt (each must be installed at its pin), of constraints.txt (each installed one
must be at its pin: the image's pins, which install-full installs), upstream garmin-mcp's commit with the
Dockerfile's GARMIN_MCP_REF, and the venv's Python minor with the Dockerfile's `FROM python:`. Standard library only: it must run in a broken venv too.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import sys
from typing import Callable, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# (file, whether every pin must be installed)
LOCKS = (
    ("evals/requirements.txt", True),
    ("config/requirements-history.txt", True),
    ("constraints.txt", False),
)
UPSTREAM = "garmin-mcp"
FIX = "run scripts/evals.sh setup to rebuild it"
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")
_REF = re.compile(r"^ARG GARMIN_MCP_REF=([0-9a-f]{40})$", re.M)
_IMAGE_PY = re.compile(r"^FROM python:(\d+)\.(\d+)[.\-]", re.M)


def norm(name: str) -> str:
    """PEP 503's normal form of a package name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def pins(text: str) -> dict[str, str]:
    """The `name==version` pins of a requirements file, by normal name."""
    found = {}
    for line in text.splitlines():
        match = _PIN.match(line)
        if match:
            found[norm(match.group(1))] = match.group(2)
    return found


def installed_version(name: str) -> Optional[str]:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def installed_upstream_ref() -> Optional[str]:
    """The commit in the URL garmin-mcp was installed from (its direct_url.json), or None."""
    try:
        text = importlib.metadata.distribution(UPSTREAM).read_text("direct_url.json")
        url = str(json.loads(text or "{}").get("url", ""))
    except (importlib.metadata.PackageNotFoundError, ValueError, AttributeError):
        return None
    match = re.search(r"/archive/([0-9a-f]{40})\.tar\.gz", url)
    return match.group(1) if match else None


def problems(
    read: Callable[[str], str],
    version: Callable[[str], Optional[str]] = installed_version,
    upstream_ref: Callable[[], Optional[str]] = installed_upstream_ref,
    python: tuple[int, int] = (sys.version_info[0], sys.version_info[1]),
) -> list[str]:
    """What differs between the environment and the locks; [] when nothing does."""
    found = []
    checked: set[str] = set()
    for rel, required in LOCKS:
        try:
            locked = pins(read(rel))
        except OSError as e:
            found.append(f"{rel}: cannot read it ({e.strerror})")
            continue
        for name, want in sorted(locked.items()):
            if name in checked:
                continue  # a package two files pin is reported once, against the first file
            checked.add(name)
            have = version(name)
            if have is None:
                if required:
                    found.append(f"{name} is not installed; {rel} pins {want}")
            elif have != want:
                found.append(f"{name} {have} is installed; {rel} pins {want}")
    try:
        dockerfile = read("Dockerfile")
    except OSError as e:
        dockerfile = ""
        found.append(f"Dockerfile: cannot read it ({e.strerror})")
    refs = _REF.findall(dockerfile)
    image = _IMAGE_PY.search(dockerfile)
    if image and (int(image.group(1)), int(image.group(2))) != python:
        # A venv from before the image's Python move passes what CI fails (1.4.2's ctx bug was 3.14 only).
        found.append(f"Python {python[0]}.{python[1]} runs this venv; the image runs {image.group(1)}.{image.group(2)}")
    if len(refs) == 1:
        have_ref = upstream_ref()
        if have_ref != refs[0]:
            shown = have_ref[:12] if have_ref else "not installed from a pinned commit"
            found.append(f"{UPSTREAM} is at {shown}; the Dockerfile's GARMIN_MCP_REF is {refs[0][:12]}")
    return found


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def main() -> int:
    found = problems(_read)
    if not found:
        return 0
    print(f"evals: the Python at {sys.executable} no longer matches the evals' locked requirements:", file=sys.stderr)
    for line in found[:20]:
        print(f"  {line}", file=sys.stderr)
    if len(found) > 20:
        print(f"  ... and {len(found) - 20} more", file=sys.stderr)
    print(f"evals: {FIX}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
