"""Tests for client_probe.py: the INFO line naming each connecting MCP client (the surface probe, 1.2.4).

    cd ext && python -m unittest discover -s tests -t tests -p test_client_probe.py

The line's parts and the middleware run on the standard library; the last class runs the server launch.main()
builds and connects the official client in both protocol eras (needs upstream and the SDK).
"""

from __future__ import annotations

import asyncio
import os
import types
import unittest

import client_probe as cp

from test_launch_support import captured_records, ERAS, handshake, RealServerCase

EXT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # ext/: the modules under test
INIT = {
    "protocolVersion": "2025-11-25",
    "clientInfo": {"name": "claude-ai", "version": "0.1.0"},
    "capabilities": {
        "elicitation": {"form": {}, "url": {}},
        "roots": {"listChanged": True},
        "extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html"]}},
    },
}


def run(probe, ctx, result):
    async def call_next(_ctx):
        return result

    return asyncio.run(probe(ctx, call_next))


class Line(unittest.TestCase):
    def test_initialize_line(self):
        text = cp.describe(INIT["clientInfo"], "2025-11-25", "2025-11-25", INIT["capabilities"], "initialize")
        self.assertEqual(
            text,
            "client: name=claude-ai version=0.1.0 protocol=2025-11-25 requested=2025-11-25 "
            "via=initialize capabilities=elicitation(form,url) "
            "extensions(io.modelcontextprotocol/ui) roots(listChanged)",
        )

    def test_names_only_never_values(self):
        caps = {"experimental": {"x": {"token": "s3cret-value"}}, "sampling": {"tools": {"secret": 1}}}
        text = cp.describe({"name": "c"}, None, None, caps, "initialize")
        self.assertIn("capabilities=experimental(x) sampling(tools)", text)
        for leaked in ("s3cret", "secret", "token"):
            self.assertNotIn(leaked, text)

    def test_odd_values_are_cleaned(self):
        info = {"name": "Evil Name\nINFO fake: line <a@b.example>" + "x" * 100, "version": 7}
        text = cp.describe(info, "latest; drop", "2025-11-25", {"bad key!": {}, "ok": {"2nd": {}}}, "initialize")
        self.assertNotIn("\n", text)
        self.assertNotIn("@", text)
        name = text.split("name=", 1)[1].split(" ", 1)[0]
        self.assertEqual(len(name), cp.MAX_LEN)
        self.assertIn("version=- protocol=- requested=2025-11-25", text)
        self.assertIn("capabilities=ok(other) other", text)

    def test_empty_elicitation_is_form_and_nothing_is_none(self):
        self.assertEqual(cp.capability_names({"elicitation": {}}), "elicitation(empty=form)")
        self.assertEqual(cp.capability_names({}), "none")
        self.assertEqual(cp.capability_names(None), "none")
        self.assertIn("name=- version=-", cp.describe(None, None, None, None, "envelope"))

    def test_many_keys_are_capped(self):
        caps = {f"cap{i:02d}": {} for i in range(cp.MAX_KEYS + 5)}
        names = cp.capability_names(caps).split()
        self.assertEqual(len(names), cp.MAX_KEYS + 1)
        self.assertEqual(names[-1], "...")


class Middleware(unittest.TestCase):
    def test_initialize_is_logged_with_the_negotiated_version(self):
        probe = cp.ClientProbe()
        ctx = types.SimpleNamespace(method="initialize", params=INIT, request_id=1)
        with captured_records("garmin_ext.client_probe") as records:
            result = run(probe, ctx, {"protocolVersion": "2025-06-18"})
        self.assertEqual(result, {"protocolVersion": "2025-06-18"})
        (record,) = records
        self.assertEqual(record.levelname, "INFO")
        self.assertIn("protocol=2025-06-18 requested=2025-11-25 via=initialize", record.getMessage())

    def test_envelope_clients_once_each_and_capped(self):
        probe = cp.ClientProbe(max_envelope_lines=2)

        def ctx(name, method="tools/call", request_id=1, version="2026-07-28"):
            params = types.SimpleNamespace(client_info={"name": name, "version": "1"})
            session = types.SimpleNamespace(client_params=params, client_capabilities={"elicitation": {"form": {}}})
            return types.SimpleNamespace(
                method=method, params={}, request_id=request_id, protocol_version=version, session=session
            )

        with captured_records("garmin_ext.client_probe") as records:
            for c in (
                ctx("a"),
                ctx("a"),
                ctx("a", request_id=None),
                ctx("b"),
                ctx("c"),
                ctx("d", version="2025-11-25"),
            ):
                run(probe, c, {})
        lines = [r.getMessage() for r in records]
        self.assertEqual(len(lines), 3)
        self.assertIn(
            "name=a version=1 protocol=2026-07-28 requested=2026-07-28 via=envelope capabilities=elicitation(form)",
            lines[0],
        )
        self.assertIn("name=b", lines[1])
        self.assertIn("no more until the server restarts", lines[2])

    def test_one_client_whose_capabilities_change_gets_a_line_per_set(self):
        # 1.4.2 (V1, rows 1-3): Claude declares elicitation per tools/call, and it can change between calls. The
        # owner's re-check (docs/claude-surface-check.md, (d)) greps these lines, so each set must show.
        probe = cp.ClientProbe()

        def ctx(capabilities):
            params = types.SimpleNamespace(client_info={"name": "claude-ai", "version": "1"})
            session = types.SimpleNamespace(client_params=params, client_capabilities=capabilities)
            return types.SimpleNamespace(
                method="tools/call", params={}, request_id=1, protocol_version="2026-07-28", session=session
            )

        with captured_records("garmin_ext.client_probe") as records:
            for caps in ({}, {"elicitation": {"form": {}}}, {}, {"elicitation": {"form": {}}}):
                run(probe, ctx(caps), {})
        lines = [r.getMessage() for r in records]
        self.assertEqual(len(lines), 2, lines)
        self.assertNotIn("elicitation", lines[0])
        self.assertIn("capabilities=elicitation(form)", lines[1])

    def test_a_bug_turns_the_probe_off_and_the_request_goes_on(self):
        probe = cp.ClientProbe()

        class Broken:
            method = "initialize"

            @property
            def params(self):
                raise RuntimeError("boom")

        with captured_records("garmin_ext.client_probe") as records:
            self.assertEqual(run(probe, Broken(), {"ok": 1}), {"ok": 1})
            self.assertEqual(run(probe, types.SimpleNamespace(method="initialize", params=INIT), {}), {})
        self.assertEqual(
            [(r.levelname, r.getMessage()) for r in records],
            [("WARNING", "client probe: off after an unexpected RuntimeError")],
        )

    def test_install(self):
        self.assertFalse(cp.install(object()))
        server = types.SimpleNamespace(_lowlevel_server=types.SimpleNamespace(middleware=["otel"]))
        self.assertTrue(cp.install(server))
        self.assertTrue(cp.install(server))
        chain = server._lowlevel_server.middleware
        self.assertEqual((len(chain), chain[0]), (2, "otel"))
        self.assertIsInstance(chain[1], cp.ClientProbe)

    def test_probed_server_class(self):
        class Low:
            def __init__(self):
                self.middleware = []

        class Base:
            def __init__(self, name=None, **kwargs):
                self.name, self._lowlevel_server = name, Low()

        Probed = type("Probed", cp.probed_bases(Base), {})
        server = Probed("x")
        self.assertEqual(server.name, "x")
        self.assertEqual([type(m) for m in server._lowlevel_server.middleware], [cp.ClientProbe])
        # Built again on its own class (launch.gate() run twice): no second ProbedServer base, one probe.
        Again = type("Again", cp.probed_bases(Probed), {})
        self.assertEqual(Again.__mro__.count(cp.ProbedServer), 1)
        self.assertEqual(len(Again()._lowlevel_server.middleware), 1)

    def test_launch_imports_it_at_the_top(self):
        # The image's build step imports launch, so a missing module fails the build, not a session.
        with open(os.path.join(EXT, "launch.py"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?m)^import client_probe\b")


class Served(RealServerCase):
    """The server launch.main() builds logs the official client in both eras."""

    def test_each_era_logs_its_client(self):
        server = self.serve()
        for mode in ERAS:
            with self.subTest(mode=mode), captured_records("garmin_ext.client_probe") as records:
                handshake(server, mode)
                lines = [r.getMessage() for r in records]
                self.assertEqual(len(lines), 1, lines)
                self.assertRegex(lines[0], r"^client: name=\S+ version=\S+ protocol=\d{4}-\d\d-\d\d ")
                self.assertIn("via=initialize" if mode == "legacy" else "via=envelope", lines[0])


if __name__ == "__main__":
    unittest.main()
