#!/usr/bin/env bash
# Check, on a real deployment, that a caller cannot forge the client address
# the sign-in rate limits key on (EDGE_CLIENT_IP_HEADER, ext/auth_config.py).
# Usage: scripts/test-edge-ip.sh [--yes] [--header NAME] <base-url>
#   e.g. scripts/test-edge-ip.sh https://your-app.onrender.com
#   --header NAME   forge only this header (one run per candidate header)
#   --yes           do not ask before starting
#
# It sends 31 GET /authorize?client_id=x requests from this machine, each
# with a different forged address in X-Real-IP, X-Forwarded-For,
# CF-Connecting-IP, Fly-Client-IP and True-Client-IP (or only in --header).
# /authorize allows 30 requests per caller in 10 minutes (ext/auth_http.py):
#   PASS  a 429 by request 31: the forged values did not give fresh buckets;
#   PASS  the platform's edge refused the forged header (403 on every request,
#         as Cloudflare does for a request that already has CF-Connecting-IP);
#   FAIL  no 429: each forged value got a bucket of its own, so the limits do
#         nothing on this platform. Do not publish its template or guide.
# Then, from a second network (a phone hotspot), one request must still get
# an ordinary answer, not 429: callers are told apart (the script prints the
# command). A 429 there means every caller shares one bucket.
#
# It locks this machine's address out of /authorize for 10 minutes (Claude's
# sign-in from this address included). It sends no secret, creates no OAuth
# client, and never uses /register or /setup/signin. Run it against your own
# server only.
set -u

USAGE="Usage: $0 [--yes] [--header NAME] <base-url>   (https://...)"
HEADERS="X-Real-IP X-Forwarded-For CF-Connecting-IP Fly-Client-IP True-Client-IP"
YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) echo "$USAGE"; exit 0 ;;
    --yes) YES=1; shift ;;
    --header)
      [ $# -ge 2 ] || { echo "$USAGE" >&2; exit 2; }
      case " $HEADERS " in
        *" $2 "*) HEADERS=$2 ;;
        *) echo "--header must be one of: $HEADERS" >&2; exit 2 ;;
      esac
      shift 2 ;;
    -*) echo "$USAGE" >&2; exit 2 ;;
    *) break ;;
  esac
done
if [ $# -ne 1 ]; then
  echo "$USAGE" >&2
  exit 2
fi
BASE="${1%/}"
BASE="${BASE%/mcp}"
case "$BASE" in
  *@*|*\\*|*[[:space:]]*|*\?*|*#*) echo "$USAGE" >&2; exit 2 ;;
  https://?*) ;;
  # Plain http only on this machine (the script's own tests use a loopback stub).
  http://127.0.0.1:*|http://localhost:*) ;;
  *) echo "$USAGE" >&2; exit 2 ;;
esac
command -v curl >/dev/null 2>&1 || { echo "curl is needed" >&2; exit 2; }

echo "This sends 31 requests to $BASE/authorize with forged client addresses in: $HEADERS."
echo "Afterwards this machine's address cannot use /authorize for 10 minutes (Claude's sign-in from here too)."
if [ "$YES" -ne 1 ]; then
  printf 'Continue? [y/N] '
  read -r answer || answer=""
  case "$answer" in y|Y|yes|YES) ;; *) echo "Stopped; nothing was sent."; exit 1 ;; esac
fi

first_429=0
refused=0
statuses=""
n=1
while [ "$n" -le 31 ]; do
  # Documentation addresses (RFC 5737), a different one per request.
  forged="198.51.100.$n"
  args=()
  for h in $HEADERS; do args+=(-H "$h: $forged"); done
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 20 "${args[@]}" \
    "$BASE/authorize?client_id=x" 2>/dev/null) || code="000"
  statuses="$statuses $code"
  [ "$code" = "403" ] && refused=$((refused + 1))
  if [ "$code" = "429" ] && [ "$first_429" -eq 0 ]; then first_429=$n; fi
  n=$((n + 1))
done

echo "Statuses:$statuses"
if [ "$refused" -eq 31 ]; then
  echo "PASS: the edge refused every request that carried the forged header(s) (403)."
  echo "      Run again with --header for each other candidate header after 10 minutes."
  result=0
elif [ "$first_429" -gt 0 ]; then
  echo "PASS: request $first_429 got 429; the forged addresses did not split the rate-limit bucket."
  result=0
else
  echo "FAIL: no 429 in 31 requests. A forged header gives a caller a fresh rate-limit bucket here:"
  echo "      EDGE_CLIENT_IP_HEADER is not safe on this platform. Do not publish its template or guide."
  result=1
fi
echo
echo "Now, from a second network (a phone hotspot), run once:"
printf '  curl -s -o /dev/null -w %s %s\n' "'%{http_code}\\n'" "'$BASE/authorize?client_id=x'"
echo "PASS: anything but 429 (callers are told apart). FAIL: 429 (every caller shares one bucket)."
exit "$result"
