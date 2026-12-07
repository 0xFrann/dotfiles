#!/bin/bash
# Percent of the startup disk in use. Uses df instead of asking Finder, which
# can hang (Finder busy or waiting on a permission prompt) and blank the label.
# Used = size - available, so other APFS volumes in the container count too.

SSD_USAGE=$(/bin/df -k / | /usr/bin/awk 'NR == 2 { printf "%d", ($2 - $4) * 100 / $2 + 0.5 }')

source "$CONFIG_DIR/plugins/set_percent.sh"
set_percent "$NAME" "${SSD_USAGE:-?}" 36
