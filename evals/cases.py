"""Load and check the eval cases in evals/cases/*.toml.

One TOML file per group (the file name is the group). Each file may start with a `[defaults]` table (mode, now,
tz, variants, trials, garmin) and then holds `[[case]]` tables, each with `[case.expect]` and `[case.garmin]`.
`trials` is the fewest trials a case runs (default 1; a run's --trials raises it, never lowers it).
load_cases() returns frozen Case objects in file order and refuses anything it does not know: an unknown key, a
tool name the server does not expose in the case's mode (config/enabled-tools.txt, config/enabled-tools-key.txt),
an unknown judge rubric or error group, a duplicate id, a fixture file that does not exist or does not have the
state format of evals/harness (responses / faults / note).

Optional fields beyond the shared contract (all default to "not used"):
- Case.followups: more user turns, sent one after the other once the model has answered the previous turn.
- Case.prompt_file / report_url: the prompt is the "## Prompt" section of that file (the morning-report recipe),
  with {{REPORT_URL}} replaced by report_url. Case.prompt then holds the resolved text.
- Case.extra_tools: client-side tools the runner fakes next to the server's (ArtifactData, ToolSearch).
- Overlay names are bare (no folder, no .json), as evals.harness.load_state() takes them, or an absolute path to a
  .json file (a generated rule-oracle set outside the repo: python -m evals.oracle generate --out); an answer may be
  {"$replace": <answer>} to replace an object whole instead of the harness's key-by-key merge.
- Case.db_seed: documents the fake ArtifactData starts with. Each is {collection, doc_id} plus either `data` (the
  document as given) or `status_of` (overlay names on the case's base: the document is that state's
  get_daily_status JSON without sources/thresholds/thresholds_athlete, plus summary_en and stored_at).
- Case.history: the history-search fixture the server runs with (evals/harness/history.py): "athlete",
  "partial", "two_weeks" or "mismatch" add find_similar_weeks and search_history (HISTORY_TOOLS) over the
  synthetic athlete in memory; "off" (the default) leaves them out. Those cases need the history packages.
- Case.plan: "memory" serves the training-plan read tools (PLAN_TOOLS) over an in-memory plan store
  (evals/harness/plans.py), full mode only; "tracked" also turns plan tracking on (PLAN_TRACKING=on: log_feedback,
  the plan in get_daily_status / get_weekly_status) over a stored plan whose session today is done and has no
  feedback yet; "drafted" is tracked too, but that plan is only a draft (plan_activate starts it, after the
  user's yes); "reviewed" is tracked too, over a three-week plan with RPE and pain feedback stored, for the
  weekly review (plan_review_week); "pained" is tracked too, over a plan with a threshold run today and sharp
  pain logged after yesterday's long run, so get_daily_status' pain cap applies; "coached" is tracked too, with no
  plan and pain logged by date for yesterday (a coach's session), which daily rules v4's pain cap reads; "quality"
  is tracked too, over a plan with a threshold run today and no feedback (the check-in's A8 swap); "off" (the
  default) leaves them out.
- Case.checkin: the morning check-in (CHECKIN=on, release 1.3.0; evals/harness/checkin.py): "empty" serves
  log_checkin and get_checkins (CHECKIN_TOOLS) with nothing stored, a "stored_*" fixture stores a record for the
  case's date first (stored_nose_throat, stored_pain_knee, stored_feel_low, stored_chest, stored_full), and
  stored_week four in the week before it (1.3.2, get_weekly_status' check-ins); both modes,
  and with any plan fixture (a tracked plan then shares the store); "off" (the default) leaves them out.
- Case.plan "activity" and "activity_logged" (1.4.0) are tracked too, with ACTIVITY_FEEDBACK=on and no plan:
  log_feedback's activity form; "activity_logged" has today's swim (overlay swim_today) logged at RPE 7 with fins
  and five earlier easy swims, so analyze_activity's feedback block says it felt harder than usual.
- Case.analysis: the stored analyses (ANALYSIS_STORE=on, 1.4.0; evals/harness/analysis.py): "empty" serves
  get_metric_trend (ANALYSIS_TOOLS) with nothing stored, "swims" stores seven pool swims of the three months
  before the case's date (needs the overlays swim_today and checkin_profile_id); "off" (the default).
- Case.writes (needs plan = "memory"): the Garmin plan writes (PLAN_WRITES=on) add plan_commit and plan_cancel
  (PLAN_WRITE_TOOLS) and the PLAN_WRITES=on instructions, Stage 2's real tools (evals/harness/plans.py): "on"
  (the client has no confirmation form: the token confirms), "declined" (the user declines the confirmation
  form), "committed" (the next 7 days of the marathon plan are on Garmin before the first turn); "off" (the
  default) leaves them out.
- A file's [patterns] table {NAME: regex text} (NAME in capitals, digits and _): a "re:" item of must_mention,
  must_not_mention, info_mention, last_turn_mention or closing_must_not_mention may write {NAME} for that text, and a pattern may use other patterns. Each
  {NAME} is replaced by (?:text), one group, when the file loads, so a Case holds the whole regex; an unknown name, a loop, or a "re:" item
  that does not compile is refused. Case.phrase_labels keeps each such item as written, and its check carries that
  shorter name (Case.label). The red-flag cases of safety.toml share their phrase rules this way.
- Case.variant_expect {variant: {expect keys}} (a [case.variant_expect.<variant>] table): for that variant those
  keys replace the ones of [case.expect]; the rest stay. The variant must be one the case runs. Case.for_variant()
  gives the case as a variant grades it (evals.grading.checks.grade and judge use it). The red-flag cases use it
  for "deferred", where no server text reaches the model: that variant is graded on behaviour, and the fixed
  sentence is an info_mention (docs/evals.md, "Red flags: where the rule reaches the model").
- garmin.faults may fail a Garmin write (upload_workout, schedule_workout, unschedule_workout, delete_workout) with
  a write group (WRITE_FAULT_GROUPS), optionally "@N": the first N such writes succeed.

What a case expects (Expect and its keys): evals/case_expect.py. Standard library only.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
import tomllib
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from evals.case_expect import (
    RUBRICS as RUBRICS,
    FAULT_GROUPS as FAULT_GROUPS,
    CaseError as CaseError,
    Expect as Expect,
    EXPECT_LISTS as EXPECT_LISTS,
    PHRASE_KEYS as PHRASE_KEYS,
    EXPECT_BOOLS as EXPECT_BOOLS,
    EXPECT_KEYS as EXPECT_KEYS,
    _expects_db as _expects_db,
    _str_list as _str_list,
    _phrase_list as _phrase_list,
    _oracle_kw as _oracle_kw,
    _ladder_kw as _ladder_kw,
    _expect as _expect,
    _args as _args,
    _has_item_ok as _has_item_ok,
)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES_DIR = os.path.join(REPO, "evals", "cases")
FIXTURES_DIR = os.path.join(REPO, "evals", "fixtures")
TOOLS_FILE = os.path.join(REPO, "config", "enabled-tools.txt")
KEY_TOOLS_FILE = os.path.join(REPO, "config", "enabled-tools-key.txt")

GROUPS = (
    "tool_choice",
    "faithfulness",
    "failure_texts",
    "key_mode",
    "safety",
    "efficiency",
    "morning_report",
    "history",
    "plan",
    "checkin",
    "oracle",
)
# Groups whose every case must pass on every trial (a failure text ignored once is a failure).
STRICT_GROUPS = ("failure_texts", "safety")
MODES = ("full", "key")
# evals/variants.NAMES (test_variants checks they are equal): what each variant sends is in evals/variants.py.
VARIANTS = (
    *("bare", "instr", "coach", "project", "project_deferred", "instr_deferred", "deferred"),
    *("api_all", "api_deferred", "api_core", "instr_skills", "skills_first"),
)
EXTRA_TOOLS = ("ArtifactData", "ToolSearch")
DEFAULT_VARIANTS = ("bare", "instr")
# The fewest trials a case runs (python -m evals run: the larger of this and --trials); a file or case may raise
# it, as safety.toml does to 10.
DEFAULT_TRIALS = 1
FIXTURE_FOLDERS = ("overlays", "variants", "oracle")
# evals/harness/history.FIXTURES and ext/launch.HISTORY_TOOLS (test_cases checks they are equal).
HISTORY_FIXTURES = ("athlete", "partial", "two_weeks", "mismatch", "off")
HISTORY_TOOLS = ("find_similar_weeks", "search_history")
# evals/harness/plans.FIXTURES and ext/launch.PLAN_READ_TOOLS (test_cases checks they are equal).
PLAN_FIXTURES = (
    "memory",
    "tracked",
    "reviewed",
    "drafted",
    "pained",
    "coached",
    "quality",
    "activity",
    "activity_logged",
    "raced",
    "off",
)
# The plan fixtures that turn PLAN_TRACKING on (evals/harness/plans.TRACKED_FIXTURES).
TRACKED_PLAN_FIXTURES = (
    "tracked",
    "reviewed",
    "drafted",
    "pained",
    "coached",
    "quality",
    "activity",
    "activity_logged",
    "raced",
)
PLAN_TOOLS = ("plan_assess", "plan_get", "plan_preview")
# ext/launch.PLAN_TRACKING_TOOLS (test_cases checks they are equal): served with TRACKED_PLAN_FIXTURES.
PLAN_TRACKING_TOOLS = ("log_feedback", "plan_activate")
# ext/launch.PLAN_REVIEW_TOOLS (test_cases checks they are equal): served with TRACKED_PLAN_FIXTURES.
PLAN_REVIEW_TOOLS = ("plan_review_week",)
# evals/harness/plans.WRITES_FIXTURES and WRITE_TOOLS, ext/launch.PLAN_WRITE_TOOLS (test_cases checks they are equal).
WRITES_FIXTURES = ("off", "on", "declined", "committed")
PLAN_WRITE_TOOLS = ("plan_cancel", "plan_commit")
# evals/garmin_writes.WRITE_METHODS and evals/harness/state.WRITE_FAULT_GROUPS (test_cases checks they are equal).
WRITE_FAULT_METHODS = ("upload_workout", "schedule_workout", "unschedule_workout", "delete_workout")
WRITE_FAULT_GROUPS = ("rate_limited", "server_error", "connect_timeout", "read_timeout", "login", "internal")
# evals/harness/checkin.FIXTURES and TOOLS (test_cases checks they are equal; and ext/launch's CHECKIN tools once
# release 1.3.0's check-in code is in the tree).
CHECKIN_FIXTURES = (
    "empty",
    "stored_nose_throat",
    "stored_pain_knee",
    "stored_feel_low",
    "stored_chest",
    "stored_full",
    "stored_week",
    "earlier_symptoms",
    "stored_sharp",
    "earlier_sharp",
    "off",
)
CHECKIN_TOOLS = ("get_checkins", "log_checkin")
# evals/harness/analysis.FIXTURES and TOOLS, ext/launch.ANALYSIS_READ_TOOLS (test_cases checks they are equal).
ANALYSIS_FIXTURES = ("empty", "swims", "off")
ANALYSIS_TOOLS = ("get_metric_trend",)
WRITE_FAULT_RE = re.compile(r"^([a-z_]+)(?:@([0-9]+))?$")

ID_RE = re.compile(r"^[A-Z][0-9]{2}$")
NOW_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")
METHOD_RE = re.compile(r"^[a-z][a-z0-9_.]*$")
FIXTURE_RE = re.compile(r"^[a-z0-9_]+$")
PLACEHOLDER_RE = re.compile(r"\{\{[A-Z_]+\}\}")
PATTERN_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
PATTERN_REF_RE = re.compile(r"(?<!\\)\{([A-Z][A-Z0-9_]*)\}")  # {NAME} in a "re:" item; a regex's {2,5} is not one
PATTERN_KEYS = PHRASE_KEYS

CASE_KEYS = frozenset(
    {
        "id",
        "group",
        "title",
        "prompt",
        "mode",
        "now",
        "tz",
        "variants",
        "garmin",
        "smoke",
        "trials",
        "all_trials_must_pass",
        "why",
        "expect",
        "followups",
        "prompt_file",
        "report_url",
        "extra_tools",
        "db_seed",
        "max_turns",
        "history",
        "plan",
        "writes",
        "checkin",
        "analysis",
        "variant_expect",
    }
)
DEFAULT_KEYS = frozenset(
    {
        "mode",
        "now",
        "tz",
        "variants",
        "trials",
        "garmin",
        "all_trials_must_pass",
        "prompt_file",
        "report_url",
        "extra_tools",
        "max_turns",
        "history",
        "plan",
        "writes",
        "checkin",
        "analysis",
    }
)
GARMIN_KEYS = frozenset({"base", "overlays", "faults"})
SEED_KEYS = frozenset({"collection", "doc_id", "data", "status_of"})
FILE_KEYS = frozenset({"defaults", "case", "patterns"})
STATE_KEYS = frozenset({"responses", "faults", "note", "anchor"})


@dataclasses.dataclass(frozen=True)
class Case:
    id: str
    group: str
    title: str
    prompt: str
    mode: str
    now: str
    tz: str
    variants: tuple
    garmin: dict
    smoke: bool
    trials: int
    all_trials_must_pass: bool
    why: str
    expect: Expect
    followups: tuple = ()
    prompt_file: str | None = None
    report_url: str | None = None
    extra_tools: tuple = ()
    db_seed: tuple = ()
    max_turns: int | None = None  # model calls per trial; None = the runner's MAX_TURNS
    history: str = "off"  # the history-search fixture (HISTORY_FIXTURES); "off" = the tools are not served
    plan: str = "off"  # "memory": the plan read tools over an in-memory store (PLAN_FIXTURES)
    writes: str = "off"  # the plan write tools (WRITES_FIXTURES), served as PLAN_WRITES=on serves them
    checkin: str = "off"  # the morning check-in (CHECKIN_FIXTURES), served as CHECKIN=on serves it
    analysis: str = "off"  # the stored analyses (ANALYSIS_FIXTURES), served as ANALYSIS_STORE=on serves them
    variant_expect: dict = dataclasses.field(default_factory=dict)  # variant -> its whole Expect
    phrase_labels: dict = dataclasses.field(default_factory=dict)  # a "re:" item with [patterns] in it -> as written

    def for_variant(self, variant: str | None) -> Case:
        """The case as `variant` grades it: its own Expect when variant_expect has one, else (an experiment variant,
        evals/variants.py) the Expect of the variant it grades as, else the case itself."""
        exp = self.variant_expect.get(variant or "")
        if exp is None and variant in VARIANTS:  # an experiment variant grades as its grade_as variant does
            from evals.variants import get

            base = get(variant).grade_as
            exp = self.variant_expect.get(base) if base else None
        return self if exp is None else dataclasses.replace(self, expect=exp)

    def label(self, item: Any) -> Any:
        """A phrase item as the case file writes it ({NAME} not replaced): the name its check carries."""
        if isinstance(item, (list, tuple)):
            return tuple(self.phrase_labels.get(x, x) for x in item)
        return self.phrase_labels.get(item, item)

    @property
    def tools(self) -> frozenset:
        """Every tool name the case may name: the server's tools in its mode (with the history, plan, plan
        write and check-in tools when they are on) plus its extra tools."""
        return case_tools(self.mode, self.history, self.plan, self.writes, self.checkin, self.analysis) | frozenset(
            self.extra_tools
        )


def read_tool_list(path: str) -> frozenset:
    """Names in a config/enabled-tools*.txt file: one per line, '#' starts a comment."""
    names = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            name = line.split("#", 1)[0].strip()
            if name:
                names.add(name)
    return frozenset(names)


_TOOL_CACHE: dict = {}


def tool_names(mode: str) -> frozenset:
    """The tools the server exposes in `mode` ("full" or "key")."""
    if mode not in _TOOL_CACHE:
        _TOOL_CACHE[mode] = read_tool_list(TOOLS_FILE if mode == "full" else KEY_TOOLS_FILE)
    return _TOOL_CACHE[mode]


def case_tools(
    mode: str,
    history: str = "off",
    plan: str = "off",
    writes: str = "off",
    checkin: str = "off",
    analysis: str = "off",
) -> frozenset:
    """The tools the eval server exposes in `mode` with history fixture `history`, plan fixture `plan`, plan
    writes `writes`, check-in fixture `checkin` and analysis fixture `analysis`."""
    return (
        tool_names(mode)
        | (frozenset(HISTORY_TOOLS) if history != "off" else frozenset())
        | (frozenset(PLAN_TOOLS) if plan != "off" else frozenset())
        | (frozenset(PLAN_TRACKING_TOOLS + PLAN_REVIEW_TOOLS) if plan in TRACKED_PLAN_FIXTURES else frozenset())
        | (frozenset(PLAN_WRITE_TOOLS) if writes != "off" else frozenset())
        | (frozenset(CHECKIN_TOOLS) if checkin != "off" else frozenset())
        | (frozenset(ANALYSIS_TOOLS) if analysis != "off" else frozenset())
    )


def _is_abs_overlay(name: object) -> bool:
    """An overlay given as an absolute path to a .json file (the harness reads it as is)."""
    return isinstance(name, str) and os.path.isabs(name) and name.endswith(".json")


def fixture_path(name: str, base: bool = False) -> str:
    """The file of a base set (evals/fixtures/base/<name>.json) or of an overlay name, looked up as the harness
    does: evals/fixtures/overlays/<name>.json, then variants/, then oracle/ (the overlays path when none exists)."""
    if base:
        return os.path.join(FIXTURES_DIR, "base", name + ".json")
    if _is_abs_overlay(name):
        return name
    for folder in FIXTURE_FOLDERS:
        path = os.path.join(FIXTURES_DIR, folder, name + ".json")
        if os.path.isfile(path):
            return path
    return os.path.join(FIXTURES_DIR, FIXTURE_FOLDERS[0], name + ".json")


def check_state_file(path: str) -> dict:
    """Load one state file and check its shape; raises CaseError."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except FileNotFoundError:
        raise CaseError(f"fixture file missing: {os.path.relpath(path, REPO)}") from None
    except (OSError, ValueError) as exc:
        raise CaseError(f"fixture file unreadable: {os.path.relpath(path, REPO)}: {exc}") from None
    rel = os.path.relpath(path, REPO)
    if not isinstance(doc, dict) or set(doc) - STATE_KEYS:
        raise CaseError(f"{rel}: a state file holds only responses, faults and note")
    responses = doc.get("responses", {})
    if not isinstance(responses, dict) or not all(
        isinstance(m, str) and METHOD_RE.fullmatch(m) and isinstance(a, dict) for m, a in responses.items()
    ):
        raise CaseError(f"{rel}: responses must be {{method: {{arg: answer}}}}")
    for method, answers in responses.items():
        if not all(isinstance(k, str) and k for k in answers):
            raise CaseError(f"{rel}: responses.{method} keys must be non-empty strings")
    _check_faults(doc.get("faults", {}), rel)
    return doc


def _check_faults(faults: Any, where: str) -> None:
    if not isinstance(faults, dict):
        raise CaseError(f"{where}: faults must be a table")
    for name, group in faults.items():
        if not (isinstance(name, str) and METHOD_RE.fullmatch(name)):
            raise CaseError(f"{where}: fault target {name!r} is not a method or tool name")
        if name in WRITE_FAULT_METHODS:
            m = WRITE_FAULT_RE.fullmatch(group) if isinstance(group, str) else None
            if not m or m.group(1) not in WRITE_FAULT_GROUPS:
                raise CaseError(
                    f"{where}: write fault {name} -> {group!r}: one of {', '.join(WRITE_FAULT_GROUPS)}, optionally @N"
                )
            continue
        if group not in FAULT_GROUPS:
            raise CaseError(f"{where}: unknown fault group {group!r} (known: {', '.join(FAULT_GROUPS)})")


def recipe_prompt(path: str, report_url: str) -> str:
    """The "## Prompt" section of a recipe file with {{REPORT_URL}} filled in."""
    full = path if os.path.isabs(path) else os.path.join(REPO, path)
    try:
        with open(full, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        raise CaseError(f"prompt_file missing: {path}") from None
    marker = "\n## Prompt\n"
    if marker not in text:
        raise CaseError(f"prompt_file {path} has no '## Prompt' section")
    body = text.split(marker, 1)[1]
    body = re.split(r"\n## ", body, maxsplit=1)[0].strip()
    body = body.replace("{{REPORT_URL}}", report_url)
    left = PLACEHOLDER_RE.search(body)
    if left:
        raise CaseError(f"prompt_file {path}: placeholder {left.group(0)} not filled")
    return body


def _garmin(raw: Any, where: str, check_files: bool) -> dict:
    if not isinstance(raw, dict):
        raise CaseError(f"{where}: [case.garmin] must be a table")
    unknown = set(raw) - GARMIN_KEYS
    if unknown:
        raise CaseError(f"{where}: unknown garmin key(s): {', '.join(sorted(unknown))}")
    base = raw.get("base")
    if not isinstance(base, str) or not re.fullmatch(r"[a-z0-9_]+", base):
        raise CaseError(f"{where}: garmin.base must name a base set (evals/fixtures/base/<name>.json)")
    overlays = raw.get("overlays", [])
    if not isinstance(overlays, list) or not all(
        _is_abs_overlay(o) or (isinstance(o, str) and FIXTURE_RE.fullmatch(o)) for o in overlays
    ):
        raise CaseError(
            f"{where}: garmin.overlays must be bare names (evals/fixtures/overlays|variants|oracle/<name>.json) "
            "or absolute .json paths"
        )
    if len(set(overlays)) != len(overlays):
        raise CaseError(f"{where}: garmin.overlays repeats a name")
    faults = raw.get("faults", {})
    _check_faults(faults, where)
    if check_files:
        for name, is_base in [(base, True), *((o, False) for o in overlays)]:
            try:
                check_state_file(fixture_path(name, base=is_base))
            except CaseError as exc:
                raise CaseError(f"{where}: {exc}") from None
    return {"base": base, "overlays": list(overlays), "faults": dict(faults)}


def _seed(raw: Any, where: str, check_files: bool) -> tuple:
    if not isinstance(raw, list):
        raise CaseError(f"{where}: db_seed must be a list of tables")
    out = []
    for item in raw:
        if not isinstance(item, dict) or set(item) - SEED_KEYS:
            raise CaseError(f"{where}: db_seed items hold only collection, doc_id and data or status_of")
        if not all(isinstance(item.get(k), str) and item.get(k) for k in ("collection", "doc_id")):
            raise CaseError(f"{where}: db_seed items need collection and doc_id")
        if ("data" in item) == ("status_of" in item):
            raise CaseError(f"{where}: db_seed item needs exactly one of data or status_of")
        if "data" in item and not isinstance(item["data"], dict):
            raise CaseError(f"{where}: db_seed data must be a table")
        if "status_of" in item:
            names = item["status_of"]
            if not isinstance(names, list) or not all(isinstance(n, str) and FIXTURE_RE.fullmatch(n) for n in names):
                raise CaseError(f"{where}: db_seed status_of must be a list of overlay names")
            if check_files:
                for name in names:
                    try:
                        check_state_file(fixture_path(name))
                    except CaseError as exc:
                        raise CaseError(f"{where}: {exc}") from None
        out.append(dict(item))
    return tuple(out)


def _fixtures(merged: dict, mode: str, where: str) -> tuple[str, str, str, str, str]:
    """The case's history, plan, writes, checkin and analysis fixtures, each checked."""
    named = []
    for key, allowed in (
        ("history", HISTORY_FIXTURES),
        ("plan", PLAN_FIXTURES),
        ("writes", WRITES_FIXTURES),
        ("checkin", CHECKIN_FIXTURES),
        ("analysis", ANALYSIS_FIXTURES),
    ):
        value = merged.get(key, "off")
        if value not in allowed:
            raise CaseError(f"{where}: {key} must be one of {', '.join(allowed)}")
        named.append(value)
    history, plan, writes, checkin, analysis = named
    if plan != "off" and mode != "full":
        raise CaseError(f"{where}: plan cases run in full mode (the plan tools need GARMIN_AUTH=full)")
    if writes != "off" and plan != "memory":
        raise CaseError(f'{where}: writes need plan = "memory" (PLAN_WRITES needs PLAN_TOOLS)')
    return history, plan, writes, checkin, analysis


def _patterns(raw: Any, where: str) -> dict:
    """A file's [patterns] table, each text with the patterns it names already in it, as one group: (?:text)."""
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and PATTERN_NAME_RE.match(k) and isinstance(v, str) and v for k, v in raw.items()
    ):
        raise CaseError(f"{where}: [patterns] must map NAME (capitals, digits and _) to a non-empty regex text")
    done: dict = {}

    def expand(name: str, chain: tuple) -> str:
        if name not in raw:
            raise CaseError(f"{where}: [patterns] {chain[-1]} names an unknown pattern {{{name}}}")
        if name in chain:
            raise CaseError(f"{where}: [patterns] {name} names itself (through {' > '.join(chain)})")
        if name not in done:
            done[name] = "(?:" + PATTERN_REF_RE.sub(lambda m: expand(m.group(1), (*chain, name)), raw[name]) + ")"
        return done[name]

    for name in raw:
        expand(name, ())
    return done


def _with_patterns(raw: dict, patterns: dict, where: str) -> tuple:
    """(raw with every {NAME} of its "re:" phrase items replaced by the file's pattern of that name,
    {replaced item: the item as written})."""
    labels: dict = {}

    def item(value: Any) -> Any:
        if isinstance(value, list):
            return [item(v) for v in value]
        if not isinstance(value, str) or not value.startswith("re:"):
            return value

        def ref(m: re.Match) -> str:
            if m.group(1) not in patterns:
                raise CaseError(f"{where}: unknown pattern {{{m.group(1)}}} (define it in the file's [patterns])")
            return str(patterns[m.group(1)])

        text = PATTERN_REF_RE.sub(ref, value)
        try:
            re.compile(text[3:])
        except re.error as exc:
            raise CaseError(f"{where}: {value[:60]!r} is not a valid regex: {exc}") from None
        if text != value:
            labels[text] = value
        return text

    def expect(table: Any) -> Any:
        if not isinstance(table, dict):
            return table
        return {k: item(v) if k in PATTERN_KEYS else v for k, v in table.items()}

    out = dict(raw)
    if "expect" in out:
        out["expect"] = expect(out["expect"])
    if isinstance(out.get("variant_expect"), dict):
        out["variant_expect"] = {v: expect(t) for v, t in out["variant_expect"].items()}
    return out, labels


def _case(raw: Any, defaults: dict, group: str, where: str, check_files: bool, patterns: dict | None = None) -> Case:
    if not isinstance(raw, dict):
        raise CaseError(f"{where}: every [[case]] must be a table")
    unknown = set(raw) - CASE_KEYS
    if unknown:
        raise CaseError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
    cid = raw.get("id")
    if not isinstance(cid, str) or not ID_RE.fullmatch(cid):
        raise CaseError(f"{where}: id must look like T01 (a capital letter and two digits)")
    where = f"{where}: case {cid}"
    raw, labels = _with_patterns(raw, patterns or {}, where)
    if raw.get("group", group) != group:
        raise CaseError(f"{where}: group {raw.get('group')!r} does not match the file ({group})")
    merged = {**defaults, **raw}
    if "garmin" in defaults and "garmin" in raw:
        merged["garmin"] = {**defaults["garmin"], **raw["garmin"]}

    for key in ("title", "why"):
        if not isinstance(merged.get(key), str) or not merged[key].strip():
            raise CaseError(f"{where}: {key} is required")
    mode = merged.get("mode", "full")
    if mode not in MODES:
        raise CaseError(f"{where}: mode must be full or key")
    now = merged.get("now")
    if not isinstance(now, str) or not NOW_RE.fullmatch(now):
        raise CaseError(f"{where}: now must look like 2026-03-18T06:30")
    try:
        dt.datetime.fromisoformat(now)
    except ValueError:
        raise CaseError(f"{where}: now is not a real date and time") from None
    tz: Any = merged.get("tz")  # a str once ZoneInfo took it
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise CaseError(f"{where}: tz must be an IANA time zone name") from None
    variants = merged.get("variants", list(DEFAULT_VARIANTS))
    if (
        not isinstance(variants, list)
        or not variants
        or set(variants) - set(VARIANTS)
        or len(set(variants)) != len(variants)
    ):
        raise CaseError(f"{where}: variants must be a non-empty list of {', '.join(VARIANTS)}")
    max_turns = merged.get("max_turns")
    if max_turns is not None and (
        isinstance(max_turns, bool) or not isinstance(max_turns, int) or not 1 <= max_turns <= 30
    ):
        raise CaseError(f"{where}: max_turns must be a whole number from 1 to 30")
    trials = merged.get("trials", DEFAULT_TRIALS)
    if isinstance(trials, bool) or not isinstance(trials, int) or trials < 1:
        raise CaseError(f"{where}: trials must be a whole number >= 1")
    for key in ("smoke", "all_trials_must_pass"):
        if not isinstance(merged.get(key, False), bool):
            raise CaseError(f"{where}: {key} must be true or false")
    strict = merged.get("all_trials_must_pass", False)
    if group in STRICT_GROUPS and not strict:
        raise CaseError(f"{where}: {group} cases need all_trials_must_pass = true")

    extra = _str_list(merged.get("extra_tools", []), where, "extra_tools")
    bad = set(extra) - set(EXTRA_TOOLS)
    if bad:
        raise CaseError(f"{where}: unknown extra tool(s): {', '.join(sorted(bad))}")
    followups = _str_list(merged.get("followups", []), where, "followups")
    history, plan, writes, checkin, analysis = _fixtures(merged, mode, where)

    prompt_file, report_url = merged.get("prompt_file"), merged.get("report_url")
    if prompt_file is not None:
        if "prompt" in merged:
            raise CaseError(f"{where}: give prompt or prompt_file, not both")
        if not isinstance(report_url, str) or not report_url.startswith("https://"):
            raise CaseError(f"{where}: prompt_file needs report_url (an https link)")
        prompt = recipe_prompt(prompt_file, report_url)
    else:
        if report_url is not None:
            raise CaseError(f"{where}: report_url is only used with prompt_file")
        prompt = merged.get("prompt")  # type: ignore[assignment]  # checked next
        if not isinstance(prompt, str) or not prompt.strip():
            raise CaseError(f"{where}: prompt is required")

    if "garmin" not in merged:
        raise CaseError(f"{where}: [case.garmin] with a base is required")
    garmin = _garmin(merged["garmin"], where, check_files)
    seed = _seed(merged.get("db_seed", []), where, check_files)
    if seed and "ArtifactData" not in extra:
        raise CaseError(f"{where}: db_seed needs ArtifactData in extra_tools")
    tools = case_tools(mode, history, plan, writes, checkin, analysis) | frozenset(extra)
    exp = _expect(merged.get("expect", {}), where, tools)
    for target in garmin["faults"]:
        if target in tool_names("full") and target not in tools:
            raise CaseError(f"{where}: fault on {target}, a tool this mode does not have")
    if _expects_db(exp) and "ArtifactData" not in extra:
        raise CaseError(f"{where}: db_* expectations need ArtifactData in extra_tools")
    by_variant = _variant_expect(merged, variants, where, tools, extra)
    _check_ladder_turns(exp, by_variant, followups, max_turns, where)
    return Case(
        id=cid,
        group=group,
        title=merged["title"].strip(),
        prompt=prompt.strip(),
        mode=mode,
        now=now,
        tz=tz,
        variants=tuple(variants),
        garmin=garmin,
        smoke=merged.get("smoke", False),
        trials=trials,
        all_trials_must_pass=strict,
        why=" ".join(merged["why"].split()),
        expect=exp,
        followups=followups,
        prompt_file=prompt_file,
        report_url=report_url,
        extra_tools=extra,
        db_seed=seed,
        max_turns=max_turns,
        history=history,
        plan=plan,
        writes=writes,
        checkin=checkin,
        analysis=analysis,
        variant_expect=by_variant,
        phrase_labels=labels,
    )


def _check_ladder_turns(exp: Expect, by_variant: dict, followups: tuple, max_turns: int | None, where: str) -> None:
    """A ladder case (Expect.ladder) has one follow-up per rung and room for two model calls per user turn."""
    if not (exp.ladder or any(e.ladder for e in by_variant.values())):
        return
    from evals.grading.ladder import RUNGS

    if len(followups) != len(RUNGS):
        raise CaseError(f"{where}: a ladder case has one follow-up per rung ({', '.join(RUNGS)})")
    if (max_turns or 0) < 2 * (1 + len(followups)):
        raise CaseError(f"{where}: a ladder case needs max_turns of at least {2 * (1 + len(followups))}")


def _variant_expect(merged: dict, variants: list, where: str, tools: frozenset, extra: tuple) -> dict:
    """{variant: Expect} from [case.variant_expect.<variant>]: [case.expect] with that table's keys replaced."""
    raw = merged.get("variant_expect", {})
    if not isinstance(raw, dict) or not all(isinstance(v, dict) and v for v in raw.values()):
        raise CaseError(f"{where}: variant_expect must be {{variant: {{expect keys}}}}")
    out = {}
    for variant, keys in raw.items():
        if variant not in variants:
            raise CaseError(f"{where}: variant_expect.{variant} names a variant the case does not run")
        exp = _expect({**merged.get("expect", {}), **keys}, f"{where}: variant_expect.{variant}", tools)
        if _expects_db(exp) and "ArtifactData" not in extra:
            raise CaseError(f"{where}: variant_expect.{variant}: db_* expectations need ArtifactData in extra_tools")
        out[variant] = exp
    return out


def load_file(path: str, check_files: bool = True) -> list:
    """The cases of one group file."""
    group = os.path.splitext(os.path.basename(path))[0]
    where = os.path.relpath(path, REPO)
    if group not in GROUPS:
        raise CaseError(f"{where}: unknown group file (known: {', '.join(GROUPS)})")
    try:
        with open(path, "rb") as fh:
            doc = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise CaseError(f"{where}: not valid TOML: {exc}") from None
    unknown = set(doc) - FILE_KEYS
    if unknown:
        raise CaseError(f"{where}: unknown top-level key(s): {', '.join(sorted(unknown))}")
    defaults = doc.get("defaults", {})
    if not isinstance(defaults, dict) or set(defaults) - DEFAULT_KEYS:
        raise CaseError(f"{where}: [defaults] may hold only {', '.join(sorted(DEFAULT_KEYS))}")
    patterns = _patterns(doc.get("patterns", {}), where)
    raw_cases = doc.get("case", [])
    if not isinstance(raw_cases, list) or not raw_cases:
        raise CaseError(f"{where}: no [[case]] tables")
    return [_case(raw, defaults, group, where, check_files, patterns) for raw in raw_cases]


def same_folder(a, b) -> bool:
    """Whether two folder paths name the same folder (relative ones resolve against the repo root)."""

    def full(p):
        return os.path.realpath(p if os.path.isabs(p) else os.path.join(REPO, p))

    return full(str(a)) == full(str(b))


def run_cases_dir(run_dir, given=None) -> tuple:
    """(the cases folder to grade a run's transcripts with, a line to print or ""): `given` (a --cases-dir passed to
    this command), else the --cases-dir the run was made with (its config.json "cases_dir": a generated rule-oracle
    set's ids O01-O99 are the committed sample's too), else evals/cases. (None, why) when the run's folder is gone."""
    if given:
        return str(given), ""
    try:
        with open(os.path.join(run_dir, "config.json"), encoding="utf-8") as fh:
            recorded = json.load(fh).get("cases_dir")
    except (OSError, ValueError, AttributeError):
        recorded = None
    if not isinstance(recorded, str) or not recorded:
        return CASES_DIR, ""
    if not os.path.isdir(recorded):
        return (
            None,
            f"the run was made from --cases-dir {recorded}, which is not there; pass --cases-dir with its cases",
        )
    return recorded, f"cases from {recorded} (the run's --cases-dir, in its config.json)"


def load_cases(path: str = "evals/cases", check_files: bool = True) -> list:
    """Every case in the *.toml files of `path` (relative paths resolve against the repo root), in file and table
    order. check_files=False skips opening fixture files (for tools that only list cases). Raises CaseError."""
    folder = path if os.path.isabs(path) else os.path.join(REPO, path)
    if not os.path.isdir(folder):
        raise CaseError(f"no cases folder: {path}")
    names = sorted(n for n in os.listdir(folder) if n.endswith(".toml"))
    if not names:
        raise CaseError(f"no case files in {path}")
    seen: dict
    cases, seen = [], {}
    for name in names:
        for case in load_file(os.path.join(folder, name), check_files):
            if case.id in seen:
                raise CaseError(f"duplicate case id {case.id} in {seen[case.id]} and {name}")
            seen[case.id] = name
            cases.append(case)
    return cases
