/* album art: see cover.h. JPEG through ffmpeg's mjpeg decoder at reduced resolution (lowres 1/2..1/8, so a
 * 3000x3000 embedded cover decodes at ~375-750 px), PNG (and any JPEG ffmpeg rejects) through stb_image; then a
 * center crop and a box filter. Folder thumbnails are cached in <root>/.rs2art or /data/rs2art (cache_dir),
 v2-<fnv64(dir)>-<mtime>-<size>.565, * (empty file = folder has no art). */
#define _GNU_SOURCE
#include "cover.h"
#include "hw.h"
#include <dirent.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <sys/syscall.h>
#include <unistd.h>
#include <libavformat/avformat.h>
#include <libavcodec/avcodec.h>
#include <libavutil/pixdesc.h>
#define STB_IMAGE_IMPLEMENTATION
#define STBI_ONLY_JPEG
#define STBI_ONLY_PNG
#define STBI_NO_STDIO
#include "stb_image.h"
#include "zlib.h"

/* stb decodes whole images, so it only gets images up to ~2.6 MP (64 MB RAM). Bigger PNGs are read row by row
   (png_rows); JPEGs go through ffmpeg at 1/2..1/8 scale and only hit the cap above ~166 MP. */
#define MAX_PIXELS 2600000
/* the image file itself sits in RAM while it decodes: a 20 MB folder.jpg (5680x5592) took the player past the
   unit's 56 MB and the kernel killed it. Bigger files are skipped (the folder falls back to the first track's
   embedded art), and ffmpeg gets the buffer by reference, not a second copy. */
#define MAX_FILE (10 << 20)
static void keep(void *op, uint8_t *d) { (void)op; (void)d; }   /* the buffer stays the caller's */

/* the JPEG's frame header (SOFn): its marker (0xC2, 0xC6, 0xCA, 0xCE: progressive) and component count; 0: none */
static int jpeg_sof(const unsigned char *b, int len, int *nf) {
    for (int i = 2; i + 9 < len && b[i] == 0xFF;) {
        int m = b[i + 1];
        if (m == 0xFF) { i++; continue; }
        if (m >= 0xC0 && m <= 0xCF && m != 0xC4 && m != 0xC8 && m != 0xCC) { *nf = b[i + 9]; return m; }
        i += 2 + (b[i + 2] << 8 | b[i + 3]);
    }
    return 0;
}

/* JPEG -> RGB888 at the smallest lowres scale still >= size on the short side */
static unsigned char *jpeg_ff(const unsigned char *img, int len, int size, int *w, int *h) {
    int iw, ih, n, lr = 0;
    if (len < 4 || img[0] != 0xFF || img[1] != 0xD8 || !stbi_info_from_memory(img, len, &iw, &ih, &n)) return NULL;
    /* progressive: ffmpeg (and stb) keep every coefficient of the whole image, lowres or not, ~2 bytes a pixel per
       component: a 3000 px progressive cover took the player from 7 to 38 MB and the kernel killed it (2026-11-18,
       a crash into stock at every boot). Over the cap: no picture from it (the folder: its track's embedded art) */
    int nf = 0, sof = jpeg_sof(img, len, &nf);
    if ((sof & 3) == 2 && (long)iw * ih > MAX_PIXELS) {
        fprintf(stderr, "rs2player: cover: progressive %dx%d, too big to decode: skipped\n", iw, ih);
        return NULL;
    }
    int side = iw < ih ? iw : ih;
    while (lr < 3 && (side >> (lr + 1)) >= size) lr++;
    if ((long)(iw >> lr) * (ih >> lr) > MAX_PIXELS) return NULL;
    const AVCodec *c = avcodec_find_decoder(AV_CODEC_ID_MJPEG);
    AVCodecContext *cx = c ? avcodec_alloc_context3(c) : NULL;
    AVPacket *pk = av_packet_alloc();
    AVFrame *f = av_frame_alloc();
    unsigned char *rgb = NULL;
    if (!cx || !pk || !f ||
        !(pk->buf = av_buffer_create((uint8_t *)img, len + AV_INPUT_BUFFER_PADDING_SIZE, keep, NULL, 0)))
        goto out;
    pk->data = (uint8_t *)img; pk->size = len;          /* the buffer has the padding ffmpeg reads past the end */
    cx->lowres = lr;
    if (avcodec_open2(cx, c, NULL) < 0 || avcodec_send_packet(cx, pk) < 0 || avcodec_receive_frame(cx, f) < 0) goto out;
    const AVPixFmtDescriptor *d = av_pix_fmt_desc_get(f->format);
    /* YUV (3 planes, 4 with alpha: YCCK after ffmpeg's conversion), gray, or planar GBR(A): Adobe CMYK, which
       ffmpeg turns into RGB itself. Anything else (16-bit, packed, palette) -> stb below. */
    int gray = d && d->nb_components == 1, gbr = d && (d->flags & AV_PIX_FMT_FLAG_RGB);
    if (!d || d->comp[0].depth != 8 || (d->flags & AV_PIX_FMT_FLAG_PAL) ||
        (!gray && !(d->flags & AV_PIX_FMT_FLAG_PLANAR)) ||
        (!gray && d->nb_components != 3 && d->nb_components != 4) || !(rgb = malloc((size_t)f->width * f->height * 3)))
        goto out;
    *w = f->width; *h = f->height;
    for (int y = 0; y < f->height; y++)                   /* full-range BT.601, as JFIF */
        for (int x = 0; x < f->width; x++) {
            int Y = f->data[0][y * f->linesize[0] + x];
            unsigned char *o = rgb + ((size_t)y * f->width + x) * 3;
            if (gray) { o[0] = o[1] = o[2] = (unsigned char)Y; continue; }
            if (gbr) {
                o[0] = f->data[2][y * f->linesize[2] + x];
                o[1] = (unsigned char)Y;
                o[2] = f->data[1][y * f->linesize[1] + x];
                continue;
            }
            int cy = y >> d->log2_chroma_h, cxp = x >> d->log2_chroma_w;
            int U = f->data[1][cy * f->linesize[1] + cxp] - 128, V = f->data[2][cy * f->linesize[2] + cxp] - 128;
            int r = Y + (91881 * V >> 16), g = Y - ((22554 * U + 46802 * V) >> 16), b = Y + (116130 * U >> 16);
            o[0] = (unsigned char)(r < 0 ? 0 : r > 255 ? 255 : r);
            o[1] = (unsigned char)(g < 0 ? 0 : g > 255 ? 255 : g);
            o[2] = (unsigned char)(b < 0 ? 0 : b > 255 ? 255 : b);
        }
out:
    av_frame_free(&f);
    av_packet_free(&pk);
    avcodec_free_context(&cx);
    return rgb;
}

/* a PNG too big for stb: inflate it row by row (zlib), unfilter, and box-filter the centred square straight down
   to size x size RGB888 (the same crop and filter as to565, in one pass). Memory: two rows + the result, whatever
   the PNG's size. Every bit depth of gray / RGB / palette / gray+alpha / RGBA, not interlaced (-> NULL). Alpha is
   dropped, as stb's 3-channel load does. */
static uint32_t be32(const unsigned char *p) { return (uint32_t)p[0] << 24 | p[1] << 16 | p[2] << 8 | p[3]; }
static unsigned char *png_rows(const unsigned char *b, int len, int size, int *ow, int *oh) {
    if (len < 45 || size < 1 || memcmp(b, "\x89PNG\r\n\x1a\n", 8) || memcmp(b + 12, "IHDR", 4)) return NULL;
    uint32_t w = be32(b + 16), h = be32(b + 20);
    int bd = b[24], ct = b[25], ch = ct == 0 ? 1 : ct == 2 ? 3 : ct == 3 ? 1 : ct == 4 ? 2 : ct == 6 ? 4 : 0;
    int lowbd = (ct == 0 || ct == 3) && (bd == 1 || bd == 2 || bd == 4);   /* packed: several pixels a byte */
    if (!ch || b[28] || !w || !h || w > 30000 || h > 30000 || !(lowbd || bd == 8 || (bd == 16 && ct != 3))) return NULL;
    int bpp = lowbd ? 1 : ch * bd / 8, st = bd / 8, mx = (1 << bd) - 1;  /* bpp: the filters' byte step */
    size_t stride = lowbd ? ((size_t)w * bd + 7) / 8 : (size_t)w * bpp;
    long side = w < h ? w : h, x0 = ((long)w - side) / 2, y0 = ((long)h - side) / 2;
    unsigned char pal[768] = {0}, *row = malloc(stride + 1), *prev = calloc(stride + 1, 1),
                  *out = malloc((size_t)size * size * 3);
    uint32_t *acc = calloc((size_t)size * 4, sizeof *acc);   /* r g b count per output column */
    z_stream z = {0};
    int ok = row && prev && out && acc && inflateInit(&z) == Z_OK, zinit = ok, done = 0;
    long yr = 0;                                              /* source row */
    size_t got = 0;
    for (long off = 8; ok && !done && off + 12 <= len;) {
        uint32_t n = be32(b + off);
        const unsigned char *t = b + off + 4, *d = t + 4;
        if (n > (uint32_t)(len - off - 12) || !memcmp(t, "IEND", 4)) break;
        if (!memcmp(t, "PLTE", 4)) memcpy(pal, d, n < sizeof pal ? n : sizeof pal);
        if (!memcmp(t, "IDAT", 4)) {
            z.next_in = (unsigned char *)d; z.avail_in = n;
            while (ok && !done && z.avail_in) {
                z.next_out = row + got; z.avail_out = (uInt)(stride + 1 - got);
                int r = inflate(&z, Z_NO_FLUSH);
                if (r != Z_OK && r != Z_STREAM_END && r != Z_BUF_ERROR) { ok = 0; break; }
                got = stride + 1 - z.avail_out;
                if (got == stride + 1) {                     /* a whole row: unfilter against the previous one */
                    unsigned char *c = row + 1, *u = prev + 1;
                    for (size_t i = 0; i < stride; i++) {
                        int a = i >= (size_t)bpp ? c[i - bpp] : 0, bu = u[i], cu = i >= (size_t)bpp ? u[i - bpp] : 0;
                        switch (row[0]) {
                        case 0: break;
                        case 1: c[i] += a; break;
                        case 2: c[i] += bu; break;
                        case 3: c[i] += (a + bu) / 2; break;
                        case 4: { int pp = a + bu - cu, pa = abs(pp - a), pb = abs(pp - bu), pc = abs(pp - cu);
                                  c[i] += pa <= pb && pa <= pc ? a : pb <= pc ? bu : cu; break; }
                        default: ok = 0;
                        }
                    }
                    if (ok && yr >= y0 && yr < y0 + side) {
                        long oy = (yr - y0) * size / side;
                        for (long x = 0; x < side; x++) {     /* 16-bit: the high byte of each sample */
                            const unsigned char *s = c + (lowbd ? 0 : (size_t)(x + x0) * bpp);   /* packed: by bit */
                            int rr, gg, bb, v;
                            if (lowbd) {
                                size_t bit = (size_t)(x + x0) * bd;
                                v = c[bit / 8] >> (8 - bd - (int)(bit % 8)) & mx;
                                if (ct == 0) v = v * 255 / mx;
                            } else v = s[0];
                            if (ct == 3) { rr = pal[v * 3]; gg = pal[v * 3 + 1]; bb = pal[v * 3 + 2]; }
                            else if (ch <= 2) rr = gg = bb = v;
                            else { rr = s[0]; gg = s[st]; bb = s[2 * st]; }
                            uint32_t *a4 = acc + (size_t)(x * size / side) * 4;
                            a4[0] += (uint32_t)rr; a4[1] += (uint32_t)gg; a4[2] += (uint32_t)bb; a4[3]++;
                        }
                        /* last row of output row oy */
                        if (yr + 1 == y0 + side || (yr + 1 - y0) * size / side != oy) {
                            unsigned char *o = out + (size_t)oy * size * 3;
                            for (int i = 0; i < size; i++) {
                                uint32_t *a4 = acc + (size_t)i * 4, cn = a4[3] ? a4[3] : 1;
                                o[i * 3] = (unsigned char)(a4[0] / cn); o[i * 3 + 1] = (unsigned char)(a4[1] / cn);
                                o[i * 3 + 2] = (unsigned char)(a4[2] / cn);
                                a4[0] = a4[1] = a4[2] = a4[3] = 0;
                            }
                            done = yr + 1 == y0 + side;
                        }
                    }
                    yr++;
                    unsigned char *sw = prev; prev = row; row = sw;
                    got = 0;
                }
                if (r == Z_STREAM_END) break;
            }
        }
        off += 12 + (long)n;
    }
    if (zinit) inflateEnd(&z);
    free(row); free(prev); free(acc);
    if (!ok || !done) { free(out); return NULL; }
    *ow = *oh = size;
    return out;
}

static unsigned char *slurp(const char *p, int *len) {
    FILE *f = fopen(p, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    unsigned char *b = n > 0 && n <= MAX_FILE ? calloc(1, (size_t)n + AV_INPUT_BUFFER_PADDING_SIZE) : NULL;
    if (b && fread(b, 1, (size_t)n, f) != (size_t)n) { free(b); b = NULL; }
    fclose(f);
    *len = (int)n;
    return b;
}

static unsigned char *embedded(const char *path, int *len) {
    AVFormatContext *fc = NULL;
    if (avformat_open_input(&fc, path, NULL, NULL) < 0) return NULL;
    unsigned char *r = NULL;
    for (unsigned i = 0; i < fc->nb_streams && !r; i++) {
        AVStream *s = fc->streams[i];
        if ((s->disposition & AV_DISPOSITION_ATTACHED_PIC) && s->attached_pic.size > 0 &&
            s->attached_pic.size <= MAX_FILE &&
            (r = calloc(1, (size_t)s->attached_pic.size + AV_INPUT_BUFFER_PADDING_SIZE))) {
            memcpy(r, s->attached_pic.data, (size_t)s->attached_pic.size);
            *len = s->attached_pic.size;
        }
    }
    avformat_close_input(&fc);
    return r;
}

/* decode, center-crop to ow:oh, box-filter to ow x oh RGB565 */
static uint16_t *to565wh(const unsigned char *img, int len, int ow, int oh) {
    int w, h, n, size = ow > oh ? ow : oh;
    unsigned char *px = jpeg_ff(img, len, size, &w, &h);
    if (!px && stbi_info_from_memory(img, len, &w, &h, &n))
        px = (long)w * h > MAX_PIXELS ? png_rows(img, len, size, &w, &h)
                                      : stbi_load_from_memory(img, len, &w, &h, &n, 3);
    if (!px) return NULL;
    int cw = w, ch = h;                                   /* the largest ow:oh part, centred */
    if ((long)w * oh > (long)h * ow) cw = (int)((long)h * ow / oh); else ch = (int)((long)w * oh / ow);
    if (cw < 1) cw = 1;
    if (ch < 1) ch = 1;
    int x0 = (w - cw) / 2, y0 = (h - ch) / 2;
    uint16_t *out = malloc((size_t)ow * oh * 2);
    for (int oy = 0; out && oy < oh; oy++) {
        int ya = y0 + oy * ch / oh, yb = y0 + (oy + 1) * ch / oh;
        if (yb <= ya) yb = ya + 1;
        for (int ox = 0; ox < ow; ox++) {
            int xa = x0 + ox * cw / ow, xb = x0 + (ox + 1) * cw / ow;
            if (xb <= xa) xb = xa + 1;
            unsigned r = 0, g = 0, b = 0, c = 0;
            for (int y = ya; y < yb; y++)
                for (const unsigned char *p = px + ((size_t)y * w + xa) * 3, *e = p + (xb - xa) * 3;
                     p < e; p += 3, c++) {
                    r += p[0]; g += p[1]; b += p[2];
                }
            r /= c; g /= c; b /= c;
            out[oy * ow + ox] = (uint16_t)((r >> 3) << 11 | (g >> 2) << 5 | b >> 3);
        }
    }
    free(px);   /* stbi_image_free is free() */
    return out;
}
static uint16_t *to565(const unsigned char *img, int len, int size) { return to565wh(img, len, size, size); }

/* jpg/jpeg/png only (0 = not art): cover > folder > front > album > any other image > back/cd/inlay scans */
static int rank(const char *name) {
    const char *dot = strrchr(name, '.');
    if (name[0] == '.' || !dot || (strcasecmp(dot, ".jpg") && strcasecmp(dot, ".jpeg") && strcasecmp(dot, ".png")))
        return 0;
    static const char *const good[] = {"cover", "folder", "front", "album"};
    static const char *const bad[] = {"back", "cd", "disc", "inlay", "booklet", "tray", "inside"};
    for (int i = 0; i < 4; i++)
        if (strcasestr(name, good[i])) return 6 - i;
    for (int i = 0; i < 7; i++)
        if (strcasestr(name, bad[i])) return 1;
    return 2;
}

/* a 4-component (CMYK / YCCK) JPEG: a print file. Without its ICC profile the RGB we make of it is only roughly
   right (RTJ4's folder image came out a brighter magenta than the album), so the folder's embedded art wins */
static int jpeg_cmyk(const unsigned char *b, int len) { int nf = 0; return jpeg_sof(b, len, &nf) && nf == 4; }

static uint16_t *embedded565(const char *path, int size) {   /* a file's own picture, scaled; NULL: none */
    int len;
    unsigned char *b = embedded(path, &len);
    uint16_t *r = b ? to565(b, len, size) : NULL;
    free(b);
    return r;
}

/* folder art; first_audio (if not NULL) receives the first audio file seen, for an embedded fallback */
static uint16_t *from_dir(const char *dir, int size, char *first_audio, size_t fa) {
    DIR *d = opendir(dir);
    if (!d) return NULL;
    char best[600] = "";
    int br = 0;
    struct dirent *x;
    while ((x = readdir(d))) {
        int r = rank(x->d_name);
        const char *bn = strrchr(best, '/');               /* same rank: alphabetically first (pic01 before pic02) */
        if (r > br || (r && r == br && bn && strcasecmp(x->d_name, bn + 1) < 0)) {
            br = r;
            snprintf(best, sizeof best, "%s/%s", dir, x->d_name);
        }
        const char *dot = strrchr(x->d_name, '.');
        char ext[16];
        if (first_audio && !first_audio[0] && x->d_name[0] != '.' && dot && strlen(dot) < 10 &&
            (snprintf(ext, sizeof ext, "%s.", dot),
             strcasestr(".flac.mp3.m4a.ape.wv.dsf.ogg.opus.wma.aiff.aif.wav.tta.", ext)))
            snprintf(first_audio, fa, "%s/%s", dir, x->d_name);
    }
    closedir(d);
    if (!br) return NULL;
    int len;
    unsigned char *b = slurp(best, &len);
    if (b && first_audio && first_audio[0] && jpeg_cmyk(b, len)) {
        uint16_t *r = embedded565(first_audio, size);
        if (r) { free(b); return r; }
    }
    uint16_t *r = b ? to565(b, len, size) : NULL;
    free(b);
    return r;
}

uint16_t *cover_load(const char *src, int is_dir, int size) {
    char path[600], dir[600], audio[600] = "";
    snprintf(path, sizeof path, "%s", src);
    char *hash = strrchr(path, '#');                      /* "x.cue#N": the sheet has no picture of its own */
    int cue = hash && strstr(path, ".cue#");
    if (cue) *hash = 0;
    if (is_dir == 1) {
        uint16_t *r = from_dir(path, size, audio, sizeof audio);
        if (r || !audio[0]) return r;
        snprintf(path, sizeof path, "%s", audio);         /* no image file: the first track's embedded art */
    } else {
        uint16_t *r = cue ? NULL : embedded565(path, size);
        if (r || is_dir == 2) return r;                   /* 2: the file's own picture only */
        snprintf(dir, sizeof dir, "%s", path);
        char *s = strrchr(dir, '/');
        if (!s) return NULL;
        *s = 0;
        return from_dir(dir, size, NULL, 0);
    }
    return embedded565(path, size);
}

/* the cache is bounded. A folder on a card (a music root) keeps its covers on that card, <root>/.rs2art: grid covers
   are ~75 KB each and /data (36 MB) held ~109 of them, so scrolling a bigger library kept evicting and re-decoding.
   /data/rs2art (8 MB) is for everything else, a card mounted read-only included. A hit touches the file, so its
   mtime is its last use; past the cap the least recently used go until it is at 3/4. RS2_ART_MAX overrides (tests).
   A read-only card's own <root>/.rs2art is still read (rd): its covers were made while it was writable, and the name
   (folder path + the folder's mtime) still matches; only what it lacks is decoded into /data (2026-12-04: the card
   went ro with all 379 grid covers on it, and /data's 8 MB held 110: scrolling decoded the rest again and again,
   60-1540 ms each, and wrote each to the flash). RS2_ART_RO (tests) takes every root as read-only. */
#define ART_MAX (8L << 20)
#define CARD_MAX (256L << 20)                             /* ~3400 grid covers */
static char roots[1024];
void cover_roots(const char *r) { snprintf(roots, sizeof roots, "%s", r ? r : ""); }
static long cache_dir(const char *dir, char *out, size_t n, char *rd, size_t rn) {   /* -> the cap */
    const char *e = getenv("RS2_ART_MAX");
    rd[0] = 0;
    for (const char *p = roots; *p;) {
        const char *q = strchr(p, ':');
        int l = q ? (int)(q - p) : (int)strlen(p);
        char r[600];
        snprintf(r, sizeof r, "%.*s", l, p);
        if (l && !strncmp(dir, r, (size_t)l) && dir[l] == '/') {
            /* read-only card */
            if (getenv("RS2_ART_RO") || access(r, W_OK)) { snprintf(rd, rn, "%s/.rs2art", r); break; }
            snprintf(out, n, "%s/.rs2art", r);
            return e ? atol(e) : CARD_MAX;
        }
        if (!q) break;
        p = q + 1;
    }
    snprintf(out, n, "%s", hw_path("/data/rs2art"));
    return e ? atol(e) : ART_MAX;
}
static struct { char d[600]; long bytes; } csize[4];     /* each cache's size; -1: not counted yet */
typedef struct { time_t t; long sz; char n[96]; } cfile;
static int cfile_cmp(const void *a, const void *b) {
    time_t x = ((const cfile *)a)->t, y = ((const cfile *)b)->t;
    return x < y ? -1 : x > y;
}
static long *csz(const char *cdir) {                     /* that cache's byte count, -1 = not counted yet */
    int k = 0;
    while (k < 4 && csize[k].d[0] && strcmp(csize[k].d, cdir)) k++;
    if (k == 4) k = 0, csize[0].d[0] = 0;                 /* ponytail: 4 caches (3 roots + /data); a 5th recounts */
    if (!csize[k].d[0]) { snprintf(csize[k].d, sizeof csize[k].d, "%s", cdir); csize[k].bytes = -1; }
    return &csize[k].bytes;
}
static void cache_trim(const char *cdir, long added, long max) {
    long *art_bytes = csz(cdir);
    if (*art_bytes >= 0 && (*art_bytes += added) <= max) return;
    DIR *d = opendir(cdir);
    if (!d) return;
    cfile *v = NULL;
    int n = 0, cap = 0;
    long total = 0;
    char p[700];
    for (struct dirent *x; (x = readdir(d));) {
        struct stat sb;
        if (x->d_name[0] == '.' || strlen(x->d_name) >= sizeof v->n) continue;
        snprintf(p, sizeof p, "%s/%s", cdir, x->d_name);
        if (stat(p, &sb) || !S_ISREG(sb.st_mode)) continue;
        if (n == cap) {                                   /* out of memory: trim among the files listed so far */
            cfile *g = realloc(v, sizeof *v * (size_t)(cap ? cap * 2 : 256));
            if (!g) break;
            v = g; cap = cap ? cap * 2 : 256;
        }
        v[n].t = sb.st_mtime; v[n].sz = (long)sb.st_blocks * 512;   /* what it takes on the card (see last_blk) */
        snprintf(v[n++].n, sizeof v->n, "%s", x->d_name);
        total += v[n - 1].sz;
    }
    closedir(d);
    if (total > max && v) {
        qsort(v, (size_t)n, sizeof *v, cfile_cmp);
        for (int i = 0; i < n && total > max / 4 * 3; i++) {
            snprintf(p, sizeof p, "%s/%s", cdir, v[i].n);
            if (!unlink(p)) total -= v[i].sz;
        }
    }
    free(v);
    *art_bytes = total;
}

/* the cap counts allocated blocks, not bytes: the 1 TB card's exFAT has 512 KB clusters, so a 77 KB cover takes 512 KB
   (297 covers: 22.8 MB of data, 149 MB on the card). Bytes let a 256 MB cap grow to ~1.7 GB. */
static long last_blk;                                     /* what the last cover written took */
/* The last thumbnails shown, in RAM: scrolling back to a row costs a memcpy, not a 75 KB card read. Worker thread
   only (no lock). LRU by byte budget (RS2_ART_RAM overrides, 0 = off); a folder with no art is kept too (n = 0). */
#define RAM_MAX (4L << 20)                                /* ~40 grid covers; the unit has ~32 MB free */
#define RAM_N 64
static struct { char k[64]; uint16_t *px; size_t n; unsigned t; } ram[RAM_N];
static unsigned ram_t;
static long ram_bytes;
static int st[4];                                         /* RAM hits, card / flash reads, decodes, cache writes */
void cover_stats(int v[4]) { memcpy(v, st, sizeof st); }
static long ram_max(void) { const char *e = getenv("RS2_ART_RAM"); return e ? atol(e) : RAM_MAX; }
static int ram_get(const char *k, uint16_t **out) {
    for (int i = 0; i < RAM_N; i++)
        if (ram[i].t && !strcmp(ram[i].k, k)) {
            ram[i].t = ++ram_t;
            *out = ram[i].n && (*out = malloc(ram[i].n)) ? memcpy(*out, ram[i].px, ram[i].n) : NULL;
            return !ram[i].n || *out;
        }
    return 0;
}
static void ram_put(const char *k, const uint16_t *px, size_t n) {
    long max = ram_max();
    if (max <= 0 || (long)n > max || strlen(k) >= sizeof ram->k) return;
    int at = -1;
    for (;;) {                                            /* a free slot and room for n bytes: drop the oldest */
        int old = -1;
        at = -1;
        for (int i = 0; i < RAM_N; i++) {
            if (!ram[i].t) { if (at < 0) at = i; continue; }
            if (old < 0 || ram[i].t < ram[old].t) old = i;
        }
        if (at >= 0 && ram_bytes + (long)n <= max) break;
        if (old < 0) return;
        free(ram[old].px); ram_bytes -= (long)ram[old].n; ram[old].t = 0;
    }
    uint16_t *c = n ? malloc(n) : NULL;
    if (n && !c) return;
    if (c) memcpy(c, px, n);
    snprintf(ram[at].k, sizeof ram->k, "%s", k);
    ram[at].px = c; ram[at].n = n; ram[at].t = ++ram_t;
    ram_bytes += (long)n;
}

/* row thumbnails: cached per folder, keyed by path and the folder's mtime. want = 0 (prefetch): only fill the cache,
   and only while it has room: past the cap a prefetch would evict covers just shown and churn the flash (a read-only
   card's covers go to /data, 8 MB for ~100 covers, and a library is longer than that) */
static uint16_t *load_cached(const char *dir, int size, int want) {
    struct stat sb;
    if (stat(dir, &sb)) return NULL;
    uint64_t h = 1469598103934665603ull;
    for (const char *p = dir; *p; p++) h = (h ^ (unsigned char)*p) * 1099511628211ull;
    char cdir[600], cf[700], rd[600], rf[700] = "";
    long max = cache_dir(dir, cdir, sizeof cdir, rd, sizeof rd);
    snprintf(cf, sizeof cf, "%s/v2-%016llx-%lld-%d.565", cdir, (unsigned long long)h, (long long)sb.st_mtime, size);
    const char *key = strrchr(cf, '/') + 1;
    if (rd[0]) snprintf(rf, sizeof rf, "%s/%s", rd, key);   /* the read-only card's copy */
    size_t n = (size_t)size * size * 2;
    uint16_t *px;
    if (want && ram_get(key, &px)) { st[0]++; return px; }
    if (!want) {
        if (!access(cf, F_OK) || (rf[0] && !access(rf, F_OK))) return NULL;
        long *b = csz(cdir);
        if (*b < 0) cache_trim(cdir, 0, max);             /* count it once */
        if (*b >= 0 && *b + (last_blk > (long)n ? last_blk : (long)n) > max) return NULL;
    }
    FILE *f = rf[0] ? fopen(rf, "rb") : NULL;
    if (!f) f = fopen(cf, "rb");
    if (f) {
        px = malloc(n);
        size_t got = px ? fread(px, 1, n, f) : 0;
        struct stat fs;
        /* last used, for the LRU trim: ponytail: to the day, so a hit is not a write on the card each time */
        if (!fstat(fileno(f), &fs) && time(NULL) - fs.st_mtime > 86400) utimes(cf, NULL);
        fclose(f);
        st[1]++;
        if (got == n) { ram_put(key, px, n); return px; }
        free(px);
        if (got == 0) { ram_put(key, NULL, 0); return NULL; }   /* cached "no art" */
    }
    px = cover_load(dir, S_ISDIR(sb.st_mode) ? 1 : 2, size);   /* a file: its embedded picture, nothing else */
    st[2]++;
    mkdir(cdir, 0755);
    char tmp[720];
    snprintf(tmp, sizeof tmp, "%s.tmp", cf);
    if ((f = fopen(tmp, "wb"))) {
        if (px) fwrite(px, 1, n, f);
        struct stat ws;
        if (fclose(f) == 0 && !rename(tmp, cf)) {
            st[3]++;
            long blk = stat(cf, &ws) ? (px ? (long)n : 0) : (long)ws.st_blocks * 512;
            if (px) last_blk = blk;
            cache_trim(cdir, blk, max);
        }
    }
    if (!want) { free(px); return NULL; }
    ram_put(key, px, px ? n : 0);
    return px;
}

/* ---------------- background worker ---------------- */
typedef struct job { struct job *next; int slot, is_dir, size, gen; uintptr_t tag; uint16_t *px; char src[600]; } job;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static job *now_job, *rows, *rows_tail, *done, *done_tail;
static int started, gen;
static volatile int wtid;                                /* the worker's id (hw_thread_gone) */
static pthread_t wt;                                      /* joined once the kernel has ended it: frees its stack */
static job *cur;                                          /* the job it is on */
static char **pf;                                         /* prefetch: folders whose covers go to the cache when idle */
static int pf_n, pf_i, pf_size;

static void *worker(void *arg) {
    (void)arg;
    wtid = hw_tid();
    pthread_setname_np(pthread_self(), "rs2-cover");     /* its name in /proc (task comm) on the device */
    setpriority(PRIO_PROCESS, (id_t)syscall(SYS_gettid), 10);   /* never compete with the audio thread */
    for (;;) {
        pthread_mutex_lock(&mu);
        while (!now_job && !rows && pf_i >= pf_n) pthread_cond_wait(&cv, &mu);
        if (!now_job && !rows) {                          /* idle: the next folder of the prefetch list */
            char d[600];
            int sz = pf_size;
            snprintf(d, sizeof d, "%s", pf[pf_i++]);
            pthread_mutex_unlock(&mu);
            load_cached(d, sz, 0);
            continue;
        }
        job *j = cur = now_job ? now_job : rows;
        if (j == now_job) now_job = NULL;
        else if (!(rows = rows->next)) rows_tail = NULL;
        pthread_mutex_unlock(&mu);
        j->px = j->slot ? load_cached(j->src, j->size, 1) : cover_load(j->src, j->is_dir, j->size);
        j->next = NULL;
        pthread_mutex_lock(&mu);
        if (done_tail) done_tail->next = j; else done = j;
        done_tail = j;
        cur = NULL;
        pthread_mutex_unlock(&mu);
    }
    return NULL;
}
static void start(void) {                                 /* mu held */
    if (!started) started = !pthread_create(&wt, NULL, worker, NULL);
}

void cover_request(int slot, const char *src, int is_dir, int size, uintptr_t tag) {
    job *j = calloc(1, sizeof *j);
    if (!j) return;
    j->slot = slot; j->is_dir = is_dir; j->size = size; j->tag = tag;
    snprintf(j->src, sizeof j->src, "%s", src);
    pthread_mutex_lock(&mu);
    start();
    j->gen = gen;
    if (!slot) { free(now_job); now_job = j; }
    else { if (rows_tail) rows_tail->next = j; else rows = j; rows_tail = j; }
    pthread_cond_signal(&cv);
    pthread_mutex_unlock(&mu);
}

void cover_prefetch(const char *const *dirs, int n, int size) {
    pthread_mutex_lock(&mu);
    for (int i = 0; i < pf_n; i++) free(pf[i]);
    free(pf);
    pf = n > 0 ? malloc(sizeof *pf * (size_t)n) : NULL;
    pf_n = pf_i = 0; pf_size = size;
    for (int i = 0; pf && i < n; i++) if ((pf[pf_n] = strdup(dirs[i]))) pf_n++;
    start();
    pthread_cond_signal(&cv);
    pthread_mutex_unlock(&mu);
}

void cover_cancel_rows(void) {
    pthread_mutex_lock(&mu);
    while (rows) { job *n = rows->next; free(rows); rows = n; }
    rows_tail = NULL;
    gen++;                                                /* a row job already running is dropped in cover_poll */
    pthread_mutex_unlock(&mu);
}

void cover_prune_rows(int (*keep_row)(uintptr_t tag)) {
    pthread_mutex_lock(&mu);
    job **pp = &rows;
    rows_tail = NULL;
    while (*pp) {
        job *j = *pp;
        if (!keep_row(j->tag)) { *pp = j->next; free(j); continue; }
        rows_tail = j; pp = &j->next;
    }
    pthread_mutex_unlock(&mu);
}

int cover_poll(int *slot, uintptr_t *tag, uint16_t **px, int *size) {
    if (started && hw_thread_gone(wtid, "cover worker")) {   /* its job comes back as "no art"; the queue goes on */
        /* gone: the kernel has cleared its id, so this returns at once */
        pthread_join(wt, NULL);
        pthread_mutex_lock(&mu);
        started = wtid = 0;
        if (cur) {
            cur->px = NULL;
            cur->next = NULL;
            if (done_tail) done_tail->next = cur; else done = cur;
            done_tail = cur;
        }
        cur = NULL;
        if (now_job || rows || pf_i < pf_n) start();
        pthread_mutex_unlock(&mu);
    }
    for (;;) {
        pthread_mutex_lock(&mu);
        job *j = done;
        if (j && !(done = j->next)) done_tail = NULL;
        int stale = j && j->slot && j->gen != gen;
        pthread_mutex_unlock(&mu);
        if (!j) return 0;
        if (stale) { free(j->px); free(j); continue; }
        *slot = j->slot; *tag = j->tag; *px = j->px; *size = j->size;
        free(j);
        return 1;
    }
}

/* ponytail: a PNG over MAX_PIXELS comes from png_rows already cropped square, so a tall target crops it again to
   its middle; give png_rows a w x h crop if such pictures matter */
uint16_t *cover_picture(const char *path, int w, int h) {
    int len;
    unsigned char *b = slurp(path, &len);
    uint16_t *r = b ? to565wh(b, len, w, h) : NULL;
    free(b);
    return r;
}
