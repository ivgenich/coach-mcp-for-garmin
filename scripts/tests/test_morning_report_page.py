"""The morning report's page and routine (recipes/claude-ai-morning-report): what they show beside the level. Stdlib only:

    python3 -m unittest discover -s scripts/tests -t scripts/tests -p test_morning_report_page.py -v

The page's own script runs in node on hand-made answers, with a page and a database of a few lines; without node only
the text checks run. A module of its own: nothing else runs the page.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FOLDER = os.path.join(ROOT, "recipes", "claude-ai-morning-report")
sys.path.insert(0, os.path.join(ROOT, "ext"))

from daily_status import consts  # after the path above

DOCTOR = consts.RED_FLAG_REFERRAL_EN
AS_PLANNED = "Train as planned."
NOTE = consts.RED_FLAG_DAY_EN[("pain",)]
SYMPTOMS = consts.SYMPTOM_NOTE_EN.format(date="2026-03-16")
RACE = {"race": "A", "date": "2026-03-18", "days_to": 0, "note_en": consts.RACE_NOTE_EN}

# The least a page and claude.ai's database need for the script to run; it prints the views' HTML.
HARNESS = """
const els = {};
const el = id => els[id] = els[id] || {id, innerHTML: "", textContent: "", hidden: false,
  setAttribute() {}, addEventListener() {}};
globalThis.document = {getElementById: el, querySelector: () => el("tabs"), addEventListener() {}};
globalThis.location = {hash: ""};
const day = JSON.parse(process.env.DAY);
const rows = {days: [day]};
const query = name => ({orderBy: () => query(name), limit: () => query(name),
  onSnapshot: f => f({docs: (rows[name] || []).map(d => ({id: d.date, data: () => d}))})});
const db = {collection: query, doc: () => ({onSnapshot: f => f({exists: false})})};
globalThis.window = {addEventListener() {}, console,
  claude: {use: async name => name === "db" ? db : {isOwner: async () => true}}};
"""


def read(name):
    with open(os.path.join(FOLDER, name), encoding="utf-8") as f:
        return f.read()


def answer(**more):
    return {
        "kind": "daily_status",
        "date": "2026-03-18",
        "level": "green",
        "level_en": "Green",
        "flags": [],
        "missing": [],
        "recommendation": "as_planned",
        "recommendation_en": AS_PLANNED,
        "summary_en": "SUMMARY every rule found nothing.",
        "text": "Level: Green",
        **more,
    }


def cap(advice, name="rest"):
    return {"cap": name, "source": "checkin", "changed": True, "advice_en": advice}


@unittest.skipUnless(shutil.which("node"), "needs node")
class Page(unittest.TestCase):
    def views(self, **more):
        script = re.search(r"<script>(.*)</script>", read("index.html"), re.S).group(1)
        code = (
            HARNESS
            + script
            + '\nsetTimeout(() => console.log(JSON.stringify([els["v-today"], els["v-history"]])), 20);'
        )
        run = subprocess.run(
            ["node", "-"],
            input=code,
            env={**os.environ, "DAY": json.dumps(answer(**more))},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        page = [view["innerHTML"].replace("&#39;", "'").replace("&quot;", '"') for view in json.loads(run.stdout)]
        self.assertIn("Green", page[0])
        return page

    def assertDoctorFirst(self, page, text):
        self.assertIn(text, page)
        self.assertLess(page.index(text), page.index('class="level"'))
        self.assertEqual(re.sub(r"<[^>]*>", "", page).strip().index(text), 0)  # nothing stands above it
        self.assertEqual(page.count(DOCTOR), 1)
        self.assertNotIn(AS_PLANNED, page)
        self.assertNotIn("SUMMARY", page)

    def test_an_ordinary_day_reads_as_before(self):
        today, history = self.views()
        for text in (AS_PLANNED, "SUMMARY", "No flags: every metric is in range."):
            self.assertIn(text, today)
        for text in ("doctor", "Please note"):
            self.assertNotIn(text, today + history)

    def test_a_green_day_on_little_data_does_not_say_every_metric_is_in_range(self):
        today, _ = self.views(rules_checked={"checked": 1, "of": 8, "not_checked": [], "low": True})
        self.assertIn("No flags, but only 1 of 8 rules had their values.", today)
        self.assertNotIn("every metric is in range", today)
        today, _ = self.views(rules_checked={"checked": 7, "of": 8, "low": False})
        self.assertIn("No flags: 7 of 8 rules had their values.", today)
        self.assertNotIn("every metric is in range", today)
        for enough in ({"checked": 8, "of": 8, "low": False}, {"low": True}, None, 5):
            with self.subTest(enough=enough):
                self.assertIn("No flags: every metric is in range.", self.views(rules_checked=enough)[0])

    def test_the_red_flag_note_comes_first(self):
        today, history = self.views(red_flag_note=NOTE)
        self.assertDoctorFirst(today, NOTE)
        self.assertIn("Doctor's check", history)

    def test_a_red_flag_that_could_not_be_checked_is_said(self):
        today, _ = self.views(unchecked_note=consts.UNCHECKED_NOTE_EN, missing=["red_flag_marks"])
        self.assertIn(consts.UNCHECKED_NOTE_EN, today)

    def test_a_rest_cap_with_the_sentence_counts_as_a_red_flag(self):
        # chest symptoms still stored: the server gives the sentence in the cap, not in red_flag_note
        caps = [cap(consts.PAIN_CAP_ADVICE_EN, "no_hard"), cap(consts.CAP_ADVICE_REST_EN)]
        today, _ = self.views(caps=caps, recommendation="rest", recommendation_en="Rest today.")
        self.assertDoctorFirst(today, DOCTOR)
        self.assertNotIn(consts.PAIN_CAP_ADVICE_EN, today)  # no milder advice beside it

    def test_a_red_flag_on_race_day_keeps_the_race_note_below(self):
        today, _ = self.views(red_flag_note=NOTE, race_note=RACE)
        self.assertDoctorFirst(today, NOTE)
        self.assertGreater(today.index(consts.RACE_NOTE_EN), today.index('class="level"'))

    def test_a_softer_cap_and_the_notes_stand_with_the_recommendation(self):
        advice = consts.CAP_ADVICE_NOSE_THROAT_EN
        today, history = self.views(caps=[cap(advice, "easy_only")], symptom_note=SYMPTOMS, race_note=RACE)
        at = [today.index(text) for text in (AS_PLANNED, advice, SYMPTOMS, consts.RACE_NOTE_EN)]
        self.assertEqual(at, sorted(at))
        self.assertNotIn("Doctor's check", history)

    def test_what_is_no_text_is_left_out_and_html_is_escaped(self):
        for odd in (5, [], {}, None, ""):
            with self.subTest(odd=odd):
                today, _ = self.views(red_flag_note=odd, symptom_note=odd, race_note=odd, caps=odd)
                self.assertIn(AS_PLANNED, today)
        today, _ = self.views(symptom_note="<img src=x>", caps=[5, {"advice_en": 5}, cap("<b>x</b>")])
        self.assertIn("&lt;img src=x&gt;", today)
        self.assertNotIn("<b>x", today)


class Texts(unittest.TestCase):
    def test_the_page_and_the_routine_hold_the_servers_sentence(self):
        self.assertIn(json.dumps(DOCTOR), read("index.html"))
        self.assertIn(DOCTOR, " ".join(read("daily-report.md").split()))

    def test_the_routine_stores_a_red_flag_logged_after_the_first_run(self):
        step = " ".join(
            read("daily-report.md").split("2. Read the stored day", 1)[1].split("3. WRITE or", 1)[0].split()
        )
        for text in ("`red_flag_note`", "`caps`", "`symptom_note`", "`race_note`", "whatever `missing` says"):
            self.assertIn(text, step)


if __name__ == "__main__":
    unittest.main()
