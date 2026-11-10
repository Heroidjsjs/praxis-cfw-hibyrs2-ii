/* MSEB — HiBy's 10-slider tonal tuner, reimplemented from the stock hiby_player (RS2 II fw) module "MSEB".
 * Same bands, same RBJ biquads, same automatic preamp, same float32 signal path (see mseb.c for the table).
 * Applied to S32 stereo PCM up to 96 kHz (stock limit); never to DoP. */
#pragma once
#include <stdint.h>

#define MSEB_N 10   /* temperature, bass ext, bass texture, thickness, vocals, female overtones,
                       sibilance LF, sibilance HF, impulse response, air — slider values -100..100 */
extern const char *const mseb_name[MSEB_N];

typedef struct {
    int v[MSEB_N];
    unsigned rate, mask;
    int pre_on;
    float pre_db, pre_gain;
    float c[13][5];        /* b0 b1 b2 a1 a2 (rounded to float like the stock loop) */
    float z[13][2][4];     /* x1 x2 y1 y2 per channel */
} mseb_t;

void mseb_init(mseb_t *m);
void mseb_set(mseb_t *m, const int *v, unsigned rate);   /* recomputes bands + preamp; keeps filter state */
void mseb_run(mseb_t *m, int32_t *st, unsigned frames);  /* stereo interleaved, in place */
