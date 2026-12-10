#!/bin/bash
# LAD-FS0-D2-B2 executable rehearsal: ENOSPC/cleanup logic on a real
# tmpfs plus the guest Btrfs usage parser on a realistic fixture.
set -uo pipefail

HERE=${BASH_SOURCE[0]%/*}
GUEST="$HERE/fs0_d2b2_guest.sh"
WORK=${1:-}
if [ -z "$WORK" ]; then
  WORK=$(mktemp -d /tmp/opencode/fs0-d2b2-rehearsal.XXXXXX)
fi
mkdir -p "$WORK/fs"
cat > "$WORK/inner.sh" <<'INNER'
#!/bin/bash
set -uo pipefail
WORK=$1
GUEST=$2
mount -t tmpfs -o size=32M tmpfs "$WORK/fs" || { echo "REHEARSAL mount FAIL"; exit 1; }
ROOT="$WORK/fs/root"
mkdir -p "$ROOT/evidence"
# shellcheck disable=SC1090
source "$GUEST"
ROOT="$WORK/fs/root"
STATE_FILE="$ROOT/evidence/boot1-state.tsv"
PHASE=boot1
TOOL=
BTRFS=/bin/true
mkdir -p "$ROOT/evidence"
: > "$STATE_FILE"
df_avail() { df -B1 "$ROOT" | awk 'NR==2{print $4}'; }
df_used() { df -B1 "$ROOT" | awk 'NR==2{print $3}'; }
N=0
reh() {
  N=$((N + 1))
  if [ "$2" = 0 ]; then
    printf 'REHEARSAL %s PASS %s\n' "$1" "${3:-}"
  else
    printf 'REHEARSAL %s FAIL %s\n' "$1" "${3:-}"
    echo "REHEARSAL_RESULT FAIL"
    exit 1
  fi
}

# --- Btrfs usage parser fixture (btrfs-progs 7.3 format, -b values) ---
USAGE_OUT=$(printf 'Overall:\n\tDevice size:\t\t\t1073741824\n\tDevice allocated:\t\t975175680\n\tDevice unallocated:\t\t97517568\n\tDevice missing:\t\t0\n\tUsed:\t\t\t\t1006632960\n\tFree (estimated):\t\t0\n\tGlobalReserve: Size:536870912, Used:0\nData,single: Size:1005586432, Used:950009856 (94.47%%)\nMetadata,DUP: Size:33554432, Used:5242880 (15.62%%)\nSystem,DUP: Size:8388608, Used:16384 (0.20%%)\n')
v=$(usage_field '^[ ]*Device size:')
[ "$v" = 1073741824 ] && reh parser.device-size 0 "v=$v" || reh parser.device-size 1 "v=$v"
v=$(usage_field '^[ ]*Device unallocated:')
[ "$v" = 97517568 ] && reh parser.device-unallocated 0 "v=$v" || reh parser.device-unallocated 1 "v=$v"
v=$(usage_field '^[ ]*Used:')
[ "$v" = 1006632960 ] && reh parser.used-total 0 "v=$v" || reh parser.used-total 1 "v=$v"
v=$(usage_field 'Free \\(estimated\\):')
[ "$v" = 0 ] && reh parser.free-estimated 0 "v=$v" || reh parser.free-estimated 1 "v=$v"
line=$(printf '%s\n' "$USAGE_OUT" | grep -E '^Data,' | head -1)
case "$line" in *'Used:950009856'*) reh parser.data-line 0 "$line" ;; *) reh parser.data-line 1 "$line" ;; esac
line=$(printf '%s\n' "$USAGE_OUT" | grep -E 'GlobalReserve' | head -1)
case "$line" in *'Used:0'*) reh parser.globalreserve-line 0 "$line" ;; *) reh parser.globalreserve-line 1 "$line" ;; esac

# --- ENOSPC / cleanup scenario on tmpfs (same fill function as guest) ---
# now_ns must exist and measure real elapsed time (B1 defect guard).
t0=$(now_ns); sleep 0.3; t1=$(now_ns)
if [ -n "$t0" ] && [ -n "$t1" ] && [ "$t1" -ge "$t0" ] 2>/dev/null && [ $(( (t1 - t0) / 1000000 )) -ge 200 ]; then
  reh timing.now-ns-measures 0 "elapsed_ms=$(( (t1 - t0) / 1000000 ))"
else
  reh timing.now-ns-measures 1 "t0=$t0 t1=$t1"
fi

make_state "$ROOT/state" >/dev/null 2>&1
reh corpus.create $? "logical=$(tree_du "$ROOT/state")"
dd if=/dev/urandom of="$ROOT/reserve.bin" bs=1M count=8 status=none 2>/dev/null
sync
reh reserve.create $? "size=$(stat -c %s "$ROOT/reserve.bin") alloc=$(du -s -B1 "$ROOT/reserve.bin" | awk '{print $1}')"
manifest_tree "$ROOT/state" "$ROOT/evidence/S0.manifest"
s0_sha=$(manifest_sha "$ROOT/evidence/S0.manifest")
reh manifest.s0 0 "sha=$s0_sha"

: > "$ROOT/filler.bin"
fill_until_enospc "$ROOT/filler.bin" 4194304 2 >/dev/null 2>&1
rc=$?
if [ "$rc" = 12 ]; then reh neg.cap-no-enospc 0 "rc=$rc"; else reh neg.cap-no-enospc 1 "rc=$rc"; fi
fsize=$(stat -c %s "$ROOT/filler.bin")
if [ "$fsize" = 4194304 ]; then reh neg.cap-exact 0 "size=$fsize"; else reh neg.cap-exact 1 "size=$fsize"; fi
rm -f "$ROOT/filler.bin"
manifest_tree "$ROOT/state" "$ROOT/evidence/S0.cap.manifest"
if [ "$(manifest_sha "$ROOT/evidence/S0.cap.manifest")" = "$s0_sha" ]; then
  reh neg.cap-cleanup-intact 0 ""
else
  reh neg.cap-cleanup-intact 1 ""
fi

: > "$ROOT/filler.bin"
avail_before=$(df_avail)
fill_until_enospc "$ROOT/filler.bin" 268435456 2
rc=$?
if [ "$rc" = 10 ]; then reh enospc.confirmed 0 "rc=$rc avail_before=$avail_before avail_now=$(df_avail)"; else reh enospc.confirmed 1 "rc=$rc"; fi
fsize=$(stat -c %s "$ROOT/filler.bin")
if [ "$fsize" -gt 0 ] && [ "$(df_avail)" -lt 4194304 ]; then
  reh enospc.state 0 "filler=$fsize avail=$(df_avail)"
else
  reh enospc.state 1 "filler=$fsize avail=$(df_avail)"
fi

rm -f "$ROOT/reserve.bin"
sync
printf 'write after reserve freed\n' > "$ROOT/after-recovery.txt"
sync
if dd if="$ROOT/after-recovery.txt" of="$ROOT/probe-copy.bin" bs=1K count=1 conv=fsync status=none 2>/dev/null; then
  reh recovery.probe-fsync 0 ""
else
  reh recovery.probe-fsync 1 ""
fi
rm -f "$ROOT/filler.bin"
sync
manifest_tree "$ROOT/state" "$ROOT/evidence/S0.after.manifest"
if [ "$(manifest_sha "$ROOT/evidence/S0.after.manifest")" = "$s0_sha" ]; then
  reh recovery.data-intact 0 ""
else
  reh recovery.data-intact 1 ""
fi
if [ $((avail_before - $(df_avail))) -lt 8388608 ]; then
  reh recovery.space-restored 0 "avail=$(df_avail) before=$avail_before"
else
  reh recovery.space-restored 1 "avail=$(df_avail) before=$avail_before"
fi

printf 'tamper\n' >> "$ROOT/state/config/notes.txt"
manifest_tree "$ROOT/state" "$ROOT/evidence/S0.tamper.manifest"
if [ "$(manifest_sha "$ROOT/evidence/S0.tamper.manifest")" != "$s0_sha" ]; then
  reh neg.tamper-detected 0 ""
else
  reh neg.tamper-detected 1 ""
fi
printf 'REHEARSAL_RESULT PASS\nREHEARSAL_CHECKS %s\n' "$N"
INNER
chmod +x "$WORK/inner.sh"
unshare -r -m bash "$WORK/inner.sh" "$WORK" "$GUEST"
rc=$?
if [ "$rc" = 0 ] && [ "${REH_KEEP:-0}" != 1 ]; then
  rm -rf "$WORK"
fi
exit "$rc"
