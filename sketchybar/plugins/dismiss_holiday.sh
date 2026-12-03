#!/usr/bin/env bash
# Hide today's holiday from the calendar widget (click on its ✕).
# google_calendar.py skips holidays while this file holds today's date.

set -euo pipefail

CFG="${CONFIG_DIR:-$HOME/.config/sketchybar}"
state="${XDG_CACHE_HOME:-$HOME/.cache}/sketchybar/holiday_dismissed"

mkdir -p "$(dirname "$state")"
date +%F > "$state"
sketchybar --set next_event_dismiss drawing=off
"$CFG/plugins/calendar.sh"
