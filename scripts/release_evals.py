"""The eval gate for scripts/release-check.py (R15): what evals/gate.py says about the committed eval baselines.

evals/gate.toml names the full baseline a release must pass (release_baseline, a folder in evals/baselines/). While it
is empty no full baseline exists, so R15 only reports: one INFO line that says so and gives the gate's result on every
committed baseline. Once one is named, a failed gate, a missing folder or a gate that cannot run is a FAIL.

A case added after the named baseline was recorded is a gap in its plan. A full run costs money, so R15 names the gaps
and passes, but only up to max_plan_gap in evals/gate.toml: a run that lacks more of today's default plan is no full
baseline, and fails (docs/evals.md, "The release gate").

The gate runs from the HEAD tree in its own process: it reads TOML, so it needs Python 3.11 or newer, while
release-check.py itself runs on 3.10. Standard library only; it calls no model and needs no key. A small module of
its own because it is one topic, run by a script that is near the line limit.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

BASELINES = "evals/baselines"
SETTING_RE = re.compile(r'^release_baseline\s*=\s*"([^"]*)"\s*(?:#.*)?$', re.M)
FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SHOWN = 30  # the cases R15 names of those the baseline lacks
NO_BASELINE = "report only: no full baseline is committed (release_baseline in evals/gate.toml is empty)"


def gate_python():
    """A Python 3.11 or newer for the gate: this one when it is new enough, else the newest on PATH; None without."""
    if sys.version_info >= (3, 11):
        return sys.executable
    return next((p for p in (shutil.which(f"python3.{n}") for n in range(14, 10, -1)) if p), None)


def run_gate(tree_dir, name, python, part="--allow-subset"):
    """(status, reasons, gaps) of the gate on one baseline of the HEAD tree: its exit status (0 passed, 1 failed,
    anything else: it could not run), its failure lines, and, read as the full baseline (part "--as-baseline"), what
    of the default plan is missing ("" when nothing is)."""
    cmd = [python, "-B", "-m", "evals.gate", f"{BASELINES}/{name}", part]
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "ANTHROPIC_API_KEY")}
    try:
        proc = subprocess.run(
            cmd, cwd=tree_dir, env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired):
        return 2, [], ""
    code, out = proc.returncode, proc.stdout
    if code == 0 and "GATE PASSED" not in out or code == 1 and "GATE FAILED" not in out:
        code = 2  # a crash also exits 1: only the gate's own verdict counts
    gaps = re.search(r"^Plan: (\d+ of \d+ case-variants of the default plan are missing .+)\.$", out, re.M)
    reasons = out.split("GATE FAILED", 1)[1] if "GATE FAILED" in out else ""
    return code, re.findall(r"^  - (.+)$", reasons, re.M), gaps.group(1) if gaps else ""


def _missing(gaps, reasons):
    """The gate's line on what the baseline lacks, for R15's own line: its first cases by name, and its size unless a
    failure reason already gives it."""
    size, _, names = gaps.partition("): ")
    cases = names.split("; ")
    more = f"; and {len(cases) - SHOWN} more cases (gate --as-baseline names all)" if len(cases) > SHOWN else ""
    lead = "missing" if any(size in r for r in reasons) else f"{size})"
    return f"; {lead}: {'; '.join(cases[:SHOWN])}{more}"


def _said(name, result):
    code, reasons, gaps = result
    if code == 0:
        text = "passes"
    elif code == 1:
        text = f"fails ({'; '.join(reasons[:3])}" + (f" and {len(reasons) - 3} more)" if len(reasons) > 3 else ")")
    else:
        text = "could not be gated"
    return f"{name} {text}" + (_missing(gaps, reasons) if gaps else "")


def check_evals(tree_dir):
    """(status, detail) for R15; status is PASS, FAIL or INFO (reported, stops nothing)."""
    try:
        with open(os.path.join(tree_dir, "evals", "gate.toml"), encoding="utf-8") as f:
            found = SETTING_RE.findall(f.read())
    except OSError:
        return "FAIL", "evals/gate.toml is not in the HEAD tree"
    if len(found) != 1:
        return "FAIL", f"evals/gate.toml has {len(found)} release_baseline settings (expected 1)"
    named = found[0]
    if named and not (FOLDER_RE.match(named) and os.path.isdir(os.path.join(tree_dir, BASELINES, named))):
        return "FAIL", f"release_baseline in evals/gate.toml names no folder of {BASELINES}/"
    python = gate_python()
    if python is None:
        why = "the gate needs Python 3.11 or newer and none is on PATH"
        return ("FAIL", why) if named else ("INFO", f"{NO_BASELINE}; {why}")
    if named:
        result = run_gate(tree_dir, named, python, "--as-baseline")
        return ("PASS" if result[0] == 0 else "FAIL"), "release_baseline " + _said(named, result)
    root = os.path.join(tree_dir, BASELINES)
    names = sorted(n for n in (os.listdir(root) if os.path.isdir(root) else ()) if FOLDER_RE.match(n))
    names = [n for n in names if os.path.isfile(os.path.join(root, n, "grades.jsonl"))]
    results = [(n, run_gate(tree_dir, n, python)) for n in names]
    parts = [NO_BASELINE]
    for code, text in ((0, "pass"), (1, "fail"), (2, "could not be gated")):
        sel = [n for n, r in results if (r[0] if r[0] in (0, 1) else 2) == code]
        if sel:
            parts.append(f"{len(sel)} of {len(results)} partial runs {text}: {', '.join(sel)}")
    return "INFO", "; ".join(parts)
