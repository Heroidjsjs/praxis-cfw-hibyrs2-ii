/* rs2player — HiBy RS2 II CFW player: LVGL UI on /dev/fb0 + touch + buttons, engine.c audio, hw.c Darwin/mixer.
 *
 *   rs2player                         run on the device
 *   rs2player --decode IN OUT.raw     decode to stereo S32 (tests)
 *   rs2player --headless WxH --script FILE --shots DIR [--sink file:PATH]
 *                                     no screen/touch/ALSA: memory framebuffer, scripted taps, PPM screenshots
 * Exit codes: 0 quit, 42 = start the stock HiBy player, 43 = reboot (handled by /etc/sdboot/run-player),
 * 3 / 4 / 5 = script: label not found / expect failed / UI audit failed.
 * User knobs in /data/rs2player.conf (key=int): touch_swap_xy, touch_inv_x, touch_inv_y, knob_invert.
 */
#include "lvgl.h"
#include "src/themes/lv_theme_private.h"   /* glass theme layered on the default one */
#include "src/core/lv_obj_private.h"       /* audit: ext_click_pad */
#include "src/core/lv_obj_class_private.h"
#include "src/misc/lv_area_private.h"
#include "engine.h"
#include "decode.h"
#include "library.h"
#include "mseb.h"
#include "stock_data.h"   /* generated: tools/stockdata.py */
#include "hw.h"
#include "cover.h"
#include "stb_image.h"
#include <ctype.h>
#include <dirent.h>
#include <math.h>
#include <poll.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/wait.h>
#include <time.h>
#include <ucontext.h>
#include <unistd.h>

#define VERSION "0.2"
/* palettes after hardware with screens (Teenage Engineering K.O. II / OP-style keys, dark audio units with an
   orange-lit control): warm neutral grey bodies, one signal orange, matte flat surfaces. For long listening without
   eye strain: no pure black or white (body text 12.7-13.6:1, WCAG AA needs 4.5, more only adds glare and halation),
   warm-tinted greys, the orange kept to small areas (play, progress, the current tab's text), no busy backdrop under
   text. Flat and opaque is also the cheap way to draw: no translucent blending per pixel.
   System > Theme colour (stock "color": Dark / Light): 0 graphite, 1 paper. The audit checks every text >= 4.5:1. */
enum { P_BG, P_KEY, P_LINE, P_PRESS, P_RAIL, P_TEXT, P_MUTED, P_ACC, P_ACT, P_POPUP, P_ERR, P_INFO, P_N };
static const uint32_t PAL[2][P_N] = {
    /* bg       key       line      press     rail      text      muted     accent    acc.text  popup     error     info */
    {0x1B1C1F, 0x2A2C30, 0x34363B, 0x3A3C42, 0x4A4D54, 0xE9E5DC, 0xAAA79F, 0xFF6A2A, 0xFF8A50, 0x26272B, 0xFF8A7A, 0xFF9A62},
    {0xE4E2DD, 0xF0EEE9, 0xC9C6BF, 0xD3D0C9, 0xB5B1A9, 0x1E1F21, 0x57554F, 0xFF6A2A, 0x9A3409, 0xEFEDE8, 0xA3261A, 0xA6400F}};
static int theme;
#define C_BG PAL[theme][P_BG]
#define C_KEY PAL[theme][P_KEY]
#define C_LINE PAL[theme][P_LINE]
#define C_PRESS PAL[theme][P_PRESS]
#define C_RAIL PAL[theme][P_RAIL]
#define C_TEXT PAL[theme][P_TEXT]
#define C_MUTED PAL[theme][P_MUTED]
#define C_ACCENT PAL[theme][P_ACC]    /* fills: play, progress, switches */
#define C_TEAL PAL[theme][P_ACT]      /* orange as text / icons on the background */
#define C_POPUP PAL[theme][P_POPUP]
#define C_ONTEXT 0x1B1C1F             /* text on the orange fill, both themes (6.0:1) */
#define BITS(n) (((n) + 8 * sizeof(long) - 1) / (8 * sizeof(long)))
#define TEST(b, a) ((a[(b) / (8 * sizeof(long))] >> ((b) % (8 * sizeof(long)))) & 1)

static int W = 480, H = 800, quit_code = -1;

/* ---------------- display ---------------- */
static int fbfd = -1;
static uint8_t *fbmem;
static uint32_t *headmem;
static uint16_t *head565;   /* headless RGB565 (RS2_565=1): rows copied as on the device, converted when looked at */
static uint32_t x565(uint16_t p) { return (uint32_t)((p >> 11) * 255 / 31) << 16 | (uint32_t)((p >> 5 & 63) * 255 / 63) << 8 | (uint32_t)((p & 31) * 255 / 31); }
static uint32_t head_px(size_t i) { return head565 ? x565(head565[i]) : headmem[i]; }
static struct fb_var_screeninfo vi;
static struct fb_fix_screeninfo fi;

static uint32_t now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint32_t)(t.tv_sec * 1000 + t.tv_nsec / 1000000);
}

static uint32_t pack(uint32_t c) {   /* XRGB8888 -> framebuffer pixel, any channel layout */
    uint32_t r = c >> 16 & 255, g = c >> 8 & 255, b = c & 255;
    uint32_t p = (r >> (8 - vi.red.length)) << vi.red.offset | (g >> (8 - vi.green.length)) << vi.green.offset |
                 (b >> (8 - vi.blue.length)) << vi.blue.offset;
    if (vi.transp.length) p |= ((1u << vi.transp.length) - 1) << vi.transp.offset;
    return p;
}

static int native565;   /* fb is RGB565: LVGL renders straight into that format, flush is a row memcpy */
static int rot180;      /* System > Screen rotation 180°: JZFB_ROTATE is refused by this fb (stock logs it), so we flip */

static void flush_rot(const lv_area_t *a, const uint8_t *px) {   /* each pixel to (W-1-x, H-1-y) */
    int w = lv_area_get_width(a), bpp = native565 ? 2 : 4;
    for (int y = a->y1; y <= a->y2; y++)
        for (int x = a->x1; x <= a->x2; x++) {
            const uint8_t *sp = px + ((size_t)(y - a->y1) * w + (x - a->x1)) * bpp;
            int dx = W - 1 - x, dy = H - 1 - y;
            if (head565) { memcpy(&head565[(size_t)dy * W + dx], sp, 2); continue; }
            if (headmem) { headmem[(size_t)dy * W + dx] = *(const uint32_t *)sp; continue; }
            uint8_t *row = fbmem + (size_t)(dy + vi.yoffset) * fi.line_length + (size_t)(dx + vi.xoffset) * (vi.bits_per_pixel / 8);
            if (native565) { memcpy(row, sp, 2); continue; }
            uint32_t p = pack(*(const uint32_t *)sp);
            if (vi.bits_per_pixel == 32) memcpy(row, &p, 4);
            else if (vi.bits_per_pixel == 16) { uint16_t q = (uint16_t)p; memcpy(row, &q, 2); }
            else { row[0] = p & 255; row[1] = p >> 8 & 255; row[2] = p >> 16 & 255; }
        }
}

static uint64_t pf_px;
static void flush_cb(lv_display_t *disp, const lv_area_t *a, uint8_t *px) {
    int w = lv_area_get_width(a);
    pf_px += (uint64_t)w * (uint64_t)lv_area_get_height(a);
    if (rot180) {
        flush_rot(a, px);
        if (fbfd >= 0 && lv_display_flush_is_last(disp)) ioctl(fbfd, FBIOPAN_DISPLAY, &vi);
        lv_display_flush_ready(disp);
        return;
    }
    for (int y = a->y1; y <= a->y2 && head565; y++)   /* headless RGB565: the device's row copy */
        memcpy(head565 + (size_t)y * W + a->x1, px + (size_t)(y - a->y1) * w * 2, (size_t)w * 2);
    for (int y = a->y1; y <= a->y2 && native565 && !headmem; y++)
        memcpy(fbmem + (size_t)(y + vi.yoffset) * fi.line_length + (size_t)(a->x1 + vi.xoffset) * 2,
               px + (size_t)(y - a->y1) * w * 2, (size_t)w * 2);
    for (int y = a->y1; y <= a->y2 && !native565; y++) {
        const uint32_t *src = (const uint32_t *)px + (size_t)(y - a->y1) * w;
        if (headmem) { memcpy(headmem + (size_t)y * W + a->x1, src, (size_t)w * 4); continue; }
        uint8_t *row = fbmem + (size_t)(y + vi.yoffset) * fi.line_length + (size_t)(a->x1 + vi.xoffset) * (vi.bits_per_pixel / 8);
        if (vi.bits_per_pixel == 32 && vi.red.offset == 16 && vi.green.offset == 8 && vi.blue.offset == 0) {
            memcpy(row, src, (size_t)w * 4);
            continue;
        }
        for (int x = 0; x < w; x++) {
            uint32_t p = pack(src[x]);
            if (vi.bits_per_pixel == 32) ((uint32_t *)row)[x] = p;
            else if (vi.bits_per_pixel == 16) ((uint16_t *)row)[x] = (uint16_t)p;
            else { row[3 * x] = p & 255; row[3 * x + 1] = p >> 8 & 255; row[3 * x + 2] = p >> 16 & 255; }
        }
    }
    if (fbfd >= 0 && lv_display_flush_is_last(disp)) ioctl(fbfd, FBIOPAN_DISPLAY, &vi);  /* panel refreshes on pan */
    lv_display_flush_ready(disp);
}

/* frame cost: refresh start -> flushed, for frames that drew something. Logged each second while /tmp/rs2perf
   exists (device); "perf" prints and resets it (tests). */
static uint64_t us_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000 + (uint64_t)t.tv_nsec / 1000; }
static uint64_t pf_t0, pf_sum, pf_max;
static int pf_n, pf_drew;
static lv_area_t pf_box = {9999, 9999, -1, -1};   /* union of the areas invalidated since the last print */
static unsigned frames_drawn;                       /* script "frames": frames that drew something */
static uint32_t idle_ms;                            /* and how long the loop may sleep: next LVGL timer */
static void pf_cb(lv_event_t *e) {
    lv_event_code_t c = lv_event_get_code(e);
    if (c == LV_EVENT_INVALIDATE_AREA) {
        const lv_area_t *a = lv_event_get_param(e);
        if (a) { if (a->x1 < pf_box.x1) pf_box.x1 = a->x1; if (a->y1 < pf_box.y1) pf_box.y1 = a->y1; if (a->x2 > pf_box.x2) pf_box.x2 = a->x2; if (a->y2 > pf_box.y2) pf_box.y2 = a->y2; }
        return;
    }
    if (c == LV_EVENT_REFR_START) { pf_t0 = us_now(); pf_drew = 0; return; }
    if (c == LV_EVENT_RENDER_START) { pf_drew = 1; return; }
    if (c == LV_EVENT_REFR_READY && pf_drew) {
        uint64_t d = us_now() - pf_t0;
        static int each = -1;
        if (each < 0) each = getenv("RS2_PERF_FRAMES") != NULL;
        if (each) fprintf(stderr, "frame %.1f ms\n", d / 1000.0);
        pf_sum += d; pf_n++; frames_drawn++;
        if (d > pf_max) pf_max = d;
    }
}
static void pf_print(const char *tag) {
    fprintf(stderr, "%s frames=%d avg=%.1f max=%.1f ms px=%llu box=%d,%d,%d,%d\n", tag, pf_n, pf_n ? pf_sum / 1000.0 / pf_n : 0.0,
            pf_max / 1000.0, (unsigned long long)pf_px, (int)pf_box.x1, (int)pf_box.y1, (int)pf_box.x2, (int)pf_box.y2);
    pf_sum = pf_max = pf_px = 0; pf_n = 0;
    pf_box.x1 = pf_box.y1 = 9999; pf_box.x2 = pf_box.y2 = -1;
}

static int fb_open(void) {
    const char *p = getenv("RS2_FB");
    fbfd = open(p ? p : "/dev/fb0", O_RDWR);
    if (fbfd < 0 || ioctl(fbfd, FBIOGET_VSCREENINFO, &vi) || ioctl(fbfd, FBIOGET_FSCREENINFO, &fi)) return -1;
    if (vi.bits_per_pixel != 16 && vi.bits_per_pixel != 24 && vi.bits_per_pixel != 32) return -1;
    fbmem = mmap(NULL, fi.smem_len, PROT_READ | PROT_WRITE, MAP_SHARED, fbfd, 0);
    if (fbmem == MAP_FAILED) return -1;
    ioctl(fbfd, FBIOBLANK, FB_BLANK_UNBLANK);
    W = (int)vi.xres; H = (int)vi.yres;
    fprintf(stderr, "rs2player: fb %dx%d %ubpp r%u g%u b%u yoffset %u\n", W, H, vi.bits_per_pixel, vi.red.offset,
            vi.green.offset, vi.blue.offset, vi.yoffset);
    return 0;
}

/* ---------------- input ---------------- */
static int touchfd = -1, keyfd[8], keysrc[8], nkey;   /* keysrc 1: in-line remote (earpods_adc) */
/* stock "In-line remote" (sys_set.ini line_control): system_if_set_line_control @0x47bb00, run at start (@0x42cc64) and
   on change (@0x42b980), writes "on" / "off" into the earpods ADC driver's switch; default off (settings reset
   @0x42c324). Seen on the device: the first write releases aldo4 (3.3 V), which an untouched driver keeps on. */
#define EARPODS_SW "/sys/devices/platform/earpods_adc/earpods_adc/earpods_adc_sw"
static void remote_apply(void) {
    static int seen = -1;
    int on = state_get("remote", 0);
    if (on == seen) return;
    seen = on;
    hw_write(EARPODS_SW, on ? "on" : "off");
    fprintf(stderr, "rs2player: in-line remote %s\n", on ? "on" : "off");
}
static int tx, ty, tdown, tminx, tmaxx, tminy, tmaxy;
static int scr_x, scr_y, scr_down;   /* headless scripted pointer */
static int screen_off, key_lock;
static uint32_t last_input;                         /* ms: screen timeout and idle power-off count from here */

static void input_open(void) {
    for (int n = 0; n < 16; n++) {
        char p[64], name[80] = "";
        snprintf(p, sizeof p, "/dev/input/event%d", n);
        int fd = open(p, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) continue;
        unsigned long ev[BITS(EV_MAX + 1)] = {0}, abs[BITS(ABS_MAX + 1)] = {0};
        ioctl(fd, EVIOCGNAME(sizeof name), name);
        ioctl(fd, EVIOCGBIT(0, sizeof ev), ev);
        if (TEST(EV_ABS, ev)) ioctl(fd, EVIOCGBIT(EV_ABS, sizeof abs), abs);
        int mt = TEST(ABS_MT_POSITION_X, abs), st = TEST(ABS_X, abs);
        if (touchfd < 0 && (mt || st)) {
            struct input_absinfo ax = {0}, ay = {0};
            ioctl(fd, EVIOCGABS(mt ? ABS_MT_POSITION_X : ABS_X), &ax);
            ioctl(fd, EVIOCGABS(mt ? ABS_MT_POSITION_Y : ABS_Y), &ay);
            tminx = ax.minimum; tmaxx = ax.maximum; tminy = ay.minimum; tmaxy = ay.maximum;
            touchfd = fd;
            fprintf(stderr, "rs2player: touch %s \"%s\" x %d..%d y %d..%d\n", p, name, tminx, tmaxx, tminy, tmaxy);
        } else if ((TEST(EV_KEY, ev) || TEST(EV_REL, ev)) && nkey < 8) {
            keysrc[nkey] = strstr(name, "earpods") != NULL;
            keyfd[nkey++] = fd;
            fprintf(stderr, "rs2player: keys %s \"%s\"\n", p, name);
        } else {
            close(fd);
        }
    }
}

static int scale(int v, int lo, int hi, int out) {
    if (hi <= lo) return v < 0 ? 0 : v >= out ? out - 1 : v;
    long r = (long)(v - lo) * (out - 1) / (hi - lo);
    return r < 0 ? 0 : r >= out ? out - 1 : (int)r;
}

static void swipe_track(lv_indev_t *in, int x, int y, int down);
static void touch_read(lv_indev_t *indev, lv_indev_data_t *data) {
    if (headmem) {
        data->point.x = scr_x; data->point.y = scr_y;
        if (scr_down) last_input = now_ms();
        data->state = scr_down && !key_lock ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
        swipe_track(indev, scr_x, scr_y, data->state == LV_INDEV_STATE_PRESSED);
        return;
    }
    static int reported;
    int saw_down = 0;
    struct input_event e;
    while (touchfd >= 0 && read(touchfd, &e, sizeof e) == sizeof e) {
        if (e.type == EV_ABS && (e.code == ABS_MT_POSITION_X || e.code == ABS_X)) tx = e.value;
        if (e.type == EV_ABS && (e.code == ABS_MT_POSITION_Y || e.code == ABS_Y)) ty = e.value;
        if (e.type == EV_KEY && e.code == BTN_TOUCH) tdown = e.value;
        if (e.type == EV_ABS && e.code == ABS_MT_TRACKING_ID) tdown = e.value >= 0;
        saw_down |= tdown;
    }
    /* a tap shorter than one read period (press + release queued together) still reaches LVGL as a press,
       released on the next read */
    int down = tdown || (saw_down && !reported);
    int rx = tx, ry = ty, lox = tminx, hix = tmaxx, loy = tminy, hiy = tmaxy;
    if (conf_get("touch_swap_xy", 0)) { rx = ty; ry = tx; lox = tminy; hix = tmaxy; loy = tminx; hiy = tmaxx; }
    int x = scale(rx, lox, hix, W), y = scale(ry, loy, hiy, H);
    if (conf_get("touch_inv_x", 0)) x = W - 1 - x;
    if (conf_get("touch_inv_y", 0)) y = H - 1 - y;
    if (rot180) { x = W - 1 - x; y = H - 1 - y; }
    data->point.x = x; data->point.y = y;
    reported = down;
    if (down) last_input = now_ms();
    data->state = down && !screen_off && !key_lock ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
    swipe_track(indev, x, y, data->state == LV_INDEV_STATE_PRESSED);
}

/* ---------------- UI ---------------- */
static const lv_font_t *f_s = &lv_font_montserrat_16, *f_m = &lv_font_montserrat_20, *f_l = &lv_font_montserrat_28;
static lv_obj_t *page[3], *navb[3], *status_lbl;
static lv_obj_t *np_heart;                         /* Playing: the current track in Favorites (stock playing_plane_iv_collect) */
static lv_obj_t *np_title, *np_sub, *np_fmt, *np_err, *np_seek, *np_pos, *np_len, *np_play;
static lv_obj_t *lib_list;
/* album art: now playing (slot 0) and folder-row thumbnails; LVGL draws straight from these RGB565 buffers */
static lv_obj_t *np_disc, *np_label, *np_disc_img;
static lv_image_dsc_t disc_dsc, label_dsc;
static int art_side;
static uintptr_t art_tag;

static void dsc565(lv_image_dsc_t *d, uint16_t *px, int size) {
    if (d->data) { lv_image_cache_drop(d); free((void *)d->data); }
    memset(d, 0, sizeof *d);
    if (!px) return;
    d->header.magic = LV_IMAGE_HEADER_MAGIC;
    d->header.cf = LV_COLOR_FORMAT_RGB565;
    d->header.w = (uint32_t)size; d->header.h = (uint32_t)size; d->header.stride = (uint32_t)size * 2;
    d->data = (const uint8_t *)px; d->data_size = (uint32_t)size * size * 2;
}

static void vl_thumb(uintptr_t row, uint16_t *px, int size);
static void vl_free(void);

/* --- Playing: the cover is the sleeve and the record is half out of it, to the right (a sleeve with its record
   pulled out, as on a shop wall). The record takes the cover's main colour (coloured vinyl; black when the cover has
   no clear colour or there is none) and the cover is its centre label. Grooves, gloss and the sleeve's shadow are
   round or fixed, so the disc never moves: only the label turns when it spins. The shading is computed once per size;
   a new track only re-tints it. --- */
#define SLEEVE_PCT 60   /* sleeve, % of screen width */
#define DISC_K 94       /* record diameter, % of the sleeve */
#define LAB_K 36        /* centre label, % of the record */
#define VINYL_BLACK 0x1C1C1E
static lv_obj_t *np_art, *np_sleeve;
static lv_image_dsc_t sleeve_dsc;
static uint8_t *disc_m, *disc_g;                   /* per pixel: groove shade (colour x m / 200), gloss (added) */
static int disc_d;
static uint32_t vinyl_rgb = VINYL_BLACK;

static void disc_tint(uint32_t rgb) {              /* the record in this colour: one pass over the stored shading */
    if (!disc_dsc.data) return;
    vinyl_rgb = rgb;
    uint16_t *px = (uint16_t *)disc_dsc.data;
    int cr = rgb >> 16 & 255, cg = rgb >> 8 & 255, cb = rgb & 255;
    for (int i = 0; i < disc_d * disc_d; i++) {
        int m = disc_m[i], g = disc_g[i];
        int r = cr * m / 200 + g, gg = cg * m / 200 + g, b = cb * m / 200 + g;
        r = r > 255 ? 255 : r; gg = gg > 255 ? 255 : gg; b = b > 255 ? 255 : b;
        px[i] = (uint16_t)((r >> 3) << 11 | (gg >> 2) << 5 | b >> 3);
    }
    lv_image_cache_drop(&disc_dsc);
    if (np_disc_img) lv_obj_invalidate(np_disc_img);
}

static void disc_render(int d, int lab) {
    if (disc_dsc.data) { lv_image_cache_drop(&disc_dsc); free((void *)disc_dsc.data); disc_dsc.data = NULL; }
    free(disc_m); free(disc_g);
    uint16_t *px = malloc((size_t)d * d * 3);         /* RGB565A8: color plane, then alpha plane */
    disc_m = malloc((size_t)d * d); disc_g = malloc((size_t)d * d);
    if (!px || !disc_m || !disc_g) { free(px); return; }
    disc_d = d;
    uint8_t *alpha = (uint8_t *)(px + d * d);
    float R = d / 2.0f, c = (d - 1) / 2.0f, rl = lab / 2.0f, pi = 3.14159265f;
    for (int y = 0; y < d; y++)
        for (int x = 0; x < d; x++) {
            float dx = x - c, dy = y - c, r = sqrtf(dx * dx + dy * dy), cov = R - r + 0.5f, v = 0, gl = 0;
            cov = cov < 0 ? 0 : cov > 1 ? 1 : cov;
            v += 4 * sinf(r * 2.3f) + 3 * sinf(r * 0.61f);                  /* grooves */
            float band = (R - 8 - rl) / 5, t = fmodf(r - rl - 6, band);         /* gaps between tracks */
            if (r > rl + 6 && r < R - 8 && t < 1.6f) v -= 9;
            if (r > rl && r < rl + 5) v -= 8;                                   /* run-out groove */
            float a = atan2f(dy, dx), w1 = a + 1.0f, w2 = a - 2.14f;            /* two sheen wedges, upper right */
            w1 -= 2 * pi * floorf((w1 + pi) / (2 * pi)); w2 -= 2 * pi * floorf((w2 + pi) / (2 * pi));
            gl += (60 * expf(-w1 * w1 / 0.09f) + 28 * expf(-w2 * w2 / 0.09f)) * (0.35f + 0.65f * (r - rl) / (R - rl));
            if (r > R - 3) gl += 30;                                            /* rim */
            float m = 160 + 6 * v + (r > rl ? 30 * (r - rl) / (R - rl) : 0);   /* lighter towards the rim */
            float sh = x - c;                                                    /* the sleeve's shadow (its edge = the centre) */
            if (sh >= 0 && sh < 14) { float k = 0.55f + 0.45f * sh / 14; m *= k; gl *= k; }
            disc_m[y * d + x] = (uint8_t)(m < 0 ? 0 : m > 255 ? 255 : m);
            disc_g[y * d + x] = (uint8_t)(gl > 255 ? 255 : gl);
            alpha[y * d + x] = (uint8_t)(cov * 255);
        }
    dsc565(&disc_dsc, px, d);
    disc_dsc.header.cf = LV_COLOR_FORMAT_RGB565A8;
    disc_dsc.data_size = (uint32_t)d * d * 3;
    disc_tint(vinyl_rgb);
}

/* the record's colour: the cover's most weighted vivid colour (3 bits a channel, weighted by saturation), brightened
   to read as coloured vinyl; black when vivid pixels are under ~2 % of the cover (greys, black and white, photos) */
static uint32_t vinyl_pick(const uint16_t *px, int n) {
    static uint32_t w[512];
    static uint64_t sr[512], sg[512], sb[512];
    memset(w, 0, sizeof w); memset(sr, 0, sizeof sr); memset(sg, 0, sizeof sg); memset(sb, 0, sizeof sb);
    if (!px) return VINYL_BLACK;
    uint32_t cnt = 0;
    for (int i = 0; i < n * n; i += 3, cnt++) {
        int p = px[i], r = (p >> 11) * 255 / 31, g = (p >> 5 & 63) * 255 / 63, b = (p & 31) * 255 / 31;
        int mx = r > g ? (r > b ? r : b) : (g > b ? g : b), mn = r < g ? (r < b ? r : b) : (g < b ? g : b), sat = mx - mn;
        if (sat < 48 || mx < 60) continue;
        int k = (r >> 5) << 6 | (g >> 5) << 3 | b >> 5;
        w[k] += (uint32_t)sat; sr[k] += (uint64_t)r * sat; sg[k] += (uint64_t)g * sat; sb[k] += (uint64_t)b * sat;
    }
    int best = 0;
    for (int k = 1; k < 512; k++) if (w[k] > w[best]) best = k;
    if ((uint64_t)w[best] * 50 < (uint64_t)cnt * 48) return VINYL_BLACK;
    int r = (int)(sr[best] / w[best]), g = (int)(sg[best] / w[best]), b = (int)(sb[best] / w[best]);
    int mx = r > g ? (r > b ? r : b) : (g > b ? g : b);
    if (mx < 170) { r = r * 170 / mx; g = g * 170 / mx; b = b * 170 / mx; }
    return (uint32_t)r << 16 | (uint32_t)g << 8 | (uint32_t)b;
}

/* cover (RGB565, n x n) -> round ARGB8888 label of lab x lab (box filter); no cover: a plain label like a promo pressing */
static void label_set(const uint16_t *cov, int n, int lab) {
    uint32_t *px = malloc((size_t)lab * lab * 4);
    if (!px) return;
    float c = (lab - 1) / 2.0f, R = lab / 2.0f;
    for (int y = 0; y < lab; y++)
        for (int x = 0; x < lab; x++) {
            float dx = x - c, dy = y - c, r = sqrtf(dx * dx + dy * dy), al = R - r + 0.5f;
            al = al < 0 ? 0 : al > 1 ? 1 : al;
            uint32_t rgb;
            if (cov) {
                int ya = y * n / lab, yb = (y + 1) * n / lab, xa = x * n / lab, xb = (x + 1) * n / lab, sr = 0, sg = 0, sb = 0, k = 0;
                if (yb <= ya) yb = ya + 1;
                if (xb <= xa) xb = xa + 1;
                for (int yy = ya; yy < yb; yy++)
                    for (int xx = xa; xx < xb; xx++, k++) {
                        uint16_t p = cov[yy * n + xx];
                        sr += (p >> 11) * 255 / 31; sg += (p >> 5 & 63) * 255 / 63; sb += (p & 31) * 255 / 31;
                    }
                rgb = (uint32_t)(sr / k) << 16 | (uint32_t)(sg / k) << 8 | (uint32_t)(sb / k);
            } else {
                float k = r / R;                                                /* soft radial shade, warm grey */
                rgb = (uint32_t)(0x6A + (0x2E - 0x6A) * k) << 16 | (uint32_t)(0x67 + (0x2D - 0x67) * k) << 8 | (uint32_t)(0x62 + (0x2A - 0x62) * k);
            }
            px[y * lab + x] = (uint32_t)(al * 255) << 24 | rgb;
        }
    if (label_dsc.data) { lv_image_cache_drop(&label_dsc); free((void *)label_dsc.data); }
    memset(&label_dsc, 0, sizeof label_dsc);
    label_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
    label_dsc.header.cf = LV_COLOR_FORMAT_ARGB8888;
    label_dsc.header.w = (uint32_t)lab; label_dsc.header.h = (uint32_t)lab; label_dsc.header.stride = (uint32_t)lab * 4;
    label_dsc.data = (const uint8_t *)px; label_dsc.data_size = (uint32_t)lab * lab * 4;
    if (np_label) lv_image_set_src(np_label, &label_dsc);
}

/* the sleeve: the cover itself (takes px), or a plain warm-grey sleeve */
static void sleeve_set(uint16_t *px, int n) {
    if (!px && (px = malloc((size_t)n * n * 2)))
        for (int y = 0; y < n; y++)
            for (int x = 0; x < n; x++) {
                int g = 0x58 - 0x20 * (x + y) / (2 * n);
                px[y * n + x] = (uint16_t)((g >> 3) << 11 | ((g - 2) >> 2) << 5 | (g - 6) >> 3);
            }
    dsc565(&sleeve_dsc, px, n);
    if (np_sleeve) { lv_image_set_src(np_sleeve, &sleeve_dsc); lv_obj_invalidate(np_sleeve); }
}

/* sizes for a scale k / 256 (256: full, smaller with lyrics); the record's centre sits on the sleeve's right edge */
static void np_art_layout(int k) {
    if (!np_sleeve) return;                         /* the cassette: one size */
    int S = W * SLEEVE_PCT / 100, D = S * DISC_K / 100, L = D * LAB_K / 100;
    int s = S * k / 256, d = D * k / 256, l = L * k / 256;
    lv_obj_set_size(np_art, s + d / 2, s);
    lv_obj_set_size(np_sleeve, s, s);
    lv_obj_set_pos(np_disc, s - d / 2, (s - d) / 2);
    lv_obj_set_size(np_disc, d, d);
    lv_obj_set_size(np_disc_img, d, d);
    lv_obj_set_size(np_label, l, l);
    lv_obj_t *im[3] = {np_sleeve, np_disc_img, np_label};
    for (int i = 0; i < 3; i++) {
        lv_image_set_inner_align(im[i], LV_IMAGE_ALIGN_CENTER);
        lv_image_set_scale(im[i], (uint32_t)k);
    }
    lv_obj_center(np_disc_img);
    lv_obj_center(np_label);
}

/* a slow, calm turn: SPIN_MS per revolution in SPIN_STEP (0.1 deg) steps = 3600 / SPIN_STEP redraws per turn
   (12 s, 2 deg: 15 redraws/s). Rotated without antialiasing while moving; redrawn once with it when stopped. */
#define SPIN_MS 12000
#define SPIN_STEP 20
static void spin_exec(void *o, int32_t v) { lv_image_set_rotation(o, v / SPIN_STEP * SPIN_STEP % 3600); }

static void disc_cb(lv_event_t *e) {   /* tap the record: spin / stop */
    (void)e;
    if (lv_anim_get(np_label, spin_exec)) {
        lv_anim_delete(np_label, spin_exec);
        lv_image_set_antialias(np_label, true);
        return;
    }
    lv_image_set_antialias(np_label, false);
    int32_t at = lv_image_get_rotation(np_label);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, np_label);
    lv_anim_set_exec_cb(&a, spin_exec);
    lv_anim_set_values(&a, at, at + 3600);
    lv_anim_set_duration(&a, SPIN_MS);
    lv_anim_set_path_cb(&a, lv_anim_path_linear);
    lv_anim_set_repeat_count(&a, LV_ANIM_REPEAT_INFINITE);
    lv_anim_start(&a);
}

static void backdrop_cover(const uint16_t *px, int n);
static void cas_cover(const uint16_t *px, int n);
static int art_has;                                        /* the current track has cover art (screensaver) */
static char art_for[600];
static void art_poll(void) {
    int slot, size; uintptr_t tag; uint16_t *px;
    while (cover_poll(&slot, &tag, &px, &size)) {
        if (!slot) {
            if (tag != art_tag) { free(px); continue; }   /* an older track's art finished late */
            art_has = px != NULL;
            label_set(px, size, disc_d * LAB_K / 100);
            cas_cover(px, size);
            backdrop_cover(px, size);
            disc_tint(vinyl_pick(px, size));
            sleeve_set(px, size);                          /* keeps px */
        } else vl_thumb(tag, px, size);
    }
}
static lv_obj_t *dd_port, *dd_gain, *dd_filt, *sw_nos, *sl_bright, *dd_out, *sw_eq, *eq_val[EQ_BANDS], *sw_ms, *ms_sl[MSEB_N], *ms_val[MSEB_N];
static char cwd[1024];
static char **ent; static int nent; static unsigned char *ent_dir;
static int vol = -1, port_prev = -1;

static lv_obj_t *box(lv_obj_t *parent, lv_flex_flow_t flow) {
    lv_obj_t *o = lv_obj_create(parent);
    lv_obj_set_style_bg_opa(o, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(o, 0, 0);
    lv_obj_set_style_pad_all(o, 0, 0);
    lv_obj_set_flex_flow(o, flow);
    lv_obj_remove_flag(o, LV_OBJ_FLAG_SCROLLABLE);
    return o;
}

/* ---- language: stock sys_set "language" (str/<lang>/ *.ini, 13 languages, listed in language.ini's order with
   their own names). The CFW's strings and their translations are in /usr/share/rs2player/lang.tsv: a header
   "en<TAB>sc<TAB>tc..." then one English string per line, "\n" written as \n; an empty cell = English. Where stock has
   the same English string, its translation is stock's own (lang.py). T() maps a whole string; anything not in the
   table (file names, tags) passes through. RS2_LANG_MISS=file appends every unknown string T() sees (to find them). */
#define NLANG 12                                    /* stock's 13 less Thai */
static const char *const lang_code[NLANG] = {"sc", "tc", "en", "jp", "korean", "french", "german", "spain", "italian",
                                             "poland", "russian", "ukrainian"};
static const char *const lang_name = "\xe7\xae\x80\xe4\xbd\x93\xe4\xb8\xad\xe6\x96\x87\n\xe7\xb9\x81\xe9\xab\x94\xe4\xb8\xad\xe6\x96\x87\nEnglish\n"
    "\xe6\x97\xa5\xe6\x9c\xac\xe8\xaa\x9e\n\xed\x95\x9c\xea\xb5\xad\xec\x96\xb4\nFran\xc3\xa7" "ais\nDeutsch\nEspa\xc3\xb1ol\nItaliano\n"
    "Polski\n\xd0\xa0\xd1\x83\xd1\x81\xd1\x81\xd0\xba\xd0\xb8\xd0\xb9\n"
    "\xd0\xa3\xd0\xba\xd1\x80\xd0\xb0\xd1\x97\xd0\xbd\xd1\x81\xd1\x8c\xd0\xba\xd0\xb0";
#define LANG_EN 2
typedef struct { char *en, *tx; } tr_t;
static tr_t *tr;
static int ntr;
static int tr_cmp(const void *a, const void *b) { return strcmp(((const tr_t *)a)->en, ((const tr_t *)b)->en); }
static void tr_unescape(char *s) {
    char *o = s;
    for (; *s; s++) *o++ = s[0] == '\\' && s[1] == 'n' ? (s++, '\n') : *s;
    *o = 0;
}
static void lang_load(int lang) {                  /* the column for `lang`; English = no table */
    for (int i = 0; i < ntr; i++) { free(tr[i].en); free(tr[i].tx); }
    free(tr); tr = NULL; ntr = 0;
    if (lang == LANG_EN || lang < 0 || lang >= NLANG) return;
    FILE *f = fopen(hw_path("/usr/data/rs2player.lang.tsv"), "r");      /* a player update's own strings */
    if (!f) f = fopen(hw_path("/usr/share/rs2player/lang.tsv"), "r");
    if (!f) { fprintf(stderr, "rs2player: no lang.tsv\n"); return; }
    static char l[8192];
    int col = -1, cap = 0;
    if (fgets(l, sizeof l, f)) {
        l[strcspn(l, "\r\n")] = 0;
        int c = 0;
        for (char *t = strtok(l, "\t"); t; t = strtok(NULL, "\t"), c++) if (!strcmp(t, lang_code[lang])) col = c;
    }
    while (col > 0 && col <= NLANG && fgets(l, sizeof l, f)) {
        l[strcspn(l, "\r\n")] = 0;
        char *cell[NLANG + 1] = {0}, *p = l;
        for (int c = 0; c <= NLANG && p; c++) { cell[c] = p; p = strchr(p, '\t'); if (p) *p++ = 0; }
        if (!cell[col] || !cell[col][0] || !cell[0][0]) continue;
        if (ntr == cap) tr = realloc(tr, sizeof *tr * (size_t)(cap = cap ? cap * 2 : 256));
        tr[ntr] = (tr_t){strdup(cell[0]), strdup(cell[col])};
        tr_unescape(tr[ntr].en); tr_unescape(tr[ntr].tx);
        ntr++;
    }
    fclose(f);
    if (ntr) qsort(tr, (size_t)ntr, sizeof *tr, tr_cmp);
    fprintf(stderr, "rs2player: language %s, %d strings\n", lang_code[lang], ntr);
}
static const char *T(const char *en) {
    if (!en || !en[0]) return en;
    if (ntr) {
        tr_t k = {(char *)en, NULL}, *h = bsearch(&k, tr, (size_t)ntr, sizeof *tr, tr_cmp);
        if (h) return h->tx;
    }
    const char *ctx = strchr(en, '\x1f');            /* "context\x1f" + English: shown without its context */
    if (ctx) return ctx + 1;
    static const char *miss;
    if (!miss) miss = getenv("RS2_LANG_MISS") ? getenv("RS2_LANG_MISS") : "";
    if (miss[0]) { FILE *f = fopen(miss, "a"); if (f) { fprintf(f, "%s\x1e", en); fclose(f); } }
    return en;
}
#define lv_msgbox_add_title(b, t) lv_msgbox_add_title(b, T(t))
#define lv_msgbox_add_text(b, t) lv_msgbox_add_text(b, T(t))
#define lv_msgbox_add_footer_button(b, t) lv_msgbox_add_footer_button(b, T(t))
#define lv_dropdown_set_options(d, o) lv_dropdown_set_options(d, T(o))

static lv_obj_t *label(lv_obj_t *parent, const lv_font_t *f, uint32_t color, const char *text) {
    lv_obj_t *l = lv_label_create(parent);
    lv_obj_set_style_text_font(l, f, 0);
    lv_obj_set_style_text_color(l, lv_color_hex(color), 0);
    lv_label_set_text(l, T(text));
    return l;
}

/* ---------------- surfaces: matte, opaque, flat ----------------
   Keys are flat panels with a hairline edge; the pressed state is a darker grey (iOS cells), the selected one grey
   with orange text (a lit key), only play is orange. Backdrops: Playing shows its cover, blurred once (cover art ->
   60x100 grid, box blur, bilinear upscale with ordered dither to RGB565) and dimmed; elsewhere the plain background. */
#define GW 60
#define GH 100
static lv_style_t st_glass, st_on, st_sel, st_prs, st_popup, st_track, st_ddlist;
#define TARGET 72          /* min touch target: 7 mm at the RS2 II's 263 ppi (3.55" 480x800) ~ Apple's 44 pt */
static uint16_t *bd_cover;                               /* W x H RGB565 */
static lv_image_dsc_t bd_cover_dsc;
static lv_obj_t *backdrop;
static int cur_page = 1;

static void styles_init(void) {
    lv_style_init(&st_glass);                             /* a key: flat surface, hairline edge */
    lv_style_set_bg_opa(&st_glass, LV_OPA_COVER);
    lv_style_set_bg_color(&st_glass, lv_color_hex(C_KEY));
    lv_style_set_border_width(&st_glass, 1);
    lv_style_set_border_color(&st_glass, lv_color_hex(C_LINE));
    lv_style_set_border_opa(&st_glass, LV_OPA_COVER);
    lv_style_set_shadow_width(&st_glass, 0);
    lv_style_set_text_color(&st_glass, lv_color_hex(C_TEXT));
    lv_style_init(&st_on);                                /* the main action: orange, dark text */
    lv_style_set_bg_opa(&st_on, LV_OPA_COVER);
    lv_style_set_bg_color(&st_on, lv_color_hex(C_ACCENT));
    lv_style_set_border_width(&st_on, 0);
    lv_style_set_text_color(&st_on, lv_color_hex(C_ONTEXT));
    lv_style_init(&st_sel);                               /* checked: a lit key, orange edge and text */
    lv_style_set_bg_opa(&st_sel, LV_OPA_COVER);            /* the default theme's checked colour is overridden */
    lv_style_set_bg_color(&st_sel, lv_color_hex(C_KEY));
    lv_style_set_border_width(&st_sel, 2);
    lv_style_set_border_color(&st_sel, lv_color_hex(C_ACCENT));
    lv_style_set_text_color(&st_sel, lv_color_hex(C_TEAL));
    lv_style_init(&st_prs);                               /* pressed: darker grey at touch-down, no animation */
    lv_style_set_bg_opa(&st_prs, LV_OPA_COVER);
    lv_style_set_bg_color(&st_prs, lv_color_hex(C_PRESS));
    lv_style_init(&st_popup);                             /* menus and dialogs: opaque, they sit on anything */
    lv_style_set_bg_opa(&st_popup, LV_OPA_COVER);
    lv_style_set_bg_color(&st_popup, lv_color_hex(C_POPUP));
    lv_style_set_border_width(&st_popup, 1);
    lv_style_set_border_color(&st_popup, lv_color_hex(C_LINE));
    lv_style_set_border_opa(&st_popup, LV_OPA_COVER);
    lv_style_set_radius(&st_popup, 18);
    lv_style_set_text_color(&st_popup, lv_color_hex(C_TEXT));
    lv_style_init(&st_ddlist);                            /* dropdown options: line space set by text_size_apply */
    lv_style_set_max_height(&st_ddlist, H * 2 / 3);
    lv_style_set_max_width(&st_ddlist, W - 32);
    lv_style_init(&st_track);                             /* slider / switch rails */
    lv_style_set_bg_opa(&st_track, LV_OPA_COVER);
    lv_style_set_bg_color(&st_track, lv_color_hex(C_RAIL));
}

static void th_apply(lv_theme_t *th, lv_obj_t *o) {
    (void)th;
    if (lv_obj_check_type(o, &lv_button_class) || lv_obj_check_type(o, &lv_dropdown_class)) {
        lv_obj_set_style_min_height(o, TARGET, 0);
        lv_obj_add_style(o, &st_glass, 0);
        lv_obj_add_style(o, &st_sel, LV_STATE_CHECKED);
        lv_obj_add_style(o, &st_prs, LV_STATE_PRESSED);
    } else if (lv_obj_check_type(o, &lv_dropdownlist_class)) {
        lv_obj_add_style(o, &st_popup, 0);
        lv_obj_add_style(o, &st_ddlist, 0);               /* one option = one target; follows the text size */
    } else if (lv_obj_check_type(o, &lv_msgbox_class)) {   /* dialogs: wide enough for three buttons */
        lv_obj_add_style(o, &st_popup, 0);
        lv_obj_set_width(o, lv_pct(86));
    } else if (lv_obj_check_type(o, &lv_msgbox_header_class) || lv_obj_check_type(o, &lv_msgbox_footer_class)) {
        lv_obj_set_style_bg_opa(o, LV_OPA_TRANSP, 0);
        if (lv_obj_check_type(o, &lv_msgbox_footer_class)) lv_obj_set_height(o, LV_SIZE_CONTENT);   /* 72 px buttons */
    } else if (lv_obj_check_type(o, &lv_msgbox_footer_button_class)) {
        lv_obj_add_style(o, &st_glass, 0);
        lv_obj_add_style(o, &st_prs, LV_STATE_PRESSED);
        lv_obj_set_flex_grow(o, 1);
        lv_obj_set_style_min_height(o, TARGET, 0);
    } else if (lv_obj_check_type(o, &lv_slider_class)) {   /* thin rail; hit area: targets_fix() */
        lv_obj_add_style(o, &st_track, LV_PART_MAIN);
        lv_obj_set_height(o, 10);
    } else if (lv_obj_check_type(o, &lv_switch_class)) {
        lv_obj_add_style(o, &st_track, LV_PART_MAIN);
        lv_obj_set_size(o, 88, 48);
    }
}

static void targets_fix(lv_obj_t *o) {   /* after build: the widgets' constructors set their own ext_click_area */
    if (lv_obj_check_type(o, &lv_slider_class)) lv_obj_set_ext_click_area(o, (TARGET - 10 + 1) / 2);
    if (lv_obj_check_type(o, &lv_switch_class)) lv_obj_set_ext_click_area(o, (TARGET - 48 + 1) / 2);
    for (uint32_t i = 0; i < lv_obj_get_child_count(o); i++) targets_fix(lv_obj_get_child(o, (int32_t)i));
}

static void grid_blur(float *g, int r) {                   /* 3 box passes ~ gaussian; g: GW*GH*3 */
    static float t[GW * GH * 3];
    for (int pass = 0; pass < 3; pass++)
        for (int dir = 0; dir < 2; dir++) {
            int n = dir ? GH : GW, m = dir ? GW : GH;
            for (int j = 0; j < m; j++)
                for (int i = 0; i < n; i++)
                    for (int c = 0; c < 3; c++) {
                        float sum = 0;
                        for (int k = -r; k <= r; k++) {
                            int q = i + k < 0 ? 0 : i + k >= n ? n - 1 : i + k;
                            sum += g[((dir ? q * GW + j : j * GW + q)) * 3 + c];
                        }
                        t[(dir ? i * GW + j : j * GW + i) * 3 + c] = sum / (2 * r + 1);
                    }
            memcpy(g, t, sizeof t);
        }
}

static void grid_mix(float *g, uint32_t c, float k) {      /* pull toward a color: darken / tint */
    float rgb[3] = {(float)(c >> 16 & 255), (float)(c >> 8 & 255), (float)(c & 255)};
    for (int i = 0; i < GW * GH * 3; i++) g[i] += (rgb[i % 3] - g[i]) * k;
}

static void grid_out(const float *g, uint16_t *out, lv_image_dsc_t *d) {   /* bilinear + 4x4 Bayer dither */
    static const float bayer[16] = {0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5};
    for (int y = 0; y < H; y++) {
        float fy = (y + 0.5f) * GH / H - 0.5f;
        int y0 = fy < 0 ? 0 : (int)fy, y1 = y0 + 1 < GH ? y0 + 1 : GH - 1;
        float wy = fy < 0 ? 0 : fy - y0;
        for (int x = 0; x < W; x++) {
            float fx = (x + 0.5f) * GW / W - 0.5f;
            int x0 = fx < 0 ? 0 : (int)fx, x1 = x0 + 1 < GW ? x0 + 1 : GW - 1;
            float wx = fx < 0 ? 0 : fx - x0, dth = bayer[(y & 3) * 4 + (x & 3)] / 16.0f - 0.5f;
            int v[3];
            for (int c = 0; c < 3; c++) {
                float a = g[(y0 * GW + x0) * 3 + c] + (g[(y0 * GW + x1) * 3 + c] - g[(y0 * GW + x0) * 3 + c]) * wx;
                float b = g[(y1 * GW + x0) * 3 + c] + (g[(y1 * GW + x1) * 3 + c] - g[(y1 * GW + x0) * 3 + c]) * wx;
                float f = (a + (b - a) * wy) / (c == 1 ? 4.0f : 8.0f) + dth;
                v[c] = f < 0 ? 0 : f > (c == 1 ? 63 : 31) ? (c == 1 ? 63 : 31) : (int)(f + 0.5f);
            }
            out[y * W + x] = (uint16_t)(v[0] << 11 | v[1] << 5 | v[2]);
        }
    }
    if (d->data) lv_image_cache_drop(d);
    memset(d, 0, sizeof *d);
    d->header.magic = LV_IMAGE_HEADER_MAGIC;
    d->header.cf = LV_COLOR_FORMAT_RGB565;
    d->header.w = (uint32_t)W; d->header.h = (uint32_t)H; d->header.stride = (uint32_t)W * 2;
    d->data = (const uint8_t *)out; d->data_size = (uint32_t)W * H * 2;
}

static void backdrop_show(void) {                          /* Playing: its cover, blurred; elsewhere: none */
    if (!backdrop) return;
    if (cur_page == 0 && bd_cover_dsc.data) {
        if (lv_image_get_src(backdrop) != &bd_cover_dsc) lv_image_set_src(backdrop, &bd_cover_dsc);
        lv_obj_remove_flag(backdrop, LV_OBJ_FLAG_HIDDEN);
    } else lv_obj_add_flag(backdrop, LV_OBJ_FLAG_HIDDEN);   /* the screen's flat fill: no image to copy per frame */
}

static void backdrop_cover(const uint16_t *px, int n) {    /* cover art (n x n RGB565) -> frosted backdrop */
    static float g[GW * GH * 3];
    if (!px) { if (bd_cover_dsc.data) lv_image_cache_drop(&bd_cover_dsc); memset(&bd_cover_dsc, 0, sizeof bd_cover_dsc); backdrop_show(); return; }
    int cw = n * GW / GH, x0 = (n - cw) / 2;                /* center crop to the screen's aspect */
    for (int y = 0; y < GH; y++)
        for (int x = 0; x < GW; x++) {
            uint16_t p = px[(y * n / GH) * n + x0 + x * cw / GW];
            g[(y * GW + x) * 3] = (float)((p >> 11) * 255 / 31);
            g[(y * GW + x) * 3 + 1] = (float)((p >> 5 & 63) * 255 / 63);
            g[(y * GW + x) * 3 + 2] = (float)((p & 31) * 255 / 31);
        }
    for (int i = 0; i < GW * GH; i++) {                    /* half saturation: a tint, not a light show */
        float l = 0.3f * g[i * 3] + 0.59f * g[i * 3 + 1] + 0.11f * g[i * 3 + 2];
        for (int c = 0; c < 3; c++) g[i * 3 + c] = l + (g[i * 3 + c] - l) * 0.5f;
    }
    grid_blur(g, 4);
    grid_mix(g, C_BG, 0.72f);                               /* dim: text and the record stay readable */
    /* and bounded: a white (or, on paper, black) part of a cover still left text at 4.1:1 (audit). Brightness kept at
       most 58 on graphite (muted AAA79F needs L <= .048) / at least 223 on paper (info A6400F needs L >= .71): WCAG
       weights (red counts little); every text colour >= 4.5:1. On paper that leaves only a faint tint */
    uint32_t bg = C_BG;
    float lb = 0.2126f * (bg >> 16 & 255) + 0.7152f * (bg >> 8 & 255) + 0.0722f * (bg & 255), lim = theme ? 223 : 58;
    for (int i = 0; i < GW * GH; i++) {
        float l = 0.2126f * g[i * 3] + 0.7152f * g[i * 3 + 1] + 0.0722f * g[i * 3 + 2];
        if (theme ? l >= lim : l <= lim) continue;
        float k = (lim - lb) / (l - lb);
        for (int c = 0; c < 3; c++) {
            float b0 = (float)(bg >> (16 - 8 * c) & 255);
            g[i * 3 + c] = b0 + (g[i * 3 + c] - b0) * k;
        }
    }
    if (!bd_cover) bd_cover = malloc((size_t)W * H * 2);
    if (!bd_cover) return;
    grid_out(g, bd_cover, &bd_cover_dsc);
    if (backdrop && lv_image_get_src(backdrop) == &bd_cover_dsc) lv_obj_invalidate(backdrop);
    backdrop_show();
}

static uint32_t screen_px(int x, int y) {                  /* what is on the glass right now, XRGB8888 */
    if (rot180) { x = W - 1 - x; y = H - 1 - y; }          /* in UI coordinates */
    if (headmem) return head_px((size_t)y * W + x);
    if (native565) {
        uint16_t p = ((uint16_t *)(fbmem + (size_t)(y + vi.yoffset) * fi.line_length))[x];
        return (uint32_t)((p >> 11) * 255 / 31) << 16 | (uint32_t)((p >> 5 & 63) * 255 / 63) << 8 | (uint32_t)((p & 31) * 255 / 31);
    }
    return C_BG;
}

static void idx_layout(void);
static void show_page(int i) {
    for (int k = 0; k < 3; k++) {
        if (k == i) lv_obj_remove_flag(page[k], LV_OBJ_FLAG_HIDDEN); else lv_obj_add_flag(page[k], LV_OBJ_FLAG_HIDDEN);
        if (k == i) lv_obj_add_state(navb[k], LV_STATE_CHECKED); else lv_obj_remove_state(navb[k], LV_STATE_CHECKED);
    }
    cur_page = i;
    if (i == 1) idx_layout();
    backdrop_show();
}

static void nav_cb(lv_event_t *e) { show_page((int)(intptr_t)lv_event_get_user_data(e)); }

/* Volume, as stock hiby_player: knob ±1 a click (@0x44d760) on 0..50 (max @0x42a860), and the index goes straight
   into ot_devices.json's VOLUMES table (@0x73b300: Values[gain][index]), which is 0..100 identity -> the mixer value
   is the index. So stock never drives "Left/Right Playback Volume" above 50 of its 0..100: the CFW keeps that ceiling
   (Darwin III / R2R / FPGA behaviour above it is unknown).
   Stock's output index (@0x476f40): headset 0, lineout 1, balance 2, spdif 3, usb 4. config.json, per output:
   lock_vol headset 45 / balance 40, warn_vol 35 / 30, default_vol 20 / 15 (outputs without an entry: no lock, no
   warning, the CFW leaves them alone).
   - Region lock (setting 117, default on @0x42c458): while on, the maximum is lock_vol (@0x42a860) and the warning is
     armed at boot (setting 114 = 117, @0x42cc90). Setting a time zone outside the EU / China switches it off for good
     (@0x42b310 case 125 + @0x42b0c0: "Europe/" except the Russian zones, or Asia/Shanghai, Urumqi, Macau, Hong_Kong,
     Taipei). Stock keeps the zone as the /usr/data/localtime link; the CFW reads it from there.
   - Warning (@0x53cfa0, knob / keys only, up or down): armed and the new level above warn_vol -> "Extended exposure to high volume
     can lead to hearing damage." with a 5 s countdown (@0x53ce40). OK (@0x53cce0): disarmed until the next boot, the
     level becomes warn_vol. Cancel (@0x53cc20) or the countdown: nothing changes.
   - 20 h reset (@0x488818, main tick): while the warning is armed, uptime (sysinfo) adds up in RAM; every 72000 s, a
     level above the output's default_vol sets every output's level back to its default (set(116, -1) @0x429980).
     Only outputs with a default_vol entry (headset 20, balance 15); what stock's table holds for the others is not
     read, so they are left alone, as for the lock and the warning.
   - Per-output level (setting 115 @0x42b438, on an output change @0x45f880): each output keeps its own volume. */
#define VOL_MAX 50
enum { VK_HEADSET, VK_LINEOUT, VK_BALANCE, VK_SPDIF, VK_USB };
static const int vk_lock[] = {45, 0, 40, 0, 0}, vk_warn[] = {35, 0, 30, 0, 0}, vk_def[] = {20, -1, 15, -1, -1};
static int warn_armed;
static int vol_kind(void) {                         /* stock's output index for the current device / port */
    int d = state_get("device", OUT_ANALOG);
    if (d != OUT_ANALOG) return d == OUT_SPDIF ? VK_SPDIF : VK_USB;
    int p = hw_enum_get(CTL_PORT);
    if (p < 0) p = state_get("port", 0);
    return p == 2 ? VK_BALANCE : p == 1 || p == 3 ? VK_LINEOUT : VK_HEADSET;   /* hw.c NAMED order */
}
static int lock_region(const char *z) {             /* @0x42b0c0 */
    static const char *const ru[] = {"Moscow", "Samara", "Saratov", "Ulyanovsk", "Astrakhan", "Volgograd", "Kirov", "Kaliningrad"},
                      *const cn[] = {"Shanghai", "Urumqi", "Macau", "Hong_Kong", "Taipei"};
    if (!strncmp(z, "Europe/", 7)) { for (unsigned i = 0; i < 8; i++) if (!strcmp(z + 7, ru[i])) return 0; return 1; }
    if (!strncmp(z, "Asia/", 5)) for (unsigned i = 0; i < 5; i++) if (!strcmp(z + 5, cn[i])) return 1;
    return 0;
}
static const char *tz_zone(void) {                  /* "Europe/Berlin" from /usr/data/localtime, "" if unset */
    static char z[160];
    char l[300];
    ssize_t n = readlink(hw_path("/usr/data/localtime"), l, sizeof l - 1);
    l[n > 0 ? n : 0] = 0;
    const char *q = strstr(l, "zoneinfo/");
    snprintf(z, sizeof z, "%s", q ? q + 9 : "");
    return z;
}
static void vol_region_check(void) {               /* one way, as stock: a zone outside the region turns the lock off */
    const char *z = tz_zone();
    if (z[0] && !lock_region(z) && state_get("vol_lock", 1)) {
        state_set("vol_lock", 0);
        fprintf(stderr, "rs2player: volume lock off (time zone %s)\n", z);
    }
}
static int vol_cap(void) {
    int m = state_get("max_vol", VOL_MAX), l = state_get("vol_lock", 1) ? vk_lock[vol_kind()] : 0;
    if (l > 0 && m > l) m = l;
    return m < 1 ? 1 : m > VOL_MAX ? VOL_MAX : m;
}
static void set_volume(int v) {
    int mx = vol_cap();
    if (v < 0) v = 0;
    if (v > mx) v = mx;
    vol = v;
    hw_vol_set(v);
    state_set("volume", v);
    if (!state_get("dvol_max", 1)) eng_dvol_set(v * 100 / VOL_MAX);   /* S/PDIF + USB out follow the knob */
}

static void vol_dose_tick(void) {                  /* the 20 h reset above; vol_dose_s: tests */
    static long last = -1, acc;
    if (!warn_armed) { last = -1; return; }          /* stock counts only inside its armed branch */
    struct timespec t;
    clock_gettime(CLOCK_BOOTTIME, &t);              /* = sysinfo uptime: seconds since boot */
    if (last >= 0 && t.tv_sec > last) acc += t.tv_sec - last;
    last = t.tv_sec;
    if (acc < conf_get("vol_dose_s", 72000)) return;
    acc = 0;
    int k = vol_kind();
    if (vk_def[k] < 0 || vol <= vk_def[k]) return;
    for (int i = 0; i < 5; i++) {
        char key[16];
        snprintf(key, sizeof key, "vol_k%d", i);
        if (vk_def[i] >= 0) state_set(key, vk_def[i]);
    }
    set_volume(vk_def[k]);
    fprintf(stderr, "rs2player: volume back to %d after 20 h at a high level\n", vk_def[k]);
}

static lv_obj_t *warn_bx, *warn_cd;
static lv_timer_t *warn_tm;
static int warn_left;
static void warn_close(int ok) {
    if (ok) { warn_armed = 0; set_volume(vk_warn[vol_kind()]); }
    if (warn_tm) lv_timer_delete(warn_tm);
    warn_tm = NULL;
    if (warn_bx) lv_msgbox_close(warn_bx);
    warn_bx = NULL;
}
static void warn_btn_cb(lv_event_t *e) { warn_close((int)(intptr_t)lv_event_get_user_data(e)); }
static void warn_tick(lv_timer_t *t) {
    (void)t;
    if (--warn_left <= 0) { warn_close(0); return; }
    char b[12];
    snprintf(b, sizeof b, "%d", warn_left);
    lv_label_set_text(warn_cd, b);
}
static void volume_step(int v) {                    /* knob / keys: the stock warning sits in front of set_volume */
    int mx = vol_cap();
    if (v > mx) v = mx;
    int w = vk_warn[vol_kind()];
    if (warn_armed && w > 0 && v > w) {             /* stock checks the new level either way (@0x44d760) */
        if (warn_bx) return;
        warn_bx = lv_msgbox_create(NULL);
        lv_obj_set_width(warn_bx, W - 16);
        lv_msgbox_add_title(warn_bx, "Volume");
        lv_msgbox_add_text(warn_bx, "Extended exposure to high volume can lead to hearing damage.");
        warn_cd = lv_msgbox_add_text(warn_bx, "5");
        lv_obj_add_event_cb(lv_msgbox_add_footer_button(warn_bx, "Cancel"), warn_btn_cb, LV_EVENT_CLICKED, (void *)0);
        lv_obj_add_event_cb(lv_msgbox_add_footer_button(warn_bx, "OK"), warn_btn_cb, LV_EVENT_CLICKED, (void *)1);
        warn_left = 5;
        warn_tm = lv_timer_create(warn_tick, (uint32_t)conf_get("second_ms", 1000), NULL);
        fprintf(stderr, "rs2player: volume warning at %d (warn_vol %d)\n", v, w);
        return;
    }
    set_volume(v);
}

static void vol_output_changed(int old_kind) {     /* @0x42b438: the old output keeps its level, the new one returns */
    char k[16];
    int nk = vol_kind();
    if (nk == old_kind) return;
    snprintf(k, sizeof k, "vol_k%d", old_kind);
    state_set(k, vol);
    snprintf(k, sizeof k, "vol_k%d", nk);
    int v = state_get(k, vk_def[nk] >= 0 ? vk_def[nk] : vol);
    set_volume(v);
}

/* --- library --- */
static int cmp_ent(const void *a, const void *b) { return lib_collate(*(char *const *)a, *(char *const *)b); }

static void lib_build(void);

static lv_obj_t *list_btn(lv_obj_t *list, const void *icon, const char *text) {
    lv_obj_t *b = lv_list_add_button(list, icon, text);   /* long names: "…", not an endless scroll animation */
    lv_label_set_long_mode(lv_obj_get_child(b, -1), LV_LABEL_LONG_DOT);
    lv_obj_set_style_bg_opa(b, LV_OPA_TRANSP, 0);           /* rows on the background, hairline between */
    lv_obj_set_style_bg_opa(b, LV_OPA_COVER, LV_STATE_PRESSED);
    lv_obj_set_style_bg_color(b, lv_color_hex(C_PRESS), LV_STATE_PRESSED);
    lv_obj_set_style_border_side(b, LV_BORDER_SIDE_BOTTOM, 0);
    lv_obj_set_style_border_color(b, lv_color_hex(C_LINE), 0);
    lv_obj_set_style_border_opa(b, LV_OPA_COVER, 0);
    lv_obj_set_style_text_color(b, lv_color_hex(C_TEXT), 0);
    lv_obj_set_style_min_height(b, TARGET, 0);
    return b;
}

static int is_cue(const char *p) {                /* a cue sheet, or a SACD ISO: both list tracks */
    size_t l = strlen(p);
    return l > 4 && (!strcasecmp(p + l - 4, ".cue") || !strcasecmp(p + l - 4, ".iso"));
}

static char play_dir[1024];                 /* folder / cue sheet the queue came from (resume) */
static int play_mode, queue_gen;
static void play_queue(char *const *paths, int n, int at, uint64_t frame, int paused, const char *dir) {
    if (at >= n) at = n ? n - 1 : 0;
    eng_play_list_at(paths, n, at, frame, paused);
    snprintf(play_dir, sizeof play_dir, "%s", dir);
    queue_gen++;
    state_set("last_index", at);
    if (state_get("auto_np", 1) || paused) show_page(0);   /* stock "slide to the playback interface" */
}

/* folder: its audio files; cue sheet: its tracks ("x.cue#N"). sel: entry tapped, or -1: file number `at` */
static void play_folder(int sel, int at, uint64_t frame, int paused) {
    char **paths = malloc(sizeof(char *) * (nent ? nent : 1));
    int n = 0, cue = is_cue(cwd);
    for (int i = 0; i < nent; i++) {
        if (ent_dir[i]) continue;
        if (i == sel) at = n;
        size_t len = strlen(cwd) + strlen(ent[i]) + 16;
        paths[n] = malloc(len);
        if (cue) snprintf(paths[n++], len, "%s#%d", cwd, i + 1);
        else snprintf(paths[n++], len, "%s/%s", cwd, ent[i]);
    }
    play_queue(paths, n, at, frame, paused, cwd);
    for (int i = 0; i < n; i++) free(paths[i]);
    free(paths);
}


/* --- navigation (iPod nano 6G / iOS pattern): a fixed back control named after the level above, swipe right = back,
   hold back = top level. Lists slide in from the right going deeper, from the left coming back. --- */
typedef struct { lv_obj_t *row, *back, *back_lbl, *title; void (*go)(int top); char txt[320]; } navhdr_t;
static navhdr_t lib_hdr, set_hdr;
static int slide_running, slides;                  /* script commands wait while a slide runs; slides: started */
static int pnl_open;
static int is_root(const char *d);
static void mode_set(int m);
static void set_text(lv_obj_t *l, const char *t);

static void slide_x(void *o, int32_t v) { lv_obj_set_style_translate_x(o, v, 0); }
static void slide_end(lv_anim_t *a) { (void)a; if (slide_running > 0) slide_running--; }
static void slide(lv_obj_t *o, int dir) {          /* dir +1: deeper (from the right), -1: back (from the left) */
    if (!o || !dir) return;
    if (lv_anim_get(o, slide_x)) { lv_anim_delete(o, slide_x); slide_end(NULL); }
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, o);
    lv_anim_set_exec_cb(&a, slide_x);
    lv_anim_set_values(&a, dir * W / 5, 0);
    lv_anim_set_duration(&a, 160);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_out);
    lv_anim_set_completed_cb(&a, slide_end);
    slide_running++; slides++;
    lv_anim_start(&a);
}

static void hdr_cb(lv_event_t *e) {
    navhdr_t *h = lv_event_get_user_data(e);
    h->go(lv_event_get_code(e) == LV_EVENT_LONG_PRESSED);
}

static void nav_hdr(lv_obj_t *parent, navhdr_t *h, void (*go)(int)) {
    h->go = go;
    h->row = box(parent, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(h->row, lv_pct(100), TARGET + 2);
    lv_obj_set_style_pad_hor(h->row, 4, 0);
    lv_obj_set_style_pad_column(h->row, 4, 0);
    lv_obj_set_flex_align(h->row, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    h->back = lv_button_create(h->row);
    lv_obj_set_height(h->back, TARGET - 2);          /* inside the 72 px row: never touching the list below */
    lv_obj_set_style_min_width(h->back, TARGET, 0);
    lv_obj_set_style_pad_hor(h->back, 8, 0);
    lv_obj_set_style_radius(h->back, 16, 0);
    lv_obj_set_style_shadow_width(h->back, 0, 0);
    lv_obj_set_style_bg_opa(h->back, LV_OPA_TRANSP, 0);
    lv_obj_set_style_bg_opa(h->back, LV_OPA_COVER, LV_STATE_PRESSED);
    lv_obj_set_style_bg_color(h->back, lv_color_hex(C_PRESS), LV_STATE_PRESSED);
    lv_obj_set_style_border_width(h->back, 0, 0);
    h->back_lbl = label(h->back, f_m, C_TEXT, "");
    lv_label_set_long_mode(h->back_lbl, LV_LABEL_LONG_DOT);
    lv_obj_center(h->back_lbl);
    lv_obj_add_event_cb(h->back, hdr_cb, LV_EVENT_SHORT_CLICKED, h);
    lv_obj_add_event_cb(h->back, hdr_cb, LV_EVENT_LONG_PRESSED, h);
    h->title = label(h->row, f_s, C_MUTED, "");
    lv_obj_set_flex_grow(h->title, 1);
    lv_label_set_long_mode(h->title, LV_LABEL_LONG_DOT);
}

static void nav_fit(navhdr_t *h) {                /* "..." needs a fixed width: the text's, at most 45 %. Measured
                                                      from the stored text: a dotted label's buffer holds the dots */
    if (!h->back_lbl) return;
    lv_point_t sz;
    lv_text_get_size(&sz, h->txt, lv_obj_get_style_text_font(h->back_lbl, 0), 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
    lv_obj_set_width(h->back_lbl, sz.x + 1 < W * 45 / 100 ? sz.x + 1 : W * 45 / 100);
    lv_label_set_text(h->back_lbl, h->txt);
}

static void nav_set(navhdr_t *h, const char *parent, const char *title) {   /* parent NULL: top level */
    if (parent) {
        snprintf(h->txt, sizeof h->txt, LV_SYMBOL_LEFT " %s", T(parent));
        nav_fit(h);
        lv_obj_remove_flag(h->back, LV_OBJ_FLAG_HIDDEN);
    } else lv_obj_add_flag(h->back, LV_OBJ_FLAG_HIDDEN);
    lv_obj_set_style_pad_left(h->title, parent ? 0 : 8, 0);
    set_text(h->title, T(title));
}

/* --- library list, virtual (iOS table view): only the rows in view exist. A fixed pool of row objects, row i in
   slot i % VL_POOL, rebound as the list scrolls; one spacer gives the list its height. A build is the data only (no
   object per row), a frame draws what is in view: 20 000 rows cost what 20 do. Measured on the device before: a
   120-album lv_list took 32 ms a scroll frame, a third of it LVGL walking every row (layout, scroll extent).
   Text is the rest: blending ~400 anti-aliased glyphs per frame was 60 % of a scroll frame on the device, so a row's
   two lines are drawn once, when it is bound (or pressed), into an opaque canvas (the screen's format); a frame copies rows
   (a memcpy per line). The labels stay as invisible stand-ins: same text, place and font (taps, tests, the audit). --- */
#define VL_POOL 16                                 /* > rows in view at the smallest row height, + 1 */
#define THUMB 56                                   /* album art in a row (was 40: iPod-sized next to two lines) */
typedef struct { const char *icon; char t1[400], t2[300], dir[1100]; } vitem;   /* dir: folder whose art is the icon */
typedef struct { lv_obj_t *o, *cv, *img, *ico, *t1, *t2; int idx, thumb, cvw, cvh; uint8_t *cbuf; lv_image_dsc_t dsc; char dir[1100]; } vrow;
static vrow vr[VL_POOL];                           /* thumb: 0 wanted, 1 asked, 2 shown / no art */
static lv_obj_t *vl_space;
static int vl_n, vl_h = TARGET, vl_thumbs;
/* the Albums tab is a grid: two covers a row (vl_cols 2), each tile the cover (vl_tw square) over its two lines.
   Item i sits in row i / vl_cols; vl_h is a row's height either way */
#define GRID_GAP 12
static int vl_cols = 1, vl_tw, vl_cy;              /* vl_cy: the text canvas's top in an item */
static int vl_y(int i) { return i / vl_cols * vl_h; }
static int vl_x(int i) { return vl_cols > 1 ? GRID_GAP + i % vl_cols * (vl_tw + GRID_GAP) : 0; }
static int vl_rows(void) { return (vl_n + vl_cols - 1) / vl_cols; }
static void (*vl_item)(int i, vitem *it);
static void (*vl_click)(int i);
static void (*vl_hold)(int i);                     /* a long press on a row (Favorites: remove), or NULL */
static int vl_held;                                /* the touch that long-pressed: its click is not a tap */
static int vl_stack[64], vl_sp;                    /* scroll offsets of the levels above (back returns there) */

static void vl_metrics(void) {                     /* two lines (title, detail) in one target-sized row */
    int h = lv_font_get_line_height(f_m) + lv_font_get_line_height(f_s) + 14;
    vl_h = h > TARGET ? h : TARGET;
    vl_cy = 0;
    if (vl_cols > 1 && lib_list) {                 /* grid: the cover, then the two lines under it */
        lv_obj_update_layout(lib_list);
        vl_tw = (lv_obj_get_content_width(lib_list) - GRID_GAP * (vl_cols + 1)) / vl_cols;
        if (vl_tw < 1) vl_tw = 1;
        vl_cy = vl_tw + 6;
        vl_h = vl_cy + h;
    }
}

static void vl_row_cb(lv_event_t *e) {
    vrow *r = lv_event_get_user_data(e);
    if (lv_event_get_code(e) == LV_EVENT_LONG_PRESSED) {
        if (r->idx >= 0 && r->idx < vl_n && vl_hold) { vl_held = 1; vl_hold(r->idx); }
        return;
    }
    if (vl_held) { vl_held = 0; return; }
    if (r->idx >= 0 && r->idx < vl_n && vl_click) vl_click(r->idx);
}

static int vl_ty(vrow *r, int line) {              /* text lines: two centred as a block, or one centred; grid: under the cover */
    int l1 = lv_font_get_line_height(f_m), l2 = lv_font_get_line_height(f_s), two = !lv_obj_has_flag(r->t2, LV_OBJ_FLAG_HIDDEN);
    int y = vl_cols > 1 ? vl_cy + 2 : two ? (vl_h - l1 - l2 - 2) / 2 : (vl_h - l1) / 2;
    return line ? y + l1 + 2 : y;
}
static void vl_place(vrow *r) { lv_obj_set_y(r->t1, vl_ty(r, 0)); lv_obj_set_y(r->t2, vl_ty(r, 1)); }

static void vl_paint(vrow *r, int pressed) {       /* the row's text into its canvas (the labels' own text: "..." cut) */
    if (!r->cbuf) return;
    lv_canvas_fill_bg(r->cv, lv_color_hex(pressed ? C_PRESS : C_BG), LV_OPA_COVER);
    lv_layer_t layer;
    lv_canvas_init_layer(r->cv, &layer);
    for (int k = 0; k < 2; k++) {
        lv_obj_t *t = k ? r->t2 : r->t1;
        if (lv_obj_has_flag(t, LV_OBJ_FLAG_HIDDEN)) continue;
        lv_draw_label_dsc_t d;
        lv_draw_label_dsc_init(&d);
        d.font = lv_obj_get_style_text_font(t, 0);
        d.color = k ? lv_color_hex(C_MUTED) : lv_color_hex(C_TEXT);
        d.text = lv_label_get_text(t);
        int y = vl_ty(r, k) - vl_cy;                  /* in the canvas */
        lv_area_t a = {0, y, r->cvw - 1, y + lv_font_get_line_height(d.font) - 1};
        lv_draw_label(&layer, &d, &a);
    }
    lv_canvas_finish_layer(r->cv, &layer);
    lv_obj_invalidate(r->cv);                      /* finish_layer skips it when there was no text */
}

static void vl_press_cb(lv_event_t *e) {           /* the pressed grey is in the canvas too */
    if (lv_event_get_code(e) == LV_EVENT_PRESSED) vl_held = 0;
    vl_paint(lv_event_get_user_data(e), lv_event_get_code(e) == LV_EVENT_PRESSED);
}

static void vl_layout(void) {                      /* row geometry: after a build, an index toggle, a text size change */
    lv_obj_update_layout(lib_list);
    int grid = vl_cols > 1, cw = lv_obj_get_content_width(lib_list), col = vl_thumbs ? THUMB : 32, tx = 12 + col + 14;
    int ow = cw, tw = cw - tx - 10, lh = lv_font_get_line_height(f_m);
    if (grid) { ow = vl_tw; tx = 0; tw = vl_tw; }
    for (int k = 0; k < VL_POOL; k++) {
        vrow *r = &vr[k];
        lv_obj_set_size(r->o, ow, vl_h);
        lv_obj_set_style_border_width(r->o, grid ? 0 : 1, 0);   /* grid: no hairlines */
        if (grid) {                                /* the cover fills the tile's width; no art: a key-grey square */
            lv_obj_set_size(r->img, vl_tw, vl_tw);
            lv_obj_set_pos(r->img, 0, 0);
            lv_obj_set_size(r->ico, vl_tw, vl_tw);
            lv_obj_set_pos(r->ico, 0, 0);
            lv_obj_set_style_bg_opa(r->ico, LV_OPA_COVER, 0);
            lv_obj_set_style_bg_color(r->ico, lv_color_hex(C_KEY), 0);
            lv_obj_set_style_pad_top(r->ico, (vl_tw - lh) / 2, 0);
        } else {
            lv_obj_set_size(r->img, THUMB, THUMB);
            lv_obj_set_pos(r->img, 12, (vl_h - THUMB) / 2);
            lv_obj_set_size(r->ico, col, LV_SIZE_CONTENT);
            lv_obj_set_pos(r->ico, 12, (vl_h - lh) / 2);
            lv_obj_set_style_bg_opa(r->ico, LV_OPA_TRANSP, 0);
            lv_obj_set_style_pad_top(r->ico, 0, 0);
        }
        lv_obj_set_x(r->t1, tx); lv_obj_set_x(r->t2, tx);
        lv_obj_set_size(r->t1, tw, lh);            /* one line each, "..." at the end */
        lv_obj_set_size(r->t2, tw, lv_font_get_line_height(f_s));
        vl_place(r);
        if (r->idx >= 0) lv_obj_set_pos(r->o, vl_x(r->idx), vl_y(r->idx));
        int w = tw > 1 ? tw : 1, h = vl_h - vl_cy - 1;   /* above the row's hairline */
        lv_obj_set_pos(r->cv, tx, vl_cy);
        if (w != r->cvw || h != r->cvh || !r->cbuf) {
            free(r->cbuf);
            lv_color_format_t cf = lv_display_get_color_format(NULL);   /* the screen's: RGB565 on the device */
            r->cbuf = malloc(LV_CANVAS_BUF_SIZE(w, h, lv_color_format_get_bpp(cf), LV_DRAW_BUF_STRIDE_ALIGN));
            r->cvw = w; r->cvh = h;
            if (r->cbuf) lv_canvas_set_buffer(r->cv, r->cbuf, w, h, cf);
        }
    }
    lv_obj_update_layout(lib_list);                /* the labels' "..." cut needs their final width */
    for (int k = 0; k < VL_POOL; k++)
        if (vr[k].idx >= 0) {
            lv_label_set_text(vr[k].t1, lv_label_get_text(vr[k].t1));
            lv_label_set_text(vr[k].t2, lv_label_get_text(vr[k].t2));
            vl_paint(&vr[k], 0);
        }
}

static void vl_show_thumb(vrow *r, int on) {
    if (on) { lv_obj_remove_flag(r->img, LV_OBJ_FLAG_HIDDEN); lv_obj_add_flag(r->ico, LV_OBJ_FLAG_HIDDEN); }
    else { lv_obj_add_flag(r->img, LV_OBJ_FLAG_HIDDEN); lv_obj_remove_flag(r->ico, LV_OBJ_FLAG_HIDDEN); }
}

static void vl_bind(vrow *r, int i) {
    vitem it;
    it.icon = NULL; it.t1[0] = it.t2[0] = it.dir[0] = 0;
    vl_item(i, &it);
    r->idx = i;
    lv_obj_set_pos(r->o, vl_x(i), vl_y(i));
    lv_label_set_text(r->t1, it.t1);
    lv_label_set_text(r->t2, it.t2);
    if (it.t2[0]) lv_obj_remove_flag(r->t2, LV_OBJ_FLAG_HIDDEN); else lv_obj_add_flag(r->t2, LV_OBJ_FLAG_HIDDEN);
    vl_place(r);
    vl_paint(r, lv_obj_has_state(r->o, LV_STATE_PRESSED));
    lv_label_set_text(r->ico, it.icon ? it.icon : "");
    if (strcmp(r->dir, it.dir)) {                  /* another folder's art: drop this one (same folder: keep) */
        snprintf(r->dir, sizeof r->dir, "%s", it.dir);
        vl_show_thumb(r, 0);
        dsc565(&r->dsc, NULL, 0);
        r->thumb = 0;
    }
    vl_show_thumb(r, r->thumb == 2 && r->dsc.data);
    lv_obj_remove_flag(r->o, LV_OBJ_FLAG_HIDDEN);
}

static int vl_wanted(uintptr_t tag) {              /* a queued thumbnail job still for a row in view */
    int i = (int)tag;
    return i >= 0 && i < vl_n && vr[i % VL_POOL].idx == i;
}

static void vl_update(void) {                      /* bind the rows in view; ask for their art */
    if (!lib_list || !vl_item) return;
    int sy = lv_obj_get_scroll_y(lib_list), h = lv_obj_get_height(lib_list);
    int first = (sy > 0 ? sy / vl_h : 0) * vl_cols, last = ((sy + h - 1) / vl_h + 1) * vl_cols - 1, ask = 0;
    if (last >= vl_n) last = vl_n - 1;
    for (int k = 0; k < VL_POOL; k++) {
        vrow *r = &vr[k];
        int i = first + ((k - first % VL_POOL) + VL_POOL) % VL_POOL;
        if (i > last) {
            if (r->idx >= 0) { lv_obj_add_flag(r->o, LV_OBJ_FLAG_HIDDEN); r->idx = -1; }
            continue;
        }
        if (r->idx != i) vl_bind(r, i);
        ask |= r->dir[0] && r->thumb == 0;
    }
    if (!ask) return;
    cover_prune_rows(vl_wanted);                   /* a flick through 2000 albums leaves no backlog */
    for (int k = 0; k < VL_POOL; k++)
        if (vr[k].idx >= 0 && vr[k].dir[0] && vr[k].thumb == 0) {
            vr[k].thumb = 1;
            cover_request(1, vr[k].dir, 1, vl_cols > 1 ? vl_tw : THUMB, (uintptr_t)vr[k].idx);   /* cached per folder (cover.c) */
        }
}

static void vl_thumb(uintptr_t row, uint16_t *px, int size) {
    int i = (int)row;
    vrow *r = i >= 0 && i < vl_n ? &vr[i % VL_POOL] : NULL;
    if (!r || r->idx != i || r->thumb != 1) { free(px); return; }
    r->thumb = 2;
    if (!px) return;                               /* no art: the icon stays */
    dsc565(&r->dsc, px, size);
    lv_image_set_src(r->img, &r->dsc);
    vl_show_thumb(r, 1);
}

static void vl_free(void) {                        /* before the rows are deleted (theme rebuild) */
    cover_cancel_rows();
    for (int k = 0; k < VL_POOL; k++) {
        dsc565(&vr[k].dsc, NULL, 0); vr[k].dir[0] = 0; vr[k].thumb = 0;
        free(vr[k].cbuf); vr[k].cbuf = NULL; vr[k].cvw = vr[k].cvh = 0;   /* the canvases go with the screen */
    }
    vl_item = NULL; vl_n = 0; vl_sp = 0; vl_cols = 1;
    lib_list = NULL;                               /* deleted with the screen */
}

static void vl_set(int n, void (*item)(int, vitem *), void (*click)(int), int thumbs, int y) {
    cover_cancel_rows();                           /* row numbers now mean other rows */
    vl_n = n; vl_item = item; vl_click = click; vl_thumbs = thumbs; vl_hold = NULL;
    vl_cols = thumbs == 2 ? 2 : 1;                 /* 2: a grid of covers */
    vl_metrics();
    for (int k = 0; k < VL_POOL; k++) {
        vr[k].idx = -1;
        lv_obj_add_flag(vr[k].o, LV_OBJ_FLAG_HIDDEN);
        if (vr[k].thumb == 1) vr[k].thumb = 0;     /* its job was just dropped */
    }
    lv_obj_set_height(vl_space, vl_rows() * vl_h);
    vl_layout();
    int max = vl_rows() * vl_h - lv_obj_get_height(lib_list);
    if (y > max) y = max;
    if (y < 0) y = 0;
    lv_obj_scroll_to_y(lib_list, y, LV_ANIM_OFF);
    vl_update();
}

static void vl_scroll_cb(lv_event_t *e) { (void)e; vl_update(); }

static void vl_create(lv_obj_t *parent) {
    lib_list = lv_obj_create(parent);
    lv_obj_set_width(lib_list, lv_pct(100));
    lv_obj_set_flex_grow(lib_list, 1);
    lv_obj_set_style_bg_opa(lib_list, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(lib_list, 0, 0);
    lv_obj_set_style_radius(lib_list, 0, 0);
    lv_obj_set_style_pad_all(lib_list, 0, 0);
    lv_obj_set_scroll_dir(lib_list, LV_DIR_VER);
    lv_obj_set_scrollbar_mode(lib_list, LV_SCROLLBAR_MODE_ACTIVE);
    lv_obj_add_event_cb(lib_list, vl_scroll_cb, LV_EVENT_SCROLL, NULL);
    vl_space = lv_obj_create(lib_list);
    lv_obj_remove_style_all(vl_space);
    lv_obj_remove_flag(vl_space, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_size(vl_space, 1, 0);
    vl_metrics();
    for (int k = 0; k < VL_POOL; k++) {
        vrow *r = &vr[k];
        memset(r, 0, sizeof *r);
        r->idx = -1;
        r->o = lv_obj_create(lib_list);
        lv_obj_remove_style_all(r->o);
        lv_obj_remove_flag(r->o, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_CLICK_FOCUSABLE | LV_OBJ_FLAG_SCROLL_ON_FOCUS);
        lv_obj_add_flag(r->o, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_HIDDEN);
        lv_obj_set_style_bg_color(r->o, lv_color_hex(PAL[theme][P_PRESS]), LV_STATE_PRESSED);   /* opaque: no blending */
        lv_obj_set_style_bg_opa(r->o, LV_OPA_COVER, LV_STATE_PRESSED);
        lv_obj_set_style_border_side(r->o, LV_BORDER_SIDE_BOTTOM, 0);
        lv_obj_set_style_border_width(r->o, 1, 0);
        lv_obj_set_style_border_color(r->o, lv_color_hex(PAL[theme][P_LINE]), 0);
        lv_obj_add_event_cb(r->o, vl_row_cb, LV_EVENT_CLICKED, r);
        lv_obj_add_event_cb(r->o, vl_row_cb, LV_EVENT_LONG_PRESSED, r);
        lv_obj_add_event_cb(r->o, vl_press_cb, LV_EVENT_PRESSED, r);
        lv_obj_add_event_cb(r->o, vl_press_cb, LV_EVENT_RELEASED, r);
        lv_obj_add_event_cb(r->o, vl_press_cb, LV_EVENT_PRESS_LOST, r);
        r->cv = lv_canvas_create(r->o);            /* first child: under the art and the icon */
        r->img = lv_image_create(r->o);
        lv_obj_set_size(r->img, THUMB, THUMB);
        lv_obj_add_flag(r->img, LV_OBJ_FLAG_HIDDEN);
        r->ico = label(r->o, f_m, C_MUTED, "");
        lv_obj_set_style_text_align(r->ico, LV_TEXT_ALIGN_CENTER, 0);
        r->t1 = label(r->o, f_m, C_TEXT, "");
        r->t2 = label(r->o, f_s, C_MUTED, "");
        lv_label_set_long_mode(r->t1, LV_LABEL_LONG_DOT);   /* long names: "...", not an endless scroll animation */
        lv_label_set_long_mode(r->t2, LV_LABEL_LONG_DOT);
        lv_obj_set_style_text_opa(r->t1, LV_OPA_TRANSP, 0);   /* drawn by the canvas */
        lv_obj_set_style_text_opa(r->t2, LV_OPA_TRANSP, 0);
        lv_obj_add_flag(r->t2, LV_OBJ_FLAG_HIDDEN);
    }
}

/* letter index (iPod nano: drag down the index, a large letter shows over the list); rows end before it */
#define IDX_W 52
#define IDX_MIN 12                                 /* rows before a list gets an index */
static lv_obj_t *lib_idx, *lib_big;
static char idx_key[40];
static int idx_row[40], nidx, idx_rows;
static void idx_note(int row, const char *text) {   /* rows in list order: the first row of each initial */
    char k = (char)lib_initial(text);
    for (int i = 0; i < nidx; i++) if (idx_key[i] == k) return;
    if (nidx < 40) { idx_key[nidx] = k; idx_row[nidx++] = row; }
}

static void idx_layout(void) {                     /* after a list build and after a text size change */
    if (!lib_idx) return;
    lv_obj_clean(lib_idx);
    int on = idx_rows >= IDX_MIN && nidx >= 2;
    if (on) lv_obj_set_style_pad_right(lib_list, IDX_W, 0);
    else lv_obj_set_style_pad_right(lib_list, 0, 0);    /* not the theme's 16 px (removing the local value fell back to it) */
    if (!on) { lv_obj_add_flag(lib_idx, LV_OBJ_FLAG_HIDDEN); return; }
    lv_obj_update_layout(lib_list);
    lv_area_t la, pa;
    lv_obj_get_coords(lib_list, &la);
    lv_obj_get_coords(lv_obj_get_parent(lib_list), &pa);
    int h = lv_area_get_height(&la), lh = lv_font_get_line_height(f_s), fit = h / lh;
    lv_obj_set_pos(lib_idx, W - IDX_W, la.y1 - pa.y1);
    lv_obj_set_size(lib_idx, IDX_W, h);
    int step = fit > 0 ? (nidx + fit - 1) / fit : nidx;   /* too many for the height: every step-th is drawn */
    for (int k = 0; k < nidx; k += step) {
        char t[2] = {idx_key[k], 0};
        lv_obj_t *l = label(lib_idx, f_s, C_TEXT, t);
        lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_set_width(l, lv_pct(100));
    }
    lv_obj_remove_flag(lib_idx, LV_OBJ_FLAG_HIDDEN);
}

static void idx_cb(lv_event_t *e) {
    lv_event_code_t c = lv_event_get_code(e);
    if (c == LV_EVENT_RELEASED || c == LV_EVENT_PRESS_LOST) { lv_obj_add_flag(lib_big, LV_OBJ_FLAG_HIDDEN); return; }
    lv_point_t p;
    lv_indev_get_point(lv_indev_active(), &p);
    lv_area_t a;
    lv_obj_get_coords(lib_idx, &a);
    int h = lv_area_get_height(&a);
    if (h <= 0 || !nidx) return;
    /* every initial along the strip, also those not drawn when they don't all fit (iOS: the finger passes through
       the whole alphabet, the large letter says which) - not only the drawn ones: with 20 000 songs, Q was 800 rows
       of scrolling away from P */
    int k = (p.y - a.y1) * nidx / h;
    k = k < 0 ? 0 : k >= nidx ? nidx - 1 : k;
    lv_obj_scroll_by_bounded(lib_list, 0, lv_obj_get_scroll_y(lib_list) - vl_y(idx_row[k]), LV_ANIM_OFF);
    char t[2] = {idx_key[k], 0};
    lv_label_set_text(lv_obj_get_child(lib_big, 0), t);
    lv_obj_remove_flag(lib_big, LV_OBJ_FLAG_HIDDEN);
}

static void lib_back(int top);
static void settings_back(int top);
static int lib_depth(void);
static int set_tab = -1;                          /* open settings section, -1: the list of sections */
/* Swipe right = back. Distance-based, not LVGL's gesture: that needs >= 3 px per 10 ms read, so a slow sideways drag
   fell through to a click and opened (or played) the row under it - seen on the device. A sideways move of 40 px
   (twice the vertical) is a swipe: the press then makes no click; released 60 px right of the start = back. */
static int sw_x0, sw_y0, sw_on, sw_prev, sw_block;
static void swipe_back(void *u) {
    (void)u;
    if (cur_page == 1 && lib_depth()) lib_back(0);
    else if (cur_page == 2 && set_tab >= 0) settings_back(0);
}
static void swipe_track(lv_indev_t *in, int x, int y, int down) {
    if (down && !sw_prev) {                        /* press: where it starts decides whether it can be a swipe */
        sw_x0 = x; sw_y0 = y; sw_on = 0;
        lv_point_t p = {x, y};
        lv_obj_t *o = lv_obj_get_child_count(lv_layer_top()) ? NULL : lv_indev_search_obj(lv_screen_active(), &p);
        sw_block = !o;                              /* a dialog is open */
        for (; o; o = lv_obj_get_parent(o))         /* a slider / roller drags sideways */
            sw_block |= lv_obj_check_type(o, &lv_slider_class) || lv_obj_check_type(o, &lv_roller_class);
    }
    if (down && !sw_on && !sw_block && (cur_page == 1 || cur_page == 2) && !pnl_open) {
        int dx = x - sw_x0, dy = y - sw_y0;
        if ((dx > 40 || dx < -40) && abs(dx) > 2 * abs(dy)) { sw_on = 1; if (in) lv_indev_wait_release(in); }
    }
    if (!down && sw_prev && sw_on) {
        if (x - sw_x0 > 60) lv_async_call(swipe_back, NULL);
        sw_on = 0;
    }
    sw_prev = down;
}

static const char *card_name(const char *r) {
    return strstr(r, "sd_0") ? "TF1" : strstr(r, "sd_1") ? "TF2" : strstr(r, "udisk") ? "USB" : r;
}
static const char *base_of(const char *p) { const char *s = strrchr(p, '/'); return s ? s + 1 : p; }

static void lib_build_at(int y);
static void lib_build(void) { lib_build_at(0); }
static void files_click(int i) {
    if (i < 0 || i >= nent || (!cwd[0] && ent[i][0] == '!')) return;
    if (!cwd[0]) {
        snprintf(cwd, sizeof cwd, "%s", ent[i]);
    } else if (ent_dir[i]) {
        size_t l = strlen(cwd);
        snprintf(cwd + l, sizeof cwd - l, "/%s", ent[i]);
    } else {
        play_folder(i, 0, 0, 0);
        return;
    }
    if (vl_sp < 64) vl_stack[vl_sp++] = lv_obj_get_scroll_y(lib_list);
    lib_build();
    slide(lib_list, 1);
}

/* A card seen by the kernel but not mounted: the slot's controller (TF1 md_ingenic,mmc.1, TF2 md_ingenic,mmc.0 on
   the RS2 II, as stock maps them) has a block device, and its music root (sd_0 / sd_1) is not in. The usual cause is
   the boot misread (card_misread_tick); when that can't be fixed in place, the hint asks for a re-seat. */
static int slot_unreadable(int tf) {
    const char *dir = getenv("RS2_BLOCK_DIR"), *host = getenv(tf == 1 ? "RS2_TF1_HOST" : "RS2_TF2_HOST"),
               *roots = getenv("RS2_MUSIC_ROOTS"), *root = tf == 1 ? "sd_0" : "sd_1";
    char r[1024], p[512], l[512];
    if (!dir) dir = "/sys/class/block";
    if (!host) host = tf == 1 ? "md_ingenic,mmc.1" : "md_ingenic,mmc.0";
    snprintf(r, sizeof r, "%s", roots ? roots : "/data/mnt/sd_0:/data/mnt/sd_1:/data/mnt/udisk_0");
    int has = 0;
    for (char *t = strtok(r, ":"); t; t = strtok(NULL, ":"))
        if (strstr(t, root)) { if (lib_root_present(t)) return 0; has = 1; }
    if (!has) return 0;
    DIR *d = opendir(dir);
    int seen = 0;
    for (struct dirent *e; d && !seen && (e = readdir(d));) {
        if (strncmp(e->d_name, "mmcblk", 6) || strchr(e->d_name + 6, 'p')) continue;
        snprintf(p, sizeof p, "%s/%s", dir, e->d_name);
        ssize_t n = readlink(p, l, sizeof l - 1);
        if (n > 0) { l[n] = 0; seen = strstr(l, host) != NULL; }
    }
    if (d) closedir(d);
    return seen;
}

static void files_item(int i, vitem *it) {
    if (!cwd[0] && ent[i][0] == '!') {
        it->icon = LV_SYMBOL_WARNING;
        snprintf(it->t1, sizeof it->t1, "%s can't be read", ent[i] + 1);
        snprintf(it->t2, sizeof it->t2, "%s", T("Take the card out and put it back in"));
        return;
    }
    if (!cwd[0]) { it->icon = LV_SYMBOL_SD_CARD; snprintf(it->t1, sizeof it->t1, "%s", card_name(ent[i])); return; }
    it->icon = ent_dir[i] == 1 ? LV_SYMBOL_DIRECTORY : ent_dir[i] == 2 ? LV_SYMBOL_LIST : LV_SYMBOL_AUDIO;
    snprintf(it->t1, sizeof it->t1, "%s", ent[i]);
    if (ent_dir[i] == 1) snprintf(it->dir, sizeof it->dir, "%s/%s", cwd, ent[i]);   /* folder: its cover as the icon */
}

static void lib_cat_build(int y);
static int lib_tab;   /* Library section: 0 files, 1 albums, 2 artists, 3 genres, 4 songs, 5 album artist, 6 format;
                         -1: the list of sections (as Settings: a drill-down, "‹ Library" back) */
static void lib_build_files_at(int y);
static void lib_build_files(void) { lib_build_files_at(0); }
static const char *lib_top(void);
static void lib_build_at(int y) { if (lib_tab > 0) lib_cat_build(y); else if (!lib_tab) lib_build_files_at(y); }
static void files_hdr(void);

static void lib_build_files_at(int y) {
    for (int i = 0; i < nent; i++) free(ent[i]);
    free(ent); free(ent_dir);
    ent = NULL; ent_dir = NULL; nent = 0;
    nidx = idx_rows = 0;
    if (!cwd[0]) {                                  /* cards */
        const char *roots = getenv("RS2_MUSIC_ROOTS");
        char r[1024];
        snprintf(r, sizeof r, "%s", roots ? roots : "/data/mnt/sd_0:/data/mnt/sd_1:/data/mnt/udisk_0");
        ent = calloc(8, sizeof *ent); ent_dir = calloc(8, 1);
        for (char *t = strtok(r, ":"); t && nent < 8; t = strtok(NULL, ":")) {
            if (!lib_root_present(t)) continue;
            ent[nent] = strdup(t); ent_dir[nent++] = 1;
        }
        for (int tf = 1; tf <= 2; tf++)
            if (nent < 8 && slot_unreadable(tf)) { ent[nent] = strdup(tf == 1 ? "!TF1" : "!TF2"); ent_dir[nent++] = 0; }
        nav_set(&lib_hdr, lib_top(), nent ? "Storage" : "No card found");
        idx_layout();
        vl_set(nent, files_item, files_click, 0, y);
        return;
    }
    files_hdr();
    if (is_cue(cwd)) {                              /* tracks of a cue sheet */
        static cue_track t[100];
        int n = cue_read(cwd, NULL, 0, NULL, 0, t, 100);
        ent = calloc((size_t)n + 1, sizeof *ent); ent_dir = calloc((size_t)n + 1, 1);
        for (int i = 0; i < n; i++) {
            char nm[300];
            snprintf(nm, sizeof nm, "%02d  %s", i + 1, t[i].title[0] ? t[i].title : T("Track"));
            ent[nent++] = strdup(nm);
        }
        idx_layout();
        vl_set(nent, files_item, files_click, 0, y);
        return;
    }
    DIR *d = opendir(cwd);
    if (!d) { idx_layout(); vl_set(0, files_item, files_click, 0, 0); return; }
    int cap = 256;
    ent = malloc(sizeof *ent * cap);
    struct dirent *x;
    while ((x = readdir(d))) {
        if (x->d_name[0] == '.') continue;
        char p[1300];
        struct stat sb;
        snprintf(p, sizeof p, "%s/%s", cwd, x->d_name);
        int dir = x->d_type == DT_DIR || (x->d_type == DT_UNKNOWN && !stat(p, &sb) && S_ISDIR(sb.st_mode));
        if (!dir && !eng_playable(x->d_name)) continue;
        if (nent == cap) ent = realloc(ent, sizeof *ent * (cap *= 2));
        size_t l = strlen(x->d_name) + 2;
        ent[nent] = malloc(l);
        ent[nent][0] = dir ? '0' : is_cue(x->d_name) ? '1' : '2';   /* folders, cue sheets, files */
        memcpy(ent[nent] + 1, x->d_name, l - 1);
        nent++;
    }
    closedir(d);
    /* files a cue sheet in this folder points at are reached through the sheet: hide them */
    static cue_track t[100];
    for (int i = 0; i < nent; i++) {
        if (ent[i][0] != '1') continue;
        char p[1300];
        snprintf(p, sizeof p, "%s/%s", cwd, ent[i] + 1);
        int n = cue_read(p, NULL, 0, NULL, 0, t, 100);
        for (int k = 0; k < n; k++) {
            const char *b = strrchr(t[k].file, '/');
            for (int j = 0; j < nent; j++)
                if (ent[j][0] == '2' && !strcmp(ent[j] + 1, b ? b + 1 : t[k].file)) ent[j][0] = 'x';
        }
    }
    int keep = 0, dirs = 0;
    for (int i = 0; i < nent; i++) { if (ent[i][0] == 'x') free(ent[i]); else ent[keep++] = ent[i]; }
    nent = keep;
    qsort(ent, (size_t)nent, sizeof *ent, cmp_ent);
    ent_dir = malloc((size_t)nent + 1);
    for (int i = 0; i < nent; i++) {
        ent_dir[i] = ent[i][0] == '0' ? 1 : ent[i][0] == '1' ? 2 : 0;
        dirs += ent_dir[i] == 1;
        memmove(ent[i], ent[i] + 1, strlen(ent[i]));
        idx_note(i, ent[i]);
    }
    idx_rows = nent;
    idx_layout();
    vl_set(nent, files_item, files_click, dirs > 0, y);
}

static void files_hdr(void) {                      /* "< parent"  title */
    char par[1024];
    snprintf(par, sizeof par, "%s", cwd);
    int root = is_root(cwd);
    char *sl = strrchr(par, '/');
    if (sl) *sl = 0;
    nav_set(&lib_hdr, root ? "Storage" : is_root(par) ? card_name(par) : base_of(par), root ? card_name(cwd) : base_of(cwd));
}


/* --- library categories: stock "Albums / Artists / Genres" (category.ini; hiby_player's ALBUM_TABLE / ARTIST_TABLE /
   GENRE_TABLE). Artist and genre open their albums; an album opened from them lists "album = ? AND artist|genre = ?"
   as stock does. Tapping a track queues the album (in disc / track order) from there. --- */
#define NLT 7
/* LT_FAVS / LT_PLAYED are not tabs: Favorites and Most played open from the top of Songs (stock keeps them on its
   song-list screen, apart from the categories) */
enum { LT_FILES, LT_ALBUMS, LT_ARTISTS, LT_GENRES, LT_SONGS, LT_AARTIST, LT_FORMAT, LT_FAVS, LT_PLAYED };
static const char *const lib_tab_name[LT_PLAYED + 1] = {"Files", "Albums", "Artists", "Genres", "Songs", "Album Artist",
                                                        "Format", "Favorites", "Most played"};
static const char *const lib_tab_key[NLT] = {"lib_files", "lib_albums", "lib_artists", "lib_genres", "lib_songs",
                                             "lib_aartists", "lib_formats"};
/* on by default as on stock's category screen (hiby_main_category.view): Album Artist yes, Format no */
static const char lib_tab_def[NLT] = {1, 1, 1, 1, 1, 1, 0};
static int lib_sub;                                /* Songs: Favorites / Most played open (LT_FAVS / LT_PLAYED), or 0 */
static int lib_kind(void) { return lib_tab == LT_SONGS && lib_sub ? lib_sub : lib_tab; }   /* the list shown */
static lv_obj_t *lib_bar, *lib_tabb[NLT], *lib_sw[NLT], *lib_info;
static int lib_art = -1, lib_gen = -1, lib_alb = -1;     /* open artist / genre / album: ids in lib_get() */
static int lib_sel = -1;                                 /* open album artist / format */
static char lv_art[256], lv_gen[256], lv_alb[256], lv_alb_art[256], lv_sel[256];   /* by name: ids change on a rescan */
static int *cat_id, ncat;

static const char *music_roots(void) {
    const char *r = getenv("RS2_MUSIC_ROOTS");
    return r ? r : "/data/mnt/sd_0:/data/mnt/sd_1:/data/mnt/udisk_0";
}
static const char *lib_cache(void) { return hw_path("/data/rs2lib.tsv"); }

static void lib_play_ctx(int alb, int gen, int by_art, int at, uint64_t frame, int paused) {
    const lib_t *L = lib_get();
    const lib_album *a = &L->al[alb];
    char **paths = malloc(sizeof *paths * (size_t)a->n), dir[1024];
    int n = 0;
    for (int i = a->first; i < a->first + a->n; i++)
        if (gen < 0 || L->t[i].gen == gen) paths[n++] = (char *)L->t[i].path;   /* the engine copies them */
    snprintf(dir, sizeof dir, "@lib\t%s\t%s\t%s%s", a->name, a->artist, gen >= 0 ? L->ge[gen] : "", by_art ? "\tA" : "");
    play_queue(paths, n, at, frame, paused, dir);
    free(paths);
}
static void lib_play(int alb, int gen, int at, uint64_t frame, int paused) {
    lib_play_ctx(alb, gen, lib_tab == 2 && lib_art >= 0, at, frame, paused);   /* opened from an artist */
}

static int name_id(const char *const *v, int n, const char *s) {
    for (int i = 0; i < n; i++) if (!strcasecmp(v[i], s)) return i;
    return -1;
}
static int album_id(const char *name, const char *artist) {
    const lib_t *L = lib_get();
    for (int a = 0; a < L->nal; a++) if (!strcasecmp(L->al[a].name, name) && !strcasecmp(L->al[a].artist, artist)) return a;
    return -1;
}

static void lib_view_resolve(void) {               /* after a rescan: the same artist / genre / album, or back up */
    const lib_t *L = lib_get();
    if (lib_art >= 0) lib_art = name_id(L->ar, L->nar, lv_art);
    if (lib_gen >= 0) lib_gen = name_id(L->ge, L->nge, lv_gen);
    if (lib_alb >= 0) lib_alb = album_id(lv_alb, lv_alb_art);
    if (lib_sel >= 0) lib_sel = lib_tab == LT_AARTIST ? name_id(L->aa, L->naa, lv_sel) : name_id(L->fm, L->nfm, lv_sel);
}

/* --- Favorites and Most played (stock: COLLECT_TABLE in usrlocal_media.db, most_played.db). Kept as path lists on
   internal storage: /data/rs2fav.tsv (one path a line, in the order added; stock lists COLLECT_TABLE by rowid) and
   /data/rs2played.tsv ("count<TAB>path", in the order first played; listed by count, stock "ORDER BY frequency desc").
   A play counts once (stock @0x437da0, position event 1280): when the position passes half the track and 10 s; a
   track started from the Most played list itself doesn't count (@0x43d588). --- */
typedef struct { char **p; int *n, len, cap, dirty; } plist;
static plist favs, played;
static int fav_gen;                                /* bumped on every change: Playing's heart follows */
static int pl_find(const plist *l, const char *p) { for (int i = 0; i < l->len; i++) if (!strcmp(l->p[i], p)) return i; return -1; }
static void pl_add(plist *l, const char *p, int n) {
    if (l->len == l->cap) {
        l->cap = l->cap ? l->cap * 2 : 64;
        l->p = realloc(l->p, sizeof *l->p * (size_t)l->cap);
        l->n = realloc(l->n, sizeof *l->n * (size_t)l->cap);
    }
    l->p[l->len] = strdup(p); l->n[l->len++] = n;
}
static void pl_load(plist *l, const char *file, int counted) {
    FILE *f = fopen(hw_path(file), "r");
    char b[1300];
    while (f && fgets(b, sizeof b, f)) {
        b[strcspn(b, "\n")] = 0;
        char *t = counted ? strchr(b, '\t') : b;
        if (!t || !t[counted]) continue;
        if (pl_find(l, t + counted) < 0) pl_add(l, t + counted, counted ? atoi(b) : 0);
    }
    if (f) fclose(f);
}
static void pl_save(plist *l, const char *file, int counted) {   /* atomic: tmp + rename */
    char a[600], b[600];
    snprintf(b, sizeof b, "%s", hw_path(file));
    snprintf(a, sizeof a, "%s.tmp", b);
    FILE *f = fopen(a, "w");
    if (!f) return;
    for (int i = 0; i < l->len; i++) { if (counted) fprintf(f, "%d\t", l->n[i]); fprintf(f, "%s\n", l->p[i]); }
    if (fclose(f) == 0) rename(a, b);
    l->dirty = 0;
}
static int fav_has(const char *p) { return p[0] && pl_find(&favs, p) >= 0; }
static void fav_toggle(const char *p) {
    int i = pl_find(&favs, p);
    if (i >= 0) {
        free(favs.p[i]);
        memmove(favs.p + i, favs.p + i + 1, sizeof *favs.p * (size_t)(favs.len - i - 1));
        favs.len--;
    } else pl_add(&favs, p, 0);
    fav_gen++;
    pl_save(&favs, "/data/rs2fav.tsv", 0);
}
static void lists_refresh(void);
static void played_tick(const eng_status *s) {     /* once per play, past half the track and 10 s */
    static char cur[600];
    static int armed, gen = -1;
    static uint64_t last;
    if (strcmp(cur, s->path) || gen != queue_gen) { snprintf(cur, sizeof cur, "%s", s->path); gen = queue_gen; armed = 1; }
    /* ponytail: repeat-one restarts are seen as the position going back from the end; a seek back doesn't re-arm */
    else if (s->rate && s->pos < last && last + 2ull * s->rate >= s->len && s->pos < 2ull * s->rate) armed = 1;
    last = s->pos;
    if (!armed || !cur[0] || !s->rate || !s->len || s->state != ENG_PLAY) return;
    uint64_t ms = s->pos * 1000 / s->rate, len = s->len * 1000 / s->rate;
    if (ms <= len / 2 || ms < (uint64_t)conf_get("played_min_ms", 10000)) return;
    armed = 0;
    if (!strcmp(play_dir, "@played")) return;
    int i = pl_find(&played, cur);
    if (i < 0) pl_add(&played, cur, 1); else played.n[i]++;
    fprintf(stderr, "played %d %s\n", i < 0 ? 1 : played.n[i], cur);
    pl_save(&played, "/data/rs2played.tsv", 1);
    lists_refresh();
}

/* library track by path: an index rebuilt when the library changes */
static int *pidx, npidx;
static const lib_t *pidx_for, *pidx_lib;
static int cmp_pidx(const void *a, const void *b) {
    return strcmp(pidx_lib->t[*(const int *)a].path, pidx_lib->t[*(const int *)b].path);
}
static int track_of(const char *p) {
    const lib_t *L = lib_get();
    if (pidx_for != L) {
        free(pidx);
        pidx = malloc(sizeof *pidx * (size_t)(L->nt + 1));
        npidx = pidx ? L->nt : 0;
        for (int i = 0; i < npidx; i++) pidx[i] = i;
        pidx_lib = L;
        qsort(pidx, (size_t)npidx, sizeof *pidx, cmp_pidx);
        pidx_for = L;
    }
    int lo = 0, hi = npidx - 1;
    while (lo <= hi) {
        int m = (lo + hi) / 2, c = strcmp(L->t[pidx[m]].path, p);
        if (!c) return pidx[m];
        if (c < 0) lo = m + 1; else hi = m - 1;
    }
    return -1;
}

static int flat_tab(void) { int k = lib_kind(); return k == LT_FAVS || k == LT_PLAYED || (k >= LT_AARTIST && lib_sel >= 0); }
static const lib_t *cmp_L;
static int cmp_aa_track(const void *a, const void *b) {   /* stock: ORDER BY dis_id, ck_id, pinyin_charater */
    const lib_track *x = &cmp_L->t[*(const int *)a], *y = &cmp_L->t[*(const int *)b];
    int c = (x->disc > y->disc) - (x->disc < y->disc);
    if (!c) c = (x->track > y->track) - (x->track < y->track);
    if (!c) c = lib_collate(x->title, y->title);
    return c ? c : strcmp(x->path, y->path);
}
static int cmp_played(const void *a, const void *b) {     /* most first; a tie: the one first played first */
    int x = *(const int *)a, y = *(const int *)b;
    return played.n[x] != played.n[y] ? played.n[y] - played.n[x] : x - y;
}
/* the tracks of a flat list (an album artist / a format / Favorites / Most played): library track ids into out
   (room for nt); cnt (may be NULL): the play count of each */
static int flat_tracks(int tab, int sel, int *out, int *cnt) {
    const lib_t *L = lib_get();
    int n = 0;
    if (tab == LT_AARTIST || tab == LT_FORMAT) {
        if (sel < 0) return 0;
        if (tab == LT_FORMAT) {                    /* by title, as Songs */
            for (int i = 0; L->song && i < L->nt; i++) if (L->t[L->song[i]].fm == sel) out[n++] = L->song[i];
        } else {
            for (int i = 0; i < L->nt; i++) if (L->t[i].aa == sel) out[n++] = i;
            cmp_L = L;
            qsort(out, (size_t)n, sizeof *out, cmp_aa_track);
        }
        return n;
    }
    const plist *l = tab == LT_FAVS ? &favs : &played;
    int *ord = malloc(sizeof *ord * (size_t)(l->len + 1));
    if (!ord) return 0;
    for (int i = 0; i < l->len; i++) ord[i] = i;
    if (tab == LT_PLAYED) qsort(ord, (size_t)l->len, sizeof *ord, cmp_played);
    for (int i = 0; i < l->len && n < L->nt; i++) {   /* only what is in the library now (card in) */
        int t = track_of(l->p[ord[i]]);
        if (t < 0) continue;
        if (cnt) cnt[n] = l->n[ord[i]];
        out[n++] = t;
    }
    free(ord);
    return n;
}
static int *flat_cnt;
static void lists_refresh(void) {                  /* Songs shows the lists' counts, and the lists: up to date */
    if (lib_tab == LT_SONGS && lib_list) lib_build_at(lv_obj_get_scroll_y(lib_list));
}
static lv_obj_t *fav_box;
static char fav_pending[600];
static void fav_box_cb(lv_event_t *e) {
    int yes = (int)(intptr_t)lv_event_get_user_data(e);
    lv_msgbox_close(fav_box);
    fav_box = NULL;
    if (yes && fav_has(fav_pending)) fav_toggle(fav_pending);
    if (yes) lists_refresh();
}
static void fav_ask(const char *path) {            /* stock exception.ini collect_if */
    if (fav_box) return;
    snprintf(fav_pending, sizeof fav_pending, "%s", path);
    fav_box = lv_msgbox_create(NULL);
    lv_msgbox_add_title(fav_box, T("Favorites"));
    lv_msgbox_add_text(fav_box, T("Remove from My Favorites?"));
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(fav_box, T("Cancel")), fav_box_cb, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(fav_box, T("OK")), fav_box_cb, LV_EVENT_CLICKED, (void *)1);
}
static void fav_hold(int r) { if (r >= 0 && r < ncat) fav_ask(lib_get()->t[cat_id[r]].path); }
static void flat_play(int tab, int sel, int at, uint64_t frame, int paused) {
    const lib_t *L = lib_get();
    int *ids = malloc(sizeof *ids * (size_t)(L->nt + 1)), n = ids ? flat_tracks(tab, sel, ids, NULL) : 0;
    char **p = malloc(sizeof *p * (size_t)(n + 1)), dir[400];
    for (int i = 0; p && i < n; i++) p[i] = (char *)L->t[ids[i]].path;
    if (tab == LT_AARTIST) snprintf(dir, sizeof dir, "@aa\t%s", L->aa[sel]);
    else if (tab == LT_FORMAT) snprintf(dir, sizeof dir, "@fmt\t%s", L->fm[sel]);
    else snprintf(dir, sizeof dir, "%s", tab == LT_FAVS ? "@fav" : "@played");
    if (p && n) play_queue(p, n, at, frame, paused, dir);
    free(p); free(ids);
}
static int flat_resume(const char *dir, int at, uint64_t frame) {   /* "@aa\tname", "@fmt\tFLAC", "@fav", "@played" */
    const lib_t *L = lib_get();
    if (!strcmp(dir, "@fav") || !strcmp(dir, "@played")) { flat_play(dir[1] == 'f' ? LT_FAVS : LT_PLAYED, -1, at, frame, 1); return 1; }
    int aa = !strncmp(dir, "@aa\t", 4), sel = -1;
    if (aa) sel = name_id(L->aa, L->naa, dir + 4);
    else if (!strncmp(dir, "@fmt\t", 5)) sel = name_id(L->fm, L->nfm, dir + 5);
    else return 0;
    if (sel < 0) return 0;
    flat_play(aa ? LT_AARTIST : LT_FORMAT, sel, at, frame, 1);
    return 1;
}

/* Songs (iPod: Songs + "Shuffle Songs"): every track by title */
static const int *songs;                           /* the library's own order (sorted with the scan) */
static int nsongs;
static void songs_sort(void) { const lib_t *L = lib_get(); songs = L->song; nsongs = songs ? L->nt : 0; }
static void lib_play_songs(int at, uint64_t frame, int paused) {
    songs_sort();
    if (!nsongs) return;
    const lib_t *L = lib_get();
    char **p = malloc(sizeof *p * (size_t)nsongs);
    for (int i = 0; i < nsongs; i++) p[i] = (char *)L->t[songs[i]].path;
    play_queue(p, nsongs, at, frame, paused, "@songs");
    free(p);
}
static void shuffle_all(void) {
    songs_sort();
    if (!nsongs) return;
    mode_set(ENG_SHUFFLE);
    lib_play_songs(rand() % nsongs, 0, 0);
}

static int lib_resume(char *f, int at, uint64_t frame) {   /* "album\tartist\tgenre" from the resume file */
    char *art = strchr(f, '\t'), *gen = art ? strchr(art + 1, '\t') : NULL, *ctx = gen ? strchr(gen + 1, '\t') : NULL;
    if (!gen) return 0;
    *art++ = 0; *gen++ = 0;
    if (ctx) *ctx++ = 0;
    const lib_t *L = lib_get();
    int a = album_id(f, art), g = gen[0] ? name_id(L->ge, L->nge, gen) : -1;
    if (a < 0 || (gen[0] && g < 0)) return 0;
    lib_play_ctx(a, g, ctx && *ctx == 'A', at, frame, 1);
    return 1;
}

static int lib_level(void) {   /* 0 category list, 1 albums of an artist / genre or tracks of an album artist / format,
                                  2 an album's tracks */
    return lib_alb >= 0 ? 2 : (lib_tab == 2 && lib_art >= 0) || (lib_tab == 3 && lib_gen >= 0) || lib_sel >= 0 || lib_sub ? 1 : 0;
}
static int lib_root_on(void);
static void lib_show_root(int dir);
static int lib_cat_depth(void) { return lib_tab > 0 ? lib_level() : !lib_tab && cwd[0]; }   /* levels in a section */
static int lib_depth(void) { return lib_tab < 0 ? 0 : lib_cat_depth() + lib_root_on(); }

static void lib_back(int top) {   /* one level up; at a section's top, or held, the list of sections (else the top) */
    if (!lib_depth()) return;
    if (lib_root_on() && (top || !lib_cat_depth())) { lib_show_root(-1); return; }
    if (!lib_tab) {
        char *s = strrchr(cwd, '/');
        if (top || is_root(cwd) || !s) cwd[0] = 0; else *s = 0;
    } else if (top) { lib_art = lib_gen = lib_alb = lib_sel = -1; lib_sub = 0; }
    else if (lib_alb >= 0) lib_alb = -1;
    else { lib_art = lib_gen = lib_sel = -1; lib_sub = 0; }
    int y = top || !vl_sp ? 0 : vl_stack[--vl_sp];
    if (top) vl_sp = 0;
    lib_build_at(y);
    slide(lib_list, -1);
}

/* an album's cover: its folder's (image, else the first track's picture), but a folder that holds other albums too
   gives only the first track's own embedded picture: no other album's art (cover.c: a file = embedded only) */
static void album_art_src(const lib_t *L, const lib_album *al, char *out, size_t n) {
    snprintf(out, n, "%s", L->t[al->first].path);
    char *sl = strrchr(out, '/');
    if (!al->shared && sl) *sl = 0;
}

static void cat_item(int r, vitem *it) {           /* row r of the open category list: title, detail, art */
    const lib_t *L = lib_get();
    int id = cat_id[r], level = lib_level();
    if (flat_tab()) {                               /* title / artist (Most played: and its count) */
        const lib_track *k = &L->t[id];
        const char *a = k->artist[0] ? k->artist : L->al[k->alb].artist;
        it->icon = LV_SYMBOL_AUDIO;
        snprintf(it->t1, sizeof it->t1, "%s", k->title);
        if (lib_kind() == LT_PLAYED) snprintf(it->t2, sizeof it->t2, "%s \xc2\xb7 \xc3\x97%d", a, flat_cnt ? flat_cnt[r] : 0);
        else snprintf(it->t2, sizeof it->t2, "%s", a);
        return;
    }
    if (lib_tab == LT_AARTIST || lib_tab == LT_FORMAT) {   /* the names */
        it->icon = lib_tab == LT_AARTIST ? LV_SYMBOL_AUDIO : LV_SYMBOL_FILE;
        snprintf(it->t1, sizeof it->t1, "%s", lib_tab == LT_AARTIST ? L->aa[id] : L->fm[id]);
        return;
    }
    if (lib_tab == 4) {                             /* Songs: title / artist */
        if (id == -2) { it->icon = LV_SYMBOL_SHUFFLE; snprintf(it->t1, sizeof it->t1, "%s", T("Shuffle all")); return; }
        if (id == -3 || id == -4) {                 /* the lists stock keeps on its song-list screen */
            it->icon = id == -3 ? "\xe2\x99\xa5" : LV_SYMBOL_LIST;
            snprintf(it->t1, sizeof it->t1, "%s", T(id == -3 ? "Favorites" : "Most played"));
            snprintf(it->t2, sizeof it->t2, T("%d songs"), id == -3 ? favs.len : played.len);
            return;
        }
        const lib_track *k = &L->t[songs[id]];
        it->icon = LV_SYMBOL_AUDIO;
        snprintf(it->t1, sizeof it->t1, "%s", k->title);
        snprintf(it->t2, sizeof it->t2, "%s", k->artist[0] ? k->artist : L->al[k->alb].artist);
        return;
    }
    if (level == 2) {                               /* an album's tracks; the artist where it isn't the album's */
        const lib_track *k = &L->t[id];
        it->icon = LV_SYMBOL_AUDIO;
        if (k->track > 0) snprintf(it->t1, sizeof it->t1, "%02d  %s", k->track, k->title);
        else snprintf(it->t1, sizeof it->t1, "%s", k->title);
        if (k->artist[0] && strcasecmp(k->artist, L->al[k->alb].artist)) snprintf(it->t2, sizeof it->t2, "%s", k->artist);
        return;
    }
    if (level == 1 || lib_tab == 1) {               /* albums: name / artist (of an artist: name / tracks) */
        const lib_album *al = &L->al[id];
        it->icon = LV_SYMBOL_DIRECTORY;
        snprintf(it->t1, sizeof it->t1, "%s", al->name);
        if (level == 1 && lib_tab == 2) snprintf(it->t2, sizeof it->t2, al->n == 1 ? T("1 track") : T("%d tracks"), al->n);
        else snprintf(it->t2, sizeof it->t2, "%s", al->artist);
        album_art_src(L, al, it->dir, sizeof it->dir);
        return;
    }
    it->icon = lib_tab == 2 ? LV_SYMBOL_AUDIO : LV_SYMBOL_LIST;
    snprintf(it->t1, sizeof it->t1, "%s", lib_tab == 2 ? L->ar[id] : L->ge[id]);
}

static void lib_cat_click(int r);
static void lib_cat_build(int y) {
    const lib_t *L = lib_get();
    char t[700];
    int level = lib_level(), n = 0, thumbs = 0;
    nidx = idx_rows = 0;
    int kind = lib_kind();
    if (kind >= LT_AARTIST) {
        free(cat_id); free(flat_cnt);
        cat_id = malloc(sizeof *cat_id * (size_t)(L->nt + L->naa + L->nfm + 1));
        flat_cnt = malloc(sizeof *flat_cnt * (size_t)(L->nt + 1));
        if (!cat_id || !flat_cnt) return;
        const char *up = lib_top();
        if (flat_tab()) {
            n = flat_tracks(kind, lib_sel, cat_id, flat_cnt);
            up = lib_tab_name[lib_tab];
            if (lib_sel >= 0) snprintf(t, sizeof t, "%s", kind == LT_AARTIST ? L->aa[lib_sel] : L->fm[lib_sel]);
            else snprintf(t, sizeof t, "%s", T(lib_tab_name[kind]));
        } else {                                    /* album artists / formats */
            const char *const *v = lib_tab == LT_AARTIST ? L->aa : L->fm;
            int nv = lib_tab == LT_AARTIST ? L->naa : L->nfm;
            for (int i = 0; i < nv; i++) { idx_note(n, v[i]); cat_id[n++] = i; }
            snprintf(t, sizeof t, lib_tab == LT_AARTIST ? T("%d artists") : T("%d formats"), nv);
        }
        if (!L->nt) snprintf(t, sizeof t, "%s", T(lib_scanned() >= 0 ? "Scanning the cards\xe2\x80\xa6" : "No music found"));
        nav_set(&lib_hdr, up, t);
        ncat = n;
        idx_rows = flat_tab() ? 0 : n;
        idx_layout();
        vl_set(n, cat_item, lib_cat_click, 0, y);
        if (kind == LT_FAVS) vl_hold = fav_hold;
        return;
    }
    if (lib_tab == 4) songs_sort();
    int cap = lib_tab == 4 ? nsongs + 3 : level == 2 ? L->al[lib_alb].n : level == 1 || lib_tab == 1 ? L->nal
            : lib_tab == 2 ? L->nar : L->nge;
    free(cat_id);
    cat_id = malloc(sizeof *cat_id * (size_t)(cap + 1));
    if (lib_tab == 4) {                             /* Songs */
        cat_id[n++] = -2;                           /* "Shuffle all" */
        cat_id[n++] = -3; cat_id[n++] = -4;         /* Favorites, Most played */
        for (int i = 0; i < nsongs; i++) { idx_note(n, L->t[songs[i]].title); cat_id[n++] = i; }
        snprintf(t, sizeof t, T("%d songs"), nsongs);
        if (!L->nt) snprintf(t, sizeof t, "%s", T(lib_scanned() >= 0 ? "Scanning the cards\xe2\x80\xa6" : "No music found"));
        nav_set(&lib_hdr, lib_top(), t);
    } else if (level == 2) {
        const lib_album *a = &L->al[lib_alb];
        int from = lib_tab == 2 && lib_art >= 0 ? 1 : lib_tab == 3 && lib_gen >= 0 ? 2 : 0;
        snprintf(t, sizeof t, "%s \xc2\xb7 %s", a->name, a->artist);
        nav_set(&lib_hdr, from == 1 ? L->ar[lib_art] : from == 2 ? L->ge[lib_gen] : "Albums", t);
        for (int i = a->first; i < a->first + a->n; i++)
            if (lib_gen < 0 || L->t[i].gen == lib_gen) cat_id[n++] = i;
    } else {
        if (level == 1 || lib_tab == 1) {           /* albums: all, or of the open artist / genre */
            int by_art = level == 1 && lib_tab == 2;
            thumbs = level == 0 ? 2 : 1;                 /* the Albums tab: a grid of covers */
            for (int a = 0; a < L->nal; a++) {
                if (level == 1 && (by_art ? L->al[a].art != lib_art : !lib_genre_in(L, a, lib_gen))) continue;
                idx_note(n, L->al[a].name);
                cat_id[n++] = a;
            }
            if (level == 1) snprintf(t, sizeof t, "%s", by_art ? L->ar[lib_art] : L->ge[lib_gen]);
            else snprintf(t, sizeof t, T("%d albums"), L->nal);
        } else {                                    /* artists or genres */
            const char *const *v = lib_tab == 2 ? L->ar : L->ge;
            int nv = lib_tab == 2 ? L->nar : L->nge;
            for (int i = 0; i < nv; i++) { idx_note(n, v[i]); cat_id[n++] = i; }
            snprintf(t, sizeof t, lib_tab == 2 ? T("%d artists") : T("%d genres"), nv);
        }
        if (!L->nt) snprintf(t, sizeof t, "%s", T(lib_scanned() >= 0 ? "Scanning the cards\xe2\x80\xa6" : "No music found"));
        nav_set(&lib_hdr, level == 1 ? lib_tab_name[lib_tab] : lib_top(), t);
    }
    ncat = n;
    idx_rows = level == 2 ? 0 : n;
    idx_layout();
    vl_set(n, cat_item, lib_cat_click, thumbs, y);
    if (thumbs == 2) {                              /* the grid: the other albums' covers go to the cache meanwhile */
        char **d = malloc(sizeof *d * (size_t)(n + 1));
        int m = 0;
        for (int i = 0; d && i < n; i++) {
            char src[1100];
            album_art_src(L, &L->al[cat_id[i]], src, sizeof src);
            if (src[0] && (d[m] = strdup(src))) m++;
        }
        cover_prefetch((const char *const *)d, m, vl_tw);
        for (int i = 0; i < m; i++) free(d[i]);
        free(d);
    }
}

static void lib_cat_click(int r) {
    int level = lib_level();
    const lib_t *L = lib_get();
    if (r < 0 || r >= ncat) return;
    if (flat_tab()) { flat_play(lib_kind(), lib_sel, r, 0, 0); return; }
    if (lib_tab == LT_SONGS && (cat_id[r] == -3 || cat_id[r] == -4)) {   /* Favorites / Most played */
        lib_sub = cat_id[r] == -3 ? LT_FAVS : LT_PLAYED;
        if (vl_sp < 64) vl_stack[vl_sp++] = lv_obj_get_scroll_y(lib_list);
        lib_build();
        slide(lib_list, 1);
        return;
    }
    if (lib_tab == LT_AARTIST || lib_tab == LT_FORMAT) {
        lib_sel = cat_id[r];
        snprintf(lv_sel, sizeof lv_sel, "%s", lib_tab == LT_AARTIST ? L->aa[lib_sel] : L->fm[lib_sel]);
        if (vl_sp < 64) vl_stack[vl_sp++] = lv_obj_get_scroll_y(lib_list);
        lib_build();
        slide(lib_list, 1);
        return;
    }
    if (lib_tab == 4) {
        if (cat_id[r] == -2) shuffle_all(); else lib_play_songs(cat_id[r], 0, 0);
        return;
    } else if (level == 2) {
        lib_play(lib_alb, lib_gen, r, 0, 0);
        return;
    } else if (level == 1 || lib_tab == 1) {
        lib_alb = cat_id[r];
        snprintf(lv_alb, sizeof lv_alb, "%s", L->al[lib_alb].name);
        snprintf(lv_alb_art, sizeof lv_alb_art, "%s", L->al[lib_alb].artist);
    } else if (lib_tab == 2) {
        lib_art = cat_id[r];
        snprintf(lv_art, sizeof lv_art, "%s", L->ar[lib_art]);
    } else {
        lib_gen = cat_id[r];
        snprintf(lv_gen, sizeof lv_gen, "%s", L->ge[lib_gen]);
    }
    if (vl_sp < 64) vl_stack[vl_sp++] = lv_obj_get_scroll_y(lib_list);
    lib_build();
    slide(lib_list, 1);
}

static int lib_tab_on(int k) { return state_get(lib_tab_key[k], lib_tab_def[k]); }

static lv_obj_t *lib_root, *lib_rowb[NLT];         /* the list of sections and its rows */
static int lib_root_on(void) {                     /* two or more sections on: they get a list (one: it is the library) */
    int n = 0;
    for (int k = 0; k < NLT; k++) n += lib_tab_on(k);
    return n > 1;
}
static const char *lib_top(void) { return lib_root_on() ? "Library" : NULL; }   /* a section's top: back to the list */
static void lib_tab_set(int k) {                   /* open section k (its top) */
    lib_tab = k;
    state_set("lib_tab", k);
    lib_art = lib_gen = lib_alb = lib_sel = -1;
    lib_sub = 0;
    vl_sp = 0;
    if (lib_root) lv_obj_add_flag(lib_root, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(lib_list, LV_OBJ_FLAG_HIDDEN);
    lib_build();
}
static void lib_show_root(int dir) {               /* the list of sections, as Settings' */
    lib_tab = -1;
    state_set("lib_tab", -1);
    lib_art = lib_gen = lib_alb = lib_sel = -1;
    lib_sub = 0;
    vl_sp = 0;
    nidx = idx_rows = 0;
    idx_layout();                                  /* no letter index here */
    lv_obj_add_flag(lib_list, LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(lib_root, LV_OBJ_FLAG_HIDDEN);
    nav_set(&lib_hdr, NULL, "Library");
    slide(lib_root, dir);
}
static void lib_tab_cb(lv_event_t *e) { lib_tab_set((int)(intptr_t)lv_event_get_user_data(e)); slide(lib_list, 1); }

static char names[3][64];                          /* nav bar: icon + word */
static lv_obj_t *navl[3];
static void nav_words_fit(void) {                  /* a word too long for its third of the bar loses the icon */
    for (int i = 0; i < 3 && navl[i]; i++) {
        lv_point_t z;
        lv_text_get_size(&z, names[i], lv_obj_get_style_text_font(navl[i], 0), 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
        lv_label_set_text(navl[i], z.x > (W - 8 - 16) / 3 - 8 ? strchr(names[i], ' ') + 1 : names[i]);
    }
}
static void lib_tabs_apply(void) {                 /* Settings > Music mode > Library tabs: at least one stays on */
    if (!lib_root) return;
    int n = 0, first = -1;
    for (int k = 0; k < NLT; k++) n += lib_tab_on(k);
    if (!n) {
        state_set("lib_files", 1);
        if (lib_sw[0]) lv_obj_add_state(lib_sw[0], LV_STATE_CHECKED);
    }
    n = 0;
    for (int k = 0; k < NLT; k++) {
        if (lib_tab_on(k)) { lv_obj_remove_flag(lib_rowb[k], LV_OBJ_FLAG_HIDDEN); n++; if (first < 0) first = k; }
        else lv_obj_add_flag(lib_rowb[k], LV_OBJ_FLAG_HIDDEN);
    }
    if (n < 2) { if (lib_tab != first) lib_tab_set(first); }   /* one section: it is the library */
    else if (lib_tab >= 0 && !lib_tab_on(lib_tab)) lib_show_root(0);
    else if (lib_tab >= 0 && !lib_cat_depth()) lib_build();   /* its top: the back control appears / goes */
}

static void rescan_cb(lv_event_t *e) { (void)e; lib_scan_start(music_roots(), lib_cache()); }

static int resume_retry;                           /* resume found no tracks yet: try again after each scan */
static void resume_load(void);
static void lib_tick(void) {
    char t[120];
    int sc = lib_scanned();
    if (lib_poll()) {
        lib_view_resolve();
        if (lib_tab > 0) lib_build_at(lv_obj_get_scroll_y(lib_list));
        if (resume_retry) {                        /* its card came in late (boot misread, slow mount): queue it now */
            eng_status e;
            eng_status_get(&e);
            resume_retry = 0;
            if (!e.n) resume_load();               /* nothing queued meanwhile */
        }
    }
    const lib_t *L = lib_get();
    if (sc >= 0) snprintf(t, sizeof t, T("Scanning\xe2\x80\xa6 %d files"), sc);
    else snprintf(t, sizeof t, T("%d tracks \xc2\xb7 %d albums \xc2\xb7 %d artists \xc2\xb7 %d genres"), L->nt, L->nal, L->nar, L->nge);
    if (lib_info) set_text(lib_info, t);
    if (lib_tab > 0 && !L->nt && sc >= 0 && lib_level() == 0) set_text(lib_hdr.title, t);
}

/* --- TF2 / USB disk in / out while running. Stock: sys_server's uevent -> MMC:INSERT / MMC:REMOVE, block add sd* ->
   hiby_player mounts. Here the set of mmc and sd disks is compared once a second (a directory read of /sys/class/block)
   and on a change /etc/sdboot/cards brings sd_1 and udisk_0 in line; then Files, About and the library follow. */
static void about_refresh(void);
static int ud_on;                                  /* USB drive: 0 off, 1 starting, 2 on (cards on the computer), 3 stopping */
static void ud_tick(void);
static void ud_btn_cb(lv_event_t *e);
static char cards_sig[256];
static pid_t cards_pid;
static int cards_rescan;
static void cards_sig_now(char *sig, size_t n) {
    const char *dir = getenv("RS2_BLOCK_DIR");
    DIR *d = opendir(dir ? dir : "/sys/class/block");
    size_t k = 0;
    sig[0] = 0;
    for (struct dirent *e; d && (e = readdir(d));)
        if (((!strncmp(e->d_name, "mmcblk", 6) && !strchr(e->d_name + 6, 'p')) ||          /* cards, USB disks */
             (!strncmp(e->d_name, "sd", 2) && e->d_name[2] >= 'a' && e->d_name[2] <= 'z' && !e->d_name[3])) &&
            k + strlen(e->d_name) + 24 < n) {
            struct stat st;                                    /* inode: a quick re-seat brings the same name back */
            char p[512];
            snprintf(p, sizeof p, "%s/%s", dir ? dir : "/sys/class/block", e->d_name);
            k += snprintf(sig + k, n - k, "%s:%lu ", e->d_name, lstat(p, &st) ? 0UL : (unsigned long)st.st_ino);
        }
    if (d) closedir(d);
}
/* Files open in a folder that left with its card / USB disk: up to the nearest folder still there, or the storage
   list when its root left (an empty mount point). 1 = moved. */
static int files_lost(void) {
    if (!cwd[0]) return 0;
    char r[1024], root[1024] = "";
    snprintf(r, sizeof r, "%s", music_roots());
    for (char *x = strtok(r, ":"); x; x = strtok(NULL, ":")) {
        size_t l = strlen(x);
        if (!strncmp(cwd, x, l) && (cwd[l] == '/' || !cwd[l])) { snprintf(root, sizeof root, "%s", x); break; }
    }
    if (!root[0] || !lib_root_present(root)) { cwd[0] = 0; return 1; }
    struct stat st;
    int up = 0;
    while (strcmp(cwd, root) && stat(cwd, &st)) { *strrchr(cwd, '/') = 0; up = 1; }   /* a cue sheet is a file: kept */
    return up;
}

/* Boot misread: on some boots the kernel identifies a card as "SD032 30.6 MiB" with serial 0xffffffff (date 02/2006),
   seen with two different cards in either slot. The card is asked ~0.2 s after the shared slot power (GPIO 91)
   comes on and answers with a placeholder identity; a correct read at boot comes later. Re-identifying it once it has
   been powered a while fixes it (checked on the device: unbind + bind of md_ingenic,mmc.1 -> "SN01T 954 GiB", then
   hot-plug mounts it). TF2's controller (mmc.0) owns the shared power, and restarting it took TF1 down with it, so
   TF2 is only restarted while TF1 is empty; otherwise the Files hint asks for a re-seat. 3 tries per slot, then the
   hint. Nothing else is touched: the kernel and its driver stay stock. */
static int card_misread(const char *host) {
    char d[600], p[700], name[32] = "", ser[32] = "";
    snprintf(d, sizeof d, "%s", hw_path("/sys/devices/platform/"));
    snprintf(d + strlen(d), sizeof d - strlen(d), "%s/mmc_host", host);
    DIR *h = opendir(d);
    int bad = 0;
    for (struct dirent *e; h && !bad && (e = readdir(h));) {
        if (strncmp(e->d_name, "mmc", 3)) continue;
        snprintf(p, sizeof p, "%s/%s", d, e->d_name);
        DIR *c = opendir(p);
        for (struct dirent *f; c && !bad && (f = readdir(c));) {
            if (strncmp(f->d_name, "mmc", 3) || !strchr(f->d_name, ':')) continue;
            char q[900];
            snprintf(q, sizeof q, "%s/%s/name", p, f->d_name);
            FILE *x = fopen(q, "r");
            if (x) { if (!fgets(name, sizeof name, x)) name[0] = 0; fclose(x); }
            snprintf(q, sizeof q, "%s/%s/serial", p, f->d_name);
            if ((x = fopen(q, "r"))) { if (!fgets(ser, sizeof ser, x)) ser[0] = 0; fclose(x); }
            bad = !strncmp(name, "SD032", 5) && !strncmp(ser, "0xffffffff", 10);
        }
        if (c) closedir(c);
    }
    if (h) closedir(h);
    return bad;
}
static int slot_has_card(const char *host) {        /* a card (any identity) behind that controller */
    char d[600];
    snprintf(d, sizeof d, "%s", hw_path("/sys/devices/platform/"));
    snprintf(d + strlen(d), sizeof d - strlen(d), "%s/mmc_host", host);
    DIR *h = opendir(d);
    int any = 0;
    for (struct dirent *e; h && !any && (e = readdir(h));) {
        if (strncmp(e->d_name, "mmc", 3)) continue;
        char p[700];
        snprintf(p, sizeof p, "%s/%s", d, e->d_name);
        DIR *c = opendir(p);
        for (struct dirent *f; c && !any && (f = readdir(c));) any = !strncmp(f->d_name, "mmc", 3) && strchr(f->d_name, ':');
        if (c) closedir(c);
    }
    if (h) closedir(h);
    return any;
}
static void card_misread_tick(void) {
    static int tries[2];
    static const char *const host[2] = {"md_ingenic,mmc.1", "md_ingenic,mmc.0"};   /* TF1, TF2 */
    for (int s = 0; s < 2; s++) {
        if (!card_misread(host[s])) { tries[s] = 0; continue; }
        if (tries[s] >= 3) continue;
        if (s == 1 && slot_has_card(host[0])) continue;   /* restarting mmc.0 would cut TF1's power */
        tries[s]++;
        fprintf(stderr, "rs2player: TF%d misread (SD032, serial ffffffff): re-identifying %s, try %d\n", s + 1, host[s], tries[s]);
        hw_write("/sys/bus/platform/drivers/md_ingenic,mmc/unbind", host[s]);
        usleep(200000);
        hw_write("/sys/bus/platform/drivers/md_ingenic,mmc/bind", host[s]);
    }
}

static void cards_tick(void) {
    static uint32_t last;
    if (cards_pid > 0 && waitpid(cards_pid, NULL, WNOHANG) == cards_pid) { cards_pid = 0; cards_rescan = 1; }
    if (ud_on) return;                             /* the cards are the computer's: no mounting, no rescans */
    if (cards_rescan && lib_scan_start(music_roots(), lib_cache())) {    /* retried while a scan still runs */
        cards_rescan = 0;
        if (lib_tab == 0 && (!cwd[0] || files_lost())) { vl_sp = 0; lib_build(); }   /* card list, or out of a gone folder */
        about_refresh();
    }
    if (now_ms() - last < 1000) return;
    last = now_ms();
    card_misread_tick();
    char sig[256];
    cards_sig_now(sig, sizeof sig);
    if (!strcmp(sig, cards_sig) || cards_pid > 0) return;
    snprintf(cards_sig, sizeof cards_sig, "%s", sig);
    const char *cmd = getenv("RS2_CARDS_CMD");
    if (!cmd) cmd = "/etc/sdboot/cards";
    if (access(cmd, X_OK)) { cards_rescan = 1; return; }
    pid_t p = fork();
    if (p == 0) {
        int fd = open("/dev/null", O_RDWR);
        if (fd >= 0) { dup2(fd, 0); dup2(fd, 1); dup2(fd, 2); }
        execl(cmd, cmd, (char *)NULL);
        _exit(127);
    }
    if (p > 0) cards_pid = p; else cards_rescan = 1;
}

/* --- now playing --- */
static void play_cb(lv_event_t *e) { (void)e; eng_toggle(); }
static void next_cb(lv_event_t *e) { (void)e; eng_next(); }
static void prev_cb(lv_event_t *e) { (void)e; eng_prev(); }
static void seek_cb(lv_event_t *e) { eng_seek(lv_slider_get_value(lv_event_get_target(e)) / 1000.0); }

static void set_text(lv_obj_t *l, const char *t) {   /* redraw only on change: tick_ui runs 5x/s */
    if (strcmp(lv_label_get_text(l), t)) lv_label_set_text(l, t);
}

static void fmt_time(char *b, size_t n, uint64_t frames, unsigned rate) {
    unsigned s = rate ? (unsigned)(frames / rate) : 0;
    snprintf(b, n, "%u:%02u", s / 60, s % 60);
}

static void pnl_tick(const char *status, const eng_status *s);
static void led_tick(void);

/* ---- lyrics (stock lyric_size / lyric_color): sidecar .lrc, else the LYRICS tag; timed [mm:ss.xx] lines ---- */
static struct { uint32_t ms; char *t; } *ly;
static int nly;
static char *ly_text;
static lv_obj_t *np_lyric;
static int ly_cmp(const void *a, const void *b) {
    uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b;
    return x < y ? -1 : x > y;
}

static void lyrics_parse(char *txt) {
    int cap = 0;
    for (char *line = txt, *nx; line && *line; line = nx) {
        nx = strchr(line, '\n');
        if (nx) *nx++ = 0;
        line[strcspn(line, "\r")] = 0;
        uint32_t ts[16];
        int nt = 0, mm, ss, cs = 0, used;
        char *q = line;
        while (*q == '[' && nt < 16) {               /* "[01:02.34][01:40.00]text" (several stamps per line) */
            char frac[8] = "";
            if (sscanf(q, "[%d:%d%n", &mm, &ss, &used) != 2) break;
            q += used;
            if (*q == '.' || *q == ':') { sscanf(q + 1, "%7[0-9]", frac); q += 1 + strlen(frac); }
            if (*q != ']') break;
            q++;
            cs = frac[0] ? atoi(frac) * (strlen(frac) == 1 ? 100 : strlen(frac) == 2 ? 10 : 1) : 0;
            if (strlen(frac) > 3) cs = 0;
            ts[nt++] = (uint32_t)(mm * 60000 + ss * 1000 + cs);
        }
        for (int k = 0; k < nt; k++) {
            if (nly == cap) ly = realloc(ly, sizeof *ly * (size_t)(cap = cap ? cap * 2 : 64));
            ly[nly].ms = ts[k]; ly[nly++].t = q;
        }
    }
    qsort(ly, (size_t)nly, sizeof *ly, ly_cmp);
}

static void lyrics_load(const char *path) {
    free(ly); ly = NULL; nly = 0;
    free(ly_text); ly_text = NULL;
    if (!path[0] || strchr(path, '#')) return;      /* cue tracks: no per-track lyrics */
    char p[700];
    snprintf(p, sizeof p, "%s", path);
    char *dot = strrchr(p, '.');
    if (dot) {
        static const char *const ext[2] = {".lrc", ".LRC"};
        for (int i = 0; i < 2 && !ly_text; i++) {
            strcpy(dot, ext[i]);
            FILE *f = fopen(p, "rb");
            if (!f) continue;
            ly_text = calloc(1, 65537);
            size_t n = ly_text ? fread(ly_text, 1, 65536, f) : 0;
            fclose(f);
            if (ly_text && n >= 3 && !memcmp(ly_text, "\xef\xbb\xbf", 3)) memmove(ly_text, ly_text + 3, n - 2);   /* BOM */
        }
    }
    if (!ly_text) {                                  /* embedded: LYRICS / UNSYNCEDLYRICS / ID3 USLT */
        static dec_t ld;
        if (dec_open(&ld, path) == 0) {
            if (ld.lyrics[0]) ly_text = strdup(ld.lyrics);
            dec_close(&ld);
        }
    }
    if (ly_text) lyrics_parse(ly_text);
}

static void lyrics_tick(const eng_status *s) {
    if (!np_lyric) return;
    int show = nly > 0 && s->rate && state_get("lyrics", 0);   /* stock: lyrics hidden until asked for */
    if (show == lv_obj_has_flag(np_lyric, LV_OBJ_FLAG_HIDDEN)) {      /* lyrics: smaller record makes room */
        if (show) lv_obj_remove_flag(np_lyric, LV_OBJ_FLAG_HIDDEN); else lv_obj_add_flag(np_lyric, LV_OBJ_FLAG_HIDDEN);
        np_art_layout(show ? 200 : 256);                 /* 256 = 1:1 */
    }
    if (!show) return;
    static const lv_font_t **const fz[4] = {&f_s, &f_m, &f_l, &f_l};
    static const uint32_t col[2][4] = {{0xFF8A50, 0xE9E5DC, 0xAAA79F, 0xE8B04A}, {0x9A3409, 0x1E1F21, 0x57554F, 0x7A4F00}};
    int sz = state_get("lyric_size", 1) & 3, cl = state_get("lyric_color", 0) & 3;
    const lv_font_t *f = *fz[sz];
    if (lv_obj_get_style_text_font(np_lyric, 0) != f) lv_obj_set_style_text_font(np_lyric, f, 0);
    lv_obj_set_style_text_color(np_lyric, lv_color_hex(col[theme][cl]), 0);
    lv_obj_set_height(np_lyric, 2 * lv_font_get_line_height(f));
    uint32_t ms = (uint32_t)(s->pos * 1000 / s->rate);
    int k = -1;
    for (int i = 0; i < nly && ly[i].ms <= ms; i++) k = i;
    set_text(np_lyric, k >= 0 ? ly[k].t : "");
}

/* ---- stock "Play through folders": the queue ran out in order mode -> the next folder beside it ---- */
static void play_folder(int sel, int at, uint64_t frame, int paused);
static int dir_has_audio(const char *d) {
    DIR *x = opendir(d);
    struct dirent *e;
    int any = 0;
    while (x && (e = readdir(x)) && !any) any = e->d_name[0] != '.' && eng_playable(e->d_name) && !is_cue(e->d_name);
    if (x) closedir(x);
    return any;
}

static int subdirs(const char *d, char ***out) {      /* sorted names of the folders in d */
    DIR *x = opendir(d);
    struct dirent *e;
    int n = 0, cap = 0;
    char **v = NULL;
    while (x && (e = readdir(x))) {
        if (e->d_name[0] == '.') continue;
        char p[1300];
        struct stat sb;
        snprintf(p, sizeof p, "%s/%s", d, e->d_name);
        if (stat(p, &sb) || !S_ISDIR(sb.st_mode)) continue;
        if (n == cap) v = realloc(v, sizeof *v * (size_t)(cap = cap ? cap * 2 : 16));
        v[n++] = strdup(e->d_name);
    }
    if (x) closedir(x);
    qsort(v, (size_t)n, sizeof *v, cmp_ent);
    *out = v;
    return n;
}

static int first_audio_dir(const char *d, char *out, size_t n, int depth) {   /* d itself, else depth-first */
    if (dir_has_audio(d)) { snprintf(out, n, "%s", d); return 1; }
    char **v;
    int k = depth < 6 ? subdirs(d, &v) : 0, found = 0;
    for (int i = 0; i < k; i++) {
        char p[1300];
        snprintf(p, sizeof p, "%s/%s", d, v[i]);
        if (!found) found = first_audio_dir(p, out, n, depth + 1);
        free(v[i]);
    }
    if (k) free(v);
    return found;
}

static int is_root(const char *d) {
    const char *roots = getenv("RS2_MUSIC_ROOTS");
    char r[1024];
    snprintf(r, sizeof r, "%s", roots ? roots : "/data/mnt/sd_0:/data/mnt/sd_1:/data/mnt/udisk_0");
    for (char *t = strtok(r, ":"); t; t = strtok(NULL, ":")) if (!strcmp(t, d)) return 1;
    return 0;
}

static int folder_after(const char *dir, char *out, size_t n) {   /* next folder in browse order, any depth */
    char cur[1024], par[1024];
    snprintf(cur, sizeof cur, "%s", dir);
    while (!is_root(cur)) {
        char *sl = strrchr(cur, '/');
        if (!sl || sl == cur) return 0;
        snprintf(par, sizeof par, "%.*s", (int)(sl - cur), cur);
        char **v;
        int k = subdirs(par, &v), i, found = 0;
        for (i = 0; i < k && strcmp(v[i], sl + 1); i++) {}
        for (int j = i + 1; j < k && !found; j++) {
            char p[1300];
            snprintf(p, sizeof p, "%s/%s", par, v[j]);
            found = first_audio_dir(p, out, n, 0);
        }
        for (int j = 0; j < k; j++) free(v[j]);
        if (k) free(v);
        if (found) return 1;
        snprintf(cur, sizeof cur, "%s", par);       /* last folder here: continue after the parent */
    }
    return 0;
}

/* stock "Play through albums" (album_skip): in order mode, after an album's last track the next album of the list it
   was opened from (all albums, the artist's or the genre's, in list order) starts. As "Play through folders". */
static void albums_tick(const eng_status *s) {
    static int done = -1;
    int ended = s->state == ENG_STOP && s->n && s->idx == s->n - 1 && done != queue_gen;
    if (ended) done = queue_gen;
    if (!ended || !state_get("album_skip", 0) || play_mode != ENG_ORDER || strncmp(play_dir, "@lib\t", 5)) return;
    char f[1024];
    snprintf(f, sizeof f, "%s", play_dir + 5);
    char *art = strchr(f, '\t'), *gen = art ? strchr(art + 1, '\t') : NULL, *ctx = gen ? strchr(gen + 1, '\t') : NULL;
    if (!gen) return;
    *art++ = 0; *gen++ = 0;
    if (ctx) *ctx++ = 0;
    const lib_t *L = lib_get();
    int a = album_id(f, art), g = gen[0] ? name_id(L->ge, L->nge, gen) : -1, by_art = ctx && *ctx == 'A';
    if (a < 0) return;
    for (int b = a + 1; b < L->nal; b++) {
        if (by_art ? L->al[b].art != L->al[a].art : g >= 0 && !lib_genre_in(L, b, g)) continue;
        fprintf(stderr, "rs2player: play through albums: %s\n", L->al[b].name);
        lib_play_ctx(b, g, by_art, 0, 0, 0);
        return;
    }
}

/* queue_gen: bumped per play_folder, so each queue continues once */
static void folders_tick(const eng_status *s) {
    static int done = -1;
    int ended = s->state == ENG_STOP && s->n && s->idx == s->n - 1 && done != queue_gen;
    if (ended) done = queue_gen;
    char next[1024];
    if (!ended || !state_get("file_skip", 0) || play_mode != ENG_ORDER || !play_dir[0] || play_dir[0] == '@' ||
        is_cue(play_dir))
        return;
    if (!folder_after(play_dir, next, sizeof next)) return;
    snprintf(cwd, sizeof cwd, "%s", next);
    lib_build_files();
    play_folder(-1, 0, 0, 0);
    if (lib_tab > 0) lib_build();
}

/* resume (stock "Resume play from last"): /data/rs2player.resume = queue folder, track number, frame */
static void resume_save(const eng_status *s) {
    if (!play_dir[0] || !s->n) return;
    char a[600], b[600];
    snprintf(a, sizeof a, "%s", hw_path("/data/rs2player.resume.tmp"));
    snprintf(b, sizeof b, "%s", hw_path("/data/rs2player.resume"));
    FILE *f = fopen(a, "w");
    if (!f) return;
    fprintf(f, "%s\n%d %llu\n", play_dir, s->idx, (unsigned long long)s->pos);
    if (fclose(f) == 0) rename(a, b);
}

static void resume_now(void) { eng_status s; eng_status_get(&s); resume_save(&s); }

static void resume_tick(const eng_status *s) {   /* on pause / track change, and every 30 s while playing */
    static int st = -1, ix = -1;
    static uint32_t at;
    uint32_t now = now_ms();
    if (s->state != st || s->idx != ix || (s->state == ENG_PLAY && now - at >= 30000)) {
        resume_save(s);
        st = s->state; ix = s->idx; at = now;
    }
}

static void resume_load(void) {
    int mode = state_get("resume", 2);
    FILE *f = mode ? fopen(hw_path("/data/rs2player.resume"), "r") : NULL;
    if (!f) return;
    char dir[1024] = "";
    int at = 0;
    unsigned long long fr = 0;
    int ok = fgets(dir, sizeof dir, f) && fscanf(f, "%d %llu", &at, &fr) == 2;
    fclose(f);
    resume_retry = ok;
    dir[strcspn(dir, "\n")] = 0;
    if (ok && !strncmp(dir, "@lib\t", 5)) { lib_resume(dir + 5, at, mode == 2 ? fr : 0); return; }   /* an album */
    if (ok && !strcmp(dir, "@songs")) { lib_play_songs(at, mode == 2 ? fr : 0, 1); return; }
    if (ok && dir[0] == '@') { flat_resume(dir, at, mode == 2 ? fr : 0); return; }   /* album artist, format, lists */
    struct stat sb;
    if (!ok || stat(dir, &sb)) return;              /* card gone / folder moved: start at the library */
    snprintf(cwd, sizeof cwd, "%s", dir);
    lib_build_files();
    if (!nent) { cwd[0] = 0; lib_build(); return; }
    play_folder(-1, at, mode == 2 ? fr : 0, 1);     /* paused: play starts it */
    if (lib_tab > 0) lib_build();
}


/* --- Playing, cassette (System > Playing screen): an original cassette drawn once per theme (Dark: smoke shell,
   Light: pastel), the cover as its label (the band under the title strip, cropped from the middle of the square
   cover), the tape on the two reels following the position. Nothing moves: no timer, no animation. The window is
   redrawn only when a pack's radius changes by a pixel (a 4 min track: about every 7 s); paused, never.
   Geometry in a 440 x 280 design box, drawn at CW px wide. --- */
#define CW 432
#define CS(v) ((v) * CW / 440)
#define CH CS(280)
static lv_obj_t *cas_img, *cas_title;
static lv_image_dsc_t cas_dsc;
static uint8_t *cas_px;                          /* RGB565A8: colour plane, then alpha */
static const uint16_t *cas_cov; static int cas_n; /* the cover while rendering */
static float cas_r[2] = {56, 26};                /* pack radii, design units: left (supply), right (take-up) */
static int cas_rp[2], cas_renders;
typedef struct { uint32_t shell, edge, dark, screw, hole, window, tape, hub, strip, strip_t; } cas_pal_t;
static const cas_pal_t CAS_PAL[2] = {
    {0x38383D, 0x4A4A50, 0x2C2C31, 0x55555C, 0x0D0D0E, 0x0E0E10, 0x3B2A21, 0xE9E4D8, 0xEAE3D3, 0x1C1B19},
    {0xE3AEB0, 0xEDC3C4, 0xD89C9F, 0x2F5F5A, 0x3A2F30, 0x1C1A1B, 0x3B2A21, 0xF4EEE2, 0xF4EEE2, 0x1F1E1C}};
static const int CAS_HUB_X[2] = {154, 286}, CAS_HUB_Y = 136;

static int in_rrect(float x, float y, float x0, float y0, float w, float h, float r) {
    float cx = x < x0 + r ? x0 + r : x > x0 + w - r ? x0 + w - r : x, cy = y < y0 + r ? y0 + r : y > y0 + h - r ? y0 + h - r : y;
    return x >= x0 && x <= x0 + w && y >= y0 && y <= y0 + h && (x - cx) * (x - cx) + (y - cy) * (y - cy) <= r * r;
}
static int in_circle(float x, float y, float cx, float cy, float r) { return (x - cx) * (x - cx) + (y - cy) * (y - cy) <= r * r; }

static int cas_in_win(float x, float y) { return in_rrect(x, y, 103.5f, 107.5f, 233, 57, 28.5f); }
/* colour at design point (x, y); -1: outside the shell (transparent) */
static int64_t cas_at(float x, float y) {
    const cas_pal_t *c = &CAS_PAL[theme];
    if (!in_rrect(x, y, 0, 0, 440, 280, 16)) return -1;
    static const float sx[5] = {15, 425, 15, 425, 220}, sy[5] = {15, 15, 265, 265, 228};
    for (int i = 0; i < 5; i++)
        if (in_circle(x, y, sx[i], sy[i], 6))
            return (fabsf(x - sx[i]) < 0.8f || fabsf(y - sy[i]) < 0.8f) && in_circle(x, y, sx[i], sy[i], 4) ? c->dark : c->screw;
    if (y >= 214) {                                                    /* the bottom guide: trapezoid with holes */
        float k = (y - 214) / 66, xl = 104 - 20 * k, xr = 336 + 20 * k;
        if (x >= xl && x <= xr) {
            if (in_circle(x, y, 150, 256, 9) || in_circle(x, y, 290, 256, 9) ||
                (y >= 248 && y <= 260 && ((x >= 186 && x <= 198) || (x >= 242 && x <= 254)))) return c->hole;
            return c->dark;
        }
    }
    if (cas_in_win(x, y)) {                                             /* window: hubs, the packs, else dark */
        for (int i = 0; i < 2; i++) {
            float dx = x - CAS_HUB_X[i], dy = y - CAS_HUB_Y, d2 = dx * dx + dy * dy;
            if (d2 <= 10 * 10) {                                        /* the hole, six teeth pointing in */
                for (int t = 0; t < 6; t++) {
                    float an = t * 3.14159265f / 3, along = dx * sinf(an) - dy * cosf(an), across = dx * cosf(an) + dy * sinf(an);
                    if (along >= 7 && along <= 12 && fabsf(across) <= 2) return c->hub;
                }
                return c->window;
            }
            if (d2 <= 17 * 17) return c->hub;
        }
        for (int i = 0; i < 2; i++) if (in_circle(x, y, CAS_HUB_X[i], CAS_HUB_Y, cas_r[i])) return c->tape;
        return c->window;
    }
    if (in_rrect(x, y, 96.5f, 100.5f, 247, 71, 35.5f)) return c->shell; /* the window's frame */
    if (in_rrect(x, y, 24, 22, 392, 170, 6)) {                          /* label: title strip, then the cover */
        if (y < 62) return c->strip;
        float u = (x - 24) / 392, v = (y - 62) / 130;
        if (!cas_cov) { int g = (int)(0x60 - 0x24 * (u + v) / 2); return (int64_t)g << 16 | (g - 2) << 8 | (g - 6); }
        int n = cas_n, cx = (int)(u * n), cy = (int)(n / 2.0f + (v - 0.5f) * 130.0f / 392 * n);
        cx = cx < 0 ? 0 : cx >= n ? n - 1 : cx; cy = cy < 0 ? 0 : cy >= n ? n - 1 : cy;
        uint16_t p = cas_cov[cy * n + cx];
        return (int64_t)((p >> 11) * 255 / 31) << 16 | ((p >> 5 & 63) * 255 / 63) << 8 | (p & 31) * 255 / 31;
    }
    if (!in_rrect(x, y, 6.75f, 6.75f, 426.5f, 266.5f, 12) && in_rrect(x, y, 5.25f, 5.25f, 429.5f, 269.5f, 13.5f)) return c->edge;
    return c->shell;
}

/* render the pixels of [x0, x1) x [y0, y1) (px), 2 x 2 samples each. win: only pixels with a sample inside the
   window (the packs; the rest of the box, label included, is left as drawn - its cover is gone by then) */
static void cas_render(int x0, int y0, int x1, int y1, int win) {
    if (!cas_px) return;
    uint16_t *col = (uint16_t *)cas_px; uint8_t *al = cas_px + (size_t)CW * CH * 2;
    for (int y = y0 < 0 ? 0 : y0; y < y1 && y < CH; y++)
        for (int x = x0 < 0 ? 0 : x0; x < x1 && x < CW; x++) {
            int r = 0, g = 0, b = 0, n = 0, in = !win;
            for (int k = 0; k < 4 && !in; k++)
                in = cas_in_win((x + 0.25f + 0.5f * (k & 1)) * 440 / CW, (y + 0.25f + 0.5f * (k >> 1)) * 440 / CW);
            if (!in) continue;
            for (int k = 0; k < 4; k++) {
                int64_t v = cas_at((x + 0.25f + 0.5f * (k & 1)) * 440 / CW, (y + 0.25f + 0.5f * (k >> 1)) * 440 / CW);
                if (v < 0) continue;
                r += (int)(v >> 16 & 255); g += (int)(v >> 8 & 255); b += (int)(v & 255); n++;
            }
            if (n) { r /= n; g /= n; b /= n; }
            col[y * CW + x] = (uint16_t)((r >> 3) << 11 | (g >> 2) << 5 | b >> 3);
            al[y * CW + x] = (uint8_t)(n * 255 / 4);
        }
    cas_renders++;
    lv_image_cache_drop(&cas_dsc);
    if (cas_img) {
        lv_area_t a, c;
        lv_obj_get_coords(cas_img, &c);
        a.x1 = c.x1 + x0; a.y1 = c.y1 + y0; a.x2 = c.x1 + x1 - 1; a.y2 = c.y1 + y1 - 1;
        lv_obj_invalidate_area(cas_img, &a);
    }
}
#define CAS_WIN_PX CS(103), CS(107), CS(337) + 2, CS(165) + 2
#define CAS_LAB_PX CS(24), CS(22), CS(416) + 1, CS(192) + 1

static void cas_cover(const uint16_t *px, int n) {
    if (!cas_img) return;
    cas_cov = px; cas_n = n;
    cas_render(CAS_LAB_PX, 0);                                         /* the window in it: drawn too */
    cas_cov = NULL;
}

/* the packs from the position: supply 56 -> 26, take-up 26 -> 56 (design units); redraw the window on a pixel change */
static void cas_packs(const eng_status *s) {
    float p = s->len ? (float)s->pos / (float)s->len : 0;
    p = p < 0 ? 0 : p > 1 ? 1 : p;
    cas_r[0] = 26 + 30 * (1 - p); cas_r[1] = 26 + 30 * p;
    int rp0 = (int)(cas_r[0] * CW / 440), rp1 = (int)(cas_r[1] * CW / 440);
    if (rp0 != cas_rp[0] || rp1 != cas_rp[1]) { cas_rp[0] = rp0; cas_rp[1] = rp1; cas_render(CAS_WIN_PX, 1); }
}

static void cas_print(void) {
    lv_area_t a = {0};
    if (cas_img) { lv_obj_update_layout(cas_img); lv_obj_get_coords(cas_img, &a); }
    fprintf(stderr, "cass on=%d packs=%d,%d renders=%d box=%d,%d\n", cas_img != NULL, cas_rp[0], cas_rp[1], cas_renders,
            (int)a.x1, (int)a.y1);
}

static lv_obj_t *cas_build(lv_obj_t *p) {
    if (!cas_px) cas_px = malloc((size_t)CW * CH * 3);
    if (!cas_px) return NULL;
    lv_obj_t *box = lv_obj_create(p);
    lv_obj_remove_style_all(box);
    lv_obj_set_size(box, CW, CH);
    lv_obj_remove_flag(box, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_remove_flag(box, LV_OBJ_FLAG_CLICKABLE);                    /* a tap does nothing (never plays / pauses) */
    memset(&cas_dsc, 0, sizeof cas_dsc);
    cas_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
    cas_dsc.header.cf = LV_COLOR_FORMAT_RGB565A8;
    cas_dsc.header.w = CW; cas_dsc.header.h = CH; cas_dsc.header.stride = CW * 2;
    cas_dsc.data = cas_px; cas_dsc.data_size = (uint32_t)CW * CH * 3;
    cas_img = NULL;
    cas_render(0, 0, CW, CH, 0);
    cas_img = lv_image_create(box);
    lv_image_set_src(cas_img, &cas_dsc);
    lv_obj_remove_flag(cas_img, LV_OBJ_FLAG_CLICKABLE);
    const cas_pal_t *c = &CAS_PAL[theme];
    cas_title = label(box, f_s, c->strip_t, "");                       /* the album, on the strip */
    lv_obj_set_style_bg_color(cas_title, lv_color_hex(c->strip), 0);
    lv_obj_set_style_bg_opa(cas_title, LV_OPA_COVER, 0);
    lv_obj_set_width(cas_title, CS(392) - 2 * CS(14));
    lv_label_set_long_mode(cas_title, LV_LABEL_LONG_DOT);
    lv_obj_set_pos(cas_title, CS(24) + CS(14), CS(22) + (CS(40) - lv_font_get_line_height(f_s)) / 2);
    cas_rp[0] = cas_rp[1] = -1;
    return box;
}

static void cas_tick(const eng_status *s) {                           /* from tick_ui, screen on */
    if (!cas_img) return;
    cas_packs(s);
    set_text(cas_title, s->album[0] ? s->album : s->title);
}

static void heart_show(const char *path);
static void tick_ui(lv_timer_t *t) {
    (void)t;
    eng_status s;
    eng_status_get(&s);
    if (strcmp(art_for, s.path)) {                  /* new track: fetch its art (background) and lyrics */
        snprintf(art_for, sizeof art_for, "%s", s.path);
        art_has = 0;
        if (s.path[0]) cover_request(0, s.path, 0, art_side, ++art_tag);
        lyrics_load(s.path);
    }
    if (!screen_off) lyrics_tick(&s);
    folders_tick(&s);
    albums_tick(&s);
    lib_tick();
    played_tick(&s);
    led_tick();
    cards_tick();
    ud_tick();
    art_poll();
    char st[160] = "";
    if (!screen_off) {
        cas_tick(&s);                                     /* screen off: nothing is drawn, no label work, no mixer /
                                                              battery reads for the status line (stock blanks the fb) */
        char a[64], b[64], sub[600], fmt[160] = "";
        set_text(np_title, s.title[0] ? s.title : T("Nothing playing"));
        heart_show(s.path);
        snprintf(sub, sizeof sub, "%s%s%s", s.artist, s.artist[0] && s.album[0] ? " \xc2\xb7 " : "", s.album);
        set_text(np_sub, sub);
        char outb[24] = "";                                /* known once the output is open (not on a paused resume) */
        if (s.out_bits) snprintf(outb, sizeof outb, " \xc2\xb7 out %u-bit", s.out_bits);
        if (s.dsd && s.d2p)
            snprintf(fmt, sizeof fmt, "%s DSD%u \xc2\xb7 PCM %g kHz%s", s.codec, s.dsd, D2P_RATE / 1000.0, outb);
        else if (s.dsd)
            snprintf(fmt, sizeof fmt, "%s DSD%u \xc2\xb7 DoP %g kHz", s.codec, s.dsd, s.rate / 1000.0);
        else if (s.rate)
            snprintf(fmt, sizeof fmt, "%s %s%s%g kHz%s%s%s%s", s.codec, s.bits ? (snprintf(b, sizeof b, "%u", s.bits), b) : "",
                     s.bits ? "/" : "", s.rate / 1000.0, outb, hw_nos_get() == 1 ? " \xc2\xb7 NOS" : "",
                     state_get("eq", 0) ? " \xc2\xb7 EQ" : "", state_get("mseb", 0) && s.rate <= 96000 ? " \xc2\xb7 MSEB" : "");
        set_text(np_fmt, fmt);
        set_text(np_err, T(s.err));                     /* engine reasons in the UI language (file names pass) */
        if (s.err[0]) lv_obj_remove_flag(np_err, LV_OBJ_FLAG_HIDDEN); else lv_obj_add_flag(np_err, LV_OBJ_FLAG_HIDDEN);
        if (!lv_slider_is_dragged(np_seek)) lv_slider_set_value(np_seek, s.len ? (int)(s.pos * 1000 / s.len) : 0, LV_ANIM_OFF);
        fmt_time(a, sizeof a, s.pos, s.rate);
        fmt_time(b, sizeof b, s.len, s.rate);
        set_text(np_pos, a);
        set_text(np_len, b);
        set_text(lv_obj_get_child(np_play, 0), s.state == ENG_PLAY ? LV_SYMBOL_PAUSE : LV_SYMBOL_PLAY);
        int g = hw_enum_get(CTL_GAIN), p = hw_enum_get(CTL_PORT), bat = hw_battery();
        char clk[40] = "";                                     /* System > Clock: 24 h / 12 h */
        int ck = state_get("clock", 1);
        if (ck) {
            time_t now = time(NULL);
            struct tm tm;
            localtime_r(&now, &tm);
            if (ck == 2) snprintf(clk, sizeof clk, "%d:%02d %s  ", (tm.tm_hour + 11) % 12 + 1, tm.tm_min, tm.tm_hour < 12 ? "AM" : "PM");
            else snprintf(clk, sizeof clk, "%02d:%02d  ", tm.tm_hour, tm.tm_min);
        }
        /* what doesn't fit goes - the output port, then the gain - so clock, lock, volume and battery stay (Big text cut
           "22:57  3.5 mm headphone" off the left edge on the device) */
        const char *pn = p >= 0 ? hw_enum_name(CTL_PORT, p) : "", *gn = g >= 0 ? hw_enum_name(CTL_GAIN, g) : "";
        if (bat >= 0 && state_get("bat_pct", 1)) snprintf(a, sizeof a, "%d%%", bat); else a[0] = 0;
        char dac[48] = "";                                     /* USB DAC: what the host sends */
        eng_uac_t u;
        eng_uac_get(&u);
        if (u.on && u.streaming && u.format == 2)                    /* native DSD, as DoP at twice the host's rate */
            snprintf(dac, sizeof dac, "USB DAC DSD%u  ", u.rate * 16 / (u.rate % 44100 ? 48000 : 44100));
        else if (u.on && u.streaming) snprintf(dac, sizeof dac, "USB DAC %g kHz%s  ", u.rate / 1000.0, u.dop ? " DoP" : "");
        else if (u.on) snprintf(dac, sizeof dac, "USB DAC  ");
        int maxw = lv_obj_get_content_width(lv_obj_get_parent(status_lbl));
        for (int drop = 0; drop < 3; drop++) {
            const char *pp = drop ? "" : pn, *gg = drop > 1 ? "" : gn;
            snprintf(st, sizeof st, "%s%s%s%s%s%s  VOL %d  %s", clk, key_lock ? T("LOCKED  ") : "", dac, pp,
                     pp[0] && gg[0] ? " \xc2\xb7 " : "", gg, vol < 0 ? 0 : vol, a);
            lv_point_t sz;
            lv_text_get_size(&sz, st, f_s, 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
            if (sz.x <= maxw) break;
        }
        set_text(status_lbl, st);
    }
    resume_tick(&s);
    pnl_tick(st, &s);
    static int pf_k;
    struct stat sb;
    if (++pf_k % 5 == 0 && !headmem && !stat("/tmp/rs2perf", &sb)) pf_print("perf");
}

static lv_obj_t *round_btn(lv_obj_t *parent, const char *sym, int size, int on, lv_event_cb_t cb) {
    lv_obj_t *b = lv_button_create(parent);              /* glass; the main action solid teal */
    lv_obj_set_size(b, size, size);
    lv_obj_set_style_radius(b, LV_RADIUS_CIRCLE, 0);
    if (on) {                                            /* lit orange key; pressed: a deeper orange */
        lv_obj_add_style(b, &st_on, 0);
        lv_obj_set_style_bg_color(b, lv_color_hex(0xD9531B), LV_STATE_PRESSED);
    }
    lv_obj_t *l = lv_label_create(b);
    lv_obj_set_style_text_font(l, &lv_font_montserrat_28, 0);
    lv_label_set_text(l, sym);
    lv_obj_center(l);
    lv_obj_add_event_cb(b, cb, LV_EVENT_PRESSED, NULL);   /* transport: act on touch-down, not release */
    return b;
}

static void toast(const char *text);
static int heart_gen = -1;
static char heart_for[600];
static void heart_show(const char *path) {         /* filled red when in Favorites, else the outline */
    if (!np_heart || (heart_gen == fav_gen && !strcmp(heart_for, path))) return;
    heart_gen = fav_gen;
    snprintf(heart_for, sizeof heart_for, "%s", path);
    lv_obj_t *l = lv_obj_get_child(np_heart, 0);
    int on = fav_has(path);
    set_text(l, on ? "\xe2\x99\xa5" : "\xe2\x99\xa1");      /* U+2665 / U+2661 */
    lv_obj_set_style_text_color(l, lv_color_hex(on ? PAL[theme][P_ERR] : C_MUTED), 0);
    if (path[0]) lv_obj_remove_flag(np_heart, LV_OBJ_FLAG_HIDDEN); else lv_obj_add_flag(np_heart, LV_OBJ_FLAG_HIDDEN);
}
static void heart_cb(lv_event_t *e) {              /* add: "Added to My Favorites"; remove: asked first, as stock */
    (void)e;
    eng_status s;
    eng_status_get(&s);
    if (!s.path[0]) return;
    if (fav_has(s.path)) { fav_ask(s.path); return; }
    fav_toggle(s.path);
    toast("Added to My Favorites");
    heart_show(s.path);
    lists_refresh();
}

static void build_now_playing(lv_obj_t *p) {
    lv_obj_set_flex_flow(p, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_flex_align(p, LV_FLEX_ALIGN_SPACE_EVENLY, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_hor(p, 24, 0);
    lv_obj_set_style_pad_ver(p, 6, 0);
    lv_obj_set_style_pad_row(p, 6, 0);
    lv_obj_remove_flag(p, LV_OBJ_FLAG_SCROLLABLE);
    int sl = W * SLEEVE_PCT / 100, d = sl * DISC_K / 100, lab = d * LAB_K / 100;
    art_side = sl;
    np_disc_img = np_sleeve = np_label = np_disc = NULL;   /* a rebuild: the old ones went with the screen */
    cas_img = cas_title = NULL;
    if (state_get("np_style", 0) == 1 && (np_art = cas_build(p))) goto texts;   /* System > Playing screen */
    np_art = lv_obj_create(p);                        /* sleeve + record: tap to spin */
    lv_obj_remove_style_all(np_art);
    lv_obj_add_flag(np_art, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(np_art, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_event_cb(np_art, disc_cb, LV_EVENT_CLICKED, NULL);
    np_disc = lv_obj_create(np_art);                  /* behind the sleeve */
    lv_obj_remove_style_all(np_disc);
    lv_obj_remove_flag(np_disc, LV_OBJ_FLAG_SCROLLABLE);
    vinyl_rgb = VINYL_BLACK;
    disc_render(d, lab);
    np_disc_img = lv_image_create(np_disc);
    lv_image_set_src(np_disc_img, &disc_dsc);
    np_label = lv_image_create(np_disc);
    label_set(NULL, 0, lab);
    lv_obj_t *hole = lv_obj_create(np_disc);          /* spindle hole: round, so it never has to turn */
    lv_obj_remove_style_all(hole);
    lv_obj_set_size(hole, 12, 12);
    lv_obj_set_style_radius(hole, LV_RADIUS_CIRCLE, 0);
    lv_obj_set_style_bg_opa(hole, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(hole, lv_color_hex(C_BG), 0);
    lv_obj_center(hole);
    np_sleeve = lv_image_create(np_art);
    sleeve_set(NULL, sl);
    for (int i = 0; i < 3; i++) lv_obj_remove_flag(lv_obj_get_child(np_disc, i), LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(np_disc, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_remove_flag(np_sleeve, LV_OBJ_FLAG_CLICKABLE);
    np_art_layout(256);
texts:;
    lv_obj_t *trow = box(p, LV_FLEX_FLOW_ROW);        /* title, and the heart at its right end as stock's */
    lv_obj_set_size(trow, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(trow, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    np_title = label(trow, f_l, C_TEXT, "");
    lv_obj_set_width(np_title, 1);
    lv_obj_set_flex_grow(np_title, 1);
    lv_label_set_long_mode(np_title, LV_LABEL_LONG_DOT);
    np_heart = lv_button_create(trow);
    lv_obj_remove_style_all(np_heart);
    lv_obj_set_size(np_heart, TARGET, TARGET);      /* a full touch target: the row is that tall */
    lv_obj_add_event_cb(np_heart, heart_cb, LV_EVENT_CLICKED, NULL);
    lv_obj_t *hl = label(np_heart, f_l, C_MUTED, "\xe2\x99\xa1");   /* U+2661 white heart */
    lv_obj_align(hl, LV_ALIGN_RIGHT_MID, 0, 0);
    heart_gen = -1;
    np_sub = label(p, f_m, C_MUTED, "");
    lv_obj_set_width(np_sub, lv_pct(100));
    lv_label_set_long_mode(np_sub, LV_LABEL_LONG_DOT);
    np_fmt = label(p, f_s, PAL[theme][P_INFO], "");
    np_lyric = label(p, f_m, C_ACCENT, "");
    lv_obj_set_width(np_lyric, lv_pct(100));
    lv_obj_set_style_text_align(np_lyric, LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_long_mode(np_lyric, LV_LABEL_LONG_DOT);
    lv_obj_add_flag(np_lyric, LV_OBJ_FLAG_HIDDEN);
    np_err = label(p, f_s, PAL[theme][P_ERR], "");
    lv_obj_set_width(np_err, lv_pct(100));
    np_seek = lv_slider_create(p);
    lv_obj_set_width(np_seek, lv_pct(100));
    lv_slider_set_range(np_seek, 0, 1000);
    lv_obj_add_event_cb(np_seek, seek_cb, LV_EVENT_RELEASED, NULL);
    lv_obj_t *times = box(p, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(times, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(times, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    np_pos = label(times, f_s, C_MUTED, "0:00");
    np_len = label(times, f_s, C_MUTED, "0:00");
    lv_obj_t *ctl = box(p, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(ctl, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(ctl, LV_FLEX_ALIGN_SPACE_EVENLY, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    round_btn(ctl, LV_SYMBOL_PREV, 72, 0, prev_cb);
    np_play = round_btn(ctl, LV_SYMBOL_PLAY, 96, 1, play_cb);
    round_btn(ctl, LV_SYMBOL_NEXT, 72, 0, next_cb);
}

/* --- output follows the jack, as stock ---
   Stock (ot_devices.json PORTS): balance > balance_lineout > headset > lineout > spdif, from the jack switches
   /sys/class/switch/{balance,headset}/state (hiby_player reads the headset one; balance seen 0 -> 1 on a 4.4 plug).
   Headphone vs line out on a jack is a choice kept per jack (stock: the pull-down line-out toggle); here: the last
   port picked for that jack in Settings. Nothing plugged: no port. Stock then routes S/PDIF at volume 0, which keeps
   the analog board powered; "none" lets it power down. Unplugging while playing pauses.
   ponytail: unverified on the DAP - the 3.5 mm switch's plugged value (taken as > 0) and stock's unplug action. */
static const char *const PORT_LOG[] = {"3.5 mm headphone", "3.5 mm line out", "4.4 mm balanced", "4.4 mm balanced line out"};
static void jack_mode(int sel) {                    /* hw.c NAMED order: 0 PO, 1 LO (3.5) | 2 BAL, 3 BAL LO (4.4) */
    if (sel == 0 || sel == 1) state_set("lo35", sel == 1);
    else if (sel == 2 || sel == 3) state_set("lo44", sel == 3);
}
static int jack_port(void) {
    if (hw_read_int("/sys/class/switch/balance/state", 0) > 0) return state_get("lo44", 0) ? 3 : 2;
    if (hw_read_int("/sys/class/switch/headset/state", 0) > 0) return state_get("lo35", 0) ? 1 : 0;
    return -1;
}
static int jack_known(void) {                      /* the jack switches exist (no switches: can't follow the jack) */
    return !access(hw_path("/sys/class/switch/balance/state"), F_OK) || !access(hw_path("/sys/class/switch/headset/state"), F_OK);
}
static void jack_tick(const eng_status *s) {
    static int last = -2;
    static uint32_t at;
    if (!state_get("port_auto", 1) || state_get("device", OUT_ANALOG) != OUT_ANALOG || !jack_known()) { last = -2; return; }
    uint32_t now = now_ms();
    if (last != -2 && now - at < (uint32_t)conf_get("jack_poll_ms", 1000)) return;
    at = now;
    int p = jack_port();
    if (p == last) return;
    int was = last;
    last = p;
    fprintf(stderr, "rs2player: jack: %s\n", p < 0 ? "nothing plugged" : PORT_LOG[p]);
    int k = vol_kind();
    hw_enum_set(CTL_PORT, p);
    if (p >= 0) {
        port_prev = p;
        state_set("port", p);
        if (dd_port) lv_dropdown_set_selected(dd_port, (uint32_t)p);
        vol_output_changed(k);
    } else if (was >= 0 && s->state == ENG_PLAY) eng_toggle();
}

/* --- settings --- */
static lv_obj_t *pending_box;

static void port_confirm_cb(lv_event_t *e) {
    int ok = (int)(intptr_t)lv_event_get_user_data(e);
    int sel = (int)lv_dropdown_get_selected(dd_port);
    if (ok) { int k = vol_kind(); hw_enum_set(CTL_PORT, sel); port_prev = sel; state_set("port", sel); jack_mode(sel); vol_output_changed(k); }
    else lv_dropdown_set_selected(dd_port, (uint32_t)(port_prev < 0 ? 0 : port_prev));
    lv_msgbox_close(pending_box);
}

static void port_cb(lv_event_t *e) {
    (void)e;
    int sel = (int)lv_dropdown_get_selected(dd_port);
    const char *n = hw_enum_name(CTL_PORT, sel);
    if (strcasestr(n, "line") || strcasestr(n, "lo")) {   /* line out = fixed full level: confirm first */
        pending_box = lv_msgbox_create(NULL);
        lv_msgbox_add_title(pending_box, "Line out");
        lv_msgbox_add_text(pending_box, "Line out runs at full fixed level. Unplug headphones / IEMs first.");
        lv_obj_add_event_cb(lv_msgbox_add_footer_button(pending_box, "Cancel"), port_confirm_cb, LV_EVENT_CLICKED, (void *)0);
        lv_obj_add_event_cb(lv_msgbox_add_footer_button(pending_box, "Switch"), port_confirm_cb, LV_EVENT_CLICKED, (void *)1);
        return;
    }
    int k = vol_kind();
    hw_enum_set(CTL_PORT, sel); port_prev = sel; state_set("port", sel); jack_mode(sel);
    vol_output_changed(k);
}

static void gain_cb(lv_event_t *e) { int s = (int)lv_dropdown_get_selected(lv_event_get_target(e)); hw_enum_set(CTL_GAIN, s); state_set("gain", s); }
static void filt_cb(lv_event_t *e) { int s = (int)lv_dropdown_get_selected(lv_event_get_target(e)); hw_filter_set(s); state_set("filter", s); }
static void nos_cb(lv_event_t *e) { int on = lv_obj_has_state(lv_event_get_target(e), LV_STATE_CHECKED); hw_nos_set(on); state_set("nos", on); }
static void out_cb(lv_event_t *e) {
    int s = (int)lv_dropdown_get_selected(lv_event_get_target(e)), k = vol_kind();
    eng_set_output(s); state_set("device", s);
    vol_output_changed(k);
}

static void eq_apply(void) {
    int db[EQ_BANDS];
    char k[8];
    for (int i = 0; i < EQ_BANDS; i++) { snprintf(k, sizeof k, "eq%d", i); db[i] = state_get(k, 0); }
    eng_eq_set(state_get("eq", 0), db);
}

static void eq_sw_cb(lv_event_t *e) { state_set("eq", lv_obj_has_state(lv_event_get_target(e), LV_STATE_CHECKED)); eq_apply(); }

static void eq_band_cb(lv_event_t *e) {
    int i = (int)(intptr_t)lv_event_get_user_data(e), v = lv_slider_get_value(lv_event_get_target(e));
    char k[8], t[16];
    snprintf(k, sizeof k, "eq%d", i);
    state_set(k, v);
    snprintf(t, sizeof t, "%+d dB", v);
    set_text(eq_val[i], t);
    eq_apply();
}

static void ms_apply(void) {
    int v[MSEB_N];
    char k[8];
    for (int i = 0; i < MSEB_N; i++) { snprintf(k, sizeof k, "ms%d", i); v[i] = state_get(k, 0); }
    eng_mseb_set(state_get("mseb", 0), v);
}

static void ms_sw_cb(lv_event_t *e) { state_set("mseb", lv_obj_has_state(lv_event_get_target(e), LV_STATE_CHECKED)); ms_apply(); }

/* a short note over the screen for 2 s (stock's toast, e.g. @0x491780 with 2000 ms) */
static lv_obj_t *toast_l;
static void toast_end(lv_timer_t *t) { (void)t; if (toast_l) { lv_obj_delete(toast_l); toast_l = NULL; } }
static void toast(const char *text) {
    toast_end(NULL);
    toast_l = label(lv_layer_top(), f_m, C_TEXT, text);
    lv_label_set_long_mode(toast_l, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(toast_l, W - 64);
    lv_obj_set_style_text_align(toast_l, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_style_bg_color(toast_l, lv_color_hex(C_KEY), 0);
    lv_obj_set_style_bg_opa(toast_l, LV_OPA_COVER, 0);
    lv_obj_set_style_pad_all(toast_l, 16, 0);
    lv_obj_set_style_radius(toast_l, 12, 0);
    lv_obj_align(toast_l, LV_ALIGN_BOTTOM_MID, 0, -120);
    lv_timer_set_repeat_count(lv_timer_create(toast_end, 2000, NULL), 1);
    fprintf(stderr, "toast: %s\n", text);
}

static void ms_pre_sync(void);
static void ms_show(int i, int v) {
    char t[8];
    snprintf(t, sizeof t, "%+d", v);
    if (ms_sl[i]) lv_slider_set_value(ms_sl[i], v, LV_ANIM_OFF);
    if (ms_val[i]) set_text(ms_val[i], t);
}
/* stock tune view (@0x557f00): with MSEB off ("Please turn on master switch first") or a preset in use ("Exit pre-set
   tuning mode for manual adjustments") a slider doesn't move: the note shows for 2 s */
static void ms_cb(lv_event_t *e) {
    int i = (int)(intptr_t)lv_event_get_user_data(e), v = lv_slider_get_value(lv_event_get_target(e));
    char k[8];
    snprintf(k, sizeof k, "ms%d", i);
    if (!state_get("mseb", 0) || state_get("ms_mode", 0)) {
        ms_show(i, state_get(k, 0));
        if (lv_event_get_code(e) == LV_EVENT_PRESSED)      /* once per touch */
            toast(!state_get("mseb", 0) ? "Please turn on master switch first" : "Exit pre-set tuning mode for manual adjustments");
        return;
    }
    if (lv_event_get_code(e) != LV_EVENT_VALUE_CHANGED) return;
    state_set(k, v);
    ms_show(i, v);
    ms_apply();
}

static void ms_range_cb(lv_event_t *e) {   /* stock ranges: fine-tuning 20, middling 40, excessive 100 */
    static const int R[3] = {20, 40, 100};
    int sel = (int)lv_dropdown_get_selected(lv_event_get_target(e)), r = R[sel];
    state_set("mseb_range", sel);
    for (int i = 0; i < MSEB_N; i++) {                 /* a narrower range clamps the values */
        char k[8];
        snprintf(k, sizeof k, "ms%d", i);
        int v = state_get(k, 0);
        v = v > r ? r : v < -r ? -r : v;
        state_set(k, v);
        if (ms_sl[i]) lv_slider_set_range(ms_sl[i], -r, r);
        ms_show(i, v);
    }
    ms_apply();
}

static void bright_cb(lv_event_t *e) { int v = lv_slider_get_value(lv_event_get_target(e)); hw_backlight_set(v); state_set("brightness", v); }

/* power-off, reboot and "stock firmware": exit codes for /etc/sdboot/run-player (43 reboot, 44 power off,
   42 stock firmware); run-player unmounts the cards first, so none is mid-write when the power goes. */
#define EXIT_POWEROFF 44
static void do_poweroff(void) {
    fprintf(stderr, "rs2player: power off\n");
    quit_code = EXIT_POWEROFF;
}

#define EXIT_RESTORE 45                                /* internal: wipe settings, then reboot */
#define EXIT_UPDATE 46                                 /* internal: install the player from cfw/update, then reboot */
#define EXIT_FLASH 47                                  /* internal: rs2ii.upt on TF1 -> HiBy's updater, then reboot */
static void resume_now(void);
static void info_box(const char *title, const char *text);
static int cfw_install(char *err, size_t n);
static void flash_note(void);
static void exit_confirm_cb(lv_event_t *e) {
    int code = (int)(intptr_t)lv_event_get_user_data(e);
    lv_msgbox_close(pending_box);
    pending_box = NULL;
    if (code && code != EXIT_RESTORE) resume_now();
    if (code == EXIT_UPDATE) {
        char err[200];
        if (cfw_install(err, sizeof err)) info_box("CFW update", err);
        else quit_code = 43;
        return;
    }
    if (code == EXIT_FLASH) {                      /* stock's own way: the ota flag, then its recovery flashes */
        const char *cmd = getenv("RS2_BOOTMODE");
        fprintf(stderr, "rs2player: flashing rs2ii.upt from TF1 (recovery)\n");
        flash_note();
        if (system(cmd ? cmd : "/usr/bin/bootmode.sh Recovery")) info_box("CFW update", "Couldn't start HiBy's updater.");
        else quit_code = 43;
        return;
    }
    if (code == EXIT_POWEROFF) do_poweroff();
    else if (code == EXIT_RESTORE) {               /* stock "Restore factory settings": our state, not the card */
        char b[600];
        snprintf(b, sizeof b, "%s", hw_path("/data/rs2player.resume"));
        state_reset();
        unlink(b);
        quit_code = 43;
    }
    else if (code) quit_code = code;
}

static void confirm_box(const char *title, const char *text, const char *ok, int code, int with_reboot) {
    if (pending_box) return;                          /* one dialog at a time (knob held, taps) */
    pending_box = lv_msgbox_create(NULL);
    lv_msgbox_add_title(pending_box, title);
    lv_msgbox_add_text(pending_box, text);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(pending_box, "Cancel"), exit_confirm_cb, LV_EVENT_CLICKED, (void *)0);
    if (with_reboot)
        lv_obj_add_event_cb(lv_msgbox_add_footer_button(pending_box, "Reboot"), exit_confirm_cb, LV_EVENT_CLICKED, (void *)43);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(pending_box, ok), exit_confirm_cb, LV_EVENT_CLICKED, (void *)(intptr_t)code);
}

static void exit_cb(lv_event_t *e) {
    int code = (int)(intptr_t)lv_event_get_user_data(e);
    if (code == 42)
        confirm_box("Stock firmware", "Reboot into HiBy's stock firmware?\n"
                    "Once: the next start asks again.", "OK", 42, 0);
    else if (code == EXIT_POWEROFF) confirm_box("Power", "Turn the player off?", "Power off", EXIT_POWEROFF, 0);
    else if (code == EXIT_RESTORE)
        confirm_box("Restore defaults", "All rs2player settings go back to defaults, then the player reboots.\n"
                    "Music on the cards is not touched.", "Reset", EXIT_RESTORE, 0);
    else confirm_box("Reboot", "Reboot the player?", "OK", 43, 0);
}

/* Screen off as stock's display layer (hiby_player hgl_fb): ioctl(fb0, FBIOBLANK, FB_BLANK_POWERDOWN), and
   FB_BLANK_UNBLANK on wake. With the backlight only at 0 the LCD controller kept scanning out 60 frames/s. While off,
   LVGL draws nothing (refresh, touch read and animation timers paused); the app timers (sleep timer, resume, idle
   power-off, charge protection, cards) keep running. Waking repaints the whole screen before the backlight returns. */
static void display_power(int on) {
    lv_display_t *d = lv_display_get_default();
    lv_indev_t *in = lv_indev_get_next(NULL);
    if (!d) return;
    if (!on) {
        lv_timer_pause(lv_display_get_refr_timer(d));
        if (in) lv_timer_pause(lv_indev_get_read_timer(in));
        lv_timer_pause(lv_anim_get_timer());
        if (fbfd >= 0) ioctl(fbfd, FBIOBLANK, FB_BLANK_POWERDOWN);
        fprintf(stderr, "rs2player: screen off, fb blanked\n");
        return;
    }
    if (fbfd >= 0) ioctl(fbfd, FBIOBLANK, FB_BLANK_UNBLANK);
    fprintf(stderr, "rs2player: screen on\n");
    struct input_event e;
    while (touchfd >= 0 && read(touchfd, &e, sizeof e) == sizeof e) {}   /* touches made in the dark: dropped */
    lv_timer_resume(lv_anim_get_timer());
    if (in) lv_timer_resume(lv_indev_get_read_timer(in));
    lv_timer_resume(lv_display_get_refr_timer(d));
    lv_obj_invalidate(lv_screen_active());
    lv_obj_invalidate(lv_layer_top());
    lv_refr_now(d);
}

static void screen_set(int off) {
    if (off == screen_off) { if (!off) last_input = now_ms(); return; }
    screen_off = off;
    if (off) { hw_backlight_set(0); display_power(0); return; }
    display_power(1);
    hw_backlight_set(state_get("brightness", 60));
    last_input = now_ms();
}

static void power_menu(void) {                         /* knob held: stock's power menu */
    confirm_box("Power", "Turn the player off?", "Power off", EXIT_POWEROFF, 1);
}

static lv_obj_t *info_bx;
static void info_close_cb(lv_event_t *e) { (void)e; lv_msgbox_close(info_bx); info_bx = NULL; }
static void info_box(const char *title, const char *text) {
    if (info_bx) lv_msgbox_close(info_bx);
    info_bx = lv_msgbox_create(NULL);
    lv_msgbox_add_title(info_bx, title);
    lv_msgbox_add_text(info_bx, text);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(info_bx, "OK"), info_close_cb, LV_EVENT_CLICKED, NULL);
}

/* ---- MSEB presets, as stock's MSEB settings (layout/theme1/dialog/tune_set.dlg: Presets, Fine-tuning / Middling /
   Excessive, Save, Load; strings str/<lang>/mseb.ini).
   Traced in hiby_player: the preset list (vg_listview_mseb_preset, filled @0x55c140) has two rows, hiby_seeds and off.
   Click handler @0x55c300: hiby_seeds with setting 66 (preset mode) off -> 66=1, load sa_mseb_defaul_value[1]
   (@0x7f2a10 via 0x47b5e0, its only caller); off with 66 on -> 66=0, put back the user's own values (setting 65).
   Table rows [0] (zeros) and [2] are never loaded, and "knight" appears only in unused layout text.
   Saved presets (stock: HB/data/mseb_list): /data/rs2mseb.tsv, one "name<TAB>v0<TAB>...v9" per line. ---- */
static const int MS_SEEDS[MSEB_N] = MS_SEEDS_INIT;   /* stock_data.h: read from the user's own hiby_player at build */
static const int MS_RANGE[3] = {20, 40, 100};
static lv_obj_t *dd_ms_pre, *dd_ms_rng, *ms_dlg, *ms_ta, *ms_kb;
typedef struct { char name[64]; int v[MSEB_N]; } ms_saved_t;
static ms_saved_t *ms_sv;
static int ms_nsv;

static void ms_pre_sync(void) {                     /* the row shows the preset mode, as stock's off / hiby_seeds */
    if (dd_ms_pre) lv_dropdown_set_selected(dd_ms_pre, state_get("ms_mode", 0) ? 0 : 1);
}
static void ms_set_all(const int *v) {
    int need = 0, rng = state_get("mseb_range", 0);
    for (int i = 0; i < MSEB_N; i++) if (abs(v[i]) > need) need = abs(v[i]);
    while (rng < 2 && MS_RANGE[rng] < need) rng++;  /* a preset wider than the range widens it */
    if (rng != state_get("mseb_range", 0)) {
        state_set("mseb_range", rng);
        if (dd_ms_rng) lv_dropdown_set_selected(dd_ms_rng, (uint32_t)rng);
    }
    for (int i = 0; i < MSEB_N; i++) {
        char k[8], t[8];
        snprintf(k, sizeof k, "ms%d", i);
        state_set(k, v[i]);
        snprintf(t, sizeof t, "%+d", v[i]);
        if (ms_sl[i]) { lv_slider_set_range(ms_sl[i], -MS_RANGE[rng], MS_RANGE[rng]); lv_slider_set_value(ms_sl[i], v[i], LV_ANIM_OFF); }
        if (ms_val[i]) set_text(ms_val[i], t);
    }
    ms_apply();
    ms_pre_sync();
}
static void ms_pre_cb(lv_event_t *e) {
    int seeds = lv_dropdown_get_selected(lv_event_get_target(e)) == 0, mode = state_get("ms_mode", 0), own[MSEB_N];
    char k[8];
    for (int i = 0; i < MSEB_N; i++) {
        snprintf(k, sizeof k, seeds ? "ms%d" : "mso%d", i);
        own[i] = state_get(k, 0);
    }
    if (seeds && !mode) {                              /* keep the user's own values, as stock's setting 65 */
        for (int i = 0; i < MSEB_N; i++) { snprintf(k, sizeof k, "mso%d", i); state_set(k, own[i]); }
        state_set("ms_mode", 1);
        ms_set_all(MS_SEEDS);
    } else if (!seeds && mode) {
        state_set("ms_mode", 0);
        ms_set_all(own);
    } else ms_pre_sync();
}

static const char *ms_file(void) { static char p[600]; snprintf(p, sizeof p, "%s", hw_path("/data/rs2mseb.tsv")); return p; }
static void ms_saved_read(void) {
    free(ms_sv);
    ms_sv = NULL;
    ms_nsv = 0;
    FILE *f = fopen(ms_file(), "r");
    char l[512];
    while (f && fgets(l, sizeof l, f)) {
        char *tab = strchr(l, '\t'), *p;
        if (!tab || tab == l) continue;
        *tab = 0;
        ms_saved_t s;
        snprintf(s.name, sizeof s.name, "%s", l);
        p = tab + 1;
        int ok = 1;
        for (int i = 0; i < MSEB_N && ok; i++) {
            char *end;
            long x = strtol(p, &end, 10);
            ok = end != p;
            s.v[i] = x < -100 ? -100 : x > 100 ? 100 : (int)x;
            p = end;
        }
        if (!ok) continue;
        ms_saved_t *n = realloc(ms_sv, (size_t)(ms_nsv + 1) * sizeof *n);
        if (!n) break;
        ms_sv = n;
        ms_sv[ms_nsv++] = s;
    }
    if (f) fclose(f);
}
static int ms_saved_write(void) {                   /* whole list, tmp + rename: never a half-written file */
    char t[620];
    snprintf(t, sizeof t, "%s.tmp", ms_file());
    FILE *f = fopen(t, "w");
    if (!f) return -1;
    for (int k = 0; k < ms_nsv; k++) {
        fputs(ms_sv[k].name, f);
        for (int i = 0; i < MSEB_N; i++) fprintf(f, "\t%d", ms_sv[k].v[i]);
        fputc('\n', f);
    }
    if (fclose(f) || rename(t, ms_file())) { unlink(t); return -1; }
    return 0;
}
static void ms_dlg_close(void) {
    if (ms_kb) { lv_obj_delete(ms_kb); ms_kb = NULL; }
    if (ms_dlg) { lv_msgbox_close(ms_dlg); ms_dlg = NULL; }
    ms_ta = NULL;
    dd_ms_pre = dd_ms_rng = NULL;                      /* the MSEB settings dialog's, gone with it */
}
static char ms_pending[64];                          /* the name waiting for "overwrite?" */
static void ms_store(const char *name) {
    ms_saved_read();
    int at = -1;
    for (int k = 0; k < ms_nsv; k++) if (!strcmp(ms_sv[k].name, name)) at = k;
    if (at < 0) {
        ms_saved_t *n = realloc(ms_sv, (size_t)(ms_nsv + 1) * sizeof *n);
        if (!n) return;
        ms_sv = n;
        at = ms_nsv++;
        snprintf(ms_sv[at].name, sizeof ms_sv[at].name, "%s", name);
    }
    for (int i = 0; i < MSEB_N; i++) { char k[8]; snprintf(k, sizeof k, "ms%d", i); ms_sv[at].v[i] = state_get(k, 0); }
    info_box("MSEB", ms_saved_write() ? "Couldn't save." : "Saved");
    fprintf(stderr, "rs2player: MSEB preset saved: %s\n", name);
}
static void ms_overwrite_cb(lv_event_t *e) {
    int ok = (int)(intptr_t)lv_event_get_user_data(e);
    ms_dlg_close();
    if (ok) ms_store(ms_pending);
}
static void ms_name_ok(void) {
    char name[64];
    snprintf(name, sizeof name, "%s", ms_ta ? lv_textarea_get_text(ms_ta) : "");
    for (char *c = name; *c; c++) if (*c == '\t' || *c == '\n' || *c == '\r') *c = ' ';
    char *s = name;
    while (*s == ' ') s++;
    for (size_t n = strlen(s); n && s[n - 1] == ' '; n--) s[n - 1] = 0;
    if (!*s) return;                                   /* stock asks again: the box stays open */
    snprintf(ms_pending, sizeof ms_pending, "%s", s);
    ms_dlg_close();
    ms_saved_read();
    for (int k = 0; k < ms_nsv; k++)
        if (!strcmp(ms_sv[k].name, ms_pending)) {      /* stock: "Do you want to overwrite this setting?" */
            ms_dlg = lv_msgbox_create(NULL);
            lv_msgbox_add_title(ms_dlg, "Save");
            lv_msgbox_add_text(ms_dlg, "Do you want to overwrite this setting?");
            lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "Cancel"), ms_overwrite_cb, LV_EVENT_CLICKED, (void *)0);
            lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "OK"), ms_overwrite_cb, LV_EVENT_CLICKED, (void *)1);
            return;
        }
    ms_store(ms_pending);
}
static void ms_name_btn_cb(lv_event_t *e) {
    if ((int)(intptr_t)lv_event_get_user_data(e)) ms_name_ok();
    else ms_dlg_close();
}
static void ms_kb_cb(lv_event_t *e) {
    if (lv_event_get_code(e) == LV_EVENT_READY) ms_name_ok();
    else if (lv_event_get_code(e) == LV_EVENT_CANCEL) ms_dlg_close();
}
static void ms_save_cb(lv_event_t *e) {             /* stock hiby_mseb_name.view: "Please enter name" */
    (void)e;
    ms_dlg_close();                                    /* from the MSEB settings dialog */
    ms_dlg = lv_msgbox_create(NULL);
    lv_obj_set_width(ms_dlg, W - 16);
    lv_obj_align(ms_dlg, LV_ALIGN_TOP_MID, 0, 48);
    lv_msgbox_add_title(ms_dlg, "Save");
    ms_ta = lv_textarea_create(lv_msgbox_get_content(ms_dlg));
    lv_obj_set_width(ms_ta, lv_pct(100));
    lv_textarea_set_one_line(ms_ta, true);
    lv_textarea_set_max_length(ms_ta, 40);
    lv_textarea_set_placeholder_text(ms_ta, T("Please enter name"));
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "Cancel"), ms_name_btn_cb, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "OK"), ms_name_btn_cb, LV_EVENT_CLICKED, (void *)1);
    ms_kb = lv_keyboard_create(lv_layer_top());
    lv_obj_set_size(ms_kb, W, H * 2 / 5);
    lv_obj_align(ms_kb, LV_ALIGN_BOTTOM_MID, 0, 0);
    lv_keyboard_set_textarea(ms_kb, ms_ta);
    lv_obj_add_event_cb(ms_kb, ms_kb_cb, LV_EVENT_ALL, NULL);
}
static void ms_load_cb(lv_event_t *e);
static lv_obj_t *setting_row(lv_obj_t *p, const char *title);
static lv_obj_t *sys_button(lv_obj_t *p, const char *name, lv_event_cb_t cb, void *ud);
/* stock mseb.ini: each bar's two ends; "key\x1f" + English: the same English word takes different translations */
static const char *const MS_END[MSEB_N][2] = {
    {"temperature_min\x1f" "Cool / Bright", "temperature_max\x1f" "Warm / Dark"},
    {"bass_low_min\x1f" "Light", "bass_low_max\x1f" "Deep"},
    {"bass_elastic_min\x1f" "Fast", "bass_elastic_max\x1f" "Thumpy"},
    {"thickness_min\x1f" "Crisp", "thickness_max\x1f" "Thick"},
    {"voice_min\x1f" "Recessed / Crisp", "voice_max\x1f" "Forward / Radio Edit"},
    {"woman_voice_min\x1f" "Detox", "woman_voice_max\x1f" "Vivid"},
    {"tooth_bass_min\x1f" "Soft", "tooth_bass_max\x1f" "Crisp"},
    {"tooth_treble_min\x1f" "Soft", "tooth_treble_max\x1f" "Crisp"},
    {"instrument_min\x1f" "Slow / Musical", "instrument_max\x1f" "Fast / Hard"},
    {"air_min\x1f" "Soft", "air_max\x1f" "Crisp"}};
static void ms_reset_ok(lv_event_t *e) {             /* "Reset all changes?": every bar to 0, out of preset mode */
    int ok = (int)(intptr_t)lv_event_get_user_data(e);
    ms_dlg_close();
    if (!ok) return;
    static const int zero[MSEB_N];
    state_set("ms_mode", 0);
    ms_set_all(zero);
    fprintf(stderr, "rs2player: MSEB reset\n");
}
static void ms_reset_cb(lv_event_t *e) {            /* stock title bar: reset icon */
    (void)e;
    ms_dlg_close();
    ms_dlg = lv_msgbox_create(NULL);
    lv_msgbox_add_title(ms_dlg, "MSEB");
    lv_msgbox_add_text(ms_dlg, "Reset all changes?");
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "Cancel"), ms_reset_ok, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "OK"), ms_reset_ok, LV_EVENT_CLICKED, (void *)1);
}
static void ms_set_close_cb(lv_event_t *e) { (void)e; ms_dlg_close(); }
static void ms_set_cb(lv_event_t *e) {              /* stock title bar: settings icon -> tune_set.dlg */
    (void)e;
    ms_dlg_close();
    ms_dlg = lv_msgbox_create(NULL);
    lv_obj_set_width(ms_dlg, W - 16);
    lv_msgbox_add_title(ms_dlg, "MSEB settings");
    lv_obj_t *c = lv_msgbox_get_content(ms_dlg);
    lv_obj_set_flex_flow(c, LV_FLEX_FLOW_COLUMN);
    dd_ms_pre = lv_dropdown_create(setting_row(c, "Presets"));
    lv_obj_set_width(dd_ms_pre, lv_pct(100));
    lv_dropdown_set_options(dd_ms_pre, "Hiby seeds\nOFF");
    lv_obj_add_event_cb(dd_ms_pre, ms_pre_cb, LV_EVENT_VALUE_CHANGED, NULL);
    dd_ms_rng = lv_dropdown_create(setting_row(c, "Adjustment range"));
    lv_obj_set_width(dd_ms_rng, lv_pct(100));
    lv_dropdown_set_options(dd_ms_rng, "Fine-tuning (-20...+20)\nMiddling (-40...+40)\nExcessive (-100...+100)");
    int rng = state_get("mseb_range", 0);
    lv_dropdown_set_selected(dd_ms_rng, (uint32_t)(rng < 0 || rng > 2 ? 0 : rng));
    lv_obj_add_event_cb(dd_ms_rng, ms_range_cb, LV_EVENT_VALUE_CHANGED, NULL);
    sys_button(c, "Save", ms_save_cb, NULL);
    sys_button(c, "Load", ms_load_cb, NULL);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "OK"), ms_set_close_cb, LV_EVENT_CLICKED, NULL);
    ms_pre_sync();
}
static int ms_rm_at = -1;
static void ms_rm_cb(lv_event_t *e) {
    int ok = (int)(intptr_t)lv_event_get_user_data(e);
    ms_dlg_close();
    if (ok && ms_rm_at >= 0 && ms_rm_at < ms_nsv) {
        fprintf(stderr, "rs2player: MSEB preset removed: %s\n", ms_sv[ms_rm_at].name);
        memmove(ms_sv + ms_rm_at, ms_sv + ms_rm_at + 1, (size_t)(ms_nsv - ms_rm_at - 1) * sizeof *ms_sv);
        ms_nsv--;
        if (ms_saved_write()) info_box("MSEB", "Couldn't save.");
    }
    ms_rm_at = -1;
    if (ok) ms_load_cb(NULL);                          /* back to the shortened list */
}
static void ms_pick_cb(lv_event_t *e) {
    int k = (int)(intptr_t)lv_event_get_user_data(e);
    ms_dlg_close();
    if (k < 0 || k >= ms_nsv) return;
    state_set("ms_mode", 0);
    ms_set_all(ms_sv[k].v);
    fprintf(stderr, "rs2player: MSEB preset loaded: %s\n", ms_sv[k].name);
    info_box("MSEB", "Loaded");
}
static void ms_del_cb(lv_event_t *e) {              /* stock: "Do you want to remove this preset?" */
    ms_rm_at = (int)(intptr_t)lv_event_get_user_data(e);
    ms_dlg_close();
    ms_dlg = lv_msgbox_create(NULL);
    lv_msgbox_add_title(ms_dlg, "Load");
    lv_msgbox_add_text(ms_dlg, "Do you want to remove this preset?");
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "Cancel"), ms_rm_cb, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "OK"), ms_rm_cb, LV_EVENT_CLICKED, (void *)1);
}
static void ms_dlg_cancel_cb(lv_event_t *e) { (void)e; ms_dlg_close(); }
static void ms_load_cb(lv_event_t *e) {
    (void)e;
    ms_dlg_close();                                    /* from the MSEB settings dialog */
    ms_saved_read();
    if (!ms_nsv) { info_box("MSEB", "No records"); return; }
    ms_dlg = lv_msgbox_create(NULL);
    lv_obj_set_width(ms_dlg, W - 16);
    lv_msgbox_add_title(ms_dlg, "Load");
    lv_obj_t *c = lv_msgbox_get_content(ms_dlg);
    lv_obj_set_style_max_height(c, H / 2, 0);
    lv_obj_set_scroll_dir(c, LV_DIR_VER);
    for (int k = 0; k < ms_nsv; k++) {
        lv_obj_t *row = box(c, LV_FLEX_FLOW_ROW);
        lv_obj_set_size(row, lv_pct(100), LV_SIZE_CONTENT);
        lv_obj_set_flex_align(row, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        lv_obj_t *b = lv_button_create(row);
        lv_obj_set_height(b, TARGET);
        lv_obj_set_flex_grow(b, 1);
        lv_obj_t *l = label(b, f_m, C_TEXT, "");
        lv_label_set_text(l, ms_sv[k].name);           /* a user's name: shown as typed */
        lv_label_set_long_mode(l, LV_LABEL_LONG_DOT);
        lv_obj_set_width(l, lv_pct(100));
        lv_obj_center(l);
        lv_obj_add_event_cb(b, ms_pick_cb, LV_EVENT_CLICKED, (void *)(intptr_t)k);
        lv_obj_t *d = lv_button_create(row);
        lv_obj_set_size(d, TARGET, TARGET);
        lv_obj_t *x = label(d, f_m, C_TEXT, LV_SYMBOL_TRASH);
        lv_obj_center(x);
        lv_obj_add_event_cb(d, ms_del_cb, LV_EVENT_CLICKED, (void *)(intptr_t)k);
    }
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ms_dlg, "Cancel"), ms_dlg_cancel_cb, LV_EVENT_CLICKED, NULL);
}

/* ---- stock "Firmware update", CFW style. The CFW lives in internal flash:
   - TF1/cfw/update/rs2player (+ rs2player.md5, optional lang.tsv): a new player -> /usr/data/rs2player.override
     (run-player prefers it; strings: /usr/data/rs2player.lang.tsv), then reboot. No flash write.
   - TF1/rs2ii.upt: the whole firmware -> HiBy's own updater (bootmode.sh Recovery: ota flag, reboot, recovery
     flashes it), exactly what stock's System > Firmware update does. ---- */
static const char *card_dir(void) {
    const char *c = getenv("RS2_CARD");
    return hw_path(c ? c : "/usr/data/mnt/sd_0");
}

static int cfw_update_paths(char *bin, char *md5, size_t n) {
    snprintf(bin, n, "%s/cfw/update/rs2player", card_dir());
    snprintf(md5, n, "%s.md5", bin);
    return !access(bin, R_OK) && !access(md5, R_OK);
}

/* HiBy's updater (recoveryd, recovery partition) waits ~11 s for the card, tries 11 times to mount it and open
   rs2ii.upt, and otherwise sets the flag back and reboots without a word (seen 3 times in 5 with a 1 TB exFAT card; it
   keeps no log). So before handing over: the new rootfs' md5 and size from the .upt's ota_update.in (a plain text
   file inside the ISO, near its start) go to /usr/data/sdboot/flash with try 1; boot.sh checks mtd2 at the next boot,
   sends it back to the updater (3 tries in all), then leaves flash.failed for flash_failed_check(). No note (an .upt
   it can't read): the flash goes ahead unchecked, as before. */
static void flash_note(void) {
    char p[700], md5[33] = "";
    long size = 0;
    snprintf(p, sizeof p, "%s/rs2ii.upt", card_dir());
    FILE *f = fopen(p, "rb");
    if (!f) return;
    static char b[1 << 20];
    size_t n = fread(b, 1, sizeof b - 1, f);
    fclose(f);
    b[n] = 0;
    for (size_t i = 0; i + 24 < n; i++) {               /* "img_name=rootfs.squashfs\nimg_size=N\nimg_md5=X" */
        if (memcmp(b + i, "img_name=rootfs.squashfs", 24)) continue;
        const char *s = strstr(b + i, "img_size="), *m = strstr(b + i, "img_md5=");
        if (s && m && s - (b + i) < 64 && m - (b + i) < 128 && sscanf(s, "img_size=%ld", &size) == 1 &&
            sscanf(m, "img_md5=%32[0-9a-f]", md5) == 1 && strlen(md5) == 32 && size > 0) break;
        md5[0] = 0;
    }
    if (!md5[0]) { fprintf(stderr, "rs2player: rs2ii.upt: no rootfs md5 found, the flash goes unchecked\n"); return; }
    char note[700];
    snprintf(note, sizeof note, "%s", hw_path("/usr/data/sdboot"));
    mkdir(note, 0755);                                 /* boot.sh makes it at every boot; a fresh /usr/data too */
    snprintf(note, sizeof note, "%s", hw_path("/usr/data/sdboot/flash"));
    f = fopen(note, "w");
    if (!f) return;
    fprintf(f, "%s %ld 1\n", md5, size);
    fclose(f);
    sync();
    fprintf(stderr, "rs2player: flash note: rootfs %s, %ld bytes\n", md5, size);
}
static void flash_failed_check(void) {              /* boot.sh gave up after 3 tries: say so once */
    char p[700];
    snprintf(p, sizeof p, "%s", hw_path("/usr/data/sdboot/flash.failed"));
    if (access(p, F_OK)) return;
    unlink(p);
    info_box("CFW update", "The update didn't install after 3 tries. Flash it again from Settings > System > CFW update.");
}

static int upt_present(void) {
    char p[700];
    snprintf(p, sizeof p, "%s/rs2ii.upt", card_dir());
    return !access(p, R_OK);
}

static int copy_file(const char *from, const char *to, mode_t mode) {   /* to.new, fsync, rename: never half a file */
    char tmp[720];
    snprintf(tmp, sizeof tmp, "%s.new", to);
    FILE *a = fopen(from, "rb"), *b = fopen(tmp, "wb");
    int ok = a && b;
    char buf[65536];
    for (size_t k; ok && (k = fread(buf, 1, sizeof buf, a)) > 0;) ok = fwrite(buf, 1, k, b) == k;
    ok = ok && !ferror(a);
    if (a) fclose(a);
    if (b) { ok = !fflush(b) && !fsync(fileno(b)) && ok; ok = !fclose(b) && ok; }
    ok = ok && !chmod(tmp, mode) && !rename(tmp, to);
    if (!ok) unlink(tmp);
    return ok ? 0 : -1;
}

static int cfw_install(char *err, size_t n) {
    char bin[700], md5[710], want[40] = "", got[40] = "", cmd[1500], lang[720];
    if (!cfw_update_paths(bin, md5, sizeof bin)) { snprintf(err, n, "No update found on TF1."); return -1; }
    FILE *f = fopen(md5, "r");
    if (!f || fscanf(f, "%32s", want) != 1) { if (f) fclose(f); snprintf(err, n, "Unreadable rs2player.md5."); return -1; }
    fclose(f);
    snprintf(cmd, sizeof cmd, "md5sum '%s'", bin);
    if ((f = popen(cmd, "r"))) { if (fscanf(f, "%32s", got) != 1) got[0] = 0; pclose(f); }
    if (strlen(want) != 32 || strcasecmp(want, got)) {
        snprintf(err, n, "The image doesn't match its md5 (copy incomplete?). Nothing was changed.");
        return -1;
    }
    snprintf(lang, sizeof lang, "%s/cfw/update/lang.tsv", card_dir());
    if (copy_file(bin, hw_path("/usr/data/rs2player.override"), 0755) ||
        (!access(lang, R_OK) && copy_file(lang, hw_path("/usr/data/rs2player.lang.tsv"), 0644))) {
        snprintf(err, n, T("Couldn't write to internal storage: %s"), strerror(errno));
        return -1;
    }
    sync();
    fprintf(stderr, "rs2player: player update installed (%s)\n", want);
    return 0;
}

static void cfw_update_cb(lv_event_t *e) {
    (void)e;
    char bin[700], md5[710];
    if (cfw_update_paths(bin, md5, sizeof bin))
        confirm_box("CFW update", "Install the new player from TF1, then reboot?", "Install", EXIT_UPDATE, 0);
    else if (upt_present())
        confirm_box("CFW update", "Flash rs2ii.upt from TF1? HiBy's updater writes it, then the DAP restarts.", "Flash",
                    EXIT_FLASH, 0);
    else info_box("CFW update", "No update found. Copy rs2player and rs2player.md5 into cfw/update on TF1, "
                                "or rs2ii.upt to the root of TF1.");
}

/* ---- stock "Certification information": the image the stock firmware ships ---- */
static lv_obj_t *cert_ov;
static lv_image_dsc_t cert_dsc;
static void cert_close_cb(lv_event_t *e) {
    (void)e;
    lv_obj_delete(cert_ov); cert_ov = NULL;
    lv_image_cache_drop(&cert_dsc); free((void *)cert_dsc.data); cert_dsc.data = NULL;
}

static void cert_cb(lv_event_t *e) {
    (void)e;
    int w, h, n;
    unsigned char *px = NULL, *raw = malloc(1 << 20);
    FILE *f = fopen(hw_path("/usr/resource/litegui/theme1/certificate/certificate.png"), "rb");
    size_t len = f && raw ? fread(raw, 1, 1 << 20, f) : 0;
    if (f) fclose(f);
    if (len) px = stbi_load_from_memory(raw, (int)len, &w, &h, &n, 4);
    free(raw);
    uint16_t *o = px ? malloc((size_t)W * H * 2) : NULL;
    if (!o) { stbi_image_free(px); info_box("Certification", "Not in this firmware image."); return; }
    for (int y = 0; y < H; y++)                       /* fit by nearest pixel, over the dark background */
        for (int x = 0; x < W; x++) {
            const unsigned char *q = px + ((size_t)(y * h / H) * w + (size_t)(x * w / W)) * 4;
            int c[3], bg[3] = {0x03, 0x17, 0x16};
            for (int k = 0; k < 3; k++) c[k] = (q[k] * q[3] + bg[k] * (255 - q[3])) / 255;
            o[(size_t)y * W + x] = (uint16_t)((c[0] >> 3) << 11 | (c[1] >> 2) << 5 | c[2] >> 3);
        }
    stbi_image_free(px);
    memset(&cert_dsc, 0, sizeof cert_dsc);
    cert_dsc.header.magic = LV_IMAGE_HEADER_MAGIC; cert_dsc.header.cf = LV_COLOR_FORMAT_RGB565;
    cert_dsc.header.w = (uint32_t)W; cert_dsc.header.h = (uint32_t)H; cert_dsc.header.stride = (uint32_t)W * 2;
    cert_dsc.data = (const uint8_t *)o; cert_dsc.data_size = (uint32_t)W * H * 2;
    cert_ov = lv_image_create(lv_layer_top());
    lv_image_set_src(cert_ov, &cert_dsc);
    lv_obj_add_flag(cert_ov, LV_OBJ_FLAG_CLICKABLE);      /* tap anywhere: back */
    lv_obj_add_event_cb(cert_ov, cert_close_cb, LV_EVENT_CLICKED, NULL);
}

/* ---- stock "Time setting": date -s + hwclock -w --utc (stock's own commands); local time via /etc/localtime ---- */
static lv_obj_t *time_bx, *rol[5];
static void time_cb(lv_event_t *e) {
    int ok = (int)(intptr_t)lv_event_get_user_data(e);
    if (ok) {
        char t[40], cmd[300];
        snprintf(t, sizeof t, "%04d-%02d-%02d %02d:%02d:00", 2024 + (int)lv_roller_get_selected(rol[2]),
                 (int)lv_roller_get_selected(rol[1]) + 1, (int)lv_roller_get_selected(rol[0]) + 1,
                 (int)lv_roller_get_selected(rol[3]), (int)lv_roller_get_selected(rol[4]));
        const char *f = getenv("RS2_DATE_CMD");
        snprintf(cmd, sizeof cmd, f ? f : "date -s '%s' >/dev/null && hwclock -w --utc", t);
        if (system(cmd)) fprintf(stderr, "rs2player: setting the clock failed\n");
    }
    lv_msgbox_close(time_bx); time_bx = NULL;
}

static void time_dialog_cb(lv_event_t *e) {
    (void)e;
    static char opt[5][400];
    if (!opt[0][0]) {
        for (int i = 1; i <= 31; i++) snprintf(opt[0] + strlen(opt[0]), 8, "%s%d", i > 1 ? "\n" : "", i);
        snprintf(opt[1], sizeof opt[1], "%s", T("Jan\nFeb\nMar\nApr\nMay\nJun\nJul\nAug\nSep\nOct\nNov\nDec"));
        for (int i = 2024; i <= 2040; i++) snprintf(opt[2] + strlen(opt[2]), 8, "%s%d", i > 2024 ? "\n" : "", i);
        for (int i = 0; i < 24; i++) snprintf(opt[3] + strlen(opt[3]), 8, "%s%02d", i ? "\n" : "", i);
        for (int i = 0; i < 60; i++) snprintf(opt[4] + strlen(opt[4]), 8, "%s%02d", i ? "\n" : "", i);
    }
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    int cur[5] = {tm.tm_mday - 1, tm.tm_mon, tm.tm_year + 1900 - 2024, tm.tm_hour, tm.tm_min};
    time_bx = lv_msgbox_create(NULL);
    lv_obj_set_width(time_bx, W - 16);
    lv_msgbox_add_title(time_bx, "Date and time");
    lv_obj_t *row = box(lv_msgbox_get_content(time_bx), LV_FLEX_FLOW_ROW);
    lv_obj_set_size(row, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(row, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    for (int i = 0; i < 5; i++) {
        rol[i] = lv_roller_create(row);
        lv_roller_set_options(rol[i], opt[i], LV_ROLLER_MODE_NORMAL);
        lv_obj_set_style_text_font(rol[i], f_m, 0);
        lv_obj_set_style_text_line_space(rol[i], TARGET - lv_font_get_line_height(f_m), 0);   /* a row = a target */
        lv_roller_set_visible_row_count(rol[i], 3);
        lv_obj_set_width(rol[i], lv_pct(19));
        lv_roller_set_selected(rol[i], (uint32_t)(cur[i] < 0 ? 0 : cur[i]), LV_ANIM_OFF);
    }
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(time_bx, "Cancel"), time_cb, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(time_bx, "Set"), time_cb, LV_EVENT_CLICKED, (void *)1);
}

/* ---- stock "Time setting" > time zone: the zones and their city names from stock's str/english/zones.txt (CLDR,
   "Region:City" {ec{"City name"}}), those present in /usr/share/zoneinfo; set as stock does: /usr/data/localtime ->
   /usr/share/zoneinfo/Region/City (/etc/localtime links there). Also stock's volume-lock region rule (vol_region_check). */
#define NZONE 512
static char *zkey[NZONE], *zname[NZONE];
static int nzone;
static lv_obj_t *tz_bx, *tz_reg, *tz_city, *tz_btn_l;
static int tz_ix[NZONE], ntz_ix;
static void zones_load(void) {
    if (nzone) return;
    FILE *f = fopen(hw_path("/usr/resource/str/english/zones.txt"), "r");
    char l[300], *key = NULL;
    int named = 1;                                  /* the last "Region:City" was kept: its ec{} names it */
    while (f && fgets(l, sizeof l, f) && nzone < NZONE) {
        char *q = strchr(l, '"'), *e = q ? strchr(q + 1, '"') : NULL;
        if (!q || !e) continue;
        *e = 0;
        if (strstr(e + 1, "{") && strchr(q + 1, ':') && !strstr(l, "ec{")) {   /* "Region:City" { */
            for (char *c = q + 1; *c; c++) if (*c == ':') *c = '/';
            char zp[300];
            snprintf(zp, sizeof zp, "/usr/share/zoneinfo/%s", q + 1);
            free(key);
            key = access(hw_path(zp), R_OK) ? NULL : strdup(q + 1);
            named = key != NULL;
            if (key) { zkey[nzone] = key; zname[nzone] = strdup(strchr(key, '/') + 1); nzone++; key = NULL;
                       for (char *c = zname[nzone - 1]; *c; c++) if (*c == '_') *c = ' '; }
        } else if (strstr(l, "ec{") && nzone && named) { free(zname[nzone - 1]); zname[nzone - 1] = strdup(q + 1); named = 0; }
    }
    free(key);
    if (f) fclose(f);
}
static int zone_region_eq(int i, const char *r) { size_t n = strlen(r); return !strncmp(zkey[i], r, n) && zkey[i][n] == '/'; }
static void tz_fill_cities(const char *cur) {
    static char opts[NZONE * 40];
    char reg[64];
    lv_dropdown_get_selected_str(tz_reg, reg, sizeof reg);
    opts[0] = 0; ntz_ix = 0;
    int sel = 0;
    for (int i = 0; i < nzone; i++) {
        if (!zone_region_eq(i, reg)) continue;
        if (cur && !strcmp(cur, zkey[i])) sel = ntz_ix;
        snprintf(opts + strlen(opts), sizeof opts - strlen(opts), "%s%s", ntz_ix ? "\n" : "", zname[i]);
        tz_ix[ntz_ix++] = i;
    }
    lv_dropdown_set_options(tz_city, opts);
    lv_dropdown_set_selected(tz_city, (uint32_t)sel);
}
static void tz_reg_cb(lv_event_t *e) { (void)e; tz_fill_cities(NULL); }
static void tz_btn_text(void) { if (tz_btn_l) { char t[200]; const char *z = tz_zone(); snprintf(t, sizeof t, T("Time zone: %s"), z[0] ? z : "UTC"); set_text(tz_btn_l, t); } }
static void tz_cb(lv_event_t *e) {
    if ((int)(intptr_t)lv_event_get_user_data(e) && ntz_ix) {
        const char *z = zkey[tz_ix[lv_dropdown_get_selected(tz_city)]];
        char tgt[300], lnk[300];
        snprintf(tgt, sizeof tgt, "/usr/share/zoneinfo/%s", z);
        snprintf(lnk, sizeof lnk, "%s", hw_path("/usr/data/localtime"));
        unlink(lnk);
        if (symlink(tgt, lnk)) fprintf(stderr, "rs2player: time zone %s: %s\n", z, strerror(errno));
        else fprintf(stderr, "rs2player: time zone %s\n", z);
        tzset();
        vol_region_check();
        if (vol > vol_cap()) set_volume(vol);
        tz_btn_text();
    }
    lv_msgbox_close(tz_bx); tz_bx = NULL;
}
static void tz_dialog_cb(lv_event_t *e) {
    (void)e;
    zones_load();
    static char regs[512];
    regs[0] = 0;
    const char *cur = tz_zone();
    int nreg = 0, rsel = 0;
    for (int i = 0; i < nzone; i++) {
        char r[64];
        snprintf(r, sizeof r, "%.*s", (int)(strchr(zkey[i], '/') - zkey[i]), zkey[i]);
        int seen = 0;
        for (int j = 0; j < i && !seen; j++) seen = zone_region_eq(j, r);
        if (seen) continue;
        if (zone_region_eq(i, r) && !strncmp(cur, r, strlen(r)) && cur[strlen(r)] == '/') rsel = nreg;
        snprintf(regs + strlen(regs), sizeof regs - strlen(regs), "%s%s", nreg++ ? "\n" : "", r);
    }
    tz_bx = lv_msgbox_create(NULL);
    lv_obj_set_width(tz_bx, W - 16);
    lv_msgbox_add_title(tz_bx, "Time zone");
    lv_obj_t *c = lv_msgbox_get_content(tz_bx);
    lv_obj_set_flex_flow(c, LV_FLEX_FLOW_COLUMN);
    tz_reg = lv_dropdown_create(c);
    tz_city = lv_dropdown_create(c);
    lv_obj_set_width(tz_reg, lv_pct(100)); lv_obj_set_width(tz_city, lv_pct(100));
    lv_dropdown_set_options(tz_reg, nreg ? regs : "-");
    lv_dropdown_set_selected(tz_reg, (uint32_t)rsel);
    lv_obj_add_event_cb(tz_reg, tz_reg_cb, LV_EVENT_VALUE_CHANGED, NULL);
    tz_fill_cities(cur);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(tz_bx, "Cancel"), tz_cb, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(tz_bx, "Set"), tz_cb, LV_EVENT_CLICKED, (void *)1);
}

/* ---- stock "LED indicators" (hiby_player @0x487520, run every 10th main-loop pass and on a player event; the setter
   @0x477260 writes sgm31324-leds/led_pattern only when the status changes). Status:
     LED switch (setting 68) off -> 0; else USB DAC page open -> the host's rate class (MQA 8/9/10, none here);
     else "playing" -> 1-bit (DSD, track bits @2648 == 1) 5, else the rate class of the sample_rate property:
       1..48000 -> 2, 48001..192000 -> 3, 192001..2822399 -> 4, >= 2822400 -> 5, 0 -> 1 (rate classes @0x488d60);
     else (paused, stopped) 1.  Then charging (mp2731-charger/status "Charging" and battery capacity < 100,
     @0x477540) -> 6, whatever the switch.
   Pattern = status, except 0 -> 5 (every channel off) and 5 -> 11 (module_driver/leds_sgm31324_add.sh loads 11
   register sets, numbered from 1). Verified on the device: 5 = off, 1 = the idle yellow. No leds/red on the RS2 II. */
#define LED_PAT "/sys/class/leds/sgm31324-leds/led_pattern"
static int led_rate_class(unsigned r) {
    return r >= 1 && r <= 48000 ? 2 : r > 48000 && r <= 192000 ? 3 : r > 192000 && r < 2822400 ? 4 : r >= 2822400 ? 5 : 1;
}
static int led_charging(void) {
    char b[32];
    return hw_read("/sys/class/power_supply/mp2731-charger/status", b, sizeof b) >= 0 && !strcmp(b, "Charging") &&
           hw_battery() < 100;
}
static int led_status(const eng_status *s, const eng_uac_t *u) {
    int st = u->on ? led_rate_class(u->streaming ? u->rate : 0)
           : s->state == ENG_PLAY ? (s->dsd ? 5 : led_rate_class(s->rate)) : 1;
    if (!state_get("led", 1)) st = 0;
    return led_charging() ? 6 : st;
}
static int led_last = -1;
static void led_tick(void) {                    /* tick_ui: once a second (stock: every 10th loop pass) */
    static uint32_t at;
    uint32_t now = now_ms();
    if (at && now - at < 1000) return;
    at = now;
    eng_status s;
    eng_uac_t u;
    eng_status_get(&s);
    eng_uac_get(&u);
    int st = led_status(&s, &u);
    if (st == led_last) return;
    char v[8];
    snprintf(v, sizeof v, "%d", st == 0 ? 5 : st == 5 ? 11 : st);
    if (hw_write(LED_PAT, v)) return;           /* no LED node */
    led_last = st;
    fprintf(stderr, "rs2player: LED status %d pattern %s\n", st, v);
}

/* ---- USB charging, as stock hiby_player (power loop @0x488228): every change goes through one setter (@0x47c020) that
   writes the gadget's MaxPower, usb/charge_control_limit_max and usb/constant_charge_current_max (only what changed;
   log "set max_power=%d,limit_max=%d current_max=%d").
   Profile (@0x47c460): UDC CONFIGURED/CONNECTED (a computer) -> 500/500/500; else usb/online (a charger) -> 2000/0/2000;
   else 10/100/0. (Stock settings 8 and 95, defaults 1 and 0, can turn charging from a computer off; the CFW has no such
   option, so a computer is always 500.) Off = 10/100/0 (hold flag @0x47c120 forces it in the setter).
   Charge protection: hold at the limit, resume 5 % below ("charge protection hold at %d%%, limit=%d%%" / "resume at").
   Thermal (@0x47ce40: axp_battery/temp / 10, 25 C when unreadable): >= 50 C off; 40..49 C capped to 1000/1000/1000
   when the profile current is above 1000; back under 50 C capped, under 40 C the profile. Verified on the device:
   current_max 0 stops charging; charge_control_limit_max ignores 0 (reads back 2000). */
#define PS "/sys/class/power_supply/"
static const char *const chg_file[3] = {"/sys/kernel/config/usb_gadget/android0/configs/c.1/MaxPower",
                                        PS "usb/charge_control_limit_max", PS "usb/constant_charge_current_max"};
static int chg_last[3] = {-1, -1, -1}, chg_hold, chg_therm;
static void chg_set(int max_power, int limit_max, int current_max) {
    const int v[3] = {max_power, limit_max, current_max};
    int any = 0;
    for (int i = 0; i < 3; i++)
        if (v[i] != chg_last[i]) {
            char b[16];
            snprintf(b, sizeof b, "%d", v[i]);
            hw_write(chg_file[i], b);
            chg_last[i] = v[i]; any = 1;
        }
    if (any) fprintf(stderr, "rs2player: set max_power=%d,limit_max=%d current_max=%d\n", max_power, limit_max, current_max);
}
static int battery_temp_c(void) {
    int t = hw_read_int(PS "axp_battery/temp", -100000);
    return t == -100000 ? 25 : t / 10;
}
static void charge_tick(void) {          /* cable and UDC every poll (1 s), temperature every 10th */
    static uint32_t at;
    static int n, tc = 25;
    uint32_t now = now_ms();
    if (at && now - at < (uint32_t)conf_get("charge_poll_ms", 1000)) return;
    at = now;
    char udc[32] = "";
    hw_read("/sys/class/udc/13500000.otg_new/state", udc, sizeof udc);
    int host = !strcasecmp(udc, "configured") || !strcasecmp(udc, "connected");
    int online = hw_read_int(PS "usb/online", 0) > 0;
    /* a computer's link that idles (UDC "suspended") is still the computer: once seen, it stays a computer until the
       cable goes (stock's profile then took it for a charger: 2000 mA from a USB port) */
    static int host_seen;
    if (!online && !host) host_seen = 0;
    else if (host) host_seen = 1;
    host = host || host_seen;
    if (n++ % 10 == 0) tc = battery_temp_c();
    static const int lim_pct[3] = {0, 80, 90};
    int lim = lim_pct[state_get("charge_prot", 0) % 3];
    if (n == 1) chg_hold = state_get("chg_hold", 0);               /* restarted while holding */
    if (lim && online) {
        int cap = hw_battery();
        if (!chg_hold && cap >= lim) {
            chg_hold = 1; state_set("chg_hold", 1);
            fprintf(stderr, "rs2player: charge protection hold at %d%%, limit=%d%%\n", cap, lim);
        } else if (chg_hold && cap <= lim - 5) {
            chg_hold = 0; state_set("chg_hold", 0);
            fprintf(stderr, "rs2player: charge protection resume at %d%%, limit=%d%%\n", cap, lim);
        }
    } else if (chg_hold) {
        chg_hold = 0; state_set("chg_hold", 0);
        if (lim) fprintf(stderr, "rs2player: charge protection release on cable removal at %d%%\n", hw_battery());
    }
    int th = !online ? 0 : tc >= 50 ? 2 : tc >= 40 ? 1 : 0;
    if (th != chg_therm) {
        fprintf(stderr, "rs2player: battery %d C: charging %s\n", tc, th == 2 ? "stopped" : th ? "capped at 1000" : "normal");
        chg_therm = th;
    }
    if (chg_hold || th == 2 || (!host && !online)) chg_set(10, 100, 0);
    else if (host) chg_set(500, 500, 500);              /* a computer: 500 is under the thermal cap */
    else if (th == 1) chg_set(1000, 1000, 1000);
    else chg_set(2000, 0, 2000);
}

/* stock "Standby" (suspend to RAM via /sys/power/state) is left out: on this unit the display does not come back
   from "mem" (knob wakes it to a blank blue-white panel; stock's own standby hung it the same way). Screen off +
   auto power-off cover the battery side. */

/* ---- stock "Screensaver: album cover": at the screen timeout the cover stays up for one more period, then off ---- */
static lv_obj_t *saver;
static uint32_t saver_at;
static void saver_hide(void) { if (saver) { lv_obj_delete(saver); saver = NULL; } }
static void saver_show(void) {
    saver = lv_obj_create(lv_layer_top());
    lv_obj_remove_style_all(saver);
    lv_obj_set_size(saver, W, H);
    lv_obj_set_style_bg_opa(saver, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(saver, lv_color_hex(C_BG), 0);
    if (bd_cover_dsc.data) lv_obj_set_style_bg_image_src(saver, &bd_cover_dsc, 0);
    lv_obj_add_flag(saver, LV_OBJ_FLAG_CLICKABLE);         /* swallows the waking tap */
    lv_obj_t *im = lv_image_create(saver);
    lv_image_set_src(im, &sleeve_dsc);
    lv_obj_center(im);
    saver_at = now_ms();
}

/* ---- System > Shortcut menu tiles (stock "Function selection") ---- */
static const char *const tile_key[] = {"tile0", "tile1", "tile2", "tile3", "tile4", "tile5", "tile6", "tile7", "tile8",
                                       "tile9", "tile10"};
static const char *const tile_title[] = {"Tile: Screen off", "Tile: Gain", "Tile: NOS", "Tile: MSEB", "Tile: Equalizer",
                                         "Tile: Output", "Tile: Digital filter", "Tile: Sleep timer", "Tile: Balance",
                                         "Tile: Crossfade", "Tile: Gapless playback"};
#define NTILE_KEYS (int)(sizeof tile_key / sizeof *tile_key)
/* the panel holds 8 tiles (two rows: with a third, the now-playing card left the screen at Big text). The user picks
   which; by default the three that only repeat another control are out: screen off (the knob press), output and
   digital filter (they open Settings) */
#define TILES_MAX 8
static const unsigned char tile_def[] = {0, 1, 1, 1, 1, 0, 0, 1, 1, 1, 1};
static int tile_on(int t) { return state_get(tile_key[t], tile_def[t]); }
static void settings_apply(void);
static void tile_sw_cb(lv_event_t *e) {
    lv_obj_t *sw = lv_event_get_target(e);
    int t = (int)(intptr_t)lv_event_get_user_data(e), n = 0;
    for (int i = 0; i < NTILE_KEYS; i++) n += i != t && tile_on(i);
    if (lv_obj_has_state(sw, LV_STATE_CHECKED) && n >= TILES_MAX) {
        lv_obj_remove_state(sw, LV_STATE_CHECKED);
        info_box("Shortcut menu", "Up to 8 tiles. Turn one off first.");
        return;
    }
    state_set(tile_key[t], lv_obj_has_state(sw, LV_STATE_CHECKED));
    settings_apply();
}
static lv_obj_t *sw_fade, *sw_gapless;
static void tiles_apply(void);

/* ---- System > Theme colour: rebuilt in place (every object takes its colours at creation) ---- */
static lv_timer_t *ui_timer;
static int pnl_open;
static void build_ui(void);
static void text_size_apply(int k);
static void tab_show(int k);
#define TAB_SYSTEM 5
static int sys_scroll(int y);
static void ui_rebuild(void *u) {                        /* back where it was: System, same scroll, no slide in */
    (void)u;
    int sy = sys_scroll(-1);
    theme = state_get("theme", 0) & 1;
    if (ui_timer) lv_timer_delete(ui_timer);
    ui_timer = NULL;
    pnl_open = 0;
    saver_hide();
    lv_obj_clean(lv_screen_active());
    slide_running = 0;                                   /* deleted objects' slides never complete */
    lib_idx = lib_big = NULL;
    memset(&lib_hdr, 0, sizeof lib_hdr);                 /* text_size_apply below refits back labels */
    memset(&set_hdr, 0, sizeof set_hdr);
    lib_root = NULL;                                     /* deleted with the screen */
    memset(lib_rowb, 0, sizeof lib_rowb); memset(lib_sw, 0, sizeof lib_sw); memset(navl, 0, sizeof navl);
    vl_free();
    lv_style_reset(&st_glass); lv_style_reset(&st_on); lv_style_reset(&st_sel); lv_style_reset(&st_prs);
    lv_style_reset(&st_popup); lv_style_reset(&st_track);
    lv_style_reset(&st_ddlist);
    lv_theme_default_init(lv_display_get_default(), lv_color_hex(C_ACCENT), lv_color_hex(C_RAIL), !theme, f_m);
    styles_init();
    text_size_apply(state_get("text_size", 0));
    art_for[0] = 0;                                      /* cover backdrop again, in the new colours */
    build_ui();
    show_page(2);
    set_tab = TAB_SYSTEM;                                /* already there: tab_show doesn't slide */
    tab_show(TAB_SYSTEM);
    lv_obj_update_layout(lv_screen_active());
    sys_scroll(sy);
}
static void lang_cb(lv_event_t *e) {
    state_set("lang", (int)lv_dropdown_get_selected(lv_event_get_target(e)));
    lang_load(state_get("lang", LANG_EN));
    lv_async_call(ui_rebuild, NULL);
}
static void theme_cb(lv_event_t *e) {
    state_set("theme", (int)lv_dropdown_get_selected(lv_event_get_target(e)));
    lv_async_call(ui_rebuild, NULL);                      /* not from inside the dropdown being deleted */
}
static void np_style_cb(lv_event_t *e) {
    state_set("np_style", (int)lv_dropdown_get_selected(lv_event_get_target(e)));
    lv_async_call(ui_rebuild, NULL);
}
static void rot_apply(void);
static int fn_mode(void);
static void rot_cb(lv_event_t *e) {
    state_set("rotation", (int)lv_dropdown_get_selected(lv_event_get_target(e)));
    rot_apply();
}

static lv_obj_t *sys_button(lv_obj_t *p, const char *name, lv_event_cb_t cb, void *ud) {
    lv_obj_t *b = lv_button_create(p);
    lv_obj_set_width(b, lv_pct(100));
    lv_obj_t *l = label(b, f_m, C_TEXT, name);
    lv_label_set_long_mode(l, LV_LABEL_LONG_WRAP);     /* a long translation takes two lines */
    lv_obj_set_width(l, lv_pct(100));
    lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_center(l);
    lv_obj_add_event_cb(b, cb, LV_EVENT_CLICKED, ud);
    return b;
}

static lv_obj_t *wrap(lv_obj_t *l) {                 /* long translations take a second line instead of running off */
    lv_label_set_long_mode(l, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(l, lv_pct(100));
    return l;
}
static lv_obj_t *grow_wrap(lv_obj_t *l) {           /* a row's title next to its switch: wraps in what is left */
    lv_label_set_long_mode(l, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(l, 1);
    return l;
}
static lv_obj_t *setting_row(lv_obj_t *p, const char *title) {
    lv_obj_t *r = box(p, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_size(r, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_style_pad_row(r, 6, 0);
    wrap(label(r, f_s, C_MUTED, title));
    return r;
}

static void settings_apply(void);
static void text_size_apply(int k);
static void set_switch(lv_obj_t *sw, int on);
/* stock: crossfade and gapless exclude each other (setters 50 / 27 @0x42b860 / @0x42ba64): one on turns the other off */
static void fade_gapless_excl(const char *key) {
    int f = !strcmp(key, "fade");
    if ((!f && strcmp(key, "gapless")) || !state_get(key, !f)) return;
    state_set(f ? "gapless" : "fade", 0);
    set_switch(f ? sw_gapless : sw_fade, 0);
}
/* stock DSD output mode: Native / DoP / PCM. On the analog outs stock's "Native" is DoP too (ot_devices.json
   AnalogDsdNative = "dop"; the driver knows DSD only as DOP_EN + rate >= 176.4 kHz), so only PCM differs.
   dsd_mode 0 Native, 1 DoP, 2 PCM; older builds kept dsd_out 0 DoP / 1 PCM. */
static int dsd_pcm(void) {
    int m = state_get("dsd_mode", -1);
    return (m < 0 ? state_get("dsd_out", 0) + 1 : m) == 2;
}

static void opt_cb(lv_event_t *e) {                    /* option dropdown / switch: store under its key, apply */
    lv_obj_t *o = lv_event_get_target(e);
    state_set(lv_event_get_user_data(e), lv_obj_check_type(o, &lv_switch_class) ? lv_obj_has_state(o, LV_STATE_CHECKED)
                                                                                 : (int)lv_dropdown_get_selected(o));
    fade_gapless_excl(lv_event_get_user_data(e));
    settings_apply();
}

static lv_obj_t *opt_dropdown(lv_obj_t *p, const char *title, const char *opts, const char *key, int def, lv_event_cb_t cb) {
    lv_obj_t *dd = lv_dropdown_create(setting_row(p, title));
    lv_obj_set_width(dd, lv_pct(100));
    lv_dropdown_set_options(dd, opts);
    lv_dropdown_set_selected(dd, (uint32_t)state_get(key, def));
    lv_obj_add_event_cb(dd, cb ? cb : opt_cb, LV_EVENT_VALUE_CHANGED, (void *)key);
    return dd;
}

static void row_toggle_cb(lv_event_t *e) {            /* a switch row is one target: tapping its text toggles too */
    lv_obj_t *sw = lv_event_get_user_data(e);
    if (lv_obj_has_state(sw, LV_STATE_CHECKED)) lv_obj_remove_state(sw, LV_STATE_CHECKED);
    else lv_obj_add_state(sw, LV_STATE_CHECKED);
    lv_obj_send_event(sw, LV_EVENT_VALUE_CHANGED, NULL);
}

static void switch_row(lv_obj_t *row, lv_obj_t *sw) {
    lv_obj_add_flag(row, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(row, row_toggle_cb, LV_EVENT_CLICKED, sw);
}

static lv_obj_t *opt_switch(lv_obj_t *p, const char *title, const char *key, int def) {
    lv_obj_t *r = box(p, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(r, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_style_pad_ver(r, (TARGET - 48) / 2, 0);   /* switch row: 72 px, switch centred */
    lv_obj_set_flex_align(r, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_column(r, 12, 0);
    lv_obj_t *l = label(r, f_m, C_TEXT, title);
    lv_label_set_long_mode(l, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(l, 1);                           /* the grow sets it; wrap needs a fixed width */
    lv_obj_set_flex_grow(l, 1);
    lv_obj_t *sw = lv_switch_create(r);
    if (state_get(key, def)) lv_obj_add_state(sw, LV_STATE_CHECKED);
    lv_obj_add_event_cb(sw, opt_cb, LV_EVENT_VALUE_CHANGED, (void *)key);
    switch_row(r, sw);
    return sw;
}

static int dsd_gain_k(int ui);
static void opt_sl_text(lv_obj_t *sl) {
    const char *key = lv_obj_get_user_data(sl);
    int v = lv_slider_get_value(sl);
    char t[24];
    if (!strcmp(key, "balance")) snprintf(t, sizeof t, v ? "%c %d dB" : T("Center"), v < 0 ? 'L' : 'R', v < 0 ? -v : v);
    else if (!strcmp(key, "dsd_gain")) {                 /* DoP: volume steps (the kernel's); PCM: digital dB */
        if (dsd_pcm()) snprintf(t, sizeof t, "+%d dB", v); else snprintf(t, sizeof t, "+%d VOL", dsd_gain_k(v));
    }
    else if (!strcmp(key, "max_vol")) snprintf(t, sizeof t, "%d", v);    /* a volume level, like VOL in the bar */
    else snprintf(t, sizeof t, "%d %%", v);
    set_text(lv_obj_get_child(lv_obj_get_child(lv_obj_get_parent(sl), 0), 1), t);   /* row > title row > value */
}

static void opt_sl_cb(lv_event_t *e) {
    lv_obj_t *sl = lv_event_get_target(e);
    state_set(lv_obj_get_user_data(sl), lv_slider_get_value(sl));
    opt_sl_text(sl);
    settings_apply();
}

static lv_obj_t *opt_slider(lv_obj_t *p, const char *title, const char *key, int lo, int hi, int def) {
    lv_obj_t *r = box(p, LV_FLEX_FLOW_COLUMN);            /* title + value, then the rail; padded so the rail's */
    lv_obj_set_size(r, lv_pct(100), LV_SIZE_CONTENT);     /* hit area (ext_click_area) stays inside the row */
    lv_obj_set_style_pad_row(r, (TARGET - 10) / 2 - 21, 0);
    lv_obj_set_style_pad_bottom(r, (TARGET - 10) / 2, 0);
    lv_obj_t *hr = box(r, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(hr, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(hr, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_t *tl = label(hr, f_s, C_MUTED, title);
    lv_label_set_long_mode(tl, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(tl, 1);
    lv_obj_set_flex_grow(tl, 1);
    label(hr, f_s, C_TEXT, "");
    lv_obj_t *sl = lv_slider_create(r);
    lv_obj_set_width(sl, lv_pct(100));
    lv_slider_set_range(sl, lo, hi);
    if (lo < 0) lv_slider_set_mode(sl, LV_SLIDER_MODE_SYMMETRICAL);
    lv_slider_set_value(sl, state_get(key, def), LV_ANIM_OFF);
    lv_obj_set_user_data(sl, (void *)key);
    opt_sl_text(sl);
    lv_obj_add_event_cb(sl, opt_sl_cb, LV_EVENT_VALUE_CHANGED, NULL);
    return sl;
}

static lv_obj_t *enum_dropdown(lv_obj_t *row, const char *ctl, lv_event_cb_t cb) {
    lv_obj_t *dd = lv_dropdown_create(row);
    lv_obj_set_width(dd, lv_pct(100));
    int n = hw_enum_count(ctl);
    if (n <= 0) {
        lv_dropdown_set_options(dd, "not available");
        lv_obj_add_state(dd, LV_STATE_DISABLED);
        return dd;
    }
    char opts[1024] = "";
    for (int i = 0; i < n; i++) {
        size_t l = strlen(opts);
        snprintf(opts + l, sizeof opts - l, "%s%s", i ? "\n" : "", hw_enum_name(ctl, i));
    }
    lv_dropdown_set_options(dd, opts);
    int cur = hw_enum_get(ctl);
    if (cur >= 0) lv_dropdown_set_selected(dd, (uint32_t)cur);
    lv_obj_add_event_cb(dd, cb, LV_EVENT_VALUE_CHANGED, NULL);
    return dd;
}

/* settings tabs: a row of buttons; one panel shown at a time (hidden panels stay out of hit tests and tapt) */
static const char *const tab_name[] = {"Output", "Music mode", "EQ", "MSEB", "Play", "System"};
#define NTABS 6
#define TAB_PLAY 4
#define TAB_SYSTEM 5
static void about_refresh(void);
static lv_obj_t *set_root, *tab_panel[NTABS];

static void tab_show(int k) {                          /* k: a section; -1: the list of sections */
    int dir = k >= 0 && set_tab < 0 ? 1 : k < 0 && set_tab >= 0 ? -1 : 0;
    set_tab = k;
    for (int i = 0; i < NTABS; i++)
        if (i == k) lv_obj_remove_flag(tab_panel[i], LV_OBJ_FLAG_HIDDEN); else lv_obj_add_flag(tab_panel[i], LV_OBJ_FLAG_HIDDEN);
    if (k < 0) { lv_obj_remove_flag(set_root, LV_OBJ_FLAG_HIDDEN); nav_set(&set_hdr, NULL, "Settings"); }
    else { lv_obj_add_flag(set_root, LV_OBJ_FLAG_HIDDEN); nav_set(&set_hdr, "Settings", tab_name[k]); }
    if (k == TAB_SYSTEM) about_refresh();
    slide(k < 0 ? set_root : tab_panel[k], dir);
}
static void settings_back(int top) { (void)top; if (set_tab >= 0) tab_show(-1); }
static int sys_scroll(int y) {                          /* y < 0: System's scroll position; else scroll there */
    lv_obj_t *t = tab_panel[TAB_SYSTEM];
    if (!t) return 0;
    if (y < 0) return (int)lv_obj_get_scroll_y(t);
    lv_obj_scroll_to_y(t, y, LV_ANIM_OFF);
    return y;
}

static void tab_cb(lv_event_t *e) { tab_show((int)(intptr_t)lv_event_get_user_data(e)); }

static lv_obj_t *about_lbl, *dd_mode;

/* ---- PEQ (stock: 9 bands, low shelf / peak / high shelf, frequency, gain, Q, pre-amp) ---- */
static const int peq_def_f[PEQ_BANDS] = {63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000};
static lv_obj_t *peq_sl[4], *peq_val[4], *peq_type;
static int peq_band;
static int peq_get(int band, char what) {             /* what: t f g q */
    char k[16];
    snprintf(k, sizeof k, "peq%d%c", band, what);
    int def = what == 't' ? (band == 0 ? PEQ_LS : band == PEQ_BANDS - 1 ? PEQ_HS : PEQ_PK)
            : what == 'f' ? peq_def_f[band] : what == 'q' ? 71 : 0;
    return state_get(k, def);
}

static void peq_apply(void) {
    peq_t p = {0};
    p.on = state_get("peq", 0); p.pre10 = state_get("peq_pre", 0);
    for (int i = 0; i < PEQ_BANDS; i++) {
        p.type[i] = peq_get(i, 't'); p.freq[i] = peq_get(i, 'f'); p.gain10[i] = peq_get(i, 'g'); p.q100[i] = peq_get(i, 'q');
    }
    eng_peq_set(&p);
}

static int peq_to_sl(int k, int v) {                  /* stored value -> slider position */
    return k == 0 ? (int)lrint(1000 * log(v / 20.0) / log(1000)) : v;
}
static int peq_from_sl(int k, int v) { return k == 0 ? (int)lrint(20 * pow(1000, v / 1000.0)) : v; }

static void peq_refresh(void) {
    int v[4] = {peq_get(peq_band, 'f'), peq_get(peq_band, 'g'), peq_get(peq_band, 'q'), state_get("peq_pre", 0)};
    for (int k = 0; k < 4; k++) {
        char t[24];
        if (k == 0 && v[0] >= 1000) snprintf(t, sizeof t, "%.3g kHz", v[0] / 1000.0);
        else if (k == 0) snprintf(t, sizeof t, "%d Hz", v[0]);
        else if (k == 2) snprintf(t, sizeof t, "Q %.2f", v[2] / 100.0);
        else snprintf(t, sizeof t, "%+.1f dB", v[k] / 10.0);
        set_text(peq_val[k], t);
        lv_slider_set_value(peq_sl[k], peq_to_sl(k, v[k]), LV_ANIM_OFF);
    }
    lv_dropdown_set_selected(peq_type, (uint32_t)peq_get(peq_band, 't'));
}

static void peq_sl_cb(lv_event_t *e) {
    int k = (int)(intptr_t)lv_event_get_user_data(e), v = peq_from_sl(k, lv_slider_get_value(lv_event_get_target(e)));
    char key[16];
    if (k == 3) snprintf(key, sizeof key, "peq_pre");
    else snprintf(key, sizeof key, "peq%d%c", peq_band, "fgq"[k]);
    state_set(key, v);
    peq_refresh();
    peq_apply();
}

static void peq_band_cb(lv_event_t *e) { peq_band = (int)lv_dropdown_get_selected(lv_event_get_target(e)); peq_refresh(); }
static void peq_type_cb(lv_event_t *e) {
    char key[16];
    snprintf(key, sizeof key, "peq%dt", peq_band);
    state_set(key, (int)lv_dropdown_get_selected(lv_event_get_target(e)));
    peq_apply();
}
static void peq_sw_cb(lv_event_t *e) { state_set("peq", lv_obj_has_state(lv_event_get_target(e), LV_STATE_CHECKED)); peq_apply(); }

static void peq_build(lv_obj_t *p) {
    lv_obj_t *r = box(p, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(r, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_style_pad_ver(r, (TARGET - 48) / 2, 0);
    lv_obj_set_flex_align(r, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_flex_grow(grow_wrap(label(r, f_m, C_TEXT, "Parametric EQ (PEQ)")), 1);
    lv_obj_t *sw = lv_switch_create(r);
    if (state_get("peq", 0)) lv_obj_add_state(sw, LV_STATE_CHECKED);
    lv_obj_add_event_cb(sw, peq_sw_cb, LV_EVENT_VALUE_CHANGED, NULL);
    switch_row(r, sw);
    lv_obj_t *bd = lv_dropdown_create(setting_row(p, "PEQ band"));
    lv_obj_set_width(bd, lv_pct(100));
    lv_dropdown_set_options(bd, "Band 1\nBand 2\nBand 3\nBand 4\nBand 5\nBand 6\nBand 7\nBand 8\nBand 9");
    lv_obj_add_event_cb(bd, peq_band_cb, LV_EVENT_VALUE_CHANGED, NULL);
    peq_type = lv_dropdown_create(setting_row(p, "Band type"));
    lv_obj_set_width(peq_type, lv_pct(100));
    lv_dropdown_set_options(peq_type, "Low shelf\nPeak\nHigh shelf");
    lv_obj_add_event_cb(peq_type, peq_type_cb, LV_EVENT_VALUE_CHANGED, NULL);
    static const char *const nm[4] = {"Band frequency", "Band gain", "Band Q", "PEQ pre-amp"};
    static const int lo[4] = {0, -120, 30, -120}, hi[4] = {1000, 120, 1000, 0};
    for (int k = 0; k < 4; k++) {
        lv_obj_t *c = box(p, LV_FLEX_FLOW_COLUMN);
        lv_obj_set_size(c, lv_pct(100), LV_SIZE_CONTENT);
        lv_obj_set_style_pad_row(c, (TARGET - 10) / 2 - 21, 0);
        lv_obj_set_style_pad_bottom(c, (TARGET - 10) / 2, 0);
        lv_obj_t *hr = box(c, LV_FLEX_FLOW_ROW);
        lv_obj_set_size(hr, lv_pct(100), LV_SIZE_CONTENT);
        lv_obj_set_flex_align(hr, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        label(hr, f_s, C_MUTED, nm[k]);
        peq_val[k] = label(hr, f_s, C_TEXT, "");
        peq_sl[k] = lv_slider_create(c);
        lv_obj_set_width(peq_sl[k], lv_pct(100));
        lv_slider_set_range(peq_sl[k], lo[k], hi[k]);
        if (k == 1) lv_slider_set_mode(peq_sl[k], LV_SLIDER_MODE_SYMMETRICAL);
        lv_obj_add_event_cb(peq_sl[k], peq_sl_cb, LV_EVENT_VALUE_CHANGED, (void *)(intptr_t)k);
    }
    peq_refresh();
}
static void mode_dd_cb(lv_event_t *e);
static void text_cb(lv_event_t *e) {
    int k = (int)lv_dropdown_get_selected(lv_event_get_target(e));
    state_set("text_size", k);
    text_size_apply(k);
}

static void about_refresh(void) {                      /* stock "About": version, storage, battery */
    char t[600], r[1024];
    int n = snprintf(t, sizeof t, "rs2player " VERSION);
    const char *roots = getenv("RS2_MUSIC_ROOTS");
    snprintf(r, sizeof r, "%s", roots ? roots : "/data/mnt/sd_0:/data/mnt/sd_1:/data/mnt/udisk_0");
    for (char *x = strtok(r, ":"); x && n < (int)sizeof t - 80; x = strtok(NULL, ":")) {
        struct statvfs v;
        if (!lib_root_present(x) || statvfs(x, &v) || !v.f_blocks) continue;   /* an empty mount point is the NAND */
        const char *nm = strstr(x, "sd_0") ? "TF1" : strstr(x, "sd_1") ? "TF2" : strstr(x, "udisk") ? "USB" : "Card";
        n += snprintf(t + n, sizeof t - n, T("\n%s: %.1f GB free of %.1f GB"), nm,
                      (double)v.f_bavail * v.f_frsize / 1e9, (double)v.f_blocks * v.f_frsize / 1e9);
    }
    for (int tf = 1; tf <= 2; tf++)                   /* the translated TF2 line, slot name swapped for TF1 */
        if (slot_unreadable(tf) && n < (int)sizeof t - 60) {
            const char *m = T("\nTF2: can't be read, re-seat the card"), *at = strstr(m, "TF2");
            if (tf == 1 && at) n += snprintf(t + n, sizeof t - n, "%.*sTF1%s", (int)(at - m), m, at + 3);
            else n += snprintf(t + n, sizeof t - n, "%s", m);
        }
    int b = hw_battery();
    if (b >= 0 && n < (int)sizeof t - 32) snprintf(t + n, sizeof t - n, T("\nBattery: %d %%"), b);
    if (about_lbl) set_text(about_lbl, t);
}

static void build_settings(lv_obj_t *page_) {
    lv_obj_set_flex_flow(page_, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_style_pad_all(page_, 0, 0);
    lv_obj_set_style_pad_row(page_, 0, 0);
    lv_obj_remove_flag(page_, LV_OBJ_FLAG_SCROLLABLE);
    nav_hdr(page_, &set_hdr, settings_back);          /* drill-down (iPod / iOS Settings): sections list, then one section */
    set_root = lv_list_create(page_);
    lv_obj_set_width(set_root, lv_pct(100));
    lv_obj_set_flex_grow(set_root, 1);
    lv_obj_set_style_bg_opa(set_root, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(set_root, 0, 0);
    lv_obj_set_style_text_font(set_root, f_m, 0);
    for (int i = 0; i < NTABS; i++) {
        lv_obj_t *b = list_btn(set_root, NULL, T(tab_name[i]));
        lv_obj_t *l = lv_obj_get_child(b, -1);
        lv_obj_add_flag(l, LV_OBJ_FLAG_USER_2);       /* audit: must not be cut */
        lv_obj_set_flex_grow(l, 1);
        label(b, f_m, C_MUTED, LV_SYMBOL_RIGHT);
        lv_obj_add_event_cb(b, tab_cb, LV_EVENT_CLICKED, (void *)(intptr_t)i);
        lv_obj_t *t = tab_panel[i] = lv_obj_create(page_);
        lv_obj_remove_style_all(t);
        lv_obj_set_width(t, lv_pct(100));
        lv_obj_set_flex_grow(t, 1);
        lv_obj_set_flex_flow(t, LV_FLEX_FLOW_COLUMN);
        lv_obj_set_style_pad_hor(t, 24, 0);
        lv_obj_set_style_pad_ver(t, 16, 0);
        lv_obj_set_style_pad_row(t, 20, 0);
        lv_obj_set_scrollbar_mode(t, LV_SCROLLBAR_MODE_ACTIVE);
        lv_obj_set_scroll_dir(t, LV_DIR_VER);
    }
    lv_obj_t *p = tab_panel[0];                       /* Output: where the sound goes */
    lv_obj_t *dr = setting_row(p, "Audio device");
    dd_out = lv_dropdown_create(dr);
    lv_obj_set_width(dd_out, lv_pct(100));
    lv_dropdown_set_options(dd_out, "Analog (PO / BAL / LO)\nS/PDIF via USB-C, \xe2\x89\xa4 192 kHz\nUSB audio (external DAC)");
    lv_dropdown_set_selected(dd_out, (uint32_t)state_get("device", 0));
    lv_obj_add_event_cb(dd_out, out_cb, LV_EVENT_VALUE_CHANGED, NULL);
    dd_port = enum_dropdown(setting_row(p, "Analog output"), CTL_PORT, port_cb);
    port_prev = hw_enum_get(CTL_PORT);
    opt_switch(p, "Output follows the plugged jack", "port_auto", 1);
    dd_gain = enum_dropdown(setting_row(p, "Gain"), CTL_GAIN, gain_cb);

    p = tab_panel[1];                                 /* Music mode: the Darwin DAC's sound */
    lv_obj_t *r = setting_row(p, "Darwin digital filter");
    dd_filt = lv_dropdown_create(r);
    lv_obj_set_width(dd_filt, lv_pct(100));
    char opts[2048] = "";
    for (int i = 0; i < hw_filter_count(); i++) {
        size_t l = strlen(opts);
        snprintf(opts + l, sizeof opts - l, "%s%s", i ? "\n" : "", hw_filter_title(i));
    }
    lv_dropdown_set_options(dd_filt, opts[0] ? opts : "not available");
    if (hw_filter_current() >= 0) lv_dropdown_set_selected(dd_filt, (uint32_t)hw_filter_current());
    lv_obj_add_event_cb(dd_filt, filt_cb, LV_EVENT_VALUE_CHANGED, NULL);

    lv_obj_t *nr = box(p, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(nr, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_style_pad_ver(nr, (TARGET - 48) / 2, 0);   /* switch row: 72 px, switch centred */
    lv_obj_set_flex_align(nr, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_flex_grow(grow_wrap(label(nr, f_m, C_TEXT, "NOS (no oversampling)")), 1);
    sw_nos = lv_switch_create(nr);
    if (hw_nos_get() == 1) lv_obj_add_state(sw_nos, LV_STATE_CHECKED);
    lv_obj_add_event_cb(sw_nos, nos_cb, LV_EVENT_VALUE_CHANGED, NULL);
    switch_row(nr, sw_nos);
    wrap(label(p, f_s, C_MUTED, "Library tabs (stock: music categories)"));
    static const char *const lib_sw_title[NLT] = {"Files tab", "Albums tab", "Artists tab", "Genres tab", "Songs tab",
                                                  "Album Artist tab", "Format tab"};
    for (int k = 0; k < NLT; k++) lib_sw[k] = opt_switch(p, lib_sw_title[k], lib_tab_key[k], lib_tab_def[k]);
    lib_info = label(p, f_s, C_MUTED, "");
    lv_label_set_long_mode(lib_info, LV_LABEL_LONG_WRAP);
    lv_obj_set_width(lib_info, lv_pct(100));
    sys_button(p, "Rescan library", rescan_cb, NULL);

    p = tab_panel[2];                                 /* EQ */
    lv_obj_t *er = box(p, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(er, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_style_pad_ver(er, (TARGET - 48) / 2, 0);   /* switch row: 72 px, switch centred */
    lv_obj_set_flex_align(er, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_flex_grow(grow_wrap(label(er, f_m, C_TEXT, "Equalizer (PCM only)")), 1);
    sw_eq = lv_switch_create(er);
    if (state_get("eq", 0)) lv_obj_add_state(sw_eq, LV_STATE_CHECKED);
    lv_obj_add_event_cb(sw_eq, eq_sw_cb, LV_EVENT_VALUE_CHANGED, NULL);
    switch_row(er, sw_eq);
    for (int i = 0; i < EQ_BANDS; i++) {
        lv_obj_t *br = box(p, LV_FLEX_FLOW_ROW);
        lv_obj_set_size(br, lv_pct(100), LV_SIZE_CONTENT);
        lv_obj_set_flex_align(br, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        lv_obj_set_style_pad_column(br, 12, 0);
        lv_obj_set_style_pad_ver(br, (TARGET - 10) / 2, 0);   /* flex centres on content: pad, not min-height */
        char t[24], k[8];
        snprintf(t, sizeof t, eq_freq[i] < 1000 ? "%d Hz" : "%dk Hz", eq_freq[i] < 1000 ? eq_freq[i] : eq_freq[i] / 1000);
        lv_obj_set_width(label(br, f_s, C_MUTED, t), 80);
        lv_obj_t *sl = lv_slider_create(br);
        lv_obj_set_flex_grow(sl, 1);
        lv_slider_set_range(sl, -12, 12);
        lv_slider_set_mode(sl, LV_SLIDER_MODE_SYMMETRICAL);   /* bar grows from 0 dB */
        snprintf(k, sizeof k, "eq%d", i);
        lv_slider_set_value(sl, state_get(k, 0), LV_ANIM_OFF);
        lv_obj_add_event_cb(sl, eq_band_cb, LV_EVENT_VALUE_CHANGED, (void *)(intptr_t)i);
        snprintf(t, sizeof t, "%+d dB", state_get(k, 0));
        eq_val[i] = label(br, f_s, C_TEXT, t);
        lv_obj_set_width(eq_val[i], 70);
    }

    p = tab_panel[3];                                 /* MSEB: stock hiby_tune.view + hiby_tune_title.view */
    lv_obj_t *mr = box(p, LV_FLEX_FLOW_ROW);           /* title bar: MSEB, reset, settings, master switch */
    lv_obj_set_size(mr, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(mr, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_column(mr, 12, 0);
    lv_obj_set_flex_grow(label(mr, f_m, C_TEXT, "MSEB"), 1);
    round_btn(mr, LV_SYMBOL_REFRESH, TARGET, 0, ms_reset_cb);
    round_btn(mr, LV_SYMBOL_SETTINGS, TARGET, 0, ms_set_cb);
    sw_ms = lv_switch_create(mr);
    if (state_get("mseb", 0)) lv_obj_add_state(sw_ms, LV_STATE_CHECKED);
    lv_obj_add_event_cb(sw_ms, ms_sw_cb, LV_EVENT_VALUE_CHANGED, NULL);
    int rng = state_get("mseb_range", 0), rmax = MS_RANGE[rng < 0 || rng > 2 ? 0 : rng];
    for (int i = 0; i < MSEB_N; i++) {                 /* name and value, the bar, its two ends */
        lv_obj_t *col = box(p, LV_FLEX_FLOW_COLUMN);
        lv_obj_set_size(col, lv_pct(100), LV_SIZE_CONTENT);
        lv_obj_set_style_pad_row(col, (TARGET - 10) / 2 - 18, 0);   /* rail hit area: 72 px inside the block */
        lv_obj_set_style_pad_bottom(col, 12, 0);
        lv_obj_t *hr = box(col, LV_FLEX_FLOW_ROW);
        lv_obj_set_size(hr, lv_pct(100), LV_SIZE_CONTENT);
        lv_obj_set_flex_align(hr, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        lv_obj_set_style_pad_column(hr, 8, 0);
        label(hr, f_s, C_TEAL, mseb_name[i]);   /* stock: the names in its accent colour */
        char t[8], k[8];
        snprintf(k, sizeof k, "ms%d", i);
        snprintf(t, sizeof t, "%+d", state_get(k, 0));
        ms_val[i] = label(hr, f_s, C_TEXT, t);
        ms_sl[i] = lv_slider_create(col);
        lv_obj_set_width(ms_sl[i], lv_pct(100));
        lv_slider_set_range(ms_sl[i], -rmax, rmax);
        lv_slider_set_mode(ms_sl[i], LV_SLIDER_MODE_SYMMETRICAL);
        lv_slider_set_value(ms_sl[i], state_get(k, 0), LV_ANIM_OFF);
        lv_obj_add_event_cb(ms_sl[i], ms_cb, LV_EVENT_VALUE_CHANGED, (void *)(intptr_t)i);
        lv_obj_add_event_cb(ms_sl[i], ms_cb, LV_EVENT_PRESSED, (void *)(intptr_t)i);
        lv_obj_t *er = box(col, LV_FLEX_FLOW_ROW);
        lv_obj_set_size(er, lv_pct(100), LV_SIZE_CONTENT);
        lv_obj_set_flex_align(er, LV_FLEX_ALIGN_SPACE_BETWEEN, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
        label(er, f_s, C_MUTED, MS_END[i][0]);
        label(er, f_s, C_MUTED, MS_END[i][1]);
    }

    peq_build(tab_panel[2]);

    /* Play: stock "Play settings" (set_functions.json play_set). Not here: play through albums and the music
       library scan (no database: rs2player browses folders) */
    p = tab_panel[TAB_PLAY];
    dd_mode = opt_dropdown(p, "Play mode", "In order\nRepeat all\nRepeat one\nShuffle", "play_mode", 0, mode_dd_cb);
    opt_dropdown(p, "Resume playback at power-on", "Off\nStart of the last track\nLast position", "resume", 2, NULL);
    opt_dropdown(p, "Power-on volume", "Last used\n10\n20\n30\n40\n50", "vol_boot", 0, NULL);
    opt_slider(p, "Maximum volume", "max_vol", 10, VOL_MAX, VOL_MAX);
    opt_slider(p, "Balance", "balance", -10, 10, 0);
    opt_dropdown(p, "ReplayGain (PCM, never clips)", "Off\nTrack gain\nAlbum gain", "rg", 0, NULL);
    opt_dropdown(p, "When the sleep timer ends", "Pause, then power off\nPause only", "sleep_action", 0, NULL);
    opt_dropdown(p, "DSD output mode", "Native\nDoP\nPCM", "dsd_mode", state_get("dsd_out", 0) + 1, NULL);
    opt_slider(p, "DSD gain compensation", "dsd_gain", 0, 6, 0);
    sw_gapless = opt_switch(p, "Gapless playback", "gapless", 1);
    sw_fade = opt_switch(p, "Crossfade", "fade", 0);
    opt_switch(p, "Max digital volume (S/PDIF, USB)", "dvol_max", 1);
    opt_switch(p, "Play through folders", "file_skip", 0);
    opt_switch(p, "Play through albums", "album_skip", 0);
    opt_switch(p, "Open Playing when a track starts", "auto_np", 1);
    opt_switch(p, "Lyrics", "lyrics", 0);
    opt_dropdown(p, "Lyrics size", "Small\nStandard\nLarge\nExtra large", "lyric_size", 1, NULL);
    opt_dropdown(p, "Lyrics colour", "Orange\nWhite\nGrey\nAmber", "lyric_color", 0, NULL);

    /* System: stock "System settings" (sys_set). Not here: standby (suspend leaves the panel blank on resume, see the
       standby note above) */
    p = tab_panel[TAB_SYSTEM];
    opt_dropdown(p, "Language", lang_name, "lang", LANG_EN, lang_cb);
    r = setting_row(p, "Brightness");
    lv_obj_set_style_pad_row(r, (TARGET - 10) / 2 - 21, 0);
    lv_obj_set_style_pad_bottom(r, (TARGET - 10) / 2, 0);
    sl_bright = lv_slider_create(r);
    lv_obj_set_width(sl_bright, lv_pct(100));
    lv_slider_set_range(sl_bright, 5, 100);
    lv_slider_set_value(sl_bright, hw_backlight_get(), LV_ANIM_OFF);
    lv_obj_add_event_cb(sl_bright, bright_cb, LV_EVENT_VALUE_CHANGED, NULL);
    opt_dropdown(p, "Text size", "Default\nMiddle\nBig", "text_size", 0, text_cb);
    opt_dropdown(p, "Screen off after", "Never\n15 s\n30 s\n1 min\n2 min\n5 min\n10 min", "screen_to", 3, NULL);
    opt_dropdown(p, "Auto power-off when idle", "Never\n10 min\n20 min\n30 min\n60 min", "idle_off", 0, NULL);
    opt_dropdown(p, "Fn key", "Key lock\nScreen on / off\nVertical flip (180\xc2\xb0)", "fn_mode", fn_mode(), NULL);
    opt_switch(p, "Battery % in status bar", "bat_pct", 1);
    opt_switch(p, "Buttons work with screen off", "keys_off", 1);
    opt_switch(p, "Volume knob with screen off", "vol_off", 1);
    opt_switch(p, "In-line remote", "remote", 0);
    opt_dropdown(p, "Theme colour", "Dark\nLight", "theme", 0, theme_cb);
    opt_dropdown(p, "Playing screen", "Record\nCassette", "np_style", 0, np_style_cb);
    opt_dropdown(p, "Screen rotation", "Normal\n180\xc2\xb0", "rotation", 0, rot_cb);
    opt_dropdown(p, "Screensaver", "Off (screen goes dark)\nAlbum cover", "saver", 0, NULL);
    opt_dropdown(p, "Clock in status bar", "Off\n24 h\n12 h", "clock", 1, NULL);
    sys_button(p, "Set date and time", time_dialog_cb, NULL);
    tz_btn_l = lv_obj_get_child(sys_button(p, "Time zone", tz_dialog_cb, NULL), 0);
    tz_btn_text();
    opt_switch(p, "LED indicator", "led", 1);
    opt_dropdown(p, "Charge protection", "Off\nStop charging at 80 %\nStop charging at 90 %", "charge_prot", 0, NULL);
    sys_button(p, "Use as USB drive", ud_btn_cb, NULL);
    opt_switch(p, "USB DAC (adb off while on)", "usbdac", 0);
    opt_switch(p, "USB DAC feedback", "dac_fb", 1);
    opt_dropdown(p, "Shortcut menu", "Drop down\nPull up", "pull_menu", 0, NULL);
    wrap(label(p, f_s, C_MUTED, "Shortcut menu tiles"));
    wrap(label(p, f_s, C_MUTED, "Up to 8."));
    for (int i = 0; i < NTILE_KEYS; i++) {
        lv_obj_t *sw = opt_switch(p, tile_title[i], tile_key[i], tile_def[i]);
        lv_obj_remove_event_cb(sw, opt_cb);
        lv_obj_add_event_cb(sw, tile_sw_cb, LV_EVENT_VALUE_CHANGED, (void *)(intptr_t)i);
    }
    sys_button(p, "Install CFW update from TF1", cfw_update_cb, NULL);
    sys_button(p, "Certification", cert_cb, NULL);

    static const struct { const char *name; int code; } sysb[] = {
        {"Power off", EXIT_POWEROFF}, {"Reboot", 43}, {"Stock firmware", 42}, {"Restore defaults", EXIT_RESTORE}};
    for (unsigned i = 0; i < sizeof sysb / sizeof *sysb; i++) {
        lv_obj_t *b = lv_button_create(p);
        lv_obj_set_width(b, lv_pct(100));
        lv_obj_t *l = wrap(label(b, f_m, C_TEXT, sysb[i].name));
        lv_obj_set_style_text_align(l, LV_TEXT_ALIGN_CENTER, 0);
        lv_obj_center(l);
        lv_obj_add_event_cb(b, exit_cb, LV_EVENT_CLICKED, (void *)(intptr_t)sysb[i].code);
    }
    about_lbl = label(p, f_s, C_MUTED, "");
    lv_obj_set_width(about_lbl, lv_pct(100));
    set_tab = -1;
    tab_show(-1);
}

/* ---------------- shortcut panel: slides down from the status bar ----------------
   Stock: hiby_pull_down_menu.view + System > "Shortcut menu" (vg_listview_pull_menu_fun): status line, a row of
   shortcut tiles (screen off, NOS, MSEB, output, gain, USB mode, balance, crossfade, gapless, digital filter,
   sleep timer), a brightness slider and a now-playing card (title, artist, play mode, prev / play / next,
   favourite). Here: the tiles rs2player has a backend for, plus play mode and the sleep timer. Gapless and
   crossfade exclude each other, as stock (fade_gapless_excl). Stock's USB mode tile is not offered: stock's builder
   (@0x4e8fe0) skips "usb_mode" (@0x4e8f00) on every model.
   Stock "Shortcut menu" (pull_menu_type, setting 111, default Drop down; gesture @0x44c004): Drop down = from the top
   (status bar), Pull up = from the bottom (swipe up on the nav bar); the panel slides in from that edge and the same
   swipe back closes it. A tap on the status bar opens it either way. */
static lv_obj_t *pnl_grip, *pnl_gap;
static int pull_up(void) { return state_get("pull_menu", 0) == 1; }
static lv_obj_t *pnl, *pnl_status, *pnl_title, *pnl_artist, *pnl_play, *pnl_mode, *pnl_bright;
enum { T_SCREEN, T_GAIN, T_NOS, T_MSEB, T_EQ, T_OUTPUT, T_FILTER, T_SLEEP, T_BAL, T_FADE, T_GAPLESS, NTILES };
static lv_obj_t *tile_btn[NTILES], *tile_icon[NTILES], *tile_cap[NTILES];
static int pnl_open, pnl_page = 1;
static uint32_t sleep_at, shutdown_at;                 /* ms deadlines, 0 = off */
static int sleep_k;                                    /* sleep_min[] step; tapping the tile cycles it */
static lv_obj_t *sleep_box, *sleep_box_txt;
static const int sleep_min[] = {0, 15, 30, 60, 90};
static const char *const mode_sym[] = {LV_SYMBOL_RIGHT, LV_SYMBOL_LOOP, LV_SYMBOL_LOOP, LV_SYMBOL_SHUFFLE},
                        *const mode_txt[] = {"In order", "Repeat all", "Repeat one", "Shuffle"};
static const char *mode_label(int m) { static char b[80]; snprintf(b, sizeof b, "%s  %s", mode_sym[m & 3], T(mode_txt[m & 3])); return b; }

static void pnl_done(lv_anim_t *a) {                   /* closed: hide; open: hide the page under it (no redraws) */
    (void)a;
    if (!pnl_open) lv_obj_add_flag(pnl, LV_OBJ_FLAG_HIDDEN);
    else lv_obj_add_flag(page[pnl_page], LV_OBJ_FLAG_HIDDEN);
}

static void pnl_y(void *o, int32_t v) { lv_obj_set_y(o, v); }

static void pnl_refresh(void);
static void panel_show(int open) {
    if (open == pnl_open) return;
    pnl_open = open;
    for (int k = 0; k < 3; k++) if (!lv_obj_has_flag(page[k], LV_OBJ_FLAG_HIDDEN)) pnl_page = k;
    int up = pull_up();
    if (open) {                                        /* a flat pane slides over the page, from its edge */
        pnl_refresh();
        if (lv_obj_has_flag(pnl, LV_OBJ_FLAG_HIDDEN)) lv_obj_set_y(pnl, up ? H : -H);
        lv_obj_move_to_index(pnl_gap, up ? 0 : -1);   /* the handle on the edge it came from */
        lv_obj_move_to_index(pnl_grip, up ? 0 : -1);
        lv_obj_remove_flag(pnl, LV_OBJ_FLAG_HIDDEN);
    }
    else lv_obj_remove_flag(page[pnl_page], LV_OBJ_FLAG_HIDDEN);
    lv_anim_t a;
    lv_anim_init(&a);
    lv_anim_set_var(&a, pnl);
    lv_anim_set_exec_cb(&a, pnl_y);
    lv_anim_set_values(&a, lv_obj_get_y(pnl), open ? 0 : up ? H : -H);
    lv_anim_set_duration(&a, 220);
    lv_anim_set_path_cb(&a, lv_anim_path_ease_out);
    lv_anim_set_completed_cb(&a, pnl_done);
    lv_anim_start(&a);
}

static int32_t top_y0;
static void top_cb(lv_event_t *e) {                    /* status bar: tap or pull down opens the panel */
    lv_point_t pt;
    lv_indev_get_point(lv_indev_active(), &pt);
    if (lv_event_get_code(e) == LV_EVENT_PRESSED) top_y0 = pt.y;
    else if (lv_event_get_code(e) == LV_EVENT_RELEASED && pt.y - top_y0 > 30 && !pull_up()) panel_show(1);
    else if (lv_event_get_code(e) == LV_EVENT_CLICKED && LV_ABS(pt.y - top_y0) <= 30) panel_show(1);   /* a tap, not a drag */
}

static void pnl_gesture_cb(lv_event_t *e) {            /* swipe back toward its edge anywhere on the panel closes it */
    (void)e;
    if (lv_indev_get_gesture_dir(lv_indev_active()) == (pull_up() ? LV_DIR_BOTTOM : LV_DIR_TOP)) panel_show(0);
}

static void nav_gesture_cb(lv_event_t *e) {            /* Pull up: swipe up on the nav bar opens the panel */
    (void)e;
    if (pull_up() && lv_indev_get_gesture_dir(lv_indev_active()) == LV_DIR_TOP) panel_show(1);
}

static void pnl_close_cb(lv_event_t *e) { (void)e; panel_show(0); }

static void set_switch(lv_obj_t *sw, int on) {
    if (!sw) return;
    if (on) lv_obj_add_state(sw, LV_STATE_CHECKED); else lv_obj_remove_state(sw, LV_STATE_CHECKED);
}

static void tile_cb(lv_event_t *e) {
    int t = (int)(intptr_t)lv_event_get_user_data(e);
    switch (t) {
    case T_SCREEN:
        panel_show(0);
        screen_set(1);
        break;
    case T_GAIN: {                                     /* cycles Low -> Medium -> High, like the stock tile */
        int n = hw_enum_count(CTL_GAIN), g = hw_enum_get(CTL_GAIN);
        if (n <= 0) break;
        g = (g + 1) % n;
        hw_enum_set(CTL_GAIN, g); state_set("gain", g);
        lv_dropdown_set_selected(dd_gain, (uint32_t)g);
        break;
    }
    case T_NOS: { int on = hw_nos_get() != 1; hw_nos_set(on); state_set("nos", on); set_switch(sw_nos, on); break; }
    case T_MSEB: { int on = !state_get("mseb", 0); state_set("mseb", on); ms_apply(); set_switch(sw_ms, on); break; }
    case T_EQ: { int on = !state_get("eq", 0); state_set("eq", on); eq_apply(); set_switch(sw_eq, on); break; }
    case T_OUTPUT: case T_FILTER:                      /* need a choice (and line-out confirmation): open Settings */
        panel_show(0);
        show_page(2);
        tab_show(t == T_OUTPUT ? 0 : 1);
        pnl_page = 2;
        break;
    case T_BAL:                                        /* a slider: open Settings > Play */
        panel_show(0);
        show_page(2);
        tab_show(TAB_PLAY);
        pnl_page = 2;
        break;
    case T_FADE:
    case T_GAPLESS: {
        const char *key = t == T_FADE ? "fade" : "gapless";
        int on = !state_get(key, t == T_GAPLESS);
        state_set(key, on);
        set_switch(t == T_FADE ? sw_fade : sw_gapless, on);
        fade_gapless_excl(key);
        eng_fade_set(state_get("fade", 0));
        eng_gapless_set(state_get("gapless", 1));
        break;
    }
    case T_SLEEP:                                      /* off -> 15 -> 30 -> 60 -> 90 -> off */
        sleep_k = (sleep_k + 1) % 5;
        sleep_at = sleep_k ? now_ms() + (uint32_t)sleep_min[sleep_k] * (uint32_t)conf_get("sleep_minute_ms", 60000) : 0;
        break;
    }
    pnl_refresh();
}

static void mode_set(int m) {
    play_mode = m & 3;
    eng_set_mode(play_mode);
    state_set("play_mode", play_mode);
    if (dd_mode) lv_dropdown_set_selected(dd_mode, (uint32_t)play_mode);
    pnl_refresh();
}
static void mode_cb(lv_event_t *e) { (void)e; mode_set(play_mode + 1); }
static void mode_dd_cb(lv_event_t *e) { mode_set((int)lv_dropdown_get_selected(lv_event_get_target(e))); }

static void pnl_bright_cb(lv_event_t *e) {
    int v = lv_slider_get_value(lv_event_get_target(e));
    hw_backlight_set(v); state_set("brightness", v);
    lv_slider_set_value(sl_bright, v, LV_ANIM_OFF);
}

static void pnl_refresh(void) {
    static const char *const gl[] = {"L", "M", "H"};
    int g = hw_enum_get(CTL_GAIN), p = hw_enum_get(CTL_PORT), f = hw_filter_current();
    char c[96];
    set_text(tile_icon[T_GAIN], g >= 0 && g < 3 ? gl[g] : "-");
    int on[NTILES] = {0};
    on[T_NOS] = hw_nos_get() == 1; on[T_MSEB] = state_get("mseb", 0); on[T_EQ] = state_get("eq", 0); on[T_SLEEP] = sleep_at != 0;
    on[T_FADE] = state_get("fade", 0); on[T_GAPLESS] = state_get("gapless", 1);
    int bal = state_get("balance", 0);                  /* > 0 turns the left down: towards the right */
    if (bal) snprintf(c, sizeof c, "%s %d dB", bal > 0 ? "R" : "L", bal > 0 ? bal : -bal);
    else snprintf(c, sizeof c, "%s", T("Balance"));
    set_text(tile_cap[T_BAL], c);
    for (int i = 0; i < NTILES; i++) set_switch(tile_btn[i], on[i]);
    const char *pn = p >= 0 ? hw_enum_name(CTL_PORT, p) : "";   /* tile-sized port names */
    set_text(tile_cap[T_OUTPUT], strstr(pn, "balanced line") ? "4.4 BAL LO" : strstr(pn, "balanced") ? "4.4 BAL"
                                 : strstr(pn, "line") ? "3.5 LO" : strstr(pn, "headphone") ? "3.5 PO" : T("Output"));
    set_text(tile_cap[T_FILTER], f >= 0 ? hw_filter_title(f) : T("Digital filter"));
    if (sleep_at) {
        uint32_t unit = (uint32_t)conf_get("sleep_minute_ms", 60000), left = sleep_at > now_ms() ? sleep_at - now_ms() : 0;
        snprintf(c, sizeof c, "%u min", (unsigned)((left + unit - 1) / unit));   /* fits the tile */
    } else snprintf(c, sizeof c, "%s", T("Sleep timer"));
    set_text(tile_cap[T_SLEEP], c);
    set_text(pnl_mode, mode_label(play_mode));
    lv_slider_set_value(pnl_bright, hw_backlight_get(), LV_ANIM_OFF);
}

static void shutdown_cancel_cb(lv_event_t *e) {
    (void)e; shutdown_at = 0; last_input = now_ms();
    lv_msgbox_close(sleep_box); sleep_box = NULL;
}

static const char *shutdown_why;
static void shutdown_begin(const char *title, const char *why) {   /* countdown dialog, Cancel keeps it on */
    shutdown_why = why;
    shutdown_at = now_ms() + (uint32_t)conf_get("sleep_grace_ms", 30000);
    if (screen_off) screen_set(0);
    sleep_box = lv_msgbox_create(NULL);
    lv_msgbox_add_title(sleep_box, title);
    sleep_box_txt = lv_msgbox_add_text(sleep_box, "");
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(sleep_box, "Cancel"), shutdown_cancel_cb, LV_EVENT_CLICKED, NULL);
}

static uint32_t last_play;
static void sleep_tick(const eng_status *s) {          /* stock: "Sleep timer reached. Shut down?" */
    uint32_t now = now_ms(), unit = (uint32_t)conf_get("sleep_minute_ms", 60000);
    if (s->state == ENG_PLAY) last_play = now;
    if (sleep_at && now >= sleep_at) {
        sleep_at = 0; sleep_k = 0;
        if (s->state == ENG_PLAY) eng_toggle();
        if (!state_get("sleep_action", 0) && !shutdown_at) shutdown_begin("Sleep timer", "Playback paused.");
    }
    static const int idle_min[] = {0, 10, 20, 30, 60};    /* stock "Auto power-off": nothing playing, no input */
    int io = state_get("idle_off", 0);
    uint32_t quiet = last_input > last_play ? last_input : last_play;
    if (io > 0 && io < 5 && !shutdown_at && s->state != ENG_PLAY && now - quiet >= (uint32_t)idle_min[io] * unit)
        shutdown_begin("Power off", "Nothing playing.");
    static const int scr_s[] = {0, 15, 30, 60, 120, 300, 600};
    int k = state_get("screen_to", 3);
    uint32_t to = k > 0 && k < 7 ? (uint32_t)scr_s[k] * (uint32_t)conf_get("second_ms", 1000) : 0;
    if (saver && last_input > saver_at) saver_hide();     /* any key / touch */
    if (to && !screen_off && !shutdown_at && now - last_input >= to) {
        if (!saver && state_get("saver", 0) && art_has) saver_show();
        else if (!saver || now - saver_at >= to) { saver_hide(); screen_set(1); }
    }
    charge_tick();
    jack_tick(s);
    if (shutdown_at) {
        char t[96];
        snprintf(t, sizeof t, T("%s Shutting down in %u s."), T(shutdown_why),
                 (unsigned)(shutdown_at > now ? (shutdown_at - now + 999) / 1000 : 0));
        set_text(sleep_box_txt, t);
        if (now >= shutdown_at) {
            shutdown_at = 0;
            fprintf(stderr, "rs2player: sleep timer / idle\n");
            resume_now();
            do_poweroff();
        }
    }
}

static void pnl_tick(const char *status, const eng_status *s) {
    sleep_tick(s);
    if (!pnl_open) return;
    set_text(pnl_status, status);
    set_text(pnl_title, s->title[0] ? s->title : T("Nothing playing"));
    char sub[600];
    snprintf(sub, sizeof sub, "%s%s%s", s->artist, s->artist[0] && s->album[0] ? " \xc2\xb7 " : "", s->album);
    set_text(pnl_artist, sub);
    set_text(lv_obj_get_child(pnl_play, 0), s->state == ENG_PLAY ? LV_SYMBOL_PAUSE : LV_SYMBOL_PLAY);
    pnl_refresh();
}

static lv_obj_t *pnl_tile(lv_obj_t *grid, int t, const lv_font_t *font, const char *icon, const char *cap) {
    lv_obj_t *col = box(grid, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_size(col, (W - 32 - 3 * 12) / 4, LV_SIZE_CONTENT);
    lv_obj_set_flex_align(col, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_row(col, 6, 0);
    lv_obj_t *b = tile_btn[t] = lv_button_create(col);
    lv_obj_set_size(b, 84, 84);
    lv_obj_set_style_radius(b, 22, 0);
    tile_icon[t] = lv_label_create(b);
    lv_obj_set_style_text_font(tile_icon[t], font, 0);
    lv_label_set_text(tile_icon[t], icon);
    lv_obj_center(tile_icon[t]);
    lv_obj_add_event_cb(b, tile_cb, LV_EVENT_CLICKED, (void *)(intptr_t)t);
    tile_cap[t] = label(col, f_s, C_MUTED, cap);
    if (!tile_on(t)) lv_obj_add_flag(col, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(col, LV_OBJ_FLAG_CLICKABLE);           /* the caption is part of the tile: the column takes it */
    lv_obj_add_event_cb(col, tile_cb, LV_EVENT_CLICKED, (void *)(intptr_t)t);
    lv_obj_set_width(tile_cap[t], lv_pct(100));
    lv_obj_set_style_text_align(tile_cap[t], LV_TEXT_ALIGN_CENTER, 0);
    lv_label_set_long_mode(tile_cap[t], LV_LABEL_LONG_DOT);
    return b;
}

static void build_panel(lv_obj_t *scr) {
    pnl = lv_obj_create(scr);
    lv_obj_remove_style_all(pnl);
    lv_obj_set_size(pnl, W, H);
    lv_obj_set_pos(pnl, 0, -H);
    lv_obj_set_style_bg_opa(pnl, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(pnl, lv_color_hex(C_BG), 0);
    lv_obj_set_style_pad_hor(pnl, 16, 0);
    lv_obj_set_style_pad_ver(pnl, 8, 0);
    lv_obj_set_style_pad_row(pnl, 8, 0);
    lv_obj_set_flex_flow(pnl, LV_FLEX_FLOW_COLUMN);
    lv_obj_remove_flag(pnl, LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_add_flag(pnl, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_HIDDEN);   /* clickable: catches gestures, blocks the page */
    lv_obj_add_event_cb(pnl, pnl_gesture_cb, LV_EVENT_GESTURE, NULL);
    lv_obj_remove_flag(pnl, LV_OBJ_FLAG_GESTURE_BUBBLE);  /* children bubble swipes up to here (LVGL default); stop */
    lv_obj_t *top = box(pnl, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(top, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(top, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    pnl_status = label(top, f_s, C_MUTED, "");

    lv_obj_t *grid = box(pnl, LV_FLEX_FLOW_ROW_WRAP);
    lv_obj_set_size(grid, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_style_pad_column(grid, 12, 0);
    lv_obj_set_style_pad_row(grid, 14, 0);
    const lv_font_t *sym = &lv_font_montserrat_28;
    pnl_tile(grid, T_SCREEN, sym, LV_SYMBOL_EYE_CLOSE, "Screen off");
    pnl_tile(grid, T_GAIN, f_l, "L", "Gain");
    pnl_tile(grid, T_NOS, f_m, "NOS", "NOS");
    pnl_tile(grid, T_MSEB, f_m, "MSEB", "MSEB");
    pnl_tile(grid, T_EQ, f_m, "EQ", "Equalizer");
    pnl_tile(grid, T_OUTPUT, sym, LV_SYMBOL_AUDIO, "Output");
    pnl_tile(grid, T_FILTER, sym, LV_SYMBOL_SETTINGS, "Digital filter");
    pnl_tile(grid, T_SLEEP, sym, LV_SYMBOL_POWER, "Sleep timer");
    pnl_tile(grid, T_BAL, f_l, "\xe2\x86\x94", "Balance");               /* ↔ (Inter has it) */
    pnl_tile(grid, T_FADE, f_m, "FADE", "Crossfade");
    pnl_tile(grid, T_GAPLESS, f_l, "\xe2\x88\x9e", "Gapless");             /* ∞ */

    lv_obj_t *br = box(pnl, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(br, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(br, LV_FLEX_ALIGN_START, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_column(br, 16, 0);
    lv_obj_set_style_pad_hor(br, 8, 0);
    lv_obj_set_style_pad_ver(br, (TARGET - 10) / 2, 0);
    label(br, &lv_font_montserrat_20, C_MUTED, LV_SYMBOL_EYE_OPEN);
    pnl_bright = lv_slider_create(br);
    lv_obj_set_flex_grow(pnl_bright, 1);
    lv_slider_set_range(pnl_bright, 5, 100);
    lv_obj_add_event_cb(pnl_bright, pnl_bright_cb, LV_EVENT_VALUE_CHANGED, NULL);

    lv_obj_t *card = lv_obj_create(pnl);              /* now playing */
    lv_obj_set_size(card, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_add_style(card, &st_glass, 0);
    lv_obj_set_style_radius(card, 22, 0);
    lv_obj_set_style_pad_all(card, 10, 0);
    lv_obj_set_style_pad_row(card, 4, 0);
    lv_obj_set_flex_flow(card, LV_FLEX_FLOW_COLUMN);
    lv_obj_remove_flag(card, LV_OBJ_FLAG_SCROLLABLE);
    pnl_title = label(card, f_m, C_TEXT, "");
    lv_obj_set_width(pnl_title, lv_pct(100));
    lv_label_set_long_mode(pnl_title, LV_LABEL_LONG_DOT);
    pnl_artist = label(card, f_s, C_MUTED, "");
    lv_obj_set_width(pnl_artist, lv_pct(100));
    lv_label_set_long_mode(pnl_artist, LV_LABEL_LONG_DOT);
    lv_obj_t *ctl = box(card, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(ctl, lv_pct(100), LV_SIZE_CONTENT);
    lv_obj_set_flex_align(ctl, LV_FLEX_ALIGN_SPACE_EVENLY, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    round_btn(ctl, LV_SYMBOL_PREV, TARGET, 0, prev_cb);
    pnl_play = round_btn(ctl, LV_SYMBOL_PLAY, 88, 1, play_cb);
    round_btn(ctl, LV_SYMBOL_NEXT, TARGET, 0, next_cb);
    lv_obj_t *mb = lv_button_create(card);            /* play mode */
    lv_obj_set_width(mb, lv_pct(100));
    lv_obj_set_style_radius(mb, 14, 0);
    pnl_mode = label(mb, f_s, C_TEXT, mode_label(0));
    lv_obj_center(pnl_mode);
    lv_obj_add_event_cb(mb, mode_cb, LV_EVENT_CLICKED, NULL);

    lv_obj_t *gap = pnl_gap = box(pnl, LV_FLEX_FLOW_ROW);   /* pushes the handle to the panel's edge */
    lv_obj_set_width(gap, lv_pct(100));
    lv_obj_set_flex_grow(gap, 1);
    lv_obj_t *grip = pnl_grip = lv_button_create(pnl);   /* handle: tap (or swipe back) to close */
    lv_obj_set_size(grip, lv_pct(100), TARGET);
    lv_obj_remove_style(grip, &st_glass, 0);
    lv_obj_remove_style(grip, &st_prs, LV_STATE_PRESSED);
    lv_obj_set_style_bg_opa(grip, LV_OPA_TRANSP, 0);
    lv_obj_add_event_cb(grip, pnl_close_cb, LV_EVENT_CLICKED, NULL);
    lv_obj_t *bar = lv_obj_create(grip);
    lv_obj_remove_style_all(bar);
    lv_obj_set_size(bar, 80, 8);
    lv_obj_set_style_radius(bar, 4, 0);
    lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(bar, lv_color_hex(C_MUTED), 0);
    lv_obj_center(bar);
    lv_obj_remove_flag(bar, LV_OBJ_FLAG_CLICKABLE);
}

static void build_ui(void) {
    lv_obj_t *scr = lv_screen_active();
    lv_obj_set_style_bg_color(scr, lv_color_hex(C_BG), 0);
    lv_obj_set_style_text_color(scr, lv_color_hex(C_TEXT), 0);
    lv_obj_remove_flag(scr, LV_OBJ_FLAG_SCROLLABLE);
    backdrop = lv_image_create(scr);                  /* first child: everything else is drawn over it */
    lv_obj_remove_flag(backdrop, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(backdrop, LV_OBJ_FLAG_HIDDEN);
    lv_obj_t *top = box(scr, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(top, W, 40);
    lv_obj_set_style_pad_hor(top, 16, 0);
    lv_obj_set_flex_align(top, LV_FLEX_ALIGN_END, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    status_lbl = label(top, f_s, C_MUTED, "");
    lv_obj_set_width(status_lbl, lv_pct(100));          /* right-aligned; past the edge: "..." at the end, never cut */
    lv_obj_set_style_text_align(status_lbl, LV_TEXT_ALIGN_RIGHT, 0);
    lv_label_set_long_mode(status_lbl, LV_LABEL_LONG_DOT);
    lv_obj_add_flag(status_lbl, LV_OBJ_FLAG_USER_2);    /* the audit: must fit */
    lv_obj_add_flag(top, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_USER_1);   /* tap or pull down: shortcut panel; screen-edge
                                                                            zone, exempt from the 72 px audit */
    lv_obj_add_event_cb(top, top_cb, LV_EVENT_PRESSED, NULL);
    lv_obj_add_event_cb(top, top_cb, LV_EVENT_RELEASED, NULL);
    lv_obj_add_event_cb(top, top_cb, LV_EVENT_CLICKED, NULL);
    int nav_h = TARGET + 8, body_h = H - 40 - nav_h;
    for (int i = 0; i < 3; i++) {
        page[i] = lv_obj_create(scr);
        lv_obj_set_size(page[i], W, body_h);
        lv_obj_set_pos(page[i], 0, 40);
        lv_obj_set_style_bg_opa(page[i], LV_OPA_TRANSP, 0);
        lv_obj_set_style_border_width(page[i], 0, 0);
        lv_obj_set_style_radius(page[i], 0, 0);
        lv_obj_set_scrollbar_mode(page[i], LV_SCROLLBAR_MODE_ACTIVE);
    }
    build_now_playing(page[0]);
    lv_obj_set_flex_flow(page[1], LV_FLEX_FLOW_COLUMN);
    lv_obj_set_style_pad_all(page[1], 0, 0);
    nav_hdr(page[1], &lib_hdr, lib_back);
    lib_root = lv_list_create(page[1]);               /* the sections, a row each as Settings' (drill-down) */
    lv_obj_set_width(lib_root, lv_pct(100));
    lv_obj_set_flex_grow(lib_root, 1);
    lv_obj_set_style_bg_opa(lib_root, LV_OPA_TRANSP, 0);
    lv_obj_set_style_border_width(lib_root, 0, 0);
    lv_obj_set_style_text_font(lib_root, f_m, 0);
    lv_obj_add_flag(lib_root, LV_OBJ_FLAG_HIDDEN);
    for (int k = 0; k < NLT; k++) {
        lv_obj_t *b = lib_rowb[k] = list_btn(lib_root, NULL, T(lib_tab_name[k]));
        lv_obj_t *l = lv_obj_get_child(b, -1);
        lv_obj_add_flag(l, LV_OBJ_FLAG_USER_2);       /* audit: must not be cut */
        lv_obj_set_flex_grow(l, 1);
        label(b, f_m, C_MUTED, LV_SYMBOL_RIGHT);
        lv_obj_add_event_cb(b, lib_tab_cb, LV_EVENT_CLICKED, (void *)(intptr_t)k);
    }
    vl_create(page[1]);
    lib_idx = lv_obj_create(page[1]);                  /* letter index: a screen-edge strip, exempt from the 72 px audit
                                                          like the status bar; the rows end before it */
    lv_obj_remove_style_all(lib_idx);
    lv_obj_add_flag(lib_idx, LV_OBJ_FLAG_FLOATING | LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_USER_1 | LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(lib_idx, LV_OBJ_FLAG_SCROLLABLE | LV_OBJ_FLAG_GESTURE_BUBBLE);
    lv_obj_set_flex_flow(lib_idx, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_flex_align(lib_idx, LV_FLEX_ALIGN_SPACE_AROUND, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_add_event_cb(lib_idx, idx_cb, LV_EVENT_PRESSED, NULL);
    lv_obj_add_event_cb(lib_idx, idx_cb, LV_EVENT_PRESSING, NULL);
    lv_obj_add_event_cb(lib_idx, idx_cb, LV_EVENT_RELEASED, NULL);
    lv_obj_add_event_cb(lib_idx, idx_cb, LV_EVENT_PRESS_LOST, NULL);
    lib_big = lv_obj_create(page[1]);                  /* the letter being dragged over, large */
    lv_obj_add_style(lib_big, &st_glass, 0);
    lv_obj_add_flag(lib_big, LV_OBJ_FLAG_FLOATING | LV_OBJ_FLAG_HIDDEN);
    lv_obj_remove_flag(lib_big, LV_OBJ_FLAG_CLICKABLE | LV_OBJ_FLAG_SCROLLABLE);
    lv_obj_set_size(lib_big, 120, 120);
    lv_obj_center(lib_big);
    lv_obj_center(label(lib_big, f_l, C_TEXT, ""));
    build_settings(page[2]);
    lv_obj_t *nav = box(scr, LV_FLEX_FLOW_ROW);
    lv_obj_set_size(nav, W, nav_h);
    lv_obj_set_pos(nav, 0, H - nav_h);
    lv_obj_add_style(nav, &st_glass, 0);
    lv_obj_set_style_radius(nav, 0, 0);
    lv_obj_set_style_border_side(nav, LV_BORDER_SIDE_TOP, 0);
    lv_obj_set_style_pad_all(nav, 4, 0);
    lv_obj_set_style_pad_column(nav, 8, 0);
    snprintf(names[0], 64, LV_SYMBOL_AUDIO " %s", T("Playing"));
    snprintf(names[1], 64, LV_SYMBOL_LIST " %s", T("Library"));
    snprintf(names[2], 64, LV_SYMBOL_SETTINGS " %s", T("Settings"));
    for (int i = 0; i < 3; i++) {
        navb[i] = lv_button_create(nav);
        lv_obj_set_flex_grow(navb[i], 1);
        lv_obj_set_height(navb[i], lv_pct(100));
        lv_obj_remove_style(navb[i], &st_glass, 0);     /* plain on the bar; the current page lights up */
        lv_obj_set_style_bg_opa(navb[i], LV_OPA_TRANSP, 0);
        lv_obj_set_style_radius(navb[i], 16, 0);
        lv_obj_t *nl = lv_label_create(navb[i]);
        lv_obj_set_style_text_font(nl, f_s, 0);
        lv_obj_set_style_text_color(navb[i], lv_color_hex(C_TEXT), 0);
        navl[i] = nl;
        lv_obj_add_flag(nl, LV_OBJ_FLAG_USER_2);
        lv_obj_center(nl);
        lv_obj_add_event_cb(navb[i], nav_cb, LV_EVENT_CLICKED, (void *)(intptr_t)i);
    }
    lv_obj_add_event_cb(nav, nav_gesture_cb, LV_EVENT_GESTURE, NULL);   /* the buttons bubble gestures up to here */
    lv_obj_remove_flag(nav, LV_OBJ_FLAG_GESTURE_BUBBLE);              /* LVGL sends it to the first non-bubbling one */
    lv_obj_add_flag(nav, LV_OBJ_FLAG_USER_1);          /* screen-edge zone (Pull up), exempt from the audit like the top */
    nav_words_fit();
    build_panel(scr);
    targets_fix(scr);
    tiles_apply();
    play_mode = state_get("play_mode", 0) & 3;
    eng_set_mode(play_mode);
    int lt = state_get("lib_tab", 0);               /* where the library was left: a section (first start: Files), or the list */
    lib_tab = -2;
    if (lt >= 0 && lt < NLT && lib_tab_on(lt)) lib_tab_set(lt); else lib_show_root(0);
    lib_tabs_apply();
    show_page(1);
    ui_timer = lv_timer_create(tick_ui, 200, NULL);
    tick_ui(NULL);
}

/* ---------------- hardware keys ---------------- */
/* knob press (KEY_POWER), as on stock: short = screen off/on; held POWER_HOLD_MS = power menu (opens while held) */
#define POWER_HOLD_MS 2000
static uint32_t power_down_at;
static int power_held;

static void power_tick(void) {
    if (!power_down_at || power_held || now_ms() - power_down_at < POWER_HOLD_MS) return;
    power_held = 1;
    if (screen_off) screen_set(0);
    power_menu();
}

/* stock "Fn key" (setting 144, list @0x4eed60, press @0x460cc0): 0 Key lock (default), 1 Screen on/off,
   2 Vertical flip (180°) = toggles the rotation setting. Older CFW builds kept fn_key (0 nothing, 1 play/pause,
   2 screen, 3 lock): screen and lock carry over, the other two (not in stock) become the default. */
static int fn_mode(void) {
    int m = state_get("fn_mode", -1);
    if (m >= 0 && m <= 2) return m;
    return state_get("fn_key", 0) == 2 ? 1 : 0;
}
static void rot_apply(void) {
    rot180 = state_get("rotation", 0) == 1;
    lv_obj_invalidate(lv_screen_active());
    lv_obj_invalidate(lv_layer_top());
}
static void fn_press(void) {
    switch (fn_mode()) {
    case 0: key_lock = !key_lock; break;
    case 1: screen_set(!screen_off); break;
    case 2: state_set("rotation", !rot180); rot_apply(); break;
    }
}

static int knob_ok(void) { return !key_lock && (!screen_off || state_get("vol_off", 1)); }

/* src 1: in-line remote. Lock (Fn): only the knob press and Fn work. Screen off: stock's key options */
static void handle_key(int code, int value, int src) {
    last_input = now_ms();
    if (src == 1 && !state_get("remote", 0)) return;
    if (code == KEY_FN) { if (value == 1) fn_press(); return; }
    if (code == KEY_POWER) {
        if (value == 1) { power_down_at = now_ms(); power_held = 0; }
        if (value == 0) {
            power_tick();                        /* released past the hold time before a tick saw it */
            if (!power_held && power_down_at) screen_set(!screen_off);
            power_down_at = 0;
        }
        return;
    }
    if (value == 0 || key_lock) return;          /* act on press and auto-repeat */
    int is_vol = code == KEY_VOLUMEUP || code == KEY_VOLUMEDOWN || code == KEY_RIGHT || code == KEY_LEFT;
    if (screen_off && !state_get(is_vol ? "vol_off" : "keys_off", 1)) return;
    switch (code) {
    case KEY_VOLUMEUP: volume_step(vol + 1); break;
    case KEY_VOLUMEDOWN: volume_step(vol - 1); break;
    case KEY_RIGHT: case KEY_LEFT:               /* RS2 II volume knob: "sa-ring-keys" sends RIGHT/LEFT */
        volume_step(vol + ((code == KEY_RIGHT) != conf_get("knob_invert", 0) ? 1 : -1)); break;
    case KEY_PLAYPAUSE: case KEY_PLAY: case KEY_PAUSE: case KEY_PLAYCD: case KEY_PAUSECD: eng_toggle(); break;
    case KEY_NEXTSONG: case KEY_NEXT: eng_next(); break;
    case KEY_PREVIOUSSONG: case KEY_PREVIOUS: eng_prev(); break;
    default: fprintf(stderr, "rs2player: unmapped key %d\n", code);
    }
}

static void keys_poll(void) {
    struct input_event e;
    for (int i = 0; i < nkey; i++)
        while (read(keyfd[i], &e, sizeof e) == sizeof e) {
            if (e.type == EV_KEY) handle_key(e.code, e.value, keysrc[i]);
            if (e.type == EV_REL && knob_ok()) { last_input = now_ms(); volume_step(vol + e.value); }   /* knob as an axis */
        }
}

/* ---------------- headless script ---------------- */
static void audit(void);
static FILE *script;
static uint32_t script_until;
static char shots[512];

static void save_ppm(const char *name) {
    lv_refr_now(NULL);
    char p[700];
    snprintf(p, sizeof p, "%s/%s.ppm", shots, name);
    FILE *f = fopen(p, "wb");
    if (!f) return;
    fprintf(f, "P6\n%d %d\n255\n", W, H);
    for (int i = 0; i < W * H; i++) {
        uint32_t c = head_px((size_t)i);
        unsigned char px[3] = {c >> 16 & 255, c >> 8 & 255, c & 255};
        fwrite(px, 1, 3, f);
    }
    fclose(f);
}

static int label_exact;                            /* find_label: whole text first, then containing */
static lv_obj_t *find_label1(lv_obj_t *o, const char *text);
static lv_obj_t *find_option(lv_obj_t *o, const char *text) {   /* label of an open dropdown list with a line = text */
    if (lv_obj_has_flag(o, LV_OBJ_FLAG_HIDDEN)) return NULL;
    if (lv_obj_check_type(o, &lv_label_class) && lv_obj_get_parent(o) &&
        lv_obj_check_type(lv_obj_get_parent(o), &lv_dropdownlist_class)) {
        const char *t = lv_label_get_text(o);
        size_t n = strlen(text);
        for (const char *q = t; q; q = strchr(q, '\n') ? strchr(q, '\n') + 1 : NULL)
            if (!strncmp(q, text, n) && (q[n] == '\n' || !q[n])) return o;
        return NULL;
    }
    for (uint32_t i = 0; i < lv_obj_get_child_count(o); i++) {
        lv_obj_t *r = find_option(lv_obj_get_child(o, (int32_t)i), text);
        if (r) return r;
    }
    return NULL;
}
static lv_obj_t *find_label(lv_obj_t *o, const char *text) {   /* visible label (or dropdown) with / containing `text` */
    label_exact = 1;
    lv_obj_t *r = find_label1(o, text);
    label_exact = 0;
    return r ? r : find_label1(o, text);
}
static lv_obj_t *find_label1(lv_obj_t *o, const char *text) {
    if (lv_obj_has_flag(o, LV_OBJ_FLAG_HIDDEN)) return NULL;
    if (lv_obj_check_type(o, &lv_label_class) &&
        (label_exact ? !strcmp(lv_label_get_text(o), text) : strstr(lv_label_get_text(o), text) != NULL)) return o;
    if (lv_obj_check_type(o, &lv_dropdown_class)) {
        char sel[128];
        lv_dropdown_get_selected_str(o, sel, sizeof sel);
        if (text[0] && (label_exact ? !strcmp(sel, text) : strstr(sel, text) != NULL)) return o;
    }
    for (uint32_t i = 0; i < lv_obj_get_child_count(o); i++) {
        lv_obj_t *r = find_label1(lv_obj_get_child(o, (int32_t)i), text);
        if (r) return r;
    }
    return NULL;
}

static int drag_x0, drag_y0, drag_x1, drag_y1, drag_ms = 400;
static uint32_t drag_t0;
static int libwaiting, holding;
static uint32_t libwait_t0;
static void script_step(void) {
    if (libwaiting) {                                  /* "libwait": until the library scan is in and shown */
        if (lib_scanned() >= 0) return;
        fprintf(stderr, "libwait %u ms\n", now_ms() - libwait_t0);   /* start -> cache in, card rescanned, shown */
        libwaiting = 0; script_until = now_ms() + 400;
        return;
    }
    if (drag_t0) {                                     /* "drag x0 y0 x1 y1 [ms]": pointer moves over 400 ms */
        uint32_t t = now_ms() - drag_t0;
        if (t < (uint32_t)drag_ms) {
            scr_down = 1;
            scr_x = drag_x0 + (drag_x1 - drag_x0) * (int)t / drag_ms;
            scr_y = drag_y0 + (drag_y1 - drag_y0) * (int)t / drag_ms;
            return;
        }
        scr_x = drag_x1; scr_y = drag_y1; scr_down = 0; drag_t0 = 0;
        script_until = now_ms() + 150;
        return;
    }
    if (!script || now_ms() < script_until || slide_running) return;
    if (scr_down && !holding) { scr_down = 0; script_until = now_ms() + 150; return; }
    char line[256];
    static char pend[256];                             /* a line to run next (libtab) */
    if (pend[0]) { snprintf(line, sizeof line, "%s", pend); pend[0] = 0; }
    else if (!fgets(line, sizeof line, script)) { quit_code = 0; return; }
    line[strcspn(line, "\n")] = 0;
    int a, b;
    char s[200];
    if (!strncmp(line, "tapt ", 5) || !strncmp(line, "tapr ", 5)) {   /* tap a label / the right end of its row */
        lv_obj_t *l = find_option(lv_screen_active(), line + 5);   /* an open dropdown's line before any other label */
        if (!l) l = find_label(lv_layer_top(), line + 5);
        if (!l) l = find_label(lv_screen_active(), line + 5);
        if (!l) { fprintf(stderr, "script: no label \"%s\"\n", line + 5); quit_code = 3; return; }
        lv_obj_scroll_to_view_recursive(l, LV_ANIM_OFF);   /* settings page is taller than the screen */
        lv_refr_now(NULL);
        lv_area_t c;
        lv_obj_get_coords(l, &c);
        scr_x = line[3] == 'r' ? W - 50 : (c.x1 + c.x2) / 2; scr_y = (c.y1 + c.y2) / 2;
        if (line[3] == 't' && lv_obj_check_type(l, &lv_label_class) && lv_obj_get_style_text_align(l, 0) != LV_TEXT_ALIGN_CENTER) {
            lv_point_t ts;   /* a full-width (wrapping) label: tap its text, as a finger would, not the middle of the row */
            lv_text_get_size(&ts, lv_label_get_text(l), lv_obj_get_style_text_font(l, 0), lv_obj_get_style_text_letter_space(l, 0),
                             lv_obj_get_style_text_line_space(l, 0), lv_area_get_width(&c), LV_TEXT_FLAG_NONE);
            if (ts.x < lv_area_get_width(&c)) scr_x = c.x1 + ts.x / 2;
        }
        lv_obj_t *dl = lv_obj_get_parent(l);
        if (lv_obj_check_type(l, &lv_label_class) && dl && lv_obj_check_type(dl, &lv_dropdownlist_class)) {   /* option */
            const char *all = lv_label_get_text(l), *m = strstr(all, line + 5);
            int k = 0;
            for (const char *q = all; q < m; q++) k += *q == '\n';
            const lv_font_t *f = lv_obj_get_style_text_font(l, 0);
            int lh = lv_font_get_line_height(f) + lv_obj_get_style_text_line_space(l, 0);
            scr_y = c.y1 + k * lh + lv_font_get_line_height(f) / 2;
        }
        scr_down = 1; script_until = now_ms() + 120;
    }
    else if (sscanf(line, "tap %d %d", &a, &b) == 2) { scr_x = a; scr_y = b; scr_down = 1; script_until = now_ms() + 120; }
    else if (sscanf(line, "wait %d", &a) == 1) script_until = now_ms() + (uint32_t)a;
    else if (sscanf(line, "drag %d %d %d %d", &drag_x0, &drag_y0, &drag_x1, &drag_y1) == 4) {
        if (sscanf(line, "drag %*d %*d %*d %*d %d", &drag_ms) != 1) drag_ms = 400;
        drag_t0 = now_ms(); scr_x = drag_x0; scr_y = drag_y0; scr_down = 1;
    }
    else if (sscanf(line, "shot %199s", s) == 1) save_ppm(s);
    else if (sscanf(line, "dragslider %d", &a) == 1) {   /* drag the a-th slider in view from its left end to its right */
        lv_obj_t *found = NULL;
        int k = 0;
        lv_obj_t *stack[512];
        int sp = 0;
        stack[sp++] = lv_screen_active();
        while (sp && !found) {                         /* depth-first, in child order */
            lv_obj_t *o = stack[--sp];
            if (lv_obj_has_flag(o, LV_OBJ_FLAG_HIDDEN)) continue;
            lv_area_t c;
            lv_obj_get_coords(o, &c);
            if (lv_obj_check_type(o, &lv_slider_class) && c.y1 >= 0 && c.y2 < H && k++ == a) { found = o; break; }
            for (int i = (int)lv_obj_get_child_count(o) - 1; i >= 0 && sp < 512; i--) stack[sp++] = lv_obj_get_child(o, i);
        }
        if (!found) { fprintf(stderr, "script: no slider %d\n", a); quit_code = 3; return; }
        lv_area_t c;
        lv_obj_get_coords(found, &c);
        drag_x0 = c.x1 + 8; drag_x1 = c.x2 - 8; drag_y0 = drag_y1 = (c.y1 + c.y2) / 2;
        drag_ms = 400; drag_t0 = now_ms(); scr_x = drag_x0; scr_y = drag_y0; scr_down = 1;
    }
    else if (sscanf(line, "keydown %d", &a) == 1) handle_key(a, 1, 0);
    else if (sscanf(line, "keyup %d", &a) == 1) handle_key(a, 0, 0);
    else if (sscanf(line, "key %d", &a) == 1) { handle_key(a, 1, 0); handle_key(a, 0, 0); }
    else if (sscanf(line, "rkey %d", &a) == 1) { handle_key(a, 1, 1); handle_key(a, 0, 1); }   /* in-line remote */
    else if (!strncmp(line, "expect ", 7) || !strncmp(line, "expectno ", 9)) {   /* a visible label has / lacks text */
        int no = line[6] == 'n';
        const char *t = line + (no ? 9 : 7);
        lv_refr_now(NULL);
        int found = find_label(lv_layer_top(), t) || find_label(lv_screen_active(), t);
        if (found == no) { fprintf(stderr, "script: %s \"%s\"\n", no ? "unexpected" : "missing", t); quit_code = 4; }
    }
    else if (!strncmp(line, "audit", 5)) audit();
    else if (!strncmp(line, "libwait", 7)) libwaiting = 1;
    else if (!strncmp(line, "frames", 6)) fprintf(stderr, "frames %u sleep %u\n", frames_drawn, (unsigned)idle_ms);
    else if (!strncmp(line, "type ", 5)) {             /* "type TEXT": into the open name box (tests) */
        if (ms_ta) lv_textarea_set_text(ms_ta, line + 5);
    }
    else if (!strncmp(line, "engstate", 8)) {          /* engine state (0 stop, 1 play, 2 pause) and position */
        eng_status es;
        eng_status_get(&es);
        fprintf(stderr, "engstate %d pos %llu\n", es.state, (unsigned long long)es.pos);
    }
    else if (!strncmp(line, "artstat", 7)) {           /* cover cache counters (cover.c) */
        int v[4];
        cover_stats(v);
        fprintf(stderr, "artstat ram=%d disk=%d dec=%d write=%d\n", v[0], v[1], v[2], v[3]);
    }
    else if (!strncmp(line, "mem", 3)) {               /* peak and current resident memory, kB */
        FILE *f = fopen("/proc/self/status", "r");
        char l[128], o[128] = "";
        while (f && fgets(l, sizeof l, f))
            if (!strncmp(l, "VmHWM:", 6) || !strncmp(l, "VmRSS:", 6)) { l[strcspn(l, "\n")] = 0; snprintf(o + strlen(o), sizeof o - strlen(o), " %.40s", l); }
        if (f) fclose(f);
        fprintf(stderr, "mem%s\n", o);
    }
    else if (!strncmp(line, "libtab ", 7)) {          /* a Library section: back held to the list of sections, then tap */
        snprintf(pend, sizeof pend, "tapt %s", line + 7);
        if (cur_page == 1 && lib_tab >= 0 && lib_root_on()) {
            lv_area_t c;
            lv_obj_get_coords(lib_hdr.back, &c);
            scr_x = (c.x1 + c.x2) / 2; scr_y = (c.y1 + c.y2) / 2; scr_down = 1;
            script_until = now_ms() + 700;
        }
    }
    else if (!strncmp(line, "back", 4)) {             /* tap (backhold: hold) the back control of this page */
        navhdr_t *h = cur_page == 1 ? &lib_hdr : &set_hdr;
        if (cur_page == 0 || lv_obj_has_flag(h->back, LV_OBJ_FLAG_HIDDEN)) { fprintf(stderr, "script: no back\n"); quit_code = 3; return; }
        lv_area_t c;
        lv_obj_get_coords(h->back, &c);
        scr_x = (c.x1 + c.x2) / 2; scr_y = (c.y1 + c.y2) / 2; scr_down = 1;
        script_until = now_ms() + (line[4] == 'h' ? 700 : 120);
    }
    else if (sscanf(line, "holdxy %d %d", &a, &b) == 2) { scr_x = a; scr_y = b; scr_down = 1; holding = 1; script_until = now_ms() + 120; }
    else if (!strncmp(line, "hold ", 5)) {            /* press a label and keep it pressed until "release" */
        lv_obj_t *l = find_label(lv_screen_active(), line + 5);
        if (!l) { fprintf(stderr, "script: no label \"%s\"\n", line + 5); quit_code = 3; return; }
        lv_area_t c;
        lv_obj_get_coords(l, &c);
        scr_x = (c.x1 + c.x2) / 2; scr_y = (c.y1 + c.y2) / 2; scr_down = 1; holding = 1;
        script_until = now_ms() + 120;
    }
    else if (!strncmp(line, "release", 7)) { scr_down = 0; holding = 0; script_until = now_ms() + 150; }
    else if (!strncmp(line, "hdr", 3)) {               /* this page's header: back text | title | back cut short */
        navhdr_t *h = cur_page == 1 ? &lib_hdr : &set_hdr;
        int hid = lv_obj_has_flag(h->back, LV_OBJ_FLAG_HIDDEN);
        lv_point_t sz;
        lv_text_get_size(&sz, h->txt, lv_obj_get_style_text_font(h->back_lbl, 0), 0, 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
        lv_obj_update_layout(h->row);
        fprintf(stderr, "hdr %s|%s|%d\n", hid ? "-" : h->txt, lv_label_get_text(h->title),
                !hid && sz.x > lv_obj_get_width(h->back_lbl));
    }
    else if (!strncmp(line, "cass", 4)) cas_print();
    else if (!strncmp(line, "sysscroll", 9)) fprintf(stderr, "sysscroll %d tab %d slides %d\n", sys_scroll(-1), set_tab, slides);
    else if (!strncmp(line, "npart", 5) && np_sleeve) {   /* Playing: sleeve and record on screen, the record's colour */
        lv_area_t sa, da, la;
        lv_obj_update_layout(np_art);
        lv_obj_get_coords(np_sleeve, &sa); lv_obj_get_coords(np_disc, &da); lv_obj_get_coords(np_label, &la);
        fprintf(stderr, "npart sleeve %d %d %d %d disc %d %d %d %d label %d %d rgb %06x\n", (int)sa.x1, (int)sa.y1,
                (int)sa.x2, (int)sa.y2, (int)da.x1, (int)da.y1, (int)da.x2, (int)da.y2, (int)lv_area_get_width(&la),
                (int)lv_image_get_scale(np_label), (unsigned)vinyl_rgb);
    }
    else if (!strncmp(line, "listtop", 7)) {          /* the first library row fully in view */
        int sy = lv_obj_get_scroll_y(lib_list), i = (sy > 0 ? (sy + vl_h - 1) / vl_h : 0) * vl_cols;
        vitem it = {0};
        if (i < vl_n && vr[i % VL_POOL].idx == i) vl_item(i, &it);   /* the row's text, not its "..." cut */
        fprintf(stderr, "listtop %s\n", it.t1[0] ? it.t1 : "-");
    }
    else if (!strncmp(line, "listrows", 8)) {         /* every library row: "title|detail" */
        for (int i = 0; i < vl_n; i++) { vitem it = {0}; vl_item(i, &it); fprintf(stderr, "row %s|%s\n", it.t1, it.t2); }
    }
    else if (!strncmp(line, "listinfo", 8)) {         /* rows in the list, row objects alive, rows bound */
        int bound = 0;
        for (int k = 0; k < VL_POOL; k++) bound += vr[k].idx >= 0;
        lv_area_t la;
        lv_obj_get_coords(lib_list, &la);
        fprintf(stderr, "listinfo n=%d objs=%u bound=%d h=%d cols=%d tw=%d x=%d..%d cw=%d\n", vl_n,
                lv_obj_get_child_count(lib_list), bound, vl_h, vl_cols, vl_tw, (int)la.x1, (int)la.x2,
                (int)lv_obj_get_content_width(lib_list));
    }
    else if (!strncmp(line, "listart", 7)) {          /* bound rows: title, then the art's centre pixel (RGB565) or "-" */
        for (int k = 0; k < VL_POOL; k++) {
            const vrow *r = &vr[k];
            if (r->idx < 0) continue;
            const uint16_t *px = (const uint16_t *)r->dsc.data;
            int c = px ? px[r->dsc.header.w * (r->dsc.header.h / 2) + r->dsc.header.w / 2] : -1;
            if (c < 0) fprintf(stderr, "listart %d %s -\n", r->idx, lv_label_get_text(r->t1));
            else fprintf(stderr, "listart %d %s %04x\n", r->idx, lv_label_get_text(r->t1), c);
        }
    }
    else if (sscanf(line, "listgo %d", &a) == 1) {    /* scroll row a to the top (or as far as the list goes) */
        lv_obj_scroll_by_bounded(lib_list, 0, lv_obj_get_scroll_y(lib_list) - vl_y(a), LV_ANIM_OFF);
        lv_refr_now(NULL);
    }
    else if (!strncmp(line, "idxbig", 6))
        fprintf(stderr, "idxbig %s\n", lv_obj_has_flag(lib_big, LV_OBJ_FLAG_HIDDEN) ? "-" : lv_label_get_text(lv_obj_get_child(lib_big, 0)));
    else if (!strncmp(line, "idxgeo", 6)) {           /* the strip's top and bottom, every initial in it (drawn or not) */
        lv_area_t c = {0};
        if (lib_idx) lv_obj_get_coords(lib_idx, &c);
        fprintf(stderr, "idxgeo %d %d %d %.*s\n", (int)c.x1, (int)c.y1, (int)c.y2, nidx, idx_key);
    }
    else if (!strncmp(line, "idx", 3)) {              /* the letters the index shows */
        char t[64] = "";
        for (uint32_t i = 0; lib_idx && !lv_obj_has_flag(lib_idx, LV_OBJ_FLAG_HIDDEN) && i < lv_obj_get_child_count(lib_idx); i++)
            strncat(t, lv_label_get_text(lv_obj_get_child(lib_idx, (int32_t)i)), sizeof t - strlen(t) - 1);
        fprintf(stderr, "idx %s\n", t[0] ? t : "-");
    }
    else if (!strncmp(line, "status", 6)) fprintf(stderr, "status \"%s\"\n", lv_label_get_text(status_lbl));
    else if (sscanf(line, "state %199s", s) == 1) {    /* "state key": print a state value (tests) */
        fprintf(stderr, "state %s=%d\n", s, state_get(s, -1));
    }
    else if (!strncmp(line, "perf", 4)) pf_print("perf");
    else if (!strncmp(line, "quit", 4)) quit_code = 0;
}

/* ---------------- main ---------------- */
/* UI fonts (see ../docs: small-screen font survey). Body f_s / f_m: Inter, text cut (SIL OFL; highest x-height of the
   OFL candidates, tabular figures, Latin / Cyrillic / Greek); titles f_l: Inter Display SemiBold. Each chains to the
   stock firmware's own fonts for scripts Inter lacks (Source Han Sans: CJK + Kana, Nanum: Hangul, Thai), then
   Montserrat for LVGL's symbols. User override: /data/rs2player[-bold].font (any TTF/OTF). */
#define NCHAIN 4
static lv_font_t *chain[3][NCHAIN];
static int nchain[3];
static const int text_px[3][3] = {{18, 22, 30}, {20, 25, 34}, {23, 28, 38}};   /* Default / Middle / Big: s, m, l */

static const lv_font_t *font_chain(int k, int px, const lv_font_t *last, int bold) {
    static const char *const head[] = {"/data/rs2player-bold.font", "/usr/resource/fonts/rs2player-bold.font",
                                       "/data/rs2player.font", "/usr/resource/fonts/rs2player.font"};
    static const char *const tail[] = {"/usr/resource/fonts/default.otf", "/usr/resource/fonts/Korean.ttf",
                                       "/usr/resource/fonts/Thai.ttf"};
    const char *pick[NCHAIN];
    int n = 0;
    for (int i = bold ? 0 : 2; i < 4 && !n; i++) if (!access(hw_path(head[i]), R_OK)) pick[n++] = head[i];
    for (int i = 0; i < 3; i++) if (!access(hw_path(tail[i]), R_OK)) pick[n++] = tail[i];
    lv_font_t *prev = NULL;
    for (int i = 0; i < n; i++) {
        char path[600];
        snprintf(path, sizeof path, "A:%s", hw_path(pick[i]));
        lv_font_t *f = lv_tiny_ttf_create_file(path, px);
        if (!f) continue;
        f->fallback = last;
        if (prev) prev->fallback = f;
        chain[k][nchain[k]++] = prev = f;
    }
    return nchain[k] ? chain[k][0] : last;
}

static void text_size_apply(int k) {               /* System > Text size: resize every font in place, relayout */
    if (k < 0 || k > 2) k = 0;
    for (int i = 0; i < 3; i++)
        for (int j = 0; j < nchain[i]; j++) lv_tiny_ttf_set_size(chain[i][j], text_px[k][i]);
    lv_style_set_text_line_space(&st_ddlist, TARGET - lv_font_get_line_height(f_m));
    lv_obj_report_style_change(NULL);
    nav_fit(&lib_hdr);                                /* back labels have a measured width */
    nav_fit(&set_hdr);
    nav_words_fit();
    if (lib_list && vl_item) {                       /* row height follows the text: same top row after */
        int old = vl_h, top = lv_obj_get_scroll_y(lib_list) / old;
        vl_metrics();
        for (int i = 0; i < vl_sp; i++) vl_stack[i] = vl_stack[i] / old * vl_h;
        lib_build_at(top * vl_h);
    }
}

static void tiles_apply(void) {
    for (int t = 0; t < NTILES; t++) {
        if (!tile_btn[t]) continue;
        lv_obj_t *col = lv_obj_get_parent(tile_btn[t]);
        if (tile_on(t)) lv_obj_remove_flag(col, LV_OBJ_FLAG_HIDDEN); else lv_obj_add_flag(col, LV_OBJ_FLAG_HIDDEN);
    }
}

/* ---- USB mode: DAC, as stock (system_if_usb_select_device @0x477c60, usb_dac_init): /etc/sdboot/usbdac swaps the
   adb gadget for stock's uac_sa gadget, the engine plays the host's stream (engine.c, USB DAC) on the analog out.
   The library player pauses; Off gives adb back.
   Stock "USB DAC feedback" (sys_set dac_feedback): the gadget's f_uac_sa/dynamic_feedback, kstrtoul != 0 (kernel
   default 1 = on); the script writes it at start, a change while the DAC is on goes straight to the node. */
#define UAC_FB "/sys/class/android_usb/f_uac_sa/dynamic_feedback"
static int usbdac_on, usbdac_fb = -1;
static pid_t usbdac_pid;
static void usbdac_apply(void) {
    int want = state_get("usbdac", 0) != 0, fb = state_get("dac_fb", 1) != 0;
    if (usbdac_pid > 0 && waitpid(usbdac_pid, NULL, WNOHANG) == usbdac_pid) usbdac_pid = 0;
    if (want && want == usbdac_on && fb != usbdac_fb) hw_write(UAC_FB, fb ? "1" : "0");
    usbdac_fb = fb;
    if (want == usbdac_on) return;
    usbdac_on = want;
    const char *cmd = getenv("RS2_USBDAC_CMD"), *dev = getenv("RS2_UAC_DEV");
    if (!cmd) cmd = "/etc/sdboot/usbdac";
    if (!dev) dev = "/dev/uac_sa";
    if (want) { eng_status s; eng_status_get(&s); if (s.state == ENG_PLAY) eng_toggle(); }
    else eng_uac_set(NULL);
    if (usbdac_pid > 0) waitpid(usbdac_pid, NULL, 0);  /* on, then off at once: in order */
    pid_t p = fork();
    if (p == 0) {
        int fd = open("/dev/null", O_RDWR);
        if (fd >= 0) { dup2(fd, 0); dup2(fd, 1); }
        execl(cmd, cmd, want ? "on" : "off", fb ? "1" : "0", (char *)NULL);
        _exit(127);
    }
    usbdac_pid = p > 0 ? p : 0;
    if (want) eng_uac_set(dev);                         /* the engine waits for the gadget's device (5 s, as stock) */
    fprintf(stderr, "rs2player: usb dac %s\n", want ? "on" : "off");
}

/* ---- USB drive: the cards on a computer (stock "USB device mode: Storage", setting 8, default storage). A computer
   plugged in while the player runs (UDC "configured": it enumerated adb) -> ask. Yes: playback stops and lets go of
   its file (resume keeps the place), the scan finishes, /etc/sdboot/usbdrive on unmounts each card and gives the
   whole cards to the computer (adb goes meanwhile). A busy card (cover worker, a late read) -> two more tries, 1 s
   apart. The screen says what is where; once the computer has ejected every card (the LUN's backing file empties)
   it says the cable may go. Disconnect / the cable out -> usbdrive off: the cards checked and mounted again, the
   library rescanned, the queue back where it was, paused. Asked once per plug-in, never at start-up (a computer
   already there, e.g. adb), not for 10 s after a session (adb's gadget enumerates again). */
#define UD_GADGET "/sys/kernel/config/usb_gadget/rs2drive"
#define UDC_STATE "/sys/class/udc/13500000.otg_new/state"
static pid_t ud_pid;
static int ud_arm = -1, ud_away, ud_tries, ud_ejected, ud_gone;
static uint32_t ud_quiet, ud_retry_at;
static lv_obj_t *ud_ov, *ud_txt, *ud_btn, *ud_ask, *ud_conf;
static char ud_names[16];

static int ud_line(const char *path, char *b, int n) {   /* first line; -1 if absent */
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    if (!fgets(b, n, f)) b[0] = 0;
    fclose(f);
    b[strcspn(b, "\n")] = 0;
    return 0;
}
static int ud_computer(void) {                     /* a USB host has enumerated the gadget */
    const char *p = getenv("RS2_UDC_STATE");
    char b[32];
    return ud_line(p ? p : hw_path(UDC_STATE), b, sizeof b) == 0 && !strcmp(b, "configured");
}
static int ud_all_ejected(void) {                  /* every LUN's backing file released by the host */
    const char *g = getenv("RS2_USBDRIVE_GADGET");
    int any = 0;
    for (int i = 0; i < 2; i++) {
        char p[600], b[256];
        snprintf(p, sizeof p, "%s/functions/mass_storage.%d/lun.0/file", g ? g : UD_GADGET, i);
        if (ud_line(p, b, sizeof b)) continue;
        if (b[0]) return 0;
        any = 1;
    }
    return any;
}
static void ud_run(const char *arg) {
    const char *cmd = getenv("RS2_USBDRIVE_CMD");
    if (!cmd) cmd = "/etc/sdboot/usbdrive";
    pid_t p = fork();
    if (p == 0) {
        int fd = open("/dev/null", O_RDWR);
        if (fd >= 0) { dup2(fd, 0); dup2(fd, 1); }
        execl(cmd, cmd, arg, (char *)NULL);
        _exit(127);
    }
    ud_pid = p > 0 ? p : 0;
    fprintf(stderr, "rs2player: usb drive %s\n", arg);
}
static void ud_text(void) {
    if (!ud_txt) return;
    char b[300];
    if (ud_ejected) snprintf(b, sizeof b, "%s", T("USB cable may now be disconnected"));
    else snprintf(b, sizeof b, T("%s on the computer. Eject on the computer, then unplug or tap Disconnect."), ud_names);
    lv_label_set_text(ud_txt, b);
}
static void ud_stop(void) {
    if (ud_on != 2 || ud_pid) return;
    if (ud_conf) { lv_msgbox_close(ud_conf); ud_conf = NULL; }
    ud_on = 3;
    ud_run("off");
}
static void ud_conf_cb(lv_event_t *e) {
    int go = (int)(intptr_t)lv_event_get_user_data(e);
    lv_msgbox_close(ud_conf); ud_conf = NULL;
    if (ud_btn) { lv_obj_remove_flag(ud_btn, LV_OBJ_FLAG_HIDDEN); lv_obj_remove_flag(ud_txt, LV_OBJ_FLAG_HIDDEN); }
    if (go) ud_stop();
}
static void ud_disconnect_cb(lv_event_t *e) {
    (void)e;
    if (ud_ejected) { ud_stop(); return; }
    lv_obj_add_flag(ud_btn, LV_OBJ_FLAG_HIDDEN);   /* the dialog alone over the title: one Disconnect on screen */
    lv_obj_add_flag(ud_txt, LV_OBJ_FLAG_HIDDEN);
    ud_conf = lv_msgbox_create(NULL);              /* not ejected: copying may still be going on */
    lv_msgbox_add_title(ud_conf, "Disconnect USB?");
    lv_msgbox_add_text(ud_conf, "Eject the cards on the computer first, or files being copied can be lost.");
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ud_conf, "Cancel"), ud_conf_cb, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ud_conf, "Disconnect"), ud_conf_cb, LV_EVENT_CLICKED, (void *)1);
}
static void ud_screen(int show) {
    if (!show) { if (ud_ov) lv_obj_delete(ud_ov); ud_ov = ud_txt = ud_btn = NULL; return; }
    if (ud_ov) return;
    ud_ov = lv_obj_create(lv_layer_top());          /* the whole screen: nothing below it is usable meanwhile */
    lv_obj_remove_style_all(ud_ov);
    lv_obj_set_size(ud_ov, W, H);
    lv_obj_set_style_bg_color(ud_ov, lv_color_hex(C_BG), 0);
    lv_obj_set_style_bg_opa(ud_ov, LV_OPA_COVER, 0);
    lv_obj_set_style_pad_all(ud_ov, 24, 0);
    lv_obj_set_flex_flow(ud_ov, LV_FLEX_FLOW_COLUMN);
    lv_obj_set_flex_align(ud_ov, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER, LV_FLEX_ALIGN_CENTER);
    lv_obj_set_style_pad_row(ud_ov, 24, 0);
    lv_obj_add_flag(ud_ov, LV_OBJ_FLAG_CLICKABLE);
    lv_obj_t *t = wrap(label(ud_ov, f_l, C_TEXT, "USB connected"));
    lv_obj_set_style_text_align(t, LV_TEXT_ALIGN_CENTER, 0);
    ud_txt = wrap(label(ud_ov, f_m, C_MUTED, ""));
    lv_obj_set_style_text_align(ud_txt, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_t *b = ud_btn = lv_button_create(ud_ov);
    lv_obj_set_size(b, lv_pct(70), TARGET);
    lv_obj_center(label(b, f_m, C_TEXT, "Disconnect"));
    lv_obj_add_event_cb(b, ud_disconnect_cb, LV_EVENT_CLICKED, NULL);
    ud_text();
}
static void ud_start(void) {
    if (ud_on || usbdac_on) return;
    const char *roots = music_roots();
    int a = 0, b = 0;
    char r[1024];
    snprintf(r, sizeof r, "%s", roots);
    for (char *x = strtok(r, ":"); x; x = strtok(NULL, ":")) {
        if (strstr(x, "sd_0") && lib_root_present(x)) a = 1;
        if (strstr(x, "sd_1") && lib_root_present(x)) b = 1;
    }
    if (!a && !b) { info_box("Use as USB drive", "No card to share."); return; }
    snprintf(ud_names, sizeof ud_names, "%s", a && b ? "TF1 + TF2" : a ? "TF1" : "TF2");
    resume_now();
    eng_play_list_at(NULL, 0, 0, 0, 1);            /* the engine closes the track's file */
    ud_on = 1; ud_tries = 0; ud_retry_at = now_ms() + 300; ud_ejected = 0; ud_gone = 0;
}
static void ud_ask_cb(lv_event_t *e) {
    int go = (int)(intptr_t)lv_event_get_user_data(e);
    lv_msgbox_close(ud_ask); ud_ask = NULL;
    if (go) ud_start();
}
static void ud_ask_open(void) {
    if (ud_ask || pending_box) return;
    ud_ask = lv_msgbox_create(NULL);
    lv_msgbox_add_title(ud_ask, "USB device mode");
    lv_msgbox_add_text(ud_ask, "Use the cards as a USB drive on the computer? Playback stops until you disconnect.");
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ud_ask, "Not now"), ud_ask_cb, LV_EVENT_CLICKED, (void *)0);
    lv_obj_add_event_cb(lv_msgbox_add_footer_button(ud_ask, "Storage"), ud_ask_cb, LV_EVENT_CLICKED, (void *)1);
}
static void ud_btn_cb(lv_event_t *e) {             /* Settings > System */
    (void)e;
    if (ud_computer()) ud_start();
    else info_box("Use as USB drive", "Connect a computer first.");
}
static void ud_tick(void) {
    static uint32_t last;
    uint32_t now = now_ms();
    if (ud_pid > 0) {
        int st;
        if (waitpid(ud_pid, &st, WNOHANG) != ud_pid) return;
        ud_pid = 0;
        int rc = WIFEXITED(st) ? WEXITSTATUS(st) : 99;
        fprintf(stderr, "rs2player: usb drive exit %d\n", rc);
        if (ud_on == 1) {
            if (!rc) { ud_on = 2; ud_screen(1); return; }
            if (rc == 4 && ++ud_tries < 3) { ud_retry_at = now + 1000; return; }
            ud_on = 0;
            char m[160];
            if (rc == 4) snprintf(m, sizeof m, T("%s is in use. Try again in a moment."), ud_names);
            else snprintf(m, sizeof m, "%s", T(rc == 3 ? "No card to share." : "Couldn't start the USB drive."));
            info_box("Use as USB drive", m);
            resume_load();                         /* the queue back, paused */
        } else if (ud_on == 3) {
            ud_on = 0;
            ud_screen(0);
            cards_rescan = 1;                      /* library, Files, About follow the cards back */
            resume_load();
            ud_arm = 0; ud_quiet = now + 10000;
        }
        return;
    }
    if (ud_on == 1 && now >= ud_retry_at && lib_scanned() < 0) { ud_run("on"); return; }   /* the scan lets go first */
    if (now - last < 1000) return;
    last = now;
    int conf = ud_computer();
    if (ud_on == 2) {
        int ej = ud_all_ejected();
        if (ej != ud_ejected) { ud_ejected = ej; ud_text(); }
        ud_gone = conf ? 0 : ud_gone + 1;
        if (ud_gone >= 2) ud_stop();               /* cable out (2 polls: not a re-enumeration) */
        return;
    }
    if (ud_on) return;
    if (ud_arm < 0) { ud_arm = !conf; return; }    /* start-up: a computer already there is not asked about */
    if (!conf) { if (++ud_away >= 2) ud_arm = 1; return; }
    ud_away = 0;
    if (ud_arm && now >= ud_quiet && !usbdac_on) { ud_arm = 0; ud_ask_open(); }
}
static void ud_off_now(void) {                     /* quitting with the cards on the computer: give them back first */
    if (ud_on != 2 && ud_on != 1) return;
    if (ud_pid > 0) waitpid(ud_pid, NULL, 0);
    const char *cmd = getenv("RS2_USBDRIVE_CMD");
    char c[600];
    snprintf(c, sizeof c, "%s off >/dev/null 2>&1", cmd ? cmd : "/etc/sdboot/usbdrive");
    if (system(c)) fprintf(stderr, "rs2player: usb drive off failed\n");
    ud_on = 0;
}

/* DSD gain, DoP: stock @0x47aea0 writes ALSA "DSD Gain" = slider / 2 (0..6 -> 0..3, clamped). The kernel's sound card
   (x1600_hiby_rs2ii_sound_card: dsd_gain_put, codec_volume_set_locked) adds that many steps to the volume index while a
   DoP stream plays (DOP_EN set and >= 176.4 kHz at hw_params), capped at 50: +0..3 volume steps, the attenuator's dB
   per step (not known here). PCM mode (the CFW's own DSD -> PCM): +slider dB digital, in the engine. */
static int dsd_gain_k(int ui) { int k = ui / 2; return k < 0 ? 0 : k > 3 ? 3 : k; }
static void dsd_gain_apply(int ui) {
    static int seen = -1;
    int k = dsd_gain_k(ui);
    if (k == seen) return;
    seen = k;
    hw_ctl_set("DSD Gain", k, 3);
    fprintf(stderr, "rs2player: DSD Gain %d (setting %d)\n", k, ui);
}

static void settings_apply(void) {                 /* options that drive the engine / hardware */
    usbdac_apply();
    remote_apply();
    eng_gain_set(state_get("balance", 0), state_get("rg", 0));
    if (vol > vol_cap()) set_volume(vol);
    int dg = state_get("dsd_gain", 0);
    eng_dsd_set(dsd_pcm(), dg);
    dsd_gain_apply(dg);
    eng_fade_set(state_get("fade", 0));
    eng_gapless_set(state_get("gapless", 1));
    peq_apply();
    eng_dvol_set(state_get("dvol_max", 1) ? -1 : vol * 100 / VOL_MAX);
    tiles_apply();
    if (!state_get("saver", 0)) saver_hide();
    lib_tabs_apply();
}

/* ---------------- UI audit (script "audit") ----------------
   Small-screen rules, checked on what is on screen now (the top layer when a dialog / list is open, the panel when
   it is down, else the screen):
   - target: an enabled interactive object's hit area (coords + ext_click_area, clipped by its non-scrolling
     ancestors, as LVGL's hit test does) >= TARGET x TARGET, and no two hit areas overlap; dropdown options >= TARGET
   - text: line height >= 21 px (~16 px type, 1.5 mm cap height at 263 ppi), WCAG contrast >= 4.5:1 against the
     pixels around the label, 3:1 for large text (line >= 30 px) and icons
   - layout: nothing outside the screen or outside a parent that cannot scroll (clipped text / controls)
   Objects flagged USER_1 are exempt (status bar: a screen-edge zone). Problems go to stderr; quit then exits 5. */
static int audit_bad, audit_n;
#define AUD_MAX 800
static struct { lv_obj_t *o, *scroller; lv_area_t hit, vis; } aud[AUD_MAX];
static int aud_cnt;

static double lum(uint32_t c) {
    double v[3];
    for (int i = 0; i < 3; i++) {
        double x = (c >> (16 - 8 * i) & 255) / 255.0;
        v[i] = x <= 0.03928 ? x / 12.92 : pow((x + 0.055) / 1.055, 2.4);
    }
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
}

static const char *obj_text(lv_obj_t *o) {
    static char t[48];
    lv_obj_t *l = lv_obj_check_type(o, &lv_label_class) ? o : find_label(o, "");
    snprintf(t, sizeof t, "%s", l ? lv_label_get_text(l) : lv_obj_get_class(o)->name ? lv_obj_get_class(o)->name : "obj");
    size_t n = strlen(t);                           /* cut at a character boundary */
    while (n && ((unsigned char)t[n - 1] & 0xC0) == 0x80) n--;
    if (n && (unsigned char)t[n - 1] >= 0xC0) n--;
    if (strlen(t) == sizeof t - 1) t[n] = 0;
    for (char *c = t; *c; c++) if (*c == '\n') *c = ' ';
    return t;
}

static void audit_fail(lv_obj_t *o, const lv_area_t *a, const char *what) {
    audit_bad++;
    fprintf(stderr, "audit: %s: \"%s\" at %d,%d %dx%d\n", what, obj_text(o), (int)a->x1, (int)a->y1,
            (int)lv_area_get_width(a), (int)lv_area_get_height(a));
}

static int interactive(lv_obj_t *o) {
    if (!lv_obj_has_flag(o, LV_OBJ_FLAG_CLICKABLE) || lv_obj_has_flag(o, LV_OBJ_FLAG_USER_1)) return 0;
    if (lv_obj_has_state(o, LV_STATE_DISABLED)) return 0;
    return lv_obj_get_event_count(o) > 0 || lv_obj_has_class(o, &lv_button_class) ||
           lv_obj_has_class(o, &lv_dropdown_class) || lv_obj_has_class(o, &lv_slider_class) ||
           lv_obj_has_class(o, &lv_switch_class) || lv_obj_has_class(o, &lv_roller_class);
}

static int disabled_up(lv_obj_t *o) {
    for (; o; o = lv_obj_get_parent(o)) if (lv_obj_has_state(o, LV_STATE_DISABLED)) return 1;
    return 0;
}

static void audit_text(lv_obj_t *l) {
    const char *txt = lv_label_get_text(l);
    if (!txt[0] || disabled_up(l)) return;
    lv_area_t v;
    lv_obj_get_coords(l, &v);
    if (!lv_obj_area_is_visible(l, &v)) return;
    const lv_font_t *f = lv_obj_get_style_text_font(l, 0);
    int icon = (unsigned char)txt[0] == 0xEF, big = lv_font_get_line_height(f) >= 30;
    if (!icon && lv_font_get_line_height(f) < 21) audit_fail(l, &v, "text too small");
    if (lv_obj_has_flag(l, LV_OBJ_FLAG_USER_2)) {     /* names that must never be cut (tabs, sections, nav) */
        lv_point_t sz;
        lv_text_get_size(&sz, txt, f, lv_obj_get_style_text_letter_space(l, 0), 0, LV_COORD_MAX, LV_TEXT_FLAG_NONE);
        if (sz.x > lv_obj_get_content_width(l) + 1) audit_fail(l, &v, "text cut off");
    }
    /* background: median luminance of a 3 px ring around the visible text box */
    static double ring[8192];
    int n = 0;
    for (int y = v.y1 - 3; y <= v.y2 + 3; y++)
        for (int x = v.x1 - 3; x <= v.x2 + 3; x++) {
            if (x < 0 || y < 0 || x >= W || y >= H || (x >= v.x1 && x <= v.x2 && y >= v.y1 && y <= v.y2)) continue;
            if (n < 8192 && ((x + y) & 1) == 0) ring[n++] = lum(screen_px(x, y));
        }
    if (!n) return;
    for (int i = 1; i < n; i++) for (int j = i; j > 0 && ring[j - 1] > ring[j]; j--) { double t = ring[j]; ring[j] = ring[j - 1]; ring[j - 1] = t; }
    double bg = ring[n / 2], fg = lum(lv_color_to_u32(lv_obj_get_style_text_color_filtered(l, 0)) & 0xFFFFFF);
    double cr = (fg > bg ? fg + 0.05 : bg + 0.05) / (fg > bg ? bg + 0.05 : fg + 0.05);
    if (cr < (icon || big ? 3.0 : 4.5)) {
        char w[48];
        snprintf(w, sizeof w, "contrast %.2f:1", cr);
        audit_fail(l, &v, w);
    }
}

static lv_obj_t *scroller_of(lv_obj_t *o) {
    for (lv_obj_t *p = lv_obj_get_parent(o); p; p = lv_obj_get_parent(p))
        if (lv_obj_has_flag(p, LV_OBJ_FLAG_SCROLLABLE)) return p;
    return NULL;
}

static void audit_walk(lv_obj_t *o) {
    if (lv_obj_has_flag(o, LV_OBJ_FLAG_HIDDEN)) return;
    audit_n++;
    lv_area_t c;
    lv_obj_get_coords(o, &c);
    lv_obj_t *par = lv_obj_get_parent(o);
    if (o != backdrop && par && lv_area_get_width(&c) > 0 && !lv_obj_check_type(par, &lv_roller_class)) {
        lv_area_t pc;
        lv_obj_get_coords(par, &pc);
        if (c.x1 < 0 || c.x2 >= W) audit_fail(o, &c, "outside the screen");
        else if (!lv_obj_has_flag(par, LV_OBJ_FLAG_SCROLLABLE) && !lv_obj_has_flag(par, LV_OBJ_FLAG_OVERFLOW_VISIBLE) &&
                 (c.x1 < pc.x1 - 1 || c.x2 > pc.x2 + 1 || c.y1 < pc.y1 - 1 || c.y2 > pc.y2 + 1))
            audit_fail(o, &c, "clipped by its parent");
    }
    if (lv_obj_check_type(o, &lv_label_class)) audit_text(o);
    if (lv_obj_check_type(o, &lv_dropdownlist_class) || lv_obj_check_type(o, &lv_roller_class)) {
        int line = lv_font_get_line_height(lv_obj_get_style_text_font(o, 0)) + lv_obj_get_style_text_line_space(o, 0);
        if (line < TARGET) audit_fail(o, &c, "list rows too close");
    }
    if (lv_obj_check_type(o, &lv_dropdownlist_class)) {
    } else if (interactive(o)) {
        int e = o->spec_attr ? o->spec_attr->ext_click_pad : 0;
        lv_area_t a = {c.x1 - e, c.y1 - e, c.x2 + e, c.y2 + e}, v;
        lv_obj_t *sc = scroller_of(o);
        int ok = 1;
        for (lv_obj_t *p = par; p && p != sc && ok; p = lv_obj_get_parent(p)) ok = lv_area_intersect(&a, &a, &p->coords);
        if (!ok || lv_area_get_width(&a) < TARGET || lv_area_get_height(&a) < TARGET) audit_fail(o, ok ? &a : &c, "touch target < 72 px");
        v = a;
        if (!lv_obj_area_is_visible(o, &v)) v.x2 = v.x1 - 1;
        if (aud_cnt < AUD_MAX) { aud[aud_cnt].o = o; aud[aud_cnt].scroller = sc; aud[aud_cnt].hit = a; aud[aud_cnt++].vis = v; }
    }
    for (uint32_t i = 0; i < lv_obj_get_child_count(o); i++) audit_walk(lv_obj_get_child(o, (int32_t)i));
}

static int is_ancestor(lv_obj_t *a, lv_obj_t *o) {
    for (o = lv_obj_get_parent(o); o; o = lv_obj_get_parent(o)) if (o == a) return 1;
    return 0;
}

static lv_obj_t *shown(lv_obj_t *o, const lv_obj_class_t *cls) {   /* a visible child (of a class) */
    for (uint32_t i = 0; i < lv_obj_get_child_count(o); i++) {
        lv_obj_t *c = lv_obj_get_child(o, (int32_t)i);
        if (!lv_obj_has_flag(c, LV_OBJ_FLAG_HIDDEN) && (!cls || lv_obj_check_type(c, cls))) return c;
    }
    return NULL;
}

static void audit(void) {
    lv_refr_now(NULL);
    int bad0 = audit_bad;
    audit_n = aud_cnt = 0;
    lv_obj_t *dl = shown(lv_screen_active(), &lv_dropdownlist_class);   /* an open list sits on the screen */
    lv_obj_t *root = shown(lv_layer_top(), NULL) ? lv_layer_top() : dl ? dl : pnl_open ? pnl : lv_screen_active();
    audit_walk(root);
    for (int i = 0; i < aud_cnt; i++)
        for (int j = i + 1; j < aud_cnt; j++) {
            if (is_ancestor(aud[i].o, aud[j].o) || is_ancestor(aud[j].o, aud[i].o)) continue;
            int same = aud[i].scroller == aud[j].scroller;
            lv_area_t r;
            if (lv_area_intersect(&r, same ? &aud[i].hit : &aud[i].vis, same ? &aud[j].hit : &aud[j].vis)) {
                char w[80];
                snprintf(w, sizeof w, "touch target overlaps \"%.30s\"", obj_text(aud[j].o));
                audit_fail(aud[i].o, &r, w);
            }
        }
    fprintf(stderr, "audit: %d objects, %d targets, %d problems; text %d/%d/%d px lines\n", audit_n, aud_cnt,
            audit_bad - bad0, (int)lv_font_get_line_height(f_s), (int)lv_font_get_line_height(f_m),
            (int)lv_font_get_line_height(f_l));
}

/* a fatal signal: where (the log is all there is on the device), then the default action (exit code, core) */
static void on_crash(int sig, siginfo_t *si, void *ctx) {
    char b[160];
    unsigned long pc = 0, ra = 0;
#if defined(__mips__)
    const ucontext_t *u = ctx; pc = (unsigned long)u->uc_mcontext.pc; ra = (unsigned long)u->uc_mcontext.gregs[31];
#else
    (void)ctx;                                     /* host: ASAN says more */
#endif
    int n = snprintf(b, sizeof b, "rs2player: signal %d at pc %#lx ra %#lx addr %p\n", sig, pc, ra, si->si_addr);
    if (write(2, b, (size_t)n) < 0) {}
    signal(sig, SIG_DFL);
    raise(sig);
}

int main(int argc, char **argv) {
    struct sigaction sa = {.sa_sigaction = on_crash, .sa_flags = SA_SIGINFO | SA_RESETHAND};
    sigaction(SIGSEGV, &sa, NULL); sigaction(SIGBUS, &sa, NULL); sigaction(SIGILL, &sa, NULL); sigaction(SIGFPE, &sa, NULL);
    const char *sink = NULL, *scriptp = NULL;
    int headless = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--decode") && i + 2 < argc) return eng_decode_file(argv[i + 1], argv[i + 2]);
        if (!strcmp(argv[i], "--libscan") && i + 2 < argc) return lib_cli(argv[i + 1], argv[i + 2]);   /* tests */
        if (!strcmp(argv[i], "--tap") && i + 2 < argc) {        /* bring-up: inject a tap into the touch device */
            input_open();
            if (touchfd < 0) return 1;
            int fd = open(getenv("RS2_TOUCH") ? getenv("RS2_TOUCH") : "/dev/input/event4", O_WRONLY);
            /* the kernel defuzzes ABS values (drops ones near the last), so jump away first: readers then always see X and Y */
            int x = atoi(argv[i + 1]), y = atoi(argv[i + 2]);
            struct input_event ev[] = {{.type = EV_ABS, .code = ABS_MT_POSITION_X, .value = x < 240 ? x + 100 : x - 100},
                                       {.type = EV_ABS, .code = ABS_MT_POSITION_Y, .value = y < 400 ? y + 100 : y - 100},
                                       {.type = EV_ABS, .code = ABS_MT_TRACKING_ID, .value = 1},
                                       {.type = EV_ABS, .code = ABS_MT_POSITION_X, .value = x},
                                       {.type = EV_ABS, .code = ABS_MT_POSITION_Y, .value = y},
                                       {.type = EV_KEY, .code = BTN_TOUCH, .value = 1}, {.type = EV_SYN},
                                       {.type = EV_ABS, .code = ABS_MT_TRACKING_ID, .value = -1},
                                       {.type = EV_KEY, .code = BTN_TOUCH, .value = 0}, {.type = EV_SYN}};
            if (fd < 0 || write(fd, ev, 7 * sizeof *ev) < 0) return 1;
            usleep(150000);
            return write(fd, ev + 7, 3 * sizeof *ev) < 0;
        }
        if (!strcmp(argv[i], "--fbshot") && i + 1 < argc) {   /* bring-up: dump the page on screen (fb read() can't) */
            if (fb_open()) return 1;
            FILE *o = fopen(argv[i + 1], "wb");
            if (!o) return 1;
            fwrite(fbmem + (size_t)vi.yoffset * fi.line_length, fi.line_length, vi.yres, o);
            fclose(o);
            printf("%ux%u %ubpp line %u yoffset %u smem %u\n", vi.xres, vi.yres, vi.bits_per_pixel, fi.line_length,
                   vi.yoffset, fi.smem_len);
            return 0;
        }
        if (!strcmp(argv[i], "--cover") && i + 3 < argc) {      /* tests: SRC SIZE OUT -> raw RGB565, exit 2 = no art */
            int n = atoi(argv[i + 2]);
            struct stat sb;
            uint16_t *px = cover_load(argv[i + 1], !stat(argv[i + 1], &sb) && S_ISDIR(sb.st_mode), n);
            FILE *o = px ? fopen(argv[i + 3], "wb") : NULL;
            if (o) { fwrite(px, 2, (size_t)n * n, o); fclose(o); }
            int rc = px ? 0 : 2;
            free(px);
            return rc;
        }
        if (!strcmp(argv[i], "--pick") && i + 4 < argc) {       /* tests: MODE N I MANUAL -> 200 picks, seed 1 */
            unsigned sd = 1;
            for (int k = 0; k < 200; k++) printf("%d\n", eng_pick(atoi(argv[i + 1]), atoi(argv[i + 2]), atoi(argv[i + 3]), atoi(argv[i + 4]), &sd));
            return 0;
        }
        if (!strcmp(argv[i], "--mseb") && i + 4 < argc)
            return eng_mseb_file(argv[i + 1], (unsigned)atoi(argv[i + 2]), argv[i + 3], argv[i + 4]);
        if (!strcmp(argv[i], "--headless") && i + 1 < argc) { headless = 1; sscanf(argv[++i], "%dx%d", &W, &H); }
        else if (!strcmp(argv[i], "--script") && i + 1 < argc) scriptp = argv[++i];
        else if (!strcmp(argv[i], "--shots") && i + 1 < argc) snprintf(shots, sizeof shots, "%s", argv[++i]);
        else if (!strcmp(argv[i], "--sink") && i + 1 < argc) sink = argv[++i];
        else if (!strcmp(argv[i], "--version")) { puts(VERSION); return 0; }
        else { fprintf(stderr, "usage: rs2player [--decode IN OUT | --headless WxH --script F --shots DIR --sink file:P]\n"); return 64; }
    }
    if (!headless && fb_open()) { fprintf(stderr, "rs2player: no usable framebuffer: %s\n", strerror(errno)); return 1; }
    if (headless) headmem = calloc((size_t)W * H, 4);
    if (headless && getenv("RS2_565")) head565 = calloc((size_t)W * H, 2);
    if (scriptp && !(script = fopen(scriptp, "r"))) { perror(scriptp); return 1; }

    hw_init();
    hw_board(0);                                   /* as stock: no port until something plays */
    state_set("usbdac", 0);        /* ponytail: USB DAC never survives a restart - adb (the bring-up link) comes back */
    eng_start(sink);
    lv_init();
    lv_tick_set_cb(now_ms);
    lv_display_t *disp = lv_display_create(W, H);
    native565 = headless ? getenv("RS2_565") != NULL
                         : vi.bits_per_pixel == 16 && vi.red.offset == 11 && vi.green.offset == 5 && vi.blue.offset == 0;
    lv_display_set_color_format(disp, native565 ? LV_COLOR_FORMAT_RGB565 : LV_COLOR_FORMAT_XRGB8888);
    size_t bufsz = (size_t)W * (H / 8) * (native565 ? 2 : 4);   /* larger: no faster on the device (measured) */
    lv_display_set_buffers(disp, malloc(bufsz), malloc(bufsz), bufsz, LV_DISPLAY_RENDER_MODE_PARTIAL);
    lv_display_set_flush_cb(disp, flush_cb);
    lv_display_add_event_cb(disp, pf_cb, LV_EVENT_REFR_START, NULL);
    lv_display_add_event_cb(disp, pf_cb, LV_EVENT_RENDER_START, NULL);
    lv_display_add_event_cb(disp, pf_cb, LV_EVENT_REFR_READY, NULL);
    lv_display_add_event_cb(disp, pf_cb, LV_EVENT_INVALIDATE_AREA, NULL);
    f_s = font_chain(0, text_px[0][0], &lv_font_montserrat_16, 0);
    f_m = font_chain(1, text_px[0][1], &lv_font_montserrat_20, 0);
    f_l = font_chain(2, text_px[0][2], &lv_font_montserrat_28, 1);
    theme = state_get("theme", 0) & 1;
    rot180 = state_get("rotation", 0) == 1;
    lv_theme_t *th = lv_theme_default_init(disp, lv_color_hex(C_ACCENT), lv_color_hex(C_RAIL), !theme, f_m);
    static lv_theme_t glass_th;
    glass_th = *th;
    lv_theme_set_parent(&glass_th, th);
    lv_theme_set_apply_cb(&glass_th, th_apply);
    styles_init();
    text_size_apply(state_get("text_size", 0));
    lang_load(state_get("lang", LANG_EN));
    lv_display_set_theme(disp, &glass_th);
    if (!headless) input_open();
    lv_indev_t *ind = lv_indev_create();
    lv_indev_set_type(ind, LV_INDEV_TYPE_POINTER);
    lv_indev_set_read_cb(ind, touch_read);
    lv_timer_set_period(lv_indev_get_read_timer(ind), 10);   /* default 33 ms makes taps feel late */

    /* restore settings; first run caps the volume at 30 % (stock may have left it high) */
    vol = hw_vol_get();
    int sv = state_get("volume", -1), vb = state_get("vol_boot", 0);
    if (sv >= 0) vol = sv; else if (vol > 30 || vol <= 0) vol = 20;   /* first run: stock's default_vol (headset 20) */
    if (vb > 0 && vb <= 5) vol = vb * 10;                              /* Play > Power-on volume: fixed */
    if (state_get("gain", -1) >= 0) hw_enum_set(CTL_GAIN, state_get("gain", 0));
    if (state_get("port", -1) >= 0) hw_enum_set(CTL_PORT, state_get("port", 0));
    else if (hw_enum_count(CTL_PORT) > 0 && hw_enum_get(CTL_PORT) < 0) hw_enum_set(CTL_PORT, 0);   /* no port: headphone */
    vol_region_check();
    warn_armed = state_get("vol_lock", 1);                            /* stock: 114 = 117 at boot */
    if (vol > vol_cap()) vol = vol_cap();                              /* also clamps levels saved before the cap */
    if (vol >= 0) hw_vol_set(vol);
    if (state_get("filter", -1) >= 0) hw_filter_set(state_get("filter", 0));
    if (state_get("nos", -1) >= 0) hw_nos_set(state_get("nos", 0));
    if (state_get("brightness", -1) >= 0) hw_backlight_set(state_get("brightness", 60));
    eng_set_output(state_get("device", OUT_ANALOG));
    eq_apply();
    ms_apply();
    settings_apply();
    last_input = now_ms();
    libwait_t0 = now_ms();
    cover_roots(music_roots());                    /* card folders cache their covers on the card */
    lib_init(music_roots(), lib_cache());          /* last scan's tags: the categories work at once */
    pl_load(&favs, "/data/rs2fav.tsv", 0);
    pl_load(&played, "/data/rs2played.tsv", 1);
    cards_sig_now(cards_sig, sizeof cards_sig);   /* cards as /etc/sdboot/start left them */
    build_ui();
    resume_load();
    flash_failed_check();
    for (int k = 1; k < NLT; k++) if (lib_tab_on(k)) { lib_scan_start(music_roots(), lib_cache()); break; }

    while (quit_code < 0) {
        if (!headless) keys_poll();
        script_step();
        power_tick();
        vol_dose_tick();
        uint64_t t0 = us_now();
        uint32_t d = lv_timer_handler();
        idle_ms = d;
        uint64_t took = us_now() - t0;                 /* a pass over 30 ms: input waited (taps, list builds) */
        if (took > 30000 && getenv("RS2_PERF_FRAMES")) fprintf(stderr, "stall %.1f ms\n", took / 1000.0);
        if (headless) { usleep((d > 20 ? 20 : d) * 1000); continue; }   /* tests: the script clock as before */
        /* device: sleep until the next timer or an input event. Screen on: at most 20 ms (as before); screen off:
           only app timers run (200 ms tick), so the loop wakes ~5/s instead of >= 50/s. */
        struct pollfd pf[9];
        int np = 0;
        for (int i = 0; i < nkey && np < 8; i++) pf[np++] = (struct pollfd){.fd = keyfd[i], .events = POLLIN};
        if (touchfd >= 0 && !screen_off) pf[np++] = (struct pollfd){.fd = touchfd, .events = POLLIN};
        uint32_t cap = screen_off ? 1000 : 20;
        poll(pf, np, (int)(d > cap ? cap : d));
    }
    ud_off_now();
    resume_now();
    if (audit_bad && !quit_code) quit_code = 5;
    return quit_code;
}
