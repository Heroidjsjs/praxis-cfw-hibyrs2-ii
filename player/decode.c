#define DR_FLAC_IMPLEMENTATION
#include "dr_flac.h"
#define DR_WAV_IMPLEMENTATION
#include "dr_wav.h"
#define DR_MP3_IMPLEMENTATION
#include "dr_mp3.h"
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>

#include "decode.h"
#include <ctype.h>
#include <dirent.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

static const char *ext(const char *p) {
    const char *d = strrchr(p, '.'), *s = strrchr(p, '/');
    return d && (!s || d > s) ? d : "";
}

static const char *const DR_EXT[] = {".flac", ".wav", ".aif", ".aiff", ".mp3", NULL};
static const char *const FF_EXT[] = {".ape", ".m4a", ".aac", ".wma", ".ogg", ".oga", ".opus", ".wv", ".tta", ".mka",
                                     NULL};
static int in(const char *e, const char *const *l) { for (; *l; l++) if (!strcasecmp(e, *l)) return 1; return 0; }

int dec_is_cue(const char *n) {
    size_t l = strlen(n);
    return l > 4 && (!strcasecmp(n + l - 4, ".cue") || !strcasecmp(n + l - 4, ".iso"));
}

int dec_playable(const char *name) {
    const char *e = ext(name);
    return name[0] != '.' && (in(e, DR_EXT) || in(e, FF_EXT) || !strcasecmp(e, ".dsf") || !strcasecmp(e, ".dff") ||
                              !strcasecmp(e, ".iso") || !strcasecmp(e, ".cue"));
}

static void cpy(char *dst, const char *src, size_t n) { snprintf(dst, n, "%s", src ? src : ""); }

/* ---------------- dr_libs ---------------- */
typedef struct { drflac *f; drwav w; drmp3 m; int32_t tmp[DEC_CHUNK * 8]; int16_t s16[DEC_CHUNK * 8]; } dr_t;

static void tag(const char *c, unsigned len, const char *key, char *dst) {
    size_t k = strlen(key);
    if (len > k && !strncasecmp(c, key, k)) {
        size_t n = len - k > 255 ? 255 : len - k;
        memcpy(dst, c + k, n);
        dst[n] = 0;
    }
}

static void dec_rg_tag(dec_t *d, const char *key, const char *val) {
    static const char *const k[4] = {"REPLAYGAIN_TRACK_GAIN", "REPLAYGAIN_TRACK_PEAK", "REPLAYGAIN_ALBUM_GAIN",
                                     "REPLAYGAIN_ALBUM_PEAK"};
    for (int i = 0; i < 4; i++) {
        if (strcasecmp(key, k[i])) continue;
        char *e;
        double v = strtod(val, &e);                   /* "-6.35 dB" / "0.988" */
        if (e == val || v != v || v < -60 || v > 60 || (i & 1 && v <= 0)) return;
        d->rg[i] = (float)v; d->rg_has[i] = 1;
    }
}

static void on_meta(void *ud, drflac_metadata *m) {
    dec_t *d = ud;
    if (m->type != DRFLAC_METADATA_BLOCK_TYPE_VORBIS_COMMENT) return;
    drflac_vorbis_comment_iterator it;
    drflac_init_vorbis_comment_iterator(&it, m->data.vorbis_comment.commentCount, m->data.vorbis_comment.pComments);
    drflac_uint32 len;
    const char *c;
    while ((c = drflac_next_vorbis_comment(&it, &len))) {
        tag(c, len, "TITLE=", d->title);
        tag(c, len, "ARTIST=", d->artist);
        tag(c, len, "ALBUM=", d->album);
        const char *eq = memchr(c, '=', len);
        if (eq && (!strncasecmp(c, "LYRICS=", 7) || !strncasecmp(c, "UNSYNCEDLYRICS=", 15)) && !d->lyrics[0])
            snprintf(d->lyrics, sizeof d->lyrics, "%.*s", (int)(len - (eq - c) - 1), eq + 1);
        if (eq && eq - c < 40 && len < 120) {
            char k[40], v[90];
            snprintf(k, sizeof k, "%.*s", (int)(eq - c), c);
            snprintf(v, sizeof v, "%.*s", (int)(len - (eq - c) - 1), eq + 1);
            dec_rg_tag(d, k, v);
        }
    }
}

static int dr_open(dec_t *d, const char *path) {
    dr_t *x = calloc(1, sizeof *x);
    if (!x) return -1;                                 /* out of memory */
    const char *e = ext(path);
    d->h = x;
    if (!strcasecmp(e, ".flac")) {
        if (!(x->f = drflac_open_file_with_metadata(path, on_meta, d, NULL))) return -1;
        d->kind = K_FLAC; d->rate = x->f->sampleRate; d->ch = x->f->channels; d->bits = x->f->bitsPerSample;
        d->total = x->f->totalPCMFrameCount; strcpy(d->codec, "FLAC");
    } else if (!strcasecmp(e, ".mp3")) {
        if (!drmp3_init_file(&x->m, path, NULL)) return -1;
        d->kind = K_MP3; d->rate = x->m.sampleRate; d->ch = x->m.channels; d->bits = 0;
        d->total = drmp3_get_pcm_frame_count(&x->m); strcpy(d->codec, "MP3");
        drmp3_seek_to_pcm_frame(&x->m, 0);
    } else {                                     /* .wav .aif .aiff: dr_wav detects the container */
        if (!drwav_init_file(&x->w, path, NULL)) return -1;
        d->kind = K_WAV; d->rate = x->w.sampleRate; d->ch = x->w.channels; d->bits = x->w.bitsPerSample;
        d->total = x->w.totalPCMFrameCount;
        strcpy(d->codec, x->w.container == drwav_container_aiff ? "AIFF" : "WAV");
    }
    return 0;
}

static unsigned dr_read(dec_t *d, unsigned frames, int32_t *out) {
    dr_t *x = d->h;
    uint64_t n = 0;
    if (d->kind == K_FLAC) n = drflac_read_pcm_frames_s32(x->f, frames, x->tmp);
    if (d->kind == K_WAV) n = drwav_read_pcm_frames_s32(&x->w, frames, x->tmp);
    if (d->kind == K_MP3) {
        n = drmp3_read_pcm_frames_s16(&x->m, frames, x->s16);
        for (uint64_t i = 0; i < n * d->ch; i++) x->tmp[i] = (int32_t)((uint32_t)(uint16_t)x->s16[i] << 16);
    }
    for (uint64_t i = 0; i < n; i++) {
        out[2 * i] = x->tmp[i * d->ch];
        out[2 * i + 1] = x->tmp[i * d->ch + (d->ch > 1)];   /* mono -> both; >2ch: first two */
    }
    return (unsigned)n;
}

/* ---------------- ffmpeg ---------------- */
typedef struct {
    AVFormatContext *fc; AVCodecContext *cc; AVPacket *pkt; AVFrame *fr;
    int si, eof;
    int64_t target;                  /* sample-accurate seek: drop decoded frames before this sample */
    int32_t *buf; unsigned cap, n, off;   /* one decoded frame, stereo (WavPack frames can be ~1 s) */
} ff_t;

static int32_t f2s(double v) {
    v *= 2147483648.0;
    return v >= 2147483647.0 ? INT32_MAX : v <= -2147483648.0 ? INT32_MIN : (int32_t)lrint(v);
}

static int32_t ff_sample(const AVFrame *f, int ch, int i) {   /* integer formats stay exact (left-justified) */
    int fmt = av_get_packed_sample_fmt(f->format), planar = av_sample_fmt_is_planar(f->format);
    int nch = f->ch_layout.nb_channels;
    const uint8_t *p = planar ? f->extended_data[ch] : f->extended_data[0];
    int k = planar ? i : i * nch + ch;
    switch (fmt) {
    case AV_SAMPLE_FMT_U8: return (int32_t)((uint32_t)(p[k] ^ 0x80) << 24);
    case AV_SAMPLE_FMT_S16: return (int32_t)((uint32_t)(uint16_t)((const int16_t *)p)[k] << 16);
    case AV_SAMPLE_FMT_S32: return ((const int32_t *)p)[k];
    case AV_SAMPLE_FMT_S64: return (int32_t)(((const int64_t *)p)[k] >> 32);
    case AV_SAMPLE_FMT_FLT: return f2s(((const float *)p)[k]);
    case AV_SAMPLE_FMT_DBL: return f2s(((const double *)p)[k]);
    default: return 0;
    }
}

static int ff_open(dec_t *d, const char *path) {
    ff_t *x = calloc(1, sizeof *x);
    if (!x) return -1;
    d->h = x; d->kind = K_FF;
    av_log_set_level(AV_LOG_ERROR);
    if (avformat_open_input(&x->fc, path, NULL, NULL) < 0) return -1;
    if (avformat_find_stream_info(x->fc, NULL) < 0) return -1;
    const AVCodec *c = NULL;
    x->si = av_find_best_stream(x->fc, AVMEDIA_TYPE_AUDIO, -1, -1, &c, 0);
    if (x->si < 0 || !c) return -1;
    AVStream *st = x->fc->streams[x->si];
    if (!(x->cc = avcodec_alloc_context3(c)) || avcodec_parameters_to_context(x->cc, st->codecpar) < 0 ||
        avcodec_open2(x->cc, c, NULL) < 0)
        return -1;
    x->pkt = av_packet_alloc(); x->fr = av_frame_alloc();
    if (!x->pkt || !x->fr) return -1;              /* out of memory: no decoder (the caller's close frees) */
    d->rate = (unsigned)x->cc->sample_rate; d->ch = (unsigned)x->cc->ch_layout.nb_channels;
    int fmt = av_get_packed_sample_fmt(x->cc->sample_fmt);
    int coded = st->codecpar->bits_per_coded_sample;   /* WavPack: raw 0, coded 24 */
    d->bits = x->cc->bits_per_raw_sample ? (unsigned)x->cc->bits_per_raw_sample
              : fmt == AV_SAMPLE_FMT_FLT || fmt == AV_SAMPLE_FMT_DBL ? 0
              : coded > 0 && coded <= 32 ? (unsigned)coded : (unsigned)av_get_bytes_per_sample(fmt) * 8;
    if (st->duration != AV_NOPTS_VALUE)
        d->total = (uint64_t)av_rescale_q(st->duration, st->time_base, (AVRational){1, (int)d->rate});
    else if (x->fc->duration != AV_NOPTS_VALUE)
        d->total = (uint64_t)av_rescale(x->fc->duration, d->rate, AV_TIME_BASE);
    snprintf(d->codec, sizeof d->codec, "%s", c->name);
    for (char *s = d->codec; *s; s++) *s = (char)toupper((unsigned char)*s);
    const char *k[3] = {"title", "artist", "album"};
    char *dst[3] = {d->title, d->artist, d->album};
    for (int i = 0; i < 3; i++) {
        AVDictionaryEntry *t = av_dict_get(x->fc->metadata, k[i], NULL, 0);
        if (!t) t = av_dict_get(st->metadata, k[i], NULL, 0);
        if (t) cpy(dst[i], t->value, 256);
    }
    for (int m = 0; m < 2; m++) {
        AVDictionary *md = m ? st->metadata : x->fc->metadata;
        for (AVDictionaryEntry *t = NULL; (t = av_dict_get(md, "REPLAYGAIN_", t, AV_DICT_IGNORE_SUFFIX));)
            dec_rg_tag(d, t->key, t->value);
        static const char *const ly[2] = {"lyrics", "UNSYNCEDLYRICS"};   /* ID3 USLT -> "lyrics-eng" */
        for (int j = 0; j < 2 && !d->lyrics[0]; j++) {
            AVDictionaryEntry *t = av_dict_get(md, ly[j], NULL, AV_DICT_IGNORE_SUFFIX);
            if (t) snprintf(d->lyrics, sizeof d->lyrics, "%s", t->value);
        }
    }
    x->target = -1;
    return 0;
}

static int ff_fill(dec_t *d) {   /* decode the next frame into x->buf; 0 at end */
    ff_t *x = d->h;
    for (;;) {
        int r = avcodec_receive_frame(x->cc, x->fr);
        if (r == AVERROR(EAGAIN)) {
            if (x->eof) return 0;
            r = av_read_frame(x->fc, x->pkt);
            if (r < 0) { x->eof = 1; avcodec_send_packet(x->cc, NULL); continue; }
            if (x->pkt->stream_index == x->si) avcodec_send_packet(x->cc, x->pkt);   /* bad packet: skipped */
            av_packet_unref(x->pkt);
            continue;
        }
        if (r < 0) return 0;
        unsigned nb = (unsigned)x->fr->nb_samples, skip = 0;
        if (nb > x->cap) {                             /* out of memory: the old buffer stays, the stream ends */
            void *nbuf = realloc(x->buf, (size_t)nb * 8);
            if (!nbuf) return 0;
            x->buf = nbuf; x->cap = nb;
        }
        if (x->target >= 0) {
            int64_t ts = x->fr->best_effort_timestamp;
            if (ts != AV_NOPTS_VALUE) {
                AVStream *st = x->fc->streams[x->si];
                int64_t at = av_rescale_q(ts, st->time_base, (AVRational){1, (int)d->rate});
                if (at + nb <= x->target) { av_frame_unref(x->fr); continue; }
                if (at < x->target) skip = (unsigned)(x->target - at);
            }
            x->target = -1;
        }
        int nch = x->fr->ch_layout.nb_channels;
        for (unsigned i = skip; i < nb; i++) {
            x->buf[2 * (i - skip)] = ff_sample(x->fr, 0, (int)i);
            x->buf[2 * (i - skip) + 1] = ff_sample(x->fr, nch > 1, (int)i);
        }
        x->n = nb - skip; x->off = 0;
        av_frame_unref(x->fr);
        if (x->n) return 1;
    }
}

static unsigned ff_read(dec_t *d, unsigned frames, int32_t *out) {
    ff_t *x = d->h;
    unsigned got = 0;
    while (got < frames) {
        if (x->off == x->n && !ff_fill(d)) break;
        unsigned k = x->n - x->off < frames - got ? x->n - x->off : frames - got;
        memcpy(out + 2 * got, x->buf + 2 * x->off, (size_t)k * 8);
        x->off += k; got += k;
    }
    return got;
}

static void ff_seek(dec_t *d, uint64_t frame) {
    ff_t *x = d->h;
    AVStream *st = x->fc->streams[x->si];
    av_seek_frame(x->fc, x->si, av_rescale_q((int64_t)frame, (AVRational){1, (int)d->rate}, st->time_base),
                  AVSEEK_FLAG_BACKWARD);
    avcodec_flush_buffers(x->cc);
    x->n = x->off = 0; x->eof = 0; x->target = (int64_t)frame;
}

/* ---------------- DSD (DSF / DFF) -> DoP ---------------- */
typedef struct {
    FILE *f;
    uint64_t data, frames, pos;      /* data offset; DoP frames (= 16 DSD bits per channel each) */
    unsigned nch, blk, lsb;          /* DSF: block size per channel, LSB-first bit order */
    int64_t loaded;                  /* DSF: block index in buf */
    uint8_t *buf;
} dsd_t;

static unsigned dop_marker;          /* alternates 0x05 / 0xFA across frames and tracks */
/* markers alternate */
static inline unsigned dop_next(void) { return dop_marker = dop_marker == 0x05 ? 0xFA : 0x05; }

static uint8_t rev8(uint8_t b) {
    b = (uint8_t)((b & 0xF0) >> 4 | (b & 0x0F) << 4);
    b = (uint8_t)((b & 0xCC) >> 2 | (b & 0x33) << 2);
    return (uint8_t)((b & 0xAA) >> 1 | (b & 0x55) << 1);
}

static uint64_t le(const uint8_t *p, int n) { uint64_t v = 0; while (n--) v = v << 8 | p[n]; return v; }
static uint64_t be(const uint8_t *p, int n) { uint64_t v = 0; for (int i = 0; i < n; i++) v = v << 8 | p[i]; return v; }

static int dsd_rate(dec_t *d, uint64_t fs) {
    if (fs % 44100 || fs / 44100 < 64) return -1;
    d->dsd = (unsigned)(fs / 44100); d->rate = (unsigned)(fs / 16); d->bits = 1;
    return 0;
}

static int dsf_open(dec_t *d, const char *path) {
    dsd_t *x = calloc(1, sizeof *x);
    if (!x) return -1;
    d->h = x; d->kind = K_DSF;
    uint8_t h[92];
    if (!(x->f = fopen(path, "rb")) || fread(h, 1, 92, x->f) != 92) return -1;
    if (memcmp(h, "DSD ", 4) || memcmp(h + 28, "fmt ", 4)) return -1;
    uint64_t fmt_len = le(h + 32, 8);
    if (fmt_len != 52 || le(h + 44, 4) != 0 || memcmp(h + 80, "data", 4)) return -1;   /* raw DSD only */
    x->nch = (unsigned)le(h + 52, 4);
    unsigned bps = (unsigned)le(h + 60, 4);
    x->blk = (unsigned)le(h + 72, 4);
    if (!x->nch || x->nch > 6 || !x->blk || x->blk % 2 || (bps != 1 && bps != 8) || dsd_rate(d, le(h + 56, 4)))
        return -1;
    x->lsb = bps == 1;
    x->frames = le(h + 64, 8) / 16;
    x->data = 92;
    x->buf = malloc((size_t)x->blk * x->nch);
    if (!x->buf) return -1;
    x->loaded = -1;
    d->ch = x->nch; d->total = x->frames;
    snprintf(d->codec, sizeof d->codec, "DSF");
    return 0;
}

static int dff_open(dec_t *d, const char *path) {
    dsd_t *x = calloc(1, sizeof *x);
    if (!x) return -1;
    d->h = x; d->kind = K_DFF;
    uint8_t h[16];
    if (!(x->f = fopen(path, "rb")) || fread(h, 1, 16, x->f) != 16 || memcmp(h, "FRM8", 4) || memcmp(h + 12, "DSD ", 4))
        return -1;
    uint64_t end = 12 + be(h + 4, 8), at = 16, fs = 0, size = 0;
    int dst = 0;
    while (at + 12 <= end) {                     /* top-level chunks; PROP holds FS / CHNL / CMPR */
        fseeko(x->f, (off_t)at, SEEK_SET);
        if (fread(h, 1, 12, x->f) != 12) break;
        uint64_t len = be(h + 4, 8);
        if (!memcmp(h, "PROP", 4)) {
            uint64_t p = at + 16, pend = at + 12 + len;
            while (p + 12 <= pend) {
                uint8_t s[18] = {0};
                fseeko(x->f, (off_t)p, SEEK_SET);
                if (fread(s, 1, 18, x->f) < 12) break;
                uint64_t sl = be(s + 4, 8);
                if (!memcmp(s, "FS  ", 4)) fs = be(s + 12, 4);
                if (!memcmp(s, "CHNL", 4)) x->nch = (unsigned)be(s + 12, 2);
                if (!memcmp(s, "CMPR", 4)) dst = memcmp(s + 12, "DSD ", 4) != 0;
                p += 12 + sl + (sl & 1);
            }
        } else if (!memcmp(h, "DSD ", 4)) {
            x->data = at + 12; size = len;
        } else if (!memcmp(h, "DST ", 4)) {
            dst = 1;
        }
        at += 12 + len + (len & 1);
    }
    if (dst) snprintf(d->codec, sizeof d->codec, "DST");
    if (dst || !x->data || !x->nch || x->nch > 6 || dsd_rate(d, fs)) return -1;   /* ponytail: no DST decoder */
    x->frames = size / x->nch / 2;
    x->buf = malloc((size_t)DEC_CHUNK * 2 * x->nch);
    if (!x->buf) return -1;
    d->ch = x->nch; d->total = x->frames;
    snprintf(d->codec, sizeof d->codec, "DFF");
    fseeko(x->f, (off_t)x->data, SEEK_SET);
    return 0;
}

static int32_t dop(uint8_t a, uint8_t b, unsigned m) {
    return (int32_t)(m << 24 | (unsigned)a << 16 | (unsigned)b << 8);
}

void dec_dop_silence(int32_t *out, unsigned frames) {   /* DSD idle (0x69) in DoP, markers continuing the stream's */
    for (unsigned i = 0; i < frames; i++) {
        unsigned m = dop_next();
        out[2 * i] = out[2 * i + 1] = dop(0x69, 0x69, m);
    }
}

static unsigned dsd_read(dec_t *d, unsigned frames, int32_t *out) {
    dsd_t *x = d->h;
    if (frames > x->frames - x->pos) frames = (unsigned)(x->frames - x->pos);
    unsigned r = x->nch > 1;
    if (d->kind == K_DFF) {
        frames = (unsigned)fread(x->buf, 2 * x->nch, frames, x->f);
        for (unsigned i = 0; i < frames; i++) {
            const uint8_t *p = x->buf + (size_t)i * 2 * x->nch;   /* c0b0 c1b0 .. c0b1 c1b1 .. */
            unsigned m = dop_next();
            out[2 * i] = dop(p[0], p[x->nch], m);
            out[2 * i + 1] = dop(p[r], p[x->nch + r], m);
        }
    } else {
        /* block / offset once per call, then stepped: a 64-bit divide per frame (a libgcc call on MIPS32) and four
           bit reversals per frame made DSF cost twice DFF's CPU at the same rate */
        static uint8_t rv[256];
        if (!rv[1]) for (int k = 0; k < 256; k++) rv[k] = rev8((uint8_t)k);
        const uint8_t *t = x->lsb ? rv : NULL;
        uint64_t byte = x->pos * 2, blk = byte / x->blk;
        unsigned o = (unsigned)(byte - blk * x->blk);
        for (unsigned i = 0; i < frames; i++, o += 2) {
            if (o >= x->blk) { o = 0; blk++; }
            if ((int64_t)blk != x->loaded) {
                fseeko(x->f, (off_t)(x->data + blk * x->blk * x->nch), SEEK_SET);
                size_t got = fread(x->buf, 1, (size_t)x->blk * x->nch, x->f);
                memset(x->buf + got, 0x69, (size_t)x->blk * x->nch - got);   /* 0x69 = DSD silence */
                x->loaded = (int64_t)blk;
            }
            const uint8_t *p = x->buf + o, *q = x->buf + r * x->blk + o;
            uint8_t a = p[0], b = p[1], c = q[0], e = q[1];
            if (t) { a = t[a]; b = t[b]; c = t[c]; e = t[e]; }
            unsigned m = dop_next();
            out[2 * i] = dop(a, b, m);
            out[2 * i + 1] = dop(c, e, m);
        }
    }
    x->pos += frames;
    return frames;
}

static void dsd_seek(dec_t *d, uint64_t frame) {
    dsd_t *x = d->h;
    x->pos = frame > x->frames ? x->frames : frame;
    if (d->kind == K_DFF) fseeko(x->f, (off_t)(x->data + x->pos * 2 * x->nch), SEEK_SET);
}

/* ---------------- SACD ISO (Scarlet Book) -> DoP ----------------
   Layout as sacd-ripper's libsacd (scarletbook.h / scarletbook_read.c): 2048-byte sectors; Master TOC "SACDMTOC" at
   sector 510 (BE u32 area_1_toc_1_start @64 = the 2-channel area, area_2_toc_1_start @72 = multichannel; locale 0's
   character set @138), "SACDText" at 511 (album title / artist positions @16 / @18). Area TOC "TWOCHTOC" /
   "MULCHTOC": sample_frequency @20 (4 = 64 x 44.1 kHz), frame_format @21 & 15 (0 DST, 2 / 3 plain DSD), channel_count
   @32, track_count @69, size (sectors) @10; its later sectors hold "SACDTRL1" (BE u32 track_start_lsn[255] then
   track_length_lsn[255]), "SACDTRL2" (start[255] then duration[255], 4 bytes each: min, sec, frame (1/75 s), flags)
   and "SACDTTxt" (BE u16 track_text_position[], from the sector start: item count, 3 bytes, then per item: type
   (1 = title, 2 = performer), 1 byte, a NUL-terminated string, NUL padding).
   Audio sectors: header byte (dst_encoded bit 0, frame_info_count bits 2-4, packet_info_count bits 5-7), packet infos
   (2 bytes: frame_start bit 7, data_type bits 3-5 (2 audio, 3 supplementary, 7 padding), 11-bit length), frame infos
   (3 bytes m:s:f, 4 with DST), then the packets. A DSD frame is 1/75 s = 4704 bytes a channel, byte-interleaved,
   MSB first (DFF order). A track = its frames with a time code in [start, start + duration).
   The 2-channel area is used (the multichannel one only when there is none: its first two channels). ponytail: DST
   areas are refused (no DST decoder, as for DST DFF); text in charsets other than ASCII / ISO 8859-1 is skipped. */
#define SACD_SEC 2048
#define SACD_FRAME 4704
typedef struct {
    FILE *f;
    unsigned nch, cur_tc;                /* channels; time code of the frame being assembled */
    uint32_t lsn, lsn0, end;             /* next sector, the track's first sector, its end */
    uint32_t t0, t1;                     /* the track's time codes [t0, t1) */
    uint8_t *frame, sec[SACD_SEC];
    unsigned fill, have, at;             /* bytes in the frame being assembled; a complete frame ready; read pos */
    int started;
    uint64_t pos, frames;                /* DoP frames */
} iso_t;

static uint32_t be32(const uint8_t *p) { return (uint32_t)be(p, 4); }
static int iso_sector(FILE *f, uint32_t lsn, uint8_t *b) {
    return fseeko(f, (off_t)lsn * SACD_SEC, SEEK_SET) || fread(b, 1, SACD_SEC, f) != SACD_SEC ? -1 : 0;
}
static void latin1(char *dst, size_t n, const char *src, int cs) {   /* ISO 646 / 8859-1 -> UTF-8; else nothing */
    size_t o = 0;
    dst[0] = 0;
    if (cs != 0 && cs != 1 && cs != 2 && cs != 7) return;
    for (; *src && o + 3 < n; src++) {
        unsigned char c = (unsigned char)*src;
        if (c < 0x20) c = ' ';
        if (c < 0x80) dst[o++] = (char)c;
        else { dst[o++] = (char)(0xC0 | c >> 6); dst[o++] = (char)(0x80 | (c & 0x3F)); }
    }
    dst[o] = 0;
}

typedef struct { uint32_t toc, start[255], len[255], tstart[255], tdur[255]; unsigned n, nch, fmt, fs, cs; } sacd_area;
static int sacd_area_read(FILE *f, sacd_area *a, char titles[][256], char perfs[][256], int max) {
    uint8_t b[SACD_SEC];
    if (!a->toc || iso_sector(f, a->toc, b) || (memcmp(b, "TWOCHTOC", 8) && memcmp(b, "MULCHTOC", 8))) return -1;
    a->fs = b[20]; a->fmt = b[21] & 15; a->nch = b[32]; a->n = b[69]; a->cs = b[90] & 7;
    unsigned size = (unsigned)be(b + 10, 2), got = 0;
    if (a->n > 255) a->n = 255;
    for (unsigned s = 1; s < size; s++) {
        if (iso_sector(f, a->toc + s, b)) break;
        if (!memcmp(b, "SACDTRL1", 8)) {
            for (unsigned i = 0; i < a->n; i++) {
                a->start[i] = be32(b + 8 + 4 * i);
                a->len[i] = be32(b + 8 + 1020 + 4 * i);
            }
            got |= 1;
        } else if (!memcmp(b, "SACDTRL2", 8)) {
            for (unsigned i = 0; i < a->n; i++) {
                const uint8_t *t = b + 8 + 4 * i, *d = b + 8 + 1020 + 4 * i;
                a->tstart[i] = (t[0] * 60u + t[1]) * 75u + t[2];
                a->tdur[i] = (d[0] * 60u + d[1]) * 75u + d[2];
            }
            got |= 2;
        } else if (!memcmp(b, "SACDTTxt", 8) && titles && !(got & 4)) {
            for (unsigned i = 0; i < a->n && (int)i < max; i++) {
                unsigned pos = (unsigned)be(b + 8 + 2 * i, 2);
                if (!pos || pos >= SACD_SEC - 4) continue;
                unsigned items = b[pos], q = pos + 4;
                for (unsigned j = 0; j < items && q + 2 < SACD_SEC; j++) {
                    unsigned type = b[q];
                    q += 2;
                    char raw[256];
                    size_t k = 0;
                    while (q < SACD_SEC && b[q] && k < sizeof raw - 1) raw[k++] = (char)b[q++];
                    raw[k] = 0;
                    if (type == 1) latin1(titles[i], 256, raw, (int)a->cs);
                    if (type == 2 && perfs) latin1(perfs[i], 256, raw, (int)a->cs);
                    while (q < SACD_SEC && b[q]) q++;
                    while (q < SACD_SEC && !b[q]) q++;
                }
            }
            got |= 4;
        }
    }
    return (got & 3) == 3 && a->n && a->nch ? 0 : -1;
}
static int sacd_area_pick(FILE *f, sacd_area *a, char *album, size_t albumn, char *perf, size_t perfn,
                          char titles[][256], char perfs[][256], int max) {
    uint8_t m[SACD_SEC];
    if (iso_sector(f, 510, m) || memcmp(m, "SACDMTOC", 8)) return -1;
    int cs = m[138] & 7;
    memset(a, 0, sizeof *a);
    a->toc = be32(m + 64);                             /* 2-channel area first */
    if (sacd_area_read(f, a, titles, perfs, max)) {
        memset(a, 0, sizeof *a);
        a->toc = be32(m + 72);
        if (sacd_area_read(f, a, titles, perfs, max)) return -1;
    }
    if ((album || perf) && !iso_sector(f, 511, m) && !memcmp(m, "SACDText", 8)) {
        unsigned ta = (unsigned)be(m + 16, 2), pa = (unsigned)be(m + 18, 2);
        if (album && ta && ta < SACD_SEC) { m[SACD_SEC - 1] = 0; latin1(album, albumn, (char *)m + ta, cs); }
        if (perf && pa && pa < SACD_SEC) { m[SACD_SEC - 1] = 0; latin1(perf, perfn, (char *)m + pa, cs); }
    }
    return 0;
}

/* an area's TOC with its track titles and performers: ~135 KB, one per call (the engine, the UI and the library
   scan read ISOs at the same time; a shared static was overwritten under another thread's feet) */
typedef struct { sacd_area a; char ti[255][256], pe[255][256]; } sacd_toc;

static int iso_toc(const char *iso, char *album, size_t albumn, char *perf, size_t perfn, cue_track *t, int max) {
    FILE *f = fopen(iso, "rb");
    sacd_toc *T = f ? calloc(1, sizeof *T) : NULL;
    if (!T) { if (f) fclose(f); return 0; }
    if (album) album[0] = 0;
    char ap[256] = "";
    int n = 0;
    if (!sacd_area_pick(f, &T->a, album, albumn, ap, sizeof ap, T->ti, T->pe, 255))
        for (unsigned i = 0; i < T->a.n && n < max; i++, n++) {
            memset(&t[n], 0, sizeof t[n]);
            snprintf(t[n].file, sizeof t[n].file, "%s", iso);
            cpy(t[n].title, T->ti[i], 256);
            cpy(t[n].perf, T->pe[i][0] ? T->pe[i] : ap, 256);
            t[n].start75 = T->a.tstart[i];
        }
    if (perf) snprintf(perf, perfn, "%s", ap);
    free(T);
    fclose(f);
    return n;
}

static int iso_next_frame(iso_t *x) {               /* assemble the next complete frame in [t0, t1); 0 at the end */
    unsigned want = x->nch * SACD_FRAME;
    while (x->lsn < x->end) {
        uint8_t *b = x->sec;
        if (iso_sector(x->f, x->lsn++, b)) return 0;
        unsigned np = b[0] >> 5 & 7, nf = b[0] >> 2 & 7, dst = b[0] & 1, q = 1 + 2 * np, fi = 0, ready = 0;
        if (dst) return 0;
        unsigned ftc[7];
        for (unsigned i = 0; i < nf && i < 7; i++)
            ftc[i] = (b[q + 3 * i] * 60u + b[q + 3 * i + 1]) * 75u + b[q + 3 * i + 2];
        q += 3 * nf;
        for (unsigned i = 0; i < np && q <= SACD_SEC; i++) {
            unsigned fs = b[1 + 2 * i] >> 7, type = b[1 + 2 * i] >> 3 & 7;
            unsigned len = (b[1 + 2 * i] & 7u) << 8 | b[2 + 2 * i];
            if (q + len > SACD_SEC) break;
            if (type == 2) {
                if (fs) {
                    if (x->started && x->fill == want && x->cur_tc >= x->t0 && x->cur_tc < x->t1) ready = 1;
                    if (!ready) { x->fill = 0; x->started = 1; x->cur_tc = fi < nf ? ftc[fi] : x->cur_tc + 1; }
                    fi++;
                }
                if (ready) {                         /* this sector starts the next frame: read it again later */
                    x->lsn--;
                    x->have = 1; x->at = 0; x->started = 0;
                    return 1;
                }
                if (x->started && x->fill + len <= want) { memcpy(x->frame + x->fill, b + q, len); x->fill += len; }
            }
            q += len;
        }
    }
    if (x->started && x->fill == want && x->cur_tc >= x->t0 && x->cur_tc < x->t1) {   /* the last one */
        x->started = 0; x->have = 1; x->at = 0;
        return 1;
    }
    return 0;
}

static int iso_open_toc(dec_t *d, iso_t *x, const char *path, int track, sacd_toc *T);
static int iso_open(dec_t *d, const char *path, int track) {
    iso_t *x = calloc(1, sizeof *x);
    sacd_toc *T = calloc(1, sizeof *T);
    d->h = x; d->kind = K_ISO;
    int rc = x && T ? iso_open_toc(d, x, path, track, T) : -1;
    free(T);
    return rc;
}
static int iso_open_toc(dec_t *d, iso_t *x, const char *path, int track, sacd_toc *T) {
    const sacd_area *a = &T->a;
    char album[256] = "", perf[256] = "";
    if (!(x->f = fopen(path, "rb")) ||
        sacd_area_pick(x->f, &T->a, album, sizeof album, perf, sizeof perf, T->ti, T->pe, 255))
        return -1;
    if (a->fmt == 0) { snprintf(d->codec, sizeof d->codec, "DST"); return -1; }       /* ponytail: no DST decoder */
    if (track < 1 || (unsigned)track > a->n || a->fs != 4 || a->nch < 1 || a->nch > 6 || dsd_rate(d, 64 * 44100))
        return -1;
    unsigned k = (unsigned)track - 1;
    x->nch = a->nch;
    x->lsn = x->lsn0 = a->start[k]; x->end = a->start[k] + a->len[k];
    x->t0 = a->tstart[k]; x->t1 = a->tstart[k] + a->tdur[k];
    x->frames = (uint64_t)a->tdur[k] * (SACD_FRAME / 2);
    x->frame = malloc((size_t)x->nch * SACD_FRAME);
    if (!x->frame) return -1;
    d->ch = x->nch < 2 ? 1 : x->nch; d->total = x->frames;
    cpy(d->title, T->ti[k], 256);
    if (!d->title[0]) snprintf(d->title, sizeof d->title, "Track %d", track);
    cpy(d->album, album, 256);
    cpy(d->artist, T->pe[k][0] ? T->pe[k] : perf, 256);
    snprintf(d->codec, sizeof d->codec, "SACD");
    return 0;
}

static unsigned iso_read(dec_t *d, unsigned frames, int32_t *out) {
    iso_t *x = d->h;
    unsigned r = x->nch > 1, n = 0;
    while (n < frames && x->pos < x->frames) {
        if (!x->have || x->at >= SACD_FRAME) { x->have = 0; if (!iso_next_frame(x)) break; }
        for (; n < frames && x->at < SACD_FRAME && x->pos < x->frames; n++, x->at += 2, x->pos++) {
            const uint8_t *p = x->frame + (size_t)x->at * x->nch;   /* byte j of channel c at j * nch + c */
            unsigned m = dop_next();
            out[2 * n] = dop(p[0], p[x->nch], m);
            out[2 * n + 1] = dop(p[r], p[x->nch + r], m);
        }
    }
    return n;
}

static void iso_seek(dec_t *d, uint64_t frame) {   /* sector ~ time, a little before it; then frames by time code */
    iso_t *x = d->h;
    if (frame > x->frames) frame = x->frames;
    uint32_t k = (uint32_t)(frame / (SACD_FRAME / 2)), t0 = x->t0, span = x->t1 - x->t0, back = 64;
    uint32_t est = x->lsn0 + (uint32_t)((uint64_t)(x->end - x->lsn0) * k / (span ? span : 1));
    for (int tries = 0; tries < 8; tries++, back *= 4) {
        uint32_t from = est > x->lsn0 + back ? est - back : x->lsn0;
        x->lsn = from;
        x->have = x->started = 0; x->fill = 0;
        x->t0 = t0 + k;                              /* frames before the target are skipped by time code */
        int ok = iso_next_frame(x);
        x->t0 = t0;
        if (!ok || x->cur_tc == t0 + k || from == x->lsn0) break;   /* found, the end, or nowhere earlier to look */
    }                                                /* else it started after the target: further back */
    if (!x->have) { x->pos = x->frames; return; }
    x->at = (unsigned)(frame - (uint64_t)k * (SACD_FRAME / 2)) * 2;
    x->pos = frame;
}

/* ---------------- CUE ---------------- */
static char *unq(char *s) {   /* "quoted text" or bare word, in place */
    while (isspace((unsigned char)*s)) s++;
    if (*s == '"') { char *e = strrchr(s + 1, '"'); if (e) *e = 0; return s + 1; }
    s[strcspn(s, "\r\n")] = 0;
    return s;
}

static void resolve(char *out, size_t n, const char *dir, const char *name) {
    snprintf(out, n, "%s/%s", dir, name);
    if (!access(out, R_OK)) return;
    /* common: the cue names track.wav but the folder has track.flac, or the case differs */
    char base[512];
    snprintf(base, sizeof base, "%s", name);
    char *dot = strrchr(base, '.');
    size_t bl = dot ? (size_t)(dot - base) : strlen(base);
    DIR *dd = opendir(dir);
    if (!dd) return;
    struct dirent *e;
    while ((e = readdir(dd))) {
        if (!strcasecmp(e->d_name, name) ||
            (!strncasecmp(e->d_name, base, bl) && e->d_name[bl] == '.' && dec_playable(e->d_name) &&
             strcasecmp(ext(e->d_name), ".cue"))) {
            snprintf(out, n, "%s/%s", dir, e->d_name);
            break;
        }
    }
    closedir(dd);
}

int cue_read(const char *cue, char *album, size_t albumn, char *perf, size_t perfn, cue_track *t, int max) {
    size_t cl = strlen(cue);
    if (cl > 4 && !strcasecmp(cue + cl - 4, ".iso")) return iso_toc(cue, album, albumn, perf, perfn, t, max);
    FILE *f = fopen(cue, "r");
    if (!f) return 0;
    char dir[512], file[512] = "", line[1024], aperf[256] = "";
    snprintf(dir, sizeof dir, "%s", cue);
    char *sl = strrchr(dir, '/');
    if (sl) *sl = 0; else strcpy(dir, ".");
    if (album) album[0] = 0;
    int n = 0, cur = -1;
    while (fgets(line, sizeof line, f)) {
        char *s = line;
        if (!memcmp(s, "\xEF\xBB\xBF", 3)) s += 3;
        while (isspace((unsigned char)*s)) s++;
        if (!strncasecmp(s, "FILE ", 5)) {
            char *q = s + 5, *name;
            while (isspace((unsigned char)*q)) q++;
            if (*q == '"') { name = q + 1; char *e = strchr(name, '"'); if (e) *e = 0; }
            else { name = q; char *e = strrchr(q, ' '); if (e) *e = 0; }   /* FILE name.wav WAVE */
            resolve(file, sizeof file, dir, name);
            cur = -1;
        } else if (!strncasecmp(s, "TRACK ", 6)) {
            cur = -1;
            if (strcasestr(s, "AUDIO") && n < max && file[0]) {
                cur = n++;
                memset(&t[cur], 0, sizeof t[cur]);
                snprintf(t[cur].file, sizeof t[cur].file, "%s", file);
                t[cur].start75 = ~0u;
            }
        } else if (!strncasecmp(s, "TITLE ", 6)) {
            if (cur >= 0) cpy(t[cur].title, unq(s + 6), 256);
            else if (n == 0 && album) snprintf(album, albumn, "%s", unq(s + 6));
        } else if (!strncasecmp(s, "PERFORMER ", 10)) {
            if (cur >= 0) cpy(t[cur].perf, unq(s + 10), 256);
            else if (n == 0) cpy(aperf, unq(s + 10), 256);
        } else if (!strncasecmp(s, "INDEX ", 6) && cur >= 0) {
            unsigned no, mm, ss, ff;
            if (sscanf(s + 6, "%u %u:%u:%u", &no, &mm, &ss, &ff) == 4 && (no == 1 || t[cur].start75 == ~0u))
                t[cur].start75 = (mm * 60 + ss) * 75 + ff;   /* INDEX 01; INDEX 00 only as a fallback */
        }
    }
    fclose(f);
    int k = 0;
    for (int i = 0; i < n; i++) {
        if (t[i].start75 == ~0u) continue;
        if (!t[i].perf[0]) cpy(t[i].perf, aperf, 256);
        t[k++] = t[i];
    }
    if (perf) snprintf(perf, perfn, "%s", aperf);
    return k;
}


/* DFF tags: a top-level "ID3 " chunk (ID3v2, the common case) and the DSDIFF DIIN chunk (DITI title, DIAR artist) */
static size_t syncsafe(const uint8_t *p) {
    return (size_t)(p[0] & 127) << 21 | (p[1] & 127) << 14 | (p[2] & 127) << 7 | (p[3] & 127);
}

static void id3_text(const uint8_t *p, size_t n, char *out, size_t on) {   /* text frame -> UTF-8, first value */
    size_t o = 0;
    int enc = n ? *p++ : 0, w = enc == 1 || enc == 2, bige = enc == 2;
    if (n) n--;
    if (enc == 1 && n >= 2 && (p[0] == 0xFE || p[0] == 0xFF)) { bige = p[0] == 0xFE; p += 2; n -= 2; }
    for (size_t i = 0; i < n && o + 5 < on;) {
        unsigned c;
        if (w) {
            if (i + 1 >= n) break;
            c = bige ? (unsigned)p[i] << 8 | p[i + 1] : (unsigned)p[i + 1] << 8 | p[i];
            i += 2;
            if (c >= 0xD800 && c < 0xDC00 && i + 1 < n) {
                unsigned c2 = bige ? (unsigned)p[i] << 8 | p[i + 1] : (unsigned)p[i + 1] << 8 | p[i];
                if (c2 >= 0xDC00 && c2 < 0xE000) { c = 0x10000 + ((c - 0xD800) << 10) + (c2 - 0xDC00); i += 2; }
            }
        } else {
            c = p[i++];
        }
        if (!c) break;
        if (c < 0x80 || enc == 3) out[o++] = (char)c;   /* UTF-8 bytes copy as they are */
        else if (c < 0x800) { out[o++] = (char)(0xC0 | c >> 6); out[o++] = (char)(0x80 | (c & 63)); }
        else if (c < 0x10000) {
            out[o++] = (char)(0xE0 | c >> 12);
            out[o++] = (char)(0x80 | (c >> 6 & 63));
            out[o++] = (char)(0x80 | (c & 63));
        }
        else {
            out[o++] = (char)(0xF0 | c >> 18);
            out[o++] = (char)(0x80 | (c >> 12 & 63));
            out[o++] = (char)(0x80 | (c >> 6 & 63));
            out[o++] = (char)(0x80 | (c & 63));
        }
    }
    out[o] = 0;
}

static void id3_parse(const uint8_t *b, size_t n, dff_tag *t) {
    if (n < 10 || memcmp(b, "ID3", 3) || b[3] < 2 || b[3] > 4) return;
    int v = b[3], hl = v == 2 ? 6 : 10, idl = v == 2 ? 3 : 4;
    size_t end = 10 + syncsafe(b + 6), p = 10;
    if (end > n) end = n;                               /* a capped read: the frames that fit */
    if (v >= 3 && b[5] & 0x40 && end >= 14) p += v == 4 ? syncsafe(b + 10) : 4 + (size_t)be(b + 10, 4);
    static const char *const ids[7][2] = {{"TIT2", "TT2"}, {"TPE1", "TP1"}, {"TALB", "TAL"}, {"TPE2", "TP2"},
                                          {"TCON", "TCO"}, {"TRCK", "TRK"}, {"TPOS", "TPA"}};
    char num[2][16];
    char *dst[7] = {t->title, t->artist, t->album, t->aartist, t->genre, num[0], num[1]};
    size_t dn[7] = {256, 256, 256, 256, 128, 16, 16};
    num[0][0] = num[1][0] = 0;
    while (p + hl <= end && b[p]) {                   /* ponytail: no unsynchronisation (rare, and not in tags) */
        size_t sz = v == 2 ? (size_t)be(b + p + 3, 3) : v == 4 ? syncsafe(b + p + 4) : (size_t)be(b + p + 4, 4);
        if (sz > end - p - hl) break;
        for (int k = 0; k < 7; k++)
            if (!memcmp(b + p, ids[k][v == 2], (size_t)idl) && !dst[k][0]) id3_text(b + p + hl, sz, dst[k], dn[k]);
        p += hl + sz;
    }
    if (num[0][0]) t->track = atoi(num[0]);           /* "3/12" */
    if (num[1][0]) t->disc = atoi(num[1]);
}

int dff_tags(const char *path, dff_tag *t) {
    memset(t, 0, sizeof *t);
    FILE *f = fopen(path, "rb");
    uint8_t h[16];
    if (!f || fread(h, 1, 16, f) != 16 || memcmp(h, "FRM8", 4) || memcmp(h + 12, "DSD ", 4)) {
        if (f) fclose(f);
        return -1;
    }
    uint64_t end = 12 + be(h + 4, 8), at = 16;
    char diti[256] = "", diar[256] = "";
    while (at + 12 <= end) {
        fseeko(f, (off_t)at, SEEK_SET);
        if (fread(h, 1, 12, f) != 12) break;
        uint64_t len = be(h + 4, 8);
        if (!memcmp(h, "ID3 ", 4) && !t->title[0]) {
            size_t n = len < (1u << 20) ? (size_t)len : 1u << 20;   /* a big cover first: the frames before it */
            uint8_t *b = malloc(n);
            if (b && fread(b, 1, n, f) == n) id3_parse(b, n, t);
            free(b);
        } else if (!memcmp(h, "DIIN", 4)) {
            for (uint64_t p = at + 12, pend = at + 12 + len; p + 16 <= pend;) {
                uint8_t s[16];
                fseeko(f, (off_t)p, SEEK_SET);
                if (fread(s, 1, 16, f) != 16) break;
                uint64_t sl = be(s + 4, 8), tl = be(s + 12, 4);
                char *dst = !memcmp(s, "DITI", 4) ? diti : !memcmp(s, "DIAR", 4) ? diar : NULL;
                if (dst && sl >= 4 && tl <= sl - 4) {
                    size_t k = tl < 255 ? (size_t)tl : 255;
                    k = fread(dst, 1, k, f);
                    dst[k] = 0;
                }
                p += 12 + sl + (sl & 1);
            }
        }
        at += 12 + len + (len & 1);
    }
    fclose(f);
    if (!t->title[0]) snprintf(t->title, sizeof t->title, "%s", diti);
    if (!t->artist[0]) snprintf(t->artist, sizeof t->artist, "%s", diar);
    return 0;
}

/* ---------------- dispatch ---------------- */
static int open_file(dec_t *d, const char *path) {
    const char *e = ext(path);
    int r = in(e, DR_EXT) ? dr_open(d, path) : in(e, FF_EXT) ? ff_open(d, path)
          : !strcasecmp(e, ".dsf") ? dsf_open(d, path) : !strcasecmp(e, ".dff") ? dff_open(d, path) : -1;
    if (r || !d->ch || d->ch > 8 || !d->rate) { dec_close(d); return -1; }
    return 0;
}

int dec_open(dec_t *d, const char *path) {
    memset(d, 0, sizeof *d);
    char p[600];
    snprintf(p, sizeof p, "%s", path);
    char *hash = strrchr(p, '#');
    if (hash && hash - p > 4 && !strncasecmp(hash - 4, ".iso", 4)) {   /* a SACD ISO's N-th track */
        *hash = 0;
        if (iso_open(d, p, atoi(hash + 1)) || !d->ch || !d->rate) { dec_close(d); return -1; }
        return 0;
    }
    if (hash && hash - p > 4 && !strncasecmp(hash - 4, ".cue", 4)) {
        int want = atoi(hash + 1);
        *hash = 0;
        cue_track *t = malloc(CUE_MAX * sizeof *t);            /* per call: the UI (lyrics) and the engine both open */
        char album[256];
        int n = t ? cue_read(p, album, sizeof album, NULL, 0, t, CUE_MAX) : 0;
        if (want < 1 || want > n || open_file(d, t[want - 1].file)) { free(t); return -1; }
        uint64_t start = (uint64_t)t[want - 1].start75 * d->rate / 75, end = d->total;
        if (want < n && !strcmp(t[want].file, t[want - 1].file)) end = (uint64_t)t[want].start75 * d->rate / 75;
        if (start > d->total) start = d->total;
        if (end < start) end = start;
        d->cued = 1; d->cue_start = start; d->total = end - start; d->cue_pos = 0;
        if (start) dec_seek(d, 0);
        cpy(d->title, t[want - 1].title, 256);
        cpy(d->artist, t[want - 1].perf, 256);
        cpy(d->album, album, 256);
        free(t);
    } else if (open_file(d, path)) {
        return -1;
    }
    dff_tag dt;
    if (d->kind == K_DFF && !d->cued && !dff_tags(path, &dt)) {
        cpy(d->title, dt.title, 256); cpy(d->artist, dt.artist, 256); cpy(d->album, dt.album, 256);
    }
    /* dr_wav / dr_mp3 / DSF read no tags: */
    if (!d->title[0] && !d->cued && d->kind != K_FLAC && d->kind != K_FF && d->kind != K_DFF) {
        AVFormatContext *fc = NULL;                                   /* the container's header has them */
        if (avformat_open_input(&fc, path, NULL, NULL) >= 0) {
            const char *k[3] = {"title", "artist", "album"};
            char *dst[3] = {d->title, d->artist, d->album};
            for (int i = 0; i < 3; i++) {
                AVDictionaryEntry *t = av_dict_get(fc->metadata, k[i], NULL, 0);
                for (unsigned s = 0; !t && s < fc->nb_streams; s++)
                    t = av_dict_get(fc->streams[s]->metadata, k[i], NULL, 0);
                if (t && !dst[i][0]) cpy(dst[i], t->value, 256);
            }
            avformat_close_input(&fc);
        }
    }
    if (!d->title[0]) {
        const char *b = strrchr(path, '/');
        snprintf(d->title, sizeof d->title, "%s", b ? b + 1 : path);
        char *dot = strrchr(d->title, '.');
        if (dot) *dot = 0;
    }
    return 0;
}

unsigned dec_read(dec_t *d, unsigned frames, int32_t *out) {
    if (frames > DEC_CHUNK) frames = DEC_CHUNK;
    if (d->cued) {
        if (d->cue_pos >= d->total) return 0;
        if (frames > d->total - d->cue_pos) frames = (unsigned)(d->total - d->cue_pos);
    }
    unsigned n = d->kind <= K_MP3 ? dr_read(d, frames, out) : d->kind == K_FF ? ff_read(d, frames, out)
               : d->kind <= K_DFF ? dsd_read(d, frames, out) : d->kind == K_ISO ? iso_read(d, frames, out) : 0;
    d->cue_pos += n;
    return n;
}

void dec_seek(dec_t *d, uint64_t frame) {
    if (d->cued) { d->cue_pos = frame; frame += d->cue_start; }
    dr_t *x = d->h;
    if (d->kind == K_FLAC) drflac_seek_to_pcm_frame(x->f, frame);
    if (d->kind == K_WAV) drwav_seek_to_pcm_frame(&x->w, frame);
    if (d->kind == K_MP3) drmp3_seek_to_pcm_frame(&x->m, frame);
    if (d->kind == K_FF) ff_seek(d, frame);
    if (d->kind == K_DSF || d->kind == K_DFF) dsd_seek(d, frame);
    if (d->kind == K_ISO) iso_seek(d, frame);
}

void dec_close(dec_t *d) {
    if (!d->h) return;
    if (d->kind <= K_MP3) {
        dr_t *x = d->h;
        if (d->kind == K_FLAC) drflac_close(x->f);
        if (d->kind == K_WAV) drwav_uninit(&x->w);
        if (d->kind == K_MP3) drmp3_uninit(&x->m);
    } else if (d->kind == K_FF) {
        ff_t *x = d->h;
        avcodec_free_context(&x->cc);
        avformat_close_input(&x->fc);
        av_packet_free(&x->pkt);
        av_frame_free(&x->fr);
        free(x->buf);
    } else if (d->kind == K_ISO) {
        iso_t *x = d->h;
        if (x->f) fclose(x->f);
        free(x->frame);
    } else {
        dsd_t *x = d->h;
        if (x->f) fclose(x->f);
        free(x->buf);
    }
    free(d->h);
    d->h = NULL; d->kind = 0;
}
