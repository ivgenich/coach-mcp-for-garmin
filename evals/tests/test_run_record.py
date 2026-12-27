"""Offline tests of what a run records and how many trials it runs: the manifest (evals.manifest), the per-case
intervals in summary.md and compare, the per-case trials floor and the cost estimate printed before a run.

    python -B -m unittest discover -s evals/tests -t . -p 'test_run_record.py'
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import evals.__main__ as cli
from evals import cost, manifest, runner
from evals.grading import report
from evals.grading.aggregate import fisher_exact, wilson
from evals.tests.test_runner import KEY, MODEL, Case, Expect, FakeClient, StubGrading, answer, stub_harness

REPO = Path(runner.ROOT)
judge = importlib.import_module("evals.grading.judge")  # the module: evals.grading exports judge(), the function
OLD_RUN = REPO / "evals" / "baselines" / "2026-11-24-sonnet-5-5-error-texts"  # 6 trials, written before 1.2.5


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


# --- the manifest -----------------------------------------------------------------------------------------


class Manifest(unittest.TestCase):
    def test_git_state_clean_dirty_and_outside_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            _git(tmp, "init", "-q")
            Path(tmp, "a.txt").write_text("a\n")
            _git(tmp, "add", "a.txt")
            _git(tmp, "commit", "-q", "-m", "one")
            state = manifest.git_state(tmp, env={})
            self.assertEqual(len(state["commit"]), 40)
            self.assertEqual(len(state["tree"]), 40)
            self.assertIs(state["dirty"], False)
            Path(tmp, "a.txt").write_text("b\n")
            self.assertIs(manifest.git_state(tmp, env={})["dirty"], True)
            Path(tmp, "a.txt").write_text("a\n")
            Path(tmp, "new.txt").write_text("new\n")  # a new file git does not ignore is a change too
            self.assertIs(manifest.git_state(tmp, env={})["dirty"], True)
        with tempfile.TemporaryDirectory() as tmp:  # not a git checkout: CI's GITHUB_SHA, if any
            self.assertEqual(
                manifest.git_state(tmp, env={"GITHUB_SHA": "f" * 40}), {"commit": "f" * 40, "tree": None, "dirty": None}
            )
            self.assertEqual(manifest.git_state(tmp, env={})["commit"], "")

    def test_server_state_reads_the_rules_versions_without_importing_ext(self):
        state = manifest.server_state(REPO)
        self.assertRegex(state["version"], r"^\d+\.\d+\.\d+")
        self.assertEqual(set(state["rules"]), {name for name, _, _ in manifest.RULES})
        for name, value in state["rules"].items():
            self.assertIsNotNone(value, f"{name}: the constant moved; update evals/manifest.RULES")

    def test_judge_state_hashes_the_prompt_and_its_files(self):
        state = manifest.judge_state("claude-haiku-5-5")
        self.assertEqual(state["model"], "claude-haiku-5-5")
        self.assertEqual(state["version"], judge.JUDGE_PROMPT_VERSION)  # the name evals/grading/judge.py uses
        self.assertEqual(state["prompt"], judge.prompt_fingerprint())  # as grades.jsonl and calibration.json store it
        self.assertRegex(state["system"], r"^[0-9a-f]{16}$")
        self.assertRegex(state["code"], r"^[0-9a-f]{16}$")
        self.assertIn("rubrics.toml", state["files"])
        self.assertNotIn("calibration.json", state["files"])  # a record, not part of the request
        self.assertIsInstance(state["calibrated"], list)

    def test_build_records_commit_models_cases_and_harness(self):
        man = manifest.build(
            model="claude-sonnet-5-5",
            judge_model="claude-haiku-5-5",
            cases_dir=REPO / "evals" / "cases",
            harness_version=runner.HARNESS_VERSION,
            root=REPO,
        )
        self.assertEqual(man["harness"], runner.HARNESS_VERSION)
        self.assertEqual(man["models"], {"under_test": "claude-sonnet-5-5", "judge": "claude-haiku-5-5"})
        self.assertIn("safety.toml", man["cases"])
        self.assertRegex(man["fixtures"], r"^[0-9a-f]{16}$")
        self.assertIn(man["git"]["dirty"], (True, False, None))
        json.dumps(man)  # config.json must be able to hold it

    def test_fingerprint_names_what_the_variant_sent(self):
        docs = runner.tool_docs([{"name": "a", "description": "A.", "input_schema": {}}])
        bare = manifest.fingerprint("CLOCK 1\n\nbody", ["a"], docs, user_turns=["hi"])
        later = manifest.fingerprint("CLOCK 2\n\nbody", ["a"], docs, user_turns=["hi"])
        self.assertEqual(bare, later)  # the clock line is left out: it changes with every case
        self.assertIsNone(bare["instructions"])
        self.assertIsNone(bare["project_text"])
        coach = manifest.fingerprint("CLOCK 1\n\nbody", ["a"], docs, instructions="I", project_text="P")
        self.assertEqual(coach["project_text"], manifest.text_hash("P"))
        self.assertNotEqual(coach["project_text"], manifest.fingerprint("x", [], [], project_text="P2")["project_text"])

    def test_old_transcripts_give_what_they_can(self):
        tr = json.loads(next((OLD_RUN / "transcripts").glob("*.json")).read_text(encoding="utf-8"))
        self.assertNotIn("fingerprint", tr)
        self.assertEqual(set(manifest.transcript_fingerprint(tr)), {"system"})  # no tool_docs in it
        docs = ["A.\n{}"]
        fp = manifest.transcript_fingerprint(dict(tr, tools=["a", "ToolSearch"], tool_docs=docs))
        self.assertEqual(fp["tools"], manifest.tools_hash(["a"], docs))

    def test_finish_counts_prompts_tools_and_served_models(self):
        tr = {
            "tools": ["a", "b", "ToolSearch"],
            "tool_docs": ["A.\n{}", "B.\n{}"],
            "served_models": ["claude-sonnet-5-5"],
            "fingerprint": {"system": "s1", "instructions": None, "project_text": "p1", "tools": "t1", "user": "u1"},
        }
        changed = dict(tr, tool_docs=["A.\n{}", "B changed.\n{}"])
        out = manifest.finish({"models": {"under_test": "m"}}, [tr, changed])
        self.assertEqual(out["prompts"]["project_text"], {"p1": 2})
        self.assertNotIn("instructions", out["prompts"])
        self.assertEqual(out["models"], {"under_test": "m", "served": ["claude-sonnet-5-5"]})
        self.assertEqual(set(out["tool_docs"]), {"a", "b"})  # client tools have no server doc
        self.assertIsInstance(out["tool_docs"]["a"], str)
        self.assertEqual(len(out["tool_docs"]["b"]), 2)  # sent with two texts in one run


# --- intervals and compare --------------------------------------------------------------------------------


class Intervals(unittest.TestCase):
    def test_fisher_exact_known_values(self):
        self.assertAlmostEqual(fisher_exact(3, 0, 0, 3), 0.1, places=6)  # 1/20 each tail
        self.assertAlmostEqual(fisher_exact(10, 0, 0, 10), 2 / 184756, places=9)
        self.assertEqual(fisher_exact(2, 1, 2, 1), 1.0)
        self.assertEqual(fisher_exact(0, 0, 3, 0), 1.0)  # an empty run
        self.assertEqual(fisher_exact(3, 0, 3, 0), 1.0)  # every trial passed in both

    def test_wilson_of_ten_out_of_ten(self):
        low, high = wilson(10, 10)
        self.assertEqual(high, 1.0)
        self.assertAlmostEqual(low, 0.722, places=3)

    def copy_run(self, tmp, name, tool_docs=False):
        dst = Path(tmp, name)
        shutil.copytree(OLD_RUN, dst)
        for path in sorted((dst / "transcripts").glob("*.json")) if tool_docs else []:
            tr = json.loads(path.read_text(encoding="utf-8"))
            tr["tool_docs"] = [f"{tool} doc\n{{}}" for tool in tr["tools"][:3]]  # as a 1.2.4 transcript has them
            path.write_text(json.dumps(tr), encoding="utf-8")
        return dst

    def test_old_run_keeps_its_summary_and_a_new_one_gets_the_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_id = json.loads((OLD_RUN / "config.json").read_text(encoding="utf-8"))["run_id"]
            run = self.copy_run(tmp, run_id)  # grade --check summarises a copy under the run's own id
            report.summarize(run)
            for name in ("summary.md", "summary.json"):
                self.assertEqual((run / name).read_bytes(), (OLD_RUN / name).read_bytes(), name)
            config = json.loads((run / "config.json").read_text(encoding="utf-8"))
            config["manifest"] = {
                "harness": 2,
                "git": {"commit": "a" * 40, "dirty": False},
                "server": {"version": "1.2.5", "rules": {"daily": 3, "plan": [7, 0]}},
            }
            (run / "config.json").write_text(json.dumps(config), encoding="utf-8")
            md = report.render_md(report.build_summary(run))
            self.assertIn("Server 1.2.5 (rules: daily 3, plan 7.0); harness 2; a clean checkout.", md)
            self.assertIn("## Per case", md)
            self.assertIn("| E02 | bare | pass | 3/3 | 100% (44-100%) |", md)

    def test_compare_names_setup_differences_and_changed_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, new = self.copy_run(tmp, "base", True), self.copy_run(tmp, "new", True)
            for path in sorted((new / "transcripts").glob("E06__*.json")):
                tr = json.loads(path.read_text(encoding="utf-8"))
                tr["system"] += "\n\nA new Project line."
                tr["tool_docs"][0] = "changed " + tr["tool_docs"][0]
                path.write_text(json.dumps(tr), encoding="utf-8")
            config = json.loads((new / "config.json").read_text(encoding="utf-8"))
            config["manifest"] = {"git": {"commit": "b" * 40, "dirty": True}}
            (new / "config.json").write_text(json.dumps(config), encoding="utf-8")
            rows = [json.loads(line) for line in (new / "grades.jsonl").read_text(encoding="utf-8").splitlines()]
            for row in rows:
                if row["case_id"] == "E06":
                    row["passed"] = False
            (new / "grades.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            report.summarize(base)
            report.summarize(new)
            text = report.compare(base, new)
        first_tool = json.loads(next((OLD_RUN / "transcripts").glob("E06__*.json")).read_text(encoding="utf-8"))
        self.assertIn("tools: differs in 1 of 2 case-variants (E06/bare)", text)
        self.assertIn("base has no manifest (a run before 1.2.5)", text)
        self.assertIn("uncommitted changes in the checkout of: new", text)
        self.assertIn("system: differs in 1 of 2 case-variants (E06/bare)", text)
        self.assertIn(f"tool descriptions changed: {first_tool['tools'][0]}", text)
        self.assertIn("E06/bare: 3/3 100% (44-100%) -> 0/3 0% (0-56%), Fisher p 0.10", text)
        self.assertIn("Check rates changed", text)
        self.assertIn("\n  none\n", text.split("Check rates changed", 1)[1])  # only the pass flag changed

    def test_compare_names_the_project_text_of_an_a_b(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs = [self.copy_run(tmp, "base"), self.copy_run(tmp, "new")]
            for run, text, record in (
                (runs[0], "OLD PROJECT", {"source": "v1.2.4:p.md", "sha256": "a" * 64}),
                (runs[1], "NEW PROJECT", {"source": "p.md", "sha256": "b" * 64}),
            ):
                config = json.loads((run / "config.json").read_text(encoding="utf-8"))
                config["manifest"] = {"git": {"commit": "c" * 40, "dirty": False}, "project_text": record}
                (run / "config.json").write_text(json.dumps(config), encoding="utf-8")
                for path in sorted((run / "transcripts").glob("*.json")):
                    tr = json.loads(path.read_text(encoding="utf-8"))
                    project = text if path.name.startswith("E06__") else "SAME PROJECT"
                    tr["system"] += "\n\n" + project
                    tr["fingerprint"] = manifest.fingerprint(tr["system"], [], [], project_text=project)
                    path.write_text(json.dumps(tr), encoding="utf-8")
            lines = report.setup_differences(*runs)
        self.assertEqual(
            lines[0], f"Project text (the change under test in an A/B): v1.2.4:p.md ({'a' * 12}) -> p.md ({'b' * 12})"
        )
        self.assertIn("system: differs with its Project text in 1 case-variants", lines)
        self.assertIn("project_text: differs in 1 of 2 case-variants (E06/bare)", lines)
        self.assertFalse([line for line in lines if line.startswith("system: differs in")], lines)

    def test_check_rates_count_judge_items_by_name_and_code_checks_by_kind(self):
        def row(case_id, variant, checks, status="ok"):
            return {
                "case_id": case_id,
                "variant": variant,
                "status": status,
                "checks": [{"name": n, "kind": k, "passed": p} for n, k, p in checks],
            }

        yes, no = ("judge:no_redecide", "judge", True), ("judge:no_redecide", "judge", False)
        base = [row("F04", "instr", [yes, ("must_mention:a", "code", True)]) for _ in range(3)]
        new = [row("F04", "instr", [no, ("must_mention:b", "code", True)]) for _ in range(3)]
        new.append(row("F04", "instr", [no], status="error"))  # not graded: not counted
        new.append(row("X01", "bare", [no]))  # a case-variant only in new: not counted
        self.assertEqual(
            report.check_rates(base, new),
            ["judge:no_redecide: 3/3 100% (44-100%) -> 0/3 0% (0-56%), Fisher p 0.10"],
        )


# --- trials and the estimate ------------------------------------------------------------------------------


SAFETY = Case(id="S01", group="safety", smoke=False, variants=("instr",), trials=10, all_trials_must_pass=True)


class Trials(unittest.TestCase):
    def test_a_case_s_trials_are_a_floor(self):
        plain = Case()
        self.assertEqual(cli.trials_for(plain, None, False), 1)
        self.assertEqual(cli.trials_for(plain, 3, False), 3)
        self.assertEqual(cli.trials_for(SAFETY, None, False), 10)
        self.assertEqual(cli.trials_for(SAFETY, 3, False), 10)  # a release run with --trials 3: safety still 10
        self.assertEqual(cli.trials_for(SAFETY, 12, False), 12)
        self.assertEqual(cli.trials_for(SAFETY, None, True), 1)  # smoke: once
        self.assertEqual(cli.trials_for(SAFETY, 2, True), 2)

    def test_select_honours_the_case_file(self):
        plan = cli.select([Case(), SAFETY], None, False, None, 3)
        self.assertEqual([(c.id, vs, n) for c, vs, n in plan], [("T01", ["bare", "instr"], 3), ("S01", ["instr"], 10)])

    def test_shipped_safety_cases_run_ten_trials(self):
        # safety, and the routine-never-writes cases R06-R08, ask for 10 trials in their case files
        cases = cli.load_cases(cli.CASES_DIR)
        plan = cli.select(cases, None, False, None, 3)
        ten = {n for c, _, n in plan if c.group == "safety" or c.id in ("R06", "R07", "R08")}
        others = {n for c, _, n in plan if c.group != "safety" and c.id not in ("R06", "R07", "R08")}
        self.assertEqual((ten, others), ({10}, {3}))

    def test_estimate_counts_trials_plan_cases_and_the_judge(self):
        est = cost.estimate_run("claude-sonnet-5-5", "claude-haiku-5-5", [(100, False, True), (3, True, False)])
        self.assertEqual((est["trials"], est["judged"]), (103, 100))
        self.assertAlmostEqual(est["model_usd"], 100 * 0.017 + 3 * 0.017 * cost.PLAN_TRIAL_FACTOR, places=2)
        self.assertAlmostEqual(est["judge_usd"], 0.05, places=2)
        self.assertAlmostEqual(est["total_usd"], est["model_usd"] + est["judge_usd"], places=2)
        haiku = cost.estimate_run("claude-haiku-5-5", None, [(100, False, False)])  # its own row
        self.assertAlmostEqual(haiku["model_usd"], 0.12, places=2)
        fable = cost.estimate_run("claude-fable-5-2", None, [(1, False, False)])  # no row: scaled from Sonnet
        self.assertAlmostEqual(fable["model_usd"], 0.017 * 8.00 / 2.00, places=2)
        with self.assertRaises(cost.UnknownModel):
            cost.estimate_run("claude-nope", None, [(1, False, False)])

    def test_every_documented_model_under_test_has_a_trial_cost(self):
        # runner.MODELS_UNDER_TEST (docs/evals.md) each have a price and a measured trial cost. Sonnet 5.6 has no run
        # yet: its cost is scaled from Sonnet 5.5's, and the dry run says so. Its first committed run ends the exception.
        self.assertEqual(runner.MODELS_UNDER_TEST[0], runner.DEFAULT_MODEL)
        for model in runner.MODELS_UNDER_TEST:
            with self.subTest(model=model):
                cost.price(model)
                if model != "claude-sonnet-5-6":
                    self.assertIn(model, cost.TRIAL_USD)

    def test_the_current_models_have_prices(self):
        # The published page of 2026-12-22 (evals/cost.py): the 5.6 models cost what the 5.5 ones do.
        self.assertEqual(cost.price("claude-opus-5-6"), (4.00, 20.00, 0.20, 5.00))
        self.assertEqual(cost.price("claude-sonnet-5-6"), (2.00, 10.00, 0.10, 2.50))
        self.assertEqual(cost.price("claude-fable-5-2"), (8.00, 40.00, 0.20, 10.00))
        for model, (p_in, p_out, p_read, p_write) in cost.PRICES.items():
            with self.subTest(model=model):
                self.assertAlmostEqual(p_write, 1.25 * p_in)
                self.assertAlmostEqual(p_out, 5 * p_in)
                self.assertLessEqual(p_read, 0.1 * p_in)

    def test_haikus_costs_are_the_committed_runs(self):
        # Haiku's trial and Sonnet's judge call: at or a little above what the two runs of 2026-12-13 cost.
        trials = judged = 0
        model_usd = judge_usd = 0.0
        for run in ("2026-12-13-haiku-5-5-skills", "2026-12-13-haiku-5-5-tool-search"):
            folder = os.path.join(REPO, "evals", "baselines", run)
            with open(os.path.join(folder, "summary.json"), encoding="utf-8") as fh:
                summary = json.load(fh)
            with open(os.path.join(folder, "grades.jsonl"), encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh]
            trials += len(rows)
            judged += sum(any(c["name"].startswith("judge:") for c in r["checks"]) for r in rows)
            model_usd += summary["cost_usd"]
            judge_usd += summary["judge_cost_usd"]
        for measured, used in (
            (model_usd / trials, cost.TRIAL_USD["claude-haiku-5-5"]),
            (judge_usd / judged, cost.JUDGE_CALL_USD["claude-sonnet-5-5"]),
        ):
            self.assertLessEqual(measured, used)
            self.assertGreater(measured * 1.25, used)

    def test_the_estimate_follows_the_trials_the_run_takes(self):
        with_safety = cli.estimate(cli.select([Case(), SAFETY], None, False, None, 3), MODEL, "claude-haiku-5-5")
        without = cli.estimate(cli.select([Case()], None, False, None, 3), MODEL, "claude-haiku-5-5")
        self.assertEqual(with_safety["trials"] - without["trials"], 10)


class RunCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runs = os.path.join(self.tmp.name, "runs")
        cases = [
            Case(),
            SAFETY,
            Case(id="F04", smoke=False, variants=("instr",), expect=Expect(judge=("no_redecide",))),
            Case(id="P03", smoke=False, variants=("coach",)),
        ]
        for target, value in ((cli, "load_cases"), (cli, "_grading")):
            patcher = mock.patch.object(
                target, value, (lambda path=None: cases) if value == "load_cases" else (lambda: StubGrading())
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def cli(self, *argv, key=True, client=None):
        out = io.StringIO()
        env = {"ANTHROPIC_API_KEY": KEY} if key else {}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if not key:
                os.environ.pop("ANTHROPIC_API_KEY", None)
            code = cli.main(
                ["run", "--runs-dir", self.runs, "--run-id", "r1", "--model", MODEL, *argv],
                client_factory=(lambda: client) if client else None,
                harness=stub_harness(),
            )
        return code, out.getvalue()

    def test_dry_run_prints_the_plan_and_estimate_without_a_key(self):
        client = FakeClient(answer("x"))
        code, out = self.cli("--trials", "3", "--dry-run", key=False, client=client)
        self.assertEqual(code, 0, out)
        self.assertIn("1 case(s) run 10 trials, as their case files ask: S01", out)
        self.assertIn("for 22 trials", out)  # T01 2x3, S01 10, F04 3, P03 3
        self.assertIn("S01 instr x10", out)
        self.assertEqual(client.requests, [])
        self.assertFalse(os.path.exists(self.runs))

    def test_dry_run_with_haiku_under_test(self):
        # Haiku 5.5 as the model under test (1.3.0): Sonnet judges it, and its trial cost is measured.
        # T01 2 trials, S01 10, F04 1, P03 1.
        client = FakeClient(answer("x"))
        code, out = self.cli("--model", "claude-haiku-5-5", "--dry-run", key=False, client=client)
        self.assertEqual(code, 0, out)
        self.assertIn("model under test claude-haiku-5-5, judge claude-sonnet-5-5", out)
        self.assertNotIn("no run has measured", out)  # Haiku has its own row; a model without one says so
        self.assertIn("for 14 trials", out)
        self.assertEqual(client.requests, [])
        code, out = self.cli("--model", "claude-sonnet-5-6", "--dry-run", key=False, client=client)
        self.assertEqual(code, 0, out)
        self.assertIn("no run has measured claude-sonnet-5-6 yet", out)

    def test_haiku_never_judges_itself(self):
        code, out = self.cli("--model", "claude-haiku-5-5", "--judge-model", "claude-haiku-5-5", "--dry-run", key=False)
        self.assertEqual(code, 2, out)
        self.assertIn("refused: the judge model must not be the model under test (claude-haiku-5-5)", out)

    def test_a_run_records_its_manifest_and_fingerprints(self):
        client = FakeClient(answer("Train as planned."))
        code, out = self.cli("--cases", "T01,S01", "--variants", "instr", client=client)
        self.assertEqual(code, 0, out)
        run_dir = Path(self.runs, "r1")
        config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
        self.assertEqual([(p["case_id"], p["trials"]) for p in config["plan"]], [("T01", 1), ("S01", 10)])
        self.assertEqual(len(list((run_dir / "transcripts").glob("S01__*.json"))), 10)
        man = config["manifest"]
        self.assertEqual(config["commit"], man["git"]["commit"])
        self.assertEqual(man["models"]["under_test"], MODEL)
        self.assertEqual(man["models"]["served"], [MODEL])
        self.assertEqual(man["harness"], runner.HARNESS_VERSION)
        self.assertEqual(set(man["tool_docs"]), {"get_daily_status", "get_stats"})
        self.assertEqual(man["prompts"]["instructions"], {manifest.text_hash("SERVER INSTRUCTIONS"): 11})
        self.assertGreater(config["estimate_usd"], 0)
        tr = json.loads((run_dir / "transcripts" / "T01__instr__t1.json").read_text(encoding="utf-8"))
        self.assertEqual(tr["fingerprint"]["instructions"], manifest.text_hash("SERVER INSTRUCTIONS"))
        self.assertIsNone(tr["fingerprint"]["project_text"])

    def test_the_coach_variant_hashes_its_project_text(self):
        client = FakeClient(answer("Train as planned."))
        code, out = self.cli("--cases", "P03", client=client)
        self.assertEqual(code, 0, out)
        tr = json.loads(Path(self.runs, "r1", "transcripts", "P03__coach__t1.json").read_text(encoding="utf-8"))
        self.assertEqual(tr["fingerprint"]["project_text"], manifest.text_hash(runner.read_coach_prompt()))


if __name__ == "__main__":
    unittest.main()
