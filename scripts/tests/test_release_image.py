"""Tests for the published image: .github/workflows/release-image.yml and build-image.yml (what may publish, when,
and with which rights), the compose files that run the image by default, the two files that build from source
instead, and scripts/setup.sh's SETUP_SOURCE.

Standard library only; no Docker, no network, no registry. The workflows are read as text, the way
test_ci_compose.py reads ci.yml: nothing here runs them. setup.sh runs against test_setup_script.py's fake docker.
"""

import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "ext"))

import test_ci_compose as text  # noqa: E402
import test_setup_script as setup  # noqa: E402

WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
RELEASE = os.path.join(WORKFLOWS, "release-image.yml")
BUILD = os.path.join(WORKFLOWS, "build-image.yml")
IMAGE = "ghcr.io/ivgenich/coach-mcp-for-garmin"
ON_TAG = "if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')"
ON_DISPATCH = "if: github.event_name == 'workflow_dispatch'"
PINNED = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")
LOCAL = "./.github/workflows/build-image.yml"


def read(path):
    return text.read(path)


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


def uses(path):
    """Every `uses:` of a workflow, with the comment after it."""
    return re.findall(r"(?m)^\s+(?:- )?uses: (.+)$", "\n".join(text.code_lines(read(path))))


class Triggers(unittest.TestCase):
    def test_release_image_runs_on_version_tags_and_by_hand_only(self):
        on = text.blocks(read(RELEASE), 0)["on"]
        self.assertEqual(on, ["  push:", '    tags: ["v*.*.*"]', "  workflow_dispatch:"])

    def test_build_image_is_only_called(self):
        on = text.blocks(read(BUILD), 0)["on"]
        self.assertEqual(on[0], "  workflow_call:")
        self.assertEqual([line for line in on if re.match(r"^  \S", line)], ["  workflow_call:"])
        callers = [name for name in sorted(os.listdir(WORKFLOWS)) if "build-image.yml" in
                   "\n".join(text.code_lines(read(os.path.join(WORKFLOWS, name))))]
        self.assertEqual(callers, ["release-image.yml"])

    def test_no_trigger_that_runs_other_peoples_code_with_rights(self):
        for path in (RELEASE, BUILD):
            code = "\n".join(text.code_lines(read(path)))
            for banned in ("pull_request", "workflow_run", "schedule:", "branches:", "issue_comment", "repository_dispatch"):
                with self.subTest(file=os.path.basename(path), banned=banned):
                    self.assertNotIn(banned, code)

    def test_one_run_per_ref_and_never_cancelled(self):
        self.assertEqual(text.blocks(read(RELEASE), 0)["concurrency"],
                         ["  group: release-image-${{ github.ref }}", "  cancel-in-progress: false"])


class Pins(unittest.TestCase):
    def test_every_action_is_pinned_by_sha_with_its_version(self):
        for path in (RELEASE, BUILD):
            found = uses(path)
            self.assertTrue(found)
            for use in found:
                with self.subTest(file=os.path.basename(path), uses=use):
                    if use != LOCAL:
                        self.assertRegex(use, PINNED)

    def test_one_sha_per_action_across_the_workflows(self):
        seen = {}
        for name in sorted(os.listdir(WORKFLOWS)):
            for use in uses(os.path.join(WORKFLOWS, name)):
                if use != LOCAL:
                    seen.setdefault(use.split("@")[0], set()).add(use)
        for action, pins in sorted(seen.items()):
            with self.subTest(action=action):
                self.assertEqual(len(pins), 1, pins)

    def test_the_python_is_ci_ymls(self):
        want = re.findall(r'(?m)^  FULL_PYTHON: "(\d+\.\d+\.\d+)"', read(text.WORKFLOW))
        self.assertEqual(re.findall(r'(?m)^  FULL_PYTHON: "(\d+\.\d+\.\d+)"', read(BUILD)), want)
        self.assertEqual(len(want), 1)


class Permissions(unittest.TestCase):
    def setUp(self):
        self.jobs = jobs(RELEASE)

    def test_the_jobs(self):
        self.assertEqual(list(self.jobs), ["check", "gate", "build-test", "build-push", "merge", "verify"])

    def test_read_only_by_default(self):
        self.assertRegex(read(RELEASE), r"(?m)^permissions:\n  contents: read\n\n")

    def test_least_privilege_per_job(self):
        want = {"check": {}, "gate": {}, "build-test": {"contents": "read"},
                "build-push": {"contents": "read", "packages": "write"},
                "merge": {"contents": "read", "packages": "write", "id-token": "write", "attestations": "write"},
                "verify": {"contents": "read", "attestations": "read"}}
        for name, lines in self.jobs.items():
            with self.subTest(job=name):
                self.assertEqual(permissions(lines), want[name])
        code = "\n".join(text.code_lines(read(RELEASE)))
        for banned in ("contents: write", "write-all", "actions: write", "pull-requests:", "artifact-metadata"):
            self.assertNotIn(banned, code)

    def test_build_image_takes_the_callers_token_and_asks_for_no_more(self):
        code = "\n".join(text.code_lines(read(BUILD)))
        self.assertNotIn("permissions:", code)
        for name in ("build-test", "build-push"):
            with self.subTest(job=name):
                self.assertIn("    uses: " + LOCAL, self.jobs[name])
                self.assertNotIn("secrets:", "\n".join(self.jobs[name]))  # nothing inherited or passed

    def test_release_image_is_the_only_workflow_that_can_publish(self):
        for name in sorted(os.listdir(WORKFLOWS)):
            code = "\n".join(text.code_lines(read(os.path.join(WORKFLOWS, name))))
            with self.subTest(file=name):
                self.assertEqual("packages: write" in code, name == "release-image.yml")
                self.assertEqual("id-token: write" in code, name == "release-image.yml")
                self.assertEqual("docker/login-action" in code, name in ("release-image.yml", "build-image.yml"))

    def test_no_secret_but_the_jobs_own_token(self):
        for path in (RELEASE, BUILD):
            code = "\n".join(text.code_lines(read(path)))
            with self.subTest(file=os.path.basename(path)):
                for banned in ("secrets.", "secret-files", "secret-envs", "--secret", "ssh:"):
                    self.assertNotIn(banned, code)
                self.assertEqual(set(re.findall(r"password: (.+)", code)), {"${{ github.token }}"})

    def test_every_checkout_drops_its_credentials_and_every_job_has_a_time_limit(self):
        for path in (RELEASE, BUILD):
            for name, lines in jobs(path).items():
                body = "\n".join(lines)
                with self.subTest(file=os.path.basename(path), job=name):
                    self.assertEqual(body.count("actions/checkout@"), body.count("persist-credentials: false"))
                    self.assertEqual("timeout-minutes:" in body, "runs-on:" in body)
        self.assertIn("actions/checkout@", "\n".join(self.jobs["check"]))

    def test_no_expression_is_pasted_into_a_script(self):
        # A tag or branch name reaches a script as an environment variable only, never as text of the script.
        for path in (RELEASE, BUILD):
            for name, lines in jobs(path).items():
                for step in steps(lines):
                    run = step.split("        run:", 1)
                    if len(run) == 2:
                        with self.subTest(file=os.path.basename(path), job=name, step=step.splitlines()[0]):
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

    def test_the_dry_run_passes_push_false_with_a_read_only_token(self):
        dry = "\n".join(self.jobs["build-test"])
        self.assertIn("      push: false", dry)
        self.assertNotIn("push: true", dry)
        self.assertEqual(permissions(self.jobs["build-test"]), {"contents": "read"})
        self.assertNotIn("gate", dry)  # no approval asked for a run that publishes nothing
        real = "\n".join(self.jobs["build-push"])
        self.assertIn("      push: true", real)
        self.assertEqual(re.findall(r"runner: (\S+)\n\s+arch: (\S+)", dry), re.findall(r"runner: (\S+)\n\s+arch: (\S+)", real))
        self.assertEqual(re.findall(r"runner: (\S+)\n\s+arch: (\S+)", real),
                         [("ubuntu-24.04", "amd64"), ("ubuntu-24.04-arm", "arm64")])

    def test_push_is_a_required_boolean_of_build_image(self):
        self.assertRegex(read(BUILD), r"      push:\n        description: .+\n        type: boolean\n        required: true\n")

    def test_every_step_that_touches_the_registry_needs_push(self):
        found = steps(jobs(BUILD)["build"])
        names = [re.search(r"(?:name: (.+)|uses: (\S+))", step).group(0) for step in found]
        first = next(i for i, step in enumerate(found) if "docker/login-action@" in step)
        smoke = next(i for i, step in enumerate(found) if "scripts/ci-smoke.sh" in step)
        self.assertLess(smoke, first, names)  # the image under test never runs beside registry credentials
        for i, step in enumerate(found):
            with self.subTest(step=names[i]):
                if i >= first:
                    self.assertIn("\n        if: inputs.push\n", step)
                else:
                    self.assertNotIn("        if:", step)
                    for banned in ("push=true", "push: true", "push-by-digest", "ghcr.io", "${{ env.IMAGE }}",
                                   "${{ env.HISTORY_IMAGE }}", "${{ env.REGISTRY }}", "docker push", "--push"):
                        self.assertNotIn(banned, step)

    def test_the_tested_builds_are_loaded_never_pushed_and_read_no_cache(self):
        found = [step for step in steps(jobs(BUILD)["build"]) if "docker/build-push-action@" in step]
        tested, pushed = found[:2], found[2:]
        self.assertEqual((len(tested), len(pushed)), (2, 2))
        for step in tested:
            for line in ("no-cache: true", "load: true", "push: false", "provenance: false", "sbom: false"):
                self.assertIn("          " + line + "\n", step)
            self.assertNotIn("outputs:", step)
        self.assertIn("tags: ${{ env.TEST_IMAGE }}", tested[0])
        self.assertIn("tags: ${{ env.TEST_HISTORY_IMAGE }}", tested[1])
        self.assertNotIn("build-args:", tested[0])
        self.assertIn("build-args: HISTORY=1\n", tested[1])
        for step, name in zip(pushed, ("IMAGE", "HISTORY_IMAGE")):
            self.assertIn("outputs: type=image,name=${{ env.%s }},push-by-digest=true,name-canonical=true,push=true\n"
                          % name, step)
            for line in ("provenance: mode=max", "sbom: true"):
                self.assertIn("          " + line + "\n", step)
            self.assertNotIn("tags:", step)  # by digest only: the merge job tags the index
        self.assertNotIn("build-args:", pushed[0])
        self.assertIn("build-args: HISTORY=1\n", pushed[1])
        code = "\n".join(text.code_lines(read(BUILD) + read(RELEASE)))
        for banned in ("cache-from", "cache-to", "type=gha", "type=registry"):
            self.assertNotIn(banned, code)

    def test_the_smoke_test_runs_the_built_images_not_a_new_build(self):
        (step,) = [s for s in steps(jobs(BUILD)["build"]) if "scripts/ci-smoke.sh" in s]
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
        self.assertIn('python3 -B scripts/ci-checks.py image-tags --tag "$GITHUB_REF_NAME" --output "$GITHUB_OUTPUT"',
                      self.check)
        self.assertIn("          RELEASE: ${{ github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v') }}",
                      self.check)
        self.assertIn('if [ "$RELEASE" = true ]; then', self.check)
        # The dry run names no tag: scripts/ci-checks.py then gives the version alone, never "latest".
        self.assertIn('python3 -B scripts/ci-checks.py image-tags --output "$GITHUB_OUTPUT"', self.check)
        self.assertIn("      version: ${{ steps.tags.outputs.version }}", self.check)
        self.assertIn("      tags: ${{ steps.tags.outputs.tags }}", self.check)

    def test_the_tagged_commit_must_be_on_main(self):
        self.assertIn("fetch-depth: 0", self.check)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" refs/remotes/origin/main || {', self.check)
        self.assertIn("        " + ON_TAG, self.check)

    def test_only_the_gate_is_in_the_release_environment(self):
        for name, lines in self.jobs.items():
            with self.subTest(job=name):
                self.assertEqual("    environment: release" in lines, name == "gate")
        self.assertIn("    needs: check", self.jobs["gate"])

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
        self.assertIn("      TAGS: ${{ needs.check.outputs.tags }}", merge)
        self.assertIn("[[ $tag =~ ^([0-9]+\\.[0-9]+(\\.[0-9]+)?|latest)$ ]]", merge)
        build = read(BUILD)
        self.assertIn("  IMAGE: " + IMAGE + "\n", build)
        self.assertIn("  HISTORY_IMAGE: " + IMAGE + "-history\n", build)

    def test_a_published_version_is_never_replaced(self):
        found = steps(self.jobs["merge"])
        guard = next(i for i, step in enumerate(found) if "Never overwrite a published version" in step)
        create = next(i for i, step in enumerate(found) if "docker buildx imagetools create" in step)
        self.assertLess(guard, create)
        self.assertIn('docker buildx imagetools inspect "$NAME:$VERSION"', found[guard])
        self.assertIn('if [ "$have" != "$ours" ]; then', found[guard])
        self.assertIn("exit 1", found[guard])
        self.assertIn('[ "${#sources[@]}" = 2 ]', found[create])

    def test_the_index_holds_both_platforms(self):
        merge = "\n".join(self.jobs["merge"])
        self.assertIn('[ "$platforms" = "linux/amd64 linux/arm64" ]', merge)

    def test_attestation_and_signature_are_on_the_digest(self):
        found = steps(self.jobs["merge"])
        (attest,) = [step for step in found if "actions/attest@" in step]
        for line in ("subject-name: ${{ env.NAME }}", "subject-digest: ${{ steps.index.outputs.digest }}",
                     "push-to-registry: true"):
            self.assertIn("          " + line + "\n", attest)
        merge = "\n".join(self.jobs["merge"])
        self.assertEqual(re.findall(r"cosign sign .*", merge), ['cosign sign --yes "$NAME@$DIGEST"'])
        self.assertIn("[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]", merge)
        self.assertIn("org.opencontainers.image.source", merge)

    def test_the_labels(self):
        labels = text.blocks(text.section(read(BUILD), "env"), 2) or {}
        body = read(BUILD).split("  LABELS: |\n", 1)[1].split("\n\n", 1)[0]
        self.assertFalse(labels)
        got = dict(line.strip().split("=", 1) for line in body.splitlines())
        self.assertEqual(got["org.opencontainers.image.source"], "${{ github.server_url }}/${{ github.repository }}")
        self.assertEqual(got["org.opencontainers.image.version"], "${{ inputs.version }}")
        self.assertEqual(got["org.opencontainers.image.revision"], "${{ github.sha }}")
        self.assertEqual(got["org.opencontainers.image.licenses"], "MIT")
        self.assertTrue(read(os.path.join(ROOT, "LICENSE")).startswith("MIT License"))
        build = "\n".join(jobs(BUILD)["build"])
        self.assertEqual(build.count("labels: ${{ env.LABELS }}"), 4)
        # Checked on the built images before the login, and again on the pulled one.
        self.assertIn('want="linux/$ARCH|$GITHUB_SERVER_URL/$GITHUB_REPOSITORY|$VERSION|$GITHUB_SHA|MIT"', build)
        self.assertIn('[ "$baked" = "$VERSION" ]', build)
        self.assertIn('want="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY|$VERSION|$GITHUB_SHA|MIT"', "\n".join(self.jobs["verify"]))

    def test_verify_has_no_login_and_names_this_workflow_and_tag_exactly(self):
        verify = "\n".join(self.jobs["verify"])
        self.assertNotIn("docker/login-action", verify)
        self.assertIn('docker pull --quiet "$NAME:$VERSION"', verify)
        self.assertIn("      WORKFLOW_PATH: ${{ github.repository }}/.github/workflows/release-image.yml", verify)
        for line in ('cosign verify "$NAME@$DIGEST" \\',
                     '--certificate-identity "$GITHUB_SERVER_URL/$WORKFLOW_PATH@$GITHUB_REF" \\',
                     "--certificate-oidc-issuer https://token.actions.githubusercontent.com \\",
                     '--certificate-github-workflow-sha "$GITHUB_SHA" >/dev/null',
                     'gh attestation verify "oci://$NAME@$DIGEST" --repo "$GITHUB_REPOSITORY" \\',
                     '--signer-workflow "$WORKFLOW_PATH" --source-ref "$GITHUB_REF" --deny-self-hosted-runners'):
            self.assertIn(line, verify)
        self.assertNotIn("certificate-identity-regexp", verify)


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
        self.assertIn("x-history-image: &history-image ${COACH_HISTORY_IMAGE:-" + IMAGE + "-history:" + m.group(1) + "}\n",
                      history)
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
            for image in re.findall(r"(?m)^\s+image: (\S+)$", "\n".join(text.code_lines(read(os.path.join(ROOT, name))))):
                with self.subTest(file=name, image=image):
                    if image == "*history-image" or "COACH_IMAGE" in image:
                        continue
                    self.assertRegex(image, r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")

    def test_the_build_files_only_swap_the_image_for_a_build(self):
        build = self.services("compose.build.yaml")
        self.assertEqual(build, {"app": ["    image: !reset null", "    build: ."]})
        history = self.services("compose.history-build.yaml")
        self.assertEqual(history, {name: ["    image: !reset null", "    build: *history-build"]
                                   for name in ("app", "worker", "scheduler")})
        self.assertIn('x-history-build: &history-build\n  context: .\n  args:\n', read(os.path.join(ROOT, "compose.history-build.yaml")))
        self.assertIn('    HISTORY: "1"\n', read(os.path.join(ROOT, "compose.history-build.yaml")))
        for name in ("compose.build.yaml", "compose.history-build.yaml"):
            self.assertEqual(list(text.blocks("\n".join(text.code_lines(read(os.path.join(ROOT, name)))), 0))[-1], "services")

    def test_the_compose_path_test_builds_from_source(self):
        script = read(text.SCRIPT)
        self.assertIn('-f compose.yaml -f "$OVERRIDE" -f compose.build.yaml "$@"; }', script)
        self.assertIn('-f compose.yaml -f compose.caddy.yaml -f "$DOMAIN_OVERRIDE" -f compose.build.yaml "$@"; }', script)
        self.assertIn('-f compose.history.yaml -f "$HISTORY_OVERRIDE" -f compose.history-build.yaml "$@"; }', script)
        # The smoke test runs compose.yaml itself with the built image in the published one's place, never pulled.
        smoke = read(os.path.join(ROOT, "scripts", "ci-smoke.sh"))
        self.assertIn("printf 'services:\\n  app:\\n    image: %s\\n    pull_policy: never\\n' \"$IMAGE\" >\"$CD/smoke.yaml\"",
                      smoke)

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
        for pattern in (".env*", "**/*.env", "tokens/", "backups/", ".git", "docs/", "scripts/", "compose.yaml",
                        "compose.caddy.yaml", "compose.history.yaml", "compose.build.yaml", "compose.history-build.yaml"):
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
        self.answers = {"SETUP_NONINTERACTIVE": "1", "SETUP_HOST": setup.HOST, "SETUP_AUTH": "key",
                        "SETUP_TZ": "Europe/London", "SETUP_KEY": self.key, "SETUP_TUNNEL_TOKEN": self.token}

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
        self.assertEqual(self.values()["COMPOSE_FILE"],
                         "compose.yaml:compose.caddy.yaml:compose.history.yaml:compose.history-build.yaml")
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
        self.check(rc == 1 and "COMPOSE_FILE=compose.yaml:compose.local.yaml:compose.build.yaml and run this again" in out,
                   out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.local.yaml")
        with open(self.box.path(".env"), encoding="utf-8") as f:
            env = f.read().replace("compose.yaml:compose.local.yaml", "compose.yaml:compose.build.yaml:compose.local.yaml")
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

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_upgrade_keeps_the_source_and_names_a_pinned_image(self):
        self.make_clone("- A new tool.")
        self.check(self.install()[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 0 and "Pull the image of v1.1.0 and start" in out and "does not change it" not in out, out, log)
        self.assertIn("docker compose up -d --build", log)
        self.assertIn("scripts/setup.sh --upgrade v1.0.0", out)  # the way back: the old tag names the old image
        with open(self.box.path(".env"), "a", encoding="utf-8") as f:
            f.write("COACH_IMAGE=" + IMAGE + ":1.0.0\nCOMPOSE_FILE=compose.yaml:compose.gone.yaml\n")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.0.0"))
        self.check(rc == 0, out, log)
        self.assertIn("COACH_IMAGE in .env names the image (" + IMAGE + ":1.0.0), so this upgrade does not change it", out)
        self.assertIn("COMPOSE_FILE in .env names compose.gone.yaml, which v1.0.0 does not have", out)

    @unittest.skipUnless(setup.GIT, "needs git on PATH")
    def test_upgrade_rebuilds_a_build_install(self):
        self.make_clone("- A new tool.")
        self.check(self.install(SETUP_SOURCE="build")[0] == 0, "")
        rc, out, log = self.box.run({}, args=("--upgrade", "v1.1.0"))
        self.check(rc == 0 and "\n==> Build and start\n" in out and "Pull the image" not in out, out, log)
        self.assertEqual(self.values()["COMPOSE_FILE"], "compose.yaml:compose.build.yaml")


if __name__ == "__main__":
    unittest.main()
