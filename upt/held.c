/* held — is one of these keys down right now? For boot.sh: hold previous-track while powering on -> stock firmware.
 * Reads each input device's key state (EVIOCGKEY): a key held since before the driver loaded shows as down there,
 * with no event. The headphone remote's device ("earpods") is skipped: its ADC can sit on a button level at boot.
 * usage: held [--input DIR] KEYCODE...      exit 0: one is held · 1: none (or no input devices) · 64: usage
 */
#include <dirent.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

int main(int argc, char **argv) {
    const char *dir = "/dev/input";
    int a = 1;
    if (a + 1 < argc && !strcmp(argv[a], "--input")) { dir = argv[a + 1]; a += 2; }
    if (a >= argc) { fprintf(stderr, "usage: held [--input DIR] KEYCODE...\n"); return 64; }
    DIR *d = opendir(dir);
    int held = 0;
    for (struct dirent *e; d && !held && (e = readdir(d));) {
        if (strncmp(e->d_name, "event", 5)) continue;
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
