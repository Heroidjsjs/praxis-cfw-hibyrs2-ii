#!/bin/sh
# build.sh STOCK_UPT [GAUGE_UPT] : the whole CFW from your own HiBy RS2 II firmware file (HiBy's rs2ii.upt, as
#   downloaded). GAUGE_UPT (HiBy's 1.3 rs2ii.upt): its fuel gauge battery profile goes into the image (upt/mkupt.py --gauge)
#   1. out/stock: the stock kernel and rootfs out of STOCK_UPT (tools/unupt.py, md5-checked)
#   2. player/lang.tsv: stock's translations of the strings it shares with the CFW, read from your firmware, never
#      shipped here (the MSEB "Hiby seeds" preset is read on the device, from its own hiby_player)
#   3. third-party sources (player/fetch.sh), rs2player for the PC and the DAP (player/build.sh)
#   4. out/upt/rs2ii.upt: stock rootfs + the CFW, flashed like HiBy's updates (upt/mkupt.py; needs root for unsquashfs)
# needs: python3, xorriso, squashfs-tools, git, cc, gcc-mipsel-linux-gnu, genisoimage, make; ffmpeg's build deps
set -e                                  # also when run as "sh build.sh"
[ $# = 1 ] || [ $# = 2 ] || { sed -n '2,8p' "$0"; exit 64; }
UPT=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
[ $# = 1 ] || GUPT=$(cd "$(dirname "$2")" && pwd)/$(basename "$2")
cd "$(dirname "$0")"; R=$(pwd); ST=$R/out/stock
python3 tools/unupt.py "$UPT" "$ST"
rm -rf "$ST/root"; unsquashfs -q -n -d "$ST/root" "$ST/rootfs.squashfs" usr/bin/hiby_player usr/resource >/dev/null
G=; GD=$R/out/stock-gauge
if [ -n "$GUPT" ]; then
    python3 tools/unupt.py "$GUPT" "$GD"
    rm -rf "${GD:?}/root"; unsquashfs -q -n -d "$GD/root" "$GD/rootfs.squashfs" module_driver/cw2015.sh >/dev/null
    G="--gauge $GD/root/module_driver/cw2015.sh"
fi
python3 player/lang/mklang.py build player/lang/own.tsv "$ST/root/usr/resource/str" player/lang.tsv
sh player/fetch.sh
sh player/build.sh
SUDO=; [ "$(id -u)" = 0 ] || SUDO=sudo
$SUDO python3 upt/mkupt.py "$ST/rootfs.squashfs" out/upt --player player/out/rs2player-mipsel --kernel "$ST/xImage" $G
ls -l out/upt/rs2ii.upt player/out/rs2player-mipsel
