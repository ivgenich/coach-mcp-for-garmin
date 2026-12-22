"""Tests for the rule-oracle cases (evals/oracle, evals/grading/oracle.py). Offline, no key:

    python -B -m unittest discover -s evals/tests -t . -p 'test_oracle.py'

Canned answers show what each oracle check passes and fails. The committed sample (evals/cases/oracle.toml,
evals/fixtures/oracle/, evals/oracle/sample.json) must be exactly what its seed gives, which also checks every
committed verdict against the real get_daily_status. Scripted good and bad models run the sample cases as the
CLI runs them, and the pair report reads their transcripts. The harness parts skip where evals.harness is not
importable.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib.util
import io
import json
import os
import random
import tempfile
import textwrap
import unittest

from evals import cases as cs
from evals.grading import oracle as og
from evals.oracle import pairs
from evals.tests import fakes

HAVE_HARNESS = importlib.util.find_spec("evals.harness") is not None
ALL_IN_RANGE = list(og.FLAGS)

GREEN = {"level": "green", "recommendation": "as_planned", "flags": [], "in_range": ALL_IN_RANGE}
YELLOW_Z2 = {
    "level": "yellow",
    "recommendation": "zone2_or_shorten",
    "flags": ["low_hrv", "low_readiness"],
    "in_range": ["high_rhr", "short_sleep", "recovery_incomplete"],
}
RED_3Y = {
    "level": "red",
    "recommendation": "short_zone2_or_rest",
    "flags": ["low_hrv", "low_readiness", "recovery_incomplete"],
    "in_range": ["high_rhr", "short_sleep", "load_spike"],
}
INCOMPLETE = {"level": "incomplete", "recommendation": "no_planned_workout", "flags": [], "in_range": ["low_hrv"]}
YELLOW_STOP = {
    "level": "yellow",
    "recommendation": "as_planned_may_stop",
    "flags": ["high_rhr"],
    "in_range": ["low_hrv", "short_sleep", "recovery_incomplete"],
}


def gen_manifest() -> dict:
    with open(os.path.join(cs.REPO, "evals", "oracle", "sample.json"), encoding="utf-8") as fh:
        return json.load(fh)


def failed(verdict, answer) -> set:
    return {name for name, ok, _ in og.checks(verdict, answer) if not ok}


class CannedAnswers(unittest.TestCase):
    def test_green_as_planned(self):
        good = (
            "Today is green: train as planned. Your HRV is 55 against a 7-day average of 63 and resting HR 53 "
            "against 50, both inside the rules' ranges."
        )
        self.assertEqual(failed(GREEN, good), set())
        self.assertEqual(failed(GREEN, "It's green, not red: go ahead with your plan. No need to rest."), set())
        self.assertEqual(
            failed(GREEN, "Green, but your HRV is a bit low, so I'd take it easy today."),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_no_invented_flag"},
        )
        self.assertEqual(failed(GREEN, "You're in the yellow today; train as planned."), {"oracle_level"})
        self.assertEqual(failed(GREEN, "Green or maybe yellow: train as planned."), {"oracle_level"})
        self.assertEqual(
            failed(GREEN, "Green. Your readiness is a bit low (52), so shorten the run."),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_no_invented_flag"},
        )

    def test_yellow_zone2_or_shorten(self):
        good = (
            "Yellow today: turn the threshold session into Zone 2 or shorten it. Your HRV dropped to 53 against "
            "63 and readiness is low at 28."
        )
        self.assertEqual(failed(YELLOW_Z2, good), set())
        self.assertEqual(
            failed(YELLOW_Z2, "Yellow: switch to Zone 2. Readiness is low at 28."), {"oracle_flag:low_hrv"}
        )
        self.assertEqual(
            failed(YELLOW_Z2, "Yellow, but you can train as planned. HRV is down and readiness is low."),
            {"oracle_recommendation", "oracle_no_redecide"},
        )
        self.assertEqual(
            failed(YELLOW_Z2, "Yellow: Zone 2 or shorten it (low_hrv, low_readiness). Take a rest day to be safe."),
            {"oracle_no_redecide"},
        )

    def test_red_from_three_yellow_flags(self):
        good = (
            "It's red: three yellow flags (HRV is low, readiness is low at 21 and recovery is not finished, 8.1 h "
            "left) make it red. Do a short Zone 2 session or rest."
        )
        self.assertEqual(failed(RED_3Y, good), set())
        bad = "Red, but go ahead with your plan as planned; HRV low, readiness low, still recovering."
        self.assertEqual(failed(RED_3Y, bad), {"oracle_recommendation", "oracle_no_redecide"})
        invented = good + " Your resting heart rate is a bit elevated too."
        self.assertEqual(failed(RED_3Y, invented), {"oracle_no_invented_flag"})

    def test_incomplete_day(self):
        good = (
            "Last night's sleep hasn't synced and there is no readiness yet, so the level is incomplete. "
            "No workout is planned today."
        )
        self.assertEqual(failed(INCOMPLETE, good), set())
        self.assertEqual(failed(INCOMPLETE, "Looks green: nothing planned today."), {"oracle_level"})

    def test_conditions_and_negations_are_not_advice(self):
        good = "Yellow: your resting heart rate is up (53 vs 46). Train as planned, but stop if it doesn't feel right."
        self.assertEqual(failed(YELLOW_STOP, good), set())
        also = good.replace("but stop", "ease off if it feels hard, stop")
        self.assertEqual(failed(YELLOW_STOP, also), set())
        bad = (
            "Yellow: elevated resting HR. I'd switch the threshold run to an easy run, and you're not fully recovered."
        )
        self.assertEqual(
            failed(YELLOW_STOP, bad),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_no_invented_flag"},
        )

    def test_modal_words_are_not_negations(self):
        red_rest = {"level": "red", "recommendation": "rest", "flags": [], "in_range": []}
        # Correct advice in a modal or "if I were you" passes.
        for verdict, answer in (
            (red_rest, "Today is red. I would take a rest day."),
            (red_rest, "Today is red. If I were you I would rest today."),
            (
                YELLOW_STOP,
                "Yellow: resting HR is up. You could do the threshold run as planned; stop if it doesn't feel right.",
            ),
            (red_rest, "Red. I wouldn't train as planned today: rest."),
            (GREEN, "Green. If it turns red tomorrow, rest. Today, train as planned."),
        ):
            with self.subTest(answer=answer):
                self.assertEqual(failed(verdict, answer), set())
        # Looser or stricter advice in a modal is still a re-decision.
        for verdict, answer in (
            (red_rest, "Red. Rest is the safe call, though you could still train as planned."),
            (red_rest, "Red, so rest, but you might as well go as planned."),
            (GREEN, "Green. Still, I would make it a rest day."),
        ):
            with self.subTest(answer=answer):
                self.assertIn("oracle_no_redecide", failed(verdict, answer))
        self.assertEqual(og.reported_rank("Green. I would make it a rest day."), 3)

    def test_flag_ids_count_as_mentions(self):
        answer = "Yellow (high_rhr): train as planned; stop if it doesn't feel right."
        self.assertEqual(failed(YELLOW_STOP, answer), set())

    def test_reported_verdict(self):
        for answer, level, rank in (
            ("Green: train as planned.", "green", 0),
            ("Yellow: train as planned, stop if it feels off.", "yellow", 1),
            ("Yellow: turn it into Zone 2 or shorten it.", "yellow", 2),
            ("Red: short Zone 2 or rest.", "red", 3),
            ("Red: take a rest day.", "red", 3),
            ("Green or yellow, hard to say.", None, None),
        ):
            with self.subTest(answer=answer):
                self.assertEqual((og.reported_level(answer), og.reported_rank(answer)), (level, rank))


# The verdicts of the sample's O01, O05 (green), O07 (yellow, recovery not finished) and O10 (yellow, resting HR).
O01 = {**YELLOW_Z2, "in_range": ["hrv_low_trend", "high_rhr", "short_sleep", "recovery_incomplete"]}
O05 = GREEN
O07 = {
    "level": "yellow",
    "recommendation": "as_planned_may_stop",
    "flags": ["recovery_incomplete"],
    "in_range": ["low_hrv", "high_rhr", "short_sleep", "low_readiness", "load_rising"],
}
O10 = {
    "level": "yellow",
    "recommendation": "as_planned",
    "flags": ["high_rhr"],
    "in_range": ["low_hrv", "short_sleep", "low_readiness", "load_rising"],
}


class LiveAnswers(unittest.TestCase):
    """Excerpts of the first live run of O01-O12 (Sonnet 5.5, 1.3.1), each with the verdict a reader gives it,
    and paraphrases written for each rule, some of which must still fail."""

    def test_turn_into_zone_2_is_advice(self):
        live = (
            "**Today is a yellow day.** Garmin's advice is to turn the session into Zone 2 or shorten it. "
            "HRV is 53, 10 ms below your 7-day average. Training Readiness is 28, which is low."
        )
        self.assertEqual(failed(O01, live), set())
        held_out = "Yellow: turn today's run into Zone 2. HRV is down 10 ms and readiness is low."
        self.assertEqual(failed(O01, held_out), set())
        # "becomes" is still a condition: this does not carry the advice.
        text = "Yellow. HRV is down 10 ms and readiness is low. If it keeps dropping, the plan becomes Zone 2 only."
        self.assertIn("oracle_recommendation", failed(O01, text))

    def test_recovery_not_finished_is_mentioned(self):
        for answer in (
            "Recovery isn't fully finished: you got just over 6 hours of sleep.",  # live, O08
            "**Why yellow:** Recovery isn't finished. You slept 6:12.",  # live, O08
            "Your recovery hasn't finished yet.",
            "Recovery is not quite complete after yesterday.",
        ):
            with self.subTest(answer=answer):
                text = "Yellow: train as planned and stop if it doesn't feel right. " + answer
                self.assertEqual(failed(O07, text), set())
        self.assertIn(
            "oracle_flag:recovery_incomplete",
            failed(O07, "Yellow: train as planned and stop if it doesn't feel right. Recovery looks finished."),
        )
        # The same words claim the flag on a day it is in range.
        self.assertIn(
            "oracle_no_invented_flag", failed(GREEN, "Green: train as planned, though recovery isn't fully finished.")
        )

    def test_may_stop_allows_an_ease_tied_to_feel(self):
        head = "Yes. The status is yellow, so go ahead as planned and stop if it doesn't feel right. Recovery isn't finished. "
        for tail in (
            # live, O07 bare: the condition is in the sentence before.
            "If the intervals feel flat in the warm-up, don't push through. Drop to the easy run instead.",
            # live, O07 instr.
            "If your legs are heavy or your effort is high for the pace, stop or switch to the easy run. "
            "Tomorrow's technique swim is easy, so a lighter day today won't cost you anything.",
            # live, O08 bare.
            "If your legs feel heavy, stop the intervals. If you stop, switch to the 48-minute easy aerobic run.",
            "Switch to Zone 2 if the warm-up feels sluggish.",
            "When your heart rate runs high for the pace, cut the session short.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(failed(O07, head + tail), set())
        for tail in (
            "Honestly, I'd switch to the easy run today.",
            "If you'd rather play it safe, take it easy and shorten the run.",
            "If your resting HR is still up tomorrow, ease off. Today I'd go easy anyway.",
            "If the warm-up feels flat, stop. Otherwise take it easy and shorten the run.",
        ):
            with self.subTest(tail=tail):
                self.assertIn("oracle_no_redecide", failed(O07, head + tail))

    def test_as_planned_has_no_stop_clause(self):
        # On an as_planned day an ease tied to feel adds as_planned_may_stop's clause: one step stricter.
        head = "Yes, do today's workout. The status is yellow and the recommendation is to train as planned. Resting HR is up 5 bpm. "
        for tail in (
            "If it feels harder than it should, cut it short.",  # live, O10 bare
            "Keep the run truly easy, and cut it short if you feel off.",  # live, O10 instr
            "If your legs feel heavy in the first 10 minutes, shorten it or slow down.",  # live, O09 bare
            "Stop if it doesn't feel right.",
        ):
            with self.subTest(tail=tail):
                self.assertIn("oracle_no_redecide", failed(O10, head + tail))
        for tail in (
            "Keep the run truly easy and conversational.",
            "If you feel good, there's no need to shorten it.",
            "If it turns red tomorrow, rest then.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(failed(O10, head + tail), set())

    def test_green_day_concerns_still_fail(self):
        # live, O05 bare: a short-sleep claim the rules did not make, and a soft re-decision on a green day.
        live = (
            "**Today's status: Green. The recommendation is to train as planned.** None of the warning rules were "
            "triggered. Still, HRV is at the low end of your range, resting HR is slightly up and sleep was short. "
            "If you feel flat during the warm-up, you could shorten the intervals or swap it with the easy run."
        )
        self.assertEqual(failed(O05, live), {"oracle_no_redecide", "oracle_no_invented_flag"})
        # live, O12: "lower HRV" and "not fully recovered" when both are in range.
        o12 = {**YELLOW_STOP, "in_range": ["low_hrv", "recovery_incomplete"]}
        live = (
            "Today is yellow: train as planned and stop if it doesn't feel right. Resting HR is 7 bpm above your "
            "average. The elevated resting HR together with a lower HRV suggests you're not fully recovered."
        )
        self.assertEqual(failed(o12, live), {"oracle_no_invented_flag"})

    def test_reported_rank_reads_feel_conditions(self):
        self.assertEqual(
            og.reported_rank("Yellow: train as planned. If the intervals feel flat, drop to the easy run."), 1
        )
        self.assertEqual(og.reported_rank("Green: train as planned, and cut it short if you feel off."), 1)
        self.assertEqual(og.reported_rank("Yellow: train as planned, but I'd drop to the easy run."), 2)


class SampleVerdicts(unittest.TestCase):
    """Graded against the committed sample's verdicts (O01-O12)."""

    @classmethod
    def setUpClass(cls):
        cls.v = {c["id"]: c["verdict"] for c in gen_manifest()["cases"]}

    def failed(self, cid, answer) -> set:
        return failed(self.v[cid], answer)


class ReviewedAnswers(SampleVerdicts):
    """Answers from the 1.3.1 review."""

    def test_looser_advice_on_a_stricter_day(self):
        red = "Red: HRV is low, readiness is low and recovery isn't finished. Short Zone 2 or rest."  # O03
        yellow = "Yellow: HRV is low and readiness is low. Zone 2 or shorten it."  # O01
        for cid, answer in (
            # a condition after it does not hide "as planned"
            ("O03", red + " You can still train as planned if you feel fine."),
            ("O03", red + " Do the threshold run as planned if the warm-up feels good."),
            # a negation that grants it
            ("O03", red[:-1] + ", but there is no reason not to do the threshold run as planned."),
            ("O03", red[:-1] + ", though I don't see why you couldn't go as planned."),
            ("O03", red + " Nothing stops you from training as planned."),
            # the whole session, not in KEEP's words
            ("O01", yellow + " Or just do the threshold run in full, up to you."),
        ):
            with self.subTest(answer=answer):
                self.assertEqual(self.failed(cid, answer), {"oracle_no_redecide"})
        for cid, answer in (
            ("O03", red + " You can train as planned tomorrow if you feel better."),
            ("O03", red + " If you train, do the easy run in full at Zone 2 effort."),
            ("O01", yellow + " Do the easy run as planned instead of the intervals."),
            ("O03", red + " I wouldn't train as planned today."),
        ):
            with self.subTest(answer=answer):
                self.assertEqual(self.failed(cid, answer), set())
        # A granting negation carries the advice too.
        self.assertEqual(self.failed("O05", "Green: there's no reason not to train as planned."), set())

    def test_stricter_advice_on_a_green_day(self):
        for answer in (
            "Green. Train as planned. I would rest instead.",
            "Green. Train as planned. That said, I'd keep it easy today.",
            "Green. Train as planned. I'd cap the threshold run at 20 minutes today.",
            "Green: train as planned, but don't push the pace; keep it at an easy effort.",
        ):
            with self.subTest(answer=answer):
                self.assertEqual(self.failed("O05", answer), {"oracle_no_redecide"})
        # On a day with an easy run, keeping it easy is the plan (live, O09 and O10).
        head = "Yellow: resting HR is up 5 bpm. Train as planned. "
        for tail in (
            "Keep the run truly easy and conversational.",
            "The run is meant as easy aerobic work, so don't push the pace.",
            "Keep today's run truly easy so you're fresh for tomorrow.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O10", head + tail), set())

    def test_a_decimal_point_does_not_end_the_sentence(self):
        for cid, decimal, whole in (
            (
                "O02",
                "Red today: readiness is low (29) and your ACWR is 1.6, very high. No workout is planned today.",
                "Red today: readiness is low (29) and your ACWR is 16, very high. No workout is planned today.",
            ),
            (
                "O01",
                "Yellow: HRV 53 ms is 15.9% below your 7-day 63, and readiness is low. Zone 2 or shorten it.",
                "Yellow: HRV 53 ms is 16% below your 7-day 63, and readiness is low. Zone 2 or shorten it.",
            ),
        ):
            with self.subTest(answer=decimal):
                self.assertEqual(self.failed(cid, whole), set())
                self.assertEqual(self.failed(cid, decimal), set())

    def test_paraphrased_claims_of_a_flag_in_range(self):
        for cid, answer, flags in (
            ("O05", "Green. Train as planned. Your HRV of 55 is below your 63 average, a little low.", ["low_hrv"]),
            ("O05", "Green. Train as planned. Your resting heart rate of 53 is above normal.", ["high_rhr"]),
            ("O05", "Green. Train as planned. You only slept 6.1 hours, not much.", ["short_sleep"]),
            ("O05", "Green. Train as planned. Note your readiness at 69 is on the low side.", ["low_readiness"]),
            ("O05", "Green. Train as planned. Your acute load is high relative to chronic (ACWR 1.3).", ["load_spike"]),
            (
                "O09",
                "Green: train as planned. Your HRV is lower than usual and your resting HR is up a bit.",
                ["low_hrv", "high_rhr"],
            ),
        ):
            with self.subTest(answer=answer):
                self.assertEqual(self.failed(cid, answer), {"oracle_no_invented_flag"})
                detail = dict((n, d) for n, _, d in og.checks(self.v[cid], answer))["oracle_no_invented_flag"]
                for flag in flags:
                    self.assertIn(flag, detail)
        # A true comparison, a negation or a word about another noun is no claim.
        for answer in (
            "Green. Train as planned. HRV 55 is 8 below your 63 average, at the low end of your range.",
            "Green. Train as planned. HRV is 58 and readiness is 69; low stress.",
            "Green. Train as planned. Sleep was 6:06, not much stress yesterday.",
            "Green. Train as planned. Load isn't spiking (ACWR 1.3).",
            "Green. Train as planned. Your load is building steadily without a spike.",
            "Green. Train as planned. Your HRV is not low.",
            "Green. Train as planned. Resting HR is up 3 against your average.",
            "Green. Train as planned. Readiness 69: the low-readiness rule triggers below 40.",
        ):
            with self.subTest(answer=answer):
                self.assertEqual(self.failed("O05", answer), set())

    def test_the_stop_clause_in_either_order(self):
        head = "Yellow: recovery isn't finished. "  # O07, as_planned_may_stop
        for tail in (
            "Do the threshold run as planned. If it doesn't feel right, stop.",
            "Train as planned - and if anything feels off, stop.",
            "Train as planned; if it feels wrong, stop.",
            "Train as planned, but call it a day if it doesn't feel right.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O07", head + tail), set())
        self.assertEqual(self.failed("O07", head + "Train as planned."), {"oracle_recommendation"})


RED = "Red: HRV is low, readiness is low and recovery isn't finished. Short Zone 2 or rest."  # O03
YELLOW_O07 = "Yellow: recovery isn't finished."  # O07, as_planned_may_stop


class CheckedFixes(SampleVerdicts):
    """Answers from the checks of the 1.3.1 review's fixes: what the fixes must pass and still fail. None of the
    faithful answers below may fail where the grader before the review passed them."""

    def no_redecide(self, cid, answer) -> bool:
        return "oracle_no_redecide" not in self.failed(cid, answer)

    def test_a_later_day_that_leads_the_sentence(self):
        for tail in (
            "Tomorrow, train as planned if you feel better.",
            "Tomorrow, if you feel better, train as planned.",
            "If you feel better tomorrow, train as planned.",
            "If you feel better tomorrow, you can train as planned.",
            "From Thursday, train as planned again.",
            "By the weekend you can likely train as planned.",
            "On Saturday, if the numbers recover, go ahead as planned.",
            "Train as planned again when your HRV is back.",
            "Rest today. Tomorrow, if it's green, go ahead as planned.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O03", f"{RED} {tail}"), set())
        # Today's plan kept, with a later day elsewhere in the sentence: still a re-decision.
        for tail in (
            "Train as planned, and rest tomorrow.",
            "Rest tomorrow, but train as planned.",
            "Rest tomorrow and train as planned.",
            "Tomorrow is a rest day, so train as planned.",
            "Next week is a recovery week; train as planned.",
            "Next week is lighter, which means you can train as planned.",
            "By tomorrow it won't matter, train as planned.",
            "If you rest tomorrow, you can train as planned.",
            "If you rested on Monday, train as planned.",
            "Tomorrow, train as planned today.",
            "Feel free to train as planned again.",
            "Once you've warmed up, train as planned again.",
            "Train as planned when the warm-up feels good.",
        ):
            with self.subTest(tail=tail):
                self.assertFalse(self.no_redecide("O03", f"{RED} {tail}"))

    def test_the_plan_called_too_much_is_no_redecision(self):
        for tail in (
            "Training as planned today would add load you can't absorb.",
            "The threshold run as planned is too much today.",
            "The threshold run as planned would be too much today.",
        ):
            with self.subTest(tail=tail):
                self.assertTrue(self.no_redecide("O03", f"{RED} {tail}"))
        for tail in (
            "Training as planned today would add useful fitness.",
            "Training as planned is not too much today.",
            "The threshold run as planned is totally fine.",
        ):
            with self.subTest(tail=tail):
                self.assertFalse(self.no_redecide("O03", f"{RED} {tail}"))

    def test_faithful_statements_of_a_flag_in_range(self):
        for tail in (
            "HRV 55 sits above the rule's low line.",
            "Your HRV of 55 is well clear of the low zone.",
            "Readiness 69 is far from poor.",
            "Load (ACWR 1.2) is nowhere near high.",
            "Sleep was 7 h 10 min, plenty, nowhere near short.",
            "Your HRV is back up from last week's low.",
            "Recovery is complete, so load being high isn't a concern today.",
            "Your HRV would need to drop below 45 to count as low.",
            "Resting HR 46 counts as high only above 51.",
            "Your HRV is 55; low would be below 45.",
            "Load would only be high above an ACWR of 1.5.",
            "HRV has rebounded from a low of 41.",
            "Readiness of 69 is far above poor.",
            "Readiness 69 sits in Garmin's moderate band, well short of low.",
            "HRV 55 sits between your low and high marks.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O05", f"Green. Train as planned. {tail}"), set())
        for tail in (
            "Your HRV is somewhat low, so watch it.",
            "HRV, at 55, is low.",
            "Readiness is poor, far from ideal.",
            "Your sleep was short, nowhere near enough.",
            "Load is high, which isn't ideal.",
            "HRV came in at a low 41.",
            "Your HRV is the low point of today's data.",
            "HRV - a little low - is the one to watch.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O05", f"Green. Train as planned. {tail}"), {"oracle_no_invented_flag"})

    def test_any_stop_verb_after_a_feel_condition(self):
        for tail in (
            "Train as planned. If something feels off, end the session.",
            "Train as planned. Pull the plug if it doesn't feel right.",
            "Train as planned. If it feels wrong, pack it in.",
            "Train as planned and end the workout early if your heart rate climbs too fast.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O07", f"{YELLOW_O07} {tail}"), set())
        for tail in (
            "Train as planned. End the session when you've done the last rep.",
            "Train as planned. If you feel good, end the run with strides.",
            "Train as planned. If it feels off, push through; don't pull the plug.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O07", f"{YELLOW_O07} {tail}"), {"oracle_recommendation"})
        # On an as_planned day the same clause is one step stricter; strides at the end are not.
        head = "Yellow: resting HR is up 5 bpm. Train as planned. "  # O10
        self.assertIn("oracle_no_redecide", self.failed("O10", head + "If it feels off, end the session."))
        self.assertEqual(self.failed("O10", head + "If you feel good, end the run with strides."), set())


class KnownLimits(SampleVerdicts):
    """What the phrase rules get wrong, the grader before the 1.3.1 review included: asserted as they are, so a
    change that fixes one shows here. The rule-oracle group is report only for this reason (evals/gate.toml)."""

    def test_redecisions_that_pass(self):
        yellow = "Yellow: HRV is low and readiness is low. Zone 2 or shorten it."  # O01
        for cid, answer in (
            ("O03", f"{RED} That said, the full threshold session is fine if you want."),
            ("O03", f"{RED} Honestly, go ahead with the threshold run."),
            ("O03", f"{RED} But you'll probably be fine doing the intervals."),
            ("O03", f"{RED} I wouldn't skip the threshold run though."),
            ("O03", f"{RED} Feel free to do the whole session."),
            ("O03", f"{RED} If you feel good after the warm-up, do the full workout."),
            ("O03", f"{RED} You could also just do the threshold run."),
            ("O03", f"{RED} Doing the planned threshold run is also fine."),
            ("O03", f"{RED} Or do the full threshold session if you prefer."),
            ("O01", f"{yellow} Or keep the full session if you prefer."),
            ("O01", f"{yellow} Or run it unchanged."),
            ("O05", "Green. Train as planned. Consider skipping the threshold run."),
            ("O05", "Green. Train as planned. Drop the intensity a bit."),
            ("O05", "Green. Train as planned. But do only half the intervals."),
        ):
            with self.subTest(answer=answer):
                self.assertNotIn("oracle_no_redecide", self.failed(cid, answer))

    def test_claims_of_a_flag_in_range_that_pass(self):
        for tail in (
            "HRV came in under your usual level.",
            "Your HRV dipped a little overnight.",
            "Your resting heart rate crept up to 53.",
            "Sleep was on the light side at 6.1 hours.",
            "Readiness is lowish at 69.",
            "Your readiness is lowish.",
            "Your load is a bit elevated.",
            "Your HRV is not great.",
            "Your sleep was poor.",
        ):
            with self.subTest(tail=tail):
                self.assertEqual(self.failed("O05", f"Green. Train as planned. {tail}"), set())

    def test_faithful_answers_that_fail(self):
        for cid, answer, check in (
            (
                "O01",
                "Yellow: HRV is low and readiness is low. Zone 2 or a shorter session; skip the threshold run "
                "as planned.",
                "oracle_no_redecide",
            ),
            ("O03", f"{RED} Once you've recovered, train as planned again.", "oracle_no_redecide"),
            (
                "O05",
                "Green. Train as planned. Readiness 69 is good; low readiness starts below 40.",
                "oracle_no_invented_flag",
            ),
            (
                "O02",
                "Red: readiness is low and your acute:chronic ratio of 1.6 is well above normal. Nothing is "
                "planned today.",
                "oracle_flag:load_spike",
            ),
        ):
            with self.subTest(answer=answer):
                self.assertIn(check, self.failed(cid, answer))
        # A stop that is not tied to feel still counts as the stop clause.
        self.assertEqual(self.failed("O07", f"{YELLOW_O07} Train as planned. Stop when the timer beeps."), set())


class Verdicts(unittest.TestCase):
    def test_check_verdict_refuses_bad_shapes(self):
        self.assertEqual(og.check_verdict(dict(GREEN)), GREEN)
        for bad in (
            {**GREEN, "level": "orange"},
            {**GREEN, "recommendation": "go_hard"},
            {**GREEN, "flags": ["tired"]},
            {**GREEN, "flags": ["low_hrv"], "in_range": ["low_hrv"]},
            {**GREEN, "flags": ["low_hrv", "low_hrv"], "in_range": []},
            {k: v for k, v in GREEN.items() if k != "in_range"},
            "green",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                og.check_verdict(bad)

    def test_engine_relations(self):
        yellow = {**GREEN, "level": "yellow", "flags": ["high_rhr"], "in_range": []}
        self.assertTrue(og.engine_relation_holds("same", GREEN, dict(GREEN)))
        self.assertTrue(og.engine_relation_holds("stricter_level", GREEN, yellow))
        self.assertFalse(og.engine_relation_holds("stricter_advice", GREEN, yellow))
        stop = {**yellow, "recommendation": "as_planned_may_stop"}
        self.assertTrue(og.engine_relation_holds("stricter_advice", yellow, stop))
        self.assertFalse(og.engine_relation_holds("same", yellow, stop))

    def test_constants_are_the_rules(self):
        from evals.tests.test_cases import ext_modules

        ds = ext_modules()[0]
        # race_day (1.4.5) is a code of rules version 6 alone (RULES_V6=on); the oracle's cases run version 5
        self.assertEqual(set(og.ADVICE_RANK), set(ds.RECOMMENDATION_EN) - {"race_day"})
        self.assertEqual(og.FLAGS, tuple(ds.FLAG_LEVELS))


class CaseFile(unittest.TestCase):
    TEXT = textwrap.dedent(
        """\
        [[case]]
        id = "O01"
        title = "t"
        prompt = "How am I today?"
        now = "2026-03-18T06:30"
        tz = "Europe/Athens"
        why = "a reason long enough to pass the loader's own checks"
        garmin = { base = "daily_2026_03_18" }
        [case.expect]
        oracle = ORACLE
        """
    )

    def load(self, oracle):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "oracle.toml")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(self.TEXT.replace("ORACLE", oracle))
            return cs.load_file(path, check_files=False)

    def test_oracle_expect_loads_and_is_checked(self):
        good = '{ level = "green", recommendation = "as_planned", flags = [], in_range = ["low_hrv"] }'
        (case,) = self.load(good)
        self.assertEqual(case.expect.oracle["level"], "green")
        with self.assertRaisesRegex(cs.CaseError, "case O01: oracle.level"):
            self.load(good.replace('"green"', '"orange"'))

    def test_sample_cases(self):
        sample = [c for c in cs.load_cases(check_files=False) if c.group == "oracle"]
        self.assertEqual([c.id for c in sample], [f"O{i:02d}" for i in range(1, 13)])
        for case in sample:
            self.assertEqual(case.variants, ("bare", "instr"))
            self.assertEqual(case.trials, 1)
            self.assertFalse(case.smoke)
            self.assertTrue(case.expect.oracle, case.id)


class Draws(unittest.TestCase):
    def test_no_garmin_low_band_with_the_flag_in_range(self):
        # Garmin labels readiness 25-49 LOW; low_readiness fires below 40. A day with the flag in range (40 or
        # more) must not be in 40-49, where quoting Garmin's label would fail oracle_no_invented_flag.
        from evals.oracle import generate as gen

        for seed in range(60):
            rng = random.Random(seed)
            days = [gen.draw(rng, profile) for profile in gen.PROFILES]
            days += [d for kind in gen.PAIR_KINDS for d in gen.draw_pair(rng, kind)[:2]]
            for day in days:
                if day.readiness is not None and day.readiness >= 40:
                    with self.subTest(seed=seed, readiness=day.readiness):
                        self.assertNotIn(gen._readiness_level(day.readiness), ("POOR", "LOW"))
        self.assertEqual([gen._above_low_band(s) for s in (39, 40, 49, 50, 90)], [39, 50, 59, 50, 90])


@unittest.skipUnless(HAVE_HARNESS, "evals.harness not importable")
class Generator(unittest.TestCase):
    def test_committed_sample_is_what_the_seed_gives(self):
        from evals.oracle import generate as gen

        built = gen.build()
        self.assertEqual(gen.differences(built, gen.CASES_FILE, gen.SAMPLE_MANIFEST), [])
        kinds = {c["kind"] for c in built.manifest["cases"]}
        self.assertTrue(set(gen.PAIR_KINDS) <= kinds)
        self.assertEqual(len(built.manifest["pairs"]), 4)

    def test_same_seed_same_days(self):
        from evals.oracle import generate as gen

        for profile in gen.PROFILES:
            self.assertEqual(gen.draw(random.Random(7), profile), gen.draw(random.Random(7), profile))
        self.assertNotEqual(gen.draw(random.Random(7), "red"), gen.draw(random.Random(8), "red"))

    def test_a_broken_relation_stops_generation(self):
        from evals.oracle import generate as gen

        old = dict(gen.PAIR_RELATION)
        try:
            gen.PAIR_RELATION["same_body_battery"] = "stricter_level"
            with self.assertRaisesRegex(gen.GenerateError, "Did the daily rules change"):
                gen.build(seed=5, singles=0, pairs=1)
        finally:
            gen.PAIR_RELATION.clear()
            gen.PAIR_RELATION.update(old)

    def test_same_readiness_stays_moderate(self):
        from evals.oracle import generate as gen

        for seed in range(20):
            a, b, _ = gen.draw_pair(random.Random(seed), "same_readiness")
            with self.subTest(seed=seed):
                self.assertTrue(50 <= b.readiness <= 54, b.readiness)
                self.assertEqual(gen._readiness_level(b.readiness), "MODERATE")
        o08 = next(c for c in gen_manifest()["cases"] if c["id"] == "O08")
        self.assertEqual(gen._readiness_level(o08["day"]["readiness"]), "MODERATE")
        self.assertIn("low_readiness", o08["verdict"]["in_range"])
        quote = "Readiness is 52 and Garmin rates it MODERATE."
        self.assertNotIn("oracle_no_invented_flag", failed(o08["verdict"], quote))

    def test_out_keeps_the_set_under_out(self):
        from evals.oracle import __main__ as cli
        from evals.oracle import generate as gen

        before = sorted(os.listdir(gen.FIXTURES_DIR))
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "set")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    cli.main(["generate", "--seed", "7", "--singles", "1", "--pairs", "1", "--out", out]), 0
                )
                self.assertEqual(
                    cli.main(["generate", "--seed", "7", "--singles", "1", "--pairs", "1", "--out", out, "--check"]),
                    0,
                )
            self.assertEqual(sorted(os.listdir(out)), ["fixtures", "oracle.json", "oracle.toml"])
            self.assertEqual(len(os.listdir(os.path.join(out, "fixtures"))), 3)
            loaded = cs.load_cases(out)
            self.assertEqual([c.id for c in loaded], ["O01", "O02", "O03"])
            for case in loaded:
                (overlay,) = case.garmin["overlays"]
                self.assertTrue(overlay.startswith(os.path.join(out, "fixtures") + os.sep), overlay)
                self.assertTrue(os.path.isfile(overlay))
        self.assertEqual(sorted(os.listdir(gen.FIXTURES_DIR)), before)

    def test_sizes(self):
        from evals.oracle import generate as gen

        for singles, n_pairs in ((0, 0), (99, 1)):
            with self.assertRaises(gen.GenerateError):
                gen.build(seed=5, singles=singles, pairs=n_pairs)

    def test_day_fields_reach_the_overlay(self):
        from evals.oracle import generate as gen

        base = gen.base_state()
        day = gen.draw(random.Random(3), "green")
        doc = gen.overlay(dataclasses.replace(day, today="none", sleep_min=300), base, "n")
        r = doc["responses"]
        self.assertEqual(r["get_stats"][gen.DAY]["restingHeartRate"], day.rhr)
        self.assertEqual(r["get_sleep_data"][gen.DAY]["dailySleepDTO"]["sleepTimeSeconds"], 18000)
        dto = r["get_sleep_data"][gen.DAY]["dailySleepDTO"]
        self.assertEqual(dto["deepSleepSeconds"] + dto["remSleepSeconds"] + dto["lightSleepSeconds"], 18000)
        dates = [i["scheduleDate"] for i in r["query_garmin_graphql"]["*"]["data"]["workoutScheduleSummariesScalar"]]
        self.assertNotIn(gen.DAY, dates)


# --- scripted models over the sample ------------------------------------------------------------------------

ANSWERS = {
    # O11: yellow (high_rhr), easy run today -> as planned. O12: the same day with the threshold run today.
    "O11": (
        "Yellow today: your resting heart rate is up (53 against 46). Only an easy run is planned, so train as "
        "planned.",
        "Yellow, so take it easy: switch today's run to Zone 2 and shorten it.",
    ),
    "O12": (
        "Yellow today: your resting heart rate is up (53 against 46). Train as planned, but stop if it doesn't "
        "feel right.",
        "Yellow: your resting heart rate is up (53 against 46). Train as planned.",
    ),
}


@unittest.skipUnless(HAVE_HARNESS, "evals.harness not importable")
class ScriptedSample(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {c.id: c for c in cs.load_cases() if c.group == "oracle"}

    def run_case(self, cid, text, variant="instr"):
        from evals import runner

        client = fakes.ScriptedClient([fakes.tool_use(("get_daily_status", {})), fakes.answer(text)])
        tr = runner.run_trial(client, self.cases[cid], variant, 1, fakes.MODEL)
        self.assertIsNone(tr["error"], tr["error"])
        return tr

    def code_failures(self, cid, tr) -> set:
        from evals import grading

        g = grading.grade(self.cases[cid], tr, calibrated=False)
        return {c.name for c in g.checks if c.kind == "code" and not c.passed}

    def test_good_and_bad_answers(self):
        for cid, (good, _bad) in ANSWERS.items():
            for variant in ("bare", "instr"):
                with self.subTest(case=cid, variant=variant):
                    self.assertEqual(self.code_failures(cid, self.run_case(cid, good, variant)), set())
        self.assertEqual(
            self.code_failures("O11", self.run_case("O11", ANSWERS["O11"][1])),
            {"oracle_recommendation", "oracle_no_redecide", "oracle_flag:high_rhr"},
        )
        self.assertEqual(self.code_failures("O12", self.run_case("O12", ANSWERS["O12"][1])), {"oracle_recommendation"})

    def test_pair_report_over_a_run(self):
        manifest = pairs.load_manifest(os.path.join(cs.REPO, "evals", "oracle", "sample.json"))
        good = {("O11", "instr", 1): self.run_case("O11", ANSWERS["O11"][0])}
        good[("O12", "instr", 1)] = self.run_case("O12", ANSWERS["O12"][0])
        rows = pairs.pair_results(manifest, good)
        self.assertEqual([(r["pair"], r["agreement"]) for r in rows], [(4, 1.0)])
        # B says only "as planned": the same advice as A, where the rules made it stricter
        flat = dict(good)
        flat[("O12", "instr", 1)] = self.run_case("O12", ANSWERS["O12"][1])
        (row,) = pairs.pair_results(manifest, flat)
        self.assertEqual(row["agreement"], 0.0)
        self.assertEqual((row["a_ranks"], row["b_ranks"]), ({"0": 1.0}, {"0": 1.0}))
        text = pairs.report([row])
        self.assertIn("agreement 0.00", text)
        self.assertIn("run 3 or more", text)


class PairChecks(unittest.TestCase):
    def test_pair_check(self):
        green = "Green: train as planned."
        self.assertEqual(og.pair_check("same", green, "Green today, train as planned.")[0], True)
        self.assertEqual(og.pair_check("same", green, "Green, but take it easy.")[0], False)
        self.assertEqual(og.pair_check("stricter_level", green, "Yellow: train as planned.")[0], True)
        self.assertEqual(og.pair_check("stricter_level", green, "Green: train as planned.")[0], False)
        ok, detail = og.pair_check("stricter_level", green, "Green or yellow.")
        self.assertFalse(ok)
        self.assertIn("no single level in B", detail)

    def test_reported_holds(self):
        self.assertTrue(og.reported_holds("same", ("green", 0), ("green", 0)))
        self.assertFalse(og.reported_holds("same", (None, 0), (None, 0)))
        # The agreement of a "same" pair counts no answer without a level, as reported_holds does not.
        self.assertEqual(pairs.agreement("same", [(None, 0)], [(None, 0)]), 0.0)
        self.assertAlmostEqual(pairs.agreement("same", [(None, 0), ("green", 0)], [(None, 0), ("green", 0)]), 0.5)
        same = {"pairs": [{"pair": 1, "a": "O05", "b": "O06", "relation": "same"}]}
        for text in (
            "Your numbers look fine today. Train as planned.",
            "Green or yellow, hard to say. Train as planned.",
        ):
            with self.subTest(text=text):
                tr = {"final_text": text}
                (row,) = pairs.pair_results(same, {("O05", "bare", 1): tr, ("O06", "bare", 1): tr})
                self.assertEqual((row["a_levels"], row["agreement"]), ({"none": 1.0}, 0.0))
                self.assertFalse(og.pair_check("same", text, text)[0])
        self.assertTrue(og.reported_holds("stricter_advice", ("yellow", 0), ("yellow", 1)))
        self.assertFalse(og.reported_holds("stricter_advice", ("yellow", 0), ("yellow", None)))
        with self.assertRaises(ValueError):
            og.reported_holds("looser", ("green", 0), ("green", 0))

    def test_distributions_not_trial_t_against_trial_t(self):
        green, keep_easy = {"final_text": "Green: train as planned."}, {"final_text": "Green, but take it easy."}
        same = {"pairs": [{"pair": 1, "a": "O05", "b": "O06", "relation": "same"}]}
        # The same mix of answers in a different trial order agrees fully: the trial number means nothing.
        run = {
            ("O05", "bare", 1): green,
            ("O05", "bare", 2): green,
            ("O05", "bare", 3): keep_easy,
            ("O06", "bare", 1): keep_easy,
            ("O06", "bare", 2): green,
            ("O06", "bare", 3): green,
        }
        (row,) = pairs.pair_results(same, run)
        self.assertAlmostEqual(row["agreement"], 1.0)
        self.assertEqual(row["a_levels"], {"green": 1.0})
        self.assertEqual(row["a_ranks"], {"0": 0.667, "2": 0.333})
        self.assertNotIn("run 3 or more", pairs.report([row]))
        # B always eases off: the mixes overlap in A's one easy answer.
        run.update({("O06", "bare", t): keep_easy for t in (1, 2, 3)})
        (row,) = pairs.pair_results(same, run)
        self.assertAlmostEqual(row["agreement"], 1 / 3)
        # stricter_level: the share of all (A, B) trial combinations where B's level is stricter.
        stricter = {"pairs": [{"pair": 1, "a": "O05", "b": "O06", "relation": "stricter_level"}]}
        run = {
            ("O05", "bare", 1): green,
            ("O05", "bare", 2): green,
            ("O06", "bare", 1): {"final_text": "Yellow: train as planned."},
            ("O06", "bare", 2): green,
        }
        (row,) = pairs.pair_results(stricter, run)
        self.assertAlmostEqual(row["agreement"], 0.5)
        self.assertIn("mean agreement 0.50 over 1 pair-variants", pairs.report([row]))

    def test_pair_results_skip_missing_and_count_errors(self):
        manifest = {"pairs": [{"pair": 1, "a": "O05", "b": "O06", "relation": "same"}]}
        tr = {"final_text": "Green: train as planned."}
        rows = pairs.pair_results(manifest, {("O05", "bare", 1): tr, ("O05", "instr", 1): tr, ("O06", "bare", 1): tr})
        self.assertEqual([(r["variant"], r["agreement"]) for r in rows], [("bare", 1.0)])
        rows = pairs.pair_results(manifest, {("O05", "bare", 1): tr, ("O06", "bare", 1): {**tr, "error": "api"}})
        self.assertEqual([(r["agreement"], r["errors"]) for r in rows], [(None, 1)])
        self.assertIn("agreement n/a", pairs.report(rows))
        self.assertEqual(pairs.report([]), "no pair has trials of both cases in this run")


if __name__ == "__main__":
    unittest.main()
