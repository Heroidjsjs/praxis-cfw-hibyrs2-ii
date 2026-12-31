#!/bin/sh
# install-player.sh [PLAYER] : put a newly built rs2player on the DAP over adb and reboot it (no flash). Same files
# and places as Settings > System > CFW update: /usr/data/rs2player.override (+ lang.tsv), md5-checked on the device.
# PLAYER defaults to player/out/rs2player-mipsel. Needs adb (stock: Settings > About, tap the title ~10 times).
set -e                                  # also when run as "sh install-player.sh"
cd "$(dirname "$0")/.."
P=${1:-player/out/rs2player-mipsel}; L=player/lang.tsv
[ -f "$P" ] && [ -f "$L" ] || { echo "build first: ./dev.sh ./build.sh <stock rs2ii.upt>" >&2; exit 1; }
M=$(md5sum "$P" 2>/dev/null | cut -d' ' -f1 || md5 -q "$P")
adb push "$P" /usr/data/rs2player.override.new
adb push "$L" /usr/data/rs2player.lang.tsv.new
adb shell "cd /usr/data && [ \"\$(md5sum rs2player.override.new | cut -d' ' -f1)\" = $M ] || { echo 'MD5 MISMATCH, nothing installed'; exit 1; }
  chmod 755 rs2player.override.new && mv rs2player.override.new rs2player.override && mv rs2player.lang.tsv.new rs2player.lang.tsv && sync
  echo installed; sync; reboot"
# ponytail: reboot, not kill -9 + restart: as Settings > System > CFW update. A player killed mid-playback leaves the
# analog board and PCM open; the DAP reset on the first skip after such a restart (2026-11-10, cause inferred)
echo "rebooting the DAP into the new player"
