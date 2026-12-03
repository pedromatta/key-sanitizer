#!/bin/sh
# SPDX-License-Identifier: MIT
#
# steam-wrapper.sh - run key-sanitizer for the lifetime of a game.
#
# Steam > game > Properties > Launch Options (use an ABSOLUTE path):
#   /path/to/steam-wrapper.sh --window "Typing" -- %command%
#
# Everything before "--" goes to key-sanitizer; everything after is the game.
#
# Environment:
#   KEY_SANITIZER         path to the key-sanitizer executable
#   KEY_SANITIZER_LOG     append listener output to this file (default: inherit stderr)
#   KEY_SANITIZER_PREFIX  optional command prefix for the listener, e.g.
#                         "sudo -g input --preserve-env=DISPLAY,XAUTHORITY"
#                         (see README > Hardening)

set -u

usage() {
    cat >&2 <<USAGE
Usage: ${0##*/} [key-sanitizer options] -- COMMAND [ARGS...]
Example (Steam): ${0##*/} --window "Typing" -- %command%
USAGE
}

# Shell-quote helper: safe to embed in an eval'd string.
sq() { printf '%s' "$1" | sed "s/'/'\\\\''/g"; }

LISTENER_ARGS=""
while [ $# -gt 0 ]; do
    case $1 in
        --) shift; break ;;
        -h|--help) usage; exit 0 ;;
        *) LISTENER_ARGS="$LISTENER_ARGS '$(sq "$1")'"; shift ;;
    esac
done

if [ $# -eq 0 ]; then
    echo "${0##*/}: no game command after '--'" >&2
    usage
    exit 2
fi

# ---- locate the listener ---------------------------------------------------
SELF_DIR=$(cd "$(dirname "$0")" && pwd)
if [ -n "${KEY_SANITIZER:-}" ]; then
    LISTENER_CMD="'$(sq "$KEY_SANITIZER")'"
elif command -v key-sanitizer >/dev/null 2>&1; then
    LISTENER_CMD="key-sanitizer"
elif [ -f "$SELF_DIR/../src/key_sanitizer.py" ]; then
    LISTENER_CMD="python3 '$(sq "$SELF_DIR/../src/key_sanitizer.py")'"
else
    echo "${0##*/}: key-sanitizer not found; launching game without it" >&2
    exec "$@"
fi

# ---- cleanup ---------------------------------------------------------------
LISTENER_PID=""
cleanup() {
    [ -n "$LISTENER_PID" ] || return 0
    pid=$LISTENER_PID
    LISTENER_PID=""
    kill "$pid" 2>/dev/null || return 0
    if kill -0 "$pid" 2>/dev/null; then
        sleep 1
        kill -0 "$pid" 2>/dev/null && kill -KILL "$pid" 2>/dev/null
    fi
    wait "$pid" 2>/dev/null
    return 0
}
trap cleanup EXIT
trap 'cleanup; exit 129' HUP
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

# ---- start listener --------------------------------------------------------
# Steam injects LD_PRELOAD (overlay) and runtime LD_LIBRARY_PATH; they can break
# host python/xdotool, so strip them for the listener only.
LOG_REDIR=""
[ -n "${KEY_SANITIZER_LOG:-}" ] && LOG_REDIR=">>'$(sq "$KEY_SANITIZER_LOG")' 2>&1"

# --watch-pid: the listener also exits by itself if this wrapper is SIGKILLed.
eval "env -u LD_PRELOAD -u LD_LIBRARY_PATH ${KEY_SANITIZER_PREFIX:-} \
    $LISTENER_CMD --watch-pid $$ $LISTENER_ARGS $LOG_REDIR &"
LISTENER_PID=$!

# ---- run the game (foreground, so its stdin/tty are preserved) -------------
"$@"
STATUS=$?
exit "$STATUS"
