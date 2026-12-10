# garmin-mcp (github.com/Taxuspt/garmin_mcp) over Streamable HTTP on
# 127.0.0.1:8000, behind Caddy on Railway's $PORT. Caddy is only the edge and
# holds no secret: the Python server does the sign-in itself (OAuth 2.1 for the
# Claude apps, or the optional static bearer header MCP_BEARER_TOKEN).

# Base images pinned by tag and by the digest of the tag's multi-platform
# index, so a re-pushed tag cannot change the build. Dependabot bumps both;
# by hand: `docker buildx imagetools inspect caddy:<tag>` prints the digest.
# Caddy release binary (static Go build) from the official image.
FROM caddy:2.11.9@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b AS caddy

FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# Debian fixed openssl in trixie-security (3.5.10-1~deb13u1, DSA-6682-1: nine High
# advisories) and glibc (2.41-12+deb13u6: CVE-2026-84243 and CVE-2026-136270, both
# High) before the python image above was rebuilt: it still has openssl
# 3.5.9-1~deb13u1 and glibc 2.41-12+deb13u5. Python's ssl module uses libssl for the
# HTTPS calls to Garmin, and every process links libc. So the packages of those two
# the base image has (openssl's three, glibc's libc6 and libc-bin) are installed
# again, each at exactly its fixed version, from the security suite its apt sources
# already list; nothing else is installed or upgraded. Drop a package's pins once the
# python digest moves to an image that has its fixed version or later (apt refuses
# to downgrade, so a newer base fails the build here): scripts/ci-checks.py pin-drift
# fails as soon as the digest moves, as a reminder (DEBIAN_PINS_BASE;
# docs/maintenance.md, "Image scan findings"). trixie-security lists only the newest
# version of a package: after Debian's next update of one of them its exact version
# is gone from it and the build fails here, so move that package's pins to the new
# version (or drop them if the base has it).
RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        libc-bin=2.41-12+deb13u6 \
        libc6=2.41-12+deb13u6 \
        libssl3t64=3.5.10-1~deb13u1 \
        openssl=3.5.10-1~deb13u1 \
        openssl-provider-legacy=3.5.10-1~deb13u1 \
    && rm -rf /var/lib/apt/lists/*

# Install from GitHub, not PyPI: the PyPI name "garmin-mcp" belongs to an
# unrelated project (Tyler-Irving/garmin-mcp), and upstream's only tag, 0.1.0
# (2026-05-08), predates the streamable-http transport and /healthz + /readyz.
# Pinned to the main commit of 2026-10-20; the tarball needs no git in the image.
# Upstream caps mcp<2, but only mcp 2.x serves protocol 2026-07-28, so
# garmin-mcp goes in with --no-deps and its dependencies (the list below is
# upstream's pyproject at this commit, except mcp and garminconnect:
# constraints.txt says why each differs) go in beside mcp==2.3.0, every package
# pinned by constraints.txt and installed by hash from
# config/requirements-core.txt. The last step re-reads that list against
# constraints.txt with no package index: it installs nothing, and fails the
# build if the hashed file misses a package. ext/mcp2_compat.py adapts mcp 2.x
# to the FastMCP API upstream calls. Two packages are built from source: the
# upstream tarball (hatchling) and fitparse's sdist (setuptools). Their build
# backends come first, by hash, from config/requirements-build.txt, and both
# builds run with --no-build-isolation, so pip fetches nothing unhashed; the
# backends are uninstalled again before the re-check. The upstream tarball is
# pinned by commit and by the SHA-256 of GitHub's archive of that commit, so pip
# refuses other bytes. Every pip install here says --require-hashes, the
# upstream one and the offline re-check too (pip takes the URL's #sha256= as
# the hash, and the re-check installs nothing), so a missing hash stops the
# build, and OpenSSF Scorecard sees each install pinned. An empty
# GARMIN_MCP_SHA256 (`--build-arg GARMIN_MCP_SHA256=`, or an empty Railway
# service variable of that name, which Railway passes as a build argument)
# would leave `#sha256=` in the URL: without --require-hashes pip would then
# check nothing. The RUN still stops first unless the value is exactly 64
# lowercase hex characters (`${X##*[!0-9a-f]*}` is empty when X has any other
# character), with a clear message. scripts/ci-checks.py requires that guard
# and the flag. Bump GARMIN_MCP_REF, GARMIN_MCP_SHA256 (`curl -sSL <the archive URL> |
# shasum -a 256`), the list, constraints.txt, config/requirements-core.txt and
# (when upstream's build-system changes) config/requirements-build.txt together;
# scripts/lock.sh rewrites the hashed files from the list and constraints.txt.
# The local install's package carries a copy of the same commit
# (scripts/vendor-upstream.py rewrites vendor/ from these two values).
ARG GARMIN_MCP_REF=a2ca5fcac34524b83814fe2fcf3d479f8a75983f
ARG GARMIN_MCP_SHA256=f4e9d7008da77ee400e3badfbd4a61c6820c5409a2dcd4d830620ed97fb00888

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY constraints.txt /tmp/constraints.txt
COPY config/requirements-build.txt /tmp/requirements-build.txt
COPY config/requirements-core.txt /tmp/requirements-core.txt
COPY config/garmin-key-client.txt /tmp/garmin-key-client.txt
RUN if [ "${#GARMIN_MCP_SHA256}" -ne 64 ] || [ -z "${GARMIN_MCP_SHA256##*[!0-9a-f]*}" ]; then \
        echo "GARMIN_MCP_SHA256 must be the upstream archive's SHA-256, 64 lowercase hex characters" >&2; \
        exit 1; \
    fi \
    && pip install --require-hashes --no-deps -r /tmp/requirements-build.txt \
    && pip install --require-hashes --no-deps --no-build-isolation \
        "garmin-mcp @ https://github.com/Taxuspt/garmin_mcp/archive/${GARMIN_MCP_REF}.tar.gz#sha256=${GARMIN_MCP_SHA256}" \
    && pip install --require-hashes --no-deps --no-build-isolation -r /tmp/requirements-core.txt \
    && pip install --require-hashes --no-deps -r /tmp/garmin-key-client.txt \
    && pip uninstall --yes -r /tmp/requirements-build.txt \
    && export PIP_NO_INDEX=1 \
    && pip install -c /tmp/constraints.txt --require-hashes \
        "python-dotenv==1.2.2" \
        "garminconnect==0.3.22" \
        "requests==2.33.0" \
        "fitparse>=1.2.0" \
        "mcp==2.3.0"

# The optional features' packages (ext/feature_config.py; both features are
# off until their variable is set). Tracing (TRACING=on, docs/tracing.md): the
# OpenTelemetry SDK and OTLP exporter, small, always installed so the switch
# needs no rebuild. History search (HISTORY_SEARCH=on, docs/history-search.md):
# LangChain, Postgres and the local embedding model's runtime, about 140 MB,
# installed only with the build argument HISTORY=1 (on Railway: the service
# variable HISTORY=1, which Railway passes as a build argument). Both files are
# the whole dependency closure with hashes, so --no-deps installs exactly them.
ARG HISTORY=0
COPY config/requirements-telemetry.txt /tmp/requirements-telemetry.txt
COPY config/requirements-history.txt /tmp/requirements-history.txt
RUN pip install --require-hashes --no-deps -r /tmp/requirements-telemetry.txt \
    && if [ "$HISTORY" = 1 ]; then pip install --require-hashes --no-deps -r /tmp/requirements-history.txt; fi

# pip was the build's tool: nothing in the running image installs a package,
# and no advisory check covers pip itself (CI audits constraints.txt and the
# feature files, which is every package left after this step; the smoke test
# lists the image's packages and fails if pip, setuptools or wheel is among
# them). ensurepip's bundled copy goes too, so `python -m ensurepip` cannot
# bring it back. `python -m pip`, not `pip`: scripts/ci-checks.py install-full
# replays the Dockerfile's `pip` steps in CI's venv, which keeps its pip.
RUN python -m pip uninstall --yes pip setuptools wheel \
    && rm -rf "$(python -c 'import sysconfig; print(sysconfig.get_paths()["stdlib"])')/ensurepip" \
    && if python -c 'import pip' 2>/dev/null; then echo "pip is still installed" >&2; exit 1; fi

COPY --from=caddy /usr/bin/caddy /usr/bin/caddy
# The official caddy image ships the binary without its license: the text is
# vendored from the caddy tag above (licenses/caddy/LICENSE; NOTICE names it).
COPY licenses/caddy/LICENSE /usr/share/licenses/caddy/LICENSE

# Two unprivileged users: app runs the Python server (and the history worker),
# caddy runs Caddy. entrypoint.sh starts as root only to give app the /data
# volume (a volume made before this change holds root's files) and then starts
# each program as its user with setpriv (util-linux, in the base image), so
# Caddy cannot read the server's environment (OWNER_SECRET) in /proc. /data is
# app's here too, for a container started without a volume.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /home/app --create-home --shell /usr/sbin/nologin app \
    && groupadd --system --gid 10002 caddy \
    && useradd --system --uid 10002 --gid caddy --home-dir /home/caddy --create-home --shell /usr/sbin/nologin caddy \
    && install -d -o app -g app -m 0700 /data \
    && setpriv --reuid=app --regid=app --init-groups --no-new-privs -- true

# Baked in so `railway ssh` and `docker compose exec` shells, which never run
# entrypoint.sh, see them too: garmin-mcp-auth then writes its tokens and their
# base64 copy to the /data volume instead of the container's throwaway home
# directory, and key mode caches its 24-hour access token there. /data is the
# volume, mounted at runtime over anything the build could put there. These
# names hold paths, not secrets; hadolint's DL3064 reads them as secrets, and
# its ignore line covers only the next instruction, so they stay in this one.
# hadolint ignore=DL3064
ENV GARMIN_MCP_TRANSPORT=streamable-http \
    GARMIN_MCP_HOST=127.0.0.1 \
    GARMIN_MCP_PORT=8000 \
    GARMIN_MCP_STATELESS_HTTP=true \
    GARMINTOKENS=/data/tokens \
    GARMINTOKENS_BASE64=/data/tokens/garmin_tokens.base64 \
    GARMIN_KEY_TOKEN_CACHE=/data/garmin-key/token.json

# This repo's extra tools (ext/README.md); .dockerignore leaves out ext/'s
# tests, fixtures and README. entrypoint.sh starts the server through
# launch.py.
#
# The .pth file makes every Python process (garmin-mcp-auth over railway ssh
# above all) serve upstream's `mcp.server.fastmcp` import from ext/mcp2_compat.py:
# at start it only registers an import hook, without adding /opt/garmin-ext to
# sys.path for good. The checks then fail the build, not the running server, if
# the adapter does not fit the installed mcp, garmin-mcp-auth cannot start, an
# upstream bump breaks a hook patch() or gate() wraps or a helper the status
# modules import (their selfchecks), a garminconnect bump moves a hook ext/
# puts on the library (the request path guard in patch() and
# worker_garmin.selfcheck(); the token refresh lock, the token file write and
# the retry switch of garmin_guard: after patch() a new Garmin client must
# send each call once, retry_attempts 0), config/enabled-tools.txt names a tool
# that is not read-only (allowed_tools), the built-in sign-in no longer fits
# the installed mcp (owner_auth.selfcheck() builds a throwaway sign-in on a
# temporary database and checks that every sign-in path is served), the setup
# page's routes are not all served or a key no longer seals and opens
# (setup_page.selfcheck(); patch() checks upstream's login state it reads),
# upstream no longer moves tool bodies to worker threads only through
# _off_event_loop(), which patch() turns off so every tool stays on the tool
# loop, one call at a time (_check_off_event_loop_hook()), Garmin's
# Personal API client no longer has the classes, constants and errors key
# mode uses, or upstream no longer logs in through init_api(email, password)
# (key_mode.selfcheck()), or the status tools' time zone data is missing (any
# IANA zone; Europe/London is only a probe), or the optional features' modules
# no longer import with their pinned packages (tracing always; history search
# and its worker with HISTORY=1), or the training-plan engine's sample plan
# fails a rule (patch()) or upstream's workout ids and validators changed
# under the plan's workout JSON (plan_tools.selfcheck(), HISTORY=1).
#
# The read-only tool list is baked in at a fixed path: launch.py reads
# ../config/enabled-tools.txt relative to itself, the repo's own layout, so
# /opt/config/ here. Env variables can only narrow it; the feature switches
# add their own tools beside it, the plan write tools only with
# PLAN_WRITES=on (ext/launch.py).
COPY ext/ /opt/garmin-ext/
COPY config/enabled-tools.txt /opt/config/enabled-tools.txt
RUN printf '%s\n' "import sys; sys.path.insert(0, '/opt/garmin-ext'); import mcp2_compat; sys.path.remove('/opt/garmin-ext'); mcp2_compat.register_finder()" \
        > "$(python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/garmin_mcp2_compat.pth" \
    && garmin-mcp-auth --help >/dev/null \
    && python -c "import sys, zoneinfo; sys.path.insert(0, '/opt/garmin-ext'); import launch, owner_auth, setup_page, key_mode, version, worker_garmin; launch.patch(); launch.gate(launch.allowed_tools({})); owner_auth.selfcheck(); setup_page.selfcheck(); key_mode.selfcheck(); worker_garmin.selfcheck(); zoneinfo.ZoneInfo('Europe/London'); print('coach-mcp-for-garmin', version.VERSION)" \
    && python -c "import sys, threading; sys.path.insert(0, '/opt/garmin-ext'); import garminconnect, garmin_guard, launch; launch.patch(); garminconnect.Garmin().retry_attempts == 0 or sys.exit('garminconnect: its own retries are still on'); (garmin_guard.install_refresh_lock(threading.Lock()) and garmin_guard.install_atomic_token_dump()) or sys.exit('garminconnect: a token hook no longer fits')" \
    && python -c "import sys; sys.path.insert(0, '/opt/garmin-ext'); import telemetry, feature_config, garmin_guard; from opentelemetry.sdk.trace import TracerProvider; from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter" \
    && if [ "$HISTORY" = 1 ]; then python -c "import sys; sys.path.insert(0, '/opt/garmin-ext'); import psycopg, langchain_postgres, history_store, history_tools, garmin_guard_pg, jobqueue, worker, enqueue, plan_store, plan_tools, plan_writes, plan_review, plan_review_tools, plan_activate; plan_tools.selfcheck()"; fi \
    && python -m compileall -q /opt/garmin-ext

# The last step above compiles ext/ once at build time: PYTHONDONTWRITEBYTECODE
# and the root-owned folder mean no process could cache it later, so every start
# would compile it again (about 90 ms each for the check and the server).

COPY Caddyfile /etc/caddy/Caddyfile
COPY entrypoint.sh /entrypoint.sh
# This project's license and notice, one COPY per file.
COPY LICENSE /usr/share/licenses/coach-mcp-for-garmin/LICENSE
COPY NOTICE /usr/share/licenses/coach-mcp-for-garmin/NOTICE
RUN chmod 0755 /entrypoint.sh \
    && caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

EXPOSE 8080
CMD ["/entrypoint.sh"]
