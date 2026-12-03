#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
key-sanitizer: let desktop-companion games react to typing, without a keylogger.

Reads *only the fact that a key went down* from physical keyboards via evdev
(/dev/input/event*), and forwards one harmless dummy keystroke (default: "space")
to a single X11/XWayland window via ``xdotool key --window``.

Privacy properties (by construction):
  * The evdev key *code* is only compared against "is this a keyboard key?";
    it is never stored, logged, or forwarded.
  * The devices are never grabbed (no EVIOCGRAB): your desktop still receives
    all input normally.
  * The only thing sent to X11 is the configured dummy key, to one window.
  * Key auto-repeat (value == 2) and key releases (value == 0) are ignored.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import time
from typing import Callable, Dict, List, Optional, Set

try:
    from evdev import InputDevice, ecodes, list_devices
except ImportError:  # reported nicely in main(); keeps helpers importable for tests
    InputDevice = ecodes = list_devices = None  # type: ignore[assignment]

__version__ = "1.0.0"

log = logging.getLogger("key-sanitizer")

RESCAN_INTERVAL = 2.0       # seconds between hot-plug scans
WINDOW_POLL_INTERVAL = 1.0  # seconds between target-window checks
LOOP_TICK = 0.25            # max select() sleep; bounds signal/shutdown latency
XDOTOOL_TIMEOUT = 2.0       # seconds before an xdotool call is abandoned

# Conservative whitelist of xdotool key names ("space", "a", "F13", "ctrl+shift+x").
KEY_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_+\-]*$")


# --------------------------------------------------------------------------- #
# Small pure helpers (unit-tested)
# --------------------------------------------------------------------------- #
def key_name(value: str) -> str:
    """argparse type: validate an xdotool key name."""
    if not KEY_NAME_RE.match(value):
        raise argparse.ArgumentTypeError(
            f"invalid key name {value!r} (allowed: letters, digits, '_', '+', '-')"
        )
    return value


class Debouncer:
    """Allows at most one event per ``interval_ms`` milliseconds."""

    def __init__(self, interval_ms: float, clock: Callable[[], float] = time.monotonic):
        self.interval = max(0.0, float(interval_ms)) / 1000.0
        self._clock = clock
        self._last: Optional[float] = None

    def allow(self) -> bool:
        now = self._clock()
        if self.interval and self._last is not None and (now - self._last) < self.interval:
            return False
        self._last = now
        return True


def xdotool(*args: str) -> Optional[subprocess.CompletedProcess]:
    """Run xdotool without a shell. Returns None on timeout/exec failure."""
    try:
        return subprocess.run(
            ["xdotool", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=XDOTOOL_TIMEOUT,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        log.debug("xdotool %s failed: %s", " ".join(args), exc)
        return None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# --------------------------------------------------------------------------- #
# Core daemon
# --------------------------------------------------------------------------- #
class KeySanitizer:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.sel = selectors.DefaultSelector()
        self.devices: Dict[str, "InputDevice"] = {}
        self.rejected: Set[str] = set()   # non-keyboards / excluded; skip re-probing
        self.denied: Set[str] = set()     # permission-denied paths (warn once)
        self.debounce = Debouncer(args.debounce)
        self.window_id: Optional[str] = None
        self.window_ever_found = False
        self.lost_since: Optional[float] = None
        self.started = time.monotonic()
        self.next_window_poll = 0.0
        self.x_ok = True
        self.stop = False
        self.exit_code = 0

    # ---- lifecycle ------------------------------------------------------- #
    def request_stop(self, reason: str, code: int = 0) -> None:
        if not self.stop:
            log.info("stopping: %s", reason)
            self.stop = True
            self.exit_code = code

    def _on_signal(self, signum: int, _frame) -> None:
        self.request_stop(signal.Signals(signum).name)

    def check_environment(self) -> bool:
        problems = []
        if shutil.which("xdotool") is None:
            problems.append("xdotool not found in PATH")
        if not os.environ.get("DISPLAY"):
            problems.append("DISPLAY is not set (is XWayland running?)")
        if not problems:
            return True
        for p in problems:
            (log.warning if self.args.dry_run else log.error)("%s", p)
        if self.args.dry_run:
            log.warning("dry-run: continuing without window matching")
            self.x_ok = False
            return True
        return False

    def run(self) -> int:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, self._on_signal)

        if not self.check_environment():
            return 2

        log.info(
            "key-sanitizer %s: window=%r key=%r debounce=%gms%s",
            __version__, self.args.window, self.args.key, self.args.debounce,
            " [DRY-RUN]" if self.args.dry_run else "",
        )

        self.scan_devices()
        if not self.devices and self.denied:
            log.error(
                "permission denied opening input devices. Add your user to the "
                "'input' group (or use the udev rule in contrib/) and log in again. "
                "See README.md > 'Permissions'."
            )
            return 1
        if not self.devices:
            log.warning("no keyboards found yet; waiting for hot-plug")

        next_scan = time.monotonic() + RESCAN_INTERVAL
        try:
            while not self.stop:
                for key, _ in self.sel.select(timeout=LOOP_TICK):
                    self.handle_readable(key.data)
                now = time.monotonic()
                if now >= next_scan:
                    self.scan_devices()
                    next_scan = now + RESCAN_INTERVAL
                self.poll_window(now)
                self.poll_watchdogs(now)
        finally:
            self.shutdown()
        return self.exit_code

    def shutdown(self) -> None:
        for path in list(self.devices):
            self._unregister(path, "shutdown")
        self.sel.close()

    # ---- input devices --------------------------------------------------- #
    @staticmethod
    def is_keyboard(dev: "InputDevice") -> bool:
        keys = dev.capabilities().get(ecodes.EV_KEY, [])
        return all(k in keys for k in (ecodes.KEY_A, ecodes.KEY_SPACE, ecodes.KEY_ENTER))

    def _excluded(self, name: str) -> bool:
        lowered = name.lower()
        return any(x.lower() in lowered for x in self.args.exclude)

    def scan_devices(self) -> None:
        explicit = bool(self.args.device)
        paths = list(self.args.device) if explicit else list_devices()
        present = set(paths)
        for path in list(self.devices):
            if path not in present:
                self._unregister(path, "disappeared")
        self.rejected &= present  # event numbers get reused after unplug

        for path in paths:
            if path in self.devices or path in self.rejected:
                continue
            try:
                dev = InputDevice(path)
            except PermissionError:
                if path not in self.denied:
                    log.warning("permission denied: %s", path)
                    self.denied.add(path)
                continue
            except OSError as exc:
                log.debug("cannot open %s: %s", path, exc)
                continue
            self.denied.discard(path)
            if explicit or (self.is_keyboard(dev) and not self._excluded(dev.name)):
                self._register(path, dev)
            else:
                self.rejected.add(path)
                dev.close()

    def _register(self, path: str, dev: "InputDevice") -> None:
        os.set_blocking(dev.fd, False)
        self.sel.register(dev, selectors.EVENT_READ, data=path)
        self.devices[path] = dev
        log.info("keyboard added: %s (%s)", path, dev.name)

    def _unregister(self, path: str, reason: str) -> None:
        dev = self.devices.pop(path, None)
        if dev is None:
            return
        try:
            self.sel.unregister(dev)
        except (KeyError, ValueError, OSError):
            pass
        try:
            dev.close()
        except OSError:
            pass
        log.info("keyboard removed: %s (%s)", path, reason)

    def handle_readable(self, path: str) -> None:
        dev = self.devices.get(path)
        if dev is None:
            return
        try:
            for ev in dev.read():
                # Only "key went down" on a keyboard key. The code itself is
                # compared against a range and then dropped.
                if ev.type == ecodes.EV_KEY and ev.value == 1 and ev.code < ecodes.BTN_MISC:
                    self.on_keypress()
        except BlockingIOError:
            pass
        except OSError as exc:  # ENODEV on unplug, etc.
            self._unregister(path, f"read error: {exc}")

    # ---- output ---------------------------------------------------------- #
    def on_keypress(self) -> None:
        if not self.debounce.allow():
            return
        if self.args.dry_run:
            log.info("keypress detected (would send %r to window %s)",
                     self.args.key, self.window_id or "<not found>")
            return
        if self.window_id is None:
            return
        res = xdotool("key", "--window", self.window_id, self.args.key)
        if res is None or res.returncode != 0:
            log.debug("send failed; will re-resolve window")
            self.window_id = None
            self.next_window_poll = 0.0

    # ---- target window --------------------------------------------------- #
    def find_window(self) -> Optional[str]:
        res = xdotool("search", "--onlyvisible", "--name", self.args.window)
        if res is None or res.returncode != 0:
            return None
        ids = res.stdout.split()
        if len(ids) > 1:
            log.debug("%d windows match %r; using first (%s)", len(ids), self.args.window, ids[0])
        return ids[0] if ids else None

    def poll_window(self, now: float) -> None:
        if not self.x_ok or now < self.next_window_poll:
            return
        self.next_window_poll = now + WINDOW_POLL_INTERVAL

        if self.window_id is not None:
            res = xdotool("getwindowname", self.window_id)
            if res is None or res.returncode != 0:
                log.info("target window %s is gone", self.window_id)
                self.window_id = None

        if self.window_id is None:
            wid = self.find_window()
            if wid:
                log.info("target window found: id=%s", wid)
                self.window_id = wid
                self.window_ever_found = True
                self.lost_since = None
            elif self.window_ever_found and not self.args.no_exit:
                if self.lost_since is None:
                    self.lost_since = now
                elif now - self.lost_since >= self.args.exit_grace:
                    self.request_stop("target window closed")

    def poll_watchdogs(self, now: float) -> None:
        if self.args.watch_pid and not pid_alive(self.args.watch_pid):
            self.request_stop(f"watched pid {self.args.watch_pid} exited")
        t = self.args.startup_timeout
        if t > 0 and not self.window_ever_found and now - self.started > t:
            self.request_stop(f"window never appeared within {t:g}s", code=1)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="key-sanitizer",
        description="Forward a sanitized dummy keystroke to one game window whenever "
                    "a physical key is pressed. Real keystrokes are never exposed.",
    )
    p.add_argument("-w", "--window", default="Typing", metavar="PATTERN",
                   help="window title substring/regex (xdotool search --name) "
                        "[default: %(default)s]")
    p.add_argument("-k", "--key", type=key_name, default="space", metavar="KEY",
                   help="dummy xdotool key to send [default: %(default)s]")
    p.add_argument("-d", "--debounce", type=float, default=0.0, metavar="MS",
                   help="minimum milliseconds between forwarded keys [default: 0]")
    p.add_argument("--dry-run", action="store_true",
                   help="log detected key presses; send nothing to X11")
    p.add_argument("-D", "--device", action="append", default=[], metavar="PATH",
                   help="use only this /dev/input/eventN (repeatable); disables "
                        "keyboard auto-detection")
    p.add_argument("--exclude", action="append", default=[], metavar="NAME",
                   help="ignore devices whose name contains NAME (repeatable)")
    p.add_argument("--exit-grace", type=float, default=3.0, metavar="SEC",
                   help="seconds the window must stay gone before exiting [default: 3]")
    p.add_argument("--no-exit", action="store_true",
                   help="keep running when the target window closes (service mode)")
    p.add_argument("--startup-timeout", type=float, default=0.0, metavar="SEC",
                   help="exit if the window never appears within SEC (0 = wait forever)")
    p.add_argument("--watch-pid", type=int, default=0, metavar="PID",
                   help="exit when this PID dies (used by steam-wrapper.sh)")
    p.add_argument("--list-devices", action="store_true",
                   help="list input devices and whether they look like keyboards, then exit")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def list_devices_cmd() -> int:
    found = False
    for path in sorted(list_devices()):
        try:
            dev = InputDevice(path)
        except PermissionError:
            print(f"{path}\t<permission denied>")
            continue
        except OSError:
            continue
        found = True
        kind = "keyboard" if KeySanitizer.is_keyboard(dev) else "other"
        print(f"{path}\t{kind}\t{dev.name}")
        dev.close()
    return 0 if found else 1


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s key-sanitizer: %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    if InputDevice is None:
        log.error("python 'evdev' module not found (see README.md > Installation)")
        return 2
    if args.list_devices:
        return list_devices_cmd()
    return KeySanitizer(args).run()


if __name__ == "__main__":
    sys.exit(main())
