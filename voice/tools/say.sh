#!/bin/bash
# Text turn against the local comms service — testing, or a keyboard fallback.
#   voice/tools/say.sh "what is not pushed"
set -euo pipefail
eval "$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../server/paths.py" --sh)"     # KP_*: where things live
conf="$KP_CONF"
tok=$(grep -E '^COMMS_TOKEN=' "$conf" | cut -d= -f2)
port=$KP_PORT
curl -sN -X POST "http://127.0.0.1:$port/api/turn" \
     -H "X-Voice-Token: $tok" -H 'Content-Type: application/json' \
     --data "$(python3 -c 'import json,sys; print(json.dumps({"text":" ".join(sys.argv[1:])}))' "$@")"
echo
