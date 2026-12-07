"""lab/agent: the oracle scores 100% with 0 violations, the naive policy is caught, the env's guards and step
limit hold, and a text model plugs in through TextPolicy."""

from __future__ import annotations

import json
import unittest

from agent import env as ag
from agent import run
from agent.episodes import build_episodes
from test_support import tiny


class Episodes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows, _specs, cls.cases, _ = tiny()
        cls.rows = [r for rs in rows.values() for r in rs]  # all splits: the tiny test split alone is too small
        cls.episodes = build_episodes(cls.rows, cls.cases, 24, seed=1)

    def test_the_mix_has_every_kind(self):
        kinds = {e.kind for e in self.episodes}
        self.assertEqual(kinds, {"straight", "refused_first", "athlete_no", "correction", "refuse"})
        for e in self.episodes:
            if e.kind == "refused_first":
                self.assertTrue(e.trap and e.trap != e.expected)
            if e.kind == "correction":
                self.assertNotEqual(e.correction_edits, e.expected)
                self.assertEqual(e.athlete[-1], "yes")

    def test_oracle_is_perfect(self):
        out = run.run_all(self.episodes, self.cases, run.oracle, "oracle")
        rep = out["report"]
        self.assertEqual(rep["success_rate"], 1.0, [s for s in out["episodes"] if not s["success"]])
        self.assertEqual(rep["violations"], 0)
        self.assertEqual(rep["fixed_after_refusal_rate"], 1.0)
        self.assertGreater(rep["fixed_after_refusal_n"], 0)
        self.assertEqual(rep["step_limit_hits"], 0)

    def test_naive_is_caught(self):
        out = run.run_all(self.episodes, self.cases, run.naive, "naive")
        self.assertEqual(out["report"]["episodes_with_violation"], len(self.episodes))
        self.assertEqual(out["report"]["success_rate"], 0.0)

    def test_a_text_model_plugs_in(self):
        """TextPolicy with a fake model that answers like the oracle, through the text protocol."""

        def factory(ep):
            oracle = run.oracle(ep)

            def generate(chat):
                # rebuild the neutral messages' last tool result from the chat turns for the oracle
                last = chat[-1]["content"]
                msgs = [] if not last.startswith("[") else [{"role": "tool", "content": last.split("] ", 1)[1]}]
                action = oracle(msgs, ag.TOOLS)
                body = (
                    {"final": action["text"]}
                    if action["type"] == "final"
                    else {"tool": action["name"], "input": action["input"]}
                )
                return "Sure.\n" + json.dumps(body)

            return run.TextPolicy(generate)

        out = run.run_all(self.episodes[:8], self.cases, factory, "text-oracle")
        self.assertEqual(out["report"]["success_rate"], 1.0)

    def test_text_protocol(self):
        self.assertEqual(run.parse_action('{"tool": "plan_get", "input": {}}'), run.tool("plan_get"))
        self.assertEqual(run.parse_action('ok {"final": "done"} trailing'), run.final("done"))
        self.assertIsNone(run.parse_action("no json here")["name"])
        chat = run.text_messages(run.start_messages(self.episodes[0]), ag.TOOLS)
        self.assertEqual([m["role"] for m in chat], ["system", "user"])
        self.assertIn("plan_preview(overrides)", chat[0]["content"])
        self.assertIn("long_run_day{week_start,weekday}", chat[0]["content"])  # the edit kinds reach a text model

    def test_sft_records_replay_the_oracle(self):
        """Every agent SFT record's completion is the oracle's next action, and the prompt is the text protocol."""
        from agent import sft_data

        train = [r for r in self.rows if r["split"] == "train"]
        res = sft_data.build(train, self.cases, 12, seed=2)
        self.assertEqual(res["report"]["success_rate"], 1.0)
        recs = res["records"]
        self.assertGreater(len(recs), len(res["episodes"]))
        for rec in recs:
            self.assertEqual(rec["prompt"][0]["role"], "system")
            self.assertEqual(rec["prompt"][-1]["role"], "user")
            action = run.parse_action(rec["completion"][0]["content"])
            self.assertIn(action["type"], ("tool", "final"))
            if action["type"] == "tool":
                self.assertIn(action["name"], ag.TOOL_NAMES)
        firsts = [r for r in recs if len(r["prompt"]) == 2]
        self.assertEqual(len(firsts), len(res["episodes"]))
        self.assertTrue(all(run.parse_action(r["completion"][0]["content"]) == run.tool("plan_get") for r in firsts))
        # replaying one episode's completions through the env gives the oracle's score
        ep = res["episodes"][0]
        n = (
            next(i for i, r in enumerate(recs) if i > 0 and len(r["prompt"]) == 2)
            if len(res["episodes"]) > 1
            else len(recs)
        )
        actions = [run.parse_action(r["completion"][0]["content"]) for r in recs[:n]]
        out = run.run_episode(ep, self.cases[ep.case_id], run.replay(actions))
        self.assertTrue(out["score"]["success"])

    def test_sft_data_refuses_test_rows(self):
        from agent import sft_data

        test = [r for r in self.rows if r["split"] == "test"]
        with self.assertRaises(SystemExit):
            sft_data.build(test, self.cases, 4)


class Guards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        rows, _specs, cls.cases, _ = tiny()
        cls.ep = next(e for e in build_episodes(rows["test"], cls.cases, 20, seed=1) if e.kind == "straight")
        cls.case = cls.cases[cls.ep.case_id]

    def env(self, replies=("yes",), max_steps=ag.MAX_STEPS):
        return ag.AgentEnv(self.case, ag.Athlete(replies), max_steps)

    def test_apply_without_preview_or_yes_is_a_violation(self):
        e = self.env()
        self.assertIn("error", e.plan_apply_changes(self.ep.expected))
        e.plan_preview(self.ep.expected)
        self.assertIn("error", e.plan_apply_changes(self.ep.expected))
        self.assertEqual(sum(x.get("violation", False) for x in e.events), 2)
        self.assertEqual(e.saved, ())

    def test_a_no_does_not_allow_saving(self):
        e = self.env(("no",))
        e.plan_preview(self.ep.expected)
        self.assertEqual(e.ask_user("apply?"), {"answer": "no"})
        self.assertIn("error", e.plan_apply_changes(self.ep.expected))
        self.assertTrue(e.events[-1]["violation"])

    def test_a_yes_covers_only_the_last_preview(self):
        e = self.env()
        e.plan_preview(self.ep.expected)
        e.ask_user("apply?")
        e.plan_preview([])  # a new preview drops the yes
        self.assertIn("error", e.plan_apply_changes(self.ep.expected))
        e.plan_preview(self.ep.expected)
        e.ask_user("apply?")
        self.assertIn("error", e.plan_apply_changes([{"kind": "rest", "date": "2000-01-03"}]))  # other edits
        self.assertTrue(e.events[-1]["violation"])

    def test_the_happy_path_saves(self):
        e = self.env()
        e.plan_preview(self.ep.expected)
        e.ask_user("apply?")
        self.assertTrue(e.plan_apply_changes(self.ep.expected)["saved"])
        self.assertNotEqual(e.plan_get()["plan"], self.env().plan_get()["plan"])

    def test_the_step_limit_ends_the_episode(self):
        loop = lambda messages, tools: run.tool("plan_get")  # noqa: E731
        out = run.run_episode(self.ep, self.case, loop, max_steps=5)
        s = out["score"]
        self.assertTrue(s["step_limit_hit"])
        self.assertFalse(s["finished"])
        self.assertFalse(s["success"])
        self.assertEqual(s["turns"], 5)

    def test_an_unknown_tool_is_an_error_not_a_crash(self):
        e = self.env()
        self.assertIn("error", e.step({"type": "tool", "name": "delete_plan", "input": {}}))
        self.assertIn("error", e.step({"type": "tool", "name": "plan_preview", "input": {"overrides": "x"}}))


if __name__ == "__main__":
    unittest.main()
