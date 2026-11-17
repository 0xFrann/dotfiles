#!/usr/bin/env python3
"""Stagger display bottoms so AeroSpace's hidden windows don't leak.

Why this exists
---------------
AeroSpace does not use native macOS Spaces. To "hide" the windows of a
workspace that is not visible, it moves them into a bottom corner of their
monitor, leaving ~1px on screen and the rest off screen. If a neighbouring
display sits right next to that corner (same bottom edge), the "off screen"
area is actually the neighbour, so the hidden windows' title bars show up
along the bottom of the other monitor.

See: https://nikitabobko.github.io/AeroSpace/guide#proper-monitor-arrangement

The fix is to arrange displays so that no two horizontally adjacent displays
share a bottom edge. This script reads the current arrangement with
`displayplacer`, walks the displays left to right, and for any neighbour
whose bottom edge is within OFFSET px of the previous display's bottom, it
raises that display by OFFSET px. The main display (origin 0,0) is never
moved; its neighbour is moved instead.

It is idempotent: if the arrangement is already fine it does nothing (no
display flicker), so it is safe to run at every login.

Usage: arrange-displays.py [--dry-run]
"""

import re
import shutil
import subprocess
import sys

OFFSET = 40  # px; any gap > 0 works, a little extra is a safety margin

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
        if abs((left["y"] + left["h"]) - (right["y"] + right["h"])) >= OFFSET:
            continue
        mover = left if (right["x"], right["y"]) == (0, 0) else right
        mover["y"] -= OFFSET
        changed = True

    if not changed:
        print("Display arrangement OK: no adjacent displays share a bottom edge.")
        return 0

    new_args = [
        re.sub(r"origin:\(-?\d+,-?\d+\)", f"origin:({s['x']},{s['y']})", s["arg"]) for s in screens
    ]
    # Keep disabled screens in the command untouched.
    new_args += [a for a in screen_args if "enabled:false" in a]

    print("Re-arranging displays to stagger bottom edges:")
    for s in screens:
        print(f"  {s['w']}x{s['h']} at ({s['x']},{s['y']})")
    if DRY_RUN:
        print("(dry run, not applied)")
        return 0
    subprocess.run(["displayplacer", *new_args], check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
