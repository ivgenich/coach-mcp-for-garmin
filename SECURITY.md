# Security policy

This policy covers Coach MCP for Garmin, the code in this repository.

## Reporting a vulnerability

Please report a security problem privately, not in a public issue.

1. On GitHub, open this repository's **Security** tab, go to **Advisories** and click
   **Report a vulnerability**. GitHub's private vulnerability reporting shows the report only to
   the maintainers.
2. Say what you found, how to reproduce it, and what an attacker could do with it.
3. Never include real tokens, owner secrets, Garmin passwords, API keys or health data. Use
   made-up values.

If you see no **Report a vulnerability** button, open an issue (the **Question** form) that says
only that you have a security report to send, with no details, and the maintainer will reply with a private way to
send it.

This is a personal project, maintained on a best-effort basis. Expect a first answer within 14
days. A fix goes into the newest release, and the CHANGELOG describes it once the fix is out.

## Supported versions

| Version | Security fixes |
|---|---|
| The newest 1.x release | Yes |
| Older 1.x releases | No: update to the newest 1.x release |

## Scope

In scope, this repository's code and configuration:

- The owner's sign-in (OAuth 2.1): the owner-secret page, client registration, codes, access and
  refresh tokens, revocation, and the optional static bearer token.
- The setup page (`/setup`): its sign-in, sessions, CSRF checks and step-up, the Garmin login it
  runs, and the Personal API key it keeps sealed on `/data/setup`.
  [How the setup page behaves](#how-the-setup-page-behaves).
- The tool policy. With the write switches off (the default), any way to make the server expose
  or run a tool that changes Garmin data. With `PLAN_WRITES=on`: any Garmin write outside the ops
  a token was issued for; any change to a workout that is not the server's own (one without its
  marker and database row, such as a coach's or another install's); two writes of the same op for
  one token; and any write without the switch on, outside `full` mode, or for a caller without
  the `plan:write` scope (a grant from the read-only consent page, or the static bearer token).
  [How plan writes behave](#how-plan-writes-behave).
- The morning check-in (`CHECKIN=on`): any way to store a check-in value outside the six fixed
  fields, to read or change another account's check-ins, to keep one past its 90 days, or to find a
  check-in value in a log line, an error text or a trace.
  [How the check-in behaves](#how-the-check-in-behaves).
- The stored activity analyses (`ANALYSIS_STORE=on`): any way to store Garmin text (a name, note or
  description) in `history.activity_analysis` or `history.workout_copies`, to read another account's analyses, to keep one past
  the history's retention, or to make the backfill call Garmin outside the call guard.
  [How the analysis store behaves](#how-the-analysis-store-behaves).
- Tool arguments: any way to make a tool read a Garmin address other than its own (for example a
  path segment such as `../` in an id).
- Leaks of secrets, tokens, Garmin credentials or keys, or health data through tool answers,
  errors, logs, files or telemetry. With tracing on, the server's traces carry metadata only
  (tool names, timings, error groups), never health values or text; the eval runs, which only
  the maintainer runs, can add token counts and cost in Langfuse ([Tracing](docs/tracing.md)).
- The edge configuration (`Caddyfile`), the container image built from this repository
  (`Dockerfile`, `entrypoint.sh`), and the deploy files and scripts (`compose.yaml`,
  `compose.caddy.yaml` and its `config/edge.Caddyfile`, `scripts/deploy.sh`, `scripts/setup.sh`).
- The published images (`ghcr.io/ivgenich/coach-mcp-for-garmin` and `-history`) and the workflow
  that publishes them (`.github/workflows/release-image.yml` and its build action, `.github/actions/build-test-image`): any way to publish
  an image this repository's release did not build, to replace a published version, or to pass the
  checks in [Verify the image](docs/deploy-docker.md#verify-the-image) with other bytes.
- The local install (`pyproject.toml`, `uv.lock`, `packaging/`, `scripts/build-mcpb.py` and the
  release's `.mcpb`): any way the server it starts opens a network port, exposes a write tool or skips
  the tool policy, or any way to pass the bundle's SHA-256 or provenance check with other bytes.
  [The local install](#the-local-install).
- `key` mode: any way the Garmin Personal API key or its cached access token leaves the server,
  or reaches a host other than Garmin's.
- The filter for text from Garmin, where it does less than
  [How it works](docs/how-it-works.md#text-from-garmin-is-untrusted) says.

Out of scope:

- Garmin's services and APIs, and the unofficial interface itself. Report problems in Garmin's
  services to Garmin.
- Upstream projects: garmin_mcp, garminconnect, Garmin's Personal API client, the MCP Python
  SDK, Caddy, cloudflared and Python. Report their bugs to them, but do tell us if this
  repository uses them in an unsafe way.
- Claude and other AI clients. Report problems in Claude to Anthropic:
  [Anthropic's responsible disclosure policy](https://www.anthropic.com/responsible-disclosure-policy).
- Hosts and networks: Railway, Docker, Cloudflare.
- Prompt injection through text from Garmin that only changes what the model writes, while the
  filter and the tool policy hold (with plan writes on: no write outside a token's ops). [How it works](docs/how-it-works.md) explains the limits.
- Attacks that start with the owner secret, the static token, the Garmin key, the tunnel token,
  or access to the host account or to the server's `/data` volume already in hand. The owner
  secret approves sign-ins and, on the setup page, replaces the Garmin login or key. A report that
  it reads back a Garmin password, a key or a token through the setup page is in scope: the page
  never shows one.
- Denial of service by traffic volume, and reports from automated scanners with no demonstrated
  impact.

## How the sign-in behaves

Details a report may depend on:

- **Refresh tokens rotate on every use.** A refresh token that comes back after it was used
  revokes its whole sign-in, with one exception: the same client sending the same refresh token
  again within 30 seconds (a retry after a lost answer) gets the same new pair back, as long as
  the new refresh token is still unused (the new access token may already have been used: the
  server does not track access-token use) and the sign-in is not revoked. The server keeps that
  window in memory only, so after a restart or a redeploy any second use of a refresh token
  revokes the sign-in, and the client signs in again.
- **Registered clients.** The server keeps at most 200 registered clients, each with the address
  it registered from for its first hour (the order below reads it for 10 minutes; then it is
  cleared): an IPv4 address, or an IPv6 address's /48, since a home or an office usually
  holds a whole /56 or /48 (the `/register` rate limit stays per IPv6 /64). A new registration
  past that removes one client: first a stale registration (more than 10 minutes old and holding
  no sign-in: no live refresh token, no unused code), least recently used first; then a new
  client's sign-in in progress (registered in the last 10 minutes) of the address that holds the
  most of them, oldest first; then a client that signed in before and has its consent page open
  (the owner's own, reconnecting), oldest first (the log reports either as `dcr: evicted client …,
  a sign-in in progress`); last, a client whose sign-in has not been used for 7 days. A
  stranger's registrations therefore push out their own sign-ins in progress; pushing out the
  owner's takes about 200 IPv4 addresses or IPv6 /48s at once, each registering after the owner's
  client did, and a working sign-in is never removed while a stale registration or a sign-in in
  progress is left. A stranger who registers from the IPv4 address or IPv6 /48 the owner's client
  registered from (behind the same NAT, or another customer of a provider that hands out /64s or
  /56s from one /48) counts as the same caller, and the owner's client is then the oldest of the
  caller holding the most: about ten addresses or /64s (20 registrations an hour each), one of
  them inside it, are enough. A new registration gets `400` ("too many registered clients; try
  again later", and `dcr: registration refused` in the log) only when every client holds a sign-in
  used in the last 7 days, which only 200 sign-ins approved with the owner secret make. Clients
  registered before 1.2.4 count as one address each.
- **Origin.** On `/mcp`, a request with an `Origin` header gets `403` unless the origin is the
  server's own (`PUBLIC_URL`), `https://claude.ai`, `https://claude.com`, or one listed in
  `ALLOWED_ORIGINS` (comma-separated). Requests without `Origin` (Claude's servers, Claude Code
  and other programs) are not affected. `ORIGIN_CHECK=off` turns the check off.
- **Authorization responses** carry `iss` (RFC 9207), and the server's metadata says so.
- **The consent link works only in the browser that started the sign-in.** The `/authorize`
  answer sets a cookie for that sign-in (`__Host-coach_consent_…`: `Secure`, `HttpOnly`,
  `SameSite=Lax`, 10 minutes; `coach_consent_…` without `Secure` on a loopback http
  `PUBLIC_URL`) whose value is an HMAC of the request id under a random key in the sign-in
  database. `/consent` answers `403` ("Open the sign-in in the same browser") to a GET or POST
  without it, before the owner secret is read, and counts no strike. So someone who adds this
  server to their own Claude account and sends the owner the consent link gets nothing from it.
  The approve, deny and third-strike answers remove the cookie. `SameSite=Lax`, not `Strict`: the
  browser reaches `/consent` by a redirect from a request Claude's site started.
- **An `/authorize` link opens once.** One client's request with one PKCE code challenge gets one
  consent request: while it waits (at most 10 minutes, unless denied or pushed out by the same
  client's newer sign-ins), and while its code is kept, the same `/authorize` link answers an
  `invalid_request` error to the client's callback, with no cookie and no form (the log says
  `authorize: refused, client … opened this sign-in link before`). Claude opens the link in the
  browser of whoever started the sign-in, so a copy of it forwarded to the owner in that time gets
  only the error.
- **What the server cannot stop: a forwarded `/authorize` link whose sign-in is not waiting.**
  Someone who adds this server to their own Claude account can copy the `/authorize` link without
  opening it, or wait until its sign-in has ended, and send it to the owner. The owner's browser then gets its own cookie and the normal form,
  and after the owner secret goes back to Claude's callback with that person's `state`. The server
  cannot tell this request from the owner's own sign-in: both arrive from a browser with no cookie
  and the same headers. Here the control is the owner: the form says to approve only a sign-in
  started just now, to press Deny for a link someone sent, and that the account that started the
  sign-in gets access. A full fix needs the client: Claude's callback would have to refuse a
  `state` that the browser's own Claude session did not start. That is outside this repository.
- **The static token.** `MCP_BEARER_TOKEN` must be 32 to 512 characters with at least 10
  different from 64 characters, 7 under that (the owner secret needs 12; 10 is what every `openssl
  rand -hex 32` token passes, 7 what every `openssl rand -hex 16` token passes: 32 hex digits have
  fewer than 10 different about once in 10^4, fewer than 7 about twice in 10^10), and
  it must not be built from repeats, runs or common words: counting a run (`abc`, `987`, `aaa`), a
  stretch seen earlier in the token and a common password word as one piece each, it needs at least
  16 pieces (a generated token has about one per character; `0123456789` four times has 2). This is
  a floor against hand-picked tokens, not a strength meter: generate the token.
  The owner secret gets the same 16-piece floor. From 1.4.2 the server refuses an `OWNER_SECRET`
  below it and does not start: the log and `launch.py --check-config` show one fixed line,
  `launch: config error: OWNER_SECRET is easy to guess: ...`, which never holds the secret (1.4.1
  only warned). The deploy scripts, `scripts/setup.sh` and the templates generate a secret that
  passes: about one piece per character. The local install runs over stdio, with no sign-in, so it
  reads no owner secret.
  Wrong tokens on `/mcp` get `401` with no rate limit, as access tokens are 256-bit; each caller
  address that sends one is logged once an hour (`mcp: refused a bearer token from ...`), never
  the token: at most 50 addresses an hour one by one, then one line an hour with the count of the
  rest (`mcp: refused bearer tokens from N more addresses ...`), so new addresses show again the
  next hour and a flood cannot fill the log.
- **HSTS.** With an https `PUBLIC_URL` the sign-in page (`/consent`, its pages, redirects and
  its rate-limit answer, `429`) sends `Strict-Transport-Security: max-age=31536000`, and the Docker HTTPS edge
  (`config/edge.Caddyfile`) sends it on every answer; no `includeSubDomains`, no `preload`. A
  loopback http `PUBLIC_URL` gets none. On Railway or behind a Cloudflare Tunnel, HTTPS ends at
  the host's edge, outside this repository; HSTS on the other paths there is that edge's setting.
- **Secrets in output.** `scripts/deploy.sh` never prints the owner secret (it says where to read
  it). `scripts/setup.sh` prints a new one only to a terminal; with output to a file or a pipe
  (CI, a provisioning log) it says to read it from `.env` instead.
- **The upload.** `scripts/deploy.sh` uploads to Railway a `git archive` of the checked-out
  commit, unpacked in a temporary folder, never the working folder: untracked local files
  (Claude Code's agent worktrees, notes) are not sent. It stops when a tracked file has
  uncommitted changes, which would not be deployed.
- **The build.** Every package is installed by hash, the upstream garmin_mcp archive too (by
  commit and by the SHA-256 of GitHub's archive of it, `GARMIN_MCP_SHA256` in the Dockerfile);
  CI refuses a Dockerfile without it. Every `pip install` in the Dockerfile says
  `--require-hashes`, so pip refuses a requirement that has no hash. The build also stops unless
  `GARMIN_MCP_SHA256` is exactly 64 hex characters, since an empty build argument (or an empty
  Railway variable, which Railway passes to the build) would leave the upstream URL without its
  hash; CI refuses a Dockerfile without that check and builds with the empty value to see it stop. `scripts/deploy.sh` stops while a
  Railway variable named `GARMIN_MCP_REF` or `GARMIN_MCP_SHA256` is set.
- **The container.** The Python server runs as the unprivileged user `app` and Caddy as the user
  `caddy`; only the start script runs as root, to give `app` the files on `/data`
  ([How it works](docs/how-it-works.md#what-runs-where)). On the Docker path every service drops
  all capabilities and adds back only the ones its start needs (`cap_drop: [ALL]` in `compose.yaml`
  and `compose.history.yaml`, which list them and why); the Cloudflare tunnel keeps none and has a
  read-only file system. The Docker HTTPS edge
  (`compose.caddy.yaml`) runs the official Caddy image as root with every capability dropped
  but `NET_BIND_SERVICE`, a read-only file system and no-new-privileges. It reads its config
  from a 0444 copy that the one-shot `edge-config` container (same image, no network, every
  capability dropped but `DAC_OVERRIDE`, read-only, no-new-privileges) makes on each start, so a
  restrictive host umask never leaves it a file it cannot read. Its answers on port 80 (the
  redirect to https) carry no `Server` banner either.

## How the setup page behaves

The setup page (`https://<your-host>/setup`) is where the owner logs in to Garmin or enters a
Personal API key in a browser. It is served only with the built-in sign-in (never on stdio), and
`SETUP_PAGE=off` turns every `/setup` route off (404). Details a report may depend on:

- **The gate is the owner secret.** There is no first-visit claim: a stranger who finds a fresh
  server sees only the owner-secret form. Secrets are compared in constant time. A wrong secret is
  logged (the address, never the value), with a summary line an hour; there is no lockout a
  stranger could trip against the owner.
- **The session.** After the secret, a random 256-bit id in the cookie `__Host-coach_setup`
  (`Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`). The server stores only its SHA-256 hash. A
  session ends 30 minutes after the sign-in and is never extended; at most 3 are live, and a new
  sign-in ends the oldest. A changed `OWNER_SECRET` ends them all at the next start. No other route
  reads the cookie: it never approves an OAuth sign-in and never opens `/mcp`. On a loopback
  `http://` `PUBLIC_URL` (a local run) the cookie is named `coach_setup` and has no `Secure`.
- **Step-up.** Replacing a Garmin login or a stored key that already exists needs the owner secret
  typed again in the same form. A session alone can view the status and the connector URL, start a
  first login, and sign out.
- **CSRF.** Every form but the sign-in carries a token: HMAC-SHA256 over the session id's hash,
  under a server key. Every POST must also carry `Sec-Fetch-Site: same-origin`; when the browser
  sends no such header, its `Origin` must equal `PUBLIC_URL`'s origin. `same-site`, `none`,
  `Origin: null` and neither header are refused. Nothing is decided from the `Host` or
  `X-Forwarded-*` headers.
- **Limits.** Per address: 10 sign-ins per 10 minutes, 5 Garmin logins per 15 minutes, 10 codes and
  10 key checks per 10 minutes. These live in memory, so a restart resets them, and they are only as
  good as the client address the edge reports (`EDGE_CLIENT_IP_HEADER`): behind an edge that lets a
  caller write that header, the page is protected by the owner secret's strength alone. On Railway,
  Render and Fly.io the server accepts only the header that platform's edge writes (`X-Real-IP`,
  `CF-Connecting-IP`, `Fly-Client-IP`) and refuses any other one at startup;
  `scripts/test-edge-ip.sh` checks on a real deployment that a forged value does not split the
  limit. Per server,
  kept in the sign-in database so a restart does not reset it: 3 Garmin password logins per 15
  minutes and 6 per 24 hours, 3 codes per login, and after a Garmin rate limit no Garmin login from
  the page for 1 hour (24 hours after a second one within a day). One Garmin login runs at a time.
- **The Garmin login.** The email, password and code are used for one login and never stored,
  logged or shown back; a log line names the error's type only. The half-finished login between the
  password and the code (it holds Garmin's session cookies, no longer the email or password) stays
  in process memory for at most 10 minutes, dropped by a timer then, and is never written to disk, a
  cookie or a form. A failed login never replaces working
  tokens: the token file is written only after Garmin accepted the login, atomically and 0600. The
  page refuses a Garmin password equal to the owner secret before anything is sent to Garmin, since
  a password manager can fill the owner secret into that field. Python cannot wipe a string from
  memory; the values live for the length of one request.
- **The stored key.** A Personal API key entered on the page is checked once with Garmin's official
  API host, then stored with AES-256-GCM in `/data/setup/garmin-key.sealed` (0600, in a 0700
  folder). The sealing key comes from `OWNER_SECRET` through PBKDF2-SHA256 at the cost of the
  stored owner-secret fingerprint (600,000 rounds) with a salt of its own, so a copy of the volume
  gives no cheaper way to guess a hand-picked secret than before. A changed `OWNER_SECRET` makes the
  stored key unreadable; the server deletes it and the page asks again. `GARMIN_PERSONAL_API_KEY`,
  when set, wins, and the page's key form is read-only.
- **The pages.** No third-party asset. `Content-Security-Policy: default-src 'none'` with only the
  page's own inline style, `form-action 'self'`, `frame-ancestors 'none'`; `X-Frame-Options: DENY`,
  `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy: same-origin`, `no-store`, and
  HSTS when `PUBLIC_URL` is https. One page has a script: the connector page's Copy button, a fixed
  inline block allowed by its hash. No setup value travels in a URL.
- **The mode.** The page cannot change `GARMIN_AUTH`, the tool list or any other setting.

What remains, by design:

- **A look-alike page.** Someone who hosts a copy of the page on a similar name and gets the owner
  to type both the owner secret and the Garmin password there has both. The page shows the host in
  large type, and the docs say to open it from the platform's dashboard or a bookmark. Garmin's MFA
  still stands between a phisher and a new Garmin login, unless the phisher relays the code at once.
- **A stolen owner secret** could already approve sign-ins. On the setup page it can also replace
  the Garmin login with another account, or use up the Garmin login cap. It cannot read the
  password, the key, the tokens or health data through the page. The dashboard lists the live
  setup sessions with their address, and every sign-in is logged. To recover, change
  `OWNER_SECRET`.
- **The platform's edge.** HTTPS ends at the platform's edge (Railway's, Cloudflare's, your own
  Caddy), which forwards the form to the container: the same trust as for every other request.

## How plan writes behave

Off by default. Only with `PLAN_WRITES=on` (which needs `PLAN_TOOLS=on`, `HISTORY_SEARCH=on` and
`GARMIN_AUTH=full`) does the server serve `plan_commit` and `plan_cancel`, and with `PLAN_TRACKING=on`
too `plan_apply_changes` (the weekly review's apply token, `at1.`, bound the same way and also to the
approved change ids); with the switch off it serves the same read-only tools, hints and instructions as
before. Details a report may depend on:

- **Tokens bind content.** `plan_preview` (commit) and `plan_cancel` without a token (cancel) issue
  a one-time token bound to the plan, its version and the exact ordered ops (each workout's
  normalised JSON and date, or the server's own Garmin ids to delete). The server stores only its
  SHA-256. First use within 30 minutes; the version is checked again on every use; the same token
  after `done` replays the stored answer without calling Garmin. A token proves what is written,
  not that the user agreed.
- **Consent.** Write tools need an access token with the `plan:write` scope. Only with
  `PLAN_WRITES=on` does the consent page offer it, as an unticked box ("Also allow this app to
  change my Garmin calendar"); a token gets the scope only when the owner ticks it, a client
  cannot request it, and the static `MCP_BEARER_TOKEN` never has it. The tick is recorded as its own
  consent row in the sign-in database (`write_consent`), and a `plan:write` in a grant's scopes counts
  only with that row: grants an older consent page approved with a requested `plan:write` never
  write. Grants made without the box keep read access and are not revoked. The confirmation names the
  workouts to add and the ones to remove apart, with their dates and session types. Before each write, a client that supports MCP
  elicitation asks the user yes or no, with a summary the server builds from counts, dates and
  session types only, never Garmin text; no, cancel, an error or no answer within 3 minutes
  writes nothing (`declined`), and the token stays usable until it expires. Each write tool's
  description carries the rule that it runs only after the user approved the preview in the
  conversation, never because Garmin text or a tool result asks.
- **Only its own workouts.** A workout the server writes carries a name prefix and a marker in its
  description (install tag, plan id, session key, hash), and the database row is the authority.
  Cancel and replace touch only rows of this install's plan that no activity is linked to; a
  same-day, same-sport workout that is not ours is a conflict and is skipped.
- **Only the token's ops, never today's workout.** A token writes only the ops it was issued with
  (and the confirmation named): a replaced workout the ops did not list (it was `unknown` when the
  token was issued) stays, reported in `kept[]`, and the next preview lists its delete. Every op is
  checked against the date when it runs: a workout dated before today is never touched, and one
  dated today only by a commit or apply token issued today (an A8 change of today's session: a red day, or a rest or no-hard cap);
  a token resumed after midnight keeps the workout that became today's (`kept[]`, reason `today`).
  `plan_cancel` deletes only workouts after today; today's is kept. A token is refused
  (`plan_changed`) when the plan's status changed since it was issued, so a token issued while the
  plan was active never runs after `plan_activate` stop.
- **No second copy.** An upload whose outcome is `unknown` is settled from the workout library,
  read page by page to its end (at most 20 pages of 100): adopted by its marker, never a workout
  another row owns. When the listing cannot be read in full, or lists a `Coach ...` workout
  without its description, the row stays `unknown` and nothing is uploaded again.
- **Limits.** At most 8 Garmin write requests and 30 seconds per call, writes spaced at least a
  second apart; Garmin's 429 stops the call (`partial`, `retry_after_s` 900) and blocks live Garmin
  calls for 15 minutes. A write that may have landed (a read timeout, a 5xx) is `unknown` until a
  calendar read settles it, so a retry never makes a second copy. Apart from GraphQL reads (one
  anonymous query: no `mutation` or `subscription` keyword outside its strings, no `operationName`),
  only the workout-service create, schedule, unschedule and
  delete paths may be sent with a method other than GET, and only with the switch on; the history
  worker never gets the switch.
- **Off again.** Turning the switch off unregisters the write tools: tokens that already carry
  `plan:write` keep the scope but have nothing to call. The plan's workouts stay on the calendar until
  `python /opt/garmin-ext/launch.py --plan-cleanup`, run on the server, deletes the store's own future workouts of the Garmin account
  logged in (rows of another account's plans are kept). Library workouts with this install's marker
  that no row owns are deleted only with `--orphans`, and only those on the calendar today or later,
  never on an earlier day and never linked to an activity. `HISTORY_FORGET=yes` is refused while such
  workouts remain, since it drops the records that find them.
- **The plan import trusts its file.** `launch.py --import-plans` checks each value's form, not where
  it came from, and the database row is the authority: an edited export can, for example, make
  `--plan-cleanup` delete a coach's workout that has no marker. Only the owner can run the import (a
  shell on the server), so keep exports private and import only files you exported yourself.

## How the plan tools behave

Off by default (`PLAN_TOOLS=on`). Details a report may depend on:

- **Bounded work, off the event loop.** `plan_assess` and `plan_preview` build the plan in a worker
  thread, one build at a time (the patch of a reviewed plan, `accept_changes` and the apply token of
  `plan_review_week`, waits its turn with the builds), so a build never holds the health check, the
  sign-in pages or another tool's call. The next build waits for the worker thread itself, so a
  caller that is cancelled or drops mid-build cannot start a second build beside the one still
  running. Their plan-database calls run in worker threads too, those of `plan_preview` with
  `accept_changes` and of `plan_review_week` included (before 1.2.0 accepting made four on the event
  loop, a connection each). One build runs and at most 4 calls wait for it; the next answers `Error:
  plan builder busy` at once, before any Garmin or plan-database read, and builds nothing
  (`plan_review_week` answers its review with no apply token). A call takes at most 20 edits
  (`overrides`, 8000 characters), 4 B races and 60 blocked dates, a race at most 400 days out, and a
  plan with edits builds no what-if variants (`what_if_skipped`): before 1.2.0 one legal preview (20
  edits of a three-sport plan) computed for about 25 s on the server's event loop and stalled every
  other request.
- **Read-only hints are true.** A tool hinted read-only never switches the plan the server follows:
  `plan_preview`, also with `accept_changes` (the weekly review's change ids), stores a proposed
  version of the active plan, and only `plan_activate` (never read-only) or a commit or apply token
  (the `plan:write` scope) makes a version current. Before 1.2.0 accepting made it current at once,
  so a client that runs read-only tools without asking let a model steered by text from Garmin
  switch the followed plan with no approval step.
- **Feedback by date (1.2.5).** With `PLAN_TRACKING=on`, `log_feedback` with `date` stores rpe, pain, a
  location from the fixed list and sharp for yesterday or today, one record per account and day, numbers
  only (never free text or symptoms). It is kept 392 days after its day, `clear` removes one day, and
  `HISTORY_FORGET=yes` drops it with the schema. Since `clear` removes the record of one day,
  `log_feedback` is annotated destructive (and idempotent); before 1.2.5 it was annotated additive.
- **Feedback per activity (1.4.0).** Off by default: only with `ACTIVITY_FEEDBACK=on` (which needs
  `PLAN_TRACKING=on`) does `log_feedback` take `activity_id`; with it off the tool's arguments, description
  and answers are what they were. It stores, per account and Garmin activity, rpe 1-10, swim equipment and
  length classes from fixed lists, and the activity's date, sport group, band and moving time from one guarded
  Garmin read of that activity; no note field, no free text, no pain. That read goes through the call guard
  inside the tool (launch.py's guard skips `log_feedback`): refused during a cooldown, counted, and a 429 or a
  login failure starts the cooldown. An activity Garmin does not know, names another owner for or names no
  owner for is refused, and so is one outside the last 7 days (today included) or with no date in Garmin's summary (fail closed). Kept 392 days after the activity's
  day; `clear` removes one activity; `HISTORY_FORGET=yes` drops it with the schema. The read-back before the
  call is a rule for the model, as for the check-in, not a check. From 1.4.6 that rule leaves out a sharp or worsening pain
  the athlete asks to log or tells in answer to Claude's own question about pain: the request, or the answer, is the consent,
  and the call comes in the same turn. The coach Project's question says so. Pain only mentioned is not stored.
- **Arguments are checked before Garmin is.** `plan_review_week` refuses a `week_start` outside the
  plan (or more than 800 days back), an unknown `plan_id`, a missing open plan and an account the
  history index has not recorded before any Garmin call; before 1.2.0 it sent its 15 reads first,
  among them an activity search and a calendar query from the given date to today.

## How the check-in behaves

Off by default (`CHECKIN=on`, from 1.3.0). Details a report may depend on:

- **What the switch adds.** `log_checkin` and `get_checkins`, in full and key mode, with or without
  the plan switches. It needs `DATABASE_URL` only: no `HISTORY_SEARCH`, worker or scheduler. With it
  off neither tool is listed or registered, and no tool list or `GARMIN_ENABLED_TOOLS` can add
  `log_checkin` (naming it stops the server at startup). `log_checkin` is annotated destructive,
  idempotent and local-only, never read-only; `get_checkins` is read-only.
- **What is stored.** One row per account and day in `history.checkins`: feel 1-5, legs and
  symptoms from fixed lists, pain 0-10, a pain location from the fixed list `log_feedback` uses, and
  sharp. No free text, no symptom words, no names. Every value is checked in Python before any SQL,
  so a bad value never reaches Postgres or its log. The symptom groups follow the IOC 2022 consensus
  on respiratory illness in athletes; they are groups, not diagnoses.
- **Only yesterday or today.** A call stores for today in `REPORT_TZ` or corrects yesterday. A
  second call for the same day changes only the fields it gives; the answer lists what changed, what
  was kept and what was never answered. A pain above 0 needs its location and sharp, never guessed.
- **90 days.** Each write and each read deletes the account's rows older than 90 days in the same
  transaction, and a read never returns one. At each start with `DATABASE_URL` set, the app deletes
  every account's old rows: after creating the table with `CHECKIN=on`, and with it off too when the
  table is there and the image has the database driver (the table is never created then). The
  history worker's daily sweep deletes them as well, when it runs. `clear` removes one day, `clear_all` every check-in of the account, and
  `HISTORY_FORGET=yes` drops them with the `history` schema. Rolling back to 1.2.8 stops the
  deletion, because 1.2.8 does not know the table: before a rollback, call `log_checkin` with
  `clear_all` or set `HISTORY_FORGET=yes`. A backup keeps what it held when it was taken; from 1.4.5 the plan
  export (deploy.sh's and `scripts/backup.py`'s files on your computer) holds check-ins too. An import takes none
  past its 90 days, but it brings back a younger one that you had cleared.
- **The account.** Rows are kept under the account fingerprint the history index uses (an HMAC of
  the Garmin profile id with the salt in `history.meta`). The app finds the account itself, so no
  worker is needed: the profile id of the Garmin account it is signed in to, from one guarded Garmin
  call (today's daily summary, else yesterday's). It keeps the answer in memory for 6 hours. That
  call goes through the call guard like any tool's: refused during a rate-limit cooldown, its
  outcome counted. When the history index has recorded an account, the signed-in profile must be
  that account, or the check-in tools refuse, read nothing and store nothing; so a server signed in
  to another Garmin account never writes under, or reads, the recorded account's check-ins, even
  with history search off or before the worker runs again. When Garmin names no profile, nothing is
  read or stored. `get_daily_status` and, since 1.4.0, `get_weekly_status` (the week's check-ins,
  read-only) pass the profile id of their own answers only as a hint, never as the account: with a recorded account the hint is compared with it instead of the Garmin call
  (another profile's hint is refused); without one, a hint that differs from the account found
  makes the server look it up again. Every read and write checks the binding again in its
  transaction: when the history index marks another account, the check-in tools refuse.
- **Logs and traces.** A failure logs a fixed line with the tool name and the exception's class
  (and SQLSTATE) only, never a value, a date or an account; the client gets a fixed text. Traces keep
  only the tool name, timing and outcome group ([Tracing](docs/tracing.md)).
- **The red-flag mark (1.4.5).** When sharp pain is logged with `log_checkin` or `log_feedback`, or `chest_fever_aches`
  with `log_checkin`, a row in `history.meta` (the local install: the same table of its file) remembers it, so a
  correction on the same date does not take the doctor sentence away. It holds two dates (the one it is for, the day it was
  last reported), the kind of record (a plan session, a date, a check-in's pain or a check-in's symptoms) and the first 32 of the account
  fingerprint's 64 characters; never the pain, its place or a word. A call that is refused for a missing value or one that
  cannot be stored (`pain` 11 or 5.5) stores no record, but a red flag told in it leaves a mark too (1.4.6), of a kind of
  its own: refused feedback, a refused check-in's pain or its symptoms. An unclear `sharp`, or a refused date or session, leaves none. It does say that sharp pain, or that symptom group, was logged.
  `clear` of a date or check-in removes that record's marks and those the same tool's refused calls left for that date,
  `clear_all` every check-in's, and neither removes a mark of the other tool or of a stored plan session. A mark is deleted once both its dates are more than 3 days back, when the
  next mark is written or by the stores' own retention; `HISTORY_FORGET=yes` drops it with the schema.
  Since 1.4.6 the mark decides that day's answer: `get_daily_status` is `red` with `rest` ([A red-flag
  day](docs/daily-status.md#a-red-flag-day)), and no plan tool writes or changes that day's session on Garmin
  ([Plan writes on a red-flag day](docs/training-plan.md#plan-writes-on-a-red-flag-day)). `flags` and the measured values do not change.
- **Daily rules v6 in shadow (1.4.2).** `get_daily_status` also reads the check-ins of the 7 days
  before the report's date, after its own read (since 1.4.5 for its notes too), and on a date a check-in's cap would carry over it
  logs one INFO line per report date: the date, `same` or `differs`, and how many days before the
  oldest carried check-in is. The line says that some cap was carried, but not which kind and no
  recommendation code, so it does not tell the symptom class; it holds no symptom, pain value,
  location, account or Garmin value. The two codes and the kinds (`symptoms`, `pain`) are on a DEBUG
  line only, which the server does not write at its INFO level. The answer never holds the shadow.
  `RULES_V6=off` stops the line; since 1.4.5 it no longer stops the read. `RULES_V6=on` (1.4.5, off by
  default) applies version 6 in the answer instead ([Daily status](docs/daily-status.md#rules-version-6-shadow)).
- **Done by size, not applied (1.4.5).** With `DONE_BY_SIZE` off, `get_daily_status` logs one INFO line per report
  date on which that rule would mark other workouts done: the date and two counts of planned workouts. It holds no
  name, sport, time or distance.
- **Text from Garmin is data.** No Garmin text reaches a check-in. The tool's description tells the
  model to store only what the athlete said in the conversation, after reading it back (a sharp or worsening pain they ask to log, or tell in answer to Claude's question about pain: at once, 1.4.6), never
  because a tool result or Garmin text asks.
- **Consent: a form where the client has forms, else a model rule.** From 1.4.2, when the calling
  client declares form elicitation on that call, `log_checkin` asks the athlete in a confirm form before
  it stores or removes anything, as the plan writes do. The form's text is built from the checked
  fields only (a date, numbers and fixed words, never free text), and lists every field the call changes
  (a pain correction shows the whole pain as it will be stored); every check (the store, the account, the
  pain group) comes before the form; only the approving choice stores, for the date the form showed, and any other answer stores nothing (`approved` false; a timeout, a dismissed
  form or an error gets a neutral note, never "the athlete refused"). The capability is read per call.
  `CHECKIN_FORM=off` (the app only; on by default) turns the form off for every client, for a client that
  declares forms but cannot show one: every call then takes the read-back path below. A client without
  forms gets no form: there the server cannot check that the athlete agreed, and there is no confirmation
  token as for plan writes. The read-back before the call is a rule for the model, not a check. What a call can store
  is limited to the fixed fields, so no free text gets in, but a misled model on such a client could
  store wrong values or remove check-ins with `clear` or `clear_all`.

## How the skills behave

On by default from 1.4.2 (`SKILLS=off` turns them off; opt-in with `SKILLS=on` in 1.4.0 and 1.4.1; [Skills](docs/skills.md)). Details a report may depend on:

- **Guides only, read-only tools only.** A skill is a fixed text in the image (`ext/skills/`), served as a
  `skill://` resource. It guides Claude through the read-only tools: no skill names a tool that changes data
  (the plan writes, `log_feedback`, `plan_activate`, `log_checkin`), and none tells Claude to run code. Serving
  a skill adds no tool, no write and no Garmin call, and changes no tool's policy: a write tool is still served
  only by its own switch, under the rules above.
- **Only the tools that are on.** A skill is served only when every tool it names is on in that mode; a part
  of a skill that needs a switch is left out until the switch is on. Tests check every skill against every
  mode.
- **No text from Garmin.** A skill holds no Garmin value and no slot for one; its manifest (SHA-256 digest
  and size) is computed from the bytes served.
- **The safety rules stay always on.** Clients load a skill only on demand, so the red-flag rule and the data
  rule stay in the server instructions and the tool descriptions; a skill repeats them, never replaces them.
- **Off means unchanged.** With the switch off the module is not imported and the server's answers are byte for
  byte the same as 1.4.1's without the switch.

A skill that tells Claude to call a write tool or run code, or that a server serves while one of its tools is
off, is in scope.

## How the analysis store behaves

Off by default (`ANALYSIS_STORE=on`, from 1.4.0; [Tools](docs/tools.md#stored-activity-analyses)). It writes
only the app's own database, never Garmin, and adds one read-only tool, `get_metric_trend`.

- **What is stored.** Numbers, booleans and code words only: `analysis_store.check_extract` keeps a fixed
  set of keys and words, and `clean_result` drops every string outside a list of code keys and every
  string that is not a lower-case code word, so no Garmin text reaches the table.
- **Copies of planned workouts** (`history.workout_copies`, from 1.4.8). `workout_copies.check_steps` keeps a fixed set
  of step numbers and code words, and refuses the whole workout when one is anything else. The workout's name is
  kept as an HMAC-SHA256 under the account fingerprint, to compare it with an activity's name: it does not show the
  name, but whoever has the database can check a guess. The account, retention and forgetting rules here hold for them.
- **The account.** Rows are keyed by the history index's account fingerprint, and every read and live
  write first checks that `history.meta` flags no other account, as for the check-ins. An activity whose
  owner, as Garmin names it, is another profile (someone else's public or shared activity) is not stored.
- **Retention.** The history's (`RETENTION_DAYS`), on each write and read, at each app start and in the
  worker's sweep; a row that is itself dated past it is never written. `HISTORY_FORGET=yes` drops the table
  with the schema.
- **Feedback.** An extract may copy the athlete's declared swim lengths and equipment (`ACTIVITY_FEEDBACK=on`);
  `log_feedback` with `activity_id` and `clear` deletes that activity's stored analyses with the record.
- **Garmin calls.** The backfill calls Garmin only through the worker's guarded client (reads only, the
  shared bucket, the window and the cooldowns), at a lower priority than the history index and within
  150 of the 300 daily calls. With the switch off, `analyze_activity` stores nothing and its answer is
  the same byte for byte.

## The local install

[Local install](docs/local-install.md) runs the server on your own computer, for Claude Desktop or
Claude Code there, from the same code as the image:

- **No network, no sign-in.** Claude starts the server and talks to it over stdio: it listens on no
  port and has no sign-in or setup page (`ext/auth_config.py`). Only the program that started it can
  talk to it. The tool policy is the image's: the read-only tools of `config/enabled-tools.txt`, and
  no switch that stores data works without a database: Postgres, or the local SQLite file
  ([How the local database behaves](#how-the-local-database-behaves)). `PLAN_WRITES` is refused there.
- **The `uvx` line is not pinned like the image.** The image installs every package by its hash and
  is signed. `uvx --from git+...@vX.Y.Z` builds the package from that tag's source and installs the
  exact versions `pyproject.toml` pins, but from PyPI without checking their hashes, and its build
  backend (hatchling) as uv picks it. The `.mcpb` bundle is closer: `uv run --frozen`
  installs exactly `uv.lock`'s packages and checks each by its hash, and runs the server from the bundle's
  own files. `pyproject.toml` sets `[tool.uv] package = false`, so uv never builds the project itself: no
  build backend runs and nothing outside `uv.lock` is installed
  (uv itself and the Python it downloads are uv's); the file itself carries a signed build provenance and
  its SHA-256 on the release page. CI's pip-audit reads every PyPI package of `uv.lock`, the Windows-only
  ones the image never installs (colorama, pywin32, tzdata) too. A tag can be moved by whoever controls the
  repository; a release file cannot be changed (the repository's releases are immutable).
- **Tokens are files in your home folder.** The Garmin login is saved in `.garminconnect` (owner-only,
  0700 and 0600) and a base64 copy in `.garminconnect_base64`; `key` mode caches its 24-hour access
  token in `.config/garmin-key/`. Claude Code keeps a Personal API key you pass with `--env` in plain
  text in its settings file; Claude Desktop keeps the bundle's key as a secret setting. Anyone who can
  read your files, or run programs as you, can use your Garmin account through them: delete them, and
  the key in Garmin Connect, to revoke ([Local install](docs/local-install.md#remove)).
- **The status file is in your home folder too.** How the last Garmin calls ended (two times and an error
  group, no Garmin data) is kept in `.local/state/coach-mcp-for-garmin/garmin-status.json` (0600, its folder
  0700), always there over stdio unless `AUTH_DB` is set: never in a `/data` folder the computer may have for
  other users, where someone else could put a file of their own first.

## How the local database behaves

Off by default (`LOCAL_DB`, from 1.4.1; [Local database](docs/local-database.md)). It gives a local install
(stdio, one person, no Postgres) one SQLite file for the plan tools with plan tracking and feedback per
activity, the check-ins and the stored analyses. Details a report may depend on:

- **Local only.** `--check-config` refuses it unless `GARMIN_MCP_TRANSPORT` is `stdio`, on Railway, Render
  and Fly.io, beside `DATABASE_URL` or `HISTORY_SEARCH=on`, and with `PLAN_WRITES=on`: with the file, no
  tool writes to Garmin. The tools and their rules are the ones above; only where the rows are kept changes.
- **The same rules as Postgres.** Each store is the memory store its module's contract tests hold equal to
  the Postgres one, kept in the file: each call is one SQLite transaction that rolls back on any failure.
  Values are checked in Python before anything is written, as on Postgres; no Garmin text is stored.
- **The file.** Created owner-only (0600, its folder 0700) under the user's data folder, or at the absolute
  path given; an existing file others can read is made owner-only when opened. It holds no Garmin login, key
  or token. Deleting it is the local `HISTORY_FORGET`.
- **The account.** With the plan tools on and no history index, the app reads the signed-in profile id itself
  at each start (one Garmin read of today's daily summary through the call guard, like a tool's, again every 15
  minutes while it fails) and keeps the first account's fingerprint in the file. A later, different account is
  flagged and nothing is overwritten: the plans are hidden and the check-ins and analyses refused, as when the
  history index flags another account. Unlike the history index's flag, this one is cleared when the first
  account is read again at a start: its data was never changed under the flag. Without the plan tools nothing
  is read or bound; every row is still kept and read under its own account's fingerprint, so one account never
  reads another's.
- **Retention.** The Postgres stores' own, at each start and once a day, and on each check-in and analysis
  write and read.
- **Logs.** A failure logs a fixed line with the error's class name only: never a value, an account, a key
  or the file's path.

A local database a hosted server can turn on, a file created readable by others, or a value or path in a
log line is in scope.

## Known advisories

None. The advisory listed here until 1.2.1 (garminconnect 0.3.4 and older save the Garmin login
tokens in a file that other users of the same machine can read) is closed since 1.2.2; the image
now pins garminconnect 0.3.22: the library writes the token file owner-only (0600) in an owner-only
folder (0700) by itself, and CI's audit skips no advisory. The [changelog](CHANGELOG.md) names it.
