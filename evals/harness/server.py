"""The real MCP server in process, over the fake Garmin, with a frozen clock and a fixed internal-error ref.

start_server() builds the server exactly as the image does: launch.main() with this repo's code and upstream
garmin-mcp (the tool policy, the read-only gate, the tool-error wrapper, the description note, text hygiene, the
mode's server instructions), only MCPServer.run captured and the Garmin login answered by the fake (full mode:
upstream's background login returns FakeGarmin; key mode: the real key_mode.install() with a fake authenticator
and HTTP layer). Tools are listed and called with the official mcp client in memory (the 2026-07-28 era), so the
model sees exactly what a client of the server sees. No network, no port, no product change.

Patched for the life of the server, in the harness only:
- status_common.now_local / today_local (on the package and in status_common.clock): the frozen clock (the
  status tools' "today", the bad-input date hint);
- status_common._utc_stamp and weekly_status._utc_stamp (each on the package and in the module that reads it,
  status_common.fetch and weekly_status.base): the frozen clock in UTC (sources' fetched_at);
- tool_errors.new_ref: FIXED_REF, so an internal error always reads "(ref 0badc0de)";
- with history other than "off": the history tools over an in-memory fixture (evals/harness/history.py);
- with writes other than "off": Stage 2's real plan_commit and plan_cancel, as PLAN_WRITES=on serves them
  (evals/harness/plans.py: the scope and confirmation stand-ins, the "committed" seed);
- with checkin other than "off": the real log_checkin and get_checkins, as CHECKIN=on serves them, over an
  in-memory store with the fixture's record (evals/harness/checkin.py);
- with analysis other than "off": the real get_metric_trend and analyze_activity's store hook, as ANALYSIS_STORE=on
  serves them, over an in-memory store (evals/harness/analysis.py).
One server per process at a time (upstream's client is a module global).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import datetime as dt
import io
import logging
import os
import secrets
import sys
import tempfile
import threading
import time
from unittest import mock
from zoneinfo import ZoneInfo

from . import analysis as analysis_fixture
from . import checkin as checkin_fixture
from . import fake_garmin
from . import history as history_fixture
from . import plans as plan_fixture
from .state import empty_state

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
EXT = os.path.join(REPO, "ext")

FIXED_REF = "0badc0de"
CALL_TIMEOUT_S = 60.0
LOGIN_WAIT_S = 30.0
MODES = ("full", "key")
# The modules upstream's main() configures with the Garmin client, in its order.
UPSTREAM_MODULES = (
    "activity_management",
    "health_wellness",
    "user_profile",
    "devices",
    "gear_management",
    "weight_management",
    "challenges",
    "training",
    "workouts",
    "data_management",
    "womens_health",
    "nutrition",
    "workout_builders",
    "courses",
    "activity_analysis",
    "calendar_events",
)
# Settings a server run may see; any other value the eval process has is removed for the run.
_CLEARED_ENV = (
    "GARMIN_ENABLED_TOOLS",
    "GARMIN_DISABLED_TOOLS",
    "GARMIN_TOOL_PROFILE",
    "GARMIN_MCP_HTTP_TOKEN",
    "GARMIN_PERSONAL_API_KEY",
    "GARMIN_PERSONAL_API_BASE_URL",
    "GARMIN_IS_CN",
    "GARMIN_KEY_TOKEN_CACHE",
    "EDGE_CLIENT_IP_HEADER",
    "PUBLIC_URL",
    "RAILWAY_PUBLIC_DOMAIN",
    "OWNER_SECRET",
    "MCP_BEARER_TOKEN",
    "AUTH_DB",
    "ALLOWED_REDIRECT_URIS",
    "GARMIN_EMAIL",
    "GARMIN_PASSWORD",
)
_QUIET_LOGGERS = ("mcp", "garmin_mcp", "garminconnect", "garmin_personal_api", "httpx", "anyio")

_ONE_SERVER = threading.Lock()


@dataclasses.dataclass(frozen=True)
class ToolOutcome:
    """One tool call as the model sees it: the result text and the MCP isError flag."""

    text: str
    is_error: bool


def ext_modules():
    """Import ext/ as launch.py does (its folder on sys.path, mcp2_compat's finder first) and return the
    modules the harness uses."""
    if EXT not in sys.path:
        sys.path.insert(0, EXT)
    import mcp2_compat

    mcp2_compat.register_finder()
    import key_mode
    import launch
    import server_instructions
    import status_common
    import tool_errors
    import weekly_status

    return dataclasses.make_dataclass(
        "Ext",
        ["launch", "key_mode", "status_common", "tool_errors", "weekly_status", "server_instructions", "mcp2_compat"],
    )(launch, key_mode, status_common, tool_errors, weekly_status, server_instructions, mcp2_compat)


def frozen_now(now, tz):
    """`now` ("2026-03-18T06:30", local time in `tz`; an offset is converted) as an aware datetime in `tz`."""
    zone = ZoneInfo(tz)
    moment = dt.datetime.fromisoformat(now)
    return moment.replace(tzinfo=zone) if moment.tzinfo is None else moment.astimezone(zone)


def clock_line(now, tz):
    """The one line every variant's system prompt starts with, e.g. "Current date and time: Wednesday,
    18 March 2026, 06:30 (Europe/Athens, UTC+02:00)." (claude.ai gives the model the same facts)."""
    moment = frozen_now(now, tz) if isinstance(now, str) else now.astimezone(ZoneInfo(tz))
    offset = moment.strftime("%z")
    offset = f"UTC{offset[:3]}:{offset[3:]}" if offset else "UTC"
    return (
        f"Current date and time: {moment.strftime('%A')}, {moment.day} {moment.strftime('%B %Y')}, "
        f"{moment.strftime('%H:%M')} ({tz}, {offset})."
    )


class _Loop:
    """An asyncio loop on its own thread, so call() works whether or not the caller runs a loop."""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name="eval-mcp-client", daemon=True)
        self.thread.start()

    def run(self, coro, timeout):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise TimeoutError(f"tool call did not finish within {timeout:g} s") from None

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        if not self.thread.is_alive():
            self.loop.close()


class Server:
    """A running eval server (start_server() yields it)."""

    def __init__(self, mcp_server, loop, log, mode, now, tz, timeout, elicit=None):
        self._server = mcp_server
        self._elicit = elicit
        self.elicitations = []  # the confirmation forms the server asked the client (their messages)
        self._loop = loop
        self._log = log
        self.mode = mode
        self.now = now
        self.tz = tz
        self.timeout = timeout
        self.tools, self.instructions = self._loop.run(self._discover(), timeout)

    async def _discover(self):
        from mcp.client import Client

        async with Client(self._server, mode="auto") as client:  # the 2026 discover result names the instructions
            instructions = client.session.discover_result.instructions or ""
            listed = await client.list_tools()
        tools = [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in listed.tools
        ]
        return tools, instructions

    def _client(self):
        """The in-memory MCP client; with an elicitation callback ("declined") it declares form elicitation and
        connects with the initialize handshake (mode="legacy"), whose session carries server-to-client requests
        (on the 2026 protocol plan_confirm asks through the input-required round instead)."""
        from mcp.client import Client

        if self._elicit is None:
            return Client(self._server, mode="auto")

        async def elicit(context, params):
            self.elicitations.append(getattr(params, "message", ""))
            return await self._elicit(context, params)

        return Client(self._server, mode="legacy", elicitation_callback=elicit)

    async def _call(self, name, args):
        from mcp.shared.exceptions import MCPError

        async with self._client() as client:
            try:
                return await client.call_tool(name, args)
            except MCPError as exc:
                return exc

    def call(self, name, args):
        """Call tool `name` with `args` through the server, as the model's tool_use would: a ToolOutcome.
        Raises TimeoutError after `timeout` seconds (60 by default)."""
        from mcp.shared.exceptions import MCPError

        self._log.tool = name
        try:
            result = self._loop.run(self._call(name, dict(args or {})), self.timeout)
        finally:
            self._log.tool = None
        if isinstance(result, MCPError):
            return ToolOutcome(text=f"Error: {result}", is_error=True)
        parts = []
        for block in result.content or ():
            text = getattr(block, "text", None)
            parts.append(
                text
                if getattr(block, "type", None) == "text" and isinstance(text, str)
                else f"[{getattr(block, 'type', 'unknown')} content]"
            )
        return ToolOutcome(text="\n".join(parts), is_error=bool(result.is_error))

    @property
    def calls(self):
        """Every Garmin client call so far, in order: {"tool", "method", "args", "kwargs"} (JSON-safe)."""
        return list(self._log.calls)

    @property
    def missing(self):
        """Client names a tool asked for that the client does not have: {"tool", "method"}."""
        return list(self._log.missing)

    @property
    def clock_line(self):
        return clock_line(self.now, self.tz)


@contextlib.contextmanager
def start_server(
    mode,
    state,
    now,
    tz,
    *,
    timeout=CALL_TIMEOUT_S,
    history="off",
    plan="off",
    writes="off",
    checkin="off",
    analysis="off",
):
    """Run the server in `mode` ("full" or "key") over the fake Garmin `state` (load_state()'s result, or None
    for no data), with the clock frozen at `now` ("2026-03-18T06:30", local time) in zone `tz` (also the
    server's REPORT_TZ). history: a fixture of evals/harness/history.py ("athlete", "partial", "two_weeks",
    "mismatch") adds find_similar_weeks and search_history over it; "off" (the default) leaves them out.
    plan: "memory" adds plan_assess, plan_preview and plan_get over an in-memory plan store (full mode only);
    "tracked" also turns PLAN_TRACKING on (log_feedback, plan_review_week, the plan in the status reports) over
    plans.TRACKED_PLAN; "drafted" the same with that plan a draft only (plan_activate starts it); "reviewed" the
    same over plans.REVIEWED_PLAN with feedback stored (the weekly review); "pained" the same over plans.PAINED_PLAN
    with sharp pain stored after yesterday's long run and a threshold run today (the daily status' pain cap);
    "coached" the same with no plan and pain stored by date for yesterday (daily rules v4's pain cap).
    writes (needs plan="memory"): "on", "declined" or "committed" serves the real plan_commit and plan_cancel
    as PLAN_WRITES=on does (plans.py: "declined" declines every confirmation form, "committed" has the next 7 days
    of the marathon plan on Garmin before the first call).
    checkin: a fixture of evals/harness/checkin.py ("empty", "stored_nose_throat", ...) serves the real
    log_checkin and get_checkins as CHECKIN=on does (both modes), over an in-memory check-in store (srv.checkin_store)
    that names the plan fixture's account when there is one; it raises CheckinToolsMissing in a tree without the
    check-in code. "off" (the default) changes nothing.
    analysis: a fixture of evals/harness/analysis.py ("empty", "swims") serves the real get_metric_trend as
    ANALYSIS_STORE=on does, over an in-memory analysis store (srv.analysis_store) that analyze_activity's hook fills
    too; "swims" stores seven swims of the last three months before the first turn. "off" changes nothing.
    Yields a Server: .tools, .instructions, .call(name, args), .calls."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    if history not in history_fixture.FIXTURES:
        raise ValueError(f"history must be one of {history_fixture.FIXTURES}, got {history!r}")
    if plan not in plan_fixture.FIXTURES or (plan != "off" and mode != "full"):
        raise ValueError(f"plan must be one of {plan_fixture.FIXTURES} (memory in full mode only), got {plan!r}")
    if writes not in plan_fixture.WRITES_FIXTURES or (writes != "off" and plan != "memory"):
        raise ValueError(
            f"writes must be one of {plan_fixture.WRITES_FIXTURES} (not off only with plan='memory'), got {writes!r}"
        )
    if checkin not in checkin_fixture.FIXTURES:
        raise ValueError(f"checkin must be one of {checkin_fixture.FIXTURES}, got {checkin!r}")
    if analysis not in analysis_fixture.FIXTURES:
        raise ValueError(f"analysis must be one of {analysis_fixture.FIXTURES}, got {analysis!r}")
    moment = frozen_now(now, tz)
    if not _ONE_SERVER.acquire(blocking=False):
        raise RuntimeError("an eval server is already running in this process (one at a time)")
    try:
        with contextlib.ExitStack() as stack:
            yield _start(
                stack,
                mode,
                state if state is not None else empty_state(),
                moment,
                tz,
                timeout,
                history,
                plan,
                writes,
                checkin,
                analysis,
            )
    finally:
        _ONE_SERVER.release()


def _start(
    stack, mode, state, moment, tz, timeout, history="off", plan="off", writes="off", checkin="off", analysis="off"
):
    ext = ext_modules()
    import garmin_mcp
    from garmin_mcp import courses, tool_annotations
    from mcp.server.mcpserver import MCPServer

    keyed = mode == "key"
    env = {"GARMIN_AUTH": mode, "GARMIN_MCP_TRANSPORT": "stdio", "GARMIN_MCP_STATELESS_HTTP": "false", "REPORT_TZ": tz}
    stack.enter_context(mock.patch.dict(os.environ, env))
    for name in _CLEARED_ENV:
        os.environ.pop(name, None)
    if keyed:
        folder = stack.enter_context(tempfile.TemporaryDirectory(prefix="eval-key-"))
        os.environ["GARMIN_PERSONAL_API_KEY"] = "EVAL-ONLY-" + secrets.token_urlsafe(24)
        os.environ["GARMIN_KEY_TOKEN_CACHE"] = os.path.join(folder, "garmin-key", "token.json")

    _quiet_logging(stack)

    # The clock and the ref.
    utc_stamp = moment.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat()
    # On the package (other modules call sc.today_local) and where status_common's own code reads each one.
    for where in ("status_common", "status_common.clock"):
        stack.enter_context(mock.patch(f"{where}.now_local", lambda zone: moment.astimezone(zone)))
        stack.enter_context(mock.patch(f"{where}.today_local", lambda zone: moment.astimezone(zone).date()))
    for where in ("status_common", "status_common.fetch", "weekly_status", "weekly_status.base"):
        stack.enter_context(mock.patch(f"{where}._utc_stamp", lambda: utc_stamp))
    stack.enter_context(mock.patch.object(ext.tool_errors, "new_ref", lambda: FIXED_REF))
    if history != "off":
        history_fixture.install(stack, ext.launch, history, moment.date(), keyed)
    store = plan_fixture.install(stack, ext.launch, writes, plan, history) if plan != "off" else None
    checkins = checkin_fixture.install(stack, ext.launch, checkin, store, moment.date()) if checkin != "off" else None
    analyses = analysis_fixture.install(stack, ext.launch, analysis) if analysis != "off" else None

    # Upstream's globals and launch's, restored when the server stops.
    saved = (
        courses.register_tools,
        tool_annotations.READ_ONLY_TOOLS,
        tool_annotations.ADDITIVE_TOOLS,
        tool_annotations.DESTRUCTIVE_TOOLS,
        tool_annotations.IDEMPOTENT_TOOLS,
        garmin_mcp.FastMCP,
        garmin_mcp.init_api,
        tool_annotations.LOCAL_ONLY_TOOLS,
    )
    clients = {name: getattr(getattr(garmin_mcp, name), "garmin_client", None) for name in UPSTREAM_MODULES}

    def restore():
        (
            courses.register_tools,
            tool_annotations.READ_ONLY_TOOLS,
            tool_annotations.ADDITIVE_TOOLS,
            tool_annotations.DESTRUCTIVE_TOOLS,
            tool_annotations.IDEMPOTENT_TOOLS,
            garmin_mcp.FastMCP,
            garmin_mcp.init_api,
            tool_annotations.LOCAL_ONLY_TOOLS,
        ) = saved
        for name, client in clients.items():
            getattr(garmin_mcp, name).garmin_client = client
        ext.launch._AUTH, ext.launch._KEY_MODE = None, False
        ext.mcp2_compat.set_server_overrides()
        ext.mcp2_compat.set_asgi_middleware()

    stack.callback(restore)

    log = fake_garmin.CallLog(state.get("faults"), keyed)
    served = []
    stdout, root = sys.stdout, logging.getLogger()
    root_state = (root.handlers[:], root.level)
    with contextlib.ExitStack() as boot:
        boot.enter_context(mock.patch.object(MCPServer, "run", lambda server, *a, **k: served.append(server)))
        boot.enter_context(contextlib.redirect_stderr(io.StringIO()))
        if keyed:
            boot.enter_context(mock.patch.object(ext.key_mode, "install", _key_install(ext.key_mode, state, log)))
        else:
            start = garmin_mcp._PendingGarminClient.start
            client = fake_garmin.RecordingClient(fake_garmin.FakeGarmin(state), log)
            boot.enter_context(
                mock.patch.object(
                    garmin_mcp._PendingGarminClient, "start", lambda pending, login: start(pending, lambda: client)
                )
            )
        try:
            ext.launch.main([])
        finally:
            sys.stdout = stdout  # upstream's main() filters stdout to its own thread; no stdio transport here
            root.handlers[:] = root_state[0]  # key mode's main() adds a stderr handler and sets INFO
            root.setLevel(root_state[1])
        pending = garmin_mcp.activity_management.garmin_client._client
        deadline = time.monotonic() + LOGIN_WAIT_S
        while pending.login_state() == "pending" and time.monotonic() < deadline:
            time.sleep(0.01)
    if pending.login_state() != "ready" or len(served) != 1:
        raise RuntimeError(
            f"the eval server did not start (login {pending.login_state()}, {len(served)} server(s) built)"
        )
    loop = _Loop()
    stack.callback(loop.close)
    srv = Server(
        served[0], loop, log, mode, moment, tz, timeout, elicit=plan_fixture.decline if writes == "declined" else None
    )
    srv.plan_store = store  # type: ignore[attr-defined]  # the MemoryPlanStore of a plan fixture (tests move its clock), else None
    srv.checkin_store = checkins  # type: ignore[attr-defined]  # the MemoryCheckinStore of a check-in fixture, else None
    srv.analysis_store = analyses  # type: ignore[attr-defined]  # the MemoryAnalysisStore of an analysis fixture, else None
    if writes == "committed":
        plan_fixture.seed(srv.call)
        with log._lock:
            del log.calls[:]
        log.write_counts.clear()
    if analysis != "off":
        analysis_fixture.seed(analysis, analyses, srv.call)
        with log._lock:
            del log.calls[:]
    return srv


def _key_install(key_mode, state, log):
    """key_mode.install() with Garmin's client replaced by the fakes, and the client it logs in with wrapped
    in the RecordingClient."""
    real_install = key_mode.install

    def install(key, cache_file=None, **kwargs):
        import garmin_mcp

        tokens = real_install(
            key,
            cache_file,
            authenticator=fake_garmin.FakeAuthenticator(time.time),
            http=fake_garmin.FakePersonalApiHttp(state, log.slot),
        )
        key_login = garmin_mcp.init_api

        def init_api(email=None, password=None):
            return fake_garmin.RecordingClient(key_login(email, password), log)

        garmin_mcp.init_api = init_api
        return tokens

    return install


def _quiet_logging(stack):
    """Drops the server's own log lines (garmin_ext.*, its level kept at INFO) and the libraries'."""
    loggers = [(logging.getLogger(name), logging.NullHandler()) for name in ("garmin_ext", *_QUIET_LOGGERS)]
    for logger, handler in loggers:
        saved = (logger.handlers[:], logger.propagate, logger.level)

        def restore(logger=logger, saved=saved):
            logger.handlers[:], logger.propagate = saved[0], saved[1]
            logger.setLevel(saved[2])

        stack.callback(restore)
        logger.handlers[:] = [handler]
        logger.propagate = False
        if logger.name == "garmin_ext":
            logger.setLevel(logging.INFO)
