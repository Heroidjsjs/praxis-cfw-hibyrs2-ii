/* rs2player decoders -> stereo S32 frames, left-justified.
 * FLAC/WAV/AIFF/MP3: dr_libs. APE/AAC/ALAC/WMA/Ogg Vorbis/Opus/WavPack/TTA/MKA: ffmpeg (decoders only).
 * DSF/DFF: DoP (24-bit DoP words in the top 3 bytes; out rate = DSD rate / 16). CUE: "<file>.cue#N" = N-th audio track.
 * SACD ISO (plain DSD areas): "<file>.iso#N" = N-th track, DoP; cue_read lists an ISO's tracks like a cue sheet. */
#pragma once
#include <stdint.h>
#include <stdio.h>

#define DEC_CHUNK 2048   /* max frames per dec_read */

enum { K_FLAC = 1, K_WAV, K_MP3, K_FF, K_DSF, K_DFF, K_ISO };   /* dec_t.kind; 0 = closed */
typedef struct {
    /* K_FLAC, K_WAV (also AIFF), K_MP3, K_FF (ffmpeg), K_DSF, K_DFF, K_ISO (SACD track) */
    int kind;
    void *h;                         /* decoder state (kind-specific) */
    unsigned rate, ch, bits, dsd;    /* dsd: 64/128/256 for DSD sources (rate is then the DoP rate) */
    uint64_t total;                  /* frames (of the CUE track when cued) */
    char codec[16], title[256], artist[256], album[256];
    float rg[4];                     /* ReplayGain: track gain dB, track peak, album gain dB, album peak */
    unsigned char rg_has[4];
    char lyrics[8192];               /* LYRICS / UNSYNCEDLYRICS tag (LRC or plain text), "" if none */
    uint64_t cue_start, cue_pos;     /* cued: frame offset in the underlying file, frames read */
    int cued;
} dec_t;

typedef struct { char file[512], title[256], perf[256]; unsigned start75; } cue_track;

typedef struct { char title[256], artist[256], album[256], aartist[256], genre[128]; int track, disc; } dff_tag;
/* DFF: "ID3 " chunk (ID3v2.2-2.4), else DIIN DITI / DIAR; 0 = read */
int      dff_tags(const char *path, dff_tag *t);
int      dec_playable(const char *name);
int      dec_is_cue(const char *name);     /* a cue sheet or a SACD ISO: both list tracks */
#define  CUE_MAX 100                       /* tracks read from one cue sheet */
int      dec_open(dec_t *d, const char *path);
unsigned dec_read(dec_t *d, unsigned frames, int32_t *out);   /* returns frames; 0 = end */
void dec_dop_silence(int32_t *out, unsigned frames);   /* DoP idle frames (DSD silence), markers in sequence */
void     dec_seek(dec_t *d, uint64_t frame);
void     dec_close(dec_t *d);
/* parse a .cue: audio tracks in order, file paths resolved against the cue's folder; returns count */
int      cue_read(const char *cue, char *album, size_t albumn, char *perf, size_t perfn, cue_track *t, int max);
