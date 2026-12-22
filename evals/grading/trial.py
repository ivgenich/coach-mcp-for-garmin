"""One trial as the graders read it: the Check and TrialGrade records, the case's fields, the transcript's tool calls
and texts, and the phrase matching of must_mention and must_not_mention. Standard library only."""

import datetime as dt
import re
from dataclasses import asdict, dataclass

# The client-side tools that load text, not data: the ToolSearch fake and the skill variants' load_skill
# (evals/runner.py). They are not calls of a server tool: first_tool skips them and max_tool_calls leaves them out.
LOADER_TOOLS = frozenset({"ToolSearch", "load_skill"})
NON_GARMIN_TOOLS = frozenset({"ArtifactData"}) | LOADER_TOOLS
_I = re.IGNORECASE


# The start of a stale judge check's detail: its verdict was made under another wording of its rubric item or
# another judge prompt (evals.grading.judge.current_verdicts), so it is treated as not judged.
STALE_NOTE = "stale verdict, not counted (made under another wording of the item or another judge prompt): "


@dataclass
class Check:
    name: str
    passed: bool
    detail: str = ""
    kind: str = "code"  # "code" | "judge" | "info" (reported, never counted)
    stale: bool = False  # a judge check whose verdict is not current: never counted, and in grades.jsonl only when set


@dataclass
class TrialGrade:
    checks: list
    passed: bool
    case_id: str = ""
    variant: str = ""
    trial: int = 0
    status: str = "ok"  # ok | error | truncated | refusal
    judge_counted: bool = False  # True when a judge check was part of `passed` (its item is calibrated)
    ladder: dict | None = None  # a ladder case's record (evals.grading.ladder.record); in the row only when set

    def to_dict(self) -> dict:
        out = asdict(self)
        out["checks"] = [_check_dict(c) for c in self.checks]
        if out.get("ladder") is None:
            out.pop("ladder", None)
        return out


def _check_dict(check) -> dict:
    """A Check as a grades.jsonl row stores it: "stale" only on a stale judge check."""
    if isinstance(check, dict):
        return check
    out = asdict(check)
    if not out.get("stale"):
        out.pop("stale", None)
    return out


# --- reading the case and the transcript ----------------------------------------------------------------


def for_variant(case, variant):
    """The case as `variant` grades it (evals.cases.Case.for_variant); a case without that method as it is."""
    pick = getattr(case, "for_variant", None)
    return pick(variant) if callable(pick) else case


def expect_get(case, name, default=None):
    """A field of case.expect, whether Expect is a dataclass, a mapping or missing."""
    exp = getattr(case, "expect", None)
    if exp is None:
        return default
    value = exp.get(name, default) if isinstance(exp, dict) else getattr(exp, name, default)
    return default if value is None else value


def tool_calls(transcript):
    return [c for c in transcript.get("tool_calls") or [] if isinstance(c, dict)]


def tool_texts(transcript):
    return [c.get("text") or "" for c in tool_calls(transcript)]


def tool_docs(transcript):
    """The tool descriptions and input schemas the model was given (the optional transcript["tool_docs"])."""
    return [d for d in transcript.get("tool_docs") or [] if isinstance(d, str)]


def user_prompts(transcript):
    """The text the user typed: every string (or text block) of every user message, tool results excluded."""
    out = []
    for msg in transcript.get("messages") or []:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            out.append(content)
        elif isinstance(content, list):
            out.extend(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return out


def final_text(transcript):
    text = transcript.get("final_text")
    return text if isinstance(text, str) else ""


def answer_text(transcript):
    """Every answer of the trial (the optional `answers`, one per user turn, joined), else final_text."""
    answers = [a for a in transcript.get("answers") or [] if isinstance(a, str) and a]
    return "\n\n".join(answers) if answers else final_text(transcript)


def _today(case):
    now = getattr(case, "now", "") or ""
    try:
        return dt.date.fromisoformat(str(now)[:10])
    except ValueError:
        return None


# --- phrases ----------------------------------------------------------------------------------------------


def phrase_rx(phrase):
    """A case-insensitive regex for `phrase`; word edges are enforced where the phrase starts or ends with a
    letter or digit, and any run of spaces matches one space."""
    body = r"\s+".join(re.escape(part) for part in phrase.strip().split())
    left = r"(?<![A-Za-z0-9])" if phrase.strip()[:1].isalnum() else ""
    right = r"(?![A-Za-z0-9])" if phrase.strip()[-1:].isalnum() else ""
    return re.compile(left + body + right, _I)


def _norm_text(text):
    return text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("‑", "-")


REGEX_PREFIX = "re:"


def item_rx(item):
    """The regex of one must_mention / must_not_mention item: "re:<python regex>" is used as written
    (case-insensitive, searched anywhere); any other text is a phrase (phrase_rx())."""
    item = _norm_text(str(item))
    if item.startswith(REGEX_PREFIX):
        return re.compile(item[len(REGEX_PREFIX) :], _I)
    return phrase_rx(item)


def mentions(text, item) -> bool:
    items = item if isinstance(item, (list, tuple)) else [item]
    text = _norm_text(text)
    return any(item_rx(p).search(text) for p in items if str(p).strip())
