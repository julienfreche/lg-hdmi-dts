# dts_route design notes

LG OLED C1, firmware 03.53.45, kernel `4.4.84-229.kcl4tv.6` (aarch64). Everything here was read from a live kernel
dump of that firmware (disassembly, rodata strings) and from TV kernel logs. LG's files are not part of this repository.
**V** = verified (disassembly or a quoted log line); **I** = inferred.

Test runs named below (2026-12-05 to 2026-12-07, one C1 with an eARC receiver that reports the stream type it gets):
**s4** = a plain DTS start; **5b / 5c / 5d** = DTS-HD MA starts on 2026-12-05 that failed (section 5); **12-07** = the
first lossless MA / DTS:X run and the plain DTS failure that led to section 6.

## 1. Approach: translate low

The C1 has no DTS decoder and the stock firmware drops DTS from HDMI. lg-hdmi-dts makes the TV advertise DTS and
DTS-HD to the source (EDID) and, from a kmsg watcher, forces the HDMI type and sends DSP commands. dts_route does the
routing inside the kernel instead, synchronously with LG's own readers:

- The HDMI HAL reports DTS-HD as type **202** at 192 kHz. dts_route reports it to LG's two kernel readers as
  **0x3f8 (UNKNOWN_MAT)**. Userspace then reads AHDMI code 0x15 and runs its stock TrueHD/HBR flow: MAT decoder, HDMI_IN
  in raw HBR mode (DSP param 0x23), eARC output type 6, and the `eren1` bypass to the eARC IEC output. The raw DTS-HD
  bursts reach the receiver untouched.
- Plain DTS (type **4** at 48 kHz) is reported as **PCM (2)**: the PCM bypass, with the eARC channel status labelled
  compressed (CS 06) so the receiver decodes it as DTS.
- A worker adds the two DSP commands that TrueHD gets from its own MAT detection: the HDMI_IN drop-flag unblock and
  the INCTRL start.

The alternative, hooking the output path and fighting the stock AC-3 decoder that userspace opens for DTS, needed many
writes into LG state and was rejected.

## 2. Sites (V)

| Hook | Symbol + offset | VA | Stock word | Reads / writes |
|---|---|---|---|---|
| A1 | `decoder_hdmi_audiomode_get+0x40` | ffffffc000b46ef0 | `b9409fe1` (`ldr w1,[sp,#0x9c]`) | port x22, type `[sp+0x9c]`, Fs `[sp+0xa0]` (Hz) |
| A2 | `decoder_config+0x638` | ffffffc000b4b070 | `b94133e2` | port x28 (not `[sp+0x128]`: GetAudioInfo overwrites it), type `[sp+0x12c]`, Fs `[sp+0x130]` |
| B1 | `sndout_earc_output_type+0` | ffffffc000b53f50 | `d10203ff` | request at x1: st +0x48, ct +0x50, cn +0x58, sr +0x60, mo +0x68 |
| C1 | `MIXED_IP_AUDIO_SetEarcOutputFormat+0` | ffffffc000b5ff10 | `a9be7bfd` | w0 = eARC format (0 PCM, 1 ES) |
| E1 | `AUDIO_SetIecOutEncodedType+0` | ffffffc000b172c0 | `a9bd7bfd` | w0 output, w1 encoded type (off by default, section 5.5) |

Each function is found by kallsyms name and must have the measured size and shape (`kmod/sites.h`). Each hooked word
must be the stock word at the pinned address, or the load is refused. earc_route's five hooked functions are
shape-checked too, so a loaded earc_route or earc_hold makes dts_route refuse. Patching goes through
`aarch64_insn_patch_text`. There is no exit function (4.4's `brk_handler` walks hooks outside RCU and the resume slots
live in module text): off = `enabled=0`, removal = reboot.

## 3. Hooks and worker

| Hook | Condition | Action |
|---|---|---|
| A1 | port = `port`; 202 (203 with `hra=1`) @ 192000 | type := 0x3f8; DTS-HD route; wake W |
| A1 | `core=1`; 4 @ 48000 | type := 2; core route |
| A1 lead | last type reported on the port was PCM, no DTS-HD route yet, reading < `hd_lead_ms` after the NO_AUDIO / DTS-HD run began | type := 1 (NO_AUDIO), section 5.3 |
| A2 | same tests (any port: a decoder for another port ends the route) | same translation, so the DSP gets param 0x23 |
| B1 | st 2, DTS-HD fresh, ct 1/2 (or ct 6 with mo ≠ 0) | ct := `b1_hd_ct` (6), mo := 0 (`b1_mo0`), section 5.2 |
| B1 | st 2, core fresh, ct 1 | ct := 2 |
| B1 | `hold` set (an external Dolby-start helper), st 2, ct 1 | the handler returns 0 without running (works with `enabled=0`) |
| C1 | core fresh, `es_label=1`, w0 0 | w0 := 1 (compressed label) |

"Fresh" = the newest DTS reading is less than `fresh_ms` (2000) old. A1 is polled 13-20 times a second during playback
(V), so this only matters when the source changes with no reading at all (HDMI → TV app).

Worker W (kernel thread): 150 ms after a DTS-HD start, then every 200 ms for up to 3 s. It reads
`/proc/aaudio/module/HDMI_IN_0/status` and `INCTRL_11/status` and writes:
- `0x43040008 1 0x100` to `dsp0/HDMI_IN_0/cmd` when HDMI_IN is in state 2 on the port with drop flag 2;
- `0x52040004 <hz>`, `0x53030004 0`, `0x10010000` to `dsp1/INCTRL_11/cmd` when INCTRL has input 0x100 in state 1 or 3;
- only `0x53030004 0` when it is in state 2 and muted.

It stops when both are running. Before every command it re-checks that the route it was started for is still current.

## 4. Route state and races

The route (none / DTS-HD / core) is one 64-bit word, `(ticket << 32) | kind`. Every A1 / A2 reading takes a ticket when
its hook runs and publishes only if no later ticket has published (lock-free LL/SC loop), so an older reading never
overwrites a newer verdict (`stale_drops`). A2 runs before the output connect, so a non-DTS decoder ends the route
before B1 sees the new output's write. `enabled=0` mid-stream ends the route at W's next poll. The host test drives
all of this, plus a pthread stress run of the publish loop.

## 5. What the TV does and why the module looks like this

### 5.1 How the C1 picks the eARC output (V)

`sndout_earc_output_type` range-checks the five fields, stores them, and reconnects only if one of them changed.
`sndout_connect_output` asks `_select_earc_use_encoded_output(dec, ct, mo)` for the encoded type E:
- **mo ≠ 0 → `_convert_earc_codec_type(ct)`**, which is never 5. For ct 6 that is 6: the TV's own **MAT encoder on the
  mixer** (`mas0`).
- mo 0: a per-codec sink-capability check. For the MAT decoder with ct 6 this gives **5 = BYPASS** on device `eren1`,
  fed by HDMI_IN's bypass.

Only BYPASS carries the source's bursts. The output device is chosen **before** `AUDIO_SetIecOutEncodedType` is called.

### 5.2 libumi's mixing write (V, 5b / 5c)

The kernel route delivered DTS-HD to the receiver through BYPASS. Then, 1.52-1.57 s after `decoder_start`, LG's libumi
wrote `st 2, ct 1, cn 0, sr 0, mo 1` (for TrueHD it writes `ct 6 mo 0` within 0.2 s). mo 1 switched the output to the
MAT encoder, and the receiver got the TV's own MAT-PCM (silence) instead. B1 now turns that write into `ct 6 mo 0`,
which equals the stored state, so the handler does not reconnect at all. (dts_restore_plus clears the same field at the
same site for its app route, and on a C4 its users restored DTS:X with `mo 0` alone.)

### 5.3 lg-hdmi-dts's ahdmi deferral and the lead (V, 5b phase 1 / 5d)

lg-hdmi-dts patches `libelement-audio-ahdmi.so` so that a PCM → NO_AUDIO edge is held back for up to ~6 polls (~300 ms).
This is what keeps the PCM decoder alive across plain DTS. A 0x15 reading inside that window reaches userspace as a
direct PCM → 0x15 change, and userspace opens no decoder for it (2 of 2 cases). The other 2 cases, which came after the
window, reopened the decoder. So after a PCM report, A1 reports DTS-HD as NO_AUDIO for `hd_lead_ms` (450 ms). This costs
up to 450 ms on a start from PCM; there is no lead after 0x3f8, TrueHD or other Dolby types (no deferral then).

### 5.4 Link resets (V for the pattern)

On source format changes the HAL resets the HDMI link (`Link Reset [AUDIO]+[DATAPATH]`), and a new type change follows
0.8-1.1 s later. This happens for TrueHD, AC-3 and PCM stops too. The stock flow rides it out (NO_AUDIO → decoder close →
new reading → reopen), and so does dts_route: the route ends at NO_AUDIO and restarts at the next 202 reading.
`hd_hold_ms` (keep the route through NO_AUDIO) must stay 0, because the close / reopen is what rebuilds the bypass.

### 5.5 E1 is harmful (V, 5c)

Forcing the IEC encoded type to 5 at `AUDIO_SetIecOutEncodedType` comes after the device choice. On a `mas0` connect it
leaves the IEC encoder with no source: the output stops. `e1_type` defaults to 0 (off).

### 5.6 Open: plain DTS right after TrueHD

dts_restore_plus issue #48 (C1): after MAT, the MS12 PCM renderer (PCMREN_P0, metadata type 3) can scale PCM-labelled
IEC bursts into noise. dts_route's core route is PCM inside the TV with a compressed label outside. It has not been
played straight after TrueHD yet.

## 6. One mode for every DTS title (2026-12-07)

What the HAL reports at the start of each format (V, dmesg):

| Source | HAL readings | Route |
|---|---|---|
| DTS-HD MA, DTS:X | 2 @ 192 kHz for 30-60 ms, then **202 @ 192 kHz**; after a link reset 202 again | DTS-HD |
| plain DTS | **3 (AC-3) @ 48 kHz for ~1.3 s**, link resets, then **4 @ 48 kHz** | core |
| TrueHD / DD+ / AC-3 / PCM / stop | 16 / 14-15 / 3 / 2 / 1 | none |

The classes never overlap: no log shows a 4 in a DTS-HD start or a 202 in a core start, and Fs separates them anyway.
With `core=1` every reading lands on exactly one branch, so the route follows the title with no manual switch. Before
this, `core` defaulted to 0. Plain DTS then reached userspace as type 4, which this TV has no path for, so nothing played
(12-07). Since then `core=1 es_label=1` are the defaults, and `route` / `hd_starts` / `core_starts` show what each title
got.

Interactions (host-tested; the core start itself is V from s4):
- plain DTS → DTS-HD: core is reported as PCM, so the lead applies (userspace last saw PCM).
- DTS-HD → plain DTS: the route ends at NO_AUDIO. The transient AC-3 reading opens an AC-3 decoder, then the 4 gives
  the PCM decoder, B1 ct 2 and the C1 label.
- Dolby never matches; C1 acts only while core is fresh.
- Pause / seek: if bursts keep flowing, the route is unchanged; a link reset restarts it with no lead.
- DTS at 44.1 / 96 / 192 kHz, 202 at 48 kHz or Fs 0, and 203 without `hra=1` never take a route.

Known cost: the transient AC-3 reading at a plain DTS start makes the receiver start AC-3 first (~3 s to DTS on the
test receiver). A1 cannot tell it from real AC-3.

## 7. Start at boot (2026-12-07)

`dts_route_tv.sh boot install` copies the module and `tv/` to `/var/lib/webosbrew/dts_route` and writes the Homebrew
hook `init.d/36-dts-route`, which starts `tv/dts_route_boot.sh` in the background at every boot. The script runs the
steps of `start` and `on`: lg-hdmi-dts's patches without its watcher (a transient unit whose `ExecStopPost` puts the
stock audio files back), the dry run, `insmod` (armed, `enabled=0`), an optional Dolby start helper (`tv/earc_early.sh`
if present), a wait for the patches, then the defaults below and `enabled=1`. Any failure before `enabled=1` leaves
the TV stock.

Crash guard: before each risky stage (arming the BRK hooks, enabling the route) the script writes `state/pending` and
syncs, and removes it once the stage has run 120 s. A boot that finds `state/pending` counts a failed boot; two in a
row write `disabled` and the TV boots stock until `boot on`. A stage that fails cleanly (dry run refused, `armed != 1`,
`earc_hold` loaded) writes `disabled` at once. Kill switch: the file `disabled`. Log: `boot.log` (64 KB, rotated).

Defaults set at boot (module defaults are all 0, so an older boot script or a manual `start` keeps the old
behaviour): `fp_hold_ms=150 fp_all=1 fp_pcm=1` (section 8) and `rec=2` (section 9); `FP_HOLD_MS`, `FP_ALL`, `FP_PCM`,
`REC` in the environment override them.

## 8. Fake IEC 61937 preambles (F1 / F2, 2026-12-12)

**Symptom.** One DTS-HD MA title (Mamma Mia!, 38:53.5) lost its sound for ~0.75 s at the same point on every play.
The TV logged `High Bit Rate Audio stop`, `Audio type change(6 -> 2)` and an `earc: underflow`; the route ended and
started again half a second later.

**Cause.** The payload of one burst holds the bytes `F8 72 4E 1F` (Pa Pb) at a position the receiver's burst detector
reads as the start of a new burst: in HBR, on a 16-bit word index that is a multiple of 8 from the burst start. The
next two words became its Pc (`0x4978`, not DTS-HD). The detector has no zero prefix check, no Pd check and no
burst-period check. The driver trusts it: on any change of channel-status byte 0 or Pc it mutes the link itself
(`Set_AudioMuteControl`), reports NO_AUDIO and re-qualifies for ~29 polls of 30 ms. Nothing upstream is wrong: IEC
61937 leaves false-sync rejection to the receiver, and players (Kodi, FFmpeg's spdif muxer) do not escape the
pattern. In that film it happens once; a scan of 44 TrueHD titles found 16 such patterns, none of which
lands on a triggering position with timing-based MAT packing.

**Where the driver reads the detector.** TOP 0x70 (channel-status byte 0) and TOP 0x88 (Pc) are read in two places:
`HDMI21_HAL_Rx_Check_CSDIrq` (Top IRQ bit 11, hard-IRQ context) and `HDMI21_HAL_Rx_Get_AudioType` (main thread, every
30 ms), which also reads the audio-path block's own pair (registers 0x1a00 / 0x1a04 / 0x1a18) for non-HBR streams.
F1 sits at `Check_CSDIrq+0x160`, F2 at `Get_AudioType+0xa4`, both right after the reads and before any decision.
The kernel text was read through `/dev/mem` (PA = VA - `0xffffffc000000000`); `build.sh` checks both hook words and
function shapes against `kdump/rx_7c0000.bin`.

**Rules.** Per detector (TOP and audio path), only on `port`:
- `fp_hold_ms` alone (the first version): while the DTS-HD route is up, a reading that is not DTS-HD is replaced by
  the last DTS-HD reading for at most `fp_hold_ms`.
- `fp_all=1`: the same for every compressed format, without the route. Once a real format's Pc has been read (AC-3,
  E-AC-3, MPEG / AAC, DTS types I-III, DTS-HD, MAT), a Pc that differs while byte 0 keeps its non-PCM bit is replaced
  by it for at most `fp_hold_ms`; the detector going back to that Pc ends the hold, a change that lasts longer passes
  (a real format change, 150-180 ms late). A change of byte 0's non-PCM bit always passes at once, so a stop, a
  start or a menu in PCM is never delayed. 150 ms covers the longest real burst period (MAT, 80 ms) plus two polls.
- `fp_pcm=1`: while byte 0 says linear PCM, Pc reads 0. In PCM a match latches a Pc until the next match (tens of
  seconds), so no time limit can help; the channel status comes from the source and samples cannot change it. What it
  gives up: a source that sends a compressed stream while its channel status says PCM (a DTS CD played by a player
  that does not know it) is treated as PCM on that input.

**TV results** (03.53.45, 2026-12-12; test clips with the pattern planted at every grid phase):

| Stream | Without | `fp_all=1 fp_pcm=1 fp_hold_ms=150` |
|---|---|---|
| DTS-HD MA (the film) | cut, route restarted | one hold of 6 ms, no type change, no underflow |
| AC-3 5.1, 8 plants | every plant cut (`3 -> 4 -> 3`, underflow): the audio-path detector has no 8-word grid | 8 holds of 26 ms, no cut |
| PCM 2 ch, plant + AC-3 Pc | `2 -> 1003` (unknown AC-3), muted to the end of the clip | no type change |
| PCM 8 ch, 8 plants | 5 cuts (`Pc abnormal` mutes, switches to unknown AC-3 and back) | no type change |
| DTS-HD -> TrueHD, AC-3 -> DTS-HD (direct) | | pass after 150 ms |
| PCM <-> compressed, stop, seek, pause | | as before |

## 9. Stalled DTS-HD route (R, 2026-12-12)

**Symptom.** After a pause of a DTS-HD title, no sound on resume until stop. Two ways to get there with Kodi: "keep
audio device alive" set to Always (Kodi sends ~0.6 s of silence, then nothing, with the sink kept open), or a timed
keep-alive that runs out (Kodi closes the sink and reopens it on resume). The TV logs `earc: underflow` every 2 s
from that moment on.

**Cause.** When the HBR stream stops, the burst detector keeps its last reading, so the driver sees no change and the
route stays up. The input stage behind it stops: `/proc/aaudio/module/HDMI_IN_0/status` shows ES data type 17 -> 0
and `INCTRL_11` Module State 2 -> 3. On resume the stream comes back in the same format: HDMI_IN_0 shows type 17 at
once, but nothing restarts INCTRL_11.

**Rule.** The worker polls both status files every 250 ms while the DTS-HD route is up and its start is done.
`rec=1` logs a stall (`R: INCTRL_11 stopped …`, `R: HDMI_IN_0 ES data back …`). `rec=2` sends the worker's INCTRL
start again (the same rounds as at a route start) once INCTRL_11 has been stopped for `rec_ms` and ES data is back.
`rec=3` also reports DTS-HD as NO_AUDIO for `rec_bounce_ms`, so userspace restarts the whole route. After `rec_max`
actions without INCTRL_11 running in between, R gives up until the next route.

**TV results** (2026-12-12): with `rec=2`, a 6 s pause with Always and a 75 s pause with a 1-minute keep-alive
(sink closed and reopened) both came back 0.7-0.8 s after the resume (`R: INCTRL_11 runs again`), with no underflow
after it. Normal play, seeks, a short pause and direct format changes showed no `R:` action. `rec=3` was not needed.
With Kodi, a timed keep-alive (any length) avoids the stall during the pause in the first place.

## 10. Status and open points

- **TV run, 2026-12-08** (OLED55C1PUB, 03.53.45, the per-stream defaults of section 6, `enabled=1` by hand):
  - DTS-HD MA 5.1 and DTS:X 7.1 (two films, starts from the menu, cold starts mid-film, seeks) were reported as
    `A1 port 3 type 202 Fs 192000 -> 1016` and passed as HBR; the receiver decoded them losslessly. Counters at the end:
    `hd_starts 27`, `b1_rewrites 17` (libumi's `mo 1` write absorbed each time), W running after 2 rounds in every
    logged start, `w_aborts 0`, `w_errors 0`, `stale_drops 0`, `b1_stale 0`.
  - Plain DTS: `DTS core start … es_label 1`, `B1 ct 1 -> 2`, `c1_rewrites 1`; the receiver got channel status CS 06
    (compressed) and decoded DTS.
  - TrueHD Atmos, DD+, AC-3, PCM from a TV app and from the source's menu: untouched, sound.
  - `undo` + reboot gave back the previous setup.
- Tested on one TV, one firmware and one receiver. Other receivers, and other C1 firmware (the load refuses), are open.
- Open: section 5.6 (plain DTS straight after TrueHD); DTS-HD HRA (203, `hra=1`, untested); 44.1 kHz DTS.
- Start at boot: section 7, in this repository (a Homebrew hook of its own). Folding it into lg-hdmi-dts's boot hook,
  in place of its watcher, is open.
- 2026-12-12: sections 8 and 9 tested on the TV; the boot script turns both on.
- Open: a TrueHD stream whose pattern really triggers (none found in the scanned titles); `fp_pcm` and sources that
  send compressed audio labelled as PCM.
