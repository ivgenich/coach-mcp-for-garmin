# Local database

A local install runs the server on your own computer, started by Claude Desktop or Claude Code over stdio,
for you alone. It has no Postgres. From 1.4.1, `LOCAL_DB` gives it one SQLite file instead, so these optional
features work there too:

- the training plans (`PLAN_TOOLS=on`) with plan tracking (`PLAN_TRACKING=on`: `log_feedback`,
  `plan_activate`, `plan_review_week`) and feedback per activity (`ACTIVITY_FEEDBACK=on`)
  ([Training plans](training-plan.md));
- the morning check-in (`CHECKIN=on`: `log_checkin`, `get_checkins`) ([Tools](tools.md#morning-check-in));
- the stored activity analyses (`ANALYSIS_STORE=on`: `analyze_activity` keeps its numbers, and
  `get_metric_trend`) ([Tools](tools.md#stored-activity-analyses)).

Nothing else changes: the tools, their answers and their rules are the same as on a hosted server.

## Turn it on

**The Claude Desktop bundle:** tick **Keep plans, check-ins and analyses on this computer** in the
extension's settings (**Settings > Extensions**). It sets `LOCAL_DB=on` with `CHECKIN`, `ANALYSIS_STORE`
and, in `full` mode, `PLAN_TOOLS`, `PLAN_TRACKING` and `ACTIVITY_FEEDBACK`; never `PLAN_WRITES`. Untick it
to turn them off again: the file stays until you delete it. (The tick sends `LOCAL_DB=true`, and the
`coach-garmin` command turns that into these lines; `LOCAL_DB=true` in a `uvx` line's `env` does the same.)

**The `uvx` line, or any other client:** add `LOCAL_DB` and the switches you want to the `env` of the
server in your client's MCP settings:

| Setting | Value |
|---|---|
| `LOCAL_DB` | `on` (default `off`): the file is `~/.local/share/coach-mcp/coach.db` (`$XDG_DATA_HOME/coach-mcp/coach.db` when that is set; on Windows `%LOCALAPPDATA%\coach-mcp\coach.db`). Or the file's absolute path, such as `~/coach/coach.db` (`~` is your home folder, on Windows too: `~\coach\coach.db` or `C:\Users\<you>\coach\coach.db`) |
| `PLAN_TOOLS`, `PLAN_TRACKING`, `ACTIVITY_FEEDBACK`, `CHECKIN`, `ANALYSIS_STORE` | `on`, each as on a hosted server. The plan tools need `GARMIN_AUTH=full`, as always |

`--check-config` refuses `LOCAL_DB`:

- unless `GARMIN_MCP_TRANSPORT` is `stdio` (the default), and on Railway, Render or Fly.io: a hosted server
  keeps its data in Postgres (`DATABASE_URL`);
- beside `DATABASE_URL` or `HISTORY_SEARCH=on`: one database, not two;
- with `PLAN_WRITES=on`: writing a plan to the Garmin calendar needs the sign-in of a hosted server (the
  `plan:write` consent), which a stdio server does not have. `plan_activate` and plan tracking work without it.

Without `LOCAL_DB`, the switches need Postgres as before, and their `--check-config` lines are unchanged.

## What is not there

- **No history search.** `search_history` and `find_similar_weeks` need Postgres with pgvector and the worker
  ([History search](history-search.md)). The plan tools never read the history index: they read Garmin and their
  own tables.
- **No worker.** The stored analyses are only the ones `analyze_activity` makes when you ask for them: no
  6-month backfill. After a rules or metrics version change the server re-derives the stored rows itself at its
  next start, in the background and without calling Garmin (not while the file flags another Garmin account,
  below); until then `get_metric_trend` lists them as
  `older_rules_not_rederived_yet`.

## The file

- **Owner-only.** The file is created readable by you alone (0600, its folder 0700); a file others can read is
  made owner-only when the server opens it. It holds the same values Postgres would, and only those: plans and
  their versions, links and feedback, check-ins, analysis numbers. No Garmin login, key or token is kept there.
- **Two clients at once.** Claude Desktop and Claude Code can both run the server on the same file: each call is
  one SQLite transaction, and one waits for the other (up to 10 seconds, then "the database did not answer").
- **Retention.** The same as on Postgres, run at each start and once a day: drafts after 30 days, ended plans
  and feedback after 392 days, check-ins after 90 days, analyses and the copies of planned
  workouts after the history's retention.
- **The account.** With the plan tools (`PLAN_TOOLS=on`, `full` mode only), there is no history index to record
  your Garmin account, so the server reads it itself: at each start, one guarded Garmin read (today's daily
  summary) gives the profile id, and the first one is kept (as a fingerprint, never the id). When that read fails
  (no network, a Garmin pause, an expired login), it tries again every 15 minutes. Until the first read
  `plan_get` answers that the account is not read yet. If the server is later signed in to another Garmin
  account, the stored plans, check-ins and analyses are hidden, as on a hosted server, and the answers say to
  sign in to the first account again or to start over (below), never `HISTORY_FORGET`, which needs
  `DATABASE_URL`. Signed in to the first account again, the read at the next start brings its data back as it
  was; nothing was written under the other account. Without the plan tools (always in `key` mode) the server
  makes no such read and binds no account: each check-in and analysis is kept under its own account's
  fingerprint, so another account finds none of the first one's.
- **Starting over.** Quit the clients and delete the file (and the `-journal` file next to it, if there is
  one). This is the local `HISTORY_FORGET`: everything in it is gone, and a backup of your computer keeps what
  it held when it was taken.
- **Logs.** A failure logs a fixed line with the error's class name only: never a value, an account or the
  file's path.
- **A broken file.** The tools answer that the database did not answer. A file SQLite cannot open (a copy cut
  short, another kind of file at that path) logs `local database: cannot open the file`; a record the server
  cannot read (an edit by hand: broken JSON, or a key of the wrong type for its table) logs
  `local database: database error`. Start over (above), or put back a copy from a backup.

See [SECURITY.md](../SECURITY.md#how-the-local-database-behaves) for the details a security report may depend on.
