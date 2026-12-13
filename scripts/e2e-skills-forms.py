#!/usr/bin/env python3
"""End-to-end check of the skills and the check-in confirm form (1.4.2) through a real server process over stdio.

    ~/.cache/coach-mcp-ci/venv-history/bin/python -B scripts/e2e-skills-forms.py

It starts this script again with --serve as a child process: the real server (launch.main(), upstream garmin-mcp,
SKILLS unset so at its default) over the eval harness's fake Garmin (evals/harness: the plan world
plan_2026_11_23, the plan tools over a memory plan store, CHECKIN over a memory check-in store), speaking MCP over
stdio. The parent connects with the official mcp client, as Claude Code does, and checks:

1. skills/list lists six skills, and skill://race-week/SKILL.md reads back with the size and digest the list gives;
2. a client that declares form elicitation (protocol 2026-07-28, the input-required round) gets one form for
   log_checkin: "Store it" stores, "Don't store" stores nothing (stored false);
3. a client without forms gets no form and the read-back answer;
4. a client on the older protocol (initialize handshake) with forms gets the form during the call;
5. over streamable HTTP (a second child, --serve-http), two calls to one server process that differ only in the
   capability their _meta declares: the one with forms gets the form (round 1, nothing stored), the next one,
   without, is stored at once;
6. a form that gets no answer (the client answers the form with an error, dismisses it, or lets it time out, a
   child with a 2 s wait) stores nothing and says so with the neutral note, approved false, never "the athlete
   did not approve"; an explicit decline keeps that note;
7. CHECKIN_FORM=off (a child started with it): a client that declares forms gets none, and the call stores with
   its read-back;
8. the form shows the whole pain group a correction leaves, and a pain without its location and sharp gets its
   error without a form (every check comes before the form);
9. rules v6 in shadow over HTTP (a child whose log goes to a file): yesterday's chest_fever_aches check-in, then
   get_daily_status three times: the log has exactly one "rules v6 shadow:" line for the report date, with same or
   differs and the carried day only, no code and no cap kind, and the answers carry no shadow.

One line per check (PASS or FAIL); exit status 1 on any FAIL. Needs a Python with mcp 2.x and upstream
garmin-mcp (the venvs of scripts/ci-local.sh --setup). No network, no Garmin, no API key.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
NOW, TZ = "2026-11-23T07:00", "Europe/London"
PV_META = "io.modelcontextprotocol/protocolVersion"
CC_META = "io.modelcontextprotocol/clientCapabilities"
SKILLS = ["morning-check-in", "weekly-review", "race-pacing", "race-week", "plan-week", "workout-review"]
FAILED: list = []


def serve(port: int = 0) -> None:
    """The child: the real server over the fake Garmin, on stdio until stdin closes, or (port) on streamable HTTP
    at 127.0.0.1:port until it is killed. E2E_CONFIRM_TIMEOUT_S shortens the form's wait (check 6); E2E_LOG=1 sends
    the server's own log lines (garmin_ext, at its INFO level) to stderr (check 8)."""
    sys.path.insert(0, REPO)
    os.environ.pop("SKILLS", None)
    import logging

    from evals import harness

    if os.environ.get("E2E_CONFIRM_TIMEOUT_S"):
        sys.path.insert(0, os.path.join(REPO, "ext"))
        import checkin_tools

        checkin_tools.CHECKIN_CONFIRM_TIMEOUT_S = float(os.environ["E2E_CONFIRM_TIMEOUT_S"])
    state = harness.load_state("plan_2026_11_23", [], {})
    with harness.start_server("full", state, NOW, TZ, plan="memory", checkin="empty") as srv:
        if os.environ.get("E2E_LOG") == "1":
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
            logging.getLogger("garmin_ext").addHandler(handler)
        if port:
            import uvicorn

            uvicorn.run(srv._server.streamable_http_app(), host="127.0.0.1", port=port, log_level="warning")
        else:
            srv._server.run("stdio")


def post(port: int, request_id: int, tool: str, args: dict, capabilities: dict) -> dict:
    """One 2026-07-28 tools/call over HTTP, its _meta declaring `capabilities`: the JSON-RPC result."""
    import urllib.request

    body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": tool, "arguments": args, "_meta": {PV_META: "2026-07-28", CC_META: capabilities}},
    }
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=json.dumps(body).encode(),
        headers={
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": "2026-07-28",
            "mcp-method": "tools/call",
            "mcp-name": tool,
        },
    )
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.loads(answer.read())["result"]


def http_child(extra_env: dict, stderr=None):
    """(the child process, its port): the real server over streamable HTTP, started and answering."""
    import socket
    import subprocess
    import time

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
    child = subprocess.Popen(
        [sys.executable, "-B", os.path.abspath(__file__), "--serve-http", str(port)],
        env={**env, **extra_env},
        stdout=subprocess.DEVNULL,
        stderr=stderr if stderr is not None else subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 60
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return child, port
        except OSError:
            if time.monotonic() > deadline or child.poll() is not None:
                child.kill()
                raise RuntimeError("the HTTP server did not start") from None
            time.sleep(0.2)


def text_of(result: dict) -> dict:
    return json.loads(result["content"][0]["text"]) if result.get("content") else {}


def shadow_check() -> None:
    """Rules v6 in shadow through a real server: one INFO line per report date, holding no code and no kind."""
    import re
    import tempfile

    with tempfile.TemporaryFile(mode="w+") as log:
        child, port = http_child({"E2E_LOG": "1"}, stderr=log)
        try:
            yesterday = "2026-11-22"
            stored = text_of(post(port, 1, "log_checkin", {"date": yesterday, "symptoms": "chest_fever_aches"}, {}))
            check("shadow: yesterday's check-in stored", stored.get("stored") is True, str(stored))
            answers = [post(port, 2 + n, "get_daily_status", {}, {}) for n in range(3)]
        finally:
            child.terminate()
            child.wait(10)
        log.seek(0)
        lines = [line.rstrip("\n") for line in log if "rules v6 shadow" in line]
    ok = all(not a.get("isError") for a in answers)
    check("shadow: get_daily_status answers", ok, str(answers[0])[:300])
    check(
        "shadow: no shadow in the answers",
        not any("shadow" in json.dumps(a) or "v6" in json.dumps(a) for a in answers),
    )
    check("shadow: exactly one log line for three reports of one date", len(lines) == 1, str(lines))
    line = lines[0] if lines else ""
    want = re.compile(r"^INFO garmin_ext\.plans: rules v6 shadow: report 2026-11-23: (same|differs); carried from 1d$")
    check("shadow: the line holds the date, same or differs and the carried day", bool(want.match(line)), line)
    words = ("symptoms", "pain", "chest", "fever", "rest", "as_planned", "zone2", "v5", "detail")
    check("shadow: no code and no cap kind in the INFO line", not any(w in line for w in words), line)


def no_answer_check() -> None:
    """A form with no answer (an error, a dismissal, a timeout) gets the neutral note; a decline its own."""
    import mcp_types
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters

    async def failing(context, form):
        raise RuntimeError("this client cannot show the form")

    async def dismissing(context, form):
        return mcp_types.ElicitResult(action="cancel")

    async def declining(context, form):
        return mcp_types.ElicitResult(action="decline")

    async def silent(context, form):
        await asyncio.sleep(30)  # longer than the child's 2 s wait
        return mcp_types.ElicitResult(action="cancel")

    async def run_all() -> None:
        import checkin_tools

        base = params()
        slow = StdioServerParameters(
            command=base.command, args=base.args, env={**base.env, "E2E_CONFIRM_TIMEOUT_S": "2"}
        )
        cases = [
            ("an error from the client", failing, base, "legacy", checkin_tools.NOTE_NO_ANSWER),
            ("a dismissed form", dismissing, base, "auto", checkin_tools.NOTE_NO_ANSWER),
            ("no answer in time", silent, slow, "legacy", checkin_tools.NOTE_NO_ANSWER),
            ("an explicit decline", declining, base, "auto", checkin_tools.NOTE_DECLINED),
        ]
        for name, callback, server, mode, note in cases:
            async with Client(server, mode=mode, elicitation_callback=callback) as client:
                out = await call(client, "log_checkin", {"feel": 2})
                stored = await call(client, "get_checkins", {"days": 1})
            got = (out.get("stored"), out.get("approved"), out.get("note")) if isinstance(out, dict) else out
            check(f"{name}: nothing stored, approved false, its note", got == (False, False, note), str(out))
            check(f"{name}: nothing in the store", stored.get("checkins") == [], str(stored))

    import logging

    sys.path.insert(0, os.path.join(REPO, "ext"))
    quiet = logging.getLogger("mcp")  # the client logs the failing callback's traceback: expected here
    level = quiet.level
    quiet.setLevel(logging.CRITICAL)
    try:
        asyncio.run(run_all())
    finally:
        quiet.setLevel(level)


def form_text_check() -> None:
    """The form shows the pain as it will be stored, and a refused pain group gets its error with no form."""
    from mcp.client import Client

    async def run() -> None:
        seen: list = []
        async with Client(params(), mode="auto", elicitation_callback=answering("Store it", seen)) as client:
            await call(client, "log_checkin", {"pain": 4, "pain_location": "knee", "sharp": False})
            out = await call(client, "log_checkin", {"pain_location": "ankle"})
            check(
                "a location-only correction: the form shows the whole pain",
                bool(seen) and "Pain 4 of 10 at the ankle, not sharp." in seen[-1],
                str(seen[-1:]),
            )
            check(
                "a location-only correction: stored",
                isinstance(out, dict) and out.get("changed") == ["pain_location"],
                str(out),
            )
            asked = len(seen)
            out = await call(client, "log_checkin", {"date": "2026-11-22", "pain": 4})
            check(
                "pain without its parts: the error, no form",
                len(seen) == asked and "Invalid input" in str(out),
                str(out),
            )

    asyncio.run(run())


def form_off_check() -> None:
    """CHECKIN_FORM=off: a client that declares forms gets none, and the call stores with its read-back."""
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters

    async def run() -> None:
        base = params()
        off = StdioServerParameters(command=base.command, args=base.args, env={**base.env, "CHECKIN_FORM": "off"})
        seen: list = []
        for mode in ("auto", "legacy"):
            async with Client(off, mode=mode, elicitation_callback=answering("Don't store", seen)) as client:
                out = await call(client, "log_checkin", {"feel": 4})
            check(f"CHECKIN_FORM=off ({mode}): no form", seen == [], str(seen))
            ok = isinstance(out, dict) and out.get("stored") is True and "read_back_en" in out
            check(f"CHECKIN_FORM=off ({mode}): stored with its read-back", ok, str(out))

    asyncio.run(run())


def per_call_check() -> None:
    """One server process over HTTP; two calls that differ only in the capability their _meta declares."""
    child, port = http_child({})
    try:
        first = post(port, 1, "log_checkin", {"feel": 4}, {"elicitation": {"form": {}}})
        second = post(port, 2, "log_checkin", {"feel": 3}, {})
        stored = json.loads(post(port, 3, "get_checkins", {"days": 1}, {})["content"][0]["text"])
        check("HTTP, a call declaring forms: round 1 is the form", first.get("resultType") == "input_required")
        text = json.loads(second["content"][0]["text"]) if second.get("content") else {}
        check("HTTP, the next call without forms: no form, stored", text.get("stored") is True, str(second))
        feel = [c["feel"] for c in stored.get("checkins", [])]
        check("HTTP: only the call without forms stored (round 1 wrote nothing)", feel == [3], str(stored))
    finally:
        child.terminate()
        child.wait(10)


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f": {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


def params():
    from mcp.client.stdio import StdioServerParameters

    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
    return StdioServerParameters(command=sys.executable, args=["-B", os.path.abspath(__file__), "--serve"], env=env)


def answering(choice, seen):
    """An elicitation callback that records the form and picks `choice` (None: accept with no content)."""
    import mcp_types

    async def callback(context, form):
        seen.append(form.message)
        content = None if choice is None else {"confirm": choice}
        return mcp_types.ElicitResult(action="accept", content=content)

    return callback


async def call(client, name, args):
    result = await client.call_tool(name, args)
    text = result.content[0].text
    return json.loads(text) if text.startswith("{") else text


async def skills_check() -> None:
    from typing import Any

    import mcp_types
    from mcp.client import Client
    from pydantic import BaseModel

    class Raw(BaseModel):
        model_config = {"extra": "allow"}

    class Req(mcp_types.Request[Any, str]):
        method: str = "skills/list"
        params: Any = None

    async with Client(params(), mode="auto") as client:
        listing = (await client.session.send_request(Req(method="skills/list", params={}), Raw)).model_dump()
        names = [e["frontmatter"]["name"] for e in listing["skills"]]
        check("skills/list lists six skills", names == SKILLS, str(names))
        uri = "skill://race-week/SKILL.md"
        text = (await client.read_resource(uri)).contents[0].text
        entry = next(e for e in listing["skills"] if e["uri"] == uri)
        digest = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
        same = entry["resources"][0] == {"uri": uri, "digest": digest, "size": len(text.encode())}
        check("race-week reads back with its listed size and digest", same and "# Race week" in text)
        got = (await client.session.send_request(Req(method="skills/get", params={"uri": uri}), Raw)).model_dump()
        check("skills/get gives the same entry", got["skill"] == entry)


async def form_check() -> None:
    from mcp.client import Client

    seen: list = []
    async with Client(params(), mode="auto", elicitation_callback=answering("Store it", seen)) as client:
        out = await call(client, "log_checkin", {"feel": 4, "legs": "fresh"})
        check("2026 form client: one form for log_checkin", len(seen) == 1, str(seen))
        check("the form shows the fields", bool(seen) and "Feel 4 of 5, legs fresh." in seen[0], str(seen))
        check("accepted: stored", isinstance(out, dict) and out.get("stored") is True, str(out))
    seen = []
    async with Client(params(), mode="auto", elicitation_callback=answering("Don't store", seen)) as client:
        out = await call(client, "log_checkin", {"feel": 2})
        stored = await call(client, "get_checkins", {"days": 1})
        check("declined: one form", len(seen) == 1, str(seen))
        check("declined: stored false", isinstance(out, dict) and out.get("stored") is False, str(out))
        check("declined: nothing in the store", stored.get("checkins") == [], str(stored))
    seen = []
    async with Client(params(), mode="auto", elicitation_callback=answering(None, seen)) as client:
        out = await call(client, "log_checkin", {"feel": 2})
        check("accept without the approving choice: stored false", out.get("stored") is False, str(out))
    async with Client(params(), mode="auto") as client:
        out = await call(client, "log_checkin", {"feel": 3})
        check("client without forms: stored with its read-back", out.get("stored") is True and "read_back_en" in out)
    seen = []
    async with Client(params(), mode="legacy", elicitation_callback=answering("Store it", seen)) as client:
        out = await call(client, "log_checkin", {"feel": 5})
        check("legacy protocol: the form during the call", len(seen) == 1, str(seen))
        check("legacy protocol: accepted, stored", out.get("stored") is True, str(out))


def main() -> int:
    if sys.argv[1:] == ["--serve"]:
        serve()
        return 0
    if sys.argv[1:2] == ["--serve-http"]:
        serve(int(sys.argv[2]))
        return 0
    asyncio.run(skills_check())
    asyncio.run(form_check())
    per_call_check()
    no_answer_check()
    form_text_check()
    form_off_check()
    shadow_check()
    print("e2e-skills-forms: " + ("FAIL " + ", ".join(FAILED) if FAILED else "PASS"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
