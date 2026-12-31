#!/bin/sh
# mkkit.sh : the release kit, out/kit/rs2ii-cfw-kit-<player md5 8>.tar.gz, from this checkout's built player
# (./dev.sh sh player/build.sh first). Users make the image with it from their own HiBy rs2ii.upt (release/README.md).
# Only the CFW's own files go in: every path is listed below, nothing generated from stock (lang.tsv is made by
# make-image.sh from the user's file). Needs mipsel-linux-gnu-gcc (upt/held.c), so run it in ./dev.sh.
set -e                                  # also when run as "sh mkkit.sh"
cd "$(dirname "$0")/.."
P=player/out/rs2player-mipsel
[ -f "$P" ] || { echo "build the player first: ./dev.sh sh player/build.sh" >&2; exit 1; }
ID=$(md5sum "$P" | cut -c1-8)
K=out/kit/rs2ii-cfw-kit-$ID
rm -rf "$K"; mkdir -p "$K/bin" "$K/upt" "$K/tools" "$K/player/lang" "$K/player/fonts"
cp release/make-image.sh release/to-card.sh release/Dockerfile release/README.md NOTICE.md LICENSE cardctl.sh "$K/"
cp upt/mkupt.py upt/bootart.py upt/bootlogo.py upt/boot.sh upt/run-player upt/sdboot-cards upt/sdboot-start-player \
   upt/sdboot-usbdac upt/sdboot-usbdrive upt/usb_storage_guard.sh "$K/upt/"
cp tools/unupt.py "$K/tools/"
cp player/lang/mklang.py player/lang/own.tsv "$K/player/lang/"
cp player/fonts/* "$K/player/fonts/"
cp "$P" "$K/bin/rs2player-mipsel"
mipsel-linux-gnu-gcc -O2 -Wall -march=mips32r2 -static -s -o "$K/bin/held" upt/held.c
chmod 755 "$K/make-image.sh" "$K/to-card.sh" "$K/bin/"*
echo "player $ID ($(date -u +%Y-%m-%d))" > "$K/VERSION"
tar -C out/kit -czf "$K.tar.gz" "$(basename "$K")"
ls -l "$K.tar.gz"
