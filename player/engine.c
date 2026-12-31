#include "engine.h"
#include "decode.h"
#include "mseb.h"
#include "hw.h"
#include <errno.h>
#include <fcntl.h>
#include <sys/ioctl.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <tinyalsa/asoundlib.h>

#define CHUNK DEC_CHUNK

int eng_playable(const char *name) { return dec_playable(name); }

/* ---------------- output ---------------- */
static const struct { const char *name; unsigned card, dev, maxrate; } OUTS[] = {
    {"analog", 0, 0, 768000}, {"S/PDIF", 0, 1, 192000}, {"USB", 3, 0, 0}};

typedef struct {
    struct pcm *pcm;
    FILE *f;
    unsigned rate, shift, bytes, stopped, dop, buf_ms;   /* buf_ms: what the DAC still has queued at most */
    unsigned xruns;                                      /* underruns since start (logged) */
    int32_t conv[CHUNK * 2];
} sink_t;

static char g_sink[512];
static int g_out;                    /* guarded by mu */

static int sink_open(sink_t *s, unsigned rate, int dop, int out, char *err, size_t errn) {
    s->rate = rate; s->stopped = 0; s->dop = (unsigned)dop;
    if (OUTS[out].maxrate && rate > OUTS[out].maxrate) {   /* ponytail: no resampler; S/PDIF tops out at 192 kHz */
        snprintf(err, errn, "%s max %u kHz, track needs %g kHz%s", OUTS[out].name, OUTS[out].maxrate / 1000,
                 rate / 1000.0, dop ? " (DoP)" : "");
        return -1;
    }
    hw_board(OUTS[out].card == 0);                  /* analog / S/PDIF go through the board; USB audio doesn't */
    if (!strncmp(g_sink, "file:", 5)) {
        char log[600];
        snprintf(log, sizeof log, "%s.log", g_sink + 5);
        FILE *l = fopen(log, "a");
        if (l) { fprintf(l, "open %u %u,%u%s\n", rate, OUTS[out].card, OUTS[out].dev, dop ? " dop" : ""); fclose(l); }
        s->f = fopen(g_sink + 5, "ab");
        s->shift = 0; s->bytes = 4;
        return s->f ? 0 : -1;
    }
    if (out == OUT_ANALOG) hw_dop_set(dop);
    unsigned card = OUTS[out].card, dev = OUTS[out].dev;
    const char *e = getenv("RS2_PCM");
    if (e && out == OUT_ANALOG) sscanf(e, "%u,%u", &card, &dev);
    static const struct { enum pcm_format f; unsigned shift, bytes; } fmt[] = {
        {PCM_FORMAT_S32_LE, 0, 4}, {PCM_FORMAT_S24_LE, 8, 4}, {PCM_FORMAT_S16_LE, 16, 2}};
    /* Period: 80 ms x 4. The RS2 II's audio driver runs a kernel timer per period while a stream plays: 20 ms periods
       cost ~480 wakeups/s, 80 ms ~100 (measured on the device). Manual skips / seeks drop the queue (instant), a fade
       to pause lets it play out. Capped at 16384 frames (DSD256 DoP is 705.6 kHz); refused -> the old 20 ms. */
    static int pms = -1;                               /* rs2player.conf pcm_period_ms (calibration knob) */
    if (pms < 0) { pms = conf_get("pcm_period_ms", 80); if (pms < 5 || pms > 200) pms = 80; }
    for (int pass = 0; pass < 2; pass++) {
        unsigned ms = pass ? 20 : (unsigned)pms, period = rate / 1000 * ms + rate % 1000 * ms / 1000;
        period = period < 256 ? 256 : period > 16384 ? 16384 : (period + 63) & ~63u;
        for (unsigned i = 0; i < (dop ? 2u : 3u); i++) {   /* DoP needs 24 bits: no S16 fallback */
            /* start once the whole buffer is queued (tinyalsa's default: half). After a skip / seek / restart (the
               queue dropped) the RS2 II's driver ran dry ~30 ms after starting on 2 periods, nearly every time:
               an underrun and a second stop / start of the DAC stream (measured on the device) */
            struct pcm_config c = {.channels = 2, .rate = rate, .format = fmt[i].f, .period_size = period,
                                   .period_count = 4, .start_threshold = period * 4};
            struct pcm *p = pcm_open(card, dev, PCM_OUT | PCM_NORESTART, &c);   /* underruns come back to us */
            if (pcm_is_ready(p)) {
                s->pcm = p; s->shift = fmt[i].shift; s->bytes = fmt[i].bytes;
                s->stopped = 1;                    /* first write prepares */
                s->buf_ms = (unsigned)((uint64_t)period * 4 * 1000 / rate);
                return 0;
            }
            snprintf(err, errn, "%s %u Hz: %s", OUTS[out].name, rate, pcm_get_error(p));
            pcm_close(p);
        }
        if (ms == 20) break;
    }
    return -1;
}

static int sink_write(sink_t *s, const int32_t *st, unsigned frames) {
    /* tinyalsa only auto-prepares when SYNC_PTR works; RS2 II's 4.4 kernel rejects our (time64) struct with ENOTTY */
    if (s->pcm && s->stopped && pcm_prepare(s->pcm)) return -1;
    s->stopped = 0;
    if (s->f) {                                      /* tests; RS2_SINK_RT=1 paces it like a DAC */
        if (getenv("RS2_SINK_RT")) usleep((useconds_t)((uint64_t)frames * 1000000 / s->rate));
        return fwrite(st, 8, frames, s->f) == frames ? 0 : -1;
    }
    const void *buf = st;
    if (s->bytes == 2) {
        int16_t *o = (int16_t *)s->conv;
        for (unsigned i = 0; i < frames * 2; i++) o[i] = (int16_t)(st[i] >> 16);
        buf = o;
    } else if (s->shift) {
        for (unsigned i = 0; i < frames * 2; i++) s->conv[i] = st[i] >> s->shift;
        buf = s->conv;
    }
    if (pcm_writei(s->pcm, buf, frames) >= 0) return 0;
    if (errno != EPIPE) return -1;
    /* underrun: the DAC ran dry (an audible gap). Counted and logged, then the stream starts again (as tinyalsa's own
       restart did, silently) */
    fprintf(stderr, "rs2player: underrun %u at %u Hz\n", ++s->xruns, s->rate);
    return pcm_prepare(s->pcm) || pcm_writei(s->pcm, buf, frames) < 0 ? -1 : 0;
}

static void sink_stop(sink_t *s) {
    if (s->pcm && !s->stopped) pcm_stop(s->pcm);   /* drop; the next write prepares again */
    if (s->f) fflush(s->f);
    s->stopped = 1;
}

static void sink_close(sink_t *s) {
    if (s->pcm) pcm_close(s->pcm);
    if (s->f) fclose(s->f);
    s->pcm = NULL; s->f = NULL; s->rate = 0;
}

/* play out what is queued, then stop: a buffer's worth of silence (DoP idle words for DoP) pushes the track's last
   frames through to the DAC. Before a natural-change close / reopen (other rate or DoP-ness) — a close drops the
   queue, up to the last 320 ms of the track — and, with gapless off, between every two tracks: stock's gapless off
   stops the output at a track's end (state 2) and starts it again for the next. */
static void sink_drain(sink_t *s, int gap) {     /* gap: the gapless-off pause (the test file sink records it) */
    static int32_t z[CHUNK * 2];
    if (!s->rate || s->stopped) return;
    if (s->f && !gap) { sink_stop(s); return; }     /* a file has no queue to push through */
    unsigned left = (unsigned)((uint64_t)s->rate * (s->buf_ms ? s->buf_ms : 320) / 1000);
    while (left) {
        unsigned k = left < CHUNK ? left : CHUNK;
        if (s->dop) dec_dop_silence(z, k); else memset(z, 0, (size_t)k * 8);
        if (sink_write(s, z, k)) break;
        left -= k;
    }
    sink_stop(s);
}

static unsigned sink_bits(const sink_t *s) { return s->f ? 32 : s->bytes == 2 ? 16 : 32 - s->shift; }

/* ---------------- EQ: 10 peaking biquads (RBJ, Q 1.41), preamp = -max boost - 3 dB, PCM up to 48 kHz
   ---------------- */
const int eq_freq[EQ_BANDS] = {31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000};
static int eq_on, eq_db[EQ_BANDS], eq_ver;   /* guarded by mu */
static int ms_on, ms_v[MSEB_N], ms_ver;      /* guarded by mu */

typedef struct { double b0, b1, b2, a1, a2; } bq_t;
typedef struct { bq_t bq[EQ_BANDS]; int nb, ver; unsigned rate; double pre, z[EQ_BANDS][2][4]; } eq_t;

static bq_t rbj(int type, double f, double gain_db, double Q, unsigned rate) {   /* RBJ cookbook, Q form */
    double A = pow(10, gain_db / 40.0), w = 2 * M_PI * f / rate, c = cos(w), al = sin(w) / (2 * Q), a0;
    if (type == PEQ_PK) {
        a0 = 1 + al / A;
        return (bq_t){(1 + al * A) / a0, -2 * c / a0, (1 - al * A) / a0, -2 * c / a0, (1 - al / A) / a0};
    }
    double sA = 2 * sqrt(A) * al, s = type == PEQ_LS ? 1 : -1;   /* low shelf: s = 1, high shelf: s = -1 */
    a0 = (A + 1) + s * (A - 1) * c + sA;
    return (bq_t){A * ((A + 1) - s * (A - 1) * c + sA) / a0, 2 * s * A * ((A - 1) - s * (A + 1) * c) / a0,
                  A * ((A + 1) - s * (A - 1) * c - sA) / a0, -2 * s * ((A - 1) + s * (A + 1) * c) / a0,
                  ((A + 1) + s * (A - 1) * c - sA) / a0};
}

static void peq_setup(eq_t *q, const peq_t *p, unsigned rate) {
    q->nb = 0; q->rate = rate;
    memset(q->z, 0, sizeof q->z);
    for (int i = 0; i < PEQ_BANDS; i++) {              /* stock: a band acts only when switched on (callers: PEQ on) */
        if (!p->en[i] || !p->gain10[i] || p->freq[i] <= 0 || p->freq[i] >= rate * 0.45) continue;
        q->bq[q->nb++] = rbj(p->type[i], p->freq[i], p->gain10[i] / 10.0,
                             p->q100[i] > 0 ? p->q100[i] / 100.0 : 0.707, rate);
    }
    q->pre = pow(10, p->pre10 / 200.0);
    if (!q->nb && q->pre != 1) q->bq[q->nb++] = (bq_t){1, 0, 0, 0, 0};   /* pre-amp only */
}

/* ---------------- DSD -> PCM (stock "DSD output mode: PCM", hiby_player's dsdpcm_conv) ----------------
   Table FIR over the last K DSD bytes (K x 8 taps, Blackman-windowed sinc), decimating to D2P_RATE = 176.4 kHz.
   DSD64: K 32, cut-off 50 kHz; DSD128: K 64, 50 kHz; DSD256 and up: K 64, 60 kHz. 20 kHz within 0.2 dB, everything
   that folds into 0..20 kHz down >= 79 dB (DSD64/128: 94 dB). Full-scale modulation = -6 dBFS (DSD gain +6 = 0 dB).
   Measured on the device (X1600E, DSD128): 352.8 kHz out with 64 KB per-byte tables ran 0.46x real time (L1 misses);
   now one table per 4 bits (2K x 16 x 4 B = 8 KB, fits L1) and half the output rate. */
#define D2P_K 64
typedef struct {
    int32_t tab[2 * D2P_K][16];                  /* tab[2k][lo nibble of byte k back], tab[2k + 1][hi nibble] */
    /* history as byte offsets into a table row, stored at pos and pos + K */
    uint16_t lo[2][2 * D2P_K], hi[2][2 * D2P_K];
    int dsd, D, K, pos, cnt;
} d2p_t;

static void d2p_put(d2p_t *c, int ch, int i, unsigned v) {
    c->lo[ch][i] = c->lo[ch][i + c->K] = (uint16_t)((v & 15) * 4);
    c->hi[ch][i] = c->hi[ch][i + c->K] = (uint16_t)((v >> 4) * 4 + 64);
}

static void d2p_setup(d2p_t *c, int dsd) {
    static double h[D2P_K * 8];
    c->K = dsd >= 128 ? 64 : 32;
    int N = c->K * 8;
    double fs = dsd * 44100.0, fc = dsd >= 256 ? 60000 : 50000, sum = 0;
    for (int n = 0; n < N; n++) {
        double x = n - (N - 1) / 2.0, t = 2 * fc / fs * x;
        h[n] = (t == 0 ? 1 : sin(M_PI * t) / (M_PI * t)) *
               (0.42 - 0.5 * cos(2 * M_PI * n / (N - 1)) + 0.08 * cos(4 * M_PI * n / (N - 1)));
        sum += h[n];
    }
    for (int k = 0; k < 2 * c->K; k++)           /* bit 0 of the newest byte = newest tap */
        for (int v = 0; v < 16; v++) {
            double a = 0;
            for (int j = 0; j < 4; j++) a += h[4 * k + j] / sum * ((v >> j & 1) ? 1 : -1);
            c->tab[k][v] = (int32_t)lrint(a * 1073741824.0);                                /* full scale -> 2^30 */
        }
    c->dsd = dsd; c->D = dsd / 32 ? dsd / 32 : 1; c->pos = c->cnt = 0;
    for (int ch = 0; ch < 2; ch++) for (int i = 0; i < c->K; i++) d2p_put(c, ch, i, 0x69);   /* idle: zero mean */
}

/* DoP frames (16 DSD bits / channel / frame, earliest bit = MSB of bits 23..8) -> PCM frames; returns the count.
   int32 accumulation is exact: |sum| <= sum|h| / sum(h) * 2^30 <= 1.37 * 2^30 for these filters. */
static unsigned d2p_run(d2p_t *c, const int32_t *in, unsigned frames, int32_t *out, double gain) {
    unsigned n = 0;
    const int K = c->K;
    for (unsigned i = 0; i < frames; i++)
        for (int b = 0; b < 2; b++) {
            c->pos = (c->pos + 1) & (K - 1);
            for (int ch = 0; ch < 2; ch++) d2p_put(c, ch, c->pos, (unsigned)(in[2 * i + ch] >> (b ? 8 : 16)) & 255);
            if (++c->cnt < c->D) continue;
            c->cnt = 0;
            for (int ch = 0; ch < 2; ch++) {
                const uint16_t *L = c->lo[ch] + c->pos + K, *H = c->hi[ch] + c->pos + K;   /* [0] newest, [-k] older */
                const char *r = (const char *)c->tab;                                      /* row pair of byte k */
                int32_t a = 0;
#define T(j) (*(const int32_t *)(r + 128 * (j) + L[-(j)]) + *(const int32_t *)(r + 128 * (j) + H[-(j)]))
                for (int k = 0; k < K; k += 4, r += 512, L -= 4, H -= 4) a += T(0) + T(1) + T(2) + T(3);
#undef T
                if (gain == 1) { out[2 * n + ch] = a; continue; }
                double v = (double)a * gain;
                out[2 * n + ch] = v > 2147483647.0 ? INT32_MAX : v < -2147483648.0 ? INT32_MIN : (int32_t)v;
            }
            n++;
        }
    return n;
}

/* digital volume curve: 100 % = 0 dB, 0.6 dB per %, 0 = mute */
static double eng_dvol_gain(int pct) { return pct <= 0 ? 0 : pct >= 100 ? 1 : pow(10, -(100 - pct) * 0.6 / 20); }

/* stock graphic_equalizer: only PCM up to 48 kHz (set-format @0x4810c4: bypassed from 48001 Hz; the UI too, @0x50a838);
   pre-gain = -(the largest boost) - 3 dB (@0x4808b4, 3.0 @0x7e8b60), so on and flat is -3 dB, not bit-perfect */
static void eq_setup(eq_t *q, const int *db, unsigned rate) {
    int mx = 0;
    q->nb = 0; q->rate = rate; q->pre = 1;
    memset(q->z, 0, sizeof q->z);
    if (rate > 48000) return;
    for (int i = 0; i < EQ_BANDS; i++) {
        if (!db[i] || eq_freq[i] >= rate * 0.45) continue;
        if (db[i] > mx) mx = db[i];
        double A = pow(10, db[i] / 40.0), w = 2 * M_PI * eq_freq[i] / rate, al = sin(w) / (2 * 1.41), a0 = 1 + al / A;
        q->bq[q->nb++] = (bq_t){(1 + al * A) / a0, -2 * cos(w) / a0, (1 - al * A) / a0, -2 * cos(w) / a0,
                                (1 - al / A) / a0};
    }
    q->pre = pow(10, (-mx - 3) / 20.0);
    if (!q->nb) q->bq[q->nb++] = (bq_t){1, 0, 0, 0, 0};          /* flat: the headroom alone */
}

/* ponytail: double precision, <=10 biquads x 2 ch per frame; measure on the X1600E before trusting it at 384 kHz */
static void eq_run(eq_t *q, int32_t *b, unsigned frames) {
    if (!q->nb) return;                          /* nothing to do (EQ above 48 kHz, PEQ flat at 0 dB pre-amp) */
    for (unsigned i = 0; i < frames * 2; i++) {
        int c = (int)(i & 1);
        double x = b[i] / 2147483648.0 * q->pre;
        for (int k = 0; k < q->nb; k++) {
            double *z = q->z[k][c];              /* x1 x2 y1 y2 */
            const bq_t *f = &q->bq[k];
            double y = f->b0 * x + f->b1 * z[0] + f->b2 * z[1] - f->a1 * z[2] - f->a2 * z[3];
            z[1] = z[0]; z[0] = x; z[3] = z[2]; z[2] = y;
            x = y;
        }
        x *= 2147483648.0;
        b[i] = x >= 2147483647.0 ? INT32_MAX : x <= -2147483648.0 ? INT32_MIN : (int32_t)lrint(x);
    }
}

/* ---------------- player thread ---------------- */
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t wake = PTHREAD_COND_INITIALIZER;   /* paused / stopped: the player thread sleeps on it */
static char **list;
static int nlist, idx, state = ENG_STOP, reload, out_ver;
static double seek_req = -1;
static uint64_t start_req;        /* resume: first frame of the next opened track */
static int g_bal, g_rg, g_ver, g_dsd_pcm, g_dsd_gain, g_fade, g_dvol = -1, fade_in, pausing, g_gapless;
static peq_t g_peq;
static int peq_ver;
/* Stock "Crossfade" (setting 50 -> @0x441920: player cmd 529 track fade, 530 seek fade = the setting's 3000, 531 pause
   fade 300; handler @0x673f28, track setup @0x6746f4, gain loop @0x675978): linear gain (Q24 x pos / len). Each track
   fades in over its first 3000 ms and out over its last 3000 ms, only when it lasts >= 6000 ms (in + out) and is not
   1-bit (DoP here); a seek fades in over 3000 ms; pause fades out over 300 ms, resume in over 300 ms. No overlap of
   the two tracks: stock's own track is faded, the next starts from silence. */
#define FADE_PAUSE_MS 300
#define FADE_TRACK_MS 3000
static eng_status st;
static int pmode;                 /* ENG_ORDER, ENG_LOOP_ALL, ENG_REPEAT_ONE, ENG_SHUFFLE */
static int pwrap = 1;             /* loop all: the list end wraps (0: stops, the UI plays the next album / folder) */
static unsigned seed = 1;
static shuf_t shuf;               /* the shuffle play order (guarded by mu) */
static unsigned shuf_ver;         /* bumped on every new order: the UI saves it then (stock 1.3 shuffle_order.bin) */

/* stock shuffle (@0x439854 / 0x439a10, order built by 0x439420): a play order over the whole list, the current track
   first; no track plays twice until all have, then a new order that doesn't start with the track just played.
   Previous steps back through it (eng_prev). Deliberate difference: a one-track list stops at its end (stock would
   repeat it; the owner: a lone track never repeats by itself) */
static void shuf_new(shuf_t *sh, int n, int first, int avoid, unsigned *sd) {
    if (sh->n != n) { free(sh->o); sh->o = malloc(sizeof *sh->o * (size_t)n); sh->n = sh->o ? n : 0; }
    if (!sh->o) return;
    for (int k = 0; k < n; k++) sh->o[k] = k;
    shuf_ver++;
    for (int k = n - 1; k > 0; k--) {
        int j = (int)(rand_r(sd) % (unsigned)(k + 1)), t = sh->o[k];
        sh->o[k] = sh->o[j];
        sh->o[j] = t;
    }
    for (int k = 0; k < n; k++)
        if (sh->o[k] == first) { sh->o[k] = sh->o[0]; sh->o[0] = first; }
    if (sh->o[0] == avoid) { sh->o[0] = sh->o[n - 1]; sh->o[n - 1] = avoid; }
    sh->pos = 0;
}

/* next track index or -1 (stop). manual = Next pressed (repeat-one then moves on, like the stock player) */
int eng_pick(int mode, int n, int i, int manual, unsigned *sd, shuf_t *sh) {
    if (n <= 0) return -1;
    switch (mode) {
    case ENG_LOOP_ALL: return (i + 1) % n;
    case ENG_REPEAT_ONE: return manual ? (i + 1) % n : i;
    case ENG_SHUFFLE:
        if (n == 1) return manual ? 0 : -1;
        if (sh->n != n || sh->pos < 0 || sh->pos >= n || sh->o[sh->pos] != i) shuf_new(sh, n, i, -1, sd);
        if (!sh->o) return -1;
        if (++sh->pos >= n) shuf_new(sh, n, -1, i, sd);           /* all played: a new order */
        return sh->o ? sh->o[sh->pos] : -1;
    default: return i + 1 < n ? i + 1 : -1;
    }
}

/* the shuffle order of the queue playing: a copy (free it) when it changed since *ver, else NULL */
int *eng_shuffle_get(int *n, unsigned *ver) {
    int *o = NULL;
    pthread_mutex_lock(&mu);
    if (shuf.o && shuf.n == nlist && shuf_ver != *ver && (o = malloc(sizeof *o * (size_t)shuf.n))) {
        memcpy(o, shuf.o, sizeof *o * (size_t)shuf.n);
        *n = shuf.n; *ver = shuf_ver;
    }
    pthread_mutex_unlock(&mu);
    return o;
}

/* a saved order back (resume): taken only when it is an order of this queue's tracks; play goes on from the current
   one */
void eng_shuffle_set(const int *o, int n) {
    pthread_mutex_lock(&mu);
    char *seen = n == nlist && n > 1 ? calloc((size_t)n, 1) : NULL;
    int ok = seen != NULL, pos = -1;
    for (int k = 0; ok && k < n; k++) {
        ok = o[k] >= 0 && o[k] < n && !seen[o[k]];
        if (ok) seen[o[k]] = 1;
        if (o[k] == idx) pos = k;
    }
    free(seen);
    if (ok && shuf.n != n) { free(shuf.o); shuf.o = malloc(sizeof *o * (size_t)n); shuf.n = shuf.o ? n : 0; }
    if (ok && shuf.n == n) {                         /* a whole order holds the current track */
        memcpy(shuf.o, o, sizeof *o * (size_t)n);
        shuf.pos = pos; shuf_ver++;
    }
    pthread_mutex_unlock(&mu);
}

void eng_set_mode(int m) {
    pthread_mutex_lock(&mu);
    pmode = m;
    pthread_cond_broadcast(&wake);
    pthread_mutex_unlock(&mu);
}
void eng_wrap_set(int on) { pthread_mutex_lock(&mu); pwrap = on; pthread_mutex_unlock(&mu); }

/* channel gains (linear) for a track; ReplayGain is held below the tagged peak so it never clips */
static void eng_gain_for(int bal, int rgm, const float *rg, const unsigned char *has, double *gl, double *gr) {
    double g = 1;
    int k = rgm == 2 && has[2] ? 2 : rgm ? 0 : -1;        /* album falls back to track gain */
    if (k >= 0 && has[k]) {
        g = pow(10, rg[k] / 20.0);
        if (has[k + 1] && rg[k + 1] > 0 && g * rg[k + 1] > 1) g = 1 / rg[k + 1];
    }
    *gl = g * (bal > 0 ? pow(10, -bal / 20.0) : 1);
    *gr = g * (bal < 0 ? pow(10, bal / 20.0) : 1);
}

/* fg ramps toward ft by step a frame; env (the track's fade-out, falling by estep a frame) caps it */
static void gain_run(int32_t *b, unsigned frames, double gl, double gr, double *fg, double ft, double step, double env,
                     double estep) {
    for (unsigned i = 0; i < frames; i++) {
        if (*fg != ft) *fg = *fg < ft ? (*fg + step > ft ? ft : *fg + step) : (*fg - step < ft ? ft : *fg - step);
        double g = *fg < env ? *fg : env;
        env = env > estep ? env - estep : 0;
        for (int c = 0; c < 2; c++) {
            double v = b[2 * i + c] * (c ? gr : gl) * g;
            b[2 * i + c] = v > 2147483647.0 ? 2147483647 : v < -2147483648.0 ? INT32_MIN : (int32_t)lrint(v);
        }
    }
}

/* call with mu held: report, go on as Next would (the play mode decides), as stock (@0x4380f8-0x438218: message
   "next"); 3 failures in a row, or every track of the list, stop it. Stock's 1 s wait + toast: the error line here */
static int nfail;
static void fail_next(const char *fmt, const char *arg) {
    snprintf(st.err, sizeof st.err, fmt, arg);
    int nx = ++nfail >= 3 || nfail >= nlist ? -1 : eng_pick(pmode, nlist, idx, 1, &seed, &shuf);
    if (nx >= 0) { idx = nx; reload = 1; } else { state = ENG_STOP; nfail = 0; }
}

/* stock's order for both chains (playback @0x47f0f8, USB DAC @0x732960): PEQ, then the graphic EQ; each filter set
   rebuilt when its settings (version) or the rate changed. pq_seen: the PEQ version pq was built for */
static void eq_stage(eq_t *pq, int *pq_seen, const peq_t *peq, int pv, eq_t *q, int eon, int ev, const int *db,
                     unsigned rate, int32_t *b, unsigned n) {
    if (peq->on) {
        if (*pq_seen != pv || pq->rate != rate) { peq_setup(pq, peq, rate); *pq_seen = pv; }
        eq_run(pq, b, n);
    }
    if (eon) { if (q->ver != ev || q->rate != rate) { eq_setup(q, db, rate); q->ver = ev; } eq_run(q, b, n); }
}

/* ---------------- USB DAC, as stock (usb_dac_init @0x731f60, stream thread @0x730d80) ----------------
   /dev/uac_sa is HiBy's f_uac_sa gadget function. ioctl 0 -> int: > 0 the host streams, 0 idle, < 0 error (polled
   every 100 ms); ioctl 1 -> {format, rate, bits}; read() -> stereo 32-bit frames, 10 ms per read (rate * 8 / 100
   bytes, rounded up to 8); 0 = nothing yet (retry after 1 ms), < 0 = the stream ended (stop / format change) -> wait
   again. DoP (top bytes 0x05 / 0xFA, alternating per frame, stock's "DoP detect") goes out as DoP (DOP_EN), PCM
   untouched (bit-perfect).
   Native DSD (format 2; f_uac_sa/dsd_native_enable on, as stock's ot_devices "analog" DSDMode 1 sets it): each frame
   holds 32 DSD bits per channel, bytes in time order (L b0..b3, R b4..b7); stock (@0x7313cc) interleaves them per
   byte and its output layer sends them to the analog DAC as DoP (ot_devices AnalogDsdNative "dop"). Here: straight
   to DoP, two DoP frames per host frame (16 bits each, earliest byte in bits 23..16), at twice the host's rate
   (the gadget's 384 kHz top = DSD256 = DoP 705.6 kHz).
   Tests: "fake:FILE" = the file holds format, rate, bits (3 x int32) then frames; its end = the stream's end. */
static const char NOPORT[] = "Nothing plugged in";   /* the paused-for-no-port reason (run) */
static char g_uac[256];                  /* guarded by mu */
static int uac_ver, uac_thread;
static eng_uac_t ust;                    /* guarded by mu */

static unsigned eng_uac_native_dop(const uint8_t *in, unsigned frames, int32_t *out) {
    for (unsigned i = 0; i < frames; i++, in += 8)
        for (unsigned h = 0, mk = 0x05; h < 2; h++, mk = 0xfa) {   /* an even count: markers alternate across reads */
            *out++ = (int32_t)(mk << 24 | (unsigned)in[2 * h] << 16 | (unsigned)in[2 * h + 1] << 8);
            *out++ = (int32_t)(mk << 24 | (unsigned)in[4 + 2 * h] << 16 | (unsigned)in[5 + 2 * h] << 8);
        }
    return frames * 2;
}

/* stock's DoP detect (@0x731164-0x7312b8): only at 176.4 / 352.8 kHz (DoP DSD64 / DSD128), the first 33 frames (66
   words) of a read: a zero word -> can't tell (the state stays: silence at a stream's edges doesn't flip it), another
   top byte -> PCM, at least 32 words of each marker -> DoP. 1 DoP, 0 PCM, -1 can't tell */
static int eng_uac_is_dop(unsigned rate, const int32_t *fr, unsigned frames) {
    if ((rate != 176400 && rate != 352800) || frames < 33) return rate == 176400 || rate == 352800 ? -1 : 0;
    int n5 = 0, nf = 0;
    for (unsigned i = 0; i < 66; i++) {
        uint32_t w = (uint32_t)fr[i];
        if (!w) return -1;
        unsigned m = w >> 24;
        if (m == 0x05) n5++; else if (m == 0xfa) nf++; else return 0;
    }
    return n5 >= 32 && nf >= 32;
}

static int uac_changed(int v) { pthread_mutex_lock(&mu); int c = v != uac_ver; pthread_mutex_unlock(&mu); return c; }
static void uac_state(int streaming, unsigned rate, int dop, const int *info, const char *err) {
    pthread_mutex_lock(&mu);
    ust.on = g_uac[0] != 0; ust.streaming = streaming; ust.rate = rate; ust.dop = dop;
    if (info) { ust.format = (unsigned)info[0]; ust.bits = (unsigned)info[2]; }
    snprintf(ust.err, sizeof ust.err, "%s", err ? err : "");
    pthread_mutex_unlock(&mu);
}

static void *uac_run(void *arg) {
    (void)arg;
    static sink_t s;
    static int32_t buf[7680 * 2 + 16], dbuf[7680 * 4 + 32];  /* 10 ms at 768 kHz; native DSD as DoP */
    for (;;) {
        pthread_mutex_lock(&mu);
        char dev[256];
        snprintf(dev, sizeof dev, "%s", g_uac);
        int v = uac_ver;
        if (!dev[0]) {
            pthread_mutex_unlock(&mu);
            sink_close(&s);
            uac_state(0, 0, 0, NULL, NULL);
            pthread_mutex_lock(&mu);
            if (v == uac_ver) pthread_cond_wait(&wake, &mu);
            pthread_mutex_unlock(&mu);
            continue;
        }
        pthread_mutex_unlock(&mu);
        int fake = !strncmp(dev, "fake:", 5), fd = -1;
        for (int i = 0; i < 500 && fd < 0 && !uac_changed(v); i++)    /* stock: "wait uac sa device", 5 s */
            if ((fd = open(fake ? dev + 5 : dev, fake ? O_RDONLY : O_RDWR)) < 0) usleep(10000);
        if (fd < 0) {
            uac_state(0, 0, 0, NULL, "no USB DAC device");
            while (!uac_changed(v)) usleep(100000);
            continue;
        }
        uac_state(0, 0, 0, NULL, NULL);
        static eq_t q, pq;
        q.ver = pq.ver = -1;
        unsigned last_mark = 0xfa;                                      /* the last DoP frame's marker */
        while (!uac_changed(v)) {
            int on = 0, info[16] = {0};
            if (fake) on = read(fd, info, 12) == 12;
            else if (ioctl(fd, 0, &on) || (on > 0 && ioctl(fd, 1, info))) on = 0;
            if (on <= 0) { usleep(100000); continue; }
            unsigned rate = (unsigned)info[1], bytes = ((rate * 8 / 100) + 7) & ~7u;
            if (rate < 8000 || rate > 768000) { usleep(100000); continue; }
            int native = info[0] == 2, dop = native;
            unsigned out_rate = native ? rate * 2 : rate;
            uac_state(1, out_rate, dop, info, NULL);
            fprintf(stderr, "rs2player: usb dac format:%d, rate:%u, bits:%d\n", info[0], rate, info[2]);
            for (;;) {
                if (uac_changed(v)) break;
                ssize_t n = read(fd, buf, bytes);
                if (n == 0 && !fake) { usleep(1000); continue; }
                if (n <= 0) break;                                      /* stream ended */
                unsigned frames = (unsigned)n / 8;
                int32_t *src = buf;
                if (native) { frames = eng_uac_native_dop((const uint8_t *)buf, frames, dbuf); src = dbuf; }
                else {
                    int d = eng_uac_is_dop(rate, buf, frames);
                    if (d >= 0 && d != dop) { dop = d; sink_close(&s); uac_state(1, rate, dop, info, NULL); }
                }
                if (!dop) {          /* stock's DAC chain (@0x732960): the user's PEQ and graphic EQ on PCM, live */
                    pthread_mutex_lock(&mu);
                    int eon = eq_on, ev = eq_ver, db[EQ_BANDS], pv = peq_ver;
                    memcpy(db, eq_db, sizeof db);
                    peq_t peq = g_peq;
                    pthread_mutex_unlock(&mu);
                    eq_stage(&pq, &pq.ver, &peq, pv, &q, eon, ev, db, rate, buf, frames);
                }
                if (OUTS[OUT_ANALOG].card == 0 && !hw_port_set()) {   /* nothing plugged: the board is unpowered and
                                       streaming to it resets the DAP (stock routes S/PDIF then); the host's audio is
                                       dropped */
                    if (s.rate) sink_close(&s);
                    uac_state(1, out_rate, dop, info, NOPORT);
                    continue;
                }
                if (s.rate != out_rate) {
                    char err[160] = "";
                    if (sink_open(&s, out_rate, dop, OUT_ANALOG, err, sizeof err)) {
                        sink_close(&s);
                        uac_state(1, out_rate, dop, info, err);
                        usleep(100000);
                        continue;
                    }
                }
                for (unsigned k = 0; k < frames; k += CHUNK) {
                    unsigned m = frames - k < CHUNK ? frames - k : CHUNK;
                    if (sink_write(&s, src + 2 * k, m)) { sink_close(&s); break; }
                }
                if (frames) last_mark = (uint32_t)src[2 * (frames - 1)] >> 24;
            }
            if (dop && s.rate) {         /* stock (@0x7314d8): a DSD stream ends in DSD silence (0x69), no click */
                static int32_t sil[CHUNK * 2];
                for (unsigned k = 0; k < CHUNK; k++) {       /* the markers go on alternating */
                    uint32_t m = ((k & 1) != 0) == (last_mark == 0xfa) ? 0xfau : 0x05u;
                    sil[2 * k] = sil[2 * k + 1] = (int32_t)(m << 24 | 0x696900u);
                }
                for (unsigned left = out_rate / 25; left; ) {          /* 40 ms */
                    unsigned m = left < CHUNK ? left & ~1u : CHUNK;
                    if (!m || sink_write(&s, sil, m)) break;
                    left -= m;
                }
            }
            sink_stop(&s);
            sink_close(&s);
            uac_state(0, 0, 0, NULL, NULL);
            if (fake) break;                                            /* the file holds one stream */
        }
        close(fd);
        if (fake) while (!uac_changed(v)) usleep(10000);
    }
    return NULL;
}

void eng_uac_set(const char *dev) {
    pthread_mutex_lock(&mu);
    snprintf(g_uac, sizeof g_uac, "%s", dev ? dev : "");
    uac_ver++;
    ust.on = g_uac[0] != 0;
    if (g_uac[0] && !uac_thread) {
        pthread_t t;
        uac_thread = pthread_create(&t, NULL, uac_run, NULL) == 0;
    }
    pthread_cond_broadcast(&wake);
    pthread_mutex_unlock(&mu);
}

void eng_uac_get(eng_uac_t *u) { pthread_mutex_lock(&mu); *u = ust; pthread_mutex_unlock(&mu); }

static void *run(void *arg) {
    (void)arg;
    static dec_t d;
    static sink_t s;
    static eq_t q;
    static mseb_t ms;
    int ms_seen = -1;
    mseb_init(&ms);
    static int32_t buf[CHUNK * 2], pbuf[CHUNK * 4];
    static d2p_t cv;
    static eq_t pq;
    int open = 0, sink_ver = -1, gain_seen = -1, pq_seen = -1, cv_on = 0, faded = 0;
    uint64_t idle_at = 0;
    double gl = 1, gr = 1, fg = 1, fstep = 1;
    q.ver = -1;
    for (;;) {
        pthread_mutex_lock(&mu);
        int cur = state, rl = reload, i = idx, out = g_out, ov = out_ver, eon = eq_on, ev = eq_ver, db[EQ_BANDS];
        int mon = ms_on, mver = ms_ver, mv[MSEB_N];
        memcpy(db, eq_db, sizeof db);
        memcpy(mv, ms_v, sizeof mv);
        double sk = seek_req;
        uint64_t start = rl ? start_req : 0;
        int bal = g_bal, rgm = g_rg, gv = g_ver, d2p = g_dsd_pcm, dgain = g_dsd_gain, fade = g_fade, dvol = g_dvol;
        int pv = peq_ver, fin = fade_in, paus = pausing, uac = g_uac[0] != 0, gapless = g_gapless;
        peq_t peq = g_peq;
        fade_in = 0;
        if (rl) start_req = 0;
        /* nothing plugged: never play through the board (it is unpowered and streaming to it resets the DAP). Paused,
           with the reason; play, seek, skip or restart all land here */
        if (cur == ENG_PLAY && !uac && OUTS[out].card == 0 && !hw_port_set()) {
            state = cur = ENG_PAUSE; pausing = 0;
            snprintf(st.err, sizeof st.err, "%s", NOPORT);
        } else if (cur == ENG_PLAY && !strcmp(st.err, NOPORT)) st.err[0] = 0;
        reload = 0; seek_req = -1;
        char path[600] = "";
        if (i >= 0 && i < nlist) snprintf(path, sizeof path, "%s", list[i]);
        pthread_mutex_unlock(&mu);

        if (rl) {
            if (open) dec_close(&d);
            open = 0;
            if (path[0]) {
                if (dec_open(&d, path) == 0) {
                    open = 1;
                    /* resume: seek before the lock (card I/O; the UI polls st) */
                    int at = start && start < d.total;
                    if (at) dec_seek(&d, start);
                    pthread_mutex_lock(&mu);
                    nfail = 0;
                    snprintf(st.path, sizeof st.path, "%s", path);
                    snprintf(st.title, sizeof st.title, "%s", d.title);
                    snprintf(st.artist, sizeof st.artist, "%s", d.artist);
                    snprintf(st.album, sizeof st.album, "%s", d.album);
                    snprintf(st.codec, sizeof st.codec, "%s", d.codec);
                    st.rate = d.rate; st.bits = d.bits; st.ch = d.ch; st.dsd = d.dsd; st.len = d.total; st.pos = 0;
                    if (strcmp(st.err, NOPORT)) st.err[0] = 0;     /* a new track keeps "nothing plugged" */
                    if (at) st.pos = start;
                    pthread_mutex_unlock(&mu);
                    gain_seen = -1;
                } else {
                    pthread_mutex_lock(&mu);
                    fail_next(!strcmp(d.codec, "DST") ? "DST-compressed DSD not supported: %s" : "cannot decode %s",
                              path);
                    pthread_mutex_unlock(&mu);
                    continue;
                }
            }
        }
        if (uac) cur = ENG_STOP;                 /* USB DAC owns the output: the PCM is closed, nothing plays */
        if (cur != ENG_PLAY || !open) {
            if (cur == ENG_STOP && s.rate) sink_close(&s);
            else sink_stop(&s);
            /* stock: nothing played for 30 s -> output closed, port "none" -> the analog board powers down */
            struct timespec mt;
            clock_gettime(CLOCK_MONOTONIC, &mt);
            uint64_t t = (uint64_t)mt.tv_sec * 1000 + (uint64_t)mt.tv_nsec / 1000000;
            if (!idle_at) idle_at = t;
            else if (!uac && hw_board_on() && t - idle_at >= (uint64_t)conf_get("board_off_ms", 30000)) {
                sink_close(&s);
                hw_board(0);
            }
            /* nothing to play: sleep until a command (every setter signals), at most 1 s (was a 20 ms poll) */
            struct timespec ts;
            clock_gettime(CLOCK_REALTIME, &ts);
            ts.tv_sec += 1;
            pthread_mutex_lock(&mu);
            if (uac || (state == cur && !reload && seek_req < 0)) pthread_cond_timedwait(&wake, &mu, &ts);
            pthread_mutex_unlock(&mu);
            continue;
        }
        idle_at = 0;
        if (sk >= 0) {
            uint64_t f = (uint64_t)(sk * d.total);
            dec_seek(&d, f);
            pthread_mutex_lock(&mu); st.pos = f; pthread_mutex_unlock(&mu);
        }
        int pcm_dsd = d.dsd && d2p, dop = d.dsd && !d2p;      /* DSD as PCM is processed like any PCM */
        unsigned orate = pcm_dsd ? D2P_RATE : d.rate;
        if (pcm_dsd && (!cv_on || cv.dsd != (int)d.dsd)) { d2p_setup(&cv, (int)d.dsd); cv_on = 1; }
        if (!pcm_dsd) cv_on = 0;
        /* track fades: stock only for tracks of at least fade in + fade out */
        int tf = fade && !dop && d.rate && d.total >= (uint64_t)d.rate * 2 * FADE_TRACK_MS / 1000;
        /* a track starts (natural or picked) / a seek: fade in */
        if (rl || sk >= 0) {
            fg = tf ? 0 : 1;
            fstep = 1000.0 / (FADE_TRACK_MS * (double)orate);
        } else if (fin && fade && !dop) {                       /* resume */
            fg = 0;
            fstep = 1000.0 / (FADE_PAUSE_MS * (double)orate);
        }
        /* skip / seek / play: the queued old audio goes at once (natural changes keep it) */
        if (fin) sink_stop(&s);
        if (!fade || dop) fg = 1;
        /* same rate + same DoP-ness + same output keeps the PCM open: gapless across tracks */
        if (s.rate != orate || s.dop != (unsigned)dop || sink_ver != ov) {
            if (rl && !fin && sink_ver == ov) sink_drain(&s, 0);   /* natural change: the old track's tail first */
            sink_close(&s);
            sink_ver = ov;
            char err[160] = "";
            if (sink_open(&s, orate, dop, out, err, sizeof err)) {
                sink_close(&s);
                pthread_mutex_lock(&mu);
                fail_next("output refused: %s", err);
                pthread_mutex_unlock(&mu);
                continue;
            }
            pthread_mutex_lock(&mu); st.out_bits = sink_bits(&s); pthread_mutex_unlock(&mu);
        }
        pthread_mutex_lock(&mu); st.d2p = (unsigned)pcm_dsd; uint64_t pos0 = st.pos; pthread_mutex_unlock(&mu);
        unsigned n = dec_read(&d, CHUNK, buf), src = n;
        if (!n) {
            pthread_mutex_lock(&mu);
            int nx = eng_pick(pmode, nlist, idx, 0, &seed, &shuf);
            if (pmode == ENG_LOOP_ALL && !pwrap && idx == nlist - 1) nx = -1;
            if (nx >= 0) { idx = nx; reload = 1; } else { state = ENG_STOP; st.pos = 0; }
            pthread_mutex_unlock(&mu);
            /* gapless off: stop between tracks; queue end: play the tail */
            if (!gapless || nx < 0) sink_drain(&s, !gapless && nx >= 0);
            if (s.f) fflush(s.f);
            continue;
        }
        int32_t *o = buf;
        if (pcm_dsd) { n = d2p_run(&cv, buf, n, pbuf, pow(10, dgain / 20.0)); o = pbuf; }
        if (mon && !dop && orate <= 96000) {     /* stock MSEB limits: PCM only, <= 96 kHz */
            if (ms_seen != mver || ms.rate != orate) { mseb_set(&ms, mv, orate); ms_seen = mver; }
            mseb_run(&ms, o, n);
        }
        /* stock chain (@0x47f0f8, names @0x906930): MSEB -> PEQ -> graphic EQ; DoP words reach the DAC untouched */
        if (!dop) eq_stage(&pq, &pq_seen, &peq, pv, &q, eon, ev, db, orate, o, n);
        /* balance / ReplayGain / digital volume / fades; neutral = untouched */
        if (!dop) {
            if (gain_seen != gv + 1000 * ov) {
                eng_gain_for(bal, rgm, d.rg, d.rg_has, &gl, &gr);
                if (out != OUT_ANALOG && dvol >= 0) { gl *= eng_dvol_gain(dvol); gr *= eng_dvol_gain(dvol); }
                gain_seen = gv + 1000 * ov;
            }
            double ft = paus ? 0 : 1, step = paus ? 1000.0 / (FADE_PAUSE_MS * (double)orate) : fstep;
            double env = 2, estep = 0;                          /* the track's last 3000 ms: fade out to its end */
            if (tf && pos0 < d.total) {
                env = (double)(d.total - pos0) * 1000.0 / ((double)d.rate * FADE_TRACK_MS);
                estep = 1000.0 / (FADE_TRACK_MS * (double)orate);
            }
            if (gl != 1 || gr != 1 || fg != 1 || ft != 1 || env < 1) gain_run(o, n, gl, gr, &fg, ft, step, env, estep);
            if (paus && fg == 0) faded = 1;      /* faded out: pause once this chunk is queued and played */
        } else if (paus) {                       /* DoP can't be scaled: pause at once */
            pthread_mutex_lock(&mu);
            if (pausing) { pausing = 0; state = ENG_PAUSE; }
            pthread_mutex_unlock(&mu);
        }
        if (sink_write(&s, o, n)) {
            pthread_mutex_lock(&mu);
            snprintf(st.err, sizeof st.err, "write failed: %s", strerror(errno));
            state = ENG_PAUSE;
            pthread_mutex_unlock(&mu);
            sink_close(&s);
            continue;
        }
        pthread_mutex_lock(&mu); st.pos += src; pthread_mutex_unlock(&mu);
        if (faded) {
            faded = 0;
            if (s.pcm) usleep(s.buf_ms * 1000);  /* the queued fade plays out before the drop */
            pthread_mutex_lock(&mu);
            if (pausing) { pausing = 0; state = ENG_PAUSE; }
            pthread_cond_broadcast(&wake);
            pthread_mutex_unlock(&mu);
        }
    }
    return NULL;
}

int eng_start(const char *sink) {
    snprintf(g_sink, sizeof g_sink, "%s", sink ? sink : "");
    seed = (unsigned)time(NULL);
    pthread_t t;
    return pthread_create(&t, NULL, run, NULL);
}

void eng_set_output(int out) {
    pthread_mutex_lock(&mu);
    if (out >= OUT_ANALOG && out <= OUT_USB && out != g_out) { g_out = out; out_ver++; }
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_eq_set(int on, const int *db) {
    pthread_mutex_lock(&mu);
    eq_on = on;
    for (int i = 0; i < EQ_BANDS; i++) eq_db[i] = db[i] < -12 ? -12 : db[i] > 12 ? 12 : db[i];
    eq_ver++;
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_mseb_set(int on, const int *v) {
    pthread_mutex_lock(&mu);
    ms_on = on;
    for (int i = 0; i < MSEB_N; i++) ms_v[i] = v[i] < -100 ? -100 : v[i] > 100 ? 100 : v[i];
    ms_ver++;
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

/* --mseb (tests): run MSEB alone over raw stereo S32LE */
int eng_mseb_file(const char *vals, unsigned rate, const char *in, const char *out) {
    static mseb_t m;
    static int32_t buf[CHUNK * 2];
    int v[MSEB_N] = {0};
    sscanf(vals, "%d,%d,%d,%d,%d,%d,%d,%d,%d,%d", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5], &v[6], &v[7], &v[8], &v[9]);
    mseb_init(&m);
    mseb_set(&m, v, rate);
    FILE *fi = fopen(in, "rb"), *fo = fopen(out, "wb");
    if (!fi || !fo) { perror("mseb"); return 1; }
    size_t n;
    while ((n = fread(buf, 8, CHUNK, fi)) > 0) { mseb_run(&m, buf, (unsigned)n); fwrite(buf, 8, n, fo); }
    fclose(fi); fclose(fo);
    fprintf(stderr, "preamp %.6f dB (on %d) mask %#x\n", m.pre_db, m.pre_on, m.mask);
    return 0;
}

void eng_play_list_at(char *const *paths, int n, int i, uint64_t frame, int paused) {
    pthread_mutex_lock(&mu);
    for (int k = 0; k < nlist; k++) free(list[k]);
    free(list);
    list = calloc(n ? n : 1, sizeof *list);
    int ok = list != NULL;
    for (int k = 0; ok && k < n; k++) ok = (list[k] = strdup(paths[k])) != NULL;
    if (!ok) {                                        /* out of memory: an empty queue, not a NULL to read later */
        for (int k = 0; list && k < n; k++) free(list[k]);
        free(list); list = NULL; n = 0;
    }
    nlist = n;
    idx = i;
    state = !ok ? ENG_STOP : paused ? ENG_PAUSE : ENG_PLAY;
    reload = 1;
    seek_req = -1;
    start_req = frame;
    shuf.pos = -1;                                    /* a new queue: a new shuffle order from this track */
    fade_in = 1; pausing = 0;
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_gain_set(int balance, int replaygain) {
    pthread_mutex_lock(&mu);
    g_bal = balance < -10 ? -10 : balance > 10 ? 10 : balance; g_rg = replaygain; g_ver++;
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_toggle(void) {   /* with fades: the player thread pauses once faded out; a second press cancels it */
    pthread_mutex_lock(&mu);
    if (state == ENG_PLAY && g_fade) pausing = !pausing;
    else if (state == ENG_PLAY) state = ENG_PAUSE;
    else if (nlist) { if (state == ENG_STOP) reload = 1; state = ENG_PLAY; fade_in = 1; pausing = 0; }
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_dsd_set(int pcm, int gain_db) {
    pthread_mutex_lock(&mu);
    g_dsd_pcm = pcm != 0; g_dsd_gain = gain_db < 0 ? 0 : gain_db > 6 ? 6 : gain_db;
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_gapless_set(int on) { pthread_mutex_lock(&mu); g_gapless = on != 0; pthread_mutex_unlock(&mu); }
void eng_fade_set(int on) {
    pthread_mutex_lock(&mu);
    g_fade = on != 0;
    if (!on) pausing = 0;
    pthread_cond_broadcast(&wake);
    pthread_mutex_unlock(&mu);
}
void eng_dvol_set(int pct) {
    pthread_mutex_lock(&mu);
    g_dvol = pct;
    g_ver++;
    pthread_cond_broadcast(&wake);
    pthread_mutex_unlock(&mu);
}
void eng_peq_set(const peq_t *p) {
    pthread_mutex_lock(&mu);
    g_peq = *p;
    peq_ver++;
    pthread_cond_broadcast(&wake);
    pthread_mutex_unlock(&mu);
}

void eng_next(void) {
    pthread_mutex_lock(&mu);
    int nx = eng_pick(pmode, nlist, idx, 1, &seed, &shuf);
    if (nx >= 0) { idx = nx; reload = 1; state = ENG_PLAY; fade_in = 1; pausing = 0; }
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_prev(void) {
    pthread_mutex_lock(&mu);
    if (st.rate && st.pos > 3 * (uint64_t)st.rate) seek_req = 0;        /* >3 s in: restart track */
    else if (pmode == ENG_SHUFFLE && shuf.n == nlist && shuf.pos > 0 && shuf.o[shuf.pos] == idx) {
        idx = shuf.o[--shuf.pos]; reload = 1; state = ENG_PLAY;           /* stock: back through the play order */
    } else if (pmode != ENG_SHUFFLE && idx > 0) { idx--; reload = 1; state = ENG_PLAY; }
    fade_in = 1; pausing = 0;
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_seek(double frac) {
    pthread_mutex_lock(&mu);
    seek_req = frac < 0 ? 0 : frac > 0.999 ? 0.999 : frac;
    fade_in = 1;
    pthread_cond_broadcast(&wake); pthread_mutex_unlock(&mu);
}

void eng_status_get(eng_status *s) {
    pthread_mutex_lock(&mu);
    *s = st;
    s->state = state; s->idx = idx; s->n = nlist;
    pthread_mutex_unlock(&mu);
}

int eng_decode_file(const char *in, const char *out) {
    static dec_t d;
    static int32_t buf[CHUNK * 2];
    if (dec_open(&d, in)) { fprintf(stderr, "cannot decode %s\n", in); return 1; }
    if (getenv("RS2_SEEK")) dec_seek(&d, strtoull(getenv("RS2_SEEK"), NULL, 10));   /* tests: start at that frame */
    FILE *f = fopen(out, "wb");
    if (!f) { perror(out); return 1; }
    uint64_t total = 0;
    unsigned n;
    int bal = 0, rgm = 0;                        /* tests: RS2_GAIN="balance,replaygain" */
    const char *ge = getenv("RS2_GAIN");
    if (ge) sscanf(ge, "%d,%d", &bal, &rgm);
    double gl, gr, fg = 1;
    eng_gain_for(bal, rgm, d.rg, d.rg_has, &gl, &gr);
    int dg = -1, pcm_dsd;                        /* tests: RS2_DSD="gain" = DSD -> PCM at that DSD gain */
    if (getenv("RS2_DSD")) dg = atoi(getenv("RS2_DSD"));
    pcm_dsd = d.dsd && dg >= 0;
    static d2p_t cv;
    static int32_t pbuf[CHUNK * 4];
    if (pcm_dsd) d2p_setup(&cv, (int)d.dsd);
    peq_t pq = {0};                              /* tests: RS2_PEQ="pre10;type,freq,gain10,q100[,on];..." (on: 1) */
    const char *pe = getenv("RS2_PEQ");
    if (pe) {
        pq.on = 1; pq.pre10 = atoi(pe);
        int k = 0;
        for (const char *c = strchr(pe, ';'); c && k < PEQ_BANDS; c = strchr(c + 1, ';'), k++) {
            pq.en[k] = 1;
            sscanf(c + 1, "%d,%d,%d,%d,%d", &pq.type[k], &pq.freq[k], &pq.gain10[k], &pq.q100[k], &pq.en[k]);
        }
    }
    static eq_t peq;
    peq_setup(&peq, &pq, pcm_dsd ? D2P_RATE : d.rate);
    while ((n = dec_read(&d, CHUNK, buf))) {
        int32_t *o = buf;
        if (pcm_dsd) { n = d2p_run(&cv, buf, n, pbuf, pow(10, dg / 20.0)); o = pbuf; }
        if (!d.dsd || pcm_dsd) {
            if (pq.on) eq_run(&peq, o, n);
            if (gl != 1 || gr != 1) gain_run(o, n, gl, gr, &fg, 1, 0, 2, 0);
        }
        fwrite(o, 8, n, f); total += n;
    }
    fclose(f);
    for (int k = 0; k < 4; k++) if (d.rg_has[k]) printf("rg%d %.4f\n", k, d.rg[k]);
    printf("%s rate %u ch %u bits %u dsd %u frames %llu len %llu title \"%s\" artist \"%s\" album \"%s\"\n", d.codec,
           pcm_dsd ? D2P_RATE : d.rate, d.ch, d.bits, d.dsd, (unsigned long long)total, (unsigned long long)d.total,
           d.title, d.artist, d.album);
    dec_close(&d);
    return 0;
}
