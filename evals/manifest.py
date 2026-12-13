"""What an eval run ran: the manifest in its config.json, and each trial's fingerprint (docs/evals.md,
"What a run records").

A pass rate means little without what produced it: the code, the texts the model read, the models and the
rules. The manifest records them, so two runs can be compared and a change other than the one under test shows
up (evals.grading.report.compare).

- build(): the manifest known before the first trial: git (commit, tree, dirty), the harness version, the
  models, the server's version and rules versions, the judge's prompt, rubric and calibration, hashes of the
  case files and fixtures, and the Project text's source and SHA-256 (--project-file in an A/B).
- fingerprint(): the hashes of what one trial's model saw: the system text after the clock line, the server
  instructions and the Project text it holds (None when the variant leaves them out), the server tools as the
  server lists them (up front or behind ToolSearch) and the user turns. The runner stores it in each transcript as "fingerprint". A variant that builds the
  system prompt from other texts passes them here.
- transcript_fingerprint(): the stored fingerprint, or for a transcript written before the manifest (1.2.5)
  the parts its system text and tool docs still give ("system" and "tools").
- prompts(): a finished run's fingerprints, counted per kind and hash (the manifest's "prompts").
- tool_hashes(): each server tool's description and schema as a hash, over a run's transcripts (the manifest's
  "tool_docs"), so a changed description shows up by its tool's name.

A hash is the first 16 hex characters of a SHA-256, as the judge's rubric hashes. Standard library only.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import json
import os
import platform
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MANIFEST_VERSION = 1
HASH_LEN = 16
FINGERPRINT_KINDS = ("system", "instructions", "project_text", "tools", "user")
# (name, file, constant): the server's rules versions, read with ast (never imported: no upstream needed).
RULES = (
    ("daily", "ext/daily_status/consts.py", "RULES_VERSION"),
    ("weekly", "ext/weekly_status/base.py", "RULES_VERSION"),
    ("compare_periods", "ext/compare_periods.py", "RULES_VERSION"),
    ("analyze_activity", "ext/analyze_activity/rules.py", "ANALYSIS_RULES_VERSION"),
    ("plan", "ext/plan_engine/__init__.py", "RULES_VERSION"),
    ("plan_fitness", "ext/plan_fitness.py", "FITNESS_RULES_VERSION"),
    ("plan_review", "ext/plan_review/rules.py", "REVIEW_RULES_VERSION"),
    ("history", "ext/history_extract.py", "RULES_VERSION"),
)
# Judge prompt versions, whichever name evals/grading/judge.py exposes (JUDGE_PROMPT_VERSION from 1.2.5).
JUDGE_VERSION_NAMES = ("JUDGE_PROMPT_VERSION", "PROMPT_VERSION", "JUDGE_VERSION")
# Judge files that are records, not prompt: the labels and calibration change without changing the request.
JUDGE_RECORDS = ("calibration.json", "labels.jsonl")


def text_hash(text: str | None) -> str | None:
    """The hash of a text; None for None or an empty text (nothing was sent)."""
    if not text:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:HASH_LEN]


def data_hash(value) -> str:
    """The hash of a JSON value (keys sorted)."""
    blob = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:HASH_LEN]


def file_hash(path) -> str | None:
    """The hash of a file's bytes; None when it cannot be read."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:HASH_LEN]
    except OSError:
        return None


def tree_hash(folder) -> str | None:
    """One hash over every file under folder (relative paths and contents, sorted); None when it has none."""
    root = Path(folder)
    files = sorted(p for p in root.rglob("*") if p.is_file()) if root.is_dir() else []
    if not files:
        return None
    return data_hash([[p.relative_to(root).as_posix(), file_hash(p)] for p in files])


def after_clock(system: str) -> str:
    """The system text after its first paragraph, the clock line (evals.runner.build_system)."""
    return (system or "").partition("\n\n")[2]


def tools_hash(names, docs) -> str | None:
    """The hash of the server tools as sent: each name with its description and input schema (the transcript's
    tool_docs). None when no tool was sent."""
    pairs = [[str(n), str(d)] for n, d in zip(names, docs)]
    return data_hash(pairs) if pairs else None


def fingerprint(
    system: str,
    tool_names,
    tool_docs,
    *,
    instructions: str | None = None,
    project_text: str | None = None,
    user_turns=(),
) -> dict:
    """What one trial's model saw, as hashes (FINGERPRINT_KINDS). `system` is the whole system prompt (its clock
    line is left out: it changes with every case); `instructions` and `project_text` are the server instructions
    and the Project text the system prompt holds, None when the variant leaves one out; `tool_names` and
    `tool_docs` the server tools sent (evals.runner.tool_docs); `user_turns` the case's user turns."""
    return {
        "system": text_hash(after_clock(system)),
        "instructions": text_hash(instructions),
        "project_text": text_hash(project_text),
        "tools": tools_hash(tool_names, tool_docs),
        "user": data_hash([str(t) for t in user_turns]) if user_turns else None,
    }


def documented_tools(transcript: dict) -> list:
    """The names of the server tools whose texts are in the transcript's tool_docs, in the same order: a deferred
    variant's loaded_tools (its "tools" lists every server tool, its tool_docs only the loaded ones; an API
    tool-search arm's core_tools come first), else the
    first names of "tools" (the server tools come first there, the client tools after them)."""
    docs = transcript.get("tool_docs") or []
    if transcript.get("core_tools") is not None:  # an API tool-search arm: its core tools, then those it found
        names = list(transcript.get("core_tools") or []) + list(transcript.get("loaded_tools") or [])
        return list(dict.fromkeys(names))[: len(docs)]
    if transcript.get("deferred_tools") is not None:
        return list(transcript.get("loaded_tools") or [])[: len(docs)]
    return list(transcript.get("tools") or [])[: len(docs)]


def transcript_fingerprint(transcript: dict) -> dict:
    """The transcript's fingerprint; for one written before the manifest, only what its own fields give: the
    system text after the clock line and, when it holds "tool_docs" (the 2026-11-24 baselines do not), the
    server tools (their names come first in "tools", the client tools after them). A kind it cannot give is
    left out, so compare() does not take it for a change."""
    stored = transcript.get("fingerprint")
    if isinstance(stored, dict):
        return {k: stored.get(k) for k in FINGERPRINT_KINDS}
    out = {"system": text_hash(after_clock(transcript.get("system") or ""))}
    docs = transcript.get("tool_docs") or []
    if docs and transcript.get("deferred_tools") is None:  # a deferred trial's docs are not every tool it had
        out["tools"] = tools_hash(documented_tools(transcript), docs)
    return out


def prompts(fingerprints) -> dict:
    """{kind: {hash: trials}} over a run's fingerprints (a kind no trial sent is left out)."""
    out: dict = {}
    for fp in fingerprints:
        for kind in FINGERPRINT_KINDS:
            h = (fp or {}).get(kind)
            if h:
                out.setdefault(kind, {})
                out[kind][h] = out[kind].get(h, 0) + 1
    return {kind: dict(sorted(counts.items())) for kind, counts in out.items()}


def tool_hashes(transcripts) -> dict:
    """{tool name: hash of its description and input schema} over transcripts (their "tool_docs", named by
    documented_tools()). A tool sent with two different texts in one run gets a sorted list."""
    seen: dict = {}
    for tr in transcripts:
        for name, doc in zip(documented_tools(tr), tr.get("tool_docs") or []):
            seen.setdefault(str(name), set()).add(text_hash(str(doc)))
    return {name: (next(iter(h)) if len(h) == 1 else sorted(h)) for name, h in sorted(seen.items())}


# --- before the run ---------------------------------------------------------------------------------------


def _git(root, *args) -> str | None:
    try:
        p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def git_state(root=REPO, env=None) -> dict:
    """{"commit", "tree", "dirty"}: the commit checked out (GITHUB_SHA when git cannot say; "" when neither
    can), its tree id, and whether the checkout differs from it (tracked changes or new files git does not
    ignore). tree and dirty are None outside git."""
    env = os.environ if env is None else env
    commit = (_git(root, "rev-parse", "--verify", "HEAD") or "").strip()
    if not commit:
        return {"commit": env.get("GITHUB_SHA", ""), "tree": None, "dirty": None}
    tree = (_git(root, "rev-parse", "--verify", "HEAD^{tree}") or "").strip() or None
    status = _git(root, "status", "--porcelain")
    return {"commit": commit, "tree": tree, "dirty": None if status is None else bool(status.strip())}


def _constant(path: Path, name: str):
    """A module-level literal assigned to `name` in a Python file, read with ast; None when there is none."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value_node = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value_node = [node.target], node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            try:
                value = ast.literal_eval(value_node)
            except ValueError:
                return None
            return list(value) if isinstance(value, tuple) else value
    return None


def server_state(root=REPO) -> dict:
    """{"version", "rules": {name: version}}: the server version (ext/version.py) and its rules versions."""
    root = Path(root)
    return {
        "version": _constant(root / "ext" / "version.py", "VERSION"),
        "rules": {name: _constant(root / rel, const) for name, rel, const in RULES},
    }


def judge_state(model: str | None) -> dict:
    """The judge: its model, prompt version when evals/grading/judge.py exposes one, the judge's own prompt
    fingerprint ("prompt": {"version", "hash"} from prompt_fingerprint(), the value grades.jsonl rows and
    calibration.json store), hashes of its system prompt, of judge.py (the request it builds), of the rubric file
    and of any other prompt file in evals/judge/, and the rubric items that are calibrated (only those count
    toward a pass)."""
    out: dict = {"model": model}
    try:  # the module, not the judge() function evals.grading exports under the same name
        judge_mod = importlib.import_module("evals.grading.judge")
    except ImportError:  # the run itself would fail to grade; the manifest says what it can
        return out
    out["version"] = next(
        (getattr(judge_mod, n) for n in JUDGE_VERSION_NAMES if isinstance(getattr(judge_mod, n, None), (str, int))),
        None,
    )
    fingerprint = getattr(judge_mod, "prompt_fingerprint", None)
    try:
        out["prompt"] = fingerprint() if callable(fingerprint) else None
    except Exception:  # noqa: BLE001 - reported only; grading builds the same request and fails there if it must
        out["prompt"] = None
    system = getattr(judge_mod, "SYSTEM", None)
    out["system"] = text_hash(system) if isinstance(system, str) else None
    out["code"] = file_hash(judge_mod.__file__)
    judge_dir = Path(getattr(judge_mod, "JUDGE_DIR", REPO / "evals" / "judge"))
    out["files"] = {
        p.name: file_hash(p)
        for p in sorted(judge_dir.iterdir() if judge_dir.is_dir() else [])
        if p.is_file() and p.suffix in (".toml", ".md", ".txt", ".json") and p.name not in JUDGE_RECORDS
    }
    try:
        out["calibrated"] = sorted(judge_mod.calibrated_items())
    except Exception:  # noqa: BLE001 - the calibration file is only reported here; grading reads it again
        out["calibrated"] = None
    return out


def build(
    *,
    model: str,
    judge_model: str | None,
    cases_dir,
    harness_version: int,
    root=REPO,
    env=None,
    project_text: dict | None = None,
) -> dict:
    """The manifest known before the first trial (prompts and served models are added at the end). project_text is
    evals.variants.ProjectText.record() of the Project text the run sends ({"source", "sha256", "tree_sha256"}:
    the working tree's, or --project-file's in an A/B), None when no variant of the run sends one."""
    root = Path(root)
    cases_dir = Path(cases_dir)
    case_files = sorted(cases_dir.glob("*.toml")) if cases_dir.is_dir() else []
    return {
        "version": MANIFEST_VERSION,
        "harness": harness_version,
        "git": git_state(root, env),
        "python": platform.python_version(),
        "models": {"under_test": model, "judge": judge_model},
        "server": server_state(root),
        "judge": judge_state(judge_model),
        "cases": {p.name: file_hash(p) for p in case_files},
        "fixtures": tree_hash(root / "evals" / "fixtures"),
        "project_text": project_text,
    }


def finish(manifest: dict, transcripts) -> dict:
    """The manifest with what the trials sent: "prompts" (prompts()), "tool_docs" (tool_hashes()) and the
    models' "served" (every model id the API answered as)."""
    transcripts = list(transcripts)
    served = sorted({m for tr in transcripts for m in (tr.get("served_models") or []) if m})
    return {
        **manifest,
        "prompts": prompts(transcript_fingerprint(tr) for tr in transcripts),
        "tool_docs": tool_hashes(transcripts),
        "models": {**manifest.get("models", {}), "served": served},
    }
