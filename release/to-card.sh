#!/bin/sh
# to-card.sh CARD [IMAGE] : put the PRAXIS image on the microSD card for the DAP's TF1 slot. Use a card reader; CARD is
#   where the card is mounted (Mac: /Volumes/<name>). IMAGE defaults to out/rs2ii.upt (make-image.sh's).
#   Copies the image to CARD/rs2ii.upt, reads it back from the card to check it, and ejects the card.
#   Then: card into TF1 (TF2 empty), DAP on, Settings > System > Firmware update. No adb, no About-page taps.
set -e                                                  # also when run as "sh to-card.sh"
[ $# -ge 1 ] || { sed -n '2,5p' "$0"; exit 64; }
CARD=${1%/}; IMG=${2:-out/rs2ii.upt}
[ -f "$IMG" ] || { echo "$IMG: no image (make it first: ./make-image.sh rs2ii.upt)" >&2; exit 66; }
[ -d "$CARD" ] && [ -w "$CARD" ] || { echo "$CARD: no such folder, or not writable" >&2; exit 73; }
MNT=$(df -P "$CARD" | awk 'NR == 2 { print $6 }')       # the card's root, not a folder on it or on this computer
[ "$MNT" = "$CARD" ] && [ "$MNT" != / ] || { echo "$CARD: not a mounted card (its root is $MNT)" >&2; exit 73; }
md5() { if command -v md5sum >/dev/null; then md5sum "$1" | cut -d' ' -f1; else md5 -q "$1"; fi; }
WANT=$(md5 "$IMG")

trap 'rm -f "$CARD/rs2ii.upt.part"' EXIT               # a failed copy leaves no half image on the card
cat "$IMG" > "$CARD/rs2ii.upt.part"
mv -f "$CARD/rs2ii.upt.part" "$CARD/rs2ii.upt"
rm -f "$CARD/._rs2ii.upt"                               # the Mac's metadata file for it
sync
if command -v diskutil >/dev/null; then                 # Mac: read back from the card, not the cache (Linux:
                                                        # through it; the DAP's updater checks each chunk too)
    DEV=$(df -P "$CARD" | awk 'NR == 2 { print $1 }')
    diskutil unmount "$CARD" >/dev/null && diskutil mount "$DEV" >/dev/null
fi
[ "$(md5 "$CARD/rs2ii.upt")" = "$WANT" ] || { echo "the copy on the card differs: try again or use another card" >&2
                                             exit 74; }
echo "rs2ii.upt on the card, checked ($WANT)"
if command -v diskutil >/dev/null; then diskutil eject "$CARD" >/dev/null && echo "card ejected"
else echo "eject the card before taking it out"; fi
echo "next: card into TF1 (leave TF2 empty), then on the DAP: Settings > System > Firmware update"
