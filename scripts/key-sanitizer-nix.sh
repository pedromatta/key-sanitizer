#! /usr/bin/env nix-shell
#! nix-shell -i bash -p "python3.withPackages (ps: [ ps.evdev ])" xdotool
# SPDX-License-Identifier: MIT
# Zero-install runner for NixOS / Nix users (no flakes required):
#   ./scripts/key-sanitizer-nix.sh --window "Typing"
# You still need to be in the 'input' group (see README).
exec python3 "$(dirname "$0")/../src/key_sanitizer.py" "$@"
