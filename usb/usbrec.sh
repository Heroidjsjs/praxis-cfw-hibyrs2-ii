#!/bin/sh
# usbrec.sh TAG [SECONDS] — record what the RS2 II does on its USB port while adb is away: the player as a USB drive
# on a computer (stock "USB device mode: Storage"), a USB disk in the port (OTG), the USB DAC.
# Start it over adb, detached (setsid usbrec.sh TAG </dev/null >/dev/null 2>&1 &), do the thing, get adb back, read
# $OUT/TAG.log. Works the same in stock and in the CFW.
# Records, timestamped with uptime:
#   = lines   a full snapshot at the start and the end
#   +/- lines what changed since the previous poll (every USBREC_STEP_US): Type-C port (port_type, roles, partner),
#             dwc2 otg_id, UDC state, USB gadgets (bound UDC, each mass-storage LUN's backing file, ro, functions),
#             USB devices, power supply, sd* / mmcblk block devices, mounts under /mnt/, the processes that mount
#             (sys_server, ntfs-3g) and play (hiby_player, rs2player)
#   k lines   new kernel messages
#   u lines   every kernel uevent (busybox uevent: catches states shorter than a poll)
# Stops at SECONDS (default 900), when $OUT/stop exists, or when the log reaches USBREC_MAX bytes. Writes only in $OUT.
OUT=${USBREC_OUT:-/usr/data/usbrec}
SYS=${USBREC_SYS:-/sys}
CFG=${USBREC_CFG:-/sys/kernel/config}
PROC=${USBREC_PROC:-/proc}
DMESG=${USBREC_DMESG:-dmesg}
UEVENT=${USBREC_UEVENT:-uevent}
STEP=${USBREC_STEP_US:-300000}
MAX=${USBREC_MAX:-2000000}
TAG=$1
[ -n "$TAG" ] || { echo "usage: $0 TAG [SECONDS]" >&2; exit 64; }
case "$TAG" in *[!A-Za-z0-9_-]*) echo "TAG: letters, digits, _ and - only" >&2; exit 64 ;; esac
SECS=${2:-900}
mkdir -p "$OUT" || exit 1
LOG=$OUT/$TAG.log
rm -f "$OUT/stop"
: > "$LOG"

up() { cut -d' ' -f1 "$PROC/uptime"; }
val() { [ -r "$1" ] && tr '\n' ' ' < "$1" 2>/dev/null | sed 's/ *$//'; }

snap() {
    for p in "$SYS"/class/typec/*; do
        [ -e "$p" ] || continue
        n=${p##*/}
        echo "typec $n present"
        for f in port_type data_role power_role power_operation_mode preferred_role vconn_source; do
            [ -r "$p/$f" ] && echo "typec $n $f=$(val "$p/$f")"
        done
    done
    [ -r "$SYS/devices/platform/jz-dwc2/dwc2/otg_id" ] && echo "otg_id=$(val "$SYS/devices/platform/jz-dwc2/dwc2/otg_id")"
    for u in "$SYS"/class/udc/*; do [ -r "$u/state" ] && echo "udc ${u##*/}=$(val "$u/state")"; done
    for g in "$CFG"/usb_gadget/*; do
        [ -d "$g" ] || continue
        echo "gadget ${g##*/} udc=$(val "$g/UDC") functions=$(ls "$g/configs/c.1" 2>/dev/null | grep -v -e MaxPower \
            -e bmAttributes -e strings | tr '\n' ' ' | sed 's/ *$//')"
        # ponytail: off by default. On the device a read of lun.0/file while /etc/sdboot/usbdrive took its gadget down
        # oopsed the kernel (fsg_lun_opts_file_show, BadVA fffffffc). Safe only while nothing tears a gadget down.
        [ "${USBREC_LUNS:-0}" = 1 ] || continue
        for f in "$g"/functions/mass_storage.*; do
            [ -d "$f/lun.0" ] && echo "lun ${g##*/}/${f##*/} file=$(val "$f/lun.0/file") ro=$(val "$f/lun.0/ro")"
        done
    done
    for d in "$SYS"/bus/usb/devices/*; do
        [ -e "$d" ] || continue
        echo "usb ${d##*/} $(val "$d/idVendor"):$(val "$d/idProduct") $(val "$d/product") $(val "$d/speed")"
    done
    for s in "$SYS"/class/power_supply/*; do
        [ -e "$s" ] || continue
        echo "power ${s##*/} online=$(val "$s/online") type=$(val "$s/type") current_max=$(val "$s/current_max")"
    done
    awk '$4 ~ /^(sd|mmcblk)/ { print "block", $4, $3 }' "$PROC/partitions"
    awk '$2 ~ /\/mnt\// { print "mount", $1, $2, $3, $4 }' "$PROC/mounts"
    ps 2>/dev/null | awk '/sys_server|ntfs-3g|hiby_player|rs2player/ && !/awk/ { $1 = $2 = $3 = ""; print "proc" $0 }' |
        sed 's/  */ /g'                                       # PID, USER, TIME dropped: they change, the command doesn't
}

prev=$OUT/.$TAG.prev cur=$OUT/.$TAG.cur
kn=$($DMESG 2>/dev/null | wc -l)                          # baselines first: anything after them is logged
snap > "$prev"
{
    echo "# usbrec $TAG: $(date '+%Y-%m-%d %H:%M:%S'), uptime $(up), $( [ -e "${USBREC_FLAG:-/tmp/rs2cfw}" ] && echo CFW || echo stock)"
    echo "# dwc2: $(ls "$SYS/devices/platform/jz-dwc2/dwc2" 2>/dev/null | tr '\n' ' ')"
    echo "# typec: $(ls "$SYS/class/typec" 2>/dev/null | tr '\n' ' ')"
    sed 's/^/= /' "$prev"
} >> "$LOG"

# uevents: one line per event, its variables joined (the helper is a fresh sh per event: no shared state)
"$UEVENT" sh -c 'u=$(cut -d" " -f1 '"$PROC"'/uptime); [ $(wc -c < '"$LOG"') -lt '"$MAX"' ] &&
    echo "$u u $(env | grep -e ^ACTION= -e ^DEVPATH= -e ^SUBSYSTEM= -e ^DEVNAME= -e ^DEVTYPE= -e ^TYPEC -e ^USB_ROLE -e ^ID_ -e ^PRODUCT= | sort | tr "\n" " ")" >> '"$LOG" \
    </dev/null >/dev/null 2>&1 &
UPID=$!
trap 'kill $UPID 2>/dev/null' EXIT INT TERM

t0=$(up)
why=time
while :; do
    usleep "$STEP"
    t=$(up)
    snap > "$cur"
    awk -v t="$t" 'NR == FNR { p[$0] = 1; next } { c[$0] = 1; if (!($0 in p)) print t, "+", $0 }
                   END { for (l in p) if (!(l in c)) print t, "-", l }' "$prev" "$cur" >> "$LOG"
    mv "$cur" "$prev"
    k=$($DMESG 2>/dev/null | wc -l)
    [ "$k" -lt "$kn" ] && kn=0                                # ring buffer wrapped: take it all again
    [ "$k" -gt "$kn" ] && $DMESG 2>/dev/null | awk -v n="$kn" -v t="$t" 'NR > n { print t, "k", $0 }' >> "$LOG"
    kn=$k
    [ -e "$OUT/stop" ] && { why=stop; break; }
    [ "$(wc -c < "$LOG")" -ge "$MAX" ] && { why=size; break; }
    awk -v a="$t0" -v b="$t" -v s="$SECS" 'BEGIN { exit !(b - a >= s) }' && break
done
kill $UPID 2>/dev/null
{
    snap | sed 's/^/= /'
    echo "# end ($why) at uptime $(up)"
} >> "$LOG"
rm -f "$prev" "$OUT/stop"
exit 0
