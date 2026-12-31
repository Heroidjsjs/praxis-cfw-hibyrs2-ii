#!/bin/sh
# test.sh : every suite. Tests that compare with stock use out/stock (./build.sh makes it); without it they skip.
# test_upt builds a whole image: run as root (unsquashfs keeps owners and setuid bits).
set -e                                  # also when run as "sh test.sh"
cd "$(dirname "$0")"; ST=$PWD/out/stock; RES=$ST/root/usr/resource
export STOCK_RES=$RES RS2_FILTER_JSON=$RES/filter/filter.json RS2_FONT=$RES/fonts/default.otf \
       HIBY_PLAYER=$ST/root/usr/bin/hiby_player STOCK_SQSH=$ST/rootfs.squashfs STOCK_KERNEL=$ST/xImage \
       STOCK_GAUGE=$PWD/out/stock-gauge/root/module_driver/cw2015.sh   # build.sh's GAUGE_UPT, if given
for v in RS2_FILTER_JSON RS2_FONT HIBY_PLAYER STOCK_GAUGE; do eval "[ -f \"\$$v\" ]" || unset $v; done
[ -d "$RES" ] || unset STOCK_RES
# MSEB checked bit for bit against stock's own module (run under qemu), when stock's hiby_player is here
[ -n "$HIBY_PLAYER" ] && sh player/mseb_ref/build.sh && export MSEBREF=$PWD/player/mseb_ref/msebref
# the image tests (~2 min, mostly one image build) run beside the player suite; its log is shown if they fail
mkdir -p out
(cd upt && python3 -m unittest discover -q -p 'test_*.py') > out/test-upt.log 2>&1 & UPT=$!
rc=0
(cd player && python3 run_tests.py) || rc=1     # in parallel, three workers per CPU; one test: python3 -m unittest
python3 -m unittest -q test_cardctl || rc=1
(cd usb && python3 -m unittest -q test_usbrec) || rc=1
if wait $UPT; then tail -n 3 out/test-upt.log; else cat out/test-upt.log; rc=1; fi
exit $rc
