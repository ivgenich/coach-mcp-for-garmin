# Own-history backtest

An offline script in the lab, `lab/backtest.py`: it replays the daily status flags over your own stored days
and sets them against what you said in your morning check-ins and against what followed the next day. It also
scores a candidate illness rule against your symptom check-ins. It is a report for you, nothing more: it is
not a server tool, it changes no advice and no rules version, and it never runs on the server (`lab/` is not
in the image).

## What it needs

- The history store (`HISTORY_SEARCH=on`), for the stored days (`history.days`), and some weeks of them.
- The morning check-in (`CHECKIN=on`), for feel, legs and symptoms (`history.checkins`). Without it the report
  has the flags' counts and the next-day HRV only.
- Optional: pain logged with `log_feedback` (by date, or after a plan session).
- Python 3.10 or newer on your computer, and `psql`. Nothing to install: standard library only.

## Running it

Export the four tables as JSON lines, then run the script. Keep both folders outside the repository (the
script refuses an output folder inside it, or inside the main repository when you run it from a worktree, in
any letter case on a disk that ignores case, as macOS's does by default, so your data is never committed):

```
psql "$DATABASE_URL" -At -f lab/backtest_export.sql > ~/backtest/history.jsonl
python3 lab/backtest.py ~/backtest/history.jsonl --out ~/backtest/report
```

With the Docker Compose history setup, run `psql` inside the database container instead (the same file on
stdin). The export only reads: four `SELECT`s, numbers and fixed words only (no pain location, no names).
A table that is not there (check-in never turned on) prints an error and the export goes on; the report then
lists the tables it got. When the database holds more than one Garmin account, pass `--account` with the
start of one fingerprint; a start that matches no account is refused.

The script writes `backtest.md` and `backtest.json` to the `--out` folder and prints one line of counts. The
files are readable by you only (0600; a folder the script creates, 0700), since they hold the dates of your
pain and illness episodes. It never prints a health value, and it sends nothing anywhere.

Its tests use a synthetic athlete only: `python3 -B -m unittest discover -s lab -t lab -p test_backtest.py`
from the repository root (`-p test_illness_backtest.py` for the illness watch backtest below).

## What it counts

**Coverage.** Which stored days could be replayed fully, in part or not at all, and why: no stored row, an
empty day (no watch, not synced), or the input paths that were missing on which dates (for example
`recovery.sleep_hours_prev` the day after a night without sleep data).

**What can be replayed.** `history.days` keeps HRV, the HRV range, resting heart rate and sleep, so five of the
nine daily flags replay: `low_hrv`, `hrv_low_trend`, `high_rhr`, `short_sleep`, `sleep_debt`. Four cannot,
because the numbers they need are not stored per day: `low_readiness` (Training Readiness), `load_spike` and
`load_rising` (the daily ACWR; `history.weeks` keeps one per week), and `recovery_incomplete` (recovery hours and
the day's planned workouts). The day's level is therefore not replayed. The flags come from the server's own
code (`daily_status.evaluate_rules` over the stored numbers, as the history search's own replay
`history_extract.day_flags` does; a lab test checks the two agree on every day), so the thresholds are never
copied.

**Each flag against what followed.** For each replayable flag, and for "any flag": how often it fired on the
days it could run, and the share of days with each outcome when it fired and when it was quiet. The outcomes
(version 1, `OUTCOMES` in the script):

| Outcome | Day | Definition |
|---|---|---|
| `feel_low` | same | check-in feel 1 or 2 (of 5) |
| `legs_heavy_or_sore` | same | check-in legs heavy or sore |
| `symptoms` | same | check-in symptoms `nose_throat` or `chest_fever_aches` |
| `next_feel_low` | next | check-in feel 1 or 2 |
| `next_symptoms` | next | check-in symptoms `nose_throat` or `chest_fever_aches` |
| `next_pain` | next | pain 4 or more (the pain cap's threshold), from the check-in or `log_feedback` |
| `next_hrv_below_avg` | next | overnight HRV below Garmin's 7-day HRV average |

A day counts toward an outcome only when it is known: a check-in field you did not answer is unknown, never
"no". Next-day Training Readiness is not stored, so it is not an outcome. Every share is `k/n` with a Wilson 95%
interval; a cell with fewer than 20 days is marked `*`: too few to read.

**The illness watch.** A candidate rule, version 1, stated once in the script (`ILLNESS_RULE`): an alert on a day
when resting heart rate is 4 bpm or more above, and overnight HRV is 15% or more below, the median of your own
28 days before it (at least 14 of them with a value). It is scored against your symptom check-ins, once for
either symptom group and once for `chest_fever_aches` only (the IOC's "below the neck" group):

- it is scored as an early warning: only days before an illness count. A day inside an episode (from its
  first to its last symptom day) is skipped, so an alert while you already have symptoms is never a hit;
- an alert is a **hit** when symptoms begin in the 3 days after it, and a **false alarm** when they do not (an
  alert whose 3 days after have no symptom answer at all is not scored);
- **false alarms per 100 days**: false alarms per 100 scored days;
- **positive predictive value**, counted two ways, each with its interval: per alert day (hits out of alert
  days), and per **alert run**, where consecutive alert days count as one alert and a run is a hit when any of
  its days is. Three alert days before one cold are then one hit, not three. Compare the per-run value with
  published figures;
- **episodes found**: a run of symptom days (one unknown day between joins it) is found when an alert fell in
  the 3 days before its first day. An episode with none of those 3 days scored (each one not stored, without
  its resting HR or HRV, with fewer than 14 values in the 28 days before it, or inside an earlier episode) is
  **not scorable**: the report counts it in its own column and leaves it out of episodes found, so a short
  history does not read as missed episodes.

The rule runs in this report only. It is not in the daily status and it never alerts anyone.

## What the numbers can and cannot say

- They are counts for one person. They show how often a flag fired and what you reported on flagged and quiet
  days. They do not show that a flag caused anything, and they do not predict injury or illness.
- A flag that disagrees with how you felt is not thereby wrong: the flags read the watch, the check-in reads
  how you feel, and the two can part on a good day after a bad night.
- `next_hrv_below_avg` is close to circular for `low_hrv` and `hrv_low_trend`: those flags fire on a low HRV,
  and HRV carries over from one night to the next, so a low HRV the next day is nearly certain after them. A
  high share there says little about the flags; it is more useful for the sleep and resting-HR flags.
- Small samples: one athlete has few illness days. A hit rate of 1 of 1 has an interval of 21-100%. The
  roadmap's bar for learning anything from check-ins is 150 or more labels; the report says how many you have.
- The window is short: check-ins are kept 90 days, stored days up to a year. Only the overlap is counted.
- For scale on the illness rule: the often-cited wearable study used a Fitbit Sense or Versa 3 and a trained
  neural network over a 5-day window, not a threshold rule. Its positive predictive value was about 4% for
  COVID and 9% for any respiratory infection, with false alarms on about 2% of days
  ([JMIR Formative Research 2024](https://pmc.ncbi.nlm.nih.gov/articles/PMC11292157/)). A threshold rule on
  Garmin numbers has no direct support in the literature, so a high hit rate on a few of your own days says
  little.
- Training data only, not medical advice. An alert-style illness watch in the product would be "ongoing
  monitoring" in the sense of FDA's January 2026 wellness guidance; that is one more reason it stays a report.

## Illness watch backtest

A second offline script, `lab/illness_backtest.py`, for the illness watch on the roadmap: it replays a few
candidate rules over your stored days and counts how often each would have fired, before any of them may go
near the daily status. It reads the same export, writes `illness.md` and `illness.json` to the `--out` folder
(outside the repository and readable by you only, as above) and prints one line of counts. It never prints a health value and sends
nothing anywhere. Nothing in the server, its tools, its rules versions or its advice changes.

```
psql "$DATABASE_URL" -At -f lab/backtest_export.sql | python3 lab/illness_backtest.py - --out ~/backtest/illness
```

With `-` the export goes straight from `psql` into the script, so no copy of your data lands on disk; a file
path works too. `--account` works as above.

**The rules** (version 1, `PARAMS` and `RULES` in the script). Each compares one morning's numbers with your own
baseline: the median of the 28 days before that morning (at least 14 with a value). The baseline never reads
the morning itself or a later day, so a rule only uses what was known that morning. The signals: resting heart
rate 4 bpm or more above its baseline, night breathing rate (`resp_sleep_avg`) 1 breath a minute or more above,
night average SpO2 (`spo2_avg`) 2 points or more below. The margins are choices for this backtest, not values
from a paper.

| Rule | Fires when |
|---|---|
| `rhr_only` | resting HR up (for comparison) |
| `rhr_resp` | resting HR up and breathing rate up |
| `rhr_spo2` | resting HR up and SpO2 down |
| `rhr_resp_or_spo2` | resting HR up, and breathing rate up or SpO2 down |
| `rhr_resp_2d` | `rhr_resp` on 2 mornings in a row (it fires on the second) |
| `rhr_resp_or_spo2_2d` | `rhr_resp_or_spo2` on 2 mornings in a row |

To try other margins or rules, pass `--rules FILE` with a JSON object such as
`{"params": {"rhr_rise_bpm": 5, "lead_days": 2}, "rules": {"mine": {"also": "spo2", "days": 2}}}`. The file's
rules replace the default set, and the report's version then reads `custom`.

**What it counts, per rule:**

- mornings it ran, days and runs it fired (consecutive days are one run), fires per 100 mornings, and the dates;
- mornings it could not run, by reason, with dates: `no_row`, `empty_day`, a signal missing that morning (for
  example `spo2_missing`), or a baseline with too few values (`rhr_baseline_short`). A rule that is already
  settled without the missing signal still runs: resting HR not up means "no", whatever SpO2 says;
- against the symptom check-ins, once for either symptom group and once for `chest_fever_aches` only: illnesses
  (a run of symptom days, as above) **found** when the rule fired on one of the 3 mornings before the first
  symptom day, **missed** when it ran on one of them and stayed quiet, **not scorable** when it could run on none
  of them; the **lead time** of each found illness (days from the first alert to the first symptom day);
- each run of alerts outside an illness is a **hit** when an illness begins in the 3 days after it, a **false
  alarm** when none does and you answered the symptoms question on one of those days, else **unlabelled**;
  the positive predictive value per run, with its interval; fire days while already ill, apart.

**Caveats.** Labels are few: check-ins are kept 90 days and a person has few colds a year, so the rates are
very uncertain and a run on most stored days is unlabelled. Garmin's resting HR for a day can still change after
the morning, and the stored value is the last one fetched, so `rhr` may hold a little of the day after the
morning. Breathing rate and SpO2 need a watch that records them at night. The other caveats above hold too.

A threshold change you decide on after reading the report goes the usual way: see
[Daily status, Calibration](daily-status.md#calibration).
