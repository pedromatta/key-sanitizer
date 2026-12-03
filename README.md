# key-sanitizer

[![CI](https://github.com/YOUR_USER/key-sanitizer/actions/workflows/ci.yml/badge.svg)](https://github.com/YOUR_USER/key-sanitizer/actions)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)
![Platform: Linux](https://img.shields.io/badge/platform-Linux-lightgrey)
![Wayland + XWayland](https://img.shields.io/badge/Wayland-XWayland-green)

**Make desktop companion games (Typing Desktop Companion, Little Writer Desktop Companion,
Bongo Cat, ...) react to your typing on Wayland, *without* letting them see what you type.**

A tiny Python daemon reads "a key went down" events from your keyboards through `evdev`
and sends **one fixed dummy key** (default `space`) to **only the game's window** with `xdotool`.
The game learns *that* you typed, never *what*.

```
 physical keyboards ──► /dev/input/event*  (evdev, read-only, never grabbed)
                               │  key-down only; key code discarded
                               ▼
                        key-sanitizer ──► xdotool key --window <game> space
                                                       │
                                                       ▼
                                  game (Proton/Wine/XWayland) sees only "space"
```

> **Status note:** the design relies on `xdotool key --window` (XSendEvent) reaching Wine's
> keyboard handling. Verify on your setup with `--dry-run` first (see [Troubleshooting](#troubleshooting)).

---

## Threat model

**Why the usual fix is unsafe.** Wayland isolates clients: no app can read another app's input.
Proton/Wine "global typing" features rely on X11, where any client can read all keys. To keep
such apps working, XWayland compositors offer a compatibility switch (KDE Plasma:
*Legacy X11 App Support → Always*). Turning it on lets **every X11/XWayland client**, including
every Wine/Proton game, Electron app, and anything with the X socket, receive every key you type,
**passwords included**.

**What key-sanitizer changes.**

| | "Legacy X11: Always" | key-sanitizer |
|---|---|---|
| Who can see real keystrokes | every XWayland client | **only** the key-sanitizer process (and whoever can read `/dev/input`, see below) |
| What the game receives | every real key | one constant dummy key, targeted at one window |
| Compositor isolation | weakened for all X11 apps | **kept** (set it to *Never*) |
| Game can log keys? | yes | no: it never receives them |

**What it does *not* do** (please read):

- Reading `/dev/input/event*` requires membership in a group such as `input`. **Any process
  running as your user while that group is active can read raw keystrokes.** This is a
  trade-off: sandboxed apps (Flatpak/Snap without `--device=all`) and anything that only has X11
  access lose that ability, but unsandboxed native programs you run still have it. Mitigations are in
  [Permissions](#permissions-read-this-first) and [Hardening](#hardening).
- key-sanitizer itself is ~300 lines. Audit it: only `src/key_sanitizer.py` touches input data. The key
  *code* is compared against a numeric range and dropped; it is never stored, logged, or forwarded
  (even `--dry-run` logs only "keypress detected").
- Timing leaks: the game sees *when* you type (that is the point).
- Native Wayland windows cannot be targeted (`xdotool` is X11-only); see [Compositor notes](#desktop-environment--compositor-notes).

---

## Quick start (Steam)

1. Install (below) and make sure you're in the right group.
2. Steam → game → **Properties → Launch Options** (use an **absolute** path):

   ```
   /usr/local/bin/key-sanitizer-steam --window "Typing" -- %command%
   ```

   From a git checkout: `/path/to/key-sanitizer/scripts/steam-wrapper.sh --window "Typing" -- %command%`

   Options before `--` go to the listener; everything after it is the game. More examples:

   ```
   key-sanitizer-steam --window "Little Writer" --key a --debounce 40 -- %command%
   KEY_SANITIZER_LOG=/tmp/ks.log key-sanitizer-steam -w Typing -- %command%
   ```

The wrapper starts the listener in the background, runs the game in the foreground, and stops the
listener when the game exits (EXIT/INT/TERM/HUP traps). Belt and braces: the listener also exits
if its parent wrapper dies (`--watch-pid`) or when the game window closes. The wrapper strips
Steam's `LD_PRELOAD`/`LD_LIBRARY_PATH` from the listener only, so host Python/xdotool keep working.

### Standalone usage

```bash
key-sanitizer --list-devices                  # which devices count as keyboards?
key-sanitizer --window "Typing" --dry-run -v  # test: logs detections, sends nothing
key-sanitizer --window "Typing"               # real thing
```

| Option | Default | Meaning |
|---|---|---|
| `-w, --window PATTERN` | `Typing` | window title substring/regex (`xdotool search --name`) |
| `-k, --key KEY` | `space` | dummy key sent (any xdotool key name: `a`, `F13`, `Return`, ...) |
| `-d, --debounce MS` | `0` | min. ms between forwarded keys |
| `--dry-run` | off | log detections, send nothing |
| `-D, --device PATH` | auto | only use these `/dev/input/eventN` (repeatable) |
| `--exclude NAME` | none | ignore devices whose name contains NAME (repeatable) |
| `--no-exit` | off | keep running after the window closes (service mode) |
| `--exit-grace SEC` | `3` | how long the window must be gone before exit |
| `--startup-timeout SEC` | `0` | exit if the window never appears |

Multiple keyboards are handled via `selectors` (non-blocking); new keyboards are picked up
within ~2 s and unplugged ones are dropped cleanly. Devices are never grabbed, so normal typing is untouched.

---

## Installation

You need `python-evdev`, `xdotool`, and read access to your keyboards' `/dev/input/event*` nodes.

```bash
git clone https://github.com/YOUR_USER/key-sanitizer && cd key-sanitizer
sudo make install            # -> /usr/local/bin/key-sanitizer and key-sanitizer-steam
```

### Arch Linux

```bash
sudo pacman -S --needed python-evdev xdotool
sudo usermod -aG input "$USER"     # then log out and back in
```

### Debian / Ubuntu

```bash
sudo apt install python3-evdev xdotool
sudo usermod -aG input "$USER"     # then log out and back in
```

### Fedora

```bash
sudo dnf install python3-evdev xdotool
sudo usermod -aG input "$USER"     # then log out and back in
```

Verify: `id -nG | tr ' ' '\n' | grep -x input` and `key-sanitizer --list-devices`.

### NixOS

**1. Permissions, declaratively** (`configuration.nix`):

```nix
{ pkgs, ... }: {
  users.users.alice.extraGroups = [ "input" ];   # replace alice
  environment.systemPackages = [ pkgs.xdotool ]; # only needed for the no-flake route
}
```

**2a. Zero-install, no flakes** (`scripts/key-sanitizer-nix.sh` has a `nix-shell` shebang):

```bash
./scripts/key-sanitizer-nix.sh --window "Typing" --dry-run
```

**2b. Flake**:

```bash
nix run github:pedromatta/key-sanitizer -- --window "Typing"
nix develop            # dev shell: python3 + evdev, xdotool, shellcheck
nix build              # ./result/bin/{key-sanitizer,key-sanitizer-steam}
```

Install system-wide from your own flake:

```nix
# flake.nix
inputs.key-sanitizer.url = "github:pedromatta/key-sanitizer";
# configuration module
environment.systemPackages = [ inputs.key-sanitizer.packages.${pkgs.stdenv.hostPlatform.system}.default ];
```

Then Steam launch options: `key-sanitizer-steam --window "Typing" -- %command%`
(both binaries are wrapped so `python3Packages.evdev` and `xdotool` are found automatically).
`nix-build` also works without flakes (`default.nix`).

---

## Permissions (read this first)

Opening `/dev/input/event*` is what allows keystroke capture, so understand what you grant:

| Option | Grants | Notes |
|---|---|---|
| `input` group (above) | read **all** input devices (keyboards, mice, gamepads) for every process of your user | simplest, most common |
| **udev rule + dedicated group** ([contrib/70-key-sanitizer.rules](contrib/70-key-sanitizer.rules)) | read **keyboards only**, only for group `keysanitizer` | narrower; same per-user exposure |
| [Hardening](#hardening) (sudoers) | group applies **only** to the listener process | strongest, more setup |

NixOS version of the udev option:

```nix
users.groups.keysanitizer = { };
users.users.alice.extraGroups = [ "keysanitizer" ];
services.udev.extraRules = ''
  SUBSYSTEM=="input", KERNEL=="event[0-9]*", ENV{ID_INPUT_KEYBOARD}=="1", GROUP="keysanitizer", MODE="0640"
'';
```

Do **not** `chmod 666 /dev/input/event*`; that exposes keystrokes to every account and sandbox.

### Hardening

Keep your login session *out* of the `input` group, and give the group only to the listener via sudo:

```
# /etc/sudoers.d/key-sanitizer   (edit with visudo; alice = your user)
alice ALL=(alice:input) NOPASSWD:SETENV: /usr/local/bin/key-sanitizer
```

```
KEY_SANITIZER_PREFIX="sudo -g input --preserve-env=DISPLAY,XAUTHORITY" \
  /usr/local/bin/key-sanitizer-steam --window Typing -- %command%
```

Use a root-owned, non-writable install path (e.g. `/usr/local/bin`), never a user-writable
script, since the sudoers rule trusts that path. This is an advanced setup; test it with `--dry-run` first.

---

## Desktop environment / compositor notes

The listener works at the evdev level, so it is compositor-independent. The only
compositor-specific part is whether `xdotool` can see the game window, which holds for any
XWayland window.

### KDE Plasma 6

*System Settings → Application Permissions → Legacy X11 App Support* (older 6.x: under Keyboard).
Set **"Allow legacy X11 apps to read keystrokes typed in all apps"** to **Never**. The default
is more permissive than Never, and the *Always* workaround is exactly what this tool replaces.
Wording varies slightly between Plasma versions. Sending synthetic events to a specific
XWayland window does not need the setting. If Steam/Proton is started from KDE's launcher the game
is an XWayland client, which is what `xdotool` targets.

### GNOME (Wayland)

Mutter does not forward global keys to X11 clients, which is the behavior you want; nothing to
change. Proton games run under XWayland; `xdotool search` sees them.

### wlroots: Hyprland, Sway, river, ...

XWayland must be enabled (Hyprland: default; Sway: `xwayland enable`). Check that your game
is really an X11 window:

```bash
hyprctl clients -j | jq '.[] | select(.xwayland) | .title'
swaymsg -t get_tree | jq '.. | objects | select(.shell? == "xwayland") | .name'
```

If a game runs **natively on Wayland** (e.g. Proton with `PROTON_ENABLE_WAYLAND=1`, or a native
Linux build), `xdotool` cannot see or target it. Unset the Wayland option so it runs through XWayland.
Sending synthetic input to native Wayland clients needs compositor-specific tools and is out of
scope here.

---

## Troubleshooting

**"permission denied" / no keyboards:** you're not in the group *in the current session*. Log out
and in, check `id`. Then `key-sanitizer --list-devices`.

**The listener never finds the window.** Check the real title: `xdotool search --onlyvisible --name "." getwindowname %@`
lists visible X11 window titles. `--window` is a regex matched against the title; Wine games often
have titles that differ from the Steam name. Make the pattern specific enough to avoid matching
other windows (e.g. a terminal or browser tab titled "Typing ..."); the first match wins.
Use `-v` to see matches. Wine windows only count as *visible* once mapped, so allow a few seconds after launch.

**Game ignores `space` / needs another key:** try `--key a`, `--key Return`, or a key the game
treats as "typing" (many companion games accept any key; a few filter on letters). Stay with
harmless keys; avoid anything the game could map to an action you care about.

**Nothing happens at all:** run `key-sanitizer -w Typing --dry-run -v`. If detections appear but the game
doesn't react, the problem is delivery (window title, key choice, or the game requiring real
focus/XInput2 rather than synthetic key events). If no detections appear, it's permissions
or the wrong device (`--list-devices`, `--device /dev/input/eventN`).

**Double triggers / duplicates:** tools like `keyd`/`kmonad` expose a virtual keyboard
next to the physical one. Exclude one with `--exclude "keyd virtual"` or set `--debounce 30`.

**Rapid typing floods the game:** raise `--debounce` (e.g. 30-60 ms). Auto-repeat is already ignored.

**Multiple keyboards:** all keyboard-like devices are used automatically; restrict with `-D` or
skip some with `--exclude`. Devices plugged in later are picked up within ~2 s.

**Flatpak Steam:** the sandbox has no `/dev/input` and no host `xdotool`, so the wrapper in Launch Options
cannot work. Run the listener **on the host** instead, outside the sandbox, using the supplied user unit
([contrib/key-sanitizer.service](contrib/key-sanitizer.service)) or any terminal:

```bash
key-sanitizer --window "Typing" --no-exit
```

The host `xdotool` reaches the same XWayland display, so no sandbox permissions need loosening. Do **not**
"fix" Flatpak by granting Steam `--device=all`; that hands every sandboxed app raw keyboard access.

**Listener keeps running / exits too early:** it exits ~3 s after the window disappears (`--exit-grace`),
or when the wrapper dies. Use `--no-exit` for service mode, `--exit-grace 10` for launchers that recreate the window.

**Steam shows no logs:** set `KEY_SANITIZER_LOG=/tmp/key-sanitizer.log` in the launch options.

---

## Development

```bash
make test               # unit tests (no evdev needed)
make lint               # shellcheck
nix develop             # reproducible dev shell
```

```
.
├── src/key_sanitizer.py          # the daemon
├── scripts/steam-wrapper.sh      # POSIX sh Steam launch wrapper
├── scripts/key-sanitizer-nix.sh  # nix-shell zero-install runner
├── contrib/70-key-sanitizer.rules, key-sanitizer.service
├── flake.nix, default.nix        # Nix package + devShell
├── tests/, Makefile, .github/workflows/ci.yml
└── LICENSE (MIT)
```

## License

MIT. See [LICENSE](LICENSE). Replace `YOUR_USER` in the badges/URLs before publishing.
