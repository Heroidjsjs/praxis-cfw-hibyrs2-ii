/* rs2player music library: Albums / Artists / Genres / Album Artist / Format from tags (stock hiby_player's MEDIA_TABLE
   categories).
 * Scan walks the cards read-only, reads tags only for new or changed files (size + mtime), keeps them in a tag cache
 * on internal storage. The library the UI sees is swapped in on the main thread (lib_poll). */
#pragma once

typedef struct {
    const char *path, *title, *artist, *album, *aartist, *genre;   /* raw tags ("" = none); path: file or "x.cue#N" */
    long long size, mtime;
    int track, disc;
    const char *dalb, *gkey, *dgen, *dfmt;                        /* album shown (else its folder); album key: its
                                                                folder; genre shown */
    int alb, art, gen;                                       /* ids into lib_t albums / artists / genres */
    int aa, fm;                                              /* ids into lib_t album artists (-1: no tag) / formats */
} lib_track;

typedef struct { const char *name, *artist; int art, first, n;   /* tracks t[first .. first+n) */
                 int shared; } lib_album;   /* its first track's folder holds another album's tracks too */

typedef struct {
    lib_track *t; int nt;            /* sorted by album, album key, disc, track (untagged last), path */
    lib_album *al; int nal;          /* by name, then artist; a tag names one album wherever its tracks are (stock
                                        ALBUM_TABLE: PRIMARY KEY(album)), an untagged one is its folder */
    const char **ar; int nar;        /* artist names, sorted */
    const char **ge; int nge;        /* genre names, sorted */
    const char **aa; int naa;        /* album artist tags, sorted (stock ALBUM_ARTIST_TABLE: empty tags left out) */
    const char **fm; int nfm;        /* formats, sorted: the extension in capitals, CUE / ISO for their tracks
                                        (stock FORMAT_TABLE: AIF, DSF, FLAC... from the file name) */
    int *song;                       /* Songs: track ids by title, artist, path (sorted here, not on the UI thread) */
    void *pool;                      /* every string above lives here (one copy of each name), freed with it */
} lib_t;

void lib_init(const char *roots, const char *cache);   /* load the tag cache (cards present now) - synchronous */
int  lib_scan_start(const char *roots, const char *cache);   /* background rescan; 0 if one is already running */
int  lib_scanned(void);                                /* files seen by the running scan, -1 when idle */
int  lib_scan_lost(void);                              /* the kernel ended a scan: no rescan until a restart */
int  lib_poll(void);                                   /* main thread: adopt a finished scan; 1 = library changed */
const lib_t *lib_get(void);                            /* never NULL */
int  lib_genre_in(const lib_t *L, int album, int genre);   /* album has a track of that genre */
/* tests: scan synchronously, write the cache, print the library; stderr "scan files=N read=R cmp=C" (C: string
   comparisons, the scan and the index) */
int  lib_cli(const char *roots, const char *cache);
int  lib_collate(const char *a, const char *b);         /* list order: hanzi by pinyin, ASCII case-folded */
int  lib_initial(const char *s);                       /* letter-index key: 'A'..'Z' (hanzi: pinyin initial) or '#' */
int  lib_root_present(const char *root);              /* a card is in: its mount point has something in it */
