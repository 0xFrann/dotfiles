#!/bin/bash
# Reload SketchyBar when the set of monitors changes: sketchybarrc assigns
# workspaces to displays only at load time. Event driven, no polling.
# Log: ~/.local/state/aerospace/monitors.log

export PATH="/opt/homebrew/bin:$PATH"
STATE_DIR="$HOME/.local/state/aerospace"
KNOWN="$STATE_DIR/monitors"
LOCK="$STATE_DIR/monitors.lock"
LOG="$STATE_DIR/monitors.log"
mkdir -p "$STATE_DIR"

log() { echo "$(date '+%F %T') $*" >>"$LOG"; }
monitors() {
    aerospace list-monitors --format '%{monitor-id}:%{monitor-name}' | paste -sd ';' -
}

# Called by sketchybarrc: remember what the bar was built for
if [ "$1" = "init" ]; then
    monitors >"$KNOWN"
    log "bar loaded: $(cat "$KNOWN")"
    exit 0
fi

[ "$SENDER" = "forced" ] && exit 0

# Most display_change events (wake, sleep, resolution) leave the monitor set
# as it is: only log the ones that differ from what the bar was built for
current=$(monitors)
[ "$current" != "$(cat "$KNOWN" 2>/dev/null)" ] && log "event $SENDER: $current"

# One watcher at a time; drop a lock left behind by a killed run
find "$LOCK" -maxdepth 0 -mmin +2 -exec rmdir {} \; 2>/dev/null
mkdir "$LOCK" 2>/dev/null || exit 0
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

# Monitors can take a while to appear or vanish: check for about 30s and act
# once the list differs from the known one and has stopped changing
previous=""
for _ in 1 2 3 4 5 6; do
    sleep 5
    current=$(monitors)
    if [ -n "$current" ] && [ "$current" = "$previous" ] && [ "$current" != "$(cat "$KNOWN" 2>/dev/null)" ]; then
        log "monitors changed: $(cat "$KNOWN" 2>/dev/null) -> $current, reloading"
        "$HOME/.config/aerospace/scripts/arrange-displays.py" >>"$LOG" 2>&1 ||
            log "arrange-displays failed"
        rmdir "$LOCK" 2>/dev/null
        sketchybar --reload
        exit 0
    fi
    previous="$current"
done
