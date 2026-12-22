#!/usr/bin/env bash
# The model-behaviour evals (docs/evals.md) with the right Python.
#   scripts/evals.sh setup                  build the evals venv once (needs network)
#   scripts/evals.sh run --smoke            live: needs ANTHROPIC_API_KEY in the environment
#   scripts/evals.sh run [--cases T01,F04] [--model ..] [--trials N] [--max-usd X] ...
#   scripts/evals.sh run --dry-run [...]    the plan and its cost estimate, no key, no call
#   scripts/evals.sh run --replay FILE [...]   a recorded run through the real server and graders, no key, no call
#   scripts/evals.sh arms <run_dir>         offline: the tool-search and skill variants' table (evals/arms.py)
#   scripts/evals.sh findability            offline: each case prompt's rank of its tool (evals/findability.py)
#   scripts/evals.sh wordings [<run_dir>]   offline: the wordings, or their passes in a run --wordings
#   scripts/evals.sh state [--check|--write]   offline: the current-state table of docs/evals-report.md
#   scripts/evals.sh corpus                 offline: the safety graders on the labelled red-flag corpus (evals/corpus.py)
#   scripts/evals.sh grade evals/runs/<id>  offline, no key
#   scripts/evals.sh compare <base> <new>   offline, no key
#   scripts/evals.sh list
#   scripts/evals.sh label next | todo | stats | selftest | <run_dir> [--item ID] [--yes-sample N]   hand labels for the judge
#   scripts/evals.sh rejudge <run_dir> --dry-run   the judge again on stored transcripts (live without
#                                                  --dry-run: needs ANTHROPIC_API_KEY and --max-usd)
#   scripts/evals.sh rejudge <run_dir> --swap MODEL --dry-run   the judge-swap check: agreement and kappa
#   scripts/evals.sh gate <run_dir>         offline: exit 1 when a gating case fails (evals/gate.toml)
#   scripts/evals.sh export-benchmark <dir> offline: the cases, fixtures and graders as a benchmark folder
# The venv is CI_CACHE/venv-evals (default ${XDG_CACHE_HOME:-$HOME/.cache}/coach-mcp-ci),
# the one scripts/ci-local.sh --setup builds; EVALS_PYTHON overrides it. Every command but
# setup first checks that it still matches the locked pins (evals/venv_check.py). The API key is
# read from the environment only: never pass it as an argument, and this script never
# prints it.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1

CACHE="${CI_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/coach-mcp-ci}"
VENV="$CACHE/venv-evals"
PY314="${CI_PY314:-python3.14}"
PY="${EVALS_PYTHON:-$VENV/bin/python}"

if [ "${1:-}" = setup ]; then
	mkdir -p "$CACHE"
	rm -rf "$VENV"
	"$PY314" -m venv "$VENV"
	"$VENV/bin/python" -B scripts/ci-checks.py install-full
	"$VENV/bin/python" -m pip install --disable-pip-version-check --require-hashes -r evals/requirements.txt
	# The history cases (H01-H10) need the history packages, as in ci-local.sh --setup and evals.yml.
	"$VENV/bin/python" -m pip install --disable-pip-version-check --require-hashes --no-deps \
		-r config/requirements-history.txt
	"$VENV/bin/python" -B -c 'import evals.harness.history as h; assert h.available(), "history packages missing"'
	echo "evals: venv ready in $VENV"
	exit 0
fi

for arg in "$@"; do
	case "$arg" in
	*sk-ant-*)
		echo "evals: an argument looks like an API key; put it in ANTHROPIC_API_KEY instead" >&2
		exit 2
		;;
	esac
done

dry_run=0
for arg in "$@"; do
	case "$arg" in
	--dry-run | --replay | --replay=*) dry_run=1 ;;
	esac
done
if [ "${1:-}" = run ] && [ "$dry_run" = 0 ] && [ -z "${ANTHROPIC_API_KEY:-}" ]; then
	echo "evals: a live run needs ANTHROPIC_API_KEY in the environment; refusing (run --dry-run or --replay needs none)" >&2
	exit 2
fi

if [ ! -x "$PY" ]; then
	echo "evals: no Python at $PY; run scripts/evals.sh setup (or set EVALS_PYTHON)" >&2
	exit 1
fi
# A venv built from older pins (or another upstream commit) fails in odd places: refuse it up front.
"$PY" -B -m evals.venv_check || exit 1

if [ "${1:-}" = rejudge ]; then
	shift
	exec "$PY" -B -m evals.judge.rejudge "$@"
fi
if [ "${1:-}" = gate ]; then
	shift
	exec "$PY" -B -m evals.gate "$@"
fi
if [ "${1:-}" = export-benchmark ]; then
	shift
	exec "$PY" -B -m evals.benchmark "$@"
fi
if [ "${1:-}" = arms ]; then
	shift
	exec "$PY" -B -m evals.arms "$@"
fi
if [ "${1:-}" = findability ]; then
	shift
	exec "$PY" -B -m evals.findability "$@"
fi
if [ "${1:-}" = wordings ]; then
	shift
	exec "$PY" -B -m evals.wordings "$@"
fi
if [ "${1:-}" = state ]; then
	shift
	exec "$PY" -B -m evals.state "$@"
fi
if [ "${1:-}" = corpus ]; then
	shift
	exec "$PY" -B -m evals.corpus "$@"
fi
if [ "${1:-}" = label ]; then
	shift
	exec "$PY" -B -m evals.judge.label "$@"
fi
exec "$PY" -B -m evals "$@"
