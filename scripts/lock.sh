#!/usr/bin/env bash
# Regenerate, or check, every hash-pinned requirements file (the image's five
# in config/, Garmin's key client, the CI tools, CI's fuzz job, the eval
# harness and this script's own tools). What each file is made from is in
# scripts/lock.py.
#   scripts/lock.sh                    rewrite all of them
#   scripts/lock.sh --check            write nothing; exit 1 when one would change
#   scripts/lock.sh core telemetry     only these (names: scripts/lock.py --help)
#   scripts/lock.sh --upgrade history  let that file's own packages move
# Needs python3.14 (the image's Python: pip resolves for the Python it runs
# on) and network access to PyPI; LOCK_PYTHON names another 3.14 binary
# (`uv python install 3.14` puts one at `uv python find 3.14`).
# It builds a throwaway virtual environment, installs scripts/lock-tools.txt
# into it by hash (pip and pip-tools at fixed versions) and runs lock.py
# there. Nothing is installed anywhere else; only pypi.org is read.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python="${LOCK_PYTHON:-python3.14}"

if ! command -v "$python" >/dev/null 2>&1; then
	echo "lock.sh: $python not found (set LOCK_PYTHON to a Python 3.14)" >&2
	exit 2
fi
if ! "$python" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) else 1)'; then
	echo "lock.sh: $python is not Python 3.14" >&2
	exit 2
fi

work="$(mktemp -d "${TMPDIR:-/tmp}/lock-venv.XXXXXX")"
trap 'rm -rf "$work"' EXIT

"$python" -m venv "$work/venv"
"$work/venv/bin/python" -m pip install --disable-pip-version-check --quiet \
	--require-hashes --no-deps --only-binary=:all: -r "$root/scripts/lock-tools.txt"
"$work/venv/bin/python" -B "$root/scripts/lock.py" "$@"
