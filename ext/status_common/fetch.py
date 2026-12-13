"""Fetching: Garmin calls in worker threads under a per-call and a per-report budget (fetch_all)."""

from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
import logging
import re
import time
import weakref
from typing import Any, Callable, Dict, Iterable, Optional, Set, Tuple

import tool_errors

from status_common.base import (
    DEFAULT_CALL_TIMEOUT_S,
    DEFAULT_CONCURRENCY,
    DEFAULT_DEADLINE_S,
    NOT_WITH_KEY,
    PROCESS_CONCURRENCY,
    _ERROR_MAX,
    _LOG_LEVELS,
    _SYSTEMIC_MARKERS,
    _SYSTEMIC_PHRASES,
    _TIMEOUT_PREFIX,
    _UPSTREAM_HINTS,
    log,
)


# --- fetching -----------------------------------------------------------------

Call = Tuple[Callable[..., Any], Tuple[Any, ...], Dict[str, Any]]


def call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Call:
    """Describe one client call for fetch_all: call(client.get_stats, "2026-11-10")."""
    return (fn, args, kwargs)


# Ids taken from one Garmin answer go into the path or query of the next Garmin request. Garmin's answer is
# not trusted input: a value like "x/../../userprofile-service" would steer the request to another endpoint,
# so each id must have its exact shape or the item is treated as having no id. fullmatch, not $: "$" also
# matches before a trailing newline.
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_UUID_HEX_RE = re.compile(r"[0-9a-fA-F]{32}")
_DIGITS_RE = re.compile(r"[0-9]{1,19}")


def path_uuid(value: Any, dashless: bool = False) -> Optional[str]:
    """value if it is a canonical 8-4-4-4-12 hex UUID (or, with dashless, 32 hex digits), else None.

    Never stripped or repaired: a value with any other character is not an id.
    """
    if not isinstance(value, str):
        return None
    if _UUID_RE.fullmatch(value) or (dashless and _UUID_HEX_RE.fullmatch(value)):
        return value
    return None


def path_int_id(value: Any) -> Optional[int]:
    """A positive integer id (an int, or a string of ASCII digits), else None. bool is not an id."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and _DIGITS_RE.fullmatch(value) and int(value) > 0:
        return int(value)
    return None


# garminconnect's activity search path (Garmin.garmin_connect_activities); used when the client has none.
ACTIVITIES_PATH = "/activitylist-service/activities/search/activities"


def client_method(client: Any, name: str) -> Callable[..., Any]:
    """client.<name>(...), looked up when the call runs, in fetch_all's worker thread.

    Upstream's proxy blocks at the lookup (up to 90 s) while its background
    login is pending and raises the stored login error there once the login
    failed, so the lookup must not happen on the event loop: one report would
    stall every other request of the server, one wait per method. A missing
    client or method is one failed source. A failed lookup raises its own
    exception, unwrapped: fetch_sync groups a failure by its type and text,
    so a wrapper would turn a rate limit or a network failure into an
    internal error.
    """

    def invoke(*args: Any, **kwargs: Any) -> Any:
        fn = getattr(client, name)
        if not callable(fn):
            raise AttributeError(f"Garmin client attribute {name} is not callable")
        return fn(*args, **kwargs)

    invoke.__name__ = name
    return invoke


def activities_call(client: Any) -> Callable[..., Any]:
    """connectapi(<the client's activity search path, else ACTIVITIES_PATH>, **kwargs); the path is read in
    the worker thread too."""

    def invoke(**kwargs: Any) -> Any:
        try:
            path = getattr(client, "garmin_connect_activities", None)
        except Exception:  # noqa: BLE001 - fall back to garminconnect's path
            path = None
        return client_method(client, "connectapi")(
            path if isinstance(path, str) and path else ACTIVITIES_PATH, **kwargs
        )

    invoke.__name__ = "connectapi"
    return invoke


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def fetch_sync(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """Run one client call; never raises.

    -> {"ok": True, "data": <payload>, "fetched_at", "ms"} or
       {"ok": False, "error": <source phrase>, "systemic": <bool>, "group": <tool_errors group>,
        "_failure": (group, ref, original text, exception), "fetched_at", "ms"}.

    tool_errors.classify_exception() puts a failure in a group; "error" is
    that group's fixed source phrase ("no data from Garmin", "internal error
    (ref 1a2b3c4d)" with a new ref, ...), never exception text. "systemic"
    follows the group: login and rate limit always; Garmin unavailable when
    the full text names a network failure or a stall (is_systemic_error, on
    the whole chain text, not a cut copy); never no data, bad input or an
    internal error, so a bug inside a Garmin call never ends a report.
    "_failure" is for fetch_all's log line only; fetch_all removes it.
    """
    started = time.monotonic()
    result: Dict[str, Any] = {"fetched_at": _utc_stamp()}
    try:
        result["data"] = fn(*args, **kwargs)
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001 - every failure becomes "missing"
        group, _detail, _root, full = tool_errors.classify_exception(exc)
        ref = tool_errors.new_ref() if group == tool_errors.INTERNAL else None
        result["ok"] = False
        result["error"] = tool_errors.source_phrase(group, ref)
        result["systemic"] = group in (tool_errors.LOGIN, tool_errors.RATE_LIMITED) or (
            group == tool_errors.UNAVAILABLE and is_systemic_error(full)
        )
        result["group"] = group
        result["_failure"] = (group, ref, full, exc)
    result["ms"] = int((time.monotonic() - started) * 1000)
    return result


def _skipped(reason: str) -> Dict[str, Any]:
    return {"ok": False, "error": f"skipped: {reason}", "fetched_at": _utc_stamp(), "ms": 0}


def is_systemic_error(error: Any) -> bool:
    """True for errors that would hit every Garmin call alike (see _SYSTEMIC_MARKERS)."""
    text = str(error or "").lower()
    for hint in _UPSTREAM_HINTS:
        text = text.replace(hint, "")
    return any(marker in text for marker in _SYSTEMIC_MARKERS)


def systemic_failure(results: Dict[str, Dict[str, Any]], first: str) -> Optional[str]:
    """Why a report's serial first call ended the report, or None.

    The first result's error when that call failed systemically (fetch_all
    then skipped every other call) and the error is the login, rate-limit or
    Garmin-unavailable source phrase or fetch_all's "timeout after Ns". None
    when the call succeeded, failed for itself only (no data, bad input, an
    internal error), or `first` is not in `results`.
    """
    res = results.get(first) if isinstance(results, dict) else None
    if not isinstance(res, dict) or res.get("ok") or not res.get("systemic"):
        return None
    error = res.get("error")
    if isinstance(error, str) and (error in _SYSTEMIC_PHRASES or error.startswith(_TIMEOUT_PREFIX)):
        return error
    return None


def _log_failure(source: str, group: str, ref: Optional[str], text: Any, exc: Optional[BaseException]) -> None:
    """One server-log line for a failed source: its original text, redacted to one line.

    An internal error logs at ERROR with its ref and traceback; the other
    groups log at WARNING (login, rate limit, Garmin unavailable), INFO (bad
    input) or DEBUG (no data). `source` is the report's own name for the
    call, never caller text.
    """
    if group == tool_errors.INTERNAL:
        log.error(
            "status source failed: ref=%s source=%s group=internal: %s",
            ref,
            source,
            tool_errors.redact_internal(text),
            exc_info=exc,
        )
        return
    level = _LOG_LEVELS.get(group, logging.WARNING)
    if log.isEnabledFor(level):
        log.log(level, "status source failed: source=%s group=%s: %s", source, group, tool_errors.redact(text))


def unusable_answer(result: Dict[str, Any], source: str, why: str) -> Dict[str, Any]:
    """A fetch that worked but whose answer cannot be used, recorded as a failed source.

    For an error Garmin reports inside a normal answer (a GraphQL error
    arrives as HTTP 200 with "data": null): the source gets the Garmin
    unavailable phrase ("an error on Garmin's side") and one "status source
    failed:" log line with `why`, a fixed text of the caller's, never
    Garmin's. The other keys of `result` stay; it is not systemic.
    """
    _log_failure(source, tool_errors.UNAVAILABLE, None, why, None)
    return dict(result, ok=False, error=tool_errors.source_phrase(tool_errors.UNAVAILABLE))


# The guard outcome of a report (launch.py's call guard, garmin_guard): a rate limit or a login failure on ANY
# source must start the guard's cooldown, also when the report still answers with what the other sources gave.
# launch.py opens a capture around each tool call (capture_outcomes); fetch_all adds the group of every such
# failed source to it; launch.py hands guard_group() of the captured groups to the guard.
_COOLDOWN_GROUPS = (tool_errors.RATE_LIMITED, tool_errors.LOGIN)  # in order of precedence
_OUTCOMES: "contextvars.ContextVar[Optional[Set[str]]]" = contextvars.ContextVar("coach_status_outcomes", default=None)


def capture_outcomes() -> Tuple[contextvars.Token[Optional[Set[str]]], Set[str]]:
    """Start collecting the cooldown groups fetch_all meets in this context: (token for end_capture, the set
    it fills). The set is shared, so a fetch_all in a copied context (a task, a worker thread) still adds to it."""
    groups: Set[str] = set()
    return _OUTCOMES.set(groups), groups


def end_capture(token: contextvars.Token[Optional[Set[str]]]) -> None:
    _OUTCOMES.reset(token)


def _note_group(group: Optional[str]) -> None:
    if group in _COOLDOWN_GROUPS:
        sink = _OUTCOMES.get()
        if sink is not None:
            sink.add(group)


def guard_group(groups: Iterable[Optional[str]]) -> Optional[str]:
    """The group the call guard should hear for a report whose sources met `groups`: rate_limited before login,
    else None (nothing that starts a cooldown)."""
    seen = set(groups)
    for group in _COOLDOWN_GROUPS:
        if group in seen:
            return group
    return None


# One semaphore per event loop (an asyncio.Semaphore belongs to the loop it first waits on; tests run many
# loops), shared by every fetch_all on that loop.
_LOOP_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _process_semaphore(loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
    """The loop's shared semaphore of PROCESS_CONCURRENCY slots (made on first use; only the loop's thread
    calls this)."""
    sem = _LOOP_SEMAPHORES.get(loop)
    if sem is None:
        sem = _LOOP_SEMAPHORES[loop] = asyncio.Semaphore(max(1, int(PROCESS_CONCURRENCY)))
    return sem


async def fetch_all(
    calls: Dict[str, Call],
    *,
    first: Optional[str] = None,
    timeout_s: float = DEFAULT_CALL_TIMEOUT_S,
    concurrency: int = DEFAULT_CONCURRENCY,
    deadline_s: float = DEFAULT_DEADLINE_S,
    skip: Iterable[str] = frozenset(),
) -> Dict[str, Dict[str, Any]]:
    """Run named calls in worker threads; never raises (but see `skip`).

    `first` runs alone before the rest: garminconnect refreshes its OAuth token
    without a lock, so one serial call lets an expiring token refresh once
    instead of racing in parallel threads. If that call fails with a systemic
    error (auth, rate limit, network, stall), the others are skipped
    (systemic_failure() then names the reason).

    At most `concurrency` calls of this fetch_all run at once, and at most
    PROCESS_CONCURRENCY of all fetch_all calls on the same event loop together.

    A call that outlives timeout_s, or the time left of deadline_s, is recorded
    as failed; its thread is left to finish on its own. Calls that have not
    started when deadline_s runs out are recorded as skipped.

    A failed call keeps its tool_errors group in "group" (fetch_all's own
    timeouts: unavailable). A rate-limited or login failure is also added to
    the capture launch.py opened for the tool call (capture_outcomes), so the
    call guard starts its cooldown even though the report still answers.

    Each failed call writes one "status source failed:" line to the
    "garmin_ext.status" log (its own timeouts as group unavailable); skipped
    calls write none. No returned result holds fetch_sync's "_failure".

    Names in `skip` (key mode: sources Garmin's Personal API does not serve)
    are never called: each is recorded as "skipped: " + NOT_WITH_KEY, also
    when a systemic first failure skips the others. `first` in `skip` is a
    programming error: ValueError, before any call.
    """
    skip = frozenset(skip)
    if first is not None and first in skip:
        raise ValueError(f"fetch_all: first={first!r} is in skip")
    loop = asyncio.get_running_loop()
    t_end = loop.time() + max(0.0, float(deadline_s))
    sem = asyncio.Semaphore(max(1, int(concurrency)))
    shared = _process_semaphore(loop)

    async def one(name: str, spec: Call) -> Tuple[str, Dict[str, Any]]:
        fn, args, kwargs = spec
        async with sem, shared:
            budget = min(float(timeout_s), t_end - loop.time())
            if budget <= 0:
                return name, _skipped("report deadline reached")
            try:
                res = await asyncio.wait_for(asyncio.to_thread(fetch_sync, fn, *args, **kwargs), budget)
            except asyncio.TimeoutError:
                res = {
                    "ok": False,
                    "error": f"timeout after {budget:.0f}s",
                    "fetched_at": _utc_stamp(),
                    "ms": int(budget * 1000),
                    "systemic": True,
                    "group": tool_errors.UNAVAILABLE,
                }
                _log_failure(name, tool_errors.UNAVAILABLE, None, res["error"], None)
            else:
                failure = res.pop("_failure", None)
                if failure is not None:
                    _log_failure(name, *failure)
                    _note_group(failure[0])
        return name, res

    results: Dict[str, Dict[str, Any]] = {}
    if first is not None and first in calls:
        name, res = await one(first, calls[first])
        results[name] = res
        if not res.get("ok") and res.get("systemic"):
            for other in calls:
                if other in skip:
                    results[other] = _skipped(NOT_WITH_KEY)
                elif other != first:
                    results[other] = _skipped(f"{first} failed: {res.get('error')}"[:_ERROR_MAX])
            return results
    if not skip:
        rest = [one(name, spec) for name, spec in calls.items() if name != first]
        for name, res in await asyncio.gather(*rest):
            results[name] = res
        return results
    rest = [one(name, spec) for name, spec in calls.items() if name != first and name not in skip]
    gathered = dict(await asyncio.gather(*rest))
    for name in calls:
        if name != first:
            results[name] = _skipped(NOT_WITH_KEY) if name in skip else gathered[name]
    return results


def data_of(result: Optional[Dict[str, Any]]) -> Any:
    """The payload of a successful fetch, else None."""
    if isinstance(result, dict) and result.get("ok"):
        return result.get("data")
    return None


def source_meta(results: Dict[str, Dict[str, Any]], names: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, Any]]:
    """{name: {ok, fetched_at, ms[, error]}} for a report's "sources" field."""
    out: Dict[str, Dict[str, Any]] = {}
    for name in names if names is not None else results:
        res = results.get(name)
        if res is None:
            continue
        meta = {"ok": bool(res.get("ok")), "fetched_at": res.get("fetched_at"), "ms": res.get("ms")}
        if not res.get("ok"):
            meta["error"] = res.get("error")
        out[name] = meta
    return out
