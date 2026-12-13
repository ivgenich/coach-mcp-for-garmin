#!/usr/bin/env python3
"""Start the local install's server over stdio and check what it lists (CI's local-install job).

    python3 -B scripts/ci-stdio-probe.py --tools config/enabled-tools.txt --version X.Y.Z -- uvx --from . coach-garmin
    python3 -B scripts/ci-stdio-probe.py --tools config/enabled-tools.txt --version X.Y.Z --mcpb DIR

It runs the command after `--` (or, with --mcpb, the command of an unpacked bundle's manifest, as Claude
Desktop does), sends initialize, notifications/initialized and tools/list as one JSON
object per line (MCP's stdio transport), and checks: the handshake answers with serverInfo
"coach-mcp-for-garmin" and ext/version.py's version (--version), the tool names are exactly the names of
the --tools file ('#' starts a comment), and every tool is annotated readOnlyHint=true. One line per check
(PASS or FAIL); exit status 1 on any FAIL. The server's own output on stderr is printed only when a
check failed. No tool is called, so nothing reaches Garmin. Standard library only.
"""

import argparse
import json
import os
import queue
import subprocess
import sys
import threading

PROTOCOL = "2025-06-18"


def names_in(path: str) -> set[str]:
    with open(path, encoding="utf-8") as f:
        return {line.split("#", 1)[0].strip() for line in f} - {""}


class Server:
    def __init__(self, cmd: list[str]):
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1
        )
        self.lines: "queue.Queue[str | None]" = queue.Queue()
        self.err: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.err.extend(self.proc.stderr or []), daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout or []:
            self.lines.put(line)
        self.lines.put(None)

    def send(self, message: dict) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def answer(self, want_id: int, timeout: float, on_request=None) -> dict:
        """The answer with id WANT_ID; ValueError for a line that is not JSON, or when none comes in time. With
        ON_REQUEST, a request from the server (elicitation/create) meanwhile gets on_request(message) as its
        result; without it, it is left unanswered."""
        while True:
            try:
                line = self.lines.get(timeout=timeout)
            except queue.Empty:
                raise ValueError(f"no answer to request {want_id} within {timeout:.0f} s") from None
            if line is None:
                raise ValueError(f"the server exited (status {self.proc.wait()}) before answering request {want_id}")
            try:
                message = json.loads(line)
            except ValueError:
                raise ValueError(f"stdout holds a line that is not JSON: {line[:120]!r}") from None
            if isinstance(message, dict) and "method" in message and "id" in message and on_request is not None:
                self.send({"jsonrpc": "2.0", "id": message["id"], "result": on_request(message)})
            elif isinstance(message, dict) and message.get("id") == want_id:
                return message

    def close(self) -> int:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            return self.proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait()


def schema_properties(tool: dict) -> dict:
    """The input schema's properties. A `ctx` among them means the SDK did not see the Context annotation
    (1.4.2 on Python 3.14): the tool would run without the request Context, and a plan write without its
    confirmation round."""
    return (tool.get("inputSchema") or {}).get("properties") or {}


def probe(cmd: list[str], want: set[str], version: str, timeout: float) -> list[tuple[bool, str]]:
    results: list[tuple[bool, str]] = []
    server = Server(cmd)
    try:
        server.send(_initialize())
        init = server.answer(1, timeout)
        info = (init.get("result") or {}).get("serverInfo") or {}
        got = (info.get("name"), info.get("version"))
        results.append((got == ("coach-mcp-for-garmin", version), f"serverInfo is {got[0]} {got[1]}"))
        server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        server.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = (server.answer(2, timeout).get("result") or {}).get("tools") or []
        names = {t.get("name") for t in tools}
        missing, extra = sorted(want - names), sorted(str(n) for n in names - want)
        results.append(
            (
                not missing and not extra,
                f"{len(names)} tools listed, {len(want)} expected"
                + (f"; missing {', '.join(missing)}" if missing else "")
                + (f"; not expected {', '.join(extra)}" if extra else ""),
            )
        )
        writable = sorted(
            str(t.get("name")) for t in tools if (t.get("annotations") or {}).get("readOnlyHint") is not True
        )
        results.append(
            (not writable, "every tool is readOnlyHint=true" + (f"; not: {', '.join(writable)}" if writable else ""))
        )
        with_ctx = sorted(str(t.get("name")) for t in tools if "ctx" in schema_properties(t))
        results.append(
            (not with_ctx, "no input schema has a ctx property" + (f"; has: {', '.join(with_ctx)}" if with_ctx else ""))
        )
    except (OSError, ValueError) as e:
        results.append((False, str(e)))
    finally:
        code = server.close()
    if not all(ok for ok, _ in results):
        sys.stderr.write("".join(server.err)[-4000:])
        results.append((False, f"the server's exit status: {code}"))
    return results


def mcpb_command(folder: str) -> list[str]:
    """The command Claude Desktop runs for the bundle unpacked in FOLDER: its manifest's mcp_config command and
    args, with ${__dirname} replaced. The env comes from this process (the caller sets the settings)."""
    with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
        config = json.load(f)["server"]["mcp_config"]
    folder = os.path.abspath(folder)
    return [config["command"]] + [arg.replace("${__dirname}", folder) for arg in config.get("args", [])]


def _initialize(capabilities: "dict | None" = None) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL,
            "capabilities": capabilities or {},
            "clientInfo": {"name": "ci-stdio-probe", "version": "1"},
        },
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--tools", required=True, help="the file of the tool names the server must list")
    p.add_argument("--version", required=True, help="the version serverInfo must carry")
    p.add_argument(
        "--timeout", type=float, default=600.0, help="seconds to wait for each answer (the first start installs)"
    )
    p.add_argument(
        "--mcpb",
        metavar="DIR",
        help="an unpacked .mcpb: run its manifest's command and args, ${__dirname} being DIR (instead of --)",
    )
    p.add_argument("cmd", nargs=argparse.REMAINDER, help="-- then the command that starts the server")
    args = p.parse_args(argv)
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if args.mcpb:
        cmd = mcpb_command(args.mcpb)
    if not cmd:
        p.error("give the server's command after --, or --mcpb DIR")
    results = probe(cmd, names_in(args.tools), args.version, args.timeout)
    for ok, line in results:
        print(f"{'PASS' if ok else 'FAIL'} {line}", flush=True)
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
