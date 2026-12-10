#!/usr/bin/env bash
# Docker path test: build and start the repository's real compose.yaml, built
# from this checkout (compose.build.yaml on top: build: .), with a test .env of
# fake secrets, in a throwaway Compose project, and check it the way Claude
# reaches it. CI runs it; it runs the same on any machine with Docker.
#   scripts/ci-compose.sh
# The Cloudflare tunnel cannot run here (it needs a real Cloudflare account).
# scripts/tests/compose-edge.yaml puts an edge in its place: Caddy on
# 127.0.0.1:COMPOSE_TEST_PORT that proxies to http://app:8080, the tunnel's
# route, and sets CF-Connecting-IP to the caller's address, as Cloudflare does.
# The app joins only an internal network: no Garmin call can be made.
#   1. full mode, no Garmin login: health, readiness, the OAuth metadata at the
#      PUBLIC_URL origin, the sign-in end to end (scripts/test-signin.py --live
#      --run-protocol) through the edge, and the caller address the app uses.
#   2. compose.yaml's restart policy, health check, no-new-privileges and named
#      volume: the sign-ins in /data/auth.sqlite survive stop and start, and a
#      crash restarts the app.
#   3. key mode with a fake key: the container is recreated (the volume stays),
#      the config check passes, it has no way out, and the sign-in works.
#   4. HTTPS choice 2, a domain pointed at this server: compose.caddy.yaml's
#      real edge (the official Caddy image) on top of compose.yaml, with
#      scripts/tests/compose-domain.yaml for the test: a copy of
#      config/edge.Caddyfile with "local_certs", so Caddy's own CA signs the
#      certificate for a .localhost test name and nothing asks Let's Encrypt,
#      and only 443 published, on 127.0.0.1:COMPOSE_TEST_PORT. Over verified
#      HTTPS: health, the OAuth metadata at https://<test name>:<port>, the
#      sign-in end to end, the caller address (planted CF-Connecting-IP,
#      X-Real-IP and X-Forwarded-For are replaced), the edge's settings, that
#      it holds none of the app's secrets, its HSTS header, and, with the
#      app stopped, a 502 with no banner and no query string or request
#      header in the edge's log.
#   5. History search and training plans: compose.history.yaml on top of
#      compose.yaml and the test edge, in a Compose project of its own
#      (<name>-history), with scripts/tests/compose-history.yaml for the test
#      (app and worker on internal networks only). Full mode with PLAN_TOOLS=on,
#      as scripts/setup.sh writes it, and no Garmin login: the HISTORY=1 build,
#      /readyz, the sign-in with the history and plan tools in the tool list,
#      the database's health, networks and unpublished port, the worker's
#      start (it connects to the database), the scheduler's run at start and a
#      forced run, the database tables and the queued jobs, what each service
#      gets in its environment, that a down and up
#      keeps the data, and that no secret reaches a log.
#   6. An upgrade: the previous release's compose.yaml (from its tag) with the
#      image it published, then this checkout's files on the same project and
#      volume: healthy, the sign-ins and files kept, a sign-in end to end.
#      Skipped, with a line saying so, when the previous release published no
#      image (before 1.2.2). COMPOSE_TEST_UPGRADE=require (CI) fails when the
#      previous release's tag cannot be read; =off skips the leg.
# Needs docker with Compose 2.24.4 or newer, curl, openssl, a system that
# resolves *.localhost names to 127.0.0.1 (macOS, systemd-resolved), and a Python with
# the mcp client for scripts/test-protocol.py (COMPOSE_TEST_PYTHON, else
# SMOKE_PYTHON, else python3; after scripts/ci-local.sh --setup that is
# ~/.cache/coach-mcp-ci/venv-full/bin/python).
# Settings: COMPOSE_TEST_PORT (default 8453), COMPOSE_TEST_NAME (default
# coach-ci-compose-<pid>): the Compose project name, so the containers, the
# network, the volume and the image never touch a real coach-mcp-for-garmin
# stack. Everything the test made is removed at the end, the built image too.
# The secrets are made here, written only to the test's .env (mode 600, in a
# temporary folder that is deleted at the end), and never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)

PORT="${COMPOSE_TEST_PORT:-8453}"
PY="${COMPOSE_TEST_PYTHON:-${SMOKE_PYTHON:-python3}}"
CP="${COMPOSE_TEST_NAME:-coach-ci-compose-$$}"
BASE="http://127.0.0.1:$PORT"
OVERRIDE=scripts/tests/compose-edge.yaml
DOMAIN_OVERRIDE=scripts/tests/compose-domain.yaml
HISTORY_OVERRIDE=scripts/tests/compose-history.yaml
CPH="$CP-history"
# The test host name for leg 4: under .localhost, so it resolves to this
# machine and no public CA would ever sign it.
DOMAIN_HOST=coach.compose-ci.localhost
HTTPS_BASE="https://$DOMAIN_HOST:$PORT"
WORK=$(mktemp -d)
FAILED=()
CHECKS=0
STARTED=no

# Every leg builds from this checkout (compose.build.yaml, compose.history-build.yaml): a pull request has no
# published image, and the test must run the code under test. compose.yaml itself names the published image;
# scripts/ci-checks.py compose and scripts/tests/test_ci_compose.py check that default without a daemon.
dc() { docker compose -p "$CP" --project-directory "$ROOT" --env-file "$WORK/compose-vars.env" \
	-f compose.yaml -f "$OVERRIDE" -f compose.build.yaml "$@"; }
# dd: the same project with HTTPS choice 2's files (leg 4). They name every service
# of the project: the test edge of legs 1-3 is the same service, edge.
dd() { docker compose -p "$CP" --project-directory "$ROOT" --env-file "$WORK/compose-vars.env" \
	-f compose.yaml -f compose.caddy.yaml -f "$DOMAIN_OVERRIDE" -f compose.build.yaml "$@"; }
# dh: leg 5's own project, with compose.history.yaml and its own compose variables.
dh() { docker compose -p "$CPH" --project-directory "$ROOT" --env-file "$WORK/history-vars.env" \
	-f compose.yaml -f "$OVERRIDE" -f compose.history.yaml -f "$HISTORY_OVERRIDE" -f compose.history-build.yaml "$@"; }
# du_new: leg 7's project (an upgrade) with this checkout's files; the leg starts it with the previous
# release's files first (du_old, defined there).
CPU="$CP-upgrade"
du_new() { docker compose -p "$CPU" --project-directory "$ROOT" --env-file "$WORK/compose-vars.env" \
	-f compose.yaml -f "$OVERRIDE" -f compose.build.yaml "$@"; }
STARTED_H=no
STARTED_U=no
cleanup() {
	if [ "$STARTED" = yes ]; then
		dd down --volumes --rmi local --remove-orphans --timeout 5 >/dev/null 2>&1 || true
		dc down --volumes --rmi local --remove-orphans --timeout 5 >/dev/null 2>&1 || true
	fi
	if [ "$STARTED_H" = yes ]; then
		dh down --volumes --rmi local --remove-orphans --timeout 5 >/dev/null 2>&1 || true
	fi
	if [ "$STARTED_U" = yes ]; then # leg 7's project, whichever release's files started it
		du_new down --volumes --rmi local --remove-orphans --timeout 5 >/dev/null 2>&1 || true
	fi
	rm -rf "$WORK"
}
trap cleanup EXIT

die() { # this machine cannot run the test
	echo "ci-compose: $*" >&2
	exit 2
}
fatal() { # the repository is not ready for the test
	echo "ci-compose: $*" >&2
	exit 1
}
check() { # check NAME OK DETAIL
	CHECKS=$((CHECKS + 1))
	if [ "$2" = yes ]; then echo "PASS  $1: $3"; else
		echo "FAIL  $1: $3"
		FAILED+=("$1")
	fi
}
yes_if() { if "$@"; then echo yes; else echo no; fi; }
indent() { sed 's/^/      /' "$1"; }
http_code() { curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$@" || true; }
tool_count() { sed -e 's/#.*//' -e 's/[[:space:]]//g' "$1" | grep -v '^$' | sort -u | wc -l | tr -d ' '; }

# --- preflight ------------------------------------------------------------------
command -v docker >/dev/null || die "docker is not installed"
docker info >/dev/null 2>&1 || die "the Docker daemon is not reachable"
docker compose version >/dev/null 2>&1 || die "docker compose is not installed"
command -v curl >/dev/null || die "curl is not installed"
command -v openssl >/dev/null || die "openssl is not installed"
"$PY" -c 'import mcp, httpx2' 2>/dev/null ||
	die "$PY has no mcp client; set COMPOSE_TEST_PYTHON to a Python with it (after scripts/ci-local.sh --setup: ~/.cache/coach-mcp-ci/venv-full/bin/python)"
[ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "$BASE/" || true)" = 000 ] ||
	die "port $PORT is in use; set COMPOSE_TEST_PORT"
[ -f compose.yaml ] || fatal "compose.yaml is missing"
[ -f compose.caddy.yaml ] || fatal "compose.caddy.yaml is missing"
[ -f compose.history.yaml ] || fatal "compose.history.yaml is missing"
[ -f compose.build.yaml ] || fatal "compose.build.yaml is missing"
[ -f compose.history-build.yaml ] || fatal "compose.history-build.yaml is missing"
"$PY" -c 'import socket, sys
sys.exit(0 if "127.0.0.1" in {a[4][0] for a in socket.getaddrinfo(sys.argv[1], 443, proto=socket.IPPROTO_TCP)} else 1)' \
	"$DOMAIN_HOST" 2>/dev/null || die "this machine does not resolve $DOMAIN_HOST to 127.0.0.1 (leg 4 needs *.localhost names)"
VERSION=$("$PY" -B scripts/ci-checks.py version --print) || fatal "cannot read VERSION from ext/version.py: $VERSION"
# The edge runs the Caddy image the Dockerfile pins, so Dependabot's bump moves both.
EDGE_IMAGE=$(sed -n 's/^FROM \(caddy:[^ ]*@sha256:[0-9a-f]\{64\}\) AS caddy$/\1/p' Dockerfile)
[ -n "$EDGE_IMAGE" ] || fatal "no 'FROM caddy:<tag>@sha256:<digest> AS caddy' line in the Dockerfile"

OWNER_SECRET=$(openssl rand -hex 32)
MCP_BEARER_TOKEN=$(openssl rand -hex 32)
# A fake key: there is no network, so it never reaches Garmin.
GARMIN_PERSONAL_API_KEY="fk!$(openssl rand -hex 12)"
export OWNER_SECRET MCP_BEARER_TOKEN # test-signin.py reads them from the environment
# Leg 5's database password and Garmin token key: letters and digits, and 32 random bytes in base64.
POSTGRES_PASSWORD=$(openssl rand -hex 24)
HISTORY_TOKEN_KEY=$(openssl rand -base64 32)
if [ "${GITHUB_ACTIONS:-}" = true ]; then
	echo "::add-mask::$OWNER_SECRET"
	echo "::add-mask::$MCP_BEARER_TOKEN"
	echo "::add-mask::$GARMIN_PERSONAL_API_KEY"
	echo "::add-mask::$POSTGRES_PASSWORD"
	echo "::add-mask::$HISTORY_TOKEN_KEY"
fi
# log_hits FILE: lines of FILE that hold a secret value of this run.
log_hits() { grep -cF -e "$OWNER_SECRET" -e "$MCP_BEARER_TOKEN" -e "$GARMIN_PERSONAL_API_KEY" "$1" || true; }

# write_env MODE [ORIGIN]: the app's .env for full or key mode with PUBLIC_URL=ORIGIN (default:
# the test edge's); only the variable names reach the logs. With an ORIGIN (leg 4) it also holds
# the three lines scripts/setup.sh writes for a domain on this server: the app must ignore them.
write_env() {
	(
		umask 077
		{
			printf 'OWNER_SECRET=%s\nMCP_BEARER_TOKEN=%s\n' "$OWNER_SECRET" "$MCP_BEARER_TOKEN"
			printf 'PUBLIC_URL=%s\nREPORT_TZ=UTC\nGARMIN_AUTH=%s\n' "${2:-$BASE}" "$1"
			if [ -n "${2:-}" ]; then printf 'COMPOSE_FILE=compose.yaml:compose.caddy.yaml\nDOMAIN=%s\nACME_EMAIL=\n' "$DOMAIN_HOST"; fi
			# Leg 5: the history lines scripts/setup.sh writes in full mode.
			if [ "${3:-}" = history ]; then printf 'HISTORY_SEARCH=on\nPLAN_TOOLS=on\nPOSTGRES_PASSWORD=%s\nHISTORY_TOKEN_KEY=%s\n' "$POSTGRES_PASSWORD" "$HISTORY_TOKEN_KEY"; fi
			# Single quotes: the key holds a '!' (compose.yaml's .env rule for special characters).
			if [ "$1" = key ]; then printf "GARMIN_PERSONAL_API_KEY='%s'\n" "$GARMIN_PERSONAL_API_KEY"; fi
		} >"$WORK/app.env"
	)
}
write_env full
printf 'TUNNEL_TOKEN=ci-placeholder\n' >"$WORK/tunnel.env"
# Leg 4's Caddyfile: config/edge.Caddyfile with test lines only added. In its global
# options, local_certs and skip_install_trust: Caddy's own CA signs the certificate. In
# the site block, a response header with the address the edge saw, to compare with the
# client_ip in the app's access log.
awk 'n == 0 && $0 == "{" { print; print "\tlocal_certs"; print "\tskip_install_trust"; n = 1; next }
	n == 1 && $0 == "{$DOMAIN} {" { print; print "\theader X-CI-Edge-Client-IP {remote_host}"; n = 2; next }
	{ print }' config/edge.Caddyfile >"$WORK/edge.Caddyfile"
[ "$(grep -c -e '^	local_certs$' -e '^	header X-CI-Edge-Client-IP ' "$WORK/edge.Caddyfile")" = 2 ] ||
	fatal "config/edge.Caddyfile needs a global options block ('{' alone on a line) and then a '{\$DOMAIN} {' line"
# Mode 600 and owned by the user running the test, as a clone under umask 077 leaves
# config/edge.Caddyfile (R-1): the edge (root without CAP_DAC_OVERRIDE) cannot read such a
# bind-mounted file, so leg 4 comes up only through edge-config's 0444 copy. (Docker Desktop
# maps bind-mount ownership to root, so only a Linux Docker host proves it.)
chmod 600 "$WORK/edge.Caddyfile"
# Compose's own variables, so the repository's .env (a real one, on a maintainer's machine) is
# never read. DOMAIN and ACME_EMAIL: what compose.caddy.yaml reads from .env on a real server.
printf 'CI_COMPOSE_ENV=%s\nCI_COMPOSE_TUNNEL_ENV=%s\nCI_EDGE_IMAGE=%s\nCI_EDGE_PORT=%s\n' \
	"$WORK/app.env" "$WORK/tunnel.env" "$EDGE_IMAGE" "$PORT" >"$WORK/compose-vars.env"
printf 'CI_EDGE_CADDYFILE=%s\nDOMAIN=%s\nACME_EMAIL=\n' "$WORK/edge.Caddyfile" "$DOMAIN_HOST" >>"$WORK/compose-vars.env"
dc config --quiet 2>"$WORK/config.txt" || {
	indent "$WORK/config.txt"
	die "docker compose cannot read compose.yaml with $OVERRIDE (Compose 2.24.4 or newer is needed)"
}
dd config --quiet 2>"$WORK/config.txt" || {
	indent "$WORK/config.txt"
	die "docker compose cannot read compose.yaml with compose.caddy.yaml and $DOMAIN_OVERRIDE"
}

# app_id: the app container's id. inspect FORMAT: docker inspect of the app container.
app_id() { dc ps -q app 2>/dev/null; }
inspect() { docker inspect -f "$1" "$(app_id)" 2>/dev/null || echo "inspect failed"; }
# wait_up: the app healthy (compose.yaml's health check) and /healthz 200 through the edge.
wait_up() {
	local i health=none code=000
	for i in $(seq 1 150); do
		health=$(inspect '{{.State.Health.Status}}')
		code=$(http_code "$BASE/healthz")
		[ "$health" = healthy ] && [ "$code" = 200 ] && break
		sleep 1
	done
	echo "app health $health, GET /healthz through the edge $code after ${i}s"
	[ "$health" = healthy ] && [ "$code" = 200 ]
}
# clients: how many OAuth clients /data/auth.sqlite holds (read only, inside the app).
clients() {
	dc exec -T app python -c 'import sqlite3
print(sqlite3.connect("file:/data/auth.sqlite?mode=ro", uri=True).execute("select count(*) from clients").fetchone()[0])' \
		2>/dev/null || echo none
}
# signin LABEL TOOLS_FILE: the real sign-in through the edge, then test-protocol.py with its token.
signin() {
	if "$PY" -B scripts/test-signin.py --live --base "$BASE" --tools-file "$2" --run-protocol \
		--protocol-python "$PY" --protocol-args "--expect-version $VERSION" >"$WORK/$1-signin.txt" 2>&1; then
		check "$1/signin" yes "test-signin.py --live --run-protocol through the edge: $(tail -n 1 "$WORK/$1-signin.txt")"
	else
		check "$1/signin" no "test-signin.py --live --run-protocol through the edge: $(tail -n 1 "$WORK/$1-signin.txt")"
	fi
	indent "$WORK/$1-signin.txt"
}

# --- 1. build and start: full mode, no Garmin login -------------------------------
STARTED=yes
if dc build app >"$WORK/build.log" 2>&1; then
	check build yes "docker compose build app (compose.build.yaml's build: .; the Dockerfile's self-checks passed)"
else
	check build no "docker compose build failed; the end of its log:"
	tail -n 40 "$WORK/build.log"
	exit 1
fi
dc up -d --no-build app edge >"$WORK/up.log" 2>&1 || indent "$WORK/up.log"
detail=$(wait_up) && ok=yes || ok=no
check full/up "$ok" "$detail"
code=$(http_code -o "$WORK/readyz" "$BASE/readyz")
check full/readyz "$(yes_if test "$code" = 503)" "GET /readyz $code (want 503: no Garmin login)"

# The OAuth metadata names the PUBLIC_URL origin, not the app's inside address.
curl -s --max-time 10 "$BASE/.well-known/oauth-authorization-server" >"$WORK/as.json" || true
curl -s --max-time 10 "$BASE/.well-known/oauth-protected-resource/mcp" >"$WORK/pr.json" || true
got=$("$PY" -c 'import json, sys
a, p = (json.load(open(f)) for f in sys.argv[1:3])
print(a.get("issuer"), a.get("authorization_endpoint"), p.get("resource"), *p.get("authorization_servers", []))' \
	"$WORK/as.json" "$WORK/pr.json" 2>/dev/null || echo "unreadable")
want="$BASE $BASE/authorize $BASE/mcp $BASE"
check full/metadata "$(yes_if test "$got" = "$want")" "issuer, authorization_endpoint, resource, authorization_servers: $got (want $want)"
want="resource_metadata=\"$BASE/.well-known/oauth-protected-resource/mcp\""
code=$(http_code -D "$WORK/h401" -X POST "$BASE/mcp" -H 'Content-Type: application/json' \
	-H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"ping"}')
ok=no
[ "$code" = 401 ] && grep -i '^www-authenticate:' "$WORK/h401" | grep -qF "$want" && ok=yes
check full/no-token "$ok" "POST /mcp without a token $code (want 401 with $want)"
signin full config/enabled-tools.txt

# The caller's address: the edge replaces a planted CF-Connecting-IP, and the app
# ignores X-Real-IP and X-Client-IP from the caller. The probe path is unique, so
# its line in the app's access log is easy to find (Caddy keeps the path).
probe="/ci-edge-probe-$(openssl rand -hex 4)"
curl -s -o /dev/null -D "$WORK/hprobe" --max-time 10 -H 'CF-Connecting-IP: 198.51.100.7' \
	-H 'X-Real-IP: 198.51.100.8' -H 'X-Client-IP: 198.51.100.9' "$BASE$probe" || true
edge_ip=$(sed -n 's/^[Xx]-[Cc][Ii]-[Ee]dge-[Cc]lient-[Ii][Pp]: *\([^[:space:]]*\).*/\1/p' "$WORK/hprobe")
sleep 1
dc logs --no-color --no-log-prefix app >"$WORK/app.log" 2>&1 || true
seen=$(grep -F "\"uri\":\"$probe\"" "$WORK/app.log" | sed -n 's/.*"client_ip":"\([^"]*\)".*/\1/p' | head -n 1 || true)
ok=no
[ -n "$edge_ip" ] && [ "$seen" = "$edge_ip" ] && ok=yes
check full/client-ip "$ok" "planted CF-Connecting-IP, X-Real-IP, X-Client-IP; the app logged client_ip ${seen:-none} (want the edge's ${edge_ip:-none})"
# By design (Caddyfile): every peer that reaches app:8080 is trusted for
# CF-Connecting-IP, since no port is published and only the tunnel gets there.
# A peer on the Compose network that skips the edge can name any address.
probe2="/ci-direct-probe-$(openssl rand -hex 4)"
dc exec -T edge wget -q -O /dev/null --header 'CF-Connecting-IP: 198.51.100.10' "http://app:8080$probe2" \
	>/dev/null 2>&1 || true
sleep 1
dc logs --no-color --no-log-prefix app >"$WORK/app.log" 2>&1 || true
seen=$(grep -F "\"uri\":\"$probe2\"" "$WORK/app.log" | sed -n 's/.*"client_ip":"\([^"]*\)".*/\1/p' | head -n 1 || true)
check full/direct-peer "$(yes_if test "$seen" = 198.51.100.10)" \
	"a peer on the Compose network that skips the edge is trusted for CF-Connecting-IP (by design, no port is published): client_ip ${seen:-none}"
# shellcheck disable=SC2016 # a Go template, not a shell expansion
port=$(inspect '{{range $p, $b := .NetworkSettings.Ports}}{{range $b}}{{$p}}->{{.HostIp}}:{{.HostPort}} {{end}}{{end}}')
port=$(printf '%s' "$port" | sed 's/ *$//')
check full/no-port "$(yes_if test -z "$port")" "host ports published for app: ${port:-none} (only the test's edge publishes one)"
grep -F "launch: config" "$WORK/app.log" >"$WORK/config-lines.txt" || true
want="launch: config OK ($(tool_count config/enabled-tools.txt) read-only tools)"
check full/config "$(yes_if grep -qF "$want" "$WORK/app.log")" "the log says: $want"

# --- 2. compose.yaml's restart, health check, no-new-privileges and volume ------------
got=$(inspect '{{.HostConfig.RestartPolicy.Name}}|{{json .HostConfig.SecurityOpt}}|{{json .Config.Healthcheck.Test}}')
ok=no
case "$got" in unless-stopped\|*'"no-new-privileges:true"'*\|*'/healthz'*) ok=yes ;; esac
check settings/app "$ok" "restart policy, security options, health check: $got"
# Root in the start script only, with the capabilities compose.yaml lists (Docker may spell them CAP_...).
# shellcheck disable=SC2016 # a Go template, not a shell expansion
got=$(inspect '{{json .HostConfig.CapDrop}}|{{range .HostConfig.CapAdd}}{{.}} {{end}}' | sed 's/CAP_//g')
got="${got%%|*}|$(printf '%s' "${got#*|}" | tr ' ' '\n' | sed '/^$/d' | sort | tr '\n' ' ' | sed 's/ *$//')"
want='["ALL"]|CHOWN DAC_OVERRIDE FOWNER KILL NET_BIND_SERVICE SETGID SETUID'
check settings/app-caps "$(yes_if test "$got" = "$want")" "the app's dropped and added capabilities: $got (want $want)"
got=$(inspect '{{range .Mounts}}{{.Type}}:{{.Name}}:{{.Destination}} {{end}}' | sed 's/ *$//')
check settings/volume "$(yes_if test "$got" = "volume:${CP}_coach-data:/data")" "mounts: $got (want volume:${CP}_coach-data:/data)"
before=$(clients)
ok=no
[ "$before" != none ] && [ "$before" -ge 3 ] && ok=yes
check restart/signins "$ok" "/data/auth.sqlite holds $before OAuth clients after the sign-in (want 3 or more)"
dc stop --timeout 10 edge app >/dev/null 2>&1 || true
dc start app edge >"$WORK/start.log" 2>&1 || indent "$WORK/start.log"
detail=$(wait_up) && ok=yes || ok=no
after=$(clients)
[ "$after" = "$before" ] || ok=no
check restart/stop-start "$ok" "after docker compose stop and start: $detail; OAuth clients $after (want $before)"
# A crash: Caddy (PID 1) exits on SIGQUIT with status 2, and Docker restarts the container.
count=$(inspect '{{.RestartCount}}')
dc exec -T app sh -c 'kill -QUIT 1' >/dev/null 2>&1 || true
sleep 3
detail=$(wait_up) && ok=yes || ok=no
now=$(inspect '{{.RestartCount}}')
[ "$now" != "inspect failed" ] && [ "$count" != "inspect failed" ] && [ "$now" -gt "$count" ] || ok=no
after=$(clients)
[ "$after" = "$before" ] || ok=no
check restart/crash "$ok" "after PID 1 exited: restarts $count -> $now; $detail; OAuth clients $after (want $before)"
dc logs --no-color --no-log-prefix app edge >"$WORK/full.log" 2>&1 || true
check full/log-secrets "$(yes_if test "$(log_hits "$WORK/full.log")" = 0)" \
	"no secret value in $(wc -l <"$WORK/full.log" | tr -d ' ') log lines of app and edge"

# --- 3. key mode with a fake key: a new container on the same volume -----------------
write_env key
dc up -d --no-build --force-recreate app edge >"$WORK/up-key.log" 2>&1 || indent "$WORK/up-key.log"
detail=$(wait_up) && ok=yes || ok=no
check key/up "$ok" "recreated with GARMIN_AUTH=key: $detail"
after=$(clients)
check key/volume "$(yes_if test "$after" = "$before")" "the new container reads the same /data/auth.sqlite: OAuth clients $after (want $before)"
code=$(http_code "$BASE/readyz")
check key/readyz "$(yes_if test "$code" = 200)" "GET /readyz $code (want 200: key mode needs no Garmin login)"
# No way out: neither a name lookup nor a connection to an outside address works.
out=$(dc exec -T app python -c 'import socket
for target in (("connectapi.garmin.com", 443), ("1.1.1.1", 443)):
    try:
        socket.create_connection(target, timeout=3).close()
        print("reached", target[0])
    except OSError:
        pass' 2>&1 || echo "exec failed")
check key/no-network "$(yes_if test -z "$out")" "the app cannot reach connectapi.garmin.com or 1.1.1.1: ${out:-none reached}"
dc logs --no-color --no-log-prefix app >"$WORK/key-app.log" 2>&1 || true
want="launch: config OK ($(tool_count config/enabled-tools-key.txt) read-only tools, Garmin personal API key)"
check key/config "$(yes_if grep -qiF "$want" "$WORK/key-app.log")" "the log says: $want (any letter case)"
signin key config/enabled-tools-key.txt
dc logs --no-color --no-log-prefix app edge >"$WORK/key.log" 2>&1 || true
check key/log-secrets "$(yes_if test "$(log_hits "$WORK/key.log")" = 0)" \
	"no secret value (the fake key included) in $(wc -l <"$WORK/key.log" | tr -d ' ') log lines of app and edge"

# --- 4. HTTPS choice 2: compose.caddy.yaml's edge, Caddy's own CA ---------------------
# hcurl: curl to the test name on 127.0.0.1, checking the certificate against Caddy's local root.
hcurl() { curl -s --max-time 10 --resolve "$DOMAIN_HOST:$PORT:127.0.0.1" --cacert "$WORK/root.crt" "$@"; }
hcode() { hcurl -o /dev/null -w '%{http_code}' "$@" || true; }
edge_id() { dd ps -q edge 2>/dev/null; }
einspect() { docker inspect -f "$1" "$(edge_id)" 2>/dev/null || echo "inspect failed"; }
write_env full "$HTTPS_BASE"
dd up -d --no-build --force-recreate --remove-orphans app edge >"$WORK/up-domain.log" 2>&1 || indent "$WORK/up-domain.log"
health=none code=000
for i in $(seq 1 120); do
	health=$(inspect '{{.State.Health.Status}}')
	if [ ! -s "$WORK/root.crt" ]; then
		dd exec -T edge cat /data/caddy/pki/authorities/local/root.crt >"$WORK/root.crt" 2>/dev/null || : >"$WORK/root.crt"
	fi
	[ -s "$WORK/root.crt" ] && code=$(hcode "$HTTPS_BASE/healthz")
	[ "$health" = healthy ] && [ "$code" = 200 ] && break
	sleep 1
done
ok=no
[ "$health" = healthy ] && [ "$code" = 200 ] && ok=yes
check domain/up "$ok" \
	"app health $health, GET $HTTPS_BASE/healthz $code over HTTPS verified against Caddy's local root, after ${i}s"
hcurl -o /dev/null -D "$WORK/hhsts" "$HTTPS_BASE/healthz" || true
got=$(tr -d '\r' <"$WORK/hhsts" | sed -n 's/^[Ss]trict-[Tt]ransport-[Ss]ecurity: *//p')
check domain/hsts "$(yes_if test "$got" = "max-age=31536000")" "the edge's Strict-Transport-Security: ${got:-none} (want max-age=31536000)"
code=$(hcode "$HTTPS_BASE/readyz")
check domain/readyz "$(yes_if test "$code" = 503)" "GET /readyz $code (want 503: full mode, no Garmin login)"
hcurl "$HTTPS_BASE/.well-known/oauth-authorization-server" >"$WORK/as.json" || true
hcurl "$HTTPS_BASE/.well-known/oauth-protected-resource/mcp" >"$WORK/pr.json" || true
got=$("$PY" -c 'import json, sys
a, p = (json.load(open(f)) for f in sys.argv[1:3])
print(a.get("issuer"), a.get("authorization_endpoint"), p.get("resource"), *p.get("authorization_servers", []))' \
	"$WORK/as.json" "$WORK/pr.json" 2>/dev/null || echo "unreadable")
want="$HTTPS_BASE $HTTPS_BASE/authorize $HTTPS_BASE/mcp $HTTPS_BASE"
check domain/metadata "$(yes_if test "$got" = "$want")" "issuer, authorization_endpoint, resource, authorization_servers: $got (want $want)"
code=$(hcode -X POST "$HTTPS_BASE/mcp" -H 'Content-Type: application/json' \
	-H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"ping"}')
check domain/no-token "$(yes_if test "$code" = 401)" "POST /mcp without a token over HTTPS $code (want 401)"
# The sign-in end to end through the edge: Python's ssl and httpx read SSL_CERT_FILE.
if SSL_CERT_FILE="$WORK/root.crt" "$PY" -B scripts/test-signin.py --live --base "$HTTPS_BASE" \
	--tools-file config/enabled-tools.txt --run-protocol --protocol-python "$PY" \
	--protocol-args "--expect-version $VERSION" >"$WORK/domain-signin.txt" 2>&1; then ok=yes; else ok=no; fi
check domain/signin "$ok" "test-signin.py --live --run-protocol through the HTTPS edge: $(tail -n 1 "$WORK/domain-signin.txt")"
indent "$WORK/domain-signin.txt"
# The caller's address: the edge sets CF-Connecting-IP to the address it saw and drops the
# caller's X-Real-IP and X-Forwarded-For.
probe="/ci-domain-probe-$(openssl rand -hex 4)"
hcurl -o /dev/null -D "$WORK/hprobe4" -H 'CF-Connecting-IP: 198.51.100.17' -H 'X-Real-IP: 198.51.100.18' \
	-H 'X-Forwarded-For: 198.51.100.19' "$HTTPS_BASE$probe" || true
edge_ip=$(sed -n 's/^[Xx]-[Cc][Ii]-[Ee]dge-[Cc]lient-[Ii][Pp]: *\([^[:space:]]*\).*/\1/p' "$WORK/hprobe4")
sleep 1
dc logs --no-color --no-log-prefix app >"$WORK/domain-app.log" 2>&1 || true
seen=$(grep -F "\"uri\":\"$probe\"" "$WORK/domain-app.log" | sed -n 's/.*"client_ip":"\([^"]*\)".*/\1/p' | head -n 1 || true)
ok=no
case "$seen" in "" | 198.51.100.*) ;; *) [ "$seen" = "$edge_ip" ] && ok=yes ;; esac
check domain/client-ip "$ok" "planted CF-Connecting-IP, X-Real-IP, X-Forwarded-For; the app logged client_ip ${seen:-none} (want the edge's ${edge_ip:-none})"
# The edge's own settings, as Docker runs it.
got=$(einspect '{{.Config.Image}}|{{.HostConfig.RestartPolicy.Name}}|{{json .HostConfig.SecurityOpt}}|{{.HostConfig.ReadonlyRootfs}}|{{.HostConfig.LogConfig.Type}}')
want="$EDGE_IMAGE|unless-stopped|[\"no-new-privileges:true\"]|true|json-file"
check domain/edge-settings "$(yes_if test "$got" = "$want")" "image, restart policy, security options, read-only, log driver: $got"
# Root in the official image, with one capability: binding 80 and 443 (Docker may spell it CAP_...).
got=$(einspect '{{json .HostConfig.CapDrop}}|{{json .HostConfig.CapAdd}}' | sed 's/CAP_//g')
check domain/edge-caps "$(yes_if test "$got" = '["ALL"]|["NET_BIND_SERVICE"]')" "the edge's dropped and added capabilities: $got"
got=$(einspect '{{range .Mounts}}{{.Type}}:{{.Name}}:{{.Destination}}:{{.RW}} {{end}}' | tr ' ' '\n' | sed '/^$/d' | sort | tr '\n' ' ' | sed 's/ *$//')
want="volume:${CP}_edge-certs:/data:true volume:${CP}_edge-config:/etc/caddy-edge:false"
check domain/edge-volume "$(yes_if test "$got" = "$want")" "the edge's mounts: $got (want $want: no host file, never the app's coach-data)"
# R-1: edge-config copied the 600 test Caddyfile into its volume, readable by everyone, with
# one capability, no network and a read-only file system, and exited 0.
copier=$(dd ps --all -q edge-config 2>/dev/null)
got=$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}|{{json .HostConfig.CapDrop}}|{{json .HostConfig.CapAdd}}|{{.HostConfig.NetworkMode}}|{{.HostConfig.ReadonlyRootfs}}|{{json .HostConfig.SecurityOpt}}' "$copier" 2>/dev/null | sed 's/CAP_//g' || echo "inspect failed")
want='exited 0|["ALL"]|["DAC_OVERRIDE"]|none|true|["no-new-privileges:true"]'
check domain/edge-config "$(yes_if test "$got" = "$want")" "edge-config: state, capabilities, network, read-only, security options: $got (want $want)"
src=$("$PY" -c 'import os, sys; print(oct(os.stat(sys.argv[1]).st_mode & 0o777)[2:])' "$WORK/edge.Caddyfile")
copy=$(dd exec -T edge stat -c '%a %u' /etc/caddy-edge/Caddyfile 2>/dev/null || echo none)
check domain/edge-config-copy "$(yes_if test "$src|$copy" = "600|444 0")" "the test Caddyfile's mode $src, the edge's copy: $copy (want 600 and 444 0, root's)"
# N-7: port 80 (not published by the test) answers the http->https redirect with no banner.
dd exec -T edge wget -S -T 5 -O /dev/null --header "Host: $DOMAIN_HOST" "http://127.0.0.1/ci-port80?x=1" >"$WORK/h80" 2>&1 || true
status=$(tr -d '\r' <"$WORK/h80" | sed -n 's/^ *HTTP\/1\.1 \([0-9]*\).*/\1/p' | head -n 1)
loc=$(tr -d '\r' <"$WORK/h80" | sed -n 's/^ *[Ll]ocation: *//p' | head -n 1)
banners=$(grep -ciE '^ *(server|via):' "$WORK/h80" || true)
want="308|https://$DOMAIN_HOST/ci-port80?x=1|0"
check domain/edge-http-redirect "$(yes_if test "$status|$loc|$banners" = "$want")" "port 80: ${status:-none} to ${loc:-none} with $banners banner header(s) (want $want)"
# shellcheck disable=SC2016 # a Go template, not a shell expansion
port=$(einspect '{{range $p, $b := .NetworkSettings.Ports}}{{range $b}}{{$p}}->{{.HostIp}}:{{.HostPort}} {{end}}{{end}}' | sed 's/ *$//')
check domain/edge-port "$(yes_if test "$port" = "443/tcp->127.0.0.1:$PORT")" "the edge publishes $port (the test maps only 443, on 127.0.0.1)"
# shellcheck disable=SC2016 # a Go template, not a shell expansion
port=$(inspect '{{range $p, $b := .NetworkSettings.Ports}}{{range $b}}{{$p}}->{{.HostIp}}:{{.HostPort}} {{end}}{{end}}' | sed 's/ *$//')
check domain/app-no-port "$(yes_if test -z "$port")" "host ports published for app: ${port:-none}"
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$(edge_id)" >"$WORK/edge-env.txt" 2>/dev/null || echo "inspect failed" >"$WORK/edge-env.txt"
leaked=$(grep -E -c '^(OWNER_SECRET|MCP_BEARER_TOKEN|GARMIN_[A-Z_]*|PUBLIC_URL|REPORT_TZ|COMPOSE_FILE)=' "$WORK/edge-env.txt" || true)
ok=no
[ "$leaked" = 0 ] && [ "$(log_hits "$WORK/edge-env.txt")" = 0 ] && grep -qx "DOMAIN=$DOMAIN_HOST" "$WORK/edge-env.txt" && ok=yes
check domain/edge-env "$ok" "the edge's environment has DOMAIN and none of the app's settings or secrets ($leaked of .env's names)"
left=$(dd ps --all -q tunnel 2>/dev/null | wc -l | tr -d ' ')
check domain/no-tunnel "$(yes_if test "$left" = 0)" "tunnel containers in this mode: $left (want 0: compose.caddy.yaml turns it off)"
dd logs --no-color --no-log-prefix app edge >"$WORK/domain.log" 2>&1 || true
want="launch: config OK ($(tool_count config/enabled-tools.txt) read-only tools)"
check domain/config "$(yes_if grep -qF "$want" "$WORK/domain.log")" "with COMPOSE_FILE, DOMAIN and ACME_EMAIL in its .env the log says: $want"
check domain/log-secrets "$(yes_if test "$(log_hits "$WORK/domain.log")" = 0)" \
	"no secret value in $(wc -l <"$WORK/domain.log" | tr -d ' ') log lines of app and edge"
# The app down while the edge is up (a restart, an upgrade): the edge answers 502 with no banner,
# and its error route keeps the request out of its log: neither the query string nor a header.
planted="ci-planted-$(openssl rand -hex 6)"
dd stop --timeout 10 app >/dev/null 2>&1 || true
code=$(hcurl -o /dev/null -D "$WORK/h502" -w '%{http_code}' -H "X-Api-Key: $planted-header" \
	"$HTTPS_BASE/consent?req=$planted-query" || true)
sleep 1
dd logs --no-color --no-log-prefix edge >"$WORK/edge-down.log" 2>&1 || true
hits=$(grep -cF "$planted" "$WORK/edge-down.log" || true)
banners=$(grep -ciE '^(server|via):' "$WORK/h502" || true)
ok=no
[ "$code" = 502 ] && [ "$hits" = 0 ] && [ "$banners" = 0 ] && ok=yes
check domain/edge-app-down "$ok" \
	"app stopped: the edge answered $code with $banners banner header(s); the planted query string and header in $hits edge log line(s) (want 502, 0, 0)"

# --- 5. clean up, and prove it --------------------------------------------------------
dd down --volumes --rmi local --remove-orphans --timeout 10 >/dev/null 2>&1 || true
dc down --volumes --rmi local --remove-orphans --timeout 10 >/dev/null 2>&1 || true
STARTED=no
left=$(docker ps -aq --filter "label=com.docker.compose.project=$CP" | wc -l | tr -d ' ')
vols=$(docker volume ls -q --filter "label=com.docker.compose.project=$CP" | wc -l | tr -d ' ')
nets=$(docker network ls -q --filter "label=com.docker.compose.project=$CP" | wc -l | tr -d ' ')
imgs=$(docker images -q --filter "label=com.docker.compose.project=$CP" | wc -l | tr -d ' ')
check down "$(yes_if test "$left$vols$nets$imgs" = 0000)" \
	"docker compose down --volumes --rmi local left $left containers, $vols volumes, $nets networks, $imgs images (want 0 each)"

# --- 6. history search and training plans: compose.history.yaml, full mode -------------
# history_hits FILE: lines of FILE that hold any secret value of this run, the database ones included.
history_hits() {
	grep -cF -e "$OWNER_SECRET" -e "$MCP_BEARER_TOKEN" -e "$POSTGRES_PASSWORD" -e "$HISTORY_TOKEN_KEY" "$1" || true
}
# hid SERVICE: the container id of a leg 5 service. hinspect SERVICE FORMAT: docker inspect of it.
hid() { dh ps -q "$1" 2>/dev/null; }
hinspect() { docker inspect -f "$2" "$(hid "$1")" 2>/dev/null || echo "inspect failed"; }
psql_h() { dh exec -T db psql -U coach -d coach -Atc "$1" 2>/dev/null || echo none; }
hlog() { dh logs --no-color --no-log-prefix "$@" 2>&1 || true; }
write_env full "" history
# Compose's own variables for leg 5: compose.history.yaml reads these from .env on a real server.
cp "$WORK/compose-vars.env" "$WORK/history-vars.env"
printf 'POSTGRES_PASSWORD=%s\nHISTORY_TOKEN_KEY=%s\nGARMIN_AUTH=full\nREPORT_TZ=UTC\n' "$POSTGRES_PASSWORD" \
	"$HISTORY_TOKEN_KEY" >>"$WORK/history-vars.env"
# The tools Claude should see: the read-only list, history search's two and the plan's three (ext/launch.py).
{
	cat config/enabled-tools.txt
	printf '%s\n' find_similar_weeks search_history plan_assess plan_get plan_preview
} >"$WORK/history-tools.txt"
dh config --quiet 2>"$WORK/config.txt" || {
	indent "$WORK/config.txt"
	fatal "docker compose cannot read compose.yaml with $OVERRIDE, compose.history.yaml and $HISTORY_OVERRIDE"
}
STARTED_H=yes
if dh build app worker scheduler >"$WORK/build-history.log" 2>&1; then
	check history/build yes "docker compose build with compose.history-build.yaml (HISTORY=1; the history self-checks passed)"
else
	check history/build no "docker compose build with compose.history-build.yaml failed; the end of its log:"
	tail -n 40 "$WORK/build-history.log"
	exit 1
fi
# hwait_up: the app healthy and /healthz 200 through the edge (leg 5's project).
hwait_up() {
	local i health=none code=000
	for i in $(seq 1 180); do
		health=$(hinspect app '{{.State.Health.Status}}')
		code=$(http_code "$BASE/healthz")
		[ "$health" = healthy ] && [ "$code" = 200 ] && break
		sleep 1
	done
	echo "app health $health, GET /healthz through the edge $code after ${i}s"
	[ "$health" = healthy ] && [ "$code" = 200 ]
}
dh up -d --no-build app edge worker scheduler >"$WORK/up-history.log" 2>&1 || indent "$WORK/up-history.log"
detail=$(hwait_up) && ok=yes || ok=no
check history/up "$ok" "app, db, worker, scheduler and the test edge: $detail"
got=$(hinspect db '{{.State.Health.Status}}')
check history/db-healthy "$(yes_if test "$got" = healthy)" "db health: $got (compose.history.yaml's pg_isready check)"
code=$(http_code "$BASE/readyz")
check history/readyz "$(yes_if test "$code" = 503)" "GET /readyz $code (want 503: full mode, no Garmin login; the database does not change it)"
hlog app >"$WORK/history-app.log"
want="launch: config OK ($(($(tool_count config/enabled-tools.txt) + 5)) read-only tools; history search on, plan tools on)"
check history/config "$(yes_if grep -qF "$want" "$WORK/history-app.log")" "the log says: $want"
if "$PY" -B scripts/test-signin.py --live --base "$BASE" --tools-file "$WORK/history-tools.txt" --run-protocol \
	--protocol-python "$PY" --protocol-args "--expect-version $VERSION" >"$WORK/history-signin.txt" 2>&1; then ok=yes; else ok=no; fi
check history/signin "$ok" "test-signin.py --live --run-protocol, the tool list with search_history, find_similar_weeks and the plan tools: $(tail -n 1 "$WORK/history-signin.txt")"
indent "$WORK/history-signin.txt"

# No port on db, worker or scheduler; db only on the internal network, which the edge does not join.
for s in db worker scheduler; do
	# shellcheck disable=SC2016 # a Go template, not a shell expansion
	port=$(hinspect "$s" '{{range $p, $b := .NetworkSettings.Ports}}{{range $b}}{{$p}}->{{.HostIp}}:{{.HostPort}} {{end}}{{end}}' | sed 's/ *$//')
	check "history/$s-no-port" "$(yes_if test -z "$port")" "host ports published for $s: ${port:-none}"
done
# shellcheck disable=SC2016
got=$(hinspect db '{{range $n, $v := .NetworkSettings.Networks}}{{$n}} {{end}}' | sed 's/ *$//')
# shellcheck disable=SC2016
edge_nets=$(hinspect edge '{{range $n, $v := .NetworkSettings.Networks}}{{$n}} {{end}}')
internal=$(docker network inspect -f '{{.Internal}}' "${CPH}_history" 2>/dev/null || echo unknown)
ok=no
[ "$got" = "${CPH}_history" ] && [ "$internal" = true ] && case " $edge_nets " in *" ${CPH}_history "*) false ;; *) true ;; esac && ok=yes
check history/db-network "$ok" "db's networks: $got (want ${CPH}_history only, internal: $internal); the edge's: $(printf '%s' "$edge_nets" | sed 's/ *$//')"
out=$(dh exec -T scheduler python -c 'import socket
for target in (("connectapi.garmin.com", 443), ("1.1.1.1", 443)):
    try:
        socket.create_connection(target, timeout=3).close()
        print("reached", target[0])
    except OSError:
        pass' 2>&1 || echo "exec failed")
check history/scheduler-no-network "$(yes_if test -z "$out")" "the scheduler (compose.history.yaml's internal network only) reaches nothing outside: ${out:-none reached}"

# The worker started and connected to the database; the scheduler ran once at start, and a forced
# run works too. The jobs it queued are counted below (history.jobs).
for i in $(seq 1 60); do
	hlog worker scheduler >"$WORK/history-jobs.log"
	grep -q 'worker: on,' "$WORK/history-jobs.log" && grep -q 'enqueue: [0-9]* job(s) planned' "$WORK/history-jobs.log" && break
	sleep 1
done
got=$(grep -o 'worker: on, [0-9]* thread(s)' "$WORK/history-jobs.log" | head -n 1 || true)
check history/worker "$(yes_if test -n "$got")" "the worker's log says: ${got:-nothing yet} (it connected to the database)"
got=$(grep -o 'enqueue: [0-9]* job(s) planned, [0-9]* new' "$WORK/history-jobs.log" | head -n 1 || true)
check history/scheduler-start "$(yes_if test -n "$got")" "the scheduler's run at start: ${got:-no run}"
ok=no
if dh exec -T scheduler /entrypoint.sh >"$WORK/history-force.txt" 2>&1; then
	grep -q 'enqueue: [0-9]* job(s) planned, [0-9]* new' "$WORK/history-force.txt" && ok=yes
fi
# How many are new depends on what the worker finished meanwhile; the queue never holds a key twice.
check history/scheduler-forced "$ok" "docker compose exec scheduler /entrypoint.sh exits 0: $(grep -o 'enqueue: [0-9]* job(s) planned, [0-9]* new' "$WORK/history-force.txt" || echo 'no run')"
[ "$ok" = yes ] || indent "$WORK/history-force.txt"
versions=$(find ext/history_sql -name '[0-9]*.sql' | sed 's#.*/0*\([0-9][0-9]*\)_.*#\1#' | sort -n | paste -sd, -)
got_v=$(psql_h "select string_agg(version::text, ',' order by version) from history.schema_migrations")
jobs=$(psql_h "select count(*) from history.jobs")
ok=no
[ "$got_v" = "$versions" ] && [ "$jobs" != none ] && [ "$jobs" -gt 0 ] && ok=yes
check history/tables "$ok" "history.schema_migrations: $got_v (want $versions); history.jobs: $jobs rows (want some)"

# What each service gets: the worker and the scheduler none of the app's own settings; Caddy (the app's
# PID 1) neither the database password nor the URL.
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$(hid worker)" "$(hid scheduler)" >"$WORK/history-env.txt" 2>/dev/null || echo "inspect failed" >"$WORK/history-env.txt"
leaked=$(grep -E -c '^(OWNER_SECRET|MCP_BEARER_TOKEN|PUBLIC_URL|PLAN_TOOLS)=' "$WORK/history-env.txt" || true)
# The image's own GARMIN_MCP_* and GARMIN_KEY_TOKEN_CACHE defaults are no settings of .env.
garmin=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$(hid scheduler)" 2>/dev/null | grep -E -c '^(GARMIN_AUTH|GARMIN_PERSONAL_API_KEY|HISTORY_TOKEN_KEY)=' || true)
check history/service-env "$(yes_if test "$leaked$garmin" = 00)" "the worker and the scheduler get $leaked of the app's own settings; the scheduler $garmin of GARMIN_AUTH, GARMIN_PERSONAL_API_KEY, HISTORY_TOKEN_KEY (want 0 and 0)"
# Caddy's /proc/1/environ cannot be read from inside (setpriv, no-new-privileges), so this reads the
# app container's environment and keeps only the names entrypoint.sh hands Caddy on its `exec env -i` line
# (security review S11). The overlay empties POSTGRES_PASSWORD for the app, and it is not one of those names
# (with history off, .env still holds it and no overlay empties it).
kept_names=$(sed -n 's/^exec env -i \(.*\) setpriv .*/\1/p' entrypoint.sh | grep -o '[A-Z_][A-Z0-9_]*=' | tr -d = | sort -u | paste -sd'|' - || true)
hinspect app '{{range .Config.Env}}{{println .}}{{end}}' >"$WORK/history-app-env.txt"
grep -E "^($kept_names)=" "$WORK/history-app-env.txt" >"$WORK/history-caddy-env.txt" || true
ok=no
[ -n "$kept_names" ] && [ "$(history_hits "$WORK/history-caddy-env.txt")" = 0 ] &&
	grep -qx 'POSTGRES_PASSWORD=' "$WORK/history-app-env.txt" && ! grep -q '^POSTGRES_PASSWORD=' "$WORK/history-caddy-env.txt" &&
	grep -q '^PORT=' "$WORK/history-caddy-env.txt" && ok=yes
check history/caddy-env "$ok" "what Caddy (the app's PID 1) gets, the app's environment cut to the names entrypoint.sh's env -i line keeps (${kept_names:-none found}), holds no secret value and no POSTGRES_PASSWORD; the app's POSTGRES_PASSWORD is empty"

# A down and up (the containers go, the volumes stay) keeps the data.
dh down --timeout 10 >/dev/null 2>&1 || true
dh up -d --no-build app edge worker scheduler >"$WORK/up-history2.log" 2>&1 || indent "$WORK/up-history2.log"
detail=$(hwait_up) && ok=yes || ok=no
after_v=$(psql_h "select string_agg(version::text, ',' order by version) from history.schema_migrations")
after_jobs=$(psql_h "select count(*) from history.jobs")
[ "$after_v" = "$versions" ] && [ "$after_jobs" != none ] && [ "$after_jobs" -ge "$jobs" ] || ok=no
check history/keeps-data "$ok" "after docker compose down and up: $detail; migrations $after_v, history.jobs $after_jobs rows (want $jobs or more)"

hlog >"$WORK/history.log"
check history/log-secrets "$(yes_if test "$(history_hits "$WORK/history.log")" = 0)" \
	"no secret value (the database password and HISTORY_TOKEN_KEY included) in $(wc -l <"$WORK/history.log" | tr -d ' ') log lines of every service"
hlog worker scheduler >"$WORK/history-jobs.log"
n=$(grep -c 'Traceback' "$WORK/history-jobs.log" || true)
check history/no-traceback "$(yes_if test "$n" = 0)" "$n Traceback lines in the worker's and the scheduler's logs (want 0)"
[ "$n" = 0 ] || grep -B2 -A8 'Traceback' "$WORK/history-jobs.log" | head -n 30 | sed 's/^/      /'

dh down --volumes --rmi local --remove-orphans --timeout 10 >/dev/null 2>&1 || true
STARTED_H=no
left=$(docker ps -aq --filter "label=com.docker.compose.project=$CPH" | wc -l | tr -d ' ')
vols=$(docker volume ls -q --filter "label=com.docker.compose.project=$CPH" | wc -l | tr -d ' ')
nets=$(docker network ls -q --filter "label=com.docker.compose.project=$CPH" | wc -l | tr -d ' ')
imgs=$(docker images -q --filter "label=com.docker.compose.project=$CPH" | wc -l | tr -d ' ')
check history/down "$(yes_if test "$left$vols$nets$imgs" = 0000)" \
	"docker compose down --volumes --rmi local left $left containers, $vols volumes, $nets networks, $imgs images (want 0 each)"

# --- 7. upgrade: the previous release's compose setup, then this checkout's -----------
# The previous release is the newest one in CHANGELOG.md whose tag is not this commit and whose image is in
# config/image-digests.txt (1.2.5 published none). Its compose.yaml and
# test edge come from its tag and start the image it published (a pull: seconds, where a build takes minutes)
# in a project of its own. Then this checkout's files take the same project over, as scripts/setup.sh
# --upgrade does (git checkout, docker compose up -d): the app must come up healthy on the volume the old
# release wrote, keep what was there, own a file the old release's root left, and sign in. A release before
# 1.2.2 published no image and built from its checkout: the leg then says SKIP and checks nothing, since
# building old source would double this test's time. COMPOSE_TEST_UPGRADE: "require" (CI) fails when no
# previous release can be read; "off" skips the leg; not set, it skips with a line saying why.
PREV=""
prev_image=""
upgrade_skip=""
if [ "${COMPOSE_TEST_UPGRADE:-}" = off ]; then
	upgrade_skip="COMPOSE_TEST_UPGRADE=off"
else
	head_commit=$(git rev-parse HEAD 2>/dev/null || true)
	for v in $(sed -n 's/^## \[\([0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\)\].*/\1/p' CHANGELOG.md | head -n 3); do
		git rev-parse -q --verify "refs/tags/v$v^{commit}" >/dev/null 2>&1 ||
			git fetch --quiet --depth=1 origin "refs/tags/v$v:refs/tags/v$v" >/dev/null 2>&1 || continue
		[ "$(git rev-parse "refs/tags/v$v^{commit}" 2>/dev/null)" != "$head_commit" ] || continue
		# A release whose images were never published (1.2.5: GHCR refused the push) has no line in
		# config/image-digests.txt: the upgrade starts from the newest release that has one.
		if ! grep -q "^ghcr\.io/ivgenich/coach-mcp-for-garmin:$v@sha256:" config/image-digests.txt 2>/dev/null; then
			echo "NOTE  upgrade: v$v has no image in config/image-digests.txt (never published): trying the release before it"
			continue
		fi
		PREV=$v
		break
	done
	mkdir -p "$WORK/prev"
	if [ -z "$PREV" ]; then
		upgrade_skip="no release tag of CHANGELOG.md's newest versions is in this clone or on origin"
		[ "${COMPOSE_TEST_UPGRADE:-}" != require ] || check upgrade/previous no "$upgrade_skip"
	elif ! git archive "v$PREV" compose.yaml 2>/dev/null | tar -x -C "$WORK/prev" 2>/dev/null; then
		upgrade_skip="v$PREV has no compose.yaml"
	else
		# shellcheck disable=SC2016 # compose.yaml's own ${COACH_IMAGE:-...}, not a shell expansion
		prev_image=$(sed -n 's/.*\${COACH_IMAGE:-\([^}]*\)}.*/\1/p' "$WORK/prev/compose.yaml" | head -n 1 || true)
		if [ -z "$prev_image" ]; then
			upgrade_skip="v$PREV published no image (it built from its checkout)"
		elif ! git archive "v$PREV" "$OVERRIDE" scripts/tests/compose-edge.Caddyfile 2>/dev/null | tar -x -C "$WORK/prev" 2>/dev/null; then
			upgrade_skip="v$PREV has no $OVERRIDE"
		fi
	fi
fi
if [ -n "$upgrade_skip" ]; then
	echo "SKIP  upgrade: $upgrade_skip"
else
	du_old() { docker compose -p "$CPU" --project-directory "$WORK/prev" --env-file "$WORK/compose-vars.env" \
		-f "$WORK/prev/compose.yaml" -f "$WORK/prev/$OVERRIDE" "$@"; }
	uid_app() { docker ps -q --filter "label=com.docker.compose.project=$CPU" --filter "label=com.docker.compose.service=app" | head -n 1; }
	uinspect() { docker inspect -f "$1" "$(uid_app)" 2>/dev/null || echo "inspect failed"; }
	uwait_up() {
		local i health=none code=000
		for i in $(seq 1 150); do
			health=$(uinspect '{{.State.Health.Status}}')
			code=$(http_code "$BASE/healthz")
			[ "$health" = healthy ] && [ "$code" = 200 ] && break
			sleep 1
		done
		echo "app health $health, GET /healthz through the edge $code after ${i}s"
		[ "$health" = healthy ] && [ "$code" = 200 ]
	}
	uclients() {
		docker exec "$(uid_app)" python -c 'import sqlite3
print(sqlite3.connect("file:/data/auth.sqlite?mode=ro", uri=True).execute("select count(*) from clients").fetchone()[0])' \
			2>/dev/null || echo none
	}
	write_env full
	# An image that was here before the test (a maintainer's own server) stays; one the test pulled goes.
	if docker image inspect "$prev_image" >/dev/null 2>&1; then prev_here=yes; else prev_here=no; fi
	STARTED_U=yes
	du_old up -d app edge >"$WORK/up-old.log" 2>&1 || indent "$WORK/up-old.log"
	detail=$(uwait_up) && ok=yes || ok=no
	got=$(uinspect '{{.Config.Image}}')
	[ "$got" = "$prev_image" ] || ok=no
	check upgrade/old-up "$ok" "v$PREV's compose.yaml with its published image $got: $detail"
	# What an upgrade must keep: sign-ins (this checkout's sign-in test against the old server only fills
	# the table: its result is the old release's business), a file of app's, and a file root wrote, as a
	# Garmin login over docker compose exec does.
	"$PY" -B scripts/test-signin.py --live --base "$BASE" >"$WORK/upgrade-old-signin.txt" 2>&1 || true
	docker exec --user app "$(uid_app)" sh -c 'echo kept >/data/ci-upgrade-app' >/dev/null 2>&1 || true
	docker exec "$(uid_app)" sh -c 'echo kept >/data/ci-upgrade-root' >/dev/null 2>&1 || true
	before=$(uclients)
	if du_new build app >"$WORK/build-upgrade.log" 2>&1; then
		du_new up -d --no-build app edge >"$WORK/up-new.log" 2>&1 || indent "$WORK/up-new.log"
	else
		tail -n 40 "$WORK/build-upgrade.log"
	fi
	detail=$(uwait_up) && ok=yes || ok=no
	got=$(uinspect '{{.Config.Image}}')
	[ "$got" != "$prev_image" ] && [ "$got" != "inspect failed" ] || ok=no
	check upgrade/new-up "$ok" "this checkout's compose files on the same project and volume (image $got): $detail"
	after=$(uclients)
	ok=no
	[ "$before" != none ] && [ "$after" = "$before" ] && ok=yes
	check upgrade/signins "$ok" "/data/auth.sqlite holds $after OAuth clients after the upgrade (want $before, as before it)"
	got=$(docker exec "$(uid_app)" sh -c 'cat /data/ci-upgrade-app /data/ci-upgrade-root; stat -c %U /data/ci-upgrade-app /data/ci-upgrade-root' 2>&1 | tr '\n' ' ' | sed 's/ *$//' || true)
	check upgrade/files "$(yes_if test "$got" = "kept kept app app")" "the two files written before the upgrade, and their owners: $got (want kept kept app app: the start gave app root's file)"
	signin upgrade config/enabled-tools.txt
	du_new logs --no-color >"$WORK/upgrade.log" 2>&1 || true
	check upgrade/log-secrets "$(yes_if test "$(log_hits "$WORK/upgrade.log")" = 0)" \
		"no secret value in $(wc -l <"$WORK/upgrade.log" | tr -d ' ') log lines after the upgrade"
	du_new down --volumes --rmi local --remove-orphans --timeout 10 >/dev/null 2>&1 || true
	[ "$prev_here" = yes ] || docker image rm "$prev_image" >/dev/null 2>&1 || true
	STARTED_U=no
	left=$(docker ps -aq --filter "label=com.docker.compose.project=$CPU" | wc -l | tr -d ' ')
	vols=$(docker volume ls -q --filter "label=com.docker.compose.project=$CPU" | wc -l | tr -d ' ')
	check upgrade/down "$(yes_if test "$left$vols" = 00)" "docker compose down --volumes left $left containers, $vols volumes (want 0 each)"
fi

if [ ${#FAILED[@]} -ne 0 ]; then
	echo "ci-compose: $((CHECKS - ${#FAILED[@]}))/$CHECKS checks passed; FAILED: ${FAILED[*]}"
	exit 1
fi
echo "ci-compose: $CHECKS/$CHECKS checks passed"
