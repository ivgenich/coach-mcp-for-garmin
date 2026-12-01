# Maintenance

## Garmin login expired (full mode)

The Garmin login tokens last about 6 months. When they expire, tool calls answer `Error: Garmin login missing or
expired. ...`, while `/readyz` can still say 200. Run `railway ssh`, then
`garmin-mcp-auth --token-path /data/tokens --force-reauth`, then
`kill "$(cat /tmp/garmin-mcp.pid)"` (the server restarts with the new tokens within a few
seconds, and first makes the files the login wrote as root its own), then `exit`.

With Docker: in the project folder, run
`docker compose exec app garmin-mcp-auth --token-path /data/tokens --force-reauth`, then
`docker compose restart app`. The server loads the new tokens in a few seconds. It does not
notice them by itself, because old tokens were already there when it started.

## Renew the Garmin key (key mode)

Garmin emails you about a week before your key expires. In its last day, the server log also
warns: `garmin key mode: the Personal API key expires at <time>; make a new key in Garmin
Connect before then`. Once the key has expired, or you deleted it in Garmin Connect, every tool
answers `Error: Garmin login missing or expired. This server cannot read Garmin data until its
owner makes a new Personal API key in Garmin Connect and sets it on the server.`

Create a new key ([Key mode: create a key](garmin-login.md#key-mode-create-a-key)) and put it in
place of the old one, without typing it on a command line:

- Railway, with deploy.sh: `./scripts/deploy.sh --set-garmin-key` in your clone. It asks for the
  key at a prompt that does not show it, and deploys.
- Railway, with the CLI only: the `read -rs` line in [Settings](deploy-railway.md#settings), with
  `NAME` = `GARMIN_PERSONAL_API_KEY`.
- Railway, in the dashboard: the service's **Variables**, `GARMIN_PERSONAL_API_KEY`, then deploy
  the change.
- Docker: the key command in [Settings](deploy-docker.md#settings), then
  `docker compose up -d --force-recreate app`.

The server makes a new access token from the new key by itself. Then delete the old key in
Garmin Connect.

## Rotate the owner secret

Do it right away if the secret may have leaked. It also signs everyone out:
`./scripts/deploy.sh --rotate-secret`. Every sign-in is revoked when the
new deployment starts, so every client signs in again with the new secret: in claude.ai,
**Reconnect** the Garmin connector (Customize → Connectors); in Claude Code, `/mcp`. The
static `MCP_BEARER_TOKEN` is not affected: rotate it too (`--rotate-token`) or delete it
(`railway variable delete MCP_BEARER_TOKEN`).

Without deploy.sh:

- Railway, with the CLI (this deploys the change):

  ```
  S="$(LC_ALL=C tr -dc 23456789abcdefghjkmnpqrstuvwxyz </dev/urandom | head -c 30 | sed 's/...../&-/g; s/-$//')"; printf '%s' "$S" | railway variable set OWNER_SECRET --stdin; unset S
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

## Upstream update (for maintainers)

The Dockerfile pins `GARMIN_MCP_REF` to a commit and `GARMIN_MCP_SHA256` to the SHA-256 of
GitHub's archive of that commit, so a plain redeploy rebuilds the same code and pip refuses any
other bytes. To take a fix, set `GARMIN_MCP_REF` to a newer commit from
[the repo](https://github.com/Taxuspt/garmin_mcp/commits/main) (one on its `main` branch, not a
commit that exists only in a fork), set `GARMIN_MCP_SHA256` to the new archive's digest
(`curl -sSL https://github.com/Taxuspt/garmin_mcp/archive/<commit>.tar.gz | shasum -a 256`), regenerate
`constraints.txt` from that commit's `uv.lock`, regenerate the hashed files with `scripts/lock.sh`
(it rewrites `config/requirements-core.txt`, `config/requirements-build.txt` and the others from
`constraints.txt` and the Dockerfile's requirement list; `scripts/lock.sh --check` only reports), and
redeploy. The build fails, instead of the server, if the update breaks a hook or a helper `ext/` relies on.
Keep the `garminconnect` pin as it is when you do: it is pinned apart from upstream (next section).
Keep the `mcp==2.3.0` pin and its 2.x dependencies when you regenerate: upstream's
`uv.lock` still pins mcp 1.x (see [MCP protocol](protocol.md)). Once upstream itself
moves to mcp 2.x (its issue #344), `ext/mcp2_compat.py` can go.

## garminconnect update (for maintainers)

`garminconnect` is the library that logs in to Garmin and sends every request in full mode. Since
1.2.2 it is pinned apart from upstream garmin_mcp (0.3.21; upstream's `pyproject.toml` still says
`garminconnect==0.3.2`, so `pip check` reports that conflict and CI expects it). Dependabot never
proposes it. To move it:

1. Read the [release notes](https://github.com/cyberjunky/python-garminconnect/releases) between
   the two versions: the login flow, the token file, renamed methods, new dependencies.
2. Change the version in `constraints.txt` and in the Dockerfile's requirement list, then run
   `scripts/lock.sh core`. A release younger than 14 days needs the owner's exception (the script
   prints a NOTE for it).
3. Run the full test leg (`REQUIRE_UPSTREAM=1 python -B scripts/ci-unittest.py` in a Python 3.12
   environment built by `scripts/ci-checks.py install-full`). The hook tests fail when the
   library moved something `ext/` wraps: the request path guard (`ext/garmin_paths.py`), the
   token refresh lock, the token file write and the retry switch (`ext/garmin_guard.py`). The
   image build runs the same checks.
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
`scripts/ci-tools.sh` and the Python version equal to `FULL_PYTHON` in
`.github/workflows/ci.yml`.

## Release (for maintainers)

Set `VERSION` in `ext/version.py` to the new version (the release check fails if it
differs), then run `scripts/release-check.py` before tagging (its header lists the checks). Commit and tag
with `TZ=UTC` and your GitHub noreply address: the check refuses local time zone offsets on
commits made after the previous release tag (before the first tag, after the baseline commit
named in the script; `--since COMMIT` overrides it), and on the tag itself. Add a
`## [X.Y.Z] - <UTC date>` section under `## [Unreleased]` in `CHANGELOG.md`, keep the
`## [Unreleased]` line, then create an annotated tag `vX.Y.Z` on that commit. Push the
tag and publish a GitHub Release from it with that version's `CHANGELOG.md` section as its
notes.
