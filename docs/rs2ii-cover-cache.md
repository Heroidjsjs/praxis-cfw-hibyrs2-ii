# RS2 II: album cover cache rework (2026-11-06)
Player 6c0f8672 (cover.c d3b0f1e8), image upt 81e1b2f3 / NAND 84cfec87 (Mac build/rs2ii-nand-cfw-artcache.upt; not flashed yet, stable stays da996880). src/rs2-src.tgz 1910c543.

## Changes (cover.c)
- RAM LRU of thumbnails, worker thread only (no lock): 4 MB budget (~40 grid covers at 222 px), 64 slots, "no art" kept too. `RS2_ART_RAM` overrides (0 = off). Scrolling back to tiles shown before = memcpy, no card read.
- Cache-hit mtime touch only when the file is over a day old (was every hit: a metadata write on the card each time). Ceiling: the LRU trim is accurate to the day.
- Prefetch stops when the cache is full (counted once if unknown), instead of evicting the covers just shown and churning flash (a read-only card's covers go to /data, 8 MB ≈ 100 covers).
- Cap counts allocated blocks (st_blocks × 512), not bytes. Measured on TF1 (1 TB, exFAT 512 KB clusters): 297 covers = 22.8 MB of data, 149 MB on the card; a byte-counted 256 MB cap could reach ~1.7 GB.
- Script command `artstat`: RAM hits, cache file reads, decodes, cache writes.

## Device (headless, MIPS build, real card, beside the running player)
- 345 albums, all already cached (0 decodes, 0 writes). Grid → album 16 → back to top: 4 RAM hits, 0 card reads. RSS 7.6 MB.
- Card cache read cost: 24 cold reads 0.21 s (~9 ms each, incl. `cat` spawn).

## Tests
- New: `test_grid_covers_kept_in_ram` (scroll back = no read, no decode; 3-cover budget re-reads; 0 = off), `test_cover_cache_hit_touches_old_files_only`, `test_prefetch_stops_when_the_cache_is_full` (writes = files left, visible covers kept, filled to the cap); `test_cover_cache_is_bounded` also checks blocks used ≤ cap. Helper `_albums`, `artstat`, `art_key`.
- Mutation-checked: no RAM cache, RAM budget ignored, touch on every hit, prefetch ignores the cap, cap in bytes.
- Player 125 OK (3 skipped); cover tests also under ASAN; image 65 (1 skipped) + cardctl 18.
- Note: the pool has 16 tiles, so a scroll-back test must pass album 16 (it takes album 0's tile) or nothing rebinds.
