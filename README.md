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
4. Optional: type `bdp agent` in Alfred to install the [watcher](#watcher).

## Updates

Once a day, when you open `bdp`, the workflow asks GitHub for the latest release in the background. If there is a newer one, `bdp` shows **Update available** at the top. Choosing it downloads the `.alfredworkflow` to `~/Downloads` and opens it, and Alfred asks before updating. Type `bdp update` to check right away.

This is the only network access the workflow makes. It sends one request to `api.github.com` and nothing about you or your displays. Turn it off with **Updates** in the workflow configuration. Development checkouts (a git repository) never check.

## Requirements

- BetterDisplay running, with CLI integration enabled.
- BetterDisplay Pro for HDR and for turning displays on and off.
- `/usr/bin/python3`, which ships with the Xcode Command Line Tools. No other dependencies.
- Alfred 6 with the Powerpack, for the Alfred part. The editor uses Alfred UI, which is new in Alfred 6. Alfred 5 is untested.

## Usage

The keywords are `bdp` and `bdpe` by default. Change them in the workflow configuration.

### Make a profile

- **Snapshot:** set up your displays in BetterDisplay. Type `bdp desk` in Alfred and choose **Save current setup as 'desk'**. Snapshots include physical displays only, so they never switch a virtual screen.
- **Editor:** type `bdpe`. Pick a profile or **New profile**. Per display, choose Leave alone, On, Mirror main, Off or Toggle, then a resolution, refresh rate, HDR and Main. Save with ⌘S, or save and apply with ⌘↩. Pick **New auto profile** to build an [auto profile](#auto-profiles) instead.

![The editor with a display profile](images/editor.png)

### Switch

Type `bdp` and pick a profile.

![bd lists your profiles](images/bd.png)

| Key | Action |
| --- | --- |
| ↩ | Apply profile |
| ⌘↩ | Overwrite profile with the current setup (not for auto profiles) |
| ⌥↩ | Delete profile |
| ⌃↩ | Open profile in the editor |

Type `bdp main` to make any connected display the main one without a profile. `bdp main lg` filters by name.

### Hotkeys and other launchers

- **Alfred hotkey:** in the workflow, add a Hotkey trigger. Set its argument to the profile name as text and connect it to the Run Script object that runs `alfred.py apply`.
- **URL:** `open "alfred://runtrigger/com.grybkov.betterdisplay/apply/?argument=Desk"`. Works from Shortcuts, Raycast, Keyboard Maestro or a shell. The URL can only apply a profile. It cannot save, delete or install anything, since any app or web page can open it.
- **CLI:** `lib/bdprofiles.py apply Desk`.

### Auto profiles

An auto profile has no displays of its own. It holds an ordered list of other profiles. Applying it applies the first one that fits the displays you have right now.

**Why:** some monitors keep the same identity but change what they offer. A monitor that switches between full screen and a picture-by-picture split is the main case. One auto profile then covers every layout, and you don't have to remember which profile goes with which layout.

**How "fits" works.** Every snapshot records each display's **native resolution**, the panel's real pixel size in that layout. A profile fits when every display it recorded a native resolution for is on and reports that same value now. Example with an LG 40U990A:

| Monitor layout | Native resolution the Mac sees | Profile that fits |
| --- | --- | --- |
| Full screen, lid open | 5120x2160, built-in 3024x1964 | Desk + Laptop (both on) |
| Full screen, lid closed | 5120x2160 | Desk |
| 50/50 split | 2560x2160 | Split 50 |
| 75/25 split, wide side | 3840x2160 | Split 75 |
| 75/25 split, narrow side | 1280x2160 | Split 25 |

Details:

- The first profile in the list that fits wins. Order matters when two profiles could fit.
- A profile with no native resolution saved never fits. Profiles made by snapshot or in the editor record it. A profile you wrote by hand may not.
- Displays a candidate needs are turned on first, because native resolution can only be read from a display that is on. So applying it also wakes a monitor that a `Laptop` profile turned off.
- A display a profile needs must be on and match. Closing the lid removes the built-in from the list, so a profile that records the built-in (Desk + Laptop) stops fitting and the next one (Desk) applies. Profiles that don't record the built-in are not affected by the lid.
- If no profile fits, nothing changes, and the notification lists what the displays reported.

**Set one up in the editor:**

1. Save a profile for each layout first. Switch the monitor to the layout, arrange things in BetterDisplay, then type `bdp <name>` and choose **Save current setup**.
2. Type `bdpe` and pick **New auto profile**.
3. Check **Use** on each layout profile, and order them with ↑ and ↓. Each row shows what it matches on, and whether it fits right now. The line under the name bar says which profile would apply now.
4. Optional: check **Apply automatically when the display layout changes** to have the [watcher](#watcher) use it.
5. Type a name, for example `Monitor`, and press **Save**.

![The editor with an auto profile](images/auto.png)

Or from the command line: `lib/bdprofiles.py auto Monitor Desk "Split 50" "Split 75" "Split 25"`.

### Watcher

An optional launch agent. When the display layout changes, it applies the auto profile marked **Apply automatically when the display layout changes**. Nothing else ever runs it.

- **What it applies:** the one auto profile with that mark. Set it in the editor, or with `lib/bdprofiles.py watch Monitor`. Only one profile can have it, so marking another one moves it. If no profile has it, for example after you delete that profile, the watcher does nothing and says so in its log. `bdp agent` always shows which profile it applies.
- **When:** when a display appears, or when a display reports a new native resolution, which is what a monitor switching layouts does. Also once at login, and when it restarts after an update.
- **When not:** displays going away, mode changes, mirroring. So it does not undo a profile that turns a monitor off, or a mode you picked by hand.
- **Install or remove:** `bdp agent` in Alfred, or `agent/watcher.py install`, with `uninstall`, `status`, `sync` and `run` (foreground) as the other commands.
- **Cost:** it checks the list of active displays every 2 seconds. That is a few CoreGraphics calls. Display change callbacks would be nicer, but macOS does not deliver them to a plain Python process.
- **Notifications:** on by default when it applies something. Turn them off with **Watcher notifications** in the workflow configuration.
- **Log:** `~/Library/Logs/betterdisplay-profiles-watcher.log`.

**Where it runs.** macOS does not let launch agents read iCloud Drive, other cloud folders, Documents, Desktop, Downloads or external volumes. Alfred's synced workflows folder is often in one of them. So `install` copies the watcher and the library to `~/Library/Application Support/betterdisplay-profiles/watcher` and runs that copy. If your profiles file is in such a place too, for example in Alfred's sync folder, the watcher reads a copy of it: `~/.config/betterdisplay-profiles/watcher-profiles.json`.

Every time you use `bdp` or `bdpe`, the workflow brings that copy up to date: new code after an update, workflow settings, and profile changes, including ones synced from another Mac. It restarts the watcher when the code or settings changed. If you edit synced profiles with the command line only, run `agent/watcher.py sync` afterwards.

`uninstall` removes the copy. Deleting the workflow does not, so remove the watcher first. To remove it by hand:

```sh
launchctl bootout gui/$(id -u)/com.grybkov.betterdisplay.watcher
rm ~/Library/LaunchAgents/com.grybkov.betterdisplay.watcher.plist
rm -r ~/Library/Application\ Support/betterdisplay-profiles/watcher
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
lib/bdprofiles.py watch NAME      # the auto profile the watcher applies (--none to clear)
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
- If the workflow itself lives in a synced Alfred folder and you install the watcher, the workflow copies its code from that folder into the watcher's local copy. Anyone who can change your sync folder can change that code. Alfred already trusts synced workflows the same way.
- The watcher reads a local copy of synced profiles. See [Watcher](#watcher).

The CLI reads the same configuration from the workflow's `prefs.plist`, so it uses the same file as Alfred.

## Profiles file

Plain JSON, safe to edit by hand. Default: `~/.config/betterdisplay-profiles/profiles.json`. `BD_PROFILES` (workflow configuration or environment) points to any other file.

Each display entry has `connected` (`on`, `off` or `toggle`) and a `settings` object. Most BetterDisplay `set` parameters work in `settings`, for example `"brightness": "0.8"`. `"mirror": "main"` makes the display mirror the main one. An auto profile is `{"auto": ["Desk", "Split 50"]}`, plus `"watch": true` on the one the watcher applies.

Settings keys become BetterDisplay commands, so treat a profiles file from someone else like a script. Keys that pick another display, reset a monitor, send raw DDC or quit the app are ignored. The files are written with owner-only permissions, because they contain display serial numbers.

## Project layout

| Part | Path | What it does |
| --- | --- | --- |
| Library and CLI | `lib/bdprofiles.py` | Talks to BetterDisplay. Profiles, apply, auto-pick, storage. |
| Alfred | `alfred/` | `bdp` and `bdpe`, the editor window, `bdp agent`. |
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
