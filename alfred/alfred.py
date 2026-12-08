#!/usr/bin/env python3
"""Alfred access layer for BetterDisplay profiles.

    alfred.py filter [query]          Script Filter JSON for `bd`
    alfred.py run "<action>\\t<name>"  Run Script step (apply/save/delete/main/agent)
    alfred.py apply NAME               URL trigger and hotkeys: apply only
    alfred.py ui-<cmd> [args]          Editor window (editor.alfredui) JSON actions

All display logic lives in lib/bdprofiles.py.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))

# The library's public API (load_profiles, cmd_apply, known_displays, ...).
from bdprofiles import *  # noqa: E402,F403
from bdprofiles import BD_BIN, BDError  # noqa: E402
import updates  # noqa: E402  (alfred/updates.py)

AGENT = ROOT / "agent" / "watcher.py"


def _kw(name: str = "keyword") -> str:
    """The keyword the user set in the workflow configuration, for help text."""
    return setting(name, "bdpe" if name == "editor_keyword" else "bdp")


# --------------------------------------------------------------------------
# Alfred


def alfred_filter(query: str) -> dict:
    query = query.strip()
    profiles = load_profiles()
    last = load_state().get("last")
    items = []

    for name, p in profiles.items():
        if query and query.lower() not in name.lower():
            continue
        save_mod = (
            {"valid": False, "subtitle": f"'{name}' is an auto profile. ⌃↩ to edit it"}
            if is_auto(p)
            else {"arg": f"save\t{name}", "subtitle": f"Overwrite '{name}' with the current setup"}
        )
        items.append(
            {
                "uid": name,
                "title": name + ("  ✓ last applied" if name == last else ""),
                "subtitle": summarize(p),
                "arg": f"apply\t{name}",
                "autocomplete": name,
                "mods": {
                    "cmd": save_mod,
                    "alt": {"arg": f"delete\t{name}", "subtitle": f"Delete '{name}'"},
                    "ctrl": {"arg": name, "subtitle": f"Edit '{name}' in the editor"},
                },
            }
        )

    if query.lower().startswith("main"):
        items = _main_items(query[4:].strip()) + items
    if query.lower().startswith("agent"):
        items = _agent_items() + items
    if query.lower() == "update":
        items = _update_items(force=True) + items
    else:
        updates.maybe_check_in_background(setting)
        items = _update_items() + items

    exact = any(n.lower() == query.lower() for n in profiles)
    if query and not exact:
        items.append(
            {
                "title": f"Save current setup as '{query}'",
                "subtitle": "Snapshot which displays are on, plus resolution, HiDPI, refresh rate and HDR",
                "arg": f"save\t{query}",
            }
        )
    if not items:
        items.append(
            {
                "title": "No profiles yet",
                "subtitle": "Set up your displays in BetterDisplay, then type a name to save it",
                "valid": False,
            }
        )
    icon = {"type": "fileicon", "path": str(Path(BD_BIN).parents[2])}
    for item in items:
        item["icon"] = icon
    # strictmods: a modifier with no defined action does nothing, instead of
    # falling through to "apply" (Alfred 6).
    return {"strictmods": True, "items": items}


def _main_items(q: str) -> list[dict]:
    """`bd main [name]`: make a display main without a profile."""
    ensure_running()
    out = []
    for d in known_displays():
        if not d["on"] or (q and q.lower() not in label(d).lower()):
            continue
        is_main = bd("get", *sel(d), "-main") == "on"
        out.append(
            {
                "title": f"Make {label(d)} main" if not is_main else f"{label(d)} is main",
                "subtitle": "Moves the menu bar and Dock to this display",
                "arg": f"main\t{d['tagID']}",
                "valid": not is_main,
            }
        )
    return out


def _update_items(force: bool = False) -> list[dict]:
    """"Update available" at the top of `bd`; `bd update` checks right now."""
    if force:
        if not updates.enabled(setting):
            return [{"title": "Update check is off", "subtitle": "Development checkout, or turned off in the workflow configuration", "valid": False}]
        updates.fetch()
    rel = updates.available(setting)
    if rel:
        return [{
            "title": f"Update available: {rel['version']}",
            "subtitle": f"You have v{updates.current_version()}. ↩ downloads it; Alfred asks before updating",
            "arg": f"update\t{rel['url']}",
            "quicklookurl": rel.get("page", ""),
        }]
    if force:
        return [{"title": f"Up to date (v{updates.current_version()})", "valid": False}]
    return []


def _agent(cmd: str) -> str:
    r = subprocess.run(["/usr/bin/python3", str(AGENT), cmd], capture_output=True, text=True)
    return (r.stdout or r.stderr).strip()


def _agent_items() -> list[dict]:
    """`bd agent`: install or remove the launch agent (agent/watcher.py)."""
    running = "running: True" in _agent("status")
    target = watched_profile(load_profiles())
    does = (f"Applies '{target}' when the display layout changes" if target
            else f"No auto profile is set to apply automatically: open one with {_kw('editor_keyword')} and check it")
    if running:
        return [{"title": "Display watcher is running", "subtitle": f"{does}. ↩ to remove it",
                 "arg": "agent\tuninstall"}]
    return [{"title": "Install the display watcher", "subtitle": does, "arg": "agent\tinstall"}]


def alfred_run(arg: str) -> str:
    """`<action>\t<name>` from the Script Filter, or a bare profile name from
    a hotkey or external trigger, which means apply."""
    if not arg.strip():
        return ""  # editor closed without applying
    if "\t" not in arg:
        return cmd_apply(arg.strip())
    action, _, name = arg.partition("\t")
    if action == "update":
        return updates.install(name)
    if action == "agent":
        if name not in ("install", "uninstall"):
            raise BDError(f"Unknown agent command '{name}'")
        return _agent(name)
    actions = {"apply": cmd_apply, "save": cmd_save, "delete": cmd_delete, "main": cmd_main}
    if action not in actions:
        raise BDError(f"Unknown action '{action}'")
    return actions[action](name)


def alfred_apply(name: str) -> str:
    """URL trigger and hotkeys: apply a profile by name, nothing else."""
    if "\t" in name or not name.strip():
        raise BDError("Expected a profile name")
    return cmd_apply(name.strip())



# --------------------------------------------------------------------------
# Alfred UI editor (editor.alfredui)
#
# The window is a static skeleton. These commands print JSON actions that
# fill it (`update.ids`), keep the draft in a UI variable (`variables`), or
# close it (`finish`). The draft round-trips through the `draft` env var.
# None of the change handlers talk to BetterDisplay, so the UI stays snappy.

NEW = "__new__"
STATES = [("skip", "Leave alone"), ("on", "On"), ("mirror", "Mirror main"), ("off", "Off"), ("toggle", "Toggle")]


def _draft() -> dict:
    try:
        return json.loads(os.environ.get("draft") or "{}")
    except ValueError:
        return {}


NEW_AUTO = "__new_auto__"

HELP_DISPLAYS = (
    "Leave alone: not touched.  On: turned on with this mode.  Mirror main: shows a copy "
    "of the main display.  Off: turned off.  Toggle: off if on, on if off."
)
# Alfred UI labels don't wrap: keep each line short.
HELP_AUTO = (
    "Applies the first checked profile whose displays report the same native resolution as now.\n"
    "A monitor's native resolution changes with its picture-by-picture layout. First match wins."
)


def _picker_items(profiles: dict) -> list[dict]:
    items = [{"text": "New profile", "value": NEW}, {"text": "New auto profile", "value": NEW_AUTO}]
    if profiles:
        items.append({"type": "separator"})
    items += [{"text": n + ("  (auto)" if is_auto(p) else ""), "value": n} for n, p in profiles.items()]
    return items


def _kind(d: dict | None) -> str:
    if d is None:
        return "not connected"
    kind = "built-in" if d["builtin"] else "virtual" if d["virtual"] else "display"
    return f"{kind}, {'on' if d['on'] else 'off'} now"


def _mode_options(d: dict, settings: dict) -> dict | None:
    """Short picker lists for a display that is on.

    BetterDisplay lists hundreds of scaled modes (over 1200 on a 5K2K
    monitor). Keep the current color depth, the panel's aspect ratio, about a
    dozen evenly spaced HiDPI sizes, the native, default, current and saved
    ones, and the largest LoDPI size (full panel pixels).
    Returns {"res": [[key, label]], "rates": {key: [rate, ...]}}.
    """
    raw = bd("get", *sel(d), "-displayModeList")
    if not raw:
        return None
    modes = []
    for line in raw.splitlines():
        line = line.strip()
        m = MODE_LINE.match(line)
        if m:
            _, res, hidpi, rate, bpc = m.groups()
            modes.append((res, hidpi is not None, rate, bpc, line))
    depth = str(settings.get("colorDepth") or "")
    if depth and any(m[3] == depth for m in modes):
        modes = [m for m in modes if m[3] == depth]

    def key(res, hidpi):
        return f"{res}|{'on' if hidpi else 'off'}"

    rates: dict[str, list[str]] = {}
    for res, hidpi, rate, _, _ in modes:
        lst = rates.setdefault(key(res, hidpi), [])
        if rate not in lst:
            lst.append(rate)

    def flagged(flag):
        return {key(m[0], m[1]) for m in modes if f" {flag}" in m[4]}

    native = flagged("Native")
    must = native | flagged("Default") | flagged("Current")
    if settings.get("resolution"):
        must.add(key(settings["resolution"], settings.get("hiDPI") == "on"))

    def wh(k):
        w, h = k.split("|")[0].split("x")
        return int(w), int(h)

    ref = next(iter(native), None) or next(iter(must), None)
    aspect = (lambda w, h: w / h)(*wh(ref)) if ref else None

    def same_aspect(k):
        if aspect is None:
            return True
        w, h = wh(k)
        return abs(w / h - aspect) / aspect < 0.02

    hidpi = sorted((k for k in rates if k.endswith("|on") and same_aspect(k)), key=lambda k: -wh(k)[0])
    step = max(1, -(-len(hidpi) // 12))  # ceil
    keep = set(hidpi[::step]) | must
    lodpi = sorted((k for k in rates if k.endswith("|off") and same_aspect(k)), key=lambda k: -wh(k)[0])
    if lodpi:
        keep.add(lodpi[0])
    keep &= set(rates)
    ordered = sorted(keep, key=lambda k: (k.endswith("|off"), -wh(k)[0]))
    res_items = []
    for k in ordered:
        res, h = k.split("|")
        text = res + (" HiDPI" if h == "on" else "") + (" (native)" if k in native else "")
        res_items.append([k, text])
    return {"res": res_items, "rates": {k: rates[k] for k in ordered}}


def _build_draft(name: str, profiles: dict) -> dict:
    """One row per known display, plus profile entries not found here."""
    known = known_displays()
    profile = profiles.get(name, {"displays": []})
    pairs = []
    matched = set()
    for e, d in resolve(profile, known):
        if d is not None:
            matched.add(d["tagID"])
        state = e.get("connected", "on")
        if state == "on" and e.get("settings", {}).get("mirror"):
            state = "mirror"
        pairs.append((e, d, state))
    for d in known:
        if d["tagID"] not in matched:
            pairs.append((None, d, "skip"))

    def build(i, e, d, state):
        entry = dict(e or {
            "name": label(d),
            "UUID": d.get("UUID"),
            "originalName": d.get("originalName", ""),
            "serial": d.get("serial", ""),
        })
        stored = entry.pop("settings", None) or {}
        if d is not None and d["builtin"]:
            entry["builtin"] = True
        current = snapshot_settings(d) if d is not None and d["on"] else {}
        # Auto profiles match on native resolution; record it like a snapshot.
        if "native" not in entry and current and not current.get("mirror"):
            nat = native_resolution(d)
            if nat:
                entry["native"] = nat
        # Rows without a saved mode start from what the display shows now.
        settings = dict(stored or current)
        if settings.get("mirror"):
            # The row's mode pickers start from what the display shows now.
            settings = {k: v for k, v in current.items() if k != "mirror"}
        if not stored and e is not None:
            settings.pop("main", None)  # don't invent a main display
        modes = _mode_options(d, settings) if current else None
        return {
            "id": f"r{i}",
            "state": state,
            "kind": _kind(d),
            "entry": entry,
            "settings": settings,
            "modes": modes,
            "hdr_ok": "hdr" in current or "hdr" in stored,
        }

    # Each row costs a few CLI reads; do the displays in parallel too.
    with ThreadPoolExecutor(max_workers=4) as ex:
        rows = list(ex.map(lambda a: build(*a), [(i, *p) for i, p in enumerate(pairs)]))
    return {"kind": "displays", "orig": name if name in profiles else "", "rows": rows}


def _truthy(v) -> bool:
    return str(v).lower() in ("1", "true", "yes", "on")


def _res_key(st: dict) -> str:
    if not st.get("resolution"):
        return ""
    return f"{st['resolution']}|{st.get('hiDPI', 'on')}"


def _row_controls(row: dict) -> dict:
    """Per-row control properties, used both to build and to update."""
    st = row["settings"]
    active = row["state"] in ("on", "toggle")
    modes = row.get("modes")
    rk = _res_key(st)
    if modes:
        res_items = [{"text": t, "value": k} for k, t in modes["res"]]
        rates = modes["rates"].get(rk) or [st.get("refreshRate", "")]
        rate_items = [{"text": r, "value": r} for r in rates]
    else:
        # Display is off or not connected: show the saved mode, read-only.
        text = rk.replace("|on", " HiDPI").replace("|off", "") or "mode not saved"
        res_items = [{"text": text, "value": rk}]
        rate_items = [{"text": st.get("refreshRate") or "–", "value": st.get("refreshRate", "")}]
    if row["hdr_ok"]:
        hdr_items = [{"text": "SDR", "value": "off"}, {"text": "HDR", "value": "on"}]
    else:
        hdr_items = [{"text": "No HDR", "value": ""}]
    return {
        f"res_{row['id']}": {"items": res_items, "selected": rk, "enabled": active and bool(modes)},
        f"rate_{row['id']}": {"items": rate_items, "selected": st.get("refreshRate", ""), "enabled": active and bool(modes)},
        f"hdr_{row['id']}": {"items": hdr_items, "selected": st.get("hdr", ""), "enabled": active and row["hdr_ok"]},
        f"main_{row['id']}": {"checked": st.get("main") == "on", "enabled": active},
    }


def _changed(row_id: str, field: str, getter: str) -> list[dict]:
    return [{
        "triggers": "changed",
        "action": {"type": "script", "src": "scripts/set", "args": [row_id, field, getter]},
    }]


def _row_components(row: dict) -> list[dict]:
    rid = row["id"]
    ctl = _row_controls(row)

    def picker(name):
        props = ctl[f"{name}_{rid}"]
        return {"id": f"{name}_{rid}", "type": "picker", **props,
                "events": _changed(rid, name, "{value:self.selected.value}")}

    return [
        {
            "type": "view",
            "layout": "border",
            "components": [
                {"constraints": {"region": "top"}, "type": "label", "text": row["entry"].get("name", "?")},
                {"constraints": {"region": "bottom"}, "type": "label", "text": row["kind"],
                 "colour": "secondaryLabelColor", "font": {"size": "small"}},
            ],
        },
        {
            "type": "view",
            "layout": "grid",
            "cols": 5,
            "rows": 1,
            "spacing": 8,
            "components": [
                {"id": f"state_{rid}", "type": "picker",
                 "items": [{"text": t, "value": v} for v, t in STATES],
                 "selected": row["state"],
                 "events": _changed(rid, "state", "{value:self.selected.value}")},
                picker("res"),
                picker("rate"),
                picker("hdr"),
                {"id": f"main_{rid}", "type": "checkbox", "text": "Main", **ctl[f"main_{rid}"],
                 "events": _changed(rid, "main", "{value:self.checked}")},
            ],
        },
    ]


def _build_auto_draft(name: str, profiles: dict) -> dict:
    """Rows: the profiles this auto profile uses (in order), then the rest.

    Each row carries what it matches on and whether it fits right now, read
    once here (no display is turned on) so edits stay instant.
    """
    listed = profiles.get(name, {}).get("auto", [])
    others = [n for n, p in profiles.items() if not is_auto(p) and n not in listed]
    probe = dict(profiles)
    probe["\0preview"] = {"auto": [n for n in listed + others if n in profiles]}
    try:
        reasons = match_auto("\0preview", probe, wake=False)["reasons"]
    except BDError:
        reasons = {}
    rows = []
    for i, n in enumerate(listed + others):
        known = n in profiles and not is_auto(profiles[n])
        rows.append({
            "id": f"a{i}",
            "name": n,
            "use": n in listed,
            "missing": not known,
            "natives": profile_natives(profiles[n]) if known else [],
            "fits": reasons.get(n, "missing"),
        })
    watch = bool(profiles.get(name, {}).get("watch"))
    other = watched_profile(profiles)
    return {"kind": "auto", "orig": name if name in profiles else "", "watch": watch,
            "other_watched": other if other and other != name else None, "rows": rows}


def _auto_preview(draft: dict) -> str:
    for r in draft["rows"]:
        if r["use"] and r["fits"] == "fits":
            return f"Would apply now: {r['name']}"
    return "Would apply now: nothing fits the current displays"


def _help_text(draft: dict) -> str:
    if draft.get("kind") != "auto":
        return HELP_DISPLAYS
    text = HELP_AUTO + "\n" + _auto_preview(draft)
    if draft.get("watch"):
        running = "running: True" in _agent("status")
        text += (". The display watcher applies this profile when the layout changes." if running
                 else f". Checked to apply automatically, but the watcher isn't installed: type {_kw()} agent.")
    return text


def _clicked(row_id: str, field: str) -> list[dict]:
    return [{"triggers": "actioned",
             "action": {"type": "script", "src": "scripts/set", "args": [row_id, field, "1"]}}]


def _short_status(reason: str) -> str:
    """Fit the grid cell. Full reasons still go to notifications."""
    if reason == "fits":
        return "fits now"
    if " is " in reason and ", needs " in reason:
        return "not now (" + reason.split(" is ", 1)[1].split(",", 1)[0] + ")"
    if reason.endswith("is not on"):
        return "display off"
    if reason.startswith("no native"):
        return "never fits"
    return reason


def _auto_row_components(row: dict) -> list[dict]:
    rid = row["id"]
    if row["missing"]:
        detail = "not found: deleted or renamed. Uncheck to remove it"
    elif not row["natives"]:
        detail = f"never matches: no native resolution saved. Re-save it as a snapshot (⌘↩ in {_kw()})"
    else:
        detail = "matches " + ", ".join(row["natives"])
    status = _short_status(row["fits"])
    return [
        {
            "type": "view",
            "layout": "border",
            "components": [
                {"constraints": {"region": "top"}, "type": "label", "text": row["name"]},
                {"constraints": {"region": "bottom"}, "type": "label", "text": detail,
                 "colour": "secondaryLabelColor", "font": {"size": "small"}},
            ],
        },
        {
            "type": "view",
            "layout": "grid",
            "cols": 4,
            "rows": 1,
            "spacing": 8,
            "components": [
                {"id": f"use_{rid}", "type": "checkbox", "text": "Use", "checked": row["use"],
                 "events": _changed(rid, "use", "{value:self.checked}")},
                {"type": "button", "text": "↑", "events": _clicked(rid, "up")},
                {"type": "button", "text": "↓", "events": _clicked(rid, "down")},
                {"type": "label", "text": status, "colour": "secondaryLabelColor"},
            ],
        },
    ]


def _watch_components(draft: dict) -> list[dict]:
    other = draft.get("other_watched")
    note = f"Moves the mark from '{other}'." if other else "Only one auto profile can have this."
    return [
        {
            "type": "view",
            "layout": "border",
            "components": [
                {"constraints": {"region": "top"}, "type": "label", "text": "Display watcher"},
                {"constraints": {"region": "bottom"}, "type": "label", "text": note,
                 "colour": "secondaryLabelColor", "font": {"size": "small"}},
            ],
        },
        {"id": "watch", "type": "checkbox", "checked": bool(draft.get("watch")),
         "text": "Apply automatically when the display layout changes",
         "events": _changed("watch", "watch", "{value:self.checked}")},
    ]


def _rows_components(draft: dict) -> list[dict]:
    build = _auto_row_components if draft.get("kind") == "auto" else _row_components
    rows = _watch_components(draft) if draft.get("kind") == "auto" else []
    for r in draft["rows"]:
        rows += build(r)
    return rows


def _ui_fill(draft: dict, profiles: dict, status: str = "") -> dict:
    rows = _rows_components(draft)
    new_value = NEW_AUTO if draft.get("kind") == "auto" else NEW
    return {
        "variables": {"draft": draft},
        "update": {
            "relayout": True,
            "ids": {
                "profilePicker": {"items": _picker_items(profiles), "selected": draft["orig"] or new_value},
                "help": {"text": _help_text(draft)},
                "nameField": {"text": draft["orig"]},
                "deleteButton": {"enabled": bool(draft["orig"])},
                "rows": {"components": rows},
                "status": {"text": status},
            },
        },
    }


def ui_load(name: str) -> dict:
    ensure_running()
    profiles = load_profiles()
    if name == NEW_AUTO:
        return _ui_fill(_build_auto_draft("", profiles), profiles)
    if name == NEW:
        name = ""
    elif name:
        try:
            name = find_profile(profiles, name)
        except BDError:
            name = ""
    if name and is_auto(profiles[name]):
        return _ui_fill(_build_auto_draft(name, profiles), profiles)
    return _ui_fill(_build_draft(name, profiles), profiles)


def _ui_set_auto(draft: dict, row_id: str, field: str, value: str) -> dict:
    rows = draft["rows"]
    if row_id == "watch":
        draft["watch"] = _truthy(value)
        return {"variables": {"draft": draft},
                "update": {"ids": {"help": {"text": _help_text(draft)}}}}
    i = next((k for k, r in enumerate(rows) if r["id"] == row_id), None)
    if i is None:
        return {"variables": {"draft": draft}}
    if field == "use":
        rows[i]["use"] = _truthy(value)
    elif field == "up" and i > 0:
        rows[i - 1], rows[i] = rows[i], rows[i - 1]
    elif field == "down" and i < len(rows) - 1:
        rows[i + 1], rows[i] = rows[i], rows[i + 1]
    return {
        "variables": {"draft": draft},
        "update": {"relayout": True, "ids": {
            "rows": {"components": _rows_components(draft)},
            "help": {"text": _help_text(draft)},
        }},
    }


def ui_set(row_id: str, field: str, value: str = "") -> dict:
    """One control changed. Update the draft and any dependent controls."""
    draft = _draft()
    if draft.get("kind") == "auto":
        return _ui_set_auto(draft, row_id, field, value)
    ids: dict = {}
    for r in draft.get("rows", []):
        if r["id"] != row_id:
            continue
        st = r["settings"]
        if field == "state":
            r["state"] = value
        elif field == "res" and value.count("|") == 1:
            st["resolution"], st["hiDPI"] = value.split("|")
            rates = (r.get("modes") or {}).get("rates", {}).get(value, [])
            if rates and st.get("refreshRate") not in rates:
                st["refreshRate"] = rates[0]
        elif field == "rate":
            st["refreshRate"] = value
        elif field == "hdr" and value:
            st["hdr"] = value
        elif field == "main":
            if _truthy(value):
                st["main"] = "on"
                # Only one display can be main.
                for other in draft["rows"]:
                    if other is not r and other["settings"].pop("main", None):
                        ids[f"main_{other['id']}"] = {"checked": False}
            else:
                st.pop("main", None)
        ids.update(_row_controls(r))
    return {"variables": {"draft": draft}, "update": {"ids": ids}}


def _status(text: str) -> dict:
    return {"update": {"ids": {"status": {"text": text}}}}


def ui_save(name: str, then: str = "") -> dict:
    name = name.strip()
    if not name or name == NEW:
        return _status("Type a name first")
    draft = _draft()
    profiles = load_profiles()
    orig = draft.get("orig", "")
    clash = next((n for n in profiles if n.lower() == name.lower()), None)
    if clash and clash != orig:
        kind = "an auto profile" if is_auto(profiles[clash]) else "a display profile"
        return _status(f"'{clash}' is already {kind}. Pick another name")
    if draft.get("kind") == "auto":
        chosen = [r["name"] for r in draft.get("rows", []) if r["use"] and not r["missing"]]
        if not chosen:
            return _status("Check at least one profile")
        if name in chosen:
            return _status("An auto profile can't use itself")
        new = {"auto": chosen, **({"watch": True} if draft.get("watch") else {})}
    else:
        new = None
    displays = []
    for r in draft.get("rows", []) if new is None else []:
        if r["state"] == "skip":
            continue
        e = dict(r["entry"])
        e["connected"] = "on" if r["state"] == "mirror" else r["state"]
        if r["state"] == "mirror":
            e["settings"] = {"mirror": "main"}
            e.pop("native", None)
        elif r["state"] != "off" and r.get("settings"):
            e["settings"] = dict(r["settings"])
        displays.append(e)
    if new is None:
        if not displays:
            return _status("Pick at least one display to switch")
        new = {"displays": displays}
    if orig and orig != name and orig in profiles:
        rename_profile(profiles, orig, name)  # auto profiles follow the rename
    profiles[name] = new
    if new.get("watch"):
        set_watched(profiles, name)  # only one profile carries the mark
    save_profiles(profiles)
    if then == "apply":
        # Close first, then apply through the normal Run Script step. Apply
        # can take seconds and may turn off the screen this window is on.
        return {"finish": {"args": f"apply\t{name}"}}
    if draft.get("kind") == "auto":
        return _ui_fill(_build_auto_draft(name, profiles), profiles, f"Saved '{name}'")
    draft["orig"] = name
    return _ui_fill(draft, profiles, f"Saved '{name}'")


def ui_delete() -> dict:
    draft = _draft()
    orig = draft.get("orig", "")
    if orig:
        cmd_delete(orig)
    result = ui_load(NEW)
    result["update"]["ids"]["status"]["text"] = f"Deleted '{orig}'" if orig else ""
    return result


def ui_main(cmd: str, args: list[str]) -> dict:
    try:
        if cmd == "ui-load":
            return ui_load(args[0] if args else "")
        if cmd == "ui-set":
            return ui_set(*args[:3])
        if cmd == "ui-save":
            return ui_save(args[0] if args else "", args[1] if len(args) > 1 else "")
        if cmd == "ui-delete":
            return ui_delete()
    except BDError as e:
        return _status(f"Error: {e}")
    return _status(f"Unknown command {cmd}")


# --------------------------------------------------------------------------


def _sync_watcher() -> None:
    """Keep the watcher's local copy current: code after an update, settings,
    and profiles edited here or synced in from another Mac. Cheap when
    nothing changed, a no-op when the watcher isn't installed."""
    try:
        sys.path.insert(0, str(AGENT.parent))
        import watcher
        watcher.sync()
    except Exception:
        pass  # never break Alfred over the optional watcher


def main(argv: list[str]) -> int:
    try:
        return _main(argv)
    finally:
        _sync_watcher()


def _main(argv: list[str]) -> int:
    if not argv:
        print(__doc__.strip())
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd.startswith("ui-"):
        try:
            print(json.dumps(ui_main(cmd, rest)))
        except Exception as e:  # show it in the window, not as a traceback
            print(json.dumps(_status(f"Error: {e}")))
        return 0
    try:
        if cmd == "filter":
            print(json.dumps(alfred_filter(" ".join(rest))))
        elif cmd == "run":
            print(alfred_run(rest[0] if rest else ""))
        elif cmd == "apply":
            print(alfred_apply(rest[0] if rest else ""))
        else:
            print(__doc__.strip())
            return 2
    except Exception as e:  # BDError, or a corrupt profiles file
        msg = str(e) if isinstance(e, BDError) else f"{type(e).__name__}: {e}"
        if cmd == "filter":
            print(json.dumps({"items": [{"title": msg, "valid": False}]}))
            return 0
        print(f"Error: {msg}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
