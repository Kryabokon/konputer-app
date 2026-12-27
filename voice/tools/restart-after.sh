#!/bin/bash
# Restart comms.service once the phone's current turn has finished (decision 067).
#
# A server change made from the phone needs a restart while the phone is still waiting on the
# very turn that made it; restarting at once cuts that answer off. This waits (in its own unit)
# until /api/status says nothing is busy — no turn, no project switch, no wrap-up — then restarts.
# An older server without the busy count falls back to in_flight. Run it as:
#   systemd-run --user --unit=comms-reload-$(date +%s) voice/tools/restart-after.sh
set -uo pipefail
eval "$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../server/paths.py" --sh)"     # KP_*: where things live
conf="$KP_CONF"
tok=$(grep -E '^COMMS_TOKEN=' "$conf" | cut -d= -f2)
port=$KP_PORT
sleep "${RESTART_GRACE:-20}"
for _ in $(seq 1 300); do
    b=$(curl -s -H "X-Voice-Token: $tok" "http://127.0.0.1:$port/api/status" \
        | python3 -c 'import json,sys; d=json.load(sys.stdin); b=d.get("busy"); print(int(b) if b is not None else (0 if d.get("in_flight") is False else 1))' 2>/dev/null)
    [ "$b" = "0" ] && break
    sleep 2
done
sleep 5
systemctl --user restart comms.service && echo "comms restarted $(date '+%F %T')"
