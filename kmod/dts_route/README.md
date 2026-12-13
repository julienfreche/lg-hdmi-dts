# dts_route: DTS-HD MA, DTS:X and DTS from HDMI to eARC on the LG C1

A kernel module for the **LG OLED C1, firmware 03.53.45** (webOS 6, kernel `4.4.84-229.kcl4tv.6`). It passes DTS from an
HDMI source (a Kodi box, a player) unchanged to an eARC receiver:
- **DTS-HD MA and DTS:X** as raw HBR bursts, through the TV's own TrueHD bypass path;
- **plain DTS** as the 48 kHz bitstream, labelled compressed.

It picks the route for each stream by itself. It works together with
[lg-hdmi-dts](https://github.com/Mokto/lg-hdmi-dts), whose EDID and audio-service patches stay in use, and replaces
the kmsg watcher for DTS.

> This directory is a separate program, licensed **GPL-2.0-only** (its own LICENSE and NOTICE; it derives from
> earc_route), unlike the rest of lg-hdmi-dts (GPL-3.0); `tv/patches_only.py` is GPL-3.0-or-later. Commands below
> run from this directory.

> **Status: experimental, TV-tested.** On a C1 (OLED55C1PUB, 03.53.45) with one eARC receiver that decodes DTS-HD
> (2026-12-08, in the per-stream mode): DTS-HD MA 5.1 and DTS:X 7.1 passed as HBR and played losslessly (27 DTS-HD
> starts, no worker abort or error); plain DTS played with the compressed label; Dolby (TrueHD Atmos, DD+, AC-3) and
> PCM were untouched. Other receivers are untested. Any other firmware is refused at load time. The module patches the
> running kernel; a reboot always removes it. Use at your own risk.

## Requirements

- LG OLED C1, firmware **03.53.45** exactly (`insmod … dry=1` tells you, and writes nothing).
- Root (webOS Homebrew) and [lg-hdmi-dts](https://github.com/Mokto/lg-hdmi-dts) installed, with your receiver advertising
  DTS and DTS-HD (`lg-hdmi-dts.py status` shows `hdmi1_dts=True hdmi1_dtshd=True`).
- The source sends DTS / DTS-HD as passthrough (e.g. Kodi: DTS and DTS-HD passthrough on). The source is on HDMI 1
  (`port=3`; set `port` for another input).
- Neither `earc_hold.ko` nor `earc_route.ko` loaded: they use the same sites, and dts_route refuses to load next to them.

## Install and use

On a Mac or Linux machine with clang: `make -C kmod` (or `sh kmod/build.sh --no-check`; the output goes to `build/`).
Then copy to the TV:

```sh
ssh root@TV mkdir -p /tmp/dts_route/tv
scp -O build/dts_route.ko root@TV:/tmp/dts_route/
scp -O tv/dts_route_tv.sh tv/dts_route_boot.sh tv/patches_only.py root@TV:/tmp/dts_route/tv/
```

On the TV (H = `sh /tmp/dts_route/tv/dts_route_tv.sh`):

| Step | Command | What it does |
|---|---|---|
| once | `H prep`, then `reboot`, then copy again (`/tmp` is RAM) | lg-hdmi-dts's service off and its boot start disabled, so its watcher does not run |
| each boot (manual) | `H start` | lg-hdmi-dts's patches **without** its watcher (a transient unit), then `insmod dts_route.ko dry=1` (checks only), then `insmod` (armed, `enabled=0`) |
| | `H on` | `enabled=1`: DTS-HD and plain DTS, chosen per stream |
| | `H status` | parameters, `route` (0 none, 1 DTS-HD, 2 core), start counters, the last dmesg lines |
| | `H on hd` | DTS-HD only (plain DTS is left alone) |
| | `H off` | `enabled=0`: every hook passes through |
| at every boot | `H boot install`, then `reboot` | copies the module and `tv/` to `/var/lib/webosbrew/dts_route` and adds the Homebrew hook `init.d/36-dts-route`, which runs `tv/dts_route_boot.sh` at each boot (below) |
| | `H boot off` / `H boot on` / `H boot status` | stop / allow the boot start (file `disabled`), show the crash guard and the boot log |
| back to stock | `H undo`, then `reboot` | boot hook removed, lg-hdmi-dts re-enabled; the module is gone after the reboot (it cannot be unloaded) |

`tv/dts_route_boot.sh` does what `start` + `on` do, with a crash guard: before arming the hooks and before enabling the
route it marks the stage as pending; two boots in a row that do not get past a stage write `disabled` and the TV boots
stock from then on. A stage that fails cleanly (dry run refused, `earc_hold` loaded) disables at once. It also sets
the defaults that were tested on the TV (overridable from the environment): `fp_hold_ms=150 fp_all=1 fp_pcm=1 rec=2`.
Log: `/var/lib/webosbrew/dts_route/boot.log`.

## What it does

Seven BRK hooks, all inert unless `enabled=1` (details and evidence: [docs/DESIGN.md](docs/DESIGN.md)):

| Hook | Site | Action |
|---|---|---|
| A1 | `decoder_hdmi_audiomode_get+0x40` | HDMI type 202 @ 192 kHz → 0x3f8 (UNKNOWN_MAT): userspace runs the stock TrueHD/HBR flow; type 4 @ 48 kHz → PCM; a short "lead" after PCM to get past lg-hdmi-dts's ahdmi deferral |
| A2 | `decoder_config+0x638` | the same on the decoder's own reading (DSP gets the raw HBR mode) |
| B1 | `sndout_earc_output_type+0` | DTS-HD: libumi's `ct 1 mo 1` (PCM, mixing) becomes `ct 6 mo 0`, so the bypass stays; core: ct 1 → 2 |
| C1 | `MIXED_IP_AUDIO_SetEarcOutputFormat+0` | core: eARC label compressed (CS 06) |
| E1 | `AUDIO_SetIecOutEncodedType+0` | experiment, off by default |
| F1 | `HDMI21_HAL_Rx_Check_CSDIrq+0x160` | the HDMI receiver's burst-detector reading in its IRQ handler: held through a fake IEC 61937 preamble (`fp_*`) |
| F2 | `HDMI21_HAL_Rx_Get_AudioType+0xa4` | the same reading in the driver's 30 ms poll, for both detectors (TOP and audio path) |

A kernel thread sends lg-hdmi-dts's two DSP commands (HDMI_IN unblock, INCTRL start) through the `/proc/aaudio` cmd
files at each DTS-HD start, and (with `rec`) restarts the TV's input stage when a DTS-HD route stalled. TrueHD,
Dolby Digital (+), MAT and PCM are never translated.

**Fake preambles (F1 / F2).** The C1's HDMI receiver takes the IEC 61937 sync words `F872 4E1F` anywhere in the
stream as the start of a new burst, without checking Pd, the burst period or a zero prefix. Audio data can contain
that pattern: in DTS-HD it cuts the sound for ~0.75 s (the driver mutes and re-qualifies), in AC-3 / DTS core every
such match does, and in PCM a match followed by a valid Pc can switch the input to "compressed" until the next match.
`fp_all` holds the last good reading of a compressed format through a short change (`fp_hold_ms`), `fp_pcm` ignores
the detector while the source's channel status says linear PCM. Details: [docs/DESIGN.md](docs/DESIGN.md) section 8.

**Stalled route (R).** If the source stops the HBR stream without a format change (Kodi closing its sink after a long
pause, or "keep audio device alive: Always" during a pause), the TV's input stage stops and does not restart when the
same format comes back: no sound until stop. `rec=2` restarts it as soon as data is back. Section 9.

## Parameters (`/sys/module/dts_route/parameters/`)

| rw | default | |
|---|---|---|
| `enabled` | 0 | runtime switch |
| `core` / `es_label` | 1 / 1 | plain DTS route / its compressed label (`on hd` sets both to 0) |
| `port` | 3 | HAL HDMI port (3 = HDMI 1) |
| `hra` | 0 | also route DTS-HD HRA (203); untested |
| `hd_lead_ms` | 450 | the lead after PCM (0 = off) |
| `b1_mo0` / `b1_hd_ct` | 1 / 6 | B1's DTS-HD rewrite |
| `fresh_ms` | 2000 | B1 / C1 act only this long after the newest DTS reading |
| `core_lead_ms` | 450 | the same lead for plain DTS after PCM (0 = off) |
| `fp_hold_ms` | 0 (boot: 150) | F1 / F2 hold time; 150 covers a MAT burst period |
| `fp_all` | 0 (boot: 1) | hold for every compressed format, with or without the DTS route (0 = DTS-HD route only) |
| `fp_pcm` | 0 (boot: 1) | ignore the burst detector while channel status says linear PCM |
| `rec` | 0 (boot: 2) | stalled DTS-HD route: 1 log only, 2 restart the input stage, 3 also bounce the route |
| `rec_ms` / `rec_bounce_ms` / `rec_max` | 500 / 500 / 5 | stall time before acting / bounce length / actions in a row before giving up |
| `hd_mask_ms` / `hd_hold_ms` / `e1_type` | 0 / 0 / 0 | experiments; keep 0 |
| `hold` | 0 | for an external Dolby-start helper: ignore libumi's st 2 / ct 1 writes (works with `enabled=0`) |
| `hz` / `debug` | 192000 / 1 | INCTRL rate; 0 quiet, 1 transitions, 2 every translated reading |

Read-only: `armed`, `worker`, `route`, `hd_starts`, `core_starts`, `hd_active`, `core_active`, `last_type`, `last_fs`,
and counters (`translations`, `b1_rewrites`, `c1_rewrites`, `leads`, `unblocks`, `starts`, `w_*`, `stale_drops`,
`b1_stale`, `fp_*`, `f1_hits`, `f2_hits`, `rec_*`, …). dmesg prefix `dts_route:`.

## Safety

- Every function is found by name and must have the measured size and instruction shape; every hooked word must be
  the stock word at the pinned address. Any mismatch refuses the load and says why in dmesg.
- `dry=1` runs every check, writes nothing and fails the load on purpose (`insmod: … Resource temporarily unavailable`
  is the expected result).
- No `rmmod` (break hooks on this kernel are not RCU-safe and the resume slots live in module text). Off =
  `enabled=0`; removal = reboot. A partial patch leaves the module loaded and inert (`armed=2`).

## Build and test (desk)

```sh
sh kmod/build.sh --no-check        # build/dts_route.ko (clang, no kernel tree)
python3 -m unittest discover test  # route-state host test: the module's own functions, compiled with stubs
sh kmod/build.sh                   # + offline checks into build/verify.txt; needs your own captures (below)
```

The offline checks compare the module against your own C1 03.53.45 captures in `$LGDTS` (default `~/.cache/lg-c1-dts`):
`kdump/kallsyms.txt` (live `/proc/kallsyms`), `kdump/aud_a60000.bin` (kernel text from `0xffffffc000a60000`),
`kdump/rx_7c0000.bin` (the HDMI receiver driver, `0xffffffc0007c0000..0x812000`: on the TV,
`dd if=/dev/mem bs=4096 skip=1984 count=82`) and `stockko/btmtk_usb.ko`. These are LG's files and are not distributed here. They check: vermagic, module struct layout,
relocation types, that every import is exported, function sizes and shapes, and the hook words.

## Credits and licence

GPL-2.0-only (LICENSE). The BRK / shape machinery follows [Mokto/earc_route](https://github.com/Mokto/earc_route); the DSP
commands are those of [Mokto/lg-hdmi-dts](https://github.com/Mokto/lg-hdmi-dts)'s watcher;
[dts_restore_plus](https://github.com/josippapez/dts_restore_plus) and Glasshouse came before both. Details in NOTICE.
Not affiliated with LG Electronics or DTS, Inc.
