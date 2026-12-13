#!/bin/sh
# dts_route_boot.sh: start the DTS route at TV boot (LG C1, root, busybox sh), with a stock fallback.
# Started in the background by the Homebrew Channel hook /var/lib/webosbrew/init.d/36-dts-route, which
# `dts_route_tv.sh boot install` writes. Design: docs/DESIGN.md section 7.
#
# Order: crash guard -> preconditions -> lg-hdmi-dts patches without the watcher (transient unit) -> dts_route.ko
# dry run -> insmod (armed, enabled=0) -> earc_early.sh (Dolby hold) -> wait for the patches -> enabled=1.
# Any failure before enabled=1 leaves the TV stock: module not loaded (or loaded inert, enabled=0), patches unit
# stopped (its ExecStopPost restores the stock audio files), earc_early not started.
#
# Crash guard: before each risky stage (arming the BRK hooks, enabling the route) the script writes state/pending and
# syncs; it removes it once the stage has run STABLE_S seconds. A boot that finds state/pending counts a failed boot;
# MAX_FAILS consecutive failed boots write `disabled` and the TV boots stock from then on (`dts_route_tv.sh boot on`
# clears it). A stage that fails cleanly (dry run refused, armed != 1, earc_hold loaded) writes `disabled` at once:
# it would fail the same way on every boot.
# Kill switch: the file `disabled` in DIR (`dts_route_tv.sh boot off`). Log: DIR/boot.log (persistent, <= 64 KB).
#
# Desk test: test/test_dts_route.py runs this script with stub commands; every path below can be overridden.
DIR=${DIR:-/var/lib/webosbrew/dts_route}
P=${P:-/sys/module/dts_route/parameters}
SYSMOD=${SYSMOD:-/sys/module}
UPTIME=${UPTIME:-/proc/uptime}
UNIT_DIR=${UNIT_DIR:-/run/systemd/system}
PLOG=${PLOG:-/tmp/dts_route_patches.log}
LGD=${LGD:-/var/lib/webosbrew/lg-hdmi-dts}
KMSG=${KMSG:-/dev/kmsg}
STABLE_S=${STABLE_S:-120}
MAX_FAILS=${MAX_FAILS:-2}
PATCH_WAIT_S=${PATCH_WAIT_S:-900}   # give up enabling after this long without active patches (receiver off at boot)
UNIT=dts-route-patches.service
ST=$DIR/state
LOG=$DIR/boot.log

up() { cut -d. -f1 "$UPTIME"; }
log() {
    [ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 65536 ] && mv -f "$LOG" "$LOG.1"
    echo "$(date '+%F %T' 2>/dev/null) up=$(up) $*" >> "$LOG"
}
disable() { echo "$*" > "$DIR/disabled"; sync; log "DISABLED: $* (TV stays stock; re-enable: dts_route_tv.sh boot on)"; }
early_pids() { for q in $(ls /proc 2>/dev/null | grep -E '^[0-9]+$'); do case "$(tr '\0' ' ' 2>/dev/null < /proc/$q/cmdline)" in "sh "*earc_early.sh*) echo $q;; esac; done; }
stock() {   # undo everything this boot did, leave the TV as stock
    [ -w "$P/enabled" ] && echo 0 > "$P/enabled"
    for q in $(early_pids); do kill $q 2>/dev/null; done
    systemctl is-active -q $UNIT 2>/dev/null && systemctl stop $UNIT
    rm -f "$UNIT_DIR/$UNIT"
    log "stock: route off, patches unit stopped (stock audio files restored by its stop)"
}
stage() {   # stage NAME: mark a risky stage as running (counted if the TV dies before stable)
    echo "$1 $(up)" > "$ST/pending"; sync
}
stable() {  # stable: wait STABLE_S with the module still armed, then clear the mark and the failure count
    t=$(( $(up) + STABLE_S ))
    while [ "$(up)" -lt $t ]; do sleep 5; done
    if [ "$(cat "$P/armed" 2>/dev/null)" = 1 ]; then rm -f "$ST/pending"; echo 0 > "$ST/fails"; sync; return 0; fi
    return 1
}

mkdir -p "$ST"
[ -f "$DIR/disabled" ] && { log "boot: disabled ($(cat "$DIR/disabled")), nothing started"; exit 0; }
fails=$(cat "$ST/fails" 2>/dev/null); fails=${fails:-0}
if [ -f "$ST/pending" ]; then
    fails=$((fails + 1)); echo $fails > "$ST/fails"
    log "boot: the previous boot did not finish stage '$(cut -d' ' -f1 "$ST/pending")' (failed boot $fails of $MAX_FAILS)"
    rm -f "$ST/pending"; sync
fi
[ "$fails" -ge "$MAX_FAILS" ] && { disable "$fails failed boots in a row"; exit 0; }
log "boot: start (fails $fails)"

# preconditions: nothing else on B1's site, lg-hdmi-dts's own watcher off, our files present
[ -d "$SYSMOD/earc_hold" ] && { disable "earc_hold.ko is loaded (same site as B1)"; exit 0; }
[ -d "$SYSMOD/dts_route" ] && { log "boot: dts_route already loaded, nothing to do"; exit 0; }
[ -f "$DIR/dts_route.ko" ] && [ -f "$DIR/tv/patches_only.py" ] || { disable "files missing in $DIR"; exit 0; }
[ -f "$LGD/lg-hdmi-dts.py" ] || { disable "lg-hdmi-dts not installed at $LGD"; exit 0; }
[ -f "$LGD/disabled" ] || { disable "lg-hdmi-dts's own boot start is on (its watcher would run too)"; exit 0; }

# 1. lg-hdmi-dts's patches without its watcher (waits by itself for the audio services and the receiver)
: > "$PLOG"
printf '[Unit]\nDescription=lg-hdmi-dts patches without its watcher (dts_route.ko routes)\n[Service]\nType=simple\nExecStart=/bin/sh -c "exec /usr/bin/python -Bu %s/tv/patches_only.py serve >>%s 2>&1"\nExecStopPost=/bin/sh -c "exec /usr/bin/python -Bu %s/tv/patches_only.py restore >>%s 2>&1"\nTimeoutStopSec=75s\nRestart=no\n' "$DIR" "$PLOG" "$DIR" "$PLOG" > "$UNIT_DIR/$UNIT"
systemctl daemon-reload && systemctl start --no-block $UNIT || { log "boot: cannot start $UNIT"; stock; exit 0; }
log "boot: patches unit started"

# 2. dry run: every site and shape check, nothing written
mark="dts_route_boot: dry run $$ $(up)"
echo "$mark" 2>/dev/null > "$KMSG"
insmod "$DIR/dts_route.ko" dry=1 2>/dev/null
verdict=$(dmesg | sed -n "/$mark/,\$p" | grep 'dts_route:' | tail -2 | tr '\n' ' ')
case "$verdict" in
*"dry run: nothing written"*) log "boot: dry run OK" ;;
*) log "boot: dry run refused: $verdict"; stock; disable "dry run refused (firmware or kernel changed?)"; exit 0 ;;
esac

# 3. arm (enabled=0: every hook passes through)
stage arm
insmod "$DIR/dts_route.ko" 2>/dev/null
if [ "$(cat "$P/armed" 2>/dev/null)" != 1 ]; then
    log "boot: not armed (armed=$(cat "$P/armed" 2>/dev/null)): $(dmesg | grep 'dts_route:' | tail -1)"
    stock; rm -f "$ST/pending"; disable "module did not arm"; exit 0
fi
log "boot: armed, worker=$(cat "$P/worker")"
[ -f "$DIR/tv/earc_early.sh" ] && { setsid nohup sh "$DIR/tv/earc_early.sh" >/dev/null 2>&1 </dev/null & log "boot: earc_early started (Dolby hold on dts_route)"; }

# 4. enable once the patches are in place (DTS advertised, ahdmi deferral present)
t=$(( $(up) + PATCH_WAIT_S )); armed_ok=$(( $(up) + STABLE_S ))
until grep -q 'Patched audio services active' "$PLOG" 2>/dev/null; do
    # the arm stage has held STABLE_S: clear its mark, so a long wait (receiver off) is not counted as a failed boot
    if [ -f "$ST/pending" ] && [ "$(up)" -ge $armed_ok ] && [ "$(cat "$P/armed" 2>/dev/null)" = 1 ]; then
        rm -f "$ST/pending"; echo 0 > "$ST/fails"; sync
    fi
    if ! systemctl is-active -q $UNIT 2>/dev/null; then
        log "boot: patches unit ended ($(tail -1 "$PLOG" 2>/dev/null)); route stays off (enabled=0), TV stock"
        stable >/dev/null; exit 0
    fi
    if [ "$(up)" -ge $t ]; then
        log "boot: patches not active after ${PATCH_WAIT_S}s (receiver off?); route stays off. Later: dts_route_tv.sh on"
        stable >/dev/null; exit 0
    fi
    sleep 5
done
stage enable
# F1 / F2 hold through a fake IEC 61937 preamble in DTS-HD (docs/DESIGN.md section 8; TV 2026-12-12: the
# detector was out 6 ms, no mute, no eARC underflow); 0 = off. Older modules have no such parameter: skipped.
# fp_all / fp_pcm (docs/DESIGN.md section 8; TV 2026-12-12): the hold for every compressed format (150 ms covers a MAT
# fake) and the PCM lock. Modules without these parameters keep the DTS-HD-only rule.
[ -w "$P/fp_hold_ms" ] && echo "${FP_HOLD_MS:-150}" > "$P/fp_hold_ms"
[ -w "$P/fp_all" ] && echo "${FP_ALL:-1}" > "$P/fp_all"
[ -w "$P/fp_pcm" ] && echo "${FP_PCM:-1}" > "$P/fp_pcm"
# R (docs/DESIGN.md section 9; TV 2026-12-12): restart INCTRL_11 when the DTS-HD route stalled after a
# Kodi sink close or an Always pause and ES data is back. 0 = off; older modules skip it.
[ -w "$P/rec" ] && echo "${REC:-2}" > "$P/rec"
echo 1 > "$P/enabled"
log "boot: enabled=1 core=$(cat "$P/core") es_label=$(cat "$P/es_label") fp_hold_ms=$(cat "$P/fp_hold_ms" 2>/dev/null || echo -) fp_all=$(cat "$P/fp_all" 2>/dev/null || echo -) fp_pcm=$(cat "$P/fp_pcm" 2>/dev/null || echo -) rec=$(cat "$P/rec" 2>/dev/null || echo -) (route chosen per stream)"
if stable; then log "boot: stable after ${STABLE_S}s; crash guard cleared"; else log "boot: module not armed at the stable check"; stock; fi
exit 0
