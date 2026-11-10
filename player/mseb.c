/* MSEB, reimplemented from HiBy's stock RS2 II player (module "MSEB", hiby_player 0x628300-0x62a2c0).
 * Reverse-engineered facts (all checked against the stock code running under qemu, see mseb_ref/):
 *  - 13 RBJ-cookbook biquads (Q form). Types: 0 low shelf, 1 peaking, 2 high shelf. gain 0 = band off.
 *  - "Overall temperature" drives 4 high shelves at 33/231/1617/11319 Hz together, -0.06 dB per step;
 *    every other slider drives one band: gain = slider * scale dB.
 *  - automatic preamp: the summed response (dB) at 128 log-spaced points 20 Hz..20 kHz is weighted and a
 *    10-step bisection in -100..100 dB picks the offset where positive excess / negative excess <= 0.2.
 *  - signal path: int32 -> float, x preamp, biquads in float32 ((b0x+b1x1)+b2x2)-(a1y1+a2y2), -> int32 truncated.
 * Deliberate difference: with every slider at 0 stock still round-trips through float; here it is bypassed. */
#include "mseb.h"
#include <math.h>
#include <string.h>

const char *const mseb_name[MSEB_N] = {"Overall Temperature", "Bass extension", "Bass texture", "Note thickness",
                                       "Vocals", "Female overtones", "Sibilance LF", "Sibilance HF",
                                       "Impulse response", "Air"};

static const struct { double f; float q; int type; } BAND[13] = {
    {33, 0.4425f, 2},  {231, 0.4425f, 2},   {1617, 0.4425f, 2},  {11319, 0.4425f, 2},
    {70, 0.7289f, 0},  {100, 0.8571f, 1},   {200, 0.6667f, 1},   {650, 0.4041f, 1},  {3000, 1.414f, 1},
    {5800, 0.9991f, 1}, {9200, 0.9991f, 1}, {7500, 0.4041f, 1},  {10000, 0.7289f, 2}};
static const float SCALE[MSEB_N] = {-0.06f, 0.25f, 0.2f, 0.12f, 0.125f, 0.1f, 0.1f, 0.1f, 0.1f, 0.25f};

static double two_pi(void) {   /* stock constant: 0x401921fb54442d11, a hair below 2*M_PI */
    union { uint64_t u; double d; } k = {0x401921fb54442d11ull};
    return k.d;
}

/* normalized b0 b1 b2 a1 a2 in double, as the stock coefficient routine (0x628300 + 0x628588) */
static void coef(int b, double gain, double fs, double c[5]) {
    if (gain == 0) { c[0] = 1; c[1] = c[2] = c[3] = c[4] = 0; return; }
    double A = pow(10.0, gain / 40.0), w = two_pi() * BAND[b].f / fs, s = sin(w), cs = cos(w);
    double Q = BAND[b].q, al = s / (Q + Q), a0, a1, a2, b0, b1, b2;
    if (BAND[b].type == 1) {
        b0 = A * al + 1; b1 = cs * -2.0; b2 = 1 - A * al; a0 = al / A + 1; a1 = b1; a2 = 1 - al / A;
    } else {
        double r = sqrt(A), am = A - 1, ap = A + 1, k = 2 * r * al;
        if (BAND[b].type == 2) {
            b0 = A * (ap + am * cs + k); b1 = -2 * A * (am + ap * cs); b2 = A * (ap + am * cs - k);
            a0 = ap - am * cs + k; a1 = 2 * (am - ap * cs); a2 = ap - am * cs - k;
        } else {
            b0 = A * (ap - am * cs + k); b1 = 2 * A * (am - ap * cs); b2 = A * (ap - am * cs - k);
            a0 = ap + am * cs + k; a1 = -2 * (am + ap * cs); a2 = ap + am * cs - k;
        }
    }
    c[0] = b0 / a0; c[1] = b1 / a0; c[2] = b2 / a0; c[3] = a1 / a0; c[4] = a2 / a0;
}

static float band_gain(const int *v, int b) { return (float)v[b < 4 ? 0 : b - 3] * SCALE[b < 4 ? 0 : b - 3]; }

/* stock 0x6290b4 + 0x629644 */
static void preamp(mseb_t *m, double fs) {
    float resp[128] = {0}, w[128];
    for (int b = 0; b < 13; b++) {
        if (!(m->mask >> b & 1)) continue;
        double c[5];
        coef(b, band_gain(m->v, b), fs, c);
        for (int i = 0; i < 128; i++) {
            float x = (float)i * 3.0f / 128.0f + 1.30103004f;
            double f = (float)pow(10.0, (double)x), ww = f * two_pi() / fs, cw = cos(ww), c2w = cos(ww + ww);
            double b0 = c[0], b1 = c[1], b2 = c[2], a1 = c[3], a2 = c[4];
            double num = ((b0 * b0 + b1 * b1) + b2 * b2) + (b0 * b1 + b1 * b2 + (b0 * b1 + b1 * b2)) * cw +
                         (b0 + b0) * b2 * c2w;
            double den = ((a1 * a1 + 1.0) + a2 * a2) + ((a1 * a2 + a1) + (a1 * a2 + a1)) * cw + (a2 + a2) * c2w;
            resp[i] += (float)(log10(sqrt(num / den)) * 20.0);
        }
    }
    for (int i = 0; i < 30; i++) w[i] = (float)i / 29.0f + 1.0f;
    for (int k = 98, i = 30; k > 0; k--, i++) w[i] = (float)k / 99.0f * 1.5f + 0.5f;
    float lo = -100, hi = 100, mid = 0;
    for (int it = 0; it < 10; it++) {
        mid = (hi + lo) * 0.5f;
        float pos = 0, neg = 0;
        for (int i = 0; i < 128; i++) {
            float t = (mid + resp[i]) * w[i];
            if (t < 0) neg -= t; else pos += t;
        }
        if (neg < 1e-6f || 0.2f < pos / neg) hi = mid; else lo = mid;
    }
    m->pre_on = 1;
    m->pre_db = mid;
    m->pre_gain = (float)pow(10.0, (double)(mid / 20.0f));
}

void mseb_init(mseb_t *m) { memset(m, 0, sizeof *m); m->pre_gain = 1; }

void mseb_set(mseb_t *m, const int *v, unsigned rate) {
    if (rate != m->rate) memset(m->z, 0, sizeof m->z);
    memcpy(m->v, v, sizeof m->v);
    m->rate = rate; m->mask = 0;
    for (int b = 0; b < 13; b++) {
        double c[5];
        if (band_gain(v, b) != 0) m->mask |= 1u << b;
        coef(b, band_gain(v, b), (float)rate, c);
        for (int k = 0; k < 5; k++) m->c[b][k] = (float)c[k];
    }
    if (m->mask) preamp(m, (float)rate);
    else { m->pre_on = 0; m->pre_db = 0; m->pre_gain = 1; }
}

void mseb_run(mseb_t *m, int32_t *st, unsigned frames) {
    if (!m->mask) return;
    static float buf[8192];
    if (frames > 4096) frames = 4096;
    for (unsigned i = 0; i < frames * 2; i++) buf[i] = m->pre_on ? m->pre_gain * (float)st[i] : (float)st[i];
    for (int b = 0; b < 13; b++) {
        if (!(m->mask >> b & 1)) continue;
        const float *c = m->c[b];
        for (int ch = 0; ch < 2; ch++) {
            float *z = m->z[b][ch], x1 = z[0], x2 = z[1], y1 = z[2], y2 = z[3];
            for (unsigned i = ch; i < frames * 2; i += 2) {
                float x = buf[i], y = ((c[0] * x + c[1] * x1) + c[2] * x2) - (c[3] * y1 + c[4] * y2);
                x2 = x1; x1 = x; y2 = y1; y1 = y;
                buf[i] = y;
            }
            z[0] = x1; z[1] = x2; z[2] = y1; z[3] = y2;
        }
    }
    for (unsigned i = 0; i < frames * 2; i++) {
        float x = buf[i];
        st[i] = x != x ? 0 : x >= 2147483648.0f ? INT32_MAX : x <= -2147483648.0f ? INT32_MIN : (int32_t)x;
    }
}
