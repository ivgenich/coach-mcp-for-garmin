# Garmin modes and login

The server reaches Garmin in one of two ways. You choose with `GARMIN_AUTH`, which is required
and has no default.

## Choose a mode

| | `full` | `key` |
|---|---|---|
| How the server reaches Garmin | An unofficial, reverse-engineered interface to Garmin Connect (upstream garmin_mcp and the garminconnect library) | Garmin's official [Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api) |
| How you log in | Once, on your server's setup page (or in a terminal): your Garmin email, password and MFA code. The password is never stored or logged | You create a key on the Garmin Connect website, then enter it on your server's setup page (or the deploy puts it in your server's settings) |
| Tools | Every tool ([list](tools.md)) | Less: activities, sleep, HRV, daily stats, Body Battery, heart-rate zones and VO2max. No training readiness, training status or load, planned workouts, courses, race predictions or records; the daily status works without readiness and planned workouts ([list](tools.md)) |
| What the server keeps | Login tokens that can do anything you can do in Garmin Connect, including changing and deleting data. They last about 6 months | The key, in your server's settings or encrypted on `/data` when you entered it on the setup page, and a 24-hour access token made from it, on `/data`. The key lasts the period you choose: 30, 90 or 180 days, or one year |
| Upkeep | Log in again about every 6 months | Make a new key before the old one expires; Garmin emails you about a week before |
| Risks | It may stop working without notice, it may breach Garmin's terms of use, and repeated logins can get your account rate-limited or restricted | You accept Garmin's terms for the Personal API when you create the key: read them there first. Garmin meant it for "individual Garmin users who want programmatic access to their own data" |
| To revoke | Delete the server's volume; if you think the tokens leaked, also change your Garmin password | Delete the key in Garmin Connect: Garmin says the key and its access tokens then stop working |

Sources: Garmin's [Personal API FAQ](https://developer.garmin.com/gc-developer-program/personal/personal-faq/)
and [program overview](https://developer.garmin.com/gc-developer-program/overview/), checked
November 2026.

In `key` mode these tools are off, because Garmin's Personal API has no data for them: planned
workouts (`get_scheduled_workouts`, `get_workout_by_id`); courses (`get_courses`,
`get_course_details`, `get_course_profile`); laps and time in zones (`get_activity_splits`,
`get_activity_hr_in_timezones`, `get_activity_power_in_timezones`); weekly stress
(`get_weekly_stress`); and training readiness, status and load, endurance score, lactate
threshold, cycling FTP, race predictions, personal records and progress summaries
(`get_training_readiness`, `get_training_status`, `get_training_load_trend`,
`get_endurance_score`, `get_lactate_threshold`, `get_cycling_ftp`, `get_race_predictions`,
`get_personal_record`, `get_progress_summary_between_dates`). Sleep comes without the SpO2
summary, restless moments, sleep resting heart rate and overnight HRV. The daily and weekly
status still work, with fewer values, and each says so in a note:
[Daily status in key mode](daily-status.md#in-key-mode),
[Weekly status in key mode](weekly-status.md#in-key-mode).

## The setup page

Every hosted server has a setup page at `https://<your-host>/setup` (turn it off with
`SETUP_PAGE=off`). It asks for the owner secret first: the `OWNER_SECRET` your deploy made. After
that it shows the host you are setting up, the Garmin login form (`full` mode) or the key form
(`key` mode), and a page with the connector URL for Claude. You need no terminal.

- Open the page from your platform's dashboard or a bookmark, never from a link someone sent you,
  and check that the address bar shows your server's name before you type a secret. A copy of the
  page on a look-alike name could collect the owner secret and your Garmin password.
- A setup session lasts 30 minutes and is not extended. At most 3 are open at once.
- To replace a Garmin login or key that already works, the page asks for the owner secret again.
- The page cannot change `GARMIN_AUTH`, and it never shows a password, a key or a token back.

### Is Garmin still working?

The page also shows **Garmin calls**: when the server last reached Garmin, and when a call last
failed, with one of four reasons: the login is missing or expired, Garmin's rate limit, Garmin did
not answer, or the server's own pause after a rate limit. When the last call failed, a warning
("The last Garmin call failed.") says what to do; after a rate limit or a pause only for 15 minutes,
since the server calls Garmin again after that, and the failure itself stays listed. So you can see a
login that expired before a tool fails in a chat. The same lines come from a terminal:

```
python /opt/garmin-ext/launch.py --garmin-status     # in the server's shell (railway ssh, fly ssh console)
docker compose exec --user app app python /opt/garmin-ext/launch.py --garmin-status    # Docker
```

It exits 1 while that warning shows (0 otherwise, also before the first call), and
`./scripts/setup.sh --check` shows it. The server keeps only these times and the reason's name,
never a Garmin value, an id, an email or a token: in memory, in `garmin-status.json` beside the
sign-in database (`/data` in the image; `~/.local/state/coach-mcp-for-garmin/` on a computer
without `/data`, such as a local stdio run), and with history search on in its Postgres row, so the
worker's calls count too.

How the page protects the owner secret, your password and your Garmin account is written in
[SECURITY.md](../SECURITY.md#how-the-setup-page-behaves).

## Full mode: the one-time login

### On the setup page

1. Open `https://<your-host>/setup` and type the owner secret.
2. Type your Garmin email and password and press **Log in to Garmin**.
3. If Garmin asks for a code, type the code from your Garmin email or authenticator app. You have
   3 tries and 10 minutes.
4. The page says **Garmin connected**. The server restarts by itself to load the new login, and the
   page goes back to the dashboard. The tokens last about **6 months** and survive redeploys.

Your email and password go over HTTPS to your server (through your platform's edge, which ends
HTTPS for all of its traffic), are used for one login and are not stored or logged. The server
keeps only the tokens Garmin returns.

Your password manager may offer the owner secret in the Garmin password field, because both forms
are on the same site. The page refuses it and sends nothing to Garmin, but check before you press
the button.

To protect your Garmin account, the page allows 3 logins in 15 minutes and 6 in 24 hours for the
whole server. If Garmin answers with its rate limit, the page closes its Garmin login for an hour,
and for a day after a second time. Do not try again from a terminal meanwhile: more tries make
Garmin's limit longer.

### On Railway

The login in a terminal, for a server with `SETUP_PAGE=off` or when you prefer it.

You need the Railway CLI and an SSH key registered with Railway
([Before you start](deploy-railway.md#before-you-start)). The first `railway ssh` asks to register
a local key; `railway ssh keys add` does the same, and `railway ssh keys github` uses the keys of
your GitHub account.

Your Garmin email and password exist only inside this SSH session; they are never stored.

On a first deploy in `full` mode, `./scripts/deploy.sh` offers to run this login for you once the
server is up (answer Enter or `y`). To run it yourself, in your clone:

```bash
railway ssh
garmin-mcp-auth --token-path /data/tokens   # Garmin email, password, MFA code
exit
```

The first run prints "Existing tokens are invalid … Proceeding with re-authentication".
That is expected, because the token folder starts out empty. The tokens last about
**6 months** and survive redeploys.

Wait about 30 seconds while the server notices the tokens and restarts itself, then check:

```bash
./scripts/test-connector.sh https://<your-app>.up.railway.app   # expect RESULT: PASS
```

Use the service URL your deploy printed. The script checks the probes, the first steps of
Claude's sign-in (a `401` that points to the server's metadata, and that metadata) and the
`410` for the old token-in-URL form. It checks the optional static token only when
`MCP_BEARER_TOKEN` is set in your shell; otherwise it prints `SKIP`. To run a whole
sign-in against the server (any python3 3.10 or newer; it asks for the owner secret, and
revokes its own sign-in at the end):

```bash
python3 scripts/test-signin.py --live --base https://<your-app>.up.railway.app
```

If `/readyz` still fails, run `railway logs` and look for `Garmin tokens found` followed by
`Garmin Connect client initialized successfully`. Do **not** re-run `garmin-mcp-auth`
unless it printed an error, because repeated logins can get your Garmin account rate-limited.
To see where the tokens are and whether they load, without a new login, run
`garmin-mcp-auth --diagnose --token-path /data/tokens` in the same SSH session.

### With Docker

In the project folder, with the server running:

```
docker compose exec app garmin-mcp-auth --token-path /data/tokens
```

Type your Garmin email, password and MFA code at its prompts. The tokens go to the `coach-data`
volume; the password is not stored. The server picks them up by itself. Wait about 30 seconds, then
check that `https://<your-host>/readyz` answers ready.

## Key mode: create a key

1. Sign in to the Garmin Connect website and open the
   [Personal API Key page](https://connect.garmin.com/app/settings/personalApiToken).
2. Read and accept Garmin's terms and conditions for the Personal API.
3. Choose an expiration period: 30, 90 or 180 days, or one year.
4. Click **Create Key**. Garmin shows the key only once: copy it into your password manager. It is
   a secret like a password: never paste it into a chat, an issue or a command line.
5. Enter it on the setup page: open `https://<your-host>/setup`, type the owner secret, paste the
   key and choose the expiration period you picked. The server checks the key with Garmin once,
   stores it encrypted on `/data` and restarts. Or keep it for the deploy, which asks for it:
   [Railway](deploy-railway.md#deploy-with-deploysh) or [Docker](deploy-docker.md#3-run-setupsh);
   a key set that way (`GARMIN_PERSONAL_API_KEY`) wins, and the page's form is then read-only. To
   change it later: [Renew the Garmin key](maintenance.md#renew-the-garmin-key-key-mode).

A key entered on the page is encrypted with a key made from `OWNER_SECRET`. If you change
`OWNER_SECRET`, the stored key can no longer be opened: the server deletes it at the next start,
and the page asks for the key again.

Garmin emails you about a week before the key expires. Then create a new key and replace the old
one: [Renew the Garmin key](maintenance.md#renew-the-garmin-key-key-mode).

## Switch modes

Change `GARMIN_AUTH` and deploy again.

Docker: run `./scripts/setup.sh` again, answer no to "Keep the settings in .env as they are?" and
choose the other mode (in `key` mode it asks for the key; create one first). It writes the lines that
fit the mode (in `full` mode it removes the key, in `key` mode the plan lines) and restarts the
services, the history worker too. Changing `GARMIN_AUTH` in `.env` by hand is not enough: with history
search the server then stops (the plan switches need `full` mode, and `full` mode needs
`HISTORY_TOKEN_KEY`, which only setup.sh makes), and the worker keeps the old mode.

Railway, with history search: change the same variables on the worker service too (unless it uses
shared variables) and run `./scripts/deploy.sh --worker`.

- From `full` to `key`: create a key first. Railway: `GARMIN_AUTH=key ./scripts/deploy.sh` asks
  for it. The Garmin login tokens stay on `/data` until you delete them: `railway ssh -- rm -rf /data/tokens`
  on Railway, `docker compose exec app rm -rf /data/tokens` with Docker.
- From `key` to `full`: remove the key setting first, since the server does not start in `full`
  mode while `GARMIN_PERSONAL_API_KEY` is set. Railway: `railway variable delete GARMIN_PERSONAL_API_KEY`,
  then `GARMIN_AUTH=full ./scripts/deploy.sh`. Then do the
  [one-time login](#full-mode-the-one-time-login), and delete the key in Garmin Connect.
  If old login tokens from an earlier `full` mode are still on `/data`, the server does not notice
  the new login by itself. Delete them before you switch (the commands above), or log in with
  `--force-reauth` and then restart the server: on Railway, `railway ssh`, then
  `kill "$(cat /tmp/garmin-mcp.pid)"`, then `exit`; with Docker, `docker compose restart app`.

After a switch the server lists other tools: in claude.ai, open the connector and choose
**Refresh tools list** ([Tools](tools.md)).
