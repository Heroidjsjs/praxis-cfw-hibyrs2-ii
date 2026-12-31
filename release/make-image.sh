#!/bin/sh
# make-image.sh RS2II.UPT [OUTDIR] : PRAXIS, the RS2 II custom firmware, made from HiBy's own rs2ii.upt (as downloaded from HiBy).
#   OUTDIR/rs2ii.upt    stock + PRAXIS: copy it to the root of TF1, then Settings > System > Firmware update
#   OUTDIR/cfw/update/  the player alone, for a DAP already on PRAXIS: copy the cfw folder to TF1, then
#                       Settings > System > Device > Install CFW update from TF1
# OUTDIR defaults to ./out. Nothing of HiBy's is in this kit: what PRAXIS needs from stock is read from your file.
# Runs as root on Linux with python3 (PIL, numpy), squashfs-tools, xorriso, genisoimage; anywhere else in Docker.
set -e                                  # also when run as "sh make-image.sh"
[ $# -ge 1 ] || { sed -n '2,7p' "$0"; exit 64; }
K=$(cd "$(dirname "$0")" && pwd)
[ -f "$1" ] || { echo "$1: no such file" >&2; exit 66; }
UPT=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
OUT=${2:-out}; mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)

native() {
    [ "$(uname -s)" = Linux ] && [ "$(id -u)" = 0 ] || return 1
    for c in python3 unsquashfs mksquashfs xorriso genisoimage md5sum; do command -v $c >/dev/null || return 1; done
    python3 -c 'import PIL, numpy' 2>/dev/null
}
if [ -z "$RS2_KIT_IN_DOCKER" ] && ! native; then
    command -v docker >/dev/null || {
        echo "needs Docker (Docker Desktop or OrbStack on a Mac), or Linux as root with the tools above" >&2; exit 69; }
    echo "building the kit's container (first run only)..."
    docker build -q -t rs2ii-cfw-kit "$K" >/dev/null
    exec docker run --rm -e RS2_KIT_IN_DOCKER=1 -v "$K:/kit:ro" -v "$(dirname "$UPT"):/in:ro" -v "$OUT:/out" \
        rs2ii-cfw-kit sh /kit/make-image.sh "/in/$(basename "$UPT")" /out
fi

export PYTHONDONTWRITEBYTECODE=1                    # the kit may be read-only
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
python3 "$K/tools/unupt.py" "$UPT" "$W/stock"        # md5-checked, as HiBy's updater does
unsquashfs -q -n -d "$W/root" "$W/stock/rootfs.squashfs" usr/resource/str >/dev/null
python3 "$K/player/lang/mklang.py" build "$K/player/lang/own.tsv" "$W/root/usr/resource/str" "$W/lang.tsv"
python3 "$K/upt/mkupt.py" "$W/stock/rootfs.squashfs" "$W/upt" --player "$K/bin/rs2player-mipsel" \
    --kernel "$W/stock/xImage" --held "$K/bin/held" --lang "$W/lang.tsv"
cp "$W/upt/rs2ii.upt" "$OUT/rs2ii.upt"
mkdir -p "$OUT/cfw/update"
cp "$K/bin/rs2player-mipsel" "$OUT/cfw/update/rs2player"
cp "$W/lang.tsv" "$OUT/cfw/update/lang.tsv"
(cd "$OUT/cfw/update" && md5sum rs2player | cut -d' ' -f1 > rs2player.md5)
echo "done: $OUT/rs2ii.upt and $OUT/cfw/update/ (PRAXIS $(cat "$K/VERSION"))"
