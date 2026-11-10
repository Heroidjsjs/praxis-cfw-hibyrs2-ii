#!/bin/sh
# cardctl — microSD / USB-disk mount policy for the RS2 II CFW (busybox ash compatible).
#
# Rules, so the CFW never damages a card's existing filesystem:
#  - never formats, never runs a repairing fsck; only read-only checks (fsck -n, dirty flags)
#  - unknown / missing filesystem -> not mounted at all (exit 3)
#  - card flagged dirty, with media errors, or failing fsck -n -> mounted read-only, with the reason
#  - NTFS always read-only (no checker on the device)
#  - noatime everywhere: reading the library writes nothing; tz=UTC on FAT so mtimes don't shift with time zone/DST
#  - a device is never mounted twice, and never handed to USB mass storage while mounted here
#
# usage: cardctl.sh mount DEV DIR      -> stdout "rw" | "ro:<reason>"
#        cardctl.sh umount DIR         (sync + clean umount; exit 4 if busy, never lazy)
#        cardctl.sh gone DIR           (card already pulled out: lazy detach)
#        cardctl.sh export DEV...      (unmount each, then USB mass storage; on busy restore and exit 4)
#        cardctl.sh unexport DEV DIR [DEV DIR...]   (stop USB storage, re-check, mount again)
#        cardctl.sh slot TF1|TF2      -> stdout the card's device node (exit 3: slot empty)
#        cardctl.sh usb               -> stdout the USB-disk (OTG) volumes, one per line (exit 3: none)
# exit: 0 ok · 3 no/unsupported filesystem · 4 busy · 5 mount failed · 6 already mounted · 64 usage
set -u
MS=${CARDCTL_MS:-/usr/bin/usb_dev_mass_storage.sh}
MOUNTS=${CARDCTL_MOUNTS:-/proc/mounts}
SYSBLK=${CARDCTL_SYS:-/sys/class/block}
DEV=${CARDCTL_DEV:-/dev}
# Slot = SD controller, as stock hiby_player does it: /sys/class/block/mmcblkN links through "md_ingenic,mmc.0|1".
# The RS2 II has the slots reversed ("slot reverse" for board "rs2ii" from /dev/sa-config): mmc.1 is TF1.
# The kernel's mmcblk numbering is probe order, so with one card it is always mmcblk0, whichever slot it is in.
TF1_HOST=${CARDCTL_TF1_HOST:-md_ingenic,mmc.1}
TF2_HOST=${CARDCTL_TF2_HOST:-md_ingenic,mmc.0}
# USB disks: stock looks for sd* under /sys/devices/platform/jz-dwc2/dwc2/usb1 (the OTG controller's host bus).
USB_HOST=${CARDCTL_USB_HOST:-jz-dwc2}

log() { echo "cardctl: $*" >&2; }

u8() { dd if="$1" bs=1 skip="$2" count=1 2>/dev/null | od -An -tu1 | tr -d ' \n'; }
u16() { echo $(( $(u8 "$1" "$2") + 256 * $(u8 "$1" $(($2 + 1))) )); }

# Boot-sector signatures, not blkid: busybox blkid prints nothing for a volume with no label and serial 0
# (macOS formats FAT32 cards that way), which used to leave such cards unmounted.
fstype() {
    [ "$(u8 "$1" 510)$(u8 "$1" 511)" = 85170 ] || { blkid "$1" 2>/dev/null | sed -n 's/.* TYPE="\([^"]*\)".*/\1/p'; return; }
    case "$(dd if="$1" bs=1 skip=3 count=8 2>/dev/null)" in
        EXFAT*) echo exfat; return ;;
        NTFS*) echo ntfs; return ;;
    esac
    case "$(dd if="$1" bs=1 skip=82 count=5 2>/dev/null)$(dd if="$1" bs=1 skip=54 count=3 2>/dev/null)" in
        FAT32*|*FAT) echo vfat; return ;;
    esac
    blkid "$1" 2>/dev/null | sed -n 's/.* TYPE="\([^"]*\)".*/\1/p'
}

# prints a reason if the volume must not be written, nothing if it looks clean
fat_state() {
    dev=$1
    fatsz16=$(u16 "$dev" 22)
    rsvd=$(u16 "$dev" 14)
    bps=$(u16 "$dev" 11)
    fat=$((rsvd * bps))
    if [ "$fatsz16" = 0 ]; then              # FAT32
        [ $(( $(u8 "$dev" 65) & 1 )) = 1 ] && { echo dirty; return; }        # Linux "state" flag
        e=$(u8 "$dev" $((fat + 7)))                                         # FAT[1] bits 27/26
        [ $((e & 8)) = 0 ] && { echo dirty; return; }                        # Windows clean-shutdown bit
        [ $((e & 4)) = 0 ] && { echo media-errors; return; }
    else                                     # FAT12/16
        [ $(( $(u8 "$dev" 37) & 1 )) = 1 ] && { echo dirty; return; }
        if [ "$(dd if="$dev" bs=1 skip=54 count=5 2>/dev/null)" = "FAT16" ]; then
            e=$(u8 "$dev" $((fat + 3)))                                     # FAT[1] bits 15/14
            [ $((e & 128)) = 0 ] && { echo dirty; return; }
            [ $((e & 64)) = 0 ] && { echo media-errors; return; }
        fi
    fi
    if command -v fsck.fat >/dev/null 2>&1; then
        fsck.fat -n "$dev" >/dev/null 2>&1 || echo fsck-errors
    fi
}

exfat_state() {
    f=$(u16 "$1" 106)                        # VolumeFlags
    [ $((f & 2)) = 2 ] && { echo dirty; return; }
    [ $((f & 4)) = 4 ] && { echo media-errors; return; }
    if command -v fsck.exfat >/dev/null 2>&1; then
        fsck.exfat -n "$1" >/dev/null 2>&1 || echo fsck-errors
    fi
}

mounted_dev() { awk -v d="$1" '$1 == d { print $2; exit }' "$MOUNTS"; }
mounted_dir() { awk -v d="$1" '$2 == d { print $1; exit }' "$MOUNTS"; }

do_mount() {
    dev=$1 dir=$2
    [ -n "$(mounted_dev "$dev")" ] && { log "$dev already mounted at $(mounted_dev "$dev")"; return 6; }
    [ -n "$(mounted_dir "$dir")" ] && { log "$dir already in use"; return 6; }
    t=$(fstype "$dev")
    case "$t" in
        vfat)  why=$(fat_state "$dev");   extra=utf8,shortname=mixed,tz=UTC,errors=remount-ro,flush ;;
        exfat) why=$(exfat_state "$dev"); extra=iocharset=utf8 ;;
        ntfs)  why=ntfs;                  extra= ;;
        *)     log "$dev: no supported filesystem (${t:-none}); not mounting, not formatting"; return 3 ;;
    esac
    mode=rw; [ -n "$why" ] && mode=ro
    mkdir -p "$dir"
    opts=$mode,noatime${extra:+,$extra}
    if [ "$t" = ntfs ]; then
        ntfs-3g -o "$opts" "$dev" "$dir" || { log "$dev: ntfs-3g failed"; return 5; }
    elif ! mount -t "$t" -o "$opts" "$dev" "$dir"; then
        log "$dev: mount -o $opts failed, retrying with $mode,noatime"   # driver may not know an extra option
        mount -t "$t" -o "$mode,noatime" "$dev" "$dir" || { log "$dev: mount failed"; return 5; }
    fi
    if [ "$mode" = rw ]; then echo rw; else echo "ro:$why"; fi
}

do_umount() {
    sync
    umount "$1" 2>/dev/null || { log "$1 busy, not unmounted"; return 4; }
}

case "${1:-}" in
    mount)
        [ $# = 3 ] || exit 64
        do_mount "$2" "$3" ;;
    umount)
        [ $# = 2 ] || exit 64
        do_umount "$2" ;;
    gone)
        [ $# = 2 ] || exit 64
        umount -l "$2" ;;
    export)
        shift; [ $# -ge 1 ] || exit 64
        done=
        for dev in "$@"; do
            dir=$(mounted_dev "$dev")
            [ -z "$dir" ] && continue
            if ! do_umount "$dir"; then
                for pair in $done; do do_mount "${pair%%=*}" "${pair#*=}" >/dev/null; done
                exit 4
            fi
            done="$done $dev=$dir"
        done
        "$MS" start "$@" ;;
    unexport)
        shift; [ $# -ge 2 ] && [ $(($# % 2)) = 0 ] || exit 64
        devs= ; n=0
        for a in "$@"; do n=$((n + 1)); [ $((n % 2)) = 1 ] && devs="$devs $a"; done
        # shellcheck disable=SC2086
        "$MS" stop $devs
        rc=0
        while [ $# -ge 2 ]; do do_mount "$1" "$2" || rc=$?; shift 2; done
        exit $rc ;;
    slot)
        [ $# = 2 ] || exit 64
        case $2 in TF1) host=$TF1_HOST ;; TF2) host=$TF2_HOST ;; *) exit 64 ;; esac
        for b in "$SYSBLK"/mmcblk*; do
            n=${b##*/}
            case $n in *[!a-z0-9]*|*p[0-9]*|*boot*|*rpmb*) continue ;; esac   # whole disks only
            case "$(readlink "$b")" in *"$host"*) ;; *) continue ;; esac
            if [ -b "$DEV/${n}p1" ] || [ -f "$DEV/${n}p1" ]; then echo "$DEV/${n}p1"; else echo "$DEV/$n"; fi   # stock: p1 first
            exit 0
        done
        exit 3 ;;
    usb)
        [ $# = 1 ] || exit 64
        any=
        for b in "$SYSBLK"/sd*; do
            n=${b##*/}
            case $n in sd[a-z]) ;; *) continue ;; esac                       # whole disks; partitions below
            case "$(readlink "$b")" in *"$USB_HOST"*) ;; *) continue ;; esac
            # partitions in number order (sda2 before sda10): disk_N follows the partition table
            parts=$(for q in "$SYSBLK/$n"[0-9]*; do
                { [ -e "$q" ] || [ -L "$q" ]; } && echo "${q##*/$n} ${q##*/}"; done | sort -n | cut -d' ' -f2)
            # shellcheck disable=SC2086
            for v in ${parts:-$n}; do echo "$DEV/$v"; any=1; done                # no partition table: the disk
        done
        [ -n "$any" ] || exit 3 ;;
    *)
        sed -n '2,22p' "$0" >&2; exit 64 ;;
esac
