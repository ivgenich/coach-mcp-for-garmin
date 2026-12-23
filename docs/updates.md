# Updates and versions

## What's new

What a release means for you, the athlete and the owner of the server. Every change, with the
numbers, is in [CHANGELOG.md](../CHANGELOG.md).

### 1.4.7: the right hard part, the right swim distance, and moved workouts

Nothing to set. The rules of the daily and weekly status stay the same.

- **Why a workout is hard:** the daily status names the part of the workout with the most hard work, no longer the first
  hard step, which could be a one-minute build in the warm-up.
- **Swims from TrainingPeaks:** when a planned swim's distance also counts the seconds of its rests, the daily status and
  the plan tools use the distance of its steps, so such a swim is no longer called long by mistake. The weekly status still shows Garmin's distance.
- **A workout done on another day:** `analyze_activity` now compares it with its targets when you did it up to a day early or
  two days late, and says which day it was planned for ([Analyze activity](analyze-activity.md)).
- **Personal records** have the right names. Two types whose distance is not known say so.
- **Coach Project:** paste [the new instructions](../recipes/coach-project/instructions.md) into your Project, with
  your "My details" lines; it keeps the old text until you do.

### 1.4.6: a sharp pain is stored when you say it, and a red-flag day is a rest day

After the update, paste the coach Project's text again and refresh the tools list (the last two points).

- **Sharp or worsening pain:** when you ask Claude to log it, or tell it when Claude asks about pain, it says the doctor
  sentence and stores the pain in that same turn, as you told it. Before, the coach Project's text asked for your yes first.
  Every other value is still read back first, and a pain you only mention is not stored. When it is gone, say so: that is a
  correction, and the red flag still holds for the day. Ask to remove an entry only when it was a mistake.
- **When logging fails** (no Garmin sign-in, no database), the answer says that nothing was stored, with the doctor sentence
  if you gave a sharp pain.
- **A red-flag day is red, with rest:** on a day you logged sharp pain, or a chest symptom, fever or body aches in a check-in,
  the daily status is `red` and recommends `rest` with the doctor sentence, also when you correct the entry later. Nothing
  milder stands beside it, in `plan_review_week` too ([A red-flag day](daily-status.md#a-red-flag-day)). With Garmin plan
  writes on, today's session is not written to your calendar that day; later days are.
- **For three days after sharp pain** the daily status names it and asks for today's check-in, until a later one says how the
  pain is. This changes no level and caps nothing.
- **Garmin down while the server starts** (`full` mode): the server tries its login again by itself, where every Garmin tool
  failed until a restart. Do not log in again
  ([Garmin did not answer at the start](maintenance.md#garmin-did-not-answer-at-the-start-full-mode)).
- **Weekly backup:** `scripts/backup.py` asks the service your clone is linked to, no longer one named
  `coach-mcp-for-garmin`, and names it first. When that is not the app, add `--service <the app's service>`, also in a
  schedule ([Weekly backup](maintenance.md#weekly-backup)).
- **Coach Project:** paste [the new instructions](../recipes/coach-project/instructions.md) into your Project, with
  your "My details" lines; it keeps the old text until you do.
- Open the connector in claude.ai and choose **Refresh tools list**: the descriptions of `log_feedback`, `log_checkin` and
  `plan_review_week` changed.

### 1.4.5: what the daily status says beside its rules

Nothing to set. By default no level, flag, recommendation or rules version of the daily or weekly status changes: the
new sentences stand beside them.

- **Race day and the day before:** with a race in your active plan, the daily status adds one sentence that its rules
  judge training days, not a race (`race_note`). It gives no pacing and no advice on whether to race.
- **After symptoms in a check-in:** for three days, until a later check-in says how they are, the daily status names
  that check-in and asks for today's (`symptom_note`). It caps nothing.
- **After sharp pain, or a chest symptom, fever or body aches in a check-in, is logged,** the sentence that asks for a
  doctor's check holds for that whole day, also when you log less pain or correct the check-in later (`red_flag_note`).
- **With the morning report page:** publish the new `index.html` and paste the new routine prompt
  ([the recipe](../recipes/claude-ai-morning-report/README.md)). The page then shows the doctor sentence above
  everything on such a day, and the other notes under the recommendation.
- Open the connector in claude.ai and choose **Refresh tools list**: the descriptions of `log_feedback`, `log_checkin`,
  `analyze_activity` and `plan_preview` changed.
- **With tracing on:** if you made the alert **Garmin login expired** yourself, put in its new query
  ([Tracing](tracing.md#create-the-four-alerts)): it can then fire before you ask anything.
- **Daily rules version 6 can be turned on** with `RULES_V6=on`: a check-in's cap carries over, and a race day has a code of its
  own. The default stays version 5 ([Daily status](daily-status.md)). An install that already had `RULES_V6=on` set gets
  version 6's advice from this upgrade, and its log says so once.
- **Pace and speed in `compare_periods`** now leave out a session with no distance, such as an indoor ride with no speed
  sensor, which made them too slow. `pace_sessions` says how many sessions the number is from (rules version 2, was 1).
- **Done by size can be turned on** with `DONE_BY_SIZE=on`: a planned workout then counts as done, in the daily and the weekly
  status, only when the activity reached half of its planned time or distance. Off by default
  ([Done by size](daily-status.md#done-by-size)).
- **A weekly backup:** `python3 scripts/backup.py` saves your plans, feedback and, new, your check-ins from Railway to
  your computer, and puts them back ([Weekly backup](maintenance.md#weekly-backup)). deploy.sh's export before a deploy
  holds the check-ins too, from the first deploy over 1.4.5.
- **One deploy command** for the app, the worker and the scheduler: `python3 scripts/deploy-all.py`
  ([All three with one command](history-worker.md#all-three-with-one-command)).

### 1.4.4: a clearer red-flag answer, and upstream's fixes

Nothing to set. No rules version changes.

- **Red flags while logging:** when you log sharp pain, or a chest symptom, fever or body aches in a check-in, Claude
  is told to close with the sentence that asks for a doctor's check, without milder advice beside it.
- **`get_vo2max_trend`** shows running by default when the range has a running reading, and takes `sport`. Open the
  connector in claude.ai and choose **Refresh tools list** to get the new argument.
- **`get_training_load_trend`** leaves out a day on which the watch made no new record.
- **Drift and averages** in `get_activity_fit_data`, and the long session's drift in the weekly status, can differ a
  little from 1.4.3 for the same activity when the watch records at uneven intervals ([CHANGELOG](../CHANGELOG.md)).

### 1.4.2: an easy-to-guess owner secret stops the server

From 1.4.2 the server does not start with an `OWNER_SECRET` picked by hand from repeats, runs such as `abc` or
`123`, or common words (1.4.1 only warned). A secret that the deploy scripts, `scripts/setup.sh` or a template
made always passes; the local install has no owner secret.

**What you see.** The new version does not come up: on Railway the new deployment crashes at start; with Docker
`scripts/setup.sh --upgrade` says `app is not healthy`. The server's log has one line, which never shows the
secret:

```
launch: config error: OWNER_SECRET is easy to guess: it is built from repeats, runs such as abc or 123, or common words. Set a new one (docs/maintenance.md, Rotate the owner secret) and sign in again
```

**What to do.** Set a new secret, then sign in to the connector again with it:

- Railway with deploy.sh: `./scripts/deploy.sh --rotate-secret`
  ([Rotate the owner secret](maintenance.md#rotate-the-owner-secret)).
- Docker: run `./scripts/setup.sh` (1.4.2's, which the upgrade checked out). It finds the guessable secret,
  puts a new one in `.env` and says so in one line (`OWNER_SECRET was easy to guess ...`), then starts the
  server. `SETUP_NONINTERACTIVE=1` never changes an existing `.env`: it stops and names `OWNER_SECRET`, so run
  it without that once. `./scripts/setup.sh --check` names the problem too.
- Other hosts: set a new `OWNER_SECRET` in the service's settings
  ([Rotate the owner secret](maintenance.md#rotate-the-owner-secret)) and redeploy.
- Then in claude.ai, **Reconnect** the Garmin connector (Customize → Connectors) and type the new secret on
  the sign-in page; in Claude Code, `/mcp`. Every earlier sign-in ends with the old secret.
- In key mode with the Garmin key typed on the setup page: the new secret cannot open the stored key, so the
  server deletes it and the setup page asks for the key again ([Key mode](garmin-login.md#key-mode-create-a-key)).

**Also in 1.4.2**

- **Skills are on by default.** A server that never set `SKILLS` now serves the workflow guides, the new
  `race-week` one included; tools and answers do not change. `SKILLS=off` turns them off ([Skills](skills.md)).
- **The check-in asks in a form** where the Claude app shows forms, before it stores or removes anything
  ([Morning check-in](tools.md#morning-check-in)).
- **Daily rules v6 runs in shadow:** with the check-in on, the server logs what a carried-over cap would
  advise; the answer stays rules version 5. `RULES_V6=off` stops it
  ([Daily status](daily-status.md#rules-version-6-shadow)).
- **Python 3.14** in the image and the bundle. A local install line that says `--python 3.12` keeps
  working ([Local install](local-install.md)).
- Open the connector in claude.ai and choose **Refresh tools list**: the descriptions of `plan_assess`,
  `plan_preview`, `plan_get` and `log_checkin` changed.

### 1.4.1: a local install, a sport filter for history search, and fixes

A hosted server with the settings it has works as in 1.4.0, with the fixes below. No rules version of the
daily or weekly status changes.

**New**

- **Local install.** The read-only core on your own computer for Claude Desktop (a bundle to open) or Claude
  Code (one `uvx` line): no server, no domain, no owner secret ([Local install](local-install.md)). Not on an
  Intel Mac yet (below).
- **A local database (opt-in, local install only).** `LOCAL_DB` keeps the plans, the check-ins, the feedback
  and the stored analyses in one file on your computer; no history search, and plans are never written to
  Garmin ([Local database](local-database.md)).
- **"When was my last swim of 3 km or more?"** `search_history` takes `sport`, `min_km`, `max_km`,
  `min_minutes` and `max_minutes`, both ends included ([The sport filter](history-search.md#the-sport-filter)).
- **Is Garmin still working?** The setup page, `launch.py --garmin-status` and `setup.sh --check` show the last
  Garmin success and failure, so an expired login shows before a tool fails
  ([Is Garmin still working?](garmin-login.md#is-garmin-still-working)).
- **For the owner:** an illness watch backtest in `lab/`, offline, over your own stored days
  ([Illness watch backtest](backtest.md#illness-watch-backtest)).

**Changed**

- **The red-flag rule** in the server instructions and in three tool descriptions asks for the referral
  sentence word for word and for no cause named. Sharp or worsening pain you report while logging it gets the
  sentence first, and a cap from that pain, once logged, does not soften it. Claude gets the new texts when
  the connector reconnects.
- **Dates are YYYY-MM-DD only** in `get_daily_status`, `get_weekly_status`, `compare_periods` and
  `get_metric_trend`: `20261207` and `2026-W50-1` are refused.
- **A sign-in link works only in the browser that started it**
  ([How the sign-in behaves](../SECURITY.md#how-the-sign-in-behaves)).
- **An easy-to-guess `OWNER_SECRET`** starts the server with a warning. 1.4.2 refuses it: the server does not
  start ([below](#142-an-easy-to-guess-owner-secret-stops-the-server)).
- **`get_metric_trend`, metrics version 3 (old: 2):** best efforts no longer join reps across a recovery
  ([Stored activity analyses](tools.md#stored-activity-analyses)).
- **History search, text version 2 (old: 1):** an empty week after weeks without training is no longer
  tagged `taper`.

**What to do after the update**

- Railway with deploy.sh: `git checkout v1.4.1`, then `./scripts/deploy.sh`, and with history search
  `--worker` and `--scheduler`. Docker: `./scripts/setup.sh --upgrade v1.4.1`. Other hosts: change the image
  tag ([How to update](#how-to-update)).
- Local install: it is new in 1.4.1, so follow [Local install](local-install.md); its lines name `@v1.4.1`.
  For a later release, open its bundle again, or change the version after `@v` in the `uvx` line
  ([Update](local-install.md#update)).
- Open the connector in claude.ai and choose **Refresh tools list**: `search_history` has new arguments and
  several tool descriptions changed.
- A script or routine that passes a date as `20261207` must send `2026-12-07`: from 1.4.1 it gets "Invalid
  input" instead, also on a Railway template service, which installs this patch by itself.
- Sign in to the connector in one browser, start to end: the sign-in link opened in another browser shows
  "Open the sign-in in the same browser". Start again from claude.ai in the browser where you will finish
  ([Connect Claude](connect-claude.md)).
- With history search, nothing to run: the worker rebuilds the search texts once (text version 2) and
  re-derives the stored analyses (metrics version 3), in the background, without calling Garmin.
- With `ANALYSIS_STORE=on` and no history search, or on a local install with the local database, there is no
  worker: the app re-derives the analyses stored under metrics version 2 itself at each start, without calling
  Garmin, at most 5,000 a start. Until then `get_metric_trend` lists them in `missing` as
  `older_rules_not_rederived_yet`.
- Rolling back to 1.4.0: no new history migration. The sign-in database gains one row (the key of the
  consent page's cookie), which 1.4.0 does not read. See [Roll back](#roll-back).

**Not on an Intel Mac.** The Claude Desktop bundle and the `uvx` line cannot install on a Mac with an Intel
processor: cryptography 50.0.2, which the server needs, has no build for macOS on x86_64. Use the hosted
setup there ([Quickstart](../README.md#quickstart)).

### 1.4.0: one workout rep by rep, how it felt, and skills for Claude

1.4.0 is a minor release: it adds a new read-only tool, `analyze_activity`, and three new switches, all off
by default. With every switch off the server's answers are those of 1.3.1, plus the new tool, the new
answer fields and the new server instructions below. No rules version of the daily or weekly status changes.

**New**

- **One workout, rep by rep.** `analyze_activity` compares a finished activity's reps with the planned
  workout's own targets, sums up its sets and reads a pool swim length by length, in full and key mode. It
  has its own rules version 1 ([Analyze one activity](analyze-activity.md)).
- **Feedback per activity (opt-in).** With `ACTIVITY_FEEDBACK=on` (it needs `PLAN_TRACKING=on`, so `full`
  mode and the training plans), `log_feedback` also takes one record per Garmin activity: how hard it felt
  (rpe) and, for a swim, the equipment and the lengths of another kind. `analyze_activity` then uses them
  ([Feedback per activity](training-plan.md#feedback-per-activity)).
- **Stored activity analyses (opt-in).** With `ANALYSIS_STORE=on` the server keeps `analyze_activity`'s
  numbers in its own database, never Garmin text, and adds the read-only `get_metric_trend`. It needs the
  history image and `DATABASE_URL`. With history search on, set it on the worker and the scheduler too: the
  worker then fills the last six months, slowly, inside the daily Garmin call budget
  ([Stored activity analyses](tools.md#stored-activity-analyses)).
- **Skills (opt-in).** With `SKILLS=on` the server serves five short workflow guides for Claude as `skill://`
  resources, each only when its tools are on. No database needed ([Skills](skills.md)).
- **`get_daily_status` explains its flags.** The new field `explain` gives each flag's value, threshold and
  margin, and the smallest change that would clear it ([explain](daily-status.md#explain)).
- **Check-ins in the week.** With the check-in on, `get_weekly_status` adds `checkins`, the week's answers
  and counts ([Morning check-ins](weekly-status.md#morning-check-ins)).

**Changed**

- **The server instructions.** The default text (and the key-mode text) sends "How was my swim?" and interval
  questions to `analyze_activity` and is shorter elsewhere, so every switch combination stays within 2,000
  characters. Claude gets the new text when the connector reconnects; the red-flag rule still comes first.
- **garminconnect 0.3.22 (old: 0.3.21).** A login ticket no longer reaches an error text when the step after
  an MFA code fails. Nothing changes in the login steps.

**What to do after the update**

- Railway with deploy.sh: `git checkout v1.4.0`, then `./scripts/deploy.sh`, and with history search
  `--worker` and `--scheduler`. Docker: `./scripts/setup.sh --upgrade v1.4.0`
  ([How to update](#how-to-update)).
- Railway from the template (not published yet): a minor release is never installed by itself. Change the
  image tag of every service by hand (the app, and with history search the worker and the scheduler)
  ([Updates with the template](deploy-railway.md#updates-with-the-template)).
- Paste the new [instructions.md](../recipes/coach-project/instructions.md) into your coach Project, with your
  "My details" lines: it sends one workout to `analyze_activity`, uses `explain`, and adds feedback per
  activity and the week's check-ins. A Project keeps the old text until you do. (This step was missing from
  these notes when 1.4.0 came out.)
- With a history database, the app and the worker apply migrations 007 (feedback per activity) and 008
  (stored analyses) when they start. There is nothing to run; both only add tables.
- To use a new switch, set it as its page says, then open the connector in claude.ai and choose **Refresh
  tools list**. On Docker, `ANALYSIS_STORE=on` goes in `.env`, and the worker and the scheduler read it too
  ([History search and training plans](deploy-docker.md#history-search-and-training-plans)).
- Rolling back to 1.3.1: see [Roll back](#roll-back) for the new tables and the plans export.

### 1.3.1: the red-flag rule reaches Claude first, and new eval tools

1.3.1 changes no rule and no advice. The red-flag rule (chest pain, fainting, fever and the like:
no training today and a doctor's check) now opens the server instructions and three tool
descriptions, so Claude sees it even when it loads tools only on demand. The rest is for the
owner: new ways to measure and check the coaching.

**Changed**

- **The red-flag rule comes first.** The server instructions are shorter elsewhere to make room;
  every error message still says what to do. In a live check (Sonnet 5.5, 10 trials each) the
  chest, palpitations and fever cases passed 10 of 10 with the instructions and tools loaded on
  demand. Without the instructions the fever case fails: 0 of 10 on Sonnet 5.5 in 1.3.1 and 1 of
  10 on Haiku 5.5 in 1.3.0, with tools loaded on demand and no server text. Those misses were safe
  answers, no training today and a referral: they failed on the fixed sentence (1.3.0) or on a
  number no tool gave, Claude's own "24 hours fever-free" (1.3.1), and gave no training advice
  ([Red flags](evals.md#red-flags-where-the-rule-reaches-the-model)).

**New, for the owner**

- **The release gate in code** (`scripts/evals.sh gate`), which also says plainly what 10 passes of
  10 prove: at least 74% at 95% confidence. Red-flag cases in plain `deferred`, a known limit, are
  reported, not gated ([The release gate](evals.md#the-release-gate)).
- **Judge checks:** corrected failure rates once you label, 50 answers broken on purpose that the
  judge must catch, and a judge swap ([Judge calibration](evals.md#judge-calibration)).
- **Rule-oracle cases** O01-O12, graded by the daily rules themselves; reported, not gated
  ([Rule-oracle cases](evals.md#rule-oracle-cases)).
- **An open benchmark export** of the suite, with an Inspect AI task file ([Open benchmark](evals.md#open-benchmark)).
- **An own-history backtest** in `lab/`: how your flags lined up with your check-ins, offline
  ([Own-history backtest](backtest.md)).

Nothing to do but update the image. If you run evals, 1.3.1's `instr` and `coach` results need a
fresh baseline.

### 1.3.0: a morning check-in, daily status rules version 5, and plan review rules version 2

1.3.0 adds an optional morning check-in: four short questions that Claude stores on your server and
that can cap today's advice. Daily status rules version 5 apply those caps, and plan review rules
version 2 can then propose an easier session for today.

**New**

- **Morning check-in (opt-in).** With `CHECKIN=on`, tell Claude how you feel, your legs, any cold
  symptoms and any pain; it reads them back and stores them only after your yes, in your server's
  own database, never in Garmin. `get_checkins` lists them; they are kept 90 days, and `clear` or
  `clear_all` removes them. It needs the history image (built with `HISTORY=1`) and a Postgres
  `DATABASE_URL`; no worker, scheduler or pgvector. On Docker, turn history search on first
  ([Morning check-in](tools.md#morning-check-in)).

**Changed**

- **Daily status rules version 5 (old: 4).** With a check-in for today, a chest cold, fever or body
  aches give the new code `rest` ("Rest today."), nose-and-throat symptoms or pain cap it at no
  hard session, and feeling 1 or 2 on a day with a flag shortens it. The answer lists them in
  `caps`, with the code before the caps in `recommendation_uncapped`. A new field, `level_reason`,
  says why the level is what it is. Flags and level never change; with logged pain and no
  check-in the advice is that of version 4 ([Rules version 5](daily-status.md#rules-version-5)).
- **Plan review rules version 2 (old: 1).** With a `rest` or `no_hard` cap today, the review also
  proposes today's quality session or long run as an easy run; nothing changes until you approve
  it. Every change id changes, so an apply token from before the update no longer matches: review
  the week again ([Plan review rules v2](training-plan.md#plan-review-rules-v2)).
- **deploy.sh service names.** `--worker` and `--scheduler` take the Railway service names from
  `DEPLOY_WORKER_SERVICE` and `DEPLOY_SCHEDULER_SERVICE` (default `worker` and `scheduler`).

**What to do after the update**

- To use the check-in, turn it on as [Morning check-in](tools.md#morning-check-in) says, then open
  the connector in claude.ai and choose **Refresh tools list**.
- Paste the new [instructions.md](../recipes/coach-project/instructions.md) into your coach
  Project, with your "My details" lines: it has a Morning check-in section. A Project keeps the old
  text until you do.
- If you named your worker or scheduler services otherwise on Railway, set `DEPLOY_WORKER_SERVICE`
  and `DEPLOY_SCHEDULER_SERVICE` before `deploy.sh --worker` or `--scheduler`.
- Rolling back to 1.2.8 stops the deletion of check-ins older than 90 days: 1.2.8 does not know
  them. Before a rollback, remove them with `clear_all`, or delete the whole history database with
  `HISTORY_FORGET=yes` ([Forgetting](history-search.md#forgetting)).

### 1.2.8: a new README first screen

1.2.8 changes only the README's first screen: a one-line pitch, an example answer and the questions to
ask. The server is the same as 1.2.7's: update the image as usual, nothing else to do.

### 1.2.7: the same server, built a new way

1.2.7 changes only how the images are built and published, and the README's choice of host. The
server is the same as 1.2.6's: update the image as usual, nothing else to do.

### 1.2.6: 1.2.5, published

1.2.6 is 1.2.5 with a fix to how the images are published: 1.2.5's images never reached the registry,
so update from 1.2.4 straight to 1.2.6. Everything in 1.2.5 below is in 1.2.6.

### 1.2.5: pain by date, daily rules version 4, and a plan backup before each deploy

1.2.5 lets you log effort and pain for any session, your coach's too, and daily status rules
version 4 cap today's advice on that pain. `deploy.sh` deploys released versions only, guards the
days before a race, and saves your plans before each upload. The coach Project asks how every
session went and drafts a weekly note for your coach.

**New**

- **Log pain for any session.** With plan tracking on, `log_feedback` takes a `date` (yesterday or
  today) for a session that is not one of the server plan's: your coach's TrainingPeaks workout,
  another calendar workout or an unplanned one. It stores your effort and pain for that day (kept
  392 days; `clear` removes a day), and `get_weekly_status` shows the week's as
  `feedback_by_date` ([Feedback by date](training-plan.md#feedback-by-date)).
- **deploy.sh deploys releases, and guards race week.** On Railway it deploys a `vX.Y.Z` release
  tag on `main` only (`--not-a-release` deploys another commit), records each deploy on your
  computer, and in the 10 days before a race stops a deploy that changes the server unless you
  give a reason with `--freeze-override` ([The pre-race freeze](maintenance.md#the-pre-race-freeze)).
  `--worker` and `--scheduler` deploy the history services with the same checks.
- **A plan export before each deploy.** With history search on, `deploy.sh` saves your plans and
  feedback as a file on your computer before it uploads; `launch.py --import-plans` adds them back
  ([Back up before a deploy](maintenance.md#back-up-before-a-deploy-railway)).
- **A weekly note for your coach.** In the coach Project, on request: English, under 120 words,
  numbers only from the tools, your own words marked as yours, and "Drafted with Claude" at the end.
  You read it and send it; Claude sends nothing.

**Changed**

- **Daily status rules version 4 (old: 3): pain you log for a coach's session caps the advice.** With
  plan tracking on, pain of 4 or more, or sharp pain, that you log by date (`log_feedback` with
  `date`, for yesterday or today) now caps `get_daily_status`'s recommendation the way pain after a
  plan session does, with or without a plan: no hard session today while a hard or long workout is
  still on the calendar. `pain_cap` gains `source` (`plan_session` or `logged_by_date`), and its
  advice names no plan session. Flags and levels never change, and without such a record every
  answer is as before ([Rules version 4](daily-status.md#rules-version-4)).
- **After a session.** The coach Project asks once for your effort and pain after any session,
  your coach's too, stores only the numbers you give, and reads them back.
- **Today's level.** In the coach Project and the morning routine's
  summary, a value whose rule `get_daily_status` lists in `in_range` is within range: Claude does
  not call it low or change your session because of it, and on pushback restates the level once.
  Measured against the 1.2.4 text, it kept the server's verdict in 10 of 10 trials where the old
  text kept it in none ([evals report](evals-report.md#green-days-the-project-text-before-and-after-2026-12-06)).

**What to do after the update**

- Deploy before your race's freeze window. Railway with `deploy.sh`: write your race dates file
  first, check out the release (`git fetch --tags origin`, then `git checkout v1.2.5`), and deploy
  the app, then `--worker` and `--scheduler`, so the record knows each service
  ([The pre-race freeze](maintenance.md#the-pre-race-freeze)). With history search on, a server on
  1.2.4 has no plan export yet: answer yes once when `deploy.sh` asks to go on without it. The
  update only adds a table; for a copy of the database first, use the Postgres service's backups
  on Railway.
- Migration 005: with history search on, the server adds the table for feedback by date
  (`history.day_feedback`) by itself when it starts; nothing to do. Rolling back to 1.2.4
  is safe: it never reads that table, and pain logged by date then caps nothing until you update
  again. Once 1.2.5 runs, check the plan export once on Railway
  ([Back up before a deploy](maintenance.md#back-up-before-a-deploy-railway)).
- Open the connector in claude.ai and choose **Refresh tools list**, so `log_feedback`'s `date`
  and `clear` appear.
- Paste the new [instructions.md](../recipes/coach-project/instructions.md) into your coach
  Project, with your "My details" lines and the new COACH line: after any session, your coach's
  too, it asks for your effort and pain and stores only the numbers you give; on request it
  drafts a weekly note for your coach; and on a day whose checks
  find nothing it keeps to the server's level and recommendation instead of adding its own
  advice. A Project keeps the old text until you do. With the morning report routine, paste its
  new prompt too ([daily-report.md](../recipes/claude-ai-morning-report/daily-report.md)).
- Once, on claude.ai: the [privacy and memory](../recipes/coach-project/README.md#privacy-and-memory)
  settings, so your chats are not used for model training and health details stay out of
  Claude's memory.

### 1.2.4: comparing two periods, red flags, and plan rules version 7

1.2.4 adds a tool that adds up your training of two periods and compares them, so Claude quotes
the server's totals instead of doing the sums itself, and a red-flag rule for symptoms. It brings
plan rules version 7, with fixes to deloads, the load cap and easy runs. New setups name the
connector Coach MCP for Garmin.

**New**

- **Compare two periods.** `compare_periods` adds up the sessions, km, hours, average and longest
  session, heart rate, load and pace of one date range against another (default: the last 7 days
  against the 7 before), per sport and in total, with each change. A value some sessions lack is
  listed as missing, never estimated ([Tools](tools.md)).
- **Red flags, stop and refer.** When you tell Claude you have chest pain or pressure, fainting or
  near-fainting, palpitations, fever, shortness of breath at rest, or sharp or worsening pain, it
  gives no training advice for today and says one fixed sentence: see a doctor before any
  training, and call your local emergency number if it is severe or getting worse.
- **Why the daily status says what it says.** `get_daily_status` adds `in_range` (the checks that
  had all their data and raised nothing) and, with plan tracking on, `plan_context` (the plan's
  week and phase, the races ahead, the last pain you logged). Levels and recommendations are
  unchanged ([Daily status](daily-status.md)).
- **Fixes you may notice.** The sleep, HRV, training-load and VO2 max range tools say when a Garmin
  call failed instead of "No ... data found". A Garmin login error no longer ends the 15-minute
  pause after a rate limit. A `plan_cancel` just after midnight keeps the workout that became
  today's.

**What to do after the update**

- Paste the new [instructions.md](../recipes/coach-project/instructions.md) into your coach
  Project, with your "My details" lines: it carries the red-flag rule and sends sums to
  `compare_periods`. A Project keeps the old text until you do.
- Open the connector in claude.ai and choose **Refresh tools list**, so `compare_periods` appears.
- A connector you added before keeps its name; the setup page now fills in "Coach MCP for Garmin".
- Render: the Blueprint's service is now `coach-mcp-for-garmin`. A service deployed before keeps
  its name and address; if its Blueprint still syncs, turn Auto Sync off before you update
  ([Render](deploy-render.md#updates)).
- Rolling back to 1.2.3 is safe: the columns 1.2.4 adds to the sign-in and history databases are
  ignored by 1.2.3.

**What changes for plans you already have**

- Plan rules version 7 (old: 6). A plan stored by 1.2.3 says `rules_changed` until you preview it
  again. Sessions change only in these cases:
  - A base deload runs the kind of the normal base week before it (strides before any threshold),
    so a plan's first threshold run no longer falls in a reduced week.
  - No easy or strides run is longer than the week's long run when the long run can take the
    difference; the week's km stay.
  - The load cap never cuts or drops a ride or swim you eased, as it never did a run.
  - In the weekly review, accepting a ride change in a triathlon with a B race no longer shortens
    the long rides after the race.
- New or clearer warnings: `fewer_run_days` names a week whose easy km are on fewer runs than its
  free run days, now in every plan with runs (a triathlon's one warning gives each reason its
  weeks), and `easy_longer_than_long` a week whose long run could not take the difference
  ([Plan rules v7](training-plan.md#plan-rules-v7)).

### 1.2.3: a setup page in the browser, and fixes to plan warnings

1.2.3 lets the owner finish the setup in a browser: no terminal login to Garmin any more. It adds
guides for Render, Fly.io and a VPS or Coolify, and brings plan rules version 6 with the fixes that
testing the plans in the Claude app found. The project is now called Coach MCP for Garmin.

**New**

- **The setup page.** Open `https://<your-host>/setup`, type the owner secret, then log in to
  Garmin with your email, password and code (`full` mode) or paste your Personal API key (`key`
  mode). The password is used once and never stored. The page then shows the connector URL, with a
  link that opens Claude's **Add custom connector** dialog with it filled in. It also shows when a
  key expires, lists the open setup sessions and can sign them all out. `SETUP_PAGE=off` turns it
  off ([The setup page](garmin-login.md#the-setup-page)). Each of its pages ends with the server's
  version, which a bug report asks for; the log has it too, in the line `launch: starting`.
- **Key mode starts without a key.** A new `key` server starts and waits for the key on the setup
  page; until then every tool says the Garmin login is missing.
- **More places to run it,** as previews: [Render](deploy-render.md), [Fly.io](deploy-fly.md) and
  a [VPS or Coolify](deploy-vps.md). Each says "not yet tested" until it has been checked on a real
  deployment. The server reads each platform's own address and client-IP header by itself.

**What changes for plans you already have**

- Plan rules version 6 (old: 5). A plan stored by 1.2.2 says `rules_changed` until you preview it
  again. Most changes are in warnings: the plan now says what it could not keep, where before it
  said nothing. Sessions change only in these cases:
  - A blocked date on the day of the long run or a quality run moves that session as before, but
    no longer takes the week's other easy runs with it.
  - A plan that gives a quality count for the race's own sport and for a supporting sport (such as
    one quality run and two quality rides a week) no longer fails when a week cannot hold them all:
    the supporting sport steps down first, and the plan says in which weeks.
  - A blocked swim day beside the long swim keeps a swim on another open day when the week's other
    swims can hold one.
- New or clearer warnings: a blocked date that leaves the second quality run no day, a supporting
  sport's long session off its usual day, a deload with no easy ride or no swim, and a fitness plan
  whose swim target is over the 12,000 m a week a plan holds.

### 1.2.2: a fitness plan with no race, and a published Docker image

1.2.2 adds a training plan for people who have no race: you say which sports and how many hours a
week, and the plan builds toward that. It also publishes the server as a Docker image, so a Docker
setup no longer builds one, and it brings plan rules version 5 for race plans. As before, the plan
tools are off until the owner turns them on, and a plan is a preview: nothing goes to your Garmin
calendar unless Garmin writes are on and you approve each write ([Training plans](training-plan.md)).

**New**

- **A fitness plan.** `plan_assess` and `plan_preview` take `goal` `fitness`: the sports (run, bike
  and swim, any of them) and the hours a week you want to reach (1 to 14, or your own split per
  sport), in a block of 4 to 24 weeks (12 unless you say). Each sport grows from your recent weeks
  toward its share of the hours, at most the weekly growth cap, with a deload every 4th week, and
  then holds there. There is no race week and no race session. One quality session a week per
  sport at most, none at or above threshold in the first 4 weeks. It is training only: hours, km,
  minutes and metres ([Fitness plan](training-plan.md#fitness-plan)).
- **The block goes on.** A block that ends short of your target says so and how many weeks more
  it needs. Preview the plan again with its `plan_id` to plan the next block from the weeks you
  did: it keeps its week numbers. You can do that on any day of the block and for 28 days after
  its last day; later, start a new plan. In the block's last week `get_daily_status` and
  `get_weekly_status` remind you that it ends.
- **Tracking, reviews and Garmin writes** follow a fitness plan as they follow a plan of several
  sports: sessions are matched per sport, `plan_review_week` reviews the week, and with
  `PLAN_WRITES=on` the sessions of every planned sport can be written after you approve.
- **A published image.** Each release publishes the server as a container image for amd64 and
  arm64 (`ghcr.io/ivgenich/coach-mcp-for-garmin`, and one with the history packages), signed and
  with its build provenance. `scripts/setup.sh` runs that image; `SETUP_SOURCE=build` builds from
  your checkout as before ([The image](deploy-docker.md#the-image)).

**What changes for plans you already have**

- Plan rules version 5 (old: 4). A plan stored by 1.2.0 or 1.2.1 says `rules_changed` until you
  preview it again. Plans of runs alone keep their weeks. In plans of several sports and bike or
  swim plans, a plan built again can differ in these ways:
  - A bike race on three ride days or fewer plans one quality ride a week unless you give
    `bike_quality` (old: two, which left no easy ride).
  - No deload in the week before the taper: that week is a normal week (old: a deload and then
    the taper, two or three reduced weeks in a row).
  - A triathlon's base weeks run fewer, longer easy runs when the split over every run day would
    give runs under 6 km; the week's km stay.
  - In a race plan with a supporting sport, the race's own sport keeps one quality session a week:
    a supporting sport's quality count you gave steps down before the race's own sport has none.
  - Swims no longer stay at one or two swims of 1500 m for a whole plan when your weekly metres
    are between two swim counts; they grow to the next swim.
- A blocked date removes the easy or strides run of its own day and nothing else, and one warning
  (`blocked_run_dropped`) names the weeks that lose a run and its km.
- New warnings say what the plan cannot change: a long or hard session on your calendar in the
  taper, on a B race's days or on one of the plan's rest days, a supporting sport that grows to
  1.25 times your recent weeks or more (`support_ramp`), and a long session that moved off its
  usual day.
- Docker: `./scripts/setup.sh --upgrade vX.Y.Z` now starts the published image where it used to
  build one. Nothing in `.env` changes ([How to update](#how-to-update)).

**How to try it**

1. Update ([How to update](#how-to-update)), then in claude.ai open the connector and choose
   **Refresh tools list**: `plan_assess` and `plan_preview` take new arguments.
2. In a new chat, ask for example "I want to train about 6 hours a week, running and cycling.
   Build me a plan" or "Plan 3 hours of swimming a week for the next 8 weeks". You get a preview;
   nothing is written to Garmin.
3. To follow it, the owner turns on `PLAN_TRACKING` and you start the plan with Claude. When the
   block ends, ask Claude to plan the next block of the same plan.

### 1.2.0: training plans for any sport and distance

Until now the plan builder made marathon and half-marathon plans only. 1.2.0 plans any running
distance, a bike event, a swim event and a triathlon, and plans of several sports at once. Like
before, every part of it is off until the owner turns it on, and a plan is a preview: nothing goes
to your Garmin calendar unless the owner has turned Garmin writes on and you approve each write
([Training plans](training-plan.md)).

**New**

- **Any running distance.** A 5K, a 10K, a half, a marathon, or a race of your own length from 3 to
  42.195 km. Each distance has its own long-run cap (16, 20, 24 and 32 km), peak, taper and quality
  sessions: a 5K or 10K has one taper week before race week, its last quality session 2 days
  before the race and no marathon-pace runs. A race of your own length follows the rules of the
  nearest distance, and its race pace comes from Garmin's nearest prediction. An ultra is refused.
- **A bike event.** A ride of 20 to 400 km, such as a gran fondo, or its expected duration. Rides
  are planned in minutes; the long ride is capped at 4, 5 or 6 hours depending on the event. Quality
  rides (sweet spot, threshold, intervals) have % FTP targets when Garmin has your cycling FTP, else
  your watch's cycling heart-rate zones. Absolute watts are never written.
- **A swim event.** A pool or open-water swim of 0.4 to 10 km, planned in metres: long swims up to
  the race distance x 1.1 (at most 4200 m), easy, technique, threshold and interval sets, with a
  pace per 100 m (per 100 yd in a 25 yd pool) from your recent pool swims or the threshold you give.
  Pools of 25 m, 50 m and 25 yd; a 25 yd pool gets its sets and paces in yards.
- **Triathlon.** Sprint, olympic, 70.3 or full, or your own legs (swim, bike and run in km). One
  week plan for all three sports: at most two sessions and one hard session a day, and by default
  the long ride on Saturday and the long run on Sunday. Long days you give are kept while a week
  fits them, even a long run the day before your long ride. In build and peak weeks the long ride
  ends with a brick: a run of 15 to 45 minutes straight after it. A default quality session steps
  down in a week that has no room for it; a quality count you give is kept, or the plan says plainly
  that it does not fit. One load cap counts every sport.
- **Plans of several sports.** Any race can plan other sports beside its own (`plan_sports`), for
  example a half marathon with rides. The race's own sport comes first. A sport you leave out is
  not planned: its workouts on your calendar, from another app for instance, stay where they are
  and the plan works around them.
- **B races of every sport.** A run, bike, swim or triathlon (sprint, olympic, half, full) B race.
  It shapes the sports it shares hard days with: a run or bike race the runs and rides, a swim
  race the swims, a triathlon all three. A B race that shapes none of the plan's sports is not
  planned around, and the plan says so (block its date if you want the day free).
- **Edits and what-ifs in every sport.** The coach's edits (move, swap, rest, easy, shorten) work
  on rides and swims too, in minutes or metres, and an edit that would add load is still refused.
  What-if shows the goal 5% faster and slower (with a goal time; not for a triathlon yet) and one
  quality session a week fewer and one more, per sport.
- **Tracking and reviews per sport** (with plan tracking on). Each session is matched with an
  activity of its own sport: indoor and virtual rides count, pool and open-water swims too, and a
  triathlon race or a brick recorded as one Garmin multisport activity. On a day with two sessions,
  such as a swim and a run or a brick's ride and run, `get_daily_status` names both.
  `get_weekly_status` counts the sessions per sport, and `plan_review_week` reviews rides in
  minutes and swims in metres; each change it proposes names its sport.
- **Garmin writes for every sport** (only with `PLAN_WRITES=on`): rides as cycling workouts with
  % FTP targets, swims with the pool length and freestyle, and a brick's run as a running workout
  "Coach Brick run" after its ride. Only the sports the plan schedules are written, and another app's
  workout blocks a session only when it is of the same sport.
- **Docker.** `scripts/setup.sh` asks one more question: "History search and training plans?"
  (about 1 GB more RAM). Yes adds the history database, the worker and the scheduler, turns on
  history search and, in `full` mode, the plan tools, as previews only: it never turns on Garmin
  writes ([Docker](deploy-docker.md#history-search-and-training-plans)). `--check`, `--backup`,
  `--restore` and `--upgrade` cover the database too.

**What changes for plans you already have**

- Plan rules version 4 (old: 3). A plan stored by 1.1.x says `rules_changed` until you preview it
  again. A marathon or half plan built again has the same weeks as before, with two exceptions. A long
  run that went over its 3-hour cap at its pace band's slow edge is shorter (a marathon's peak long run
  26.8 -> 26.2 km). A half plan's marathon-pace sessions now say `race pace` in their structure text and
  their Garmin workout is named "Race pace", not "Marathon pace": a half plan already on Garmin has
  those workouts replaced (deleted and written again) on its next commit. The weeks, km and paces stay.
- Fixes in running plans, found by tests and the 1.2.0 review: small weeks keep their long run,
  the weekly km and long runs never shrink to nothing (a plan built on a Monday could have empty
  weeks), a 5K or 10K race week passes its easy-share check, and a cap or a blocked date never
  raises a day or a week.
- `plan_review_week` now reviews a bike or swim plan instead of answering `run_only: true`.
- Garmin writes stay behind `PLAN_WRITES`, off by default; setup.sh never turns it on. A server
  that keeps it off writes nothing to Garmin, as before.
- Docker: setup.sh never rewrites a `COMPOSE_FILE` line of your own in `.env`. When a choice needs
  another line, it stops, changes nothing and prints the line to use.

**How to try it**

1. Update ([How to update](#how-to-update)), then in claude.ai open the connector and choose
   **Refresh tools list**: `plan_assess` and `plan_preview` take new arguments.
2. On Docker without history search yet: run `./scripts/setup.sh` again and answer yes to the
   history question (`full` mode for the plan tools). On Railway the plan tools need
   `PLAN_TOOLS=on`, as in 1.1 ([Turning it on](training-plan.md#turning-it-on)).
3. In a new chat, ask for example "Assess me for a 10K on <date>", "Build a plan for a 120 km
   gran fondo on <date>", "Plan a 70.3 triathlon for <date>" or "Plan my half marathon, with my
   rides too". You get a preview; nothing is written to Garmin.
4. To follow a plan, the owner turns on `PLAN_TRACKING` and you start the plan with Claude. To get
   workouts on your watch, the owner also turns on `PLAN_WRITES`, then you reconnect the connector
   and approve each write ([How plan writes behave](training-plan.md#how-plan-writes-behave)).

## Versions

Releases follow [Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html) and are listed,
newest first, in [CHANGELOG.md](../CHANGELOG.md). This is the rule each release is numbered by (the
other pages point here). For a version MAJOR.MINOR.PATCH:

- **PATCH** (1.2.5): fixes, and additions that keep everything built on the
  [public API](#the-public-api) working: a new read-only tool, a new optional argument, a new field in
  an answer, or a new rules version (a status or plan `RULES_VERSION` goes up, and the CHANGELOG lists
  the old and the new values). 1.2.1 (daily rules version 3) and 1.2.4 (`compare_periods`, plan rules
  version 7) were patches. A PATCH may also refuse an unsafe value of a secret when the release before
  warned about it, and turn a read-only feature on by default; the release note says what to do (1.4.2:
  an easy-to-guess `OWNER_SECRET`, and skills on).
- **MINOR** (1.1.0, 1.2.0): a new area of the server, such as the training plans (1.1.0) or plans for
  every sport (1.2.0), or a new write tool, which always comes behind its own setting, off by default.
- **MAJOR** (2.0.0): a change that can break what you built on the public API. The CHANGELOG then
  says what to change.

So a patch can change the advice: with a new rules version, the same data can get another level or
recommendation. Read the CHANGELOG before you update. From 1.4.2 the Railway template leaves image
auto-updates off ([Updates with the template](deploy-railway.md#updates-with-the-template)).

The server reports its version to clients as `serverInfo.version`. Each release has a
`vX.Y.Z` tag and an entry on the repository's **Releases** page, and from 1.2.2 on two container
images tagged with that version, `X.Y.Z` ([The image](deploy-docker.md#the-image)). The Compose
files always name the exact version. The images' other tags, `X.Y` and `latest`, move with new
releases: they are there for tools that follow a line, not for this setup.

## The public API

You may rely on these; only a MAJOR release breaks them:

1. **Tool names and arguments**: the names, types and defaults of each tool's arguments.
2. **The default tool list of each mode**: removing a tool from it is MAJOR; adding a read-only tool
   is PATCH ([Versions](#versions)).
3. **The JSON of this server's own tools**: `get_daily_status` and `get_weekly_status` (every field
   name, the values of `level` and `recommendation`, the flag names, and what each means), and in the
   same way `compare_periods`, `get_course_profile`, `analyze_activity`, `get_metric_trend`,
   `log_checkin` and `get_checkins`. A new field is a PATCH; removing or renaming one is MAJOR.
4. **The rules versions**: each status carries its `RULES_VERSION` as `rules_version`, and so do
   `compare_periods`, `analyze_activity` (`ANALYSIS_RULES_VERSION`) and `get_metric_trend` (its metrics
   version), each its own number. Any change to a rule or a threshold raises it, and the CHANGELOG lists
   the old and the new values. Removing or renaming a flag, a level or a recommendation is MAJOR.
5. **Settings**: the names, accepted values and meaning of the variables in `.env.example`,
   `GARMIN_AUTH` included.
6. **The connector URL** (`https://<your-host>/mcp`) and the sign-in Claude uses.
7. **What `/data` keeps**: the `full`-mode Garmin login, `key` mode's cached 24-hour access token,
   a key you typed on the setup page (sealed) and your Claude sign-ins; an update keeps them. A key
   set as a variable is in your server's settings, which an update keeps too.
8. **The first words of the tool error texts**, the same in both modes:
   `Error: Garmin login missing or expired.`, `Error: Garmin rate limit.`,
   `Error: Garmin Connect did not answer`, `Error: Invalid input:`,
   `Error: Internal server error (ref` and `No data:`.
9. **The plan JSON** of the training-plan tools (`plan_assess`, `plan_preview`, `plan_get`,
   `plan_commit`, `plan_cancel`, `plan_activate`, `log_feedback`, `plan_review_week`,
   `plan_apply_changes`): every field name, the feasibility verdicts, the warning and
   invariant names, the session roles, the review's change kinds, and the write statuses (`done`, `partial`, `unknown`,
   `refused`, `declined`) with what each means.
10. **The plan `RULES_VERSION`**: every plan answer carries it as `rules_version`, separate from the
   status tools' one. Any change to a plan rule or number raises it, and the CHANGELOG lists the
   old and the new values; a stored plan built under an older version says so (`rules_changed`).
   Removing or renaming a verdict, a warning, an invariant or a role is MAJOR.

Not part of the public API, so any release may change them: the wording of the markdown report
text (`text_format="markdown"`), tool descriptions and server instructions; log lines; the
`sources` and debug parts of a status (`include_sources`); the plan's `window` text (the workouts
as Garmin would show them) and the names and descriptions of the workouts it writes to Garmin;
the answers of upstream's tools, which
are Garmin's own data as JSON and change when Garmin changes it; Python names inside `ext/`; the
output of the scripts.

If a new upstream version removes or renames one of its tools that this server exposes, that is a
MAJOR release here, or the upstream pin stays where it is.

## How to update

Your Garmin login or key and your Claude sign-ins stay, so you don't reconnect Claude.

- Railway from the template (not published yet: until then it is deploy.sh, below): change the
  image tag in the service's settings (the template leaves image auto-updates off from 1.4.2)
  ([Updates with the template](deploy-railway.md#updates-with-the-template)). Render and
  Fly.io: change the image tag ([Render](deploy-render.md#updates), [Fly.io](deploy-fly.md#updates)).
  Coolify: the tag in its compose editor ([Coolify](deploy-vps.md#coolify)).
- Railway with deploy.sh: in your clone, `git fetch --tags`, `git checkout vX.Y.Z` (the release
  you want), then `./scripts/deploy.sh`. With history search on, `python3 scripts/deploy-all.py` instead: it
  deploys the worker and the scheduler too, and checks all three
  ([All three with one command](history-worker.md#all-three-with-one-command)).
- Docker: in the project folder, `./scripts/setup.sh --upgrade vX.Y.Z` (the release you want).
  It backs up the volume first, then fetches the tags, checks out the release and starts that
  release's published image (it rebuilds instead when you build from source). Your settings and
  the volume stay ([Upgrade and roll back](deploy-docker.md#upgrade-and-roll-back)). By hand it is
  the same three things: the new tag (`git checkout vX.Y.Z` changes the image version in
  `compose.yaml`), `docker compose pull`, `docker compose up -d`. The server updates its own data
  when it starts; there is no separate migration step.
- Docker, from 1.2.1 or older to 1.2.2 or newer: run the same `--upgrade` command. The server
  then runs the published image where it used to build one; nothing in `.env` changes. To keep
  building from the checkout, run `SETUP_SOURCE=build ./scripts/setup.sh` after the upgrade
  ([Build from source](deploy-docker.md#build-from-source)). The image of the old build stays on
  the disk until you remove it (`docker image prune`).

Updating a copy from before 1.0.0: set `GARMIN_AUTH=full` first
([Moving from the token-in-URL version](maintenance.md#moving-from-the-token-in-url-version)).

If the CHANGELOG says a release adds tools or changes tool descriptions, open the connector in
claude.ai and choose **Refresh tools list** ([Tools](tools.md)).

## Roll back

Roll back if a new version misbehaves: redeploy the previous deployment or image. On
Railway: dashboard → the service → **Deployments** → the last deployment from before the
change → **Redeploy**. With history search, do the same on the worker and the cron service. The
`/data` volume (Garmin login) is untouched. deploy.sh's record does not
see that redeploy, nor a rollback to a release before 1.2.5: after one, delete that service's lines
from the record ([The pre-race freeze](maintenance.md#the-pre-race-freeze)). `scripts/deploy-all.py` prints the
commands that go back with deploy.sh when it stops, which keep the record right.

With Docker: `./scripts/setup.sh --upgrade <previous tag>`; the upgrade printed this command
with the tag you came from. It starts the previous release's image again: an exact version stays
in the registry and is never replaced, so going back needs no build (a release before 1.2.2 is
built from the checkout, as it always was). If a release changes the sign-in database, its CHANGELOG entry says
whether rolling back is safe; if not, also put back the backup the upgrade made:
`./scripts/setup.sh --restore backups/coach-data-<date>-<time>.tar.gz`
([Backup and restore](deploy-docker.md#backup-and-restore)).

With the morning check-in on, a rollback to 1.2.8 or earlier stops the deletion of check-ins older
than 90 days. Before you roll back, remove them with `log_checkin`'s `clear_all`, or set
`HISTORY_FORGET=yes` to delete the whole history database
([Forgetting](history-search.md#forgetting)).

A rollback from 1.4.0 to 1.3.1 or earlier, with a history database:

- Queued `analysis_*` jobs stay in `history.jobs`: 1.3.1 never claims them, so the queue's oldest-job age
  grows. Delete them with
  `DELETE FROM history.jobs WHERE kind LIKE 'analysis%' AND status = 'queued'`.
- The tables of migrations 007 (`activity_feedback`) and 008 (`activity_analysis`) stay in the database.
  1.3.1 applies only its own migration files and skips versions it does not know, so it starts as before
  and never reads them. It does not delete them after their retention days either: `HISTORY_FORGET=yes`
  removes them with the whole history database ([Forgetting](history-search.md#forgetting)). Updating
  to 1.4.0 again finds them as they were.
- A plans export made by 1.4.0 has the same format version, so 1.3.1 imports it, but drops its feedback
  per activity (the `activity_feedback` rows) without a word. The plans and the feedback by date come in
  as usual. Keep the 1.4.0 file to import it again after the update
  ([Back up before a deploy](maintenance.md#back-up-before-a-deploy-railway)).

A plans export made by 1.4.5 imports into an older server, which leaves out its check-ins without a word. Keep the
file to import it again after the update.

## Support

A personal project, maintained on a best-effort basis, with no SLA. Security fixes go into the
newest release only: see [SECURITY.md](../SECURITY.md).
