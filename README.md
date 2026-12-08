# BetterDisplay Profiles

Save and switch multi-monitor setups in [BetterDisplay](https://betterdisplay.pro/) with one keystroke, from Alfred or the command line. An optional watcher switches them for you when the display layout changes.

## What a profile is

A profile lists the displays it cares about. Each display is one of:

- **on**, with a mode: resolution, HiDPI, refresh rate, color depth and HDR
- **mirror main**: shows a copy of the main display
- **off**
- **toggle**: off if it is on, on if it is off

Displays a profile does not list are left alone. Profiles also remember which display is main (menu bar and Dock).

Examples:

- **Desk**: external monitor on at 3840x1620 HiDPI, 120Hz, HDR, main. Built-in off.
- **Laptop**: built-in on and main. External monitor off (it still charges the laptop).
- **Virtual toggle**: only a virtual screen, set to toggle. Works no matter which other displays are on.

An **auto profile** lists other profiles and applies the first one that fits the displays right now. See [Auto profiles](#auto-profiles).

## Installation

1. Download the latest `.alfredworkflow` from [GitHub Releases](https://github.com/igrybkov/alfred-betterdisplay/releases).
2. Double-click it to install in Alfred.
3. In BetterDisplay, open **Settings → Integration** and enable **CLI** integration.
4. Optional: type `bd agent` in Alfred to install the [watcher](#watcher).

## Requirements

- BetterDisplay running, with CLI integration enabled.
- BetterDisplay Pro for HDR and for turning displays on and off.
- `/usr/bin/python3`, which ships with the Xcode Command Line Tools. No other dependencies.
- Alfred 6 with the Powerpack, for the Alfred part. Alfred 5 mostly works but has no editor window.

## Usage

### Make a profile

- **Snapshot:** set up your displays in BetterDisplay. Type `bd desk` in Alfred and choose **Save current setup as 'desk'**. Snapshots include physical displays only, so they never switch a virtual screen.
- **Editor:** type `bde`. Pick a profile or **New profile**. Per display, choose Leave alone, On, Mirror main, Off or Toggle, then a resolution, refresh rate, HDR and Main. Save with ⌘S, or save and apply with ⌘↩.

### Switch

Type `bd` and pick a profile.

| Key | Action |
| --- | --- |
| ↩ | Apply profile |
| ⌘↩ | Overwrite profile with the current setup |
| ⌥↩ | Delete profile |
| ⌃↩ | Open profile in the editor |

Type `bd main` to make any connected display the main one without a profile. `bd main lg` filters by name.

### Hotkeys and other launchers

- **Alfred hotkey:** in the workflow, add a Hotkey trigger. Set its argument to the profile name as text and connect it to the Run Script object that runs `alfred.py apply`.
- **URL:** `open "alfred://runtrigger/com.grybkov.betterdisplay/apply/?argument=Desk"`. Works from Shortcuts, Raycast, Keyboard Maestro or a shell. The URL can only apply a profile. It cannot save, delete or install anything, since any app or web page can open it.
- **CLI:** `lib/bdprofiles.py apply Desk`.

### Auto profiles

```sh
lib/bdprofiles.py auto Monitor Desk "Split 50" "Split 75" "Split 25"
```

Applying `Monitor` applies the first candidate that fits. Snapshots record each display's native resolution, and a candidate fits when its displays report the same one. This tells monitor layouts apart even when the monitor keeps its identity. For example, an LG 40U990A reports a native 5120x2160 at full screen, 2560x2160 in a 50/50 picture-by-picture split, and 3840x2160 or 1280x2160 on the sides of a 75/25 split.

Displays the candidates need are turned on first. So `Monitor` also wakes a monitor that a `Laptop` profile turned off. A missing built-in display does not stop a match, because closing the lid removes it from the list.

### Watcher

An optional launch agent that applies an auto profile when the display layout changes. Install it with `bd agent` in Alfred, or:

```sh
agent/watcher.py install     # also: uninstall, status, run (foreground)
```

It reacts when a display appears, or when a display reports a new native resolution. A monitor switching its picture-by-picture layout does that. It also runs once at login.

It ignores displays going away, mode changes and mirroring. So it does not undo a profile that turns a monitor off, or a mode you picked by hand.

It checks the list of active displays every 2 seconds. That is a few CoreGraphics calls and costs next to nothing. Display change callbacks would be nicer, but macOS does not deliver them to a plain Python process.

- **Settings** (workflow configuration): **Watcher profile** (`BD_AUTO_PROFILE`, default `Monitor`) and **Watcher notifications** (`BD_WATCH_NOTIFY`).
- **Log:** `~/Library/Logs/betterdisplay-profiles-watcher.log`.
- The launch agent runs `agent/watcher.py` from wherever the workflow is installed. Run `install` again after moving it. If the script is gone, launchd stops restarting it.
- To remove it by hand, for example after deleting the workflow:

  ```sh
  launchctl bootout gui/$(id -u)/com.grybkov.betterdisplay.watcher
  rm ~/Library/LaunchAgents/com.grybkov.betterdisplay.watcher.plist
  ```

### Command line

```sh
lib/bdprofiles.py status          # every known display, on or off, with its mode
lib/bdprofiles.py save Desk
lib/bdprofiles.py apply Desk
lib/bdprofiles.py list
lib/bdprofiles.py show Desk       # raw JSON
lib/bdprofiles.py where           # which profiles file is in use
lib/bdprofiles.py delete Desk
lib/bdprofiles.py main TAGID      # make a display main
lib/bdprofiles.py auto NAME CANDIDATE...
```

## How applying works

1. Resolve toggles against the current state. Turn on the displays the profile wants on, and wait until they answer.
2. Stop mirroring on displays that should stand alone.
3. Set each display that is on:
   - HDR first, because it can change the list of available modes.
   - Resolution, HiDPI and refresh rate in one step, through `displayModeNumber` looked up from `displayModeList`. Passing `-resolution` and `-refreshRate` in one `set` call drops the resolution (BetterDisplay 5.3).
   - If the mode switch turned HDR off, turn it on again.
   - The main display, and any other settings.
4. Start mirroring where the profile wants it.
5. Turn off the displays the profile wants off. This runs last, and never turns off the last display that is on.
6. Check the displays that are still on again. macOS picks new modes for them when another display goes away.

Settings that already match are skipped, so applying a profile twice does not flicker. Color depth only helps pick a mode: macOS chooses the depth itself, for example 16 bits per channel for some HDR monitors.

Displays in a profile that BetterDisplay does not know about, for example unplugged at the cable, are skipped and named in the notification.

## Display matching

Each profile entry is matched to a display in this order:

1. UUID.
2. Built-in role. A profile saved on one MacBook drives the built-in panel of another. The built-in is remembered in `state.json`, so this also works while it is off.
3. Original name and serial number.
4. Original name alone, if only one display has it.

## Sync between Macs

In the workflow configuration, set **Store profiles** to **In Alfred's sync folder**. Profiles then live next to `Alfred.alfredpreferences` in `betterdisplay-profiles/profiles.json`, and sync wherever Alfred syncs. "Last applied" stays per Mac.

- External monitors usually match on both Macs by UUID, or by name and serial.
- Built-in panels match by role. A mode saved on a 14" panel may not exist on a 16" one. The notification tells you. Save a separate profile per Mac in that case.
- If the workflow itself lives in a synced Alfred folder and you install the watcher, the watcher runs code from that folder at login. Anyone who can change your sync folder can change that code. Alfred already trusts synced workflows the same way.

The CLI reads the same configuration from the workflow's `prefs.plist`, so it uses the same file as Alfred.

## Profiles file

Plain JSON, safe to edit by hand. Default: `~/.config/betterdisplay-profiles/profiles.json`. `BD_PROFILES` (workflow configuration or environment) points to any other file.

Each display entry has `connected` (`on`, `off` or `toggle`) and a `settings` object. Most BetterDisplay `set` parameters work in `settings`, for example `"brightness": "0.8"`. `"mirror": "main"` makes the display mirror the main one. An auto profile is `{"auto": ["Desk", "Split 50"]}`.

Settings keys become BetterDisplay commands, so treat a profiles file from someone else like a script. Keys that pick another display, reset a monitor, send raw DDC or quit the app are ignored. The files are written with owner-only permissions, because they contain display serial numbers.

## Project layout

| Part | Path | What it does |
| --- | --- | --- |
| Library and CLI | `lib/bdprofiles.py` | Talks to BetterDisplay. Profiles, apply, auto-pick, storage. |
| Alfred | `alfred/` | `bd` and `bde`, the editor window, `bd agent`. |
| Watcher | `agent/watcher.py` | Optional launch agent. |

The Alfred part and the watcher only call the library. Either works without the other.

Development:

- `bin/gen-plist` generates the workflow's own objects in `info.plist` and keeps objects you add in Alfred, such as hotkeys.
- `alfred/editor.alfredui/ui.json` is a static skeleton. Its `scripts/*` are thin wrappers around `alfred/alfred.py ui-*`, which print Alfred UI JSON actions.
- `bin/link` symlinks the repo into Alfred's workflows folder.
- `bin/package` builds the `.alfredworkflow` file.
- `bin/release VERSION` tags a release and publishes it on GitHub.

## License

MIT. See [LICENSE](LICENSE).
