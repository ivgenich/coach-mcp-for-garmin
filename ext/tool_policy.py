"""The tools this server may serve: this repository's tool names (read-only, own writes, the ones each
switch turns on) and their upstream effect sets, and the policy that turns config/enabled-tools.txt,
GARMIN_ENABLED_TOOLS and the feature switches into the allowed set (resolve_tools(), allowed_tools()), with the
merges patch() makes into upstream's effect sets. Moved out of launch.py, which re-exports every name."""

from __future__ import annotations

import os
import re

import feature_config
import key_mode
import mcp2_compat


# Effect annotation, handed out by upstream's annotations_for() at
# registration. All of this repo's tools are read-only; a tool missing from
# this set would register unannotated (and the read-only policy below would
# refuse to expose it).
EXTRA_READ_ONLY_TOOLS = frozenset(
    {"analyze_activity", "compare_periods", "get_course_profile", "get_daily_status", "get_weekly_status"}
)
# The history-search tools (history_tools.py): read-only, they read only
# Postgres and never call Garmin. They join the allowed list only with
# HISTORY_SEARCH=on (allowed_tools()), outside config/enabled-tools.txt, and
# GARMIN_ENABLED_TOOLS may narrow them away like any other tool.
HISTORY_TOOLS = frozenset({"find_similar_weeks", "search_history"})
# The training-plan read tools (plan_tools.py): they join the allowed list only with PLAN_TOOLS=on (which needs
# HISTORY_SEARCH=on or LOCAL_DB, GARMIN_AUTH=full and ROLE=app), outside config/enabled-tools.txt, like HISTORY_TOOLS.
# plan_assess and plan_preview call Garmin (the call guard counts them); plan_get reads only Postgres.
PLAN_READ_TOOLS = frozenset({"plan_assess", "plan_get", "plan_preview"})
# The plan tracking write tools (PLAN_TRACKING=on, which needs PLAN_TOOLS=on): log_feedback (RPE and pain) and
# plan_activate (start or stop following a stored plan) write only the app's own database, never Garmin. They
# join the allowed list only from the switch (allowed_tools()), never from config/enabled-tools.txt or
# GARMIN_ENABLED_TOOLS, and patch() then annotates them idempotent and local-only (never read-only): plan_activate
# additive, log_feedback destructive (its `clear` removes a day's record, and a new value replaces an old one).
PLAN_TRACKING_TOOLS = frozenset({"log_feedback", "plan_activate"})
TRACKING_EFFECTS = {"log_feedback": "DESTRUCTIVE_TOOLS", "plan_activate": "ADDITIVE_TOOLS"}
# The weekly review (Stage 4, PLAN_TRACKING=on): plan_review_week reads Garmin and the plan database and stores
# its proposals in the app's own database, nothing the user sees in Garmin or in the plan (the same bookkeeping
# as get_daily_status refreshing the links), so it is a read tool: hinted read-only, in OWN_READ_TOOLS. It joins
# the allowed list only from the switch (full mode, ROLE=app), like the plan read tools.
PLAN_REVIEW_TOOLS = frozenset({"plan_review_week"})
# The morning check-in (CHECKIN=on, which needs DATABASE_URL only): log_checkin writes only the app's database,
# never Garmin; it joins the allowed list only from the switch, in both Garmin modes, never from
# config/enabled-tools.txt or GARMIN_ENABLED_TOOLS, and patch() annotates it destructive (a correction replaces a
# value; clear and clear_all delete), idempotent and local-only. get_checkins reads only the database: read-only,
# joined from the switch like HISTORY_TOOLS (GARMIN_ENABLED_TOOLS may narrow it away). Both skip the call guard:
# the one Garmin call that may find the account goes through the guard inside checkin_tools.
CHECKIN_WRITE_TOOLS = frozenset({"log_checkin"})
CHECKIN_READ_TOOLS = frozenset({"get_checkins"})
CHECKIN_EFFECTS = {"log_checkin": "DESTRUCTIVE_TOOLS"}
# The stored activity analyses (ANALYSIS_STORE=on, which needs DATABASE_URL only): get_metric_trend reads only the
# app's database (the one Garmin call that may find the account goes through the guard inside analysis_tools),
# read-only, in both Garmin modes, joined from the switch like CHECKIN_READ_TOOLS.
ANALYSIS_READ_TOOLS = frozenset({"get_metric_trend"})
# Tools the call guard skips: they never call Garmin, or guard their one Garmin call themselves (log_checkin,
# get_metric_trend, and log_feedback's activity form with ACTIVITY_FEEDBACK=on: plan_tools.ActivityFeedback).
NO_GARMIN_TOOLS = (
    HISTORY_TOOLS
    | frozenset({"plan_get"})
    | PLAN_TRACKING_TOOLS
    | CHECKIN_WRITE_TOOLS
    | CHECKIN_READ_TOOLS
    | ANALYSIS_READ_TOOLS
)
# This repo's read-only tools: patch() merges exactly these into upstream's READ_ONLY_TOOLS.
OWN_READ_TOOLS = (
    EXTRA_READ_ONLY_TOOLS
    | HISTORY_TOOLS
    | PLAN_READ_TOOLS
    | PLAN_REVIEW_TOOLS
    | CHECKIN_READ_TOOLS
    | ANALYSIS_READ_TOOLS
)
# The plan write tools. Never merged into READ_ONLY_TOOLS, and never named in config/enabled-tools.txt or
# GARMIN_ENABLED_TOOLS (both stay errors). PLAN_WRITE_TOOLS join the allowed list only with PLAN_WRITES=on and
# PLAN_TRACKING_TOOLS only with PLAN_TRACKING=on (allowed_tools()); patch() then merges them into upstream's
# effect sets (WRITE_EFFECTS; TRACKING_EFFECTS, idempotent and local-only) so their hints are right.
# plan_apply_changes (Stage 4) joins only with PLAN_WRITES=on and PLAN_TRACKING=on (its token comes from
# plan_review_week): destructive (it replaces the plan's own workouts) and idempotent (a done token replays).
OWN_WRITE_TOOLS = frozenset(
    {"log_checkin", "log_feedback", "plan_activate", "plan_apply_changes", "plan_cancel", "plan_commit"}
)
# The write tools that change only the app's own database (the --check-config line names them).
OWN_DB_WRITE_TOOLS = PLAN_TRACKING_TOOLS | CHECKIN_WRITE_TOOLS
PLAN_APPLY_TOOLS = frozenset({"plan_apply_changes"})
PLAN_WRITE_TOOLS = frozenset({"plan_cancel", "plan_commit"})
# The tools that may change Garmin (the write failure text, the --check-config count).
GARMIN_WRITE_TOOLS = PLAN_WRITE_TOOLS | PLAN_APPLY_TOOLS
# name -> (upstream effect set, idempotent): plan_commit adds workouts, plan_cancel deletes them; both are safe to
# repeat with the same token (a finished token replays its answer).
WRITE_EFFECTS = {
    "plan_commit": ("ADDITIVE_TOOLS", True),
    "plan_cancel": ("DESTRUCTIVE_TOOLS", True),
    "plan_apply_changes": ("DESTRUCTIVE_TOOLS", True),
}
# This repo's tools: they clean their own read points (or answer no Garmin text), so call_tool() leaves
# their answers as they are. ext/README.md counts and names them (a test keeps it equal).
OWN_TOOLS = OWN_READ_TOOLS | OWN_WRITE_TOOLS


# --- Read-only tool policy ---------------------------------------------------
# One source of truth for the tools this server may register:
#
#     ((upstream tool_annotations.READ_ONLY_TOOLS | EXTRA_READ_ONLY_TOOLS)
#         - upstream's write tools) & config/enabled-tools.txt
#
# The file is baked into the image: the Dockerfile copies it to
# /opt/config/enabled-tools.txt, which is ../config/ from this file's folder
# /opt/garmin-ext/, the same layout as this repo. Every name in it
# must be a read-only tool, or the build and the start fail.
# GARMIN_ENABLED_TOOLS may only NARROW that list: a name in it that is a write
# tool, an unknown name, or a read-only tool the file leaves out stops the
# server at startup. GARMIN_DISABLED_TOOLS is refused (it used to be the way
# to hide tools; ignoring it silently would expose tools someone meant to hide),
# and so are upstream's GARMIN_TOOL_PROFILE and GARMIN_MCP_HTTP_TOKEN
# (REFUSED_UPSTREAM_SETTINGS).
# Two gates apply the result: upstream's own allowlist filter (main() sets
# GARMIN_ENABLED_TOOLS to exactly the allowed set) and gate(), which makes
# upstream's server class refuse any other tool even if upstream's filter
# changes.
ENABLED_TOOLS_FILE = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "config", "enabled-tools.txt")
)
FILE_LABEL = "config/enabled-tools.txt"
# A GARMIN_ENABLED_TOOLS entry that is no known tool goes into the error line
# only when it has the shape of a tool name (lower-case words joined by '_',
# each starting with a letter, like get_vo2max_trend), once whitespace and
# invisible characters are left out of the check; anything else may be a
# secret pasted into the wrong variable and is named without its value.
TOOL_NAME_SHAPE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z][a-z0-9]*)+")
TOOL_NAME_SHAPE_MAX = 200
ERR_ENTRY_NOT_SHOWN = (
    f"GARMIN_ENABLED_TOOLS: an entry is not a tool name (it is not shown); "
    f"the variable can only narrow the read-only list in {FILE_LABEL}"
)
# Upstream settings this server refuses (a set, non-blank value stops the start; the value is never shown).
# GARMIN_TOOL_PROFILE (upstream #450) adds a built-in tool subset, write tools included, to the allowlist main()
# hands upstream, past this server's own list. GARMIN_MCP_HTTP_TOKEN (upstream #451) puts a shared-secret check in
# front of every HTTP path, the sign-in's consent and setup pages and its OAuth endpoints included.
REFUSED_UPSTREAM_SETTINGS = (
    (
        "GARMIN_TOOL_PROFILE",
        f"GARMIN_TOOL_PROFILE is not supported; delete it, and to hide tools set GARMIN_ENABLED_TOOLS to the subset "
        f"of {FILE_LABEL} to keep",
    ),
    (
        "GARMIN_MCP_HTTP_TOKEN",
        "GARMIN_MCP_HTTP_TOKEN is not supported (its value is not shown); delete it: this server has its own "
        "sign-in, and MCP_BEARER_TOKEN is its static bearer header",
    ),
)


class ConfigError(Exception):
    """Startup configuration problems; .errors holds one line per problem."""

    __module__ = "launch"  # the module.Class a log line would name, wherever the class is defined

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def parse_tool_list(text):
    """Tool names from the enabled-tools.txt format: one per line; text after
    '#', whitespace and blank lines are ignored."""
    names = []
    for line in text.splitlines():
        name = "".join(line.split("#", 1)[0].split())
        if name:
            names.append(name)
    return names


def read_enabled_tools_file(path=ENABLED_TOOLS_FILE):
    """The baked tool list, or ConfigError if the file is missing."""
    try:
        with open(path, encoding="utf-8") as f:
            return parse_tool_list(f.read())
    except OSError as exc:
        raise ConfigError([f"cannot read {FILE_LABEL} at {path}: {exc.strerror or exc}"]) from exc


def _why_not(name, read_only, write):
    """Why GARMIN_ENABLED_TOOLS may not name `name`, for the error line."""
    if name in write:
        return "a write tool"
    return f"not in {FILE_LABEL}" if name in read_only else "an unknown tool"


def _shown(name):
    """`name` for an error line: as is, or repr() when it holds a newline or an
    invisible character, so each problem stays on one readable line."""
    return name if name.isprintable() else repr(name)


def _tool_shaped(name):
    """True when `name`, without its whitespace and invisible characters, has
    the shape of a tool name (TOOL_NAME_SHAPE), so an error line may show it."""
    visible = "".join(c for c in name if c.isprintable() and not c.isspace())
    return len(visible) <= TOOL_NAME_SHAPE_MAX and TOOL_NAME_SHAPE.fullmatch(visible) is not None


def resolve_tools(environ, baked, read_only, write=frozenset(), available=None):
    """(allowed tool names, error lines) for this environment.

    Pure and standard library only, so the rules are testable without upstream:
    `baked` is the file's names, `read_only` every read-only tool name, `write`
    the known write tools (only used to word the errors). `available`, when
    given (key mode: key_mode.KEY_MODE_TOOLS), narrows the result further, and
    GARMIN_ENABLED_TOOLS naming a tool outside it is an error. Any error means
    nothing is allowed: the caller must not start.
    """
    errors = []
    baked = set(baked)
    if not baked:
        errors.append(f"{FILE_LABEL} lists no tools")
    for name in sorted(baked - set(read_only)):
        kind = "a write tool" if name in write else "not a known read-only tool"
        errors.append(f"{FILE_LABEL}: {_shown(name)} is {kind}; this server only exposes read-only tools")
    allowed = baked & set(read_only)
    usable = allowed if available is None else allowed & set(available)

    if (environ.get("GARMIN_DISABLED_TOOLS") or "").strip():
        errors.append(
            "GARMIN_DISABLED_TOOLS is no longer supported; delete it, and to hide tools set "
            f"GARMIN_ENABLED_TOOLS to the subset of {FILE_LABEL} to keep"
        )
    errors += [line for name, line in REFUSED_UPSTREAM_SETTINGS if (environ.get(name) or "").strip()]

    # Parsed as upstream parses it (comma-separated, case-insensitive);
    # unset or blank means the whole baked list.
    raw = environ.get("GARMIN_ENABLED_TOOLS") or ""
    if raw.strip():
        requested = {n.strip().lower() for n in raw.split(",") if n.strip()}
        # Tool names are lower case: an unknown entry typed with an upper-case
        # letter is shown nowhere, as a mixed-case secret lower-cased would
        # otherwise pass for a tool-shaped name.
        had_upper = {n.strip().lower() for n in raw.split(",") if n.strip() != n.strip().lower()}
        if not requested:
            errors.append("GARMIN_ENABLED_TOOLS names no tools; unset it to expose the whole list")
        for name in sorted(requested - usable):
            if name in allowed:  # a tool of the baked list that key mode does not have
                errors.append(key_mode.ERR_TOOL_NOT_IN_KEY_MODE.format(name=_shown(name)))
                continue
            if name not in read_only and name not in write and (name in had_upper or not _tool_shaped(name)):
                if ERR_ENTRY_NOT_SHOWN not in errors:
                    errors.append(ERR_ENTRY_NOT_SHOWN)
                continue
            errors.append(
                f"GARMIN_ENABLED_TOOLS: {_shown(name)} is {_why_not(name, read_only, write)}; "
                f"the variable can only narrow the read-only list in {FILE_LABEL}"
            )
        usable &= requested

    return (frozenset() if errors else frozenset(usable)), errors


def allowed_tools(environ):
    """The tool names this server may register, or ConfigError. Needs upstream.

    In key mode (GARMIN_AUTH=key) only key_mode.KEY_MODE_TOOLS; an unset or
    invalid GARMIN_AUTH uses the full list (key_mode.check() reports it).
    With HISTORY_SEARCH=on (ROLE=app) the HISTORY_TOOLS join the list in
    both modes; with PLAN_TOOLS=on too the PLAN_READ_TOOLS join it (full mode
    only), and with PLAN_TRACKING=on the PLAN_REVIEW_TOOLS. With CHECKIN=on (ROLE=app) CHECKIN_READ_TOOLS
    join it in both modes, and with ANALYSIS_STORE=on (ROLE=app) ANALYSIS_READ_TOOLS. Of OWN_WRITE_TOOLS only PLAN_WRITE_TOOLS (PLAN_WRITES=on), PLAN_TRACKING_TOOLS
    (PLAN_TRACKING=on), PLAN_APPLY_TOOLS (both) and CHECKIN_WRITE_TOOLS (CHECKIN=on) join it, from their switch
    only, never from a tool list.
    """
    mcp2_compat.install()
    from garmin_mcp import tool_annotations

    # Upstream's own write tools (a snapshot taken before patch() merges the plan write tools) and this repo's.
    write = _upstream_write_tools() | OWN_WRITE_TOOLS
    # A name upstream lists as a write tool is never read-only here, not even
    # one of this repo's (or after patch() merged them into READ_ONLY_TOOLS).
    read_only = (tool_annotations.READ_ONLY_TOOLS | EXTRA_READ_ONLY_TOOLS) - write
    available = key_mode.KEY_MODE_TOOLS if _is_key_mode(environ) else None
    baked = read_enabled_tools_file()
    features = feature_config.load(environ)
    if features.serves_history_tools:
        baked = list(baked) + sorted(HISTORY_TOOLS)
        read_only = read_only | (HISTORY_TOOLS - write)
        if available is not None:
            available = frozenset(available) | HISTORY_TOOLS
    if features.serves_plan_tools and available is None:
        baked = list(baked) + sorted(PLAN_READ_TOOLS)
        read_only = read_only | (PLAN_READ_TOOLS - write)
        if features.serves_tracking:
            baked = list(baked) + sorted(PLAN_REVIEW_TOOLS)
            read_only = read_only | (PLAN_REVIEW_TOOLS - write)
    if checkin_tool_names(features):
        baked = list(baked) + sorted(CHECKIN_READ_TOOLS)
        read_only = read_only | (CHECKIN_READ_TOOLS - write)
        if available is not None:
            available = frozenset(available) | CHECKIN_READ_TOOLS
    if analysis_tool_names(features):
        baked = list(baked) + sorted(ANALYSIS_READ_TOOLS)
        read_only = read_only | (ANALYSIS_READ_TOOLS - write)
        if available is not None:
            available = frozenset(available) | ANALYSIS_READ_TOOLS
    allowed, errors = resolve_tools(environ, baked, read_only, write, available)
    if errors:
        raise ConfigError(errors)
    if features.serves_plan_writes and available is None:
        # Only from the switch: never from the file or GARMIN_ENABLED_TOOLS, and never an upstream write tool.
        allowed = allowed | (PLAN_WRITE_TOOLS - _upstream_write_tools())
        if features.plan_tracking:
            allowed = allowed | (PLAN_APPLY_TOOLS - _upstream_write_tools())
    allowed = allowed | ((checkin_tool_names(features) & CHECKIN_WRITE_TOOLS) - _upstream_write_tools())
    return allowed | (plan_tracking_tools(features, key_mode=available is not None) - _upstream_write_tools())


def analysis_tool_names(features):
    """The tool ANALYSIS_STORE=on turns on (get_metric_trend), ROLE=app only, in both Garmin modes; feature_config
    allows the switch only with a valid DATABASE_URL."""
    if not features.serves_analysis:
        return frozenset()
    return ANALYSIS_READ_TOOLS


def checkin_tool_names(features):
    """The check-in tools CHECKIN=on turns on (log_checkin and get_checkins), ROLE=app only, in both Garmin modes;
    feature_config allows the switch only with a valid DATABASE_URL."""
    if not features.serves_checkin:
        return frozenset()
    return CHECKIN_WRITE_TOOLS | CHECKIN_READ_TOOLS


def plan_tracking_tools(features, *, key_mode=False):
    """The tracking write tools PLAN_TRACKING=on turns on (PLAN_TRACKING_TOOLS: log_feedback and plan_activate,
    which write only the app's database), full mode and ROLE=app only."""
    if key_mode or not features.serves_tracking:
        return frozenset()
    return PLAN_TRACKING_TOOLS & OWN_WRITE_TOOLS


_UPSTREAM_WRITE: dict[str, frozenset[str]] = {}


def _upstream_write_tools():
    """Upstream's ADDITIVE_TOOLS | DESTRUCTIVE_TOOLS as they were before this process merged anything into
    them (taken once, on the first call; patch() calls it before its merge)."""
    if "tools" not in _UPSTREAM_WRITE:
        mcp2_compat.install()
        from garmin_mcp import tool_annotations

        _UPSTREAM_WRITE["tools"] = frozenset(tool_annotations.ADDITIVE_TOOLS | tool_annotations.DESTRUCTIVE_TOOLS)
    return _UPSTREAM_WRITE["tools"]


def _merge_write_effects(tool_annotations, tracking=False):
    """With PLAN_WRITES=on: plan_commit into ADDITIVE_TOOLS, plan_cancel (and with PLAN_TRACKING=on
    plan_apply_changes) into DESTRUCTIVE_TOOLS, all into IDEMPOTENT_TOOLS, so upstream's annotations_for() hints
    them right (readOnlyHint false)."""
    for name, (effect, idempotent) in WRITE_EFFECTS.items():
        if name in PLAN_APPLY_TOOLS and not tracking:
            continue
        setattr(tool_annotations, effect, getattr(tool_annotations, effect) | {name})
        if idempotent:
            tool_annotations.IDEMPOTENT_TOOLS = tool_annotations.IDEMPOTENT_TOOLS | {name}


def _merge_tracking_effects(tool_annotations, tracking):
    """PLAN_TRACKING=on: log_feedback and plan_activate are idempotent and local-only (they write only the app's
    database); plan_activate is additive, log_feedback destructive (TRACKING_EFFECTS). Nothing changes without."""
    if not tracking:
        return
    for name in tracking:
        effect = TRACKING_EFFECTS[name]
        setattr(tool_annotations, effect, getattr(tool_annotations, effect) | {name})
    tool_annotations.IDEMPOTENT_TOOLS = tool_annotations.IDEMPOTENT_TOOLS | tracking
    tool_annotations.LOCAL_ONLY_TOOLS = tool_annotations.LOCAL_ONLY_TOOLS | tracking


def _merge_checkin_effects(tool_annotations, names):
    """CHECKIN=on: log_checkin is destructive (a correction replaces a value; clear and clear_all delete),
    idempotent and local-only (it writes only the app's database), never read-only. Nothing changes without."""
    writes = frozenset(names) & CHECKIN_WRITE_TOOLS
    if not writes:
        return
    for name in writes:
        effect = CHECKIN_EFFECTS[name]
        setattr(tool_annotations, effect, getattr(tool_annotations, effect) | {name})
    tool_annotations.IDEMPOTENT_TOOLS = tool_annotations.IDEMPOTENT_TOOLS | writes
    tool_annotations.LOCAL_ONLY_TOOLS = tool_annotations.LOCAL_ONLY_TOOLS | writes


def _is_key_mode(environ):
    """True when GARMIN_AUTH is key (spaces and case ignored); False for full, unset or invalid."""
    return key_mode.auth_mode(environ) == "key"
