#!/bin/sh
# screenshot.sh [OUT.png] : the DAP's screen over adb (works with the screen off: it reads the framebuffer)
set -e                                  # also when run as "sh screenshot.sh"
cd "$(dirname "$0")/.."; OUT=${1:-out/shot.png}; mkdir -p "$(dirname "$OUT")"
adb shell 'P=/usr/data/rs2player.override; [ -x $P ] || P=/usr/bin/rs2player; $P --fbshot /tmp/shot.raw >/dev/null'
adb pull /tmp/shot.raw out/shot.raw >/dev/null
python3 tools/shot.py out/shot.raw "$OUT" 0 && echo "$OUT"
