#!/bin/sh -e
# build.sh STOCK_UPT : the whole CFW from your own HiBy RS2 II firmware file (HiBy's rs2ii.upt, as downloaded).
#   1. out/stock: the stock kernel and rootfs out of STOCK_UPT (tools/unupt.py, md5-checked)
#   2. player/stock_data.h and player/lang.tsv: the data the CFW takes from stock (MSEB "Hiby seeds" preset, stock's
#      translations of the strings it shares with the CFW) - read from your firmware, never shipped here
#   3. third-party sources (player/fetch.sh), rs2player for the PC and the DAP (player/build.sh)
#   4. out/upt/rs2ii.upt: stock rootfs + the CFW, flashed like HiBy's updates (upt/mkupt.py; needs root for unsquashfs)
# needs: python3, xorriso, squashfs-tools, git, cc, gcc-mipsel-linux-gnu, genisoimage, make; ffmpeg's build deps
[ $# = 1 ] || { sed -n '2,7p' "$0"; exit 64; }
UPT=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
cd "$(dirname "$0")"; R=$(pwd); ST=$R/out/stock
python3 tools/unupt.py "$UPT" "$ST"
rm -rf "$ST/root"; unsquashfs -q -n -d "$ST/root" "$ST/rootfs.squashfs" usr/bin/hiby_player usr/resource >/dev/null
python3 tools/stockdata.py "$ST/root/usr/bin/hiby_player" player/stock_data.h
python3 player/lang/mklang.py build player/lang/own.tsv "$ST/root/usr/resource/str" player/lang.tsv
sh player/fetch.sh
sh player/build.sh
SUDO=; [ "$(id -u)" = 0 ] || SUDO=sudo
$SUDO python3 upt/mkupt.py "$ST/rootfs.squashfs" out/upt --player player/out/rs2player-mipsel --kernel "$ST/xImage"
ls -l out/upt/rs2ii.upt player/out/rs2player-mipsel
