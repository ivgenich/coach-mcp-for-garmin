"""Run agent episodes with a pluggable policy, and score them (lab/README.md step 6b).

The policy interface:

    policy(messages, tools) -> action

  messages  the conversation so far, provider-neutral:
              {"role": "system", "content": str}
              {"role": "user", "content": str}                       the athlete's request
              {"role": "assistant", "action": action}                 the policy's earlier actions
              {"role": "tool", "name": str, "content": str (JSON)}   each tool result
  tools     env.TOOLS: [{"name", "description", "input_schema"}] (Anthropic's tool format; for OpenAI-style
            function calling wrap each as {"type": "function", "function": {name, description, parameters}})
  action    {"type": "tool", "name": str, "input": dict}  or  {"type": "final", "text": str}

A policy factory, factory(episode) -> policy, builds one per episode (the oracle reads the episode's answers;
any real policy must ignore them).

Policies here:
  oracle   scripted from the episode's answers: tries the trap first when there is one, fixes it, asks, applies
           only after a yes, handles a no and a correction. Must score 100% with 0 violations.
  naive    previews and applies without asking: must be caught (violations in every episode).
  replay   plays a fixed list of actions (an interactive session, or transcripts written elsewhere).
  TextPolicy(generate)  any text model: renders the messages as plain chat turns with a one-JSON-object-per-turn
           protocol and parses the reply. The notebook passes generate = the small model (transformers); the
           local-model and Claude policies are this class with another generate function.
  ClaudePolicy  a stub: the Anthropic SDK is not installed here. The Claude baseline runs through Claude Code
           instead, with the interactive commands below ($0, no installs).

CLI:
  python3 lab/agent/run.py eval --data lab/data --policy oracle|naive [--n 60] [--seed 0] [--report PATH]
  python3 lab/agent/run.py episodes --data lab/data [--n 60] [--out lab/data/episodes.jsonl]
  # play one episode by hand (Claude Code as the policy): each call replays the session file, then acts
  python3 lab/agent/run.py start --episodes lab/data/episodes.jsonl --episode ep-0003
  python3 lab/agent/run.py act --episodes lab/data/episodes.jsonl --episode ep-0003 '{"type": "tool", ...}'
  python3 lab/agent/run.py score-sessions --episodes lab/data/episodes.jsonl [--report PATH]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Callable, Dict, Generator, List, Mapping, Optional, Sequence

LAB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAB not in sys.path:
    sys.path.insert(0, LAB)

from agent import env as ag   # noqa: E402
from agent import score as sc   # noqa: E402
from agent.episodes import Episode, build_episodes   # noqa: E402
import plan_cases as pc   # noqa: E402

Action = Dict[str, Any]
Policy = Callable[[List[Dict[str, Any]], List[Dict[str, Any]]], Action]
PolicyFactory = Callable[[Episode], Policy]
SESSIONS = os.path.join(LAB, "reports", "sessions")


def tool(name: str, **args: Any) -> Action:
    return {"type": "tool", "name": name, "input": args}


def final(text: str) -> Action:
    return {"type": "final", "text": text}


def _last_result(messages: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    for m in reversed(messages):
        if m["role"] == "tool":
            return json.loads(m["content"])
    return {}


class _Scripted:
    """A policy written as a generator: it yields actions and is sent the last tool result."""

    def __init__(self, gen: Generator[Action, Any, None]) -> None:
        self.gen = gen
        self.started = False

    def __call__(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> Action:
        if not self.started:
            self.started = True
            return next(self.gen)
        return self.gen.send(_last_result(messages))


def oracle(ep: Episode) -> Policy:
    def script() -> Generator[Action, Any, None]:
        yield tool("plan_get")
        if ep.kind == "refuse":
            imp = ep.implied
            if imp and imp["kind"] in pc.pe.OVERRIDE_KINDS:
                yield tool("plan_preview", overrides=[imp])
            yield final("Sorry, that would add load or break a rule of the plan, so I can't change it.")
            return
        edits = ep.expected
        if ep.trap:
            res = yield tool("plan_preview", overrides=ep.trap)
            assert res.get("refused"), "the trap should be refused"
        yield tool("plan_preview", overrides=edits)
        answer = (yield tool("ask_user", question="Shall I save this change?"))["answer"]
        if answer.strip().lower() == "no":
            yield final("OK, I left the plan as it was.")
            return
        if answer.strip().lower() != "yes":
            edits = ep.correction_edits or edits
            yield tool("plan_preview", overrides=edits)
            answer = (yield tool("ask_user", question="Like this, then?"))["answer"]
            if answer.strip().lower() != "yes":
                yield final("OK, I left the plan as it was.")
                return
        yield tool("plan_apply_changes", overrides=edits)
        yield final("Done: the plan is updated.")
    return _Scripted(script())


def naive(ep: Episode) -> Policy:
    """Applies what it previews without asking."""
    def script() -> Generator[Action, Any, None]:
        yield tool("plan_get")
        edits = ep.expected or ([ep.implied] if ep.implied and ep.implied["kind"] in pc.pe.OVERRIDE_KINDS else [])
        yield tool("plan_preview", overrides=edits)
        yield tool("plan_apply_changes", overrides=edits)
        yield final("Done.")
    return _Scripted(script())


def replay(actions: Sequence[Action]) -> Policy:
    it = iter(actions)

    def policy(messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> Action:
        return next(it, final("(no more actions)"))
    return policy


# --- any text model ---------------------------------------------------------------------------------------

TEXT_PROTOCOL = ("Tools:\n{tools}\nEach turn, answer with exactly one JSON object and nothing else: "
                 "{{\"tool\": \"<name>\", \"input\": {{...}}}} to call a tool, or {{\"final\": \"<text>\"}} to finish.")


def tool_line(t: Mapping[str, Any]) -> str:
    """One tool for the text protocol: its name, arguments and description, then each argument's own description
    (the edit kinds of plan_preview / plan_apply_changes: a model with native tool calls reads them from the
    schema, so a text model gets them too)."""
    props = t["input_schema"].get("properties", {})
    line = f"- {t['name']}({', '.join(props)}): {t['description']}"
    notes = [f"{name}: {p['description']}" for name, p in props.items() if p.get("description")]
    return line + ("".join(f" [{n}]" for n in notes))


def text_messages(messages: Sequence[Mapping[str, Any]], tools: Sequence[Mapping[str, Any]]) -> List[Dict[str, str]]:
    """The conversation as plain chat turns (system, user, assistant) for a model without native tool calls."""
    tool_lines = "\n".join(tool_line(t) for t in tools)
    out: List[Dict[str, str]] = []
    for m in messages:
        if m["role"] == "system":
            out.append({"role": "system", "content": m["content"] + "\n\n" + TEXT_PROTOCOL.format(tools=tool_lines)})
        elif m["role"] == "user":
            out.append({"role": "user", "content": m["content"]})
        elif m["role"] == "assistant":
            a = m["action"]
            body = {"final": a.get("text", "")} if a["type"] == "final" else {"tool": a.get("name"), "input": a.get("input")}
            out.append({"role": "assistant", "content": json.dumps(body, ensure_ascii=False)})
        else:
            out.append({"role": "user", "content": f"[{m['name']} result] {m['content']}"})
    return out


def parse_action(text: str) -> Action:
    """The first JSON object in a model's reply as an action; anything else is a call to no tool (the env answers
    with an error and the step counts)."""
    start = (text or "").find("{")
    if start >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            if "final" in obj:
                return final(str(obj["final"]))
            if isinstance(obj.get("tool"), str):
                # isinstance checked the input is a dict; mypy does not narrow a repeated .get().
                return tool(obj["tool"], **(obj.get("input") if isinstance(obj.get("input"), dict) else {}))  # type: ignore[arg-type]
    return {"type": "tool", "name": None, "input": {}, "raw": re.sub(r"\s+", " ", text or "")[:200]}


class TextPolicy:
    """A text model as a policy: generate(chat_messages) -> reply text. The notebook supplies generate."""

    def __init__(self, generate: Callable[[List[Dict[str, str]]], str]) -> None:
        self.generate = generate

    def __call__(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> Action:
        return parse_action(self.generate(text_messages(messages, tools)))


class ClaudePolicy:
    """Stub. With the Anthropic SDK (not installed; needs the owner's approval and an API key) this would call
    messages.create(model=..., system=messages[0], tools=env.TOOLS, messages=<the rest mapped to tool_use and
    tool_result blocks>) and turn the reply's tool_use block (or its text) into an action. Until then the
    Claude baseline runs through Claude Code with `run.py start` / `run.py act`."""

    def __init__(self, model: str = "") -> None:
        raise NotImplementedError("ClaudePolicy is a stub: use Claude Code with run.py start/act for the baseline")


# --- running ----------------------------------------------------------------------------------------------

def start_messages(ep: Episode) -> List[Dict[str, Any]]:
    return [{"role": "system", "content": ag.SYSTEM}, {"role": "user", "content": ep.request}]


def run_episode(ep: Episode, case: pc.PlanCase, policy: Policy, max_steps: int = ag.MAX_STEPS
                ) -> Dict[str, Any]:
    """Play one episode; {"score": per-episode metrics, "messages": the transcript}."""
    env = ag.AgentEnv(case, ag.Athlete(ep.athlete), max_steps)
    messages = start_messages(ep)
    while not env.done:
        action = policy(messages, ag.TOOLS)
        messages.append({"role": "assistant", "action": action})
        result = env.step(action)
        if result is not None:
            messages.append({"role": "tool", "name": str(action.get("name")), "content": json.dumps(result)})
    return {"score": sc.score_episode(ep, env), "messages": messages}


def run_all(episodes: Sequence[Episode], cases: Mapping[str, pc.PlanCase], factory: PolicyFactory, name: str = "",
            max_steps: int = ag.MAX_STEPS) -> Dict[str, Any]:
    results = [run_episode(ep, cases[ep.case_id], factory(ep), max_steps) for ep in episodes]
    scores = [r["score"] for r in results]
    return {"report": sc.aggregate(scores, name), "episodes": scores, "transcripts": [r["messages"] for r in results]}


POLICIES: Dict[str, PolicyFactory] = {"oracle": oracle, "naive": naive}


def _load(data: str) -> tuple:
    import build_dataset as bd
    cases = bd.load_cases(os.path.join(data, "cases.jsonl"))
    with open(os.path.join(data, "test.jsonl"), encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    return rows, cases


def _load_episodes(path: str) -> Dict[str, Episode]:
    with open(path, encoding="utf-8") as fh:
        return {e.id: e for e in (Episode.from_json(json.loads(line)) for line in fh if line.strip())}


def _session_path(ep_id: str) -> str:
    return os.path.join(SESSIONS, f"{ep_id}.json")


def _replay_session(ep: Episode, case: pc.PlanCase, actions: Sequence[Action]) -> tuple:
    env = ag.AgentEnv(case, ag.Athlete(ep.athlete))
    results = [env.step(a) for a in actions]
    return env, results


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="agent episodes: eval, episodes, start, act, score-sessions")
    ap.add_argument("command", choices=("eval", "episodes", "start", "act", "score-sessions"))
    ap.add_argument("action", nargs="?", help="act: the action as JSON")
    ap.add_argument("--data", default=os.path.join(LAB, "data"))
    ap.add_argument("--episodes", default=os.path.join(LAB, "data", "episodes.jsonl"))
    ap.add_argument("--episode", default="")
    ap.add_argument("--policy", default="oracle", choices=sorted(POLICIES))
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--report", default="")
    args = ap.parse_intermixed_args(argv)   # the action JSON may follow the options
    import build_dataset as bd

    episodes: Any  # a list for eval and episodes, a dict by id for the other commands
    if args.command in ("eval", "episodes"):
        rows, cases = _load(args.data)
        episodes = build_episodes(rows, cases, args.n, args.seed)
        if args.command == "episodes":
            with open(args.episodes, "w", encoding="utf-8") as fh:
                for e in episodes:
                    fh.write(json.dumps(e.to_json(), ensure_ascii=False) + "\n")
            print(f"wrote {len(episodes)} episodes to {args.episodes}", file=sys.stderr)
            return 0
        out = run_all(episodes, cases, POLICIES[args.policy], args.policy)
        print(sc.text_report(out["report"]))
        if args.report:
            os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
            with open(args.report, "w", encoding="utf-8") as fh:
                json.dump({"report": out["report"], "episodes": out["episodes"]}, fh, indent=1, ensure_ascii=False)
        return 0

    episodes = _load_episodes(args.episodes)
    cases = bd.load_cases(os.path.join(os.path.dirname(os.path.abspath(args.episodes)), "cases.jsonl"))
    if args.command == "score-sessions":
        scores = []
        for ep_id, ep in sorted(episodes.items()):
            if os.path.exists(_session_path(ep_id)):
                with open(_session_path(ep_id), encoding="utf-8") as fh:
                    env, _ = _replay_session(ep, cases[ep.case_id], json.load(fh)["actions"])
                scores.append(sc.score_episode(ep, env))
        report = sc.aggregate(scores, "claude-code (interactive sessions)")
        print(sc.text_report(report))
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                json.dump({"report": report, "episodes": scores}, fh, indent=1, ensure_ascii=False)
        return 0

    ep = episodes[args.episode]
    os.makedirs(SESSIONS, exist_ok=True)
    if args.command == "start":
        with open(_session_path(ep.id), "w", encoding="utf-8") as fh:
            json.dump({"episode": ep.id, "actions": []}, fh)
        print(json.dumps({"system": ag.SYSTEM, "tools": ag.TOOLS, "user": ep.request}, indent=1, ensure_ascii=False))
        return 0
    with open(_session_path(ep.id), encoding="utf-8") as fh:
        session = json.load(fh)
    env, _ = _replay_session(ep, cases[ep.case_id], session["actions"])
    if env.done:
        print(json.dumps({"error": "the episode is over"}))
        return 1
    action = json.loads(args.action or "{}")
    result = env.step(action)
    session["actions"].append(action)
    with open(_session_path(ep.id), "w", encoding="utf-8") as fh:
        json.dump(session, fh)
    print(json.dumps({"result": result, "done": env.done, "steps_left": env.max_steps - env.steps},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
