# HiBy RS2 II — Phase C: shortcut menu and native DSD over USB (2026-11-08)

Player f3b0a3f6 (lang cf52137f), not installed. sdboot-usbdac dfb2b773 (needs the next image flash).

### Shortcut menu type (setting 111)
- Stock `pull_menu_type` (field 1848, default 0 = Drop down, 1 = Pull up; list handler @0x4eb040, gesture @0x44c004 reads it with fields 572/576 = top / bottom menu). Strings `pull_down` / `pull_up` in sys_set.ini.
- CFW: System > "Shortcut menu" Drop down / Pull up (state `pull_menu`). Pull up: swipe up on the nav bar opens the panel from the bottom (handle at the top, content at the thumb), swipe down closes; the status-bar pull-down is off. A tap on the status bar opens it either way (a tap = under 30 px of movement).
- LVGL detail: a gesture goes to the first ancestor without GESTURE_BUBBLE; the nav bar clears it. The nav bar is a screen-edge zone (USER_1) like the top bar.
- Tests: open/close per mode, the other edge does nothing, the setting stores 1; 6 mutations killed.

### USB mode tile: not in stock
- Function list for RS2 / RS2II (@0x4eb4d4): off_bklight, nos, MSEB, output, gain, usb_mode, balance, fade, gapless_play, digital_filter, sleep_switch. But the panel builder @0x4e8fe0 skips any entry where @0x4e8f00 (strcmp "usb_mode") matches, on every model, and the saved-list loader @0x4eab70 replaces it. Nothing to build.

### Native DSD from a USB host
- Kernel f_uac_sa: `dsd_native_enable` store @0x8036cf34 ("on" → 1, else 0) into a global at 0x807a3cfc, default 1. Read at bind (@0x8036d804: picks the descriptor set) and at set_alt (@0x8036e3b0: alt limit 4 vs 3). The node exists only while a uac_sa function instance exists (created by `mkdir functions/uac_sa.a`); gadget max rate "32k~384khz".
- Stock writes it from ot_devices "analog" DSDMode (1 → "on", @0x731e80 via @0x739eb4); AnalogDsdNative "dop".
- Stock stream thread, format 2 (@0x731050 → @0x731458 "dsd native enable"): bit rate = rate × 32; per frame bytes L b0..b3, R b4..b7 in time order, interleaved per byte (@0x7313cc) for its output layer, which sends DoP to the analog DAC.
- Old CFW script wrote "off" after `start` (after bind): native descriptors with alt 4 refused. Now the script leaves the kernel default (on).
- CFW engine: format 2 → DoP at 2 × host rate, two DoP frames per host frame (L = 0x05|b0|b1, then 0xFA|b2|b3; same for R). Frames per read are even, so markers alternate across reads with no carried state. DSD64/128/256 = DoP 176.4/352.8/705.6 kHz. Status "USB DAC DSD64".
- Tests: native stream bit-exact vs a Python reference, open log `176400 dop`; script leaves the node alone. 6 + 2 mutations killed. Not tried with a host (the Mac sends DoP only).

### Checks
- Player 138 tests OK (2 skipped), cards 41 OK.

## Fix: card mounted late after a boot misread (player 71b40ecc, installed 2026-11-08)
- Seen on the DAP: TF1 misread at boot (SD032 30.6 MiB), so sdboot couldn't mount it; the player started at 3.8 s, re-identified the card at 5.1 s, and it mounted at 6.6 s.
- Bug 1: the rescan after the card came back used only the library on screen (empty: the card was out at start) as known tags, so it re-read every file's tags. Now `scan()` also takes the cache's entries for any present root the on-screen library has no tracks under.
- Bug 2: resume found no album (card out) and gave up. Now a failed resume is retried after each completed scan, while nothing is queued.
- Test `test_card_mounted_late_keeps_its_tags_and_resumes` (cached tags kept, saved track plays after the card arrives); 3 mutations killed. Player 139 tests OK.
