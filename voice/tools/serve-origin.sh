#!/bin/bash
# Print the tailnet HTTPS origin that fronts comms, e.g. https://<computer>.<tailnet>.ts.net:8445
#
# COMMS_PORT is the LOOPBACK port the server binds. The phone never sees it: it reaches the
# server through whichever `tailscale serve` HTTPS port proxies to it, and the two need not
# match. Building the APK with COMMS_PORT baked in shipped an app pointed at a port that
# speaks no TLS — a blank screen. So ask tailscale which port it really is.
set -euo pipefail
eval "$(python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../server/paths.py" --sh)"     # KP_*: where things live
tailscale serve status --json | python3 -c '
import json, sys
port = sys.argv[1]; d = json.load(sys.stdin)
tcp = d.get("TCP", {})
hits = sorted(hp for hp, w in d.get("Web", {}).items()
              if any(h.get("Proxy", "").rstrip("/") in ("http://127.0.0.1:" + port, "http://localhost:" + port)
                     for h in w.get("Handlers", {}).values())
              and tcp.get(hp.rsplit(":", 1)[1], {}).get("HTTPS"))
if not hits: sys.exit("no tailscale serve HTTPS handler proxies to 127.0.0.1:" + port)
host, p = hits[0].rsplit(":", 1)
print("https://" + host + ("" if p == "443" else ":" + p))
' "$KP_PORT"
