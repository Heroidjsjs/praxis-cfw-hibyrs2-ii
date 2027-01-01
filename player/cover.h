/* album art for rs2player: embedded picture (libavformat attached_pic), else cover/folder/front.jpg|png in the folder.
 * Decoded and scaled on a background thread; RGB565, center-cropped square. */
#pragma once
#include <stdint.h>

/* queue a job: src = an audio file / "x.cue#N" (embedded first, then its folder) or a folder (is_dir).
 * Row jobs (slot > 0) go through the cache: a folder's art, or given a file, that file's embedded picture only.
 * tag is returned with the result (caller's own id); size = square edge in px. Newer jobs with the same slot
 * replace older pending ones (slot 0 = now playing, others = list rows). */
void cover_request(int slot, const char *src, int is_dir, int size, uintptr_t tag);
void cover_roots(const char *roots);              /* "a:b:c": a folder under one caches its covers in <root>/.rs2art */
/* fill the cache for these folders (size px) while no job waits; replaces the previous list */
void cover_prefetch(const char *const *dirs, int n, int size);
void cover_cancel_rows(void);                    /* drop pending row jobs (list rebuilt) */
void cover_prune_rows(int (*keep)(uintptr_t tag));   /* drop pending row jobs keep() says no to (rows scrolled away) */
/* fetch one finished job: returns 1 and fills px (malloc'd size*size RGB565, NULL = no art) */
int  cover_poll(int *slot, uintptr_t *tag, uint16_t **px, int *size);
/* worker counters: RAM hits, cache file reads, decodes, cache file writes (artstat) */
void cover_stats(int v[4]);
/* synchronous load (tests, cache fill); is_dir 2: a file's embedded picture only; returns malloc'd RGB565 or NULL */
uint16_t *cover_load(const char *src, int is_dir, int size);
/* an image file (jpg / png) centre-cropped and scaled to w x h RGB565, synchronous; malloc'd, NULL = unreadable */
uint16_t *cover_picture(const char *path, int w, int h);
