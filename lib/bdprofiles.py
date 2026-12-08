#!/usr/bin/env python3
"""BetterDisplay profiles: the library.

Save and switch multi-monitor setups through BetterDisplay's CLI. Nothing
here knows about Alfred or launchd; alfred/ and agent/ are access layers.

Original summary:

A profile is a snapshot of every display BetterDisplay knows about: which
ones are on, and for each one that is on, its resolution, HiDPI, refresh
rate, color depth and HDR. Set things up in BetterDisplay, save the result
under a name, and switch back to it later.

Usage (CLI):
    lib/bdprofiles.py list
    lib/bdprofiles.py status
    lib/bdprofiles.py where             # which profiles file is in use
    lib/bdprofiles.py show NAME
    lib/bdprofiles.py save NAME
    lib/bdprofiles.py apply NAME
    lib/bdprofiles.py delete NAME
    lib/bdprofiles.py main TAGID                # make a display main
    lib/bdprofiles.py auto NAME CANDIDATE...   # pick the first candidate that fits
    lib/bdprofiles.py watch NAME|--none        # auto profile the watcher applies

Stdlib only. Talks to BetterDisplay through its bundled CLI binary.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Workflow root: Alfred keeps the workflow's prefs.plist there.
ROOT = HERE.parent
LOCAL_DIR = Path.home() / ".config" / "betterdisplay-profiles"
# "Last applied" is per Mac, so it stays local even when profiles sync.
STATE_PATH = LOCAL_DIR / "state.json"

# Settings captured by `save`.
CAPTURE_KEYS = ("resolution", "hiDPI", "refreshRate", "colorDepth", "hdr")
# Settings that together select a display mode.
MODE_KEYS = ("resolution", "hiDPI", "refreshRate", "colorDepth")
# Stored, but only used to prefer a mode. macOS picks the bit depth itself
# (an HDR display can come back at 16 bpc instead of 10), so a different
# value is not a mismatch.
SOFT_KEYS = {"colorDepth"}
# Settings keys become BetterDisplay CLI flags (`-key=value`). Profiles are
# plain JSON and may come from a synced folder or someone else, so only
# simple names pass, and never ones that pick a different display, target,
# or trigger resets, raw DDC writes or app-level actions.
SETTING_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
BLOCKED_KEYS = {
    "tagID", "UUID", "displayID", "name", "nameLike", "n", "originalName",
    "originalNameLike", "productName", "productNameLike", "vendor", "model",
    "serial", "alphanumericSerial", "registryLocation", "yearOfManufacture",
    "weekOfManufacture", "type", "deviceType", "objectType",
    "displayWithMouse", "displayWithFocus", "displayWithMainStatus",
    "displayWithNonMainStatus", "targetTagID", "targetUUID", "targetDisplayID",
    "targetName", "targetN", "targetNameLike", "targetOriginalName",
    "targetOriginalNameLike", "targetSelf", "value", "offset", "min", "max",
    "specifier", "connected", "ddc", "ddcAlt", "vcp", "hardwareFactoryReset",
    "hardwarePowerOff", "customEDID", "applyCustomEDID", "applyFactoryEDID",
    "autoApplyCustomEDID", "restartApp", "quitApp", "disconnectAllButMain",
    "connectAllDisplays", "swapIdenticalDisplays", "reinitialize", "sendCEC",
    "settingsWindow", "appMenu",
}


def valid_setting_key(k: str) -> bool:
    return bool(SETTING_KEY.match(k)) and k not in BLOCKED_KEYS


# How long to wait for a display to come up after turning it on.
CONNECT_TIMEOUT = 12.0


class BDError(Exception):
    pass


# --------------------------------------------------------------------------
# Configuration
#
# Alfred passes its workflow configuration as environment variables and
# stores changed values in prefs.plist in the workflow root. Reading that file
# too means the CLI and Alfred always agree on where profiles live.


def _workflow_prefs() -> dict:
    try:
        with open(ROOT / "prefs.plist", "rb") as f:
            return plistlib.load(f)
    except (OSError, plistlib.InvalidFileException):
        return {}


def setting(name: str, default: str = "") -> str:
    # Empty counts as unset: Alfred UI passes declared variables even when blank.
    if os.environ.get(name):
        return os.environ[name]
    return str(_workflow_prefs().get(name, default))


BD_BIN = setting("BD_BIN", "/Applications/BetterDisplay.app/Contents/MacOS/BetterDisplay")


def alfred_preferences_dir() -> Path | None:
    """Alfred's active preferences folder, which follows its sync setting."""
    if os.environ.get("alfred_preferences"):
        return Path(os.environ["alfred_preferences"])
    try:
        prefs = json.loads(
            (Path.home() / "Library/Application Support/Alfred/prefs.json").read_text()
        )
        return Path(prefs["current"])
    except (OSError, ValueError, KeyError):
        return None


def profiles_path() -> Path:
    custom = setting("BD_PROFILES").strip()
    if custom:
        return Path(os.path.expanduser(custom))
    if setting("BD_STORE", "local") == "alfred":
        prefs = alfred_preferences_dir()
        if prefs is None:
            raise BDError("Alfred preferences folder not found")
        # Next to Alfred.alfredpreferences, so it syncs wherever Alfred syncs
        # (iCloud, Dropbox, ...) without living inside Alfred's own bundle.
        return prefs.parent / "betterdisplay-profiles" / "profiles.json"
    return LOCAL_DIR / "profiles.json"


# --------------------------------------------------------------------------
# BetterDisplay access


def bd(*args: str) -> str | None:
    """Run a BetterDisplay CLI command. Return stdout, or None on failure."""
    try:
        proc = subprocess.run([BD_BIN, *args], capture_output=True, text=True, timeout=15)
    except FileNotFoundError:
        raise BDError(f"BetterDisplay binary not found at {BD_BIN}")
    except subprocess.TimeoutExpired:
        raise BDError("BetterDisplay did not respond (timeout)")
    out = proc.stdout.strip()
    if proc.returncode != 0 or out == "Failed.":
        return None
    return out


def ensure_running() -> None:
    proc = subprocess.run(["/usr/bin/pgrep", "-x", "BetterDisplay"], capture_output=True)
    if proc.returncode != 0:
        raise BDError("BetterDisplay is not running")


_cg = None


def _coregraphics():
    global _cg
    if _cg is None:
        _cg = ctypes.CDLL(ctypes.util.find_library("CoreGraphics"))
        for fn in ("CGDisplayIsBuiltin", "CGDisplayMirrorsDisplay"):
            getattr(_cg, fn).restype = ctypes.c_uint32
            getattr(_cg, fn).argtypes = [ctypes.c_uint32]
    return _cg


def is_builtin(display_id: str) -> bool:
    """Ask CoreGraphics. Works only for displays that are on."""
    try:
        return bool(_coregraphics().CGDisplayIsBuiltin(int(display_id)))
    except ValueError:
        return False


def mirror_source(display_id: str) -> str | None:
    """displayID this display mirrors, or None. BetterDisplay's `get -mirror`
    only says "on" for both sides; CoreGraphics knows the direction."""
    try:
        src = _coregraphics().CGDisplayMirrorsDisplay(int(display_id))
    except ValueError:
        return None
    return str(src) if src else None


def known_displays() -> list[dict]:
    """Displays and virtual screens BetterDisplay knows about, on or off.

    Adds `on` (displayID 0 means off) and `builtin`. Monitors unplugged at
    the cable usually are not listed at all.
    """
    raw = bd("get", "-identifiers")
    if raw is None:
        raise BDError("Could not list displays (is CLI integration enabled?)")
    # The CLI prints `{...},{...}` without the surrounding brackets.
    out = []
    # CoreGraphics can only tell for displays that are on. Remember the
    # built-in's tagID so it is still known while it is off.
    builtin_tag = load_state().get("builtin_tag")
    items = [
        d for d in json.loads(f"[{raw}]")
        if d.get("deviceType") in ("Display", "VirtualScreen") and "tagID" in d
    ]

    def connected(d):
        # Virtual screens that are off drop to displayID 0. Physical displays
        # turned off in BetterDisplay keep their displayID, so ask.
        if d.get("displayID", "0") == "0":
            return False
        return bd("get", *sel(d), "-connected") == "on"

    with ThreadPoolExecutor(max_workers=8) as ex:
        states = list(ex.map(connected, items))
    for d, on in zip(items, states):
        if d.get("UUID") == "UNKNOWN":
            d["UUID"] = None
        d["on"] = on
        if d["on"]:
            d["builtin"] = is_builtin(d["displayID"])
            if d["builtin"]:
                builtin_tag = d["tagID"]
                save_state(builtin_tag=builtin_tag)
        else:
            d["builtin"] = d["tagID"] == builtin_tag
        d["virtual"] = d["deviceType"] == "VirtualScreen"
        d["mirrors"] = mirror_source(d["displayID"]) if d["on"] else None
        out.append(d)
    return out


def sel(d: dict) -> list[str]:
    # tagID is stable within this Mac. objectType keeps a virtual screen's
    # definition from answering alongside its display.
    return [f"-tagID={d['tagID']}", "-objectType=display"]


def read_settings(d: dict, keys=CAPTURE_KEYS) -> dict:
    """Read settings one by one. Combined gets come back in an unstable order.

    Unsupported settings (for example HDR on a built-in panel) are left out.
    """
    # Gets run in parallel: each CLI call costs ~0.15s, and BetterDisplay
    # answers concurrent reads correctly (checked against sequential reads).
    keys = list(keys)
    with ThreadPoolExecutor(max_workers=8) as ex:
        values = ex.map(lambda k: bd("get", *sel(d), f"-{k}"), keys)
    return {k: v for k, v in zip(keys, values) if v}


def snapshot_settings(d: dict) -> dict:
    """Settings to store for a display that is on. `main` is stored only on
    the main display: macOS has no "not main", only "make this one main"."""
    if d.get("mirrors"):
        # A mirroring display shows the main display; macOS picks its mode.
        return {"mirror": "main"}
    out = read_settings(d, (*CAPTURE_KEYS, "main"))
    if out.pop("main", None) == "on":
        out["main"] = "on"
    return out


def cmd_main(tag: str) -> str:
    ensure_running()
    d = next((d for d in known_displays() if d["tagID"] == tag and d["on"]), None)
    if d is None:
        raise BDError("Display not found or off")
    if bd("set", *sel(d), "-main=on") is None:
        raise BDError(f"Could not make {label(d)} main")
    return f"{label(d)} is now the main display"


def native_resolution(d: dict) -> str | None:
    """The panel's native pixel size, e.g. 5120x2160. The LG reports a
    different one in each split (PBP) layout, which is how auto profiles tell
    the layouts apart: the display's UUID stays the same."""
    raw = bd("get", *sel(d), "-displayModeList")
    best = None
    for line in (raw or "").splitlines():
        m = MODE_LINE.match(line.strip())
        if m and " Native" in line and m.group(3) is None:  # LoDPI = real pixels
            w, h = map(int, m.group(2).split("x"))
            if best is None or w * h > best[0]:
                best = (w * h, m.group(2))
    return best[1] if best else None


def set_connected(d: dict, on: bool) -> bool:
    return bd("set", f"-tagID={d['tagID']}", f"-connected={'on' if on else 'off'}") is not None


def lid_closed() -> bool:
    out = subprocess.run(
        ["/usr/sbin/ioreg", "-r", "-k", "AppleClamshellState", "-d", "4"],
        capture_output=True, text=True,
    ).stdout
    return '"AppleClamshellState" = Yes' in out


def label(d: dict) -> str:
    return d.get("name") or d.get("originalName") or str(d.get("tagID", "?"))


# --------------------------------------------------------------------------
# Storage


def load_profiles() -> dict:
    path = profiles_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def _write_private(path: Path, text: str) -> None:
    """Atomic write, owner-only (profiles hold display serials and UUIDs).

    A unique temp file in the same folder, fsynced, then renamed over the
    target, so a crash or a sync client never sees half a file.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_profiles(profiles: dict) -> None:
    _write_private(profiles_path(), json.dumps(profiles, indent=2) + "\n")


def load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def save_state(**changes) -> None:
    state = load_state()
    if all(state.get(k) == v for k, v in changes.items()):
        return
    state.update(changes)
    _write_private(STATE_PATH, json.dumps(state) + "\n")


def find_profile(profiles: dict, name: str) -> str:
    """Return the stored key for `name`, matched case-insensitively."""
    for key in profiles:
        if key.lower() == name.lower():
            return key
    raise BDError(f"No profile named '{name}'")


# --------------------------------------------------------------------------
# Matching profile entries to displays


def match_display(entry: dict, known: list[dict], used: set) -> dict | None:
    """Find the display for a profile entry.

    1. UUID: exact display on this Mac.
    2. Built-in role: lets one synced profile drive each Mac's own panel.
    3. Original name + serial: same monitor when the UUID changed.
    4. Original name alone, only when exactly one display has it.
    """
    free = [d for d in known if d["tagID"] not in used]
    if entry.get("UUID"):
        for d in free:
            if d.get("UUID") == entry["UUID"]:
                return d
    if entry.get("builtin"):
        for d in free:
            if d["builtin"]:
                return d
    serial = entry.get("serial")
    if serial and serial != "0":
        for d in free:
            if d.get("originalName") == entry.get("originalName") and d.get("serial") == serial:
                return d
    same = [d for d in free if d.get("originalName") == entry.get("originalName")]
    return same[0] if len(same) == 1 else None


def resolve(profile: dict, known: list[dict]) -> list[tuple[dict, dict | None]]:
    used: set = set()
    pairs = []
    for entry in profile.get("displays", []):
        d = match_display(entry, known, used)
        if d:
            used.add(d["tagID"])
        pairs.append((entry, d))
    return pairs


def wants_on(entry: dict, d: dict | None = None) -> bool:
    """Target state for an entry. `toggle` flips the display's state at the
    start of apply, so pass the display as it was then."""
    state = entry.get("connected", "on")
    if state == "toggle":
        return not (d and d["on"])
    return state != "off"


# --------------------------------------------------------------------------
# Display modes


MODE_LINE = re.compile(r"^(\d+) - (\d+x\d+)( HiDPI)? (\S+) (\d+)bpc")


def norm_rate(rate: str | None) -> str:
    return (rate or "").replace(" ", "").lower()


def _hz(rate: str) -> float | None:
    try:
        return float(norm_rate(rate).removesuffix("hz"))
    except ValueError:
        return None  # ProMotion, VRR ranges


def rate_close(a: str, b: str) -> bool:
    """displayModeList rounds labels (59.93Hz shows as 60Hz) while
    `get -refreshRate` reports the exact rate. Fixed rates within 0.5Hz match."""
    x, y = _hz(a), _hz(b)
    return x is not None and y is not None and abs(x - y) < 0.5


def find_mode_number(d: dict, want: dict) -> tuple[str, bool] | None:
    """Pick the display mode number that matches resolution, HiDPI and rate.

    Why: `set -resolution=.. -refreshRate=..` in one call silently drops the
    resolution (BetterDisplay 5.3). A mode number switches everything at once.
    Mode numbers can change between connections, so look them up every time.
    """
    raw = bd("get", *sel(d), "-displayModeList")
    if not raw:
        return None
    exact, close = [], []
    for line in raw.splitlines():
        line = line.strip()
        m = MODE_LINE.match(line)
        if not m:
            continue
        num, res, hidpi, rate, bpc = m.groups()
        if res != want.get("resolution"):
            continue
        if want.get("hiDPI") and (hidpi is not None) != (want["hiDPI"] == "on"):
            continue
        item = (bpc == str(want.get("colorDepth") or ""), " Current" in line, num)
        wanted = want.get("refreshRate")
        if not wanted or norm_rate(rate) == norm_rate(wanted):
            exact.append(item)
        elif rate_close(rate, wanted):
            close.append(item)
    candidates = exact or close
    if not candidates:
        return None
    # Prefer the wanted (or current) color depth, then the mode already active.
    candidates.sort(key=lambda c: (not c[0], not c[1]))
    _, is_current, num = candidates[0]
    return num, is_current


def set_mode(d: dict, want: dict) -> tuple[set[str], bool]:
    """Switch to the wanted mode. Return (keys that failed, switched?)."""
    found = find_mode_number(d, want)
    if found is not None:
        num, is_current = found
        if is_current:
            return set(), False
        if bd("set", *sel(d), f"-displayModeNumber={num}") is None:
            return {"resolution", "hiDPI", "refreshRate"}, False
        return set(), True
    # Fallback: resolution + HiDPI together, then refresh rate on its own.
    failed = set()
    args = [f"-{k}={want[k]}" for k in ("resolution", "hiDPI") if want.get(k)]
    if args and bd("set", *sel(d), *args) is None:
        failed |= {"resolution", "hiDPI"}
    if want.get("refreshRate") and bd("set", *sel(d), f"-refreshRate={want['refreshRate']}") is None:
        failed.add("refreshRate")
    return failed, True


def apply_settings(d: dict, settings: dict) -> list[str]:
    """Apply one display's settings. Return a list of problems."""
    if settings.get("mirror"):
        return []  # handled by set_mirror in cmd_apply
    rejected = [k for k in settings if not valid_setting_key(k)]
    settings = {k: v for k, v in settings.items() if valid_setting_key(k)}
    if rejected:
        problems = [f"ignored setting {k!r}" for k in rejected]
        return problems + apply_settings(d, settings)
    keys = tuple(dict.fromkeys((*settings, *MODE_KEYS)))
    current = read_settings(d, keys)
    hard = {k: v for k, v in settings.items() if k not in SOFT_KEYS}
    if all(current.get(k) == v for k, v in hard.items()):
        return []
    failed: set[str] = set()

    def set_hdr() -> None:
        if bd("set", *sel(d), f"-hdr={settings['hdr']}") is None:
            failed.add("hdr")

    # HDR first. Toggling it can move the display to another mode, so the
    # mode check below runs whenever HDR changed. set_mode reads the active
    # mode from displayModeList ("Current"), which is cheaper than re-reading.
    hdr_changed = "hdr" in settings and current.get("hdr") != settings["hdr"]
    if hdr_changed:
        set_hdr()

    if hdr_changed or any(k in hard and current.get(k) != hard[k] for k in MODE_KEYS):
        # Wanted mode = stored values, current values for anything not stored.
        want = {k: settings.get(k, current.get(k)) for k in MODE_KEYS}
        mode_failed, switched = set_mode(d, want)
        failed |= mode_failed
        # A mode switch can drop HDR. Put it back once.
        if switched and "hdr" in settings and "hdr" not in failed:
            if bd("get", *sel(d), "-hdr") != settings["hdr"]:
                set_hdr()

    # Anything else a user added by hand (brightness, xdrPreset, main, ...).
    for k, v in settings.items():
        if k in CAPTURE_KEYS or current.get(k) == v:
            continue
        if bd("set", *sel(d), f"-{k}={v}") is None:
            failed.add(k)

    problems = [f"{k}={settings[k]} failed" for k in settings if k in failed]
    changed = [k for k, v in hard.items() if current.get(k) != v or k in MODE_KEYS]
    after = read_settings(d, changed)
    for k, v in hard.items():
        if k not in failed and k in after and after[k] != v:
            problems.append(f"{k} is {after[k]}, wanted {v}")
    return problems


def wait_until_on(tags: set[str]) -> list[dict]:
    """Poll until the given displays are on and answer queries."""
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while True:
        known = known_displays()
        by_tag = {d["tagID"]: d for d in known}
        ready = all(
            by_tag.get(t, {}).get("on") and bd("get", *sel(by_tag[t]), "-resolution")
            for t in tags
        )
        if ready or time.monotonic() > deadline:
            return known
        time.sleep(0.5)


# --------------------------------------------------------------------------
# Commands


def cmd_save(name: str) -> str:
    ensure_running()
    displays = []
    for d in known_displays():
        # Virtual screens stay out of snapshots, so profiles saved from the
        # current setup never switch them. Add them on purpose in the editor
        # or by hand, for example as a toggle.
        if d["virtual"]:
            continue
        entry = {
            "name": label(d),
            "UUID": d.get("UUID"),
            "originalName": d.get("originalName", ""),
            "serial": d.get("serial", ""),
        }
        if d["builtin"]:
            entry["builtin"] = True
        if d["on"]:
            entry["connected"] = "on"
            entry["settings"] = snapshot_settings(d)
            if not d.get("mirrors"):
                entry["native"] = native_resolution(d)
        else:
            entry["connected"] = "off"
        displays.append(entry)
    if not displays:
        raise BDError("No displays found")
    profiles = load_profiles()
    try:
        name = find_profile(profiles, name)  # keep existing spelling on overwrite
    except BDError:
        pass
    if name in profiles and is_auto(profiles[name]):
        raise BDError(f"'{name}' is an auto profile. Edit it in the editor instead")
    profiles[name] = {"displays": displays}
    save_profiles(profiles)
    save_state(last=name)
    return f"Saved '{name}': " + summarize(profiles[name])


def set_mirror(d: dict, source: dict, on: bool) -> bool:
    """Make `d` mirror `source` (on) or stop mirroring it (off)."""
    return bd("set", *sel(source), f"-mirror={'on' if on else 'off'}", f"-targetTagID={d['tagID']}") is not None


def main_display(known: list[dict]) -> dict | None:
    for d in known:
        if d["on"] and not d.get("mirrors") and bd("get", *sel(d), "-main") == "on":
            return d
    return None


def is_auto(profile: dict) -> bool:
    return "auto" in profile


def watched_profile(profiles: dict) -> str | None:
    """The auto profile marked `"watch": true`: the one the display watcher
    applies when the layout changes. At most one profile carries the mark."""
    return next((n for n, p in profiles.items() if is_auto(p) and p.get("watch")), None)


def set_watched(profiles: dict, name: str | None) -> None:
    for n, p in profiles.items():
        if is_auto(p):
            if n == name:
                p["watch"] = True
            else:
                p.pop("watch", None)


def profile_natives(profile: dict) -> list[str]:
    """What a candidate matches on, e.g. ["LG ULTRAFINE 2560x2160"]."""
    return [
        f"{e.get('name', '?')} {e['native']}"
        for e in profile.get("displays", [])
        if e.get("native") and e.get("connected", "on") != "off"
    ]


def match_auto(name: str, profiles: dict, wake: bool = True) -> dict:
    """Evaluate an auto profile's candidates in order.

    A candidate fits when every display that carries a recorded native
    resolution is on and reports the same one. Other displays may be missing:
    a closed lid removes the built-in from the list entirely. A candidate
    with no recorded native resolution never fits.

    wake=True turns on the displays the candidates need first, since native
    resolution can only be read from a display that is on. The editor's
    preview passes wake=False and only reads.

    Returns {"chosen": name or None, "missing": [...], "reasons": {cand: why},
    "seen": "LG ULTRAFINE 2560x2160, ..."}.
    """
    listed = profiles[name].get("auto", [])
    missing = [c for c in listed if c not in profiles or is_auto(profiles[c])]
    cands = [c for c in listed if c not in missing]
    known = known_displays()
    if wake:
        need = set()
        for c in cands:
            for e, d in resolve(profiles[c], known):
                if d is not None and e.get("connected", "on") != "off" and not d["on"]:
                    need.add(d["tagID"])
        by_tag = {d["tagID"]: d for d in known}
        for t in need:
            set_connected(by_tag[t], True)
        if need:
            known = wait_until_on(need)
    natives: dict[str, str | None] = {}
    reasons: dict[str, str] = {}
    chosen = None
    for c in cands:
        why = ""
        checked = 0
        for e, d in resolve(profiles[c], known):
            if e.get("connected", "on") == "off" or not e.get("native"):
                continue
            if d is None or not d["on"]:
                why = f"{e.get('name', '?')} is not on"
                break
            checked += 1
            if d["tagID"] not in natives:
                natives[d["tagID"]] = native_resolution(d)
            if natives[d["tagID"]] != e["native"]:
                why = f"{label(d)} is {natives[d['tagID']] or '?'}, needs {e['native']}"
                break
        if not why and not checked:
            why = "no native resolution saved; re-save it as a snapshot"
        reasons[c] = why or "fits"
        if not why and chosen is None:
            chosen = c
    seen = ", ".join(f"{label(d)} {natives.get(d['tagID']) or '?'}" for d in known if d["tagID"] in natives)
    return {"chosen": chosen, "missing": missing, "reasons": reasons, "seen": seen}


def cmd_apply(name: str) -> str:
    ensure_running()
    profiles = load_profiles()
    name = find_profile(profiles, name)
    if is_auto(profiles[name]):
        m = match_auto(name, profiles)
        note = f" (missing from '{name}': {', '.join(m['missing'])})" if m["missing"] else ""
        if m["chosen"] is None:
            raise BDError(f"No profile in '{name}' fits ({m['seen'] or 'no displays checked'}){note}")
        save_state(last=name)
        msg = cmd_apply(m["chosen"])
        return msg.replace(f"Applied '{m['chosen']}'", f"Applied '{m['chosen']}' (via {name})", 1) + note
    known = known_displays()
    pairs = resolve(profiles[name], known)

    # With the lid closed the built-in is gone from the list; that's expected.
    closed = any(e.get("builtin") for e, d in pairs if d is None) and lid_closed()
    missing = [
        e.get("name", "?")
        for e, d in pairs
        if d is None and e.get("connected") != "off" and not (closed and e.get("builtin"))
    ]
    # (entry, display, target on?) with toggles resolved against the state now.
    plan = [(e, d, wants_on(e, d)) for e, d in pairs if d is not None]
    problems: list[str] = []

    # 1. Turn on what the profile wants on.
    to_on = {d["tagID"] for e, d, on in plan if on and not d["on"]}
    for e, d, on in plan:
        if d["tagID"] in to_on and not set_connected(d, True):
            problems.append(f"{label(d)}: could not turn on")
            to_on.discard(d["tagID"])
    if to_on:
        known = wait_until_on(to_on)
        by_tag = {d["tagID"]: d for d in known}
        plan = [(e, by_tag.get(d["tagID"], d), on) for e, d, on in plan]

    def wants_mirror(e):
        return bool(e.get("settings", {}).get("mirror"))

    by_display = {d["displayID"]: d for d in known if d["on"]}
    mirror_changed = False

    # 2. Stop mirroring on displays that should stand alone. A mirrored
    #    display cannot get its own mode.
    for e, d, on in plan:
        if on and d.get("mirrors") and not wants_mirror(e):
            src = by_display.get(d["mirrors"])
            if src is None or not set_mirror(d, src, False):
                problems.append(f"{label(d)}: could not stop mirroring")
            mirror_changed = True
    if mirror_changed:
        known = known_displays()
        by_tag = {d["tagID"]: d for d in known}
        plan = [(e, by_tag.get(d["tagID"], d), on) for e, d, on in plan]

    # 3. Settings for every display that should be on (main included).
    for e, d, on in plan:
        if not on:
            continue
        if not d["on"]:
            problems.append(f"{label(d)}: did not come on")
            continue
        issues = apply_settings(d, e.get("settings", {}))
        if issues:
            problems.append(f"{label(d)}: " + "; ".join(issues))

    # 4. Start mirroring the main display where the profile wants it.
    to_mirror = [d for e, d, on in plan if on and d["on"] and wants_mirror(e)]
    if to_mirror:
        known = known_displays()
        main = main_display(known)
        if main is None:
            problems.append("no main display to mirror")
        for d in to_mirror if main else []:
            if d["tagID"] == main["tagID"]:
                problems.append(f"{label(d)}: is main, cannot mirror itself")
                continue
            current = next((k for k in known if k["tagID"] == d["tagID"]), d)
            if current.get("mirrors") == main["displayID"]:
                continue
            if not set_mirror(d, main, True):
                problems.append(f"{label(d)}: could not mirror {label(main)}")
            mirror_changed = True

    # 5. Turn off last, so there is always a screen to fall back to.
    to_off = [d for e, d, on in plan if not on and d["on"]]
    if to_off:
        known = known_displays()
        off_tags = {d["tagID"] for d in to_off}
        if not any(d["on"] and d["tagID"] not in off_tags for d in known):
            problems.append("skipped turning displays off: no other display is on")
        else:
            for d in to_off:
                if not set_connected(d, False):
                    problems.append(f"{label(d)}: could not turn off")

    # 6. macOS picks new modes for the remaining displays when one goes away
    #    or a mirror set changes. Re-check them; cheap when nothing changed.
    if to_off or mirror_changed:
        off_now = {d["tagID"] for d in to_off}
        for e, d, on in plan:
            if on and d["tagID"] not in off_now and d["on"] and not wants_mirror(e):
                issues = apply_settings(d, e.get("settings", {}))
                if issues:
                    problems.append(f"{label(d)}: " + "; ".join(issues))

    save_state(last=name)
    msg = f"Applied '{name}'"
    if missing:
        msg += f" (not found: {', '.join(missing)})"
    if problems:
        msg += "\n" + "\n".join(problems)
    return msg


def _replace_in_autos(profiles: dict, old: str, new: str | None) -> None:
    """Keep auto profiles pointing at the right names after a rename or
    delete (new=None removes the reference)."""
    for p in profiles.values():
        if is_auto(p):
            p["auto"] = [new if c == old else c for c in p["auto"] if not (c == old and new is None)]


def rename_profile(profiles: dict, old: str, new: str) -> None:
    profiles[new] = profiles.pop(old)
    _replace_in_autos(profiles, old, new)


def cmd_delete(name: str) -> str:
    profiles = load_profiles()
    name = find_profile(profiles, name)
    del profiles[name]
    _replace_in_autos(profiles, name, None)
    save_profiles(profiles)
    return f"Deleted '{name}'"


def summarize_settings(s: dict) -> str:
    if s.get("mirror"):
        return "mirrors main"
    parts = []
    if "resolution" in s:
        parts.append(s["resolution"])
    if s.get("hiDPI") == "on":
        parts.append("HiDPI")
    if "refreshRate" in s:
        parts.append(s["refreshRate"])
    if s.get("hdr") == "on":
        parts.append("HDR")
    if s.get("main") == "on":
        parts.append("main")
    extra = [f"{k}={v}" for k, v in s.items() if k not in (*CAPTURE_KEYS, "main", "mirror")]
    return " ".join(parts + extra)


def summarize_entry(e: dict) -> str:
    state = e.get("connected", "on")
    if state == "off":
        return f"{e.get('name', '?')}: off"
    if state == "toggle":
        s = summarize_settings(e.get("settings", {}))
        return f"{e.get('name', '?')}: toggle" + (f" ({s})" if s else "")
    return f"{e.get('name', '?')}: {summarize_settings(e.get('settings', {}))}"


def summarize(profile: dict) -> str:
    if "auto" in profile:
        tag = "auto, watcher" if profile.get("watch") else "auto"
        return f"{tag}: " + " → ".join(profile["auto"])
    return " · ".join(summarize_entry(e) for e in profile.get("displays", []))


def cmd_list() -> str:
    profiles = load_profiles()
    if not profiles:
        return f"No profiles yet. Save one with: save NAME ({profiles_path()})"
    last = load_state().get("last")
    return "\n".join(
        f"{'*' if n == last else ' '} {n}: {summarize(p)}" for n, p in profiles.items()
    )


def cmd_status() -> str:
    ensure_running()
    lines = []
    known = known_displays()
    for d in known:
        tag = " (built-in)" if d["builtin"] else " (virtual)" if d["virtual"] else ""
        if not d["on"]:
            state = "off"
        elif d.get("mirrors"):
            src = next((k for k in known if k["displayID"] == d["mirrors"]), None)
            state = f"mirrors {label(src) if src else 'display ' + d['mirrors']}"
        else:
            state = summarize_settings(snapshot_settings(d))
        lines.append(f"{label(d)}{tag} [tagID {d['tagID']}]: {state}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# CLI


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__.strip())
        return 2
    cmd, rest = argv[0], argv[1:]
    name = " ".join(rest).strip()
    try:
        if cmd == "list":
            print(cmd_list())
        elif cmd == "status":
            print(cmd_status())
        elif cmd == "auto":
            # lib/bdprofiles.py auto Monitor Desk "Split 50" "Split 25"
            if len(rest) < 2:
                raise BDError("Usage: auto NAME CANDIDATE...")
            profiles = load_profiles()
            keep = profiles.get(rest[0], {}).get("watch")
            profiles[rest[0]] = {"auto": rest[1:], **({"watch": True} if keep else {})}
            save_profiles(profiles)
            print(f"Saved '{rest[0]}': " + summarize(profiles[rest[0]]))
        elif cmd == "watch":
            # lib/bdprofiles.py watch Monitor   |   lib/bdprofiles.py watch --none
            profiles = load_profiles()
            target = None if name in ("", "--none") else find_profile(profiles, name)
            if target and not is_auto(profiles[target]):
                raise BDError(f"'{target}' is not an auto profile")
            set_watched(profiles, target)
            save_profiles(profiles)
            print(f"The watcher applies '{target}'" if target else "The watcher applies nothing")
        elif cmd == "where":
            print(profiles_path())
        elif cmd == "show":
            profiles = load_profiles()
            print(json.dumps(profiles[find_profile(profiles, name)], indent=2))
        elif cmd == "main":
            print(cmd_main(name))
        elif cmd in ("save", "apply", "delete"):
            if not name:
                raise BDError(f"Usage: {cmd} NAME")
            print({"save": cmd_save, "apply": cmd_apply, "delete": cmd_delete}[cmd](name))
        else:
            print(__doc__.strip())
            return 2
    except BDError as e:
        print(f"Error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
