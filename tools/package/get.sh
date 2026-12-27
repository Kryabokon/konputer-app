#!/bin/sh
# konputer from one line:   curl -fsSL @URL@/get | sh
# It asks nothing. It fetches konputer into ~/konputer, makes ~/konputer/projects and starts it. Run it again to update:
# your projects, settings and history stay. Another folder: KONPUTER_DIR=... Flags for voice/install.sh go after "sh -s --".
set -eu

die() { echo "$*" >&2; exit 1; }

main() {                         # everything sits in here, so a download that breaks off does nothing
    url="${KONPUTER_URL:-@URL@}" dir="${KONPUTER_DIR:-$HOME/konputer}" mark=.konputer-release
    [ "$(id -u)" != 0 ] || die "Run this as yourself, not as root."
    for p in curl tar bash sha256sum; do command -v "$p" >/dev/null 2>&1 || die "This needs $p, which is not here. Nothing was changed."; done
    case "$dir" in *[[:space:]]*) die "konputer cannot live in a folder with a space in its path yet: $dir" ;; esac
    if [ -e "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ] && [ ! -f "$dir/$mark" ]; then
        die "$dir is there already and is not from this installer, so it stays as it is. Another place: KONPUTER_DIR=~/other. Nothing was changed."
    fi
    tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT; trap 'exit 1' INT TERM
    echo "Fetching konputer"
    curl -fsSL "$url/konputer.tar.gz" -o "$tmp/k.tgz" || die "It could not be fetched from $url. Nothing was changed."
    curl -fsSL "$url/konputer.tar.gz.sha256" -o "$tmp/sum" || die "Its checksum could not be fetched. Nothing was changed."
    [ "$(sha256sum <"$tmp/k.tgz" | cut -c1-64)" = "$(cut -c1-64 <"$tmp/sum")" ] || die "The download is damaged. Try again. Nothing was changed."
    mkdir "$tmp/new"; tar -xzf "$tmp/k.tgz" -C "$tmp/new"
    lacks() { grep -A2 'MISSING' "$tmp/look" | grep -vE '^--|^  (ok|later|new) ' >&2; die "konputer needs that first. Nothing was changed. Then paste the same line again."; }
    [ -f "$tmp/new/voice/install.sh" ] || die "The download is not konputer. Nothing was changed."

    if systemctl --user show-environment >/dev/null 2>&1; then set -- "$@"; plain=0; else set -- --no-service "$@"; plain=1; fi
    case " $* " in *" --check "*) bash "$tmp/new/voice/install.sh" "$@"; exit ;; esac
    old=0; [ ! -f "$dir/$mark" ] || old=1
    if [ $old = 0 ]; then
        # look before anything lands in the home folder
        c="$tmp/new/voice/install.sh"
        if [ $plain = 1 ]; then bash "$c" --check --no-service >"$tmp/look" 2>&1 || lacks
        else bash "$c" --check >"$tmp/look" 2>&1 || lacks; fi
        case " $* " in
            *" --where "*) ;;
            *)  if [ $plain = 0 ] && command -v openssl >/dev/null 2>&1 && python3 -c 'import venv, ensurepip' 2>/dev/null; then set -- --where home "$@"
                else set -- --where here "$@"; fi ;;
        esac
        case " $* " in *" --projects "*) ;; *) set -- --projects "$dir" "$@" ;; esac
        case " $* " in *" --voice "*|*" --typing "*) ;; *) set -- --typing "$@" ;; esac
        case " $* " in *" --addons "*) ;; *) set -- --addons none "$@" ;; esac
    fi

    mkdir -p "$dir/projects"
    for f in "$tmp/new"/* ; do                                     # only what konputer brings is replaced
        n="$(basename "$f")"; [ "$n" != projects ] || continue
        cp -R "$f" "$dir/.new-$n"
        [ ! -e "$dir/$n" ] || mv "$dir/$n" "$tmp/old-$n"
        mv "$dir/.new-$n" "$dir/$n"
    done
    cut -c1-64 <"$tmp/sum" >"$dir/$mark"
    bash "$dir/voice/install.sh" --yes "$@" </dev/null
    if [ $old = 1 ]; then
        [ $plain = 1 ] || systemctl --user try-restart comms.service konputer-home-door.service 2>/dev/null || true
        echo "Updated. Your projects, settings and history are as they were."
        [ $plain = 0 ] || echo "Restart konputer to use it: it was started by hand here."
    fi
}
main "$@"
