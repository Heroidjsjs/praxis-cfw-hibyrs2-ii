#!/bin/sh -e
# Build rs2player for the PC (headless tests) and for the RS2 II (static MIPS32r2, o32 hard-float).
# usage: build.sh [SRC]   SRC holds lvgl/ (v9.2.2), tinyalsa/ (v2.0.0), dr_libs/, stb/, zlib/ (v1.3.1), ffmpeg/ (n7.1.1):
#        see fetch.sh. stock_data.h comes from your own stock firmware: ../build.sh makes it (tools/stockdata.py)
# needs: cc; for the device also gcc-mipsel-linux-gnu
cd "$(dirname "$0")"
[ -f stock_data.h ] || { echo "stock_data.h missing: run ../build.sh with your stock rs2ii.upt" >&2; exit 1; }
SRC=${1:-${SRC:-./src}}
OUT=${OUT:-./out}
mkdir -p "$OUT"
DEFS="-DLV_CONF_INCLUDE_SIMPLE -I. -I$SRC/lvgl -I$SRC/tinyalsa/include -I$SRC/dr_libs -I$SRC/stb -I$SRC/zlib"
TA="pcm pcm_hw mixer mixer_hw limits snd_card_plugin"
ZL="inflate inftrees inffast adler32 crc32 zutil"
build() {  # build <cc> <tag> <extra flags>
    cc=$1; tag=$2; extra=$3; obj="$OUT/obj-$tag"; ff="$(cd "$OUT" && pwd)/ff-$tag"
    mkdir -p "$obj"
    [ -f "$ff/lib/libswresample.a" ] || sh ./ffbuild.sh "$(cd "$SRC/ffmpeg" && pwd)" "$ff" "${cc%gcc}"
    if [ ! -f "$OUT/liblvgl-$tag.a" ] || [ lv_conf.h -nt "$OUT/liblvgl-$tag.a" ]; then
        find "$SRC/lvgl/src" -name '*.c' | xargs -P "$(nproc 2>/dev/null || echo 4)" -I{} sh -c \
            "$cc -O2 $extra $DEFS -c {} -o $obj/\$(echo {} | md5sum | cut -c1-12).o" 
        rm -f "$OUT/liblvgl-$tag.a"; ${cc%gcc}ar rcs "$OUT/liblvgl-$tag.a" "$obj"/*.o 2>/dev/null || ar rcs "$OUT/liblvgl-$tag.a" "$obj"/*.o
    fi
    srcs="rs2player.c engine.c decode.c mseb.c hw.c cover.c library.c"
    for z in $ZL; do srcs="$srcs $SRC/zlib/$z.c"; done
    for t in $TA; do srcs="$srcs $SRC/tinyalsa/src/$t.c"; done
    $cc -O2 -Wall -ffp-contract=off $extra $DEFS -I"$ff/include" $srcs "$OUT/liblvgl-$tag.a" -L"$ff/lib" -lavformat -lavcodec -lswresample -lavutil \
        -static -o "$OUT/rs2player-$tag" -lpthread -lm -ldl 2>&1 \
        | grep -vE 'statically linked applications|dlopen|^/usr/.*ld: .*in function' || true
}
build cc host ""
if command -v mipsel-linux-gnu-gcc >/dev/null; then
    build mipsel-linux-gnu-gcc mipsel "-march=mips32r2"
    mipsel-linux-gnu-strip "$OUT/rs2player-mipsel"
fi
ls -l "$OUT"/rs2player-*
