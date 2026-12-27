"""Replay a recorded run through the real runner and server: no API key, no network, no cost.

    scripts/evals.sh run --replay evals/recordings/tool_search.json --variants api_all,api_deferred,api_core --cases T01,H02
    python -m evals.replay record <run_dir> <out.json>      a recording from a live run's transcripts

A recording is JSON: {"schema": 1, "model": the model it answers as, "source": where its answers come from,
"trials": {"<case id>/<variant>[/t<trial>]": [response, ...]}}. Each response is a Messages API response (a dict:
content, stop_reason, usage). ReplayClient answers the n-th model call of a trial with the n-th response of the
trial's list (n counted from the assistant messages already in the request, so a trial replays from its start);
a key with the trial number wins over the one without. `python -m evals run --replay FILE` runs every selected trial
through the real in-process server and the real grading, with ReplayClient in place of the API; the judge is not
called (no calibrated item counts without a real judge), and the run's config.json records "replay": FILE.

Every request is checked first (check_request) against the API rules the tool-search arms must keep, so a replay
catches a request the real API would answer with a 400:
- a tool with "defer_loading": true never carries cache_control;
- with any deferred tool, the request has a tool search tool, which is not deferred itself;
- at most four cache breakpoints (tools, system blocks, messages, and the top-level automatic one);
- no tool_result answers a server tool's call (an id that starts with "srvtoolu_");
- every tool_reference in the history names a tool of the request;
- nothing before an assistant message with a thinking block has changed since that message came back: system, tools and
  the earlier messages (ReplayClient; Sonnet 5.6 and Opus 5.6 answer 400, "bound to a different conversation").

record(run_dir) turns a run's transcripts into a recording: each assistant message becomes a response (its
stop_reason "tool_use" when it calls a client tool, "pause_turn" when another assistant message follows it, the
trial's own for the last one, else "end_turn"), with zero usage. Replaying it re-runs the
same answers through today's server and graders: what changed is the code, not the model.

Standard library only.
"""

from __future__ import annotations

import argparse
import copy
import itertools
import json
import os
import sys

SCHEMA = 1
MAX_BREAKPOINTS = 4
_ids = itertools.count(1)


class RequestError(ValueError):
    """A request the real API would refuse (400)."""


class ReplayError(LookupError):
    """The recording has no answer for this trial."""


def _is_search_tool(tool: dict) -> bool:
    """The API's own tool search, or the runner's ToolSearch, which answers with tool references."""
    return str(tool.get("type") or "").startswith("tool_search_tool_") or tool.get("name") == "ToolSearch"


def _references(block: dict) -> list:
    """The tools a search's answer refers to: the API's search result, or a tool_result with tool references."""
    content = block.get("content")
    if block.get("type") == "tool_search_tool_result":
        content = (content or {}).get("tool_references")
    elif block.get("type") != "tool_result":
        return []
    return [r["tool_name"] for r in (content if isinstance(content, list) else []) if "tool_name" in r]


def _uncached(node):
    """The request without its cache breakpoints, which are no content."""
    if isinstance(node, dict):
        return {k: _uncached(v) for k, v in node.items() if k != "cache_control"}
    return [_uncached(v) for v in node] if isinstance(node, list) else node


def prefix(request: dict, upto: int) -> str:
    """What stands before message `upto` of the request: system, tools and the earlier messages, as text."""
    parts = [request.get("system"), request.get("tools"), (request.get("messages") or [])[:upto]]
    return json.dumps(_uncached(parts), sort_keys=True)


def _thinks(message: dict) -> bool:
    content = message.get("content")
    return message.get("role") == "assistant" and any(
        isinstance(b, dict) and b.get("type") == "thinking" for b in (content if isinstance(content, list) else [])
    )


def check_request(request: dict) -> None:
    """RequestError for a request that breaks one of the API rules in the module docstring."""
    tools = [t for t in request.get("tools") or [] if isinstance(t, dict)]
    for t in tools:
        if t.get("defer_loading") and "cache_control" in t:
            raise RequestError(f"tool {t.get('name')!r}: cache_control on a deferred tool (the API answers 400)")
    searches = [t for t in tools if _is_search_tool(t)]
    if any(t.get("defer_loading") for t in searches):
        raise RequestError("the tool search tool must not be deferred")
    if any(t.get("defer_loading") for t in tools) and not searches:
        raise RequestError("deferred tools without a tool search tool")
    if tools and all(t.get("defer_loading") for t in tools):
        raise RequestError("every tool is deferred (the API answers 400)")
    marks = sum(1 for t in tools if "cache_control" in t)
    system = request.get("system")
    if isinstance(system, list):
        marks += sum(1 for b in system if isinstance(b, dict) and "cache_control" in b)
    marks += 1 if request.get("cache_control") else 0
    names = {t.get("name") for t in tools}
    for msg in request.get("messages") or []:
        content = msg.get("content") if isinstance(msg, dict) else None
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            marks += 1 if "cache_control" in b else 0
            if b.get("type") == "tool_result" and str(b.get("tool_use_id") or "").startswith("srvtoolu_"):
                raise RequestError("a tool_result answers a server tool's call (srvtoolu_ id)")
            missing = [n for n in _references(b) if n not in names]
            if missing:
                raise RequestError(f"tool reference(s) {missing} not found in the request's tools")
    if marks > MAX_BREAKPOINTS:
        raise RequestError(f"{marks} cache breakpoints, at most {MAX_BREAKPOINTS}")


def load(path: str) -> dict:
    """A recording, checked: ValueError when it is not one."""
    with open(path, encoding="utf-8") as f:
        rec = json.load(f)
    if not isinstance(rec, dict) or rec.get("schema") != SCHEMA or not isinstance(rec.get("trials"), dict):
        raise ValueError(f"{path}: not a recording (schema {SCHEMA} with a trials table)")
    for key, steps in rec["trials"].items():
        if not isinstance(steps, list) or not steps or not all(isinstance(s, dict) for s in steps):
            raise ValueError(f"{path}: trials.{key} must be a non-empty list of responses")
    return rec


class ReplayClient:
    """messages.create from a recording (see the module docstring). begin_trial() names the trial the next calls
    belong to; every request is checked with check_request() and kept in `requests`."""

    def __init__(self, recording: dict):
        self.recording = recording
        self.trials = recording["trials"]
        self.key: tuple = ("", "", 0)
        self.requests: list[dict] = []
        self.prefixes: dict[int, str] = {}  # what stood before each answer of this trial, by its message index
        self.messages = self

    def begin_trial(self, case_id: str, variant: str, trial: int) -> None:
        self.key = (case_id, variant, trial)
        self.prefixes: dict = {}

    def script(self) -> list:
        case_id, variant, trial = self.key
        for key in (f"{case_id}/{variant}/t{trial}", f"{case_id}/{variant}"):
            if key in self.trials:
                return self.trials[key]
        raise ReplayError(f"the recording has no answers for {case_id}/{variant}")

    def create(self, **kwargs):
        request = json.loads(json.dumps(kwargs, default=str))
        check_request(request)
        messages = request.get("messages") or []
        for i, message in enumerate(messages):
            if _thinks(message) and self.prefixes.get(i) != prefix(request, i):
                raise RequestError(f"messages.{i}: the thinking block is bound to a different conversation")
        self.prefixes[len(messages)] = prefix(request, len(messages))
        self.requests.append(request)
        steps = self.script()
        done = sum(1 for m in request.get("messages") or [] if m.get("role") == "assistant")
        if done >= len(steps):
            raise ReplayError(
                f"the recording of {self.key[0]}/{self.key[1]} has {len(steps)} answer(s), call {done + 1}"
            )
        response = copy.deepcopy(steps[done])
        response.setdefault("type", "message")
        response.setdefault("role", "assistant")
        response.setdefault("stop_sequence", None)
        response.setdefault("usage", {"input_tokens": 0, "output_tokens": 0})
        response["id"] = f"msg_replay_{next(_ids):05d}"
        response["model"] = request.get("model")
        return response


def _response(content: list, stop: str) -> dict:
    return {
        "content": content,
        "stop_reason": stop,
        "usage": {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    }


def _stop_of(content: list, last: bool, following: list, tr: dict) -> str:
    """The stop_reason a recorded assistant message had: "tool_use" when it calls a client tool; "pause_turn" when
    another assistant message follows it directly (the runner continues a paused turn without a user message);
    the trial's own for its last message; else "end_turn"."""
    if any(b.get("type") == "tool_use" for b in content if isinstance(b, dict)):
        return "tool_use"
    if following and following[0].get("role") == "assistant":
        return "pause_turn"
    return (tr.get("stop_reason") or "end_turn") if last else "end_turn"


def record(run_dir: str) -> dict:
    """A recording of the run's transcripts (see the module docstring), keyed by case, variant and trial."""
    tdir = os.path.join(run_dir, "transcripts")
    trials: dict = {}
    model = ""
    for name in sorted(os.listdir(tdir)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(tdir, name), encoding="utf-8") as f:
            tr = json.load(f)
        model = model or tr.get("model") or ""
        messages = tr.get("messages") or []
        at = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
        steps = []
        for n, i in enumerate(at):
            content = messages[i].get("content") if isinstance(messages[i].get("content"), list) else []
            steps.append(_response(content, _stop_of(content, n == len(at) - 1, messages[i + 1 : i + 2], tr)))
        if steps:
            trials[f"{tr['case_id']}/{tr['variant']}/t{tr['trial']}"] = steps
    return {"schema": SCHEMA, "model": model, "source": f"recorded from {os.path.basename(run_dir)}", "trials": trials}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m evals.replay", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record", help="a recording from a run's transcripts")
    r.add_argument("run_dir")
    r.add_argument("out")
    args = p.parse_args(argv)
    if os.path.exists(args.out):
        print(f"refused: {args.out} exists")
        return 2
    rec = record(args.run_dir)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(json.dumps(rec, indent=1, ensure_ascii=False) + "\n")
    print(f"recorded {len(rec['trials'])} trials into {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
