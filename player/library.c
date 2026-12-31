#define _GNU_SOURCE
/* Music library (see library.h). Stock hiby_player keeps the same categories in SQLite (MEDIA_TABLE + ALBUM_TABLE /
 * ARTIST_TABLE / GENRE_TABLE, rebuilt from scratch on every scan); album tracks are ordered "dis_id, ck_id" with
 * untagged tracks after, and an album opened from an artist or a genre lists "album = ? AND artist|genre = ?".
 * Here: a flat tag cache (/data/rs2lib.tsv, never on a card) + an in-memory index rebuilt after each scan.
 * Albums are keyed by album + folder ("CD1" / "Disc 2" style subfolders count as their parent). Album artist tags
 * can't be the key: on a real card one album carried 11 different ALBUMARTIST values (per-track features). Stock
 * keys by album name only, which merges every "Greatest Hits". Shown artist: the album's most frequent album artist
 * (else artist) - the Artists list is these.
 * ponytail: tags via libavformat headers only (no stream probing); DFF: dff_tags (decode.c), no demuxer for it. */
#include "library.h"
#include "decode.h"
#include "hw.h"
#include <ctype.h>
#include <dirent.h>
#include <fcntl.h>
#include <libavformat/avformat.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define MAXT 50000                       /* tracks kept (64 MB device); further files are left out */

/* strings: one arena per library, names interned (an album's 20 tracks share one album, artist, genre, folder
   key), paths and titles copied; freed in one go. 20 000 tracks were 16 MB as separate strdup()s on a 64-bit host
   (per-allocation overhead, every name repeated, and a rescan holds three libraries' worth: shown, cache, new). */
typedef struct blk { struct blk *next; size_t used, cap; char d[]; } blk;
typedef struct { blk *b; const char **h; size_t hn, hcap; } pool;

static const char *pcopy(pool *p, const char *s) {   /* a copy in the arena */
    size_t n = strlen(s) + 1;
    if (!p->b || p->b->used + n > p->b->cap) {
        size_t cap = n > 65536 ? n : 65536;
        blk *b = malloc(sizeof *b + cap);
        if (!b) return "";
        b->next = p->b; b->used = 0; b->cap = cap; p->b = b;
    }
    char *r = p->b->d + p->b->used;
    memcpy(r, s, n);
    p->b->used += n;
    return r;
}

static size_t phash(const char *s) {
    size_t h = 2166136261u;
    for (; *s; s++) h = (h ^ (unsigned char)*s) * 16777619u;
    return h;
}

static const char *pstr(pool *p, const char *s) {    /* interned: equal strings are one copy */
    if (!s[0]) return "";
    if (p->hn * 2 >= p->hcap) {                     /* grow at half full */
        size_t cap = p->hcap ? p->hcap * 2 : 1024;
        const char **h = calloc(cap, sizeof *h);
        if (!h) return pcopy(p, s);
        for (size_t i = 0; i < p->hcap; i++)
            if (p->h[i]) {
                size_t k = phash(p->h[i]) & (cap - 1);
                while (h[k]) k = (k + 1) & (cap - 1);
                h[k] = p->h[i];
            }
        free(p->h); p->h = h; p->hcap = cap;
    }
    size_t k = phash(s) & (p->hcap - 1);
    for (; p->h[k]; k = (k + 1) & (p->hcap - 1)) if (!strcmp(p->h[k], s)) return p->h[k];
    p->hn++;
    return p->h[k] = pcopy(p, s);
}

static pool *pool_new(void) { return calloc(1, sizeof(pool)); }
static void pool_free(pool *p) {
    if (!p) return;
    for (blk *b = p->b, *n; b; b = n) { n = b->next; free(b); }
    free(p->h); free(p);
}

typedef struct { lib_track *t; int n, cap; pool *p; } vec;

static void vpush(vec *v, lib_track x) {           /* out of memory: the track is left out */
    if (v->n == v->cap) {
        lib_track *g = realloc(v->t, sizeof *v->t * (size_t)(v->cap ? v->cap * 2 : 256));
        if (!g) return;
        v->t = g; v->cap = v->cap ? v->cap * 2 : 256;
    }
    v->t[v->n++] = x;
}

static const char *clean(pool *pl, const char *s, int intern) {   /* tabs / newlines would break the cache; trim */
    if (!s) s = "";
    while (isspace((unsigned char)*s)) s++;
    char r[1024];
    snprintf(r, sizeof r, "%s", s);
    for (char *p = r; *p; p++) if (*p == '\t' || *p == '\n' || *p == '\r') *p = ' ';
    for (size_t l = strlen(r); l && r[l - 1] == ' '; l--) r[l - 1] = 0;
    return intern ? pstr(pl, r) : pcopy(pl, r);
}

/* ---------------- tags ---------------- */
static const char *meta(AVFormatContext *fc, const char *const *keys) {
    for (const char *const *k = keys; *k; k++) {
        AVDictionaryEntry *e = av_dict_get(fc->metadata, *k, NULL, 0);   /* keys match case-insensitively */
        for (unsigned s = 0; !e && s < fc->nb_streams; s++) e = av_dict_get(fc->streams[s]->metadata, *k, NULL, 0);
        if (e && e->value[0]) return e->value;
    }
    return "";
}

static void tags_read(pool *pl, lib_track *t) {
    static const char *const kt[] = {"title", NULL}, *const ka[] = {"artist", NULL}, *const kb[] = {"album", NULL},
                             *const kaa[] = {"album_artist", "albumartist", "album artist", NULL},
                             *const kg[] = {"genre", NULL}, *const kn[] = {"track", "tracknumber", NULL},
                             *const kd[] = {"disc", "discnumber", NULL};
    AVFormatContext *fc = NULL;
    dff_tag dt;
    av_log_set_level(AV_LOG_ERROR);
    size_t pl_ = strlen(t->path);
    int dff = pl_ > 4 && !strcasecmp(t->path + pl_ - 4, ".dff");   /* no DFF demuxer (a probe may take it for MP3) */
    if (!dff && avformat_open_input(&fc, t->path, NULL, NULL) >= 0) {   /* header only: no avformat_find_stream_info */
        t->title = clean(pl, meta(fc, kt), 0);
        t->artist = clean(pl, meta(fc, ka), 1);
        t->album = clean(pl, meta(fc, kb), 1);
        t->aartist = clean(pl, meta(fc, kaa), 1); t->genre = clean(pl, meta(fc, kg), 1);
        t->track = atoi(meta(fc, kn)); t->disc = atoi(meta(fc, kd));
        avformat_close_input(&fc);
    } else if (dff && !dff_tags(t->path, &dt)) {
        t->title = clean(pl, dt.title, 0); t->artist = clean(pl, dt.artist, 1); t->album = clean(pl, dt.album, 1);
        t->aartist = clean(pl, dt.aartist, 1); t->genre = clean(pl, dt.genre, 1);
        t->track = dt.track; t->disc = dt.disc;
    } else {
        t->title = t->artist = t->album = t->aartist = t->genre = "";
    }
}

static void cue_genre(const char *cue, char *out, size_t n) {   /* REM GENRE "Rock" */
    out[0] = 0;
    FILE *f = fopen(cue, "r");
    char line[512];
    while (f && fgets(line, sizeof line, f)) {
        char *s = line;
        while (isspace((unsigned char)*s)) s++;
        if (strncasecmp(s, "REM GENRE ", 10)) continue;
        s += 10;
        while (*s == ' ' || *s == '"') s++;
        s[strcspn(s, "\"\r\n")] = 0;
        snprintf(out, n, "%s", s);
        break;
    }
    if (f) fclose(f);
}

/* ---------------- scan ---------------- */
typedef struct { const lib_track **old; int nold, reads, files; } scan_t;   /* old: known tags, sorted by path */

static int cmp_path(const void *a, const void *b) {
    return strcmp(((const lib_track *)a)->path, ((const lib_track *)b)->path);
}

static int cmp_ppath(const void *a, const void *b) {
    return strcmp((*(const lib_track *const *)a)->path, (*(const lib_track *const *)b)->path);
}
static const lib_track *cached(scan_t *s, const char *path, long long size, long long mtime) {
    lib_track k = {.path = path};
    const lib_track *kp = &k, **h = s->nold ? bsearch(&kp, s->old, (size_t)s->nold, sizeof *s->old, cmp_ppath) : NULL;
    size_t l = strlen(path);   /* DFF without artist / album: cached before DFF tags were read (title = file name) */
    if (h && !(*h)->artist[0] && !(*h)->album[0] && l > 4 && !strcasecmp(path + l - 4, ".dff")) return NULL;
    return h && (*h)->size == size && (*h)->mtime == mtime ? *h : NULL;
}

static lib_track dup_tags(pool *p, const lib_track *h) {   /* into another library's strings */
    lib_track t = {.path = pcopy(p, h->path), .title = pcopy(p, h->title), .artist = pstr(p, h->artist),
                   .album = pstr(p, h->album), .aartist = pstr(p, h->aartist), .genre = pstr(p, h->genre),
                   .size = h->size, .mtime = h->mtime, .track = h->track, .disc = h->disc};
    return t;
}

typedef struct { char *nm; unsigned char ty; } dent;
static int cmp_dent(const void *a, const void *b) { return strcmp(((const dent *)a)->nm, ((const dent *)b)->nm); }

static void walk(scan_t *s, const char *dir, int depth, vec *out, volatile int *progress) {
    DIR *d = depth < 16 ? opendir(dir) : NULL;      /* read-only: opendir / stat / open for reading only */
    if (!d) return;
    dent *names = NULL;
    int n = 0, cap = 0;
    struct dirent *x;
    while ((x = readdir(d))) {                       /* out of memory: the folder's names so far */
        if (x->d_name[0] == '.') continue;
        if (n == cap) {
            dent *g = realloc(names, sizeof *names * (size_t)(cap ? cap * 2 : 64));
            if (!g) break;
            names = g; cap = cap ? cap * 2 : 64;
        }
        if ((names[n].nm = strdup(x->d_name))) names[n++].ty = x->d_type;
    }
    qsort(names, (size_t)n, sizeof *names, cmp_dent);
    int dfd = dirfd(d);                              /* stat by name in this folder: no path walk per file */
    char **refd = NULL;                              /* files a cue sheet here points at: reached through the cue */
    int nref = 0;
    cue_track *ct = NULL;
    char p[1300];
    /* cue sheets first, then files and folders. Each entry is stat'ed once, and only if it can matter: the names
       (and readdir's type) rule out the rest. 20 000 files took 17 s on the device's flash, stat'ing each twice. */
    for (int pass = 0; pass < 2; pass++)
        for (int i = 0; i < n; i++) {
            if (out->n >= MAXT) break;
            const char *nm = names[i].nm;
            int cue = dec_is_cue(nm), folder = names[i].ty == DT_DIR;
            int unknown = names[i].ty == DT_UNKNOWN || names[i].ty == DT_LNK;
            if (pass == 0 ? !cue || folder : cue && !folder && !unknown) continue;
            if (!folder && !unknown && !dec_playable(nm)) continue;
            /* <card>/Android/data, /obb: phone apps' private files (a Spotify cache: 2.5 of 6.8 s of a rescan on the
               DAP's 1 TB card); Android's own media scanner leaves them out too */
            if (depth == 1 && !strcmp(dir + strlen(dir) - (strlen(dir) >= 8 ? 8 : 0), "/Android") &&
                (!strcmp(nm, "data") || !strcmp(nm, "obb"))) continue;
            snprintf(p, sizeof p, "%s/%s", dir, nm);
            struct stat sb;
            if (fstatat(dfd, nm, &sb, 0)) continue;
            if (S_ISDIR(sb.st_mode)) { if (pass) walk(s, p, depth + 1, out, progress); continue; }
            if (!dec_playable(nm) || cue != !pass) continue;
            if (pass) {
                int skip = 0;
                for (int k = 0; k < nref && !skip; k++) skip = !strcmp(refd[k], p);
                if (skip) continue;
                s->files++; (*progress)++;
                const lib_track *h = cached(s, p, sb.st_size, sb.st_mtime);
                lib_track t;
                if (h) t = dup_tags(out->p, h);
                else {
                    t = (lib_track){.path = pcopy(out->p, p), .size = sb.st_size, .mtime = sb.st_mtime};
                    tags_read(out->p, &t);
                    s->reads++;
                }
                vpush(out, t);
                continue;
            }
            if (!ct && !(ct = malloc(sizeof *ct * CUE_MAX))) continue;   /* out of memory: the sheet is left out */
            char album[256], perf[256], genre[256], tp[1400];
            int nt = cue_read(p, album, sizeof album, perf, sizeof perf, ct, CUE_MAX);
            genre[0] = 0;
            if (nt > 0 && strcasecmp(p + strlen(p) - 4, ".iso")) cue_genre(p, genre, sizeof genre);
            for (int k = 0; k < nt; k++) {
                char **g = realloc(refd, sizeof *refd * (size_t)(nref + 1));   /* out of memory: the file is */
                if (g && (g[nref] = strdup(ct[k].file))) nref++;            /* listed beside its cue too */
                if (g) refd = g;
                snprintf(tp, sizeof tp, "%s#%d", p, k + 1);
                s->files++; (*progress)++;
                lib_track t = {.path = pcopy(out->p, tp), .title = clean(out->p, ct[k].title, 0),
                               .artist = clean(out->p, ct[k].perf, 1), .album = clean(out->p, album, 1),
                               .aartist = clean(out->p, perf, 1), .genre = clean(out->p, genre, 1),
                               .size = sb.st_size, .mtime = sb.st_mtime, .track = k + 1};
                vpush(out, t);
            }
        }
    closedir(d);
    for (int i = 0; i < n; i++) free(names[i].nm);
    for (int i = 0; i < nref; i++) free(refd[i]);
    free(names); free(refd); free(ct);
}

int lib_root_present(const char *r) {           /* mounted: the mount point has something in it */
    DIR *d = opendir(r);
    struct dirent *x;
    int any = 0;
    while (d && (x = readdir(d))) if (x->d_name[0] != '.') { any = 1; break; }
    if (d) closedir(d);
    return any;
}

static int under(const char *path, const char *root) {
    size_t l = strlen(root);
    return !strncmp(path, root, l) && path[l] == '/';
}

/* ---------------- tag cache: "rs2lib 1" then path size mtime track disc title artist album aartist genre
   ---------------- */
enum { C_ALL, C_IN, C_OUT };                       /* entries of every card / of cards that are in / that are out */
static vec cache_load(const char *cache, const char *roots, int which) {
    vec v = {.p = pool_new()};
    if (!v.p) return v;                            /* out of memory: no cache */
    char r[1024], *rs[8];
    int nr = 0, in[8];
    snprintf(r, sizeof r, "%s", roots);
    char *sp;                                                      /* strtok_r: the UI thread splits roots too */
    for (char *t = strtok_r(r, ":", &sp); t && nr < 8; t = strtok_r(NULL, ":", &sp)) {
        in[nr] = lib_root_present(t);
        rs[nr++] = t;
    }
    FILE *f = fopen(cache, "r");
    if (!f) return v;
    char *line = NULL;
    size_t cap = 0;
    if (getline(&line, &cap, f) < 0 || strncmp(line, "rs2lib 1", 8)) { fclose(f); free(line); return v; }
    while (getline(&line, &cap, f) > 0) {
        line[strcspn(line, "\n")] = 0;
        char *fld[10];
        int k = 0;
        for (char *p = line; k < 10; k++) {
            fld[k] = p;
            char *tab = strchr(p, '\t');
            if (!tab) { k++; break; }
            *tab = 0;
            p = tab + 1;
        }
        if (k != 10 || fld[0][0] != '/') continue;
        if (which != C_ALL) {                       /* each card looked at once, above */
            int on = 0;
            for (int j = 0; j < nr && !on; j++) on = in[j] && under(fld[0], rs[j]);
            if (on != (which == C_IN)) continue;
        }
        lib_track t = {.path = pcopy(v.p, fld[0]), .size = atoll(fld[1]), .mtime = atoll(fld[2]), .track = atoi(fld[3]),
                       .disc = atoi(fld[4]), .title = pcopy(v.p, fld[5]), .artist = pstr(v.p, fld[6]),
                       .album = pstr(v.p, fld[7]), .aartist = pstr(v.p, fld[8]), .genre = pstr(v.p, fld[9])};
        vpush(&v, t);
    }
    free(line);
    fclose(f);
    if (v.n) qsort(v.t, (size_t)v.n, sizeof *v.t, cmp_path);   /* qsort(NULL, 0): undefined */
    return v;
}

static void cache_save(const char *cache, const vec *a, const vec *b) {   /* atomic: tmp + rename */
    char tmp[600];
    snprintf(tmp, sizeof tmp, "%s.tmp", cache);
    FILE *f = fopen(tmp, "w");
    if (!f) return;
    fprintf(f, "rs2lib 1\n");
    for (int pass = 0; pass < 2; pass++) {
        const vec *v = pass ? b : a;
        for (int i = 0; v && i < v->n; i++) {
            const lib_track *t = &v->t[i];
            fprintf(f, "%s\t%lld\t%lld\t%d\t%d\t%s\t%s\t%s\t%s\t%s\n", t->path, t->size, t->mtime, t->track, t->disc,
                    t->title, t->artist, t->album, t->aartist, t->genre);
        }
    }
    if (fclose(f) == 0) rename(tmp, cache); else remove(tmp);
}

/* ---------------- collation ---------------- */
/* hanzi file under their toneless pinyin, a space after each syllable (张学友 = "zhang xue you ", among the Z's);
   ASCII case-folded; anything else by its bytes. Equal exactly when strcasecmp says so (the tie-break), so uniq /
   find keep working. ponytail: one reading per hanzi (pypinyin's first: 曾 = ceng, not the surname zeng) */
#include "pinyin.h"
typedef struct { const unsigned char *s; const char *py; } ckey;
static int ck_next(ckey *k) {                      /* next key byte, 0 at the end */
    if (k->py) { if (*k->py) return (unsigned char)*k->py++; k->py = NULL; return ' '; }
    const unsigned char *s = k->s;
    if (!*s) return 0;
    if (*s >= 0xE4 && *s <= 0xE9 && (s[1] & 0xC0) == 0x80 && (s[2] & 0xC0) == 0x80) {
        unsigned c = (unsigned)(s[0] & 15) << 12 | (unsigned)(s[1] & 63) << 6 | (s[2] & 63);
        if (c >= 0x4E00 && c < 0xA000 && py_of[c - 0x4E00]) {
            k->s += 3;
            k->py = py_syl[py_of[c - 0x4E00]];
            return (unsigned char)*k->py++;
        }
    }
    k->s++;
    return *s < 128 ? tolower(*s) : *s;
}
static __thread long n_cmp;                        /* string comparisons, this thread (lib_cli: the index's cost) */
int lib_collate(const char *a, const char *b) {
    n_cmp++;
    ckey x = {(const unsigned char *)a, NULL}, y = {(const unsigned char *)b, NULL};
    for (;;) {
        int p = ck_next(&x), q = ck_next(&y);
        if (p != q) return p - q;
        if (!p) return strcasecmp(a, b);
    }
}
int lib_initial(const char *s) {
    ckey k = {(const unsigned char *)s, NULL};
    int c = ck_next(&k);
    return c >= 'a' && c <= 'z' ? c - 32 : '#';
}

/* ---------------- index ---------------- */
/* "Chapter 2" before "Chapter 10", no case */
static int cmp_natural(const char *a, size_t la, const char *b, size_t lb) {
    size_t i = 0, j = 0;
    while (i < la && j < lb) {
        if (isdigit((unsigned char)a[i]) && isdigit((unsigned char)b[j])) {   /* numbers by value */
            while (i < la && a[i] == '0') i++;
            while (j < lb && b[j] == '0') j++;
            size_t ni = i, nj = j;
            while (ni < la && isdigit((unsigned char)a[ni])) ni++;
            while (nj < lb && isdigit((unsigned char)b[nj])) nj++;
            if (ni - i != nj - j) return ni - i < nj - j ? -1 : 1;
            int c = strncmp(a + i, b + j, ni - i);
            if (c) return c;
            i = ni; j = nj;
            continue;
        }
        int c = tolower((unsigned char)a[i]) - tolower((unsigned char)b[j]);
        if (c) return c;
        i++; j++;
    }
    return (i < la) - (j < lb);
}
static int cmp_folder(const char *a, const char *b) {   /* the folders of two paths ("x.cue#3": the cue's) */
    const char *ea = strrchr(a, '/'), *eb = strrchr(b, '/');
    return cmp_natural(a, ea ? (size_t)(ea - a) : 0, b, eb ? (size_t)(eb - b) : 0);
}
static int cmp_track(const void *a, const void *b) {
    const lib_track *x = a, *y = b;              /* names are pooled: one pointer, one string (no compare) */
    int c = x->dalb == y->dalb ? 0 : (n_cmp++, strcasecmp(x->dalb, y->dalb));
    if (!c) c = !x->album[0] - !y->album[0];     /* tagged before an untagged folder of that name */
    if (!c && x->gkey != y->gkey)                /* stock: folder, disc, track */
        c = (n_cmp++, cmp_natural(x->gkey, strlen(x->gkey), y->gkey, strlen(y->gkey)));
    if (!c) c = (x->disc > y->disc) - (x->disc < y->disc);
    if (!c) c = cmp_folder(x->path, y->path);    /* CFW: an album's subfolders one after another (CD1, CD2 without
                                                    disc tags interleaved track by track); stock has no folder order */
    unsigned tx = x->track > 0 ? (unsigned)x->track : ~0u, ty = y->track > 0 ? (unsigned)y->track : ~0u;
    if (!c) c = (tx > ty) - (tx < ty);
    return c ? c : strcmp(x->path, y->path);
}
static int cmp_album(const void *a, const void *b) {
    const lib_album *x = a, *y = b;
    int c = lib_collate(x->name, y->name);
    return c ? c : lib_collate(x->artist, y->artist);
}
static int cmp_song(const void *a, const void *b) {
    const lib_track *x = *(const lib_track *const *)a, *y = *(const lib_track *const *)b;
    int c = lib_collate(x->title, y->title);
    if (!c) c = lib_collate(x->artist, y->artist);
    return c ? c : strcmp(x->path, y->path);
}
static int cmp_dir(const void *a, const void *b) {   /* by the folder a track's file (or cue sheet) is in */
    const char *x = (*(const lib_track *const *)a)->path, *y = (*(const lib_track *const *)b)->path;
    const char *sx = strrchr(x, '/'), *sy = strrchr(y, '/');
    size_t nx = sx ? (size_t)(sx - x) : 0, ny = sy ? (size_t)(sy - y) : 0;
    int c = memcmp(x, y, nx < ny ? nx : ny);
    return c ? c : (nx > ny) - (nx < ny);
}
static int cmp_ci(const void *a, const void *b) {
    return lib_collate(*(const char *const *)a, *(const char *const *)b);
}

typedef struct { const char *s; int at; } nm_s;
static int cmp_nm(const void *a, const void *b) {   /* by name, then track order */
    const nm_s *x = a, *y = b;
    int c = strcasecmp(x->s, y->s);
    return c ? c : (x->at > y->at) - (x->at < y->at);
}

static int uniq(const char **v, int n) {           /* sorted case-insensitively: drop case-only duplicates */
    qsort(v, (size_t)n, sizeof *v, cmp_ci);
    int k = 0;
    for (int i = 0; i < n; i++) if (!k || strcasecmp(v[k - 1], v[i])) v[k++] = v[i];
    return k;
}
static int find(const char *const *v, int n, const char *s) {
    const char *const *h = bsearch(&s, v, (size_t)n, sizeof *v, cmp_ci);
    return h ? (int)(h - v) : -1;
}

static int disc_dir(const char *b) {               /* "CD1", "Disc 2", "disk_03" */
    int k = !strncasecmp(b, "cd", 2) ? 2 : !strncasecmp(b, "disc", 4) || !strncasecmp(b, "disk", 4) ? 4 : 0;
    if (!k) return 0;
    b += k;
    while (*b == ' ' || *b == '_' || *b == '-') b++;
    if (!isdigit((unsigned char)*b)) return 0;
    while (isdigit((unsigned char)*b)) b++;
    return !*b;
}

static const char *album_dir(pool *p, const char *path) {   /* the folder an album is keyed by */
    char k[1400];
    k[0] = 1;                                       /* never equal to an artist name */
    snprintf(k + 1, sizeof k - 1, "%s", path);
    char *sl = strrchr(k, '/');
    if (sl) *sl = 0;
    sl = strrchr(k, '/');
    if (sl && disc_dir(sl + 1)) *sl = 0;
    return pstr(p, k);
}

static const char *fmt_of(pool *p, const char *path) {   /* "FLAC"; a cue / ISO track ("x.cue#3"): "CUE" / "ISO" */
    char f[16] = "", b[1300];
    snprintf(b, sizeof b, "%s", path);
    char *h = strrchr(b, '#');
    if (h && h[1] && strspn(h + 1, "0123456789") == strlen(h + 1)) *h = 0;   /* "Song #1.flac" keeps its '#' */
    const char *sl = strrchr(b, '/'), *e = strrchr(b, '.');
    if (e && (!sl || e > sl)) snprintf(f, sizeof f, "%s", e + 1);
    for (char *q = f; *q; q++) *q = (char)toupper((unsigned char)*q);
    return pstr(p, f);
}

static void index_free(lib_t *L);
static lib_t *index_build(vec *v) {               /* takes the tracks; out of memory: NULL (the caller keeps its own) */
    lib_t *L = calloc(1, sizeof *L);
    if (!L || !v->p) { free(L); free(v->t); pool_free(v->p); return NULL; }
    L->t = v->t; L->nt = v->n; L->pool = v->p;
    pool *p = v->p;
    for (int i = 0; i < L->nt; i++) {
        lib_track *t = &L->t[i];
        if (t->album[0]) t->dalb = t->album;
        else {                                      /* untagged: the folder (or cue sheet) it is in */
            char f[1300];
            snprintf(f, sizeof f, "%s", t->path);
            char *sl = strrchr(f, '/');
            if (sl) *sl = 0;
            sl = strrchr(f, '/');
            t->dalb = pstr(p, sl ? sl + 1 : f);
        }
        t->gkey = album_dir(p, t->path);
        t->dgen = t->genre[0] ? t->genre : "Unknown genre";
        if (!t->title[0]) {                         /* untagged: the file name without its extension */
            const char *sl = strrchr(t->path, '/');
            char nm[1024];
            snprintf(nm, sizeof nm, "%s", sl ? sl + 1 : t->path);
            char *dot = strrchr(nm, '.');
            if (dot && dot != nm) *dot = 0;
            t->title = pcopy(p, nm);
        }
    }
    qsort(L->t, (size_t)L->nt, sizeof *L->t, cmp_track);
    L->al = malloc(sizeof *L->al * (size_t)(L->nt + 1));
    L->ar = malloc(sizeof *L->ar * (size_t)(L->nt + 1));
    L->ge = malloc(sizeof *L->ge * (size_t)(L->nt + 1));
    L->aa = malloc(sizeof *L->aa * (size_t)(L->nt + 1));
    L->fm = malloc(sizeof *L->fm * (size_t)(L->nt + 1));
    nm_s *nm = malloc(sizeof *nm * (size_t)(L->nt + 1));
    if (!L->al || !L->ar || !L->ge || !L->aa || !L->fm || !nm) { free(nm); index_free(L); return NULL; }
    for (int i = 0; i < L->nt; i++) {
        lib_track *t = &L->t[i];
        const lib_track *f = L->nal ? &L->t[L->al[L->nal - 1].first] : NULL;
        if (!f || strcasecmp(f->dalb, t->dalb) ||
            (!t->album[0] && strcasecmp(f->gkey, t->gkey)))
            L->al[L->nal++] = (lib_album){t->dalb, NULL, 0, i, 0, 0};
        L->al[L->nal - 1].n++;
        t->dfmt = fmt_of(p, t->path);             /* an album's tracks share these (pooled): each run once, not */
        if (!L->nge || L->ge[L->nge - 1] != t->dgen) L->ge[L->nge++] = t->dgen;      /* 10000 sorted by uniq */
        if (t->aartist[0] && (!L->naa || L->aa[L->naa - 1] != t->aartist)) L->aa[L->naa++] = t->aartist;
        if (!L->nfm || L->fm[L->nfm - 1] != t->dfmt) L->fm[L->nfm++] = t->dfmt;
    }
    for (int a = 0; a < L->nal; a++) {              /* shown artist; the Artists list is these */
        lib_album *al = &L->al[a];
        int k = 0, best = 0, bi = 0;                /* most frequent album artist, else artist (first on a tie) */
        for (int i = al->first; i < al->first + al->n; i++) {
            const char *x = L->t[i].aartist[0] ? L->t[i].aartist : L->t[i].artist;
            if (x[0]) nm[k++] = (nm_s){x, i};
        }
        qsort(nm, (size_t)k, sizeof *nm, cmp_nm);   /* n log n: a 20000-file folder is one album too */
        for (int i = 0, j; i < k; i = j) {          /* runs of one name, each starting at its first track */
            for (j = i; j < k && !strcasecmp(nm[j].s, nm[i].s); j++) {}
            if (j - i > best || (j - i == best && nm[i].at < bi)) { best = j - i; bi = nm[i].at; al->artist = nm[i].s; }
        }
        if (!al->artist) al->artist = "Unknown artist";
        L->ar[L->nar++] = al->artist;
    }
    free(nm);
    L->nar = uniq(L->ar, L->nar);
    L->nge = uniq(L->ge, L->nge);
    L->naa = uniq(L->aa, L->naa);
    L->nfm = uniq(L->fm, L->nfm);
    for (int i = 0; i < L->nt; i++) {               /* the track before had the same (pooled) name: its index */
        const lib_track *q = i ? &L->t[i - 1] : NULL, *t = &L->t[i];
        L->t[i].aa = !t->aartist[0] ? -1 : q && q->aartist == t->aartist ? q->aa : find(L->aa, L->naa, t->aartist);
        L->t[i].fm = q && q->dfmt == t->dfmt ? q->fm : find(L->fm, L->nfm, t->dfmt);
    }
    qsort(L->al, (size_t)L->nal, sizeof *L->al, cmp_album);
    for (int a = 0; a < L->nal; a++) {
        lib_album *al = &L->al[a];
        al->art = find(L->ar, L->nar, al->artist);
        for (int i = al->first; i < al->first + al->n; i++) {
            L->t[i].alb = a; L->t[i].art = al->art;
            L->t[i].gen = i > al->first && L->t[i - 1].dgen == L->t[i].dgen ? L->t[i - 1].gen
                                                                             : find(L->ge, L->nge, L->t[i].dgen);
        }
    }
    const lib_track **by = malloc(sizeof *by * (size_t)(L->nt + 1));
    if (by) {                                       /* folders holding more than one album */
        for (int i = 0; i < L->nt; i++) by[i] = &L->t[i];
        qsort(by, (size_t)L->nt, sizeof *by, cmp_dir);
        for (int i = 0, j; i < L->nt; i = j) {
            int mixed = 0;
            for (j = i + 1; j < L->nt && !cmp_dir(&by[i], &by[j]); j++) mixed |= by[j]->alb != by[i]->alb;
            if (mixed)
                for (int k = i; k < j; k++)
                    if (L->al[by[k]->alb].first == by[k] - L->t) L->al[by[k]->alb].shared = 1;
        }
    }
    L->song = malloc(sizeof *L->song * (size_t)(L->nt + 1));
    if (by && L->song) {
        for (int i = 0; i < L->nt; i++) by[i] = &L->t[i];
        qsort(by, (size_t)L->nt, sizeof *by, cmp_song);
        for (int i = 0; i < L->nt; i++) L->song[i] = (int)(by[i] - L->t);
    } else { free(L->song); L->song = NULL; }
    free(by);
    return L;
}

static void index_free(lib_t *L) {
    if (!L) return;
    pool_free(L->pool);
    free(L->t); free(L->al); free(L->ar); free(L->ge); free(L->aa); free(L->fm); free(L->song); free(L);
}

int lib_genre_in(const lib_t *L, int album, int genre) {
    const lib_album *a = &L->al[album];
    for (int i = a->first; i < a->first + a->n; i++) if (L->t[i].gen == genre) return 1;
    return 0;
}

/* scan every present root; returns the new library, writes the cache (keeps entries of cards not present).
   Known tags come from `have` (the library on screen: the cache's entries for these cards) rather than a second
   copy read from the cache: a rescan holds two libraries, not three. */
static lib_t *scan(const char *roots, const char *cache, volatile int *progress, int *files, int *reads,
                   const lib_t *have) {
    vec all = {0}, out = {.p = pool_new()}, keep = cache_load(cache, roots, C_OUT);
    if (!out.p || !keep.p) { pool_free(out.p); pool_free(keep.p); free(keep.t); return NULL; }   /* out of memory */
    char r[1024];
    snprintf(r, sizeof r, "%s", roots);
    char *rs[8];
    int nr = 0;
    char *sp;
    for (char *t = strtok_r(r, ":", &sp); t && nr < 8; t = strtok_r(NULL, ":", &sp)) rs[nr++] = t;
    if (!have) all = cache_load(cache, roots, C_IN);   /* tests (--libscan): nothing on screen */
    /* a card that is in now but was out when `have` was built (late mount, re-seat): its tags from the cache */
    else {
        char back[1024] = "";
        for (int j = 0; j < nr; j++) {
            if (!lib_root_present(rs[j])) continue;
            int any = 0;
            for (int i = 0; i < have->nt && !any; i++) any = under(have->t[i].path, rs[j]);
            if (!any) snprintf(back + strlen(back), sizeof back - strlen(back), "%s%s", back[0] ? ":" : "", rs[j]);
        }
        if (back[0]) all = cache_load(cache, back, C_IN);
    }
    int nh = have ? have->nt : 0, n = nh + all.n;
    scan_t s = {.old = malloc(sizeof *s.old * (size_t)(n + 1)), .nold = n};
    if (!s.old) s.nold = 0;                        /* out of memory: no cached tags, every file is read again */
    else {
        for (int i = 0; i < nh; i++) s.old[i] = &have->t[i];
        for (int i = 0; i < all.n; i++) s.old[nh + i] = &all.t[i];
        qsort(s.old, (size_t)n, sizeof *s.old, cmp_ppath);
    }
    for (int i = 0; i < nr; i++) if (lib_root_present(rs[i])) walk(&s, rs[i], 0, &out, progress);
    cache_save(cache, &out, &keep);                /* a card that is out keeps its tags for when it is back */
    pool_free(keep.p); pool_free(all.p);
    free(keep.t); free(all.t); free(s.old);
    if (files) *files = s.files;
    if (reads) *reads = s.reads;
    return index_build(&out);
}

/* ---------------- state shared with the UI ---------------- */
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static lib_t *cur, *pending, empty;
static volatile int busy, progress, s_tid, s_lost;   /* s_tid: the scan thread (hw_thread_gone); s_lost: the kernel
                                                      ended one, a rescan would likely die at the same file and leak
                                                      again (its memory and open folders): none until a restart */
static char s_roots[1024], s_cache[600];
static const lib_t *s_have;                        /* the shown library, read by the scan: lib_poll frees it only
                                                      after this scan is in, and no scan starts while one waits */

const lib_t *lib_get(void) { return cur ? cur : &empty; }

void lib_init(const char *roots, const char *cache) {   /* only cards that are in now */
    vec v = cache_load(cache, roots, C_IN);
    index_free(cur);
    cur = index_build(&v);
}

static void *scan_thread(void *u) {
    (void)u;
    s_tid = hw_tid();
    pthread_setname_np(pthread_self(), "rs2-scan");
    setpriority(PRIO_PROCESS, (id_t)syscall(SYS_gettid), 10);   /* below playback and the UI */
    lib_t *L = scan(s_roots, s_cache, &progress, NULL, NULL, s_have);
    pthread_mutex_lock(&mu);
    index_free(pending);
    pending = L;
    busy = s_tid = 0;
    pthread_mutex_unlock(&mu);
    return NULL;
}

int lib_scan_start(const char *roots, const char *cache) {
    pthread_mutex_lock(&mu);
    int wait = busy || pending || s_lost;          /* a finished scan not adopted yet: lib_poll first */
    pthread_mutex_unlock(&mu);
    if (wait) return 0;
    s_have = cur;
    snprintf(s_roots, sizeof s_roots, "%s", roots);
    snprintf(s_cache, sizeof s_cache, "%s", cache);
    busy = 1; progress = 0;
    pthread_t th;
    if (pthread_create(&th, NULL, scan_thread, NULL)) { busy = 0; return 0; }
    pthread_detach(th);
    return 1;
}

int lib_scanned(void) {                            /* a scan the kernel ended: the shown library stays */
    pthread_mutex_lock(&mu);                       /* the scan clears s_tid under mu before it exits: a normal end */
    if (busy && hw_thread_gone(s_tid, "library scan")) { busy = s_tid = 0; s_lost = 1; }   /* never looks gone */
    pthread_mutex_unlock(&mu);
    return busy ? progress : -1;
}
int lib_scan_lost(void) { return s_lost; }

int lib_poll(void) {
    pthread_mutex_lock(&mu);
    lib_t *p = pending;
    pending = NULL;
    pthread_mutex_unlock(&mu);
    if (!p) return 0;
    index_free(cur);
    cur = p;
    return 1;
}

int lib_cli(const char *roots, const char *cache) {
    int files = 0, reads = 0;
    volatile int pr = 0;
    lib_t *L = scan(roots, cache, &pr, &files, &reads, NULL);
    fprintf(stderr, "scan files=%d read=%d cmp=%ld\n", files, reads, n_cmp);
    if (!L) { fprintf(stderr, "scan: out of memory\n"); return 1; }
    for (int a = 0; a < L->nal; a++) {
        const lib_album *al = &L->al[a];
        printf("album\t%s\t%s\t%d\t%s\n", al->name, al->artist, al->n, al->shared ? "shared" : "own");
        for (int i = al->first; i < al->first + al->n; i++) {
            const lib_track *t = &L->t[i];
            printf("track\t%d\t%d\t%s\t%s\t%s\t%s\n", t->disc, t->track, t->title, t->artist, t->dgen, t->path);
        }
    }
    for (int i = 0; i < L->nar; i++) printf("artist\t%s\n", L->ar[i]);
    for (int i = 0; i < L->nge; i++) printf("genre\t%s\n", L->ge[i]);
    for (int i = 0; i < L->naa; i++) printf("albumartist\t%s\n", L->aa[i]);
    for (int i = 0; i < L->nfm; i++) printf("format\t%s\n", L->fm[i]);
    index_free(L);
    return 0;
}
