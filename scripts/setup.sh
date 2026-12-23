#!/usr/bin/env bash
# Set up, check, back up, restore and upgrade the Docker Compose server
# (docs/deploy-docker.md), with HTTPS from a Cloudflare Tunnel (choice 1) or
# from a domain pointed at this server, where Caddy gets the certificate
# (choice 2, compose.caddy.yaml). Run it from a clone of this repository,
# checked out at a release tag. The server runs the image that release
# published, by its exact version (compose.yaml names it); SETUP_SOURCE=build
# builds it from this checkout instead (compose.build.yaml). Nothing else is
# pulled from a registry but the pinned images the compose files name. When
# config/image-digests.txt records the published image's digest, the image is
# pulled by that digest, not by its tag alone.
#
#   scripts/setup.sh                    install, or re-run to start again (keeps .env and tunnel.env)
#   scripts/setup.sh --check            read-only: settings by name, containers, /readyz, the last Garmin calls, the public URL
#   scripts/setup.sh --backup [dir]     back up the coach-data volume and the history database (default dir: backups)
#   scripts/setup.sh --restore <file>   put a backup back (asks first): a coach-data .tar.gz, or a history-db .dump
#   scripts/setup.sh --upgrade <tag>    back up, check out the release tag, pull its image (or rebuild), start
#
# Without a terminal (tests, CI) set SETUP_NONINTERACTIVE=1 and the answers as
# environment variables, never as arguments: SETUP_HTTPS (tunnel, the default,
# or domain), SETUP_HOST (coach.example.com), SETUP_AUTH (key or full),
# SETUP_TZ (else the machine's zone), SETUP_KEY (key mode), SETUP_TUNNEL_TOKEN
# (tunnel), SETUP_ACME_EMAIL (domain, optional), SETUP_HISTORY (yes or no:
# history search and training plans, compose.history.yaml), and SETUP_YES=1 to
# confirm a restore. It then never changes an existing .env or tunnel.env (only
# the history lines, when SETUP_HISTORY is set) and never starts the Garmin
# login. SETUP_WAIT_S (default 240) bounds the wait for a healthy app,
# SETUP_EDGE_WAIT_S (default 60) the wait for the certificate.
# SETUP_SOURCE (image or build; with or without a terminal) chooses the
# published image or a build from this checkout, and changes only the
# COMPOSE_FILE line of .env; not set, a re-run keeps what .env has.
#
# Secrets (the owner secret, the Garmin key, the tunnel token) are read with
# read -s, written to .env and tunnel.env (mode 600) with shell builtins, and
# never put on a command line. A new owner secret is shown once, at the end,
# and only when the output is a terminal; with output to a file or a pipe
# (CI, a provisioning log) it is not printed: read it from .env.
# The history database password and HISTORY_TOKEN_KEY are made here, written
# to .env and never shown.
set -euo pipefail
set +x
# Byte-wise character classes and messages, whatever the user's locale.
LC_ALL=C
export LC_ALL

ZONEINFO="${SETUP_ZONEINFO_DIR:-/usr/share/zoneinfo}"
LOCALTIME="${SETUP_LOCALTIME:-/etc/localtime}"
ETC_TIMEZONE="${SETUP_ETC_TIMEZONE:-/etc/timezone}"
NONINTERACTIVE=0
[[ ${SETUP_NONINTERACTIVE:-} == 1 ]] && NONINTERACTIVE=1
WAIT_S="${SETUP_WAIT_S:-240}"
[[ $WAIT_S =~ ^[0-9]{1,4}$ ]] || WAIT_S=240
POLL_S="${SETUP_POLL_S:-3}"
[[ $POLL_S =~ ^[0-9]{1,2}$ ]] || POLL_S=3
TUNNEL_WAIT_S="${SETUP_TUNNEL_WAIT_S:-30}"
[[ $TUNNEL_WAIT_S =~ ^[0-9]{1,3}$ ]] || TUNNEL_WAIT_S=30
EDGE_WAIT_S="${SETUP_EDGE_WAIT_S:-60}"
[[ $EDGE_WAIT_S =~ ^[0-9]{1,3}$ ]] || EDGE_WAIT_S=60
# HTTPS choice 2 (a domain pointed at this server): this COMPOSE_FILE line in
# .env makes every docker compose command in this folder add compose.caddy.yaml.
CADDY_COMPOSE_FILE="compose.yaml:compose.caddy.yaml"
# History search and training plans: compose.history.yaml goes last in COMPOSE_FILE.
HISTORY_FILE="compose.history.yaml"
# Built from this checkout instead of the published image: one of these goes last in COMPOSE_FILE,
# compose.build.yaml without history, compose.history-build.yaml (it builds the app too) with it.
BUILD_FILE="compose.build.yaml"
HISTORY_BUILD_FILE="compose.history-build.yaml"
SOURCE=image
HISTORY=no
HTTPS=tunnel
COMPOSE_MAJOR=0
COMPOSE_MINOR=0
ALPHABET='23456789abcdefghjkmnpqrstuvwxyz'
PROBLEMS=0
NEW_SECRET=""
LAST_BACKUP=""

say() { printf '\n==> %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '!!  %s\n' "$*"; }
problem() { # problem TEXT NEXT-STEP
	PROBLEMS=$((PROBLEMS + 1))
	printf '!!  %s\n    Next: %s\n' "$1" "$2"
}
die() {
	printf '!!  %s\n' "$*" >&2
	if [[ -n $NEW_SECRET ]]; then
		printf '    Your new owner secret is in .env; read it with: grep %s .env\n' "'^OWNER_SECRET='" >&2
	fi
	exit 1
}
usage() {
	sed -n '2,29p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}
trim() {
	local s=$1
	s="${s#"${s%%[![:space:]]*}"}"
	s="${s%"${s##*[![:space:]]}"}"
	printf '%s' "$s"
}
# lower_to NAME VALUE: sets the caller's variable NAME to VALUE with A-Z in lower case, in bash itself (bash 3.2
# has no ${s,,}; no tr, no pipe, no subshell), whatever the locale. Other characters stay as they are.
lower_to() {
	local _lt_in=$2 _lt_out="" _lt_c _lt_head _lt_i
	local _lt_up=ABCDEFGHIJKLMNOPQRSTUVWXYZ _lt_low=abcdefghijklmnopqrstuvwxyz
	for ((_lt_i = 0; _lt_i < ${#_lt_in}; _lt_i++)); do
		_lt_c=${_lt_in:_lt_i:1}
		case $_lt_up in
		*"$_lt_c"*)
			_lt_head=${_lt_up%%"$_lt_c"*}
			_lt_c=${_lt_low:${#_lt_head}:1}
			;;
		esac
		_lt_out+=$_lt_c
	done
	printf -v "$1" '%s' "$_lt_out"
}
lower() {
	local _l
	lower_to _l "$1"
	printf '%s' "$_l"
}

# --- questions ----------------------------------------------------------------
REPLY_TEXT=""
REPLY_SECRET=""
ask() { # ask PROMPT DEFAULT -> REPLY_TEXT
	local a=""
	if [[ -n $2 ]]; then printf '%s [%s]: ' "$1" "$2" >&2; else printf '%s: ' "$1" >&2; fi
	IFS= read -r a || a=""
	a="$(trim "$a")"
	REPLY_TEXT="${a:-$2}"
}
ask_secret() { # ask_secret PROMPT -> REPLY_SECRET; the terminal does not show what is typed
	local s=""
	printf '%s (not shown): ' "$1" >&2
	IFS= read -rs s || s=""
	printf '\n' >&2
	REPLY_SECRET="$(trim "$s")"
}
yes_no() { # yes_no PROMPT DEFAULT(y|n); without a terminal: the default
	local a d=$2
	if [[ $NONINTERACTIVE == 1 ]]; then [[ $d == y ]]; return; fi
	if [[ $d == y ]]; then printf '%s [Y/n]: ' "$1" >&2; else printf '%s [y/N]: ' "$1" >&2; fi
	IFS= read -r a || a=""
	a="$(lower "$(trim "$a")")"
	[[ -z $a ]] && a=$d
	[[ $a == y || $a == yes ]]
}

# --- checks of values ---------------------------------------------------------
# The same case-exact check as scripts/deploy.sh: the name must be a file under
# the zoneinfo folder, spelled exactly (find -path is case-sensitive even on a
# case-insensitive disk).
valid_tz() {
	[[ $1 =~ ^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$ ]] || return 1
	[[ -d $ZONEINFO ]] || return 0
	[[ -f $ZONEINFO/$1 && -n $(find "$ZONEINFO/" -path "$ZONEINFO/$1" -print -quit 2>/dev/null) ]]
}
# The machine's own zone: /etc/localtime's link (macOS: /var/db/timezone/zoneinfo/...,
# Linux: /usr/share/zoneinfo/...), else timedatectl, else /etc/timezone.
detect_tz() {
	local t=""
	if [[ -L $LOCALTIME ]]; then
		t="$(readlink "$LOCALTIME" 2>/dev/null)" || t=""
		case "$t" in
		*/zoneinfo/*) t="${t#*/zoneinfo/}" ;;
		*) t="" ;;
		esac
		t="${t#posix/}"
	fi
	if [[ -z $t ]] && command -v timedatectl >/dev/null 2>&1; then
		t="$(timedatectl show -p Timezone --value 2>/dev/null)" || t=""
	fi
	if [[ -z $t && -r $ETC_TIMEZONE ]]; then
		t="$(head -n 1 "$ETC_TIMEZONE" 2>/dev/null)" || t=""
	fi
	t="$(trim "$t")"
	if [[ -n $t ]] && valid_tz "$t"; then printf '%s' "$t"; fi
}
# A public host name: lower case letters, digits and '-', at least two labels,
# no scheme but https://, no port, path, user or IP address. Sets PARSED_HOST,
# or HOST_ERROR and returns 1 (call it directly, not in $(...)).
HOST_ERROR=""
PARSED_HOST=""
parse_host() {
	local h
	h="$(lower "$(trim "$1")")"
	HOST_ERROR=""
	PARSED_HOST=""
	local https_by="Cloudflare gives it" served="the tunnel serves" no_ip="an IP address cannot have a Cloudflare tunnel route: use a host name on your Cloudflare domain"
	if [[ $HTTPS == domain ]]; then
		https_by="Caddy gets the certificate" served="Caddy serves"
		no_ip="an IP address gets no certificate here: use a host name whose DNS record points at this server"
	fi
	if [[ -z $h ]]; then HOST_ERROR="missing"; return 1; fi
	case "$h" in
	http://*) HOST_ERROR="use https:// (Claude needs HTTPS; $https_by), or just the host name"; return 1 ;;
	https://*) h="${h#https://}"; h="${h%/}" ;;
	*://*) HOST_ERROR="give a host name such as coach.example.com"; return 1 ;;
	esac
	if [[ $h == *:* ]]; then HOST_ERROR="no port: $served HTTPS on 443 (an IPv6 address is not a host name either)"; return 1; fi
	if [[ $h == */* || $h == *\?* || $h == *#* ]]; then HOST_ERROR="no path: only the host name, such as coach.example.com"; return 1; fi
	if [[ $h == *@* ]]; then HOST_ERROR="no user name: only the host name"; return 1; fi
	if [[ $h =~ ^[0-9.]+$ ]]; then HOST_ERROR="$no_ip"; return 1; fi
	if ((${#h} > 253)) || ! [[ $h =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$ ]]; then
		HOST_ERROR="not a host name such as coach.example.com (letters, digits, '-' and dots)"
		return 1
	fi
	PARSED_HOST=$h
}
# The server's own rules (ext/auth_config.py): 32 to 256 printable ASCII
# characters, no space at either end, at least 12 different characters, and
# (from 1.4.2) at least 16 pieces (owner_pieces).
secret_shape_ok() {
	local s=$1 seen="" c i
	((${#s} >= 32 && ${#s} <= 256)) || return 1
	local printable='^[ -~]+$'
	[[ $s =~ $printable ]] || return 1
	[[ $s == "$(trim "$s")" ]] || return 1
	for ((i = 0; i < ${#s}; i++)); do
		c=${s:i:1}
		[[ $seen == *"$c"* ]] || seen+=$c
	done
	((${#seen} >= 12))
}
secret_ok() {
	secret_shape_ok "$1" || return 1
	owner_pieces "$1"
	((PIECES >= 16))
}
# A value that passes every rule but the 16 pieces: picked by hand from
# repeats, runs or common words. 1.4.1 warned; the server refuses it from 1.4.2.
secret_weak() {
	secret_shape_ok "$1" || return 1
	owner_pieces "$1"
	((PIECES < 16))
}
# ext/auth_config.py's bearer_pieces, in bash (scripts/tests/test_setup_script.py
# compares the two on many values, and WEAK_WORDS with the server's list): case
# ignored, a run of 3+ characters that step by -1, 0 or +1 (aaa, abc, 987), a
# stretch of 3+ already seen earlier (overlap allowed) and a WEAK_WORDS word each
# count as one piece, longest first; every other character is a piece of its own.
# Sets PIECES; prints nothing, and starts no process, pipe or subshell (lower_to
# included): the value never leaves this shell.
WEAK_WORDS=(password passw0rd secret token bearer admin login letmein welcome changeme qwerty asdf zxcv iloveyou monkey dragon master garmin coach test)
PIECES=0
owner_pieces() {
	local t n i=0 best j k w a b step
	lower_to t "$1"
	n=${#t}
	PIECES=0
	while ((i < n)); do
		best=1
		if ((i + 2 < n)); then
			printf -v a '%d' "'${t:i:1}"
			printf -v b '%d' "'${t:i+1:1}"
			step=$((b - a))
			if ((step >= -1 && step <= 1)); then
				j=$((i + 1))
				while ((j + 1 < n)); do
					printf -v a '%d' "'${t:j:1}"
					printf -v b '%d' "'${t:j+1:1}"
					((b - a == step)) || break
					j=$((j + 1))
				done
				((j - i + 1 > best)) && best=$((j - i + 1))
			fi
		fi
		# The longest stretch from i that starts somewhere before i.
		k=1
		while ((i + k <= n)) && [[ ${t:0:i+k-1} == *"${t:i:k}"* ]]; do k=$((k + 1)); done
		((k - 1 > best)) && best=$((k - 1))
		for w in "${WEAK_WORDS[@]}"; do
			[[ ${t:i:${#w}} == "$w" ]] && ((${#w} > best)) && best=${#w}
		done
		if ((best >= 3)); then i=$((i + best)); else i=$((i + 1)); fi
		PIECES=$((PIECES + 1))
	done
}
# Garmin's key as the server checks it (ext/key_mode.py): 20 to 512 printable
# ASCII characters, no space. .env holds it in single quotes, so no ' either.
KEY_ERROR=""
key_ok() {
	KEY_ERROR=""
	if ((${#1} < 20)); then KEY_ERROR="too short (${#1} characters): copy the whole key from Garmin Connect"; return 1; fi
	if ((${#1} > 512)); then KEY_ERROR="too long (over 512 characters): copy the key again"; return 1; fi
	local visible='^[!-~]+$'
	if ! [[ $1 =~ $visible ]]; then KEY_ERROR="it has spaces or characters that are not plain ASCII"; return 1; fi
	if [[ $1 == *"'"* ]]; then KEY_ERROR="it has a ' in it, which .env cannot hold here: add it by hand (docs/deploy-docker.md, Manual setup)"; return 1; fi
}
# A Cloudflare tunnel token: base64 text.
token_ok() { ((${#1} >= 20 && ${#1} <= 4096)) && [[ $1 =~ ^[A-Za-z0-9+/=_-]+$ ]]; }
# The optional email for Let's Encrypt: a plain address, nothing .env or Caddy would read as more.
email_ok() { ((${#1} <= 254)) && [[ $1 =~ ^[A-Za-z0-9._%+-]+@([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}$ ]]; }

# A new owner secret: 40 characters from $ALPHABET (31 symbols, no 0, 1, i, l
# or o; about 198 bits) in 8 groups of 5 joined by '-', the same length and
# shape as scripts/deploy.sh makes (scripts/tests/test_edge_files_scripts.py holds the
# two together). Prints it on stdout: call it only as S="$(new_owner_secret)".
new_owner_secret() {
	local raw seen c i
	for _ in 1 2 3 4 5; do
		raw="$(head -c 4096 /dev/urandom | LC_ALL=C tr -dc "$ALPHABET")" || raw=""
		raw="${raw:0:40}"
		seen=""
		for ((i = 0; i < ${#raw}; i++)); do
			c=${raw:i:1}
			[[ $seen == *"$c"* ]] || seen+=$c
		done
		if [[ ${#raw} -eq 40 && ${#seen} -ge 12 ]]; then
			printf '%s-%s-%s-%s-%s-%s-%s-%s\n' "${raw:0:5}" "${raw:5:5}" "${raw:10:5}" "${raw:15:5}" \
				"${raw:20:5}" "${raw:25:5}" "${raw:30:5}" "${raw:35:5}"
			return 0
		fi
	done
	return 1
}

# percent-encode a URL for a query value.
pct() {
	local s=$1 out="" c e i
	for ((i = 0; i < ${#s}; i++)); do
		c=${s:i:1}
		case "$c" in
		[A-Za-z0-9.~_-]) out+=$c ;;
		*) printf -v e '%%%02X' "'$c"; out+=$e ;;
		esac
	done
	printf '%s' "$out"
}

# --- the settings files -------------------------------------------------------
# env_get FILE NAME: the value of the last NAME= line, outer quotes removed.
env_get() {
	local file=$1 name=$2 line v="" found=1
	[[ -f $file ]] || return 1
	while IFS= read -r line || [[ -n $line ]]; do
		line="${line%$'\r'}"
		if [[ $line == "$name="* ]]; then
			v="${line#"$name="}"
			found=0
		fi
	done <"$file"
	((found == 0)) || return 1
	if [[ $v == \'*\' && ${#v} -ge 2 ]]; then v="${v:1:${#v}-2}"; elif [[ $v == \"*\" && ${#v} -ge 2 ]]; then v="${v:1:${#v}-2}"; fi
	printf '%s' "$v"
}
file_mode() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1" 2>/dev/null || echo "?"; }
# write_private FILE: stdin goes to FILE with mode 600 (made under umask 077, then moved in place).
write_private() {
	local tmp="$1.setup-tmp"
	(umask 077 && cat >"$tmp") || { rm -f "$tmp"; return 1; }
	chmod 600 "$tmp" && mv -f "$tmp" "$1"
}
# env_set FILE NAME VALUE: replace NAME's lines in FILE, keeping every other line.
env_set() {
	local file=$1 name=$2 value=$3 line
	{
		while IFS= read -r line || [[ -n $line ]]; do
			[[ $line == "$name="* ]] || printf '%s\n' "$line"
		done <"$file"
		printf '%s=%s\n' "$name" "$value"
	} | write_private "$file"
}
env_unset() {
	local file=$1 name=$2 line
	{
		while IFS= read -r line || [[ -n $line ]]; do
			[[ $line == "$name="* ]] || printf '%s\n' "$line"
		done <"$file"
	} | write_private "$file"
}
env_has() { [[ -f $1 ]] && grep -q "^$2=" "$1"; }
# env_ensure FILE NAME VALUE: env_set only when NAME is not VALUE yet, so a re-run leaves the file as it is.
env_ensure() {
	[[ $(env_get "$1" "$2" 2>/dev/null || true) == "$3" ]] || env_set "$1" "$2" "$3"
}

# --- history search and training plans (compose.history.yaml) -------------------
# build_file_for HISTORY [SOURCE]: the build file that choice adds to COMPOSE_FILE ("" for the published image).
build_file_for() {
	[[ ${2:-$SOURCE} == build ]] || return 0
	if [[ $1 == yes ]]; then printf '%s' "$HISTORY_BUILD_FILE"; else printf '%s' "$BUILD_FILE"; fi
}
# compose_file_for HTTPS HISTORY [SOURCE]: the COMPOSE_FILE line for that choice ("" for the tunnel
# without history, from the published image). SOURCE defaults to this run's.
compose_file_for() {
	local f="" b
	[[ $1 == domain ]] && f=$CADDY_COMPOSE_FILE
	if [[ $2 == yes ]]; then f="${f:-compose.yaml}:$HISTORY_FILE"; fi
	b="$(build_file_for "$2" "${3:-$SOURCE}")"
	[[ -z $b ]] || f="${f:-compose.yaml}:$b"
	printf '%s' "$f"
}
# compose_file_ours VALUE: true when VALUE is a COMPOSE_FILE line setup.sh writes (or none).
compose_file_ours() {
	local h m src
	for src in image build; do
		for m in tunnel domain; do
			for h in no yes; do
				[[ $1 == "$(compose_file_for "$m" "$h" "$src")" ]] && return 0
			done
		done
	done
	return 1
}
# compose_file_line CURRENT HTTPS HISTORY: the COMPOSE_FILE line that choice needs. For a line of
# setup.sh's own, compose_file_for; for one of your own, the same files with compose.caddy.yaml
# second (domain only), then compose.history.yaml (history only), and the build file last (built
# from this checkout only).
compose_file_line() {
	local f b out="" parts=() rest=() IFS=:
	if compose_file_ours "$1"; then
		compose_file_for "$2" "$3"
		return 0
	fi
	read -ra parts <<<"$1"
	for f in ${parts[@]+"${parts[@]}"}; do
		[[ -z $f || $f == compose.caddy.yaml || $f == "$HISTORY_FILE" || $f == "$BUILD_FILE" || $f == "$HISTORY_BUILD_FILE" ]] || rest+=("$f")
	done
	if ((${#rest[@]} > 0)); then
		out=${rest[0]}
		[[ $2 == domain ]] && out="$out:compose.caddy.yaml"
		((${#rest[@]} > 1)) && out="$out:${rest[*]:1}"
	elif [[ $2 == domain ]]; then
		out=compose.caddy.yaml
	fi
	if [[ $3 == yes ]]; then out="${out:+$out:}$HISTORY_FILE"; fi
	b="$(build_file_for "$3")"
	[[ -z $b ]] || out="${out:+$out:}$b"
	printf '%s' "$out"
}
# compose_file_fits LINE HTTPS HISTORY: true when LINE adds compose.caddy.yaml for a domain only,
# compose.history.yaml for history only, and this run's build file and no other. The order of the
# files is yours, but for the build file: compose_file_order.
compose_file_fits() {
	local caddy=no hist=no want_caddy=no b="" want_b f parts=() IFS=:
	read -ra parts <<<"$1"
	for f in ${parts[@]+"${parts[@]}"}; do
		case "$f" in
		compose.caddy.yaml) caddy=yes ;;
		"$HISTORY_FILE") hist=yes ;;
		"$BUILD_FILE" | "$HISTORY_BUILD_FILE") b="${b:+$b:}$f" ;;
		esac
	done
	[[ $2 == domain ]] && want_caddy=yes
	want_b="$(build_file_for "$3")"
	[[ $caddy == "$want_caddy" && $hist == "$3" && $b == "$want_b" ]]
}
# env_source FILE: "build" when FILE's COMPOSE_FILE adds a build file, else "image".
env_source() {
	local cf
	cf="$(trim "$(env_get "$1" COMPOSE_FILE 2>/dev/null || true)")"
	if [[ :$cf: == *:"$BUILD_FILE":* || :$cf: == *:"$HISTORY_BUILD_FILE":* ]]; then echo build; else echo image; fi
}
# compose_file_order LINE: prints the build file of LINE that stands before a file it overrides
# (compose.yaml or compose.history.yaml), and nothing when the order is right. A build file takes the
# published image's name off the app (image: !reset null); a file after it that names the image puts the
# name back, and the build would then be tagged as the published image.
compose_file_order() {
	local f seen="" parts=() IFS=:
	read -ra parts <<<"$1"
	for f in ${parts[@]+"${parts[@]}"}; do
		case "$f" in
		"$BUILD_FILE" | "$HISTORY_BUILD_FILE") seen=${seen:-$f} ;;
		compose.yaml | "$HISTORY_FILE") if [[ -n $seen ]]; then
			printf '%s before %s' "$seen" "$f"
			return 0
		fi ;;
		esac
	done
}
# image_var HISTORY: the .env setting that names the image in effect: with history search every service
# runs COACH_HISTORY_IMAGE (compose.history.yaml) and COACH_IMAGE has no effect.
image_var() { if [[ $1 == yes ]]; then echo COACH_HISTORY_IMAGE; else echo COACH_IMAGE; fi; }
# default_image HISTORY: the image the compose file here runs when that setting is not in .env (the text
# after ":-" in ${COACH_IMAGE:-...}), or nothing: a release before 1.2.2 has no published image and builds.
default_image() {
	local file=compose.yaml
	[[ $1 == yes ]] && file=$HISTORY_FILE
	sed -n 's/.*\${'"$(image_var "$1")"':-\([^}]*\)}.*/\1/p' "$file" 2>/dev/null | head -n 1
}
# image_overrides HISTORY SAY(info|warn): what COACH_IMAGE and COACH_HISTORY_IMAGE of .env do here, said
# with SAY when it is as the owner meant and with warn when a line has no effect or names the wrong image.
# Sets IMAGE_OVERRIDE to the value in effect ("" when the compose file's own image runs).
IMAGE_OVERRIDE=""
image_overrides() {
	local var other img unused
	var="$(image_var "$1")"
	if [[ $var == COACH_IMAGE ]]; then other=COACH_HISTORY_IMAGE; else other=COACH_IMAGE; fi
	img="$(trim "$(env_get .env "$var" 2>/dev/null || true)")"
	unused="$(trim "$(env_get .env "$other" 2>/dev/null || true)")"
	IMAGE_OVERRIDE=$img
	[[ -z $img ]] || "$2" "$var in .env names the image instead: $img"
	if [[ $1 == yes && -n $unused && -z $img ]]; then
		warn "COACH_IMAGE in .env has no effect with history search on: the app, the worker and the scheduler run the history image, which COACH_HISTORY_IMAGE names (not set: the compose file's own). Set COACH_HISTORY_IMAGE instead, or remove the COACH_IMAGE line."
	elif [[ -n $unused ]]; then
		info "$other in .env has no effect $(if [[ $1 == yes ]]; then echo "with history search on"; else echo "without history search"; fi)."
	fi
	if [[ $1 == yes && $img =~ ^[^@]*/coach-mcp-for-garmin([:@]|$) ]]; then
		warn "COACH_HISTORY_IMAGE in .env names the image without the history packages ($img): history search and the worker need the -history image. Change the line, or remove it."
	fi
}
# recorded_digest IMAGE: the sha256:<hex> that DIGESTS_FILE records for IMAGE (name:X.Y.Z), or nothing.
# The checkout's file first, then origin/main's: a release's digest exists only after its tag, so the
# next release's commit adds the line on main (docs/maintenance.md) and the tag's own file never has it.
DIGESTS_FILE=config/image-digests.txt
recorded_digest() {
	local text d
	for text in "$(cat "$DIGESTS_FILE" 2>/dev/null || true)" "$(git show "origin/main:$DIGESTS_FILE" 2>/dev/null || true)"; do
		d="$(awk -v p="$1@" 'index($1, p) == 1 { print substr($1, length(p) + 1); exit }' <<<"$text")"
		if [[ $d =~ ^sha256:[0-9a-f]{64}$ ]]; then
			printf '%s\n' "$d"
			return 0
		fi
	done
}
# pull_by_digest HISTORY: before "docker compose up" pulls the published image by its tag, pull it by the
# digest recorded for that tag and give it the tag here, so Compose finds it and pulls nothing. No recorded
# digest: nothing is done, and Compose pulls by the tag. Not with an image line of your own in .env
# (COACH_IMAGE, COACH_HISTORY_IMAGE), which is yours to pin. A failed pull is a warning and status 1: the
# caller stops (an install) or skips the start and still says how to roll back (an upgrade).
pull_by_digest() {
	local img d
	[[ -z $(trim "$(env_get .env "$(image_var "$1")" 2>/dev/null || true)") ]] || return 0
	img="$(default_image "$1" || true)"
	[[ -n $img ]] || return 0
	d="$(recorded_digest "$img" || true)"
	[[ -n $d ]] || return 0
	if docker image inspect --format '{{join .RepoDigests " "}}' "$img" 2>/dev/null | grep -qF "${img%:*}@$d"; then
		info "The image is here already, at the digest recorded for it ($d)"
		return 0
	fi
	info "Pulling the image by the digest recorded for it ($d)"
	{ docker pull --quiet "${img%:*}@$d" >/dev/null && docker tag "${img%:*}@$d" "$img"; } && return 0
	warn "Could not pull ${img%:*}@$d: the registry does not have the image $DIGESTS_FILE records for $img. Check the network and run this again. If the registry really holds another image under that tag, do not run it: report it (SECURITY.md)."
	return 1
}
# source_wanted: SETUP_SOURCE as image, build or "" (not set); fails on anything else.
source_wanted() {
	case "$(lower "$(trim "${SETUP_SOURCE:-}")")" in
	"") ;;
	image) echo image ;;
	build) echo build ;;
	*) return 1 ;;
	esac
}
# compose_file_precheck HTTPS HISTORY: refuses when .env has a COMPOSE_FILE line of your own that does
# not fit the choice, or that has a build file before a file it overrides. setup.sh never rewrites such
# a line; it names the one to use.
compose_file_precheck() {
	local cur want order
	cur="$(trim "$(env_get .env COMPOSE_FILE 2>/dev/null || true)")"
	compose_file_ours "$cur" && return 0
	order="$(compose_file_order "$cur")"
	if [[ -n $order ]]; then
		die "COMPOSE_FILE in .env is your own line ($cur) and has $order: the build file must come after the file it overrides, or the build is tagged with the published image's name. Move the build file to the end of the line in .env and run this again. Nothing was changed."
	fi
	compose_file_fits "$cur" "$1" "$2" && return 0
	want="$(compose_file_line "$cur" "$1" "$2")"
	if [[ -z $want ]]; then
		die "COMPOSE_FILE in .env is your own line ($cur), and setup.sh does not change it. This choice needs no COMPOSE_FILE: remove the line from .env and run this again. Nothing was changed."
	fi
	die "COMPOSE_FILE in .env is your own line ($cur), and setup.sh does not change it. For this choice, change it in .env to: COMPOSE_FILE=$want and run this again. Nothing was changed."
}
# plan_writes_precheck AUTH: key mode with PLAN_WRITES=on would leave the plan's workouts on the Garmin
# calendar: --plan-cleanup needs full mode.
plan_writes_precheck() {
	local writes
	writes="$(lower "$(trim "$(env_get .env PLAN_WRITES 2>/dev/null || true)")")"
	if [[ $1 == key && $writes == on ]]; then
		die "PLAN_WRITES=on in .env: key mode would leave the plan's workouts on your Garmin calendar (the plan tools need full mode). First delete them, still in full mode: docker compose exec app python /opt/garmin-ext/launch.py --plan-cleanup; then remove the PLAN_WRITES line from .env and run this again. Nothing was changed."
	fi
	return 0
}
# env_history FILE: "yes" when FILE's COMPOSE_FILE adds compose.history.yaml or it sets HISTORY_SEARCH=on.
env_history() {
	local cf hs
	cf="$(trim "$(env_get "$1" COMPOSE_FILE 2>/dev/null || true)")"
	hs="$(lower "$(trim "$(env_get "$1" HISTORY_SEARCH 2>/dev/null || true)")")"
	if [[ $cf == *"$HISTORY_FILE"* || $hs == on ]]; then echo yes; else echo no; fi
}
# The database password goes into DATABASE_URL (compose.history.yaml): letters and digits only.
pg_password_ok() { [[ $1 =~ ^[A-Za-z0-9]{32,128}$ ]]; }
# HISTORY_TOKEN_KEY: 32 bytes in base64 (standard or URL-safe), as the server reads it.
token_key_ok() { [[ $1 =~ ^[A-Za-z0-9+/_-]{43}=?$ ]]; }
# new_pg_password: 40 letters and digits (about 238 bits). Prints it: call it only as P="$(new_pg_password)".
new_pg_password() {
	local raw
	for _ in 1 2 3 4 5; do
		raw="$(head -c 4096 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9')" || raw=""
		raw="${raw:0:40}"
		if ((${#raw} == 40)); then
			printf '%s\n' "$raw"
			return 0
		fi
	done
	return 1
}
# new_token_key: 32 random bytes in standard base64. Prints it: call it only as K="$(new_token_key)".
new_token_key() {
	local k
	k="$(head -c 32 /dev/urandom | base64 | tr -d '\n\r ')" || k=""
	token_key_ok "$k" || return 1
	printf '%s\n' "$k"
}
# The Compose project name, as docker compose picks it: COMPOSE_PROJECT_NAME, else compose.yaml's name:.
project_name() {
	local p="${COMPOSE_PROJECT_NAME:-}"
	[[ -n $p ]] || p="$(trim "$(env_get .env COMPOSE_PROJECT_NAME 2>/dev/null || true)")"
	[[ -n $p ]] || p="$(sed -n 's/^name:[[:space:]]*\([A-Za-z0-9_.-]*\).*/\1/p' compose.yaml 2>/dev/null | head -n 1)"
	[[ -n $p ]] || p="$(basename "$PWD")"
	lower "$p"
}
db_volume() { printf '%s_history-db' "$(project_name)"; }
db_volume_exists() { docker volume inspect "$(db_volume)" >/dev/null 2>&1; }
# history_precheck WANT(yes|no): the refusals, before anything changes. Turning history off with
# PLAN_WRITES=on would leave the plan's workouts on the Garmin calendar with no way to delete them;
# a database volume without its password in .env could never be opened again.
history_precheck() {
	local pw writes
	writes="$(lower "$(trim "$(env_get .env PLAN_WRITES 2>/dev/null || true)")")"
	if [[ $1 == no && $writes == on && $(env_history .env 2>/dev/null || echo no) == yes ]]; then
		die "PLAN_WRITES=on in .env: turning history off would leave the plan's workouts on your Garmin calendar. First delete them: docker compose exec app python /opt/garmin-ext/launch.py --plan-cleanup; then remove the PLAN_WRITES line from .env and run this again. Nothing was changed."
	fi
	[[ $1 == yes ]] || return 0
	pw="$(env_get .env POSTGRES_PASSWORD 2>/dev/null || true)"
	if [[ -n $pw ]] && ! pg_password_ok "$pw"; then
		pw=""
		die "POSTGRES_PASSWORD in .env is not 32 to 128 letters and digits (it goes into a URL). If the database volume $(db_volume) has no data you need: docker volume rm $(db_volume), remove the line and run this again. Nothing was changed."
	fi
	if [[ -z $pw ]] && db_volume_exists; then
		die "The database volume $(db_volume) exists, but .env has no POSTGRES_PASSWORD for it. Put back the .env you kept (its POSTGRES_PASSWORD line), or delete the old history for good: docker volume rm $(db_volume). Nothing was changed."
	fi
	pw="$(trim "$(env_get .env HISTORY_TOKEN_KEY 2>/dev/null || true)")"
	if [[ -n $pw ]] && ! token_key_ok "$pw"; then
		pw=""
		die "HISTORY_TOKEN_KEY in .env is not 32 bytes in base64. Remove the line and run this again: a new key is made. Nothing was changed."
	fi
	pw=""
}
# history_wanted: SETUP_HISTORY as yes, no or "" (not set); dies on anything else.
history_wanted() {
	case "$(lower "$(trim "${SETUP_HISTORY:-}")")" in
	"") echo "" ;;
	yes | y | on | 1) echo yes ;;
	no | n | off | 0) echo no ;;
	*) return 1 ;;
	esac
}

# --- docker -------------------------------------------------------------------
check_docker() {
	local v major minor rest arch
	arch="$(uname -m 2>/dev/null || echo unknown)"
	case "$arch" in
	x86_64 | amd64 | aarch64 | arm64) ;;
	armv6* | armv7* | armhf | i?86) die "This computer is $arch: the image needs a 64-bit system (amd64 or arm64)." ;;
	esac
	command -v docker >/dev/null 2>&1 || die "Docker is not installed. Install Docker Engine (Linux) or Docker Desktop, then run this again."
	if ! v="$(docker compose version --short 2>/dev/null)" || [[ -z $v ]]; then
		if command -v docker-compose >/dev/null 2>&1; then
			die "Only docker-compose (Compose v1) is installed, and it is not supported. Install the Docker Compose plugin 2.20 or newer (docker compose, with a space): https://docs.docker.com/compose/install/"
		fi
		die "docker compose is missing. Install the Docker Compose plugin 2.20 or newer: https://docs.docker.com/compose/install/"
	fi
	v="$(trim "${v#v}")"
	major="${v%%.*}"
	rest="${v#*.}"
	minor="${rest%%.*}"
	if ! [[ $major =~ ^[0-9]+$ && $minor =~ ^[0-9]+$ ]]; then
		die "Could not read the Docker Compose version ($v). This setup needs 2.20 or newer."
	fi
	COMPOSE_MAJOR=$major COMPOSE_MINOR=$minor
	if ((major < 2 || (major == 2 && minor < 20))); then
		die "Docker Compose $v is too old: this setup needs 2.20 or newer. Update Docker (Desktop) or the docker-compose-plugin package."
	fi
	docker info >/dev/null 2>&1 || die "Docker is installed but not running (or this user may not use it). Start Docker, then run this again."
}
# The state and health of one service: "running healthy", "running", "restarting", "exited", or "" when it has no container.
service_state() {
	docker compose ps --all --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null |
		awk -v s="$1" '$1 == s { print ($3 == "" ? $2 : $2 " " $3); exit }'
}
wait_healthy() {
	local end=$((SECONDS + WAIT_S)) s
	while :; do
		s="$(service_state app)"
		case "$s" in
		"running healthy") return 0 ;;
		exited* | dead*) return 1 ;;
		esac
		((SECONDS >= end)) && return 1
		sleep "$POLL_S"
	done
}
# /readyz from inside the app container: prints the HTTP status (0: no answer; 503retrying: login_retry.py is at work).
readyz_code() {
	docker compose exec -T app python -c '
import urllib.error, urllib.request
try: print(urllib.request.urlopen("http://127.0.0.1:8080/readyz", timeout=5).status)
except urllib.error.HTTPError as e: print(e.code, "retrying" * (b"retrying" in e.read()))
except Exception: print(0)' 2>/dev/null | tr -dc '0-9a-z' || true
}
# The app's record of how the last Garmin calls ended (launch.py --garmin-status, as the app user, which owns
# the status file): times and fixed texts only. A problem when the last call failed (a rate limit only for 15
# minutes, the guard's pause); a warning when the app cannot say (an older image).
garmin_status_check() {
	local out="" rc=0 line=""
	out="$(docker compose exec -T --user app app python /opt/garmin-ext/launch.py --garmin-status 2>/dev/null)" || rc=$?
	if [[ -z $out ]] || ((rc > 1)); then
		warn "Garmin calls: the app did not say how its last Garmin calls ended (docker compose logs app)."
		return 0
	fi
	while IFS= read -r line; do
		[[ -n $line ]] && info "Garmin calls: $line"
	done <<<"$out"
	if ((rc == 1)); then
		problem "The last Garmin call failed." "See the line above; docs/garmin-login.md."
	fi
	return 0
}
# The app's own settings check (launch.py --check-config, as the app user), so --check reports what the
# server refuses (from 1.4.2 an OWNER_SECRET that is easy to guess, among others). Only its fixed lines are
# shown, never a value; a "config warning" line stays a warning.
app_config_check() {
	local out="" line=""
	out="$(docker compose exec -T --user app app python /opt/garmin-ext/launch.py --check-config 2>&1 >/dev/null)" || true
	while IFS= read -r line; do
		if [[ $line == "launch: config error: "* ]]; then
			problem "${line#launch: config error: }" "Fix that setting in .env (for OWNER_SECRET: run scripts/setup.sh), then: docker compose up -d"
		elif [[ $line == "launch: config warning: "* ]]; then
			warn "${line#launch: config warning: }"
		fi
	done <<<"$out"
	return 0
}
# grep -c reads the whole log: grep -q would stop early, and under pipefail the
# SIGPIPE it gives docker compose logs would make a connected tunnel look down.
tunnel_connected() {
	local n
	n="$(docker compose logs --no-color --tail 2000 tunnel 2>/dev/null | grep -c 'Registered tunnel connection' || true)"
	[[ ${n:-0} -gt 0 ]]
}
# Waits up to TUNNEL_WAIT_S for the tunnel; reports a problem when it is down.
check_tunnel() {
	local end=$((SECONDS + TUNNEL_WAIT_S)) s
	while :; do
		s="$(service_state tunnel)"
		if [[ $s == running* ]] && tunnel_connected; then
			info "tunnel: connected to Cloudflare"
			return 0
		fi
		((SECONDS >= end)) && break
		sleep "$POLL_S"
	done
	case "$s" in
	running*)
		warn "tunnel: running, but its log does not show a connection yet (docker compose logs tunnel)." ;;
	*)
		problem "tunnel: not running (${s:-no container}); it did not connect to Cloudflare." \
			"docker compose logs tunnel shows why. A wrong token: put the right one in tunnel.env (scripts/setup.sh asks for it when tunnel.env is gone: rm tunnel.env), then docker compose up -d --force-recreate tunnel." ;;
	esac
}

# --- HTTPS choice 2: a domain pointed at this server -----------------------------
# env_mode FILE: "domain" when FILE's COMPOSE_FILE adds compose.caddy.yaml, else "tunnel".
env_mode() {
	local cf
	cf="$(trim "$(env_get "$1" COMPOSE_FILE 2>/dev/null || true)")"
	if [[ $cf == *compose.caddy.yaml* ]]; then echo domain; else echo tunnel; fi
}
# The addresses HOST resolves to, one per line, with whatever this machine has.
# DNS-only resolvers (dig, host) go first: getent and python3 also read
# /etc/hosts, which on many VPS images maps the machine's own name to 127.0.1.1.
# Loopback answers are dropped. Returns 2 when it has no resolver at all.
resolve_addrs() {
	local h=$1 ip='^[0-9a-fA-F:.]+$' t found=0
	for t in dig host getent python3; do command -v "$t" >/dev/null 2>&1 && found=1; done
	((found)) || return 2
	{
		if command -v dig >/dev/null 2>&1; then
			{ dig +short +time=3 +tries=1 A "$h"; dig +short +time=3 +tries=1 AAAA "$h"; } 2>/dev/null | { grep -E "$ip" || true; }
		elif command -v host >/dev/null 2>&1; then
			{ host -W 3 "$h" 2>/dev/null || true; } | awk '/has (IPv6 )?address/ { print $NF }'
		elif command -v getent >/dev/null 2>&1; then
			{ getent ahosts "$h" 2>/dev/null || true; } | awk '{ print $1 }'
		elif command -v python3 >/dev/null 2>&1; then
			python3 -c 'import socket, sys
try:
    print("\n".join({a[4][0] for a in socket.getaddrinfo(sys.argv[1], 443, proto=socket.IPPROTO_TCP)}))
except OSError:
    pass' "$h" 2>/dev/null || true
		fi
	} | { grep -Ev '^(127\.|::1$)' || true; } | sort -u
}
# This machine's own addresses, one per line (ip or ifconfig); nothing when it has neither.
local_addrs() {
	if command -v ip >/dev/null 2>&1; then
		{ ip -o addr show 2>/dev/null || true; } | awk '{ sub(/\/.*/, "", $4); print $4 }'
	elif command -v ifconfig >/dev/null 2>&1; then
		{ ifconfig 2>/dev/null || true; } | awk '$1 == "inet" || $1 == "inet6" { sub(/%.*/, "", $2); print $2 }'
	fi
	return 0
}
# joined LINES: the non-empty lines, joined with ", ".
joined() { awk 'NF { printf "%s%s", (n++ ? ", " : ""), $0 }' <<<"$1"; }
# check_dns HOST: warns, never stops, when HOST does not point at this machine.
# It asks no outside service for this machine's public address: it compares the
# DNS answer with the addresses of this machine's own network interfaces.
check_dns() {
	local h=$1 addrs mine a hit=0 rc=0
	addrs="$(resolve_addrs "$h")" || rc=$?
	if ((rc == 2)); then return 0; fi
	if [[ -z $addrs ]]; then
		warn "$h does not resolve yet. Add a DNS A record for it with this server's public IPv4 address; until then no certificate can be issued."
		return 0
	fi
	if grep -q ':' <<<"$addrs"; then
		warn "$h has an IPv6 (AAAA) record. Docker's default network is IPv4 only, so IPv6 visitors would share one sign-in rate limit. Remove the AAAA record."
	fi
	mine="$(local_addrs || true)"
	if [[ -z $mine ]]; then
		info "$h points at $(joined "$addrs"); make sure that is this server."
		return 0
	fi
	while IFS= read -r a; do
		[[ -n $a ]] && grep -qxF "$a" <<<"$mine" && hit=1
	done <<<"$addrs"
	if ((hit)); then
		info "$h points at this machine."
	else
		warn "$h points at $(joined "$addrs"), but this machine's own addresses are $(joined "$(grep -v -e '^127\.' -e '^::1$' -e '^fe80:' <<<"$mine" || true)")."
		info "If this machine is behind a router or a cloud's NAT (a home server; some clouds give only a private address),"
		info "the record must name the public address that forwards ports 80 and 443 here. Otherwise fix the DNS record:"
		info "the certificate cannot be issued until it points here."
	fi
}
# edge_cert: what the edge's log says about the certificate: "obtained", "failed" or "" (nothing yet).
edge_cert() {
	local log
	log="$(docker compose logs --no-color --tail 2000 edge 2>/dev/null || true)"
	if grep -q 'certificate obtained successfully' <<<"$log"; then
		echo obtained
	elif grep -q -e 'could not get certificate from issuer' -e 'challenge failed' -e '"msg":"will retry"' <<<"$log"; then
		echo failed
	fi
}
# local_https HOST: this machine's own edge answers https://HOST with a certificate this
# computer trusts (curl to 127.0.0.1, so it needs no DNS).
local_https() {
	command -v curl >/dev/null 2>&1 &&
		curl -sS -o /dev/null --max-time 10 --resolve "$1:443:127.0.0.1" "https://$1/healthz" 2>/dev/null
}
edge_next() {
	printf '%s' "docker compose logs edge shows why. Check: the DNS record of $1 names this server; ports 80 and 443 are open to it (firewall, cloud security group, router); Let's Encrypt's rate limits (too many tries for one name: wait an hour). Caddy keeps trying by itself. Never delete the edge-certs volume."
}
# Waits up to EDGE_WAIT_S for the edge and its certificate; reports a problem when it fails.
check_edge() {
	local h=$1 end=$((SECONDS + EDGE_WAIT_S)) s="" c=""
	while :; do
		s="$(service_state edge)"
		if [[ $s == running* ]]; then
			c="$(edge_cert)"
			if [[ $c == obtained ]] || local_https "$h"; then
				info "edge: running; HTTPS certificate for $h obtained"
				return 0
			fi
			[[ $c == failed ]] && break
		fi
		((SECONDS >= end)) && break
		sleep "$POLL_S"
	done
	if [[ $s != running* ]]; then
		problem "edge: not running (${s:-no container})." "docker compose logs edge shows why; port 80 or 443 may be taken by another program (sudo ss -ltnp)."
	elif [[ $c == failed ]]; then
		problem "edge: running, but the certificate for $h could not be obtained yet." "$(edge_next "$h")"
	else
		warn "edge: running; its log shows no certificate yet (docker compose logs edge). Caddy keeps trying by itself."
	fi
}
# check_edge_state HOST: --check's read-only look at the edge, without waiting.
check_edge_state() {
	local h=$1 s c
	s="$(service_state edge)"
	if [[ $s != running* ]]; then
		problem "edge: ${s:-no container}." "docker compose logs edge edge-config; then docker compose up -d (port 80 or 443 may be taken by another program: sudo ss -ltnp)."
	else
		c="$(edge_cert)"
		if [[ -n $h ]] && local_https "$h"; then
			info "edge: running; it serves https://$h with a valid certificate"
		elif [[ $c == obtained ]]; then
			info "edge: running; its log shows the certificate was obtained"
		elif [[ $c == failed ]]; then
			problem "edge: running, but its log shows the certificate for ${h:-DOMAIN} could not be obtained." "$(edge_next "${h:-DOMAIN}")"
		else
			warn "edge: running; its recent log says nothing about the certificate (after a restart Caddy reuses the saved one quietly)."
		fi
	fi
	s="$(service_state tunnel)"
	if [[ -n $s ]]; then
		problem "tunnel: $s, although this server uses its own domain." "docker compose rm -sf tunnel"
	fi
}

# --- git ----------------------------------------------------------------------
in_git() { git rev-parse --git-dir >/dev/null 2>&1; }
current_tag() { git describe --tags --exact-match HEAD 2>/dev/null || true; }
local_changes() { git status --porcelain --untracked-files=no 2>/dev/null || true; }

# --- install ------------------------------------------------------------------
HOST=""
AUTH=""
TZNAME=""
KEY=""
TOKEN=""
EMAIL=""

ask_https() { # ask_https DEFAULT(tunnel|domain) -> HTTPS
	local def=1 a
	[[ $1 == domain ]] && def=2
	echo "How Claude reaches this server over HTTPS:" >&2
	echo "  1 = a Cloudflare Tunnel: no open port; needs a domain on Cloudflare, and Cloudflare sees the traffic." >&2
	echo "  2 = a domain pointed at this server: its DNS record names this machine, ports 80 and 443 are open" >&2
	echo "      to it (a VPS, or a router that forwards them); HTTPS ends on this machine. docs/deploy-docker.md" >&2
	while :; do
		ask "HTTPS, 1 or 2" "$def"
		a="$(lower "$REPLY_TEXT")"
		case "$a" in
		1 | tunnel) HTTPS=tunnel; return 0 ;;
		2 | domain) HTTPS=domain; return 0 ;;
		esac
		echo "Type 1 or 2." >&2
	done
}
ask_host() {
	local def=$1 h
	while :; do
		if [[ $HTTPS == domain ]]; then
			ask "Domain name for the server (its DNS A record points at this machine, e.g. coach.example.com)" "$def"
		else
			ask "Public host name for the server (a subdomain of your domain on Cloudflare, e.g. coach.example.com)" "$def"
		fi
		if parse_host "$REPLY_TEXT"; then HOST=$PARSED_HOST; return 0; fi
		echo "Not usable: $HOST_ERROR." >&2
	done
}
ask_email() {
	local def=$1
	echo "Let's Encrypt can email you about the certificate (for example if renewing it fails). Optional." >&2
	while :; do
		ask "Email for Let's Encrypt (Enter for none, - to clear)" "$def"
		[[ $REPLY_TEXT == - ]] && REPLY_TEXT=""
		if [[ -z $REPLY_TEXT ]] || email_ok "$REPLY_TEXT"; then EMAIL=$REPLY_TEXT; return 0; fi
		echo "That is not an email address such as you@example.com." >&2
	done
}
ask_auth() {
	local def=${1:-key} a
	echo "Garmin mode: key = a Garmin Personal API key (recommended: nothing to log in to, fewer tools);" >&2
	echo "             full = log in to Garmin once with your email and password (every tool). docs/garmin-login.md" >&2
	while :; do
		ask "Garmin mode, key or full" "$def"
		a="$(lower "$REPLY_TEXT")"
		if [[ $a == key || $a == full ]]; then AUTH=$a; return 0; fi
		echo "Type key or full." >&2
	done
}
ask_tz() {
	local def=$1
	while :; do
		ask "Time zone, an IANA name such as Europe/London" "$def"
		if [[ -n $REPLY_TEXT ]] && valid_tz "$REPLY_TEXT"; then TZNAME=$REPLY_TEXT; return 0; fi
		echo "That is not a time zone name on this machine (match the case, e.g. Europe/London)." >&2
	done
}
ask_key() { # ask_key KEEP(1: Enter keeps the current key)
	while :; do
		if [[ $1 == 1 ]]; then ask_secret "Garmin Personal API key (Enter keeps the current one)"; else ask_secret "Garmin Personal API key"; fi
		if [[ -z $REPLY_SECRET && $1 == 1 ]]; then KEY=""; return 0; fi
		if key_ok "$REPLY_SECRET"; then KEY=$REPLY_SECRET; REPLY_SECRET=""; return 0; fi
		echo "Not used: $KEY_ERROR." >&2
	done
}
ask_token() {
	echo "The tunnel token: in Cloudflare, the install command for your tunnel ends with --token and the token. Paste only the token." >&2
	while :; do
		ask_secret "Cloudflare tunnel token"
		if token_ok "$REPLY_SECRET"; then TOKEN=$REPLY_SECRET; REPLY_SECRET=""; return 0; fi
		echo "That does not look like a tunnel token (base64 text, no spaces). Copy only the part after --token." >&2
	done
}

write_new_env() {
	{
		printf '%s\n' "# Settings for this server, written by scripts/setup.sh (docs/deploy-docker.md)." \
			"# It holds secrets: keep it private (mode 600); never commit, share or paste it." \
			"# .env.example lists every other setting. After a change, run:" \
			"#   docker compose up -d --force-recreate app" \
			"# A value that contains \$ goes in single quotes, e.g. NAME='a\$b'." \
			"" \
			"# The owner secret you type on the server's sign-in page when Claude connects." \
			"# Read it with: grep '^OWNER_SECRET=' .env"
		printf 'OWNER_SECRET=%s\n' "$1"
		printf '%s\n' "" "# How this server reads Garmin: key or full (docs/garmin-login.md)."
		printf 'GARMIN_AUTH=%s\n' "$AUTH"
		if [[ $AUTH == key ]]; then
			printf '%s\n' "# The Garmin Personal API key: a secret like a password."
			printf "GARMIN_PERSONAL_API_KEY='%s'\n" "$KEY"
		fi
		if [[ $HTTPS == domain ]]; then
			printf '%s\n' "" "# This server's public https origin: https:// and its domain name."
		else
			printf '%s\n' "" "# This server's public https origin: https:// and the tunnel's host name."
		fi
		printf 'PUBLIC_URL=https://%s\n' "$HOST"
		printf '%s\n' "" "# Your IANA time zone, for \"today\" in the daily and weekly status."
		printf 'REPORT_TZ=%s\n' "$TZNAME"
		if [[ $HTTPS == domain ]]; then
			printf '%s\n' "" "# HTTPS from a domain pointed at this server (docs/deploy-docker.md): Docker Compose" \
				"# reads COMPOSE_FILE and adds compose.caddy.yaml, the Caddy edge that gets the certificate" \
				"# for DOMAIN (the host name in PUBLIC_URL). ACME_EMAIL is optional. Only these two reach" \
				"# the edge. To use a Cloudflare Tunnel instead, run scripts/setup.sh again and choose 1."
			printf 'COMPOSE_FILE=%s\n' "$CADDY_COMPOSE_FILE"
			printf 'DOMAIN=%s\n' "$HOST"
			printf 'ACME_EMAIL=%s\n' "$EMAIL"
		fi
	} | write_private .env
}

do_install() {
	local e_secret="" e_auth="" e_tz="" e_url="" e_key="" e_host="" missing=() keep_env=0 change=0 t_token="" def_tz=""
	local weak_secret=0
	local e_mode="" e_domain="" e_cf="" e_email="" h_want="" cf_own=0 s_want=""
	say "Checks"
	check_docker
	info "docker compose: OK"
	s_want="$(source_wanted)" || die "SETUP_SOURCE must be image or build. Nothing was changed."
	SOURCE="${s_want:-$(env_source .env)}"
	if [[ $SOURCE == build ]] && ((COMPOSE_MAJOR == 2 && COMPOSE_MINOR < 24)); then
		die "Building from this checkout needs Docker Compose 2.24 or newer (this is $COMPOSE_MAJOR.$COMPOSE_MINOR). Update Docker, or run the published image (SETUP_SOURCE=image). Nothing was changed."
	fi
	if in_git; then
		[[ -n $(current_tag) ]] || warn "This checkout is not at a release tag. Use one: git fetch --tags && git checkout vX.Y.Z (the newest on the Releases page)."
		if [[ -n $(local_changes) ]]; then
			if [[ $SOURCE == build ]]; then
				warn "This checkout has local changes (git status). The build uses them as they are."
			else
				warn "This checkout has local changes (git status). The server runs the published image, not this code (SETUP_SOURCE=build builds it)."
			fi
		fi
	else
		warn "This folder is not a git clone: --upgrade will not work. Clone the repository instead (docs/deploy-docker.md)."
	fi
	if [[ $NONINTERACTIVE != 1 && ! -t 0 ]]; then
		die "Run this in a terminal, or set SETUP_NONINTERACTIVE=1 with SETUP_HTTPS, SETUP_HOST, SETUP_AUTH, SETUP_TZ, SETUP_KEY and SETUP_TUNNEL_TOKEN or SETUP_ACME_EMAIL (scripts/setup.sh, top)."
	fi
	if [[ $NONINTERACTIVE == 1 ]]; then
		h_want="$(history_wanted)" || die "SETUP_HISTORY must be yes or no. Nothing was changed."
		# The refusals come first, so a refused run changes nothing.
		[[ -z $h_want ]] || history_precheck "$h_want"
	fi

	say "HTTPS"
	[[ -f .env ]] && e_mode="$(env_mode .env)"
	if [[ $NONINTERACTIVE == 1 ]]; then
		HTTPS="$(lower "$(trim "${SETUP_HTTPS:-${e_mode:-tunnel}}")")"
		[[ $HTTPS == tunnel || $HTTPS == domain ]] || die "SETUP_HTTPS must be tunnel or domain. Nothing was changed."
	else
		ask_https "${e_mode:-tunnel}"
	fi
	if [[ $HTTPS == domain ]]; then
		if ((COMPOSE_MAJOR == 2 && COMPOSE_MINOR < 24)); then
			die "A domain on this server needs Docker Compose 2.24 or newer (this is $COMPOSE_MAJOR.$COMPOSE_MINOR). Update Docker, or use the Cloudflare Tunnel. Nothing was changed."
		fi
		info "A domain pointed at this server: Caddy gets the certificate; HTTPS ends on this machine."
	else
		info "A Cloudflare Tunnel: no open port; Cloudflare gives the HTTPS address."
	fi

	say "Settings (.env)"
	if [[ -f .env ]]; then
		e_secret="$(env_get .env OWNER_SECRET || true)"
		e_auth="$(lower "$(trim "$(env_get .env GARMIN_AUTH || true)")")"
		e_tz="$(trim "$(env_get .env REPORT_TZ || true)")"
		e_url="$(trim "$(env_get .env PUBLIC_URL || true)")"
		e_key="$(trim "$(env_get .env GARMIN_PERSONAL_API_KEY || true)")"
		if secret_weak "$e_secret"; then
			weak_secret=1
			missing+=("OWNER_SECRET (easy to guess: this version does not start with it)")
		elif ! secret_ok "$e_secret"; then
			missing+=(OWNER_SECRET)
		fi
		[[ $e_auth == key || $e_auth == full ]] || missing+=(GARMIN_AUTH)
		{ [[ -n $e_tz ]] && valid_tz "$e_tz"; } || missing+=(REPORT_TZ)
		if [[ $e_url == https://* ]] && parse_host "$e_url"; then e_host=$PARSED_HOST; else e_host=""; missing+=(PUBLIC_URL); fi
		if [[ $e_auth == key ]] && ! key_ok "$e_key"; then missing+=(GARMIN_PERSONAL_API_KEY); fi
		if [[ $e_auth == full && -n $e_key ]]; then missing+=("GARMIN_PERSONAL_API_KEY (must be empty in full mode)"); fi
		e_cf="$(trim "$(env_get .env COMPOSE_FILE || true)")"
		e_domain="$(lower "$(trim "$(env_get .env DOMAIN || true)")")"
		e_email="$(trim "$(env_get .env ACME_EMAIL || true)")"
		# A COMPOSE_FILE line of your own is never rewritten: compose_file_precheck (below) names the one to use.
		if compose_file_ours "$e_cf"; then cf_own=0; else cf_own=1; fi
		if [[ $HTTPS == domain ]]; then
			[[ $cf_own == 1 || $e_cf == "$CADDY_COMPOSE_FILE" || $e_cf == "$CADDY_COMPOSE_FILE":* ]] || missing+=(COMPOSE_FILE)
			[[ -n $e_host && $e_domain == "$e_host" ]] || missing+=("DOMAIN (the host name in PUBLIC_URL)")
			[[ -z $e_email ]] || email_ok "$e_email" || { e_email=""; missing+=(ACME_EMAIL); }
		elif [[ $e_mode == domain && $cf_own == 0 ]]; then
			missing+=("COMPOSE_FILE (it adds compose.caddy.yaml, for a domain on this server; the tunnel needs it gone)")
		fi
		if ((${#missing[@]} == 0)); then
			if [[ $HTTPS == domain ]]; then
				info ".env has OWNER_SECRET, GARMIN_AUTH, REPORT_TZ, PUBLIC_URL, COMPOSE_FILE and DOMAIN (host $e_host, mode $e_auth, zone $e_tz)."
			else
				info ".env has OWNER_SECRET, GARMIN_AUTH, REPORT_TZ and PUBLIC_URL (host $e_host, mode $e_auth, zone $e_tz)."
			fi
			if yes_no "Keep the settings in .env as they are?" y; then keep_env=1; fi
		else
			info ".env exists; missing or not valid: ${missing[*]}."
			if [[ $NONINTERACTIVE == 1 ]]; then
				die "SETUP_NONINTERACTIVE=1 never changes an existing .env. Fix those settings, or move .env away and run this again. Nothing was changed."
			fi
			yes_no "Fill in those settings in .env (other lines stay)?" y || die "Nothing was changed."
		fi
		change=$((1 - keep_env))
	fi

	if [[ $keep_env == 1 ]]; then
		HOST=$e_host AUTH=$e_auth TZNAME=$e_tz EMAIL=$e_email
		[[ $(file_mode .env) == 600 ]] || { chmod 600 .env; info "Made .env private (mode 600)."; }
	else
		def_tz="$(detect_tz)"
		if [[ $NONINTERACTIVE == 1 ]]; then
			parse_host "${SETUP_HOST:-}" || die "SETUP_HOST: $HOST_ERROR. Nothing was changed."
			HOST=$PARSED_HOST
			AUTH="$(lower "$(trim "${SETUP_AUTH:-}")")"
			[[ $AUTH == key || $AUTH == full ]] || die "SETUP_AUTH must be key or full. Nothing was changed."
			TZNAME="$(trim "${SETUP_TZ:-$def_tz}")"
			{ [[ -n $TZNAME ]] && valid_tz "$TZNAME"; } || die "SETUP_TZ is not a time zone name on this machine (match the case, e.g. Europe/London). Nothing was changed."
			if [[ $AUTH == key ]]; then
				KEY="$(trim "${SETUP_KEY:-}")"
				key_ok "$KEY" || die "SETUP_KEY: $KEY_ERROR. Nothing was changed."
			fi
			if [[ $HTTPS == domain ]]; then
				EMAIL="$(trim "${SETUP_ACME_EMAIL:-}")"
				[[ -z $EMAIL ]] || email_ok "$EMAIL" || die "SETUP_ACME_EMAIL is not an email address such as you@example.com. Nothing was changed."
			fi
		else
			ask_host "${e_host:-}"
			[[ $HTTPS == domain ]] && ask_email "${e_email:-}"
			ask_auth "${e_auth:-key}"
			ask_tz "${e_tz:-$def_tz}"
			if [[ $AUTH == key ]]; then
				if [[ -n ${e_key:-} ]] && key_ok "$e_key"; then ask_key 1; else ask_key 0; fi
			fi
		fi
		local dots=${HOST//[!.]/}
		if [[ $HTTPS == tunnel ]] && ((${#dots} > 2)); then
			warn "$HOST is deeper than a first-level subdomain: Cloudflare's free certificate does not cover it (it needs an Advanced Certificate)."
		fi
	fi
	# Every refusal comes before the first write to .env, so a refused run changes nothing.
	if [[ $NONINTERACTIVE != 1 ]]; then
		h_want="$(ask_history)"
		history_precheck "$h_want"
	fi
	plan_writes_precheck "$AUTH"
	compose_file_precheck "$HTTPS" "${h_want:-$(env_history .env)}"
	if [[ $keep_env != 1 ]]; then
		if [[ $change == 1 ]]; then
			secret_ok "$e_secret" || { NEW_SECRET="$(new_owner_secret)" || die "Could not make an owner secret (/dev/urandom)."; env_set .env OWNER_SECRET "$NEW_SECRET"; }
			if [[ $weak_secret == 1 ]]; then
				warn "OWNER_SECRET was easy to guess, and this version does not start with it: .env has a new one. In Claude, reconnect the connector and sign in with the new secret."
			fi
			env_set .env GARMIN_AUTH "$AUTH"
			env_set .env PUBLIC_URL "https://$HOST"
			env_set .env REPORT_TZ "$TZNAME"
			if [[ $AUTH == key && -n $KEY ]]; then env_set .env GARMIN_PERSONAL_API_KEY "'$KEY'"; fi
			if [[ $AUTH == full && -n ${e_key:-} ]]; then env_unset .env GARMIN_PERSONAL_API_KEY; info "Removed GARMIN_PERSONAL_API_KEY: full mode does not start with it."; fi
			if [[ $HTTPS == domain ]]; then
				[[ $cf_own == 1 ]] || env_set .env COMPOSE_FILE "$CADDY_COMPOSE_FILE"
				env_set .env DOMAIN "$HOST"
				env_set .env ACME_EMAIL "$EMAIL"
			elif [[ $e_mode == domain && $cf_own == 0 ]]; then
				env_unset .env COMPOSE_FILE
				env_unset .env DOMAIN
				env_unset .env ACME_EMAIL
				info "Removed COMPOSE_FILE, DOMAIN and ACME_EMAIL: the tunnel does not use them."
			fi
			info "Updated .env (mode 600); other lines are kept."
		else
			NEW_SECRET="$(new_owner_secret)" || die "Could not make an owner secret (/dev/urandom)."
			write_new_env "$NEW_SECRET"
			info "Wrote .env (mode 600) with a new owner secret."
		fi
		KEY=""
	fi
	do_history "$h_want" "$keep_env" "$cf_own"
	do_source "$cf_own"

	if [[ $HTTPS == domain ]]; then
		say "DNS and ports"
		check_dns "$HOST"
		info "Open ports 80 and 443 (TCP; 443/UDP too, for HTTP/3) to this machine: in its firewall (ufw allow 80,443/tcp),"
		info "in your cloud's firewall or security group, or as a port forward on your router. Caddy needs port 80"
		info "for the certificate check, and Claude reaches the server on 443."
		[[ -f tunnel.env ]] && info "tunnel.env is not used with a domain on this server; it stays, in case you go back to the tunnel."
	else
		do_tunnel_env
	fi

	# One command for both sources: --build builds what compose.build.yaml (or compose.history-build.yaml)
	# names, and nothing when no file of COMPOSE_FILE has a build; a missing image is pulled.
	if [[ $SOURCE == build ]]; then
		say "Build and start (docker compose up -d --build; the first build takes a few minutes)"
	else
		say "Pull the published image and start (docker compose up -d --build)"
		pull_by_digest "$HISTORY" || die "Nothing was started."
	fi
	if ! docker compose up -d --build --remove-orphans; then
		if [[ $SOURCE == build ]]; then
			die "docker compose up failed. If app is unhealthy, docker compose logs app names the setting to fix in .env; then run this again."
		fi
		die "docker compose up failed. If the image could not be pulled, check the network and that this checkout is at a release tag (git describe --tags), or build it here instead: SETUP_SOURCE=build scripts/setup.sh. If app is unhealthy, docker compose logs app names the setting to fix in .env; then run this again."
	fi
	if [[ $HTTPS == domain ]]; then
		# A tunnel started before the switch to a domain would keep running: compose.caddy.yaml only stops new ones.
		docker compose rm -sf tunnel >/dev/null 2>&1 || true
	fi
	if wait_healthy; then
		info "app: healthy"
	else
		die "app is not healthy ($(service_state app)). docker compose logs app shows why (a launch: config error line names the setting). Fix .env and run this again."
	fi
	install_rest
}

do_tunnel_env() {
	local t_token keep_token=0
	say "Tunnel token (tunnel.env)"
	t_token="$(trim "$(env_get tunnel.env TUNNEL_TOKEN 2>/dev/null || true)")"
	if [[ -f tunnel.env ]] && token_ok "$t_token"; then
		yes_no "Keep the tunnel token in tunnel.env?" y && keep_token=1
	elif [[ -f tunnel.env ]]; then
		[[ $NONINTERACTIVE == 1 ]] && die "tunnel.env has no usable TUNNEL_TOKEN line, and SETUP_NONINTERACTIVE=1 never changes it. Fix it or remove it."
		yes_no "tunnel.env has no usable TUNNEL_TOKEN line. Replace it with a new token?" y || die "Kept tunnel.env as it is; the tunnel cannot start without a token."
	fi
	if [[ $keep_token == 1 ]]; then
		[[ $(file_mode tunnel.env) == 600 ]] || { chmod 600 tunnel.env; info "Made tunnel.env private (mode 600)."; }
		info "Kept tunnel.env."
	else
		if [[ $NONINTERACTIVE == 1 ]]; then
			TOKEN="$(trim "${SETUP_TUNNEL_TOKEN:-}")"
			token_ok "$TOKEN" || die "SETUP_TUNNEL_TOKEN is missing or does not look like a tunnel token."
		else
			ask_token
		fi
		printf 'TUNNEL_TOKEN=%s\n' "$TOKEN" | write_private tunnel.env
		TOKEN=""
		info "Wrote tunnel.env (mode 600)."
	fi
	t_token=""
}

# ask_history: the history question in a terminal; prints yes or no. The default is what .env has now.
ask_history() {
	local def=n
	echo "History search finds past weeks like this one (search_history, find_similar_weeks); in full mode it also" >&2
	echo "adds training plans you preview with Claude (nothing is written to Garmin). It adds a Postgres database," >&2
	echo "a worker that indexes your Garmin history in the background, and a daily scheduler. docs/deploy-docker.md" >&2
	[[ $(env_history .env) == yes ]] && def=y
	if yes_no "History search and training plans? (needs about 1 GB more RAM)" "$def"; then echo yes; else echo no; fi
}

# do_history WANT(yes|no|""; "" keeps it as it is, without a terminal) KEEP(1: .env was kept)
# OWN(1: COMPOSE_FILE is your own line, never rewritten): writes the history lines of .env and sets
# HISTORY. do_install has run the refusals (history_precheck and the rest) before any write.
do_history() {
	local want=$1 cur pw key cf plan writes
	say "History search and training plans (preview)"
	cur="$(env_history .env)"
	if [[ -z $want ]]; then
		want=$cur
		if [[ $2 == 1 ]]; then
			HISTORY=$cur
			if [[ $cur == yes ]]; then info "On, as in .env (SETUP_HISTORY=no turns it off)."; else info "Off (SETUP_HISTORY=yes turns it on)."; fi
			return 0
		fi
	fi
	HISTORY=$want
	if [[ $want == yes ]]; then
		if ! env_has .env HISTORY_SEARCH && ! env_has .env POSTGRES_PASSWORD; then
			printf '%s\n' "" "# History search and training plans (docs/deploy-docker.md): COMPOSE_FILE adds compose.history.yaml," \
				"# the database, the worker and the scheduler. POSTGRES_PASSWORD and HISTORY_TOKEN_KEY are secrets made" \
				"# by scripts/setup.sh. Keep this .env: the database cannot be opened without its POSTGRES_PASSWORD." >>.env
		fi
		pw="$(env_get .env POSTGRES_PASSWORD 2>/dev/null || true)"
		if [[ -z $pw ]]; then
			pw="$(new_pg_password)" || die "Could not make a database password (/dev/urandom)."
			env_set .env POSTGRES_PASSWORD "$pw"
			info "Made a new database password (POSTGRES_PASSWORD in .env; it is not shown)."
		else
			info "Kept the database password in .env."
		fi
		pw=""
		env_ensure .env HISTORY_SEARCH on
		if [[ $AUTH == full ]]; then
			key="$(trim "$(env_get .env HISTORY_TOKEN_KEY 2>/dev/null || true)")"
			if [[ -z $key ]]; then
				key="$(new_token_key)" || die "Could not make HISTORY_TOKEN_KEY (/dev/urandom, base64)."
				env_set .env HISTORY_TOKEN_KEY "$key"
				info "Made HISTORY_TOKEN_KEY (it seals the Garmin login the worker reads from the database; not shown)."
			else
				info "Kept HISTORY_TOKEN_KEY in .env."
			fi
			key=""
			plan="$(lower "$(trim "$(env_get .env PLAN_TOOLS 2>/dev/null || true)")")"
			if [[ $plan == off ]]; then
				info "PLAN_TOOLS=off in .env: kept off (set it to on for the training plans)."
			else
				env_ensure .env PLAN_TOOLS on
				info "History search and training plans on (PLAN_TOOLS=on: plans are previews; nothing is written to Garmin)."
			fi
		else
			info "Key mode: history search only. Training plans need GARMIN_AUTH=full: Garmin's Personal API key does not serve the plan's sources."
			# ACTIVITY_FEEDBACK needs PLAN_TRACKING: left alone, the app would not start.
			for plan in PLAN_TOOLS PLAN_TRACKING PLAN_WRITES ACTIVITY_FEEDBACK; do
				if env_has .env "$plan"; then
					env_unset .env "$plan"
					info "Removed $plan: the plan tools need full mode."
				fi
			done
		fi
		writes="$(lower "$(trim "$(env_get .env PLAN_WRITES 2>/dev/null || true)")")"
		if [[ $writes == on ]]; then info "PLAN_WRITES=on is in .env (you set it; this script never turns it on)."; fi
	else
		# Each of these needs the database (ACTIVITY_FEEDBACK through PLAN_TRACKING): left alone, the app would not start.
		for plan in HISTORY_SEARCH PLAN_TOOLS PLAN_TRACKING PLAN_WRITES CHECKIN ACTIVITY_FEEDBACK ANALYSIS_STORE; do
			if env_has .env "$plan"; then env_unset .env "$plan"; fi
		done
		if [[ $cur == yes ]]; then
			info "Turned off: removed HISTORY_SEARCH, CHECKIN, ANALYSIS_STORE and the plan switches; db, worker and scheduler stop."
			info "Kept: the database volume $(db_volume) and its POSTGRES_PASSWORD (and HISTORY_TOKEN_KEY) in .env,"
			info "so turning it on again finds your history. To delete the history for good, after this run:"
			info "  docker volume rm $(db_volume) $(project_name)_worker-data"
		else
			info "Off. Turn it on later: run scripts/setup.sh again and answer yes."
		fi
	fi
	if [[ $3 == 1 ]]; then
		info "Kept your own COMPOSE_FILE line in .env."
		return 0
	fi
	cf="$(compose_file_for "$HTTPS" "$HISTORY")"
	if [[ -n $cf ]]; then
		env_ensure .env COMPOSE_FILE "$cf"
	elif env_has .env COMPOSE_FILE; then
		env_unset .env COMPOSE_FILE
	fi
}

# do_source OWN(1: COMPOSE_FILE is your own line, never rewritten): says where the server's image comes
# from and makes the COMPOSE_FILE line of .env fit it. do_install has refused an own line that does not
# fit (compose_file_precheck) before any write.
do_source() {
	local cf
	say "Image"
	if [[ $SOURCE == build ]]; then
		info "Built from this checkout (COMPOSE_FILE adds $(build_file_for "$HISTORY")). The published image: SETUP_SOURCE=image scripts/setup.sh"
	else
		info "The image this release published, by its exact version (compose.yaml). To build from this checkout: SETUP_SOURCE=build scripts/setup.sh"
		image_overrides "$HISTORY" info
	fi
	[[ $1 == 1 ]] && return 0
	cf="$(compose_file_for "$HTTPS" "$HISTORY")"
	if [[ -n $cf ]]; then
		env_ensure .env COMPOSE_FILE "$cf"
	elif env_has .env COMPOSE_FILE; then
		env_unset .env COMPOSE_FILE
	fi
}

# check_history_services: after a start, the database, the worker and the scheduler (problems, never fatal).
check_history_services() {
	local s name
	if wait_db; then
		info "db: running, healthy"
	else
		s="$(service_state db)"
		problem "db: ${s:-no container}." "docker compose logs db"
	fi
	for name in worker scheduler; do
		s="$(service_state "$name")"
		case "$s" in
		running*) info "$name: running" ;;
		*) problem "$name: ${s:-no container}." "docker compose logs $name (a launch: config error line names the setting to fix in .env)" ;;
		esac
	done
}
# wait_db: waits up to WAIT_S for a healthy db container.
wait_db() {
	local end=$((SECONDS + WAIT_S)) s
	while :; do
		s="$(service_state db)"
		[[ $s == "running healthy" ]] && return 0
		((SECONDS >= end)) && return 1
		sleep "$POLL_S"
	done
}

install_rest() {
	local code
	code="$(readyz_code)"
	if [[ $AUTH == full ]]; then
		if [[ $code == 200 ]]; then
			info "/readyz: ready (a Garmin login is already on the volume)"
		elif [[ $code == 503retrying ]]; then
			info "/readyz: not ready: Garmin did not answer when the server started. It tries again by itself; do not log in again."
		else
			info "/readyz: not ready ($code): full mode needs the one-time Garmin login."
			if [[ $NONINTERACTIVE != 1 ]] && yes_no "Run the Garmin login now (your Garmin email, password and MFA code)?" y; then
				docker compose exec app garmin-mcp-auth --token-path /data/tokens || warn "The login did not finish. Run it again later: docker compose exec app garmin-mcp-auth --token-path /data/tokens"
				info "The server picks the login up by itself in about 30 seconds."
			else
				info "Run it later, in this folder: docker compose exec app garmin-mcp-auth --token-path /data/tokens"
			fi
		fi
	elif [[ $code == 200 ]]; then
		info "/readyz: ready (Garmin did not refuse the key, or a saved access token was reused)"
	else
		problem "/readyz: not ready ($code): Garmin refused the key, or could not be reached." "docker compose logs app; make a new key (docs/maintenance.md, Renew the Garmin key), then run this again with a fresh .env or follow Manual setup."
	fi

	if [[ $HTTPS == domain ]]; then
		say "HTTPS (the Caddy edge)"
		check_edge "$HOST"
	else
		say "Tunnel"
		check_tunnel
	fi

	if [[ $HISTORY == yes ]]; then
		say "History search (database, worker, scheduler)"
		check_history_services
		info "The worker indexes your Garmin history in the background (Garmin calls only from 12:00 to 22:00 in REPORT_TZ)."
		info "In claude.ai, choose Refresh tools list on the connector to see the new tools."
	fi

	local url="https://$HOST/mcp"
	say "Connect Claude"
	info "Connector URL (exactly, no trailing slash): $url"
	info "Add it in claude.ai with one click:"
	info "  https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=Coach%20MCP%20for%20Garmin&connectorUrl=$(pct "$url")"
	info "Then Connect, check the address bar shows https://$HOST, type the owner secret and Approve (docs/connect-claude.md)."
	if [[ $HTTPS == domain ]]; then
		info "Keep ports 80 and 443 open to this machine: Caddy renews the certificate by itself through them."
		info "Never delete the edge-certs volume (Let's Encrypt limits new certificates for one name)."
	else
		info "In Cloudflare, for this host: no Access application, Bot Fight Mode off, the AI agent policy not on Block,"
		info "no Under Attack mode (docs/deploy-docker.md, Cloudflare settings that block Claude)."
	fi
	info "Check everything later: scripts/setup.sh --check"
	# The new secret goes to a terminal only: output kept in a file or a pipe (CI,
	# a provisioning log, cloud-init) must not carry it, as in scripts/deploy.sh.
	if [[ -n $NEW_SECRET && -t 1 ]]; then
		say "Your owner secret (save it now in your password manager; it is not shown again)"
		printf '    %s\n' "$NEW_SECRET"
		info "You type it on the server's sign-in page when Claude connects. Later: grep '^OWNER_SECRET=' .env"
		NEW_SECRET=""
	elif [[ -n $NEW_SECRET ]]; then
		say "A new owner secret is in .env (not printed: the output is not a terminal)"
		info "Read it on this machine with: grep '^OWNER_SECRET=' .env"
		info "You type it on the server's sign-in page when Claude connects."
		NEW_SECRET=""
	else
		info "The owner secret is unchanged: grep '^OWNER_SECRET=' .env"
	fi
	if ((PROBLEMS > 0)); then
		say "Set up with $PROBLEMS problem(s) above."
		return 1
	fi
	say "Done."
}

# --- check --------------------------------------------------------------------
# check_source: --check's look at where the image comes from (SOURCE and HISTORY are set).
check_source() {
	local cf name img want other order
	cf="$(trim "$(env_get .env COMPOSE_FILE 2>/dev/null || true)")"
	order="$(compose_file_order "$cf")"
	[[ -z $order ]] || problem "COMPOSE_FILE has $order: a build file must come after the file it overrides, or the build is tagged with the published image's name." "Move the build file to the end of the COMPOSE_FILE line in .env; then docker compose up -d --build."
	if [[ $SOURCE == build ]]; then
		want="$(build_file_for "$HISTORY" build)"
		if [[ $want == "$BUILD_FILE" ]]; then other=$HISTORY_BUILD_FILE; else other=$BUILD_FILE; fi
		if [[ :$cf: == *:"$want":* && :$cf: != *:"$other":* ]]; then
			info "Image: built from this checkout (COMPOSE_FILE adds $want)"
		elif [[ $HISTORY == yes ]]; then
			problem "COMPOSE_FILE builds with $BUILD_FILE, but history search needs $HISTORY_BUILD_FILE instead (it builds the app with the history packages)." "SETUP_SOURCE=build scripts/setup.sh, or change the line in .env; then docker compose up -d --build."
		else
			problem "COMPOSE_FILE builds with $HISTORY_BUILD_FILE, which is for history search; without it the build file is $BUILD_FILE." "SETUP_SOURCE=build scripts/setup.sh, or change the line in .env; then docker compose up -d --build."
		fi
		return 0
	fi
	info "Image: the one this release published, by its exact version (compose.yaml)"
	# Only the setting in effect is judged: COACH_HISTORY_IMAGE with history search, else COACH_IMAGE.
	name="$(image_var "$HISTORY")"
	image_overrides "$HISTORY" :
	img=$IMAGE_OVERRIDE
	[[ -n $img ]] || return 0
	if [[ $img == *@sha256:* ]]; then
		info "$name: set in .env, pinned by digest; an upgrade does not change it"
	elif [[ $img =~ :[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
		info "$name: set in .env ($img); an upgrade does not change it"
	else
		warn "$name in .env ($img) names no exact version: the server can change without an upgrade. Use X.Y.Z, or remove the line."
	fi
}

# check_history_settings AUTH: --check's look at the history lines of .env, by name only; sets HISTORY.
check_history_settings() {
	local auth=$1 cf v name
	cf="$(trim "$(env_get .env COMPOSE_FILE 2>/dev/null || true)")"
	v="$(lower "$(trim "$(env_get .env HISTORY_SEARCH 2>/dev/null || true)")")"
	if [[ $cf != *"$HISTORY_FILE"* ]]; then
		HISTORY=no
		if [[ $v == on ]]; then
			problem "HISTORY_SEARCH=on, but COMPOSE_FILE does not add $HISTORY_FILE: the app would not start (no database)." \
				"Run scripts/setup.sh and answer the history question (yes adds the database, no removes the line)."
		else
			info "History search: off"
		fi
		for name in CHECKIN ANALYSIS_STORE ACTIVITY_FEEDBACK; do
			v="$(lower "$(trim "$(env_get .env "$name" 2>/dev/null || true)")")"
			if [[ $v == on ]]; then
				problem "$name=on, but COMPOSE_FILE does not add $HISTORY_FILE: the app would not start (no database)." \
					"Answer yes to the history question of scripts/setup.sh, or remove the $name line."
			fi
		done
		return 0
	fi
	HISTORY=yes
	info "History search: on (COMPOSE_FILE adds $HISTORY_FILE)"
	if [[ $v == on ]]; then info "HISTORY_SEARCH: on"; else problem "HISTORY_SEARCH: not on, although COMPOSE_FILE adds $HISTORY_FILE." "Run scripts/setup.sh and answer yes to the history question."; fi
	v="$(env_get .env POSTGRES_PASSWORD 2>/dev/null || true)"
	if pg_password_ok "$v"; then info "POSTGRES_PASSWORD: set"; else problem "POSTGRES_PASSWORD: missing or not 32-128 letters and digits." "Put back the .env you kept; on a new install, run scripts/setup.sh."; fi
	v="$(trim "$(env_get .env HISTORY_TOKEN_KEY 2>/dev/null || true)")"
	if [[ $auth == full ]]; then
		if token_key_ok "$v"; then info "HISTORY_TOKEN_KEY: set"; else problem "HISTORY_TOKEN_KEY: missing or not 32 bytes in base64 (full mode needs it)." "Remove the line and run scripts/setup.sh: it makes a new one."; fi
	fi
	v=""
	v="$(lower "$(trim "$(env_get .env PLAN_TOOLS 2>/dev/null || true)")")"
	if [[ $auth == key && $v == on ]]; then
		problem "PLAN_TOOLS=on in key mode: the server does not start (plans need GARMIN_AUTH=full)." "Run scripts/setup.sh: it removes the plan lines in key mode."
	elif [[ $v == on ]]; then
		info "PLAN_TOOLS: on (training plans, previews only)"
	else
		info "PLAN_TOOLS: off"
	fi
	v="$(lower "$(trim "$(env_get .env PLAN_WRITES 2>/dev/null || true)")")"
	if [[ $v == on ]]; then info "PLAN_WRITES: on (set by you; scripts/setup.sh never turns it on)"; fi
	v="$(lower "$(trim "$(env_get .env ACTIVITY_FEEDBACK 2>/dev/null || true)")")"
	if [[ $v == on && "$(lower "$(trim "$(env_get .env PLAN_TRACKING 2>/dev/null || true)")")" != on ]]; then
		problem "ACTIVITY_FEEDBACK=on without PLAN_TRACKING=on: the app would not start." \
			"Set PLAN_TRACKING=on (it needs PLAN_TOOLS=on and full mode), or remove the ACTIVITY_FEEDBACK line."
	fi
	return 0
}
# check_job_queue: --check's look at the worker's queue (history.jobs) through the db container:
# the jobs by status, and failed jobs as a problem. A queue it cannot read is not a problem.
check_job_queue() {
	local out line st n counts="" failed=0 ok=1
	out="$(docker compose exec -T db psql -U coach -d coach -Atc \
		"select status, count(*) from history.jobs group by 1 order by 1" 2>/dev/null)" || ok=0
	if [[ $ok == 1 ]]; then
		while IFS= read -r line; do
			line="${line%$'\r'}"
			[[ -z $line ]] && continue
			st="${line%%|*}" n="${line#*|}"
			if [[ $st =~ ^(queued|running|done|failed)$ && $n =~ ^[0-9]+$ ]]; then
				counts="${counts:+$counts, }$n $st"
				[[ $st == failed ]] && failed=$n
			else
				ok=0
			fi
		done <<<"$out"
	fi
	if [[ $ok != 1 ]]; then
		info "worker: running (job queue not readable)"
	elif [[ -z $counts ]]; then
		info "worker: running; job queue: empty (the scheduler adds the day's jobs)"
	else
		info "worker: running; job queue: $counts"
	fi
	if ((failed > 0)); then
		problem "worker: $failed failed job(s) in the queue." \
			"docker compose logs worker shows why; docs/history-worker.md (Watching it) shows how to list them and run one again."
	fi
	return 0
}
# check_history_state: --check's read-only look at db, worker and scheduler.
check_history_state() {
	local s log
	s="$(service_state db)"
	case "$s" in
	"running healthy") info "db: running, healthy" ;;
	*) problem "db: ${s:-no container}." "docker compose logs db; then docker compose up -d." ;;
	esac
	s="$(service_state worker)"
	if [[ $s == running* ]]; then
		check_job_queue
	else
		problem "worker: ${s:-no container}." "docker compose logs worker (a launch: config error line names the setting to fix in .env); then docker compose up -d."
	fi
	s="$(service_state scheduler)"
	if [[ $s == running* && $s != *unhealthy ]]; then # unhealthy: its last run failed
		log="$(docker compose logs --no-color --tail 2000 scheduler 2>/dev/null | grep -o 'enqueue: [0-9]* job(s) planned, [0-9]* new' | tail -n 1 || true)"
		if [[ -n $log ]]; then info "scheduler: running; last run: $log"; else warn "scheduler: running; its log shows no finished run yet (docker compose logs scheduler)."; fi
	else
		problem "scheduler: ${s:-no container}." "docker compose logs scheduler; then docker compose up -d."
	fi
}
do_check() {
	local auth="" url="" host="" secret="" tz="" key="" code="" s="" t_token="" v="" major="" minor="" rest=""
	say "Settings (names only)"
	if [[ ! -f .env ]]; then
		problem ".env is missing." "Run scripts/setup.sh."
	else
		[[ $(file_mode .env) == 600 ]] || problem ".env is readable by others (mode $(file_mode .env))." "chmod 600 .env"
		secret="$(env_get .env OWNER_SECRET || true)"
		if secret_ok "$secret"; then
			info "OWNER_SECRET: set"
		elif secret_weak "$secret"; then
			problem "OWNER_SECRET: easy to guess (repeats, runs such as abc or 123, or common words): this version does not start with it." "Run scripts/setup.sh: it puts a new one in .env; then reconnect Claude's connector and sign in with it."
		else
			problem "OWNER_SECRET: missing or not valid (32-256 characters, 12 different)." "Run scripts/setup.sh and let it fill it in."
		fi
		secret=""
		auth="$(lower "$(trim "$(env_get .env GARMIN_AUTH || true)")")"
		if [[ $auth == key || $auth == full ]]; then info "GARMIN_AUTH: set"; else problem "GARMIN_AUTH: missing or not key/full." "Set GARMIN_AUTH=key or GARMIN_AUTH=full in .env."; fi
		key="$(trim "$(env_get .env GARMIN_PERSONAL_API_KEY || true)")"
		if [[ $auth == key ]]; then
			if key_ok "$key"; then info "GARMIN_PERSONAL_API_KEY: set"; else problem "GARMIN_PERSONAL_API_KEY: missing or not valid." "Put the key in .env (docs/deploy-docker.md, Manual setup)."; fi
		elif [[ $auth == full && -n $key ]]; then
			problem "GARMIN_PERSONAL_API_KEY: set in full mode; the server does not start with it." "Delete that line in .env, then docker compose up -d --force-recreate app."
		fi
		key=""
		tz="$(trim "$(env_get .env REPORT_TZ || true)")"
		if [[ -n $tz ]] && valid_tz "$tz"; then info "REPORT_TZ: set"; else problem "REPORT_TZ: missing or not a time zone name." "Set REPORT_TZ in .env, such as Europe/London."; fi
		url="$(trim "$(env_get .env PUBLIC_URL || true)")"
		if [[ $url == https://* ]] && parse_host "$url"; then host=$PARSED_HOST; info "PUBLIC_URL: set"; else host=""; problem "PUBLIC_URL: missing or not https:// plus a host name." "Set PUBLIC_URL=https://<the server's host name> in .env."; fi
		HTTPS="$(env_mode .env)"
		SOURCE="$(env_source .env)"
		check_history_settings "$auth"
		check_source
	fi
	if [[ $HTTPS == domain ]]; then
		info "HTTPS: a domain pointed at this server (COMPOSE_FILE adds compose.caddy.yaml)"
		v="$(trim "$(env_get .env COMPOSE_FILE || true)")"
		if ! compose_file_ours "$v"; then
			info "COMPOSE_FILE: your own line ($v)"
		elif [[ $v != "$(compose_file_for domain "$HISTORY")" ]]; then
			problem "COMPOSE_FILE is $v, not $(compose_file_for domain "$HISTORY")." "Run scripts/setup.sh and let it fill it in."
		fi
		v="$(lower "$(trim "$(env_get .env DOMAIN || true)")")"
		if [[ -n $host && $v == "$host" ]]; then info "DOMAIN: set, the host name in PUBLIC_URL"; else problem "DOMAIN: missing or not the host name in PUBLIC_URL." "Set DOMAIN=<the host name in PUBLIC_URL> in .env, then docker compose up -d."; fi
		v="$(trim "$(env_get .env ACME_EMAIL || true)")"
		if [[ -z $v ]]; then info "ACME_EMAIL: not set (optional)"; elif email_ok "$v"; then info "ACME_EMAIL: set"; else problem "ACME_EMAIL: not an email address." "Fix or empty ACME_EMAIL in .env, then docker compose up -d --force-recreate edge."; fi
		v=""
		[[ -f tunnel.env ]] && info "tunnel.env: not used with a domain on this server"
	elif [[ ! -f tunnel.env ]]; then
		problem "tunnel.env is missing." "Run scripts/setup.sh."
	else
		[[ $(file_mode tunnel.env) == 600 ]] || problem "tunnel.env is readable by others (mode $(file_mode tunnel.env))." "chmod 600 tunnel.env"
		t_token="$(trim "$(env_get tunnel.env TUNNEL_TOKEN || true)")"
		if token_ok "$t_token"; then info "TUNNEL_TOKEN: set"; else problem "TUNNEL_TOKEN: missing or not a token." "rm tunnel.env, then scripts/setup.sh asks for the token."; fi
		t_token=""
	fi

	say "Docker"
	if ! command -v docker >/dev/null 2>&1; then
		problem "Docker is not installed." "Install Docker, then run scripts/setup.sh."
	elif ! v="$(docker compose version --short 2>/dev/null)" || [[ -z $v ]]; then
		problem "docker compose is missing (docker-compose v1 is not supported)." "Install the Docker Compose plugin 2.20 or newer."
	else
		v="$(trim "${v#v}")"; major="${v%%.*}"; rest="${v#*.}"; minor="${rest%%.*}"
		if [[ $major =~ ^[0-9]+$ && $minor =~ ^[0-9]+$ ]] && ((major > 2 || (major == 2 && minor >= 20))); then
			info "docker compose $v: OK"
		else
			problem "Docker Compose $v is older than 2.20." "Update Docker or the docker-compose-plugin package."
		fi
		if ! docker info >/dev/null 2>&1; then
			problem "Docker is not running." "Start Docker."
		else
			s="$(service_state app)"
			case "$s" in
			"running healthy") info "app: running, healthy" ;;
			"") problem "app: no container." "scripts/setup.sh (or docker compose up -d --build)." ;;
			*) problem "app: $s." "docker compose logs app shows why; after fixing .env: docker compose up -d --force-recreate app." ;;
			esac
			if [[ $HISTORY == yes ]]; then check_history_state; fi
			if [[ $HTTPS == domain ]]; then
				check_edge_state "$host"
			else
				s="$(service_state tunnel)"
				if [[ $s == running* ]] && tunnel_connected; then
					info "tunnel: running, connected"
				elif [[ $s == running* ]]; then
					warn "tunnel: running; its log shows no connection to Cloudflare (docker compose logs tunnel)."
				else
					problem "tunnel: ${s:-no container}." "docker compose logs tunnel; a wrong token: rm tunnel.env and run scripts/setup.sh."
				fi
			fi
			if [[ $(service_state app) == running* ]]; then
				code="$(readyz_code)"
				if [[ $code == 200 ]]; then
					info "/readyz: 200, ready"
				elif [[ $code == 503retrying ]]; then
					problem "/readyz: 503: Garmin did not answer when the server started." "Wait: the server tries again by itself; do not log in again (docs/maintenance.md)."
				elif [[ $code == 503 && $auth == full ]]; then
					problem "/readyz: 503: no Garmin login yet, or it is still loading." "docker compose exec app garmin-mcp-auth --token-path /data/tokens, then wait 30 seconds."
				elif [[ $code == 503 ]]; then
					problem "/readyz: 503: Garmin refused the key." "Make a new key (docs/maintenance.md, Renew the Garmin key)."
				else
					problem "/readyz: no answer (${code:-none})." "docker compose logs app"
				fi
				garmin_status_check
				app_config_check
			fi
		fi
	fi

	say "Public URL"
	if [[ -n ${host:-} && $HTTPS == domain ]]; then
		check_dns "$host"
	fi
	if [[ -z ${host:-} ]]; then
		info "Skipped: no usable PUBLIC_URL."
	elif ! command -v curl >/dev/null 2>&1; then
		info "Skipped: curl is not installed."
	elif ! curl -sS -o /dev/null --max-time 10 "https://$host/healthz" 2>/dev/null; then
		if [[ $HTTPS == domain ]]; then
			problem "This computer cannot reach the server's public URL." "Check the edge (above), the DNS record of $host, and that ports 80 and 443 are open to this machine (firewall, cloud security group, router). From inside the same network, a router may not loop back: try from another network."
		else
			problem "This computer cannot reach the server's public URL." "Check the tunnel (above), the route in Cloudflare (Networking, Tunnels, your tunnel, Routes: http://app:8080) and the DNS record."
		fi
	else
		local unready=()
		[[ ${auth:-} == full && ${code:-} == 503* ]] && unready=(--expect-unready)
		if ./scripts/test-connector.sh ${unready[@]+"${unready[@]}"} "https://$host"; then
			info "test-connector.sh: PASS"
		elif [[ $HTTPS == domain ]]; then
			problem "test-connector.sh found problems (above)." "docs/troubleshooting.md; docs/deploy-docker.md."
		else
			problem "test-connector.sh found problems (above)." "docs/troubleshooting.md; Cloudflare settings: docs/deploy-docker.md."
		fi
	fi
	echo
	if ((PROBLEMS > 0)); then
		echo "check: $PROBLEMS problem(s)"
		return 1
	fi
	echo "check: OK"
}

# --- backup and restore -------------------------------------------------------
need_files() {
	if [[ -f .env && $(env_mode .env) == domain ]]; then return 0; fi
	[[ -f .env && -f tunnel.env ]] || die "Run this in the project folder, after scripts/setup.sh (it needs .env and tunnel.env)."
}
# history_on: .env adds compose.history.yaml (the database exists only then).
history_on() { [[ -f .env && $(trim "$(env_get .env COMPOSE_FILE 2>/dev/null || true)") == *"$HISTORY_FILE"* ]]; }
# db_file_for BACKUP: the history-db dump that belongs to a coach-data backup (same folder, same time stamp).
db_file_for() {
	local base=${1##*/} dir
	dir="$(dirname "$1")"
	base=${base#coach-data-}
	printf '%s/history-db-%s.dump' "$dir" "${base%.tar.gz}"
}
# db_up: starts db alone when it is not running (sets DB_STARTED=1), and waits until it is healthy.
DB_STARTED=0
db_up() {
	DB_STARTED=0
	if [[ $(service_state db) != running* ]]; then
		docker compose up -d --no-deps db >/dev/null || return 1
		DB_STARTED=1
	fi
	wait_db
}
# backup_db FILE: a pg_dump of the whole history database (custom format) to FILE, mode 600.
# pg_dump reads one consistent snapshot, so app and worker keep running.
backup_db() {
	local file=$1 tmp="$1.part" magic=""
	say "Backup of the history database (pg_dump: the stored history, the job queue, the plans)"
	db_up || die "The database did not start (docker compose logs db). The coach-data backup was written; the database was not."
	if ! (umask 077 && docker compose exec -T db pg_dump -U coach -d coach --format=custom >"$tmp"); then
		rm -f "$tmp"
		if ((DB_STARTED)); then docker compose stop db >/dev/null 2>&1 || true; fi
		die "The database backup failed (docker compose logs db); the coach-data backup was written."
	fi
	if ((DB_STARTED)); then docker compose stop db >/dev/null 2>&1 || true; fi
	[[ -s $tmp ]] && magic="$(head -c 5 "$tmp")"
	if [[ $magic != PGDMP ]]; then
		rm -f "$tmp"
		die "The database backup is empty or broken; the coach-data backup was written."
	fi
	chmod 600 "$tmp" && mv -f "$tmp" "$file"
	info "Wrote $file (mode 600). It holds your stored history and, in full mode, the Garmin login sealed with HISTORY_TOKEN_KEY: keep it private."
}
do_backup() { # do_backup DIR; sets LAST_BACKUP
	local dir=${1:-backups} stamp file tmp running=0 dbfile=""
	need_files
	(umask 077 && mkdir -p "$dir") || die "Cannot make the folder $dir."
	stamp="$(date -u +%Y%m%d-%H%M%S)"
	file="$dir/coach-data-$stamp.tar.gz"
	local n=2
	while [[ -e $file || -e $(db_file_for "$file") ]]; do
		file="$dir/coach-data-$stamp-$n.tar.gz"
		n=$((n + 1))
	done
	tmp="$file.part"
	say "Backup of the coach-data volume (the Garmin login or key cache, and the sign-ins)"
	[[ $(service_state app) == running* ]] && running=1
	if ((running)); then
		info "Stopping app for a moment, so the sign-in database is copied whole."
		docker compose stop app >/dev/null || die "Could not stop app."
	fi
	# The app's own image (no other image), with tar as its entry point; it writes the archive to stdout.
	if (umask 077 && docker compose run --rm --no-deps -T --entrypoint tar app -czf - -C /data . >"$tmp"); then
		:
	else
		rm -f "$tmp"
		((running)) && docker compose up -d >/dev/null 2>&1
		die "The backup failed; nothing was written."
	fi
	((running)) && { docker compose up -d >/dev/null || warn "Could not start the server again: docker compose up -d"; }
	if [[ ! -s $tmp ]] || ! tar -tzf "$tmp" >/dev/null 2>&1; then
		rm -f "$tmp"
		die "The backup is empty or broken; nothing was written."
	fi
	chmod 600 "$tmp" && mv -f "$tmp" "$file"
	LAST_BACKUP=$file
	info "Wrote $file (mode 600). It holds your Garmin login and sign-ins: keep it private, like .env."
	if history_on; then
		dbfile="$(db_file_for "$file")"
		backup_db "$dbfile"
	fi
	if [[ -f tunnel.env ]]; then
		info "It does not hold .env and tunnel.env: keep copies of them too (your password manager is a good place)."
	else
		info "It does not hold .env: keep a copy of it too (your password manager is a good place)."
	fi
	if [[ -n $dbfile ]]; then
		info "The database opens only with the POSTGRES_PASSWORD in that .env."
		info "Restore both (this computer, or a new one after scripts/setup.sh with the same .env): scripts/setup.sh --restore $file"
		info "It puts the volume back first, then the database from $dbfile."
	else
		info "Restore it (this computer, or a new one with the same .env): scripts/setup.sh --restore $file"
	fi
}
# restore_db FILE: replaces the history database with a dump made by --backup. app, worker and scheduler are
# stopped first, so nothing writes while the database is rebuilt; the caller starts everything again.
restore_db() {
	local file=$1
	info "Restoring the history database from $file."
	docker compose stop app worker scheduler >/dev/null 2>&1 || true
	db_up || die "The database did not start (docker compose logs db). The database was not changed."
	docker compose exec -T db pg_restore --list <"$file" >/dev/null 2>&1 ||
		die "The database cannot read $file (pg_restore --list failed). The database was not changed; start again with docker compose up -d."
	if ! docker compose exec -T db dropdb -U coach --if-exists --force coach ||
		! docker compose exec -T db createdb -U coach -O coach coach ||
		! docker compose exec -T db pg_restore -U coach -d coach --no-owner --exit-on-error --single-transaction <"$file"; then
		die "The database restore failed. Run scripts/setup.sh --restore $file again; until then the history is empty."
	fi
	info "Database restored."
}
# confirm_restore QUESTION: SETUP_YES=1 without a terminal, else the question (default no).
confirm_restore() {
	if [[ $NONINTERACTIVE == 1 ]]; then
		[[ ${SETUP_YES:-} == 1 ]] || die "Set SETUP_YES=1 to confirm the restore. Nothing was changed."
	else
		yes_no "$1" n || die "Nothing was changed."
	fi
}
start_after_restore() {
	info "Restored. Starting the server."
	docker compose up -d || die "docker compose up -d failed: docker compose logs app"
	if wait_healthy; then info "app: healthy"; else die "app is not healthy: docker compose logs app"; fi
	info "Check it: scripts/setup.sh --check"
}
do_restore() {
	local file=$1 bad dbfile="" magic=""
	[[ -n $file ]] || die "Usage: scripts/setup.sh --restore <backup file>"
	[[ -f $file && -r $file ]] || die "Cannot read $file."
	need_files
	if [[ $file == *.dump ]]; then
		magic="$(head -c 5 "$file")"
		[[ $magic == PGDMP ]] || die "$file is not a database dump made by scripts/setup.sh --backup. Nothing was changed."
		history_on || die "History search is off here (no $HISTORY_FILE in COMPOSE_FILE): there is no database to restore into. Turn it on with scripts/setup.sh first. Nothing was changed."
		say "Restore $file to the history database"
		info "This replaces the whole history database (the stored history, the job queue, the plans)."
		confirm_restore "Stop the server and replace the database?"
		restore_db "$file"
		start_after_restore
		return 0
	fi
	if ! tar -tzf "$file" >/dev/null 2>&1; then die "$file is not a .tar.gz backup."; fi
	bad="$(tar -tzf "$file" | grep -E '(^/|(^|/)\.\.(/|$))' | head -n 1 || true)"
	[[ -z $bad ]] || die "$file has a path outside the volume; it was not made by setup.sh. Nothing was changed."
	if history_on && [[ -f $(db_file_for "$file") ]]; then
		dbfile="$(db_file_for "$file")"
		magic="$(head -c 5 "$dbfile")"
		[[ $magic == PGDMP ]] || die "$dbfile is not a database dump made by scripts/setup.sh --backup. Nothing was changed."
	fi
	say "Restore $file to the coach-data volume"
	info "This replaces everything on the volume (the Garmin login or key cache, and the sign-ins)."
	if [[ -n $dbfile ]]; then
		info "Then it replaces the history database with $dbfile (the dump of the same backup)."
	elif history_on; then
		warn "No history-db dump of the same backup next to it: the history database stays as it is."
	fi
	confirm_restore "Stop the server and replace the volume's contents?"
	docker compose stop app >/dev/null 2>&1 || true
	if ! docker compose run --rm --no-deps -T --entrypoint sh app -c 'find /data -mindepth 1 -delete && tar -xzf - -C /data' <"$file"; then
		die "The restore failed. The volume may be half restored: run scripts/setup.sh --restore again."
	fi
	[[ -z $dbfile ]] || restore_db "$dbfile"
	start_after_restore
}

# --- upgrade ------------------------------------------------------------------
do_upgrade() {
	local tag=$1 prev prev_ref
	[[ -n $tag ]] || die "Usage: scripts/setup.sh --upgrade <tag>, e.g. v1.2.0 (the Releases page lists them)."
	[[ $tag =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "Not a tag name: $tag"
	in_git || die "This folder is not a git clone; --upgrade needs one."
	[[ -z $(local_changes) ]] || die "This checkout has local changes (git status); --upgrade does not overwrite them. Commit, stash or undo them first."
	check_docker
	local order
	order="$(compose_file_order "$(trim "$(env_get .env COMPOSE_FILE 2>/dev/null || true)")")"
	[[ -z $order ]] || die "COMPOSE_FILE in .env has $order: the build file must come after the file it overrides, or the build is tagged with the published image's name. Move the build file to the end of the line in .env and run this again. Nothing was changed."
	prev="$(current_tag)"
	prev_ref="${prev:-$(git rev-parse --short HEAD)}"
	do_backup backups
	say "Fetch the release tags"
	git fetch --tags --quiet || die "git fetch --tags failed (network?). Nothing was changed but the backup."
	git rev-parse -q --verify "refs/tags/$tag^{commit}" >/dev/null || die "There is no tag $tag. Nothing was changed but the backup."
	say "Check out $tag (from $prev_ref)"
	git -c advice.detachedHead=false checkout --quiet "refs/tags/$tag" || die "git checkout $tag failed."
	# The mode is the one in .env: the new tag's compose.yaml names the new image, a build file rebuilds.
	local ok=1 f name img history=no stale="" files=()
	SOURCE="$(env_source .env)"
	history_on && history=yes
	IFS=: read -ra files <<<"$(trim "$(env_get .env COMPOSE_FILE 2>/dev/null || true)")"
	for f in ${files[@]+"${files[@]}"}; do
		[[ -z $f || -f $f ]] || warn "COMPOSE_FILE in .env names $f, which $tag does not have. Remove it from that line (a release before 1.2.2 always builds from the checkout), then: docker compose up -d --build"
	done
	if [[ $SOURCE == build ]]; then
		say "Build and start"
	elif [[ -z $(default_image "$history") ]]; then
		# A release before 1.2.2: its compose files build the image; no published one exists.
		say "Build $tag from this checkout and start (it has no published image)"
	else
		say "Pull the image of $tag and start"
		# The setting in effect names the image in place of the one $tag's compose file names: unless it is
		# that same image (with or without a digest), this upgrade does not change what runs.
		name="$(image_var "$history")"
		image_overrides "$history" :
		img="$(default_image "$history")"
		if [[ -n $IMAGE_OVERRIDE && $IMAGE_OVERRIDE != "$img" && $IMAGE_OVERRIDE != "$img"@sha256:* ]]; then
			stale="$name in .env still names $IMAGE_OVERRIDE, not the image of $tag ($img). Change the $name line in .env to that image (with its digest, if you pin one), or remove the line; then: docker compose up -d"
			warn "$name in .env names the image ($IMAGE_OVERRIDE), so this upgrade does not change it."
		fi
		pull_by_digest "$history" || ok=0
	fi
	if ((ok)); then
		docker compose up -d --build || ok=0
		if ((ok)) && wait_healthy; then info "app: healthy"; else ok=0; warn "app is not healthy: docker compose logs app."; fi
	else
		warn "Nothing of $tag was started, but the checkout is at $tag. Run this again once the image can be pulled, or roll back with the line below."
	fi
	say "Roll back, if you need to"
	if [[ -n $prev ]]; then
		info "scripts/setup.sh --upgrade $prev"
	else
		info "git -c advice.detachedHead=false checkout $prev_ref && docker compose up -d --build"
	fi
	# Only when the old version's heading is in the new CHANGELOG: without it the
	# whole file would be read and the database note would always show.
	if [[ -n $prev ]] && grep -qF "## [${prev#v}]" CHANGELOG.md 2>/dev/null &&
		awk -v v="## [${prev#v}]" 'index($0, v) == 1 { exit } { print }' CHANGELOG.md 2>/dev/null | grep -c 'sign-in database' >/dev/null; then
		info "The CHANGELOG since $prev says the sign-in database changed: after the line above, also run"
		info "scripts/setup.sh --restore $LAST_BACKUP"
	else
		info "If the CHANGELOG says the sign-in database changed, also run: scripts/setup.sh --restore $LAST_BACKUP"
	fi
	if history_on; then
		info "The history database was backed up first too ($(db_file_for "$LAST_BACKUP")). The new release may update its"
		info "tables when it starts; going back to an older release, restore it: scripts/setup.sh --restore $(db_file_for "$LAST_BACKUP")"
	fi
	((ok)) || return 1
	if [[ -n $stale ]]; then
		say "Not upgraded: the checkout is at $tag, but the server still runs the old image."
		warn "$stale"
		return 1
	fi
	info "If the CHANGELOG says tools were added or changed, choose Refresh tools list on the connector in claude.ai."
	say "Done: now at $tag."
}

main() {
	cd "$(dirname "${BASH_SOURCE[0]}")/.."
	case "${1:-}" in
	"") do_install ;;
	--check) [[ $# -eq 1 ]] || { usage >&2; exit 2; }; do_check ;;
	--backup)
		[[ $# -le 2 ]] || { usage >&2; exit 2; }
		check_docker
		do_backup "${2:-backups}" ;;
	--restore)
		[[ $# -eq 2 ]] || { usage >&2; exit 2; }
		check_docker
		do_restore "$2" ;;
	--upgrade) [[ $# -eq 2 ]] || { usage >&2; exit 2; }; do_upgrade "$2" ;;
	-h | --help) usage ;;
	*) usage >&2; exit 2 ;;
	esac
}

# All of the script is read before it runs: --upgrade checks out a new version of this file.
main "$@"; exit $?
