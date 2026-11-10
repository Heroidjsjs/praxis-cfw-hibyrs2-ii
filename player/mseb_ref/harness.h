/* Loads HiBy's stock hiby_player (non-PIE MIPS) at its link addresses inside this process and calls its MSEB
 * module functions directly — reference only, to check rs2player's reimplementation. Runs under qemu-mipsel. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include "slots.h"

static void trap(void) { fprintf(stderr, "unexpected PLT call\n"); abort(); }
static int host_log(const char *a, const char *b, ...) { (void)a; (void)b; return 0; }
static void *host_fns[64];

static void hiby_load(const char *path) {
    if (sizeof(void *) != 4) abort();
    int fd = open(path, O_RDONLY);
    if (fd < 0) { perror(path); exit(1); }
    if (mmap((void *)0x400000, 0x4e0000, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_FIXED | MAP_PRIVATE | MAP_ANONYMOUS, -1, 0) == MAP_FAILED ||
        mmap((void *)0x8e0000, 0xd6000, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_FIXED | MAP_PRIVATE | MAP_ANONYMOUS, -1, 0) == MAP_FAILED) {
        perror("mmap"); exit(1);
    }
    if (pread(fd, (void *)0x400000, 0x4df880, 0) != 0x4df880 || pread(fd, (void *)0x8e0000, 0x6d540, 0x4e0000) != 0x6d540) {
        fprintf(stderr, "%s: not the RS2 II stock hiby_player this was built for\n", path); exit(1);
    }
    close(fd);
    for (unsigned i = 0; i < sizeof SLOTS / sizeof *SLOTS; i++)
        *(void **)SLOTS[i].a = SLOTS[i].fn ? SLOTS[i].fn : (void *)trap;
    for (int i = 0; i < 64; i++) host_fns[i] = (void *)trap;
    host_fns[224 / 4] = (void *)host_log;
    *(void **)0x958ed4 = host_fns;                 /* module host: +224 = log */
    __builtin___clear_cache((char *)0x400000, (char *)0x8e0000);
}

typedef int (*fn1)(void *);
typedef int (*fn2)(void *, void *);
typedef int (*fn3)(void *, const char *, long);
#define H_CONSTRUCT ((fn1)0x6293e0)
#define H_SET ((fn3)0x629bc0)
#define H_PROCESS ((fn2)0x628dac)
#define H_SETF ((fn2)0x628300)
#define H_COEF ((fn1)0x628588)
#define INST_SIZE 0x3738
