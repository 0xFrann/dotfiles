#!/usr/bin/env python3
"""Put windows back on their AeroSpace workspaces after a reboot.

Started by AeroSpace (after-startup-command) and stays running:

1. Restore: once per boot, for up to RESTORE_SECONDS, move each window to its
   saved workspace as it shows up. Each window is moved only once.
2. Save: every SAVE_EVERY_SECONDS, write the current layout if it changed.

Saving only starts after restoring, so a half-started session cannot overwrite
the good state. The previous version is kept as session.json.bak.

Limits: nested splits and custom sizes are not restored. Left/right order can
only be read while a workspace is visible; hidden ones keep the last known one.

State and log live in ~/.local/state/aerospace/.
"""

import difflib
import fcntl
import json
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

RESTORE_SECONDS = 120
POLL_SECONDS = 5
SAVE_EVERY_SECONDS = 60 * 60
RETRY_LOCKED_SECONDS = 5 * 60
TITLE_SIMILARITY = 0.6  # minimum to accept a non-identical title

STATE_DIR = Path.home() / ".local/state/aerospace"
STATE = STATE_DIR / "session.json"
BOOT_MARKER = STATE_DIR / "restored-boot"

AEROSPACE = shutil.which("aerospace") or "/opt/homebrew/bin/aerospace"

FIELDS = {
    "id": "window-id",
    "app": "app-bundle-id",
    "title": "window-title",
    "workspace": "workspace",
    "visible": "workspace-is-visible",
    "layout": "window-layout",
}

# Window IDs reported by AeroSpace are the macOS window numbers.
POSITIONS_JXA = """
ObjC.import("CoreGraphics");
var list = ObjC.deepUnwrap(ObjC.castRefToObject($.CGWindowListCopyWindowInfo(0, 0)));
JSON.stringify(list.map(w => [w.kCGWindowNumber, w.kCGWindowBounds.X, w.kCGWindowBounds.Y]));
"""


def run(*args):
    return subprocess.run(
        args, capture_output=True, text=True, check=True, timeout=20
    ).stdout


def list_windows():
    # %{tab} cannot appear in the other fields, so it is a safe separator.
    fmt = "%{tab}".join("%{" + f + "}" for f in FIELDS.values())
    windows = []
    for line in run(AEROSPACE, "list-windows", "--all", "--format", fmt).splitlines():
        window = dict(zip(FIELDS, line.split("\t")))
        window["id"] = int(window["id"])
        window["visible"] = window["visible"] == "true"
        windows.append(window)
    return windows


def positions():
    try:
        out = run("osascript", "-l", "JavaScript", "-e", POSITIONS_JXA)
        return {number: (x, y) for number, x, y in json.loads(out)}
    except (subprocess.SubprocessError, ValueError):
        logging.exception("could not read window positions")
        return {}


def load():
    try:
        return json.loads(STATE.read_text())["windows"]
    except (OSError, ValueError, KeyError):
        return []


def ordered(windows, previous):
    """Sort by workspace, then left-to-right (or top-to-bottom)."""
    where = positions()
    by_id = {w["id"]: i for i, w in enumerate(previous)}
    by_place = {(w["app"], w["workspace"]): i for i, w in enumerate(previous)}

    def key(window):
        if window["visible"] and window["id"] in where:
            x, y = where[window["id"]]
            rank = y if window["layout"].startswith("v_") else x
        else:  # parked off screen: positions mean nothing, keep the old order
            rank = by_id.get(
                window["id"],
                by_place.get((window["app"], window["workspace"]), len(previous)),
            )
        return (window["workspace"], rank)

    return sorted(windows, key=key)


def signature(windows):
    """What counts as a change. Titles only matter for apps that are spread
    over several workspaces, where they are needed to tell windows apart."""
    spread = {}
    for w in windows:
        spread.setdefault(w["app"], set()).add(w["workspace"])
    return [
        (w["app"], w["workspace"], w["layout"],
         w["title"] if len(spread[w["app"]]) > 1 else "")
        for w in windows
    ]


def screen_locked():
    return '"CGSSessionScreenIsLocked"=Yes' in run(
        "/usr/sbin/ioreg", "-n", "Root", "-d1")


def save():
    # While locked, window titles come back empty; keep what we have.
    if screen_locked():
        return False
    current = list_windows()
    if not current:  # shutting down, or nothing worth remembering
        return
    previous = load()
    current = ordered(current, previous)
    if signature(current) == signature(previous):
        return
    saved = [{k: v for k, v in w.items() if k != "visible"} for w in current]
    if STATE.exists():
        shutil.copy2(STATE, STATE.with_suffix(".json.bak"))
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"windows": saved}, indent=2, ensure_ascii=False))
    os.replace(tmp, STATE)
    logging.info("saved %d windows", len(saved))


def similarity(a, b):
    return difflib.SequenceMatcher(None, a["title"], b["title"]).ratio()


def match(saved, current, last_try):
    """Pair current windows with saved ones, returning [(current, saved)].

    saved and current only contain windows not handled yet. Apps whose saved
    windows all share a workspace need no titles. Otherwise titles must be
    identical until last_try (they may still be loading), then similar.
    """
    pairs = []
    for app in {w["app"] for w in current}:
        olds = [w for w in saved if w["app"] == app]
        news = [w for w in current if w["app"] == app]
        if not olds:
            continue
        one_place = len({w["workspace"] for w in olds}) == 1
        candidates = sorted(
            # Ties (same title): prefer the same window, then the same place.
            ((similarity(n, o), n["id"] == o["id"],
              n["workspace"] == o["workspace"], i, j) for i, n in enumerate(news)
             for j, o in enumerate(olds)),
            reverse=True,
        )
        used_new, used_old = set(), set()
        for score, _, _, i, j in candidates:
            if i in used_new or j in used_old:
                continue
            needed = 0 if one_place else TITLE_SIMILARITY if last_try else 1
            if score >= needed:
                pairs.append((news[i], olds[j]))
                used_new.add(i)
                used_old.add(j)
    return pairs


def aerospace_try(*args):
    try:
        run(AEROSPACE, *args)
    except subprocess.SubprocessError as error:
        logging.warning("%s failed: %s", " ".join(args), getattr(error, "stderr", error))


def place(window, target):
    window_id = str(window["id"])
    if window["workspace"] != target["workspace"]:
        aerospace_try("move-node-to-workspace", "--window-id", window_id,
                      target["workspace"])
        logging.info("moved %s to workspace %s", window["app"], target["workspace"])
    if window["layout"] != target["layout"]:
        # A floating window has to be tiled before it accepts a tiles layout.
        if window["layout"] == "floating":
            aerospace_try("layout", "--window-id", window_id, "tiling")
        else:
            aerospace_try("layout", "--window-id", window_id, target["layout"])


def reorder(saved, placed):
    """Restore left/right order on workspaces that hold exactly two windows."""
    for workspace in {w["workspace"] for w in saved}:
        pair = [i for i, w in enumerate(saved)
                if w["workspace"] == workspace and w["layout"] != "floating"]
        if len(pair) != 2 or not all(i in placed for i in pair):
            continue
        direction = "up" if saved[pair[0]]["layout"].startswith("v_") else "left"
        # Fails harmlessly when the window already is first.
        subprocess.run(
            [AEROSPACE, "swap", "--window-id", str(placed[pair[0]]), direction],
            capture_output=True, timeout=20,
        )


def restore(saved):
    deadline = time.monotonic() + RESTORE_SECONDS
    placed = {}  # index in saved -> current window id
    while len(placed) < len(saved):
        last_try = time.monotonic() >= deadline
        try:
            handled = set(placed.values())
            pending = [dict(w, index=i) for i, w in enumerate(saved) if i not in placed]
            current = [w for w in list_windows() if w["id"] not in handled]
            for window, target in match(pending, current, last_try):
                place(window, target)
                placed[target["index"]] = window["id"]
        except subprocess.SubprocessError:
            logging.exception("could not list windows")
        if last_try:
            break
        time.sleep(POLL_SECONDS)
    reorder(saved, placed)
    for i, w in enumerate(saved):
        if i not in placed:
            logging.warning("not restored: %s (workspace %s, %r)",
                            w["app"], w["workspace"], w["title"])
    logging.info("restore done: %d of %d", len(placed), len(saved))


def main():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(STATE_DIR / "session.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return  # already running
    logging.basicConfig(filename=STATE_DIR / "session.log",
                        format="%(asctime)s %(message)s", level=logging.INFO)

    # Restore once per boot, so restarting AeroSpace does not undo changes.
    boot = run("/usr/sbin/sysctl", "-n", "kern.boottime").split("}")[0]
    saved = load()
    if saved and (not BOOT_MARKER.exists() or BOOT_MARKER.read_text() != boot):
        restore(saved)
        BOOT_MARKER.write_text(boot)
        time.sleep(SAVE_EVERY_SECONDS)
    else:
        BOOT_MARKER.write_text(boot)

    while True:
        wait = SAVE_EVERY_SECONDS
        try:
            if save() is False:
                wait = RETRY_LOCKED_SECONDS
        except (OSError, subprocess.SubprocessError):
            logging.exception("save failed")
        time.sleep(wait)


if __name__ == "__main__":
    main()
