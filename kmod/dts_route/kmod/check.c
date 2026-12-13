/* SPDX-License-Identifier: GPL-2.0-only */
/* Offline check of dts_route's sites against the C1 03.53.45 captures (host program).
 *   check KALLSYMS DUMP DUMP_BASE_HEX [NAME...]
 * KALLSYMS = live /proc/kallsyms capture; DUMP = raw kernel text from DUMP_BASE (aud_a60000.bin). A NAME given as
 * "dump:PATH:BASE_HEX" adds another raw text dump (rx_7c0000.bin, the HDMI receiver driver).
 * For every DR_FUNCTIONS row: the name is in kallsyms exactly once, its size up to the next kernel
 * symbol equals the row's instruction count, and, if it lies in the dump, its shape equals the
 * row's (else "not in dump": the row's shape is earc_route's C1 measurement, checked on the TV
 * by the module itself). For every hook: function + offset == the pinned VA and, in the dump,
 * the stock word. Each extra NAME (direct imports, DR_EXTRA_LOOKUPS) must be in kallsyms once;
 * a NAME given as "ksymtab:foo" must have __ksymtab_foo (exported, so the loader resolves it).
 * Exit 0 only if every check passes. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned char u8;
typedef unsigned int u32;
typedef unsigned long long u64;
struct earc_code { u64 address; const u32 *words; u32 count; };
#include "shape.h"
#include "sites.h"

static struct sym { u64 a; char n[128]; int module; } *syms;
static size_t nsyms;
static struct region { u8 *data; long size; u64 base; } regions[4];
static int nregions;

static int add_region(const char *path, const char *base)
{
    FILE *f = fopen(path, "rb");
    struct region *r = &regions[nregions];
    if (!f || nregions == 4) { perror(path); return -1; }
    fseek(f, 0, SEEK_END); r->size = ftell(f); fseek(f, 0, SEEK_SET);
    r->data = malloc(r->size);
    if (fread(r->data, 1, r->size, f) != (size_t)r->size) { perror("read"); return -1; }
    fclose(f);
    r->base = strtoull(base, 0, 16);
    nregions++;
    return 0;
}

/* the dump bytes of [a, end), or 0 if no dump holds all of it */
static const u8 *in_dump(u64 a, u64 end)
{
    int i;
    for (i = 0; i < nregions; i++)
        if (a >= regions[i].base && end <= regions[i].base + (u64)regions[i].size) return regions[i].data + (a - regions[i].base);
    return 0;
}

static size_t lookup(const char *name, u64 *addr)
{
    size_t i, found = 0;
    for (i = 0; i < nsyms; i++)
        if (!syms[i].module && !strcmp(syms[i].n, name)) { found++; *addr = syms[i].a; }
    return found;
}

static u64 next_symbol(u64 a)
{
    u64 end = 0;
    size_t i;
    for (i = 0; i < nsyms; i++)
        if (!syms[i].module && syms[i].a > a && (!end || syms[i].a < end)) end = syms[i].a;
    return end;
}

int main(int argc, char **argv)
{
    FILE *f;
    char line[512];
    int i, fail = 0;
    u64 fa[EF_COUNT];

    if (argc < 4) { fprintf(stderr, "usage: check KALLSYMS DUMP BASE [NAME...]\n"); return 2; }
    if (!(f = fopen(argv[1], "r"))) { perror(argv[1]); return 2; }
    syms = calloc(400000, sizeof *syms);
    while (fgets(line, sizeof line, f) && nsyms < 400000) {
        unsigned long long a; char t; char n[128];
        if (sscanf(line, "%llx %c %127s", &a, &t, n) != 3) continue;
        syms[nsyms].a = a; strcpy(syms[nsyms].n, n); syms[nsyms].module = strchr(line, '[') != 0; nsyms++;
    }
    fclose(f);
    if (add_region(argv[2], argv[3])) return 2;
    for (i = 4; i < argc; i++)
        if (!strncmp(argv[i], "dump:", 5)) {
            char path[400], *colon;
            snprintf(path, sizeof path, "%s", argv[i] + 5);
            if (!(colon = strrchr(path, ':'))) { fprintf(stderr, "bad %s\n", argv[i]); return 2; }
            *colon = 0;
            if (add_region(path, colon + 1)) return 2;
        }

    printf("functions (name, address, instructions, shape):\n");
    for (i = 0; i < EF_COUNT; i++) {
        u64 a = 0, end;
        size_t n = lookup(dr_functions[i].name, &a);
        u32 count;
        fa[i] = 0;
        if (n != 1) { printf("  FAIL %-40s found %zu times in kallsyms\n", dr_functions[i].name, n); fail = 1; continue; }
        fa[i] = a;
        end = next_symbol(a);
        count = (u32)((end - a) / 4);
        if (count != dr_functions[i].count) {
            printf("  FAIL %-40s %llx size %u != %u\n", dr_functions[i].name, a, count, dr_functions[i].count);
            fail = 1;
            continue;
        }
        if (in_dump(a, end)) {
            struct earc_code c = {a, (const u32 *)in_dump(a, end), count};
            struct earc_scan s;
            earc_scan(&c, 0, 0, &s);
            printf("  %s %-40s %llx %4u 0x%08x%s\n", s.shape == dr_functions[i].shape ? "ok  " : "FAIL",
                   dr_functions[i].name, a, count, s.shape,
                   s.shape == dr_functions[i].shape ? " (dump)" : " (dump; table differs)");
            if (s.shape != dr_functions[i].shape) fail = 1;
        } else {
            printf("  ok   %-40s %llx %4u 0x%08x (not in dump: earc_route's C1 shape, checked at load)\n",
                   dr_functions[i].name, a, count, dr_functions[i].shape);
        }
    }
    printf("hooks (tag, site, word):\n");
    for (i = 0; i < HOOK_COUNT; i++) {
        const struct dr_hook *h = &dr_hooks[i];
        u64 site = fa[h->function] + h->offset;
        u32 w;
        if (!fa[h->function] || site != h->va || h->offset + 4 > 4 * dr_functions[h->function].count) {
            printf("  FAIL %s %s+0x%x = %llx, pinned %llx\n", h->tag, dr_functions[h->function].name, h->offset, site, h->va);
            fail = 1;
            continue;
        }
        if (!in_dump(site, site + 4)) { printf("  FAIL %s site %llx not in dump\n", h->tag, site); fail = 1; continue; }
        memcpy(&w, in_dump(site, site + 4), 4);
        printf("  %s %s %s+0x%x = %llx word %08x (want %08x)\n", w == h->word ? "ok  " : "FAIL", h->tag,
               dr_functions[h->function].name, h->offset, site, w, h->word);
        if (w != h->word) fail = 1;
    }
    printf("names:\n");
#define DR_EXTRA(name) { u64 a = 0; size_t n = lookup(#name, &a); printf("  %s %-40s %llx (kallsyms_lookup_name)\n", n == 1 ? "ok  " : "FAIL", #name, a); if (n != 1) fail = 1; }
    DR_EXTRA_LOOKUPS(DR_EXTRA)
    for (i = 4; i < argc; i++) {
        const char *name = argv[i];
        int ksym = !strncmp(name, "ksymtab:", 8);
        char k[160];
        u64 a = 0, ka = 0;
        size_t n, kn = 1;
        if (!strncmp(name, "dump:", 5)) continue;
        if (ksym) name += 8;
        n = lookup(name, &a);
        if (ksym) { snprintf(k, sizeof k, "__ksymtab_%s", name); kn = lookup(k, &ka); }
        printf("  %s %-40s %llx%s\n", n == 1 && kn == 1 ? "ok  " : "FAIL", name, a,
               ksym ? (kn == 1 ? " (exported: __ksymtab entry)" : " (NOT exported)") : "");
        if (n != 1 || kn != 1) fail = 1;
    }
    printf("%s\n", fail ? "CHECK FAILED" : "CHECK OK");
    return fail;
}
