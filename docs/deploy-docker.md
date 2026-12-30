# Deploy with Docker

Run the server with Docker Compose on a computer of your own that stays on. Claude needs a public
HTTPS address that never changes. You have two ways to give your server one:

1. **A Cloudflare Tunnel.** No port is opened on your router or server; Cloudflare gives the HTTPS
   address. It needs a domain on Cloudflare, and Cloudflare can read the traffic.
2. **A domain pointed at this server.** Your domain's DNS record names this machine, and ports 80
   and 443 are open to it: a VPS, or a computer at home behind a router that forwards those ports.
   A Caddy container on the server gets a free certificate from Let's Encrypt and renews it by
   itself. HTTPS ends on your own machine.

This is the advanced path. CI builds the server from source on amd64 and arm64 and tests it with
`compose.yaml` behind a stand-in for the tunnel, and behind the real Caddy edge of choice 2 with a test
certificate, sign-in included ([How this path is tested](#how-this-path-is-tested)). The real
Cloudflare Tunnel and a real Let's Encrypt certificate are still untested: those steps follow
Cloudflare's and Caddy's documentation and were not yet tested end to end. History search and
training plans (preview only) are one setup.sh question away:
[History search and training plans](#history-search-and-training-plans).

On a rented server (a VPS, or one that runs Coolify), [Deploy on a VPS or Coolify](deploy-vps.md)
is a short walk-through of choice 2 and of Coolify.

`scripts/setup.sh` does the setup for you: it asks a few questions, writes the two settings files,
pulls the release's image, starts the server, and prints the connector URL. If you'd rather type each step
yourself, follow [Manual setup](#manual-setup) instead.

## Requirements

From 1.2.2 on, each release publishes its image and the server runs it: nothing is built on your
computer ([The image](#the-image)). You still clone this repository at a release tag: it holds
the Compose files, the setup script and the edge's settings. To build the image yourself from that
checkout instead, see [Build from source](#build-from-source).

- A computer that stays on, with Docker and Docker Compose 2.20 or newer. The image runs on 64-bit
  x86 (amd64) and 64-bit ARM (arm64), such as Apple silicon or a Raspberry Pi 4 or 5 with a 64-bit
  system. 32-bit ARM is not supported. Plan for 1 GB of free memory (about 2 GB with history
  search), and turn off sleep: while the computer sleeps, Claude cannot reach the server.
- For choice 1, a Cloudflare Tunnel: a Cloudflare account and a domain on Cloudflare. Cloudflare
  requires one to publish an application through a tunnel ([Cloudflare](https://developers.cloudflare.com/tunnel/get-started/),
  checked November 2026). If your domain is not on Cloudflare yet, add it first: you change its
  nameservers at your registrar, which Cloudflare says can take up to 24 hours
  ([Cloudflare](https://developers.cloudflare.com/dns/zone-setups/full-setup/setup/)).
  Cloudflare's quick tunnels don't fit: their `trycloudflare.com` address is temporary, and
  Claude's sign-in needs one that stays the same.
- For choice 2, a domain pointed at this server:
  - a machine the internet can reach on ports 80 and 443 (TCP; 443/UDP too, for HTTP/3). On a VPS,
    open them in its firewall (for example `sudo ufw allow 80,443/tcp`) and in the cloud's firewall
    or security group. At home, your router must forward both ports to this computer, and your
    provider must give you a public address that does not change (many home connections don't);
  - a domain or subdomain whose DNS has an A record with this machine's public IPv4 address. Add no
    AAAA (IPv6) record: Docker's default network is IPv4 only, so IPv6 visitors would all reach the
    server from one Docker address and share one sign-in rate limit. Rootless Docker does the same
    for every visitor, so use the normal (rootful) Docker. Any DNS provider works. With Cloudflare's DNS,
    keep the record **DNS only** (grey cloud), or Cloudflare's proxy stands in front again;
  - nothing else on this machine using ports 80 and 443 (another web server);
  - Docker Compose 2.24 or newer.
- Your Garmin mode (`key` or `full`: [Garmin modes and login](garmin-login.md)) and your time
  zone as an IANA name, such as `Europe/London` (setup.sh suggests your computer's own). In
  `key` mode, your Garmin Personal API key: [create it first](garmin-login.md#key-mode-create-a-key).
- git and a bash or zsh shell. The commands below are for macOS and Linux; on Windows, use WSL
  (this guide was not tested there).

## Who can see your traffic

With choice 1, Cloudflare ends HTTPS at its edge and passes the traffic through the tunnel to your
computer, so Cloudflare can read the requests and answers, your Garmin data and the sign-in pages
included. If you don't want Cloudflare in the path, use choice 2, or Railway
([Deploy on Railway](deploy-railway.md)).

With choice 2, HTTPS ends on your own machine, in the Caddy container: no company in between can
read the traffic. If the machine is a VPS, its provider runs the hardware, as with any server.
Let's Encrypt learns only the domain name, and every certificate it issues is published in public
Certificate Transparency logs, so the name of your server becomes public.

Either way, your computer keeps the settings files and the `coach-data` volume (the Garmin login or
key cache, a key typed on the setup page, sealed, and the sign-ins). With choice 2 it also keeps the `edge-certs` volume: the certificate
and the Let's Encrypt account.

## Cloudflare settings that block Claude

Choice 1 only. Read this before you create the tunnel. Claude calls your server from Anthropic's servers, not
from a browser, and some Cloudflare features block such calls
([Claude connectors: troubleshooting](https://claude.com/docs/connectors/building/troubleshooting.md)).
For this hostname:
- Don't put a Cloudflare Access application on it. Claude cannot sign in through Access; your
  server has its own sign-in.
- Turn off **Bot Fight Mode** in the domain's security settings (bot traffic). It can challenge
  API calls, and no rule can skip it ([Cloudflare](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/)).
  It applies to the whole domain.
- Don't set the AI agent policy to **Block** ([Cloudflare](https://developers.cloudflare.com/bots/additional-configurations/block-ai-bots/)).
- Never turn on **Under Attack** mode. Add no WAF, rate-limiting or cache rule for this hostname.
  If other rules on the domain could catch it, allow Claude's addresses, `160.79.104.0/21` and
  `153.61.208.0/20` ([Anthropic](https://platform.claude.com/docs/en/api/ip-addresses)).
- Use a first-level subdomain, such as `coach.example.com`. Deeper ones need an Advanced
  Certificate.
- Never run cloudflared with `--loglevel debug`: it logs every request header, sign-in tokens
  included.

## 1. Get the files

```
git clone https://github.com/ivgenich/coach-mcp-for-garmin.git
cd coach-mcp-for-garmin
git checkout v1.4.10
```

Use the newest release tag from the repository's **Releases** page in place of `v1.4.10`.

Clone it into a folder that no cloud drive syncs (not the iCloud Desktop or Documents folders,
Dropbox or OneDrive): the two settings files hold your secrets in plain text.

## 2. Create the tunnel

Choice 1 only; for choice 2, go to [2b. Point your domain at this server](#2b-point-your-domain-at-this-server).

Choose the server's host name now: a first-level subdomain of your domain on Cloudflare, such as
`coach.example.com`.

In the Cloudflare dashboard: **Networking → Tunnels → Create Tunnel**. Then open the tunnel and,
under **Routes**, choose **Add route → Published application**: your host name and the service
URL `http://app:8080` (`app` is the server's name inside Docker Compose).

Then find the tunnel's token: the install command Cloudflare shows for the tunnel ends with
`--token` and the token. You paste only the token in the next step.

Anyone who has this token can run your tunnel. If it may have leaked, follow Cloudflare's steps
for a compromised token ([Tunnel permissions](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/remote-tunnel-permissions/)):
open the tunnel, click **Refresh token** on its **Overview** tab, then drop all of its connections
with Cloudflare's API, because a refresh leaves connectors that already run connected. Then put
the new token in place: `rm tunnel.env`, run `./scripts/setup.sh` again (it keeps `.env` and asks
only for the token), or use the command in [Tunnel token by hand](#tunnel-token-by-hand).

## 2b. Point your domain at this server

Choice 2 only. Choose the server's host name, such as `coach.example.com`. At your DNS provider,
add an A record for it with this machine's public IPv4 address (no AAAA record:
[Requirements](#requirements) says why). Then open ports 80 and 443 to the machine ([Requirements](#requirements)).

Caddy asks Let's Encrypt for the certificate as soon as the server starts. Let's Encrypt checks
that the name points at this machine by connecting to it on port 80, so the record and the ports
must be in place first. A new record can take a few minutes to an hour to be seen everywhere.

## 3. Run setup.sh

In the project folder:

```
./scripts/setup.sh
```

It checks Docker and Compose, then asks:
- how Claude reaches the server: `1` a Cloudflare Tunnel, or `2` a domain pointed at this server,
- the host name (it sets `PUBLIC_URL=https://<your-host>`; it refuses `http://`, ports, paths and
  IP addresses),
- for choice 2, an email address for Let's Encrypt (optional: Let's Encrypt may write to it, for
  example if a renewal keeps failing),
- the Garmin mode (`key` is the default and the simpler one),
- your time zone (Enter takes your computer's),
- in `key` mode, the Garmin Personal API key,
- whether to turn on history search and training plans (default no;
  [More](#history-search-and-training-plans)),
- for choice 1, the tunnel token. The key and the token are read at a prompt that does not show
  what you paste.

It writes `.env` (only you may read it: mode 600) and, for choice 1, `tunnel.env` (mode 600 too),
and generates your owner secret. For choice 2 it adds three lines to `.env`:
`COMPOSE_FILE=compose.yaml:compose.caddy.yaml`, which makes every `docker compose` command in this
folder start the Caddy edge in `compose.caddy.yaml` instead of the tunnel, `DOMAIN` (your host name)
and `ACME_EMAIL`. Only these two reach the edge container, never your secrets. With
`COMPOSE_FILE` set, Compose no longer reads a `compose.override.yaml` on its own: if you keep one,
add it to the line (`COMPOSE_FILE=compose.yaml:compose.caddy.yaml:compose.override.yaml`). setup.sh
never rewrites a `COMPOSE_FILE` line of your own: when a choice needs another one, it stops, changes
nothing and prints the line to put in `.env`. A
`COMPOSE_FILE` or `DOMAIN` set in your shell wins over `.env`, so don't export them. Before it starts the
server, it checks that the host name points at one of this machine's addresses, and warns if not
(it asks no outside service for your public address, so behind a router or a cloud's NAT the
warning can be wrong), and reminds you to open ports 80 and 443.

Then it runs `docker compose up -d --build`, which pulls the release's image (the
`--build` only matters when you [build from source](#build-from-source), and then
the first build takes a few minutes), waits until the server is healthy, and checks the tunnel (choice 1) or that Caddy obtained the certificate
(choice 2). In `full` mode it offers to run the Garmin login
([More](garmin-login.md#with-docker)). At the end it prints:
- the connector URL, `https://<your-host>/mcp`, and a link that opens claude.ai's **Add custom
  connector** form with it filled in;
- your **owner secret**, once, when the output is a terminal. Save it in your password manager
  right away. Later you can read it with `grep '^OWNER_SECRET=' .env`. When the output goes to a
  file or a pipe (a provisioning script, CI), it is not printed, so it never lands in a log: read
  it from `.env` on the server.

Run it again at any time: it keeps `.env`, `tunnel.env` and the owner secret, and only asks
before it changes them. To switch between the two choices, run it again and pick the other one: it
keeps the owner secret and the volume. After a switch to choice 2 it stops the tunnel and keeps
`tunnel.env`, in case you go back; after a switch to choice 1 it removes the three lines. Without a
terminal (a provisioning script, CI), set `SETUP_NONINTERACTIVE=1` and the answers as environment
variables (`SETUP_HTTPS=tunnel` or `domain`, `SETUP_ACME_EMAIL`, and the others listed at the top of
`scripts/setup.sh`). That mode never changes an existing `.env`, so it never switches choices
(only `SETUP_HISTORY` and `SETUP_SOURCE`, when set, change their own lines).

## 4. Connect Claude

Add the server to Claude with the connector URL `https://<your-host>/mcp`, exactly, with no
trailing slash, or open the link setup.sh printed: [Connect Claude](connect-claude.md).

## Check

```
./scripts/setup.sh --check
```

It changes nothing. It lists the settings by name (never their values), the state of the two
containers (`app` and `tunnel`, or `app` and `edge`), what `/readyz` says, how the last Garmin
calls ended (a problem when the last one failed:
[Is Garmin still working?](garmin-login.md#is-garmin-still-working)), and runs
`./scripts/test-connector.sh https://<your-host>` when this computer can reach the server's public
URL. For choice 2 it also says whether the edge serves a valid certificate (or its log shows one
was obtained, or that getting one failed) and whether the host name points at this machine. Each
problem comes with a next step. Before the `full`-mode Garmin login, `/readyz` answers 503: that is
expected until you log in.

## The image

Each release publishes two images to the GitHub Container Registry, for amd64 and arm64:

| Image | What it is |
|---|---|
| `ghcr.io/ivgenich/coach-mcp-for-garmin` | the server |
| `ghcr.io/ivgenich/coach-mcp-for-garmin-history` | the same server with the history packages, for [history search and training plans](#history-search-and-training-plans) |

Both are public: no login is needed to pull them. Each has three kinds of tag:

| Tag | Example | It moves? |
|---|---|---|
| the exact version | `1.2.2` | never: a published version is not replaced |
| the minor line | `1.2` | to each new patch release of that line |
| `latest` | `latest` | to the newest release |

`compose.yaml` and `compose.history.yaml` name the exact version of the release you checked out, so
the server changes only when you upgrade. Don't run `latest` or a minor line: a restart could then
bring a new version before you made a backup or read its notes, and going back would no longer be
one command.

Nothing in `.env` is needed for this. Two optional lines name another image:

- `COACH_IMAGE`: the server's image, in place of `compose.yaml`'s default.
- `COACH_HISTORY_IMAGE`: the history image (the app, the worker and the scheduler), in place of
  `compose.history.yaml`'s default.

Only one of them is in effect: with history search every service runs the history image, so
`COACH_HISTORY_IMAGE` counts and `COACH_IMAGE` is not read; without history search it is the other
way round. `setup.sh` and `setup.sh --check` report the one in effect, and warn about a
`COACH_IMAGE` line that history search leaves without effect and about a `COACH_HISTORY_IMAGE` that
names the image without the history packages.

Their use is to pin the version by its digest as well, so the registry cannot hand you other bytes
under the same tag: `COACH_IMAGE=ghcr.io/ivgenich/coach-mcp-for-garmin:1.2.2@sha256:<digest>`.
[Verify the image](#verify-the-image) shows how to find the digest and check who built it. A line
like this does not move with an upgrade: change it yourself each time. `setup.sh --upgrade` ends
with "Not upgraded" and a non-zero exit status while the line in effect names another image than the
new release's, and says which line to change; `--check` reminds you.

Without such a line, `setup.sh` pins the digest for you once the release has recorded it:
`config/image-digests.txt` lists the digest of each published image (the next release's commit on
`main` adds it, since a digest exists only once its image does; until then the GitHub Release notes
carry it; `setup.sh` reads the file from your checkout and from `origin/main`). With a line there for the image the compose file names, `setup.sh`
and `setup.sh --upgrade` pull the image by that digest and stop if the registry does not have it;
with no line they pull by the tag.

Neither your settings nor your data is in the image. `.env` and `tunnel.env` stay on your computer,
and the Garmin login, the sign-ins and the stored history live in Docker volumes. The image holds
this project's server code, Caddy and the pinned Python packages; the model lab (`lab/`), the evals
and the docs are not in it.

### Build from source

To run the code of your checkout instead of the published image (a change of your own, or a
computer that may not pull from the registry):

```
SETUP_SOURCE=build ./scripts/setup.sh
```

It adds a build file to the `COMPOSE_FILE` line in `.env`, and Docker then builds the Dockerfile on
this computer, as every release before 1.2.2 did (the first build takes a few minutes). A later `./scripts/setup.sh` and `--upgrade` keep building; go back with
`SETUP_SOURCE=image ./scripts/setup.sh`. It needs Docker Compose 2.24 or newer. The lines it writes:

| Your setup | `COMPOSE_FILE` |
|---|---|
| Tunnel | `compose.yaml:compose.build.yaml` |
| Tunnel, history search | `compose.yaml:compose.history.yaml:compose.history-build.yaml` |
| Domain | `compose.yaml:compose.caddy.yaml:compose.build.yaml` |
| Domain, history search | `compose.yaml:compose.caddy.yaml:compose.history.yaml:compose.history-build.yaml` |

`compose.build.yaml` builds the app. `compose.history-build.yaml` builds the app, the worker and
the scheduler with the history packages (the build argument `HISTORY=1`), so it replaces
`compose.build.yaml` and goes after `compose.history.yaml`. In a `COMPOSE_FILE` line of your own, a
build file must likewise come after `compose.yaml` and `compose.history.yaml`: before them, the
later file puts the published image's name back and your build is tagged with it. `setup.sh`
refuses such a line and `--check` reports it. By hand, put the line in `.env` and run
`docker compose up -d --build`. In this mode `COACH_IMAGE` and `COACH_HISTORY_IMAGE` are not read.

A build is yours: it carries no signature of this project, and CI did not test those exact bytes.

## History search and training plans

History search (`search_history`, `find_similar_weeks`: [History search](history-search.md)) and,
in `full` mode, training plans you preview with Claude (`plan_assess`, `plan_preview`, `plan_get`:
[Training plans](training-plan.md)) run on Docker too. Answer yes to this setup.sh question:

```
History search and training plans? (needs about 1 GB more RAM) [y/N]
```

Without a terminal: `SETUP_HISTORY=yes` (or `no`). It adds four things, all on this machine:

| Service | What it does | Reachable from |
|---|---|---|
| `app` | the same server, from the history image (it has the history packages) | the tunnel or the edge, as before |
| `db` | Postgres with pgvector, its data on the volume `history-db` | `app`, `worker` and `scheduler` only |
| `worker` | fills the index from Garmin in the background (`ROLE=worker`) | nothing: it publishes no port |
| `scheduler` | adds the day's jobs at start and then every 24 hours (`ROLE=enqueue`) | nothing |

They live in `compose.history.yaml`, which setup.sh adds to the `COMPOSE_FILE` line in `.env`
(`compose.yaml:compose.history.yaml`, or `compose.yaml:compose.caddy.yaml:compose.history.yaml`
with a domain). The database is on an internal network with no way out, and the tunnel or the edge
never joins it. The scheduler is on that network only: it never reaches the internet. The worker
also reaches the internet, to call Garmin and to download the search model once (34 MB, kept on
its own volume, `worker-data`). Its Garmin calls share one budget with yours and run only from
12:00 to 22:00 in `REPORT_TZ` ([History worker](history-worker.md)). The first full index of a
long Garmin history takes days, a few days each run.

setup.sh writes these lines to `.env` (mode 600) and never shows a secret:

- `HISTORY_SEARCH=on`;
- `POSTGRES_PASSWORD`: a new random database password (40 letters and digits). Compose builds the
  database URL from it for `app`, `worker` and `scheduler`. setup.sh never makes a new one while
  the line is there, and refuses to run if the database volume exists but `.env` has no password
  for it: the old data could not be opened. Keep this `.env`;
- in `full` mode, `HISTORY_TOKEN_KEY` (32 random bytes in base64 or hex): the app stores your Garmin login
  in the database sealed with it, and the worker opens it there;
- in `full` mode, `PLAN_TOOLS=on`. Plans are previews only: nothing is written to your Garmin
  calendar. `PLAN_WRITES` stays off; setup.sh never turns it on
  ([Training plans](training-plan.md)). In `key` mode you get history search only: Garmin's
  Personal API key does not serve the sources a plan needs.

The worker and the scheduler get only the settings they need, never the owner secret or the
bearer token. After the first start, in claude.ai choose **Refresh tools list** on the connector.
`./scripts/setup.sh --check` then also reports the three new containers: whether `db` is healthy,
the worker's job queue (how many jobs are queued, running, done and failed, read from the
database; a failed job is a problem) and what the scheduler's last run added.

Run the scheduler once now, for example after a restore: `docker compose exec scheduler /entrypoint.sh`.
Adding the same jobs twice changes nothing.

The [morning check-in](tools.md#morning-check-in) (`CHECKIN=on`) keeps its records in the same
database: on Docker that database comes only with history search. Turn history search on first,
then add the line `CHECKIN=on` to `.env` and run `docker compose up -d --force-recreate app`.
`./scripts/setup.sh --check` reports `CHECKIN=on` without `compose.history.yaml` as a problem.

The [stored activity analyses](tools.md#stored-activity-analyses) (`ANALYSIS_STORE=on`, from 1.4.0) use
the same database, so they too come only with history search. Add the line `ANALYSIS_STORE=on` to `.env`
and run `docker compose up -d --force-recreate app worker scheduler`: the worker and the scheduler read it
too, for the paced backfill of the last six months. The
[feedback per activity](training-plan.md#feedback-per-activity) (`ACTIVITY_FEEDBACK=on`) needs
`PLAN_TRACKING=on`, so `full` mode and the training plans: add the lines `PLAN_TRACKING=on` and
`ACTIVITY_FEEDBACK=on` to `.env` and run `docker compose up -d --force-recreate app` (the worker and the
scheduler do not read them). setup.sh writes neither line. `./scripts/setup.sh --check` reports
`ANALYSIS_STORE=on` or `ACTIVITY_FEEDBACK=on` without `compose.history.yaml`, and `ACTIVITY_FEEDBACK=on`
without `PLAN_TRACKING=on`, as problems.

The [skills](skills.md) need no database and are on by default from 1.4.2 (off before). To turn them off, add
the line `SKILLS=off` to `.env` and run `docker compose up -d --force-recreate app`.

To turn it off, run setup.sh again and answer no (or `SETUP_HISTORY=no`). It removes
`HISTORY_SEARCH`, `CHECKIN`, `ANALYSIS_STORE`, the plan switches (with `ACTIVITY_FEEDBACK`) and
`compose.history.yaml` from `COMPOSE_FILE`,
and stops the three services. It keeps the database volume and its `POSTGRES_PASSWORD` (and
`HISTORY_TOKEN_KEY`), so turning it on again finds your history. To delete the history for good after that:
`docker volume rm coach-mcp-for-garmin_history-db coach-mcp-for-garmin_worker-data` (the names
start with your Compose project's name; setup.sh prints the exact command). If you turned
`PLAN_WRITES` on yourself, setup.sh refuses to turn history off until you delete the plan's
workouts (`docker compose exec app python /opt/garmin-ext/launch.py --plan-cleanup`) and remove
that line. For the same reason it refuses to switch to `key` mode while `PLAN_WRITES=on` is there:
run the cleanup in `full` mode first. Every refusal comes before setup.sh writes anything.

## Backup and restore

The `coach-data` volume holds the Garmin login (`full` mode) or the key's token cache (`key`
mode), and the sign-ins. With history search on, the `history-db` volume holds the stored history,
the job queue and the plans.

```
./scripts/setup.sh --backup            # into backups/ in the project folder
./scripts/setup.sh --backup /some/dir  # or a folder of your choice
```

It stops the server for a few seconds, so the sign-in database is copied whole, writes
`coach-data-<date>-<time>.tar.gz` (mode 600) with the server's own image (it pulls no other
image), and starts the server again. The file holds your Garmin login: keep it as private as
`.env`. It does not hold `.env` or `tunnel.env`: keep copies of them in your password manager.
git and the image build both ignore `backups/`. With history search on, it also writes
`history-db-<date>-<time>.dump` (mode 600, the same date and time) with `pg_dump` inside the `db`
container: one consistent copy, while the server keeps running. In `full` mode the dump holds your
Garmin login sealed with `HISTORY_TOKEN_KEY`: keep it as private as `.env`.

Restore a backup, on this computer or on a new one where `.env` and `tunnel.env` are in place:

```
./scripts/setup.sh --restore backups/coach-data-<date>-<time>.tar.gz
```

It asks first, stops the server, replaces everything on the volume with the backup, and starts
the server again. With history search on and the matching `history-db-<date>-<time>.dump` next to
the archive, it restores in this order: first the volume, then the database (it stops `app`,
`worker` and `scheduler`, checks that the dump is readable, drops the database, creates it again
and loads the dump in one transaction), then it starts everything. `--restore` with the `.dump`
file alone restores only the database.

On a new computer: put back `.env` (with the same `POSTGRES_PASSWORD`; the dump does not hold the
database password) and `tunnel.env`, run `./scripts/setup.sh` once (it pulls the image and starts, which
creates the empty database), then `./scripts/setup.sh --restore backups/coach-data-<date>-<time>.tar.gz`.

## Upgrade and roll back

Upgrade to a release by its tag (the **Releases** page and [CHANGELOG.md](../CHANGELOG.md) list
them):

```
./scripts/setup.sh --upgrade vX.Y.Z
```

It refuses to run if the checkout has local changes. It makes a backup first, then runs
`git fetch --tags` and checks out the tag. That changes the version `compose.yaml` names, so
`docker compose up -d --build` pulls that release's image (or, when you
[build from source](#build-from-source), builds it) and starts it; then it waits until the server
is healthy. Your settings and the volumes stay. A release of this project also updates the pinned
cloudflared, Caddy and Postgres images. More: [Updates and versions](updates.md).

**What a new version changes in your data.** There is no separate migration step: the server
updates its own data when it starts.

- The sign-in database (`/data/auth.sqlite` on the `coach-data` volume) is updated in place when a
  release needs it. The CHANGELOG entry says so, and whether going back is safe.
- With history search on, the app and the worker update the history database's tables at start.
- The Garmin login or the key's token cache is read as it is.

That is why the backup comes first, and with history search on it includes a dump of the database.

**Roll back.** At the end the upgrade prints the command: the same one with the tag you came from,
such as `./scripts/setup.sh --upgrade v1.3.1`. It checks out that tag and starts that release's
image again. The older exact version stays in the registry, so nothing is rebuilt. Going back
to 1.2.1 or older builds from the checkout, as those releases did. Then, only if the newer release
changed the data:

- the CHANGELOG says a release changed the sign-in database and going back is not safe:
  `./scripts/setup.sh --restore <the backup it made>`;
- history search is on and the newer release changed its tables:
  `./scripts/setup.sh --restore <the dump it made>`.

Three cases need one more step:

- `.env` has a `COACH_IMAGE` or `COACH_HISTORY_IMAGE` line ([The image](#the-image)): an upgrade
  and a roll back do not change it. `setup.sh --upgrade` then ends with "Not upgraded" and names
  the line. Set it to the new version (and digest), or remove the line, then run
  `docker compose up -d`. (A roll back to 1.2.1 or older builds from the checkout, as those
  releases did, and does not read these lines.)
- You build from source and go back to 1.2.1 or older: those releases have no build files. Remove
  `compose.build.yaml` or `compose.history-build.yaml` from the `COMPOSE_FILE` line first (the
  roll back names the file), then `docker compose up -d --build`.
- Releases from before setup.sh (1.1.1 and older) do not have it: after a roll back to one of them,
  use the commands in [Upgrade and roll back by hand](#upgrade-and-roll-back-by-hand).

## Verify the image

Each release publishes its container images to the GitHub Container Registry
([The image](#the-image)). You can check, on your own computer, that an image was
built by this repository's release workflow from the release's tag, and pin it so that the registry
cannot hand you anything else. Both steps are optional: `compose.yaml` runs the release's exact
version without them.

In the examples, `1.4.0` is the release and the image is the server's,
`ghcr.io/ivgenich/coach-mcp-for-garmin`. For history search, do the same with
`ghcr.io/ivgenich/coach-mcp-for-garmin-history`.

### 1. Find the digest

A tag is a name the registry could point elsewhere. A digest names the bytes themselves.

```
docker buildx imagetools inspect ghcr.io/ivgenich/coach-mcp-for-garmin:1.4.0
```

The `Digest:` line near the top, `sha256:` and 64 characters, is the digest of the release for
both platforms (amd64 and arm64). The release's notes on the **Releases** page list the same
digests.

### 2. Check who built it

With [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) (no account needed):

```
cosign verify ghcr.io/ivgenich/coach-mcp-for-garmin@sha256:<digest> \
  --certificate-identity https://github.com/ivgenich/coach-mcp-for-garmin/.github/workflows/release-image.yml@refs/tags/v1.4.0 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

It passes only if that digest was signed by this repository's release workflow, running for the
tag `v1.4.0`. Use the tag of your release in the identity: an identity that fits any tag would also
accept an older release's image under a newer name.

With the [GitHub CLI](https://cli.github.com/), logged in (`gh auth login`):

```
gh attestation verify oci://ghcr.io/ivgenich/coach-mcp-for-garmin@sha256:<digest> \
  --repo ivgenich/coach-mcp-for-garmin \
  --signer-workflow ivgenich/coach-mcp-for-garmin/.github/workflows/release-image.yml \
  --source-ref refs/tags/v1.4.0 --deny-self-hosted-runners
```

It checks the build provenance GitHub recorded for that digest: which workflow built it, from which
tag and commit, on a GitHub-hosted runner.

From 1.2.6 on, the release's page on GitHub also has that provenance as a file, one for each image:
`coach-mcp-for-garmin-1.4.0.provenance.sigstore.json` and the same with `-history`. It is the signed
Sigstore bundle the release workflow made. Download it, then add `--bundle <file>` to the command above
(with the release's own tag in `--source-ref`): `gh` then checks that file instead of the copy GitHub
stores. Releases here are immutable, so the file cannot be swapped after the release is published.

What a pass proves: the image is the one this repository's release workflow built from that tag's
commit. What it does not prove: that the code is free of mistakes. The commit is on the image as
the label `org.opencontainers.image.revision`, so you can read exactly what was built:
`docker inspect -f '{{ index .Config.Labels "org.opencontainers.image.revision" }}' <image>`.

### 3. Pin the digest

Put the version and the digest in `.env`:

```
COACH_IMAGE=ghcr.io/ivgenich/coach-mcp-for-garmin:1.4.0@sha256:<digest>
```

and, with history search on, the history image's own digest:

```
COACH_HISTORY_IMAGE=ghcr.io/ivgenich/coach-mcp-for-garmin-history:1.4.0@sha256:<its digest>
```

Then `docker compose up -d`. Docker now refuses any image whose bytes differ. These lines do not
move by themselves: at every upgrade, find the new release's digest, check it, and change both
lines ([Upgrade and roll back](#upgrade-and-roll-back)); `./scripts/setup.sh --check`
shows what they hold.

### What is in the image

- The software list (SBOM) and the build record are stored beside each image:
  `docker buildx imagetools inspect ghcr.io/ivgenich/coach-mcp-for-garmin:1.4.0 --format '{{ json .SBOM }}'`
  and the same with `.Provenance`.
- The labels name the repository, the version, the commit and the licence (MIT, this project's;
  the packages inside keep their own).
- The license texts: this project's `LICENSE` and `NOTICE` in `/usr/share/licenses/coach-mcp-for-garmin/`,
  and Caddy's (Apache 2.0) in `/usr/share/licenses/caddy/LICENSE`, for example
  `docker run --rm --entrypoint cat ghcr.io/ivgenich/coach-mcp-for-garmin:latest /usr/share/licenses/coach-mcp-for-garmin/NOTICE`.
- No secret and no personal data: the build takes none, and your settings and Garmin data reach the
  server only when it runs, from `.env` and the volumes.

## Logs and removal

```
docker compose logs -f app       # the server; Ctrl+C stops following
docker compose logs tunnel       # the tunnel (choice 1)
docker compose logs edge         # Caddy and the certificate (choice 2)
docker compose logs worker       # history search: the job worker
docker compose logs scheduler    # history search: the daily run
```

Remove everything: `docker compose down --volumes --rmi all` deletes the containers, the images
and the volumes, with the Garmin login or key cache, every sign-in, the stored history and, for
choice 2, the certificate. Then run `rm .env tunnel.env`, delete `backups/` if you made backups, and delete the
tunnel and its DNS record in Cloudflare, or your domain's DNS record
([Uninstall and revoke](maintenance.md#uninstall-and-revoke)). Do this only to remove the server for
good: a plain `docker compose down` keeps the volumes.

## Manual setup

The same setup without the script: after [1. Get the files](#1-get-the-files) and
[2. Create the tunnel](#2-create-the-tunnel), in the project folder.

### Settings

Create the settings file. It holds secrets, so only you may read it:

```
cp .env.example .env
chmod 600 .env
```

Open `.env` in a text editor and set:
- `GARMIN_AUTH=full` or `GARMIN_AUTH=key`.
- `REPORT_TZ=` your time zone, such as `Europe/London`.
- `PUBLIC_URL=https://<your-host>`: remove the `#` in front of it. It is required here, since
  there is no Railway domain. `<your-host>` is the host name of the tunnel's route.

Generate your owner secret. This command writes it into `.env` and prints nothing:

```
(umask 077; S="$(LC_ALL=C tr -dc 23456789abcdefghjkmnpqrstuvwxyz </dev/urandom | head -c 40 | sed 's/...../&-/g; s/-$//')"; grep -v '^OWNER_SECRET=' .env > .env.tmp; printf 'OWNER_SECRET=%s\n' "$S" >> .env.tmp && mv .env.tmp .env)
```

Read it with `grep '^OWNER_SECRET=' .env` and save it in your password manager.

`key` mode only: add your Garmin Personal API key without typing it on a command line. Run this
in bash or zsh, paste the key at the silent prompt, and press Enter:

```
(umask 077; IFS= read -rs K; grep -v '^GARMIN_PERSONAL_API_KEY=' .env > .env.tmp; printf "GARMIN_PERSONAL_API_KEY='%s'\n" "$K" >> .env.tmp && mv .env.tmp .env)
```

If you edit `.env` by hand, put any value that contains a `$` in single quotes
(`NAME='a$b'`): Docker Compose replaces `$NAME` in values with another variable.

Choice 2 only: add these three lines to `.env` (the email is optional; leave it empty for none),
and skip the tunnel token below:

```
COMPOSE_FILE=compose.yaml:compose.caddy.yaml
DOMAIN=<your-host>
ACME_EMAIL=you@example.com
```

`DOMAIN` is the host name in `PUBLIC_URL`, without `https://`.

History search only (optional): add `:compose.history.yaml` at the end of the `COMPOSE_FILE` line
(with the tunnel, add the line `COMPOSE_FILE=compose.yaml:compose.history.yaml`), then add
`HISTORY_SEARCH=on` and, in `full` mode, `PLAN_TOOLS=on`. These commands add the database password
and, in `full` mode, the token key, and print nothing:

```
(umask 077; P="$(LC_ALL=C tr -dc A-Za-z0-9 </dev/urandom | head -c 40)"; grep -v '^POSTGRES_PASSWORD=' .env > .env.tmp; printf 'POSTGRES_PASSWORD=%s\n' "$P" >> .env.tmp && mv .env.tmp .env)
(umask 077; K="$(head -c 32 /dev/urandom | base64)"; grep -v '^HISTORY_TOKEN_KEY=' .env > .env.tmp; printf 'HISTORY_TOKEN_KEY=%s\n' "$K" >> .env.tmp && mv .env.tmp .env)
```

Never change `POSTGRES_PASSWORD` once the database exists: the volume keeps the first one.

### Tunnel token by hand

Choice 1 only. In the project folder, run this, paste the tunnel's token at the silent prompt, and press Enter:

```
(umask 077; IFS= read -rs T; printf 'TUNNEL_TOKEN=%s\n' "$T" > tunnel.env)
```

After a new token, run `docker compose up -d --force-recreate tunnel`.

### Start

```
docker compose up -d
docker compose ps
```

The first start pulls the release's image ([The image](#the-image); to build it here instead,
[Build from source](#build-from-source)). After about 30 seconds, `app` shows as healthy, and then the
tunnel starts (choice 2: the edge starts and gets the certificate; `docker compose logs edge`
then shows `certificate obtained successfully`). `docker compose logs app` should show `launch: config OK`. If the start stops
because `app` is unhealthy, `docker compose logs app` names the setting to fix. Fix it in `.env`
and run `docker compose up -d` again.

### Garmin login and Claude

`full` mode: log in to Garmin once, in the project folder:

```
docker compose exec app garmin-mcp-auth --token-path /data/tokens
```

([More](garmin-login.md#with-docker).) In `key` mode there is nothing to do: `.env` has your key.
Then add the server to Claude with the connector URL `https://<your-host>/mcp`, exactly, with no
trailing slash: [Connect Claude](connect-claude.md).

### Check by hand

```
./scripts/test-connector.sh https://<your-host>
```

It should end with `RESULT: PASS`. Before the `full`-mode Garmin login, `/readyz` answers 503 and
that check fails; `./scripts/test-connector.sh --expect-unready https://<your-host>` expects
exactly that.

### Upgrade and roll back by hand

Make a backup first: `./scripts/setup.sh --backup`. By hand: `docker compose stop app`, then
`(umask 077; mkdir -p backups && docker compose run --rm --no-deps -T --entrypoint tar app -czf - -C /data . > backups/coach-data.tar.gz)`,
then `docker compose up -d`. The archive holds your Garmin login and sign-ins: `backups/` is
git-ignored, and `umask 077` keeps the file readable by you only. Then:

```
git fetch --tags
git checkout <new tag>
docker compose pull
docker compose up -d
```

The checkout changes the image version in `compose.yaml` (and `compose.history.yaml`), `pull`
fetches that image and `up -d` restarts the server on it; the server updates its own data at start
([Upgrade and roll back](#upgrade-and-roll-back)). With a `COACH_IMAGE` line in `.env`, change the
version (and the digest) there too. When you build from source, the last two lines are
`docker compose up -d --build`.

To go back, do the same with the previous tag, and restore the backup if the newer release changed
the data.

## Troubleshooting a domain on this server

Choice 2. `docker compose logs edge` shows what Caddy did; `./scripts/setup.sh --check` sums it up.

- **The certificate is not obtained** (`could not get certificate from issuer`, `challenge failed`
  or `will retry` in the edge's log):
  - the DNS record does not point at this machine yet, or still points at an old address. Check
    with `dig +short <your-host>` (or `host <your-host>`) from another network, fix the record, and
    wait for it to spread;
  - port 80 or 443 is closed: the machine's firewall, the cloud's firewall or security group, or
    the router's port forward. Let's Encrypt connects to port 80 from the internet; it must reach
    this machine;
  - a rate limit: Let's Encrypt limits failed checks for one name (5 an hour) and new certificates
    for the same name (5 a week) ([Let's Encrypt](https://letsencrypt.org/docs/rate-limits/)).
    Fix the cause, then wait: Caddy retries by itself, more slowly after each failure.
    `docker compose restart edge` makes it try again at once.
- **Never delete the `edge-certs` volume**, and don't run `docker compose down --volumes` for a
  restart: it holds the certificate and the Let's Encrypt account. Without it Caddy asks for a new
  certificate on every start and soon reaches the weekly limit.
- **The edge does not start** (`address already in use`): another program uses port 80 or 443.
  `sudo ss -ltnp` shows which; stop it, then run `docker compose up -d`.
- **The edge's config.** The edge runs as root with every capability dropped but binding ports, so
  it cannot read a file only its owner may read. On a server with a restrictive `umask` (027 from
  CIS hardening, or 077) a clone leaves `config/edge.Caddyfile` mode 640 or 600, so the edge does
  not read it directly: on every `docker compose up` the short-lived `edge-config` container (the
  same Caddy image, no network, one capability: reading that file) copies it into the `edge-config`
  volume with mode 444, and the edge reads that copy. `docker compose ps -a` lists it as exited
  (0); after you change `config/edge.Caddyfile`, run `docker compose run --rm edge-config` and then
  `docker compose restart edge`. `docker compose logs edge-config` shows why a copy failed (1.2.0;
  before, the edge restarted in a loop with `permission denied`).
- **Everything works from outside, but not from your own network**: many home routers do not send
  a request for your own public address back inside. Test from another network, for example a phone
  without Wi-Fi.
- **The tunnel still runs after a switch to a domain**: `docker compose rm -sf tunnel`.

## How this path is tested

On every change, CI runs `scripts/ci-compose.sh` on amd64 and arm64 (you can run it too; it needs
Docker). It builds the server from source (`compose.build.yaml` on top of this `compose.yaml`: a
change has no published image yet), with fake secrets, and puts a small test edge in
the tunnel's place: it forwards to `http://app:8080` and sets `CF-Connecting-IP` as Cloudflare does.
Through that edge it checks the health checks, the sign-in end to end in `full` mode (no Garmin
login) and in `key` mode (a fake key, no network), that the server takes the caller's address from
the edge's `CF-Connecting-IP` and not from one the caller sent, and that the sign-ins on the volume
survive a stop, a start and a crash. Then it starts choice 2 with `compose.caddy.yaml`'s real Caddy
edge, using Caddy's own test certificate authority for a test name instead of Let's Encrypt, and
checks over HTTPS: health, the sign-in end to end, that the edge replaces a `CF-Connecting-IP`,
`X-Real-IP` or `X-Forwarded-For` the caller sent with the address it saw, and that the edge holds
none of the server's settings or secrets. Its Caddyfile is mode 600 and not root's, as a clone under
`umask 077` leaves it, so the edge comes up only through the `edge-config` copy; port 80's redirect to
https carries no `Server` banner. Last, in a Compose project of its own, it starts
`compose.history.yaml` in `full` mode with `PLAN_TOOLS=on` (as setup.sh writes it) and checks: the
build with the history packages, the sign-in with the history and plan tools in the tool list, that
the database is healthy, publishes no port and shares no network with the edge, that the worker
starts and connects to the database, that the scheduler runs at start and once more on demand and
puts jobs in the queue, the database tables, that
the worker and the scheduler get none of the app's own settings, that a `down` and `up` keeps the
data, and that no secret reaches a log. It never runs the real tunnel, never asks Let's Encrypt for
a certificate and never calls Garmin.

The published images get their own test on each release: before anything is pushed, the release
workflow builds both images on amd64 and arm64 and runs the container smoke test on them
(`scripts/ci-smoke.sh`: the server's processes are unprivileged, `/healthz` answers, the sign-in
works, and `compose.yaml`'s app service starts with that image). After the push it pulls each image
without a login and checks its signature ([Verify the image](#verify-the-image)).
