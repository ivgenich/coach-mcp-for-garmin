"""pin-drift: the Caddy, Python, pgvector and Debian pins agree with the Dockerfile and its base image, and
the hashed feature, build and test requirement files are pinned as the image needs.
"""

from __future__ import annotations

import os
import re

from cichecks.common import (
    BUILD_REQUIREMENTS,
    COMPOSE_CADDY,
    COMPOSE_HISTORY,
    DOCKERFILE,
    FEATURE_REQUIREMENTS,
    ROOT,
    TEST_REQUIREMENTS,
    constraints,
    finish,
    hashed_pins,
    read,
    say,
)
from cichecks.licenses import (
    LICENSES,
    TEST_LICENSES,
)


CI_TOOLS = os.path.join(ROOT, "scripts", "ci-tools.sh")
WORKFLOW = os.path.join(ROOT, ".github", "workflows", "ci.yml")
PGVECTOR_IMAGE = re.compile(r"^pgvector/pgvector:(\S+)@sha256:[0-9a-f]{64}$")
CI_SMOKE = os.path.join(ROOT, "scripts", "ci-smoke.sh")

# Debian packages the Dockerfile installs again on top of the python base image, at exactly the version of a
# Debian security fix the base image does not have yet (its apt-get RUN, `name=version` each): the base image's
# digest the pins were made for. pin-drift fails as soon as the Dockerfile's python digest differs: the new
# image may have the fix itself, and then the RUN goes, and this becomes "" (docs/maintenance.md, "Image scan
# findings"). Now (python:3.14.11-slim, 13 Dec 2026): glibc's libc6 and libc-bin 2.41-12+deb13u6
# (CVE-2026-84243, CVE-2026-136270) over its 2.41-12+deb13u5; its openssl already has DSA-6682-1's fix.
DEBIAN_PINS_BASE = "sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e"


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
                problems.append(f"{rel}: {name} has no reviewed licence in LICENSES (scripts/cichecks/licenses.py)")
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
        problems.append(f"{rel}: {name} has no reviewed licence in TEST_LICENSES (scripts/cichecks/licenses.py)")
    for name in sorted(set(TEST_LICENSES) - set(file_pins)):
        problems.append(f"TEST_LICENSES lists {name}, which {rel} does not pin: remove the row")
    say(f"pin-drift: {rel}: {len(file_pins)} hash-pinned packages")
    return problems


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
                'the Dockerfile pins no Debian package any more: set DEBIAN_PINS_BASE in scripts/cichecks/pins.py to ""'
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
