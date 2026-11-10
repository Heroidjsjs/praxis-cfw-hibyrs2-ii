/* msebref HIBY_PLAYER "v0,..,v9" RATE IN OUT — run the stock MSEB module on raw S32LE stereo (reference for tests).
 * Loads HiBy's own hiby_player at its link addresses; build static for mipsel with -Wl,-Ttext-segment=0x20000000
 * and run under qemu-mipsel (or on the device). Never shipped in the CFW. */
#include "harness.h"
static const char *names[] = {"master_temp", "bass0", "bass1", "thickness", "vocal", "female", "male_vocal",
                              "female_vocal", "instruments", "air"};
static void run(unsigned char *m, int32_t *buf, unsigned bytes) {
    int bs[8] = {0};
    bs[3] = (int)(intptr_t)buf; bs[5] = 0; bs[6] = (int)bytes;
    H_PROCESS(m, bs);
}
int main(int argc, char **argv) {
    if (argc != 6) { fprintf(stderr, "usage: msebref HIBY_PLAYER v0,..,v9 RATE IN OUT\n"); return 64; }
    hiby_load(argv[1]);
    unsigned char *m = aligned_alloc(16, INST_SIZE + 64);
    memset(m, 0, INST_SIZE + 64);
    H_CONSTRUCT(m);
    m[106] = 2;
    *(int *)(m + 112) = atoi(argv[3]);
    static int32_t buf[4096];
    run(m, buf, 64 * 8);                          /* sets every band's sample rate, as playback would */
    int v[10] = {0};
    sscanf(argv[2], "%d,%d,%d,%d,%d,%d,%d,%d,%d,%d", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5], &v[6], &v[7], &v[8], &v[9]);
    for (int i = 0; i < 10; i++) H_SET(m, names[i], v[i]);
    for (int f = 0; f < 64; f++)                   /* fresh filter state: x1 x2 y1 y2 of every biquad */
        for (int k = 0; k < 4; k++) *(double *)(m + 256 + 192 * f + (int[]){152, 160, 176, 184}[k]) = 0;
    FILE *in = fopen(argv[4], "rb"), *out = fopen(argv[5], "wb");
    size_t n;
    while ((n = fread(buf, 8, 2048, in)) > 0) { run(m, buf, (unsigned)n * 8); fwrite(buf, 8, n, out); }
    fprintf(stderr, "preamp %.6f dB (on %d) mask %#x\n", *(float *)(m + 228), *(int *)(m + 220), *(int *)(m + 252));
    fclose(out);
    return 0;
}
