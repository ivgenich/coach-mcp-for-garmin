"""The stored activity analyses in the eval server: the per-case `analysis` fixture (release 1.4.0, M01-M02).

A case with analysis other than "off" runs the server as with ANALYSIS_STORE=on, but over
analysis_store.MemoryAnalysisStore instead of Postgres: launch serves the real get_metric_trend, and
analyze_activity's live hook (analysis_tools.after_analysis) stores into the same memory store. Only the store is
fake, as for the check-in and plan fixtures (evals/harness/checkin.py, plans.py).

The fixtures:
- "empty": the switch on, nothing stored;
- "swims": seven pool swims stored over the three months before the case's date (SWIM_DAYS). seed() runs the real
  analyze_activity once on the world's swim of today (SEED_ACTIVITY, the overlay swim_today), which the live hook
  stores; then copies its stored extract to the earlier days with more strokes on every length (SWIM_EXTRA_STROKES:
  the stroke count per 25 m falls from 20 to 17, getting better), and stores each copy with the product's own
  analysis_store.make_row() and the analyzer's derive(). The Garmin calls of the seed are then dropped from the log.

How the tool joins the server, for the life of the server only: launch's features read analysis_store on
(feature_config.load patched, chained after a plan or check-in fixture's), launch registers get_metric_trend
(launch._analysis_wanted patched, so no DATABASE_URL is needed), the table setup is skipped, and
analysis_tools.store_from_config gives the memory store. The account is the plan worlds' PROFILE_ID, recorded in
the store as the history index would; the world's get_stats names it (overlay checkin_profile_id), so the
account lookup agrees. Standard library only; nothing here imports ext/ before install().
"""

from __future__ import annotations

import copy
import datetime as dt
import json
from unittest import mock

FIXTURES = ("empty", "swims", "off")
TOOLS = ("get_metric_trend",)
SEED_ACTIVITY = 8880101
# "swims": (days before the case's date, strokes added to every swum length of today's swim, activity id).
SWIM_DAYS = ((88, 3, 8870001), (74, 3, 8870002), (60, 2, 8870003), (46, 2, 8870004), (32, 1, 8870005), (18, 1, 8870006))


class AnalysisSeedFailed(RuntimeError):
    """The "swims" seed could not store today's analysis (the world lacks the swim or the account)."""


def install(stack, launch, fixture):
    """Serve get_metric_trend in the next launch.main() (patches undone by `stack`) over a fresh
    analysis_store.MemoryAnalysisStore whose account is PROFILE_ID. `launch` is ext/launch.py, already imported.
    Returns the store (seed() fills it once the server runs)."""
    import dataclasses

    if fixture not in FIXTURES or fixture == "off":
        raise ValueError(f"analysis must be one of {FIXTURES[:-1]}, got {fixture!r}")
    import analysis_store
    import analysis_tools
    import status_common

    from .plans import PROFILE_ID

    store = analysis_store.MemoryAnalysisStore(today=lambda: status_common.today_local(status_common.zone()))
    store.meta[analysis_store.META_ACCOUNT] = store.account_fp(PROFILE_ID)

    feature_config = launch.feature_config
    current_load = feature_config.load  # a plan or check-in fixture's, when it patched it first

    def load(environ):
        return dataclasses.replace(current_load(environ), analysis_store=True)

    stack.callback(setattr, launch, "_FEATURES", launch._FEATURES)
    stack.enter_context(mock.patch.object(feature_config, "load", load))
    stack.enter_context(mock.patch.object(launch, "_analysis_wanted", lambda features: True))
    stack.enter_context(mock.patch.object(launch, "_start_analysis_setup", lambda features: None))
    stack.enter_context(mock.patch.object(analysis_tools, "store_from_config", lambda cfg: store))
    stack.callback(analysis_tools.configure, None)
    return store


def seed(fixture, store, call):
    """Fill the store for `fixture` through the running server: `call(name, args)` is its tool call. Raises
    AnalysisSeedFailed when today's swim was not stored."""
    if fixture != "swims":
        return
    import analysis_store

    outcome = call("analyze_activity", {"activity_id": str(SEED_ACTIVITY)})
    answer = json.loads(outcome.text) if not outcome.is_error and outcome.text.startswith("{") else {}
    rows = [r for (_fp, aid, _v), r in store.rows.items() if aid == SEED_ACTIVITY]
    if answer.get("kind") != "activity_analysis" or not rows:
        raise AnalysisSeedFailed(f"swims: today's swim {SEED_ACTIVITY} was not stored: {outcome.text[:200]}")
    today = rows[0]
    analyzer = analysis_store.analyzer()
    if analyzer is None:
        raise AnalysisSeedFailed("swims: analyze_activity is not wired to the analysis store")
    day = dt.date.fromisoformat(today["extract"]["date"])
    for back, extra, aid in SWIM_DAYS:
        extract = copy.deepcopy(today["extract"])
        extract["date"] = (day - dt.timedelta(days=back)).isoformat()
        for length in extract["lengths"]:
            if isinstance(length.get("n"), (int, float)) and length["n"] > 0:
                length["n"] = length["n"] + extra
        row = analysis_store.make_row(aid, today["rules_version"], analyzer.derive(extract), extract)
        store.save(today["account_fp"], row)
