#!/bin/bash
# Install konputer for the person running this. Safe to run twice; never uses sudo.
set -euo pipefail

usage() {
    cat <<'TXT'
voice/install.sh              look, ask at most five things, say what it will do, do it, prove that it works
voice/install.sh --check      only look: what is here, what is missing, how to get it. Changes nothing
voice/install.sh --pair       a new one-time link for a phone
voice/install.sh --uninstall  remove the service and the Python packages. Settings, key and history stay

The questions, as flags:
  --projects DIR[,DIR]          folders you want to talk to; the first is where the phone starts
  --where here|home|anywhere    only this computer, your home network, or everywhere through Tailscale
  --voice | --typing            talk to it, or type only (no speech packages)
  --addons none|local,voices    local: small questions stay on this computer (Ollama)
                                voices: a reading voice made on this computer (Piper)
  --ai claude|opencode          the AI that answers: Claude Code (a Claude plan) or OpenCode (a key of another AI, or an AI on
                                this computer). Only asked when both are here. Later: the same flag changes it
Others:
  --yes          ask nothing. What is not given stays as it is, or on a new install:
                 this folder as the project, only this computer, typing, no add-ons,
                 the AI that is here, Claude Code when both are
  --port N       another port than 8445, on a new install
  --no-service   do not use systemd: start the server once, in the background. It does not come back after a restart
TXT
}

die() { echo "$*" >&2; exit 1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
repo="$(dirname "$here")"
package="$repo/tools/package"
mode=install yes=0 service=1 projects="" where="" speech="" addons="" port="" ai=""
while [ $# -gt 0 ]; do
    case "$1" in
        --check|--pair|--uninstall) mode="${1#--}" ;;
        --yes) yes=1 ;;
        --no-service) service=0 ;;
        --voice) speech=voice ;;
        --typing) speech=typing ;;
        --projects|--where|--addons|--port|--ai)
            [ $# -ge 2 ] && [ -n "$2" ] || die "$1 needs a value. See --help"
            declare "${1#--}=$2"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; die "Unknown: $1" ;;
    esac
    shift
done
case "$where" in ""|here|home|anywhere) ;; *) die "--where is here, home or anywhere" ;; esac
case "$ai" in ""|claude|opencode) ;; *) die "--ai is claude or opencode" ;; esac
case "$port" in *[!0-9]*) die "--port is a number" ;; esac
check_addons() { [[ "$1" =~ ^(none|(local|voices)(,(local|voices))*)$ ]]; }
[ -z "$addons" ] || check_addons "$addons" || die "--addons is none, local, voices or local,voices"
[ "$(id -u)" != 0 ] || [ "$mode" = check ] || die "Run this as yourself, not as root."

export PYTHONDONTWRITEBYTECODE=1
have() { command -v "$1" >/dev/null 2>&1; }
step() { python3 "$package/steps.py" "$@"; }
pkg() {                          # the command that gets a system package here; the person runs it
    if have apt-get; then echo "sudo apt install $1"
    elif have dnf; then echo "sudo dnf install ${2:-$1}"
    elif have pacman; then echo "sudo pacman -S ${3:-$1}"
    elif have zypper; then echo "sudo zypper install ${2:-$1}"
    else echo "install $1 with your system's package manager"; fi
}
lack=0
missing() { lack=1; printf '  MISSING  %s\n           get it:  %s\n' "$1" "$2"; }
fine() { printf '  ok       %s\n' "$1"; }
later() { printf '  later    %s\n           get it:  %s\n' "$1" "$2"; }

have python3 || { missing "Python 3" "$(pkg python3 python3 python)"; die "Nothing was changed."; }
# Every place comes from the server's own list, so the two cannot disagree.
places="$(python3 "$here/server/paths.py" --sh)" || die "voice/server/paths.py does not run. Nothing was changed."
eval "$places"
conf="$KP_CONF" state="$KP_STATE" share="$KP_SHARE" list="$KP_PROJECTS" venv="$KP_VENV"
units="$HOME/.config/systemd/user"
command="$HOME/.local/bin/konputer"                         # the short command: konputer uninstall | pair | check
ours() { [ -f "$command" ] && [ ! -L "$command" ] && grep -q '^# made by voice/install.sh' "$command"; }

has_services() { have systemctl && systemctl --user show-environment >/dev/null 2>&1; }
find_claude() {                  # the setting that is there wins, then the PATH, then where its own installer puts it
    local c=""
    [ ! -f "$conf" ] || c="$(step get CLAUDE_BIN)"
    [ -n "$c" ] && [ -x "$c" ] || c="$(type -P claude || true)"
    [ -n "$c" ] || c="$KP_CLAUDE_BIN"
    [ ! -x "$c" ] || echo "$c"
}
find_opencode() {
    local c=""
    [ ! -f "$conf" ] || c="$(step get OPENCODE_BIN)"
    [ -n "$c" ] && [ -x "$c" ] || c="$(type -P opencode || true)"
    [ -n "$c" ] || c="$HOME/.opencode/bin/opencode"
    [ ! -x "$c" ] || echo "$c"
}
get_claude="curl -fsSL https://claude.ai/install.sh | bash   then run claude once and log in"
get_opencode="curl -fsSL https://opencode.ai/install | bash   then: opencode auth login"

if [ "$mode" = uninstall ]; then
    echo "Removing konputer's service"
    door="$([ ! -f "$conf" ] || ! have tailscale || step served "$KP_PORT")"
    case "$door" in ""|other) ;; *) tailscale serve --https="$door" off >/dev/null && echo "  no longer reachable through Tailscale" ;; esac
    for u in comms.service konputer-home-door.service comms-local.service comms-freeze.timer comms-resume.timer; do
        [ -f "$units/$u" ] || continue
        systemctl --user disable --now "$u" 2>/dev/null || true
        rm -f "${units:?}/${u:?}"; echo "  $u removed"
    done
    rm -f "${units:?}/comms-freeze.service" "${units:?}/comms-resume.service"
    ! have systemctl || systemctl --user daemon-reload 2>/dev/null || true
    pid="$(step own-pid)"
    [ -z "$pid" ] || { kill "$pid"; echo "  server stopped"; }
    rm -f "${state:?}/server.pid"
    # Only a folder that Python itself marked as a venv.
    [ ! -f "$venv/pyvenv.cfg" ] || { rm -rf "${share:?}/venv"; echo "  Python packages removed"; }
    ! ours || { rm -f "${command:?}"; echo "  the konputer command removed"; }
    echo "Kept: $conf, $list, $state and downloaded voices in $share"
    exit 0
fi

# ---- 1. look ----------------------------------------------------------------------------
if [ "$mode" = pair ]; then
    [ -f "$conf" ] || die "Not installed yet. Run voice/install.sh first."
else
    echo "Looking, changing nothing"
    fault="$(step python-fault)"
    if [ -z "$fault" ]; then fine "Python $(python3 -c 'import platform; print(platform.python_version())')"
    else missing "a newer Python ($fault)" "$(pkg python3 python3 python), or a newer version of your system"; fi
    if have tmux; then fine tmux; else missing "tmux, to join a session open on this computer" "$(pkg tmux)"; fi
    claude="$(find_claude)" opencode="$(find_opencode)" now_ai=""
    if [ -f "$conf" ]; then                      # installed before: its AI stays, unless --ai says otherwise
        now_ai=claude; [ "$(cat "$state/engine" 2>/dev/null || true)" != opencode ] || now_ai=opencode
    fi
    [ -z "$claude" ] || fine "Claude Code ($claude)"
    [ -z "$opencode" ] || fine "OpenCode ($opencode)"
    case "${ai:-$now_ai}" in
        claude) [ -n "$claude" ] || missing "Claude Code, the AI chosen here" "$get_claude" ;;
        opencode) [ -n "$opencode" ] || missing "OpenCode, the AI chosen here" "$get_opencode" ;;
        *) [ -n "$claude$opencode" ] || missing "an AI to talk to, one of two" "with a Claude plan:  $get_claude
                    with another AI's key, or an AI on this computer:  $get_opencode" ;;
    esac
    if [ $service = 0 ]; then :
    elif has_services; then fine "user services (systemd)"
    else missing "user services (systemd)" "none here? Run this again with --no-service"; fi
    if [ -f "$conf" ]; then fine "settings, they stay as they are ($conf)"; else echo "  new      settings will go to $conf"; fi
    # Only needed for some answers, so a gap here does not stop anything yet.
    if python3 -c 'import venv, ensurepip' 2>/dev/null; then fine "Python packages can be added (for voice, home and anywhere)"; venv_ok=1
    else later "Python's venv, for voice, home and anywhere" "$(pkg python3-venv python3 python)"; venv_ok=0; fi
    have openssl || later "openssl, for your home network" "$(pkg openssl)"
    have tailscale || later "Tailscale, for anywhere" "https://tailscale.com/download"
    have ollama || later "Ollama, for the local add-on" "https://ollama.com/download"
    [ $lack = 0 ] || die "Something needed is missing. Nothing was changed. Get it, then run this again."
    if [ "$mode" = check ]; then echo "Everything needed is here. Nothing was changed."; exit 0; fi
fi

# ---- 2. ask -----------------------------------------------------------------------------
# What is already installed is the default, so a second run changes nothing by itself.
in_venv() { compgen -G "$venv/lib/python*/site-packages/$1" >/dev/null; }
served() { if have tailscale; then step served "$1"; fi; }
now_where=here now_speech=typing now_addons=""
[ ! -f "$units/konputer-home-door.service" ] || now_where=home
if [ -f "$conf" ]; then case "$(served "$KP_PORT")" in ""|other) ;; *) now_where=anywhere ;; esac; fi
! in_venv faster_whisper || now_speech=voice
[ ! -f "$units/comms-local.service" ] || now_addons=local
! in_venv piper || now_addons="${now_addons:+$now_addons,}voices"
now_addons="${now_addons:-none}"

origin() {                       # the address to open, for this answer to "where"
    case "$1" in
        anywhere) "$here/tools/serve-origin.sh" ;;
        home) step home-origin ;;
        *) echo "http://127.0.0.1:$(step get COMMS_PORT "$KP_PORT")" ;;
    esac
}
best_python() { if [ -x "$KP_VENV_PY" ]; then echo "$KP_VENV_PY"; else type -P python3; fi; }     # the venv can draw the QR code
if [ "$mode" = pair ]; then
    address="$(origin "${where:-$now_where}")" || die "No address for a phone yet. See: python3 $package/doctor.py"
    "$(best_python)" "$package/steps.py" pair "$address"
    exit 0
fi

ask() {                          # ask NAME "question" default  ->  sets NAME, unless a flag did
    [ -z "${!1}" ] || return 0
    if [ $yes = 1 ]; then printf -v "$1" '%s' "$3"; return 0; fi
    [ -t 0 ] || die "No keyboard to ask with. Give the answers as flags, or --yes. See --help. Nothing was changed."
    local a; read -r -p "$2 [$3] " a
    printf -v "$1" '%s' "${a:-$3}"
}
echo
echo "Good to know before you choose: a browser gives a page the microphone only over https, or on this same computer."
echo "So plain http from a phone can type but not talk. 'home' and 'anywhere' below both use https. At home the certificate"
echo "is made here and nobody vouches for it, so the browser warns you the first time."
echo
new_projects=0
if [ -n "$projects" ]; then new_projects=1
elif [ ! -f "$conf" ]; then
    first=""
    [ ! -f "$list" ] || first="$(awk '!/^[[:space:]]*#/ && NF>1 {print $2; exit}' "$list")"
    ask projects "1. Which project folders? The first is where the phone starts (commas between)" "${first:-$repo}"; new_projects=1
fi
ask where "2. Reach it from: here (this computer only), home (your network) or anywhere (Tailscale)?" "$now_where"
ask speech "3. voice or typing? voice downloads a speech model of about 150 MB, and packages" "$now_speech"
ask addons "4. Add-ons: none, local (Ollama), voices (Piper), or local,voices?" "$now_addons"
case "$where" in here|home|anywhere) ;; *) die "The answer to 2 is here, home or anywhere. Nothing was changed." ;; esac
case "$speech" in voice|typing) ;; *) die "The answer to 3 is voice or typing. Nothing was changed." ;; esac
if [ -z "$ai" ] && [ -z "$now_ai" ]; then
    if [ -n "$claude" ] && [ -n "$opencode" ]; then ask ai "5. Which AI answers: claude (Claude Code) or opencode?" claude
    elif [ -n "$claude" ]; then ai=claude; else ai=opencode; fi
fi
ai="${ai:-$now_ai}"
case "$ai" in claude|opencode) ;; *) die "The answer to 5 is claude or opencode. Nothing was changed." ;; esac
if [ "$ai" = claude ]; then ai_bin="$claude" ai_name="Claude Code"; else ai_bin="$opencode" ai_name=OpenCode; fi
check_addons "$addons" || die "The answer to 4 is none, local, voices or local,voices. Nothing was changed."
wants() { [[ ",$addons," == *",$1,"* ]]; }

folders=()
if [ $new_projects = 1 ]; then
    IFS=, read -r -a given <<<"$projects"
    for d in "${given[@]}"; do
        d="${d#"${d%%[![:space:]]*}"}"; d="${d%"${d##*[![:space:]]}"}"          # spaces around the commas
        [ -n "$d" ] || continue
        d="${d/#\~/$HOME}"
        [ -d "$d" ] || die "There is no folder $d. Nothing was changed."
        d="$(cd "$d" && pwd -P)"
        case "$d" in *[[:space:]]*) die "konputer cannot use a project folder with a space in its path yet: $d. Nothing was changed." ;; esac
        folders+=("$d")
    done
    [ ${#folders[@]} -gt 0 ] || die "No project folder given. Nothing was changed."
fi

# What these answers need on top
if [ "$speech" = voice ] || [ "$where" != here ] || wants voices; then packages=1; else packages=0; fi
if [ $packages = 1 ] && [ ! -x "$KP_VENV_PY" ] && [ $venv_ok = 0 ]; then missing "Python's venv" "$(pkg python3-venv python3 python)"; fi
if [ "$where" = home ]; then
    have openssl || missing openssl "$(pkg openssl)"
    [ $service = 1 ] || die "--no-service starts only the server, not the door to your home network. Use --where here. Nothing was changed."
fi
if [ "$where" = anywhere ]; then
    if ! have tailscale; then missing Tailscale "https://tailscale.com/download"
    elif ! tailscale status >/dev/null 2>&1; then missing "a running Tailscale" "sudo tailscale up"; fi
fi
if wants local; then
    have ollama || missing Ollama "https://ollama.com/download"
    [ $service = 1 ] || die "The local add-on needs a service, so it does not go with --no-service. Nothing was changed."
fi
[ $lack = 0 ] || die "Something your answers need is missing. Nothing was changed."

if [ -f "$conf" ]; then
    [ -z "$port" ] || [ "$port" = "$KP_PORT" ] || die "The port is a setting: change COMMS_PORT in $conf. Nothing was changed."
fi
port="${port:-$KP_PORT}"
if [ "$where" = anywhere ] && [ "$(served "$port")" = other ]; then
    die "Tailscale already uses port $port for something else. Give another with --port. Nothing was changed."
fi
own="$(step own-pid)"            # a server started earlier with --no-service
running=""
if [ -f "$conf" ] && [ -z "$(step answers)" ]; then running=1; fi
port_free() {
    python3 -c 'import socket, sys
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", int(sys.argv[1])))' "$port" 2>/dev/null
}
# Taken by our own server that is unwell is fine: starting it again is the cure.
if [ -z "$running" ] && [ -z "$own" ] && ! { [ $service = 1 ] && systemctl --user is-active --quiet comms.service; } && ! port_free; then
    die "Port $port cannot be used, most likely another program has it. Give another with --port. Nothing was changed."
fi

# ---- 3. say it --------------------------------------------------------------------------
echo "This will:"
if [ -f "$conf" ]; then echo "  keep your settings and key"; else echo "  write new settings with a new key, readable only by you: $conf"; fi
[ "$ai" = "$now_ai" ] || echo "  let $ai_name answer"
[ ${#folders[@]} = 0 ] || echo "  list these projects in $list: ${folders[*]}"
[ $packages = 0 ] || echo "  put Python packages in $venv, nowhere else"
[ -e "$command" ] || [ -L "$command" ] || echo "  add a short command, konputer: $command"
[ "$speech" = typing ] || echo "  download the speech model, if it is not here"
! wants voices || echo "  download one reading voice (its training data is licensed for research; the program, Piper, is GPL-3)"
! wants local || echo "  run Ollama as a service, limited to 5 GB of memory"
if [ $service = 1 ]; then echo "  run konputer as a service of yours, started when you log in"
else echo "  start konputer once, without a service"; fi
case "$where" in
    here) echo "  let only this computer reach it" ;;
    home) echo "  open an https door on your home network. Every visitor needs a key" ;;
    anywhere) echo "  let your own Tailscale devices reach it. Never the open internet" ;;
esac
echo

# ---- 4. do it ---------------------------------------------------------------------------
echo "Doing it"
for d in "$state" "$share"; do [ -d "$d" ] || { mkdir -p "$d"; chmod 700 "$d"; }; done     # history is nobody else's business
if [ ${#folders[@]} -gt 0 ]; then
    msg="$(step add-projects "${folders[@]}")" || exit 1
    echo "  projects: $msg"
fi
if [ ! -f "$conf" ]; then
    asides=0; ! wants local || asides=1
    step make-conf "COMMS_PORT=$port" "PROJECT_DIR=${folders[0]}" "DESK_TARGET=$(step name "${folders[0]}")" \
        "TMUX_CONF=$list" ${claude:+"CLAUDE_BIN=$claude"} ${opencode:+"OPENCODE_BIN=$opencode"} "LOCAL_ASIDES=$asides"
    echo "  settings: written"
fi
ai_new=0
if [ "$ai" != "$now_ai" ]; then
    if [ "$ai" = claude ]; then [ -z "$now_ai" ] || ai_new=1; rm -f "${state:?}/engine"; step put CLAUDE_BIN "$ai_bin"
    else [ -z "$now_ai" ] || ai_new=1; echo opencode >"$state/engine"; step put OPENCODE_BIN "$ai_bin"; fi
    echo "  AI: $ai_name"
fi
if [ $packages = 1 ]; then
    [ -x "$KP_VENV_PY" ] || python3 -m venv "$venv"
    lacks() { ! "$KP_VENV_PY" -c "import importlib.util as u, sys; sys.exit(u.find_spec('$1') is None)"; }
    want=()
    ! lacks qrcode || want+=(qrcode)
    [ "$speech" = typing ] || ! lacks faster_whisper || want+=(faster-whisper)
    ! wants voices || ! lacks piper || want+=(piper-tts)
    [ ${#want[@]} = 0 ] || "$KP_VENV_PY" -m pip install --quiet --disable-pip-version-check "${want[@]}"
    echo "  packages: ${want[*]:-already here}"
fi
if [ "$speech" = voice ]; then
    if step has-model; then echo "  speech model: already here"
    else
        HF_HOME="$KP_HF" "$KP_VENV_PY" -c 'import sys; from faster_whisper import WhisperModel as M; M(sys.argv[1], device="cpu", compute_type="int8")' \
            "$(step get STT_MODEL base.en)"
        echo "  speech model: downloaded"
    fi
fi
if wants voices && [ ! -f "$KP_VOICES/en_US-lessac-high.onnx" ]; then
    mkdir -p "$KP_VOICES"
    # The model gets its real name last: a broken download must not look like a voice.
    "$KP_VENV_PY" - "$KP_VOICES/en_US-lessac-high.onnx" <<'PY'
import os, sys, urllib.request
dest, url = sys.argv[1], 'https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/high/en_US-lessac-high.onnx'
urllib.request.urlretrieve(url + '.json', dest + '.json')
urllib.request.urlretrieve(url, dest + '.part')
os.replace(dest + '.part', dest)
PY
    echo "  voice: downloaded"
fi

if ours || { [ ! -e "$command" ] && [ ! -L "$command" ]; }; then
    mkdir -p "$(dirname "$command")"
    # Its own new file, then the name: uninstall may be running from the old one.
    { printf '#!/bin/bash\n# made by voice/install.sh, and removed by konputer uninstall\napp=%q\n' "$here/install.sh"
      cat <<'SH'
case "${1:-}" in
    uninstall|pair|check) mode="$1"; shift; exec bash "$app" "--$mode" "$@" ;;
    *) printf '%s\n' "konputer pair        a new link for a phone or browser" "konputer check       what is here and what is missing" \
                     "konputer uninstall   removes it, and keeps your settings and history"
       case "${1:-}" in ""|help|-h|--help) ;; *) exit 2 ;; esac ;;
esac
SH
    } >"$command.new"
    chmod 755 "$command.new"
    if ours && cmp -s "$command.new" "$command"; then rm -f "$command.new"; else mv -f "$command.new" "$command"; echo "  konputer: a command now"; fi
else echo "  $command is something else, so it stays as it is"; fi

python="$(best_python)"
add_service() {                  # add_service UNIT COMMAND...  ->  write it for this folder, start it, restart it only when it changed
    local u="$1" did
    did="$(step unit "$@")"
    systemctl --user daemon-reload
    systemctl --user enable --now "$u" 2>/dev/null || echo "  $u did not start" >&2
    [ "$did" != changed ] || systemctl --user restart "$u" || true
    echo "  $u: $did"
}
if [ $service = 1 ]; then
    [ -z "$own" ] || kill "$own"                                # the service takes over from a server started by hand
    add_service comms.service "$python" "$here/server/comms.py"
    [ $ai_new = 0 ] || systemctl --user restart comms.service || true         # it reads its settings when it starts
    [ "$where" != home ] || add_service konputer-home-door.service "$(type -P python3)" "$here/server/homedoor.py"
    if wants local; then
        if [ ! -f "$units/comms-local.service" ] && python3 -c 'import socket; socket.create_connection(("127.0.0.1", 11434), 2)' 2>/dev/null; then
            echo "  local: Ollama already runs here, so it is used as it is"
        else add_service comms-local.service "$(type -P ollama)" serve; fi
        echo "  local: if its model is not here yet, run  ollama pull $(step get LOCAL_MODEL llama3.2:3b)"
    fi
elif [ -n "$running" ] && { [ $ai_new = 0 ] || [ -z "$own" ]; }; then
    echo "  server: already running"
    [ $ai_new = 0 ] || echo "  restart it, so it uses $ai_name"
else
    [ -z "$own" ] || { kill "$own"; for _ in 1 2 3 4 5 6 7 8 9 10; do ! kill -0 "$own" 2>/dev/null || sleep .5; done; }
    # Its own session, so closing this terminal does not end it.
    KONPUTER_CONF="$conf" HF_HOME="$KP_HF" PATH="$(dirname "$ai_bin"):$PATH" \
        setsid nohup "$python" "$here/server/comms.py" >>"$state/server.log" 2>&1 </dev/null &
    echo $! >"$state/server.pid"
    echo "  server: started"
fi
if [ "$where" = anywhere ] && [ -z "$(served "$port")" ]; then
    tailscale serve --bg --https="$port" "http://127.0.0.1:$port" >/dev/null \
        || die "Tailscale said no. This may be what it needs, then run this again:  sudo tailscale set --operator=\$USER"
    echo "  Tailscale: ready"
fi

# ---- 5. prove it ------------------------------------------------------------------------
if ! step wait 45; then
    if [ $service = 1 ]; then echo "Its log:  journalctl --user -u comms.service -n 30" >&2; else echo "Its log:  $state/server.log" >&2; fi
    exit 1
fi
echo "  proof: konputer answers on this computer, and turns away a wrong key"
echo
echo "Open this to begin:"
address="$(origin "$where")" || die "The server works, but the address for a phone was not found. See: python3 $package/doctor.py"
"$python" "$package/steps.py" pair "$address"
[ "$ai" = claude ] || [ "$ai" = "$now_ai" ] || echo "OpenCode uses the AI you set up in it. No answers? Run:  opencode auth login"
if ours; then
    kp=konputer; [ "$(type -P konputer || true)" = "$command" ] || kp="$command"
    echo "Another link:  $kp pair      Remove it:  $kp uninstall"
else echo "Another link:  voice/install.sh --pair      Remove it:  voice/install.sh --uninstall"; fi
echo "Something wrong:  python3 $package/doctor.py"
if [ $service = 1 ] && [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)" = no ]; then
    echo "It stops when you log out. To keep it running:  loginctl enable-linger"
fi
