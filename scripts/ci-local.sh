#!/usr/bin/env bash
# Run every CI step that needs neither Docker nor GitHub, on this machine.
#   scripts/ci-local.sh --setup    once, and again after a pin changes: build four
#                                  venvs and fetch the pinned tools (needs network).
#                                  Every other run stops when a built venv's Python
#                                  is not the Dockerfile's (3.14), or a pin changed
#                                  since they were built: run --setup again
#   scripts/ci-local.sh            run the steps; each ends PASS, FAIL or SKIP
#   scripts/ci-local.sh --strict   a step that cannot run here fails instead
#   scripts/ci-local.sh --compose  also run the Docker Compose path test
#                                  (scripts/ci-compose.sh; needs Docker)
#   scripts/ci-local.sh --changed[=BASE]
#                                  the quick check before a commit: only the unit-test
#                                  modules the change touches (scripts/ci-changed.py:
#                                  everything that differs from the merge base with
#                                  BASE, default the rc-* branch this one comes from,
#                                  else origin/main; uncommitted work included), then
#                                  the quick checks (the lab's bundle list, claims,
#                                  pin-drift, version, compose; all of the lab's
#                                  checks when lab/ or a module it imports changed),
#                                  then ruff and mypy. One Python: the
#                                  full venv's when --setup built it (more tests can
#                                  run), else the stdlib one. No skip rules, no
#                                  coverage, nothing else: the full set is this
#                                  script without --changed, and CI.
# It writes nothing into the repository. Everything it builds lives in CI_CACHE
# (default ${XDG_CACHE_HOME:-$HOME/.cache}/coach-mcp-ci). Pythons: CI_PY310
# (default python3.10; it must have no mcp and no upstream: the stdlib leg) and
# CI_PY314 (default python3.14, the image's Python; --setup builds the venvs with it;
# `uv python install 3.14` gives one, at `uv python find 3.14`).
# The container smoke test needs Docker: scripts/ci-smoke.sh. So does the
# Docker Compose path test, scripts/ci-compose.sh, which --compose runs with
# venv-full's Python (it builds the image, so it takes a few minutes).
# The optional features: venv-full holds the image's packages, the tracing
# ones included (tests-full requires them); venv-history adds the history
# packages of an image built with HISTORY=1 (tests-history). Both also get the
# test-only pins (config/requirements-test.txt: coverage, hypothesis); tests-full
# runs under coverage and fails under the floor in pyproject.toml (coverage data in
# CI_CACHE). The type checks (mypy, strict, the modules in mypy.ini; then
# scripts/ci-checks.py mypy-loose, check_untyped_defs on the rest of ext/, evals/
# and lab/) run from venv-tools. The Postgres tests
# need a database: they run only when COACH_TEST_DATABASE_URL is set (CI's
# Postgres job sets it) and are reported as allowed skips otherwise.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1

CACHE="${CI_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/coach-mcp-ci}"
PY310="${CI_PY310:-python3.10}"
PY314="${CI_PY314:-python3.14}"
BIN="$CACHE/bin"
FULL="$CACHE/venv-full"
TOOLS="$CACHE/venv-tools"
EVALS="$CACHE/venv-evals"
HISTORYV="$CACHE/venv-history"
SETUP=no
STRICT=no
COMPOSE=no
CHANGED=no
CHANGED_BASE=""
for arg in "$@"; do
	case "$arg" in
	--setup) SETUP=yes ;;
	--strict) STRICT=yes ;;
	--compose) COMPOSE=yes ;;
	--changed) CHANGED=yes ;;
	--changed=?*)
		CHANGED=yes
		CHANGED_BASE=${arg#--changed=}
		;;
	*)
		echo "usage: $0 [--setup] [--strict] [--compose] [--changed[=BASE]]" >&2
		exit 2
		;;
	esac
done

have() { command -v "$1" >/dev/null 2>&1; }

if [ "$SETUP" = yes ]; then
	have "$PY314" || {
		echo "ci-local: $PY314 not found; set CI_PY314" >&2
		exit 1
	}
	mkdir -p "$CACHE"
	rm -rf "$FULL" "$TOOLS" "$EVALS" "$HISTORYV" "$CACHE/pins.json"
	"$PY314" -m venv "$FULL"
	"$FULL/bin/python" -B scripts/ci-checks.py install-full
	"$FULL/bin/python" -m pip install --disable-pip-version-check --require-hashes --no-deps \
		-r config/requirements-test.txt
	"$PY314" -m venv "$HISTORYV"
	"$HISTORYV/bin/python" -B scripts/ci-checks.py install-full
	"$HISTORYV/bin/python" -m pip install --disable-pip-version-check --require-hashes --no-deps \
		-r config/requirements-history.txt
	"$HISTORYV/bin/python" -m pip install --disable-pip-version-check --require-hashes --no-deps \
		-r config/requirements-test.txt
	"$PY314" -m venv "$EVALS"
	"$EVALS/bin/python" -B scripts/ci-checks.py install-full
	"$EVALS/bin/python" -m pip install --disable-pip-version-check --require-hashes -r evals/requirements.txt
	"$EVALS/bin/python" -m pip install --disable-pip-version-check --require-hashes --no-deps \
		-r config/requirements-history.txt
	"$PY314" -m venv "$TOOLS"
	"$TOOLS/bin/python" -m pip install --disable-pip-version-check --require-hashes -r .github/ci-requirements.txt
	scripts/ci-tools.sh "$BIN" actionlint caddy gitleaks hadolint shellcheck
	"$PY314" -B scripts/ci-checks.py local-pins "$CACHE" --write # last: a setup that stopped half way has no file
	echo "ci-local: setup done in $CACHE (CI's full leg uses Python 3.14.11; this one is $("$PY314" -V 2>&1))"
	exit 0
fi

# A venv built before the image moved to another Python (or with an older one) passes tests that CI's
# legs fail: 1.4.2's ctx bug failed only on 3.14. Each built venv must run the Dockerfile's Python minor.
IMAGE_PY=$(sed -n 's/^FROM python:\([0-9][0-9]*\.[0-9][0-9]*\)\..*/\1/p' Dockerfile)
stale=no
built=no
for v in "$FULL" "$TOOLS" "$EVALS" "$HISTORYV"; do
	[ -x "$v/bin/python" ] || continue
	built=yes
	got=$("$v/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo unknown)
	if [ "$got" != "$IMAGE_PY" ]; then
		echo "ci-local: $v runs Python $got; the image and CI run $IMAGE_PY" >&2
		stale=yes
	fi
done
if [ "$stale" = yes ]; then
	echo "ci-local: run scripts/ci-local.sh --setup to rebuild the venvs (CI_PY314 names the Python to use)" >&2
	exit 1
fi
any_python() { if have "$PY310"; then echo "$PY310"; else echo python3; fi; }
# Venvs of older pins fail tests that pass in CI, or pass what fails there (December 2026: 19 packages off).
if [ "$built" = yes ] && ! "$(any_python)" -B scripts/ci-checks.py local-pins "$CACHE" --check >&2; then
	echo "ci-local: the venvs in $CACHE do not match the pins: run scripts/ci-local.sh --setup to rebuild them" >&2
	exit 1
fi

RESULTS=()
step() { # step NAME COMMAND...
	local name=$1
	shift
	echo "--- $name"
	if "$@"; then RESULTS+=("PASS  $name"); else RESULTS+=("FAIL  $name"); fi
}
skip() { # skip NAME REASON
	echo "--- $1: skipped: $2"
	if [ "$STRICT" = yes ]; then RESULTS+=("FAIL  $1 (cannot run here: $2)"); else RESULTS+=("SKIP  $1: $2"); fi
}
tool() { # the pinned binary from --setup, else the one on PATH, else nothing
	if [ -x "$BIN/$1" ]; then echo "$BIN/$1"; elif have "$1"; then command -v "$1"; fi
}
files() { git ls-files -z --cached --others --exclude-standard "$@"; }

evals_offline() { # the eval tests, then each committed baseline graded again and compared with its files
	local d rc=0
	# The history eval tests skip without the history packages: here a missing package fails.
	"$EVALS/bin/python" -B -c 'import evals.harness.history as h; assert h.available(), "history packages missing"' ||
		return 1
	# Every eval test, failing on a skip scripts/ci-eval-tests.py does not list (as CI's evals job).
	"$EVALS/bin/python" -B scripts/ci-eval-tests.py || return 1
	for d in evals/baselines/*/; do
		[ -d "$d/transcripts" ] || continue
		"$EVALS/bin/python" -B -m evals grade "$d" --check || rc=1
	done
	return "$rc"
}
coverage_report() { # coverage_report PYTHON DATAFILE: combine the per-process files, report, check the floor
	COVERAGE_FILE="$2" "$1" -B -m coverage combine --rcfile=pyproject.toml --quiet &&
		COVERAGE_FILE="$2" "$1" -B -m coverage report --rcfile=pyproject.toml
}
tests_in_ext() { # tests_in_ext PYTHON MODULE...: the named test modules of ext/tests/, run from inside ext/
	local py=$1
	shift
	(cd ext && PYTHONPATH="$PWD/tests${PYTHONPATH:+:$PYTHONPATH}" "$py" -B -m unittest "$@")
}
shellcheck_all() { files -- '*.sh' | xargs -0 "$1"; }
gitleaks_files() { # the files git would commit: tracked and new, ignored ones left out
	local tmp f rc=0
	tmp=$(mktemp -d)
	while IFS= read -r -d '' f; do
		[ -f "$f" ] || continue
		mkdir -p "$tmp/$(dirname "$f")"
		cp -p "$f" "$tmp/$f"
	done < <(files)
	"$1" dir --redact --no-banner --no-color --verbose "$tmp" || rc=$?
	rm -rf "$tmp"
	return "$rc"
}

# ruff three times: the rules of ruff.toml, the format ([format] there; `ruff format .` fixes it), then each
# file ruff.toml lets over its size limits against its own recorded size (ruff-ratchet.json) and the
# repository's ceiling (SIZE_CEILING in scripts/cichecks/sizes.py). Before them, the 800-line rule and the import
# direction (scripts/ci-structure.py size and imports), which need no tool.
lint_steps() {
	step file-size "$(any_python)" -B scripts/ci-structure.py size
	step imports "$(any_python)" -B scripts/ci-structure.py imports
	if [ -x "$TOOLS/bin/ruff" ]; then
		step ruff "$TOOLS/bin/ruff" check --no-cache .
		step ruff-format "$TOOLS/bin/ruff" format --check --no-cache .
		step ruff-ratchet "$(any_python)" -B scripts/ci-checks.py complexity --ruff "$TOOLS/bin/ruff"
	elif have ruff; then
		step ruff ruff check --no-cache .
		step ruff-format ruff format --check --no-cache .
		step ruff-ratchet "$(any_python)" -B scripts/ci-checks.py complexity
	else
		skip ruff "no ruff (run --setup)"
		skip ruff-format "no ruff (run --setup)"
		skip ruff-ratchet "no ruff (run --setup)"
	fi
	if [ -x "$TOOLS/bin/mypy" ]; then
		step mypy "$TOOLS/bin/mypy"
		step mypy-loose "$(any_python)" -B scripts/ci-checks.py mypy-loose --mypy "$TOOLS/bin/mypy"
	else
		skip mypy "no mypy in the tools venv (run --setup)"
		skip mypy-loose "no mypy in the tools venv (run --setup)"
	fi
}

PY=$(any_python)

# Standard library checks both modes run. --changed runs the lab's bundle list always (2 seconds) and the rest of
# the lab's checks, as CI's stdlib job has them, only when the change reaches the lab (about a minute).
quick_checks() {
	step claims "$PY" -B scripts/ci-checks.py claims
	step pin-drift "$PY" -B scripts/ci-checks.py pin-drift
	step version "$PY" -B scripts/ci-checks.py version
	if have docker; then # the CLI only: no daemon is needed
		step compose "$PY" -B scripts/ci-checks.py compose
	else
		skip compose "no docker CLI"
	fi
	step lab-bundle "$PY" -B lab/make_bundle.py --check
}
lab_checks() {
	step lab-tests "$PY" -B -m unittest discover -s lab
	step lab-testsets "$PY" -B lab/testsets/check_testset.py
	step lab-notebook "$PY" -B lab/cloud/make_run2_notebook.py --check
}

# --changed: the test modules scripts/ci-changed.py names, each suite in one process the way its tests are
# written to run (ext/tests from inside ext/, scripts/tests from the repository root), then the lint steps.
if [ "$CHANGED" = yes ]; then
	TEST_PY=$PY
	if [ -x "$FULL/bin/python" ]; then TEST_PY="$FULL/bin/python"; fi
	chosen=$("$PY" -B scripts/ci-changed.py ${CHANGED_BASE:+"$CHANGED_BASE"}) || exit 2
	ext_mods=()
	script_mods=()
	eval_mods=()
	lab=no
	while IFS= read -r m; do
		case "$m" in
		ext/tests/*) ext_mods+=("$(basename "$m" .py)") ;;
		scripts/tests/*) script_mods+=("$m") ;;
		lab) lab=yes ;;
		evals/tests/*) eval_mods+=("evals.tests.$(basename "$m" .py)") ;;
		esac
	done <<<"$chosen"
	if [ "${#ext_mods[@]}" -gt 0 ]; then
		step "tests-changed ext (${#ext_mods[@]} modules)" tests_in_ext "$TEST_PY" "${ext_mods[@]}"
	fi
	if [ "${#script_mods[@]}" -gt 0 ]; then
		step "tests-changed scripts/tests (${#script_mods[@]} modules)" env PATH="$BIN:$PATH" "$TEST_PY" -B -m unittest "${script_mods[@]}"
	fi
	if [ "${#eval_mods[@]}" -gt 0 ]; then
		if [ -x "$EVALS/bin/python" ]; then
			step "tests-changed evals/tests (${#eval_mods[@]} modules)" "$EVALS/bin/python" -B scripts/ci-eval-tests.py "${eval_mods[@]}"
		else
			skip "tests-changed evals/tests" "no evals venv (run --setup)"
		fi
	fi
	if [ "${#ext_mods[@]}" -eq 0 ] && [ "${#script_mods[@]}" -eq 0 ] && [ "${#eval_mods[@]}" -eq 0 ]; then
		echo "--- tests-changed: no test module is touched by the change"
	fi
	quick_checks
	if [ "$lab" = yes ]; then lab_checks; fi
	lint_steps
	echo
	echo "ci-local --changed summary (a quick check: the full set is scripts/ci-local.sh, and CI):"
	printf '  %s\n' "${RESULTS[@]}"
	for r in "${RESULTS[@]}"; do
		case "$r" in FAIL*) exit 1 ;; esac
	done
	exit 0
fi

if have "$PY310"; then
	step tests-stdlib env -u REQUIRE_UPSTREAM "$PY310" -B scripts/ci-unittest.py
else
	skip tests-stdlib "$PY310 not found (set CI_PY310)"
fi

if [ -x "$FULL/bin/python" ]; then
	caddy=$(tool caddy)
	step verify-env "$FULL/bin/python" -B scripts/ci-checks.py verify-env
	# The pinned tools go first on PATH: the release-check tests run gitleaks.
	if "$FULL/bin/python" -c "import coverage" 2>/dev/null; then
		rm -rf "$CACHE/coverage"
		mkdir -p "$CACHE/coverage"
		step tests-full env PATH="$BIN:$PATH" REQUIRE_UPSTREAM=1 REQUIRE_TELEMETRY=1 CADDY="${caddy:-}" \
			COVERAGE_FILE="$CACHE/coverage/.coverage" \
			"$FULL/bin/python" -B -m coverage run --rcfile=pyproject.toml scripts/ci-unittest.py
		step coverage coverage_report "$FULL/bin/python" "$CACHE/coverage/.coverage"
	else
		step tests-full env PATH="$BIN:$PATH" REQUIRE_UPSTREAM=1 REQUIRE_TELEMETRY=1 CADDY="${caddy:-}" \
			"$FULL/bin/python" -B scripts/ci-unittest.py
		skip coverage "no coverage in the full venv (run --setup)"
	fi
	if [ -n "$caddy" ]; then
		step e2e "$FULL/bin/python" -B scripts/e2e-local.py --work "$CACHE/e2e" --caddy "$caddy" \
			--server-port "${CI_E2E_SERVER_PORT:-8340}" --edge-port "${CI_E2E_EDGE_PORT:-8341}"
	else
		skip e2e "no caddy (run --setup)"
	fi
	# The skills and the check-in form through the real server, over stdio and HTTP, with clients that show
	# forms (as CI's tests (full) job); it needs mcp 2.x and upstream, which this venv has.
	step e2e-skills-forms "$FULL/bin/python" -B scripts/e2e-skills-forms.py
else
	skip verify-env "no full venv (run scripts/ci-local.sh --setup)"
	skip tests-full "no full venv (run scripts/ci-local.sh --setup)"
	skip e2e "no full venv (run scripts/ci-local.sh --setup)"
	skip e2e-skills-forms "no full venv (run scripts/ci-local.sh --setup)"
fi

# pip check in the venvs with the history, test-only and eval packages on top of the image's (installed
# with --no-deps): only the deliberate conflicts, as CI's tests-history and evals-offline jobs check.
if [ -x "$HISTORYV/bin/python" ]; then
	step pip-check-history "$HISTORYV/bin/python" -B scripts/ci-checks.py pip-check
	# With COACH_TEST_DATABASE_URL set, the Postgres tests must run too.
	require_db=0
	if [ -n "${COACH_TEST_DATABASE_URL:-}" ]; then require_db=1; fi
	step tests-history env PATH="$BIN:$PATH" REQUIRE_UPSTREAM=1 REQUIRE_TELEMETRY=1 REQUIRE_HISTORY=1 REQUIRE_DATABASE="$require_db" \
		CADDY="$(tool caddy)" "$HISTORYV/bin/python" -B scripts/ci-unittest.py
else
	skip pip-check-history "no history venv (run --setup)"
	skip tests-history "no history venv (run --setup)"
fi

if [ -x "$EVALS/bin/python" ]; then
	step pip-check-evals "$EVALS/bin/python" -B scripts/ci-checks.py pip-check
	step evals-offline evals_offline
else
	skip pip-check-evals "no evals venv (run --setup)"
	skip evals-offline "no evals venv (run --setup)"
fi

lint_steps

for t in shellcheck hadolint actionlint gitleaks; do
	path=$(tool "$t")
	if [ -z "$path" ]; then
		skip "$t" "no $t (run --setup)"
		continue
	fi
	case "$t" in
	shellcheck) step shellcheck shellcheck_all "$path" ;;
	hadolint) step hadolint "$path" --no-color Dockerfile ;;
	actionlint) step actionlint env PATH="$BIN:$PATH" "$path" -no-color ;;
	gitleaks)
		if git rev-parse --verify -q HEAD >/dev/null; then
			step gitleaks-history "$path" git --redact --no-banner --no-color --verbose .
		else
			skip gitleaks-history "no commit yet"
		fi
		step gitleaks-files gitleaks_files "$path"
		;;
	esac
done

step text-scan "$PY" -B scripts/ci-checks.py text-scan
quick_checks
lab_checks
# The history venv holds every feature package (telemetry and history), so their metadata is checked too.
if [ -x "$HISTORYV/bin/python" ]; then
	step licenses "$HISTORYV/bin/python" -B scripts/ci-checks.py licenses
else
	step licenses "$PY" -B scripts/ci-checks.py licenses
fi
if [ -x "$TOOLS/bin/python" ]; then
	step pip-audit "$TOOLS/bin/python" -B scripts/ci-checks.py audit
else
	skip pip-audit "no tools venv (run --setup)"
fi

if [ "$COMPOSE" = yes ]; then
	if ! have docker || ! docker info >/dev/null 2>&1; then
		skip compose-path "no Docker daemon"
	elif [ ! -x "$FULL/bin/python" ]; then
		skip compose-path "no full venv (run --setup)"
	else
		step compose-path env COMPOSE_TEST_PYTHON="$FULL/bin/python" scripts/ci-compose.sh
	fi
fi

echo
echo "ci-local summary (container smoke test: scripts/ci-smoke.sh; Compose path: --compose; both need Docker):"
printf '  %s\n' "${RESULTS[@]}"
for r in "${RESULTS[@]}"; do
	case "$r" in FAIL*) exit 1 ;; esac
done
