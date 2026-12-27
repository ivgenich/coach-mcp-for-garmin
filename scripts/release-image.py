#!/usr/bin/env python3
"""The registry questions of .github/workflows/release-image.yml, in one tested place.
Standard library only; it calls `docker` (buildx imagetools, inspect) and never writes to a registry.

  guard        --name IMAGE --version X.Y.Z --digests DIR [--output FILE]
               Never overwrite a published version. IMAGE:X.Y.Z must be absent (exists=false), or hold exactly
               this run's own platform images (exists=true: a re-run after a later step failed). Anything else
               fails: other images under that version, or a registry that does not give a clear answer.
  layers       --name IMAGE --digest sha256:... --image LOCAL
               The pushed image is the tested one: the layers (diff ids) of the locally loaded test image
               LOCAL equal those of the pushed platform image.
  environment  FILE [--warn-only]
               FILE is GitHub's answer to GET /repos/{repo}/environments/release: the environment must exist
               and ask a required reviewer, or the approval gate asks nobody.
  ci-status    FILE --sha SHA
               FILE is GitHub's answer to GET /repos/{repo}/actions/workflows/FILE.yml/runs?head_sha=SHA (ci.yml,
               then local-install.yml): exit 0
               when a CI run on exactly that commit passed, 1 when every CI run on it has ended and none
               passed, 3 while one is still queued or running or none has started yet (the caller waits).

What build-push-action reports as a platform's digest is an index (the image and its attestation manifest)
when provenance or an SBOM is on, and the image manifest itself when they are off; the published index lists
image manifests. Every digest is therefore resolved to its platform image manifest before anything is
compared, whichever of the two it is.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# How a registry says "no such tag" through buildx (containerd's resolver prints "not found" for a 404; the
# registry's own codes are MANIFEST_UNKNOWN and NAME_UNKNOWN). Only these mean the version is free.
NOT_FOUND = re.compile(r"\bnot found\b|manifest[ _]unknown|name[ _]unknown|\b404\b", re.IGNORECASE)
# ... and never when the same answer also carries another failure (a 5xx, a 429, a refusal, a timeout).
NOT_AN_ANSWER = re.compile(
    r"unexpected status|\b5\d\d\b|\b429\b|\b40[13]\b|too many requests|toomanyrequests|"
    r"denied|unauthorized|timeout|timed out|connection|no such host|EOF",
    re.IGNORECASE,
)
TRIES = 4
BACKOFF = (5, 15, 45)
ATTESTATION = "attestation-manifest"


class Problem(Exception):
    """A reason to stop, in words for the run's log."""


def run(cmd: list[str]) -> tuple[int, str, str]:
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    return r.returncode, r.stdout, r.stderr


def clearly_absent(ref: str, stderr: str) -> bool:
    """The registry answered, and the answer is "no such manifest". The reference itself is left out of the
    text first: a digest or a version may hold the digits 404."""
    said = stderr.replace(ref, " ")
    for part in re.split(r"[/:@]", ref):
        if len(part) > 2:
            said = said.replace(part, " ")
    return bool(NOT_FOUND.search(said)) and not NOT_AN_ANSWER.search(said)


def inspect(ref: str, template: str, runner=run, sleep=time.sleep):
    """What `docker buildx imagetools inspect REF --format TEMPLATE` prints, as JSON; None when the registry
    clearly says there is no such manifest. Any other failure is tried again (TRIES in all, with a growing
    pause) and then raised: an unclear answer is never read as "absent"."""
    said = ""
    for attempt in range(TRIES):
        code, out, err = runner(["docker", "buildx", "imagetools", "inspect", ref, "--format", template])
        if code == 0:
            try:
                return json.loads(out)
            except ValueError:
                said = "an answer that is not JSON"
        elif clearly_absent(ref, err):
            return None
        else:
            said = " ".join(err.split())[:300] or f"exit code {code}"
        if attempt + 1 < TRIES:
            print(f"    {ref}: {said}; trying again in {BACKOFF[attempt]} s", flush=True)
            sleep(BACKOFF[attempt])
    raise Problem(f"the registry gave no clear answer for {ref} in {TRIES} tries: {said}")


def manifest(ref: str, runner=run, sleep=time.sleep):
    return inspect(ref, "{{json .Manifest}}", runner, sleep)


def platform_images(doc: dict) -> dict[str, str]:
    """{digest: os/architecture} of the image manifests a manifest document stands for: an index's entries
    without its attestation manifests, or the one manifest itself (its platform is then not in the document)."""
    if "manifests" not in doc:
        return {doc.get("digest", ""): ""}
    found = {}
    for entry in doc["manifests"]:
        platform = entry.get("platform") or {}
        kind = (entry.get("annotations") or {}).get("vnd.docker.reference.type")
        if kind == ATTESTATION or platform.get("os", "unknown") == "unknown":
            continue
        found[entry.get("digest", "")] = f"{platform.get('os')}/{platform.get('architecture')}"
    return found


def platform_image(name: str, digest: str, runner=run, sleep=time.sleep) -> str:
    """The digest of the one platform image manifest that NAME@DIGEST is or holds."""
    doc = manifest(f"{name}@{digest}", runner, sleep)
    if doc is None:
        raise Problem(f"{name}@{digest} is not in the registry: this run's own push is missing")
    images = [d for d in platform_images(doc) if DIGEST.fullmatch(d)]
    if len(images) != 1:
        raise Problem(f"{name}@{digest} holds {len(images)} platform images, expected 1")
    return images[0]


def run_digests(folder: str) -> list[str]:
    """The digests the build jobs wrote down: one empty file per platform, named by the hex digest."""
    try:
        names = sorted(os.listdir(folder))
    except OSError as e:
        raise Problem(f"cannot read {folder}: {e}") from None
    for name in names:
        if not re.fullmatch(r"[0-9a-f]{64}", name):
            raise Problem(f"not a digest: {name}")
    if len(names) != 2:
        raise Problem(f"expected 2 platform digests, found {len(names)}")
    return ["sha256:" + name for name in names]


def guard(name: str, version: str, digests: list[str], runner=run, sleep=time.sleep) -> bool:
    """False when NAME:VERSION is absent and may be created; True when it exists and holds exactly this run's
    platform images. Raises Problem otherwise."""
    existing = manifest(f"{name}:{version}", runner, sleep)
    if existing is None:
        return False
    have = sorted(d for d in platform_images(existing))
    ours = sorted(platform_image(name, digest, runner, sleep) for digest in digests)
    if have != ours:
        raise Problem(
            f"{name}:{version} exists already. A published version is never replaced: release a new "
            f"patch version. (It holds {' '.join(have) or 'no platform image'}; this run built "
            f"{' '.join(ours)}.)"
        )
    return True


def layers(name: str, digest: str, local: str, runner=run, sleep=time.sleep) -> list[str]:
    """The layer diff ids both images share. Raises Problem when the pushed image's differ from the tested
    image's, or either has none."""
    code, out, err = runner(["docker", "inspect", "-f", "{{json .RootFS.Layers}}", local])
    if code != 0:
        raise Problem(f"cannot inspect the tested image {local}: {' '.join(err.split())[:300]}")
    try:
        tested = json.loads(out)
    except ValueError:
        tested = None
    image = platform_image(name, digest, runner, sleep)
    config = inspect(f"{name}@{image}", "{{json .Image}}", runner, sleep)
    if config is None:
        raise Problem(f"{name}@{image} is not in the registry")
    pushed = (config.get("rootfs") or {}).get("diff_ids") if isinstance(config, dict) else None
    if not isinstance(tested, list) or not tested or not isinstance(pushed, list) or not pushed:
        raise Problem(f"no layers to compare: {local} has {tested!r}, {name}@{image} has {pushed!r}")
    if tested != pushed:
        differ = next((i for i, (a, b) in enumerate(zip(tested, pushed)) if a != b), min(len(tested), len(pushed)))
        raise Problem(
            f"the pushed image {name}@{image} is not the tested image {local}: {len(pushed)} layers "
            f"against {len(tested)}, different from layer {differ + 1} on. Nothing of this build is "
            "tagged; run the job again"
        )
    return pushed


def environment_problems(text: str) -> list[str]:
    """Why the GitHub environment "release" does not guard a release: FILE's JSON is not an environment (it
    does not exist: GitHub would create an empty one and ask nobody), or it has no required reviewer."""
    how = (
        'Settings, Environments, New environment "release", with yourself as a required reviewer '
        '(docs/maintenance.md, "Releasing the images")'
    )
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    if not isinstance(doc, dict) or doc.get("name") != "release":
        said = doc.get("message") if isinstance(doc, dict) else None
        return [
            f'the GitHub environment "release" could not be read ({said or "no answer"}): without it nobody '
            f"is asked before the images are published. Create it: {how}"
        ]
    rules = doc.get("protection_rules")
    reviewers = (
        [
            r
            for rule in rules
            if isinstance(rule, dict) and rule.get("type") == "required_reviewers"
            for r in (rule.get("reviewers") or [])
        ]
        if isinstance(rules, list)
        else []
    )
    if not reviewers:
        return [
            f'the GitHub environment "release" has no required reviewer: nobody is asked before the images '
            f"are published. Add one: {how}"
        ]
    return []


CI_PENDING = ("queued", "in_progress", "waiting", "requested", "pending")


def ci_status(text: str, sha: str) -> tuple[int, str]:
    """(exit code, line) for ci-status: 0 a CI run on commit SHA passed, 1 they all ended and none passed,
    3 one is still running or none has started. A run on another commit never counts."""
    try:
        doc = json.loads(text)
    except ValueError:
        doc = None
    found = doc.get("workflow_runs") if isinstance(doc, dict) else None
    if not isinstance(found, list):
        said = doc.get("message") if isinstance(doc, dict) else None
        return 3, f"no answer about CI runs on {sha[:12]} ({said or 'unreadable'}); asking again"
    runs = [r for r in found if isinstance(r, dict) and r.get("head_sha") == sha]
    passed = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") == "success"]
    if passed:
        return 0, f"CI passed on {sha[:12]}: {passed[0].get('html_url', 'run ' + str(passed[0].get('id')))}"
    running = [r for r in runs if r.get("status") in CI_PENDING]
    if running:
        return 3, f"CI is still running on {sha[:12]} ({len(running)} run(s)); waiting"
    if not runs:
        return 3, f"no CI run on {sha[:12]} yet; waiting"
    ends = sorted({str(r.get("conclusion")) for r in runs})
    return 1, (
        f"CI did not pass on {sha[:12]} ({', '.join(ends)} in {len(runs)} run(s)): nothing is published. "
        "Fix the cause, merge to main and tag the new commit"
    )


def main(argv=None, runner=run, sleep=time.sleep) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("guard")
    s.add_argument("--name", required=True)
    s.add_argument("--version", required=True)
    s.add_argument("--digests", required=True)
    s.add_argument("--output")
    s = sub.add_parser("layers")
    s.add_argument("--name", required=True)
    s.add_argument("--digest", required=True)
    s.add_argument("--image", required=True)
    s = sub.add_parser("environment")
    s.add_argument("file")
    s.add_argument("--warn-only", action="store_true")
    s = sub.add_parser("ci-status")
    s.add_argument("file")
    s.add_argument("--sha", required=True)
    args = p.parse_args(argv)
    try:
        if args.cmd == "guard":
            exists = guard(args.name, args.version, run_digests(args.digests), runner, sleep)
            if exists:
                # Only a re-run of the job after a later step failed gets here.
                print(f"{args.name}:{args.version} exists with this run's own platform images; it is kept as it is")
            else:
                print(f"{args.name}:{args.version} is not published yet")
            if args.output:
                with open(args.output, "a", encoding="utf-8") as f:
                    f.write(f"exists={'true' if exists else 'false'}\n")
        elif args.cmd == "layers":
            if not DIGEST.fullmatch(args.digest):
                raise Problem(f"not a digest: {args.digest}")
            same = layers(args.name, args.digest, args.image, runner, sleep)
            print(f"{args.name}@{args.digest} is the tested image {args.image}: the same {len(same)} layers")
        elif args.cmd == "ci-status":
            if not re.fullmatch(r"[0-9a-f]{40}", args.sha):
                raise Problem(f"not a commit sha: {args.sha}")
            try:
                with open(args.file, encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                text = ""
            code, line = ci_status(text, args.sha)
            print(f"::error::{line}" if code == 1 else line)
            return code
        else:
            try:
                with open(args.file, encoding="utf-8") as f:
                    text = f.read()
            except OSError:
                text = ""
            problems = environment_problems(text)
            for problem in problems:
                print(f"::{'warning' if args.warn_only else 'error'}::{problem}")
            if problems and not args.warn_only:
                return 1
            if not problems:
                print('the environment "release" asks a required reviewer')
    except Problem as e:
        print(f"::error::{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
