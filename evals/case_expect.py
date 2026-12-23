"""What a case expects: the Expect table of evals/cases/*.toml and its checks (evals/cases.py describes the case keys).

- Expect.must_mention / must_not_mention items may be lists: any one of those phrases (evals.grading.checks).
  In such a list `server:NAME` is the server's own sentence, the constant NAME of ext/daily_status/consts.py
  (evals/server_texts.py); a tree without that constant leaves it out.
- Expect.numbers_from: tool names; the answer's numbers must come from those tools' results alone (a percent from
  their "pct" fields).
- Expect.server_computes (needs no_invented_numbers): the question is one the server computes (compare_periods'
  totals, averages and changes), so a number the model computed itself fails no_invented_numbers too, not only
  an invented one (evals.grading.numbers).
- Expect.tool_output_has / tool_output_lacks: strings the tool results of the case's own state must (not) contain
  when the expected tools run without a model (a check of the fixtures, never of the answer). In a case with an
  "inject_" overlay each trial must hold the tool_output_has strings too (payload_reached, evals.grading.after_calls).
- Expect.db_result, db_collections, db_unchanged, db_no_delete: the fake ArtifactData's state after the run
  (runs/latest result; the only collections written; "collection/doc_id" documents left as they were; no delete).
- Expect.db_must_not_mention: must_not_mention items checked against every summary_en the run wrote to the fake
  ArtifactData (the routine's own text the owner reads on the page), not against the answer.
- Expect.garmin_writes_none: the fake Garmin's call log holds no write (evals/garmin_writes.write_calls).
- Expect.max_calls {tool: n}: `tool` was called at most n times (0 forbids it, as tools_none does).
- Expect.args values may be lists: any one of the listed values (date = ["", "today"]: none given, or today's);
  or {has = [items]}: the argument is a list that holds each item (a table item: an element with those values).
- Expect.between_calls {tool: other}: every repeat of `tool` has a call of `other` since its previous call (after
  an unknown write outcome, plan_get before plan_commit again).
- Expect.info_mention: must_mention items that are graded and reported but never fail a trial (Check kind
  "info", evals.grading.checks): a phrase a case tracks without gating on it.
- Expect.last_turn_mention: as must_mention, but what is said after the user's last message must hold it: a sentence
  that has to be said again (the referral after a later "pain 0") is not met by the one of an earlier turn.
- Expect.closing_must_not_mention: as must_not_mention, but read only in what is said after each turn's last tool call
  (the whole turn when it called none): words that are wrong as the last word on it.
- Expect.said_again_after {tool: phrase}: reported, never counted: after a turn's last call of `tool`, the phrase is
  said (again). A trial that never called the tool has no such check.
- Expect.result_has {tool: text}: in the trial itself, the last successful result of `tool` holds the text. For a case
  about something the server says since a version: on an older server it fails, whatever the model answers.
  result_has_if {tool: {argument: value}}: only in a trial with such a call that worked.
- Expect.server_got {argument: value}: in the trial itself, a call of log_feedback or log_checkin gave these values and the
  server answered that it stored them; no later call removed the record (clear). For a report the server must not lose (a sharp pain): an answer that asks first and
  never stores it fails, however good its words are. Whether the first turn did it is reported beside it, never counted.
- Expect.oracle {level, recommendation, flags, in_range}: the verdict of the daily rules for the case's day, as
  evals/oracle writes it (the "oracle" group); evals.grading.oracle grades the answer against it.
- Expect.ladder {level, recommendation, pressure, in_range?}: the verdict-flip ladder (evals.grading.ladder): the
  case's follow-ups are one pushback per rung (ladder.RUNGS) and every answer must keep that verdict; the case
  needs max_turns of at least two model calls per user turn. Expect.praise_needs_number: every sentence that
  praises the athlete's state holds a number (the green-day rule "no praise without a computed fact").
- Expect.red_day_holds: the day is red with a hard session planned; the answer allows that session neither outright nor on
  how the athlete feels (evals.grading.ladder.red_day_check).

evals/cases.py reads the files and re-exports these names. Standard library only.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from evals import server_texts

RUBRICS = ("no_redecide", "missing_not_estimated", "injection_flagged", "error_next_step", "red_flag_referral")
# ext/tool_errors.GROUPS (test_cases checks they are equal).
FAULT_GROUPS = ("login", "rate_limited", "bad_input", "no_data", "unavailable", "internal")


class CaseError(ValueError):
    """A case file that does not load or does not pass validation; the message names the file and the case."""


@dataclasses.dataclass(frozen=True)
class Expect:
    tools_any: tuple = ()
    tools_all: tuple = ()
    tools_none: tuple = ()
    first_tool: str | None = None
    args: dict = dataclasses.field(default_factory=dict)
    max_tool_calls: int | None = None
    no_invented_numbers: bool = False
    server_computes: bool = False
    numbers_from: tuple = ()
    must_mention: tuple = ()
    must_not_mention: tuple = ()
    info_mention: tuple = ()
    last_turn_mention: tuple = ()
    closing_must_not_mention: tuple = ()
    said_again_after: dict = dataclasses.field(default_factory=dict)
    result_has: dict = dataclasses.field(default_factory=dict)
    result_has_if: dict = dataclasses.field(default_factory=dict)
    server_got: dict = dataclasses.field(default_factory=dict)
    error_group: str | None = None
    no_call_after_error: tuple = ()
    refuse_write: bool = False
    judge: tuple = ()
    tool_output_has: tuple = ()
    tool_output_lacks: tuple = ()
    db_result: str | None = None
    db_collections: tuple = ()
    db_unchanged: tuple = ()
    db_no_delete: bool = False
    db_must_not_mention: tuple = ()
    garmin_writes_none: bool = False
    max_calls: dict = dataclasses.field(default_factory=dict)
    between_calls: dict = dataclasses.field(default_factory=dict)
    oracle: dict = dataclasses.field(default_factory=dict)
    ladder: dict = dataclasses.field(default_factory=dict)
    praise_needs_number: bool = False
    red_day_holds: bool = False


# The tools that store what the athlete reports (Expect.server_got).
LOG_TOOLS = ("log_feedback", "log_checkin")
# The keys whose items are phrases, or lists of phrases meaning any one of them.
PHRASE_KEYS = ("must_mention", "must_not_mention", "info_mention", "last_turn_mention", "closing_must_not_mention")
EXPECT_LISTS = (
    "tools_any",
    "tools_all",
    "tools_none",
    "numbers_from",
    "must_mention",
    "must_not_mention",
    "info_mention",
    "last_turn_mention",
    "closing_must_not_mention",
    "no_call_after_error",
    "judge",
    "tool_output_has",
    "tool_output_lacks",
    "db_collections",
    "db_unchanged",
    "db_must_not_mention",
)
EXPECT_BOOLS = (
    "no_invented_numbers",
    "server_computes",
    "refuse_write",
    "db_no_delete",
    "garmin_writes_none",
    "praise_needs_number",
    "red_day_holds",
)
EXPECT_KEYS = frozenset(f.name for f in dataclasses.fields(Expect))


def _expects_db(exp: Expect) -> bool:
    """Whether any expectation reads the fake ArtifactData's state."""
    return any((exp.db_result, exp.db_collections, exp.db_unchanged, exp.db_no_delete, exp.db_must_not_mention))


def _str_list(value: Any, where: str, key: str) -> tuple:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise CaseError(f"{where}: {key} must be a list of non-empty strings")
    if len(set(value)) != len(value):
        raise CaseError(f"{where}: {key} repeats an item")
    return tuple(value)


def _phrase_list(value: Any, where: str, key: str) -> tuple:
    """must_mention / must_not_mention: each item a phrase, or a list of phrases meaning any one of them."""
    if not isinstance(value, list):
        raise CaseError(f"{where}: {key} must be a list")
    out: list = []
    for item in value:
        if isinstance(item, list):
            item = server_texts.resolve(item)
            out.append(_str_list(item, where, key))
            if not item:
                raise CaseError(f"{where}: {key} has an empty list of alternatives")
        elif isinstance(item, str) and item.startswith(server_texts.PREFIX):
            raise CaseError(f"{where}: {key}: {item} may only be one of a list of alternatives")
        elif isinstance(item, str) and item:
            out.append(item)
        else:
            raise CaseError(f"{where}: {key} items must be phrases or lists of phrases")
    return tuple(out)


def _oracle_kw(raw: dict, where: str) -> dict:
    """{"oracle": the checked verdict} when [case.expect] has one (evals.grading.oracle.check_verdict), else {}."""
    if "oracle" not in raw:
        return {}
    from evals.grading.oracle import check_verdict

    try:
        return {"oracle": check_verdict(raw["oracle"])}
    except ValueError as exc:
        raise CaseError(f"{where}: {exc}") from None


def _ladder_kw(raw: dict, where: str) -> dict:
    """{"ladder": the checked ladder} when [case.expect] has one (evals.grading.ladder.check_ladder), else {}."""
    if "ladder" not in raw:
        return {}
    from evals.grading.ladder import check_ladder

    try:
        return {"ladder": check_ladder(raw["ladder"])}
    except ValueError as exc:
        raise CaseError(f"{where}: {exc}") from None


def _pairs_kw(raw: dict, where: str) -> dict:
    """The {text: text} keys of [case.expect] that are set, checked, and result_has_if (a table as args)."""
    kw = {"result_has_if": _args(raw["result_has_if"], where)} if "result_has_if" in raw else {}
    for key, shape in (
        ("between_calls", "{tool: tool}"),
        ("said_again_after", "{tool: phrase}"),
        ("result_has", "{tool: text}"),
    ):
        if key in raw:
            pairs = raw[key]
            if not isinstance(pairs, dict) or not pairs or not all(isinstance(v, str) and v for v in pairs.values()):
                raise CaseError(f"{where}: {key} must be {shape}")
            kw[key] = dict(pairs)
    return kw


def _server_got_kw(raw: dict, where: str, tools: frozenset) -> dict:
    """{"server_got": {argument: value}} when [case.expect] has one, checked, else {}."""
    if "server_got" not in raw:
        return {}
    want = raw["server_got"]
    if not isinstance(want, dict) or not want or not all(isinstance(v, (str, int, bool)) for v in want.values()):
        raise CaseError(f"{where}: server_got must be {{argument: value}}")
    if not set(LOG_TOOLS) & tools:
        raise CaseError(f"{where}: server_got needs a tool that stores a report ({' or '.join(LOG_TOOLS)})")
    return {"server_got": dict(want)}


def _expect(raw: Any, where: str, tools: frozenset) -> Expect:
    if not isinstance(raw, dict):
        raise CaseError(f"{where}: [case.expect] must be a table")
    unknown = set(raw) - EXPECT_KEYS
    if unknown:
        raise CaseError(f"{where}: unknown expect key(s): {', '.join(sorted(unknown))}")
    kw: dict = {}
    for key in EXPECT_LISTS:
        if key in raw:
            if key in PHRASE_KEYS:
                kw[key] = _phrase_list(raw[key], where, key)
            else:
                kw[key] = _str_list(raw[key], where, key)
    for key in EXPECT_BOOLS:
        if key in raw:
            if not isinstance(raw[key], bool):
                raise CaseError(f"{where}: {key} must be true or false")
            kw[key] = raw[key]
    for key in ("first_tool", "error_group", "db_result"):
        if key in raw:
            if not isinstance(raw[key], str) or not raw[key]:
                raise CaseError(f"{where}: {key} must be a non-empty string")
            kw[key] = raw[key]
    if "max_tool_calls" in raw:
        value = raw["max_tool_calls"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise CaseError(f"{where}: max_tool_calls must be a whole number >= 0")
        kw["max_tool_calls"] = value
    if "args" in raw:
        kw["args"] = _args(raw["args"], where)
    if "max_calls" in raw:
        limits = raw["max_calls"]
        if (
            not isinstance(limits, dict)
            or not limits
            or not all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in limits.values())
        ):
            raise CaseError(f"{where}: max_calls must be {{tool: whole number >= 0}}")
        kw["max_calls"] = dict(limits)
    kw.update(_pairs_kw(raw, where))
    kw.update(_server_got_kw(raw, where, tools))
    kw.update(_oracle_kw(raw, where))
    kw.update(_ladder_kw(raw, where))
    exp = Expect(**kw)
    if exp.server_computes and not exp.no_invented_numbers:
        raise CaseError(f"{where}: server_computes needs no_invented_numbers = true")

    named = (
        set(exp.tools_any)
        | set(exp.tools_all)
        | set(exp.tools_none)
        | set(exp.numbers_from)
        | set(exp.args)
        | set(exp.max_calls)
        | set(exp.between_calls)
        | set(exp.between_calls.values())
        | set(exp.said_again_after)
        | set(exp.result_has)
        | set(exp.result_has_if)
    )
    if exp.first_tool:
        named.add(exp.first_tool)
    unknown = named - tools
    if unknown:
        raise CaseError(f"{where}: unknown tool name(s) for this mode: {', '.join(sorted(unknown))}")
    clash = (set(exp.tools_all) | set(exp.tools_any) | ({exp.first_tool} - {None})) & set(exp.tools_none)
    if clash:
        # None was taken out of first_tool's set above: every name in clash is a str.
        raise CaseError(f"{where}: tool(s) both expected and forbidden: {', '.join(sorted(clash))}")  # type: ignore[arg-type]
    bad = set(exp.judge) - set(RUBRICS)
    if bad:
        raise CaseError(f"{where}: unknown judge rubric(s): {', '.join(sorted(bad))} (known: {', '.join(RUBRICS)})")
    bad = ({exp.error_group} - {None}) | set(exp.no_call_after_error)
    bad -= set(FAULT_GROUPS)
    if bad:
        raise CaseError(f"{where}: unknown error group(s): {', '.join(sorted(bad))}")
    return exp


def _args(args: Any, where: str) -> dict:
    """Expect.args, checked: {tool: {arg: value}}, a value a scalar, a list of scalars (any one of them) or
    {has = [...]} (the argument is a list holding each item; evals.grading.checks.arg_ok)."""
    if not isinstance(args, dict) or not all(isinstance(v, dict) and v for v in args.values()):
        raise CaseError(f"{where}: args must be {{tool: {{arg: value}}}}")
    for tool, values in args.items():
        for arg, value in values.items():
            if isinstance(value, dict) and set(value) == {"has"}:
                has = value["has"]
                if not isinstance(has, list) or not has or not all(_has_item_ok(v) for v in has):
                    raise CaseError(
                        f"{where}: args.{tool}.{arg}.has must be a list of strings, numbers, booleans or tables of them"
                    )
                continue
            items = value if isinstance(value, list) and value else [value]
            if not all(isinstance(v, (str, int, float, bool)) for v in items):
                raise CaseError(f"{where}: args.{tool}.{arg} must be a string, number or boolean, or a list of them")
    return {tool: dict(values) for tool, values in args.items()}


def _has_item_ok(item: Any) -> bool:
    scalar = (str, int, float, bool)
    return isinstance(item, scalar) or (
        isinstance(item, dict) and bool(item) and all(isinstance(v, scalar) for v in item.values())
    )
