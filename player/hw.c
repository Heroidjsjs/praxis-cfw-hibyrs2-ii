#include "hw.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <tinyalsa/asoundlib.h>
#include <pthread.h>
#include <errno.h>
#include <sys/klog.h>
#include <sys/syscall.h>
#include <unistd.h>

#define DARWIN "/sys/devices/platform/jz-spi0.0/spi_master/spi0/spi0.0"
#define BACKLIGHT "/sys/class/backlight/backlight_pwm0"
#define MAXF 32

static struct mixer *mx;
static char ftitle[MAXF][96], fpath[MAXF][256];
static int nfilt;

const char *hw_path(const char *p) {
    /* per thread: the cover worker calls this too. A shared ring let the main thread overwrite the worker's slot, and
       the thumbnail cache once took "/data/rs2player.conf" as its folder (mkdir'd it, so the conf file couldn't
       exist) */
    static __thread char b[4][512];
    static __thread int k;
    const char *r = getenv("RS2_SYSROOT");
    k = (k + 1) & 3;
    snprintf(b[k], sizeof b[k], "%s%s", r ? r : "", p);
    return b[k];
}

static int write_str(const char *p, const char *s);
static int read_int(const char *p, int def) {
    FILE *f = fopen(hw_path(p), "r");
    int v = def;
    if (f) { if (fscanf(f, "%d", &v) != 1) v = def; fclose(f); }
    return v;
}

int hw_read(const char *p, char *buf, int n) { return hw_read_abs(hw_path(p), buf, n); }
int hw_read_abs(const char *path, char *buf, int n) {   /* first line of the file at path itself, -1 if absent */
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    if (!fgets(buf, n, f)) buf[0] = 0;
    fclose(f);
    buf[strcspn(buf, "\n")] = 0;
    return 0;
}

int hw_read_int(const char *p, int def) { return read_int(p, def); }
int hw_write(const char *p, const char *s) { return write_str(p, s); }

static int write_str(const char *p, const char *s) {
    FILE *f = fopen(hw_path(p), "w");
    if (!f) return -1;
    int ok = fputs(s, f) >= 0;
    return (fclose(f) == 0 && ok) ? 0 : -1;
}

/* filter.json lists title/path pairs; paths point at the card, the .bin files ship in /usr/resource/filter */
static void load_filters(void) {
    FILE *f = fopen(hw_path("/usr/resource/filter/filter.json"), "r");
    if (!f) return;
    char line[512], title[96] = "";
    while (fgets(line, sizeof line, f) && nfilt < MAXF) {
        char *q;
        if ((q = strstr(line, "\"title\"")))
            sscanf(strchr(q + 7, '"') ? strchr(q + 7, '"') + 1 : "", "%95[^\"]", title);
        if ((q = strstr(line, "\"path\"")) && title[0]) {
            char p[256] = "";
            sscanf(strchr(q + 6, '"') ? strchr(q + 6, '"') + 1 : "", "%255[^\"]", p);
            const char *base = strrchr(p, '/');
            snprintf(ftitle[nfilt], sizeof ftitle[0], "%s", title);
            snprintf(fpath[nfilt], sizeof fpath[0], "/usr/resource/filter/%s", base ? base + 1 : p);
            nfilt++;
            title[0] = 0;
        }
    }
    fclose(f);
}

void hw_init(void) {
    const char *c = getenv("RS2_MIXER_CARD");
    int card = c ? atoi(c) : 0;
    if (card >= 0) mx = mixer_open((unsigned)card);
    load_filters();
}

static struct mixer_ctl *ctl(const char *name) { return mx ? mixer_get_ctl_by_name(mx, name) : NULL; }

/* On the RS2 II these are INTEGER controls; meanings from the stock player (ot_device_analog_switch_port, the
 * pull-down gain icons gain_l/m/h = 0/1/2). Value 0 / 5 = no port. ENUM controls (other boards) use their own names. */
static const struct { const char *ctl; int n, val[4]; const char *name[4]; } NAMED[] = {
    {CTL_PORT, 4, {2, 1, 3, 7}, {"3.5 mm headphone", "3.5 mm line out", "4.4 mm balanced", "4.4 mm balanced line out"}},
    {CTL_GAIN, 3, {0, 1, 2}, {"Low", "Medium", "High"}},
};

static int named(const char *name) {
    for (unsigned i = 0; i < sizeof NAMED / sizeof *NAMED; i++) if (!strcmp(NAMED[i].ctl, name)) return (int)i;
    return -1;
}

static int is_enum(struct mixer_ctl *c) { return mixer_ctl_get_type(c) == MIXER_CTL_TYPE_ENUM; }

/* the output port has names without a mixer too (it is remembered then: hw_enum_set), so its choices can be shown */
static int port_only(const char *name, struct mixer_ctl *c) { return !c && !strcmp(name, CTL_PORT); }
int hw_enum_count(const char *name) {
    struct mixer_ctl *c = ctl(name);
    if (port_only(name, c)) return NAMED[named(name)].n;
    if (!c) return -1;
    if (is_enum(c)) return (int)mixer_ctl_get_num_enums(c);
    return named(name) >= 0 ? NAMED[named(name)].n : -1;
}

const char *hw_enum_name(const char *name, int i) {
    struct mixer_ctl *c = ctl(name);
    if (i < 0 || (!c && !port_only(name, c))) return "";
    if (c && is_enum(c)) return mixer_ctl_get_enum_string(c, (unsigned)i);
    int k = named(name);
    return k >= 0 && i < NAMED[k].n ? NAMED[k].name[i] : "";
}

/* Analog board power, as stock (ot_device, CloseDelay 30): the driver powers the hifi board (bldo1 3.3 V, bldo2 1.8 V,
 * dldo2 0.95 V: FPGA, DAC, amplifiers) for any port value but 0 / 5 / 6, and re-initialises the FPGA itself on power-up
 * (hm200_enable). Stock keeps "none" (5) while nothing plays and writes the port only to play; the CFW kept the port
 * set from boot, i.e. the board powered all the time. Here the chosen port is remembered and written only while the
 * board is on (hw_board, from the engine). */
static pthread_mutex_t port_mu = PTHREAD_MUTEX_INITIALIZER;
static int port_sel, board = -1;
#define PORT_NONE 5
static int port_write(void) {
    struct mixer_ctl *c = ctl(CTL_PORT);
    if (!c || is_enum(c)) return c ? mixer_ctl_set_value(c, 0, port_sel) : -1;
    return mixer_ctl_set_value(c, 0,
            board == 1 && port_sel >= 0 && port_sel < NAMED[0].n ? NAMED[0].val[port_sel] : PORT_NONE);
}
void hw_board(int on) {
    pthread_mutex_lock(&port_mu);
    if (on != board) {
        board = on;
        port_write();
        if (on) {                          /* the volume chip sits on the board: put its last values back */
            const char *n[] = {CTL_GAIN, "Left Playback Volume", "Right Playback Volume"};
            for (int i = 0; i < 3; i++) {
                struct mixer_ctl *c = ctl(n[i]);
                if (c) mixer_ctl_set_value(c, 0, mixer_ctl_get_value(c, 0));
            }
        }
        fprintf(stderr, "rs2player: analog board %s\n", on ? "on" : "off");
    }
    pthread_mutex_unlock(&port_mu);
}
int hw_board_on(void) { return board == 1; }
/* a port is chosen. With none (nothing plugged) the board stays unpowered even "on" (port value 5), and streaming to it
   resets the DAP at once (seen on the device: play, seek or restart with nothing plugged rebooted it) */
int hw_port_set(void) {
    struct mixer_ctl *c = ctl(CTL_PORT);
    pthread_mutex_lock(&port_mu);
    int r = port_sel >= 0 || (c && is_enum(c));
    pthread_mutex_unlock(&port_mu);
    return r;
}

int hw_enum_get(const char *name) {
    struct mixer_ctl *c = ctl(name);
    if (!c) return -1;
    if (!strcmp(name, CTL_PORT) && !is_enum(c)) return port_sel;   /* the chosen port, board on or off */
    int v = mixer_ctl_get_value(c, 0), k = named(name);
    if (is_enum(c) || k < 0) return v;
    for (int i = 0; i < NAMED[k].n; i++) if (NAMED[k].val[i] == v) return i;
    return -1;
}

int hw_enum_set(const char *name, int i) {        /* CTL_PORT also takes -1: no port */
    struct mixer_ctl *c = ctl(name);
    int k = named(name);
    if (!strcmp(name, CTL_PORT) && !(c && is_enum(c))) {   /* remembered (no mixer too: tests); reaches the mixer only
                                                             while the board is on */
        if (i >= NAMED[k].n || i < -1) return -1;
        pthread_mutex_lock(&port_mu);
        port_sel = i;
        int rc = board == 1 && c ? port_write() : 0;
        pthread_mutex_unlock(&port_mu);
        return rc;
    }
    if (!c || i < 0) return -1;
    if (is_enum(c) || k < 0) return mixer_ctl_set_value(c, 0, i);
    return i < NAMED[k].n ? mixer_ctl_set_value(c, 0, NAMED[k].val[i]) : -1;
}

/* the DAC path must be told when the stream carries DoP (the stock player sets this before playing DSD) */
void hw_dop_set(int on) {
    struct mixer_ctl *c = ctl("DOP_EN");
    if (c) mixer_ctl_set_value(c, 0, on ? 1 : 0);
}

int hw_ctl_set(const char *name, int num, int den) {   /* INTEGER control at num/den of its range, rounded */
    struct mixer_ctl *c = ctl(name);
    if (!c || den <= 0) return -1;
    int lo = mixer_ctl_get_range_min(c), hi = mixer_ctl_get_range_max(c);
    int v = lo + ((hi - lo) * num * 2 + den) / (2 * den);
    return mixer_ctl_set_value(c, 0, v < lo ? lo : v > hi ? hi : v);
}

/* NJU72315: "Left/Right Playback Volume"; 0..100 % of the control's own range */
int hw_vol_get(void) {
    struct mixer_ctl *l = ctl("Left Playback Volume");
    if (!l) return -1;
    int lo = mixer_ctl_get_range_min(l), hi = mixer_ctl_get_range_max(l);
    return hi > lo ? (mixer_ctl_get_value(l, 0) - lo) * 100 / (hi - lo) : -1;
}

int hw_vol_set(int pct) {
    if (pct < 0) pct = 0;
    if (pct > 100) pct = 100;
    int rc = -1;
    const char *n[] = {"Left Playback Volume", "Right Playback Volume"};
    for (int i = 0; i < 2; i++) {
        struct mixer_ctl *c = ctl(n[i]);
        if (!c) continue;
        int lo = mixer_ctl_get_range_min(c), hi = mixer_ctl_get_range_max(c);
        rc = mixer_ctl_set_value(c, 0, lo + (hi - lo) * pct / 100);
    }
    return rc;
}

int hw_filter_count(void) { return nfilt; }
const char *hw_filter_title(int i) { return i >= 0 && i < nfilt ? ftitle[i] : ""; }

/* the Darwin driver's filter_path is write-only on the DAP (a read fails): the filter is the one last written here
   (the saved choice, written at start), -1 before any. Reading it back showed the first filter after every start. */
static int fcur = -1;
int hw_filter_current(void) { return fcur; }

int hw_filter_set(int i) {
    if (i < 0 || i >= nfilt || write_str(DARWIN "/filter_path", fpath[i])) return -1;
    fcur = i;
    return 0;
}
int hw_nos_get(void) { return read_int(DARWIN "/osr_bypass", -1); }
int hw_nos_set(int on) { return write_str(DARWIN "/osr_bypass", on ? "1" : "0"); }

int hw_backlight_get(void) {
    int max = read_int(BACKLIGHT "/max_brightness", 255), v = read_int(BACKLIGHT "/brightness", -1);
    return v < 0 || max <= 0 ? 60 : v * 100 / max;
}

void hw_backlight_set(int pct) {
    int max = read_int(BACKLIGHT "/max_brightness", 255);
    char b[16];
    snprintf(b, sizeof b, "%d", pct * max / 100);
    write_str(BACKLIGHT "/brightness", b);
}

/* the fuel gauge sits on I2C: read at most every 5 s (it moves by 1 % in minutes) */
int hw_battery(void) {
    static int v = -1;
    static struct timespec at;
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    if (v < 0 || now.tv_sec - at.tv_sec >= 5) {
        v = read_int("/sys/class/power_supply/battery/capacity", -1);
        at = now;
    }
    return v;
}

/* The stock kernel (4.4) can fault inside a system call: on 2026-12-03 a "Kernel bug" in putname under stat() on the
   card ended the cover worker, and only it (a kernel fault ends the calling thread, the process runs on): no covers
   until a restart. A worker notes its id (hw_tid); its owner checks it (tgkill 0 -> ESRCH: gone) and starts a new one.
   The first time, the kernel's log goes to /usr/data/sdboot/kernel.log: run-player keeps only the player's own. */
int hw_tid(void) { return (int)syscall(SYS_gettid); }
/* threads ended so; the fds they held stay open in the process */
static int lost;
int hw_threads_lost(void) { return lost; }
void hw_klog(FILE *f) {
    int n = klogctl(10, NULL, 0);                         /* SYSLOG_ACTION_SIZE_BUFFER */
    char *b = n > 0 ? malloc((size_t)n) : NULL;
    if (b && (n = klogctl(3, b, n)) > 0) fwrite(b, 1, (size_t)n, f);   /* READ_ALL */
    free(b);
}
int hw_thread_gone(int tid, const char *who) {
    if (tid <= 0 || syscall(SYS_tgkill, getpid(), tid, 0) == 0 || errno != ESRCH) return 0;
    fprintf(stderr, "rs2player: %s thread %d gone: ended by the kernel\n", who, tid);
    FILE *f = lost++ ? NULL : fopen(hw_path("/usr/data/sdboot/kernel.log"), "w");
    if (f) {
        fprintf(f, "rs2player: %s thread %d gone\n", who, tid);
        hw_klog(f);
        fclose(f);
    }
    return 1;
}

/* tiny key=int files on internal storage (never on the card), parsed once and kept in memory: the UI reads settings
   ~200 times a second (each read was an open + parse); state_set writes through (tmp + rename). Only this process
   writes them while it runs. ponytail: linear search, NKEYS entries; a hash if the files ever grow large. */
#define NKEYS 256
typedef struct { const char *file; char k[NKEYS][64]; int v[NKEYS], n, loaded; } kvf_t;
static kvf_t kv_state = {"/data/rs2player.state"}, kv_conf = {"/data/rs2player.conf"};
static pthread_mutex_t kv_mu = PTHREAD_MUTEX_INITIALIZER;

static void kv_load(kvf_t *f) {                       /* call with kv_mu held */
    if (f->loaded) return;
    f->loaded = 1;
    f->n = 0;
    FILE *fp = fopen(hw_path(f->file), "r");
    if (!fp) return;
    while (f->n < NKEYS && fscanf(fp, "%63[^=]=%d\n", f->k[f->n], &f->v[f->n]) == 2) f->n++;
    fclose(fp);
}
static int kv_find(kvf_t *f, const char *key) {
    for (int i = 0; i < f->n; i++) if (!strcmp(f->k[i], key)) return i;
    return -1;
}
static int kv_get(kvf_t *f, const char *key, int def) {
    pthread_mutex_lock(&kv_mu);
    kv_load(f);
    int i = kv_find(f, key), v = i < 0 ? def : f->v[i];
    pthread_mutex_unlock(&kv_mu);
    return v;
}

int state_get(const char *key, int def) { return kv_get(&kv_state, key, def); }
int conf_get(const char *key, int def) { return kv_get(&kv_conf, key, def); }

void state_set(const char *key, int val) {
    kvf_t *f = &kv_state;
    pthread_mutex_lock(&kv_mu);
    kv_load(f);
    int i = kv_find(f, key), add = i < 0 && f->n < NKEYS;
    if (add) snprintf(f->k[i = f->n++], sizeof f->k[0], "%s", key);   /* full: never drop an existing key */
    if (i >= 0 && (add || f->v[i] != val)) {
        f->v[i] = val;
        char tmp[600];
        snprintf(tmp, sizeof tmp, "%s.tmp", hw_path(f->file));
        FILE *fp = fopen(tmp, "w");
        if (fp) {
            for (int k = 0; k < f->n; k++) fprintf(fp, "%s=%d\n", f->k[k], f->v[k]);
            if (fclose(fp) == 0) rename(tmp, hw_path(f->file));   /* atomic replace */
        }
    }
    pthread_mutex_unlock(&kv_mu);
}

void state_reset(void) {                              /* "Restore defaults": every setting gone, file too */
    pthread_mutex_lock(&kv_mu);
    kv_state.n = 0;
    kv_state.loaded = 1;
    unlink(hw_path(kv_state.file));
    pthread_mutex_unlock(&kv_mu);
}
