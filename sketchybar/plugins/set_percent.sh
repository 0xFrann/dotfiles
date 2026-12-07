#!/bin/bash
# Sourced by the sys_info plugins. Sets a percentage label at a fixed width so
# the bar doesn't shift as values change, but lets the label grow when it
# needs more room than that width holds (e.g. "100%").
#
# Usage: set_percent <item> <value> <fixed width>

set_percent() {
    local label="${2}%" width="$3"
    # The fixed widths fit up to three characters ("99%")
    [ "${#label}" -gt 3 ] && width=dynamic
    sketchybar --set "$1" label="$label" label.width="$width"
}
