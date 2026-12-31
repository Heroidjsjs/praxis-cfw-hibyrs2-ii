/* Tests only: linked into out/rs2player-failalloc (FAILALLOC=1 sh build.sh, with -g), never into the player.
   Every malloc / calloc / realloc / strdup call in the linked code (ld --wrap; libc's own internal calls are not
   seen) goes through here. RS2_FAIL_TRACE=1 prints each call's site ("failalloc 0xaddr", addr2line turns it into a
   function); RS2_FAIL_SITE=0xaddr makes that site's RS2_FAIL_NTH-th call (default 1) return NULL, once, as running out
   of memory would. A site is one line in one thread's code path, so the choice holds from run to run. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

void *__real_malloc(size_t n);
void *__real_calloc(size_t k, size_t n);
void *__real_realloc(void *p, size_t n);
char *__real_strdup(const char *s);

static uintptr_t site = 1;                     /* 1: not read yet */
static long nth, seen;
static int trace;

static int fail(void *at) {
    if (site == 1) {
        const char *s = getenv("RS2_FAIL_SITE"), *n = getenv("RS2_FAIL_NTH");
        site = s ? (uintptr_t)strtoull(s, NULL, 16) : 0;
        nth = n ? atol(n) : 1;
        trace = getenv("RS2_FAIL_TRACE") != NULL;
    }
    if (trace) fprintf(stderr, "failalloc %p\n", at);
    if (!site || (uintptr_t)at != site || __atomic_add_fetch(&seen, 1, __ATOMIC_SEQ_CST) != nth) return 0;
    fprintf(stderr, "failalloc: failing %p\n", at);   /* the test checks the failure did happen */
    return 1;
}

void *__wrap_malloc(size_t n) { return fail(__builtin_return_address(0)) ? NULL : __real_malloc(n); }
void *__wrap_calloc(size_t k, size_t n) { return fail(__builtin_return_address(0)) ? NULL : __real_calloc(k, n); }
void *__wrap_realloc(void *p, size_t n) { return fail(__builtin_return_address(0)) ? NULL : __real_realloc(p, n); }
char *__wrap_strdup(const char *s) { return fail(__builtin_return_address(0)) ? NULL : __real_strdup(s); }

/* RS2_FAIL_PATH=text: a stat() / fstatat() / opendir() whose path holds it, in the thread named RS2_FAIL_THREAD
   (rs2-cover, rs2-scan), ends that thread only, as the DAP's kernel did (a BUG under stat, 2026-12-03): the process
   runs on without it */
int __real_stat(const char *p, struct stat *s);
int __real_fstatat(int d, const char *p, struct stat *s, int fl);
DIR *__real_opendir(const char *p);
static void stat_dies(const char *p) {
    const char *k = getenv("RS2_FAIL_PATH"), *t = getenv("RS2_FAIL_THREAD");
    char me[16] = "";
    prctl(PR_GET_NAME, me);
    if (k && *k && strstr(p, k) && t && !strcmp(me, t)) {
        fprintf(stderr, "failalloc: thread ends at %s\n", p);
        syscall(SYS_exit, 0);
    }
}
int __wrap_stat(const char *p, struct stat *s) { stat_dies(p); return __real_stat(p, s); }
int __wrap_fstatat(int d, const char *p, struct stat *s, int fl) { stat_dies(p); return __real_fstatat(d, p, s, fl); }
DIR *__wrap_opendir(const char *p) { stat_dies(p); return __real_opendir(p); }
