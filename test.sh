#!/bin/sh -e
# test.sh : every suite. Tests that compare with stock use out/stock (./build.sh makes it); without it they skip.
# test_upt builds a whole image: run as root (unsquashfs keeps owners and setuid bits).
cd "$(dirname "$0")"; ST=$PWD/out/stock; RES=$ST/root/usr/resource
export STOCK_RES=$RES RS2_FILTER_JSON=$RES/filter/filter.json RS2_FONT=$RES/fonts/default.otf \
       HIBY_PLAYER=$ST/root/usr/bin/hiby_player STOCK_SQSH=$ST/rootfs.squashfs STOCK_KERNEL=$ST/xImage
for v in RS2_FILTER_JSON RS2_FONT HIBY_PLAYER; do eval "[ -f \"\$$v\" ]" || unset $v; done
[ -d "$RES" ] || unset STOCK_RES
(cd player && python3 -m unittest -q test_player)
python3 -m unittest -q test_cardctl
(cd upt && python3 -m unittest discover -q -p 'test_*.py')
(cd usb && python3 -m unittest -q test_usbrec)
