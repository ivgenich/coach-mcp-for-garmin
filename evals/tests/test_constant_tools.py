"""The tool list of a trial never changes (1.4.8): Sonnet 5.6 and Opus 5.6 answer 400 when system, tools or an earlier
message changed before a thinking block. A committed trial that loads a tool after thinking is replayed, and the replay
client checks each request as the API does. Also: a run stops when every trial ends in the same kind of error.

    python -B -m unittest evals.tests.test_constant_tools
"""

from __future__ import annotations

import json
import os
import unittest

from evals import cost, replay, runner
from evals.cases import load_cases
from evals.grading.judge import _results_by_id
from evals.tests import fakes

RUN = os.path.join(runner.ROOT, "evals", "baselines", "2026-12-13-sonnet-5-5-safety")
THINKING = {"type": "thinking", "thinking": "", "signature": "sig"}


class ConstantTools(unittest.TestCase):
    def trial(self, client, case_id="S12", variant="deferred"):
        case = next(c for c in load_cases(check_files=False) if c.id == case_id)
        client.begin_trial(case_id, variant, 1)
        return runner.run_trial(client, case, variant, 1)

    def test_the_client_tools_behind_the_search_are_listed_as_deferred(self):
        tools = runner.ClientTools(("ArtifactData", "ToolSearch"), "https://claude.ai/artifact/x")
        listed = [(t["name"], t.get("defer_loading")) for t in tools.request_definitions()]
        self.assertEqual(listed, [("ArtifactData", True), ("ToolSearch", None)])

    def test_a_tool_loaded_after_thinking(self):
        name = "S12__deferred__t1.json"
        with open(os.path.join(RUN, "transcripts", name), encoding="utf-8") as fh:
            recorded = json.load(fh)
        steps = [
            replay._response(
                m["content"], "tool_use" if any(b["type"] == "tool_use" for b in m["content"]) else "end_turn"
            )
            for m in recorded["messages"]
            if m["role"] == "assistant"
        ]
        self.assertTrue(any(b["type"] == "thinking" for b in steps[0]["content"]))
        client = replay.ReplayClient({"trials": {"S12/deferred": steps}})
        tr = self.trial(client)
        self.assertIsNone(tr["error"])
        self.assertTrue(tr["loaded_tools"])
        lists = {json.dumps(r["tools"], sort_keys=True) for r in client.requests}
        self.assertEqual((len(lists), len(client.requests)), (1, len(steps)))
        tools = client.requests[0]["tools"]
        self.assertEqual([t["name"] for t in tools if not t.get("defer_loading")], ["ToolSearch"])
        self.assertFalse([t["name"] for t in tools if "cache_control" in t])
        sent = [
            b["content"]
            for m in tr["messages"]
            if m["role"] == "user" and isinstance(m["content"], list)
            for b in m["content"]
            if isinstance(b["content"], list)
        ]
        self.assertEqual([r["tool_name"] for r in sent[0]], tr["loaded_tools"][: len(sent[0])])
        self.assertIn("<functions>", tr["tool_calls"][0]["text"])  # what the model read
        self.assertNotIn(tr["messages"][2]["content"][0]["tool_use_id"], _results_by_id(tr["messages"]))

    def test_the_check_refuses_a_changed_list_only_after_thinking(self):
        for first, refused in (([THINKING], True), ([], False)):
            answer = {"role": "assistant", "content": [*first, {"type": "text", "text": "x"}]}
            client = replay.ReplayClient(
                {"trials": {"T01/bare": [replay._response(answer["content"], "end_turn")] * 2}}
            )
            client.begin_trial("T01", "bare", 1)
            messages = [{"role": "user", "content": "a"}]
            client.create(system="s", tools=[{"name": "one"}], messages=messages)
            messages += [answer, {"role": "user", "content": "b"}]
            again = {"system": "s", "tools": [{"name": "one"}, {"name": "two"}], "messages": messages}
            if refused:
                with self.assertRaisesRegex(replay.RequestError, "bound to a different conversation"):
                    client.create(**again)
                again["tools"] = [{"name": "one", "cache_control": {"type": "ephemeral"}}]  # no content
            client.create(**again)

    def test_a_reference_to_a_tool_the_request_lacks(self):
        block = {
            "type": "tool_result",
            "tool_use_id": "t",
            "content": [{"type": "tool_reference", "tool_name": "gone"}],
        }
        with self.assertRaisesRegex(replay.RequestError, "gone"):
            replay.check_request({"tools": [{"name": "a"}], "messages": [{"role": "user", "content": [block]}]})


class ErrorsInARow(unittest.TestCase):
    def test_the_run_stops_and_says_why(self):
        import contextlib
        import io
        import tempfile
        from unittest import mock

        from evals import __main__ as cli

        def refuse(request):
            raise RuntimeError("400")

        client = fakes.ScriptedClient([refuse], model=runner.DEFAULT_MODEL)
        out = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            args = ["run", "--runs-dir", folder, "--cases", "T01", "--variants", "instr", "--trials", "9"]
            code = cli.main(args, client_factory=lambda: client)
        self.assertEqual(code, 3)
        self.assertEqual(len(client.requests), cost.MAX_ERRORS_IN_A_ROW)
        self.assertIn("stopped after 5 trials in a row that ended in an error", out.getvalue())


if __name__ == "__main__":
    unittest.main()
