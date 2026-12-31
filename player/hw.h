/* rs2player hardware: ALSA mixer (gain, output port, volume), Darwin sysfs (filter, NOS), backlight, battery, state.
 * All paths are prefixed by $RS2_SYSROOT (tests); mixer card $RS2_MIXER_CARD (default 0, -1 = none). */
#pragma once
#include <stdio.h>

#define CTL_PORT "Output Port Switch"
#define CTL_GAIN "Gain Mode"

void hw_init(void);
int  hw_enum_count(const char *ctl);               /* -1 if the control does not exist */
const char *hw_enum_name(const char *ctl, int i);
int  hw_enum_get(const char *ctl);
int  hw_enum_set(const char *ctl, int i);
void hw_board(int on);                            /* analog board power: the chosen port, or "none" */
int  hw_board_on(void);
int  hw_port_set(void);                           /* an output port is chosen (not "nothing plugged") */
void hw_dop_set(int on);                          /* "DOP_EN" */
int  hw_vol_get(void);                             /* 0..100, -1 if no volume control */
int  hw_vol_set(int pct);

int  hw_filter_count(void);
const char *hw_filter_title(int i);
int  hw_filter_current(void);                      /* index matching sysfs filter_path, -1 unknown */
int  hw_filter_set(int i);
int  hw_nos_get(void);
int  hw_nos_set(int on);

int  hw_backlight_get(void);                       /* 0..100 */
void hw_backlight_set(int pct);
int  hw_battery(void);                             /* %, -1 unknown */
int  hw_tid(void);                                 /* the calling thread's kernel id */
int  hw_thread_gone(int tid, const char *who);     /* 1: that thread of ours was ended by the kernel (logged, once) */
/* threads the kernel ended: their open files stay open (cards held) */
int  hw_threads_lost(void);
void hw_klog(FILE *f);                             /* the kernel's log (dmesg) into f */

int  state_get(const char *key, int def);          /* /data/rs2player.state, key=int */
void state_reset(void);                             /* forget every key, remove the file */
void state_set(const char *key, int val);
int  conf_get(const char *key, int def);           /* /data/rs2player.conf, user overrides */
const char *hw_path(const char *p);                /* RS2_SYSROOT + p */
int  hw_read(const char *p, char *buf, int n);     /* first line, -1 if the file is absent */
int  hw_read_abs(const char *path, char *buf, int n);   /* the same, path not under $RS2_SYSROOT */
int  hw_read_int(const char *p, int def);
int  hw_write(const char *p, const char *s);       /* 0 ok */
int  hw_ctl_set(const char *name, int num, int den);   /* INTEGER mixer control at num/den of its range, -1 if absent */
