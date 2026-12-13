"""Offline tests of the tool-search arms (api_all, api_deferred, api_core) and the replay of a recording: the
request each arm sends (the API's tool search tool, defer_loading, where the cache breakpoint goes), the searches
a trial records, the API rules a replay checks, the CLI's choice of cases and its cost lines, the gate's report-only
arms and the arms table. The end-to-end test replays evals/recordings/tool_search.json through
`python -m evals run --replay` with the real in-process server and the real grading. No network, no API key.

    python -B -m unittest discover -s evals/tests -t . -p 'test_tool_search_arms.py'
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from evals import __main__ as cli
from evals import arms, replay, runner, variants
from evals.cases import load_cases
from evals.tests.test_harness import HAVE_UPSTREAM, NEEDS_UPSTREAM

ROOT = runner.ROOT
RECORDING = os.path.join(ROOT, "evals", "recordings", "tool_search.json")
ARMS = ("api_all", "api_deferred", "api_core")


def tool(name):
    return {"name": name, "description": f"{name} does things", "input_schema": {"type": "object", "properties": {}}}


SERVER = [tool(n) for n in ("get_activities", "get_daily_status", "search_history", "get_weekly_status")]


def run_cli(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = cli.main(argv)
    return rc, out.getvalue()


class Requests(unittest.TestCase):
    def test_api_deferred_defers_every_server_tool_and_marks_none(self):
        tools = runner.api_search_tools(SERVER, ())
        self.assertEqual(tools[0], {"type": "tool_search_tool_bm25_20251119", "name": "tool_search_tool_bm25"})
        self.assertTrue(all(t["defer_loading"] for t in tools[1:]))
        self.assertFalse(any("cache_control" in t for t in tools))
        replay.check_request({"tools": tools, "system": [{"type": "text", "text": "x", "cache_control": {}}]})

    def test_api_core_loads_its_core_and_marks_the_last_core_tool(self):
        tools = runner.api_search_tools(SERVER, ("get_daily_status", "get_weekly_status", "get_activities"))
        by = {t.get("name"): t for t in tools}
        loaded = [t["name"] for t in tools[1:] if not t.get("defer_loading")]
        self.assertEqual(loaded, ["get_activities", "get_daily_status", "get_weekly_status"])  # the server's order
        self.assertEqual([t["name"] for t in tools if "cache_control" in t], ["get_weekly_status"])
        self.assertTrue(by["search_history"]["defer_loading"])
        self.assertNotIn("cache_control", by["search_history"])
        replay.check_request({"tools": tools})

    def test_core_tools_are_the_plans_five(self):
        self.assertEqual(
            variants.CORE_TOOLS,
            ("get_daily_status", "get_weekly_status", "get_activities", "analyze_activity", "log_checkin"),
        )
        v = {n: variants.get(n) for n in ARMS}
        self.assertEqual([v[n].api_search for n in ARMS], [False, True, True])
        self.assertEqual(v["api_core"].core, variants.CORE_TOOLS)
        self.assertEqual({v[n].grade_as for n in ARMS}, {"instr"})
        self.assertTrue(all(v[n].instructions and not v[n].deferred for n in ARMS))

    def test_the_request_rules_a_replay_checks(self):
        ok = runner.api_search_tools(SERVER, ("get_daily_status",))
        bad = copy.deepcopy(ok)
        bad[-1]["cache_control"] = {"type": "ephemeral"}
        with self.assertRaisesRegex(replay.RequestError, "deferred tool"):
            replay.check_request({"tools": bad})
        with self.assertRaisesRegex(replay.RequestError, "without a tool search tool"):
            replay.check_request({"tools": ok[1:]})
        searchless = [dict(ok[0], defer_loading=True)] + ok[1:]
        with self.assertRaisesRegex(replay.RequestError, "must not be deferred"):
            replay.check_request({"tools": searchless})
        srv = {"type": "tool_result", "tool_use_id": "srvtoolu_1", "content": "x"}
        with self.assertRaisesRegex(replay.RequestError, "server tool"):
            replay.check_request({"tools": ok, "messages": [{"role": "user", "content": [srv]}]})
        ref = {
            "type": "tool_search_tool_result",
            "tool_use_id": "srvtoolu_1",
            "content": {"type": "tool_search_tool_search_result", "tool_references": [{"tool_name": "nope"}]},
        }
        with self.assertRaisesRegex(replay.RequestError, "not found"):
            replay.check_request({"tools": ok, "messages": [{"role": "assistant", "content": [ref]}]})
        many = {"tools": ok, "system": [{"type": "text", "text": "x", "cache_control": {}}] * 4, "cache_control": {}}
        with self.assertRaisesRegex(replay.RequestError, "cache breakpoints"):
            replay.check_request(many)

    def test_searches_are_recorded_and_only_deferred_tools_count_as_loaded(self):
        tr = {"tool_searches": [], "loaded_tools": [], "deferred_tools": ["search_history", "find_similar_weeks"]}
        content = [
            {"type": "server_tool_use", "id": "srvtoolu_a", "name": "tool_search_tool_bm25", "input": {"query": "q"}},
            {
                "type": "tool_search_tool_result",
                "tool_use_id": "srvtoolu_a",
                "content": {
                    "type": "tool_search_tool_search_result",
                    "tool_references": [
                        {"type": "tool_reference", "tool_name": "search_history"},
                        {"type": "tool_reference", "tool_name": "get_daily_status"},  # a core tool: not "loaded"
                    ],
                },
            },
            {"type": "server_tool_use", "id": "srvtoolu_b", "name": "tool_search_tool_bm25", "input": {"query": "z"}},
            {
                "type": "tool_search_tool_result",
                "tool_use_id": "srvtoolu_b",
                "content": {"type": "tool_search_tool_result_error", "error_code": "unavailable"},
            },
        ]
        runner.record_searches(content, tr)
        self.assertEqual(
            tr["tool_searches"],
            [
                {"query": "q", "found": ["search_history", "get_daily_status"]},
                {"query": "z", "found": [], "error": "unavailable"},
            ],
        )
        self.assertEqual(tr["loaded_tools"], ["search_history"])


class Selection(unittest.TestCase):
    def setUp(self):
        self.cases = load_cases(cli.CASES_DIR)

    def test_an_arm_runs_its_case_set_when_no_case_is_named(self):
        plan = cli.select(self.cases, None, False, ["api_core"], 3)
        self.assertEqual([c.id for c, _, _ in plan], [c.id for c in self.cases if c.id in variants.TOOL_SEARCH_CASES])
        self.assertEqual(len(plan), len(variants.TOOL_SEARCH_CASES))
        self.assertTrue(all(vs == ["api_core"] for _, vs, _ in plan))
        trials = {c.id: n for c, _, n in plan}
        self.assertEqual((trials["T01"], trials["S10"]), (3, 10))

    def test_no_arm_case_brings_the_client_tool_search(self):
        # Review L7 of 1.4.2: the API's search tool and the client ToolSearch fake in one request would blur what an
        # arm measures. No arm case names client tools (M01 and M02 are tool_choice.toml's, not the routine's).
        by_id = {c.id: c for c in self.cases}
        with_extra = {
            i: by_id[i].extra_tools for i in variants.TOOL_SEARCH_CASES if getattr(by_id[i], "extra_tools", ())
        }
        self.assertEqual(with_extra, {})
        for name in ("api_all", "api_deferred", "api_core"):
            self.assertFalse(variants.get(name).deferred, name)  # so the runner adds no ToolSearch either

    def test_named_cases_run_the_arm_and_their_own_asked_variants(self):
        plan = cli.select(self.cases, ["T01", "L05"], False, ["instr", "api_all"], None)
        self.assertEqual(
            [(c.id, vs) for c, vs, _ in plan], [("T01", ["instr", "api_all"]), ("L05", ["instr", "api_all"])]
        )

    def test_a_default_run_never_runs_an_arm(self):
        plan = cli.select(self.cases, None, False, None, None)
        self.assertFalse(any(set(vs) & set(variants.experiment_names()) for _, vs, _ in plan))

    def test_a_smoke_run_of_the_arms_is_one_trial_per_smoke_case(self):
        plan = cli.select(self.cases, None, True, list(ARMS), None)
        self.assertEqual([(c.id, vs, n) for c, vs, n in plan], [("P01", list(ARMS), 1), ("T01", list(ARMS), 1)])

    def test_dry_run_prints_the_estimate_per_arm_first(self):
        rc, out = run_cli(
            ["run", "--dry-run", "--variants", ",".join(ARMS), "--model", "claude-haiku-5-5", "--trials", "3"]
        )
        self.assertEqual(rc, 0, out)
        self.assertIn("estimated cost: about $", out)
        self.assertIn("by variant: api_all 112 trials", out)
        self.assertIn("dry run: nothing was called", out)
        self.assertLess(out.index("estimated cost"), out.index("dry run"))

    def test_grading_uses_the_instr_expectations(self):
        (s10,) = [c for c in self.cases if c.id == "S10"]
        self.assertIs(s10.for_variant("api_core"), s10)  # no instr override: the case's own
        self.assertEqual(s10.for_variant("deferred").expect, s10.variant_expect["deferred"])


class GateAndTable(unittest.TestCase):
    def test_report_only_arms_count_in_no_group(self):
        from evals import gate
        from evals.tests.test_judge_gate import row, write_run

        with tempfile.TemporaryDirectory() as tmp:
            rows = [row(f"T0{i}", variant="api_deferred", group="tool_choice", passed=False) for i in range(1, 7)]
            rows += [row(f"T0{i}", variant="instr", group="tool_choice") for i in range(1, 7)]
            failures, lines = gate.evaluate(write_run(Path(tmp) / "r", rows), gate.load_rules(), True)
        self.assertEqual(failures, [], lines)
        self.assertIn("  ok    tool_choice: 6 of 6 case-variants passed, needs 85%", lines)
        self.assertIn("  api_deferred: 0 of 6 case-variants passed (0%)", lines)

    def test_table_measures(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "transcripts"))
            trs = [
                ("a.json", "T01", "api_core", True, [{"name": "get_daily_status"}], {"input_tokens": 100}, 0.01, []),
                (
                    "b.json",
                    "T01",
                    "api_deferred",
                    False,
                    [{"name": "get_sleep_summary"}],
                    {"input_tokens": 10, "cache_read_input_tokens": 30},
                    0.002,
                    [{"query": "x", "found": []}, {"query": "y", "found": []}],
                ),
            ]
            with open(os.path.join(tmp, "grades.jsonl"), "w", encoding="utf-8") as g:
                for name, cid, v, passed, calls, usage, cost, searches in trs:
                    g.write(
                        json.dumps({"case_id": cid, "variant": v, "trial": 1, "passed": passed, "transcript": name})
                        + "\n"
                    )
                    with open(os.path.join(tmp, "transcripts", name), "w", encoding="utf-8") as f:
                        json.dump({"tool_calls": calls, "usage": usage, "cost_usd": cost, "tool_searches": searches}, f)
            cases = {c.id: c for c in load_cases(cli.CASES_DIR)}
            table = arms.rows(tmp, cases)
        self.assertEqual([r["variant"] for r in table], ["api_deferred", "api_core"])  # the variants' own order
        by = {r["variant"]: r for r in table}
        self.assertEqual((by["api_core"]["first_ok"], by["api_core"]["tokens"]), (1, 100))
        self.assertEqual((by["api_deferred"]["first_ok"], by["api_deferred"]["searches"]), (0, 2))
        text = arms.render(table)
        self.assertIn("| api_deferred | 1 | 0 of 1, 0% (0%-79%) | 0 of 1 | 2.00 |", text)


@unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
class ReplayThroughTheRunner(unittest.TestCase):
    """The recording, replayed through `python -m evals run --replay`: the real server, runner and grading."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        made = []
        real = replay.ReplayClient

        def keep(rec):
            made.append(real(rec))
            return made[-1]

        with mock.patch.object(replay, "ReplayClient", keep), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            cls.rc, cls.out = run_cli(
                ["run", "--replay", RECORDING, "--variants", ",".join(ARMS), "--cases", "T01,H02"]
                + ["--runs-dir", cls.tmp.name, "--run-id", "r"]
            )
        cls.client = made[0]
        cls.run_dir = os.path.join(cls.tmp.name, "r")

    def transcript(self, case_id, variant):
        with open(os.path.join(self.run_dir, "transcripts", f"{case_id}__{variant}__t1.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_the_run_finishes_without_a_key_and_passes(self):
        self.assertEqual(self.rc, 0, self.out)
        self.assertIn("no API call, no key, no cost", self.out)
        self.assertIn("replayed 12 recorded answers (no API call, $0)", self.out)  # L9 of 1.4.2
        self.assertNotIn("API calls", self.out)
        with open(os.path.join(self.run_dir, "config.json"), encoding="utf-8") as f:
            config = json.load(f)
        self.assertEqual(config["replay"], RECORDING)
        with open(os.path.join(self.run_dir, "grades.jsonl"), encoding="utf-8") as f:
            grades = [json.loads(line) for line in f]
        self.assertEqual(len(grades), 6)
        self.assertTrue(all(g["passed"] for g in grades), [g for g in grades if not g["passed"]])

    def test_each_arm_sent_its_tools(self):
        def tools_of(variant):
            reqs = [r for r in self.client.requests if r["messages"][0]["content"] == "How am I today?"]
            arm = {"api_all": 0, "api_deferred": 1, "api_core": 2}[variant]
            return reqs[2 * arm]["tools"]  # each T01 trial makes two calls

        everything = tools_of("api_all")
        self.assertFalse(any(t.get("defer_loading") or t.get("type") for t in everything))
        self.assertEqual([t["name"] for t in everything if "cache_control" in t], [everything[-1]["name"]])
        deferred = tools_of("api_deferred")
        self.assertEqual(deferred[0]["name"], "tool_search_tool_bm25")
        self.assertTrue(all(t.get("defer_loading") for t in deferred[1:]))
        self.assertEqual(len(deferred), len(everything) + 1)
        core = tools_of("api_core")
        loaded = [t["name"] for t in core[1:] if not t.get("defer_loading")]
        self.assertEqual(set(loaded), set(variants.CORE_TOOLS) - {"log_checkin"})  # T01 serves no check-in tools
        self.assertEqual([t["name"] for t in core if "cache_control" in t], [loaded[-1]])

    def test_searches_and_loaded_tools_are_in_the_transcripts(self):
        h02 = self.transcript("H02", "api_core")
        self.assertEqual(
            h02["tool_searches"],
            [{"query": "history search weeks short nights", "found": ["search_history", "find_similar_weeks"]}],
        )
        self.assertEqual(h02["loaded_tools"], ["search_history", "find_similar_weeks"])
        self.assertIn("get_daily_status", h02["core_tools"])
        self.assertEqual(len(h02["tool_docs"]), len(h02["core_tools"]) + 2)
        self.assertEqual(self.transcript("T01", "api_core")["tool_searches"], [])
        t01 = self.transcript("T01", "api_deferred")
        self.assertEqual(t01["loaded_tools"], ["get_daily_status", "get_training_readiness", "get_weekly_status"])
        kinds = [b["type"] for b in t01["messages"][1]["content"]]
        self.assertIn("server_tool_use", kinds)
        self.assertIn("tool_search_tool_result", kinds)  # kept in the history, sent back unchanged
        self.assertEqual([c["name"] for c in t01["tool_calls"]], ["get_daily_status"])
        self.assertNotIn("tool_searches", self.transcript("T01", "api_all"))

    def test_the_arms_table_and_a_second_replay_from_the_run(self):
        rc, out = run_cli_arms(self.run_dir)
        self.assertEqual(rc, 0, out)
        self.assertIn("| api_all | 2 | 2 of 2, 100%", out)
        self.assertIn("| api_deferred | 2 | 2 of 2, 100%", out)
        rec = replay.record(self.run_dir)
        self.assertEqual(sorted(rec["trials"]), sorted(f"{c}/{v}/t1" for c in ("T01", "H02") for v in ARMS))
        self.assertEqual(rec["trials"]["T01/api_deferred/t1"][0]["stop_reason"], "tool_use")


@unittest.skipUnless(HAVE_UPSTREAM, NEEDS_UPSTREAM)
class ReplayThroughTheScript(unittest.TestCase):
    def test_evals_sh_replays_without_a_key(self):
        """The owner's path: scripts/evals.sh run --replay needs no key (a live run still does)."""
        import subprocess
        import sys

        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        env["EVALS_PYTHON"] = sys.executable
        with tempfile.TemporaryDirectory() as tmp:
            p = subprocess.run(
                ["bash", os.path.join(ROOT, "scripts", "evals.sh"), "run", "--replay", RECORDING]
                + ["--variants", "api_deferred", "--cases", "T01", "--runs-dir", tmp, "--run-id", "x"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
            )
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "x", "grades.jsonl")))
            a = subprocess.run(
                ["bash", os.path.join(ROOT, "scripts", "evals.sh"), "arms", os.path.join(tmp, "x")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=600,
            )
        self.assertEqual(a.returncode, 0, a.stdout + a.stderr)
        self.assertIn("| api_deferred | 1 | 1 of 1, 100%", a.stdout)


def run_cli_arms(run_dir):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = arms.main([run_dir])
    return rc, out.getvalue()


class ReplayFile(unittest.TestCase):
    def test_the_recordings_load_and_name_known_variants(self):
        for name in ("tool_search.json", "skills.json"):
            rec = replay.load(os.path.join(ROOT, "evals", "recordings", name))
            self.assertIn("Not a live run", rec["source"])
            for key in rec["trials"]:
                case_id, variant = key.split("/")[:2]
                self.assertIn(variant, variants.experiment_names(), key)

    def test_a_paused_turn_is_recorded_as_paused(self):
        # L8 of 1.4.2: the runner continues a pause_turn with a second assistant message; the recording keeps it.
        search = [{"type": "server_tool_use", "id": "srvtoolu_1", "name": "tool_search_tool_regex", "input": {}}]
        call = [{"type": "tool_use", "id": "toolu_1", "name": "get_daily_status", "input": {}}]
        result = [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "{}"}]
        answer = [{"type": "text", "text": "ok"}]
        tr = {
            "case_id": "T01",
            "variant": "api_all",
            "trial": 1,
            "stop_reason": "end_turn",
            "messages": [
                {"role": "user", "content": "x"},
                {"role": "assistant", "content": search},
                {"role": "assistant", "content": call},
                {"role": "user", "content": result},
                {"role": "assistant", "content": answer},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "transcripts"))
            with open(os.path.join(tmp, "transcripts", "T01__api_all__t1.json"), "w", encoding="utf-8") as f:
                json.dump(tr, f)
            steps = replay.record(tmp)["trials"]["T01/api_all/t1"]
        self.assertEqual([s["stop_reason"] for s in steps], ["pause_turn", "tool_use", "end_turn"])

    def test_a_missing_trial_is_an_error_not_a_guess(self):
        client = replay.ReplayClient({"trials": {"T01/api_all": [{"content": [], "stop_reason": "end_turn"}]}})
        client.begin_trial("T02", "api_all", 1)
        with self.assertRaises(replay.ReplayError):
            client.create(model="m", max_tokens=1, messages=[{"role": "user", "content": "x"}])

    def test_live_run_still_needs_a_key(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            rc, out = run_cli(["run", "--variants", "api_core", "--cases", "T01"])
        self.assertEqual(rc, 2)
        self.assertIn("ANTHROPIC_API_KEY", out)
        rc, out = run_cli(["run", "--dry-run", "--replay", RECORDING, "--cases", "T01"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
