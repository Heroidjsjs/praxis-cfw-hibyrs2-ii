# RS2 II: Favourites, Most played, Album Artist / Format, Library list, DST, album keying / art (2026-11-10)
Image ef7fb22f (Mac build/rs2ii-cfw-ef7fb22f.upt), player da7da797 (installed on the DAP). Tests: player 150 OK (3 skipped), image 67 OK.

## Stock (hiby_player)
- Favourites: COLLECT_TABLE, listed by rowid. Heart on the Playing plane (x 421, y 514). Strings "Added to My Favorites", "Remove from My Favorites?".
- Most played: most_played, `ORDER BY frequency desc`. A play counts once when the position passes half the track and is ≥ 10001 ms (@0x437da0, event 1280); plays started from the Most played list don't count (@0x43d588).
- Album Artist: ALBUM_ARTIST_TABLE, empty tags left out; tracks by disc, track, title.
- Format: FORMAT_TABLE = file extension in capitals.
- DST: no decoder. The SACD demuxer sets is_dst (@0x68b96c) and the DFF demuxer tags "DST " (@0x65989c) as codec 0xd570; the only DSD decoder, "DSD Converter" (@0x63a198), takes 0xd5d0 (plain DSD) only.

## CFW
- Favourites: ♡ / ♥ button on Playing's title row. Add → toast "Added to My Favorites"; remove → "Remove from My Favorites?" (Cancel / OK). Favorites row at the top of Songs (under Shuffle all, "N songs"); insertion order; hold a row to remove. File /data/rs2fav.tsv.
- Most played: same counting rule (half the track and conf `played_min_ms`, default 10000; once per play, again after a repeat-one restart; not from the Most played list). Sorted by count, ties by first play. File /data/rs2played.tsv ("count\tpath"). Only tracks in the library are listed.
- Album Artist and Format sections (Format off by default). Album Artist tracks by disc, track, title, path; Format tracks in Songs order. Cue / ISO tracks (`#N`) take the container's extension.
- Library opens on a list of sections styled as Settings (drill-down rows with ›). One section on → that section is the library. "‹ Library" at a section's top; hold back → the list. Settings > Music mode > Library tabs still turns sections on / off.
- DST stays refused ("DST-compressed DSD not supported"), as stock. A bit-exact DST decoder was written (≈ 80 % CPU at DSD64 stereo on the DAP) and dropped; source kept aside (decode.c.with-dst, dst.c.final).
- Stock's own favourites / play counts are not imported.
- Checked on the device by screenshot: Library list, Album Artist (232), Songs with Favorites / Most played, heart on Playing. Not exercised by hand yet: adding a favourite, play counting, Format.
- Script commands: `libtab NAME`, `listrows`.

## Fixes 2026-11-10 (player 73bb770b, image b483923e; tests: player 152 OK, image 67 OK)
- One album per tag, as stock (ALBUM_TABLE PRIMARY KEY(album), NOCASE): tracks tagged with the same album in other folders, other case or by other artists are one album, by folder, disc, track. Before, each folder was its own album (the same album listed twice). An untagged album is still its folder (sorted after a tagged album of that name).
- Album art never comes from another album: a folder holding more than one album gives each only its first track's own embedded picture (no folder image, no other album's track); a folder of one album keeps its image, else its first track's picture. Before, folder albums took the folder image or the first audio file in readdir order, which could be another album's.
- Lyrics: Settings > Play > Lyrics, off by default (stock keeps them hidden until the upper half of Playing is tapped; the record tap stays spin).
- Script command `listart` (bound rows: title, art centre pixel). `--libscan` album lines end with own / shared.
