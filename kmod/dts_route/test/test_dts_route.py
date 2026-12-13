"""dts_route.ko (kmod/): the route-state logic on the host.

The module's own functions (dr_is_hd, dr_publish, dr_kind_raw, dr_kind_fresh, dr_translate, dr_apply) are cut out of
kmod/dts_route.c unchanged and compiled with host stubs (fake clock, printk off), then driven through the orderings that
matter on the TV:
- two readers racing around a format change: an older reading's verdict must never overwrite a newer one;
- DTS-HD -> PCM: decoder_config (A2) of the PCM decoder ends the route before the output connect (B1), so B1 leaves
  the PCM output type alone;
- a decoder for another HDMI port ends the route; an A1 poll of another port does not;
- HDMI -> TV app (no reading at all): B1 stops rewriting once the newest DTS reading is older than fresh_ms;
- Dolby / PCM never translated; core only with core=1;
- the 2026-12-05 TV failures, replayed: libumi's st 2 ct 1 mo 1 write 1.5 s into a DTS-HD start must reach the handler
  as ct 6 mo 0 (TrueHD's values, so the BYPASS output stays); a DTS-HD reading 200-250 ms after PCM -> NO_AUDIO is
  held as NO_AUDIO for hd_lead_ms (lg-hdmi-dts's ahdmi deferral would hide the NO_AUDIO and no decoder would open);
- the one always-on mode (DESIGN.md 6, core=1 es_label=1 by default since 2026-12-07): title sequences as Kodi plays
  them (menu PCM -> MA -> core -> DTS:X -> TrueHD -> core ...), with the HAL readings seen on the TV (DTS core starts
  with a transient AC-3 reading, DTS-HD with a transient PCM at 192 kHz, link resets as NO_AUDIO), pause / seek, and
  the route / start counters the TV checks read;
- F1 / F2 (fp_hold_ms, docs/DESIGN.md section 8): the receiver's burst detector leaving DTS-HD for a few
  bursts on a fake IEC 61937 preamble is held as DTS-HD in both the Top IRQ path and the 30 ms poll; a real change
  passes after fp_hold_ms; nothing is held without a DTS-HD route, on another port, or with the knob at 0;
- a pthread stress run of dr_publish on several cores: the final state is the newest ticket's verdict.
Needs a C compiler (cc). Nothing here touches the TV."""
import os, re, shutil, subprocess, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, 'kmod', 'dts_route.c')
FUNCS = ('dr_is_hd', 'dr_publish', 'dr_kind_raw', 'dr_kind_fresh', 'dr_translate', 'dr_fp', 'dr_fp_fmt', 'dr_fp_pcm0', 'dr_fpg', 'dr_apply', 'dr_break',
         'dr_field', 'dr_rec_new_route', 'dr_rec_step')

STUBS = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
typedef unsigned char u8; typedef unsigned int u32; typedef unsigned long u64; typedef long s64; typedef int s32;
#define LOAD(v) __atomic_load_n(&(v), __ATOMIC_RELAXED)
#define STORE(v, x) __atomic_store_n(&(v), (x), __ATOMIC_RELAXED)
#define INC(v) __atomic_add_fetch(&(v), 1, __ATOMIC_RELAXED)
#define PFX "dts_route: "
#define KERN_INFO_ ""
#define KERN_WARN_ ""
static int printk(const char *f, ...) { (void)f; return 0; }
static u64 fake_ns = 1000000000UL;
static u64 ktime_get_mono_fast_ns(void) { return fake_ns; }
#define T_NO_AUDIO 1
#define T_PCM 2
#define T_DTS 4
#define T_DTS_HD 202
#define T_DTS_HRA 203
#define T_UNKNOWN_MAT 0x3f8
enum { HOOK_A1, HOOK_A2, HOOK_B1, HOOK_C1, HOOK_E1, HOOK_F1, HOOK_F2, HOOK_COUNT };
#define DR_BRK_ESR (0xf2000000U | 0xd75U)
static u64 dr_sites[HOOK_COUNT] = {0x1000, 0x2000, 0x3000, 0x4000, 0x4800, 0x6000, 0x7000};
static u32 dr_slots[HOOK_COUNT][2];
static u32 dr_armed = 1;
struct target_pt_regs { u64 regs[31]; u64 sp; u64 pc; u64 pstate; };
static u32 dr_enabled = 1, dr_port = 3, dr_hra, dr_core, dr_es_label, dr_debug, dr_fresh_ms = 2000;
static u32 dr_hd_hold_ms, dr_hold, dr_e1_type, dr_b1_hd_ct = 6, dr_b1_mo0 = 1, dr_hd_lead_ms = 450;
static u32 dr_core_lead_ms = 450, dr_core_leads;
static u32 dr_hd_mask_ms, dr_masks;
static u32 dr_fp_hold_ms, dr_f1_hits, dr_f2_hits, dr_fp_events, dr_fp_irq_holds, dr_fp_poll_holds, dr_fp_expired, dr_fp_last_ms;
static u32 dr_fp_bad_b0, dr_fp_bad_pc, dr_fp_b0, dr_fp_pc, dr_fp_have;
static u64 dr_fp_dev_ns;
enum { FP_TOP, FP_AUD, FP_SRCS };
static u32 dr_fp_all, dr_fp_pcm, dr_fpg_b0[FP_SRCS], dr_fpg_pc[FP_SRCS], dr_fpg_have[FP_SRCS], dr_fpg_pcm[FP_SRCS];
static u64 dr_fpg_dev_ns[FP_SRCS];
static u32 dr_fp_aud_holds, dr_fp_pcm_zeroed, dr_fp_pcm_events, dr_fp_pcm_pc;
static u32 dr_hd_active, dr_core_active, dr_route;
static u32 dr_hits, dr_a1_hits, dr_a2_hits, dr_translations, dr_b1_rewrites, dr_c1_rewrites, dr_e1_rewrites;
static u32 dr_stale_drops, dr_b1_stale, dr_w_aborts, dr_holdovers, dr_ignored, dr_leads;
enum { K_NONE, K_HD, K_CORE };
static u32 dr_ticket;
static u64 dr_state;
static u64 dr_dts_ns;
static u32 dr_hd_seq, dr_core_seq, dr_last_type, dr_last_fs;
static u64 dr_run_ns;
static u32 dr_prev_rep, dr_prev_core;
static char dr_buf[4096];
static u32 dr_rec, dr_rec_ms = 500, dr_rec_bounce_ms = 500, dr_rec_max = 5;
static u32 dr_rec_polls, dr_rec_stops, dr_rec_starves, dr_rec_restarts, dr_rec_bounces, dr_rec_bounced;
static u32 dr_rec_recovered, dr_rec_gaveup, dr_rec_last_ms;
static u64 dr_bounce_ns;
struct dr_rec_in { long state, type, mute, inb, es, check, drop; };
enum { R_NONE, R_RESTART, R_BOUNCE };
static struct {
    u64 since_ns, move_ns, begin_ns;
    long last_inb;
    u32 kind, alive, tries, gave_up, bouncing, told;
} dr_rs = {0, 0, 0, -1, 0, 0, 0, 0, 0, 0};
'''

DRIVER = r'''
/* A1: x22 = port, [sp+0x9c] type, [sp+0xa0] Fs.  A2: x28 port, [sp+0x12c] type, +0x130 Fs ([sp+0x128] is GetAudioInfo's own field, not the port).
 * B1: x1 -> request, +0x48 st, +0x50 ct, +0x68 mo.  Returns the type the hooked code goes on with. */
static u8 frame[0x200] __attribute__((aligned(16)));
static u32 a1(u32 port, u32 type, u32 fs)
{
    struct target_pt_regs r = {0};
    r.regs[22] = port; r.sp = (u64)frame;
    *(u32 *)(frame + 0x9c) = type; *(u32 *)(frame + 0xa0) = fs;
    dr_apply(HOOK_A1, &r);
    return *(u32 *)(frame + 0x9c);
}
static u32 a2(u32 port, u32 type, u32 fs)
{
    struct target_pt_regs r = {0};
    r.regs[28] = port; r.sp = (u64)frame;
    /* GetAudioInfo's own field at +0x128: never the port (the TV run of 2026-12-05 had a non-port value there) */
    *(u32 *)(frame + 0x128) = 0xdead0000u ^ port; *(u32 *)(frame + 0x12c) = type; *(u32 *)(frame + 0x130) = fs;
    dr_apply(HOOK_A2, &r);
    return *(u32 *)(frame + 0x12c);
}
static int b1_returned;   /* 1 if the last B1 call made the handler return 0 at once (hold) */
static u64 b1_mo;         /* mo (mixing) as the handler will read it after the last B1 call */
static u64 b1m(u64 st, u64 ct, u64 mo)
{
    u64 req[16] = {0};
    struct target_pt_regs r = {0};
    req[0x48 / 8] = st; req[0x50 / 8] = ct; req[0x68 / 8] = mo; r.regs[1] = (u64)req;
    b1_returned = dr_apply(HOOK_B1, &r);
    b1_mo = req[0x68 / 8];
    return req[0x50 / 8];
}
static u64 b1(u64 st, u64 ct) { return b1m(st, ct, 0); }
static u32 c1(u32 w0)
{
    struct target_pt_regs r = {0};
    r.regs[0] = w0;
    dr_apply(HOOK_C1, &r);
    return (u32)r.regs[0];
}
static u32 e1(u32 output, u32 type)
{
    struct target_pt_regs r = {0};
    r.regs[0] = output; r.regs[1] = type;
    dr_apply(HOOK_E1, &r);
    return (u32)r.regs[1];
}
/* F1 (Check_CSDIrq): x20 = handler (+4 port), w23 = byte 0, w0 = w24 = Pc.  F2 (Get_AudioType): x19 = handler
 * (+4 port, +0xea6 HBR flag), w25 = byte 0, w0 = w26 = Pc.  Each returns (byte0 << 16) | pc as the driver goes on
 * with them, and checks that both copies of Pc were written alike. */
static u8 handler[0x1060] __attribute__((aligned(16)));
static int fp_split;      /* 1 if a hook ever left w0 and its copy different */
static u32 f1(u32 port, u32 b0, u32 pc)
{
    struct target_pt_regs r = {0};
    *(u32 *)(handler + 4) = port;
    r.regs[20] = (u64)handler; r.regs[23] = b0; r.regs[0] = pc; r.regs[24] = pc;
    dr_apply(HOOK_F1, &r);
    if (r.regs[0] != r.regs[24]) fp_split = 1;
    return ((u32)r.regs[23] << 16) | (u32)r.regs[0];
}
static u32 f2h(u32 port, u32 b0, u32 pc, u8 hbr)
{
    struct target_pt_regs r = {0};
    *(u32 *)(handler + 4) = port; handler[0xea6] = hbr;
    r.regs[19] = (u64)handler; r.regs[25] = b0; r.regs[0] = pc; r.regs[26] = pc;
    dr_apply(HOOK_F2, &r);
    if (r.regs[0] != r.regs[26]) fp_split = 1;
    return ((u32)r.regs[25] << 16) | (u32)r.regs[0];
}
static u32 f2(u32 port, u32 b0, u32 pc) { return f2h(port, b0, pc, 1); }
#define RD(b0, pc) (((u32)(b0) << 16) | (u32)(pc))
/* F2 with both pairs: w25 / w0 = w26 the TOP pair, w28 / w27 the audio-path pair; returns the TOP pair, g_aud = the
 * audio-path pair, as the driver goes on with them */
static u32 g_aud;
static u32 f2g(u32 port, u8 hbr, u32 tb0, u32 tpc, u32 ab0, u32 apc)
{
    struct target_pt_regs r = {0};
    *(u32 *)(handler + 4) = port; handler[0xea6] = hbr;
    r.regs[19] = (u64)handler; r.regs[25] = tb0; r.regs[0] = tpc; r.regs[26] = tpc; r.regs[28] = ab0; r.regs[27] = apc;
    dr_apply(HOOK_F2, &r);
    if (r.regs[0] != r.regs[26]) fp_split = 1;
    g_aud = ((u32)r.regs[28] << 16) | (u32)r.regs[27];
    return ((u32)r.regs[25] << 16) | (u32)r.regs[0];
}
/* the same reading in both pairs, without the HBR flag (PCM, AC-3, E-AC-3, DTS core); 1 if both came back as (b0, pc) */
static int f2b(u32 b0, u32 pc, u32 xb0, u32 xpc) { return f2g(3, 0, b0, pc, b0, pc) == RD(xb0, xpc) && g_aud == RD(xb0, xpc); }
#define HD_B0 0x06u       /* channel-status byte 0 of a non-PCM stream (bit 1) */
#define HD_PC 0x411u      /* Pc of a DTS-HD MA burst: data type 0x11, subtype 4 */
static void reset(void)
{
    dr_state = 0; dr_ticket = 0; dr_dts_ns = 0; dr_hd_seq = dr_core_seq = 0; dr_stale_drops = dr_b1_stale = 0;
    dr_core = 0; dr_es_label = 0; dr_fresh_ms = 2000; dr_enabled = 1; fake_ns = 1000000000UL;
    dr_hd_hold_ms = 0; dr_hold = 0; dr_holdovers = dr_ignored = 0; dr_e1_type = 0; dr_b1_hd_ct = 6; dr_e1_rewrites = 0;
    dr_b1_mo0 = 1; dr_hd_lead_ms = 450; dr_leads = 0; dr_run_ns = 0; dr_prev_rep = 0;
    dr_core_lead_ms = 450; dr_core_leads = 0; dr_prev_core = 0; dr_last_type = 0; dr_b1_rewrites = 0;
    dr_route = 0; dr_c1_rewrites = 0; dr_translations = 0; dr_hd_mask_ms = 0; dr_masks = 0;
    dr_fp_hold_ms = 0; dr_f1_hits = dr_f2_hits = dr_fp_events = dr_fp_irq_holds = dr_fp_poll_holds = dr_fp_expired = 0;
    dr_fp_last_ms = dr_fp_bad_b0 = dr_fp_bad_pc = dr_fp_b0 = dr_fp_pc = dr_fp_have = 0; dr_fp_dev_ns = 0; fp_split = 0;
    dr_fp_all = dr_fp_pcm = dr_fp_aud_holds = dr_fp_pcm_zeroed = dr_fp_pcm_events = dr_fp_pcm_pc = 0;
    memset(dr_fpg_b0, 0, sizeof dr_fpg_b0); memset(dr_fpg_pc, 0, sizeof dr_fpg_pc); memset(dr_fpg_have, 0, sizeof dr_fpg_have);
    memset(dr_fpg_pcm, 0, sizeof dr_fpg_pcm); memset(dr_fpg_dev_ns, 0, sizeof dr_fpg_dev_ns);
    dr_rec = 0; dr_rec_ms = 500; dr_rec_bounce_ms = 500; dr_rec_max = 5; dr_bounce_ns = 0;
    dr_rec_polls = dr_rec_stops = dr_rec_starves = dr_rec_restarts = dr_rec_bounces = dr_rec_bounced = 0;
    dr_rec_recovered = dr_rec_gaveup = dr_rec_last_ms = 0;
    memset(&dr_rs, 0, sizeof dr_rs); dr_rs.last_inb = -1;
}
static void reset_auto(void);
/* a DTS-HD route that has played for a while: A1 polls every 50 ms, the main thread's F2 every 30 ms */
static void fp_playing(u32 hold_ms)
{
    reset_auto(); dr_fp_hold_ms = hold_ms;
    for (int i = 0; i < 10; i++) { fake_ns += 30000000UL; a1(3, 202, 192000); f2(3, HD_B0, HD_PC); }
}
/* the module's defaults since DESIGN.md 6: one mode, core and es_label on */
static void reset_auto(void) { reset(); dr_core = 1; dr_es_label = 1; }
/* n A1 polls 50 ms apart (the TV polls ~13-20 / s during playback) */
static u32 poll(int n, u32 type, u32 fs) { u32 r = 0; while (n-- > 0) { fake_ns += 50000000UL; r = a1(3, type, fs); } return r; }
#define MS(x) (fake_ns += (u64)(x) * 1000000UL)
static int fails;
#define CHECK(name, cond) do { if (cond) printf("ok   %s\n", name); else { printf("FAIL %s\n", name); fails++; } } while (0)

/* stress: threads publish random verdicts; log[ticket] = kind; the final state must be the newest ticket's */
#define NT 8
#define PER 200000
static u8 *log_kind;
static volatile int go;
static void *worker(void *arg)
{
    unsigned s = (unsigned)(unsigned long)arg * 2654435761u + 1;
    while (!go) ;
    for (int i = 0; i < PER; i++) {
        u32 t = INC(dr_ticket), k;
        s = s * 1103515245u + 12345u; k = (s >> 16) % 3;
        log_kind[t] = (u8)k;
        dr_publish(t, k, 1);
    }
    return 0;
}
static volatile int stop_mon; static int mon_backwards;
static void *monitor(void *arg)
{
    u32 last = 0; (void)arg;
    while (!stop_mon) {
        u32 t = (u32)(__atomic_load_n(&dr_state, __ATOMIC_ACQUIRE) >> 32);
        if ((s32)(t - last) < 0) mon_backwards++;
        last = t;
    }
    return 0;
}

int main(void)
{
    /* 1. DTS-HD start: translated, route HD, B1 ct 1/2 -> 6 */
    reset();
    CHECK("A1 202@192k -> 0x3f8", a1(3, 202, 192000) == 0x3f8);
    CHECK("A2 202@192k -> 0x3f8", a2(3, 202, 192000) == 0x3f8);
    CHECK("route HD, one start", dr_kind_raw() == K_HD && dr_hd_seq == 1);
    CHECK("B1 st 2 ct 1 -> 6", b1(2, 1) == 6);
    CHECK("B1 st 2 ct 2 -> 6", b1(2, 2) == 6);
    CHECK("B1 st 1 untouched", b1(1, 1) == 1);

    /* 2. DTS-HD -> PCM: the PCM decoder's decoder_config ends the route before B1 */
    a2(3, 2, 48000);
    CHECK("A2 PCM on port ends the route", dr_kind_raw() == K_NONE);
    CHECK("B1 for the PCM output untouched", b1(2, 1) == 1 && b1(2, 2) == 2);

    /* 3. TrueHD after DTS-HD: A1 16 ends it, B1 leaves TrueHD's own ct alone */
    reset(); a1(3, 202, 192000);
    CHECK("A1 TrueHD not translated", a1(3, 16, 192000) == 16);
    CHECK("TrueHD ends the route", dr_kind_raw() == K_NONE && b1(2, 1) == 1);
    CHECK("Dolby / MAT / PCM never translated",
          a1(3, 3, 48000) == 3 && a1(3, 14, 192000) == 14 && a1(3, 17, 192000) == 17 && a2(3, 2, 48000) == 2);

    /* 4. ports: A2 for another port ends the route, an A1 poll of another port does not */
    reset(); a1(3, 202, 192000);
    a1(1, 2, 48000);
    CHECK("A1 on another port keeps the route", dr_kind_raw() == K_HD);
    CHECK("A1 on another port is not translated", a1(1, 202, 192000) == 202);
    a2(1, 2, 48000);
    CHECK("A2 for another port ends the route", dr_kind_raw() == K_NONE);

    /* 5. stale verdict: reader X takes its ticket before Y but publishes after */
    reset();
    { u32 tx = INC(dr_ticket), ty = INC(dr_ticket);
      dr_publish(ty, K_NONE, 1);
      CHECK("older reading's verdict dropped", dr_publish(tx, K_HD, 1) == -1 && dr_kind_raw() == K_NONE);
      CHECK("stale drop counted", dr_stale_drops == 1);
      tx = INC(dr_ticket); ty = INC(dr_ticket);
      dr_publish(ty, K_HD, 1);
      CHECK("older NONE cannot end a newer DTS-HD", dr_publish(tx, K_NONE, 1) == -1 && dr_kind_raw() == K_HD); }

    /* 6. ticket wrap */
    reset(); dr_ticket = 0xfffffffeu;
    { u32 t1 = INC(dr_ticket), t2 = INC(dr_ticket), t3 = INC(dr_ticket);  /* ffffffff, 0, 1 */
      dr_state = ((u64)0xfffffff0u << 32);
      CHECK("publish across wrap (ffffffff)", dr_publish(t1, K_HD, 1) == K_NONE);
      CHECK("publish across wrap (0)", dr_publish(t2, K_NONE, 1) == K_HD);
      CHECK("publish across wrap (1)", dr_publish(t3, K_HD, 1) == K_NONE && dr_kind_raw() == K_HD); }

    /* 7. freshness: HDMI -> TV app gives no reading; B1 stops after fresh_ms */
    reset(); a1(3, 202, 192000);
    fake_ns += 1900000000UL;
    CHECK("B1 at 1.9 s rewrites", b1(2, 1) == 6);
    fake_ns += 200000000UL;
    CHECK("B1 at 2.1 s leaves it", b1(2, 1) == 1 && dr_b1_stale == 1);
    a1(3, 202, 192000);
    CHECK("a new DTS-HD reading refreshes", b1(2, 1) == 6 && dr_hd_seq == 1);
    dr_fresh_ms = 0; fake_ns += 60000000000UL;
    CHECK("fresh_ms 0 = no limit", b1(2, 1) == 6);

    /* 8. core: off by default; on: 4@48k -> 2, B1 ct 1 -> 2 only, C1 only with es_label */
    reset();
    CHECK("core off: DTS not translated", a1(3, 4, 48000) == 4 && dr_kind_raw() == K_NONE);
    dr_core = 1;
    CHECK("core on: 4@48k -> 2", a1(3, 4, 48000) == 2 && dr_kind_raw() == K_CORE && dr_core_seq == 1);
    CHECK("core: B1 ct 1 -> 2, ct 2 kept", b1(2, 1) == 2 && b1(2, 2) == 2);
    CHECK("core: C1 off without es_label", c1(0) == 0);
    dr_es_label = 1;
    CHECK("core: C1 0 -> 1 with es_label", c1(0) == 1);
    CHECK("core at 44.1k not translated", a1(3, 4, 44100) == 4 && dr_kind_raw() == K_NONE);
    CHECK("C1 off once core ended", c1(0) == 0);

    /* 8b. E1 (TV 2026-12-05): while DTS-HD is fresh, IEC output 3's encoded type is forced to e1_type (5, TrueHD's);
     * B1's ct for DTS-HD is b1_hd_ct (0 = leave) */
    reset();
    CHECK("E1 off by default", a1(3, 202, 192000) == 0x3f8 && e1(3, 6) == 6 && e1(3, 0) == 0 && dr_e1_rewrites == 0);
    reset(); dr_e1_type = 5;
    CHECK("E1 idle: type 6 untouched", e1(3, 6) == 6 && e1(3, 0) == 0 && dr_e1_rewrites == 0);
    a1(3, 202, 192000);
    CHECK("E1 DTS-HD: 6 -> 5, 0 -> 5, 5 kept", e1(3, 6) == 5 && e1(3, 0) == 5 && e1(3, 5) == 5 && dr_e1_rewrites == 2);
    CHECK("E1 DTS-HD: other outputs untouched", e1(2, 6) == 6 && e1(1, 0) == 0);
    dr_e1_type = 0;
    CHECK("E1 off (e1_type 0)", e1(3, 6) == 6);
    dr_e1_type = 9;
    CHECK("E1 invalid e1_type ignored", e1(3, 6) == 6);
    dr_e1_type = 5; dr_enabled = 0;
    CHECK("E1 disabled module untouched", e1(3, 6) == 6);
    dr_enabled = 1; fake_ns += 2100000000UL;
    CHECK("E1 stale route (2.1 s) untouched", e1(3, 6) == 6);
    a1(3, 202, 192000);
    dr_b1_hd_ct = 0;
    CHECK("b1_hd_ct 0: B1 leaves ct 1", b1(2, 1) == 1);
    dr_b1_hd_ct = 5;
    CHECK("b1_hd_ct 5: B1 ct 1 -> 5", b1(2, 1) == 5);
    a1(3, 4, 48000);
    CHECK("E1 core route untouched", e1(3, 6) == 6);
    reset(); dr_e1_type = 5;
    a1(3, 16, 192000);
    CHECK("E1 TrueHD untouched", e1(3, 6) == 6 && e1(3, 0) == 0);

    /* 8c. B1 mo (TV 2026-12-05 5b / 5c): 1.5 s after decoder_start libumi writes st 2 ct 1 cn 0 sr 0 mo 1 for the
     * DTS-HD stream; mo 1 makes the selector MAT-encode the mixer (0x216) instead of BYPASS. B1 must hand the
     * handler TrueHD's st 2 ct 6 mo 0 */
    reset(); a1(3, 202, 192000);
    CHECK("B1 libumi 2,1 mo 1 -> ct 6 mo 0", b1m(2, 1, 1) == 6 && b1_mo == 0 && dr_b1_rewrites == 1);
    CHECK("B1 2,6 mo 1 -> mo 0", b1m(2, 6, 1) == 6 && b1_mo == 0 && dr_b1_rewrites == 2);
    CHECK("B1 2,6 mo 0 (earc_early / TrueHD values) untouched", b1m(2, 6, 0) == 6 && b1_mo == 0 && dr_b1_rewrites == 2);
    CHECK("B1 st 1 mo 1 untouched", b1m(1, 1, 1) == 1 && b1_mo == 1);
    dr_b1_mo0 = 0;
    CHECK("b1_mo0 0: ct 6, mo left at 1 (the 5b behaviour)", b1m(2, 1, 1) == 6 && b1_mo == 1);
    CHECK("b1_mo0 0: 2,6 mo 1 left alone", b1m(2, 6, 1) == 6 && b1_mo == 1);
    dr_b1_mo0 = 1;
    reset(); a1(3, 16, 192000);
    CHECK("B1 TrueHD route: mo never touched", b1m(2, 1, 1) == 1 && b1_mo == 1 && b1m(2, 6, 1) == 6 && b1_mo == 1);
    reset(); dr_core = 1; a1(3, 4, 48000);
    CHECK("B1 core route: mo never touched", b1m(2, 1, 1) == 2 && b1_mo == 1);
    reset(); a1(3, 202, 192000); MS(2100);
    CHECK("B1 stale DTS-HD route: mo untouched", b1m(2, 1, 1) == 1 && b1_mo == 1);

    /* 8d. A1 lead (TV 2026-12-05 5b phase 1 / 5d): PCM -> NO_AUDIO -> 202 after 200-250 ms; lg-hdmi-dts's ahdmi
     * deferral hides the NO_AUDIO for ~6 polls, so 0x15 must not be reported before hd_lead_ms */
    reset();
    a1(3, 2, 48000); MS(50);
    a1(3, 1, 0); MS(200);
    CHECK("lead: 202 at +200 ms after PCM -> NO_AUDIO reported as NO_AUDIO", a1(3, 202, 192000) == 1 && dr_leads == 1);
    CHECK("lead: no route, no start yet", dr_kind_raw() == K_NONE && dr_hd_seq == 0);
    CHECK("lead: B1 leaves libumi's PCM write alone", b1m(2, 1, 0) == 1);
    MS(200);
    CHECK("lead: still NO_AUDIO at +400 ms", a1(3, 202, 192000) == 1 && dr_leads == 2);
    MS(60);
    CHECK("lead over at +460 ms: 0x3f8, route starts", a1(3, 202, 192000) == 0x3f8 && dr_kind_raw() == K_HD && dr_hd_seq == 1);
    MS(50);
    CHECK("lead: once the route runs, no more lead", a1(3, 202, 192000) == 0x3f8 && dr_leads == 2);
    CHECK("lead: A2 of the MAT decoder translated", a2(3, 202, 192000) == 0x3f8);
    /* PCM -> 202 with no NO_AUDIO reading: the run starts at the first 202 */
    reset();
    a1(3, 2, 48000); MS(50);
    CHECK("lead: PCM -> 202 directly held", a1(3, 202, 192000) == 1);
    MS(440);
    CHECK("lead: still held at +440 ms", a1(3, 202, 192000) == 1);
    MS(20);
    CHECK("lead: released at +460 ms", a1(3, 202, 192000) == 0x3f8);
    /* NO_AUDIO already long (idle, or 5c start 1: 455 ms): no hold */
    reset();
    a1(3, 2, 48000); MS(50); a1(3, 1, 0); MS(455);
    CHECK("lead: 202 at +455 ms passes at once", a1(3, 202, 192000) == 0x3f8 && dr_leads == 0);
    /* after the HDMI link reset the last report was 0x3f8, not PCM: no deferral, no lead */
    reset();
    a1(3, 202, 192000); MS(700); a1(3, 1, 0); MS(100);
    CHECK("lead: after 0x3f8 -> NO_AUDIO (link reset) none", a1(3, 202, 192000) == 0x3f8 && dr_leads == 0);
    /* TrueHD / Dolby / A2 never held; hd_lead_ms 0 = off */
    reset(); a1(3, 2, 48000); MS(50); a1(3, 1, 0); MS(100);
    CHECK("lead: TrueHD never held", a1(3, 16, 192000) == 16 && dr_leads == 0);
    reset(); a1(3, 2, 48000); MS(50); a1(3, 1, 0); MS(100);
    CHECK("lead: A2 never held", a2(3, 202, 192000) == 0x3f8 && dr_leads == 0);
    reset(); dr_hd_lead_ms = 0; a1(3, 2, 48000); MS(50); a1(3, 1, 0); MS(100);
    CHECK("lead off (hd_lead_ms 0)", a1(3, 202, 192000) == 0x3f8 && dr_leads == 0);
    /* core reports PCM: a DTS-HD start after core is held too (userspace last saw PCM) */
    reset(); dr_core = 1; a1(3, 4, 48000); MS(50); a1(3, 1, 0); MS(100);
    CHECK("lead: after core (reported PCM) held", a1(3, 202, 192000) == 1);
    /* another port's PCM poll does not arm the lead for ours */
    reset(); a1(3, 1, 0); a1(1, 2, 48000); MS(100);
    CHECK("lead: other port's PCM ignored", a1(3, 202, 192000) == 0x3f8);
    /* 5b / 5c end to end: lead, start, earc_early ct 6, libumi ct 1 mo 1 at +1.5 s -> TrueHD values */
    reset();
    a1(3, 2, 48000); MS(40); a1(3, 1, 0); MS(200); a1(3, 202, 192000); MS(260);
    CHECK("5b replay: start after the lead", a1(3, 202, 192000) == 0x3f8 && a2(3, 202, 192000) == 0x3f8);
    CHECK("5b replay: earc_early 2,6 mo 0 passes", b1m(2, 6, 0) == 6 && b1_mo == 0);
    { int i; for (i = 0; i < 30; i++) { MS(50); a1(3, 202, 192000); } }
    CHECK("5b replay: libumi 2,1 mo 1 at +1.5 s -> 2,6 mo 0", b1m(2, 1, 1) == 6 && b1_mo == 0);
    MS(50);
    CHECK("5b replay: stop ends the route, libumi's PCM write passes", a1(3, 1, 0) == 1 && b1m(2, 1, 0) == 1);

    /* 8e. one always-on mode (DESIGN.md 6). Readings as the TV showed them: DTS-HD MA / DTS:X start with HAL 2 @ 192k
     * then 202 @ 192k ; plain DTS core with HAL 3 (AC-3) @ 48k for ~1.3 s, then 4 @ 48k after the link
     * resets (s4); every stop / link reset is NO_AUDIO. Each title must end on its own route with no parameter write. */
    reset_auto();
    /* menu (PCM) -> Anatomy of a Fall (MA) */
    poll(5, 2, 48000); a1(3, 1, 0); MS(30); a1(3, 2, 192000);
    CHECK("P6 MA: transient PCM @ 192k not a route", dr_route == K_NONE);
    MS(20);
    CHECK("P6 MA: 202 after PCM held by the lead", a1(3, 202, 192000) == 1 && dr_route == K_NONE);
    CHECK("P6 MA: released after hd_lead_ms", poll(10, 202, 192000) == 0x3f8 && dr_route == K_HD && dr_hd_seq == 1 && dr_core_seq == 0);
    CHECK("P6 MA: A2 of the MAT decoder", a2(3, 202, 192000) == 0x3f8);
    CHECK("P6 MA: libumi 2,1 mo 1 -> 2,6 mo 0", b1m(2, 1, 1) == 6 && b1_mo == 0);
    CHECK("P6 MA: no ES label on DTS-HD", c1(0) == 0 && dr_c1_rewrites == 0);
    /* seek / pause: Kodi keeps HBR bursts flowing (silence while paused), or the HDMI link resets (NO_AUDIO, then 202 again) */
    poll(40, 202, 192000);
    CHECK("P6 MA pause (bursts keep flowing): same route, no new start", dr_route == K_HD && dr_hd_seq == 1);
    a1(3, 1, 0);
    CHECK("P6 MA link reset: route ends at NO_AUDIO", dr_route == K_NONE);
    MS(900);
    CHECK("P6 MA after the reset: 0x3f8 at once (no lead after 0x3f8)", a1(3, 202, 192000) == 0x3f8 && dr_route == K_HD && dr_hd_seq == 2);
    { u32 leads = dr_leads;
    /* MA -> stop -> American Hustle (plain DTS core): HAL 3 @ 48k first, then 4 @ 48k */
    a1(3, 1, 0); MS(400);
    CHECK("P6 core: transient AC-3 reading passes as AC-3", poll(26, 3, 48000) == 3 && dr_route == K_NONE);
    CHECK("P6 core: B1 leaves the AC-3 output (earc_early's 2,2)", b1(2, 2) == 2);
    a1(3, 1, 0); MS(800);
    CHECK("P6 core: 4 @ 48k -> PCM, core route", a1(3, 4, 48000) == 2 && dr_route == K_CORE && dr_core_seq == 1);
    CHECK("P6 core: A2 of the PCM decoder", a2(3, 4, 48000) == 2 && dr_route == K_CORE);
    CHECK("P6 core: B1 ct 1 -> 2", b1(2, 1) == 2);
    CHECK("P6 core: C1 ES label", c1(0) == 1);
    CHECK("P6 core: no lead on core", dr_leads == leads);
    /* core pause / seek: the bank's core silence keeps type 4; or NO_AUDIO and 4 again */
    CHECK("P6 core pause: route kept", poll(100, 4, 48000) == 2 && dr_route == K_CORE && dr_core_seq == 1 && c1(0) == 1);
    a1(3, 1, 0); MS(300);
    CHECK("P6 core seek: back on the core route", a1(3, 4, 48000) == 2 && dr_route == K_CORE && dr_core_seq == 2); }
    /* core -> next title Mamma Mia! (DTS:X, 202): userspace last saw PCM (core is reported as PCM), so the lead holds */
    a1(3, 1, 0); MS(100);
    CHECK("P6 core -> DTS:X: held as NO_AUDIO first", a1(3, 202, 192000) == 1 && dr_route == K_NONE);
    CHECK("P6 core -> DTS:X: ES label off once core ended", c1(0) == 0);
    CHECK("P6 core -> DTS:X: route DTS-HD after the lead", poll(10, 202, 192000) == 0x3f8 && dr_route == K_HD && dr_hd_seq == 3);
    CHECK("P6 DTS:X: B1 DTS-HD rewrite, C1 untouched", b1m(2, 1, 1) == 6 && b1_mo == 0 && c1(0) == 0);
    /* DTS:X -> TrueHD (Star Wars): Dolby never translated, nothing rewritten */
    a1(3, 1, 0); MS(500);
    CHECK("P6 -> TrueHD: untouched", poll(20, 16, 192000) == 16 && dr_route == K_NONE && b1m(2, 1, 1) == 1 && b1_mo == 1 && c1(0) == 0);
    /* TrueHD -> core directly (the MS12 PCM renderer question of DESIGN.md 5.6 is TV-only; here: the route) */
    a1(3, 1, 0); MS(300); poll(20, 3, 48000); a1(3, 1, 0); MS(800);
    CHECK("P6 TrueHD -> core: core route", poll(5, 4, 48000) == 2 && dr_route == K_CORE && dr_core_seq == 3 && c1(0) == 1);
    /* core -> DD+ (No Hard Feelings): route ends, DD+ untouched */
    a1(3, 1, 0); MS(300);
    CHECK("P6 core -> DD+: untouched", poll(10, 14, 192000) == 14 && dr_route == K_NONE && b1(2, 5) == 5 && c1(0) == 0);
    /* DD+ -> MA: DD+ was reported as itself, not PCM: no lead (no deferral after DD+) */
    a1(3, 1, 0); MS(100);
    CHECK("P6 DD+ -> MA: no lead", a1(3, 202, 192000) == 0x3f8 && dr_route == K_HD && dr_hd_seq == 4);
    /* readings that must never pick a route */
    reset_auto();
    CHECK("P6 never: DTS @ 44.1k / 96k / 192k", a1(3, 4, 44100) == 4 && a1(3, 4, 96000) == 4 && a1(3, 4, 192000) == 4 && dr_route == K_NONE);
    CHECK("P6 never: DTS-HD @ 48k / Fs 0 (link reset)", a1(3, 202, 48000) == 202 && a1(3, 202, 0) == 202 && dr_route == K_NONE);
    CHECK("P6 never: HRA (203) without hra=1", a1(3, 203, 192000) == 203 && dr_route == K_NONE);
    CHECK("P6 never: other port's DTS", a1(1, 4, 48000) == 4 && a1(1, 202, 192000) == 202 && dr_route == K_NONE);
    CHECK("P6 never: counters untouched", dr_hd_seq == 0 && dr_core_seq == 0 && dr_translations == 0);
    /* rollback setting (`on hd`: core=0 es_label=0) = the 2026-12-07 behaviour: plain DTS stays type 4, no route */
    reset();
    CHECK("P6 on hd: plain DTS untranslated (12-07 American Hustle)", a1(3, 4, 48000) == 4 && dr_route == K_NONE && c1(0) == 0);
    CHECK("P6 on hd: DTS-HD still routed", poll(3, 202, 192000) == 0x3f8 && dr_route == K_HD);
    /* route mirrors the published kind, also for a stale-dropped reading */
    reset_auto(); a1(3, 4, 48000);
    { u32 t = INC(dr_ticket) - 2;   /* an older ticket than the one just published */
      dr_publish(t, K_HD, 1);
      CHECK("P6 route kept on a stale verdict", dr_route == K_CORE && dr_stale_drops == 1); }

    /* 8f. core lead (TV 2026-12-08, American Hustle: Kodi opened the plain-DTS track for 0.7 s, then AC-3). A1 as
     * captured (e2_dmesg 2588.797-2589.751): menu PCM, NO_AUDIO for 5 polls, then 4 @ 48k every 50 ms. Without a
     * lead userspace saw PCM -> PCM (the ahdmi deferral hid the 250 ms NO_AUDIO), the PCM decoder stayed open with
     * format 0, no C1, c1_rewrites 0, and the soundbar played the DTS as PCM (CS 04). */
    reset_auto();
    poll(10, 2, 48000);
    poll(5, 1, 0);
    CHECK("12-08 replay: core reading 250 ms after PCM -> NO_AUDIO held as NO_AUDIO", poll(1, 4, 48000) == 1 &&
          dr_route == K_NONE && dr_core_seq == 0 && dr_core_leads == 1);
    CHECK("12-08 replay: no ES label while held (old PCM decoder)", c1(0) == 0 && b1(2, 1) == 1);
    CHECK("12-08 replay: still held at +400 ms", poll(3, 4, 48000) == 1 && dr_core_leads == 4);
    CHECK("12-08 replay: released at +450 ms: PCM, core route", poll(1, 4, 48000) == 2 && dr_route == K_CORE &&
          dr_core_seq == 1 && dr_core_leads == 4);
    CHECK("12-08 replay: the new decoder gets the ES label", a2(3, 4, 48000) == 2 && c1(0) == 1 && b1(2, 1) == 2);
    CHECK("12-08 replay: once the route runs, no more lead", poll(5, 4, 48000) == 2 && dr_core_leads == 4);
    CHECK("12-08 replay: refresh-rate link reset ends the route", poll(1, 1, 48000) == 1 && dr_route == K_NONE);
    /* PCM -> 4 directly (no NO_AUDIO reading: GUI keep-alive straight into a DTS track): the lead runs from the 4 */
    reset_auto(); poll(10, 2, 48000);
    CHECK("core lead: PCM -> 4 directly held", poll(1, 4, 48000) == 1 && dr_core_leads == 1);
    CHECK("core lead: still held at +400 ms", poll(8, 4, 48000) == 1);
    CHECK("core lead: released at +450 ms", poll(1, 4, 48000) == 2 && dr_route == K_CORE);
    /* after a core route the last report was PCM, but its decoder has the ES label: a core restart (seek, link
     * reset) is not held, so no extra gap */
    { u32 held = dr_core_leads;
    a1(3, 1, 0); MS(300);
    CHECK("core lead: core -> NO_AUDIO -> core not held", a1(3, 4, 48000) == 2 && dr_core_leads == held && dr_core_seq == 2);
    /* core -> NO_AUDIO -> DTS-HD: userspace last saw PCM, so the DTS-HD lead still holds (its window restarts at
     * the NO_AUDIO) */
    a1(3, 1, 0); MS(100);
    CHECK("core lead: core -> NO_AUDIO -> 202 held by the DTS-HD lead", a1(3, 202, 192000) == 1 && dr_core_leads == held); }
    /* after AC-3 (the 12-08 plain-DTS start that worked: AC-3 0.6 s, link reset, 4) or DTS-HD: no lead */
    reset_auto(); poll(10, 3, 48000); poll(10, 1, 0);
    CHECK("core lead: AC-3 -> NO_AUDIO -> 4 not held (12-08 2822.79)", poll(1, 4, 48000) == 2 && dr_core_leads == 0);
    reset_auto(); poll(10, 202, 192000); poll(4, 1, 0);
    CHECK("core lead: DTS-HD -> core not held", poll(1, 4, 48000) == 2 && dr_core_leads == 0);
    /* core_lead_ms 0 = the old behaviour; A2 never held; core=0 never held */
    reset_auto(); dr_core_lead_ms = 0; poll(10, 2, 48000); poll(5, 1, 0);
    CHECK("core lead off (core_lead_ms 0)", poll(1, 4, 48000) == 2 && dr_core_leads == 0);
    reset_auto(); poll(10, 2, 48000);
    CHECK("core lead: A2 never held", a2(3, 4, 48000) == 2 && dr_core_leads == 0);
    reset(); poll(10, 2, 48000);
    CHECK("core lead: core=0 untranslated, never held", poll(1, 4, 48000) == 4 && dr_core_leads == 0);
    /* the DTS-HD lead is unchanged by the core one: PCM -> NO_AUDIO -> 202 still held for hd_lead_ms */
    reset_auto(); poll(10, 2, 48000); poll(4, 1, 0);
    CHECK("core lead: DTS-HD lead unchanged", poll(1, 202, 192000) == 1 && dr_core_leads == 0 && dr_leads == 1);

    /* 9. enabled=0: nothing translated, nothing published */
    reset(); dr_enabled = 0;
    CHECK("disabled: 202 passes", a1(3, 202, 192000) == 202 && dr_kind_raw() == K_NONE);
    dr_enabled = 1;

    /* 10. hold (earc_hold merged): Dolby start, libumi writes 2,1 -> ignored; works with enabled=0 */
    reset(); dr_hold = 1;
    CHECK("hold: st 2 ct 1 ignored (handler returns 0)", b1(2, 1) == 1 && b1_returned == 1 && dr_ignored == 1);
    CHECK("hold: ct 5 / ct 6 pass", b1(2, 5) == 5 && !b1_returned && b1(2, 6) == 6 && !b1_returned);
    CHECK("hold: st 1 passes", b1(1, 1) == 1 && !b1_returned);
    dr_enabled = 0;
    CHECK("hold works with enabled=0", b1(2, 1) == 1 && b1_returned == 1);
    dr_enabled = 1; dr_hold = 0;
    CHECK("hold off: passes", b1(2, 1) == 1 && !b1_returned);
    reset(); dr_hold = 1; a1(3, 202, 192000);
    CHECK("DTS-HD rewrite wins over hold", b1(2, 1) == 6 && !b1_returned);
    reset(); dr_hold = 1; dr_core = 1; a1(3, 4, 48000);
    CHECK("core rewrite wins over hold", b1(2, 1) == 2 && !b1_returned);

    /* 11. hd_hold_ms: link reset in a DTS-HD start */
    reset(); a1(3, 202, 192000);
    CHECK("hold-over off: NO_AUDIO ends the route", a1(3, 1, 0) == 1 && dr_kind_raw() == K_NONE);
    reset(); dr_hd_hold_ms = 1500; a1(3, 202, 192000);
    fake_ns += 300000000UL;
    CHECK("hold-over: NO_AUDIO keeps DTS-HD", a1(3, 1, 0) == 1 && dr_kind_raw() == K_HD && dr_holdovers == 1);
    CHECK("hold-over: 202 at Fs 0 still 0x3f8", a1(3, 202, 0) == 0x3f8 && a2(3, 202, 0) == 0x3f8 && dr_kind_raw() == K_HD);
    CHECK("hold-over: no new start", dr_hd_seq == 1);
    fake_ns += 1000000000UL;
    CHECK("hold-over does not refresh: B1 still rewrites at 1.3 s", b1(2, 1) == 6);
    fake_ns += 300000000UL;   /* 1.6 s after the last real reading */
    CHECK("hold-over ends after hd_hold_ms", a1(3, 202, 0) == 202 && dr_kind_raw() == K_NONE);
    reset(); dr_hd_hold_ms = 1500; a1(3, 202, 192000);
    CHECK("hold-over never covers PCM", a1(3, 2, 48000) == 2 && dr_kind_raw() == K_NONE);
    reset(); dr_hd_hold_ms = 1500; a1(3, 202, 192000);
    CHECK("hold-over never covers TrueHD", a1(3, 16, 192000) == 16 && dr_kind_raw() == K_NONE);
    reset(); dr_hd_hold_ms = 1500;
    CHECK("hold-over needs a DTS-HD route", a1(3, 1, 0) == 1 && dr_kind_raw() == K_NONE && dr_holdovers == 0);
    reset(); dr_hd_hold_ms = 1500; a1(3, 202, 192000); a1(3, 1, 0);
    CHECK("real DTS-HD after the reset: same route, clock restarted", a1(3, 202, 192000) == 0x3f8 && dr_hd_seq == 1);

    /* 11b. hd_mask_ms: the C1 receiver's one-poll HBR dropout on a fake IEC 61937 preamble (Mamma Mia! 38:53.8,
     * TV 2026-12-12): 202 polls every 50 ms, one NO_AUDIO, 202 again */
    reset_auto(); poll(10, 202, 192000);
    CHECK("mask off: the lone NO_AUDIO reaches userspace and ends the route", poll(1, 1, 192000) == 1 && dr_kind_raw() == K_NONE);
    reset_auto(); dr_hd_mask_ms = 150; poll(10, 202, 192000);
    CHECK("mask: the lone NO_AUDIO is reported as 0x3f8", poll(1, 1, 192000) == 0x3f8 && dr_kind_raw() == K_HD && dr_masks == 1);
    CHECK("mask: the next 202 stays on the route, no new start", poll(1, 202, 192000) == 0x3f8 && dr_hd_seq == 1 && dr_kind_raw() == K_HD);
    CHECK("mask: B1 keeps rewriting", b1(2, 1) == 6);
    reset_auto(); dr_hd_mask_ms = 150; poll(10, 202, 192000);
    CHECK("mask: a real stop passes after the window (NO_AUDIO run)", poll(3, 1, 0) == 0x3f8 && poll(1, 1, 0) == 1 && dr_kind_raw() == K_NONE && dr_masks == 3);
    reset_auto(); dr_hd_mask_ms = 150; poll(10, 202, 192000);
    CHECK("mask never covers PCM", poll(1, 2, 48000) == 2 && dr_kind_raw() == K_NONE && dr_masks == 0);
    reset_auto(); dr_hd_mask_ms = 150; poll(10, 202, 192000);
    CHECK("mask never covers TrueHD", poll(1, 16, 192000) == 16 && dr_kind_raw() == K_NONE);
    reset_auto(); dr_hd_mask_ms = 150;
    CHECK("mask needs a DTS-HD route", poll(1, 1, 0) == 1 && dr_masks == 0);
    reset_auto(); dr_hd_mask_ms = 150; poll(10, 4, 48000);
    CHECK("mask not on the core route", poll(1, 1, 0) == 1 && dr_masks == 0);
    reset_auto(); dr_hd_mask_ms = 150; poll(10, 202, 192000);
    CHECK("mask: A2 NO_AUDIO is not masked", a2(3, 1, 0) == 1 && dr_kind_raw() == K_NONE);
    reset_auto(); dr_hd_mask_ms = 150; poll(10, 202, 192000);
    CHECK("mask: another port's poll leaves the route alone", a1(4, 1, 0) == 1 && dr_kind_raw() == K_HD && dr_masks == 0);

    /* 11c. F1 / F2 (fp_hold_ms): the burst detector on a fake preamble. Mamma Mia! 38:53.5: the Top IRQ (bit 11)
     * fires with byte 0 bit 1 clear and Pc 0 (the detector reads "PCM"), the main thread's poll sees the same up to
     * 30 ms later, and the detector is back on DTS-HD a few bursts (10.67 ms each) after that */
    fp_playing(0);
    CHECK("fp off: the IRQ reading passes", f1(3, 0, 0) == RD(0, 0) && dr_fp_events == 0 && dr_f1_hits == 1);
    CHECK("fp off: the poll reading passes", f2(3, 0, 0) == RD(0, 0) && dr_fp_poll_holds == 0);
    fp_playing(100);
    CHECK("fp: good readings recorded, nothing held", dr_fp_have == 1 && dr_fp_b0 == HD_B0 && dr_fp_pc == HD_PC && dr_fp_events == 0);
    CHECK("fp: IRQ reading 'PCM' is held as DTS-HD", f1(3, 0, 0) == RD(HD_B0, HD_PC) && dr_fp_events == 1 && dr_fp_irq_holds == 1);
    CHECK("fp: the first deviating values are kept", dr_fp_bad_b0 == 0 && dr_fp_bad_pc == 0);
    MS(10);
    CHECK("fp: poll 10 ms later held too, same run", f2(3, 0, 0) == RD(HD_B0, HD_PC) && dr_fp_events == 1 && dr_fp_poll_holds == 1);
    MS(30);
    CHECK("fp: poll at 40 ms held", f2(3, 0, 0) == RD(HD_B0, HD_PC) && dr_fp_poll_holds == 2);
    MS(9);
    CHECK("fp: second IRQ (detector back) passes as it is", f1(3, HD_B0, HD_PC) == RD(HD_B0, HD_PC) && dr_fp_irq_holds == 1);
    CHECK("fp: run length recorded, run closed", dr_fp_last_ms == 49 && dr_fp_dev_ns == 0 && dr_fp_expired == 0);
    CHECK("fp: route untouched, no new start", dr_kind_raw() == K_HD && dr_hd_seq == 1);
    MS(21);
    CHECK("fp: next poll plain DTS-HD", f2(3, HD_B0, HD_PC) == RD(HD_B0, HD_PC) && dr_fp_poll_holds == 2);
    CHECK("fp: a second fake preamble later starts a new run", (MS(5000), a1(3, 202, 192000), f1(3, 0, 0)) == RD(HD_B0, HD_PC) && dr_fp_events == 2);
    /* the other deviating shapes: Pc type changed with byte 0 still non-PCM; the detector's error flag (bit 7) */
    fp_playing(100);
    CHECK("fp: Pc type 0x18 (the fake Pc 0x4978) held", f2(3, HD_B0, 0x18) == RD(HD_B0, HD_PC) && dr_fp_bad_pc == 0x18);
    fp_playing(100);
    CHECK("fp: Pc with bit 7 held", f1(3, HD_B0, 0x91) == RD(HD_B0, HD_PC) && dr_fp_events == 1);
    fp_playing(100);
    CHECK("fp: DTS-HD HRA (Pc 0x311) is a good reading", f2(3, HD_B0, 0x311) == RD(HD_B0, 0x311) && dr_fp_events == 0 && dr_fp_pc == 0x311);
    /* a real change: DTS-HD -> PCM without a route end in between (A1 still reads 202 from the held driver state) */
    fp_playing(100);
    CHECK("fp real change: IRQ held first", f1(3, 0, 0) == RD(HD_B0, HD_PC));
    { int held = 0; for (int i = 0; i < 3; i++) { MS(30); held += f2(3, 0, 0) == RD(HD_B0, HD_PC); }
      CHECK("fp real change: polls at 30 / 60 / 90 ms held", held == 3 && dr_fp_expired == 0); }
    MS(30);
    CHECK("fp real change: the poll at 120 ms passes", f2(3, 0, 0) == RD(0, 0) && dr_fp_expired == 1 && dr_fp_have == 0);
    MS(30);
    CHECK("fp real change: later readings pass, counted once", f2(3, 0, 0) == RD(0, 0) && f1(3, 0, 0) == RD(0, 0) && dr_fp_expired == 1 && dr_fp_events == 1);
    CHECK("fp real change: holds counted", dr_fp_irq_holds == 1 && dr_fp_poll_holds == 3);
    a1(3, 2, 48000);
    CHECK("fp real change: the route then ends on A1's PCM", dr_kind_raw() == K_NONE);
    CHECK("fp: no route -> a DTS-HD-looking reading is not recorded", f2(3, HD_B0, HD_PC) == RD(HD_B0, HD_PC) && dr_fp_have == 0);
    /* guards */
    reset_auto(); dr_fp_hold_ms = 100;
    CHECK("fp needs a DTS-HD route (none)", f1(3, 0, 0) == RD(0, 0) && f2(3, 0, 0) == RD(0, 0) && dr_fp_events == 0);
    reset_auto(); dr_fp_hold_ms = 100; poll(10, 4, 48000); f2(3, HD_B0, 0x0b);
    CHECK("fp not on the core route", f1(3, 0, 0) == RD(0, 0) && dr_fp_events == 0 && dr_fp_have == 0);
    reset_auto(); dr_fp_hold_ms = 100; a1(3, 202, 192000);
    CHECK("fp: nothing to hold before the first good reading", f1(3, 0, 0) == RD(0, 0) && dr_fp_events == 0);
    fp_playing(100);
    CHECK("fp: another port is never held", f1(2, 0, 0) == RD(0, 0) && f2(2, 0, 0) == RD(0, 0) && dr_fp_events == 0);
    CHECK("fp: another port's good reading is not recorded", (f2(2, HD_B0, 0x311), dr_fp_pc) == HD_PC);
    fp_playing(100);
    CHECK("fp: F2 without the HBR flag passes and records nothing", f2h(3, 0, 0, 0) == RD(0, 0) && dr_fp_events == 0 && dr_f2_hits == 11);
    fp_playing(100); dr_enabled = 0;
    CHECK("fp: enabled=0 passes (hits still counted)", f1(3, 0, 0) == RD(0, 0) && f2(3, 0, 0) == RD(0, 0) && dr_fp_events == 0 && dr_f1_hits == 1);
    fp_playing(100); a1(3, 16, 192000);
    CHECK("fp: after the route ended (TrueHD) nothing is held", f1(3, HD_B0, 0x16) == RD(HD_B0, 0x16) && dr_fp_events == 0 && dr_fp_have == 0);
    fp_playing(100); f1(3, 0, 0); MS(20); dr_fp_hold_ms = 0;
    CHECK("fp: knob to 0 mid-run passes at once and clears the run", f2(3, 0, 0) == RD(0, 0) && dr_fp_dev_ns == 0 && dr_fp_have == 0);
    CHECK("fp: both copies of Pc always written alike", fp_split == 0);

    /* 11d. fp_all / fp_pcm (docs/DESIGN.md section 8): every format, no route needed.
     * PCM lock. TV 2026-12-12: F872 4E1F 0001 0800 in PCM samples latched Pc 1 for good ("Unknown
     * AC3"), and at another frame phase Pc 0xbd (bit 7: Check_CSDIrq muted). Byte 0 stayed PCM. */
    reset_auto();
    CHECK("pcm off: a Pc in PCM passes in both pairs", f2b(0, 1, 0, 1) && f1(3, 0, 0xbd) == RD(0, 0xbd) && dr_fp_pcm_zeroed == 0);
    reset_auto(); dr_fp_pcm = 1;
    CHECK("pcm: plain PCM untouched", f2b(0, 0, 0, 0) && f1(3, 0, 0) == RD(0, 0) && dr_fp_pcm_events == 0);
    CHECK("pcm: latched Pc 1 reads 0 in both pairs", f2b(0, 1, 0, 0) && dr_fp_pcm_events == 2 && dr_fp_pcm_zeroed == 2 && dr_fp_pcm_pc == 1);
    CHECK("pcm: the IRQ reading with bit 7 reads 0", f1(3, 0, 0xbd) == RD(0, 0) && dr_fp_pcm_zeroed == 3);
    { int ok = 1; for (int i = 0; i < 600; i++) { MS(30); ok &= f2b(0, 1, 0, 0); }
      CHECK("pcm: still 0 after 18 s of the latched Pc, one event per detector", ok && dr_fp_pcm_events == 2); }
    CHECK("pcm: other bits of byte 0 do not matter", f2b(0x04, 1, 0x04, 0));
    CHECK("pcm: Pc back to 0, then a second plant counts again", f2b(0, 0, 0, 0) && f2b(0, 0x18, 0, 0) && dr_fp_pcm_events == 4 && dr_fp_pcm_pc == 0x18);
    CHECK("pcm: a non-PCM byte 0 passes at once (AC-3 start)", f2b(2, 1, 2, 1) && f1(3, 2, 1) == RD(2, 1));
    CHECK("pcm: with the HBR flag the audio-path pair is left alone", f2g(3, 1, 0, 5, 0, 5) == RD(0, 0) && g_aud == RD(0, 5));
    reset_auto(); dr_fp_pcm = 1;
    CHECK("pcm: another port untouched", f2g(2, 0, 0, 1, 0, 1) == RD(0, 1) && g_aud == RD(0, 1) && f1(2, 0, 1) == RD(0, 1) && dr_fp_pcm_events == 0);
    dr_enabled = 0;
    CHECK("pcm: enabled=0 untouched", f2b(0, 1, 0, 1) && f1(3, 0, 1) == RD(0, 1));
    fp_playing(100); dr_fp_pcm = 1;
    CHECK("pcm alone keeps the DTS-HD route hold (fp_hold_ms)", f2(3, HD_B0, 0x4978) == RD(HD_B0, HD_PC) && dr_fp_events == 1);

    /* fp_all: AC-3 (Pc 1, 32 ms between bursts), no HBR flag, no route. A fake Pc 0x18 for one burst period. */
#define ALL(ms) (reset_auto(), dr_fp_all = 1, dr_fp_hold_ms = (ms))
    ALL(150);
    CHECK("all: PCM, then AC-3 starts: byte 0 change passes at once", f2b(0, 0, 0, 0) && (MS(30), f2b(2, 0, 2, 0)) && dr_fp_events == 0);
    CHECK("all: first Pc after null passes at once", (MS(30), f2b(2, 1, 2, 1)) && dr_fp_events == 0);
    MS(30); f2b(2, 1, 2, 1);
    CHECK("all: fake Pc 0x18 held as AC-3 in both pairs", (MS(30), f2b(2, 0x18, 2, 1)) && dr_fp_events == 2 && dr_fp_poll_holds == 1 && dr_fp_aud_holds == 1);
    CHECK("all: the IRQ reading is held too", f1(3, 2, 0x98) == RD(2, 1) && dr_fp_irq_holds == 1);
    CHECK("all: back on AC-3 at the next poll, run closed", (MS(30), f2b(2, 1, 2, 1)) && dr_fp_last_ms == 30 && dr_fp_expired == 0 && dr_fpg_dev_ns[FP_TOP] == 0 && dr_fpg_dev_ns[FP_AUD] == 0);
    CHECK("all: only the audio-path detector deviates -> only it is held", (MS(30), f2g(3, 0, 2, 1, 2, 0x18)) == RD(2, 1) && g_aud == RD(2, 1) && dr_fp_aud_holds == 2 && dr_fp_poll_holds == 1);
    MS(30); f2b(2, 1, 2, 1);
    /* a real change AC-3 -> DTS (Pc 0x0b) without a PCM gap */
    { int held = 0; for (int i = 0; i < 5; i++) { MS(30); held += f2b(2, 0x0b, 2, 1); }
      CHECK("all real change: polls up to 120 ms after the first one held", held == 5 && dr_fp_expired == 0); }
    CHECK("all real change: passes after fp_hold_ms, both pairs", (MS(31), f2b(2, 0x0b, 2, 0x0b)) && dr_fp_expired == 2);
    CHECK("all real change: the new format is now the defended one", (MS(30), f2b(2, 1, 2, 0x0b)));
    /* stop: back to PCM */
    CHECK("all: byte 0 back to PCM passes at once, mid-run", f2b(0, 0, 0, 0) && f1(3, 0, 0) == RD(0, 0) && dr_fpg_dev_ns[FP_TOP] == 0);
    CHECK("all: nothing is held in PCM (fp_all alone does not cover PCM)", (MS(30), f2b(0, 1, 0, 1)) && (MS(30), f2b(0, 0x18, 0, 0x18)));
    /* MAT (Pc 0x16, HBR, 80 ms between bursts): TOP pair only */
    ALL(150); f2(3, HD_B0, 0x16); MS(30); f2(3, HD_B0, 0x16);
    CHECK("all MAT: fake Pc held from the IRQ", f1(3, HD_B0, 0x4978) == RD(HD_B0, 0x16) && dr_fp_events == 1);
    { int held = 0; for (int i = 0; i < 2; i++) { MS(30); held += f2(3, HD_B0, 0x4978) == RD(HD_B0, 0x16); }
      CHECK("all MAT: polls at 30 / 60 ms held", held == 2); }
    CHECK("all MAT: back after 80 ms", (MS(20), f1(3, HD_B0, 0x16)) == RD(HD_B0, 0x16) && dr_fp_last_ms == 80 && dr_fp_expired == 0);
    CHECK("all MAT: the audio-path pair is not touched with the HBR flag", f2g(3, 1, HD_B0, 0x16, 0, 0x55) == RD(HD_B0, 0x16) && g_aud == RD(0, 0x55) && dr_fp_aud_holds == 0);
    CHECK("all MAT: a DTS-HD Pc is a change like any other (held, never swapped in)", (MS(30), f2(3, HD_B0, HD_PC)) == RD(HD_B0, 0x16));
    /* DTS-HD without any route (fp_all does not need dts_route's route state) */
    ALL(100); f2(3, HD_B0, HD_PC); MS(30); f2(3, HD_B0, HD_PC);
    CHECK("all DTS-HD: Mamma Mia! (pc 0x4978, 6 ms) held with no route", dr_route == 0 && f1(3, HD_B0, 0x4978) == RD(HD_B0, HD_PC) && (MS(6), f1(3, HD_B0, HD_PC)) == RD(HD_B0, HD_PC) && dr_fp_last_ms == 6);
    CHECK("all DTS-HD: MA -> HRA (Pc 0x311) is a change (subtype bits count)", (MS(30), f2(3, HD_B0, 0x311)) == RD(HD_B0, HD_PC) && (MS(101), f2(3, HD_B0, 0x311)) == RD(HD_B0, 0x311));
    /* pause / null bursts are not defended: the format after them passes at once */
    ALL(150); f2(3, HD_B0, HD_PC); MS(30);
    CHECK("all: DTS-HD -> pause bursts (Pc 3) held, then passed", f2(3, HD_B0, 3) == RD(HD_B0, HD_PC) && (MS(151), f2(3, HD_B0, 3)) == RD(HD_B0, 3));
    CHECK("all: pause -> DTS-HD passes at once", (MS(30), f2(3, HD_B0, HD_PC)) == RD(HD_B0, HD_PC) && dr_fp_events == 1);
    ALL(150); f2(3, HD_B0, 0x18); MS(30);
    CHECK("all: an unknown type or an error-flag Pc is never defended", f2(3, HD_B0, 1) == RD(HD_B0, 1) && (ALL(150), f2(3, HD_B0, 0x91), MS(30), f2(3, HD_B0, 1)) == RD(HD_B0, 1) && dr_fp_events == 0);
    /* switches */
    ALL(0); f2b(2, 1, 2, 1); MS(30);
    CHECK("all with fp_hold_ms=0: nothing held", f2b(2, 0x18, 2, 0x18) && dr_fp_events == 0);
    ALL(150); f2b(2, 1, 2, 1); MS(30); dr_enabled = 0;
    CHECK("all: enabled=0 passes", f2b(2, 0x18, 2, 0x18) && f1(3, 2, 0x18) == RD(2, 0x18) && dr_fp_events == 0);
    ALL(150); f2b(2, 1, 2, 1); MS(30);
    CHECK("all: another port is neither recorded nor held", f2g(2, 0, 2, 0x18, 2, 0x18) == RD(2, 0x18) && g_aud == RD(2, 0x18) && f2b(2, 1, 2, 1) && dr_fp_events == 0);
    ALL(150); f2b(2, 1, 2, 1); MS(30); f2b(2, 0x18, 2, 1); dr_fp_all = 0; MS(30);
    CHECK("all: fp_all to 0 mid-run passes at once and forgets", f2b(2, 0x18, 2, 0x18) && dr_fpg_have[FP_TOP] == 0 && dr_fpg_dev_ns[FP_AUD] == 0);
    /* both on: the library case end to end. PCM plant, then AC-3 with a fake, then PCM again */
    ALL(150); dr_fp_pcm = 1;
    CHECK("all + pcm: PCM plant reads 0; AC-3 fake held; PCM plant after the stop reads 0",
          f2b(0, 1, 0, 0) && (MS(30), f2b(2, 1, 2, 1)) && (MS(30), f2b(2, 0x18, 2, 1)) && (MS(30), f2b(2, 1, 2, 1)) &&
          (MS(30), f2b(0, 1, 0, 0)) && dr_fp_expired == 0);
    CHECK("all + pcm: both copies of Pc always written alike", fp_split == 0);

    /* 11e. R (rec): recovery of a stalled DTS-HD route. TV 2026-12-12: Kodi closed its sink 60 s into a pause; HDMI_IN_0
     * ES type 17 -> 0 / check 1 -> 0 and INCTRL_11 state 2 -> 3; on resume HDMI_IN_0 back on 17 / 1, INCTRL_11 stays 3.
     * rs(state, mute, in bytes, ES type, check) = one poll 250 ms after the last; returns the action. */
#define RS(st, mu, inb, es, ck) (fake_ns += 250000000UL, rin = (struct dr_rec_in){st, 0x100, mu, inb, es, ck, 1}, dr_rec_step(&rin, fake_ns))
#define RNEW(mode) (reset(), dr_rec = (mode), dr_rec_new_route(fake_ns))
    { struct dr_rec_in rin; int i, ok;
    strcpy(dr_buf, "===== INCTRL_11(0x5c) \n= Module State            : 3 \n= Processing byte         : 1024 \n"
                   "= inbyte/outbyte          : 6270976/6270000 \n= input steam type        : 0x100 \n"
                   "= Mute                    : 0 \n= inbyte/outbyte (Only ES)   : 77/5 \n= ES data type               : 17 \n"
                   "= Check data type            : 1 \n= pre buffer is not set \n");
    CHECK("rec: status fields parse (first of a/b, hex, key with brackets, missing key)",
          dr_field("Module State") == 3 && dr_field("inbyte/outbyte") == 6270976 && dr_field("input steam type") == 0x100 &&
          dr_field("inbyte/outbyte (Only ES)") == 77 && dr_field("ES data type") == 17 && dr_field("Check data type") == 1 &&
          dr_field("Mute") == 0 && dr_field("Data drop flag") == -1 && dr_field("pre buffer is not set") == -1);
    RNEW(0);
    CHECK("rec=0: a stopped INCTRL_11 is neither counted nor acted on",
          RS(3, 0, 100, 17, 1) == R_NONE && RS(3, 0, 100, 17, 1) == R_NONE && RS(3, 0, 100, 17, 1) == R_NONE && dr_rec_stops == 0);
    RNEW(2);
    for (i = 0, ok = 1; i < 40; i++) ok &= RS(2, 0, 1000 + i * 4096, 17, 1) == R_NONE;
    CHECK("rec=2: normal play (bytes move) does nothing", ok && dr_rec_stops == 0 && dr_rec_starves == 0);
    /* TV 2026-12-12: the sink closes (state 3, no ES data) for 15 s, then data is back */
    for (i = 0, ok = 1; i < 60; i++) ok &= RS(3, 0, 200000, 0, 0) == R_NONE;
    CHECK("rec=2: stopped without ES data waits (one stall counted)", ok && dr_rec_stops == 1 && dr_rs.tries == 0);
    CHECK("rec=2: ES data back -> restart at the first poll", RS(3, 0, 200000, 17, 1) == R_RESTART && dr_rs.tries == 1);
    CHECK("rec=2: running and fed after the restart -> recovered, tries forgotten",
          RS(2, 0, 204096, 17, 1) == R_NONE && dr_rec_recovered == 1 && dr_rs.tries == 0 && dr_rs.kind == 0 &&
          dr_rec_last_ms >= 15000);
    RNEW(2); RS(2, 0, 1000, 17, 1);
    CHECK("rec=2: a stop with ES data present waits rec_ms (500) first",
          RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_RESTART);
    CHECK("rec=2: still stopped -> again after rec_ms, at most rec_max (5) times, then gives up once",
          RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_RESTART &&
          (RS(3, 0, 1000, 17, 1), RS(3, 0, 1000, 17, 1)) == R_RESTART && (RS(3, 0, 1000, 17, 1), RS(3, 0, 1000, 17, 1)) == R_RESTART &&
          (RS(3, 0, 1000, 17, 1), RS(3, 0, 1000, 17, 1)) == R_RESTART && dr_rs.tries == 5 &&
          (RS(3, 0, 1000, 17, 1), RS(3, 0, 1000, 17, 1)) == R_NONE && RS(3, 0, 1000, 17, 1) == R_NONE && dr_rec_gaveup == 1);
    dr_rec_new_route(fake_ns);
    CHECK("rec: a new route (real change) forgets the give-up", dr_rs.tries == 0 && dr_rs.gave_up == 0 &&
          RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_RESTART);
    RNEW(2); RS(2, 0, 1000, 17, 1);
    CHECK("rec=2: muted in state 2 counts as stopped", RS(2, 1, 5000, 17, 1) == R_NONE && RS(2, 1, 9000, 17, 1) == R_NONE &&
          RS(2, 1, 13000, 17, 1) == R_RESTART && dr_rec_stops == 1);
    RNEW(2); RS(2, 0, 1000, 17, 1);
    CHECK("rec=2: running but not fed is counted after rec_ms, not acted on",
          RS(2, 0, 1000, 17, 1) == R_NONE && dr_rec_starves == 0 && RS(2, 0, 1000, 17, 1) == R_NONE && dr_rec_starves == 1 &&
          RS(2, 0, 1000, 17, 1) == R_NONE && RS(2, 0, 1000, 17, 1) == R_NONE && RS(2, 0, 1000, 17, 1) == R_NONE && dr_rs.tries == 0);
    CHECK("rec=2: fed again -> stall over", RS(2, 0, 5000, 17, 1) == R_NONE && dr_rs.kind == 0);
    RNEW(2); RS(2, 0, 1000, 17, 1); rin = (struct dr_rec_in){2, 0x100, 0, 1000, 17, 1, 2};
    CHECK("rec=2: HDMI_IN_0 dropping again (drop flag 2) is W's to fix", (MS(250), dr_rec_step(&rin, fake_ns)) == R_NONE &&
          (MS(250), dr_rec_step(&rin, fake_ns)) == R_NONE && (MS(250), dr_rec_step(&rin, fake_ns)) == R_RESTART && dr_rec_stops == 1);
    RNEW(1); RS(2, 0, 1000, 17, 1);
    for (i = 0, ok = 1; i < 20; i++) ok &= RS(3, 0, 1000, 17, 1) == R_NONE;
    CHECK("rec=1: watch only (counted, never acted on)", ok && dr_rec_stops == 1 && dr_rs.tries == 0);
    RNEW(3); RS(2, 0, 1000, 17, 1);
    CHECK("rec=3: stopped -> restart first, bounce if it is still stalled",
          RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_RESTART &&
          RS(3, 0, 1000, 17, 1) == R_NONE && RS(3, 0, 1000, 17, 1) == R_BOUNCE && dr_rs.bouncing == 1);
    dr_rec_new_route(fake_ns);
    CHECK("rec=3: the route start after a bounce keeps the tries", dr_rs.tries == 2 && dr_rs.bouncing == 0);
    CHECK("rec=3: restarted but not fed -> bounce after rec_ms; then fed -> recovered",
          RS(2, 0, 0, 17, 1) == R_NONE && RS(2, 0, 0, 17, 1) == R_NONE && RS(2, 0, 0, 17, 1) == R_BOUNCE &&
          (dr_rec_new_route(fake_ns), RS(2, 0, 4096, 17, 1)) == R_NONE && RS(2, 0, 8192, 17, 1) == R_NONE &&
          dr_rs.tries == 0 && dr_rec_starves == 1);
    RNEW(3); RS(2, 0, 1000, 17, 1);
    CHECK("rec=3: not fed without ES data waits; bounce when ES data is back",
          RS(2, 0, 1000, 0, 0) == R_NONE && RS(2, 0, 1000, 0, 0) == R_NONE && RS(2, 0, 1000, 0, 0) == R_NONE &&
          RS(2, 0, 1000, 17, 1) == R_BOUNCE);
    RNEW(3); rin = (struct dr_rec_in){3, 0x0, 0, 1000, 17, 1, 1};
    for (i = 0, ok = 1; i < 10; i++) { fake_ns += 250000000UL; ok &= dr_rec_step(&rin, fake_ns) == R_NONE; }
    CHECK("rec: INCTRL_11 not on the HDMI ES input (type != 0x100) is left alone", ok && dr_rec_stops == 0);
    RNEW(2); RS(2, 0, 1000, 17, 1);
    CHECK("rec: no byte counter in the status file -> only the stopped rule", RS(2, 0, -1, 17, 1) == R_NONE &&
          RS(2, 0, -1, 17, 1) == R_NONE && RS(2, 0, -1, 17, 1) == R_NONE && RS(2, 0, -1, 17, 1) == R_NONE && dr_rec_starves == 0 &&
          RS(3, 0, -1, 17, 1) == R_NONE && RS(3, 0, -1, 17, 1) == R_NONE && RS(3, 0, -1, 17, 1) == R_RESTART);
    /* the bounce in A1: DTS-HD is reported as NO_AUDIO until dr_bounce_ns, the route ends and starts again */
    reset(); a1(3, 2, 48000); a1(3, 1, 0); fake_ns += 500000000UL; a1(3, 202, 192000);
    { u32 seq = dr_hd_seq;
    CHECK("bounce: route up before", dr_route == K_HD && a1(3, 202, 192000) == 0x3f8);
    dr_bounce_ns = fake_ns + 500000000UL; fake_ns += 100000000UL;
    CHECK("bounce: DTS-HD reads NO_AUDIO, the route ends", a1(3, 202, 192000) == 1 && dr_route == K_NONE && dr_rec_bounced == 1);
    CHECK("bounce: B1 no longer rewrites", b1(2, 1) == 1);
    fake_ns += 300000000UL;
    CHECK("bounce: still NO_AUDIO inside the window", a1(3, 202, 192000) == 1 && dr_route == K_NONE);
    CHECK("bounce: A2 (decoder_config) is not bounced", a2(3, 202, 192000) == 0x3f8 && (a1(3, 202, 192000), dr_route == K_NONE));
    fake_ns += 200000000UL;
    CHECK("bounce: after the window DTS-HD starts a new route without a lead (W runs again)",
          a1(3, 202, 192000) == 0x3f8 && dr_route == K_HD && dr_hd_seq == seq + 2 && b1(2, 1) == 6);
    dr_bounce_ns = fake_ns + 500000000UL;
    CHECK("bounce: other ports, PCM and TrueHD are not touched",
          a1(2, 202, 192000) == 202 && a1(3, 2, 48000) == 2 && a1(3, 16, 192000) == 16 && dr_rec_bounced == 3);
    } }

    /* 12. BRK handler: B1 hold returns to the caller with x0 = 0; every other hit resumes in its slot */
    reset(); dr_hold = 1;
    { u64 req[16] = {0}; struct target_pt_regs r = {0};
      req[0x48 / 8] = 2; req[0x50 / 8] = 1;
      r.regs[1] = (u64)req; r.regs[0] = 77; r.regs[30] = 0xabc0; r.pc = 0x3000; r.pstate = 5;
      CHECK("BRK: hold -> handled", dr_break(&r, DR_BRK_ESR) == 0);
      CHECK("BRK: hold -> pc = lr, x0 = 0", r.pc == 0xabc0 && r.regs[0] == 0);
      req[0x50 / 8] = 5; r.regs[0] = 77; r.pc = 0x3000;
      dr_break(&r, DR_BRK_ESR);
      CHECK("BRK: no hold -> slot, x0 kept", r.pc == (u64)dr_slots[HOOK_B1] && r.regs[0] == 77);
      r.pc = 0x1000; r.sp = (u64)frame; r.regs[22] = 3;
      dr_break(&r, DR_BRK_ESR);
      CHECK("BRK: A1 -> its slot", r.pc == (u64)dr_slots[HOOK_A1]);
      r.pc = 0x5000;
      CHECK("BRK: not our site -> not handled", dr_break(&r, DR_BRK_ESR) == 1 && r.pc == 0x5000);
      *(u32 *)(handler + 4) = 3; handler[0xea6] = 1; r.regs[20] = r.regs[19] = (u64)handler;
      r.pc = 0x6000;
      CHECK("BRK: F1 -> its slot", dr_break(&r, DR_BRK_ESR) == 0 && r.pc == (u64)dr_slots[HOOK_F1]);
      r.pc = 0x7000;
      CHECK("BRK: F2 -> its slot", dr_break(&r, DR_BRK_ESR) == 0 && r.pc == (u64)dr_slots[HOOK_F2]);
      r.pc = 0x3000; req[0x50 / 8] = 1;
      CHECK("BRK: other ESR -> not handled", dr_break(&r, 0xf2000000U | 0x4c31U) == 1 && r.pc == 0x3000);
      r.pstate = 0;
      CHECK("BRK: from EL0 -> not handled", dr_break(&r, DR_BRK_ESR) == 1);
      r.pstate = 5; dr_armed = 2;
      CHECK("BRK: armed=2 -> slot, no hold", dr_break(&r, DR_BRK_ESR) == 0 && r.pc == (u64)dr_slots[HOOK_B1]);
      dr_armed = 1; }

    /* 13. stress on all cores */
    reset();
    log_kind = calloc((size_t)NT * PER + 2, 1);
    { pthread_t th[NT], mon;
      pthread_create(&mon, 0, monitor, 0);
      for (long i = 0; i < NT; i++) pthread_create(&th[i], 0, worker, (void *)i);
      go = 1;
      for (int i = 0; i < NT; i++) pthread_join(th[i], 0);
      stop_mon = 1; pthread_join(mon, 0);
      CHECK("stress: state holds the newest ticket", (u32)(dr_state >> 32) == dr_ticket);
      CHECK("stress: state kind = newest ticket's verdict", (u32)(dr_state & 3) == log_kind[dr_ticket]);
      CHECK("stress: published ticket never went backwards", mon_backwards == 0);
      printf("     stress: %u publishes, %u stale drops\n", dr_ticket, dr_stale_drops); }

    printf(fails ? "FAILED %d\n" : "ALL OK\n", fails);
    return fails != 0;
}
'''


def cut(src, name):
    """the function `name` from dts_route.c, verbatim (signature line to its closing brace)"""
    m = re.search(r'^static [^\n;]*\b%s\(.*?\n\{' % name, src, re.M | re.S)
    if not m:
        raise AssertionError('%s not found in dts_route.c' % name)
    i, depth = m.end() - 1, 0
    while True:
        c = src[i]
        depth += c == '{'
        depth -= c == '}'
        i += 1
        if depth == 0:
            return src[m.start():i] + '\n'


class DtsRouteDefaults(unittest.TestCase):
    def test_one_mode_defaults(self):
        """DESIGN.md 6: the module loads in the one always-on mode (core and es_label on), and the counters the TV checks
        reads are exported read-only"""
        with open(SRC) as f:
            src = f.read()
        for name, value in (('dr_core', '1'), ('dr_es_label', '1'), ('dr_hd_lead_ms', '450'), ('dr_b1_mo0', '1'),
                            ('dr_b1_hd_ct', '6'), ('dr_fresh_ms', '2000')):
            self.assertRegex(src, r'static u32 %s = %s;' % (name, value), name)
        for name in ('dr_hra', 'dr_e1_type', 'dr_hd_hold_ms', 'dr_enabled'):
            self.assertRegex(src, r'static u32 %s;' % name, name + ' must default to 0')
        for param, var in (('route', 'dr_route'), ('hd_starts', 'dr_hd_seq'), ('core_starts', 'dr_core_seq')):
            self.assertRegex(src, r'\{"%s", &__this_module, &uint_ops, 0444, -1, 0, &%s\}' % (param, var), param)

    def test_tv_helper_on_is_auto(self):
        """`dts_route_tv.sh on` sets core=1 es_label=1; `on hd` is the DTS-HD-only rollback"""
        sh = os.path.join(ROOT, 'tv', 'dts_route_tv.sh')
        with open(sh) as f:
            body = f.read()
        on = body[body.index('\non)'):]
        on = on[:on.index(';;\n', on.index('esac')) + 3]
        self.assertIn('shift; c=1; e=1', on)
        self.assertRegex(on, r'hd\) c=0; e=0 ;;')
        self.assertIn('echo $c > $P/core; echo $e > $P/es_label; echo 1 > $P/enabled', on)


BOOT = os.path.join(ROOT, 'tv', 'dts_route_boot.sh')

# Stub commands for tv/dts_route_boot.sh. State lives in $STUB: `scenario` (dry=ok|refuse, armed=1|2, patches=ok|fail|
# never), `calls` (one line per stub call), `die_at` (sleep kills the boot script once uptime reaches it: a TV crash).
STUBS_SH = {
    'insmod': r"""#!/bin/sh
echo "insmod $*" >> "$STUB/calls"
. "$STUB/scenario"
case "$*" in
*dry=1*) if [ "$dry" = ok ]; then echo "dts_route: checks OK" >> "$KMSG"; echo "dts_route: dry run: nothing written; the load fails on purpose (-EAGAIN)" >> "$KMSG";
         else echo "dts_route: REFUSED: not the analysed code (decoder_config)" >> "$KMSG"; fi; exit 1 ;;
*) mkdir -p "$P"; echo "$armed" > "$P/armed"; echo 1 > "$P/worker"; echo 0 > "$P/enabled"; echo 1 > "$P/core"; echo 1 > "$P/es_label"
   [ "$oldmod" = 1 ] || { echo 0 > "$P/fp_hold_ms"; echo 0 > "$P/fp_all"; echo 0 > "$P/fp_pcm"; echo 0 > "$P/rec"; }
   echo "dts_route: armed: 5 hooks" >> "$KMSG"; [ "$armed" = 1 ] ;;
esac
""",
    'dmesg': '#!/bin/sh\ncat "$KMSG"\n',
    'systemctl': r"""#!/bin/sh
echo "systemctl $*" >> "$STUB/calls"
. "$STUB/scenario"
case "$1" in
start) case "$patches" in ok) echo active > "$STUB/unit"; echo "Patched audio services active" >> "$PLOG" ;;
       fail) echo inactive > "$STUB/unit"; echo "ERROR: receiver check failed" >> "$PLOG" ;; *) echo active > "$STUB/unit" ;; esac ;;
stop) echo inactive > "$STUB/unit" ;;
is-active) [ "$(cat "$STUB/unit" 2>/dev/null)" = active ] ;;
esac
""",
    'sleep': r"""#!/bin/sh
u=$(cut -d. -f1 "$UPTIME"); u=$((u + ${1%%.*})); echo "$u.00 0.00" > "$UPTIME"
d=$(cat "$STUB/die_at" 2>/dev/null); [ -n "$d" ] && [ "$u" -ge "$d" ] && kill -9 $PPID
exit 0
""",
    'sync': '#!/bin/sh\nexit 0\n',
    'setsid': '#!/bin/sh\necho "setsid $*" >> "$STUB/calls"\nexit 0\n',
}


class DtsRouteBoot(unittest.TestCase):
    """tv/dts_route_boot.sh (docs/DESIGN.md section 7): boot start with a crash guard and a stock fallback, on stub commands"""

    def setUp(self):
        self.t = tempfile.mkdtemp()
        j = lambda *a: os.path.join(self.t, *a)
        self.dir, self.stub, self.sysmod, self.lgd = j('dts_route'), j('stub'), j('sys', 'module'), j('lgd')
        self.p = os.path.join(self.sysmod, 'dts_route', 'parameters')
        for d in (os.path.join(self.dir, 'tv'), self.stub, self.sysmod, self.lgd, j('unit'), j('bin')):
            os.makedirs(d)
        for f in ('dts_route.ko', 'tv/patches_only.py'):
            open(os.path.join(self.dir, f), 'w').close()
        open(os.path.join(self.lgd, 'lg-hdmi-dts.py'), 'w').close()
        open(os.path.join(self.lgd, 'disabled'), 'w').close()
        for name, body in STUBS_SH.items():
            with open(j('bin', name), 'w') as f:
                f.write(body)
            os.chmod(j('bin', name), 0o755)
        self.env = dict(os.environ, PATH=j('bin') + ':' + os.environ['PATH'], STUB=self.stub, DIR=self.dir, P=self.p,
                        SYSMOD=self.sysmod, UPTIME=j('uptime'), UNIT_DIR=j('unit'), PLOG=j('plog'), LGD=self.lgd,
                        KMSG=j('kmsg'), STABLE_S='120', MAX_FAILS='2', PATCH_WAIT_S='900')
        open(j('kmsg'), 'w').close()
        self.scenario()

    def tearDown(self):
        shutil.rmtree(self.t)

    def scenario(self, dry='ok', armed='1', patches='ok'):
        with open(os.path.join(self.stub, 'scenario'), 'w') as f:
            f.write('dry=%s\narmed=%s\npatches=%s\n' % (dry, armed, patches))

    def boot(self, uptime=20):
        with open(self.env['UPTIME'], 'w') as f:
            f.write('%d.00 0.00\n' % uptime)
        if os.path.exists(os.path.join(self.stub, 'calls')):
            os.unlink(os.path.join(self.stub, 'calls'))
        if os.path.isdir(os.path.join(self.sysmod, 'dts_route')):       # a reboot unloads the module
            shutil.rmtree(os.path.join(self.sysmod, 'dts_route'))
        return subprocess.run([os.environ.get('BOOT_SH', 'sh'), BOOT], env=self.env, capture_output=True, text=True, timeout=60)

    def read(self, *path, default=None):
        f = os.path.join(*path)
        if not os.path.exists(f):
            return default
        with open(f) as h:
            return h.read()

    def calls(self):
        return self.read(self.stub, 'calls', default='')

    def param(self, name):
        return self.read(self.p, name, default='').strip()

    def test_normal_boot(self):
        self.boot()
        c = self.calls()
        self.assertIn('insmod %s/dts_route.ko dry=1' % self.dir, c)
        self.assertEqual(c.count('insmod'), 2)
        self.assertLess(c.index('systemctl start --no-block dts-route-patches.service'), c.index('dry=1'))
        self.assertEqual(self.param('enabled'), '1', self.read(self.dir, 'boot.log'))
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'state', 'pending')))
        self.assertEqual(self.read(self.dir, 'state', 'fails').strip(), '0')
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'disabled')))
        log = self.read(self.dir, 'boot.log')
        self.assertIn('dry run OK', log)
        self.assertIn('enabled=1 core=1 es_label=1', log)
        self.assertIn('crash guard cleared', log)
        self.assertTrue(os.path.exists(os.path.join(self.t, 'unit', 'dts-route-patches.service')))
        self.assertEqual(self.param('fp_hold_ms'), '150')
        self.assertEqual(self.param('fp_all'), '1')
        self.assertEqual(self.param('fp_pcm'), '1')
        self.assertEqual(self.param('rec'), '2')
        self.assertIn('fp_hold_ms=150 fp_all=1 fp_pcm=1 rec=2', log)

    def test_fp_hold_ms_override_and_old_module(self):
        self.env.update(FP_HOLD_MS='0', FP_ALL='0', FP_PCM='0', REC='0')
        self.boot()
        self.assertEqual(self.param('fp_hold_ms'), '0')
        self.assertEqual(self.param('fp_all'), '0')
        self.assertIn('fp_hold_ms=0 fp_all=0 fp_pcm=0 rec=0', self.read(self.dir, 'boot.log'))
        for k in ('FP_HOLD_MS', 'FP_ALL', 'FP_PCM', 'REC'):
            del self.env[k]
        with open(os.path.join(self.stub, 'scenario'), 'a') as f:
            f.write('oldmod=1\n')
        self.boot()
        self.assertEqual(self.param('enabled'), '1')
        self.assertEqual(self.param('fp_hold_ms'), '')
        self.assertIn('fp_hold_ms=- fp_all=- fp_pcm=- rec=- ', self.read(self.dir, 'boot.log'))

    def test_earc_early_started_after_arming(self):
        open(os.path.join(self.dir, 'tv', 'earc_early.sh'), 'w').close()
        self.boot()
        c = self.calls()
        self.assertIn('setsid nohup sh %s/tv/earc_early.sh' % self.dir, c)
        self.assertLess(c.index('insmod %s/dts_route.ko\n' % self.dir), c.index('setsid'))

    def test_kill_switch(self):
        with open(os.path.join(self.dir, 'disabled'), 'w') as f:
            f.write('off by hand\n')
        self.boot()
        self.assertEqual(self.calls(), '')
        self.assertIn('disabled (off by hand', self.read(self.dir, 'boot.log'))

    def test_dry_run_refused_is_stock_and_disables(self):
        self.scenario(dry='refuse')
        self.boot()
        c = self.calls()
        self.assertEqual(c.count('insmod'), 1)
        self.assertIn('systemctl stop dts-route-patches.service', c)
        self.assertFalse(os.path.exists(os.path.join(self.t, 'unit', 'dts-route-patches.service')))
        self.assertIn('dry run refused', self.read(self.dir, 'disabled'))
        self.boot()
        self.assertEqual(self.calls(), '', 'a disabled boot must start nothing')

    def test_not_armed_is_stock_and_disables(self):
        self.scenario(armed='2')
        self.boot()
        self.assertEqual(self.param('enabled'), '0')
        self.assertIn('systemctl stop', self.calls())
        self.assertIn('did not arm', self.read(self.dir, 'disabled'))
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'state', 'pending')))

    def test_earc_hold_loaded(self):
        os.makedirs(os.path.join(self.sysmod, 'earc_hold'))
        self.boot()
        self.assertEqual(self.calls(), '')
        self.assertIn('earc_hold', self.read(self.dir, 'disabled'))

    def test_lg_hdmi_dts_watcher_enabled(self):
        os.unlink(os.path.join(self.lgd, 'disabled'))
        self.boot()
        self.assertEqual(self.calls(), '')
        self.assertIn("lg-hdmi-dts's own boot start", self.read(self.dir, 'disabled'))

    def test_patches_unit_fails(self):
        self.scenario(patches='fail')
        self.boot()
        self.assertEqual(self.param('enabled'), '0')
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'disabled')), 'receiver trouble must not disable boot')
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'state', 'pending')))
        self.assertIn('patches unit ended', self.read(self.dir, 'boot.log'))

    def test_receiver_off_long_wait_not_a_failed_boot(self):
        self.scenario(patches='never')
        self.env['PATCH_WAIT_S'] = '600'
        self.boot()
        self.assertEqual(self.param('enabled'), '0')
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'state', 'pending')))
        self.assertEqual(self.read(self.dir, 'state', 'fails').strip(), '0')
        self.assertIn('patches not active', self.read(self.dir, 'boot.log'))
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'disabled')))

    def test_crash_loop_ends_stock(self):
        """the TV dies 30 s after enabled=1 on every boot: boot 3 must start nothing"""
        die = os.path.join(self.stub, 'die_at')
        with open(die, 'w') as f:
            f.write('60\n')
        self.boot()
        self.assertEqual(self.param('enabled'), '1')
        self.assertIn('enable', self.read(self.dir, 'state', 'pending'))
        self.boot()
        self.assertIn('failed boot 1 of 2', self.read(self.dir, 'boot.log'))
        self.assertEqual(self.calls().count('insmod'), 2)
        self.boot()
        self.assertIn('2 failed boots', self.read(self.dir, 'disabled'))
        self.assertEqual(self.calls(), '')
        os.unlink(die)

    def test_one_failed_boot_then_good(self):
        os.makedirs(os.path.join(self.dir, 'state'))
        with open(os.path.join(self.dir, 'state', 'pending'), 'w') as f:
            f.write('enable 40\n')
        self.boot()
        self.assertIn('failed boot 1 of 2', self.read(self.dir, 'boot.log'))
        self.assertEqual(self.param('enabled'), '1')
        self.assertEqual(self.read(self.dir, 'state', 'fails').strip(), '0')

    def test_hook_text(self):
        """the init.d hook written by `boot install`: kill switch checked, script backgrounded (init.d runs in order)"""
        with open(os.path.join(ROOT, 'tv', 'dts_route_tv.sh')) as f:
            body = f.read()
        hook = re.search(r"printf '(#!/bin/sh\\n# dts_route boot start.*?)' ", body).group(1)
        self.assertIn('[ -f %s/disabled ] || setsid nohup sh %s/tv/dts_route_boot.sh', hook)
        self.assertIn('</dev/null &\\nexit 0\\n', hook)
        self.assertIn('HOOK36=/var/lib/webosbrew/init.d/36-dts-route', body)
        self.assertRegex(body, r'undo\)(.|\n)*rm -f \$HOOK36')


@unittest.skipUnless(shutil.which('cc'), 'cc missing')
class DtsRouteState(unittest.TestCase):
    def test_route_state(self):
        with open(SRC) as f:
            src = f.read()
        body = STUBS + ''.join(cut(src, f) for f in FUNCS) + DRIVER
        with tempfile.TemporaryDirectory() as d:
            c, exe = os.path.join(d, 't.c'), os.path.join(d, 't')
            with open(c, 'w') as f:
                f.write(body)
            b = subprocess.run(['cc', '-std=gnu11', '-O2', '-Wall', '-Werror', '-Wno-unused-function', '-Wno-unused-variable', '-pthread',
                                '-o', exe, c], capture_output=True, text=True)
            self.assertEqual(b.returncode, 0, b.stderr)
            r = subprocess.run([exe], capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('ALL OK', r.stdout)


if __name__ == '__main__':
    unittest.main()
