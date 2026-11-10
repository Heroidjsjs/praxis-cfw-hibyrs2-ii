/* rs2player audio engine: decode.c -> stereo S32 (optional MSEB, EQ) -> tinyalsa (or a raw file for tests) */
#pragma once
#include <stdint.h>
#include <stddef.h>

enum { ENG_STOP, ENG_PLAY, ENG_PAUSE };
enum { ENG_ORDER, ENG_LOOP_ALL, ENG_REPEAT_ONE, ENG_SHUFFLE };   /* play modes */
enum { OUT_ANALOG, OUT_SPDIF, OUT_USB };   /* ot_devices.json: card 0 dev 0 / card 0 dev 1 (<=192 kHz) / card 3 */
#define EQ_BANDS 10
#define PEQ_BANDS 9                    /* stock PEQ: 9 bands, low shelf / peak / high shelf, freq, gain, Q, pre-amp */
#define D2P_RATE 176400                /* DSD -> PCM output rate (DSD64 / 16, DSD128 / 32, DSD256 / 64) */
enum { PEQ_LS, PEQ_PK, PEQ_HS };
typedef struct { int on, type[PEQ_BANDS], freq[PEQ_BANDS], gain10[PEQ_BANDS], q100[PEQ_BANDS], pre10; } peq_t;
extern const int eq_freq[EQ_BANDS];

typedef struct {
    int state, idx, n;                 /* playlist position */
    char path[600], title[256], artist[256], album[256], codec[16], err[160];
    unsigned rate, bits, ch, dsd, out_bits; /* source format (dsd = 64/128/256, rate = DoP rate); out_bits = PCM container */
    unsigned d2p;                      /* DSD converted to PCM at D2P_RATE (Play > DSD output mode = PCM) */
    uint64_t pos, len;                 /* frames */
} eng_status;

int  eng_playable(const char *name);
int  eng_start(const char *sink);      /* NULL/"" = ALSA ($RS2_PCM="card,dev" overrides analog); "file:/path" = raw S32LE */
void eng_set_output(int out);          /* OUT_*: reopens the PCM */
void eng_eq_set(int on, const int *db);/* EQ_BANDS gains in dB (-12..12); never applied to DoP */
void eng_mseb_set(int on, const int *v);  /* MSEB_N sliders -100..100 (mseb.h); PCM <= 96 kHz, before the EQ */
void eng_play_list_at(char *const *paths, int n, int idx, uint64_t frame, int paused);   /* resume */
/* balance -10..10 dB (negative: right quieter, positive: left quieter); replaygain 0 off, 1 track, 2 album.
   PCM only, never DoP; both neutral = no processing (bit-perfect) */
void eng_gain_set(int balance, int replaygain);
void eng_gain_for(int balance, int replaygain, const float *rg, const unsigned char *has, double *gl, double *gr);
void eng_dsd_set(int pcm, int gain_db);   /* DSD output: 0 DoP (bit-exact), 1 PCM; gain 0..6 dB (PCM: digital) */
void eng_fade_set(int on);             /* stock "Crossfade": 3 s track fade in / out, 3 s after a seek, 300 ms pause */
void eng_dvol_set(int pct);            /* S/PDIF + USB out: -1 = full level (bit-perfect), else digital volume */
void eng_peq_set(const peq_t *p);      /* PCM only; all bands 0 dB and pre-amp 0 = untouched */
double eng_dvol_gain(int pct);         /* the curve: 100 % = 0 dB, 0.6 dB per %, 0 = mute */
void eng_toggle(void);
void eng_next(void);
void eng_prev(void);
void eng_seek(double frac);
void eng_gapless_set(int on);           /* off: the output plays out and stops at each track end (stock gapless_play) */
void eng_set_mode(int mode);           /* ENG_ORDER... */
int  eng_pick(int mode, int n, int i, int manual, unsigned *seed);   /* next index or -1; exposed for tests */
void eng_status_get(eng_status *s);

/* USB DAC (stock usb_dac_init): the host's stream from dev (/dev/uac_sa; "fake:FILE" in tests) to the analog out.
   While on, the library player is held stopped and its PCM closed. NULL / "" = off. */
typedef struct { int on, streaming, dop; unsigned rate, format, bits; char err[96]; } eng_uac_t;
void eng_uac_set(const char *dev);
void eng_uac_get(eng_uac_t *u);
int  eng_uac_is_dop(const int32_t *st, unsigned frames);   /* exposed for tests */

/* used by --decode (tests): same decoder path, stereo S32 frames */
int  eng_decode_file(const char *in, const char *out);
int  eng_mseb_file(const char *vals, unsigned rate, const char *in, const char *out);
