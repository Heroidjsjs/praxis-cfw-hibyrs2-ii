/* held — is one of these keys down right now? For boot.sh: hold previous-track while powering on -> stock firmware.
 * Reads each input device's key state (EVIOCGKEY): a key held since before the driver loaded shows as down there,
 * with no event. The headphone remote's device ("earpods") is skipped: its ADC can sit on a button level at boot.
 * Each open + close of an input device costs ~26 ms on the DAP (2027-01-01: the five took 0.15 s of the boot), so the
 * device's name and key map are read from sysfs first (<sys>/eventN/device/name, .../capabilities/key: hex words of
 * the kernel's long, most significant first) and a device that can't report any of the keys is not opened. No sysfs
 * entry: opened, as before.
 * usage: held [--input DIR] [--sys DIR] [-v] KEYCODE...
 *        exit 0: one is held · 1: none (or no input devices) · 64: usage
 *        -v: "open eventN" / "skip eventN" on stderr (tests)
 */
#include <dirent.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

/* 1: <sys>/<ev> says the device is the headphone remote, or has none of the keys; 0: open it (or no sysfs entry) */
static int skip(const char *sys, const char *ev, char **keys, int n) {
    char p[512], buf[4096];
    snprintf(p, sizeof p, "%s/%s/device/name", sys, ev);
    FILE *f = fopen(p, "r");
    if (f) {
        int earpods = fgets(buf, sizeof buf, f) && strstr(buf, "earpods");
        fclose(f);
        if (earpods) return 1;
    }
    snprintf(p, sizeof p, "%s/%s/device/capabilities/key", sys, ev);
    if (!(f = fopen(p, "r"))) return 0;
    int ok = fgets(buf, sizeof buf, f) != NULL;
    fclose(f);
    if (!ok) return 0;
    unsigned long w[64];
    int nw = 0;
    for (char *t = strtok(buf, " \n"); t && nw < 64; t = strtok(NULL, " \n")) w[nw++] = strtoul(t, NULL, 16);
    if (!nw) return 0;
    const int bits = (int)sizeof(long) * 8;
    for (int i = 0; i < n; i++) {
        int k = atoi(keys[i]), word = k / bits;              /* word 0 is the last one printed */
        if (k > 0 && word < nw && w[nw - 1 - word] >> (k % bits) & 1) return 0;
    }
    return 1;
}

int main(int argc, char **argv) {
    const char *dir = "/dev/input", *sys = "/sys/class/input";
    int a = 1, verbose = 0;
    for (;;) {
        if (a + 1 < argc && !strcmp(argv[a], "--input")) { dir = argv[a + 1]; a += 2; }
        else if (a + 1 < argc && !strcmp(argv[a], "--sys")) { sys = argv[a + 1]; a += 2; }
        else if (a < argc && !strcmp(argv[a], "-v")) { verbose = 1; a++; }
        else break;
    }
    if (a >= argc) {
        fprintf(stderr, "usage: held [--input DIR] [--sys DIR] [-v] KEYCODE...\n");
        return 64;
    }
    DIR *d = opendir(dir);
    int held = 0;
    for (struct dirent *e; d && !held && (e = readdir(d));) {
        if (strncmp(e->d_name, "event", 5)) continue;
        if (skip(sys, e->d_name, argv + a, argc - a)) {
            if (verbose) fprintf(stderr, "skip %s\n", e->d_name);
            continue;
        }
        if (verbose) fprintf(stderr, "open %s\n", e->d_name);
        char p[512], name[128] = "";
        unsigned char keys[KEY_MAX / 8 + 1];
        snprintf(p, sizeof p, "%s/%s", dir, e->d_name);
        int fd = open(p, O_RDONLY | O_NONBLOCK);
        if (fd < 0) continue;
        memset(keys, 0, sizeof keys);
        if (ioctl(fd, EVIOCGNAME(sizeof name - 1), name) < 0) name[0] = 0;
        if (!strstr(name, "earpods") && ioctl(fd, EVIOCGKEY(sizeof keys), keys) >= 0)
            for (int i = a; i < argc && !held; i++) {
                int k = atoi(argv[i]);
                held = k > 0 && k <= KEY_MAX && keys[k / 8] >> (k % 8) & 1;
            }
        close(fd);
    }
    if (d) closedir(d);
    return !held;
}
