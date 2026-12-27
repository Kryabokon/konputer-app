#!/bin/bash
# Print a QR that opens the web app on the phone — through a ONE-TIME link.
# `pair.sh home` gives the link on the home address (homedoor.py), for a browser without Tailscale.
#
# The link carries a nonce, not the token. The server redirects it once, within five minutes,
# into the app with the token, which the page stores and scrubs from the URL immediately. The
# QR itself is therefore safe to show, paste, or leave in a transcript.
set -euo pipefail
eval "$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../server/paths.py" --sh)"     # KP_*: where things live
conf="$KP_CONF"
[ -f "$conf" ] || { echo "no $conf — run voice/install.sh first"; exit 1; }
tok=$(grep -E '^COMMS_TOKEN=' "$conf" | cut -d= -f2)
port=$KP_PORT
[ -n "$tok" ] || { echo "COMMS_TOKEN is empty in $conf"; exit 1; }

resp=$(curl -sS --max-time 10 -X POST "http://127.0.0.1:$port/api/pair/new" \
         -H "X-Voice-Token: $tok" -H 'Content-Type: application/json' --data '{"kind":"web"}') \
    || { echo "comms.service did not answer on 127.0.0.1:$port"; exit 1; }
nonce=$(printf '%s' "$resp" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("nonce",""))')
[ -n "$nonce" ] || { echo "no nonce issued: $resp"; exit 1; }

suffix=$(tailscale status --json | python3 -c 'import json,sys;print(json.load(sys.stdin)["MagicDNSSuffix"])')
if [ "${1:-}" = home ]; then
  origin=$(curl -sS --max-time 5 -H "X-Voice-Token: $tok" "http://127.0.0.1:$port/api/where" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("home",""))')
  [ -n "$origin" ] || { echo "the home door is not open (konputer-home-door.service)"; exit 1; }
else
  origin=$("$(dirname "${BASH_SOURCE[0]}")/serve-origin.sh")
fi
url="${origin}/pair/${nonce}"

"$KP_VENV_PY" - "$url" <<'PY'
import sys, qrcode
q = qrcode.QRCode(border=2)
q.add_data(sys.argv[1]); q.make(fit=True)
q.print_ascii(invert=True)
PY
echo "$url"
echo
echo "One-time link: valid for 5 minutes, works exactly once, carries no secret."
echo "Scan it, or open it on the phone. Then: Chrome menu -> Install app."
