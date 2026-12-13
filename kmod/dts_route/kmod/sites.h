/* SPDX-License-Identifier: GPL-2.0-only */
/* dts_route sites for the LG C1, firmware 03.53.45, kernel 4.4.84-229.kcl4tv.6 (aarch64).
 * Shared by dts_route.c (the module) and check.c (the offline check against the kdump).
 * See docs/DESIGN.md sections 2 and 3 for where each site and offset comes from.
 *
 * DR_FUNCTIONS(X): X(name, instructions, shape). Every function is looked up by name, must be
 * exactly `instructions` long (kallsyms size up to the next symbol) and have `shape`
 * (shape.h). The kernel's own break-hook / text-patch functions and earc_route's hooked
 * functions use the shapes earc_route (b79610b) measured on the C1; the shapes of the four
 * functions dts_route hooks were measured by check.c on kdump/aud_a60000.bin, those of the two HDMI receiver
 * functions (F1 / F2, docs/DESIGN.md section 8) on kdump/rx_7c0000.bin. The five
 * earc_route functions are not hooked here: they are checked so that a loaded earc_route /
 * earc_hold (BRK or branch in them) makes dts_route refuse. */
#ifndef DTS_ROUTE_SITES_H
#define DTS_ROUTE_SITES_H

#define DR_FUNCTIONS(X) \
    X(brk_handler, 48, 0xf9b3ebae) \
    X(register_break_hook, 22, 0x1b85b958) \
    X(unregister_break_hook, 22, 0xa9f2f344) \
    X(aarch64_insn_patch_text, 48, 0x5b32365f) \
    X(__aarch64_insn_write, 68, 0x2b0c4fa9) \
    X(decoder_hdmi_audiomode_get, 292, 0x326b3096) \
    X(decoder_config, 580, 0x377f23a1) \
    X(sndout_earc_output_type, 98, 0x2e09f863) \
    X(MIXED_IP_AUDIO_SetEarcOutputFormat, 152, 0xd0b1de00) \
    X(AUDIO_SetIecOutEncodedType, 76, 0x1807a087) \
    X(_AUDIO_SetSRCFormat, 64, 0x126d7054) \
    X(sndout_connect_output, 246, 0x5f1b9283) \
    X(_AUDIO_ConnectOutput_FindOutCtrlModule, 290, 0x6d51cac6) \
    X(_AUDIO_ConnectOutput_FindOutModule, 352, 0x47d00ffc) \
    X(HDMI21_HAL_Rx_Check_CSDIrq, 354, 0xa3965c16) \
    X(HDMI21_HAL_Rx_Get_AudioType, 862, 0xcf961bc5)

#define DR_ENUM(name, count, shape) EF_##name,
enum { DR_FUNCTIONS(DR_ENUM) EF_COUNT };
#undef DR_ENUM

static const struct dr_function {
    const char *name;
    u32 count, shape;
} dr_functions[] = {
#define DR_ROW(name, count, shape) {#name, count, shape},
    DR_FUNCTIONS(DR_ROW)
#undef DR_ROW
};

/* Hooks: BRK at function + offset, where the stock word must be `word`; `va` is the address on
 * 03.53.45 (kallsyms), pinned as an extra check. The replaced word runs from a resume slot in
 * module text, so it must not be PC-relative (plain loads / stores / sub sp / and). */
enum { HOOK_A1, HOOK_A2, HOOK_B1, HOOK_C1, HOOK_E1, HOOK_F1, HOOK_F2, HOOK_COUNT };
static const struct dr_hook {
    const char *tag;
    u32 function, offset, word;
    u64 va;
} dr_hooks[HOOK_COUNT] = {
    /* ldr w1,[sp,#0x9c]: HDMI audio type just read by KDRV_HDMI21_HAL_Rx_GetAudioInfo(x22 = port,
     * buffer sp+0x98: +4 type, +8 Fs in Hz) */
    [HOOK_A1] = {"A1", EF_decoder_hdmi_audiomode_get, 0x40, 0xb9409fe1U, 0xffffffc000b46ef0UL},
    /* ldr w2,[sp,#0x130]: after decoder_config's second GetAudioInfo (buffer sp+0x128: +0 port,
     * +4 type, +8 Fs); the type is read at +0x654 and 0x3f8 maps to DSP param 0x23 (raw HBR) */
    [HOOK_A2] = {"A2", EF_decoder_config, 0x638, 0xb94133e2U, 0xffffffc000b4b070UL},
    /* sub sp,sp,#0x80: "Sndout EARC Outputtype" put; x1 = ucontrol, value[0..4] = st,ct,cn,sr,mo at +0x48 */
    [HOOK_B1] = {"B1", EF_sndout_earc_output_type, 0, 0xd10203ffU, 0xffffffc000b53f50UL},
    /* stp x29,x30,[sp,#-0x20]!: w0 = eARC output format (0 PCM, 1 ES) */
    [HOOK_C1] = {"C1", EF_MIXED_IP_AUDIO_SetEarcOutputFormat, 0, 0xa9be7bfdU, 0xffffffc000b5ff10UL},
    /* stp x29,x30,[sp,#-0x30]!: w0 = IEC output (3 = eARC), w1 = encoded type (0..7), stored for output 3 at +0x44.
     * TV 2026-12-05: TrueHD keeps 5 and DTS-HD passes raw with 5; B1's ct 6 made the TV set 6 (MAT re-pack) */
    [HOOK_E1] = {"E1", EF_AUDIO_SetIecOutEncodedType, 0, 0xa9bd7bfdU, 0xffffffc000b172c0UL},
    /* and w25,w0,#0x80: Check_CSDIrq (Top IRQ bit 11, the burst detector's change interrupt) has just read TOP 0x70
     * into w23 and TOP 0x88 into w0 = w24; x20 = the port's handler. It goes on to compare them with the saved
     * pair (+0xe40 / +0xe44) and, on a change, mutes and re-qualifies the audio */
    [HOOK_F1] = {"F1", EF_HDMI21_HAL_Rx_Check_CSDIrq, 0x160, 0x12190019U, 0xffffffc0007f26a0UL},
    /* ldrb w2,[x19,#0xea6]: Get_AudioType has just read TOP 0x70 into w25 and TOP 0x88 into w0 = w26; x19 = the
     * port's handler; with the HBR flag (+0xea6) it classifies these two into the LX_HDMI_AUDIO type */
    [HOOK_F2] = {"F2", EF_HDMI21_HAL_Rx_Get_AudioType, 0xa4, 0x397a9a62U, 0xffffffc0007ee74cUL},
};

/* Every other name the module resolves with kallsyms_lookup_name at load. */
#define DR_EXTRA_LOOKUPS(X) X(kallsyms_lookup_size_offset)

#endif
