# Contributing

Thanks for helping with Coach MCP for Garmin. This is a personal project, maintained on a
best-effort basis: small, focused pull requests are the easiest to review.

Coding agents: start with [AGENTS.md](AGENTS.md) (the layout, the quick checks and the rules).

## Before you open an issue

- **Never paste health data, tokens, secrets, keys, emails or logs with personal data** into an
  issue or a pull request. Garmin answers hold names, places and GPS tracks; server logs can hold
  your host name. Replace them with made-up values.
- A security problem goes to a private report, not an issue: see [SECURITY.md](SECURITY.md).
- First look at [Troubleshooting](docs/troubleshooting.md).

## Run the tests

Python 3.10 or newer. The stdlib leg needs nothing installed:

```bash
python3 -B scripts/ci-unittest.py                 # every test module, one worker per CPU
python3 -B scripts/ci-unittest.py --jobs 4        # four workers
python3 -B scripts/ci-unittest.py --jobs 1        # one process per suite, output as it runs
# one module while you work on it (the server's tests are in ext/tests/, the scripts' in scripts/tests/)
cd ext && python3 -m unittest discover -s tests -t tests -p test_plan_engine.py
```

The modules run side by side in worker processes, each module in exactly one worker, dealt by the
seconds recorded in `scripts/ci-unittest-timings.json`. A new test module needs a row in each of its
tables: `scripts/tests/test_ci_unittest_parallel.py` fails until it has them, and says which CI job's
log prints them ([ext/README.md](ext/README.md)). A worker's output is printed only when
something in it failed. A test must not depend on another module having run first, and must keep its
files in a temporary folder (`tempfile`): each worker has one of its own. More options (`--shard`,
`--module-timeout`, `--write-timings`): the top of `scripts/ci-unittest.py`.

The other CI steps (the full test leg with upstream garmin_mcp and the pinned mcp, the linters,
the secret scan) run on your computer with `scripts/ci-local.sh`: run
`scripts/ci-local.sh --setup` once (it needs network and `python3.10` and `python3.14`), then
`scripts/ci-local.sh`. It stops when a venv it built runs another Python than the image's (a venv
from before 1.4.2's move to 3.14), or when a pin changed since `--setup` built the venvs (it keeps the
hashes of the pin files in `pins.json` beside them; venvs from before 1.4.5 have none): run `--setup` again. It writes nothing into the repository. The container smoke test needs
Docker: `scripts/ci-smoke.sh`; so does the Docker Compose path test, `scripts/ci-compose.sh`
(`scripts/ci-local.sh --compose`). More: [ext/README.md](ext/README.md).

The data path end to end, with no Docker and no Garmin account (it needs uv and network for the first
install): `python3 -B scripts/ci-data-probe.py stdio --work "$(mktemp -d)" -- uvx --python 3.14 --from . coach-garmin`
starts the server from this checkout as a user does, over the eval harness's fake Garmin, calls tools with
data (one with a failing Garmin call), restarts it on the same local database with a client that declines the
check-in form (nothing may be stored), and checks that no input schema has a `ctx` property and that its log
holds no fixture value (`--mcpb DIR` does the same for an unpacked bundle). CI runs it in the local-install job,
and over HTTP in the image (`scripts/ci-smoke.sh`). uv reuses its build of this folder until `pyproject.toml`
changes: after editing `ext/`, run `touch pyproject.toml` first, or the server runs the old code.

The skills and the check-in confirm form end to end: `scripts/e2e-skills-forms.py`, with the full venv's Python
(`~/.cache/coach-mcp-ci/venv-full/bin/python -B scripts/e2e-skills-forms.py`). It starts the real server over
stdio and HTTP and connects with the official client, with and without form support, in both protocols. CI runs
it in the `tests (full)` job, and `scripts/ci-local.sh` beside its `e2e` step. The eval tests run through
`scripts/ci-eval-tests.py` (the evals venv), which fails on a skip it does not list: a package that stops
importing must not turn a test class into a silent skip.

Before a commit, the quick check is `scripts/ci-local.sh --changed`: only the test modules your
change touches (the tests that load a changed module or name a changed file; everything that
differs from the `rc-*` branch your branch comes from, or from `origin/main` when there is none or
nothing differs from it, or from another base with `--changed=<ref>`; a test module added or
removed also runs the timings test, which wants its row in `scripts/ci-unittest-timings.json`), then the
quick checks of CI (claims, pin-drift, version, compose, and the file list of the lab's bundle; the lab's
own tests too, about a minute, when `lab/` or a module it imports changed), then ruff and mypy. The first
lines it prints name the base. It is not the full set: a test that reaches your change only through another module runs with
`scripts/ci-local.sh` and in CI.

### The upgrade test

`ext/tests/test_upgrade_1_4_4_pg.py` starts from a Postgres as release 1.4.4 left it, with made-up rows in every
table (`ext/tests/fixtures/upgrade/`), runs this build's start-up migrations twice and checks that no row is lost
and that the code reads them all. It needs `COACH_TEST_DATABASE_URL` and a role that may create databases (it makes
its own and drops them), so in practice it runs in CI's "tests (postgres)" job. A released file in
`ext/history_sql/` is never edited: add a new one. The same module checks that everywhere.

### Fuzz targets

`ext/tests/fuzz/fuzz_targets.py` holds the fuzz targets: each takes any bytes, feeds them to code that reads
outside input (the Origin header check, the cleaning of Garmin text and JSON answers, the log redaction) and
asserts what that code promises, not only that nothing crashed. Each target has a seed folder and a libFuzzer
dictionary in `ext/tests/fixtures/fuzz/`. `ext/tests/test_fuzz_targets.py` runs every target on its seeds and
on 300 fixed-seed random inputs in every test run, and checks that each target fails when the code it tests
is broken. A defect a target finds gets a test there (an `expectedFailure` one until it is fixed).

CI's `fuzz` job runs each target for 60 seconds under [atheris](https://github.com/google/atheris), a
coverage-guided fuzzer built on libFuzzer. atheris has wheels for Linux x86_64 only (CI runs it on Python 3.14, the image's),
so it is pinned by hash in a file of its own, `config/requirements-fuzz.txt`. On such a machine:

```bash
python3.14 -m venv /tmp/fuzz-venv
/tmp/fuzz-venv/bin/pip install --require-hashes --no-deps -r config/requirements-fuzz.txt
mkdir -p /tmp/fuzz-corpus   # new inputs go into the first folder, not into the repository
/tmp/fuzz-venv/bin/python -B ext/tests/fuzz/fuzz_atheris.py log_redact /tmp/fuzz-corpus \
  ext/tests/fixtures/fuzz/log_redact -dict=ext/tests/fixtures/fuzz/log_redact.dict -max_total_time=60
```

An input that fails a target is written as `crash-<sha1>` (CI keeps them as the artifact `fuzz-failures`).
Fix the code, then keep the input so the unit test replays it: in the target's seed folder, or, when it
holds hidden characters (`scripts/ci-checks.py text-scan` refuses them in a text file), as a bytes literal in
`KNOWN` of `test_fuzz_targets.py`. Never put a real secret, key or Garmin value in a seed.

## Style

- Plain, short English in docs, comments and messages. Say what the code does.
- Python 3.10 compatible; `ruff check .` passes (`ruff.toml`), and so does
  `python3 -B scripts/ci-checks.py complexity` (no file that `ruff.toml` lets over the size limits grows
  past its own recorded size, `ruff-ratchet.json`, and no function there past the repository's ceiling,
  `SIZE_CEILING` in `scripts/cichecks/sizes.py`). Shell scripts pass `shellcheck`.
- No Python module, shell script or Markdown page over 800 lines appears, and none that is over grows:
  `python3 -B scripts/ci-structure.py size` checks them against `scripts/ci-structure.json`, which lists
  the files over 800 today and the paths left out (AGENTS.md, "Small files"). A file that shrank is only
  noted; `python3 -B scripts/ci-structure.py size --update` lowers its number.
- Imports in `ext/` go one way: `python3 -B scripts/ci-structure.py imports` checks each module-level import
  against the layers of `scripts/ci-structure.json` (core, rules and stores, answers, tools, launch). A new
  module goes into a layer there; an upward import inside a function needs its pair in `"lazy_upward"` and a
  comment saying why.
- Layout: `ruff format .` with the ruff `.github/ci-requirements.txt` pins; CI runs `ruff format --check`.
- Types: `mypy` passes (strict, on the modules `mypy.ini` lists in `files`), and so does
  `python3 -B scripts/ci-checks.py mypy-loose` (`check_untyped_defs` on every other module of `ext/`,
  `evals/` and `lab/`, tests left out). A new module is checked by one of the two; add it to `mypy.ini`
  when it passes the strict check.
- No medical claims: the server is a wellness tool. `python3 -B scripts/ci-checks.py claims` fails when a
  string literal of `ext/` (tool descriptions, instructions, answer, advice and error texts, the pages; strings
  joined with `+` are read as one), a skill (`ext/skills/*/SKILL.md`) or a recipe names a condition, reads a
  value as a sign of illness, calls a value abnormal, diagnoses, scores an injury risk or advises a clinical
  action; `test_deep_config_matrix.py` lints the descriptions, instructions and skills a served server lists in
  every switch combination, upstream's too. A word right after a negation ("not medical advice") passes, and so
  does a referral ("see a doctor", "seek medical care"), but a negated reassurance ("no sign of illness", "isn't a sign of illness") fails.
  Reword a text that fails; an exception goes into `CLAIMS_ALLOW` in `scripts/cichecks/text.py`, with its reason.
- Every behaviour change comes with a test, and with the doc page that describes it.
- No tool changes Garmin data, except the plan write tools behind `PLAN_WRITES=on` (`plan_commit`,
  `plan_cancel`, and `plan_apply_changes` with `PLAN_TRACKING=on`): they write only through a token's ops
  and only the server's own workouts ([SECURITY.md](SECURITY.md#how-plan-writes-behave)). `log_feedback`,
  `plan_activate` and `log_checkin` write only the app's own database, each behind its own switch. A new
  write needs its own switch, default off. No secret, key or Garmin value may reach a log line, an error text or a trace.
- Add a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for anything a user notices.
- Version numbers follow one written rule, [Versions](docs/updates.md#versions) (a new read-only tool, an
  optional argument, an answer field or a new rules version is a patch); don't restate it elsewhere.

## Splitting a module

A split moves code and changes nothing else (AGENTS.md, "Small files"). Each `Move:` commit holds moved code,
import lines and re-exports only; anything else (an accessor, `mypy.ini`, `ruff.toml`, the layers) is its own
commit. `scripts/split-check.py` gives the proof; take the snapshots on the branch's base first:

```sh
BASE=rc-X.Y.Z
python3 -B scripts/split-check.py test-ids --rev $BASE --save /tmp/ids.json
python3 -B scripts/split-check.py served --rev $BASE --save /tmp/served.json
python3 -B scripts/split-check.py modules --rev $BASE --save /tmp/modules.json
# ... the Move: commits ...
python3 -B scripts/split-check.py moves $BASE --each      # every Move: commit only moves code
python3 -B scripts/split-check.py moves $BASE             # the branch: "changed" only from your edit commits
python3 -B scripts/split-check.py test-ids --compare /tmp/ids.json
python3 -B scripts/split-check.py served --compare /tmp/served.json
python3 -B scripts/split-check.py modules --compare /tmp/modules.json
python3 -B scripts/ci-structure.py size && python3 -B scripts/ci-structure.py imports
```

- `moves`: every top-level definition that left a file is somewhere else with an identical AST.
- `test-ids`: no test lost or doubled (the `Class.test` ids of each suite, loaded, not run).
- `served`: the tool list (names, descriptions, schemas), the instructions and the answers of a fixed set of
  calls over the eval harness's fake Garmin are byte for byte the same (`scripts/split_served.py`).
- `modules`: every exception class keeps its `module.QualName`, which log lines print.
- The golden plans' `content_hash` stays the same, and the plan Hypothesis modules pass at their default
  number of examples. `scripts/ci-changed.py` counts a file of a package as the package.
