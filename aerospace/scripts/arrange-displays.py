#!/usr/bin/env python3
"""Arrange displays as a descending staircase so AeroSpace can hide windows.

Why this exists
---------------
AeroSpace does not use native macOS Spaces. To "hide" the windows of a
workspace that is not visible, it moves them to a bottom corner of their
monitor (top-left of the window at the corner, the rest off screen). It picks
bottom-right unless something is there, then bottom-left (see
monitorToOptimalHideCorner in AeroSpace's layout/refresh.swift).

macOS, however, never lets a window's top edge sit lower than ~41px above the
bottom of the display under it: it pulls the window back up so its title bar
stays reachable. So a parked window is only truly hidden if no *other*
display sits in that corner's column within those ~41px.

With displays side by side, the middle one has neighbours on both sides:
  * Bottoms aligned (or the right one higher): AeroSpace parks to the right,
    macOS pulls the window up onto the right neighbour -> title bars leak
    along its bottom, or AeroSpace and macOS fight and the window blinks.
  * Right neighbour LOWER: AeroSpace sees a monitor past the bottom-right
    corner and parks to the bottom-left instead, under the left neighbour.
    That is clean as long as the left neighbour's bottom is >= ~41px higher.

So the rule is: going left to right, each display's bottom edge must be at
least OFFSET px lower than its left neighbour's. The leftmost display hides
to its free bottom-left, the rightmost to its free bottom-right.

See: https://nikitabobko.github.io/AeroSpace/guide#proper-monitor-arrangement

The script reads the current arrangement with `displayplacer`, lowers any
display that breaks the rule (raising its left neighbour instead if the
display is the main one at 0,0, which must not move), and applies it. It is
idempotent: if the arrangement is already fine it does nothing (no flicker),
so it is safe to run at every login.

Usage: arrange-displays.py [--dry-run]
"""

import re
import shutil
import subprocess
import sys

OFFSET = 50  # px; must exceed macOS's ~41px keep-title-bar-visible clamp

DRY_RUN = "--dry-run" in sys.argv


def main() -> int:
    if not shutil.which("displayplacer"):
        print("displayplacer not installed (brew install displayplacer)", file=sys.stderr)
        return 1

    out = subprocess.run(["displayplacer", "list"], capture_output=True, text=True, check=True).stdout

    # The last line of `displayplacer list` is a ready-made command that
    # reproduces the current arrangement; we only rewrite its origins.
    cmd_line = next(l for l in reversed(out.splitlines()) if l.startswith("displayplacer "))
    screen_args = re.findall(r'"([^"]+)"', cmd_line)

    screens = []
    for arg in screen_args:
        if "enabled:false" in arg:
            continue
        w, h = map(int, re.search(r"res:(\d+)x(\d+)", arg).groups())
        x, y = map(int, re.search(r"origin:\((-?\d+),(-?\d+)\)", arg).groups())
        screens.append({"arg": arg, "w": w, "h": h, "x": x, "y": y})

    # Origins use Quartz coordinates: y grows downward, so bottom = y + h.
    screens.sort(key=lambda s: s["x"])
    changed = False
    for left, right in zip(screens, screens[1:]):
        # Only displays that actually touch side by side matter.
        if right["x"] != left["x"] + left["w"]:
            continue
        needed = (left["y"] + left["h"] + OFFSET) - (right["y"] + right["h"])
        if needed <= 0:
            continue
        if (right["x"], right["y"]) == (0, 0):
            left["y"] -= needed  # main display can't move; raise the left one
        else:
            right["y"] += needed
        changed = True

    if not changed:
        print("Display arrangement OK: display bottoms step down left to right.")
        return 0

    new_args = [
        re.sub(r"origin:\(-?\d+,-?\d+\)", f"origin:({s['x']},{s['y']})", s["arg"]) for s in screens
    ]
    # Keep disabled screens in the command untouched.
    new_args += [a for a in screen_args if "enabled:false" in a]

    print("Re-arranging displays so bottoms step down left to right:")
    for s in screens:
        print(f"  {s['w']}x{s['h']} at ({s['x']},{s['y']})")
    if DRY_RUN:
        print("(dry run, not applied)")
        return 0
    subprocess.run(["displayplacer", *new_args], check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
