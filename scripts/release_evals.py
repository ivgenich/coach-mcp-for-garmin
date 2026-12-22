"""The eval gate for scripts/release-check.py (R15): what evals/gate.py says about the committed eval baselines.

evals/gate.toml names the full baseline a release must pass (release_baseline, a folder in evals/baselines/). While it
is empty no full baseline exists, so R15 only reports: one INFO line that says so and gives the gate's result on every
committed baseline. Once one is named, a failed gate, a missing folder or a gate that cannot run is a FAIL.

A case added after the named baseline was recorded is a gap in its plan: R15 counts the gaps in its line and does
not fail on them, because a full run costs money (docs/evals.md, "The release gate").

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
NO_BASELINE = "report only: no full baseline is committed (release_baseline in evals/gate.toml is empty)"


def gate_python():
    """A Python 3.11 or newer for the gate: this one when it is new enough, else the newest on PATH; None without."""
    if sys.version_info >= (3, 11):
        return sys.executable
    return next((p for p in (shutil.which(f"python3.{n}") for n in range(14, 10, -1)) if p), None)


def run_gate(tree_dir, name, python):
    """(status, reasons, gaps) of the gate on one baseline of the HEAD tree: its exit status (0 passed, 1 failed,
    anything else: it could not run), its failure lines, and how many case-variants of the default plan are missing."""
    cmd = [python, "-B", "-m", "evals.gate", f"{BASELINES}/{name}", "--allow-subset"]
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "ANTHROPIC_API_KEY")}
    try:
        proc = subprocess.run(
            cmd, cwd=tree_dir, env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.TimeoutExpired):
        return 2, [], 0
    code, out = proc.returncode, proc.stdout
    if code == 0 and "GATE PASSED" not in out or code == 1 and "GATE FAILED" not in out:
        code = 2  # a crash also exits 1: only the gate's own verdict counts
    gaps = re.search(r"part of the default plan \((\d+) gap", out)
    reasons = out.split("GATE FAILED", 1)[1] if "GATE FAILED" in out else ""
    return code, re.findall(r"^  - (.+)$", reasons, re.M), int(gaps.group(1)) if gaps else 0


def _said(name, result):
    code, reasons, gaps = result
    if code == 0:
        text = "passes"
    elif code == 1:
        text = f"fails ({'; '.join(reasons[:3])}" + (f" and {len(reasons) - 3} more)" if len(reasons) > 3 else ")")
    else:
        text = "could not be gated"
    return f"{name} {text}" + (f", {gaps} case-variants of today's default plan not in it" if gaps else "")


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
        result = run_gate(tree_dir, named, python)
        return ("PASS" if result[0] == 0 else "FAIL"), "the full baseline " + _said(named, result)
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
