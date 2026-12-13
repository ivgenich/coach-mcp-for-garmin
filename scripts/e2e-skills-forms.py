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
   without, is stored at once.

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
    at 127.0.0.1:port until it is killed."""
    sys.path.insert(0, REPO)
    os.environ.pop("SKILLS", None)
    from evals import harness

    state = harness.load_state("plan_2026_11_23", [], {})
    with harness.start_server("full", state, NOW, TZ, plan="memory", checkin="empty") as srv:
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


def per_call_check() -> None:
    """One server process over HTTP; two calls that differ only in the capability their _meta declares."""
    import socket
    import subprocess
    import time

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
    child = subprocess.Popen(
        [sys.executable, "-B", os.path.abspath(__file__), "--serve-http", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline or child.poll() is not None:
                    raise RuntimeError("the HTTP server did not start") from None
                time.sleep(0.2)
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
    print("e2e-skills-forms: " + ("FAIL " + ", ".join(FAILED) if FAILED else "PASS"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
