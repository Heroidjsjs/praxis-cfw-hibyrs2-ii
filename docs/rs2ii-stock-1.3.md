# Stock 1.3 vs 1.2 (2026-12-18)

The 1.3 update is kept at `stock/rs2ii-1.3.upt` (ddf1362b…) and unpacked to `out/stock-1.3`:

| Part | 1.3 md5 | 1.2 baseline md5 |
|---|---|---|
| xImage | 43fb80ea… | aa595e9f… |
| rootfs | f6152551… | c264eb9f… |
| hiby_player | 408f1b94… | 39454db2… |

The CFW still builds on 1.2 (CLAUDE.md step 5 not done yet).

Addresses in `hiby_player` 1.3:
- Text: VA = file offset + 0x400000.
- Data: VA = file offset + 0x410000. The data LOAD segment is at VA 0x909100, file offset 0x4f9100.

Scratch work: `out/re13` (player) and `out/re13k` (kernel and modules).

## Shipped in the resources but not used by the RS2 II's player
1.3 ships a shared string and layout pack, so these appear in `usr/resource` with no code behind them on this model:

| Item | Resource | Why it does nothing |
|---|---|---|
| Folder playback | `set_functions.json` `{"folder_play":1}`, `play_settings.ini` `folder_play`, listview icon | The Play-settings builder @0x507940 calls @0x506bc0, which strcmps each entry with "folder_play" (string @0x827874) and drops it. The name→id table @0x947ea4 has no folder_play. |
| Remember folder paths | `folder_path_memory` and `folder_path_tf1/tf2/otg` in the settings schema (@0x82af38) | The setter @0x42e1d0 stores the value, but nothing reads ids 154–157. |
| Level meter / VU | `music.ini` `level_meter_title`, `visual_level.png`, `visual_vu.png` | Not referenced by the binary or by any layout. `volume_meter` exists in both versions but `set_functions` doesn't enable it. |
| Slide power menu | `dialog/power_menu.dlg`, `power_menu` / `slide_*` strings, pull-down tile | The name maps to a pull-down id (@0x4f2280). The default pull-down table @0x8264f8 doesn't list it, and the dialog's views are never referenced. The CFW's knob-hold power menu covers it. |
| Pull-down with volume | `hiby_pull_down_menu_volume.view` | The view name is never loaded. |
| Scan progress, song limit, paths too long | `update.ini` `scan_*` / `update_*` | None of the keys are in the binary. |
| `sd1_upgrade_no_file`, `ota_is_trial_only` | `exception.ini` / `developer_options.ini` | sd1 is not in the binary. Trial-only is online OTA. |

## Changed in the player

| Item | 1.3 evidence | CFW |
|---|---|---|
| Settings file rewritten as `/data/user.json` (.bak, schema with min/max @0x829750, "writes protected" after a bad load @0x42aaf8) | Writes go to `%s.tmp.XXXXXX`, then fsync, rename, and an fsync of the parent dir (@0x515fe0 / @0x515d40). Toast `settings_save_failed` @0x465080. | Not needed. `/data` is `/usr/data`, ubifs mounted **`sync`** (device, 2026-12-18: `/proc/mounts`), so every write is already synchronous (about 10 ms for a 300-byte file, with or without fsync). The CFW already saves through a tmp file and a rename. |
| Shuffle order kept across a reboot: `/usr/data/shuffle_order.bin` (load @0x43cfa0, save @0x439020, "Cannot load shuffle order") | | ✓ player 9f868220: `/data/rs2player.shuffle` (queue folder, count, order), written when the engine makes a new order, restored on resume when it is an order of that queue. Test test_shuffle_order_kept_across_restart (6 mutants). |
| FN lock feedback: `fn_key_locked` / `fn_key_unlocked` toast for 2 s (@0x464ba0); `fn_key_disable_first` (@0x460d20) | Stock reads FN as a **level** with EVIOCGKEY, code 464. 1.2 hard-coded event0 (@0x476940); 1.3 finds the device by name (@0x47b4c0). | ◐ The CFW toggles on each press and shows LOCKED in the status bar. Whether FN latches on the RS2 II is still to check on the device (it read level 0, 2026-12-18). |
| Boot guard: `/tmp/hiby-player-startup.lock`, `/data/hiby-player-upgrade-startup` counts bad starts after an upgrade and then asks for a factory reset | @0x4973e0–0x497ae8 | n/a: the CFW has its own boot fallback. |
| Music DB: `synchronous=FULL`, transactions, `.corrupt` handling. Cover cache moved to `cover_pixels_v1.db`. | | n/a: the CFW keeps its own TSV library and cover files. |
| USB: CDP vs charger told apart, a suspended link still counts as a computer (@0x496320) | | ✓ already (`charge_tick`). |
| Volume: `config.json` default/lock/warn values roughly doubled, `LO_VOLUME_INDEX` 50→100, new curve and `ANALOG_VOLUME_TRIM_DB10`. The NJU72315 tables grew from 51 to 53 steps (max index 52). | | **Recorded only**: owner's no-touch area. Before the CFW moves to the 1.3 modules, re-check the CFW's 0..50 ceiling against them. |
| ES9069 THD C2/C3 tuning strings | | Recorded only (DAC area). |

## Kernel, modules and scripts (`out/re13k`)
- **Kernel:** #117 (Oct 12) → #171 (Dec 1), both 4.4.94+, same DTB. Changes:
  - TCPM / FUSB302 USB-PD rework.
  - Android gadget and configfs UDC changes.
  - MIPS FPU context fixes.
  - `exfat_find_dir_entry` / `mount_exfat` changed.
  - Unchanged: `putname` / `filename_lookup` / `vfs_fstatat` and the MMC core. Neither the kernel BUG nor the warm-reboot misread is addressed.
- **soc_msc.ko:** only a new `dev_err` on CRC / timeout IRQ flags (`cmd%d state%d iflg%08X…`). No change to card init, retries or `present`, so keep the CFW's PC27 card power cut.
- **cw2015.sh:** a new battery profile (53 of 64 bytes changed). Expect one re-learn of the percentage after the first boot.
  Taken by the CFW (image 4e371994): `cw2015.ko` is 1.2's byte for byte (md5 1bc60da8…), so only the `fuel_gauge`
  string is swapped into 1.2's `cw2015.sh` (`build.sh STOCK_UPT GAUGE_UPT`, `mkupt.py --gauge`), read from the
  owner's 1.3 `.upt` at build time. Everything else stays 1.2.
- **axp2101.ko:** USB insert and remove are now IRQ-driven, with suspend work.
- **soc_i2c.ko:** waits for SMB disable and prints more on timeouts.
- **sa_sound_switch.ko:** new 6.35 mm notifier exports with no user.
- **fusb302b_add.ko:** its platdata grew, so it pairs with the 1.3 kernel. Move kernel and rootfs together.
- **Scripts:**
  - `S39_recovery`: loops `sync; reboot -f` after a factory reset.
  - `S440adb`: the serial is the efuse chip ID.
  - `bootmode.sh`: a Fastboot case whose tool is not shipped.
  - `uac_device_config.sh`: V3AII only.
  - `sau.sh` now loads earlier.
- **Rebase to 1.3** (step 5): vermagic is the same and the mkupt anchors still match.
  - The MSEB seed table moved to VA **0x808194**; the old 0x7f2a10 is code in 1.3.
  - Tests to update: the seed VA and the kernel md5 (test_player.py).
  - Needs a device check of USB DAC, USB drive, Type-C and charging, since TCPM, the gadget and axp2101 all changed.
