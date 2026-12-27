# Maintenance

## Garmin did not answer at the start (full mode)

The server logs in to Garmin once, when it starts. If Garmin does not answer then, the server tries again by itself
(from 1.4.6): after 30 seconds, then after pauses that double, at most 15 minutes (a rate limit: 15 minutes, then 30,
then every hour). From 1.4.6 a 403 or 404 counts as no answer too, with the pauses of a rate limit: a network in front
of Garmin that blocks the server's address answers so. Until a try works, tools answer `Error: Garmin Connect did not answer when this server started ...`
(for the first 15 minutes after a rate limit, the rate-limit text) and send Garmin nothing, `/readyz` answers 503 with
`{"status":"failed","garmin_login":"retrying"}`, and `/healthz` stays 200. There is nothing to do: do not log in
again, and do not restart the server over and over, because each start sends a login of its own (none while a rate limit
stored in the database still runs: then the first try waits for its end). The server log has a `garmin login:` line for
each failed try and one when it works. After a 403 or 404 it can also be the login: the tools and the setup page then say
to sign in again, as below, if it lasts longer than a day.

A deploy in that time works, but `scripts/test-connector.sh` and `scripts/deploy-all.py` end with a failure that says so:
wait 15 minutes and run the same command again. `deploy-all.py` deploys nothing twice.

A 503 with `{"status":"failed"}` alone is a login that is missing or that Garmin refused. The server never tries that
one again: log in, as below.

## Garmin login expired (full mode)

The Garmin login tokens last about 6 months. When they expire, tool calls answer `Error: Garmin login missing or
expired. ...`, while `/readyz` still answers 200, so that no platform restarts the server for it. To catch it early:

- `/readyz` says `{"status":"ready","garmin_login":"expired"}` while the last recorded Garmin call was a refused
  login (the history worker's calls count too). Another failure after it, such as a rate limit, hides the word until the
  next refused call. An uptime monitor that looks for the word `expired` in
  `https://<your-host>/readyz` can email you. Anyone can read that address, so it says nothing more.
- With tracing on, the alert **Garmin login expired** ([Tracing](tracing.md#create-the-four-alerts)).
- **Garmin calls** on the setup page, or `launch.py --garmin-status`
  ([Is Garmin still working?](garmin-login.md#is-garmin-still-working)).

On the setup page: open `https://<your-host>/setup`, type the owner secret, and under **Garmin
login** type your Garmin email and password. Because a login is already stored, the form asks for
the owner secret once more. After **Garmin connected** the server restarts by itself and loads the
new tokens. ([The setup page](garmin-login.md#the-setup-page).)

In a terminal instead: run `railway ssh`, then
`garmin-mcp-auth --token-path /data/tokens --force-reauth`, then
`kill "$(cat /tmp/garmin-mcp.pid)"` (the server restarts with the new tokens within a few
seconds, and first makes the files the login wrote as root its own), then `exit`.

With Docker: in the project folder, run
`docker compose exec app garmin-mcp-auth --token-path /data/tokens --force-reauth`, then
`docker compose restart app`. The server loads the new tokens in a few seconds. It does not
notice them by itself, because old tokens were already there when it started.

## Turn the setup page off

Once Garmin works you can turn the browser setup page off: set `SETUP_PAGE=off` in the server's
settings and deploy the change. Every `/setup` address then answers 404. The terminal login
(`garmin-mcp-auth`) and `GARMIN_PERSONAL_API_KEY` keep working, and in `key` mode the server keeps
using a key you entered on the page. Set `SETUP_PAGE=on` (or delete the setting) when you need the
page again, for example to enter a new key.

## Renew the Garmin key (key mode)

Garmin emails you about a week before your key expires. In its last day, the server log also
warns: `garmin key mode: the Personal API key expires at <time>; make a new key in Garmin
Connect before then`. Once the key has expired, or you deleted it in Garmin Connect, every tool
answers `Error: Garmin login missing or expired. This server cannot read Garmin data until its
owner makes a new Personal API key in Garmin Connect and sets it on the server.`

Create a new key ([Key mode: create a key](garmin-login.md#key-mode-create-a-key)) and put it in
place of the old one, without typing it on a command line:

- On the setup page (when the key is not set as `GARMIN_PERSONAL_API_KEY`): open
  `https://<your-host>/setup`, type the owner secret, paste the new key, choose its expiration
  period and type the owner secret once more. The server checks the key with Garmin, stores it and
  restarts. The page then shows the day you said the key expires, and the server log warns from 7
  days before.
- Railway, with deploy.sh: `./scripts/deploy.sh --set-garmin-key` in your clone. It asks for the
  key at a prompt that does not show it, and deploys.
- Railway, with the CLI only: the `read -rs` line in [Settings](deploy-railway.md#settings), with
  `NAME` = `GARMIN_PERSONAL_API_KEY`.
- Railway, in the dashboard: the service's **Variables**, `GARMIN_PERSONAL_API_KEY`, then deploy
  the change.
- Docker: the key command in [Settings](deploy-docker.md#settings), then
  `docker compose up -d --force-recreate app worker` (without history search, `app` alone).

With history search in `key` mode the worker has its own copy of the key: on Railway set
`GARMIN_PERSONAL_API_KEY` on the worker service too (unless it is a shared variable) and run
`./scripts/deploy.sh --worker`. A key renewed on the setup page does not reach the worker: set it as a
variable instead.

The server makes a new access token from the new key by itself. Then delete the old key in
Garmin Connect.

## Rotate the owner secret

Lost it? It is stored in your server's settings, so you can read it there again: on Railway, in
the service's **Variables** (`OWNER_SECRET`; with the CLI,
`railway variable list --kv | grep ^OWNER_SECRET=`); with Docker, in the `.env` file in your
project folder (`grep '^OWNER_SECRET=' .env`). Set a new one when you can't read it, or when it may have
leaked.

Set a new one too when the server's log, `launch.py --check-config` or `scripts/setup.sh --check` says
`OWNER_SECRET is easy to guess`: a secret picked by hand from repeats, runs such as `abc` or `123`, or
common words. From 1.4.2 the server refuses such a secret and does not start (1.4.1 only warned):
the log has `launch: config error: OWNER_SECRET is easy to guess ...`. The commands below make one that
passes; with Docker, `./scripts/setup.sh` also finds such a secret and puts a new one in `.env`
([1.4.2's note](updates.md#142-an-easy-to-guess-owner-secret-stops-the-server)).

Do it right away if the secret may have leaked. It also signs everyone out, ends every setup-page
session, and makes a Personal API key you entered on the setup page unreadable (enter the key
again on the page afterwards):
`./scripts/deploy.sh --rotate-secret`. Every sign-in is revoked when the
new deployment starts, so every client signs in again with the new secret: in claude.ai,
**Reconnect** the Garmin connector (Customize → Connectors); in Claude Code, `/mcp`. The
static `MCP_BEARER_TOKEN` is not affected: rotate it too (`--rotate-token`) or delete it
(`railway variable delete MCP_BEARER_TOKEN`).

Without deploy.sh:

- Railway, with the CLI (this deploys the change):

  ```
  S="$(LC_ALL=C tr -dc 23456789abcdefghjkmnpqrstuvwxyz </dev/urandom | head -c 40 | sed 's/...../&-/g; s/-$//')"; printf '%s' "$S" | railway variable set OWNER_SECRET --stdin; unset S
  ```

  Then read it with `railway variable list --kv | grep ^OWNER_SECRET=`.
- Railway, in the dashboard: the service's **Variables**, `OWNER_SECRET`, edit, paste 32 or more
  random characters from your password manager's generator, then deploy the change.
- Docker: run the owner-secret command from [Settings](deploy-docker.md#settings) again, then
  `docker compose up -d --force-recreate app`.

A secret you choose yourself must be 32 to 256 characters with at least 12 different ones; a
password manager's generator makes one.

## Rotate the static token

For the optional `MCP_BEARER_TOKEN`. Do it right away if the token may have leaked:
`./scripts/deploy.sh --rotate-token` prints the new one once. Then update the
header wherever you use it (Claude Code: `claude mcp remove garmin`, then add it again).
To turn it off: `railway variable delete MCP_BEARER_TOKEN`.

The token skips the sign-in page, so generate it, never pick it by hand: the server refuses to
start with one under 32 characters, with fewer than 7 different characters (10 from 64 characters), or built from repeats,
runs such as `abc` or `123`, or common words (`0123456789` four times, `password` and a year). `/mcp`
has no limit on wrong tokens; the server log shows `mcp: refused a bearer token from <address>` once per
caller address and hour (past 50 addresses in an hour, one line with the count of the rest), which is
how a guessing run shows.

Without deploy.sh:

- Railway, with the CLI:
  `T="$(openssl rand -hex 32)"; printf '%s' "$T" | railway variable set MCP_BEARER_TOKEN --stdin; unset T`.
  Read it with `railway variable list --kv | grep ^MCP_BEARER_TOKEN=`.
- Docker:

  ```
  (umask 077; T="$(openssl rand -hex 32)"; grep -v '^MCP_BEARER_TOKEN=' .env > .env.tmp; printf 'MCP_BEARER_TOKEN=%s\n' "$T" >> .env.tmp && mv .env.tmp .env)
  ```

  Then run `docker compose up -d --force-recreate app`, and read it with
  `grep '^MCP_BEARER_TOKEN=' .env`.

## Moving from the token-in-URL version

Copies of this server from before 1.0.0 took a token in the URL. The `https://<your-app>.up.railway.app/<token>/mcp`
form now answers `410 Gone`, and claude.ai no longer uses the token. Run
`./scripts/deploy.sh` once (it generates the owner secret), then remove the old Garmin
connector in claude.ai and add it again as in [Connect Claude](connect-claude.md). If you ever used the URL form, the
token may be in Railway's HTTP logs: run `./scripts/deploy.sh --rotate-token`, or delete
it: `railway variable delete MCP_BEARER_TOKEN`.

`GARMIN_AUTH` is required (`full` or `key`, no default). Copies from before 1.0.0: set
`GARMIN_AUTH=full` before you update, or the server does not start.

## Back up before a deploy (Railway)

With history search on, the Postgres database holds your training plans, the feedback you logged after
each session, the feedback by date and (from 1.4.0, `ACTIVITY_FEEDBACK=on`) the feedback per activity. Two things need a copy before a deploy, and they are in two places:

- **The plans and the feedback** (in the database). From 1.2.5 on, `./scripts/deploy.sh` exports them
  before each upload when `HISTORY_SEARCH=on`: the running server writes them as JSON over `railway ssh`,
  and the file lands on your computer only, mode 600, in `~/.local/state/coach-mcp/exports/`
  (`DEPLOY_EXPORT_DIR` picks another folder; never one inside the clone). The script prints the counts,
  never the content. If the export fails, a terminal asks whether to deploy anyway; without a terminal the
  script stops. `DEPLOY_EXPORT=off` skips it. It runs after the release check and the pre-race freeze, so
  a deploy they stop exports nothing, and before the script sets any service variable: the old server
  answers it with its old secrets, and when it stops there no secret or token has changed. Ctrl-C during
  the export leaves no part of the file behind. The server you deploy over must have the export: the
  first deploy of 1.2.5 over 1.2.4 has none, so answer yes once. That deploy only adds a table (migration 005)
  and changes no plan or feedback row.
- **The Garmin login and the sign-ins** (on the `/data` volume, not in the database). Before a deploy that
  changes the login or the sign-in, copy them on the volume: run `railway ssh`, then

  ```bash
  umask 077
  cp -a /data/tokens /data/tokens.bak
  python -c "import sqlite3; sqlite3.connect('/data/auth.sqlite').backup(sqlite3.connect('/data/auth.sqlite.bak'))"
  ```

  Delete the copies once the new version has run for a week without a rollback.

The feedback per activity (`ACTIVITY_FEEDBACK=on`, [Training plans](training-plan.md#feedback-per-activity):
rpe, equipment and declared lengths) is in the export from 1.4.0, as the table `activity_feedback`, when the
database has it; importing it needs a server of 1.4.0 or later. The stored activity analyses (`ANALYSIS_STORE=on`,
[Tools](tools.md#stored-activity-analyses)) are not: the worker computes them from Garmin again, as the history
days.

The morning check-ins (`CHECKIN=on`, [Tools](tools.md#morning-check-in)) are in the export from 1.4.5, as the
table `checkins`. The server keeps them 90 days, and neither the export nor the import takes an older one. The
short marks that keep the doctor's sentence for the rest of a day are not in it.

The file holds health numbers (effort, pain and where it hurts, and how you felt in each check-in) and the salt of your account's
fingerprint: keep it like a password manager export. Never put it in the repository, an issue or a chat. It
holds no token, no history days or vectors (the worker fetches those from Garmin again), no sign-in and no
Garmin login.

To save one or put one back by hand, use the next section's command. Files of older versions still import; one
without check-ins just adds none.

### Weekly backup

`deploy.sh` saves an export only when you deploy. Between two deploys, new plans, feedback and check-ins exist only
in the database. Railway's own volume backups need its Pro plan; without it, these files are the only copy. So save
one each week, from your linked clone (Python 3.10 or newer):

```bash
python3 scripts/backup.py
```

It asks the running server for the export over `railway ssh`, checks it as the import would, and saves it beside
deploy.sh's: mode 600, in `~/.local/state/coach-mcp/exports/` (`DEPLOY_EXPORT_DIR` or `save --dir` picks another
folder). It prints the counts, never the content, and changes nothing on the server. It asks the service
your clone is linked to. If that is not the app, name the app's service with `--service` or `DEPLOY_SERVICE`. Its first
line names the project and the service it asks: check them once, above all with more than one install. A backup with no
plans, no feedback and no check-ins is saved too, and says so.

To put a backup back:

```bash
python3 scripts/backup.py restore ~/.local/state/coach-mcp/exports/plans-<time>.json
```

**On the way.** A real export is one line of about 10 MB, and a terminal between the two computers may cut a line
that long. So `backup.py` uses the packed form (`launch.py --export-plans - --packed`): the same file compressed, in
lines of 76 characters, with a line count and a SHA-256. A copy that lost or changed anything is refused, and then
nothing is saved or restored. A server older than 1.4.5 has no packed form: `backup.py` then saves its plain export,
without check-ins, and cannot restore to it.

**Old files.** They hold check-ins for as long as you keep them, also those the server has deleted after 90 days or
that you cleared. List the files older than 90 days with
`find ~/.local/state/coach-mcp/exports -name 'plans-*.json' -mtime +90`, and delete the ones you no longer want.
Keep the newest, and a copy of it on an encrypted disk besides this computer.

**On a schedule (macOS).** Save this as `~/Library/LaunchAgents/coach-backup.plist`, with your clone's folder in
place of `$HOME/coach-mcp-for-garmin`. When that clone is linked to another service than the app, or is older than
1.4.6, write `backup.py" --service <the app's service>` in the `exec` line. A schedule
does not read your shell's settings, so `PATH` must name the folders of `python3` and `railway`
(`command -v python3 railway` prints them). The first `python3` on that `PATH` must be 3.10 or newer (macOS's own
`/usr/bin/python3` is older, and `backup.py` then stops with one line that says so); safest is the full path that
`command -v python3` prints in place of `python3` in the `exec` line:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>coach-backup</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/sh</string>
    <string>-c</string>
    <string>exec python3 "$HOME/coach-mcp-for-garmin/scripts/backup.py" &gt;&gt;"$HOME/Library/Logs/coach-backup.log" 2&gt;&amp;1</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin</string></dict>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Weekday</key><integer>0</integer>
    <key>Hour</key><integer>20</integer>
    <key>Minute</key><integer>0</integer>
  </dict>
</dict>
</plist>
```

Turn it on with `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/coach-backup.plist`, try it once with
`launchctl kickstart gui/$(id -u)/coach-backup`, and read the log. Turn it off with
`launchctl bootout gui/$(id -u)/coach-backup`. A Mac that was asleep at that time runs it when it wakes. A failed
run (an expired `railway login`, say) only writes to the log, so look now and then whether the newest file is recent.

**What was tried.** The export over `railway ssh` has run before each deploy to a real service since 1.3.1. The packed
form and the import were tried on a real Postgres with a file of 10.8 MB, through a terminal that cuts long lines and
does not pass the end of the input on. On 23 December 2026 the newest backup of a real server was restored with 1.4.6's
import into an empty Postgres 17 on a computer: every row came back, a second restore added nothing, and an export of
the copy was the same as the backup. The import over `railway ssh` into a Railway database has not been tried yet: the
[restore drill](#restore-drill-about-45-minutes) checks that.

### What the import does

The import adds only the rows the database does not have, so running it twice adds nothing the second time
and never overwrites a newer row. It first creates the tables when the database is empty. Import the newest
export: an older file also adds back what was removed since (a plan the retention removed, a proposal
the weekly review dropped). It refuses, and changes nothing, when:

- a value in the file is not valid (it names the table, the row and the column, never the value);
- the database has another fingerprint salt: a new database the server has already used. Wait until the
  history worker has indexed a day (a few minutes after the first start; the import says when it has not),
  then run it again with `--rebind-account`: the file's plans and feedback move to this database's account;
- no row of the file belongs to the database's Garmin account (a file of another account); a file that has
  the database's account and others too is imported, and each row keeps its own account;
- the database already has another active plan of the same account.

A file can hold rows of several Garmin accounts, when the old server once signed in to another account.
With `--rebind-account` only the rows of the account the old server's history index belongs to (the file's
`account_fp`, written once its history worker had indexed a day) move to this database's account; the rows of
the other accounts are left out, and the counts show them as not added. Moving them all would give one Garmin
account the plans and health numbers of another. The history index keeps the first account it indexed: while
the old server was signed in to another Garmin account (history search says so), the export writes no
`account_fp`, since that account would be the wrong one. If the file has several accounts but no
`account_fp`, the import refuses `--rebind-account`: import that file without it into a new database, before
the server first starts there, and every account keeps its rows.

A full restore on a new Postgres: deploy with the new `DATABASE_URL`, run the import (with
`--rebind-account` if it asks for it), then check `plan_get` in Claude. `plan_get` shows the plans once the
history worker has indexed its first day.

### Restore drill (about 45 minutes)

Do it once, outside a race freeze, on a server of 1.4.5 or later with `HISTORY_SEARCH=on` and at least one stored
plan. It proves that a backup of the real server restores into an empty database. It uses a
throwaway Postgres in the same Railway project; the live database only gets read, and the app's variables
do not change, so nothing redeploys. Work in your clone, linked to the project (`railway status` names it).

1. **A throwaway database (10 minutes).** In the project: New, Database, PostgreSQL, from the same pgvector
   template as your history database (the Postgres step of
   [History worker](history-worker.md#set-it-up-on-railway)).
   Name the service `restore-drill`, keep it private (no TCP proxy), and wait until it is green.
2. **Back up the live server.** `python3 scripts/backup.py save --dir ~/coach-drill`. It must say `Saved:` with
   your numbers of plans and check-ins.
3. **Restore into the throwaway database.** Read its private address into a shell variable, so it lands in no file
   and no shell history, check that it is set, and run the restore with it. The app's server does the work, on that
   database instead of its own:

   ```bash
   DRILL_URL="$(railway variables --service restore-drill --kv | sed -n 's/^DATABASE_URL=//p')"
   test -n "$DRILL_URL" && echo set
   test -n "$DRILL_URL" && BACKUP_DATABASE_URL="$DRILL_URL" python3 scripts/backup.py restore ~/coach-drill/plans-*.json
   ```

   It must print `plans import: added plans N of N, ...` with every table's two numbers equal: the empty
   database took every row. The address, which holds that database's password, goes to the server on stdin
   (`--database-url-stdin`), so no list of running commands shows it. If the check printed nothing, the service has another name: stop, since without the
   address the restore would go to the live database.
4. **Run the same restore again.** It must print 0 added in every table: a second import adds nothing.
5. **Back up the throwaway database and compare.**

   ```bash
   test -n "$DRILL_URL" && BACKUP_DATABASE_URL="$DRILL_URL" python3 scripts/backup.py save --dir ~/coach-drill/copy
   python3 -c 'import json,sys; a,b=(json.load(open(f)) for f in sys.argv[1:]); m=["meta "+k for k in ("fp_salt","plan_install_tag") if a["meta"][k]!=b["meta"][k]]; t=[k for k in a if k not in ("exported_at","server_version","meta") and a[k]!=b.get(k)]; print("same" if not m+t else "differ: "+", ".join(m+t))' ~/coach-drill/plans-*.json ~/coach-drill/copy/plans-*.json
   ```

   It must print `same`; otherwise it names the tables (never a value) that differ. The throwaway file has no
   `account_fp` (only the history worker writes it), so the comparison leaves it out.
6. **Clean up.** Delete the `restore-drill` service and its volume on the project canvas, run
   `unset DRILL_URL`, and delete `~/coach-drill` (it holds health numbers).
7. **Write down the result** with the date and the server version, in place of **What was tried** above (and close
   the matching issue, if any). If a step failed, open an issue with the message only, never the file.

## Uninstall and revoke

1. **Remove the connector from Claude.** On claude.ai: **Customize → Connectors**, select the
   connector, and click **Remove** (or find it in the three-dot menu). On Team and Enterprise, an Owner
   removes it in **Organization settings → Connectors**. If you added the server to Claude Code
   with `claude mcp add`, run `claude mcp logout garmin`, then `claude mcp remove garmin`.
2. **Delete the server and its volume.** That deletes the Garmin login or key, the owner secret
   and every sign-in.
   - Railway: open the volume's **Settings** tab and click **Wipe Volume**: Railway deletes its
     data and its backups and restarts the service. Then delete the volume
     (`railway volume delete --volume <name>` in your clone, or from the project canvas), and
     then the project: its **Settings**, **Danger** tab, **Delete Project**, or
     `railway delete --project <name>`, which asks you to confirm (with 2FA on, have your code
     ready). Railway keeps a deleted volume for up to 48 hours and emails you a link to restore
     it; the wipe has already emptied it.
   - Docker: in the project folder, run `docker compose down --volumes --rmi all`. It removes
     the containers, every volume (the Garmin login or key cache, every sign-in, the stored history
     and, for choice 2, the certificate) and the images. Then run `rm .env tunnel.env` and delete
     `backups/` if you made backups: a backup holds the Garmin login. In the Cloudflare dashboard,
     delete the tunnel (**Networking → Tunnels**) and the DNS record of its hostname if one is left;
     with your own domain, delete its DNS record.
   - Render, Fly.io and Coolify: the **Remove** part of each guide
     ([Render](deploy-render.md#remove), [Fly.io](deploy-fly.md#remove)); in Coolify, delete the
     resource with its volumes.
3. **Revoke Garmin access.** `key` mode: delete the key on the Garmin Connect website (the
   Personal API Key page); Garmin says a deleted key and its access tokens stop working. `full`
   mode: deleting the volume deleted the server's Garmin tokens. If you think they leaked, also
   change your Garmin password; Garmin does not document whether that ends sessions that already
   exist.
4. **Optional features.** History search: delete the Postgres, worker and cron services with the
   project; Postgres backups can still hold copies, so check your Railway backup settings
   ([History search](history-search.md#forgetting)). Tracing: delete the tracing project or stack
   at your tracing service and revoke its token.
5. **Your own computer.** If you deployed with deploy.sh, delete `~/.local/state/coach-mcp/` (its
   deploy record and the plan exports, which hold health numbers) and `~/.config/coach-mcp/race-dates`.
6. **Optional:** delete the Claude chats that hold your health data, the routines and the page of
   the morning report recipe, and the owner secret in your password manager.

## The pre-race freeze

Railway with deploy.sh only. In the 10 days before a race, through race day, `scripts/deploy.sh`
stops a deploy that would change what your server runs, so the coach you read every morning does
not change in race week.

1. Write your race dates in a private file on the computer you deploy from, one date
   (`YYYY-MM-DD`) a line; text after the date, blank lines and `# comments` are ignored:

   ```
   2027-04-11  B race
   2027-06-20  A race
   ```

   The default path is `~/.config/coach-mcp/race-dates`; `DEPLOY_RACE_DATES` sets another. Keep
   it outside your clone: deploy.sh stops when it is inside, where git could commit it. The
   script never prints a date or a line of the file, and never writes them anywhere.
2. Deploy once before the window, so the record knows what each service runs
   ([What deploy.sh deploys](deploy-railway.md#what-deploysh-deploys)).

In the window, deploy.sh compares the commit you deploy with the last deploy of the same service
in the record (the app, the worker and the scheduler each have their own). It goes on when every
file that differs is in `docs/`, `recipes/`, `evals/`, `lab/`, `.github/`, `ext/tests/`,
`scripts/tests/`, `scripts/cichecks/`, a `scripts/ci-*` file, `scripts/split-check.py`,
`scripts/split_served.py`, `README.md`, `CHANGELOG.md`, `CONTRIBUTING.md`,
`SECURITY.md`, `AGENTS.md`, `CLAUDE.md` or a lint settings file (`ruff.toml`, `ruff-ratchet.json`,
`mypy.ini`, `.gitleaks.toml`): none of these reaches the running server. Otherwise it stops,
lists up to 10 of the other files and changes nothing. It also stops in the window when it cannot
tell what changes: no deploy of that service in the record (on this computer), the last deployed
commit is not in this clone (`git fetch origin`), or a line of the dates file is not a date.

To deploy anyway, add `--freeze-override "reason"`, for example
`./scripts/deploy.sh --freeze-override "Garmin login fix, cannot wait"`. The reason (one line, up
to 200 characters) is written to the deploy record, with the time, the service and the commit,
before anything changes; with no reason the script stops. Outside the window the override is not
used and not recorded.

With no dates file, or none of its lines a date, there is no freeze: deploy.sh says so once and
goes on. A first deploy (a new service) is never checked. Deploys made by hand with `railway up`,
from the dashboard, or by the Railway template are not covered.

Neither is a rollback to a release older than 1.2.5: it runs that release's own deploy.sh, which
has no release check and no freeze and records nothing. The record then still names the newer
commit, so the next freeze check would compare with a commit the server no longer runs. After such
a rollback, delete that service's lines from the record: in the window the next deploy then stops
until you override it, and outside it the next deploy starts the record again.

## Upstream update (for maintainers)

The Dockerfile pins `GARMIN_MCP_REF` to a commit and `GARMIN_MCP_SHA256` to the SHA-256 of
GitHub's archive of that commit, so a plain redeploy rebuilds the same code and pip refuses any
other bytes. To take a fix, set `GARMIN_MCP_REF` to a newer commit from
[the repo](https://github.com/Taxuspt/garmin_mcp/commits/main) (one on its `main` branch, not a
commit that exists only in a fork), set `GARMIN_MCP_SHA256` to the new archive's digest
(`curl -sSL https://github.com/Taxuspt/garmin_mcp/archive/<commit>.tar.gz | shasum -a 256`), regenerate
`constraints.txt` from that commit's `uv.lock`, regenerate the hashed files with `scripts/lock.sh`
(it rewrites `config/requirements-core.txt`, `config/requirements-build.txt` and the others from
`constraints.txt` and the Dockerfile's requirement list; `scripts/lock.sh --check` only reports), copy
the new commit into `vendor/garmin_mcp/` for the local install's package with
`python3 -B scripts/vendor-upstream.py` (it downloads the same archive, refuses other bytes and rewrites
`vendor/UPSTREAM.json`; a unit test fails while the copy is not the Dockerfile's commit, and CI's local-install
job runs `--check`, which compares every file with the hash-pinned archive itself), set the new pins
in `pyproject.toml`'s `dependencies` too and run `uv lock` (`scripts/tests/test_packaging.py` fails
while they differ from `constraints.txt`), and redeploy. The build fails, instead of the server, if the update breaks a hook or a helper `ext/` relies on.

Hooks on upstream that `launch.patch()` checks at build time (beside the status modules' selfchecks):
the course module's `register_tools` (where this repo's tools join), the pending login client's
`login_state()` (the setup page), and, since upstream a2ca5fc, `_off_event_loop()`. Upstream's
`_ToolFilter.tool()` wraps every tool with it to run the body on an AnyIO worker thread (its #449);
`patch()` turns it into the identity, so every tool stays on `mcp2_compat`'s tool loop, one call at a
time, as the Garmin call guard and the rate-limit cooldown expect. The build fails when
`_ToolFilter.tool()` no longer calls it or upstream's `__init__.py` hands work to a thread pool
anywhere else (`_check_off_event_loop_hook()`). It also fails when the walks through upstream's client
wrappers no longer reach garminconnect's own client (`feature_startup.check_client_walks()`: the token
refresh and the plan's writes), and when a small made-up FIT file no longer reads as -10 % drift
(`weekly_status.selfcheck()`). For the thread pool, look at what changed before you adopt worker threads,
which needs its own review of the call guard and the rate-limit handling. Also check with each bump:
that upstream's new write tools are in its `ADDITIVE_TOOLS` or `DESTRUCTIVE_TOOLS` and not in
`config/enabled-tools.txt`; that a new upstream setting cannot widen the tool list or change the
sign-in (`GARMIN_TOOL_PROFILE` and `GARMIN_MCP_HTTP_TOKEN` are refused at start,
`REFUSED_UPSTREAM_SETTINGS` in `ext/launch.py`); and that `tool_errors` still reads
upstream's failure texts (`test_tool_errors.UpstreamTexts`).
Keep the `garminconnect` pin as it is when you do: it is pinned apart from upstream (next section).
Keep the `mcp==2.3.0` pin and its 2.x dependencies when you regenerate: upstream's
`uv.lock` still pins mcp 1.x (see [MCP protocol](protocol.md)). Once upstream itself
moves to mcp 2.x (its issue #344), `ext/mcp2_compat.py` can go.

What tells you upstream moved: CI's weekly `upstream lag` job (Mondays, with the scheduled run; start it
any time with Actions > CI > Run workflow). It runs `python -B scripts/ci-checks.py upstream-lag`, which
asks GitHub how many commits upstream's `main` has after `GARMIN_MCP_REF`, and lists the files they change,
flagging the ones the image depends on (`src/garmin_mcp/__init__.py` and `tool_annotations.py`, which
`ext/` hooks, and `pyproject.toml` and `uv.lock`, whose pins `constraints.txt` follows). Any lag is a
warning on the run and in its summary. The job fails, and so the red run reaches you by email, when the
oldest commit the image lacks is more than 30 days old or upstream's `pyproject.toml` or `uv.lock` changed.
It also says when PyPI has a newer `garminconnect` than the pin, as a warning only (next section). A
network or API error is a warning, never a failure.

What tells you a bump would break: the weekly canary (`.github/workflows/canary.yml`, Mondays half an
hour after CI; start it any time with Actions > Canary > Run workflow). In a venv of its own it installs
the image's pins, then upstream's `main` at its newest commit and the newest `garminconnect` from PyPI
over them (`python -B scripts/ci-checks.py canary-install`; those two without a hash, as neither has a
recorded one yet). Then it runs the Dockerfile's own self-checks with this checkout's `ext/`
(`canary-selfcheck`: the hooks, `launch.patch()` and the selfchecks, without the `HISTORY=1` ones) and
the full test leg. It only reads: no secret, a read-only token, nothing published or opened, and no push
or pull request waits for it. A red run reaches you by email: read which step failed and why before
you bump either pin (this section and the next), and fix `ext/` in the same change. Its summary names
both versions it tried; `pip check`'s lines in the log are a report only (upstream's own pins always
conflict with the image's).

## garminconnect update (for maintainers)

`garminconnect` is the library that logs in to Garmin and sends every request in full mode. Since
1.2.2 it is pinned apart from upstream garmin_mcp (0.3.22; upstream's `pyproject.toml` still says
`garminconnect==0.3.2`, so `pip check` reports that conflict and CI expects it). Dependabot never
proposes it. To move it:

1. Read the [release notes](https://github.com/cyberjunky/python-garminconnect/releases) between
   the two versions: the login flow, the token file, renamed methods, new dependencies.
2. Change the version in `constraints.txt` and in the Dockerfile's requirement list, then run
   `scripts/lock.sh core`. A release younger than 14 days needs the owner's exception (the script
   prints a NOTE for it).
3. Run the full test leg (`REQUIRE_UPSTREAM=1 python -B scripts/ci-unittest.py` in a Python 3.14
   environment built by `scripts/ci-checks.py install-full`). The hook tests fail when the
   library moved something `ext/` wraps: the request path guard (`ext/garmin_paths.py`), the
   token refresh lock, the token file write and the retry switch (`ext/garmin_guard.py`). The
   image build runs the same checks. Two of them read the library's source: a function of
   `garminconnect.client` or `garminconnect.api` that reaches the API session outside
   `Client._run_request` fails the build (`check_path_guard_hook`; if the new function is a
   legitimate second transport, guard it and add it to `SESSION_USERS` in `ext/garmin_transport.py`),
   and so does a retry loop that moved (`check_retry_hooks`: the `retry_attempts` switch, the
   three tries of a profile load, the re-send after a 401).
4. Do the live login test below on the release candidate, before the release.

Live login test (the owner, on the real server; at most one forced login a day):

1. Before the update: back up `/data` (`scripts/setup.sh --backup`; on Railway copy the folder
   with `cp -a /data/tokens /data/tokens.bak` over `railway ssh`), and check that
   `ls -ld /data /data/tokens` shows two folders and no symbolic link (garminconnect 0.3.10 and
   later refuse a token path with a symbolic link in it, and the server would then ask for a new
   login).
2. Old tokens, new library: deploy the release candidate. `/readyz` answers 200 and one read
   tool (`get_daily_status`) answers, with no new login.
3. A token refresh: within about a day the token file's time changes
   (`stat -c '%a %U %y' /data/tokens /data/tokens/garmin_tokens.json` shows `700` and `600`), the
   tools still answer, and the log has no line that quotes a Garmin path.
4. A full login with MFA, only after steps 2 and 3:
   `garmin-mcp-auth --token-path /data/tokens --force-reauth`, then restart the server
   (`kill "$(cat /tmp/garmin-mcp.pid)"`). The new token file must hold all three values (this
   prints only true or false):
   `python -c "import json;d=json.load(open('/data/tokens/garmin_tokens.json'));print({k: bool(d.get(k)) for k in ('di_token','di_refresh_token','di_client_id')})"`
5. One read tool answers again.

On a 429 during a login: stop and wait at least 48 hours; do not try again the same day. To go
back, redeploy the previous image: the token file has the same format in every 0.3.x, so the old
version reads the tokens the new one wrote, with no new login. Delete the backup copy of the
tokens once a week has passed without a rollback.

The two base images (`caddy` and `python` in the Dockerfile) are pinned by tag and by digest.
Dependabot proposes new ones; to bump by hand, change the tag and put in the digest that
`docker buildx imagetools inspect <image>:<tag>` prints. Keep the Caddy version equal to
`scripts/ci-tools.sh` and the Python version equal to `FULL_PYTHON` in the four workflows that set it
(`ci.yml`, `canary.yml`, `evals.yml` and `release-image.yml` in `.github/workflows/`). A Caddy bump also checks Caddy's license at the new tag:
`gh api 'repos/caddyserver/caddy/contents/LICENSE?ref=v<tag>' --jq .sha` prints its blob id. When it
differs from `git hash-object licenses/caddy/LICENSE`, vendor the new text (`--jq .content | base64 -d`).
Then add the tag and the blob id to `CADDY_LICENSE_BLOBS` in `scripts/tests/test_edge_files.py`, and put the new
version in `NOTICE`.

No Debian package is pinned on top of the python base now: the `python:3.14.11-slim` rebuilt on
19 Dec 2026 has the glibc fix that 1.4.2 and 1.4.3 installed again. When a fix has to go in before the
base image has it ("Image scan findings" below), add one `RUN apt-get ...` step right after `FROM python:`
that installs each package as `name=<fixed version>`, and put the base image's digest into
`DEBIAN_PINS_BASE` in `scripts/cichecks/pins.py`: `ci-checks.py pin-drift` then fails as soon as the
Dockerfile's python digest moves (Dependabot's docker pull request included). Then look at the new
image's packages:
`docker run --rm --entrypoint dpkg-query python:<tag>@sha256:<digest> -W <package> ...`.
Drop the pins of each package at its pinned version or later (a later version would fail the build
anyway: apt refuses to downgrade); with no pin left, delete the step and set `DEBIAN_PINS_BASE = ""`.
With pins left, put the new digest into `DEBIAN_PINS_BASE` and keep the step.

The compose files at the top run three more images, pinned by tag and digest the same way, and
Dependabot proposes them too (its docker-compose entry; never the project's own images). Each pull
request is a reminder: apply it on the release branch together with its partners, then close it.
`caddy` in `compose.caddy.yaml` stays equal to the Dockerfile's `FROM caddy:` and
`scripts/ci-tools.sh`; `pgvector/pgvector` in `compose.history.yaml` stays equal, tag and digest, to the
postgres service in `.github/workflows/ci.yml` and the `SMOKE_PG_IMAGE` default in `scripts/ci-smoke.sh`
(CI's pin-drift check fails until all of them move); `cloudflare/cloudflared` in `compose.yaml` has no
partner.

Two more images take part in a release build and are pinned the same way, in the `env:` block of
`.github/workflows/release-image.yml`: `BUILDKIT_IMAGE` (the builder, `moby/buildkit`) and
`SBOM_SCANNER` (`docker/buildkit-syft-scanner`, which writes the SBOM). Dependabot does not read
them. Look at them when you bump the Docker actions: take the version that the tags
`moby/buildkit:buildx-stable-1` and `docker/buildkit-syft-scanner:stable-1` name once it is 14
days old, and put in the version and the digest that
`docker buildx imagetools inspect <image>:<version>` prints (the multi-platform index digest). Then
start a dry run of the release workflow (below): it builds with them.

## Image scan findings (for maintainers)

grype (pinned by sha256 in `scripts/ci-tools.sh`) scans the container images, and
`python -B scripts/ci-checks.py image-scan` decides on its JSON reports:

- CI's smoke job scans the two images it built, on every push, pull request and the Monday cron;
  on Mondays (and on a manual run on `main`) it also scans the published
  `ghcr.io/ivgenich/coach-mcp-for-garmin:latest` and `-history:latest`, anonymously.
- The release workflow's build job (the dry run too) scans both tested images on each platform,
  before the login: a failure there stops the release before anything is pushed.

A High or Critical finding with a fixed version fails the step. Findings with no fix yet, and
the ones below High, do not fail it: the step counts them by severity and lists the unfixed High
and Critical ones. Read the findings in the step's log and in the job summary (a table).

To clear a failure, in this order:

1. A Debian package or Python itself: a new `python` base image. Dependabot's docker pull request
   moves the tag or the digest; by hand, see the base images above (the Python version goes into
   `FULL_PYTHON` in the four workflows that set it). When Debian has the fix but no rebuilt python image does
   yet, install the fixed packages again on top of the base, each `name=<fixed version>`, in an
   `apt-get` step of the Dockerfile, and record the base digest in `DEBIAN_PINS_BASE`, as 1.4.2 did
   for glibc (the base images above). That ships the fix instead of an exception. Debian's
   security suite lists only the newest version of a package, so the next update of a pinned
   package makes the pinned version unavailable and the image build fails at that step (in CI and
   in the release workflow): move the pins to the new version, or drop them if the base image has it.
2. A Go module in `/usr/bin/caddy`: a Caddy release that carries the fix. Change the Dockerfile's
   `FROM caddy:`, `compose.caddy.yaml` and the four caddy lines of `scripts/ci-tools.sh` together
   (`ci-checks.py pin-drift` checks them), and Caddy's license (above).
3. A Python package of the image: its pin in `constraints.txt` and the requirement files
   (`scripts/lock.sh`), or an upstream garmin_mcp fix ("Upstream update" above).

When no fix can ship yet, add an entry to `IMAGE_SCAN_IGNORES` in `scripts/cichecks/vulns.py`:
`(id, review-by date, reason)`. The id is the finding's (a CVE id with `--by-cve`) or one of its
related ids (GHSA, GO-); the date is at most 90 days ahead (30 before 1.4.8), and is for a
finding whose fix is in no upstream release yet; the reason says where the package
is, why the risk is acceptable here, and what removes the entry. After the date the scan fails
until someone reviews the entry; an entry that matches no fixable High or Critical finding any
more fails too, so it gets removed.

In its last 7 days an entry warns: a yellow annotation and a line in the job summary of CI's smoke job and
of the release's scan, which still pass.

While an entry stands, review it once a month, whatever its date: the Monday scheduled run fails on
the first Monday after the date even when no code changed. Look for a release that carries the fix
(for Caddy, its releases page); if there is one, bump and remove the entry; if not, move the date
(at most 90 days from the day you check) and write "Checked <date>" with what you found in the
comment above `IMAGE_SCAN_IGNORES`.

To bump grype: take the four lines (Linux x86_64 and aarch64, macOS arm64 and x86_64) from the
release's `grype_<version>_checksums.txt` and change them in `scripts/ci-tools.sh` (Dependabot
does not read that file). grype downloads its vulnerability database on each run; a database
older than grype accepts fails the scan, so a failing download shows up as a failed step, not as
a pass.

## Release (for maintainers)

Set `VERSION` in `ext/version.py` to the new version (the release check fails if it
differs), and `version` in `pyproject.toml`'s `[project]` table to the same (then run `uv lock`, which
writes it into `uv.lock`; `scripts/tests/test_packaging.py` fails until it does), and in `server.json`
both `version` and the image tag in `packages` and the `vX.Y.Z` in the `.mcpb` URL (CI's
`scripts/ci-checks.py version` fails while they differ), and the `@vX.Y.Z` of the `uvx` lines in
[Local install](local-install.md) and the README, with the `vX.Y.Z` of the README's bundle link
(`scripts/ci-checks.py version` on the tag refuses another). Commit,
then run
`python3 -B scripts/build-mcpb.py --write-server-json`: it builds the Claude Desktop bundle from that
commit (the same bytes on every build) and writes its SHA-256 into `server.json`'s `fileSha256`; commit
that too (a later change to a bundled file, such as `ext/`, `pyproject.toml` or `uv.lock`, needs the
step again). Then run `scripts/release-check.py` before tagging (its header lists the checks; R14 builds
the bundle again and compares; R15 runs the eval gate on the baseline that `release_baseline` in
`evals/gate.toml` names, as the Evals workflow's last step does, and only reports while it names none). Commit and tag
with `TZ=UTC` and your GitHub noreply address: the check refuses local time zone offsets on
commits made after the previous release tag (before the first tag, after the baseline commit
named in the script; `--since COMMIT` overrides it), and on the tag itself. Add a
`## [X.Y.Z] - <UTC date>` section under `## [Unreleased]` in `CHANGELOG.md`, keep the
`## [Unreleased]` line, then create an annotated tag `vX.Y.Z` on that commit. The date is the UTC
day the release commit on `main` is made (release check R2 compares the two), not the day of the
release branch's bump commit: when the release commit is built on a later day, change the date on
the branch first, which takes another commit and CI run. Push the
tag and publish a GitHub Release from it with that version's `CHANGELOG.md` section as its
notes.

Before the tag, set the image version in `compose.yaml` and `compose.history.yaml` to the new
version as well (`...coach-mcp-for-garmin:X.Y.Z` and `...-history:X.Y.Z`): a release names its own
images. `scripts/ci-checks.py version` on the tag and the release workflow both refuse a tag whose
compose files name another version. The deploy templates move with them: `render.yaml`, `fly.toml`,
`deploy/coolify/compose.yaml` and `deploy/railway/TEMPLATES.md` (release check R12, and a unit test
that keeps them equal to `compose.yaml`). After the images are published, edit both Railway
templates in Railway's template composer to the new tag (the steps are in
`deploy/railway/TEMPLATES.md`).

### History and the merge rule

Work happens on a release-candidate branch (`rc-X.Y.Z`) and the branches merged into it; `main`
holds one commit per release. Each release lands on `main` as a single squash commit that you build
locally and push as a fast-forward, the way "Release 1.2.1" and "Release 1.2.2" were made:

1. In a checkout of `main`, with `TZ=UTC` and `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`,
   `GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL` set to your GitHub noreply identity, run
   `git fetch`, then build the commit from the release branch's tree on top of `origin/main`:

   ```sh
   c=$(git commit-tree 'origin/rc-X.Y.Z^{tree}' -p origin/main -m 'Release X.Y.Z: ...')
   git merge --ff-only "$c"
   ```

2. Check the identity: `git log -1 --format='%ae %ce %ad %cd' --date=format:%z` shows the noreply
   address twice and `+0000` twice.
3. `python3 scripts/release-check.py --version X.Y.Z` must pass (R3 needs the branch named `main`).
   Then create the annotated tag `vX.Y.Z` on that commit (with `TZ=UTC` and the same identity) and run
   the check again with `--expect-tag`.
4. `git push origin main` (a fast-forward: the "protect main" ruleset refuses anything else), then
   `git push origin vX.Y.Z`.

GitHub never makes the release commit: no web merge button, no `gh pr merge`. GitHub stamps a commit
it makes with the account's primary email and local time unless **Keep my email addresses private**
(below) is on, and a local noreply `user.email` does not change that. That put a personal address on
the "Release 1.2.0" commit (the web button) and on "Release 1.2.3" (`gh pr merge`, with the setting
off); `main` refuses a force-push, so `scripts/release-check.py` exempts exactly those two commits, by
their full ids, in `KNOWN_WEB_MERGES` (email and offset in R6, author and committer in R9's denylist
search, which still reads their message and diff). Never add another. Keep the setting on as a
backstop. The release workflow also refuses a tag whose commit or tagger is not a noreply identity in
UTC (`scripts/ci-checks.py identity`).

The release branch's commit ids do not survive the squash: once the branch is deleted nobody can
fetch them. So no tracked file may name a branch commit id (no `.git-blame-ignore-revs`, no "see
commit abc1234" in a doc or a comment); name the release, or describe the change instead.
`scripts/release-check.py` (R13) fails when a tracked file names a commit that git knows here and
that is not in the release commit's history.

The same goes for a format pass. 1.2.5 ran `ruff format` over every Python file; on `main` that is
part of the "Release 1.2.5" commit, together with the rest of 1.2.5, so there is no commit of its own
to name. Skip it in `git blame` by a name that lasts instead:

- On `main`: `git blame --ignore-rev v1.2.5 -- <file>` skips the whole 1.2.5 release commit (the
  format pass and every other 1.2.5 change); `git blame v1.2.4 -- <file>` shows the file before it.
- On a release branch, before the squash, a format pass is one commit whose message starts with
  `Format pass:` and holds only `ruff format`'s output. Skip every such commit by that message:
  `git blame --ignore-revs-file <(git log --format=%H --grep='^Format pass:') -- <file>` (bash or zsh).

A later pass, after a ruff update that changes the layout, is again such a commit.

Two GitHub account settings (Settings, Emails) back this up: **Keep my email addresses private**
(GitHub then uses the noreply address for what it commits on your behalf) and **Block command line
pushes that expose my email** (a push whose commits carry your private address is refused).

### The private denylist (release check R9)

`scripts/release-check.py --denylist FILE` looks for personal details that must not be in the
repository: one value a line, in a file outside the repository (the check refuses one inside). It
searches the HEAD tree (contents and file names), the metadata of every commit and tag, and the whole
history (`git log -p --all`), ignoring case, and never prints an entry: a hit names only the entry's
number and where it was found.

A line `history-ok:VALUE` marks a value that old public history already holds and that the owner
has accepted there (the prefix exactly so: the check refuses a line that starts like it in another
case or spelling, which would otherwise be a value that never matches). R9 still searches the HEAD tree, the file names and every commit's and tag's
metadata for it, but in the history only the commits after the previous release tag: every ref,
minus what the newest `v*` tag in HEAD's history reaches (`--since COMMIT` moves that start, as for
R6; with no release tag and no baseline commit, the whole history). The old commits pass, and a new
copy in any commit since the last release, on any branch, fails; each release's check covers the
commits made since the one before. Prefer values that cannot occur by chance: a short number can
match a hash or eval data, and R9 does not show what it matched.

Accepted on 2026-12-06: the device id and fitness totals in `v1.0.4:ext/test_launch.py` and
`v1.0.5:ext/test_launch_answers.py`, test data of those two releases that the 1.2.4 review scan
found. Release 1.1.0 replaced them with made-up values, but the commits stay: `main` refuses a
force-push, and rewriting it would cut the signed images off from their commits. The owner accepted
them as test data. To stop a new copy, put them in your denylist with the prefix. From a checkout
that has the tags, this appends the device id and the largest distance total without printing them:

```sh
DENYLIST=/path/to/your/denylist   # outside the repository
{ git show v1.0.4:ext/test_launch.py | sed -nE 's/.*"deviceId": ([0-9]{10}), "primaryDevice": True.*/history-ok:\1/p' | head -1; git show v1.0.4:ext/test_launch.py | awk '/^PROGRESS_ROWS = [{]/{getline a; getline b; print a; print b; exit}' | grep -oE '[0-9]+\.[0-9]+' | sort -n | tail -1 | sed -E 's/^([0-9]+)\..*/history-ok:\1/'; } >> "$DENYLIST"
```

### Releasing the images

Pushing the tag `vX.Y.Z` starts `.github/workflows/release-image.yml`. Nothing else publishes: not
a branch, not a pull request, not a pre-release tag such as `v1.2.3-rc.1` (its check job fails and
nothing is built). The workflow builds two images for amd64 and arm64,
`ghcr.io/ivgenich/coach-mcp-for-garmin` and `ghcr.io/ivgenich/coach-mcp-for-garmin-history`,
tests them, and pushes them tagged `X.Y.Z`, `X.Y` and, when no newer release exists, `latest`
([The image](deploy-docker.md#the-image)).

Which tags a release gets is worked out from the repository's git tags, twice: in the first job
and again after your approval, right before `X.Y` and `latest` are set. Only tags of the exact form
`vX.Y.Z` count (no pre-release, no leading zeros: `v01.02.03` is not a release). A tag counts
whether or not its images were ever published: while a higher `vX.Y.Z` tag exists, an older
release does not get `latest` (nor `X.Y` if the higher tag is in the same line), even if the higher
tag's own run failed or was never approved. So finish or fix forward the newest tag first; a tag
that will never be published keeps `latest` from every older release until a newer one is out.
Runs for tags never overlap: a second tag's run waits until the first has ended. GitHub keeps only
one run waiting, so a third tag pushed meanwhile cancels the waiting one; start that run again
from the Actions page.

**Once, before the first release** (GitHub settings; no workflow file can change them, which is
why they are the real controls):

1. **Settings, Environments, New environment `release`.** Add yourself as a required reviewer,
   leave "Prevent self-review" off (you push the tag and approve), and under "Deployment branches
   and tags" allow only the tag pattern `v*`. Store no secret in it. GitHub creates a missing
   environment by itself, empty, and would then ask nobody: the workflow's first job therefore reads
   the environment and stops a tag run unless it has a required reviewer (a dry run prints a
   warning instead, so start one after this step and look for it).
2. **Settings, Rules, Rulesets, New tag ruleset**, target tags matching `v*`, enforcement
   **Active**. Tick all three of **Restrict creations**, **Restrict updates** and **Restrict
   deletions**, and under **Bypass list** add the role **Repository admin** (bypass mode
   "Always"). A tag push runs the workflow file of the tagged commit, so who may create a `v*` tag
   decides who may publish: without "Restrict creations" anyone with write access can. The bypass
   list is what lets you through: with an empty list the rules bind everyone, the owner included,
   so you could neither create a release tag nor delete a bad one. Check the result with
   `gh api repos/<owner>/<repo>/rulesets` and then `gh api repos/<owner>/<repo>/rulesets/<id>`:
   `rules` must list `creation`, `update` and `deletion`, and `bypass_actors` must not be empty.
3. **Settings, Actions, General:** workflow permissions "Read repository contents and packages
   permissions" (read-only by default), and "Allow GitHub Actions to create and approve pull
   requests" off.

**Once, after the first release has pushed** (the run's `verify` jobs fail until this is done:
that is the reminder):

4. **Make both packages public.** A new package on GHCR is private. Open your profile's
   **Packages** tab, then each of `coach-mcp-for-garmin` and `coach-mcp-for-garmin-history`:
   **Package settings**, **Change visibility**, **Public**. This cannot be undone: a public
   package cannot be made private again.
5. **Check each package is linked to the repository.** The images carry the label
   `org.opencontainers.image.source`, which links them when they are first pushed: the package
   page then shows the repository, and the repository's front page shows the packages. If one is
   not linked, use **Connect repository** on the package page. In **Package settings**, under
   **Manage Actions access**, the repository must have the role **Write** (the link gives it), or
   the next release cannot push.
6. **Run the failed `verify` jobs again** ("Re-run failed jobs" on the workflow run). They pull
   both images with no login and check the signature and the attestation.

**Each release:**

1. Wait for the `CI passed on the tagged commit` job. The tag starts CI and the release workflow
   side by side; that job waits (at most 70 minutes) until a run of CI and a run of the `Local install` workflow on exactly
   the tagged commit have passed, and fails the release if every run of one of them ended without passing. When GitHub
   gives no macOS machine, `Local install` fails with "The job was not acquired by Runner": run its failed job again. The release workflow's
   own checks cover the version, the build and the smoke test, not the unit tests.

   CI's `fuzz` job tries new random inputs on each run, so it can fail on one run of a commit and pass
   on another. A fuzz failure in one CI run alone does not stop the release when the other run on the
   same commit (the push to `main`, or the tag's) passed; look at its input all the same. When the
   fuzz job failed in every CI run on the commit, this job fails and nothing is published. Either way,
   download the failing input (`gh run download <CI run id> -n fuzz-failures`; a file
   `<target>-crash-<sha1>` or `<target>-timeout-<sha1>`) and replay it from `ext/`:
   `PYTHONPATH=tests/fuzz python3 -B -c 'import sys, fuzz_targets; fuzz_targets.TARGETS[sys.argv[1]](open(sys.argv[2], "rb").read())' <target> <file>`.
   If it fails there, it is a bug: fix it as [CONTRIBUTING.md](../CONTRIBUTING.md#fuzz-targets) says
   and release the fix as a new patch version (the tag stays). If it passes (a time-out on a slow
   runner, say), run CI's failed jobs again (`gh run rerun <CI run id> --failed`); once CI passed, run
   the release workflow's failed jobs again (`gh run rerun <release run id> --failed`).
2. Then approve the waiting `owner approval` job (the `release` environment): GitHub asks only after
   CI passed. Until then no job that can write a package has started.
3. When the run is green, copy the two `pinned:` lines from the run's summary (version and
   digest of each image) into the GitHub Release notes the same day, and attach the run's release
   files when you create the release: the signed provenance bundles of the two images, and the Claude
   Desktop bundle `coach-mcp-for-garmin.mcpb` with its `.sha256` and its own provenance bundle (the
   `mcpb` job; [Local install](local-install.md)):
   `gh run download <run id> -p 'release-files*' -D release-files`, then
   `gh release create vX.Y.Z --verify-tag --title X.Y.Z --notes-file <notes> release-files/*/*`.
   The repository's releases are immutable (Settings, General, Releases), so files cannot be added
   once a release is published; the run's `verify` jobs have already checked the images' files against
   the images, and the `mcpb` job the bundle's against the bundle. A release with no files is one OpenSSF Scorecard skips (Signed-Releases). The next release's commit adds
   the same two values to `config/image-digests.txt` on `main`, one a line as
   `<name>:X.Y.Z@sha256:<digest>` (a digest exists only once the image does, and `main` keeps one
   commit per release, so there is no commit of its own after the tag). `scripts/setup.sh` then
   pulls that release's image by this digest, not by its tag alone; until the lines are there it
   pulls by the tag.
4. Try it as a user on a machine with no registry login:
   `docker pull ghcr.io/ivgenich/coach-mcp-for-garmin:X.Y.Z`, then the commands in
   [Verify the image](deploy-docker.md#verify-the-image).
5. Approve the `MCP Registry` run that the published release started
   ([The MCP Registry entry](#the-mcp-registry-entry)).

If a job fails after the push, run the failed jobs again; the tag stays where it is. The `merge`
job first publishes the index under `X.Y.Z` alone, attests and signs its digest, verifies both, and
only then puts `X.Y` and `latest` on that same digest, so a moving tag never points at an unsigned
image. Run again, it finds `X.Y.Z` holding the run's own platform images, keeps it and goes on
from the attestation. It refuses to replace an `X.Y.Z` that holds other images, and it stops, after
a few tries, when the registry gives no clear answer about `X.Y.Z` (run it again later), so a
published version never changes: fix forward with a new patch version. Each platform's build also
stops before its image can be tagged if the pushed image does not have the layers of the image
the smoke test ran. The build and the tests are the composite action
`.github/actions/build-test-image`, which runs inside each build job with that job's own token: read-only
in the dry run's `build-test`, `packages: write` in `build-push`, after your approval. The login and the
push are steps of `build-push` itself, after the action. A dry run that builds and tests both
images on both platforms and pushes nothing: **Actions**, **Release image**, **Run workflow** (it
asks for no approval and its token cannot write a package). The dry run never pushes, so it cannot
show that the release's push is allowed: only a release run does. GitHub offers that button only once
the workflow file is on the default branch.

**A change to how the images are published.** A change to `release-image.yml` or
`.github/actions/build-test-image` that touches a `permissions:` block, a `secrets:` block, the registry login or a push step is tested
only by a release run: CI and the dry run never push, and the tests in
`scripts/tests/test_release_image.py` check what the file says, not what GitHub does with it. 1.2.5 lost
its images to such a change (`build-image.yml`'s read-only token, see the 1.2.6 entry in CHANGELOG.md).
For such a change:

1. Name in its pull request or commit the GitHub documentation that says the new setup works, quoted, for
   a reusable workflow's token in particular. A reason that is not in GitHub's docs is a guess.
2. Release it alone: a patch release with that change and nothing else, before a release with server
   changes, so a refused push costs one patch number and no feature release waits on it.

1.4.2 is the one exception, by the owner's choice: its `merge` job sets up buildx with the docker driver
(no new permission, secret, login or push step) and ships with the server changes. If that job fails at
the release, the next patch fixes it.

A tag such as `v1.2.7-rc1` cannot rehearse it: the workflow starts on it, but its check job wants
`vX.Y.Z` equal to `ext/version.py` and stops before anything is built or pushed.

### The MCP Registry entry

`server.json` describes the server for the [MCP Registry](https://registry.modelcontextprotocol.io):
its name `io.github.ivgenich/coach-mcp-for-garmin`, the published image, and the release's
`coach-mcp-for-garmin.mcpb` by its URL and SHA-256 (attach the file to the GitHub Release before you
publish the entry: clients check the hash when they download it). It lists no `remotes`:
there is no shared hosted server, each person deploys their own (the README's Quickstart). The registry lists the image only if the image carries the label
`io.modelcontextprotocol.server.name` with that same name; the release workflow sets it on both images.
So publish an entry only after the release's images are out (images of 1.2.3 and older have no label).

From 1.4.5, `.github/workflows/registry.yml` publishes it. Publishing the GitHub Release starts it, and it waits
for your approval in the `release` environment, as the images do. Then it:

1. checks that the tag is `server.json`'s version, and that the release's `coach-mcp-for-garmin.mcpb` has the
   SHA-256 written in `server.json` (`scripts/registry-entry.py check`);
2. asks the registry whether the version is listed. If it is, nothing more happens, so a second run is safe. If it
   is listed with another bundle, the run fails;
3. installs [mcp-publisher](https://github.com/modelcontextprotocol/registry), pinned by version and SHA-256, signs
   in with the job's own OIDC token (no secret is stored; the token proves the `io.github.ivgenich/` namespace),
   publishes, and waits until the registry lists the version.

Create the release with your own login, as above: a release made with a workflow's `GITHUB_TOKEN` starts no
workflow. For a run that was missed or failed: **Actions**, **MCP Registry**, **Run workflow**, and choose the
release's **tag**, not a branch (on a branch the job is skipped). To move to a newer mcp-publisher, set
`PUBLISHER_VERSION` and `PUBLISHER_SHA256` in the workflow, the hash from the `checksums.txt` of its release.

A tag before 1.4.5 does not hold the workflow. Publish such a version by hand, from a checkout of its tag:
`mcp-publisher login github`, then `mcp-publisher publish`.

A published version cannot be changed: fix forward with the next release.

### OpenSSF Scorecard

`.github/workflows/scorecard.yml` runs [OpenSSF Scorecard](https://scorecard.dev) on `main`: every
Sunday, on each push to `main` and when a branch protection rule changes. Its findings are in
**Security**, **Code scanning** (tool "Scorecard"), and the score is the README badge (it publishes
the results to api.scorecard.dev, signed with the job's OIDC token: the one right besides uploading
to code scanning that the job has). The first run comes with the first push to `main` after the
workflow is merged; until then the badge shows no score. Some checks stay low by design, so dismiss
their alerts with that reason rather than chase them:

- **Branch-Protection**: the ruleset on `main` ("protect main") blocks only deletion and
  non-fast-forward pushes; with one maintainer it requires no reviews, and a release reaches `main` as
  one commit (History and the merge rule, above).
- **Code-Review**: one maintainer, so no second person approves a change before it merges.
- **Signed-Releases**: from 1.2.6 each GitHub Release carries the images' signed provenance bundles
  (`*.sigstore.json`, attached as "Each release" above says), and releases are immutable. Scorecard skips a
  release with no files, so the check counts only releases from 1.2.6 on (1.2.5 has no images and no
  GitHub Release).
- **Pinned-Dependencies**: every `pip install` in the Dockerfile says `--require-hashes`, the upstream
  URL and the offline re-check too (`scripts/ci-checks.py` refuses one that does not); Scorecard
  flags any that does not, whatever pins it has otherwise. Its "error parsing shell code" lines for
  `scripts/*.sh` are notes about its own shell parser (bash arrays and `select`), not findings.
- **Token-Permissions**: every workflow declares a read-only top-level token, and only the jobs that
  publish ask for more. Until 1.2.7 the build was a reusable workflow, `build-image.yml`, with no
  `permissions:` block, which this check scores 0. It could not get one: GitHub says "The `GITHUB_TOKEN`
  permissions passed from the caller workflow can be only downgraded (not elevated) by the called
  workflow" ([Reusing workflow configurations](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations)),
  so a read-only block cut the release's token too: 1.2.5 tried it and GHCR refused the push. 1.2.7 has no
  reusable workflow. The shared build steps are a composite action, which runs inside the job that uses
  it, and "When you add the `permissions` key within a specific job, all actions and run commands within
  that job that use the `GITHUB_TOKEN` gain the access rights you specify"
  ([Workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax)).
  The `merge` job has pushed to GHCR with a job-level `packages: write` since 1.2.2. Don't bring back a
  reusable workflow for a job that writes.

**Fuzzing** is covered, and for real: CI's `fuzz` job runs the targets of
`ext/tests/fuzz/fuzz_targets.py` under [atheris](https://github.com/google/atheris) for 60 seconds each
(the Origin header check on `/mcp` and the setup page, the cleaning of Garmin text and JSON answers, the
log redaction), and every unit-test run runs them on their seeds and on random inputs
([CONTRIBUTING.md](../CONTRIBUTING.md#fuzz-targets)). Scorecard finds the `import atheris` in
`ext/tests/fuzz/fuzz_atheris.py`. atheris is pinned by hash in `config/requirements-fuzz.txt`
(`scripts/lock.sh fuzz`), never in the image or a test leg.
