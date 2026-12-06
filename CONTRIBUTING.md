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
`scripts/ci-local.sh --setup` once (it needs network and `python3.10` and `python3.12`), then
`scripts/ci-local.sh`. It writes nothing into the repository. The container smoke test needs
Docker: `scripts/ci-smoke.sh`; so does the Docker Compose path test, `scripts/ci-compose.sh`
(`scripts/ci-local.sh --compose`). More: [ext/README.md](ext/README.md).

Before a commit, the quick check is `scripts/ci-local.sh --changed`: only the test modules your
change touches (the tests that load a changed module or name a changed file; everything that
differs from `origin/main`, or from another base with `--changed=<ref>`), then ruff and mypy. It
is not the full set: a test that reaches your change only through another module runs with
`scripts/ci-local.sh` and in CI.

## Style

- Plain, short English in docs, comments and messages. Say what the code does.
- Python 3.10 compatible; `ruff check .` passes (`ruff.toml`), and so does
  `python3 -B scripts/ci-checks.py complexity` (no file that `ruff.toml` lets over the size limits grows
  past its own recorded size, `ruff-ratchet.json`, and no function there past the repository's ceiling,
  `SIZE_CEILING` in that script). Shell scripts pass `shellcheck`.
- Types: `mypy` passes (strict, on the modules `mypy.ini` lists in `files`), and so does
  `python3 -B scripts/ci-checks.py mypy-loose` (`check_untyped_defs` on every other module of `ext/`,
  `evals/` and `lab/`, tests left out). A new module is checked by one of the two; add it to `mypy.ini`
  when it passes the strict check.
- Every behaviour change comes with a test, and with the doc page that describes it.
- Every tool stays read-only, except the plan write tools behind `PLAN_WRITES=on` (`plan_commit`,
  `plan_cancel`): they write only through a token's ops and only the server's own workouts
  ([SECURITY.md](SECURITY.md#how-plan-writes-behave)). A new write needs its own switch, default
  off. No secret, key or Garmin value may reach a log line, an error text or a trace.
- Add a line under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md) for anything a user notices.
- Version numbers follow one written rule, [Versions](docs/updates.md#versions) (a new read-only tool, an
  optional argument, an answer field or a new rules version is a patch); don't restate it elsewhere.
