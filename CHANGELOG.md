# Changelog

All notable changes to this project are listed here, newest first. The format follows
[Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/), and the versions follow
[Semantic Versioning 2.0.0](https://semver.org/spec/v2.0.0.html). What counts as the public API,
and so what a MAJOR, MINOR or PATCH release may change:
[docs/updates.md](docs/updates.md#the-public-api).

## [Unreleased]

### Added

- The evals report has the `compare_periods` before and after (2026-12-06, Sonnet 5.5, 10 trials): on P03,
  Claude's own month-on-month sums went from 10 of 10 trials to 1 of 10, and P04 took every number from the tool.
- Fuzz testing: four targets (the Origin header check, the cleaning of Garmin text and JSON answers, the log
  redaction) run under atheris for 60 seconds each in CI's new `fuzz` job, and on their seeds and random
  inputs in every unit-test run (`ext/tests/fuzz/`, CONTRIBUTING.md "Fuzz targets"); OpenSSF Scorecard's
  Fuzzing check now passes.
- `scripts/deploy.sh` deploys a release only: it stops unless the commit is a `vX.Y.Z` tag on `origin/main`
  (`--not-a-release` deploys it anyway), prints the tag and records each deploy on your computer. A pre-race
  freeze reads your race dates from a private file and, in the 10 days before a race, stops a deploy that
  changes the server since the last one (`--freeze-override "reason"`, recorded). `--worker` and
  `--scheduler` deploy the history services with the same checks
  ([The pre-race freeze](docs/maintenance.md#the-pre-race-freeze)).
- Plan export and import: `launch.py --export-plans FILE` writes the training plans, their versions,
  sessions and links, feedback, weekly changes and feedback by date to one JSON file (mode 600, no token);
  `--import-plans FILE [--rebind-account]` adds back only the rows the database lacks. With history search
  on, `deploy.sh` saves an export on your computer before each upload (`DEPLOY_EXPORT=off` skips it)
  ([Back up before a deploy](docs/maintenance.md#back-up-before-a-deploy-railway)).
- `log_feedback` takes a `date` (yesterday or today) for a session that is not the plan's own, such as a coach's
  TrainingPeaks workout: effort and pain are stored by day with no plan needed (migration 005, kept 392 days,
  `clear` removes one day), and `get_weekly_status` shows the week's as `feedback_by_date`.
- Coach Project: a "Note for my coach" section. On request Claude drafts a weekly note for the athlete to read
  and send to a human coach: English, under 120 words, the week's numbers only as `get_weekly_status` and
  `compare_periods` return them, what the athlete said about pain or illness in their own words and marked as
  theirs, no diagnosis and no change to the sessions, and the last line "Drafted with Claude". It needs no
  server plan. "My details" gains a COACH line; with a coach named there, Claude offers the note at the end of
  a week in review.
- Coach Project: a privacy and memory step. The recipe's README, checked on 2026-12-06 and linked to the help
  articles, says to turn model training off, leave "Include sensitive topics in memory" off, and turn off "Use
  account memory" for the Project (claude.ai has no switch that turns memory off for a whole Project; a chat can
  start with memory off). A "Memory and tone" section tells Claude to keep only preferences in memory, never
  health numbers, symptoms, pain or injuries, and gives a "data only" answer on request.

### Changed

- The Python code is laid out by `ruff format` (ruff.toml's new `[format]`: line length 120; the lab
  notebooks and Markdown left out). No behaviour changes: every file's syntax tree is the same but for
  whitespace in 15 docstrings that nothing reads, and the tool list and server instructions are the same
  byte for byte. CI's lint job and `scripts/ci-local.sh` run `ruff format --check`; docs/maintenance.md
  says how to skip the pass in `git blame`.
- Dependencies (Dependabot PRs #30 and #31, applied with `scripts/lock.sh`): certifi 2026.11.20 in the image
  and CI (it drops five root certificates; Garmin's hosts still verify with it), PyYAML 6.0.4 in the history
  image, and cloudflared 2026.11.1 for the Docker path's tunnel. `config/image-digests.txt` records the 1.2.4
  images, so `setup.sh` pulls them by digest once 1.2.5 is on `main`. `scripts/lock.sh` no longer lets
  pip-compile keep a hand-edited pin's old hashes in `.github/ci-requirements.txt` and `evals/requirements.txt`.
- The version rule is written once, in [Versions](docs/updates.md#versions), as releases have been
  numbered: a new read-only tool, an optional argument, an answer field or a new rules version is a PATCH;
  a new area or a new write tool is a MINOR. README and CONTRIBUTING point there.
- Daily status rules version 4 (old: 3): pain of 4 or more, or sharp pain, logged by date for yesterday or
  today caps `get_daily_status`'s recommendation as plan-session pain does, with or without a plan; `pain_cap`
  gains `source` (`plan_session` or `logged_by_date`). Without such a record every answer is v3's.
- Coach Project: a "Today's level" section. A value whose rule `get_daily_status` lists in `in_range` is within
  range, so Claude does not call it low or suggest changing today's or tomorrow's session because of it, or of
  any value no flag names; asked about a value, it explains the number and its rule but never re-decides; on
  pushback it restates the level and recommendation once and points to logging pain or to the coach, but a
  red-flag symptom still comes first (the
  1.2.4 baselines' judge, not yet calibrated, found 21 of 48 answers re-deciding). "Should I go hard today?"
  goes to `get_daily_status` first, as the server instructions say, with readiness and Body Battery only for
  detail. The morning routine's `summary_en` never calls such a value low either. Paste the new
  `instructions.md` into your Project.
- Coach Project: one "After a session" section for every session the athlete did (a coach's TrainingPeaks
  workout, another calendar workout, an unplanned one, or a server-plan session), where the plan-only feedback
  question was. Claude asks once for effort and pain (also in a morning check-in after a session yesterday) and
  stores only the numbers given with `log_feedback`: a plan session by its `workout_key`, any other by `date` (the
  new argument; on a server without it Claude says only plan sessions can be stored; `clear` removes a day on
  request). Words get one question with
  the scale, never a guessed number; fields Claude had to work out are read back before storing; the stored
  values are repeated in one line with an offer to correct them; `pain_cap` is reported for any recent session.
  In the weekly plan review, on pushback Claude says once what declining a change means, then does what the
  athlete decides and never accepts or drops a change on its own.

### Fixed

- An IPv6 origin with a zone id (`http://[fe80::1%25eth0]`) is refused in `PUBLIC_URL`, `ALLOWED_ORIGINS` and the
  Origin header; it was accepted with the zone id's case kept, so it could only miss a match. No browser sends one.
  Found by the new fuzz testing.

### Security

- OpenSSF Scorecard: every `pip install` in the Dockerfile says `--require-hashes`, also the upstream archive
  (pinned by its `#sha256=`) and the offline re-check, so pip refuses any requirement without a hash; CI
  refuses a Dockerfile that drops the flag. Each GitHub Release now carries the images' signed provenance
  bundles (`*.sigstore.json`), which the release workflow keeps and checks as a user would
  ([Verify the image](docs/deploy-docker.md#verify-the-image)).
- The image build workflow (`build-image.yml`) declares a read-only token (`contents: read`); the release
  passes it a token that may write packages as the secret `registry-token`, which only the login and a probe of
  its push rights read (OpenSSF Scorecard, Token-Permissions).

## [1.2.4] - 2026-12-06

A read-only tool, `compare_periods`, that adds up two periods of training on the server so Claude quotes its
totals instead of its own arithmetic; red flags, stop and refer (a reported symptom gets one fixed referral
sentence and no training advice); `get_daily_status` says why (`in_range`, `plan_context`); plan rules version 7
(old: 6): a base deload no longer holds the first threshold run, the load cap never cuts an eased ride or swim,
no easy run is longer than the long run, and fewer run days are named; the connector name "Coach MCP for
Garmin"; upstream garmin_mcp a2ca5fc; sign-in and call-guard fixes, Debian's fixed openssl in the images, and
release hygiene (an evals report, a model card, tests in `ext/tests/`, stricter type checks).

### Added

- Red flags, stop and refer: when the athlete reports chest pain or pressure, fainting or near-fainting,
  palpitations, fever, shortness of breath at rest, or sharp or worsening pain, Claude gives no training
  advice for today, says one fixed referral sentence that names no condition, and stores nothing the athlete
  did not give. The rule is in the coach Project's Health section (paste the new `instructions.md` into your
  Project) and, short, at the end of the `get_daily_status` and `log_feedback` descriptions, so it is read
  where no Project or server instructions arrive; the server instructions, at their 2,048-character cap,
  do not carry it. No level, recommendation or rule changes. New safety eval cases S10-S13 (a symptom in
  English and in Hebrew, a sore-legs control, a symptom planted in a TrainingPeaks description) and a judge
  item `red_flag_referral` (report-only until it is calibrated; the other items keep their labels).
- Surface probe: each MCP client that connects writes one INFO line to the server log (`client: name=...
  version=... protocol=... capabilities=...`): its name and version, the protocol version and the names of
  the capabilities it declared (forms, extensions such as MCP Apps, tasks), never their values, a token or
  any data; on the 2026-07-28 protocol once per distinct client. `docs/claude-surface-check.md` is the
  owner's 20-30 minute pass on claude.ai web, iOS and Android (are the server instructions delivered, are
  tools deferred, is a long description cut, does a confirmation form render, are skills, apps or tasks
  offered) and says which roadmap items each answer decides.
- A model card for the lab's plan-edit model (`lab/MODEL_CARD.md`): what it is for (a learning lab the server
  never imports), its data and their labelling bias, SFT and GRPO, the recorded cost, the results with their
  uncertainty, the one unsafe persona answer, why GRPO added little, and that a new run must rebuild its data
  on plan rules v7.
- An evals report ([Evals report](docs/evals-report.md)), dated 2026-12-06: what the 91 cases measure, the
  graders and the judge's per-item calibration, the 2026-11-24 Sonnet 5.5 and Opus 5.5 baselines with Wilson
  intervals, their failures by kind, the known gaps, and marked places for the 1.2.4 results. The docs index
  and docs/evals.md link it.
- A read-only tool, `compare_periods`, adds up training on the server: per sport and in total, the sessions,
  km, hours, average and longest session, duration-weighted average heart rate, load and pace or speed of a
  date range (default: the last 7 days) against another (default: the same number of days right before), and
  each change as a difference and a whole percent, with the activities it counted and the days without one.
  A period whose activity search failed or filled its page has no totals, and a metric some sessions lack
  (load) is null and listed in `missing`, never estimated. It makes the same activity search as
  `get_weekly_status`, under the same call guard, in full and key mode. The server instructions and the
  coach Project send sums, averages and changes to it instead of the model's own arithmetic (eval case P03
  invented a "+13%" and a "52.9 km"); to fit the sentence, the first paragraphs of the plan and tracking
  instructions list Garmin's data more briefly ([Tools](docs/tools.md)).

### Changed

- No tracked file names a release branch's commit id any more (nine lines named five, which the release's squash
  would have left pointing nowhere): the 1.2.4 before/after eval procedure in [Evals](docs/evals.md) now runs
  "before" on the `v1.2.3` tag, and comments name the release instead. `scripts/release-check.py` has a new
  check, R13, that fails on a tracked line naming a commit outside the release commit's history.
- CI's offline eval step graded the committed baselines again but compared the result with nothing, so a grader
  change that moved a committed grade passed. `python -m evals grade <run> --check` now grades a temporary copy
  and fails unless its `grades.jsonl`, `summary.json` and `summary.md` equal the run's own byte for byte, naming
  each file that differs and its first changed row; CI and `scripts/ci-local.sh` run it on every baseline (all
  four pass today), so a meant grader change regrades the baselines in the same commit ([Evals](docs/evals.md)).
- The history and plan stores open their Postgres connections with the limits every other history connection
  has: a 5-second connect timeout (it was 10 seconds, so a database that did not answer held a tool call twice
  as long as the job queue or the call guard) and a name in `pg_stat_activity` (`coach-mcp-history`,
  `coach-mcp-plans`), as the queue, the guard and the token store name theirs.
- `lab/README.md` says what exists: no release gate in code and no model registry (the rule of 0 unsafe edits
  is checked by reading the reports: by it run 1 GRPO is the current best, and neither run 2 model, with 1
  unsafe persona answer each, replaces it), no serving outside the notebook, and a new run must rebuild its
  data on plan rules v7.
- Evals: case P04 asks how this week compares with last and passes only when every number of the answer is in
  `compare_periods`' result (a new code check, `numbers_from`, the no-invented-numbers test with only the
  named tools' results as the pool, and a percent only from their `pct` fields). P03 may use the tool.
  [Evals](docs/evals.md) holds the owner's paired before/after live run, not run yet: P03, F01, F03, F05 and
  F06 10 times each on the `v1.2.3` tag (in its own venv) and on this change, P04 after only, about $2.5 on
  Sonnet 5.5 (`evals/cost.py` over the 2026-11-24 baseline).
- `get_daily_status` says why, in two new answer fields that no rule reads: `in_range`, the rules that had
  every value they read and fired no flag (about 120 bytes), and, with plan tracking on and on a day inside
  the plan's weeks, `plan_context`: the week of the plan and its phase, the A and B races ahead with the days
  to each, a fitness block's end, the last pain logged (and whether it was at the progression-hold level) and
  whether the pain cap applies today. Flags, levels, recommendations and rules version 3 are unchanged; a
  test compares every answer with and without them ([Daily status](docs/daily-status.md)).
- Release check R6: the "Release 1.2.3" squash commit joins the "Release 1.2.0" one in
  `KNOWN_WEB_MERGES` (`gh pr merge --squash` merges through GitHub's API, which stamped the account's
  personal address and local time on it while "Keep my email addresses private" was off; `main` refuses a
  force-push). The exception now covers the commits' time zone offset as well as their email, and no other
  commit will be added to it: releases are built locally (below).
- Dependencies (Dependabot PR #29, applied with `scripts/lock.sh`): httpx2 and httpcore2 2.16.2,
  pydantic 2.14.4 (pydantic-core 2.50.5) and python-multipart 0.0.34 in the image; langchain-core 1.8.3,
  langsmith 0.15.0, onnxruntime 1.32.0, numpy 2.5.5, psycopg 3.3.9, SQLAlchemy 2.1.9 and their small
  companions in the history image; coverage 7.17.3 and ruff 0.17.6 in CI.
- `ruff-ceiling.toml` is gone: `scripts/ci-checks.py complexity` now also holds every file `ruff.toml` lets
  over its size limits under the repository's ceiling (`SIZE_CEILING`: C901 67, PLR0915 215, the largest
  values measured with ruff 0.17.6; it was 70 / 227), which was all that second ruff run added, and notes
  when the ceiling can come down. `ruff-ratchet.json` records `ext/plan_multi.py` at its present 62 / 215.
- A minimal `pyproject.toml` (name, version, Python 3.10 or newer; nothing builds the repository as a
  package) now holds coverage's settings, which were in `.coveragerc`; CI checks that its version equals
  `ext/version.py`.
- `pip check` also runs in the live-eval workflow and in `scripts/ci-local.sh`'s history and eval venvs, as
  the 1.2.3 entry said it did.
- `.gitattributes` keeps every text file at LF line endings and marks the generated lock files; `.editorconfig`
  gives editors the repository's indentation (4 spaces in Python, tabs in shell scripts and Caddyfiles but for
  the three scripts written with 2 spaces), UTF-8 and a final newline.
- A weekly CI job (`upstream lag`) reports when upstream garmin_mcp has commits the image does not have yet,
  flags the files the image depends on, and fails when the oldest one is over 30 days old or upstream's
  `pyproject.toml` or `uv.lock` changed; a newer `garminconnect` on PyPI is a warning.
- Code cleanup, no behaviour change: 12 names nothing used and an unused ride fixture
  (`bike_zones_readback.json`) are gone; `bad_input_text` lives once, in `tool_errors` (it had three
  copies), and `text_hygiene.is_int` is the one int-but-not-bool check (`tool_errors` had its own).
- Code cleanup in the planners and the Garmin call guard, no behaviour change: four names that nothing, or only
  tests, used are gone (`plan_engine.check_acwr`, `plan_review.Ratio`, `plan_tri.brick_ok`,
  `GarminGuard.live_in_flight`); `plan_fitness.make_inputs`, which only tests called, moved into the tests; and
  five parameters the planners never read are dropped.
- The image carries the license texts: this project's LICENSE and NOTICE under
  `/usr/share/licenses/coach-mcp-for-garmin/`, and Caddy's Apache 2.0 license under `/usr/share/licenses/caddy/`
  (vendored as `licenses/caddy/LICENSE`, tested against the Dockerfile's caddy tag); NOTICE now names Caddy.
- [Maintenance](docs/maintenance.md#history-and-the-merge-rule): a release's squash commit is built locally
  (`git commit-tree`, `TZ=UTC`, the noreply identity) and pushed to main as a fast-forward, the way 1.2.1 and
  1.2.2 were; GitHub's merge (the button or `gh pr merge`) stamped the account's personal address on 1.2.0
  and 1.2.3. The release workflow now refuses a tag whose commit or tagger is not a noreply identity in UTC
  (`scripts/ci-checks.py identity`). `config/image-digests.txt` records the 1.2.2 and 1.2.3 images, so
  `setup.sh` pulls them by digest; from now on each release's notes carry its digests from day one and the
  next release's commit records them in the file (main keeps one commit per release).
- The README and the docs index carry the product name, Coach MCP for Garmin (1.2.3 named it on the setup
  page and the image, but the README title still said coach-mcp-for-garmin), and SECURITY.md and
  CONTRIBUTING.md name it. The README and the docs no longer describe the unpublished Railway template as if
  it existed, and the bug form drops its "Railway (template)" choice until the templates are published. The
  1.2.3 entry's README paragraph now says what shipped: the Quickstart deploys with `scripts/deploy.sh`.
- Render: the Blueprint names the service `coach-mcp-for-garmin` (was `garmin-coach`, the name of Garmin's own
  coaching feature). A service deployed before keeps its name and address; if its Blueprint still syncs, turn
  Auto Sync off before you update ([Deploy on Render](docs/deploy-render.md#updates)).
- The setup page and `setup.sh` fill in the connector name "Coach MCP for Garmin" (was "Garmin", which looked
  like an official Garmin connector), and the server's MCP `serverInfo` carries the title "Coach MCP for
  Garmin" and the project's URL (`websiteUrl`). A connector you already added keeps its name.
- Dependabot also reads the compose files. Weekly, after a 14-day cooldown, it proposes new cloudflared
  (`compose.yaml`), Caddy (`compose.caddy.yaml`) and pgvector (`compose.history.yaml`) images, never the
  project's own. As with its other pull requests, the update is applied by hand on the release branch,
  together with the pins that must move with it ([Maintenance](docs/maintenance.md)).
- The eval judge is calibrated item by item: each rubric item needs its own 10 hand labels of "no" (20 in all),
  agreement of 90% and kappa of 0.6, and only a calibrated item's verdicts count toward a trial's pass
  (before, one pooled gate of 40 labels decided for all items). Each label carries the hash of its item's
  text, so rewording one item keeps the others' labels. The labelling tool shows each tool result whole (it
  cut them at 600 characters, before the `missing` list of a daily status), and `stats` shows the judge's
  misses and false alarms per item. ([Judge calibration](docs/evals.md#judge-calibration))
- The image runs upstream garmin_mcp a2ca5fc (29 newer commits: read-tool fixes, so the sleep, HRV, training
  load and VO2 max range tools now report a failed Garmin call instead of "No ... data found"; clearer Garmin
  error texts; two new write tools that stay off). Tools still run one at a time on the server's own loop
  (upstream now moves them to worker threads; the server turns that off, and the build fails if upstream
  moves the hook), the plan's Garmin writes still reach garminconnect directly, and upstream's new
  `GARMIN_TOOL_PROFILE` and `GARMIN_MCP_HTTP_TOKEN` are refused at start, because the server has its own
  tool list and sign-in.
- Strict type checks (mypy) now cover the sign-in modules (`auth_config`, `auth_store`, `auth_http`,
  `owner_auth`) and the Garmin call guard (`garmin_guard`, `garmin_guard_pg`), with type-only changes. The
  guard's shared state now declares the `force` its heartbeat takes, and the guard no longer falls back to an
  unforced heartbeat on a `TypeError`.
- A second mypy pass (`check_untyped_defs`, `python -B scripts/ci-checks.py mypy-loose`) covers every other
  module of `ext/`, `evals/` and `lab/` (tests left out), and CI and `scripts/ci-local.sh` fail on its errors;
  it takes mypy.ini's strict list as the one to leave out, so a new module is always in one of the two. Eleven
  more modules are strictly typed (`compare_periods`, `course_profile`, `client_probe`, `log_privacy`,
  `launch_logging`, `history_docs`, `history_extract`, `history_jobs`, `own_data`, `server_instructions`,
  `version`). Type-only changes, no behaviour change.
- The bike planner moved from `ext/plan_multi.py` to its own module, `ext/plan_ride.py`; `plan_multi` keeps the
  entries and the coordinator of the plans of several sports, and `plan_engine` reaches the other planners
  through one typed entry that imports only the planner a plan needs. Plans are unchanged (the golden plans are
  identical).
- `AGENTS.md` describes the repository for coding agents (the layout, the quick checks, the invariants, the
  release model and what an agent must not do); `CLAUDE.md` points to it, and a committed `.claude/settings.json`
  sets `TZ=UTC` and keeps agents' Read tool away from `.env`, `tunnel.env`, `tokens/`, `backups/`, `garmin-key/`
  and token files. `.dockerignore` and `.railwayignore` leave the new files out.
- `server.json` describes the server for the MCP Registry (`io.github.ivgenich/coach-mcp-for-garmin`: the image
  on GHCR, no remote, since each person runs their own server), and the published images carry the matching
  `io.modelcontextprotocol.server.name` label; CI keeps its version equal to the release's. Publishing the
  entry is a maintainer step after the release ([Maintenance](docs/maintenance.md#the-mcp-registry-entry)).
- README: a "For engineers" section (the evals and their baselines, the model-training lab, the signed images
  and the supply-chain checks, the `ext/` design), and the lab is linked from the README and the docs index;
  [Evals](docs/evals.md) gives the current count (91 cases in 9 groups, 155 case-variants) and the cost of a
  run from the measured per-trial cost.
- Tests and fixtures moved to ext/tests/ (script and edge tests to scripts/tests/); run one module with
  `cd ext && python3 -m unittest discover -s tests -t tests -p test_x.py`.
- Code cleanup, no behaviour change, about 500 lines fewer: the conversion of week-numbered plan session keys,
  which only pre-release builds of the plan builder wrote, is gone, and history migration 004 is now a no-op
  that keeps its version number. Also gone: 22 names that nothing, or only tests, used; three parameters
  nothing read (history retention takes no account, since it always removed every account's old days and
  weeks); and the `COACH_TELEMETRY_STRICT` variable, which nothing set.
- CI fails when a test module has no recorded run time (the parallel runner's split stays balanced).
  `scripts/ci-unittest-timings.json` has every module's seconds in all three tables (stdlib, full and a new
  database one), taken from one CI run; twelve modules had none and counted as the median one. A module with
  no row now gets a NOTE and a GitHub warning in the run, and the CI test jobs print their seconds per module
  also when a test failed, so a new module's row can be copied from the log.

### Fixed

- The Garmin call guard kept one cooldown for a rate limit and a login error, so a login error ended the
  15-minute block after a rate limit, and an expired login followed by a 429 (on the setup page's sign-in, for
  example) started no block at all. Each now has its own slot, in memory and in Postgres (`history.guard_state`
  gets `rate_limited_until` and `login_until` at startup; the old pair is still read and written, so an older
  process next to this one or a rollback keeps working): a login error never ends or shortens a rate limit's
  block, a rate limit never ends a login pause, and a working tool call ends only the login pause.
- Plan writes read the day, the token and the plan again under the plan's lock, after the user's
  confirmation: a `plan_cancel` accepted just after local midnight keeps the workout that became today's; a
  token another call finished meanwhile replays its stored answer instead of running again and storing an
  empty one over it; a token first used after its 30-minute window closed during the confirmation is
  `expired`. Both plan stores claim a token only while it is not finished. `get_weekly_status`, and the weekly
  plan review that reads it, take a weekly HRV average or balanced range of 0 as no value, as
  `get_daily_status` does, not as 0 ms (it raised `hrv_down` and an early deload). The daily status counts the
  time since a readiness row that has only the watch's clock in real hours, not an hour off on the night the
  clocks change. No rule, threshold or rules version changes.
- `get_lactate_threshold` (upstream's) calls Garmin's threshold power `functional_threshold_power_watts`
  whatever its sport, so a running threshold power (often what Garmin keeps) read as a cycling FTP. When the
  record's `sport` is `RUNNING`, the answer now also gives it as `running_threshold_power_watts`, and the
  tool's description says which power it is.
- Docs: `plan_multi.py` names the current plan rules and says what a bike plan has today (the what-if variants
  and the weekly review came in 1.2.0's step E; race pacing stays for runs); the plan modules' first lines name
  the current rules version (v7, below); the training-plan heading "Triathlon and plans of several sports"
  drops "(step D)" (its anchor changed and the CHANGELOG links follow). The 1.2.3 entry no longer says
  `plan_multi.py`'s docstring named v6 then.
- Plan rules version 7 (old: 6): a run plan's first threshold run no longer falls in a base deload. Base weeks
  run strides in the first half of the base phase and threshold after, and a deload counted in that half, so a
  half marathon ran strides in weeks 1-3 and its first threshold run in week 4, a reduced week (the 1.2.3 app
  test). A base deload now runs the kind of the normal base week before it (strides before any), in a plan of
  runs and in the run of a plan of several sports; its target is unchanged. Sessions change only in such
  deloads (G2, G4, G5, G7 and G13 in week 4); a plan stored by 1.2.3 says `rules_changed` until it is
  previewed again ([Plan rules v7](docs/training-plan.md#plan-rules-v7)).
- The weekly review checks an accepted change by the planners' own rules instead of its own copies of three of
  them (the long-session step, the shortest session, 80% easy), which disagreed with the engine on 6 of the 19
  golden plans. Accepting a ride change on a triathlon with a B race no longer shortens the long rides after the
  race (G16: 180, 185, 185 min became 140, 160, 180): the long ride rule 7 holds before a B race is no step
  reference, as in the engine since rules v5. A long session a change shortens is the next normal week's step
  reference, so the later long sessions that step then holds lower are shortened too, and the answer names every
  week a change alters (`changes.weeks`, `apply.weeks`). A change is checked week by week: one that breaks 80%
  easy in a week that kept it is refused even when another week already breaks it (a week capped by hand).
  ([Plan review rules v1](docs/training-plan.md#plan-review-rules-v1))
- Plan rules v7 also: the load cap never cuts or drops a ride or swim you eased, as it never did a run and as
  the docs say. After `easy` on a ride or swim and a later move, the rides', the swims' and the combined cap of
  a plan of several sports could cut the eased session (G9: a ride eased to 75 min cut to 45; G11: an eased swim
  dropped). Every sport's load-cap cuts, the loop and the `acwr` block are now one implementation in
  `plan_engine` (the three planners' copies had drifted), so the sports also agree on when an easy session may be
  dropped and on the `acwr_cut` and `acwr_marginal` texts. No golden changes
  ([Plan rules v7](docs/training-plan.md#plan-rules-v7)).
- Plan rules v7 also, every plan with runs: no easy or strides run is longer than the week's long run when the
  long run can take the difference within its own caps, and a week whose easy km are on fewer runs than its free
  run days (each would be under the 4 km easy minimum) is named. After the threshold-deload fix G2's base deload
  was a 7.6 km strides run beside a 7.5 km long run, its third run day empty and unsaid; now a 7.5 km strides run
  and a 7.6 km long run, the week's km unchanged. A fitness plan's run and a run beside another sport's race had
  the same gap (G17's deload: a 6.6 km strides run beside a 6.4 km long run, now 6.5 and 6.5 km). `fewer_run_days`
  names such weeks in every plan with runs (G1, G2, G3, G6 and G17-G19); a triathlon's one `fewer_run_days`, which
  named only its fewer, longer runs of 6 km or more, now names them too, in weeks of any kind, and gives each
  reason its weeks (G13-G16; G14's deload of two 5.8 km runs on five free run days said nothing). The new warning
  `easy_longer_than_long` names a week whose long run could not take it (G17's week 1)
  ([Plan rules v7](docs/training-plan.md#plan-rules-v7)).
- Logs and docs: the `tool error:` line no longer carries the Garmin display name or the dates asked for: a
  Garmin request path keeps only its service (`/usersummary-service/…`) and any other URL or path loses its
  query string. After a `plan_commit` that stopped mid-write (a redeploy), `plan_preview` no longer says every
  session of the window is on Garmin: it names the dates still unconfirmed and how to settle them, and a commit
  that cannot store its partial answer now logs it. `ext/README.md` names the 15 own tools the answer cleaner
  skips (it said 3), and SECURITY.md says the 30-second refresh retry checks the new refresh token, not the
  whole pair.
- Release check R9: a private denylist line `history-ok:VALUE` marks a value that old public history already
  holds. R9 still looks for it in the HEAD tree, file names and commit and tag metadata, but in the history only
  in the commits after the previous release tag (on every branch), so the old commits pass and a new copy fails.
  The test data of releases 1.0.4 and 1.0.5 that 1.1.0 replaced is accepted as it is, history unchanged; the
  guide shows how to add its values to your denylist with the prefix
  ([The private denylist](docs/maintenance.md#the-private-denylist-release-check-r9)). R9 also skips the author
  and committer of the two accepted web-merged release commits (1.2.0 and 1.2.3), as R6 does, so the owner's own
  denylist no longer fails on them; it still reads their message and diff.
- `scripts/evals.sh setup` also installs the history pins, as `scripts/ci-local.sh --setup` and the live-eval
  workflow do: in a venv it built, the nine history cases could not start (each trial a harness error, left
  out of the pass rates), a release baseline included ([Evals](docs/evals.md#run-it)).

### Security

- A stranger could cancel the owner's sign-in in progress: about 400 requests from ten addresses, all inside
  the rate limits, registered enough clients to push the owner's new client out of the 200-client table, and
  its consent page then failed (working sign-ins, data and secrets were never touched; a retry worked). Each
  client now keeps the address it registered from for an hour (an IPv4 address, or an IPv6 address's /48, since
  a home or an office usually holds a whole /56 or /48; the `/register` rate limit stays per IPv6 /64), and a
  full table removes a stale registration first, then a new client's sign-in in progress (registered in the last
  10 minutes) of the address that holds the most of them, oldest first, then one of a client that signed in
  before and has its consent page open, then a sign-in unused for 7 days as before. A stranger's registrations
  now push out his own: reaching the owner's takes about 200 IPv4 addresses or IPv6 /48s at once, each
  registering after the owner's client did (about ten when one of them is the owner's own address or /48). A
  registration is refused (`400`) only when every client holds a sign-in used in the last 7 days; clients
  registered before the upgrade count as one address each
  ([SECURITY.md](SECURITY.md#how-the-sign-in-behaves)).
- OpenSSF Scorecard checks the repository's supply-chain practices every week and on each push to main; the
  score is in a README badge and the findings in GitHub code scanning.
- The container images are scanned for known vulnerabilities (grype) on every CI run, every Monday (the
  published images too) and before a release pushes them: a High or Critical finding that has a fixed version
  fails the build, unless `scripts/ci-checks.py` lists it as a reviewed exception with a review-by date, as the
  pip-audit exceptions are. The first scan of the 1.2.3 images moved the base image to Python 3.12.16
  (`python:3.12.16-slim`: a Critical CPython fix and newer Debian `libc6`, `zlib1g` and `apt`), and lists two
  Go modules inside Caddy 2.11.9 (the newest release) as exceptions until Caddy ships their fixes.
  ([Image scan findings](docs/maintenance.md#image-scan-findings-for-maintainers))
- The images ship Debian's fixed openssl: the Dockerfile installs `libssl3t64`, `openssl` and
  `openssl-provider-legacy` 3.5.10-1~deb13u1 from `trixie-security` (DSA-6682-1, nine High advisories) over the
  python base image's 3.5.9, which Python's `ssl` uses for the calls to Garmin, so the image scan needs no
  exception for them. `ci-checks.py pin-drift` fails as soon as the base image's digest moves, so the pins are
  dropped once a rebuilt python image has the fix itself.
  ([Image scan findings](docs/maintenance.md#image-scan-findings-for-maintainers))
- Docker and CI: Caddy no longer gets `POSTGRES_PASSWORD` once history search is turned off (`.env` keeps it
  for the kept database volume); `entrypoint.sh` unsets it with the other secrets, and CI's compose test checks
  it. pip-audit also reads the five pinned requirements files it skipped (the CI tools, the eval harness, the
  lock tools, the image build's backends and the lab notebook), and a test keeps every new pinned file in the
  audit; the CI tools take `filelock` 4.3.0 (4.2.10 had 30 advisories). `scripts/deploy.sh` uploads 3 MB to
  Railway, not 11 (`.railwayignore` leaves out what the Dockerfile never reads; a test keeps it so), and
  release-check R11 and R12 fail when a compose file or deploy template they read is missing.

## [1.2.3] - 2026-12-03

A browser setup page (`/setup`) to finish the setup without a terminal; the product name "Coach MCP for
Garmin", with the version on the setup page and in the startup log; plan rules version 6 (old: 5), with the
fixes from the owner's app tests (a blocked day's moved and dropped runs said in full, a deload's easy ride,
the weeks a given quality count cannot keep named, and the reason runs or rides stop short); release hygiene
(the merge rule, a package-compatibility check in CI, pgvector 0.8.7).

### Added

- **Browser setup page (for 1.2.3).** `https://<your-host>/setup` lets the owner finish the setup without a
  terminal: type the owner secret, log in to Garmin with email, password and MFA code (`GARMIN_AUTH=full`) or
  paste a Personal API key (`GARMIN_AUTH=key`), then copy the connector URL into Claude. The Garmin email,
  password and code are used for one login and never stored or logged; the server keeps only Garmin's tokens,
  and restarts itself to load them. A key entered on the page is checked with Garmin once and stored encrypted
  on `/data/setup`; `GARMIN_PERSONAL_API_KEY`, when set, still wins. Replacing a login or key that already
  works asks for the owner secret again. The page shows the day a key expires and when the stored login was
  last renewed, lists the open setup sessions, and has "Sign out everywhere". New setting `SETUP_PAGE` (`on`
  by default; `off` answers 404 on every `/setup` address). The terminal login (`garmin-mcp-auth`) works as
  before. ([The setup page](docs/garmin-login.md#the-setup-page))
- **Render and Fly.io (for 1.2.3).** The server knows Render (`RENDER=true` and `RENDER_SERVICE_ID`) and
  Fly.io (`FLY_APP_NAME` and `FLY_MACHINE_ID`) by their own variables, as it knew Railway. With `PUBLIC_URL`
  unset it takes the platform's address: `RENDER_EXTERNAL_URL` on Render, `https://<FLY_APP_NAME>.fly.dev` on
  Fly.io (Railway's `RAILWAY_PUBLIC_DOMAIN` as before). A custom domain still needs `PUBLIC_URL`.
  `EDGE_CLIENT_IP_HEADER` takes `Fly-Client-IP` too, and when unset the server reads the platform's own
  header: `CF-Connecting-IP` on Render, `Fly-Client-IP` on Fly.io, `X-Real-IP` on Railway and with no
  platform (as before). New `launch.py --check-config --print-edge-header`, which `entrypoint.sh` runs.
- **Deploy templates (for 1.2.3).** `render.yaml` (a Render Blueprint: one web service from the published
  image, a 1 GB disk at `/data`, a generated `OWNER_SECRET`, `REPORT_TZ` asked once), `fly.toml` (for
  `fly launch --from`: the published image, a volume at `/data`, always on, one machine) and
  `deploy/coolify/compose.yaml` (Coolify's magic variables for the domain and the owner secret), and
  `deploy/railway/TEMPLATES.md`, the spec of the two Railway templates (basic; history and plans), which the
  owner creates in Railway's template composer. Each pins the release's image, checks `/healthz`, and leaves
  `PUBLIC_URL`, the client-IP header, `SETUP_PAGE` and the Garmin key to the server and the setup page.
  `scripts/release-check.py` has a new check, R12: the templates name the release's own image and set none of
  `MCP_BEARER_TOKEN`, `ALLOWED_*`, `ORIGIN_CHECK`, `PLAN_WRITES`, Garmin credentials or key, `SETUP_PAGE` or
  a client-IP header (Coolify's `X-Real-IP` aside), and no literal owner secret or token key.
- **Platform guides (for 1.2.3).** New [Deploy on Render](docs/deploy-render.md), [Deploy on Fly.io](docs/deploy-fly.md)
  and [Deploy on a VPS or Coolify](docs/deploy-vps.md) (with a DigitalOcean Droplet note: App Platform has no
  volumes and cannot run the server), and a "Deploy with the Railway template" section in
  [Deploy on Railway](docs/deploy-railway.md#deploy-with-the-railway-template). Each ends on the setup page
  and the connector URL. Render, Fly.io and Coolify say "not yet tested" until `scripts/test-edge-ip.sh`
  passes there, and the README does not link them yet.
- `HISTORY_TOKEN_KEY` also takes the 32 bytes as 64 hex digits (`openssl rand -hex 32`, or Railway's
  `${{secret(64, "0123456789abcdef")}}` in a template), in one case; the log redaction knows both spellings.

### Changed

- **Product name (for 1.2.3).** The project is called "Coach MCP for Garmin" where users read it: the image
  title label, the Railway template names, the README, the Railway guide and the setup page's title, which
  is now "Set up Coach MCP for Garmin" (the old name clashed with Garmin's own Garmin Coach feature). The
  setup page and `setup.sh` name the connector `Garmin`, as the Connect Claude guide does. Tool names,
  variables, the image path and Render's service name stay.
- **README step 1 is deploy.sh for now (for 1.2.3).** Until the Railway templates are published, the
  Quickstart deploys with `scripts/deploy.sh` and says it needs a terminal and the Railway CLI; the Railway
  guide shows the template names without placeholder links. The deploy guides check out `v1.2.3`, not
  `v1.1.1`.
- **Plan rules version in the docs (for 1.2.3).** The texts that name the current plan rules say version 6
  (`docs/training-plan.md`, the docstring of `plan_engine.py`, `ext/README.md`; `plan_multi.py`'s followed in
  1.2.4), and [Updates](docs/updates.md#whats-new) has a 1.2.3 section.
- **Bug reports and pull requests (for 1.2.3).** The bug form asks for the image tag the platform shows (or
  `git describe --tags`) and offers Railway (template), Railway (deploy.sh), Render, Fly.io, Coolify/VPS,
  Docker Compose and Other; a new pull request template asks for the why, the linked issue and the checks.
- **The server's version where you can read it (for 1.2.3).** Each setup page ends with "Coach MCP for
  Garmin X.Y.Z", and the server logs `launch: starting coach-mcp-for-garmin X.Y.Z (GARMIN_AUTH=...)` when it
  starts: the same version as the MCP `serverInfo` (`ext/version.py`). The bug form points to both.
- CI runs on every push to a release-candidate branch (`rc-*`), not only on main, pull requests and tags.
  The image release waits for CI to pass on exactly the tagged commit before it asks for the owner's
  approval, and stops if CI failed there: a release is no longer published from a commit whose tests
  did not pass (`release-image.yml`, job `ci-passed`; `scripts/release-image.py ci-status`).
- **README and docs (for 1.2.3).** The README is a short landing page: what the server is, the "Read this
  first" notice (now also saying that failed Garmin logins can rate-limit the account), a Quickstart in three
  steps (deploy with `scripts/deploy.sh` until the Railway templates are published, open `/setup` and sign in
  to Garmin, add the connector in Claude), the Garmin modes, the cost and links. The README does not link
  Render, Fly.io or Coolify yet. The details moved to the docs: "Uninstall and revoke" and reading a lost owner secret to
  [Maintenance](docs/maintenance.md#uninstall-and-revoke), the Claude plans and other MCP clients to
  [Connect Claude](docs/connect-claude.md). New [docs/README.md](docs/README.md) lists every page, grouped by
  Deploy, Use, Operate and Develop, and [Troubleshooting](docs/troubleshooting.md#by-platform) has the common
  problems of a new deploy on each platform. The anchors that other pages and older releases link to stay.
- Key mode starts without `GARMIN_PERSONAL_API_KEY` when the server is on the network and the setup page is
  on (or already stored a key): `/readyz` answers 503 and every tool says the Garmin login is missing until the
  owner enters the key on the page. Before, such a server did not start. With `SETUP_PAGE=off` and no stored
  key, and on stdio, the variable is still required.
- Tooling: `scripts/ci-local.sh --changed[=<base>]` runs only the test modules a change touches
  (`scripts/ci-changed.py`), then ruff and mypy; ruff also fails a `# noqa` that silences nothing (RUF100)
  and a small set of security rules (listed with reasons in `ruff.toml`); `ext/history_extract.py` no longer keeps its own copy of `profile_id`. No change
  to what the server does.
- [Tracing](docs/tracing.md#create-the-four-alerts): the "Tool error rate" alert query leaves out refused
  inputs (`coach_error_group="bad_input"`, the client's mistakes), which made it fire during testing.
- `scripts/release-check.py` R6 exempts by full commit id the one squash commit on main made with GitHub's web
  merge button ("Release 1.2.0", `KNOWN_WEB_MERGES`); any other commit with an email that is not a GitHub
  noreply address still fails.
- [Maintenance](docs/maintenance.md#history-and-the-merge-rule) states the history model: each release lands
  on main as one squash commit made with `gh pr merge --squash` from a noreply command line, never the web
  merge button, and no file names a branch commit id.
- `.git-blame-ignore-revs` is gone (added earlier in this release): it named branch commits, which a squash
  release onto main does not keep.
- CI runs `pip check` in the venvs with the history, test and eval packages too (`scripts/ci-checks.py
  pip-check`), not only on the image's set: a dependency they cap (langsmith's `uuid-utils<1.0`) now fails CI.
- Dependabot proposes no uuid-utils 1.x (langsmith caps it below 1.0) and opens each config/ update once (the
  "/" entry already reads config/; a "/config" entry made a duplicate pull request).
- History search's database image: pgvector 0.8.7 (was 0.8.0), still Postgres 17, pinned by digest in
  `compose.history.yaml` and used by CI's Postgres tests and the smoke test.

### Fixed

#### Plan engine, rules version 6

- Plan rules version 6 (old: 5): a plan stored by 1.2.2 says `rules_changed` until it is previewed again. What
  changed is listed below and in [Plan rules v6](docs/training-plan.md#plan-rules-v6).
- A blocked date on the day of the long run or a quality run no longer takes the week's other easy runs with
  it (a half marathon whose quality Tuesday was blocked lost Saturday's and Sunday's easy runs with no
  warning). The session moves as before, the other easy runs stay, and `blocked_run_dropped` names the one easy
  run whose day the moved session takes (only a day whose session sat on a blocked date in the week without
  them; a day the new layout gives to a session from an open day is "whose day the week's new layout gives to
  another session"). In a plan of several sports the warning compares with the week laid
  out with no blocked dates (it named the blocked date itself); its sessions do not change.
- `blocked_run_dropped` quotes a lost run's km before the load cap. Where the cap would cut that run in the
  plan without the blocked date, the warning now says so ("the 4.7 km strides run on 2027-12-07 (the load cap
  would hold it at 4.0 km without the blocked date)", or "would drop it"), so the number no longer differs
  from that plan's without a word. No session changes.
- A quality count given for a supporting sport steps down when the race's own count is given too
  (`quality_per_week` 1 with `bike_quality` 2 beside a half marathon): the plan failed with `no_week_layout`
  at the first week that did not hold them all. The race's own count is kept, and `quality_reduced` names the
  weeks with one quality ride fewer and the race's own quality sessions those weeks hold (split by count where
  they differ, as in a base week that holds one of two). A week that cannot hold the race's own given count still fails.
- A deload week that plans no swim says why (`volume_capped`), as a normal week does: a fitness plan's
  deload whose blocked swim day left the week under the shortest swim had no swim and no warning. A week whose
  swim days are all blocked says "every swim day of the week is blocked" (it said "the week's 0 open swim
  day(s) each hold a swim already"). No session changes.
- A blocked swim day beside a long swim on an open day takes its share of what the week's other swims hold
  (the target less the long swim), not an even share of the whole target: a 70.3 week of three swim days,
  Thursday blocked, kept only its 2000 m long swim (the 1000 m left was under the shortest swim) and now keeps
  a 1200 m swim on the open Sunday. `volume_capped` names only the blocked swim days (not a blocked rest day)
  and the metres they take (1250 m, not 1500 m). Sessions change in such weeks; the volume chain still counts
  the blocked day at an even share, so the weeks after grow as before.
- A blocked date that leaves the week's second quality run no day without two hard days in a row
  (`q2_dropped`) is named in `blocked_run_dropped` with that run: "week 11: the 13.0 km mp run on 2027-02-18,
  the week's second quality run: around the blocked date no day holds it without two hard days in a row" (a
  half marathon's blocked threshold Tuesday moved the threshold run to Wednesday and the week lost 11 km with no
  word of the blocked date). No session changes.
- A fitness plan whose swim target is over the 12,000 m weekly limit and whose block ends under that limit
  too says how far, against the limit: beside `target_capped`, `target_beyond_block` ("the swims do not reach
  12000 m a week, the most a fitness plan plans of them, in this block: its biggest week plans 7300 m; ...; at
  least 9 more week(s) after it") and `weeks_more` (or `held`) beside `capped_at`; `feasibility`'s limit is the
  12,000 m, not the 18,000 m target (6 h of swimming from 4000 m a week said only `target_capped`). No session
  changes.
- `quality_reduced` for a supporting sport's given count counts the sessions placed, not the week layout's
  slots: with about 2 h of riding a week the bike planner makes a quality ride too small for the week an easy
  ride (`quality_too_small`), and the warning said "one bike quality session fewer" of weeks holding none (in
  36 of 144 such warnings over 216 synthetic run-and-bike plans). The reason now reads "no week layout fit 2
  quality rides beside it" (it said "fit one beside 2 quality rides"). No session changes.
- `long_day_moved` also names a supporting sport's long session off its usual day when no day was given for
  it, with the reason: in a half marathon with rides the long ride sat on Tuesday or Thursday ("a race plan
  keeps its long sessions a day apart, and that day is next to the week's long run") with no warning, which
  only a triathlon had. No session changes.
- A deload whose long ride leaves under one easy ride and no day for one says so (`volume_capped`: "... so the
  deload has no easy ride"), as a normal week does: a fitness deload with one ride day ended under its target
  with no word. No session changes.
- A deload whose leftover reads as one easy ride (a ride target is not rounded: 44.86 of 184.86 min beside a
  140-min long ride) gives way to it with no event duration too (rides recorded without a distance): the long
  ride 135 min and a 45-minute easy ride, as the base deload of the same plan rode; it held the long ride alone.
  A deload with no easy ride says so (`volume_capped`) when it ends 15 min or more under its target, and
  says "take every ride day" when its long and quality rides take them all. Sessions change in such deloads.
- `volume_capped`'s "easy runs stop at the easy cap" names the run days that already hold two sessions of the
  other sports when the runs miss them: "2027-01-14 already holds two sessions of the other sports (at most two
  a day), so the runs have 4 of the week's 5 run days: easy runs stop at the easy cap (11.1 km), ..." (a
  three-sport fitness plan read as if the cap were why its weeks had fewer runs). No session changes.
- With `bike_quality` given, `quality_reduced` names the first base weeks whose quality mix plans
  fewer rides ("2 week(s) plan fewer bike quality sessions than the 2 asked: the base mix plans 1
  quality ride a week (sweetspot) in the first base weeks (weeks 2 and 3)"; not with too few ride days for
  the count, and not a week that rides no quality ride at all, which `quality_too_small` already explains), and a week of that count that leaves a ride day empty says its leftover under one easy ride
  (`volume_capped`) past the 5-minute rounding: a gran fondo's base weeks ended 12 and 27 min short, Thursday
  empty, with no word. No session changes.
- `blocked_run_dropped`, for a quality run a blocked date leaves no day for, also says how the week changed
  around it: "(the threshold run moves to Wednesday ..., taking that day's 7.6 km easy run, and Thursday holds an
  easy run of 9.4 km in place of the mp run)". Before, only the lost mp run was named. No session changes.
- A deload whose long ride leaves a second under one easy ride (44.99 of 184.99 min beside a 140-min long ride)
  gives way to it as well, with rides recorded with a distance too: the long ride 135 min and a 45-minute easy
  ride, as the base deload rode. It held the long ride alone with no word (a leftover inside the plan's 1-second
  slack was neither an easy ride nor short of one). Sessions change in such deloads.
- `plan_assess` for a run or swim race with rides leaves `event_minutes` out of `per_sport.bike`: it was the
  made-up 60 km supporting ride at the recorded ride speed (133 min for a half), read as the race's duration.
  A bike race and a triathlon's bike leg keep it. No session changes.

### Security

- Client address for the rate limits: on each platform only the header its own edge writes is accepted
  (`X-Real-IP` on Railway, `CF-Connecting-IP` on Render, `Fly-Client-IP` on Fly.io; with no platform
  `X-Real-IP` or `CF-Connecting-IP`, never `Fly-Client-IP`). Any other header there is the caller's to write,
  and a forged value per request would give a fresh rate-limit bucket on the sign-in and the setup page; the
  config check refuses it, and an environment with the variables of two platforms, instead of guessing.
  `entrypoint.sh` hands Caddy only one of the three fixed header names. Plain `http://` in `PUBLIC_URL`,
  `ALLOWED_ORIGINS` and the tracing endpoint is refused on Render and Fly.io too, not only on Railway.
  `scripts/test-edge-ip.sh` checks on a real deployment that a forged header does not split the bucket.
- Setup page: it sits behind `OWNER_SECRET` (constant-time compare, no first-visit claim). Sessions are a
  `__Host-` cookie (`Secure`, `HttpOnly`, `SameSite=Strict`, 30 minutes, at most 3, only a hash stored);
  every form carries a CSRF token and must come from the page's own origin (`Sec-Fetch-Site`, else `Origin`);
  the pages allow no script but one hashed Copy button, no third-party asset and no framing. Rate limits per
  address on every `/setup` route, and a per-server cap on Garmin logins that survives restarts (3 per 15
  minutes, 6 per day, closed for an hour after a Garmin rate limit). The owner secret typed as a Garmin
  password is refused before anything reaches Garmin. A stolen owner secret can now also replace the server's
  Garmin login or key, though never read one back. ([How the setup page behaves](SECURITY.md#how-the-setup-page-behaves))
- Docker path: every service of `compose.yaml` and `compose.history.yaml` drops all capabilities and adds
  back only the ones its start needs (`cap_drop: [ALL]`, as the Caddy edge already did); the Cloudflare
  tunnel keeps none and runs on a read-only file system. `scripts/ci-checks.py compose` holds each list,
  and the compose test checks the app's as Docker runs it. Nothing to do on an update:
  `docker compose up -d` recreates the containers.
- The image holds no pip any more (nor ensurepip's bundled copy): the build removes it after the last
  install. It was the one package in the image that CI's audit did not read; the smoke test now lists the
  image's packages from their installed metadata and fails if pip, setuptools or wheel is among them
  (`scripts/ci-checks.py verify-env --freeze`), so the audited files are everything the image runs.
- `scripts/setup.sh` pulls the published image by its digest once the release has recorded one:
  `config/image-digests.txt` holds one `<image>:X.Y.Z@sha256:<digest>` line per published image, added on
  `main` after each release (docs/maintenance.md). With a line for the image the compose file names,
  `setup.sh` and `--upgrade` pull by that digest and stop if the registry does not have it; with no line
  (today: the file has none) they pull by the tag, as before. An image line of your own in `.env` is
  left alone.
- CI's Docker path test upgrades from the previous release: its `compose.yaml` and published image start
  first, then this checkout's files take the same project and volume over and must come up healthy with
  the sign-ins and files kept. It is skipped, with a line saying so, while the previous release is one
  that published no image (before 1.2.2).

## [1.2.2] - 2026-12-03

A fitness plan, a training plan with no race (`goal` `fitness`); garminconnect 0.3.21; each
release publishes a container image, and the Docker setup runs it instead of building one; the tests run side by
side and take a fraction of the time; plan rules version 5 (old: 4), with the plan-engine fixes the 1.2.0 review
left open and the owner's rule decisions (the race's own sport keeps one quality session a week, no deload in
the week before the taper, a blocked date takes only the run of its own day).

### Added

- **Fitness plan.** `plan_assess` and `plan_preview` take `goal` `fitness`: a training plan with no
  race, for someone who wants to get fitter or train more. You give the sports (`plan_sports`: any of run,
  bike, swim) and the hours a week to reach (`target_hours` 1 to 14, or your own split as `sport_hours`), and
  `weeks` for the block's length (4 to 24, default 12). Each sport grows from your recent weeks toward its share
  of the hours under the race plans' rules (growth cap, a deload every 4th week, long-session caps and steps,
  hard-day spacing, at most two sessions a day, the load cap, rest days), then holds there; there is no taper,
  peak, race week or race session. One quality session a week per sport at most, none at or above threshold in
  the first 4 weeks. The answer has `fitness` (the target, `end_date`, the hours each week plans, and per sport
  its target, start and the week it is reached) in place of `race`; a block that ends short of the target says
  so (`target_beyond_block`), and `plan_preview` with the same `plan_id` plans the next block on the same week
  grid from the weeks you did. It is training only: hours, km, minutes and metres. Tracking, the status
  reports, the weekly review and the Garmin writes follow a fitness plan as any plan of several sports
  ([Fitness plan](docs/training-plan.md#fitness-plan)).
- **Fitness plan.** Golden plans G17-G19 (`ext/test_plan_fitness.py`), built under plan rules version
  5. The fitness plan itself changes no race plan and nothing in G1-G16: the fitness rules have their own
  version (`fitness.rules` 1, hashed into a fitness plan's `content_hash`).
- **Fitness plan.** A fitness plan that is over can be continued: for 28 days after the block's last
  day, `plan_preview` with its `plan_id` builds the next block on the same week grid, stores it as the plan's
  next version and makes the plan a draft again (`stored.continued`), which `plan_activate` starts. Before, the
  active plan was finished the day after its last day and the preview answered "there is no open plan with
  this plan_id", though the plan's own warning says to preview it again when the block ends. After the 28 days
  the answer says to start a new plan; a finished race plan is unchanged.
- **Fitness plan.** In the last 7 days of an active fitness plan's block, `get_daily_status`
  (`plan.block_ends`) and `get_weekly_status` (`training_plan.block_ends`) say in one sentence that the block
  ends and that `plan_preview` with the plan's `plan_id` plans the next one; the text's plan line ends with it.
  No other plan has the field, and it feeds no flag, level or recommendation. [What's new](docs/updates.md)
  has an entry for 1.2.2.
- **Fitness plan.** No text of a fitness plan names a race: `long_dropped`, `swim_quality_dropped`,
  `long_swim_dropped`, `long_held`, `long_ride_dropped`, `volume_capped` and `acwr_unplanned` have a fitness
  plan's own words ("the runs are laid out first ... so the long bike session yields" for "the race's own
  sport keeps its long session"), `missing` no longer lists `marathon_pace`, and the `inputs` echo shows the
  runs' numbers the plan uses (`quality_per_week` 1 unless given, `max_long_km` at most 20; it showed 2 and
  32.0). A fuzzed set of 90 plans is tested for it. G17-G19: `inputs` and `missing` only.
- **Fitness plan.** A fitness plan's swims may reach 12,000 m a week (`FITNESS_RULES`
  `swim_week_max_m`), not the 6000 m of a swim planned beside a race: 3 hours of swimming a week no longer
  stop at 6000 m with `target_capped`, which stays for a share over 12,000 m. The long swim's cap (1.1 x the
  longest recent swim, 1500 to 4200 m) and the weekly growth cap are as before.
- **Fitness plan.** A fitness plan with runs and rides may place the long ride the day before the
  long run, as a triathlon does, so the default long ride is on Saturday before Sunday's long run (it was
  midweek). Every other hard-day rule holds, a `long_ride_day` given is kept, and Saturday is taken only when
  it costs no session. Golden plans G18 and G19 change: the long rides move to Saturday, and the build weeks
  have a day for the quality ride.
- Image and Docker: each release tag `vX.Y.Z` publishes two container images for amd64 and arm64,
  `ghcr.io/ivgenich/coach-mcp-for-garmin` (the server) and `ghcr.io/ivgenich/coach-mcp-for-garmin-history`
  (with the history packages), tagged `X.Y.Z`, `X.Y` and, for the newest release, `latest`
  (`.github/workflows/release-image.yml`). Before anything is pushed the workflow checks that the tag equals
  `ext/version.py` and the version the compose files name, waits for the owner's approval, builds both images
  on both platforms and runs the container smoke test on them (unprivileged processes, `/healthz`, the
  sign-in). A published `X.Y.Z` is never replaced. Each image carries its build provenance and an SBOM, a
  GitHub attestation and a keyless signature, and labels for the repository, version, commit and licence
  ([The image](docs/deploy-docker.md#the-image), [Verify the image](docs/deploy-docker.md#verify-the-image)).
  Started by hand, the workflow is a dry run: it builds and tests and cannot push.
- Image and Docker: `SETUP_SOURCE=build ./scripts/setup.sh` builds the server from your checkout
  instead, as before 1.2.2, through the new `compose.build.yaml` (with history search:
  `compose.history-build.yaml`) in `COMPOSE_FILE`; `SETUP_SOURCE=image` goes back. `setup.sh --check` says
  which of the two runs ([Build from source](docs/deploy-docker.md#build-from-source)). Needs Docker Compose
  2.24 or newer.
- Image and Docker: two optional `.env` settings for Docker, `COACH_IMAGE` and `COACH_HISTORY_IMAGE`,
  name the image in place of the compose files' default, to pin the version by digest as well.
  Only one is in effect (`COACH_HISTORY_IMAGE` with history search, else `COACH_IMAGE`), and `setup.sh`
  reports that one: `--upgrade` ends with "Not upgraded" and a non-zero exit status while the line in effect
  names another image than the new release's; a `COACH_IMAGE` line that history search leaves without effect
  and a `COACH_HISTORY_IMAGE` that names the image without the history packages get a warning. `setup.sh`
  refuses a `COMPOSE_FILE` line of your own that has a build file before `compose.yaml` or
  `compose.history.yaml` (the build would be tagged with the published image's name). A roll back to a release
  without published images says that it builds from the checkout.
- Image and Docker, for maintainers: `scripts/release-check.py` check R11 and
  `scripts/ci-checks.py version` on a tag refuse a release whose compose files name another image version;
  [Releasing the images](docs/maintenance.md#releasing-the-images) lists the one-time GitHub settings (the
  `release` environment, the tag ruleset, making the two packages public).
- Image and Docker, for maintainers: the release workflow's registry checks are in
  `scripts/release-image.py`. The never-overwrite check compares platform images, so running the `merge` job
  again after a failed attestation or signature goes on (before, it was always refused), and it stops when the
  registry gives no clear answer (before, a registry error let the run replace a published `X.Y.Z`). The first
  job stops a tag run unless the `release` environment exists with a required reviewer. Each platform's pushed
  image must have the layers of the image the smoke test ran. The index is published under `X.Y.Z` alone,
  attested, signed and verified; only then `X.Y` and `latest` are set on the same digest, from tags worked out
  again after the approval, and runs for tags never overlap. A tag with a leading zero (`v01.02.03`) is not a
  release. The BuildKit image and the SBOM scanner are pinned by version and digest.

### Changed

- Image and Docker: the Docker setup runs the published image and no longer builds one.
  `compose.yaml` names `ghcr.io/ivgenich/coach-mcp-for-garmin` at the release's exact version (never
  `latest`), and `compose.history.yaml` the history image for the app, the worker and the scheduler; neither
  has a `build:` any more. **Upgrading from 1.2.1 or older:** run `./scripts/setup.sh --upgrade v1.2.2` as
  usual. It backs up, checks out the tag and starts the published image; `.env`, the volumes, the Garmin
  login and the sign-ins stay, and nothing in `.env` needs a change. To keep building from the checkout, run
  `SETUP_SOURCE=build ./scripts/setup.sh` afterwards. By hand an upgrade is now `git checkout vX.Y.Z`,
  `docker compose pull`, `docker compose up -d`; the server updates its own data at start, and a roll back
  is the same with the previous tag ([Upgrade and roll back](docs/deploy-docker.md#upgrade-and-roll-back)).
  If a Compose file of your own adds `build:` to `app`, put `image: !reset null` beside it, as
  `compose.build.yaml` does: without it Compose gives your build the published image's name.
- **Fitness plan.** `plan_assess` and `plan_preview` accept an empty `race_date` at the argument check
  (a fitness plan has none); a race plan without one still answers `Invalid input: race_date must be a date
  written YYYY-MM-DD`. `plan_activate`'s text for a plan that is over names a fitness plan's last day too.
- Tests and CI: `scripts/ci-unittest.py` runs the test modules side by side in worker
  processes, one per CPU by default (`--jobs N`; `--jobs 1` is the old run, one process per suite). Each
  module runs in exactly one worker, dealt by the seconds recorded in `scripts/ci-unittest-timings.json`; a
  module recorded over 30 seconds is cut into parts. A worker has a temporary folder of its own; one that
  crashes, or whose module runs over `--module-timeout` (10 minutes), fails the run and is named. The skip
  rules of each leg are unchanged and count every worker's skips. On a 10-CPU computer the stdlib leg went
  from about 8.5 minutes to a little over 1; the full leg under coverage with four workers from 29 minutes to 4
  ([Run the tests](CONTRIBUTING.md#run-the-tests)).
- Tests and CI: the three test jobs run with one worker per CPU; coverage measures with
  `sys.monitoring` and every worker's data is combined before the floor is checked. The floor in `.coveragerc`
  is 91% (old: 86%, measured before the plan engine existed; now 92.26%). Time limits: stdlib 15 minutes
  (old: 20), full 30 (old: 60), Postgres 20 as before.
- Tests and CI: ruff also checks function size (C901, at most 25 branches; PLR0915, at most
  80 statements). The 19 files with a larger function are listed in `ruff.toml`, and `ruff-ceiling.toml` caps
  them at the largest values today (70 and 227), so no function can grow past those.
  `scripts/ci-checks.py complexity` also holds each of the 19 files to its own largest values, recorded in
  `ruff-ratchet.json` (`--update` rewrites the table after a function shrank).
- Tests and CI: `scripts/ci-unittest.py` keeps, prints and counts what failed in a worker
  before it crashed or timed out; fails a run in which a loaded test never started, the parts of a module do
  not add up to it, a suite has no test module (with `--shard` too, where a part that holds no module of a
  suite now says so), or, under coverage, a worker left no coverage data file. The stdlib and Postgres jobs
  kill a hanging module after 5 minutes (old: 10), so the job's own limit cannot cancel it first.
- Dependencies: **garminconnect 0.3.2 to 0.3.21** (the library that logs in to Garmin and sends every
  request in full mode; [its release notes](https://github.com/cyberjunky/python-garminconnect/releases)), now
  pinned apart from upstream garmin_mcp, which still requires 0.3.2. No new Garmin login is needed: the token
  file has the same format, also when going back to 1.2.1. The tools answer as before, with the same error
  texts. The library's own retries are turned off (one Garmin request per call, as before); the token file is
  still written atomically, owner-only and synced to disk, and a token write that fails is now one WARNING
  line. The request path guard reads a percent-escape as its character (the library now percent-encodes the
  display name in a path) and refuses any `?` in a path. Different, from the library: the lactate-threshold
  lookups (`get_lactate_threshold`, `get_daily_status`, the plan tools) ask for "today" in the Garmin
  profile's time zone and make one extra request for it after a login, and `get_weekly_status` reads a shoe
  or bike whose statistics Garmin answers with 404 as no kilometres, not as a failed source. To go back,
  redeploy 1.2.1 ([garminconnect update](docs/maintenance.md#garminconnect-update-for-maintainers)).
- Dependencies: "one Garmin request per call" now also holds where the library loops by itself. A
  request Garmin answers with 401 is no longer sent a second time with the same token (the library re-sends
  after a token refresh, also when the refresh failed); after a refresh that worked it still goes out once
  more, with the new token. A profile load (at the login, and behind a missing display name) is one request
  per address, not up to three with a second between them. The image build and the start-up check now also
  fail when a function of the library sends a request outside the one hook the path guard wraps, or when one
  of these loops moves.
- Dependencies: a failed Garmin request is grouped by its HTTP status before any word of Garmin's
  answer: 400 "Invalid input", 401 the login text, 403 and 5xx "did not answer", 404 "No data", 427 and 429 the
  rate limit, any other 4xx "Internal server error". Before, an answer whose text said "Unauthorized" was a
  login failure whatever its status, and one that said "rate limit" started the rate-limit pause (15 minutes
  for the tools, 6 hours for the history worker). A broken or cut answer, a TLS failure and an answer that is
  no JSON are "did not answer" on every path (before: "Internal server error" where the plan's writes and the
  course read call Garmin).
- Dependencies: a Garmin display name with `..` inside it (`first..last`) works again; since the
  garminconnect update the path guard refused every request that held it. A path segment that is only dots
  is still refused, also with `;` and more after it. A display name that does hold a refused character (`%`,
  `#`, `?`, `/`, `\`) is one WARNING line at start-up that says which, never the name.
- Dependencies: `scripts/lock.sh` regenerates every hash-pinned requirements file, and
  `scripts/lock.sh --check` reports a stale one. Before, each file's header listed commands to run by hand.

### Fixed

Fixes from a code review of 1.2.0.

- The first Garmin request after the server sat idle no longer times out. garminconnect 0.3.21 keeps one
  connection pool for every call, and a connection Garmin dropped while idle made the next call wait
  15 seconds and fail (seen as "Garmin Connect did not answer" on the morning's first status). A
  session idle for a minute now opens new connections for its next call; no request is sent twice.
- An accepted ride change (`plan_review_week` with `accept`) on a triathlon or multisport plan now updates the
  week's `sports.bike.planned` and `long`. Before, they kept the old minutes and the week gained stray
  `planned_min` and `long_min` keys (the bike-only shape). Bike-only and swim plans were right already.
- A database error's log line now says which error it was: the five-character SQLSTATE and the driver's
  error class, for example `plans: database error (StoreError 57014 QueryCanceled)`. Before, every failure
  logged only `StoreError`. The message, the SQL and the values still never reach a log or a tool answer.
- When the plan section of a status report is left out because of a programming error (not a database that
  did not answer), the log now has an ERROR line with the error class and the file, line and function, for
  example `(KeyError at plan_tracking.py:602 day_sessions)`. Before, it was one warning like a database
  outage's. The report itself answers as before, and no value reaches the line.
- A weekday argument of the plan tools (`run_days`, `rest_days`, `long_run_day`, an edit's `weekday` and the
  like) is now a real weekday name: three letters, the full English name, or `tues`, `weds`, `thur`, `thurs`,
  in any case. Before, only the first three letters were read, so `sunny` was taken as Sunday and `monthly` as
  Monday; such a word is now "Invalid input". The same holds for an edit's `weekday` in `plan_preview`'s
  `overrides`, which is refused before the call guard counts a call.
- The history worker (`ROLE=worker`) no longer ends with a raw traceback when the database is not up yet or
  a migration fails at start-up. It logs one line, `worker: start-up failed (...)`, with the error class
  (and a database error's SQLSTATE), shuts tracing down and exits with status 1, as `enqueue` already did.
- Plan writes (`PLAN_WRITES=on`): a write request that ended could, in a rare timing with two plans writing
  at once, drop another request's still-running Garmin call from the list of running writes, so that write's
  `unknown` row could be settled while the call was still under way. The list is now kept by thread, not by
  the thread id the system reuses.
- `scripts/deploy.sh` now makes a new `OWNER_SECRET` of 40 characters in 8 groups of 5, the same as
  `scripts/setup.sh`. It made 30 characters in 6 groups (also far beyond guessing). A secret already set is
  not changed.

#### Plan engine, rules version 5

- Plan rules version 5 (old: 4): a plan stored by 1.2.0 or 1.2.1 says `rules_changed` until it is previewed
  again. What changed is listed below and in [Plan rules v5](docs/training-plan.md#plan-rules-v5).
- Accepting a weekly review's changes on a plan stored under older rules keeps its rules version, so `plan_get`
  still says `rules_changed`: the patched version was stamped with the server's rules version though its weeks
  are the old rules'.
- A full triathlon's `long_short_of_race` names the cap that holds the long run (0.55 of its week), not
  `long_share` "or your longest recent run".
- The long rides after a B race step from the long ride before the race's hold, not from the held one (a
  70.3 with an olympic B race rebuilt them 20 minutes a week with no warning).
- A plan of several sports: a deload plans no quality session of a sport whose normal weeks before it had
  room for none (a 10K with swims swam its only threshold swims in its deloads); `quality_reduced` names them,
  and a week that is such a deload for the supporting sport only (the plan shows it as a B race week) is said
  apart, not counted among the "deload week(s)".
- New warning `support_ramp`: a sport planned beside another sport's race that grows to 1.25 x its start or
  more says how far (a half marathon with rides grew the rides to about 1.6 x the rider's weekly time with no
  word). The weeks do not change.
- Warning texts: `b_race_capped` for a B race's mini-taper runs names the race and the days it holds (it said
  "race-week runs", beside a longer run earlier that week), and a swim week's `volume_capped` without a long
  swim of its own reads plainly.
- A week the athlete's edits emptied no longer opens its `volume_capped` with the reason of the week as built
  ("every ride day holds a long or quality ride ..."): it says what the week was planned at, then the edits.
- A weekly run history under 4 km no longer builds a plan of 0 km run weeks that fails `growth_cap`: a plan of
  several sports starts the runs at 15 km a week (`sport_new`), a plan of runs is refused in plain words.
- A triathlon's long ride off Saturday or long run off Sunday says `long_day_moved` also when the athlete gave
  no day (week 1's long ride went to Sunday with no warning).
- `volume_capped` "easy runs stop at the easy cap" names the cap's km.
- A blocked date that takes only an easy run no longer lays the week out again (the long run could move to a
  day the week without the block leaves free; the known expected failure in `test_plan_engine_edges` is gone).
  The week is the one without blocked dates, less the runs on them: a blocked date that holds no run changes
  nothing, and one that holds an easy or strides run removes that run alone.
- Swims no longer stay at one swim of 1500 m (or two) for a whole plan: a swimmer of 2000 to 2299 m a week was
  planned 1 x 1500 m every week, in a fitness plan and beside a race, while the answer said how many more weeks
  the target needed. A week short only by a leftover under the shortest swim, with a swim day free, now counts
  at its target for the weeks after, so the swims reach the next swim (1500, 2400, 2400, ... 3600 m). A fitness
  plan's `target_beyond_block` names what the biggest week plans (`block_planned`), and a sport its days hold
  (`held`) is told so instead of a number of weeks. Golden G18: the swims reach their 3600 m in week 9 (old:
  3000 of 3400 m at the end), so its verdict is `feasible`.
- The race's own sport keeps one quality session a week (the owner's decision): a supporting sport's quality
  count the athlete gave (`bike_quality` 2 beside a half marathon) now steps down before the race's own sport
  has none (old: weeks 5 to 13 of that half planned no threshold or interval run). `quality_reduced` says it
  with the count given, and counts the weeks that plan none of two asked apart from those one short (it said
  "one ... fewer" of all of them). A triathlon and a count given for the race's own sport are unchanged.
- A plan of several sports (a fitness plan too) rebuilt on or after a sport's last day of the current week no
  longer fails `quality_said` (no commit token): `quality_reduced` says "this week plans no run quality
  session: no run day of the week is left after today", as `long_dropped` did for the long session.
- New warning `blocked_run_dropped`: one warning names every week that loses an easy or strides run to a
  blocked date, with the run's km (a blocked strides day dropped the week's strides with no word). No session
  changes.
- New warnings `calendar_in_taper` and `calendar_in_b_window`: a long or hard calendar session in the taper or
  race week, or on a B race's mini-taper or recovery days, is said (the plan cannot shorten it).
- New warning `calendar_on_rest_day`, in fitness plans too: a calendar session of a sport the plan schedules on
  one of the plan's rest days is named (the plan keeps it, so that day is no rest day). No session changes.
- A plan of runs: a long run that moves onto the day of a hard or long calendar session says so (it said "to
  keep hard days apart"), and a day without one is tried first.
- A swim plan says `acwr_marginal`, as run and bike plans do.
- No deload in the week before the taper: a deload the cadence put there is a normal week now (old: a deload,
  then the taper, two or three reduced weeks in a row before the race). `deload_cadence` allows the 4th normal
  week there, as before a B week. Fitness plans are unchanged.
- A triathlon's normal and deload weeks no longer split their easy running into runs under 6 km when fewer,
  longer easy runs hold the same km (a full's base weeks ran five runs of 4.1 km; now three of 6.9 km). The
  week's run km do not drop, the long run, quality runs, brick run, rides and swims stay, and the new warning
  `fewer_run_days` names the weeks. A week the easy cap or the load cap would hold keeps its shorter runs.
  Other plans keep the 4 km minimum.
- A triathlon's easy or strides run is no longer than the week's long run (a deload ran 5.8 km of strides
  beside a 5.6 km long run): the split of a small week is held to the long run, as the fewer, longer runs are.
- A bike race on three ride days or fewer plans one quality ride a week when `bike_quality` is not given
  (old: two, which with the long ride left no easy ride and every week short of its target). A count given is
  kept.

### Security

- Dependencies: garminconnect 0.3.21 closes PYSEC-2026-3467 (CVE-2026-54447, the token file readable
  by other users of the machine; fixed upstream in 0.3.5), which releases up to 1.2.1 contained with
  owner-only folders. CI's audit skips no advisory any more.

## [1.2.1] - 2026-12-01

Logged pain reaches the daily advice, and a model-training lab. Daily status rules
version 3 (old: 2): flags, levels, thresholds, the recommendation table and the plan's off-calendar sessions
are as in v2; only the pain cap is new.

### Added

- `lab/`: a lab that trains a small open model (Qwen3-1.7B, LoRA) to turn a plan-change request into plan
  edits, and an agent that previews, asks and saves only after a yes, scored by the plan engine itself
  ([lab/README.md](lab/README.md)). It is not part of the server: nothing imports it, and it stays out of the
  Docker image and the Railway upload.

### Changed

- `get_daily_status` caps the recommendation for logged pain (with `PLAN_TRACKING=on`): pain of 4 or more, or
  sharp pain, logged with `log_feedback` for a plan session planned or done yesterday or today means no hard
  session today. With a hard or long session still to do (on Garmin's calendar, or the plan's own session of
  today), a code that allows more than Zone 2 becomes `zone2_or_shorten` (`short_zone2_or_rest` on a red day),
  and the new `pain_cap` field says why: the session, its pain, location and sharpness, `capped`, the table's
  `recommendation_uncapped` and the advice to see a physiotherapist or doctor if it persists or is sharp. Before,
  only the weekly review (rule A6) reacted to pain, and the daily status still said "Train as planned" the
  morning after. Without such feedback, with tracking off or without an active plan, the answer is as before
  except `rules_version` ([Pain cap](docs/daily-status.md#pain-cap)).

## [1.2.0] - 2026-11-30

In short (the full list follows):

- Running plans at any distance from 3 km to the marathon (`5k`, `10k`, `custom`), not only the half and the
  marathon.
- Bike plans, swim plans and triathlon plans (sprint, Olympic, 70.3, full or your own distances), and any race
  with other sports scheduled beside its own (`plan_sports`).
- B races, overrides, what-if, tracking, the weekly review and Garmin writes work in every sport.
- `get_daily_status` and `get_weekly_status` report a day with two plan sessions and a multisport plan's counts
  per sport.
- Docker: history search and training plans with one `scripts/setup.sh` question.
- Plan rules version 4 (old: 3): a plan stored by 1.1.x says `rules_changed` until it is previewed again.
- 47 fixes and 18 security changes, listed under Fixed and Security below.

Training plans for any sport and any distance. Plan rules version 4 (old: 3), once
for the whole release, so a plan stored by 1.1.x says `rules_changed` until it is previewed again; a
marathon or half plan built again has the same weeks as under rules 3 (only `rules_version` and
`content_hash` change), with three exceptions: a long run that went over its 3-hour cap at the band's slow
edge is shorter (G1), a half's marathon-pace sessions say `race pace` and are the Garmin workout "Race
pace" (G2, G3), so a half plan already on Garmin has those workouts replaced on its next commit, and a week
with a long run on the calendar has no long run of the plan and smaller easy runs (G5's week 3). Every plan's
`invariants.checked` lists the new `calendar_counted`.

A draft built on a 1.2.0 test server before this release also says rules version 4 but may follow
earlier test rules (for example brick runs in seconds); preview it again. Plans built by 1.1.x show
`rules_changed` as above.

### Added

- Running plans at any distance: `race_distance` takes `5k`, `10k` and `custom` too (`distance_km` from 3
  to 42.195; an ultra is refused with a plain text). A custom race follows the rules of the nearest preset,
  and its race pace comes from Garmin's nearest prediction by Riegel's formula. Each distance has its own
  long-run cap (16, 20, 24 and 32 km; at most 1:30 and 1:45 for a 5K and a 10K), peak ceiling, taper (a 5K
  and a 10K: one taper week x0.80 and race week x0.60, the last quality session 2 days before the race),
  quality mix (a 5K intervals and threshold, a 10K threshold and intervals), dose caps, feasibility and
  goal-time range ([Plan rules v4](docs/training-plan.md#plan-rules-v4)). `plan_assess` and `plan_preview`
  take `distance_km`; `max_long_km` goes down to 6 km for a 5K and 8 km for a 10K.
- A 5K's, 10K's and custom race's what-if goal variants are 5% of the goal (`goal_minus_5pct`,
  `goal_plus_5pct`; a marathon and half keep 5 minutes); a 5K or 10K without its own Garmin prediction uses the
  nearest by Riegel; a slow goal keeps its own race pace; the load cap shortens their long runs down to 8 and
  12 km.
- Golden plans G6 (5K), G7 (10K with a B race) and G8 (custom 15 km); a test that G1-G5 keep their weeks
  across the rules bump; property tests at random distances; eval cases L20-L22.
- Bike plans: `plan_assess` and `plan_preview` take `sport` `bike` with `distance_km` from 20 to 400 (or the
  expected duration as `goal_time`), `bike_days`, `long_ride_day`, `bike_quality`, `max_long_ride_min` and
  `plan_sports`. Rides are planned in time: the run rules' growth, deloads and taper on weekly minutes, a long
  ride capped at 4, 5 or 6 h by the event, quality rides from a fixed library (sweet spot, threshold,
  intervals) with % FTP targets, else the watch's cycling heart-rate zones, else none (FTP listed as missing).
  The event's duration from the recent ride speed is reported as an assumption. `plan_assess` answers
  `per_sport.bike`. Rides are tracked by their own sport and minutes. `log_feedback` takes `shoulder`, `neck`, `elbow`, `wrist` and `upper_back`
  ([A bike A race](docs/training-plan.md#a-bike-a-race)). Garmin facts from spike S1 (cycling workouts, % FTP
  targets kept exactly, absolute watts never written). Golden plans G9 and G10, bike property tests, eval cases
  L23-L24.
- Swim plans: `sport` `swim` plans a swim A race of 0.4 to 10 km in a pool or open water, in metres a
  week from the recorded swims (a new swimmer starts at 2000 m and grows 500 m a week), with long swims up to the
  race x 1.1 (at most 4200 m), easy, technique, threshold (8-15 x 100) and interval (8-12 x 50/100) swims, a
  threshold pace estimated from the recent pool swims or given as `swim_threshold`, sets in yards for a 25 yd
  pool, hard swims spaced only against swims, the load cap at the swim load rate and the swim invariants
  ([A swim A race](docs/training-plan.md#a-swim-a-race)). Each swim is Garmin workout JSON in the shape
  spike S1 verified (sport 4, pool length, freestyle, rests). `plan_assess` and `plan_preview` take `sport`,
  `swim_days`, `long_swim_day`, `swim_quality`, `max_long_swim_m`, `swim_threshold` and `pool_length`. Golden
  plans G11 (3.8 km, 25 m pool) and G12 (1.5 km, 25 yd pool, no threshold); swim property tests; eval cases
  L25-L26.
- B races and overrides in every sport: `b_races` takes `tri_olympic`, `tri_sprint`, `bike` and `swim` too,
  each with its own mini-taper, recovery days, long-session limit after it and estimated minutes; a B race shapes
  the sports it shares hard-day spacing with (D5: a run or bike race the runs and rides, a swim race the swims, a
  triathlon all; another is not planned around, warning `b_race_other_sport`). Bike plans take B races (no ride
  on the day, easy rides of at most 60 min in the window, rule 7's long rides, invariant `b_windows`). Bike and
  swim plans take the move and reduce overrides; `cap_week_km`, `cap_km` and `cap_long` take `minutes` (bike) or
  `m` (swim) and an optional `sport`; any edit that would add load is still refused
  ([B races and overrides in every sport](docs/training-plan.md#b-races-and-overrides-in-every-sport)).
- The shared pieces the bike, swim and triathlon plans build on: `ext/plan_sports.py` (a sport registry),
  a `sport` on each planned session (written only when it is not a run) and the session-key slots
  `-bike`, `-swim` and `-brick` (stored rows need no migration).
- The weekly review in every sport: `plan_review_week` reviews a bike plan's rides in minutes (indoor and
  virtual rides count) and a swim plan's swims in metres (pool and open water) by the same rules A1-A8 and
  numbers; A4 only shortens the next week (no pace band to slow), A5 suggests an FTP test (average power
  against the planned % FTP) or a threshold swim test (moving speed against the planned pace). A plan with
  rides or swims answers `sports` and `metrics.by_sport`, and each change names its `sport`; a run's change ids
  stay as they were. `plan_preview(accept_changes)` and `plan_apply_changes` patch rides and swims with the
  planners' own session builders, checked per sport (long-session step, smallest session, easy share, never
  above the stored version) ([in every sport](docs/training-plan.md#weekly-review-and-what-if-in-every-sport)).
- What-if for bike and swim plans: the goal +-5% (with a goal time) and one quality session a week fewer and
  one more (`bike_quality`, `swim_quality`), each with its invariants. Golden plans G9-G12 gain only their
  `what_if` (their weeks and `content_hash` are unchanged).
- Docker: history search and training plans (preview only) with one `scripts/setup.sh` question,
  "History search and training plans? (needs about 1 GB more RAM)" (default no; without a terminal
  `SETUP_HISTORY=yes` or `no`). Yes adds `compose.history.yaml` to `COMPOSE_FILE` in `.env`, with
  either HTTPS choice: the app built with `HISTORY=1`, Postgres with pgvector (pinned by digest, its
  own volume, an internal network that only the app, the worker and the scheduler join, no published
  port), the job worker, and a scheduler that adds the day's jobs at start and then every 24 hours.
  setup.sh makes the database password and, in `full` mode, `HISTORY_TOKEN_KEY`, writes them to
  `.env` (mode 600), never shows them and never makes a new password while the line is there (it
  refuses to run when the database volume exists but `.env` has no password for it). It sets
  `HISTORY_SEARCH=on`, and `PLAN_TOOLS=on` in `full` mode only (Garmin's Personal API key does not
  serve the plan's sources); it never sets `PLAN_WRITES`. The worker and the scheduler get only the
  settings they need, never the owner secret. Answering no later removes the lines and keeps the
  database volume. It refuses, before it changes anything, to switch to `key` mode while `.env` has
  `PLAN_WRITES=on` (`--plan-cleanup` needs `full` mode). `--check` reports the database, the
  worker's job queue (jobs by status, read from the database; a failed job is a problem) and the
  scheduler; `--backup` also writes a `pg_dump` of the database (mode 600), `--restore` puts the
  volume back and then the database, and `--upgrade` backs up the database first. Nothing changes
  for a setup that does not turn it on. [Docker](docs/deploy-docker.md#history-search-and-training-plans)
- Triathlon plans: `sport` `tri` (or `triathlon`) with `tri_preset` (`sprint`, `olympic`, `70.3`, `full`) or
  `legs` (`swim,bike,run` in km), `brick_day`, and every sport's day and quality arguments. Each week gets a
  layout with one hard session a day, at most two sessions a day and the hard-day spacing across runs and rides,
  except the triathlete's weekend: the long ride (with its brick) on Saturday and the long run on Sunday;
  a defaulted quality session steps down when a week does not fit (warning `quality_reduced`), a count the
  athlete gave never does (`no_week_layout`). Bricks (the long ride, then a 15-45 minute run) in build and peak
  weeks; each sport's peak from the preset's hours and its own history; the race time estimated with the
  fallback speeds named; one combined load cap with each sport's load rate
  ([Triathlon and plans of several sports](docs/training-plan.md#triathlon-and-plans-of-several-sports)).
- Any race can schedule other sports beside its own: `plan_sports` takes any set that includes the race's sport
  (for example a half marathon with rides, or a swim race with runs); the sports left out stay fixed sessions
  from the calendar. Week answers carry a `sports` block per planned sport other than the run (`unit`, `target`,
  `planned`, `long`) and the summary `by_sport`. Golden plans G13 (sprint), G14 (70.3 with `plan_sports`
  `run,bike`) and G15 (full); multisport property tests; eval cases L27-L29.
- B races, overrides and what-if in triathlons and plans of several sports. Every B race kind: each sport
  plans around the B races it shares hard-day spacing with (a run or bike B race the runs and rides, a swim B
  race the swims, a triathlon all three), with its own race-day, window and recovery rules; no hard session of any sport next to a triathlon B race; the combined load cap counts the B
  race; one `-b` session per B race. Overrides go to their sport's sessions (the sport read from `sport`, the
  key, the unit or the day; `rest` without a sport rests every sport that day, a brick run with its ride;
  otherwise `sport_required`) and are refused when they break a plan-wide rule or raise any sport's week or
  long session. `what_if` has the goal +-5% (not for a triathlon, whose goal shapes no session yet) and a
  quality session fewer or more per sport. Golden plan G16 (a 70.3 with an olympic B race and an override)
  ([Triathlon and plans of several sports](docs/training-plan.md#triathlon-and-plans-of-several-sports)).
- Tracking in every sport: each planned session is matched with activities of its own sport (a ride
  includes indoor and virtual rides, a swim pool and open water; a brick's run, key `-brick`, is a run), and a
  triathlon race (`sport` `tri`) with Garmin's multisport activity. Another sport's activity never replaces a
  session that its own sport has planned that day.
- `get_daily_status`: on a day with two plan sessions (a swim and a run, a brick's ride and run) `plan` is the
  hard or long one, else the run, else the first, and `plans` lists every session of the day with its own
  `link_status`; the "Plan" line names each in turn, a swim in metres. A day with one session answers as
  before ([Daily status](docs/daily-status.md)).
- `get_weekly_status`: a multisport plan's `training_plan` adds `by_sport`, the same counts per sport with
  sessions that week (`swim`, `bike`, `run`; `tri` for a triathlon race), and the text names the done
  sessions per sport. A plan of one sport answers as before ([Weekly status](docs/weekly-status.md)).
- Garmin writes for multisport plans: `plan_commit`, `plan_apply_changes` and `plan_cancel` write rides
  (cycling, % FTP targets), swims (pool length, freestyle) and brick runs (a running workout "Coach Brick run" after
  its day's ride) through one workout path. A day's sessions are written swim, then ride, then run; only the
  sports the plan schedules (`plan_sports`; all three for a triathlon) are written, and another app's workout
  blocks a session only when it is the same sport. A plan body with more than two sessions on a day, two runs on
  a day (a brick run counts) or a slot twice is never stored or written.

### Changed

- `plan_review_week` no longer answers `run_only: true` for a bike or swim plan: it answers that plan's
  review. A run-only plan's review is unchanged.
- `plan_assess` and `plan_preview`: `feasibility.corrected_goal` and `corrected_goal_s` are null unless a goal
  time was given and is out of reach (`goal_vs_threshold`, `goal_vs_prediction` or `goal_unrealistic` failed).
  Before, they always carried the slower of Garmin's prediction and the threshold time, also with no goal, which
  read as a correction of a goal nobody set. `plan_assess` still gives Garmin's `prediction`; the plan's paces
  are unchanged.
- `plan_get`: when the stored plan says `rules_changed`, `stored.server_rules_version` gives the server's rules
  version beside the stored `rules_version`, and the note names both. `plan_get` with no `plan_id` answers the
  active plan, else the draft previewed most recently (as before; the docs now say so).
- Docker: `scripts/setup.sh` never rewrites a `COMPOSE_FILE` line of your own in `.env` (one it did
  not write, such as `compose.yaml:compose.caddy.yaml:compose.override.yaml`). When a choice needs
  another line, it stops, changes nothing and prints the line to use. Before, switching to a domain
  replaced it. [Docker](docs/deploy-docker.md)
- CI: `scripts/ci-compose.sh` has a fifth leg that runs `compose.history.yaml` in `full` mode with
  `PLAN_TOOLS=on` behind the test edge, and `scripts/ci-checks.py compose` checks its rules in both
  HTTPS modes; `pin-drift` keeps its pgvector tag equal to CI's Postgres tests. The Compose job's
  time limit is 40 minutes.
- CI: the full test leg's time limit is 60 minutes (it was 45). Its last 1.2.0 run took 34.0 minutes on a
  slow runner and the tree has grown since; a limit hit midway fails CI with no test result at all.
- The bike, swim and run planners share one weekly-volume chain (`plan_engine.assign_targets_for`) and a
  per-sport planner interface in `plan_multi`; plans of one sport are unchanged (G1-G12 byte for byte).
- Rule 7 (owner decision): the hold on a long run 5-13 days before a B race (at most 0.70 x the peak long run
  so far) now applies only to a B race that races a run, a `run` B race or a triathlon. A `bike` B race keeps
  its other protections in the runs (no run on its day, only easy runs in its window, the hard-day spacing and
  the first long run after it), and the long ride before it is still held. Before, a 10K with a bike B race
  lost km from its long runs in the 5-13 days before the race. No golden plan has a bike B race, so G1-G16 do
  not change.
- Rule 1 of the swims (owner decision): the long swim is the week's longest swim. In a week with a long swim no
  easy, technique or quality swim is longer than it; before, a swimmer whose recent swims were longer kept them
  beside a shorter long swim (a fictional 1.5 km plan: 2400 m technique and threshold swims beside a 1600 m
  long swim). What that holds back would go to another easy swim on a free swim day, but the week's split
  already gives every free swim day a swim when its metres allow one of 1200 m, so it is never a whole swim:
  those metres are not placed, and `volume_capped` says so with the numbers ("...; the other 1600 m are not
  placed: no free swim day for another easy swim", or, when the athlete's swim days are there but a calendar
  swim, a B race or another sport's session takes them, "no other swim day is open for another easy swim (the
  week's other sessions, a calendar swim or a B race take 2027-11-30)"), also within the rounding slack once
  they reach 100 m. This
  costs metres where recent swims are much longer than the race's long swim allows (at most 1.1 x the race), and
  most with few swim days, each at most the long swim: in the fuzz set (4000 synthetic plans) swim metres are
  13% lower in all, a strong swimmer's week of two swim days ends at about a fifth of its target (3109 of
  17200 m), 116 of 2494 plans with swims lose more than half of their metres and the worst 71%. A plan with no
  swim race (a run or bike race with `plan_sports` holding `swim`) sizes its swims for a 1500 m race, so every
  swim there is held at about 1600 m and the week at its swim days x that. The weeks after still grow from the
  week's target. The quality swims' dose caps (threshold 18%, intervals 10%) are shares of the
  week's metres before that hold, never so large that the week's quality work at its caps leaves under 70% of
  what it swims easy: as shares of the held metres alone, a week of two swims of at most a 1600 m long swim
  (3200 m) had room for neither the smallest threshold set (6 x 100) nor the smallest interval set (8 x 50),
  so every quality swim of such a week became a technique swim (`swim_quality_downgraded`), a triathlon
  block's included. A week with no long swim of its own (a deload, a taper week) stops at the last long swim,
  at its share of that week's target (at least 1500 m), and week 0 at the plan's first long swim: before, such
  a week kept its swims' sizes, so a deload swam more than the build weeks around it (a fictional 7000 m
  swimmer with a 1500 m race: 3 x 1800 m in the deload beside build weeks of 3 x 1600 m). A plan with no long
  swim at all (a sprint) keeps its swims' sizes. The load cap no longer cuts a long
  swim under the week's other swims or under 1500 m (the combined cap of a plan of several sports cut a reduced
  week's 1500 m long swim to 900 m). G12 (week 1: technique and easy swims of 1554 m, for 1646 m, beside the
  1600 m long swim; `volume_capped` with 200 m not placed), G15 (weeks 8 and 12: the technique swim 2100 m, for
  2200 and 2300 m, with `volume_capped`) and G16 (`volume_capped` names the metres not placed in weeks 10, 11,
  13 and 14, and now warns in weeks 5, 6, 7 and 9, where 100-200 m were left within the rounding slack; the
  threshold swims of weeks 11 and 14 are 7 x 100, for 6 x 100, as their dose cap is a share of the metres
  before the hold; deload week 16 and taper week 26 swim 2 x 1500 m, for 2 x 1600 m, and weeks 12, 16, 22 and
  26 say `volume_capped` with the 100-200 m not placed) change; G12 says `volume_capped` in deload week 8
  (100 m not placed; its swims do not change).

### Fixed

- A blocked date could move km to a free day through a quality slot (found by an extra property-test seed): when
  the block moved a quality slot that rule 4 then turned into an easy run, that easy run kept its km on a day the
  week without the block leaves free (7.0 km both ways, a fictional case). Rule 11's ceiling now caps every easy
  run of a week with a blocked date, after rule 4. No golden changes.
- A blocked day in a week whose long run is on the calendar made it a gap week (rule 3: no long run of the
  plan and a blocked run day), so the next long run got no +2 km step and the weeks after it planned shorter
  long runs (found by an extra property-test seed; 12.7 km, not 14.7, a fictional case). The calendar's long
  run is that week's long run, so the week is no gap, unless that run's own day is blocked. No golden
  changes.
- A blocked date could raise a week with a long run on the calendar (found by an extra property-test seed): the
  calendar's long run stood in for the week's long-run target after rule 3's gap had lowered it, so the easy
  runs took what the gap took (5.4 km against 5.2 km without the block, a fictional case). The share the
  calendar's long run keeps off the easy runs is now the target without the gap. No golden changes.
- A blocked date could raise a later B race week (found by the property test in CI): a blocked run day in a
  week with no long run is rule 3's gap, so the next long run got no step, and a B race week's long run, its
  share of that lower peak, could fall under the easy minimum. With no long run, rule 7 cut nothing and the
  easy runs took the whole week (8.0 km against 7.6 km without the block, a fictional case). A reduced week
  now scales the peak long run without the gap for rule 7's cut (`long_full`), and so does rule 3's late limit
  (0.80 x the peak long run) on the long run rule 7 cuts from, so the block moves no km to the easy runs (a late
  week placed 11.0 km against 10.8 km before). No golden changes.
- plan_preview's description now says what the calendar's own workouts do (they count toward each sport's volume,
  long session and quality, and in the load cap, which never cuts them) and that at most 2 days in a row hold a
  hard or long session of any sport.
- A plan of several sports gave a run's load-cap cut in metres ("run easy ... 5000 -> 4000 m"); it is in km now, as
  the sessions and a plan of runs only say. Golden G14 changes only in that text.
- A short 70.3's or full's brick run jumped from 20 to 35 minutes in its first peak week (the peak grew from at
  least 30, whatever the build reached), against `brick_held`'s "+5 ... each peak week". The peak now steps 5
  minutes from the build's last brick (15 without one). Goldens unchanged (their builds reach 30 or more).
- A brick run's structure was given in seconds ("2700 s easy at ..."); a time step of whole minutes, 10 or more,
  now reads in minutes ("45 min easy at ..."). Goldens G13-G16 change only in that text.
- A deload week could place more than the normal week before it (L1): a swim deload with more free swim days than
  its capped week swam more (418 of 4000 fuzz plans), and a ride or run deload scaled a target the week before
  never reached. Every sport's deload target is now held one rounding step under the week before as placed (its
  calendar's share counted), and the new check `deload_lower` (each sport, `run.deload_lower` ... in a plan of
  several sports) fails a deload that places more. Every golden lists the new check.
- A calendar session's volume did not count toward its week (coach review of D-cal, C1): only a long calendar
  session's share stayed off the plan's sessions, so a 10K week of 43 km beside 65 km of calendar runs got 17 km
  more of the plan's, and a calendar run's lost day moved its km onto the other runs. Every calendar session of
  a sport now counts toward the week (its km, minutes or metres; a run with only minutes at the easy pace; none
  given: one day's share), the plan's own sessions take what is left (new warning `calendar_volume`), and
  `acwr_floor` names the calendar sessions in the load it holds. G5's week 3 (two calendar runs) places 22.2 km
  before its load-cap cut instead of 25.5 km, and 13.4 km after it.
- A run or bike race's swims (`plan_sports` with `swim`) capped their long swim at 1650 m, 1.1 x a fixed 1500 m
  "race", so a swimmer whose recent swims were 2000 m long was planned 1600 m long swims. Decision L2 (best
  practice): a supporting swim's long-swim cap is 1.1 x the longest swim of the last 8 weeks, at most 4200 m and
  `max_long_swim_m`, never under the 1500 m long-swim minimum; `long_held` names it. The weekly ceiling still
  uses the 1500 m.
- `long_said` took any `acwr_cut` dated in a week as the reason any sport's long session was missing there: a
  ride's cut excused a missing long run, and the other way round. An `acwr_cut` now counts only when it names
  that sport's long session ("bike long ...", "long run ...").
- A rebuild of a plan of several sports on the last of a sport's days of the week (a swim on Wednesday and
  Thursday, rebuilt on Thursday) planned no long session of that sport that week and no warning said why, so
  `long_said` failed and `plan_preview` gave no commit token. `long_dropped` now says "this week has no long swim
  session: no swim day of the week is left after today", and the swims' `volume_capped` says "no swim this week
  after today" instead of "the week's 0 open swim day(s) each hold a swim already".
- A calendar workout is hard or long by the same rules in the plans as in `get_daily_status` (1.2.0 app test,
  item 1). The plans judged every calendar workout by its name alone, so a structured workout another coach
  wrote could be easy in the plan and hard in the status (a ride with power intervals), or the other way round.
  `plan_assess` and `plan_preview` now read the steps of the calendar's workouts of the next 14 days (at most
  14 reads, the cycling FTP when a ride's power target needs it) and classify them as `get_daily_status` does;
  the `calendar` field gives each one's km and `hard_basis` (`steps` or `name`). Daily status rules version 2:
  an unstructured workout named `fartlek` or `progression` is hard by name too.
- `get_daily_status` with plan tracking on and plan writes off said `no_planned_workout` on the plan's hard days
  (1.2.0 app test 9a): the recommendation read the Garmin calendar only, where such a plan's sessions never are.
  Daily status rules version 2: today's plan sessions that are not on the calendar count as planned workouts
  for the recommendation (hard or long as the plan marks them, done once tracking linked them), listed in the
  new `recommendation_plan`. Flags and level are unchanged.
- `get_daily_status`'s `thresholds_athlete.ftp_w` (and the lactate-threshold values) read `null` both when Garmin
  has none and when no planned workout needed it, so it was not read (1.2.0 app test 9c). The new
  `thresholds_read` lists the `thresholds_athlete` keys the status read from Garmin; a null outside it was not
  read (a null inside it is listed in `missing`, as before).
- `plan_review_week` with no `week_start` on a plan's first days refused "week_start is not a week of this plan"
  (1.2.0 app test 9d): the default week, the last week that has ended, came before the plan's first week. It
  now answers "No data: no week of this plan has ended yet; the first review is possible on" the plan's first
  Sunday, before any Garmin read; an explicit `week_start` outside the plan is still refused.
- The calendar's long and hard sessions count in the plan, in every sport and plan (1.2.0 app test, item 1.5).
  The plans placed their own long run and quality sessions beside the calendar's: a week with a long run on
  the calendar got a second long run, or one the day after, and a week whose long run had no day spread the
  long run's km over its easy runs (G5's week 3 had three 11.9 km easy runs beside an 18 Dec long run). Now a
  long calendar session of a sport (`get_daily_status` calls it long, or it is at least 0.8 x the week's long
  target) is that week's long session: no other long session of the sport that week nor within 2 days of it,
  and its share of the week's target stays off the other sessions. A hard calendar session takes one of the
  week's quality sessions of its sport. Warnings `calendar_long` and `calendar_quality` name the calendar's
  date, and the new invariant `calendar_counted` checks every plan. Goldens: G5's week 3 (no long run, easy
  runs of 8.5 km before the load cap; the cap's floor is 0.6 x the target less the long run's share); every
  golden's `checked` gains `calendar_counted`. A week with several long calendar sessions names them all in one
  `calendar_long`, and a swim week whose long swim is the calendar's keeps rule 1 of the swims (no other swim
  longer than its long-swim target); its `volume_capped` gives the calendar's share before "the other ... m are
  not placed", so the numbers add up as read (the target less the swims and that share).
- A blocked date could make a week's long run longer (found by the property test after the long-run yield
  above): a week with a blocked date never yielded its long run, so blocking the day of the easy run the yield
  had made room for gave the long run back its yield (4.6 to 4.7 km, a fictional case). A week with a blocked
  date now yields as the week without it would, and an easy run that would go on the blocked date is not placed
  (the date's share, dropped, not moved). No golden changes.
- The docs did not say why a plan's peak week can have a shorter long run than its build weeks, or below what
  shortfall a ride week says nothing (owner's Claude-app test, 2b and 5c; both by design). They now do: within
  `late_long_days` (21 days for a half, a marathon and a triathlon's run, 14 for a 5K or 10K) no long run is
  over 0.80 x the peak long run, so a "peak" week inside that window runs less than the build (the phase names
  the volume's build-up, not the long run's); and a normal ride week 10% or less under its target
  (`cut_long_yield_share`) has no `volume_capped`.
- Nothing checked that the same athlete and race give the same plan however the request is put (owner's
  Claude-app test, process gaps: the week-1 load cap beside swims or rides, and a swap with no sport refused
  where the swim swap went through). New parity tests: a run race beside rides or swims keeps the runs-only
  plan's long runs; a swap with no sport goes through, to the same days, whenever the swaps of each sport do;
  a plan's stored inputs rebuild it and resolve the same quality counts, and no normal week places more
  quality sessions of a sport than its resolved count.
- A 70.3's or a full's brick run stopped growing at 30 minutes for the whole build and could end under the
  45-minute peak with no word (owner's Claude-app test, 2d): the build's ramp capped at 30 and only the peak
  weeks counted on from there. After 30 the build now adds 5 minutes every other week up to 45, a peak week runs
  5 more than the build's last, and a triathlon whose brick run never reaches its peak has the new warning
  `brick_held`. Goldens G14 and G15 reach 45 minutes in their build, G16 in its peak (only their brick runs'
  minutes and km change).
- A triathlon's long run could sit at the athlete's longest recent run for the whole plan, over the race's need
  and up to three quarters of the week's run km, and no plan said when a long session stopped growing (owner's
  Claude-app test, D-long, 2a and 2c): rule 3's history floor held the long run whenever 0.5 x the week was
  under it. A triathlon's history floor is now at most what the run leg needs (the leg, at least its distance's
  smallest long run, at most the long-run caps: a 70.3 21.1 km, a full 30-32 km), the long run steps from there
  and is never over 0.55 of its week (a week that places fewer runs than its km need says so: new warning
  `long_run_share`); a run race with rides or swims keeps the runs-only long runs. A long session of any plan
  and sport unchanged in 6 or more normal weeks in a row has the new warning `long_held`, naming what holds it
  (a cap, the longest recent session, the week's volume). Golden G13's long run builds from 10 km in week 1 to
  12.5 km (it held 12.5 km from week 1, the athlete's longest recent run; the sprint needs 8 km); G7-G16 gain
  `long_held` (G7, G8 a run's time cap; G9, G10 a ride; G11, G12 a swim's cap; G13 the run and the ride; G15
  the ride and the swim; G16 the swim); no other session changes.
- A plan of several sports could hold three or more hard days in a row (owner's Claude-app test, D-hard): D5 keeps
  hard run and bike days apart and hard swims apart, so a land day and a water day alternated, as in a full's
  quality ride Tuesday, long swim Wednesday and threshold run Thursday before the weekend's long ride and long run.
  At most 2 days in a row now hold a hard or long session of any sport (the calendar's, the race and the B races
  counted, the two days on each side of the week too); the weekend pair is two, so the days around it hold none. The
  week layout keeps it as it keeps D5 (a defaulted quality count steps down, warning `quality_reduced`; a calendar
  week drops two of three long sessions before all); a week no layout fits so is laid out with 3 days in a row, then
  without the limit, and the new warning `hard_days_relaxed` names the days, never `no_week_layout`, and a week left
  no layout by the week before is laid out again with that week (then every week before) free of it. New invariant
  `hard_days_in_a_row`, which also refuses an override that makes such a run. Golden G15 (its swim days leave the
  long swim only Wednesday) keeps the quality ride alone beside its long sessions: its quality runs and swims step
  down; G16 puts its quality ride on the long swim's day in 5 weeks (its easy runs there are fewer and longer, the
  week's km the same within 0.3 km), drops one more B-week long swim (its long run Friday, long swim Saturday and
  long ride Sunday become the weekend pair), and its rested Tuesday now relaxes week 20's growth cap
  (`override_relaxed`); G13's what-if variant changes.
- A `swap` with no sport in a plan of several sports was refused `no_adjacent_hard` where the same swap of one
  sport was applied (owner's Claude-app test, 3b): the run planner's own check counted every pair of hard days
  in the week, those already there included, and every sport's hard day with no D5 groups, so two easy runs
  beside a long swim and a quality swim could not swap. A swap now fails only a pair of hard days it makes, and
  in a plan of several sports the plan-wide `no_adjacent_hard` (D5's groups, the long pair) judges it. A test
  checks that such a swap gives the swim swap's days. No golden plan changes.
- A triathlon's run had two bases for its longest run (owner's Claude-app test, 5d): the feasibility's
  `long_run_km` reads the leg distance's smallest long run (16 km for a 70.3's half, 28 km for a full's
  marathon) and `long_short_of_race` 0.8 x the leg at most the run planner's longest run (16.9 km, 25.6 km), so
  a fictional full's 27.5 km longest run failed the check with no warning and a 70.3's 16 km passed its check while the
  warning said it was short. Both now read one limit per leg, the higher of the two (`tri_long_limit`; the ride
  and swim the same way), and a test checks on every triathlon that a failed long check has the warning naming
  its sport, and the reverse. Goldens: G14 and G15 (70.3s) check `long_run_km` against 16.9 km (still passed),
  and G16's run warning names the 28 km a full's marathon leg needs, for 0.8 x 32 km.
- The combined load cap of a plan of several sports never cut a strides run, though its body is easy km and a
  plan of runs only shortens one (owner's Claude-app test, 4): with the calendar's sessions taking a run day,
  a run beside swims or rides put the week's easy km into one strides run the cap could not touch, and the days
  after it stayed over 1.3 (`acwr_floor`, "nothing left to cut"). The cap now shortens a strides run's easy
  body as it shortens an easy run (never under the easy minimum, so the strides run stays), and `acwr_floor`
  no longer lists it among what the cap never cuts. A test checks that week 1's runs beside swims or rides
  are at most a tenth over the same runner's plan of runs only unless the cap says why. No golden plan
  changes.
- A long run that left the week's other km under one easy run, with a run day free, planned the long run and
  nothing on that day, and said nothing: a half's deload on three run days ended 22% under its target, and a
  run beside other sports with a 7 km week planned a 4 km long run and nothing else, so each week, growing from
  what was planned, fell (the 5.1 fix below gave such a run its long day). Once the week's other fills had
  their turn, such a long run is now shorter by what one easy run needs and an easy run takes the free day,
  else the week has easy runs instead (`long_run_dropped`; the `long_cap` invariant does not count such a week
  as one that owed a long run); a leftover within a tenth of the week keeps the long run, as the rides do.
  Goldens: G2 (week 4, the deload: a 6.2 km long run and a 4.0 km easy run, for a 7.5 km
  long run; 15.2 of 15.2 km, for 12.5) changes. A repro test of a small 5K week moves from 12 to 10 km a week:
  at 12 its deload planned 5.8 of 9.8 km this way and the weeks after grew from that.
- A plan of several sports gave a sport more quality slots in its week layout than that sport's planner fills
  (owner's Claude-app test, 5.1): a half with rides kept two hard run days in its base weeks, whose run kinds are
  strides and one threshold run, so the long ride had no day ("a supporting sport's long session yields first")
  and the second hard day held an easy run; every check passed, as nothing placed broke a rule. The layout now
  gives each sport no more quality slots than its own kinds for the week hold (the run's hard kinds, every
  quality ride, the threshold and interval swims; a technique swim takes no slot, as before), and a new check,
  `slot_unused`, fails a long or quality slot left empty with no warning saying why. A test re-runs each week's
  search with what the planners placed and fails when a slot the layout dropped fits there. Goldens: G13-G16
  list `slot_unused`; G15 and G16 put the base weeks' technique swim on the day the empty swim slot held (the
  easy swim or ride moves to the other day; the same sessions and totals).
- A deload whose long session the deload factor took under the sport's minimum planned none and said
  nothing (owner's Claude-app test, 5.6): a 10K with swims had no long swim in weeks 4, 8 and 12 (its 1600 m
  long swims x 0.75 are under 1500 m), while a 70.3 kept one; a 70.3's deloads had no long ride (the leftover
  beside it was under one easy ride, so it went). Such a deload now swims a 1500 m long swim when the week holds
  at least 3000 m and ends 14 days or more before the race (a long calendar swim that week stands in for it, as
  in a normal week, `calendar_long`), and keeps a long ride shortened by what one easy ride
  needs while it stays over 90 min; otherwise `long_swim_dropped`, `long_ride_dropped` or `long_run_dropped`
  says why, with the numbers (a normal week's long ride that goes, a long ride or run the late-long limit takes
  under its minimum, and a run week whose every long-run day sits next to a hard calendar session, which had
  `long_dropped` only when the run had no day at all, say so too). A new plan-wide check, `long_said`, in every plan: each normal or deload week of a sport with
  long sessions holds one, or a warning dated in the week says why (a week too small for one by the sport's rule
  3, a B race, a blocked date, a long or hard calendar session of the sport or the athlete's own edit needs no
  word; the calendar's `calendar_long` says why, also for a calendar session that is long only by its size
  against the week's long target, and for a week whose days for one are within 2 days of another week's long
  calendar session; `slot_unused` reads it too). Goldens: every plan lists `long_said`; G10 (week 4: a 130-minute long ride for three 55-minute easy
  rides), G12 (weeks 4 and 8: a 1463 m long swim for an easy one; the next week's quality swim moves off the
  Monday after it; week 8's 211 m not placed are now said), G14 (week 8: a 95-minute long ride; week 4 says why
  it has none), G16 (week 8's long ride; weeks 12 and 16 a 1500 m long swim, week 16 then 3000 of 3200 m with
  `volume_capped`; weeks 4 and 8 say why they have no long swim and week 4 no long ride) and G5 (its heavy
  TrainingPeaks week says `long_dropped`; its sessions are the same) change.
- A plan of several sports whose week needed more 45-minute easy rides than it had days that leave the runs
  room put the last ones on a run's day, and the runs lost that day's easy run: G15 warned "easy runs stop at
  the easy cap" in 14 normal weeks. Such a week now rides fewer, longer easy rides (the same minutes, up to 90
  min; not in a B race's window) on the days that leave the runs room, and each keeps the floor of the
  45-minute rides it stands for, so the combined load cap cuts no more of the rides than before. G15 changes:
  runs from 1195.4 to 1235.2 km (weeks 13-32 reach their targets; week 30, 37.0 to 43.8 km), rides from 12178
  to 12233 min (the 5-minute split rounds less away), the 14 warnings gone; weeks 1 and 11 move a ride the
  same way (the same totals). G13, G14 and G16 do not change.

- Four running-plan edge cases where a cap or a blocked date could raise a day or a week, found by property
  tests; present since 1.1. The planned-ratio cap could raise a week's target (a blocked week's 100 m rounding
  allowance counted the sessions placed, not those of the week without the block); a blocked date could move
  km to a day that runs nothing without it; and the `long_cap` check failed a marathon or half plan whose long
  run rule 7 had made easy (under 10 days after a full-distance triathlon B race) or a fixed hard session
  kept off every day it may go on. G1-G8 are unchanged.
- A swim plan's quality swim left alone in its week (the other swim day blocked or taken) could break the
  easy-share rule (at least 70% of the week's metres easy, `easy_share`): it becomes a technique swim, else an
  easy one (warning `swim_quality_downgraded`).
- With one open swim day this week, a swim, triathlon or multisport plan put the week's whole start volume into
  one easy swim the day after today (3.5 km, 81 minutes from about 3.5 km a week), and the planned-ratio cap
  failed in week 0 with no B race or override. Week 0's easy swims are now never longer than a week's long swim
  (0.40 x the start volume, at least 1200 m). G1-G15 are unchanged.
- A rebuilt bike or swim plan (`plan_preview` with a `plan_id`) dropped the weekly review's accepted cut (the
  week went back to its size before the cut, and a swim plan's next weeks grew from it) and the B races that
  had passed (its B weeks became normal or deload weeks). Both are kept now, as in a run plan: the cut through
  `plan_basis` (`bike_cap_min`/`swim_cap_m` and the review day), the B races from the stored version
  ([rebuilds](docs/training-plan.md#weekly-review-and-what-if-in-every-sport)). Swim rebuilds also no longer
  fail `long_cap` and `long_step` after week 3 (the long-swim step counted from the start's longest swim, not
  the last ended week's), no longer plan a quality kind swum earlier that week again, and keep one B race
  session on a B race's day. A rebuilt bike plan's volume chain goes on from the stored start and the stored
  weeks that ended by today (`plan_basis` now also stores `v0_raw_s` and each week's `base_s`), as a swim or run
  plan's does; before, it restarted from today's snapshot, and rebuilt on its long-ride day the stored long ride
  was judged against a smaller target (`growth_cap` or `long_cap`, no commit token on most Saturdays). A stored
  quality swim reads its easy parts back as easy, so a swim plan rebuilt on the Thursday to Saturday of a week
  after its quality swims no longer fails `easy_share`.
- From the 1.2.0 review and its re-review, in running plans (G1-G16 unchanged):
  - A 5K or 10K race week whose only other run was the short sharpener failed `easy_share` (no commit token):
    the engine counted the A race's own time in the 80% easy share, the invariant did not. Both leave races out
    now, and a race-week quality session that would break the share becomes strides of its km.
  - Small weeks no longer lose their long run: with two quality sessions, or one, too big for the week's target
    the last quality session goes first (warning `quality_too_small`), so a 5K beginner at 12 km a week keeps
    long runs and grows instead of shrinking below the starting volume.
  - The weekly km and long runs never collapse. Without a recorded long run the long runs started at 2 km and
    shrank; a lone quality session could be dropped and leave a week empty; and a week that plans nothing on
    today (a plan built on a Monday) counted that day as a shortfall, so a Monday-only runner got a plan of 0
    km weeks that passed every check. Long runs now step from at least the 4 km easy minimum (none under it, also
    around a B race: warning `b_race_capped` "no long run"), a lone quality session becomes an easy run, today
    and the days before it are capacity, and the weeks grow from at least 0.78 x the starting volume (rules key
    `base_floor_of_km0`), never above what a clean week of the run days places (below). The invariants say so: `growth_cap` fails a normal week with a 0 km target, `long_cap`
    a long run under 4 km, for every distance.
  - `q1_to_strides` warned about a strides run that the blocked-date ceiling or, afterwards, the ACWR cap had
    removed; such a week now says `q1_dropped` (the combined load cap of a plan of several sports never cuts a
    strides run).
  - The 0.78 x starting-volume floor lifted weeks above what their run days hold when the shortfall was the
    easy-run cap or the run days, every week: a 10K runner at 61 km a week on 3 days lost every quality
    session of the build to the 80%-easy check, and each deload (30.7 km, with a threshold session) was
    heavier than the build weeks around it (25.4 km). The floor is now at most what a clean week of the run
    days places, so it still lifts a week a fallback emptied, and the deload, B-race, taper and race weeks
    scale the normal weeks as placed (a taper never above the last one). The invariants say so: `deload_depth`
    and `a_taper` fail a deload or taper week above the normal week before it as placed.
  - A long run rule 7 holds under the 4 km easy minimum around a B race no longer leaves its week short or
    empty: the week keeps one easy run of the minimum and the rest counts as the B-race cut.
  - The first long run after a B race goes by dates: it is the long run of the first long-run day after the
    race's recovery days (or the day before or after it), whether or not a long run is planned that day. It
    was "the next long run placed", so a runner of 5 km long runs, whose held long run fell under 4 km and was
    not planned, had no long run for the rest of the plan (42 of 2,000 low-volume plans with a B race), and a
    rebuild could hold a different one. The half-distance triathlon's "Run up to" note goes on that long run
    too (none when no long run is planned on its day).
  - A blocked date no longer gives a later week more km when rule 7 holds that week's long run: the cut counts
    from the long run the week would have without rule 3's gap after the blocked week (a marathoner at 15 km a
    week planned 20.6 km instead of 18.9 km three weeks after a blocked long-run day).
- From the 1.2.0 review and its re-review, in triathlons and plans of several sports:
  - A run race with rides (`plan_sports` `run,bike`) lost every quality run and ran long on Tuesday all plan:
    the long ride took Saturday first and the step-down cut the race's quality runs before the supporting
    ride's. The race's own sport now comes first: its long session keeps its own day and the supporting
    sports' defaulted quality sessions, then their long sessions (warning `long_dropped`), yield before it.
    Only when nothing fits does its long session move to another day (warning `long_day_moved`); with the long
    run on Monday, every week keeps Sunday free of hard sessions for next week's long run (a Monday long run
    with rides failed `no_week_layout` at week 2).
  - With the default days an olympic, 70.3 or full plan had no quality run at all (the long swim took the only
    free midweek day). A long swim may now share its day with a bike or run quality session (`swim_share`),
    so the default week is the documented one: the quality ride and the long swim Tuesday, the quality run
    Thursday, the long ride Saturday (brick in build and peak), the long run Sunday.
  - The long pair is one way by default: the long ride (and its brick), then the long run the next day. A long
    run the day before the long ride was laid out and passed the check (the same move as an override was
    refused). The other order is kept only when the athlete chose it: a `long_run_day` the day before the
    `long_ride_day` (or the `brick_day` in a brick week) they gave keeps both days (warning
    `long_run_before_ride`).
  - A long day the athlete gave in a triathlon (`long_ride_day`, `brick_day`, `long_run_day`, `long_swim_day`)
    holds until no layout fits with it; then the last attempt tries every day (warning `long_day_moved`), and a
    week that still fits nothing on its days (three days a week with a brick) drops one long session (warning
    `long_dropped`) unless a quality count was given. Before, a triathlon on Tuesday, Friday and Saturday with
    `brick_day` sat failed `no_week_layout` ("no day fits the long swim"). The layout search also finds the
    long ride itself on the brick day when only the brick's day is set (found by property tests; no plan
    changes).
  - A quality count given equal to a sport-alone default (`quality_per_week=2`, `swim_quality=2`) was read as
    "not given" and stepped down to the coordinator's default. It is kept now (the inputs record it as
    `quality_given`), or the plan fails with `no_week_layout`, as for any count given; `plan_assess` and
    `plan_preview` take `quality_per_week` empty for the default. The `quality_per_week_2` and
    `swim_quality_2` what-if variants plan two sessions.
  - A swim never runs longer than the long-swim cap or the longest recent swim (at least 1500 m); before, a
    week with few swim days put its metres into one easy swim up to three times the long swim (4400 m beside a
    1600 m long swim). The rest is not placed (warning `volume_capped`). In a week with a long swim no other
    swim is longer than that long swim either, unless a swim of the last 8 weeks was (at least 1500 m), so the
    long swim's 400 m step holds for every swim: a new full-distance triathlete got a 4100 m threshold swim
    beside a 2800 m long swim. What only the week's long swim holds back still counts as placed for the weeks
    after. G16 changes (week 1's and 2's Thursday swims to the week's 1800 m long swim, so the load cap cuts
    less); G1-G15 are unchanged.
  - A short plan for a triathlete with no recorded swims failed `swim.peak_long_timing` (no commit token): a
    long swim's lateness was judged on the preferred long-swim day, not the layout's day it goes on. A swim
    plan whose long swim a blocked day or a hard swim moved to another day near the race failed the same way;
    lateness is now judged on the day the long swim is swum.
  - Custom legs with a bike leg under 20 km (documented 5-200 km) were refused with an error about
    `distance_km`; such a leg follows a 20 km ride's rules. Legs in km stay whole metres (`1.001` was
    1000.9999999999999 m).
  - A stored multisport plan previewed again (`plan_preview` with `plan_id`) failed `one_run_per_day` on its
    legal swim+run and ride+brick days, and on a swim B race day that also holds a run (every session counted
    as a run; a B race now counts as one only when it is a run or a triathlon), so no commit token; and on a Thursday
    to Saturday it failed with `no_week_layout` ("Invalid input"). The current week now plans what still fits
    after today (warnings `quality_reduced` and `long_dropped`, "this week").
  - The combined load cap could cut a long run under the run's own floor (a 10K's 6 km long run to 3.6 km, under
    the 4 km easy minimum); it keeps the distance's smallest long run, as in a plan of runs only.
  - `plan_preview(accept_changes)` on a triathlon stored inputs without `tri_preset`, `legs` and `brick_day`
    (the version's inputs could not be checked again); every input now reads back as it was stored.
  - `plan_review_week` proposed A4's slower pace bands for the runs of a triathlon or a plan of several sports;
    accepting it stored `easy_band_slowdown`, which such a plan refuses (its inputs could not be checked again).
    There A4 now only cuts next week's runs, as for rides and swims.
  - A brick recorded as one Garmin multisport activity was tracked as ride `replaced` and brick run `missed`;
    it now settles both (partial under 80% of their planned minutes together). One whose legs Garmin lists
    without the run (stopped after the ride) settles the ride by its own minutes, and the brick run is missed.
  - The `plan_preview` description and the docs said B races are not for a plan of several sports and listed
    three kinds; all seven are accepted.
- Bike and triathlon plans that never built up, found testing 1.2.0 on a real account
  ([Plan rules v4](docs/training-plan.md#plan-rules-v4)):
  - A week 1 the calendar filled set every ride and swim week after it: the ride and swim chains now count
    the calendar's share of a week and a leftover under one session as placed, and never grow from under
    0.78 x the start, as the runs do. A plan_review cap still sets the weeks after.
  - A long ride whose rider's longest recent ride was past 0.45 of the week never grew; it now builds toward
    the event's expected duration (within 0.60 of the week, the event's cap and the 20 min step), and
    `plan_assess` projects it. G9, G10, G14 and G16 change with it.
  - A bike week too small for a full quality set gets the short set (`quality_shortened`) instead of none;
    a quality ride trimmed for the long ride says `quality_too_small`; a triathlon's brick week that has no
    day for a run quality session says so (`brick_run_quality`, below); full ride days and a week without swims say `volume_capped`; a
    triathlon's `peak_capped` names the preset's split that holds it instead of the sport's own rule.
  - `plan_preview` answers `calendar`, the calendar's own sessions of the next 14 days, which the plan works
    around and its load cap counts.
  - New checks: `growth_cap` (each ride and swim plan) fails a plan whose normal weeks never reach 0.9 x the
    start with no warning that says why, and `quality_said` (a plan of several sports) a build or peak week
    without a quality session of a sport that has them, with no warning (an applied `rest` or `easy` override
    that took the week's session of the sport says why too).
  - A triathlon's brick weeks planned no run quality session at all (the brick run stood for it), so a real
    70.3 had 13 build and peak weeks without a hard run. A brick week now keeps one run quality session when a
    layout fits it (one hard session a day, D5, nothing hard the day before or after the brick); only when none
    fits does the defaulted run count step down, with `brick_run_quality` naming the weeks. With the default
    days the quality run goes Thursday, so the quality swim steps down in those weeks too (`quality_reduced`),
    as in the other weeks. G13-G16 change with it: each brick week gains a threshold or interval run (G13 6,
    G14 11, G15 14, G16 11 weeks); G13 and G16 lose the brick weeks' quality swim, G15's runs end under target
    in those weeks (`volume_capped`: the quality run is shorter than the easy run it replaces), and G16's
    Tuesday rest now takes a quality ride.
  - Keeping the brick weeks' quality run then took the quality swim from every build and peak week of a
    triathlon on the default days (a week holds a quality run or a quality swim beside the long sessions, the
    quality ride and the brick, not both), so the owner's real 70.3 and sprint had no threshold or interval swim
    in the whole plan (`quality_reduced` named about 27 weeks). Owner decision: such weeks now alternate. A layout
    that holds both is still taken first (a quality swim may share its day with an easy run or ride: with
    Wednesday as a swim day a sprint keeps all three every week); when none does, a defaulted sport that had no
    hard quality session in the previous normal week steps down after the others (`MultiLayout.turn_order`), so
    the quality run and the quality swim take turns week by week (the quality ride keeps its place, last). Deload,
    taper and race weeks keep the ladder's order, and a quality swim that is no hard session (a base week's technique swim, or a set over its dose cap
    even at the swim's peak week or in the metres the week's swims place) never takes a turn from a hard run. A rebuild lays out the weeks over by today
    again, as first built, only for whose turn it is, so the weeks left keep their turns. `quality_reduced` and `brick_run_quality`
    say in how many of their weeks the other sport took its turn; `brick_run_quality` now reads "no week layout
    fit one beside the brick and the week's other quality sessions". On the default synthetic 70.3 the build and
    peak weeks hold a quality swim in 6 of 11 and a quality run in 5 of 11 brick weeks (before: 0 and 11). G16
    changes: 6 of its 11 brick weeks (11, 14, 17, 19, 23, 25) swim a threshold set instead of the run's
    threshold session (`quality_reduced` swim 19 -> 13 weeks, `brick_run_quality` 6 weeks); week 19, whose
    Tuesday rest took the long swim and the quality ride, now keeps a sweetspot ride (Wednesday) beside the
    threshold swim, so its rides plan 252 min (245) and `override_relaxed`'s week-20 growth limit reads 272 min
    (265); the summary's hard sessions move from the runs to the swims (run 44 -> 38, swim 18 -> 24, bike 46 ->
    47) and the what-if variants list `brick_run_quality` among the warnings they add or remove. G13's sprint
    swims 3400 m a week, too little for a threshold set (`swim_quality_downgraded`), so its swim never takes a
    turn and G13 is unchanged; so are G14 (no swims planned) and G15 (its swim days Wednesday, Friday and Sunday
    hold every quality session).
  - A normal week of a plan of several sports whose quality run is shorter than the easy run its day would hold
    (the layout leaves the run few days, every easy run at the easy cap) ended short of its target, and the weeks
    after grew from what it placed: each such week lowered the run chain again, and the targets of a sprint whose
    run share held the ceiling at the start fell under it for the rest of the plan (release review RL-4; a
    fictional 40 km a week triathlete's to 34.0 km, now 37.5 km, what its three run days hold with easy runs). That shortfall now counts as placed for the next weeks' growth
    (`plan_engine.quality_credit`: the sum of easy cap - quality run, at most what the week ends short; the
    growth_cap check counts it too), while deloads, the taper and the race week still scale the km placed. The
    `peak_capped` text that names normal weeks under a ceiling held at the start now says what is left: "every
    easy run at the easy cap on the run days the week layout leaves (volume_capped; a quality run shorter than
    an easy run counts as placed)". No golden plan's targets change (G15's credited weeks were already at their
    target through rule 2's floor).
- From the Claude app test of the 1.2.0 release candidate (session content and labels):
  - A 10K long run of 17.7 km came with a pace band whose slow edge (6:04/km) made it 1:47, over the 10K's
    1:45 cap: the cap read 0.70 x LT (5:57/km), not the band the marathon prediction anchors. The cap now
    reads the band's slow edge as shown (the slower of the two), so km x that pace is within `long_max_s` for
    every distance, also in the run planner of a plan of several sports. G1's long runs fit 3 h at 6:51/km
    (peak 26.8 -> 26.2 km) and G13's 1:30 at 7:09/km (12.6 -> 12.5 km); the other golden plans fit already.
  - Race-pace steps were labelled `mp` (marathon pace) in plans for other distances (a 10K's race: `10.0 km mp`).
    The structure text now says `race pace` outside a marathon plan, and a half's race-pace session is the
    Garmin workout "Race pace", not "Marathon pace"; a race of the marathon's length is unchanged. G2, G3, G6-G8,
    G14 and G16 change only in that text.
  - A sprint's 750 m swim leg was shown as 0.8 km (`race.legs_km`, the race session's structure). A
    triathlon's `race` (in `plan_preview`, `plan_get` and `plan_assess`) now gives `legs` with `swim_m` in
    whole metres and `bike_km`, `run_km`, and the race session says `swim 750 m`. G13-G16 change only there.
  - Long swims had no warm-up or cool-down (one continuous swim), though every swim is documented with both;
    they now have the easy swims' warm-up and cool-down around the continuous swim, the same metres in all. An
    easy swim whose main set was just over 8 x 200 became 4 x 400 (2300-2500 m swims); 400s are now for a main
    set of at least 5 x 400 that 8 x 200 and 300 more warm-up cannot hold. G11, G12, G15 and G16 change only in
    those swims' steps, structure and minutes.
  - A swim plan whose week 1 had no Tuesday or Thursday swim (the athlete's club swims were on the Garmin calendar
    those days: fixed sessions the plan keeps, as documented) said only "no open swim day" when it dropped the
    threshold swim. `long_swim_dropped` and `swim_quality_dropped` now name the calendar's swims that take the
    week's swim days. No golden plan has either warning.
  - A 10K plan with a bike B race on 13 Feb and a swim B race on 31 Jan held its long runs of 31 Jan and 7 Feb at
    12.3 km "around a B race". That was the bike race's rule 7 (5-13 days before it), as documented: a swim B
    race shapes no run. The run's `b_race_capped` warning now names the B race and how ("13 days before the bike
    B race on 2027-02-13"). G1, G7 and G16 change only in that text.
  - The speeds a plan assumed were not named: a triathlon's `race_estimate` said "with assumed speeds
    (transitions 5 min)" and named neither the recorded speeds it used nor, beside a fallback, the others. It now
    names every speed and its source (recent activities or assumed). A swim plan with no threshold and no
    recorded swim time (minutes at an assumed 2:23/100 m) has the assumption `swim_speed_assumed`, and brick runs
    measured at the fallback jog pace `brick_pace_assumed`. G13-G16 change only in the `race_estimate` text.
  - `plan_review` A4 (easy and long bands 3% slower) kept every long run's km, so a long run that fit its time
    cap at the plan's band ran over it at the slower one (a marathon's 26.8 km at 7:04/km: 3:09 for a 3 h cap).
    A4 now shortens such a long run to fit `long_max_s` at the slower band's slow edge, and a plan rebuilt with
    `easy_band_slowdown` caps its long runs there too (`long_time_cap`). No golden plan has a slowdown.
  - A long ride rule 7 held for a B race said only "held at 125 min around a B race (rule 7)", as the run's
    long run did before. The ride's `b_race_capped` now names the B race and how, like the run's ("8 days
    before the olympic triathlon B race on 2028-04-23", "the first long ride after the ..."), and so do the
    texts for a long ride too soon after a B race and for the window's easy rides. G16 changes only in that text.
- From the Claude app test of the 1.2.0 release candidate (plan tools):
  - A ride's or a swim's override (`cap_long` in `minutes`, or with `"sport": "bike"`, or in `m`) was refused
    before it reached `plan_preview`, by the server's argument check that still knew only the run's fields,
    with "check the arguments against the tool description". These edits now reach `plan_preview`.
  - Every refused argument of a plan tool now names the argument and the rule (a bad override gets the words
    `plan_preview` itself would use), not the generic "check the arguments against the tool description".
  - `plan_preview(plan_id=...)` whose every override was refused dropped the call's other new inputs (a new B
    race, say) and answered the stored version. It now builds a new version from those inputs and lists the
    refused edits; only a call that changes nothing else answers the stored version.
  - A bike, swim or multisport plan's `what_if` left in variants that were the base plan again (every delta 0,
    the same sessions, verdict and warnings): they are now left out. A variant that changes sessions but not the
    volume keeps its zero deltas. The run plan's `what_if` is unchanged.
- From the release review of the app-test fixes:
  - A triathlon's build week capped with `cap_week_km` (say 3 km of runs) held no run quality session, and
    `quality_said` failed the plan (no commit token): the athlete's own applied edit now says why, as an applied
    `rest` or `easy` edit does. Found by the multisport property; every triathlon golden plan showed it.
  - A swim week that ended under its target with no warning failed `growth_cap` (no commit token) when every
    normal week stayed under the start: a blocked swim day whose share left the week's other swim day under the
    shortest swim (a week of no swims), or a week whose one open swim day held the long swim (a swim race beside
    runs, Monday a rest day). Such a week now says `volume_capped` with the reason ("week 1: swims 0 of 2000 m:
    the blocked date(s) 2026-11-30 take their share (1000 m); the 1000 m left is under the shortest swim (1200 m)
    ..."). Found by the swim and multisport properties; no golden plan has such a week.
  - One blocked date on a triathlon's run or bike quality day made the plan fail `quality_said` (no commit
    token): the week layout did not know the blocked dates, and the sport's planner left the session out with no
    word. The layout now puts no long or quality slot on a blocked date (the session takes another day when one
    fits; else the week's count steps down or a long session drops, warned "week(s) with blocked dates"). A
    layout quality day a planner still cannot take (too close to the race) warns `quality_dropped`, and a
    quality swim a week is too small for beside its long swim warns `swim_quality_dropped`. No golden plan has
    a blocked date.
  - The long ride's event part (up to 0.60 of the week) left a small week's leftover under one easy ride, so the
    week held only its long ride and the leftover counted as ridden: a 1 h/week rider planned 30-45% under
    target in normal weeks, with deloads and tapers bigger than the build weeks around them, and a 3 h/week
    70.3 lost its midweek easy ride all plan. Such a long ride is now shortened so one easy ride fits (never
    under its room without the event's part), or, in a reduced week or when that room is under one easy ride,
    gives way to easy rides. G9, G10, G14 and G16 change in those weeks (G9 weeks 5-6, G10 week 4, G14 and G16
    weeks 1, 4 and 8: the week now holds its target with an easy ride, or three easy rides in a deload).
  - A bike plan rebuilt once a ride of the current week was past failed `growth_cap` and `a_taper` on weeks
    the builder placed unchanged (no commit token): the check took the week's carried rides off its credit
    twice.
  - A plan of several sports whose other sessions took a swim day each week (a 7000 m/week swimmer on two
    swim days placing one 1600 m long swim a week) failed the swim `growth_cap` check with no warning that said
    why (no commit token). Such a normal week now warns `volume_capped`, naming the swim days the other sessions
    take. The one-swim weeks themselves are as before; another swim day leaves room.
  - A bike week whose open long-ride days all sat next to a hard or long day (a long run on the calendar the
    day before Saturday, with `bike_days` tue,thu,sat) planned no long ride and no quality ride with no warning
    but `volume_capped`. It now says `long_dropped` (and `q1_dropped` when the quality ride has no day either),
    as a week with no open long-ride day did. No golden plan has such a week.
  - A 70.3's taper session said `5.0 km race pace` at the standalone half-marathon band, while the plan's own
    `race_estimate` runs the 70.3's run about 1 min/km slower. A run that is not the A race (a triathlon's run
    leg, runs beside a ride or swim race) now names that band by the standalone distance it comes from
    (`half-marathon pace`, `10K pace`, `5K pace`, `standalone race pace`; a full keeps `mp`), and so does its
    Garmin workout ("Half-marathon pace"). G14 and G16 change only in that text.
  - A triathlon whose run share held the run's ceiling at the start said "weekly km held at X km ..., never
    under the start X km" while its later weeks targeted less than X (weeks that end short, `volume_capped`,
    set the weeks after them, as documented). The warning now says the start holds the ceiling and names the
    normal weeks that target less and how low. The weeks themselves are unchanged (the brick weeks' run quality
    session is the open owner decision). No golden plan has such weeks.
  - An override whose `kind` or `sport` was a JSON list or object (`"sport": ["bike"]`) made the launch check
    raise, so the refusal was the generic "check the arguments against the tool description"; it now names the
    argument and the rule ("an override sport must be run, bike or swim").
  - `plan_preview(accept_changes=...)` left out the new `calendar` field that `plan_preview` answers, so a week
    the calendar fills looked gutted again with no reason shown; the accepted version answers it too (never
    stored).
  - A half marathon with rides whose weeks had no room for a quality ride got its only one, 3 x 3 min at
    106-120% FTP, on the Thursday of the A race week: the short quality ride now fits there. A supporting sport
    (not the race's own, outside a triathlon) plans no quality session in the A race week. No golden plan has a
    supporting sport.
  - A 70.3 with `quality_per_week=1` given whose week 1 the calendar filled dropped its long ride, long run and long
    swim and planned no ride that week, to keep a run quality slot for that week's strides; the default count kept
    the long ride and swim. The rides' weeks 2-4 then started from the floor. A week whose run quality is strides
    only (no hard session) takes no hard slot in the week layout. G13, G14 and G16 change in their base weeks
    (G13 weeks 1-3, G14 weeks 1 and 3, G16 weeks 1-5): the day freed lets a swim or ride quality session or an
    easy session move, so fewer weeks plan one swim quality session fewer (G13 15 -> 12, G16 24 -> 19), G14 loses
    its one `quality_reduced` run week, and G13's base weeks run 3 longer easy runs in place of 4 (the same km).
    G16's weeks 1 and 2 plan 200 and 300 m more swimming and 0.6 and 2.2 km fewer run km (the acute:chronic cut,
    `acwr_cut`, now takes them from longer easy runs); the targets are unchanged. G15 changes only in its
    `quality_per_week_0` what-if variant, whose runs have no quality session at all: its bike peak 445 -> 458 min,
    the base plan's.
  - A plan of several sports with every day of one sport in a week blocked (a holiday week) planned nothing of
    that sport there and said nothing: the layout left the sport out of the week's spec with no step down or
    drop booked, `quality_said` failed and the plan had no commit token (13 of 4000 synthetic fuzz plans). Such a
    week now warns `quality_reduced` and `long_dropped`: "week(s) without a run quality session: every run day of
    the week is a blocked date". No golden plan changes.
  - A bike plan with a hard ride of the calendar the day before or after a B race failed `no_adjacent_hard`: the
    bike checks counted the B race's own session as a planned hard ride (the A race's was skipped). The B race
    is now the athlete's session there too, still a hard day no planned hard ride may touch. No golden plan
    changes.
  - A bike plan with a B race on the athlete's rest weekday or on a blocked date failed `rest_days` ("a ride on
    a rest day or blocked date") for any kind of B race, and nothing refused the input: the B race's own session
    counted as a planned ride (the run checks and the A race's session were already skipped). No golden plan
    changes.
  - A swim plan rebuilt on or after the day of the week's long swim planned a second long swim on a later day of
    the week, and the week went over its growth cap (no commit token): the swim planner checked the swims
    already done that week for their quality kinds only. It now plans no second long swim, and the week's other
    swims stop at the long swim done, as they would beside a planned one. No golden plan changes.
  - A swim or bike plan for an athlete with no swims (no rides) recorded lost its new-sport start when rebuilt:
    the stored start of 0 m (0 min) read back as missing, so the plan grew 10% (8%) a week instead of the
    new-sport step and dropped `sport_new`. A rebuild the same day changed every week, and one two weeks later
    failed its checks (no commit token). No golden plan changes.
  - A sprint or olympic triathlon whose ride ceiling sits a little above the longest recent ride, each normal
    week holding the long ride only (the rest under one easy ride, the quality ride too big: `quality_too_small`),
    failed the bike `growth_cap` build-up check (no commit token): the check took the leftover that rule 2 counts
    as ridden for a shortfall with no warning. It now counts that credit as the weeks after do. The plans are
    unchanged; no golden plan changes.
  - A plan of several sports whose week 0 (the days left of this week) went over the acute:chronic limit
    failed `acwr_cap` (no commit token): the check counts every day after today, but the combined load cap only
    ran over week 1 on. A runner's first easy rides of a triathlon, or a long session of the calendar for a
    low-volume athlete, did it. Week 0's sessions are now cut the same way (`acwr_cut` "week 0: ..."), and a day
    nothing can cut is held (`acwr_floor`). No golden plan changes.
  - A triathlon swim too small for its threshold set in the metres it places could still take the quality
    run's turn: whether a quality swim is hard was judged on the swim's peak split, but the swim planner sizes
    its sets on the week's swims, and a few swim days hold far less than that peak. A fictional olympic swimming
    3500 m a week on the default days placed 3300 m (peak 4550 m), so 4 build weeks swam a technique swim
    (`swim_quality_downgraded`) in place of the run's threshold session, and `brick_run_quality` said the swim
    got it. The swims are now placed first and a normal week whose swim slot holds no threshold or interval set
    is laid out again with the run kept (its quality swim counts as soft); a rebuild's stored weeks with no hard
    swim count the same in its turns' replay. No golden plan changes.
  - The quality run and swim's turns ran in a week the layout's grid has as normal but the run's or the swim's
    own grid as a deload (a one-sport B race moves that sport's deload), although deload, taper and race weeks
    keep the ladder's order: a fictional olympic with a swim B race gave such a week's run quality session to
    the swim. Those weeks now keep the ladder. No golden plan changes.
  - A rebuild with Monday a training day did not keep the quality run and swim's turns: the replay of its
    current week started with no hard session the Sunday before (the last past week's was computed and dropped),
    so it got a free hard Monday the stored plan did not have, its turn flipped, and the weeks left swapped the
    quality run and swim (a fictional sprint with no rest day: 4 of 8 weeks). No golden plan changes.
  - `quality_reduced` counted a triathlon's base weeks whose swim slot stepped down as "one swim quality
    session fewer", although each still swam its technique swim (the swim planner places it on any free swim
    day), like the base weeks it did not count. Such weeks are no longer counted, and the warning says in how
    many of its weeks the swims are too small for a threshold or interval set. G13 (12 -> 10 weeks, all 10 too
    small) and G16 (13 -> 8) change only in that warning.
- From the owner's live test of the 1.2.0 release candidate (triathlons):
  - A full's taper session said `5.0 km mp` at the standalone marathon's band (much faster than the IM's run in
    the plan's own race estimate), and `mp_below_band` cited "the corrected
    goal" although no goal was given. A full's run leg now names the band `standalone
    marathon pace` (the Garmin workout "Standalone marathon pace"), as the shorter legs name theirs; the MP
    warnings of a triathlon's run say "Standalone marathon pace sessions (not the triathlon's run pace)"; and
    every plan without a goal names where the pace comes from ("Garmin's prediction 3:45:00", or "0.93 x the
    lactate threshold speed (...)"), never a corrected goal. G15 changes only in its taper session's text.
  - A sprint, olympic, 70.3 or custom-legs triathlon could have no threshold or interval swim at all, every
    week saying `swim_quality_downgraded` "too small": the smallest threshold set, 8 x 100 m, needs about
    4450 m a week at its 18% dose cap, and a triathlete swimming under that whose preset share is under the
    start targets the start in whole 100 m, so the set never fit and the swim also never took the run's turn. The
    threshold set now takes the reps its dose cap holds, down to 6 x 100 m (a week of about 3400 m), and the turn
    rule judges a swim's peak in whole 100 m, as the swim planner targets it. In the live test each of
    those plans now swims threshold sets and the quality run and swim alternate in the build weeks. G13
    changes: its 3400 m sprint swimmer swims a threshold set in brick weeks 6, 9 and 11 (the run's intervals
    session goes to the swim by the turn rule, said by `brick_run_quality`); G15's taper week swims its short
    threshold set (7 x 100 m in a 4300 m week) instead of a technique swim.
  - A sprint's, olympic's and custom-legs triathlon's bike had no quality ride in the whole plan: the long
    ride's floor, the longest ride of the last 8 weeks, took most of the week's ride time, so every normal
    week held that one ride (`quality_too_small` every week, four easy rides in a deload) for a 20, 40 or 60 km
    leg. In a plan of several sports that floor now leaves the week its quality rides, and in a triathlon it is
    at most twice the bike leg's estimated duration (`tri_long_ride_of_leg`); a long ride it shortens says
    `long_ride_shortened`. In the live test the sprint, olympic and custom legs now ride a quality ride in
    nearly every normal week beside a shorter long ride, and a half with rides gains quality rides too; a 70.3 and
    a full are unchanged. G13 changes: its long rides go from 120 to 100 min (twice
    its 44 min leg, under 0.45 of the week) and the deload and taper long rides with them, so each normal week
    adds an easy ride (39 -> 42 rides); its quality rides are unchanged.
  - `bike_quality` given was not recorded in `quality_given`, and a quality count given that a sport's size
    rules turned into easy rides or technique swims week after week was said only week by week (a sprint given
    `swim_quality=1` and `bike_quality=1` planned no quality swim or ride in the whole plan, feasible, invariants ok).
    `plan_assess` and `plan_preview` now record `bike` in `quality_given` (`check_inputs` takes run, bike and
    swim; bike only with `bike_quality`), the what-if `bike_quality_<n>` variants are counts given, and the
    plan warns `quality_not_kept` once per sport given with the normal weeks that plan fewer of its quality
    sessions than the layout gave them. The tool description says so. With the two fixes above the owner's
    sprint now keeps both counts in nearly every normal week. G13 changes: its `bike_quality_2` and
    `swim_quality_2` what-ifs add `quality_not_kept`.
  - Triathlon plans did not build up: a triathlete under the preset's peak hours reached each sport's peak in
    the first weeks (10% a week) and then planned identical base, build and peak weeks for months (a 70.3's
    ride time flat after its first weeks and the same threshold run every week; a full's long ride flat for months), and
    a full whose longest swim was about half its 3.8 km leg said nothing. Each sport's weekly target in a
    triathlon now ramps from its start to its peak, reaching it at the first normal week of the peak phase
    (`MultiLayout.week_ceiling`, a `week_ceiling` hook in `plan_engine.assign_targets_for` and the run's chain);
    one quality run a week in a plan of several sports takes the phase's threshold and interval kinds in turn
    (`rotate_one_quality`); a sport whose longest long session is under 0.8 x what its leg needs warns
    `long_short_of_race` with the limits that held it; `peak_capped` says when the athlete's recent weeks are
    already at the preset's peak week or over it. A ramped week's leftover under one easy ride now shortens a
    long ride that the leg or the quality ride already cut (B2) so that an easy ride fits, when that leftover
    is over 10% of the week (`cut_long_yield_share`). On the owner's
    numbers the 70.3 and the full now build their ride time and run km over the base and build weeks, the
    full's long ride builds through the plan and its long swim and long ride are said to be short of the
    race, and the sprint and olympic say the preset is under the athlete's recent weeks. G13 changes: its
    week 10 run quality is a threshold session (the build weeks' intervals and threshold in turn) and its
    `peak_capped` texts add that the sprint's peak week is no bigger than its recent weeks. G14, G15 and
    G16 change: their run, ride and swim targets ramp over the base and build weeks to the same peaks (week 1
    starts lower and the weeks reach the peak at the peak phase, not by week 5), the run's build quality
    alternates threshold and intervals, a few small deloads lose a threshold ride (`quality_too_small`) and the
    gentler build needs fewer load cuts (`acwr_cut`); G15 adds `long_short_of_race` for its swim and run, and
    G16 adds `volume_capped` in three weeks whose swims stop under a ramped target.
- From the owner's live test of the 1.2.0 release candidate (feasibility and inputs):
  - A plan of several sports with `run_days` given and no `rest_days` made every day that is not a run day a
    rest day, the swim days too: `run_days` `tue,thu,sat,sun` with `swim_days` `mon,wed,fri` failed with "no swim
    day is left once the rest days are taken out", about rest days the athlete never gave. Rest days not given
    are now the days in none of the plan's day lists (`bike_days` were already left out; now the swim days too,
    `swim_days` or the swims' default days), and a sport left with no day names the arguments: `every day of
    swim_days (mon, wed, fri) is in rest_days (mon, wed, fri); give other swim_days or rest_days`. G1-G16 are
    unchanged.
  - A run race with other sports planned (`plan_sports`, a 10K with swims, a half with rides) answered
    feasibility `checks` `[]` and the verdict `feasible` whatever the goal, with no corrected goal: a 10K goal
    far faster than Garmin's prediction was `feasible` (the same goal alone is `unrealistic`), and the
    `goal_minus_5pct` what-if said `feasible` while it added `goal_beyond_feasible`. The race sport's own planner
    feasibility now applies (its checks with `sport`, its verdict and corrected goal), so the what-if verdicts
    follow it too. G1-G16 are unchanged.
  - A triathlon's feasibility checked only the weeks to the race, so a full on a few hours of riding a week and
    a longest swim about half the leg was `feasible`, and `plan_assess` gave per sport only the plan's peaks. Each leg's start,
    peak week and longest session are now checked as its sport's planner checks a race of that length (warn
    level, with `sport`; a sprint's swim, which has no long swim, has no long check; a ride peak held at its
    ceiling counts each ride's 5-minute rounding as reached, and a swim or run peak held by the preset's own
    share is checked against that share, below), and `per_sport` carries
    each sport's recorded weeks, average, longest session and threshold, ride speed or FTP. G13 and G14 gain
    the checks and stay `feasible`; G15 (a full: longest swim 2800 of 3040 m, run peak 41.5 of the 43.8 km
    its run share holds, longest run 21.9 of 28 km; with no recorded ride speed its ride checks are `missing`)
    and G16 (a 70.3: swim peak 4600 of 4750 m, a ceiling its swim history holds) become `ambitious`, as do
    their what-if verdicts. No session changes.
  - A swim goal faster than the threshold check accepts was `unrealistic` with `corrected_goal` null (the run's
    gives one). It now gets the fastest goal the check accepts, the race at 1.03 x the threshold speed at
    1500 m (1.00 x at 10 km), up to the whole minute: a fictional 3.8 km goal of 0:50:00 on a 1:52/100 m
    threshold gets 1:11:00. A bike goal has no check (it is the event's duration), so `plan_assess` now says a
    corrected goal comes for a run or swim goal only. G1-G16 are unchanged.
  - A run goal out of reach (verdict `unrealistic`: it fails `goal_vs_threshold` or `goal_unrealistic`) set its
    race-pace sessions to the top of the distance's band (1.10 x LT for a 5K), a pace that was neither the goal
    nor the corrected goal, and the warnings said "MP sessions use 110%" and "MP sessions keep the goal pace"
    for a 5K, which has no MP sessions and did not keep it. Such a goal is now planned as no goal is: the
    race-pace sessions and the race step take the corrected goal's pace, and `goal_beyond_feasible` says so
    (a fictional 5K: `5K race-pace steps use the corrected goal 0:21:00 (4:12/km)`); every pace warning names
    the race's own steps (MP sessions only for a marathon). An ambitious goal (only `goal_vs_prediction` fails) keeps its pace.
    G6 and G7 change only in their `goal_minus_5pct` what-if, which no longer adds `mp_clamped`; no week or
    session of G1-G16 changes.
  - In a plan of several sports, a week 1 the Garmin calendar filled set every later run target: the run
    planner's dry runs of the week (what it would place without its calendar items, rule 2's credit) cleared
    its own fixed sessions but still read the week layout's day book, laid out with the calendar, so the week's
    shortfall counted as placed and the weeks after grew from it (a 10K with swims targeted far fewer km than
    the same 10K's runs alone for the whole plan, while removing the calendar made them equal). The dry runs
    now see the layout's days without the calendar's sessions (the B races still count), so the calendar's share
    of a week is credit as in a plan of runs alone. G1-G16 are unchanged.
- From the owner's live test of the 1.2.0 release candidate (tools, overrides and texts):
  - Warnings named internal design codes: `b_race_other_sport` said "(hard-day spacing, D5)" and a ride's
    `b_race_capped` "(rule 7)". They now say it in plain words (a swim race shapes only the swims, a run, bike
    or triathlon race the runs and rides). G16 changes only in that text.
  - An edit naming the race's own key (`easy` on `20270307-race`) was refused as `unknown_session`, "a session
    key (or a day with a run) of this plan", although the key is one. An edit that names the A race or a B race
    (its key, or the day of `easy`, `cap_km` or `cap_long`) is now refused as `race_session`, "the A race and the
    B races cannot be edited", in run, bike, swim and multisport plans.
  - A warning's `dates` stopped at 5 while its text counted more weeks or days (`quality_reduced` "16 week(s)",
    `long_dropped`, `long_day_moved`, `long_run_before_ride`, `brick_run_quality`, `acwr_high` "on N days", the
    load cap's `acwr_floor` and `long_run_acwr_cut`; the triathlon fixes' new `long_ride_shortened` and
    `quality_not_kept` too): every warning now lists every week or day it counts. G5 (its `acwr_floor` text named
    7 days, its dates 5), G13, G14, G15 and G16 change only in those dates (G13's `long_ride_shortened` lists its
    10 weeks).
  - A 70.3's long swim moved to Thursday, a default swim day holding the plan's easy swim and a threshold run,
    was refused as `not_a_swim_day` ("a swim day that is not a rest day, a blocked date, ..."): the swim's day
    check folded in the other sports' sessions and the layout's free days. A ride or swim move now says
    `not_a_ride_day` or `not_a_swim_day` only for the sport's own day rules; a day with the plan's own swim (ride)
    is `one_session_per_sport_per_day` (with a hint to `swap`), and another sport's session that day is refused by
    the plan-wide rule it breaks (`one_hard_per_day`, `max_sessions_per_day`). No golden plan changes.
  - `override_relaxed` was worked out after each edit, not on the final plan: with `rest` on a week's only easy
    run and then `easy` on its quality run, it said "week 6: no easy run" although the final week had one. It is
    now worked out once after every edit (in a plan of several sports after every sport's edits), names only what
    the edits added from the edited week to the next normal week (and the next one with a long session), and its
    `dates` are the edited week (a bike or
    swim plan's had none and named deloads ten weeks later). The rule texts give their value against their limit
    with enough digits to differ ("385 min > 385 min" read as no excess; `deload_depth` and `b_windows` gave no
    limit), each with a plain label. G16 changes only in its `override_relaxed` warning.
  - A long run rule 7 held around a B race could be shorter than the same week's easy runs (a fictional 10K's
    long runs held at 8.4 and 9.0 km beside 9.0 and 9.9 km easy runs, before and after a bike B race): the easy
    runs were sized from the week's target with no regard to the held long run. Such a held run is now an easy
    run of its km (warning `b_race_capped`: "the long run is an easy run of ... km, ... (no longer than the
    week's easy runs)"), so no session labelled long is shorter than the easy runs, and the easy runs keep their
    km (the verifiers' review: the first fix stopped the easy runs at the held km, a 10K's held build weeks
    several km lighter and a new load-cap cut in its B week). A week rule 7 holds that so has no long run is no
    longer counted by the `long_cap` invariant as one owing a long run (a 5K whose only normal week before the
    race is held failed it). G1-G16 are unchanged.
  - A swim race week held one swim on its first open day and nothing for the days before the race (G12, a
    fictional 1.5 km race: one swim on the Monday), and `volume_capped` said "swims stop at ... m" for that one
    swim: the week's swims were placed earliest first, each at least the 1200 m shortest swim, so a small race
    week held one. The race week now places its swims latest first, each at least 800 m (an easy opener of 100s
    when 200s do not fit), so it holds two or three openers, the last one or two days before the race. The
    `volume_capped` text gives the week's metres against its target and its swim count ("no swim is longer than
    1800 m (...), so the week ends at 1800 of 2300 m (1 swim)"). Golden race weeks change: G11 (its intervals
    swim moves from Tuesday to Thursday), G12 (two openers on Wednesday and Friday for one Monday swim), G13
    (its one swim moves to the day before the race), G15 (two 1100 m swims for one 2300 m on the Wednesday; the
    Friday run gives its day to the swim, the week's run km kept over three runs) and G16 (two 800 m openers);
    the other weeks change only in that text.
  - Three answers said less than they held. A swim plan's `acwr.days_over` counted days over the load cap that
    were neither held nor warned about: they are the days the cap does not act on (no planned session in the 7
    days ending on them: the recorded load, the calendar's sessions or a B race over 1.3), and `acwr_floor` names only the days it acts on. A
    new warning `acwr_unplanned` names each such day with its ratio, in run, ride and swim plans (a plan of
    several sports held every such day; since the owner's second live test it says `acwr_unplanned` too). A swim or bike plan's `inputs` answered the run inputs it
    never uses (`run_days`, `long_run_day`, `quality_per_week`, `max_long_km`, `long_share`): the answers of
    `plan_preview` and `plan_get` leave them out of a plan without runs (the stored version and
    `content_hash` keep them). `plan_assess` answered `vo2max` null without listing it in `missing`; it does
    now. No golden plan changes.
  - `plan_preview` with a `plan_id` and new inputs (a B race, days, a goal) built the new version from the call's
    inputs alone: the edits the stored version had applied were gone, with nothing said. With no `overrides`
    argument the stored version's edits (those that still name a day after today) are now carried into the
    rebuild; one that no longer fits is listed in `overrides.refused` with `carried` true and the reason "no
    longer fits the rebuilt plan", with the warning `overrides_not_carried`. Given `overrides` replace the stored
    ones, and `overrides.dropped` lists those left out (`[]` clears them). The tool description, docs/tools.md and
    the coach-project instructions say so.
- From the verifiers' review of the owner's live test of the 1.2.0 release candidate:
  - With a triathlon's ramp, `peak_capped` was dated at the first week whose growth alone would pass the
    ceiling, months before the ramp let a week reach it, so it said "held at X" of weeks planned well under X
    (a fictional full's run "held at 43.8 km" in a 40.9 km week). It is now dated at the first normal week whose
    target is the ceiling, and a ceiling no week reaches says nothing. G14, G15 and G16 change only in those
    dates.
  - A triathlon leg's swim and run peak checks asked for the leg's own peak (2.5 x the swim leg, the run
    planner's peak km for the run's distance) with no cap, while the plan holds each sport at most at the
    preset's share of its peak week: a 70.3 whose swim that share held at the start (4000 m) failed a 4750 m
    check no week could reach, and was `ambitious` only for its own cap (the ride's check was already held to
    its ceiling). Such a check is now held to that ceiling (`held_peak_check`), each session's 100 m rounding
    counting as reached, and says so in its `detail`; a ceiling the sport's history holds keeps the leg's
    limit. G15 changes: its swim peak check passes at 6200 m and its run peak check is 41.5 of 43.8 km (still
    `ambitious` for its run peak and long sessions).
  - The ride peak check's rounding slack added in the live test (a peak held at the ceiling counts each ride's
    5-minute rounding as reached) is in the bike planner's own check, so it applies to a bike race too, which
    the docs and this changelog said only of a triathlon's ride: a gran fondo whose peak week, held at its
    ceiling, ends a few minutes under it is `feasible`, not `ambitious`. The bike Feasibility rule says
    so. No golden plan changes.
  - `acwr_unplanned` put the ratio of a day the load cap does not act on down to "the recorded load alone",
    while on a future day it comes as often from a Garmin calendar session or a B race's modelled load in
    the 7 days before it. The text now says "the recorded load, the Garmin calendar's sessions or a B race's
    modelled load take it there". No golden plan changes.
  - In a plan of several sports an edit that named the race only by its day (`easy`, `cap_km` or `cap_long`
    with the A race's or a B race's date) was still refused as `unknown_session`: the live test's fix
    checked the race's key only, and a date-only edit resolved no sport. Such an edit on a day that holds no
    other session of the plan is now refused as `race_session`, as in a plan of one sport. No golden plan
    changes.
  - `long_short_of_race` fired in a triathlon with no normal week (a sprint 10 days out: week 0 and the race
    week), saying the longest bike and run sessions were "none" and blaming the long-session share and the
    weekly caps, while the cause is that there is no build week. A plan with no normal week left to plan no
    longer warns it; the feasibility's `weeks` check already fails there. No golden plan changes.
  - The live test's rest-day fix (rest days not given are the days in none of the plan's day lists) also left
    the swims' default days out when the athlete gave no `swim_days`, so a triathlete giving only `run_days`
    (`mon-fri`, or `mon,wed,fri` with `bike_days` `tue,sat`) lost every rest day `run_days` used to imply and
    trained every day of the week, with nothing said. The default swim days now stay out of the rest days only
    while a rest day remains (`run_days` `mon,wed,sat` with swims: Friday rest, swims on their four default
    days), or when the swims would otherwise have no day; else the rest days `run_days` implies stand and the
    swims take their default days outside them. Given `swim_days` are never rest days. No golden plan changes.
  - Two texts: `goal_beyond_feasible` for a goal out of reach named two accepted paces in one sentence ("faster
    than the 3:56/km feasibility accepts ... use the corrected goal 0:21:00 (4:12/km)"); it now names the
    corrected goal's only ("goal pace 3:24/km is out of reach (a goal check fails): 5K race-pace steps use the
    corrected goal 0:21:00 (4:12/km)"). `overrides_not_carried` said "2 of the 3 edits ... no longer fits ...
    and are not"; it now agrees in number. No golden plan changes.
  - A triathlon's ramped build weeks could ride more than 10% under their target week after week with no
    warning: the long ride (at the preset's longest ride) and the quality ride left a leftover under one
    45-minute easy ride, which rule 2 counts as ridden, so only the quality and long rides were placed. Such a
    week, its leftover over 10% of the week, now warns `volume_capped` with its numbers (a fictional 70.3:
    "week 14: the rides stop at 265 of 305 min: the long ride (210 min) and 1 quality ride (55 min) leave 40
    min, under one 45-minute easy ride, so the week has no easy ride"). It applies to every plan with rides (a
    gran fondo whose long ride `max_long_ride_min` holds says it too). The plan's sessions do not change. No
    golden plan changes.
- From the owner's second live test:
  - A quality run the 80%-easy rule removed left its day empty: a 10K build week whose long-run Sunday was
    blocked (the long run moved to Saturday, so the easy runs had no day) lost its Thursday intervals too and
    planned about half its target, and `volume_capped` blamed the easy cap (the blocked Sunday's dropped share
    was over it). The removed session now becomes an easy run of its km on its own day (at most the easy cap
    and a long run rule 7 holds; a strides run in the race week, as before), and a blocked date's share no
    longer warns `volume_capped`. In a week with no other easy run and no blocked date, that easy run also takes
    the week's leftover km, as the easy run on a free day did before, so the week keeps its target.
    `long_moved` gives the real reason ("the long run moved off its day: 2027-01-10 is blocked", a B window or
    a day not open for a run; "to keep hard days apart" only for the spacing), and a week whose long run an
    applied edit removed (a `rest` on the day it moved to) no longer warns it. G1-G16 are unchanged.
  - `goal_beyond_feasible` for an ambitious goal put the prediction check's limit pace beside the corrected goal
    (Garmin's prediction rounded up) as one clause, "faster than the 4:51/km feasibility accepts (corrected goal
    0:50:00)" in a fictional 10K, two different numbers. It now names one pace with its time and says what it
    is: "goal pace 4:48/km is faster than 4:51/km (0:48:30), the fastest goal feasibility passes without
    calling it ambitious; 10K race-pace steps keep the goal pace". No golden plan changes.
  - `threshold_anchor_conflict` warned that the threshold band was narrowed in a plan with no threshold session
    (a 5K with `quality_per_week` 0). It is now left out when no planned run has a step in that band, in a plan
    of runs and in the runs of a plan of several sports. No golden plan changes.
  - A run moved onto a brick day of a triathlon (`long_run_day` onto the long ride's day) was refused
    `one_run_per_day` with "a run is already on the calendar", although the run there is the plan's own brick
    run and the calendar has none. It now says "the plan already has a run that day (the brick run after the
    long ride)"; a Garmin calendar run keeps the calendar's words. No golden plan changes.
  - A triathlon's feasibility check `long_ride_min` (0.6 x the bike leg's estimated duration) could pass while
    `long_short_of_race` said in the same answer that the longest ride was under 0.8 x what the leg needs (the
    leg's duration at most the preset's longest ride): a fictional full's 275-min long ride passed 240 min (0.6
    x 400) and was "under 0.8 x 360 min". The check now reads the warning's need when that is the higher, so the two agree,
    and its `detail` names the basis. G13, G14 and G16 change only in that check's `limit` and `detail` (each
    still passes; no verdict changes).
  - In a plan with rides, a quality-ride slot the bike planner could not fill (the long ride and the quality
    ride past the week's ride time: an easy ride instead) still held a hard day of the week layout: a 70.3 with
    `bike_quality` 2 and a Wednesday brick lost its run threshold session in four base weeks ("no week layout
    fit") to a Thursday that held only an easy ride, and the long ride was cut for the missing quality ride. The
    rides are now placed on the layout once the swims hold, as the swims already are, and such a week keeps
    only the slots its rides filled, so the day goes to the run's or the swim's quality session (a week where
    nothing else takes it keeps the slot). Where a cap, or a slot given back, would leave a later week no
    layout (it moves the hard days that week's spacing starts from), the caps of the last layout that held
    stay, so no plan the first layout fit fails for them. `quality_too_small` names those weeks once and
    `quality_not_kept` still counts them. A cap never costs volume: a week whose cap leaves its rides more than
    half a 45-minute easy ride further short of their target (the freed day was the rides' only room for their
    easy ride) keeps its slot, and the caps stay only when, against the same plan without them, no sport plans
    more than 10% less in all, nor more than 1% less unless another sport gains more (each change relative to
    its sport's total): each week grows from what was planned, so a lost easy ride or a run the new layout left
    short shrank every week after it, while a cap that gives the swim a quality day can add a fifth to its
    metres for a few per cent of the runs. With the brick on Wednesday the build and peak weeks still hold
    both quality rides given and no run quality or quality swim; `brick_run_quality` and `quality_reduced` now
    say in how many of their weeks the two quality rides `bike_quality` gives each take a hard day of their own,
    and name the what-if variant with one (`bike_quality_1`). G14 changes only in its `bike_quality_2` what-if
    variant, which no longer adds `quality_reduced`.
  - A triathlon whose long ride sat at its floor (the longest recent ride, under twice the bike leg) rode that
    one ride every normal week when no quality ride shared the week (`bike_quality` 0): a race with custom
    legs planned well under its ride target week after week, the leftover under one 45-minute easy
    ride. In a week with no quality ride such a long ride now gives way so one easy ride fits, as a long ride the
    leg or the quality ride cut already did, but never under what the race's bike leg needs (its estimated duration, at most the preset's
    longest ride); `long_ride_shortened` says so. A long ride the leg still needs is kept, and the week's
    `volume_capped` now says why ("kept: an easy ride beside it would take it under the 360 min the race's bike
    leg needs"; a long ride already under that need names the longest recent ride that holds it: "kept: your
    longest ride of the last 8 weeks (60 min), under the 200 min the race's bike leg needs"). The easy ride
    it makes room for, and every easy ride of a plan with runs, now takes first a ride day where it leaves the
    runs room for an easy run (a day that holds a run session already, or nothing else): with swims on
    Tuesday, Wednesday, Thursday and Sunday that easy ride took Wednesday beside the quality swim, the run lost
    its Wednesday easy run in every normal week from the build on (`volume_capped` "easy runs stop at the easy
    cap" in 11 weeks, the deloads smaller), while Sunday held only the long run. The golden plans change in
    which day holds an easy ride or an easy run: G13 (weeks 1-3: three easy runs of 5.3 km for two of 8.0 km,
    the easy ride on Wednesday; weeks 4, 8, 12 and 14), G14 (weeks 1-3; week 2 plans 29.4 km for 28.5 km and
    its load-cap cut and held day are gone), G15 (weeks 12 and 32, ride and run swap days) and G16 (most
    normal weeks run on four days, Tuesday included, with the easy ride on Friday or Thursday; week 19's rest
    on Tuesday now rests an easy run and the long swim, so that week plans 32.1 of 36.7 km and keeps its easy
    ride, and its `override_relaxed` is gone); no week's targets change.
  - `override_relaxed` gave each problem to the latest edited week whose weeks reached it, not to the edit that
    made it: a `rest` the week after a `cap_week_km` carried the long ride's cap and step and the week's growth
    that the cap had made (their limits count from the capped week), with no entry for the cap, and an `easy`
    edit that changed no minutes carried a growth break that a `rest` two weeks before had made. Each edit now
    records the problems it added as it applies (the same rule in the same week or day, whatever its numbers
    become after later edits), and each problem goes to the first edit that made it whose weeks reach it; one
    only the edits together made goes to the latest edited week, as before. In run, ride, swim and multisport
    plans.
  - `acwr.days_over` counted days over 1.3 that were neither held nor warned once a reduce-only edit applied
    (without the edits every such day was held). `days_over` and
    `planned_max` count the plan as it is, while the cap counts the sessions such an edit changed or removed
    as they were built: resting or easing a session lowers the chronic load of the days after it, so their
    ratio passed 1.3 where the cap saw it under. The new warning `acwr_edited` names each such day with both
    ratios ("(1.35; 1.28 as built)"), so every day `days_over` counts is in `acwr.held`, `acwr_unplanned` or
    `acwr_edited`, in run, ride and swim plans.
  - A swim race whose goal fails the threshold check (`unrealistic`, with a `corrected_goal`) still paced its
    race step at the goal, alone or in a plan of several sports: a fictional 1500 m in 0:24:00 on a 2:00/100 m
    threshold raced at 1:35-1:37/100 m, 25% faster than the threshold, with no warning. The race step now uses
    the corrected goal (here 0:30:00, 1:58-2:02/100 m), and `goal_beyond_feasible` names both paces, as a run
    goal out of reach does. No golden plan changes.
  - A swim week held at the longest swim (`volume_capped`, "no swim is longer than ...") with a blocked date
    said "the week ends at" the metres placed plus the blocked date's share (a fictional week: 5433 of 5800 m,
    while it swims 3500 m). It now gives the metres placed and names the blocked share apart ("3500 of 5800 m
    (2 swims); the blocked date(s) 2028-01-11 take their share (1933 m)"). No golden plan changes.
  - In a plan of several sports whose week layout gave the long swim no day, `long_swim_dropped` gave the swim
    planner's own reasons ("next to another hard swim, blocked or in a B window") for weeks that had none of
    them: a 5K with swims and `run_days` mon, wed, fri, sun (no `rest_days`, so tue, thu and sat) left the swims
    Sunday only, which held the long run, and nothing said why or what to change. It now says the layout's
    reason: the swims' one day, the swim days (the default, when not given) less the rest days, what the layout
    gave that day, and to give `swim_days` with more days or other `rest_days`; with more swim days, what the
    layout put on them. No golden plan changes.
  - A swim B week split its metres evenly over its easy swims, ignoring the B race's window, so the day before
    a B race (a mini-taper day) got the week's largest easy swim, the long swim three days before the race. An
    easy swim on a window day now takes the day's factor of a full day's swim, as a run plan's easy days do
    (mini-taper 0.6, recovery 0.5, relative to the week's other swims, never under the shortest swim; a fictional
    3.8 km swimmer's Saturday before a Sunday B race: 1900 m beside a 3200 m Tuesday swim, before 3200 m both).
    G16's B week (a triathlon B race on a Sunday) changes: Tuesday 1500 m and Thursday 1200 m (a mini-taper day),
    before 1300 m each; no other week changes for this.
  - With one quality swim a week (`swim_quality` 1, a triathlon's default) every build and peak week swam the
    same threshold set, from the first build week to the last peak week; runs and rides rotate their quality.
    A normal build or peak week's quality swim now takes threshold and intervals in turn (in a plan of several
    sports the turn moves on only in a week whose layout holds a quality swim; base weeks keep technique), and
    an interval turn whose set the 10% dose cap cannot hold swims the threshold set instead of a technique swim
    (a sprint's small swim weeks keep their threshold sets). G12 changes in week 6 (12 x 50 yd intervals for 11
    x 100 yd threshold) and G16 in weeks 19 and 25 (8 and 9 x 50 m intervals for 7 and 8 x 100 m threshold);
    their week volumes and the other goldens do not change.
  - `long_swim_day_not_a_swim_day` warned "the long-swim day (sun) is not a swim day" to an athlete who never
    gave `long_swim_day` (Sunday is the default), as if they had set it. Only a `long_swim_day` given warns now;
    the default Sunday off the swim days is the assumption `long_swim_day` ("no long_swim_day given, and the
    default (sun) is not one of the swim days: the long swims go on another swim day"), in swim plans and in
    plans of several sports. A `long_swim_day` of `sun` given counts as given (it warns, and the inputs echo
    lists it, `long_swim_day_given` in the inputs): the inputs could not tell it from the default, so a given
    Sunday got the assumption that said nothing was given. No golden plan changes.
  - A 25 yd pool's sets are in yards, but their paces were per 100 m ("10 x (100 yd threshold at .../100 m)"),
    while a yard-pool swimmer reads the clock per 100 yd. The structure and the Garmin workout's text now give a
    yard pool's paces per 100 yd, and each paced step, the session and the race block carry `pace_100yd`
    (`race_pace_100yd`) beside `pace_100m`. Metre pools keep per 100 m, and the m/s targets Garmin takes do not
    change. G12 (a 25 yd pool with no threshold, so no paces) changes only in a `pace_100yd: null` on each swim
    and its `content_hash`.
  - `long_ride_shortened` in a sprint triathlon said "the 20 km bike leg takes about 44 min, so the long ride
    needs at most 2 x that (89 min)" beside long rides of 100 min (G13), a cap the plan seemed to break. The
    twice-the-leg bound limits the long ride's floor, not the long ride, which still takes its share of the
    week. The text now says "the long ride's floor is at most 2 x that (89
    min), not your longest ride; the long ride then takes its share of the week (100 min)". G13 changes only in
    that text.
  - A bike plan's `long_moved` always said "the long ride moved one day to keep hard days apart", also when the
    long-ride day was blocked or held a ride on the Garmin calendar, and when the ride moved two days (the
    run's had the same wording until the second live test). It now names the day it went to and the real
    reason ("the long ride moved off its day to 2028-01-09: 2028-01-08 is blocked"; not open for a ride, in a B
    race's window, too near the race, else the hard-day spacing). No golden plan changes.
  - The combined load cap of a plan of several sports held every day over 1.3 it could not cut, also a day with
    no planned session in its 7-day window (a 5K with swims whose first session came four days later), and said
    `acwr_floor` "nothing left to cut (easy sessions at their floors, ...)", where a plan of one sport says
    `acwr_unplanned`; nor did that text say that the combined cap never cuts a strides run (a run plan's cap
    shortens one). Such a day is now `acwr_unplanned` (not in `acwr.held`, not counted by the `acwr_cap`
    invariant), and `acwr_floor` names what the combined cap never cuts: a strides run, a quality swim and a
    normal week's long session. No golden plan changes.
- From the owner's Claude-app test of the release candidate (warning texts, numbers, edits and answer fields):
  - The texts hard-coded "a" before a role, kind or sport: "the week is too small for a intervals ride", "a easy
    swim instead", "a olympic triathlon B race". The article now follows the word ("an intervals ride"), and a
    new lint test fails on any hard-coded article before a placeholder and on any rendered text with "a"
    before a vowel or yards at a per-100-m pace. G13, G14 and G16 change only in that text.
  - A 25 yd pool's `volume_capped` said "no swim is longer than 1600 m ... the other 200 m are not placed" beside
    swims of 1554 m (1700 yd: whole yard sets) and 337 m not placed (G12): the cap and its arithmetic, not the
    swims.
    It now gives the swims as built. A new checker compares every number of the known warning texts with the
    final plan, on the goldens and fictional plans in the unit tests and in the fuzz harness. G12 week 1
    changes in that text (1554 m and 337 m for 1600 m and 200 m).
  - `volume_capped` kept the numbers of the week as first built after the load cap cut it or an edit changed it:
    a 10K with swims said "the week ends at 3200 of 3800 m" beside 3100 m of swims, and a gran fondo week whose
    rides were all rested still said "easy rides stop at 90 min". The text now goes on with the week's final
    numbers and what changed them ("...; then the load cap's cut (acwr_cut) left the week at 3100 of 3800 m"), in
    every sport. G5 changes in one such text.
  - The swims' `peak_capped` said "held at 6000 m: the larger of 1.3 x the biggest week of the last 8 (5000 m)
    and the start + 6000 m, at most 4.0 x the race distance" in a 10K with swims (fictional numbers): the larger
    term far above 6000 m, and "the race distance" read as the 10 km run. It now names the term that holds
    first, with its number ("4.0 x the 1500 m a supporting swim plans for; the larger of ... would be 11000 m";
    "the 750 m swim leg" in a
    triathlon; "the start" when the race cap is under it). G11, G12 and G13 change in that text.
  - "Race-week runs before a B race are held at 8.0 km" beside strides runs a little under 8 km, and a week's
    `planned_km` 0.1 km over the sum of its runs' km as shown (the metres were summed before rounding). The text
    says "held to at most 8.0 km", and `planned_km` (with `summary.peak_km`, and a swim week's planned metres) is
    the sum of the sessions as shown. G4, G5, G8, G12, G13, G14 and G15 change by 0.1 km or 1 m in a few weeks
    (and their `content_hash`, and what-if deltas that follow).
  - A plan without a goal named "Garmin's prediction" with the prediction rounded up to the whole minute (a
    time Garmin never gave). It now gives Garmin's time and the whole minute the paces use ("Garmin's prediction
    4:20:20, rounded up to 4:21:00"). No golden plan changes.
  - A `rest` on the A race's or a B race's day in a triathlon or a plan of several sports was refused as
    `no_session_that_day` with "run, bike, swim" as the limit, beside the race on that day; a `swap` with that
    day the same or `nothing_to_swap`. Both are `race_session` now, as `easy`, `cap_km` and `cap_long` there
    were already; a test tries each edit kind on both race days of every plan type. No golden plan changes.
  - `quality_not_kept` said "the week is too small for the session" for every week it named, beside a week whose
    `swim_quality_dropped` said there was no open swim day (calendar swims took the days). It now gives the
    reasons those weeks' warnings give ("too small", "has no open day for it", the easy share, hard days kept
    apart). No golden plan changes.
  - When every edit of a call to a stored plan was refused, the answer (the current version, unchanged) had no
    `overrides.dropped`. It answers `dropped: []` and, when the current version holds edits, the note says they
    stay as they are.
  - An `easy` edit with `minutes` and no sport in a triathlon (the docs: the unit names the sport, `minutes` a
    ride) was refused as `unit` with no limit: the bike and swim planners refused any size on an edit that takes
    none. The plan's own unit there now names the sport and sizes nothing (as `km` on a run plan's `easy`);
    another sport's unit is refused as `unit` with the unit the plan takes.
  - A 70.3 echoed `quality_per_week` 2 (the default) and planned one quality run a week, and a what-if variant
    turned the verdict ambitious with no word why. A plan of several sports answers `quality_resolved` (the
    counts it plans from), and every what-if variant, in every sport, `checks_failed` and `checks_passed` (the
    feasibility checks that differ from the base plan's). Every golden plan's `what_if` gains the two lists
    (G1, G2, G3, G4, G6, G7 and G8 name checks: the goal and long-share variants whose verdict is worse), and
    G13-G16 `quality_resolved`. A `swim_quality_2` variant is still left out when its plan is the base plan
    again, as documented.
  - A run goal's corrected goal was the time a plan without a goal paces from (Garmin's prediction, or the LT
    time when slower, rounded up), slower than goals feasibility called feasible: a 10K corrected to its
    prediction while a goal 30 s faster passed. It is now the fastest goal that passes every goal check, up to
    the whole minute (never faster than the checks allow); a goal out of reach races at it. A plan without a
    goal still paces from the realistic time, and the easy and long bands keep their anchor. G1, G3, G5, G7 and
    G8 change `feasibility.corrected_goal_s` (their goals pass, so plan_preview answers it as null); no session
    changes.
  - A triathlon's race session had `minutes` null and `km` the sum of its legs; a B race `km` 0.0, `minutes`
    null and, in a run plan, no `sport` (a bike B race read as a 0 km run, while the load model counted its
    minutes). A B race now has its sport when it is not a run (a run B race has none, as every run session),
    the minutes the load model counts and `km` null; a triathlon's race
    the event's minutes and `km` null; a run race without a race pace the goal's or the realistic time's
    minutes. G1, G7 and G16 change in their B race session (G7's run B race in `minutes` and `km` only),
    G13-G16 in the triathlon's race (and their `content_hash`).
  - `race.marathon_pace` was answered for a 5K, a 10K and a custom race too, beside `race_pace`. A marathon and
    a half answer `marathon_pace`, every other distance `race_pace` only (G6, G7 and G8 lose `marathon_pace`).
  - A swim race in a 25 yd plan read "1640 yd race" (its distance in pool yards). The race step is in metres, its
    own unit, at its pace per 100 m, with the pace per 100 yd beside it in a yard pool (G12: "1500 m race").
  - A swim goal out of reach raced its race step at the corrected goal, but `race.race_pace_100m` (and
    `race_pace_100yd`) kept the goal's pace. They give the race step's pace, and the goal's own is
    `goal_pace_100m` (and `goal_pace_100yd`) when the two differ. No golden plan changes (G11's goal is in reach).
  - A week's `planned_km` leaves out its brick runs (they count toward load, not the runs' weekly km), and
    nothing gave their km without summing the sessions. A week with a brick answers `brick_km` (G13-G16 add it
    to their brick weeks, and their `content_hash` changes).
  - `threshold_anchor_conflict` said "the 10K pace" in every race, which in a custom 15 km plan read like a 10K
    plan's text. It names "Garmin's 10K prediction pace" (or "the 10K pace from Garmin's 5K prediction"). No
    golden plan changes.
  - Docs: a moved or swapped session keeps its key, whose date part is the day it was planned on (the app test
    read a swapped key as stale); `get_daily_status` gives `plans` only on a day with two sessions or more, and
    a single session in `plan`.
  - The warning-number checker in the synthetic fuzz: `b_race_capped`'s "the long run is held at 7.0 km" (or
    the long ride's minutes) was written before the week's later passes, which could leave the day 6.7 km or no
    long ride; the text goes on with what the day holds ("; then fitting the week's target left it at 6.7 km"),
    as does "the long run is an easy run of 4.2 km" when the load cap's cut takes that easy run to 4.0 km.
    A long ride held under one easy ride says "no long ride" instead of "held at 30 min" beside a 45-minute easy
    ride. A run week's `volume_capped` "then ... left the week at" clause is its `planned_km` (it was 0.1 km
    off). No golden plan changes.

### Security

- `scripts/setup.sh` shows a new owner secret only when its output is a terminal. With the output in a
  file or a pipe (`SETUP_NONINTERACTIVE=1` in a provisioning script or CI, whose log others may read) it
  printed the secret, which is the whole sign-in; it now says the secret is in `.env` and how to read it
  there, as `scripts/deploy.sh` already did for its token.
- The Docker HTTPS edge (`config/edge.Caddyfile`) has an error route, as the image's Caddyfile does. While
  the app container was down (a restart, an upgrade, a recreate after a rotation) each request's `502` was
  logged at ERROR with the whole request: the URI with its query string (the `/consent` request id, the
  `/authorize` state) and every request header but the four Caddy redacts. It now logs none of that, and
  its answers carry no `Server` or `Via` banner. `scripts/ci-compose.sh` checks it with the app stopped.
- HSTS: with an https `PUBLIC_URL` the sign-in page, where the owner secret is typed, sends
  `Strict-Transport-Security: max-age=31536000` (its rate-limit `429` too, which without the Docker edge,
  on Railway or behind a tunnel, nothing else gave it), and the Docker HTTPS edge sends it on every answer
  (no `includeSubDomains`, no `preload`). Nothing sent it before, so after a plain-http visit to the host name
  someone on the browser's network path could keep it on http and serve a copy of the page. A local run on
  `http://127.0.0.1` is unchanged.
- `MCP_BEARER_TOKEN` needs at least 10 different characters (7 under 64 characters), and the server logs a
  bearer token `/mcp`
  refuses, once per caller address and hour (`mcp: refused a bearer token from <address>`, never the
  token; at most 50 addresses an hour one by one, then one line with the count of the rest, and the next
  hour logs new addresses again). The static token skips the sign-in page, yet a hand-picked one such as 32
  times the same letter was accepted (the owner secret already needed 12 different characters), and
  guesses at it got a silent `401`. Different characters alone still passed `0123456789` four times or
  `password` three times and `12345678`, so a token built from repeats, runs (`abc`, `987`) or common
  words is refused too (fewer than 16 pieces when each run, repeat and word counts as one). Every
  generated token (`openssl rand -hex 32`, `deploy.sh --rotate-token`, also `openssl rand -hex 16`)
  passes; a too-simple one now stops the server at startup with the A8 line. A flat 10 refused about one
  `openssl rand -hex 16` token in 10^4 (32 hex digits with 9 or fewer different), so a token of under 64
  characters needs 7, which a generated one misses about twice in 10^10; the pieces count refuses a
  hand-picked one.
- A trailing slash on a sign-in path (`/consent/?req=...`, `/authorize/?...`, `POST /token/`, `/register/`,
  `/revoke/`) answered `307` to the internal `http://127.0.0.1:8000/...`, query string kept: Starlette builds
  that redirect from the Host Caddy presents, so a mangled link sent the browser (or a client that follows a
  307 with its body) off HTTPS to its own loopback. Such paths now answer `404`; `/mcp/` still works through
  Caddy.
- The Docker HTTPS edge container drops every Linux capability but `NET_BIND_SERVICE` (`cap_drop: [ALL]`,
  `cap_add: [NET_BIND_SERVICE]`): the official Caddy image runs as root, and this internet-facing container
  had Docker's default set. It still binds 80 and 443 and writes its certificate volume.
  `scripts/ci-checks.py compose` and `scripts/ci-compose.sh` check it. Without `CAP_DAC_OVERRIDE` the edge
  could not read a bind-mounted `config/edge.Caddyfile` that a restrictive umask (027 from CIS hardening,
  or 077) had left mode 640 or 600 and owned by the user who cloned the repository, and restarted in a
  loop with `permission denied`. A one-shot `edge-config` container (the same image, no network, a
  read-only file system, no-new-privileges, every capability dropped but `DAC_OVERRIDE`) now copies it
  into the `edge-config` volume with mode 444 on each `docker compose up`, and the edge reads that copy;
  `scripts/ci-compose.sh` runs the edge with a mode-600 Caddyfile of the test user's.
- The Docker HTTPS edge's automatic redirect from port 80 to https answered with `Server: Caddy`: the
  site's `header -Server` does not reach it. `config/edge.Caddyfile` now has explicit port-80 sites (the
  domain, and a catch-all for any other name) that answer the same `308` to https without the banner;
  Caddy still answers Let's Encrypt's HTTP challenge there before any route.
- The upstream garmin_mcp archive is pinned by its SHA-256 too (`ARG GARMIN_MCP_SHA256`, a `#sha256=` fragment
  pip checks), not only by the commit in its URL: it was the one unhashed download of the build, and the code
  with the most access. `scripts/ci-checks.py` requires that form, so CI's full leg and the image install the
  same checked bytes. If GitHub ever serves other bytes for that archive, the build stops instead.
- Repository: Claude Code's folder `.claude/` was ignored nowhere. Its agent worktrees are whole copies
  of the repository (about 1.5 GB on a maintainer's machine) and `settings.local.json` is one person's
  settings, so all of it could be committed, sent to the Docker build context and uploaded by `railway up`.
  `.gitignore` now leaves out `.claude/settings.local.json` and `.claude/worktrees/` (a shared
  `.claude/settings.json` or `.claude/agents/` stays committable), and `.dockerignore` and `.railwayignore`
  the whole folder.
- Release gate: `scripts/release-check.py` R7 (tracked files) passed a tracked `settings.local.json` (Claude
  Code's per-person settings) and a gitlink (mode 160000: a submodule, or a nested repository such as an
  agent worktree that `git add` recorded as a bare commit id). It now fails on both and names the paths.
- Build: an empty `GARMIN_MCP_SHA256` (`docker build --build-arg GARMIN_MCP_SHA256=`, or an empty Railway
  variable of that name, which Railway passes to the build) left `#sha256=` in the upstream URL, and pip then
  checked nothing and installed any bytes (pip 24, 25 and 26). The RUN that installs upstream now first stops
  the build unless the value is exactly 64 lowercase hex characters; `scripts/ci-checks.py` refuses a
  Dockerfile without that check, CI's container smoke test builds with the empty value and expects the stop,
  and `scripts/deploy.sh` stops before it deploys while a Railway variable named `GARMIN_MCP_REF` or
  `GARMIN_MCP_SHA256` is set (the value is not shown).
- Deploy: `scripts/deploy.sh` ran `railway up` in the working folder, so it uploaded whatever lay there and
  was not ignored: about 540 MB of Claude Code agent worktrees on a maintainer's machine, notes, and any other
  local file. It now uploads a `git archive` of the checked-out commit, unpacked in a temporary folder
  (`railway up --path-as-root`, removed afterwards), and before it changes anything it stops when a tracked
  file has changes that are not committed (they would not be deployed; the script names them, on stdout with
  its warnings), when the folder is not a git clone, or when the Railway CLI has no `--path-as-root` (it reads
  the CLI's whole `railway up --help` before it looks: a `| grep -q` there, under `pipefail`, sometimes
  refused a CLI that has it, when grep stopped early and the CLI died writing to the closed pipe). Every other
  step and flag is unchanged. It asks git whether it runs at the clone's top level, and takes the folder's
  path for the Railway link from git, never from bash's `pwd -P`: on macOS's case-insensitive disk that keeps
  the case the folder was typed in (`cd ~/dev/...`), so a clone reached that way was refused as "not a git
  clone". The stop for a folder that has only a parent folder's Railway link now gives its real reason, that
  the deploy would go to the project and service that link names (it said `railway up` would upload that whole
  folder, no longer true), as do the comment and the docs; the `.railwayignore` header no longer claims the
  staged upload also honours `.gitignore`. [Deploy on Railway](docs/deploy-railway.md#deploy-with-deploysh)
  and [History worker](docs/history-worker.md#set-it-up-on-railway) give the same staged command for the
  worker and the scheduler.
- Plan tools: one legal `plan_preview` (20 edits of a three-sport plan 400 days out) computed for about
  25 s on the server's event loop and stalled every other request meanwhile: the health check, the
  sign-in pages and the other tools' calls. `plan_assess` and `plan_preview` now build the plan in a
  worker thread, one build at a time (the next build waits for the thread itself, so a caller cancelled
  mid-build cannot start a second build beside the one still running), and a plan with edits builds no
  what-if variants (`what_if` is `[]` with the warning `what_if_skipped`; each variant rebuilt the whole
  plan with every edit). The same preview now takes about 4 s and holds the loop for none of it. The
  limit of 20 edits a call stays. A test holds a pure-Python stand-in build (0.5 s holding the GIL, as the
  planner does) to it: a sleeping stand-in releases the GIL and says nothing of the real work.
- Plan tools: `plan_preview` with `accept_changes` read the plan, its changes, its workouts' links and the
  account check from the plan database on the server's event loop, and PostgreSQL opens a connection for
  each, so every other request waited for four round trips (1.2 s with 0.3 s stand-ins); a database that
  failed the account check answered an internal error. `plan_review_week` asked the database whether its
  tables exist on the loop too, when a read failed. Every plan-database call of both now runs in a worker
  thread, and the failed account check answers the plan database's text.
- Plan tools: `plan_preview` with `accept_changes` and `plan_review_week`'s apply token patch the stored
  version and check it again for each change (about 0.4 s of CPU for 6 changes) in a plain worker thread,
  beside the plan build holding the one-build-at-a-time lock. The patch now takes that lock too, so the
  server runs one such step at a time.
- Plan tools: the queue of calls waiting for the one-build-at-a-time lock had no bound, so a burst of
  calls (a client retrying a slow preview) stacked builds for minutes, each call holding its request and its
  Garmin numbers meanwhile. One build runs and at most 4 calls wait; the next `plan_assess`, `plan_preview`
  or `accept_changes` answers `Error: plan builder busy (other plan calls are queued); try again in a minute.`
  at once, before it reads Garmin or the plan database, and builds nothing, and `plan_review_week` answers
  its review with `apply.token` null and that reason, without fetching the snapshot for the patch. (A call
  that passed while fewer waited and finds the queue full when its build is due still gets the busy answer
  then.)
- Plan tools: `plan_preview` with `accept_changes` made the reviewed version the active plan's current
  version at once, although `plan_preview` is hinted read-only: a client that runs read-only tools
  without asking let a model steered by text from Garmin switch the plan the server follows, with the
  change ids `plan_review_week` (read-only too) hands out. The accepted version is now a proposal like
  any other preview of the active plan (`stored.proposed`, and the note says so); `plan_activate` start
  with its version, or its commit token with `PLAN_WRITES=on`, makes it current. `plan_apply_changes`
  (destructive, the `plan:write` scope) still makes its version current, as before. While such a proposal
  waits, a further `accept_changes` builds on the changes accepted earlier that the current version does not
  hold yet (`changes.carried`, named in the note): it patched the current version with the new batch only,
  so the latest proposal lacked the first batch although its changes stood `approved`.
- Plan tools: `plan_review_week` took any past Monday as `week_start` and sent its Garmin reads (15
  requests, among them an activity search and a calendar query from that date to today) before it
  checked that the week belongs to the plan; a Monday in year 1 overflowed the date arithmetic and
  answered an internal error. The week is now checked against the plan before any Garmin call, and a
  `week_start` more than 800 days back is refused outright (`Invalid input: week_start is not a week of
  this plan`). So are the other refusals: an unknown `plan_id`, no open plan, no account recorded by the
  history index (the plans are then not shown, as for `plan_get`, `plan_activate` and `log_feedback`)
  and a plan database that does not answer give their fixed texts before any Garmin read; before, the
  15 reads ran first.

## [1.1.3] - 2026-11-29

Docker gets a second HTTPS choice: a domain pointed at your own server, with Caddy getting a free
certificate. No change to the server's code, settings or tools, so a Railway server needs no update.

### Added

- Docker: a second way to give the server HTTPS, a domain pointed at the server (a VPS, or any
  machine with ports 80 and 443 open to it), next to the Cloudflare Tunnel. `scripts/setup.sh` asks
  which one first; for a domain it asks the host name and an optional email for Let's Encrypt,
  warns when the name does not point at this machine, and checks that the certificate was obtained
  (`--check` too). `compose.caddy.yaml` adds a Caddy edge (the Dockerfile's Caddy image, same digest)
  that gets and renews the certificate itself, publishes only ports 80 and 443, and gets only
  `DOMAIN` and `ACME_EMAIL`, never the server's secrets. HTTPS ends on your own machine. An existing
  setup does not change: without the new `COMPOSE_FILE` line in `.env`, `docker compose up -d`
  starts the server and the tunnel as before. CI tests it with Caddy's own test certificate
  authority, sign-in included. [Deploy with Docker](docs/deploy-docker.md).

## [1.1.2] - 2026-11-27

Docker on any server: one setup script and a tested Compose path. No change to the server's code,
settings or tools, so a Railway server needs no update.

### Added

- `scripts/setup.sh`: one script for the Docker and Cloudflare Tunnel setup on any server, built
  from a release tag. It asks for the host name, the Garmin mode, the time zone (it suggests the
  computer's own), the key and the tunnel token (hidden), writes `.env` and `tunnel.env` (mode
  600), shows a new owner secret once, starts the server and prints the connector URL with a
  link that fills in claude.ai's form. `--check` (read-only, settings by name only), `--backup`,
  `--restore` and `--upgrade <tag>` (a backup first; it prints the command to roll back).
  [Deploy with Docker](docs/deploy-docker.md).
- CI tests the Docker Compose path on amd64 and arm64: `scripts/ci-compose.sh` builds `compose.yaml`
  from source with fake secrets, puts a test edge in the Cloudflare tunnel's place, and checks the
  sign-in in `full` and `key` mode, the caller address, and that the sign-ins survive a restart
  (`scripts/ci-local.sh --compose` runs it locally). The real tunnel is still untested.

### Changed

- [Deploy with Docker](docs/deploy-docker.md) now starts with setup.sh; the manual steps are under
  Manual setup. New sections: Requirements, Backup and restore, Upgrade and roll back, Who can see
  your traffic. A Docker roll back now uses `setup.sh --upgrade <previous tag>` and, when the
  sign-in database changed, `--restore` ([Updates](docs/updates.md#roll-back)).
- SECURITY.md: the supported versions table lists only 1.x releases.

## [1.1.1] - 2026-11-26

Fixes to the training plan builder. Plan rules version 3 (old: 2), so a plan stored by 1.1.0 says
`rules_changed` until it is previewed again. After updating, choose **Refresh tools list** in
claude.ai: `plan_assess` takes a new argument and several tool descriptions changed.

### Added

- `acwr.checks[].signed_gap` (the model's ratio minus Garmin's) and the warning `acwr_marginal` when the
  gap that decides enforcement is within 0.02 of the 0.15 tolerance (`acwr.rules.marginal_band`). Report
  only: enforcement switches on as before.

### Fixed

- Plan rules version 3 (old: 2), the ACWR cap (rule 12): a ratio cut never takes a normal week's long
  run below the last normal week's long run (old: down to 15 km or 0.6 x the run as built). After a
  trip the long runs no longer regress and then step +2 km from the cut one: they hold, then keep
  growing. The cost: more days can be held just above 1.3 (up to about 1.36 in the case that showed
  it), now listed openly (below), in exchange for long runs that keep progressing. Plans without a
  long-run cut do not change; the five golden plans keep every session.
- A reduce-only `easy` override is no longer refused with `acwr_cap` when it turns a session of a held
  week into a second easy run: the ratio cap counts that session as it was (it is not "another easy
  run" that lets a drop happen), as the rules already said.
- Held days are reported honestly: the `acwr_cap` invariant lists them (`invariants.held`, with the
  days and ratios) instead of a silent pass; `invariants.ok` still allows them. The `acwr_floor`
  warning gives each held day's reason (the share of its 7-day load already planned in an earlier
  week, or the B race, and its own week's runs with no cut left) in place of a fixed list that could
  be wrong. A new warning `long_run_acwr_cut` says when the long-run feasibility check fails and the
  cap shortened a long run.
- The `acwr_cut` warning describes each cut session as it is now after an override ("now an easy
  run", "now a rest day", another date); `acwr.cuts` keeps the numbers as cut.
- `summary.peak_km`, `projected_peak_km` and feasibility's `peak_km` are the largest planned week, as
  rule 8 says (old: the largest week target, a week that may never be planned at that size).
- `plan_assess` takes `blocked_dates` (validated as in `plan_preview`) and passes them to the engine,
  so an assessment with a trip gives the verdict the preview gives. The intake already asked for
  those dates.
- `log_feedback` changes only the values a call gives: the tool's arguments default to "not given"
  (old: `rpe` and `pain` 0), so a correction such as "the effort was 8" keeps a logged pain of 5 and
  the weekly review's pain rule still sees it. A first call for a session still needs `rpe`; `pain` 0
  clears the location and `sharp`. Both plan stores merge the same way.
- A `plan_preview` of an active plan no longer makes the new version current before the user agrees:
  it is stored as a proposal (`stored.proposed`), and tracking, the status reports, `log_feedback`
  and `plan_review_week` keep following the current version. `plan_activate(..., version, "start")`
  on the active plan adopts the proposal; a commit token for it adopts it when it runs; accepting
  reviewed changes (`accept_changes`, `plan_apply_changes`) adopts that version at once (the user
  approved those changes). `plan_get` names a newer proposal (`stored.proposed_version`).
- The Claude project instructions no longer ask Claude to apply its own resting-HR threshold: they
  point to the flags and levels `get_daily_status` and `get_weekly_status` give.
- Docs and code comments: the ratio cap's cut order is the largest cut for its length first (in
  practice easy runs before a quality rep or the long run), not "quality and the long run first"; the
  threshold-anchor comment describes the 10K bound that wins over the 0.91 x LT floor.

## [1.1.0] - 2026-11-26

The training plan builder ([docs/training-plan.md](docs/training-plan.md)). Every part of it is off
by default: with `PLAN_TOOLS`, `PLAN_TRACKING` and `PLAN_WRITES` unset or `off`, the tool list, the
tool annotations, the server instructions and the daily and weekly reports are the same as in 1.0.5,
and no tool changes any data. After turning a switch on, choose **Refresh tools list** in claude.ai.
The offline evals pass; the live model evals were not rerun for this release.

### Added

- `PLAN_TOOLS=on` (needs `HISTORY_SEARCH=on` and `GARMIN_AUTH=full`; read by the app service only):
  the read tools `plan_assess`, `plan_preview` and `plan_get`. A marathon or half-marathon plan from
  your own Garmin numbers by fixed, versioned rules (plan rules version 2, carried as `rules_version`
  in every plan answer and separate from the status tools' one): weekly volume, long-run, quality and
  taper rules, a planned all-sport acute:chronic cap of 1.3 on the recorded training load, and pace
  bands anchored on Garmin's race predictions and lactate threshold (a half marathon has its own race
  pace band, peak ceiling and long-run limit). Every plan is checked by named invariants (a rule that
  cannot be enforced is listed in `invariants.not_enforced` with its reason). B races (triathlons
  included), what-if variants, overrides that only move or reduce load (`cap_long` among them; a
  reduce-only edit of a long-run day applies with the warning `override_relaxed`, and a refused edit
  is never stored) and optional per-segment race pacing from a saved course (`course_id`). A long-run
  day that is not a run day moves the long runs to the nearest run day, with a warning. `plan_get`
  shows only the plans of the Garmin account the history index belongs to. With this switch alone
  nothing is written to Garmin.
- Plan previews are stored as drafts, and `plan_preview` with a `plan_id` rebuilds a stored plan: on
  its own week grid, keeping the stored sessions up to today and planning only the days after today
  around them, with the invariants run on the whole merged plan (a problem only the kept days have is
  the warning `history_rule`; an edit of a kept day is refused). The volume chain, the long-run step
  and the B-race limits go on from the stored weeks, and km0, the longest run and the peak ceiling
  are the ones the plan was first built with (stored with each version as `basis`; a new
  `race_distance` gets that distance's own ceiling), so a rebuild with unchanged inputs and history
  changes no day. Session keys are the session's day and slot (`YYYYMMDD-run`, `-race`, `-b`), so a
  rebuild keeps the same key for the same session.
- `PLAN_TRACKING=on` (needs `PLAN_TOOLS=on`): the active plan's sessions are linked to finished
  activities, refreshed by the status tools and shown by `plan_get` and a plan section in the daily
  and weekly reports. `plan_activate` starts following a stored draft or stops following the active
  plan; `log_feedback` stores RPE, pain and a fixed pain location; `plan_review_week` reviews a week
  by plan review rules version 1 and proposes changes that only hold or reduce load, which
  `plan_preview` (`accept_changes`) applies to the stored plan (an accepted cut updates the stored
  `basis`, so later rebuilds keep it and grow from the week as cut). All of this is in the app's own
  database only, with no Garmin write, so tracking works with `PLAN_WRITES` off. A draft is never
  tracked or reviewed.
- `PLAN_WRITES=on` (needs `PLAN_TOOLS=on`): Garmin writes. `plan_commit` writes an approved preview's
  next days (`commit_days` 1 to 21, default 7) to the Garmin calendar and starts the plan;
  `plan_cancel` deletes the plan's own workouts after today and cancels the plan; with
  `PLAN_TRACKING=on` too, `plan_apply_changes` writes approved review changes. Each write runs on a
  single-use, resumable token from the preview, needs a sign-in with the `plan:write` consent (see
  Security) and asks the user to confirm through MCP form elicitation when the client supports it
  (the input-required round on protocol 2026-07-28, an elicitation request during the call before
  that). Writes run one at a time, at most 8 per call; answers are `done`, `partial` (with
  `retry_after_s`), `unknown` (settled from the whole Garmin workout library before anything is sent
  again, so a retry never makes a second copy), `refused` or `declined`. Only the plan's own workouts
  are touched, known by their Garmin workout id; a session Garmin linked to an activity is never
  deleted or rewritten, and every delete unschedules the workout's calendar entries first and deletes
  nothing while the calendar cannot be read.
- `python ext/launch.py --plan-cleanup [--dry-run] [--orphans]` deletes this install's own future plan
  workouts from Garmin, also with `PLAN_WRITES` off.
- History database migration 003 (`003_training_plans.sql`) adds the plan tables (plans, versions,
  workouts, tokens as SHA-256 only, feedback, review changes): numbers, enums, dates and the server's
  own Garmin ids, no names or notes. With `HISTORY_SEARCH=on` it runs on the next start, whether
  or not a plan switch is on, and an older release ignores the tables.
  Retention (the worker's daily `sweep`): drafts untouched for 30 days, ended plans 392 days after
  they ended; an active plan becomes `finished` the day after its A race.
- History database migration 004 converts plans stored by pre-release builds of the plan builder,
  whose session keys were week numbers (`w03-long`), to the date keys (bodies, inputs, workout rows,
  feedback, review changes; an open token that names an old key expires). It changes nothing in a
  database without such plans.
- The server instructions name the tools that change data when a plan switch adds them, and those
  tools carry write annotations; the read tools stay labelled read-only.

### Changed

- History search keeps its own rules version (1, 2), bumped only when the numbers it stores change,
  so weekly rules version 3 does not rebuild or re-embed the history index.
- `HISTORY_FORGET=yes` is refused while a plan still has workouts on Garmin from today on: run
  `--plan-cleanup` first.
- The plan docs, tests, golden plans and eval cases use fictional sample data.

### Fixed

- Weekly status: plan completion counts only the workouts already due. Weekly rules version 3 (old:
  `completion_pct` = completed / scheduled, a linked workout still ahead counted in `completed`; new:
  completed / due, that workout in the new `plan.done_early`, and the new `plan.due`), so a week in
  progress no longer reads low and the share never passes 100%. Workouts and activities use the same
  week edges, from the week's first day at 00:00 up to the end of the week or today.
- Plan completion matching (`status_common.match_completion_pairs`): among the matchings that
  complete the most workouts it picks the one with the most same-day matches; it could move a workout
  off its own day's activity. Part of weekly rules version 3.
- Activity times: one parser for Garmin's start times in both status tools. Without
  `startTimeLocal`, the daily status dates an activity by the day it asked Garmin for (it dropped such
  an activity from plan completion).
- Daily status: a swim workout's distance steps are read in meters in every pool, a yard pool too
  (Garmin stores them in meters), for its distance and the hard-work total.

### Security

- Every Garmin request passes a method allowlist (in the path guard and the tracing hook): GET, one
  anonymous GraphQL read query, and only with `PLAN_WRITES=on` the four workout-service paths the plan
  writes use.
- Garmin writes need the owner's explicit `plan:write` consent: with `PLAN_WRITES=on` the consent page
  adds a box for it, and only a sign-in approved with that box ticked may write. A `plan:write` scope
  a client merely requested is dropped, and the static `MCP_BEARER_TOKEN` never writes. The consent is
  kept in a new sign-in database table (`write_consent`); the schema version stays 1, older servers
  ignore the table, and rolling back is safe (remove the plan's Garmin workouts with `--plan-cleanup`
  first if you used `PLAN_WRITES`).
- The write confirmation counts only the approving one of two fixed labels (a ticked checkbox can come
  back false), and on the 2026 protocol only with the server's sealed state for the same tool, plan and
  token.
- Write-path guards: a write token writes only its own ops and checks each one against today when it
  runs (a token resumed after midnight keeps the workout that became today's, listed in `kept[]`); a
  commit never deletes or replaces a workout dated today or earlier, except for a red-day change of
  today's session; `plan_commit`, `plan_apply_changes` and `plan_cancel` read the plan again under its
  lock after the confirmation and write nothing (`plan_changed`) when a new version was stored or the
  plan was started or stopped meanwhile; an `unknown` upload is never settled as a workout another row
  owns; and a version with one session key or day twice gets no commit token.

## [1.0.5] - 2026-11-25

### Security

- The history worker's Garmin client now uses the same path guard as the app, and the image
  build fails if the garminconnect method the guard wraps is missing.

### Changed

- `ext/launch.py` is split into `garmin_paths.py`, `tool_answers.py`, `feature_startup.py` and
  `launch_logging.py`; `launch.py` keeps every name it had. Its tests are split the same way.
- The call guard's Postgres state has a `close()` that stops its background thread.
- CI measures coverage (the full leg fails under 86%) and runs mypy strict on the status modules.
  Test-only packages (coverage, hypothesis) are pinned in `config/requirements-test.txt` and
  never go into the image.
- The test runner fails a test that leaves a thread running or a handler on the root logger.
  Several leaking tests and one flaky telemetry test are fixed.
- Property-based tests (Hypothesis) for the path guard, the plan-completion matcher, `missing`
  and the id checks, and tests that pin the units the code assumes for Garmin's answers.

## [1.0.4] - 2026-11-25

### Security

- Full mode: the upstream tool `get_workout_by_id` put any id containing `-` into a Garmin
  address unchecked, so an id with `../` read other parts of the Garmin account (the profile
  with email and birth date, for example) with the owner's Garmin login. It only read, and the
  login never left Garmin's servers; a client the owner approved, or a model steered by
  planted text, could use it. Now every Garmin request of the app is checked before it is sent:
  an address with `..`, a `.` segment, `%`, `#`, `\`, `//`, a control character, a tab or line
  break, or a non-ASCII character other than a letter is refused, and a `?` may only start
  garminconnect's own query names (a plain space and letters such as `Í` stay allowed, because
  the owner's Garmin display name is part of some addresses). `get_workout_by_id` accepts only a number or a UUID, and `get_vo2max_trend` only
  `YYYY-MM-DD` dates (it accepted `20261101/x`). The workout and gear ids the status reports
  read from Garmin's answers are checked too.

### Fixed

- Weekly status: plan completion no longer credits a workout with any same-sport activity of
  the week. A workout counts done by an activity from 1 day before to 2 days after its date,
  never by one after today, and a workout dated after today is never done; the most workouts
  possible are paired. New `plan.moved` (done on another day) and `plan.upcoming` (still
  ahead); `low_completion` counts only workouts already due. Weekly rules version 2 (the
  history index is rebuilt once after the update; its numbers do not change).
- Weekly status: the long session's decoupling is judged only for an even effort. Indoors is
  always even; outdoors a ride needs a variability index (normalized / average power) of at
  most 1.10 and under 300 m of climbing per hour, a run under 100 m per hour. Otherwise
  `interpretation_code` is `not_applicable` (a hilly ride read as "Large drift"). New
  `long_session.steady`.
- Daily status: `missing` lists every value Garmin had none for, as the docs said, not only
  the ones in the text (fields null by design are named in the docs and left out).
- Daily status: a workout step with an intensity target but no values gives the reason
  "intensity unknown: targets without values" instead of "no step at zone 4+".
- History search: `index.stale` is also true when the newest finished week is not indexed in
  time, and `index.weeks_to` names the newest indexed week.

### Added

- Daily status: `today_done`, today's finished activities (and a "Done today" text line);
  `readiness_at`, `readiness_context` (`wake_up`, or the fallback `post_exercise` /
  `realtime` when there was no wake-up reading) and `recovery_hours_at`, so the readiness
  score (the morning reading) and the recovery clock (the newest reading) say where they come
  from; `readiness_latest` when a later reading has another score; `body_battery_wake`. The
  text line names the reading ("Readiness at wake-up: 94").
- Upstream tools: `get_progress_summary_between_dates` adds `unit` and the values in meters,
  seconds and whole kcal next to Garmin's raw cm, ms and unrounded calories;
  `get_training_status` and `get_training_load_trend` add `optimal_acute_load_min/max`. Notes
  in the tool descriptions say which times are GMT, that the VO2max trend gives one sport, and
  that the "optimal chronic load" band is the target for acute load.

### Changed

- `deploy.sh` waits for `/readyz` (up to 90 s, in a terminal) before it says to add the
  connector, in key mode and after the full-mode Garmin login. A failed Railway call also
  names a Railway CLI too old for the script as a cause.
- The web server's own INFO lines (uvicorn) go to stdout too, so Railway no longer marks them
  as errors.
- Docs: the Quickstart runs `./scripts/deploy.sh` alone, which asks for the mode and time zone
  (the example `export` line chose both for whoever pasted it). The clone address is written
  out, the "if no release is listed" notes are gone, and on Windows the Railway CLI is
  installed inside WSL (Scoop installs it where WSL does not see it). `.env.example` no longer
  lists `GARMINTOKENS`, `GARMIN_MCP_STATELESS_HTTP` and `PORT`, which the image sets.

## [1.0.3] - 2026-11-25

### Changed

- The weekly report keeps a found power:HR drift in memory (the 16 newest activities), so a
  second report of the same week does not download and decode the long session's FIT file
  again. Only a found drift is kept; a failure or a file without drift is read again next time.
  The memory is per server process and starts empty at each deploy.
- Log lines: INFO and below go to stdout, warnings and errors to stderr, in the app, the history
  worker and the scheduler, so Railway (which marks every stderr line as an error) shows only
  real warnings and errors in red. With the stdio transport every line stays on stderr, since
  stdout carries the protocol there. The line format is unchanged.
- The image compiles ext/ at build time, so a start no longer compiles it again.
- ruff also checks bugbear (B, without B905) and ASYNC rules; the few hits are fixed.
- CI: the container smoke test installs its mcp client by hash, like every other job.
- Updated pins, each release at least 14 days old: jsonpatch 1.46, jsonpointer 3.11 and
  langchain-core 1.7.7 (history search), ruff 0.17.4 (CI only).
- Dependabot leaves charset-normalizer alone: like requests, it keeps upstream's pin.

## [1.0.2] - 2026-11-25

### Fixed

- History search: a probe before the backfill floor whose fetch hit a Garmin failure was stored
  open and never probed again (the sweep's recheck only covers days after the floor), so older
  data behind a long break could stay unindexed. Such a probe is now probed again once, as a
  recheck, and after that on the late sweep.

### Changed

- Dependabot leaves curl-cffi and ua-generator (the Garmin login's libraries, which follow
  upstream) and pgvector 0.4 and later (langchain-postgres caps it below 0.4) alone.
- docs/history-worker.md: Railway kills a stopping service at once unless it has a draining
  time; the worker should get one (`RAILWAY_DEPLOYMENT_DRAINING_SECONDS=30`) so it finishes its
  running job. The app needs none.

## [1.0.1] - 2026-11-24

### Changed

- Updated pins, each release at least 14 days old: attrs 26.1.0, cffi 2.1.1, pycparser 3.12,
  rpds-py 2026.9.1, the Caddy image 2.11.9 (with the CI copy in `scripts/ci-tools.sh`) and
  actions/upload-artifact 7.0.2.
- Dependabot waits 14 days before proposing a release, proposes only patch releases of the
  python base image (the image stays on 3.12), and leaves garminconnect, requests and
  python-dotenv alone: upstream garmin_mcp pins them exactly, so they move with
  `GARMIN_MCP_REF`. garminconnect stays at upstream's 0.3.2; its advisory
  (GHSA-wjhr-76vg-2hvc, token file mode) is reviewed in `scripts/ci-checks.py` AUDIT_IGNORES:
  the image keeps the tokens in a 0700 directory of a one-user container.

### Fixed

- `scripts/release-check.py` R6 checked the commit emails of remote-tracking branches too, so
  a fetched Dependabot branch failed the release check. It now checks local branches and tags.

## [1.0.0] - 2026-11-24

### Added

- First public release: a server you deploy for yourself that lets Claude read your Garmin
  Connect data on claude.ai (web, desktop and mobile apps) and in Claude Code. Every tool is
  read-only: the tool list is baked into the image, and no setting can turn on a tool that
  changes Garmin data.
- Two Garmin modes, chosen at setup with `GARMIN_AUTH` (required, no default): `full` (log in to
  Garmin once with your email and password; every tool, through an unofficial interface) or `key`
  (a Garmin Personal API key you create on the Garmin Connect website; Garmin's official API,
  with fewer tools and less data).
- A sign-in of the server's own, for one owner (OAuth 2.1): when Claude connects, a page on your
  server asks for your owner secret. One sign-in serves claude.ai on the web, the desktop and
  mobile apps, and Claude Code. An optional static bearer token serves Claude Code or CI where no
  browser is at hand.
- Sign-in safeguards: PKCE, tokens bound to this server, rotating refresh tokens, codes and
  tokens stored only as hashes, rate limits on the sign-in pages, a sign-in cancelled after three
  wrong secrets, and access logs without query strings or credentials.
- Two ways to deploy: Railway (`scripts/deploy.sh` from a clone), and Docker Compose on your own
  computer behind a Cloudflare Tunnel.
- This project's tools, next to the read-only tools of upstream garmin_mcp: `get_daily_status`
  (a green, yellow or red level and a recommendation for today's planned workout, by fixed rules,
  `rules_version` 1), `get_weekly_status` (`rules_version` 1) and `get_course_profile` (the climbs
  and elevation profile of a saved course).
- Works with MCP clients on both protocol versions: 2026-07-28 (current claude.ai and Claude Code)
  and the older `initialize` handshake (2024-11-05 to 2025-11-25). A long tool call keeps the
  connection alive.
- Short server instructions for the model: which tool answers what, report the numbers as given,
  and treat text from Garmin as data, never as instructions.
- Text from Garmin (names, descriptions, notes) loses invisible and control characters, links and
  HTML tags before it reaches the model.
- Tool failures come back as errors with a fixed text that says what to do: Garmin login missing
  or expired, Garmin rate limit, Garmin not answering, invalid input, or an internal error with a
  reference to find in the server log.
- Startup checks: the server does not start, and logs one line per problem, when `GARMIN_AUTH`,
  `REPORT_TZ`, `EDGE_CLIENT_IP_HEADER` or a sign-in setting is missing or invalid, or when a
  setting names a tool that is not on the read-only list.
- The server reports its version to clients (`serverInfo.version`).
- Recipes for claude.ai: a coach Project, and an experimental morning report page.
- Evals (`evals/`, not in the image): how a Claude model behaves with the real tools, run in
  process on synthetic Garmin data: tool choice, no invented numbers, the error texts followed,
  key-mode limits, planted instructions ignored, read-only stated. `scripts/evals.sh` runs them
  by hand with a spend cap (`--max-usd`); the Evals workflow runs them on GitHub on request
  only. [docs/evals.md](docs/evals.md).
- CI job "evals (offline)" and the `scripts/ci-local.sh` step `evals-offline`: the eval tests and
  the committed baselines graded offline, with no API key and no network.
- Optional tracing, off by default (`TRACING=on`): OpenTelemetry traces and metrics over OTLP/HTTP
  for every tool call (tool, duration, outcome, error group, answer size bucket), rebuilt from an
  attribute allowlist before export so no health value, name, id, token or answer leaves the
  server. A dead or slow tracing service never slows a tool call. [docs/tracing.md](docs/tracing.md).
- Optional history search, off by default (`HISTORY_SEARCH=on`, an image built with `HISTORY=1`):
  the tools `find_similar_weeks` and `search_history` over your stored daily and weekly numbers in
  Postgres with pgvector, an embedding model that runs on the server, and a separate worker
  (`ROLE=worker`) and cron service (`ROLE=enqueue`) that fill the history through a Postgres job
  queue. `HISTORY_FORGET=yes` deletes it. A job added again while it waits or runs merges its
  payload (true flags stay true), and runs again at most 3 times in a row. A worker that opens a
  fresh Garmin token loads the profile again before any data call.
  [docs/history-search.md](docs/history-search.md), [docs/history-worker.md](docs/history-worker.md).
- A Garmin call guard in every install: after a Garmin rate limit, tool calls get the rate-limit
  text for 15 minutes without calling Garmin; full mode's login refresh runs one thread at a time.
- Startup checks for the optional features' settings (`TRACING`, `OTEL_EXPORTER_OTLP_*`,
  `HISTORY_SEARCH`, `DATABASE_URL`, `HISTORY_TOKEN_KEY`, `ROLE`, `WORKER_CONCURRENCY`,
  `HISTORY_FORGET`): a wrong value stops the server with one line that never shows a secret.

### Changed

- `GARMIN_AUTH` is required (`full` or `key`, no default). Copies from before 1.0.0: set
  `GARMIN_AUTH=full` before you update, or the server does not start.
- The status reports share one limit of 6 concurrent Garmin calls per server, and a Garmin rate
  limit or login failure on any report source starts the call guard's cooldown; a partial answer
  no longer ends a login cooldown. Both reports format numbers the same way and escape `~`.
- History backfill stops only after 14 days on which Garmin answered with no data; that stop is
  re-checked later, and failed days never count. Garmin 5xx and network failures are retried
  (a 403 is not, and does not keep a day open), Garmin's "no data" is stored as an answer,
  days left open are fetched again later, and `index.complete` counts them as missing. A recheck
  stores a source's empty answer instead of keeping old values. The history worker calls Garmin
  outside its database transaction, and every history connection has statement, lock and idle
  timeouts. Deploy the app, worker and scheduler from the same commit.
- `deploy.sh` prints the linked Railway project and service and stops when the folder's link
  belongs to another service or comes from a parent folder; every change names the service. It
  asks for `GARMIN_AUTH` and `REPORT_TZ` in a terminal, creates nothing until they are valid,
  offers to run the full-mode Garmin login over `railway ssh`, and now needs `python3`.
- The refresh-token retry window is 30 s (was 120 s).
- A manual reload (`kill "$(cat /tmp/garmin-mcp.pid)"`) or any exit with status 0 no longer counts
  toward the quick exits that stop the container.
- The container runs Python as the user `app` and Caddy as `caddy`; `/data` is given to `app`
  at each start. The server's restart loop backs off up to 60 s and stops the container after 8
  quick exits in a row.
- The release check looks at time zone offsets only on commits after the previous release tag.
- Docs: the history worker and scheduler deploy with `railway up` from the same checkout, the
  scheduler needs no Garmin settings, and history search is Railway-only for now. The README
  has a quickstart block, complete key-mode lists and a note on other MCP clients. `LICENSE` is
  plain MIT; the third-party note is in `NOTICE`. Added `CONTRIBUTING.md` and an issue form.
- Dependabot keeps GitHub Actions, Python pins and the Docker base images up to date. `railway up`
  and the Docker build leave out the eval data, dashboards and recipes.

### Removed

- The token-in-URL form `https://<host>/<token>/mcp` of earlier, unreleased copies: it now
  answers `410 Gone`. Use `https://<host>/mcp` and sign in.

### Fixed

- Workout names such as "Post-race recovery jog", "Pre-race shakeout" or "Easy run, not hard" no
  longer count as hard.
- The daily report reads further activity pages when a day fills the first page.
- Course profiles no longer lose distance at a point without coordinates.
- Every text block of a tool answer is cleaned, not only the first.
- History tools answer "the database did not answer" for every database failure.

### Security

- certifi 2026.10.23: versions before 2026.10.18 bundle emSign root certificates whose
  intermediate keys were compromised (PYSEC-2026-4320).
- Garmin's Personal API client, which receives your key, is installed by hash.
- The optional features' secrets (`OTEL_EXPORTER_OTLP_HEADERS`, `DATABASE_URL`,
  `HISTORY_TOKEN_KEY`) never reach Caddy, are taken out of the server's environment once read, and
  are hidden in every log line. The tracing and history packages are installed by hash.
- The Garmin client library's own log lines (a failed call quotes the address with your display
  name and Garmin's answer) are replaced by one fixed line in the app, the history worker and the
  scheduler; registered secrets read `<redacted>` in every log line on the root handlers.
- `HISTORY_TOKEN_KEY` must be random: a key of printable characters (a typed phrase), of bytes that
  count up or down, or of one short block repeated is refused at startup, without being shown.
- The history worker reads only: `connectapi` takes no keyword but `params`, `get_*` and
  `download_*` take no `data`, `json`, `files`, `headers` or `method`, and the wrapped client is not
  reachable through its private names. With `GARMIN_AUTH=key` the app deletes a stored full-mode
  Garmin token at start; an image without the database driver says it could not check.
- `/mcp` refuses a request whose `Origin` is not this server's, Claude's or listed in
  `ALLOWED_ORIGINS` (403); `ORIGIN_CHECK=off` turns this off.
- Sign-in redirects carry `iss` (RFC 9207), and the server metadata advertises it.
- The core Python packages are installed by hash, and the base images are pinned by digest.
- The Garmin token file is written atomically with mode 0600.
- `OWNER_SECRET` and `MCP_BEARER_TOKEN` values are hidden in every log line.
- An image build check fails if the Garmin library drops the internal names full mode uses; the
  worker logs a warning while its jobs wait for a fresh Garmin token. The unused token digest
  is no longer written; its column stays, now nullable, so a rolling deploy or a rollback keeps
  working (a later release drops it).
- The container stops leftover `app` processes before giving `/data` to `app`, never follows a
  link while doing it, and creates the Garmin token folder as `app`.
- The image installs its build tools by hash, so no unhashed package is fetched during the build;
  CI installs in the same order.
- `ALLOWED_ORIGINS` accepts `http://` only for loopback hosts, and never on Railway.
