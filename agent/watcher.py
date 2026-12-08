#!/usr/bin/env python3
"""Launch agent: apply an auto profile when the display layout changes.

    watcher.py run          Watch in the foreground (what launchd runs)
    watcher.py install      Install and start the launch agent
    watcher.py uninstall    Stop and remove it
    watcher.py status       Is it running? Last log lines.

It polls a cheap CoreGraphics fingerprint of the active displays (ids and
pixel sizes) every couple of seconds, waits for changes to settle, then applies the auto profile marked `"watch": true` when a display appeared
or a display's native resolution changed. Mark one in the editor ("Apply
automatically when the display layout changes"). With none marked, it does
nothing. A monitor switching its picture-by-picture layout reports a new
native resolution, so that counts.

It does not react to displays going away, mode changes or mirroring. So it
won't fight a profile that turns a monitor off on purpose, or a mode you
picked by hand.

Stdlib only. All display logic lives in lib/bdprofiles.py.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))

import bdprofiles as core  # noqa: E402

LABEL = "com.grybkov.betterdisplay.watcher"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / "Library" / "Logs" / "betterdisplay-profiles-watcher.log"

# Wait this long after the last display event before acting. A layout switch
# or a monitor waking up fires a burst of events over a second or two.
SETTLE = 2.5
# When BetterDisplay or its CLI isn't available (right after login, or CLI
# integration off), retry with backoff from RETRY up to RETRY_MAX.
RETRY = 5.0
RETRY_MAX = 60.0
# Never apply more often than this, so a flapping monitor can't cause
# back-to-back display switching.
MIN_APPLY_INTERVAL = 10.0
# Keep the log small: trim it to the last half when it passes this size.
LOG_MAX = 256 * 1024

# How often to look at the display fingerprint. A few CoreGraphics calls,
# no BetterDisplay CLI, so this is cheap.
POLL = 2.0


def trim_log() -> None:
    try:
        if LOG.stat().st_size > LOG_MAX:
            data = LOG.read_bytes()[-LOG_MAX // 2:]
            LOG.write_bytes(data[data.find(b"\n") + 1:])
    except OSError:
        pass


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def notify(msg: str) -> None:
    if core.setting("BD_WATCH_NOTIFY", "1") != "1":
        return
    script = f"display notification {json_quote(msg)} with title \"BetterDisplay\""
    subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True)


def json_quote(s: str) -> str:
    # AppleScript string literal: escape backslashes and quotes.
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def signature() -> set[tuple[str, str]]:
    """(display, native resolution) for every physical display that is on.

    Native resolution, not the current mode: modes change when a profile is
    applied, natives only when hardware or the monitor's layout changes.
    """
    out = set()
    for d in core.known_displays():
        if not d["on"] or d["virtual"]:
            continue
        key = d.get("UUID") or f"{d.get('originalName')}#{d.get('serial')}"
        out.add((key, core.native_resolution(d) or "?"))
    return out


class Watcher:
    def __init__(self):
        self.idle_logged = False
        self.baseline: set[tuple[str, str]] = set()  # empty: act once at start
        self.dirty = True
        self.last_event = 0.0
        self.retry = RETRY
        self.last_apply = -MIN_APPLY_INTERVAL

    def retry_later(self, why: str) -> None:
        if self.retry == RETRY:
            log(f"waiting: {why}")
        self.dirty = True
        self.last_event = time.monotonic() + self.retry - SETTLE
        self.retry = min(self.retry * 2, RETRY_MAX)

    def check(self) -> None:
        """Never raises: an exception here would kill the agent, and launchd
        would restart it into a fresh baseline and re-apply in a loop."""
        try:
            self._check()
        except Exception as e:  # corrupt profiles file, odd CLI output, ...
            log(f"error: {type(e).__name__}: {e}")
            self.retry_later("after an error")

    def _check(self) -> None:
        self.dirty = False
        if time.monotonic() - self.last_apply < MIN_APPLY_INTERVAL:
            self.dirty = True  # look again once the interval has passed
            return
        try:
            core.ensure_running()
            sig = signature()
        except core.BDError as e:
            self.retry_later(str(e))
            return
        self.retry = RETRY

        new = sig - self.baseline
        self.baseline = sig
        if not new:
            return
        # Read every time: the mark can move or disappear while we run.
        profile = core.watched_profile(core.load_profiles())
        if profile is None:
            if not self.idle_logged:
                log("no auto profile is set to apply automatically; doing nothing")
                self.idle_logged = True
            return
        self.idle_logged = False
        log("new: " + ", ".join(f"{k[:8]}… {n}" for k, n in sorted(new)) + f"; applying '{profile}'")
        self.last_apply = time.monotonic()
        try:
            msg = core.cmd_apply(profile)
            log(msg.replace("\n", " | "))
            notify(msg.splitlines()[0])
        except core.BDError as e:
            log(f"not applied: {e}")
        # Our own apply can turn displays on; don't count those as new later.
        try:
            self.baseline = signature()
        except core.BDError:
            pass

    def run(self) -> None:
        # Why polling: CGDisplayRegisterReconfigurationCallback registers fine
        # from a plain python3 process but never delivers events (no app /
        # WindowServer event connection). Checked with a resolution change:
        # zero callbacks, while the queries below saw the new size at once.
        cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        cg.CGGetActiveDisplayList.argtypes = [
            ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)
        ]
        for fn in ("CGDisplayPixelsWide", "CGDisplayPixelsHigh"):
            getattr(cg, fn).argtypes = [ctypes.c_uint32]
            getattr(cg, fn).restype = ctypes.c_size_t

        def fingerprint() -> tuple:
            ids = (ctypes.c_uint32 * 32)()
            n = ctypes.c_uint32()
            cg.CGGetActiveDisplayList(32, ids, ctypes.byref(n))
            return tuple(
                (ids[i], cg.CGDisplayPixelsWide(ids[i]), cg.CGDisplayPixelsHigh(ids[i]))
                for i in range(n.value)
            )

        trim_log()
        try:
            target = core.watched_profile(core.load_profiles()) or "none set"
        except Exception:
            target = "unknown"
        log(f"watching; applies '{target}' from {core.profiles_path()}")
        last = fingerprint()
        while True:
            time.sleep(POLL)
            now = fingerprint()
            if now != last:
                last = now
                self.dirty = True
                self.last_event = time.monotonic()
            if self.dirty and time.monotonic() - self.last_event >= SETTLE:
                self.check()
                last = fingerprint()  # don't count our own changes


# --------------------------------------------------------------------------
# launchd


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install() -> str:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    script = str(Path(__file__).resolve())
    plist = {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/python3", script, "run"],
        "RunAtLoad": True,
        # Restart only while the script exists: if the workflow is moved or
        # deleted, launchd stops instead of restarting a missing file forever.
        "KeepAlive": {"PathState": {script: True}},
        "ThrottleInterval": 30,
        "LimitLoadToSessionType": "Aqua",
        "ProcessType": "Background",
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
    }
    with open(PLIST, "wb") as f:
        plistlib.dump(plist, f)
    _launchctl("bootout", f"{_domain()}/{LABEL}")  # fine if it wasn't loaded
    r = _launchctl("bootstrap", _domain(), str(PLIST))
    if r.returncode != 0:
        return f"Could not start the watcher: {r.stderr.strip() or r.stdout.strip()}"
    target = core.watched_profile(core.load_profiles())
    if target:
        return f"Watcher installed. It applies '{target}' when the display layout changes."
    return ("Watcher installed, but no auto profile is set to apply automatically. "
            "Open one in the editor and check 'Apply automatically'.")


def uninstall() -> str:
    _launchctl("bootout", f"{_domain()}/{LABEL}")
    if PLIST.exists():
        PLIST.unlink()
        return "Watcher removed"
    return "Watcher was not installed"


def is_running() -> bool:
    r = _launchctl("print", f"{_domain()}/{LABEL}")
    return r.returncode == 0 and "state = running" in r.stdout


def status() -> str:
    lines = [f"installed: {PLIST.exists()}", f"running: {is_running()}", f"log: {LOG}"]
    if LOG.exists():
        with open(LOG, "rb") as f:
            f.seek(max(0, LOG.stat().st_size - 4096))
            lines += ["", *f.read().decode(errors="replace").splitlines()[-10:]]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else ""
    if cmd == "run":
        Watcher().run()
    elif cmd == "install":
        print(install())
    elif cmd == "uninstall":
        print(uninstall())
    elif cmd == "status":
        print(status())
    else:
        print(__doc__.strip())
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
