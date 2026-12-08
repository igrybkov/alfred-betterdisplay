"""Update check against GitHub Releases, for installs outside the Alfred Gallery.

Never updates by itself. Once a day, a background process asks GitHub for
the latest release and caches the answer. The `bd` Script Filter reads the
cache and shows "Update available"; choosing it downloads the
.alfredworkflow and opens it, and Alfred asks whether to update.

Skipped for development installs (the workflow folder is a git checkout)
and when the BD_UPDATE_CHECK setting is off.
"""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

REPO = "igrybkov/alfred-betterdisplay"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
CHECK_EVERY = 24 * 3600
TIMEOUT = 5

ROOT = Path(__file__).resolve().parent.parent


def _cache_file() -> Path:
    base = os.environ.get("alfred_workflow_cache") or str(
        Path.home() / "Library" / "Caches" / "com.grybkov.betterdisplay"
    )
    return Path(base) / "update.json"


def enabled(setting) -> bool:
    if (ROOT / ".git").exists():
        return False  # development checkout: update with git, not Alfred
    return str(setting("BD_UPDATE_CHECK", "1")).lower() not in ("0", "false", "no", "")


def current_version() -> str:
    if os.environ.get("alfred_workflow_version"):
        return os.environ["alfred_workflow_version"]
    try:
        with open(ROOT / "info.plist", "rb") as f:
            return str(plistlib.load(f).get("version", "0"))
    except (OSError, plistlib.InvalidFileException):
        return "0"


def _parse(v: str) -> tuple[int, ...]:
    parts = []
    for p in v.lstrip("v").split("."):
        digits = "".join(c for c in p if c.isdigit())
        parts.append(int(digits or 0))
    return tuple(parts)


def newer(latest: str, current: str) -> bool:
    return _parse(latest) > _parse(current)


def _read_cache() -> dict:
    try:
        return json.loads(_cache_file().read_text())
    except (OSError, ValueError):
        return {}


def fetch() -> dict:
    """Ask GitHub for the latest release and cache {version, url, checked}."""
    req = urllib.request.Request(API, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "alfred-betterdisplay-update-check",
    })
    info = {"checked": time.time()}
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            rel = json.load(r)
        asset = next(
            (a for a in rel.get("assets", []) if a.get("name", "").endswith(".alfredworkflow")),
            None,
        )
        url = asset.get("browser_download_url", "") if asset else ""
        if url.startswith(DOWNLOAD_PREFIX):  # only this repo's own release files
            info.update(version=rel.get("tag_name", ""), url=url, page=rel.get("html_url", ""))
    except (OSError, ValueError):
        pass  # offline or rate-limited: try again tomorrow
    path = _cache_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info))
    return info


def maybe_check_in_background(setting) -> None:
    """Called from the Script Filter. Spawns `fetch` at most once a day."""
    if not enabled(setting):
        return
    if time.time() - _read_cache().get("checked", 0) < CHECK_EVERY:
        return
    # Mark as checked now so typing doesn't spawn one process per keystroke.
    path = _cache_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**_read_cache(), "checked": time.time()}))
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "fetch"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def available(setting) -> dict | None:
    """The cached newer release, if there is one."""
    if not enabled(setting):
        return None
    c = _read_cache()
    if c.get("version") and c.get("url") and newer(c["version"], current_version()):
        return c
    return None


def install(url: str) -> str:
    """Download the release file and open it. Alfred asks before updating."""
    if not url.startswith(DOWNLOAD_PREFIX):
        raise ValueError("Not a release file from this workflow's repository")
    dest = Path.home() / "Downloads" / url.rsplit("/", 1)[-1]
    req = urllib.request.Request(url, headers={"User-Agent": "alfred-betterdisplay-update-check"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        f.write(r.read())
    subprocess.run(["/usr/bin/open", str(dest)], check=True)
    return f"Downloaded {dest.name}. Confirm the update in Alfred."


if __name__ == "__main__" and sys.argv[1:] == ["fetch"]:
    fetch()
