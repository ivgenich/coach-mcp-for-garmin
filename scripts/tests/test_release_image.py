"""Tests for the published image: .github/workflows/release-image.yml and the composite action it builds and
tests with, .github/actions/build-test-image (what may publish, when, and with which rights), the compose files that run the image by default, the two files that build from source
instead, and scripts/setup.sh's SETUP_SOURCE.

Standard library only; no Docker, no network, no registry. The workflows are read as text, the way
test_ci_compose.py reads ci.yml: nothing here runs them. setup.sh runs against test_setup_script.py's fake docker.
"""

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import test_ci_compose as text
import test_setup_script as setup

WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
RELEASE = os.path.join(WORKFLOWS, "release-image.yml")
ACTION = os.path.join(ROOT, ".github", "actions", "build-test-image", "action.yml")
SCORECARD = os.path.join(WORKFLOWS, "scorecard.yml")
IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"
ON_TAG = "if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
ON_DISPATCH = "if: github.event_name == 'workflow_dispatch'"
PINNED = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")
LOCAL = "./.github/actions/build-test-image"


def read(path):
    return text.read(path)


def load_release_image():
    spec = importlib.util.spec_from_file_location("release_image", os.path.join(ROOT, "scripts", "release-image.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def jobs(path):
    """{job: its lines} of a workflow."""
    return text.blocks(text.section(read(path), "jobs"), 2)


def permissions(lines):
    """{scope: access} of a job's own permissions block."""
    found = text.blocks("\n".join(lines), 4).get("permissions", [])
    return dict(line.strip().split(": ", 1) for line in found)


def steps(lines):
    """A job's steps, each as its text."""
    body = "\n".join(lines).split("\n    steps:\n", 1)
    if len(body) < 2:
        return []
    return ["      - " + part for part in re.split(r"(?m)^      - ", body[1])[1:]]


def action_steps():
    """The composite action's steps, each as its text, indented as a job's step is (keys at 8 spaces)."""
    body = read(ACTION).split("\n  steps:\n", 1)[1]
    parts = re.split(r"(?m)^    - ", body)[1:]
    return [
        "      - " + "\n".join(("  " + line) if line.strip() else line for line in part.split("\n")).lstrip()
        for part in parts
    ]


def build_push_steps():
    """The release's build job: checkout, the composite action, then the login and the push."""
    return steps(jobs(RELEASE)["build-push"])


def uses(path):
    """Every `uses:` of a workflow, with the comment after it."""
    return re.findall(r"(?m)^\s+(?:- )?uses: (.+)$", "\n".join(text.code_lines(read(path))))


class Triggers(unittest.TestCase):
    def test_release_image_runs_on_version_tags_and_by_hand_only(self):
        on = text.blocks(read(RELEASE), 0)["on"]
        self.assertEqual(on, ["  push:", '    tags: ["v*.*.*"]', "  workflow_dispatch:"])

    def test_no_reusable_workflow_and_the_build_action_has_one_user(self):
        """No workflow is called by another: a called workflow's token can only be cut from its caller's, so one
        file shared by the read-only dry run and the writing release could not declare a read-only top-level token
        (OpenSSF Scorecard's Token-Permissions) and still push (1.2.5 lost its images that way). The shared steps
        are a composite action instead, run inside each job with that job's token."""
        users = []
        for name in sorted(os.listdir(WORKFLOWS)):
            code = "\n".join(text.code_lines(read(os.path.join(WORKFLOWS, name))))
            with self.subTest(file=name):
                self.assertNotIn("workflow_call", code)
                self.assertNotRegex(code, r"(?m)^    uses: ")  # no job is a call
                self.assertRegex(read(os.path.join(WORKFLOWS, name)), r"(?m)^permissions:")
            if LOCAL in code:
                users.append(name)
        self.assertEqual(users, ["release-image.yml"])
        release = jobs(RELEASE)
        self.assertEqual(
            [name for name, lines in release.items() if any(line.strip() == "uses: " + LOCAL for line in lines)],
            ["build-test", "build-push"],
        )
        self.assertEqual(sorted(os.listdir(os.path.dirname(os.path.dirname(ACTION)))), ["build-test-image"])

    def test_no_trigger_that_runs_other_peoples_code_with_rights(self):
        for path in (RELEASE, ACTION):
            code = "\n".join(text.code_lines(read(path)))
            for banned in (
                "pull_request",
                "workflow_run",
                "schedule:",
                "branches:",
                "issue_comment",
                "repository_dispatch",
            ):
                with self.subTest(file=os.path.basename(path), banned=banned):
                    self.assertNotIn(banned, code)

    def test_one_publishing_run_at_a_time_and_never_cancelled(self):
        # A constant group for every tag: two releases never race for X.Y and latest. Only a dry run is per ref.
        self.assertEqual(
            text.blocks(read(RELEASE), 0)["concurrency"],
            [
                "  group: ${{ github.event_name == 'push' && 'release-image-publish' || "
                "format('release-image-dry-run-{0}', github.ref) }}",
                "  cancel-in-progress: false",
            ],
        )
        code = "\n".join(text.code_lines(read(RELEASE)))
        self.assertEqual(code.count("concurrency:"), 1)
        self.assertNotIn("cancel-in-progress: true", code)


class Pins(unittest.TestCase):
    def test_every_action_is_pinned_by_sha_with_its_version(self):
        for path in (RELEASE, ACTION):
            found = uses(path)
            self.assertTrue(found)
            for use in found:
                with self.subTest(file=os.path.basename(path), uses=use):
                    if use != LOCAL:
                        self.assertRegex(use, PINNED)

    def test_one_sha_per_action_across_the_workflows(self):
        seen = {}
        for path in [os.path.join(WORKFLOWS, name) for name in sorted(os.listdir(WORKFLOWS))] + [ACTION]:
            for use in uses(path):
                if use != LOCAL:
                    seen.setdefault(use.split("@")[0], set()).add(use)
        for action, pins in sorted(seen.items()):
            with self.subTest(action=action):
                self.assertEqual(len(pins), 1, pins)

    def test_dependabot_reads_the_build_action_too(self):
        dependabot = read(os.path.join(ROOT, ".github", "dependabot.yml"))
        (entry,) = [
            e for e in re.split(r"(?m)^  - package-ecosystem: ", dependabot)[1:] if e.startswith("github-actions\n")
        ]
        self.assertIn('    directories: ["/", "/.github/actions/build-test-image"]\n', entry)

    def test_the_builder_and_the_sbom_scanner_are_pinned_by_version_and_digest(self):
        release, action = read(RELEASE), read(ACTION)
        pin = r"v?\d+\.\d+\.\d+@sha256:[0-9a-f]{64}"
        self.assertRegex(release, r"(?m)^  BUILDKIT_IMAGE: moby/buildkit:" + pin + "$")
        self.assertRegex(release, r"(?m)^  SBOM_SCANNER: docker/buildkit-syft-scanner:" + pin + "$")
        # The one builder of the job (the tested and the pushed builds share it) runs the pinned BuildKit.
        for name in ("build-test", "build-push"):
            with self.subTest(job=name):
                self.assertNotIn("docker/setup-buildx-action@", "\n".join(jobs(RELEASE)[name]))
        self.assertEqual(action.count("docker/setup-buildx-action@"), 1)
        self.assertIn(
            "docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069 # v4.4.1\n"
            "      with:\n        driver-opts: image=${{ inputs.buildkit-image }}\n",
            action,
        )
        for name in ("build-test", "build-push"):
            with self.subTest(job=name):
                self.assertIn("          buildkit-image: ${{ env.BUILDKIT_IMAGE }}", jobs(RELEASE)[name])
        # Every SBOM comes from the pinned scanner; none from BuildKit's default (a moving tag).
        self.assertEqual(re.findall(r"(?m)^\s+sbom: (.+)$", "\n".join(text.code_lines(action))), ["false", "false"])
        self.assertEqual(
            re.findall(r"(?m)^\s+sbom: (.+)$", "\n".join(text.code_lines(release))),
            ["generator=${{ env.SBOM_SCANNER }}", "generator=${{ env.SBOM_SCANNER }}"],
        )
        # No other image reference of the workflow and the action is left to a moving tag.
        for path in (RELEASE, ACTION):
            for ref in re.findall(r"\b(?:moby|docker)/buildkit[\w./-]*:\S+", "\n".join(text.code_lines(read(path)))):
                with self.subTest(ref=ref):
                    self.assertRegex(ref, "@sha256:[0-9a-f]{64}$")
        self.assertIn("BUILDKIT_IMAGE", read(os.path.join(ROOT, "docs", "maintenance.md")))

    def test_the_jobs_that_only_run_imagetools_start_no_moving_builder(self):
        # Security review S7: a bare setup-buildx-action boots BuildKit from moby/buildkit:buildx-stable-1.
        # verify and merge use the docker driver (no container); the build jobs pin the BuildKit image.
        bare = "docker/setup-buildx-action@f87e5991a6d7451dcb8d9637bfbc97413f497069 # v4.4.1"
        self.assertEqual(
            read(RELEASE).count("      - uses: " + bare + "\n        with:\n          driver: docker\n"), 2
        )
        unpinned = []
        for name, lines in jobs(RELEASE).items():
            code = text.code_lines("\n".join(lines))
            for i, line in enumerate(code):
                if "docker/setup-buildx-action@" in line:
                    following = code[i + 1 : i + 3]
                    if not any("driver: docker" in f or "driver-opts: image=" in f for f in following):
                        unpinned.append(name)
        self.assertEqual(unpinned, [])

    def test_the_python_is_ci_ymls(self):
        want = re.findall(r'(?m)^  FULL_PYTHON: "(\d+\.\d+\.\d+)"', read(text.WORKFLOW))
        self.assertEqual(re.findall(r'(?m)^  FULL_PYTHON: "(\d+\.\d+\.\d+)"', read(RELEASE)), want)
        self.assertEqual(len(want), 1)


class Permissions(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs(RELEASE)

    def test_the_jobs(self):
        self.assertEqual(
            list(self.jobs), ["check", "ci-passed", "gate", "build-test", "build-push", "merge", "mcpb", "verify"]
        )

    def test_read_only_by_default(self):
        self.assertRegex(read(RELEASE), r"(?m)^permissions:\n  contents: read\n\n")

    def test_least_privilege_per_job(self):
        want = {
            "check": {"contents": "read", "actions": "read"},
            "ci-passed": {"contents": "read", "actions": "read"},
            "gate": {},
            "build-test": {"contents": "read"},
            "build-push": {"contents": "read", "packages": "write"},
            "merge": {"contents": "read", "packages": "write", "id-token": "write", "attestations": "write"},
            "mcpb": {"contents": "read", "id-token": "write", "attestations": "write"},
            "verify": {"contents": "read", "attestations": "read"},
        }
        for name, lines in self.jobs.items():
            with self.subTest(job=name):
                self.assertEqual(permissions(lines), want[name])
        code = "\n".join(text.code_lines(read(RELEASE)))
        for banned in ("contents: write", "write-all", "actions: write", "pull-requests:", "artifact-metadata"):
            self.assertNotIn(banned, code)

    def test_the_build_action_has_no_token_of_its_own(self):
        """The composite action runs with the token of the job that runs it: read-only in build-test, packages: write
        in build-push. It asks for nothing, is passed no secret and never logs in or pushes."""
        code = "\n".join(text.code_lines(read(ACTION)))
        for banned in ("permissions:", "secrets.", "secrets:", "token", "password", "docker/login-action", "registry"):
            with self.subTest(banned=banned):
                self.assertNotIn(banned, code)
        for name in ("build-test", "build-push"):
            with self.subTest(job=name):
                self.assertNotIn("secrets:", "\n".join(self.jobs[name]))
        self.assertEqual(permissions(self.jobs["build-test"]), {"contents": "read"})
        self.assertEqual(permissions(self.jobs["build-push"]).get("packages"), "write")

    def test_release_image_is_the_only_workflow_that_can_publish(self):
        for name in sorted(os.listdir(WORKFLOWS)):
            code = "\n".join(text.code_lines(read(os.path.join(WORKFLOWS, name))))
            with self.subTest(file=name):
                self.assertEqual("packages: write" in code, name == "release-image.yml")
                # OIDC: the image attestation, Scorecard's results, the MCP Registry (test_registry_entry.py).
                self.assertEqual("id-token: write" in code, name[:-4] in ("release-image", "scorecard", "registry"))
                self.assertEqual("docker/login-action" in code, name == "release-image.yml")

    def test_no_secret_but_the_jobs_own_token(self):
        for path in (RELEASE, ACTION):
            code = "\n".join(text.code_lines(read(path)))
            with self.subTest(file=os.path.basename(path)):
                for banned in ("secrets.", "secret-files", "secret-envs", "--secret", "ssh:"):
                    self.assertNotIn(banned, code)
        self.assertEqual(set(re.findall(r"password: (.+)", read(RELEASE))), {"${{ github.token }}"})

    def test_every_checkout_drops_its_credentials_and_every_job_has_a_time_limit(self):
        for name, lines in jobs(RELEASE).items():
            body = "\n".join(lines)
            with self.subTest(job=name):
                self.assertEqual(body.count("actions/checkout@"), body.count("persist-credentials: false"))
                self.assertEqual("timeout-minutes:" in body, "runs-on:" in body)
        self.assertNotIn("actions/checkout@", read(ACTION))  # the job checks out; the action runs from it
        for name in ("build-test", "build-push"):
            with self.subTest(job=name):
                self.assertIn("timeout-minutes:", "\n".join(self.jobs[name]))
        self.assertIn("actions/checkout@", "\n".join(self.jobs["check"]))

    def test_no_expression_is_pasted_into_a_script(self):
        # A tag or branch name reaches a script as an environment variable only, never as text of the script.
        found = [step for lines in jobs(RELEASE).values() for step in steps(lines)] + action_steps()
        self.assertGreater(len(found), 20)
        for step in found:
            run = step.split("        run:", 1)
            if len(run) == 2:
                with self.subTest(step=step.splitlines()[0]):
                    self.assertNotIn("${{", run[1])


class DryRun(unittest.TestCase):
    """Started by hand, the workflow builds and tests and cannot push."""

    def setUp(self):
        self.jobs = jobs(RELEASE)

    def test_only_the_check_and_the_build_run_by_hand(self):
        for name, lines in self.jobs.items():
            with self.subTest(job=name):
                if name == "check":
                    self.assertFalse([line for line in lines if line.startswith("    if:")])
                elif name == "build-test":
                    self.assertIn("    " + ON_DISPATCH, lines)
                else:
                    self.assertIn("    " + ON_TAG, lines)

    def test_the_dry_run_builds_and_tests_as_the_release_does_with_a_read_only_token(self):
        dry, real = steps(self.jobs["build-test"]), build_push_steps()
        # The dry run is the release's first two steps (checkout, the action with the same inputs) and nothing else.
        self.assertEqual(len(dry), 2)
        self.assertEqual([step.rstrip() for step in dry], [step.rstrip() for step in real[:2]])
        self.assertIn("actions/checkout@", dry[0])
        self.assertIn("        uses: " + LOCAL + "\n", dry[1])
        self.assertEqual(permissions(self.jobs["build-test"]), {"contents": "read"})
        code = "\n".join(self.jobs["build-test"])
        self.assertNotIn("gate", code)  # no approval asked for a run that publishes nothing
        for banned in ("docker/login-action", "push=true", "push: true", "github.token"):
            self.assertNotIn(banned, code)
        matrix = r"runner: (\S+)\n\s+arch: (\S+)"
        self.assertEqual(
            re.findall(matrix, "\n".join(self.jobs["build-test"])),
            re.findall(matrix, "\n".join(self.jobs["build-push"])),
        )
        self.assertEqual(
            re.findall(matrix, "\n".join(self.jobs["build-push"])),
            [("ubuntu-24.04", "amd64"), ("ubuntu-24.04-arm", "arm64")],
        )
        for name in ("build-test", "build-push"):
            with self.subTest(job=name):
                self.assertIn("    runs-on: ${{ matrix.runner }}", self.jobs[name])

    def test_every_input_of_the_action_is_required_and_passed(self):
        inputs = text.blocks(text.section(read(ACTION), "inputs"), 2)
        self.assertEqual(
            list(inputs),
            ["arch", "version", "labels", "python-version", "buildkit-image", "test-image", "test-history-image"],
        )
        for name, lines in inputs.items():
            with self.subTest(input=name):
                self.assertIn("    required: true", lines)
                self.assertNotIn("default:", "\n".join(lines))
        (call,) = [step for step in build_push_steps() if "uses: " + LOCAL in step]
        self.assertEqual(re.findall(r"(?m)^          ([\w-]+):", call.split("        with:\n", 1)[1]), list(inputs))
        self.assertIn("          python-version: ${{ env.FULL_PYTHON }}\n", call)
        self.assertIn("          test-image: ${{ env.TEST_IMAGE }}\n", call)
        self.assertIn("          test-history-image: ${{ env.TEST_HISTORY_IMAGE }}\n", call)
        self.assertIn("          version: ${{ needs.check.outputs.version }}\n", call)

    def test_nothing_before_the_login_touches_the_registry(self):
        found = build_push_steps()
        names = [re.search(r"(?:name: (.+)|uses: (\S+))", step).group(0) for step in found]
        login = next(i for i, step in enumerate(found) if "docker/login-action@" in step)
        self.assertEqual(login, 2, names)  # right after the action: the image under test never runs beside credentials
        before = found[:login] + action_steps()
        for step in before:
            for banned in (
                "push=true",
                "push: true",
                "push-by-digest",
                "ghcr.io",
                "${{ env.IMAGE }}",
                "${{ env.HISTORY_IMAGE }}",
                "${{ env.REGISTRY }}",
                "docker push",
                "--push",
            ):
                with self.subTest(step=step.splitlines()[0], banned=banned):
                    self.assertNotIn(banned, step)
        for step in found + action_steps():
            with self.subTest(step=step.splitlines()[0]):
                self.assertNotIn("        if:", step)  # every step runs: the job itself is the release-only part

    def test_the_tested_images_are_scanned_before_the_login(self):
        """grype scans both tested images after the smoke test, in the action: in the dry run as in the release, and
        before any credential. scripts/ci-checks.py image-scan decides (docs/maintenance.md)."""
        found = action_steps()
        scan = [i for i, step in enumerate(found) if "ci-checks.py image-scan" in step]
        self.assertEqual(len(scan), 1)
        step = found[scan[0]]
        smoke = next(i for i, s in enumerate(found) if "scripts/ci-smoke.sh" in s)
        self.assertLess(smoke, scan[0])
        self.assertEqual(scan[0], len(found) - 1)
        self.assertNotIn("        if:", step)
        self.assertNotIn("${{", step.split("run: |", 1)[1])
        self.assertIn('scripts/ci-tools.sh "$RUNNER_TEMP/bin" grype', step)
        self.assertIn('for image in "$TEST_IMAGE" "$TEST_HISTORY_IMAGE"; do', step)
        self.assertIn('"$RUNNER_TEMP/bin/grype" "docker:$image" --by-cve -o json', step)
        self.assertIn('python -B scripts/ci-checks.py image-scan "$RUNNER_TEMP"/grype-*.json', step)
        self.assertIn('GRYPE_CHECK_FOR_APP_UPDATE: "false"', step)
        for s_ in found:
            if "        run:" in s_:
                with self.subTest(step=s_.splitlines()[0]):
                    self.assertIn("        shell: bash\n", s_)

    def test_ci_scans_the_built_images_and_on_mondays_the_published_ones(self):
        found = steps(jobs(text.WORKFLOW)["smoke"])
        history = next(i for i, s in enumerate(found) if "-t coach-mcp:history ." in s)
        built = [i for i, s in enumerate(found) if '"docker:$image"' in s]
        self.assertEqual(len(built), 1)
        self.assertLess(history, built[0])
        step = found[built[0]]
        self.assertNotIn("        if:", step)
        self.assertIn("for image in coach-mcp-for-garmin:smoke coach-mcp:history; do", step)
        self.assertIn('python -B scripts/ci-checks.py image-scan "$RUNNER_TEMP"/grype-*.json', step)
        published = [s for s in found if '"registry:ghcr.io/ivgenich/$name:latest"' in s]
        self.assertEqual(len(published), 1)
        self.assertIn(
            "if: ${{ !cancelled() && (github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && "
            "github.ref == 'refs/heads/main')) }}",
            published[0],
        )
        self.assertIn("for name in coach-mcp-for-garmin coach-mcp-for-garmin-history; do", published[0])
        self.assertIn('python -B scripts/ci-checks.py image-scan "$RUNNER_TEMP"/published/grype-*.json', published[0])
        self.assertNotIn("login", published[0])
        self.assertIn('cron: "17 5 * * 1"', read(text.WORKFLOW))

    def test_the_tested_builds_are_loaded_never_pushed_and_read_no_cache(self):
        tested = [step for step in action_steps() if "docker/build-push-action@" in step]
        pushed = [step for step in build_push_steps() if "docker/build-push-action@" in step]
        self.assertEqual((len(tested), len(pushed)), (2, 2))
        for step in tested:
            for line in ("no-cache: true", "load: true", "push: false", "provenance: false", "sbom: false"):
                self.assertIn("          " + line + "\n", step)
            self.assertNotIn("outputs:", step)
        self.assertIn("tags: ${{ inputs.test-image }}", tested[0])
        self.assertIn("tags: ${{ inputs.test-history-image }}", tested[1])
        self.assertNotIn("build-args:", tested[0])
        self.assertIn("build-args: HISTORY=1\n", tested[1])
        for step, name in zip(pushed, ("IMAGE", "HISTORY_IMAGE")):
            self.assertIn(
                "outputs: type=image,name=${{ env.%s }},push-by-digest=true,name-canonical=true,push=true\n" % name,
                step,
            )
            for line in ("provenance: mode=max", "sbom: generator=${{ env.SBOM_SCANNER }}"):
                self.assertIn("          " + line + "\n", step)
            self.assertNotIn("tags:", step)  # by digest only: the merge job tags the index
        self.assertNotIn("build-args:", pushed[0])
        self.assertIn("build-args: HISTORY=1\n", pushed[1])
        code = "\n".join(text.code_lines(read(ACTION) + read(RELEASE)))
        for banned in ("cache-from", "cache-to", "type=gha", "type=registry"):
            self.assertNotIn(banned, code)

    def test_the_smoke_test_runs_the_built_images_not_a_new_build(self):
        (step,) = [s for s in action_steps() if "scripts/ci-smoke.sh" in s]
        self.assertIn('SMOKE_BUILD: "0"', step)
        self.assertIn('SMOKE_IMAGE="$TEST_IMAGE" SMOKE_HISTORY_IMAGE="$TEST_HISTORY_IMAGE" scripts/ci-smoke.sh', step)
        # What that script proves of the image: unprivileged processes and the health endpoint.
        smoke = read(os.path.join(ROOT, "scripts", "ci-smoke.sh"))
        self.assertIn('check full/users "$(yes_if test "$got" = "caddy app app")"', smoke)
        self.assertIn("/healthz", smoke)
        self.assertIn('if [ "${SMOKE_BUILD:-1}" != 0 ]; then', smoke)


class ReleaseChecks(unittest.TestCase):
    """What a tag run proves before the owner is asked, and what the gate guards."""

    def setUp(self):
        self.jobs = jobs(RELEASE)
        self.check = "\n".join(self.jobs["check"])

    def test_the_version_check_gets_the_tag(self):
        self.assertIn(
            'python3 -B scripts/ci-checks.py image-tags --tag "$GITHUB_REF_NAME" --output "$GITHUB_OUTPUT"', self.check
        )
        self.assertIn(
            "          RELEASE: ${{ github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v') }}", self.check
        )
        self.assertIn('if [ "$RELEASE" = true ]; then', self.check)
        # The dry run names no tag: scripts/ci-checks.py then gives the version alone, never "latest".
        self.assertIn('python3 -B scripts/ci-checks.py image-tags --output "$GITHUB_OUTPUT"', self.check)
        self.assertIn("      version: ${{ steps.tags.outputs.version }}", self.check)
        self.assertIn("      tags: ${{ steps.tags.outputs.tags }}", self.check)

    def test_a_release_needs_the_environment_with_a_required_reviewer(self):
        # GitHub creates a missing environment empty and asks nobody: the check job reads it first.
        (step,) = [step for step in steps(self.jobs["check"]) if "environments/release" in step]
        self.assertIn("          GH_TOKEN: ${{ github.token }}\n", step)
        self.assertIn(
            'gh api "repos/$GITHUB_REPOSITORY/environments/release" >"$RUNNER_TEMP/environment.json" || true', step
        )
        self.assertIn(
            'if [ "$RELEASE" = true ]; then\n'
            '            python3 -B scripts/release-image.py environment "$RUNNER_TEMP/environment.json"\n'
            "          else\n",
            step,
        )
        self.assertIn('environment "$RUNNER_TEMP/environment.json" --warn-only', step)
        self.assertNotIn("continue-on-error", "\n".join(self.jobs["check"]))
        # The gate, and with it every job that can write, needs the check job.
        self.assertIn("    needs: [check, ci-passed]", self.jobs["gate"])

    def test_the_tag_and_its_commit_carry_a_noreply_identity_in_utc(self):
        # 1.2.4: GitHub's merge stamped a personal address and local time on 1.2.0 and 1.2.3; a tag run refuses it.
        names = [step.splitlines()[0] for step in steps(self.jobs["check"])]
        main = next(i for i, n in enumerate(names) if "The tagged commit is on main" in n)
        identity = next(i for i, n in enumerate(names) if "noreply identity in UTC" in n)
        self.assertEqual(identity, main + 1)
        (step,) = [step for step in steps(self.jobs["check"]) if "noreply identity in UTC" in step]
        self.assertIn("        if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')\n", step)
        self.assertIn('python3 -B scripts/ci-checks.py identity --rev "$GITHUB_SHA" --tag "$GITHUB_REF_NAME"', step)

    def test_the_tagged_commit_must_be_on_main(self):
        self.assertIn("fetch-depth: 0", self.check)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" refs/remotes/origin/main || {', self.check)
        self.assertIn("        " + ON_TAG, self.check)

    def test_the_owner_is_asked_only_after_ci_passed_on_the_tagged_commit(self):
        job = "\n".join(self.jobs["ci-passed"])
        self.assertIn("    needs: check", self.jobs["ci-passed"])
        self.assertIn("for workflow in ci.yml local-install.yml; do", job)
        self.assertIn("actions/workflows/$workflow/runs?head_sha=$GITHUB_SHA", job)
        self.assertIn('release-image.py ci-status --sha "$GITHUB_SHA"', job)
        self.assertNotIn("continue-on-error", job)
        # Only "still running" (3) waits; a failed run (1) or anything else stops the release, and both must pass.
        self.assertIn('if [ "$rc" = 3 ]; then waiting=1; elif [ "$rc" != 0 ]; then exit 1; fi', job)
        self.assertIn('if [ "$waiting" = 0 ]; then exit 0; fi', job)

    def test_only_the_gate_is_in_the_release_environment(self):
        for name, lines in self.jobs.items():
            with self.subTest(job=name):
                self.assertEqual("    environment: release" in lines, name == "gate")
        self.assertIn("    needs: [check, ci-passed]", self.jobs["gate"])

    def test_nothing_that_can_write_a_package_starts_before_the_gate(self):
        writers = [name for name, lines in self.jobs.items() if permissions(lines).get("packages") == "write"]
        self.assertEqual(writers, ["build-push", "merge"])
        for name in writers:
            with self.subTest(job=name):
                (needs,) = [line for line in self.jobs[name] if line.startswith("    needs:")]
                self.assertIn("gate", re.findall(r"[\w-]+", needs.split(":", 1)[1]))
                self.assertIn("check", re.findall(r"[\w-]+", needs.split(":", 1)[1]))
        self.assertIn("    needs: [check, gate, build-push]", self.jobs["merge"])
        self.assertIn("    needs: [check, merge]", self.jobs["verify"])

    def test_the_images_and_their_tags(self):
        merge = "\n".join(self.jobs["merge"])
        self.assertIn("      NAME: " + IMAGE + "${{ matrix.suffix }}", merge)
        self.assertEqual(re.findall(r'suffix: "(.*)"', merge), ["", "-history"])
        self.assertIn("[[ $tag =~ ^([0-9]+\\.[0-9]+(\\.[0-9]+)?|latest)$ ]]", merge)
        release = read(RELEASE)
        self.assertIn("  IMAGE: " + IMAGE + "\n", release)
        self.assertIn("  HISTORY_IMAGE: " + IMAGE + "-history\n", release)

    def merge_steps(self):
        found = steps(self.jobs["merge"])

        def at(needle):
            (i,) = [i for i, step in enumerate(found) if needle in step]
            return i

        return found, at

    def test_a_published_version_is_never_replaced(self):
        found, at = self.merge_steps()
        guard, create = at("release-image.py guard"), at('imagetools create --tag "$NAME:$VERSION"')
        self.assertLess(guard, create)
        self.assertIn("        id: guard\n", found[guard])
        self.assertIn(
            'python3 -B scripts/release-image.py guard --name "$NAME" --version "$VERSION" \\\n'
            '            --digests "$RUNNER_TEMP/digests" --output "$GITHUB_OUTPUT"',
            found[guard],
        )
        for bad in ("|| true", "continue-on-error", "if:"):
            self.assertNotIn(bad, found[guard])
        # An index that exists with this run's own images is kept, not written again.
        self.assertIn("        if: steps.guard.outputs.exists != 'true'\n", found[create])
        self.assertIn('[ "${#sources[@]}" = 2 ]', found[create])
        # Nothing in the job writes X.Y.Z but that one guarded step.
        merge = "\n".join(self.jobs["merge"])
        self.assertEqual(merge.count("imagetools create"), 2)
        self.assertIn('[ "$tag" = "$VERSION" ] && continue', found[at("Put X.Y and latest")])

    def test_the_moving_tags_come_last_on_the_signed_index_and_are_worked_out_after_the_approval(self):
        found, at = self.merge_steps()
        order = [
            at('imagetools create --tag "$NAME:$VERSION"'),
            at("id: index"),
            at("actions/attest@"),
            at("cosign sign"),
            at("cosign verify"),
            at("ci-checks.py image-tags"),
            at("Put X.Y and latest"),
        ]
        self.assertEqual(order, sorted(order))
        self.assertEqual(len(set(order)), len(order))
        create = found[order[0]]
        self.assertEqual(create.count("--tag"), 1)  # the exact version only
        self.assertNotIn("TAGS", create)
        verify = found[at("cosign verify")]
        self.assertIn('--certificate-identity "$GITHUB_SERVER_URL/$WORKFLOW_PATH@$GITHUB_REF" \\', verify)
        self.assertIn('--certificate-github-workflow-sha "$GITHUB_SHA" >/dev/null', verify)
        self.assertIn('gh attestation verify "oci://$NAME@$DIGEST" --repo "$GITHUB_REPOSITORY" \\', verify)
        # The tags: from this job's own checkout of every tag, never the check job's answer from before the gate.
        merge = "\n".join(self.jobs["merge"])
        self.assertNotIn("needs.check.outputs.tags", merge)
        self.assertIn("          fetch-depth: 0\n", found[at("actions/checkout@")])
        self.assertIn(
            'run: python3 -B scripts/ci-checks.py image-tags --tag "$GITHUB_REF_NAME" --output "$GITHUB_OUTPUT"',
            found[at("ci-checks.py image-tags")],
        )
        tag = found[at("Put X.Y and latest")]
        self.assertIn("          TAGS: ${{ steps.tags.outputs.tags }}\n", tag)
        self.assertIn('docker buildx imagetools create "${args[@]}" "$NAME@$DIGEST"', tag)
        self.assertIn('[ "$got" = "$DIGEST" ]', tag)
        self.assertNotIn("--annotation", tag)  # an annotation would make a new, unsigned index

    def test_the_pushed_image_is_the_tested_image(self):
        found = build_push_steps()
        (i,) = [i for i, step in enumerate(found) if "release-image.py layers" in step]
        (keep,) = [j for j, step in enumerate(found) if "Write the two digests down" in step]
        pushes = [j for j, step in enumerate(found) if "push-by-digest=true" in step]
        self.assertTrue(max(pushes) < i < keep)
        self.assertIn('layers --name "$IMAGE" --digest "$SERVER_DIGEST" --image "$TEST_IMAGE"', found[i])
        self.assertIn(
            'layers --name "$HISTORY_IMAGE" --digest "$HISTORY_DIGEST" \\\n            --image "$TEST_HISTORY_IMAGE"',
            found[i],
        )

    def test_the_index_holds_both_platforms(self):
        merge = "\n".join(self.jobs["merge"])
        self.assertIn('[ "$platforms" = "linux/amd64 linux/arm64" ]', merge)

    def test_the_release_file_is_the_signed_provenance_bundle_kept_after_the_tags(self):
        """The GitHub Release gets one file per image: the Sigstore bundle of the index's provenance. Releases are
        immutable once published, so the run keeps it as an artifact for the owner to attach. OpenSSF Scorecard's
        Signed-Releases check counts only releases with files, and a name ending .sigstore.json as signed."""
        found, at = self.merge_steps()
        self.assertIn("        id: attest\n", found[at("actions/attest@")])
        keep, upload = at("Keep the provenance bundle"), at("actions/upload-artifact@")
        # Last, after X.Y and latest: an artifact upload that fails never holds a release back.
        self.assertEqual([keep, upload], [len(found) - 2, len(found) - 1])
        self.assertLess(at("Put X.Y and latest"), keep)
        self.assertIn("          BUNDLE: ${{ steps.attest.outputs.bundle-path }}\n", found[keep])
        self.assertIn(
            'cp "$BUNDLE" "$RUNNER_TEMP/release-files/${NAME##*/}-$VERSION.provenance.sigstore.json"', found[keep]
        )
        for line in (
            "name: release-files${{ matrix.suffix }}",
            "path: ${{ runner.temp }}/release-files/",
            "if-no-files-found: error",
        ):
            self.assertIn("          " + line + "\n", found[upload])
        # The verify job, with no login, checks that file against the pulled image, this workflow and this tag.
        vsteps = steps(self.jobs["verify"])
        (download,) = [i for i, step in enumerate(vsteps) if "actions/download-artifact@" in step]
        self.assertIn("          name: release-files${{ matrix.suffix }}\n", vsteps[download])
        check = vsteps[download + 1]
        self.assertIn('file="$RUNNER_TEMP/release-files/${NAME##*/}-$VERSION.provenance.sigstore.json"', check)
        self.assertIn(
            'gh attestation verify "oci://$NAME@$DIGEST" --bundle "$file" --repo "$GITHUB_REPOSITORY" \\\n'
            '            --signer-workflow "$WORKFLOW_PATH" --source-ref "$GITHUB_REF" --deny-self-hosted-runners',
            check,
        )

    def test_the_mcpb_is_built_after_the_gate_checked_against_server_json_and_attested(self):
        """The Claude Desktop bundle: after the owner's approval, built from the tagged commit with the hash
        server.json carries, attested, its provenance bundle checked, and kept as release files."""
        job = self.jobs["mcpb"]
        self.assertIn("    needs: [check, gate]", job)
        self.assertIn("    " + ON_TAG, job)
        found = steps(job)
        at = lambda text: next(i for i, step in enumerate(found) if text in step)  # noqa: E731
        build, attest = at("build-mcpb.py"), at("actions/attest@")
        keep, upload = at("Keep the provenance bundle"), at("actions/upload-artifact@")
        self.assertEqual([build, attest, keep, upload], [1, 2, 3, 4])
        self.assertIn(
            'python3 -B scripts/build-mcpb.py --ref "$GITHUB_SHA" --out "$RUNNER_TEMP/release-files" '
            "--check-server-json",
            found[build],
        )
        self.assertIn("sha256sum -c coach-mcp-for-garmin.mcpb.sha256", found[build])
        self.assertIn(
            "          subject-path: ${{ runner.temp }}/release-files/coach-mcp-for-garmin.mcpb\n", found[attest]
        )
        self.assertIn('file="$RUNNER_TEMP/release-files/coach-mcp-for-garmin-$VERSION.mcpb.sigstore.json"', found[keep])
        self.assertIn('--bundle "$file"', found[keep])
        self.assertIn("--deny-self-hosted-runners", found[keep])
        for line in (
            "name: release-files-mcpb",
            "path: ${{ runner.temp }}/release-files/",
            "if-no-files-found: error",
        ):
            self.assertIn("          " + line + "\n", found[upload])

    def test_attestation_and_signature_are_on_the_digest(self):
        found = steps(self.jobs["merge"])
        (attest,) = [step for step in found if "actions/attest@" in step]
        for line in (
            "subject-name: ${{ env.NAME }}",
            "subject-digest: ${{ steps.index.outputs.digest }}",
            "push-to-registry: true",
        ):
            self.assertIn("          " + line + "\n", attest)
        merge = "\n".join(self.jobs["merge"])
        self.assertEqual(re.findall(r"cosign sign .*", merge), ['cosign sign --yes "$NAME@$DIGEST"'])
        self.assertEqual(len(re.findall(r"cosign verify .*", merge)), 1)
        self.assertIn("[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]", merge)
        self.assertIn("org.opencontainers.image.source", merge)

    def test_the_labels(self):
        release = read(RELEASE)
        self.assertFalse(text.blocks(text.section(release, "env"), 2))
        body = release.split("  LABELS: |-\n", 1)[1].split("\n\n", 1)[0]
        got = dict(line.strip().split("=", 1) for line in body.splitlines())
        self.assertEqual(got["org.opencontainers.image.source"], "${{ github.server_url }}/${{ github.repository }}")
        self.assertNotIn("org.opencontainers.image.version", got)  # a job's value: needs.check.outputs.version
        self.assertEqual(got["org.opencontainers.image.revision"], "${{ github.sha }}")
        self.assertEqual(got["org.opencontainers.image.licenses"], "MIT")
        # The MCP Registry checks this label against server.json's name before it lists the image.
        with open(os.path.join(ROOT, "server.json"), encoding="utf-8") as f:
            self.assertEqual(got["io.modelcontextprotocol.server.name"], json.load(f)["name"])
        self.assertTrue(read(os.path.join(ROOT, "LICENSE")).startswith("MIT License"))
        # The same labels and the version on every build: the two calls of the action and the two pushes.
        full = (
            "          labels: |\n            ${{ env.LABELS }}\n"
            "            org.opencontainers.image.version=${{ needs.check.outputs.version }}\n"
        )
        self.assertEqual(release.count(full), 4)
        builds = "\n".join(self.jobs["build-test"] + self.jobs["build-push"])
        self.assertEqual(builds.count("labels:"), 4)
        action = read(ACTION)
        self.assertEqual(action.count("labels: ${{ inputs.labels }}"), 2)
        # Checked on the built images before the login, and again on the pulled one.
        self.assertIn('want="linux/$ARCH|$GITHUB_SERVER_URL/$GITHUB_REPOSITORY|$VERSION|$GITHUB_SHA|MIT"', action)
        self.assertIn('[ "$baked" = "$VERSION" ]', action)
        self.assertIn(
            'want="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY|$VERSION|$GITHUB_SHA|MIT"', "\n".join(self.jobs["verify"])
        )

    def test_verify_has_no_login_and_names_this_workflow_and_tag_exactly(self):
        verify = "\n".join(self.jobs["verify"])
        self.assertNotIn("docker/login-action", verify)
        self.assertIn('docker pull --quiet "$NAME:$VERSION"', verify)
        self.assertIn("      WORKFLOW_PATH: ${{ github.repository }}/.github/workflows/release-image.yml", verify)
        for line in (
            'cosign verify "$NAME@$DIGEST" \\',
            '--certificate-identity "$GITHUB_SERVER_URL/$WORKFLOW_PATH@$GITHUB_REF" \\',
            "--certificate-oidc-issuer https://token.actions.githubusercontent.com \\",
            '--certificate-github-workflow-sha "$GITHUB_SHA" >/dev/null',
            'gh attestation verify "oci://$NAME@$DIGEST" --repo "$GITHUB_REPOSITORY" \\',
            '--signer-workflow "$WORKFLOW_PATH" --source-ref "$GITHUB_REF" --deny-self-hosted-runners',
        ):
            self.assertIn(line, verify)
        self.assertNotIn("certificate-identity-regexp", verify)


H = "sha256:" + "%064x"
AMD_INDEX, ARM_INDEX, AMD, ARM, AMD_ATT, OTHER, TOP = (H % n for n in (1, 2, 11, 12, 21, 99, 100))
NAME = IMAGE


def index(digest, *entries):
    return {
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "digest": digest,
        "manifests": [
            {
                "digest": d,
                "platform": {"os": o, "architecture": a},
                **({"annotations": {"vnd.docker.reference.type": "attestation-manifest"}} if o == "unknown" else {}),
            }
            for d, o, a in entries
        ],
    }


class Each(list):
    """Answers taken one per call; the last one stays."""


class FakeRegistry:
    """Answers `docker buildx imagetools inspect` and `docker inspect` from a table: {reference: JSON, or an
    (exit code, stderr) pair, or an Each of such answers}."""

    def __init__(self, table):
        self.table, self.calls, self.slept = dict(table), [], []

    def run(self, cmd):
        ref = cmd[4] if cmd[:4] == ["docker", "buildx", "imagetools", "inspect"] else cmd[-1]
        self.calls.append(ref + (" " + cmd[6] if "{{json .Image}}" in cmd else ""))
        answer = self.table.get(self.calls[-1], (1, f"ERROR: {ref}: not found"))
        if isinstance(answer, Each):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if isinstance(answer, tuple):
            return answer[0], "", answer[1]
        return 0, json.dumps(answer), ""


class ReleaseImageScript(unittest.TestCase):
    """scripts/release-image.py: the never-overwrite guard, the tested-image check and the environment check."""

    def setUp(self):
        self.ri = load_release_image()
        # What a platform's build reports with provenance on: an index of the image and its attestation.
        self.pushed = {
            f"{NAME}@{AMD_INDEX}": index(AMD_INDEX, (AMD, "linux", "amd64"), (AMD_ATT, "unknown", "unknown")),
            f"{NAME}@{ARM_INDEX}": index(ARM_INDEX, (ARM, "linux", "arm64"), (H % 22, "unknown", "unknown")),
            f"{NAME}@{AMD}": {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": AMD},
            f"{NAME}@{ARM}": {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": ARM},
        }
        # The published index lists the image manifests (and the attestation manifests), never those indexes.
        self.published = index(
            TOP,
            (AMD, "linux", "amd64"),
            (ARM, "linux", "arm64"),
            (AMD_ATT, "unknown", "unknown"),
            (H % 22, "unknown", "unknown"),
        )

    def guard(self, table, digests=(AMD_INDEX, ARM_INDEX)):
        reg = FakeRegistry({**self.pushed, **table})
        with contextlib.redirect_stdout(io.StringIO()):  # the "trying again" lines
            return self.ri.guard(NAME, "1.2.2", list(digests), reg.run, reg.slept.append), reg

    def test_a_version_that_is_not_published_may_be_created(self):
        for said in (
            "ERROR: ghcr.io/ivgenich/coach-mcp-for-garmin:1.2.2: not found",
            "ERROR: failed to resolve: MANIFEST_UNKNOWN: manifest unknown",
            "ERROR: unexpected response: name unknown",
            "ERROR: 404 Not Found",
        ):
            with self.subTest(said=said):
                exists, reg = self.guard({f"{NAME}:1.2.2": (1, said)})
                self.assertIs(exists, False)
                self.assertEqual(reg.slept, [])

    def test_a_rerun_with_this_runs_own_images_goes_on(self):
        # M1: the run's digests are per-platform indexes; the published index lists their image manifests.
        exists, _ = self.guard({f"{NAME}:1.2.2": self.published})
        self.assertIs(exists, True)
        # ... and the same when the build reported the image manifests themselves (provenance off).
        exists, _ = self.guard({f"{NAME}:1.2.2": self.published}, digests=(AMD, ARM))
        self.assertIs(exists, True)

    def test_other_images_under_the_version_are_refused(self):
        for published in (
            index(TOP, (AMD, "linux", "amd64"), (OTHER, "linux", "arm64")),
            index(TOP, (AMD, "linux", "amd64")),
            index(TOP, (AMD, "linux", "amd64"), (ARM, "linux", "arm64"), (OTHER, "linux", "riscv64")),
            {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": AMD},
        ):
            with self.subTest(published=published), self.assertRaises(self.ri.Problem) as caught:
                self.guard({f"{NAME}:1.2.2": published})
            self.assertIn("A published version is never replaced", str(caught.exception))

    def test_a_registry_error_is_tried_again_and_then_fails_closed(self):
        # M2: a 500 or a 429 is not "the version is free".
        for said in (
            "ERROR: unexpected status from HEAD request to https://ghcr.io/v2/x/manifests/1.2.2: "
            "500 Internal Server Error",
            "ERROR: unexpected status from HEAD request to https://ghcr.io/v2/x/manifests/1.2.2: 429 Too Many Requests",
            "ERROR: denied: denied",
            "ERROR: i/o timeout",
            "",
            "ERROR: 503 Service Unavailable: upstream not found",
        ):
            with self.subTest(said=said):
                with self.assertRaises(self.ri.Problem) as caught:
                    self.guard({f"{NAME}:1.2.2": (1, said)})
                self.assertIn("no clear answer", str(caught.exception))
        reg = FakeRegistry({f"{NAME}:1.2.2": (1, "ERROR: 500 Internal Server Error")})
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.ri.Problem):
            self.ri.guard(NAME, "1.2.2", [AMD_INDEX, ARM_INDEX], reg.run, reg.slept.append)
        self.assertEqual(len(reg.calls), 4)
        self.assertEqual(reg.slept, [5, 15, 45])

    def test_an_error_that_passes_is_read_as_the_answer_that_follows(self):
        exists, reg = self.guard({f"{NAME}:1.2.2": Each([(1, "ERROR: 502 Bad Gateway"), self.published])})
        self.assertIs(exists, True)
        self.assertEqual(reg.slept, [5])
        exists, reg = self.guard(
            {f"{NAME}:1.2.2": Each([(1, "ERROR: 429 Too Many Requests"), (1, "ERROR: x: not found")])}
        )
        self.assertIs(exists, False)

    def test_the_digits_404_in_a_reference_are_not_an_answer(self):
        version = "1.404.0"
        reg = FakeRegistry({f"{NAME}:{version}": (1, f"ERROR: failed to do request: Head {NAME}:{version}: EOF")})
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(self.ri.Problem):
            self.ri.guard(NAME, version, [AMD_INDEX, ARM_INDEX], reg.run, reg.slept.append)
        self.assertFalse(self.ri.clearly_absent(f"{NAME}@{H % 0x404}", f"ERROR: {NAME}@{H % 0x404}: broken pipe"))

    def test_a_run_digest_that_is_missing_or_holds_two_platforms_stops_the_guard(self):
        with self.assertRaises(self.ri.Problem) as caught:
            self.guard({f"{NAME}:1.2.2": self.published, f"{NAME}@{ARM_INDEX}": (1, "ERROR: not found")})
        self.assertIn("this run's own push is missing", str(caught.exception))
        with self.assertRaises(self.ri.Problem) as caught:
            self.guard({f"{NAME}:1.2.2": self.published, f"{NAME}@{ARM_INDEX}": self.published})
        self.assertIn("holds 2 platform images", str(caught.exception))

    def test_the_command_reads_the_digest_files_and_writes_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            digests, out = os.path.join(tmp, "digests"), os.path.join(tmp, "out")
            os.mkdir(digests)
            argv = ["guard", "--name", NAME, "--version", "1.2.2", "--digests", digests, "--output", out]
            reg = FakeRegistry({**self.pushed, f"{NAME}:1.2.2": self.published})
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertEqual(self.ri.main(argv, reg.run, reg.slept.append), 1)  # no digest at all
                for digest in (AMD_INDEX, ARM_INDEX):
                    open(os.path.join(digests, digest[7:]), "w").close()
                self.assertEqual(self.ri.main(argv, reg.run, reg.slept.append), 0)
                open(os.path.join(digests, "latest"), "w").close()
                self.assertEqual(self.ri.main(argv, reg.run, reg.slept.append), 1)
            self.assertIn("::error::expected 2 platform digests, found 0", said.getvalue())
            self.assertIn("::error::not a digest: latest", said.getvalue())
            with open(out, encoding="utf-8") as f:
                self.assertEqual(f.read(), "exists=true\n")

    def layers(self, tested, pushed, digest=AMD_INDEX):
        reg = FakeRegistry(
            {
                **self.pushed,
                "local:test": tested,
                f"{NAME}@{AMD} {{{{json .Image}}}}": {"rootfs": {"type": "layers", "diff_ids": pushed}},
            }
        )
        return self.ri.layers(NAME, digest, "local:test", reg.run, reg.slept.append)

    def test_the_pushed_image_must_have_the_tested_images_layers(self):
        same = [H % 31, H % 32, H % 33]
        self.assertEqual(self.layers(same, list(same)), same)
        self.assertEqual(self.layers(same, list(same), digest=AMD), same)
        for tested, pushed in ((same, same[:2]), (same, same[:2] + [H % 34]), (same[:2], same), (same, same[::-1])):
            with self.subTest(pushed=pushed), self.assertRaises(self.ri.Problem) as caught:
                self.layers(tested, pushed)
            self.assertIn("is not the tested image local:test", str(caught.exception))
        for tested, pushed in (([], []), (same, None), (None, same)):
            with self.subTest(tested=tested, pushed=pushed), self.assertRaises(self.ri.Problem) as caught:
                self.layers(tested, pushed)
            self.assertIn("no layers to compare", str(caught.exception))

    def test_the_release_environment_must_exist_and_ask_a_reviewer(self):
        problems = self.ri.environment_problems
        good = {
            "name": "release",
            "protection_rules": [
                {"type": "branch_policy"},
                {"type": "required_reviewers", "reviewers": [{"type": "User"}]},
            ],
        }
        self.assertEqual(problems(json.dumps(good)), [])
        missing = '{"message":"Not Found","documentation_url":"https://docs.github.com/rest","status":"404"}'
        for text_, want in (
            (missing, "could not be read (Not Found)"),
            ("", "could not be read (no answer)"),
            ("[]", "could not be read"),
            ('{"name": "production"}', "could not be read"),
            ('{"name": "release"}', "has no required reviewer"),
            ('{"name": "release", "protection_rules": []}', "has no required reviewer"),
            (
                '{"name": "release", "protection_rules": [{"type": "wait_timer", "wait_timer": 5}]}',
                "has no required reviewer",
            ),
            (
                '{"name": "release", "protection_rules": [{"type": "required_reviewers", "reviewers": []}]}',
                "has no required reviewer",
            ),
        ):
            with self.subTest(text=text_):
                (problem,) = problems(text_)
                self.assertIn(want, problem)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "environment.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write(missing)
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertEqual(self.ri.main(["environment", path]), 1)
                self.assertEqual(self.ri.main(["environment", path, "--warn-only"]), 0)
                self.assertEqual(self.ri.main(["environment", os.path.join(tmp, "none")]), 1)
            self.assertIn("::error::the GitHub environment", said.getvalue())
            self.assertIn("::warning::the GitHub environment", said.getvalue())


class Scorecard(unittest.TestCase):
    """scorecard.yml: OpenSSF Scorecard on main, the one other workflow with id-token: write. publish_results
    makes scorecard-action refuse a job that is not shaped like ossf's example, so the shape is held here."""

    ALLOWED = (
        "actions/checkout",
        "ossf/scorecard-action",
        "actions/upload-artifact",
        "github/codeql-action/upload-sarif",
    )

    def setUp(self):
        self.text = read(SCORECARD)
        self.top = text.blocks(self.text, 0)
        self.jobs = jobs(SCORECARD)

    def test_it_runs_weekly_on_pushes_to_main_and_on_branch_protection_changes_only(self):
        self.assertEqual(
            self.top["on"],
            [
                "  branch_protection_rule:",
                "  schedule:",
                '    - cron: "15 14 * * 0"',
                "  push:",
                "    branches: [main]",
            ],
        )

    def test_no_rights_env_or_defaults_at_the_top(self):
        self.assertRegex(self.text, r"(?m)^permissions: \{\}$")
        code = text.code_lines(self.text)
        self.assertEqual(
            [line for line in code if re.match(r"^\S", line)],
            ["name: Scorecard", "on:", "permissions: {}", "concurrency:", "jobs:"],
        )

    def test_one_job_on_the_default_branch_with_exactly_its_two_rights(self):
        self.assertEqual(list(self.jobs), ["analysis"])
        lines = self.jobs["analysis"]
        self.assertEqual(permissions(lines), {"security-events": "write", "id-token": "write"})
        self.assertIn("    if: github.event.repository.default_branch == github.ref_name", lines)
        body = "\n".join(lines)
        self.assertIn("timeout-minutes:", body)
        self.assertNotIn("env:", body)
        self.assertNotIn("run:", body)  # publish_results allows no step of our own

    def test_only_the_four_allowed_actions_each_pinned_by_sha(self):
        found = uses(SCORECARD)
        self.assertEqual([use.split("@")[0] for use in found], list(self.ALLOWED))
        for use in found:
            with self.subTest(uses=use):
                self.assertRegex(use, r"^[\w.-]+/[\w.-]+(/[\w.-]+)?@[0-9a-f]{40} # v\d+\.\d+\.\d+$")

    def test_the_checkout_drops_its_credentials_and_the_results_are_published(self):
        body = "\n".join(self.jobs["analysis"])
        self.assertEqual(body.count("actions/checkout@"), body.count("persist-credentials: false"))
        self.assertIn("publish_results: true", body)
        self.assertIn("results_format: sarif", body)
        self.assertIn("sarif_file: results.sarif", body)


class ComposeDefault(unittest.TestCase):
    """compose.yaml and compose.history.yaml run the published images, pinned to one version; the build files
    are the only place a build is named."""

    def services(self, name):
        return text.blocks(text.section(read(os.path.join(ROOT, name)), "services"), 2)

    def test_the_default_is_the_published_image_at_one_exact_version(self):
        app = self.services("compose.yaml")["app"]
        (image,) = [line.strip() for line in app if line.strip().startswith("image:")]
        m = re.fullmatch(r"image: \$\{COACH_IMAGE:-" + re.escape(IMAGE) + r":(\d+\.\d+\.\d+)\}", image)
        self.assertTrue(m, image)
        history = read(os.path.join(ROOT, "compose.history.yaml"))
        self.assertIn(
            "x-history-image: &history-image ${COACH_HISTORY_IMAGE:-" + IMAGE + "-history:" + m.group(1) + "}\n",
            history,
        )
        services = self.services("compose.history.yaml")
        for name in ("app", "worker", "scheduler"):
            with self.subTest(service=name):
                self.assertIn("    image: *history-image", services[name])

    def test_no_latest_and_no_build_in_the_default_files(self):
        for name in ("compose.yaml", "compose.history.yaml", "compose.caddy.yaml"):
            code = "\n".join(text.code_lines(read(os.path.join(ROOT, name))))
            with self.subTest(file=name):
                self.assertNotIn("build:", code)
                self.assertNotIn("latest", code)
                self.assertNotIn("pull_policy", code)

    def test_every_image_of_the_default_files_is_pinned(self):
        for name in ("compose.yaml", "compose.history.yaml", "compose.caddy.yaml"):
            for image in re.findall(
                r"(?m)^\s+image: (\S+)$", "\n".join(text.code_lines(read(os.path.join(ROOT, name))))
            ):
                with self.subTest(file=name, image=image):
                    if image == "*history-image" or "COACH_IMAGE" in image:
                        continue
                    self.assertRegex(image, r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")

    def test_the_build_files_only_swap_the_image_for_a_build(self):
        build = self.services("compose.build.yaml")
        self.assertEqual(build, {"app": ["    image: !reset null", "    build: ."]})
        history = self.services("compose.history-build.yaml")
        self.assertEqual(
            history,
            {name: ["    image: !reset null", "    build: *history-build"] for name in ("app", "worker", "scheduler")},
        )
        self.assertIn(
            "x-history-build: &history-build\n  context: .\n  args:\n",
            read(os.path.join(ROOT, "compose.history-build.yaml")),
        )
        self.assertIn('    HISTORY: "1"\n', read(os.path.join(ROOT, "compose.history-build.yaml")))
        for name in ("compose.build.yaml", "compose.history-build.yaml"):
            self.assertEqual(
                list(text.blocks("\n".join(text.code_lines(read(os.path.join(ROOT, name)))), 0))[-1], "services"
            )

    def test_the_compose_path_test_builds_from_source(self):
        script = read(text.SCRIPT)
        self.assertIn('-f compose.yaml -f "$OVERRIDE" -f compose.build.yaml "$@"; }', script)
        self.assertIn(
            '-f compose.yaml -f compose.caddy.yaml -f "$DOMAIN_OVERRIDE" -f compose.build.yaml "$@"; }', script
        )
        self.assertIn('-f compose.history.yaml -f "$HISTORY_OVERRIDE" -f compose.history-build.yaml "$@"; }', script)
        # The smoke test runs compose.yaml itself with the built image in the published one's place, never pulled.
        smoke = read(os.path.join(ROOT, "scripts", "ci-smoke.sh"))
        self.assertIn(
            'printf \'services:\\n  app:\\n    image: %s\\n    pull_policy: never\\n\' "$IMAGE" >"$CD/smoke.yaml"',
            smoke,
        )

    def test_env_example_documents_the_two_names_and_sets_neither(self):
        example = read(os.path.join(ROOT, ".env.example"))
        for name in ("COACH_IMAGE", "COACH_HISTORY_IMAGE"):
            with self.subTest(name=name):
                self.assertRegex(example, r"(?m)^# " + name + r"=")
                self.assertNotRegex(example, r"(?m)^" + name + r"=")


class ImageContents(unittest.TestCase):
    """The lab and its MLflow runs never reach the image, whichever way it is built."""

    def test_the_build_context_leaves_out_the_lab_the_runs_and_the_local_files(self):
        for name in (".dockerignore", ".railwayignore"):
            lines = [line.strip() for line in read(os.path.join(ROOT, name)).splitlines()]
            with self.subTest(file=name):
                for pattern in ("lab/", "**/mlruns/", ".claude/", "evals/"):
                    self.assertIn(pattern, lines)
        lines = [line.strip() for line in read(os.path.join(ROOT, ".dockerignore")).splitlines()]
        for pattern in (
            ".env*",
            "**/*.env",
            "tokens/",
            "backups/",
            ".git",
            "docs/",
            "scripts/",
            "compose.yaml",
            "compose.caddy.yaml",
            "compose.history.yaml",
            "compose.build.yaml",
            "compose.history-build.yaml",
        ):
            self.assertIn(pattern, lines)

    def test_the_dockerfile_copies_named_paths_only(self):
        copies = re.findall(r"(?m)^COPY (?:--from=\S+ )?(\S+) \S+$", read(text.DOCKERFILE))
        self.assertTrue(copies)
        for source in copies:
            with self.subTest(source=source):
                self.assertNotIn(source, (".", "./", "*"))
                self.assertFalse(source.startswith(("lab", "evals", "scripts", "docs")), source)
        self.assertNotRegex(read(text.DOCKERFILE), r"(?m)^ADD ")


@unittest.skipUnless(setup.BASH, "needs bash on PATH")
class SetupSource(unittest.TestCase):
    """scripts/setup.sh: the published image by default; SETUP_SOURCE=build adds the build file to COMPOSE_FILE."""

    maxDiff = None
    HISTORY_UP = setup.SetupScript.HISTORY_UP
    OBTAINED = setup.SetupScript.OBTAINED
    check = setup.SetupScript.check
    install = setup.SetupScript.install
    domain = setup.SetupScript.domain
    history = setup.SetupScript.history
    git = setup.SetupScript.git
    make_clone = setup.SetupScript.make_clone

    def setUp(self):
        self.box = setup.Sandbox()
        self.addCleanup(self.box.close)
        self.key = setup.fake_key()
        self.token = setup.fake_token()
        self.answers = {
            "SETUP_NONINTERACTIVE": "1",
            "SETUP_HOST": setup.HOST,
            "SETUP_AUTH": "key",
            "SETUP_TZ": "Europe/London",
            "SETUP_KEY": self.key,
            "SETUP_TUNNEL_TOKEN": self.token,
        }

    def values(self):
        return setup.env_values(self.box.path(".env"))

    def test_a_fresh_install_runs_the_published_image(self):
        rc, out, log = self.install()
        self.check(rc == 0, out, log)
        self.assertNotIn("COMPOSE_FILE", self.values())
        self.assertNotIn("COACH_IMAGE", self.values())
        self.assertIn("The image this release published, by its exact version (compose.yaml)", out)
        self.assertIn("Pull the published image and start", out)
        self.assertIn("docker compose up -d --build --remove-orphans", log)
        # setup.sh itself names no registry and pulls nothing by name: compose.yaml holds the one reference.
        self.assertNotIn("ghcr.io", out + log)

    def test_build_writes_the_build_file_for_each_choice(self):
        rc, out, log = self.install(SETUP_SOURCE="build")
        self.check(rc == 0, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.build.yaml")
        self.assertIn("Built from this checkout (COMPOSE_FILE adds compose.build.yaml)", out)
        self.assertIn("Build and start (docker compose up -d --build", out)
        self.assertIn("docker compose up -d --build --remove-orphans", log)

    def test_build_with_a_domain_and_with_history(self):
        rc, out, log = self.box.run(self.domain(SETUP_SOURCE="build"))
        self.check(rc == 0, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.caddy.yaml:compose.build.yaml")
        rc, out, log = self.box.run(dict(self.domain(SETUP_HISTORY="yes"), **self.HISTORY_UP))
        self.check(rc == 0, out, log)  # no SETUP_SOURCE: the re-run keeps the build
        self.assertEqual(
            self.values()["COMPOSE_FILE"],
            "compose.yaml:compose.caddy.yaml:compose.history.yaml:compose.history-build.yaml",
        )
        self.assertIn("Built from this checkout (COMPOSE_FILE adds compose.history-build.yaml)", out)

    def test_history_swaps_the_build_file_and_back(self):
        rc, out, log = self.history(SETUP_SOURCE="build")
        self.check(rc == 0, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.history.yaml:compose.history-build.yaml")
        rc, out, log = self.install(SETUP_HISTORY="no")
        self.check(rc == 0, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.build.yaml")

    def test_a_rerun_keeps_the_source_and_setup_source_switches_it(self):
        self.check(self.install(SETUP_SOURCE="build")[0] == 0, "")
        before = self.values()
        rc, out, log = self.install()
        self.check(rc == 0, out, log)
        self.assertEqual(self.values(), before)
        rc, out, log = self.install(SETUP_SOURCE="image")
        self.check(rc == 0, out, log)
        after = self.values()
        self.assertNotIn("COMPOSE_FILE", after)
        self.assertEqual({k: v for k, v in before.items() if k != "COMPOSE_FILE"}, after)
        # And with history: only the build file goes.
        self.check(self.history(SETUP_SOURCE="build")[0] == 0, "")
        rc, out, log = self.box.run(dict(self.answers, SETUP_SOURCE="image", **self.HISTORY_UP))
        self.check(rc == 0, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.history.yaml")

    def test_a_bad_source_and_an_old_compose_are_refused_before_any_write(self):
        rc, out, log = self.install(SETUP_SOURCE="latest")
        self.check(rc == 1 and "SETUP_SOURCE must be image or build. Nothing was changed." in out, out, log)
        self.assertFalse(os.path.exists(self.box.path(".env")))
        rc, out, log = self.install(SETUP_SOURCE="build", FAKE_COMPOSE_VERSION="2.23.3")
        self.check(rc == 1 and "Building from this checkout needs Docker Compose 2.24 or newer" in out, out, log)
        self.assertFalse(os.path.exists(self.box.path(".env")))
        self.assertNotIn("compose up", log)
        rc, out, log = self.install(FAKE_COMPOSE_VERSION="2.23.3")  # the published image needs no !reset
        self.check(rc == 0, out, log)

    def test_your_own_compose_file_line_is_never_rewritten(self):
        self.check(self.install()[0] == 0, "")
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("COMPOSE_FILE=compose.yaml:compose.local.yaml\n")
        rc, out, log = self.install(SETUP_SOURCE="build")
        self.check(
            rc == 1 and "COMPOSE_FILE=compose.yaml:compose.local.yaml:compose.build.yaml and run this again" in out,
            out,
            log,
        )
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.local.yaml")
        with open(self.box.path(".env"), encoding="utf-8") as f:
            env = f.read().replace(
                "compose.yaml:compose.local.yaml", "compose.yaml:compose.build.yaml:compose.local.yaml"
            )
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        rc, out, log = self.install()  # it builds, in an order of your own: kept as it is
        self.check(rc == 0 and "Built from this checkout" in out, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.build.yaml:compose.local.yaml")
        rc, out, log = self.install(SETUP_SOURCE="image")
        self.check(rc == 1 and "COMPOSE_FILE=compose.yaml:compose.local.yaml and run this again" in out, out, log)

    def test_check_says_where_the_image_comes_from(self):
        self.check(self.install()[0] == 0, "")
        self.box.clear_log()
        rc, out, log = self.box.run({}, args=("--check",))
        self.assertIn("Image: the one this release published, by its exact version (compose.yaml)", out)
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("COACH_IMAGE=" + IMAGE + ":latest\n")
        rc, out, log = self.box.run({}, args=("--check",))
        self.assertIn("COACH_IMAGE in .env (" + IMAGE + ":latest) names no exact version", out)
        with open(self.box.path(".env"), encoding="utf-8") as f:
            env = f.read().replace(":latest\n", ":1.2.2@sha256:" + "a" * 64 + "\n")
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        rc, out, log = self.box.run({}, args=("--check",))
        self.assertIn("COACH_IMAGE: set in .env, pinned by digest; an upgrade does not change it", out)
        self.assertNotIn("names no exact version", out)
        for verb in ("compose up", "compose pull", "compose build"):
            self.assertNotIn(verb, log)

    def test_check_flags_the_wrong_build_file(self):
        self.check(self.install(SETUP_SOURCE="build")[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--check",))
        self.assertIn("Image: built from this checkout (COMPOSE_FILE adds compose.build.yaml)", out)
        self.check(self.history()[0] == 0, "")
        with open(self.box.path(".env"), encoding="utf-8") as f:
            env = f.read().replace("compose.history-build.yaml", "compose.build.yaml")
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env)
        rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--check",))
        self.check(rc == 1 and "history search needs compose.history-build.yaml instead" in out, out, log)

    def append_env(self, text_):
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write(text_)

    def replace_env(self, old, new):
        with open(self.box.path(".env"), encoding="utf-8") as f:
            env = f.read()
        self.assertIn(old, env)
        with open(self.box.path(".env"), "w", encoding="utf-8") as f:
            f.write(env.replace(old, new))

    def test_with_history_the_history_image_setting_is_the_one_in_effect(self):
        self.check(self.history()[0] == 0, "")
        self.append_env("COACH_IMAGE=" + IMAGE + ":1.2.1\n")
        for run in (lambda: self.box.run(dict(self.HISTORY_UP), args=("--check",)), self.history):
            rc, out, log = run()
            with self.subTest(out=out[:40]):
                self.assertIn("COACH_IMAGE in .env has no effect with history search on", out)
                self.assertNotIn("COACH_IMAGE: set in .env", out)
                self.assertNotIn("COACH_IMAGE in .env names the image instead", out)
        # With COACH_HISTORY_IMAGE set, that one is reported and COACH_IMAGE is only named as unused.
        self.append_env("COACH_HISTORY_IMAGE=" + IMAGE + "-history:latest\n")
        rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--check",))
        self.assertIn("COACH_HISTORY_IMAGE in .env (" + IMAGE + "-history:latest) names no exact version", out)
        self.assertIn("COACH_IMAGE in .env has no effect with history search on.", out)
        self.assertNotIn("Set COACH_HISTORY_IMAGE instead", out)
        self.assertNotIn("without the history packages", out)
        # The history setting must name the history image.
        for wrong in (IMAGE + ":1.2.2", IMAGE + "@sha256:" + "a" * 64, IMAGE):
            self.replace_env("COACH_HISTORY_IMAGE=", "COACH_HISTORY_IMAGE=" + wrong + "\n# was ")
            rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--check",))
            with self.subTest(wrong=wrong):
                self.assertIn(
                    "COACH_HISTORY_IMAGE in .env names the image without the history packages (" + wrong + ")", out
                )
            self.replace_env("COACH_HISTORY_IMAGE=" + wrong + "\n# was ", "COACH_HISTORY_IMAGE=")
        rc, out, log = self.history()
        self.assertIn("COACH_HISTORY_IMAGE in .env names the image instead: " + IMAGE + "-history:latest", out)

    def test_without_history_the_history_image_setting_is_named_as_unused(self):
        self.check(self.install()[0] == 0, "")
        self.append_env("COACH_HISTORY_IMAGE=" + IMAGE + "-history:latest\n")
        rc, out, log = self.box.run({}, args=("--check",))
        self.assertIn("COACH_HISTORY_IMAGE in .env has no effect without history search.", out)
        self.assertNotIn("names no exact version", out)

    def test_a_build_file_before_the_file_it_overrides_is_refused(self):
        self.check(self.install()[0] == 0, "")
        self.append_env("COMPOSE_FILE=compose.build.yaml:compose.yaml\n")
        before = self.values()
        self.box.clear_log()
        rc, out, log = self.install()
        self.check(
            rc == 1
            and "has compose.build.yaml before compose.yaml: the build file must come after the file it overrides"
            in out
            and "Nothing was changed." in out,
            out,
            log,
        )
        self.assertEqual(self.values(), before)
        self.assertNotIn("compose up", log)
        rc, out, log = self.box.run({}, args=("--check",))
        self.check(rc == 1 and "COMPOSE_FILE has compose.build.yaml before compose.yaml" in out, out, log)
        # With history: the history build file before compose.history.yaml (the reviewer's line).
        self.replace_env(
            "COMPOSE_FILE=compose.build.yaml:compose.yaml",
            "COMPOSE_FILE=compose.yaml:compose.history-build.yaml:compose.history.yaml",
        )
        rc, out, log = self.history()
        self.check(rc == 1 and "has compose.history-build.yaml before compose.history.yaml" in out, out, log)
        self.assertNotIn("compose up", log)
        # The same files in the right order, among files of your own, are accepted as before.
        self.replace_env(
            "COMPOSE_FILE=compose.yaml:compose.history-build.yaml:compose.history.yaml",
            "COMPOSE_FILE=compose.yaml:compose.local.yaml:compose.history.yaml:compose.history-build.yaml",
        )
        rc, out, log = self.history()
        self.check(rc == 0 and "Built from this checkout" in out, out, log)

    COMPOSE = "services:\n  app:\n    image: ${COACH_IMAGE:-" + IMAGE + ":%s}\n"
    COMPOSE_HISTORY = (
        "x-history-image: &history-image ${COACH_HISTORY_IMAGE:-" + IMAGE + "-history:%s}\n"
        "services:\n  app:\n    image: *history-image\n"
    )
    PUBLISHED = {
        "compose.yaml": (COMPOSE % "1.0.0", COMPOSE % "1.1.0"),
        "compose.history.yaml": (COMPOSE_HISTORY % "1.0.0", COMPOSE_HISTORY % "1.1.0"),
    }

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_upgrade_keeps_the_source_and_names_a_pinned_image(self):
        self.make_clone("- A new tool.", self.PUBLISHED)
        self.check(self.install()[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(
            rc == 0 and "Pull the image of v1.1.0 and start" in out and "does not change it" not in out, out, log
        )
        self.assertIn("Done: now at v1.1.0.", out)
        self.assertIn("docker compose up -d --build", log)
        self.assertIn("scripts/setup.sh --upgrade v1.0.0", out)  # the way back: the old tag names the old image
        self.append_env("COMPOSE_FILE=compose.yaml:compose.gone.yaml\n")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.0.0"))
        self.check(rc == 0, out, log)
        self.assertIn("COMPOSE_FILE in .env names compose.gone.yaml, which v1.0.0 does not have", out)

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_upgrade_with_an_image_line_for_another_version_ends_not_upgraded(self):
        self.make_clone("- A new tool.", self.PUBLISHED)
        self.check(self.install()[0] == 0, "")
        self.append_env("COACH_IMAGE=" + IMAGE + ":1.0.0\n")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 1, out, log)
        self.assertIn(
            "COACH_IMAGE in .env names the image (" + IMAGE + ":1.0.0), so this upgrade does not change it", out
        )
        self.assertIn("==> Not upgraded: the checkout is at v1.1.0, but the server still runs the old image.", out)
        self.assertIn(
            "COACH_IMAGE in .env still names "
            + IMAGE
            + ":1.0.0, not the image of v1.1.0 ("
            + IMAGE
            + ":1.1.0). Change the COACH_IMAGE line in .env",
            out,
        )
        self.assertNotIn("Done: now at", out)
        self.assertIn("scripts/setup.sh --upgrade v1.0.0", out)  # the way back is still shown
        # A digest pin of the old image, or a bare digest: the same answer.
        for old in (IMAGE + ":1.0.0@sha256:" + "a" * 64, IMAGE + "@sha256:" + "a" * 64):
            self.replace_env("COACH_IMAGE=", "COACH_IMAGE=" + old + "\n# was ")
            self.git(self.box.project, "checkout", "-q", "v1.0.0")
            rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
            with self.subTest(old=old):
                self.check(
                    rc == 1
                    and "Not upgraded" in out
                    and "COACH_IMAGE in .env still names " + old in out
                    and "Done: now at" not in out,
                    out,
                    log,
                )
            self.replace_env("COACH_IMAGE=" + old + "\n# was ", "COACH_IMAGE=")
        # The line names the new release's image, with or without a digest: upgraded.
        for new in (IMAGE + ":1.1.0", IMAGE + ":1.1.0@sha256:" + "b" * 64):
            self.replace_env("COACH_IMAGE=", "COACH_IMAGE=" + new + "\n# was ")
            self.git(self.box.project, "checkout", "-q", "v1.0.0")
            rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
            with self.subTest(new=new):
                self.check(rc == 0 and "Done: now at v1.1.0." in out and "Not upgraded" not in out, out, log)
            self.replace_env("COACH_IMAGE=" + new + "\n# was ", "COACH_IMAGE=")

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_upgrade_with_history_judges_the_history_image_line(self):
        self.make_clone("- A new tool.", self.PUBLISHED)
        self.check(self.history()[0] == 0, "")
        # COACH_IMAGE is not in effect with history search: it cannot hold the upgrade back.
        self.append_env("COACH_IMAGE=" + IMAGE + ":1.0.0\n")
        rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--upgrade", "v1.1.0"))
        self.check(rc == 0 and "Done: now at v1.1.0." in out, out, log)
        self.assertIn("COACH_IMAGE in .env has no effect with history search on", out)
        self.assertNotIn("so this upgrade does not change it", out)
        self.git(self.box.project, "checkout", "-q", "v1.0.0")
        self.append_env("COACH_HISTORY_IMAGE=" + IMAGE + "-history:1.0.0\n")
        rc, out, log = self.box.run(dict(self.HISTORY_UP), args=("--upgrade", "v1.1.0"))
        self.check(rc == 1 and "Not upgraded" in out, out, log)
        self.assertIn(
            "COACH_HISTORY_IMAGE in .env still names "
            + IMAGE
            + "-history:1.0.0, not the image of v1.1.0 ("
            + IMAGE
            + "-history:1.1.0)",
            out,
        )

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_a_roll_back_to_a_release_without_published_images_says_it_builds(self):
        # v1.0.0 builds from source (as 1.2.1 and older do); v1.1.0 names the published image.
        self.make_clone(
            "- A new tool.", {"compose.yaml": ("services:\n  app:\n    build: .\n", self.COMPOSE % "1.1.0")}
        )
        self.git(self.box.project, "checkout", "-q", "v1.1.0")
        self.check(self.install()[0] == 0, "")
        self.append_env("COACH_IMAGE=" + IMAGE + ":1.1.0\n")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.0.0"))
        self.check(rc == 0, out, log)
        self.assertIn("==> Build v1.0.0 from this checkout and start (it has no published image)", out)
        self.assertNotIn("Pull the image", out)
        self.assertNotIn("Not upgraded", out)  # the old release does not read COACH_IMAGE
        self.assertIn("Done: now at v1.0.0.", out)

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_upgrade_refuses_a_build_file_before_the_file_it_overrides(self):
        self.make_clone("- A new tool.", self.PUBLISHED)
        self.check(self.install()[0] == 0, "")
        self.append_env("COMPOSE_FILE=compose.build.yaml:compose.yaml\n")
        self.box.clear_log()
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(
            rc == 1 and "has compose.build.yaml before compose.yaml" in out and "Nothing was changed." in out, out, log
        )
        self.assertNotIn("compose stop", log)

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_upgrade_rebuilds_a_build_install(self):
        self.make_clone("- A new tool.")
        self.check(self.install(SETUP_SOURCE="build")[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 0 and "\n==> Build and start\n" in out and "Pull the image" not in out, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.build.yaml")


class CiStatus(unittest.TestCase):
    SHA = "a" * 40

    def setUp(self):
        self.ri = load_release_image()

    def status(self, runs):
        return self.ri.ci_status(json.dumps({"total_count": len(runs), "workflow_runs": runs}), self.SHA)[0]

    def run_(self, status, conclusion=None, sha=None):
        return {"id": 1, "head_sha": sha or self.SHA, "status": status, "conclusion": conclusion}

    def test_a_passed_run_on_the_commit_passes(self):
        self.assertEqual(self.status([self.run_("completed", "failure"), self.run_("completed", "success")]), 0)

    def test_a_running_run_waits_and_none_yet_waits(self):
        self.assertEqual(self.status([self.run_("completed", "failure"), self.run_("in_progress")]), 3)
        self.assertEqual(self.status([self.run_("queued")]), 3)
        self.assertEqual(self.status([]), 3)

    def test_ended_without_passing_fails(self):
        self.assertEqual(self.status([self.run_("completed", "failure"), self.run_("completed", "cancelled")]), 1)

    def test_a_run_on_another_commit_never_counts(self):
        self.assertEqual(self.status([self.run_("completed", "success", sha="b" * 40)]), 3)

    def test_an_unreadable_answer_waits(self):
        self.assertEqual(self.ri.ci_status("not json", self.SHA)[0], 3)
        self.assertEqual(self.ri.ci_status('{"message": "Bad credentials"}', self.SHA)[0], 3)

    def test_the_command_checks_the_sha_and_returns_the_code(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "runs.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"workflow_runs": [self.run_("completed", "failure")]}, f)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(self.ri.main(["ci-status", path, "--sha", self.SHA]), 1)
                self.assertEqual(self.ri.main(["ci-status", path, "--sha", "not-a-sha"]), 1)
            self.assertIn("::error::CI did not pass", out.getvalue())


if __name__ == "__main__":
    unittest.main()
