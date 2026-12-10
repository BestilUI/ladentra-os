#!/bin/bash
# LAD-FS0-D2-A executable rehearsal on a real (tmpfs) ENOSPC filesystem.
# Runs inside `unshare -r -m`: mounts a 32M tmpfs, then exercises the real
# guest fill/cleanup/manifest functions from fs0_d2_guest.sh, including
# negative cases (cap reached without ENOSPC, tampered data detection,
# filler-only cleanup). df helpers are rebound to the tmpfs mount.
set -uo pipefail

HERE=${BASH_SOURCE[0]%/*}
GUEST="$HERE/fs0_d2_guest.sh"
WORK=${1:-}
if [ -z "$WORK" ]; then
  WORK=$(mktemp -d /tmp/opencode/fs0-d2-rehearsal.XXXXXX)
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

make_state "$ROOT/state" >/dev/null 2>&1
reh corpus.create $? "logical=$(tree_du "$ROOT/state")"

dd if=/dev/urandom of="$ROOT/reserve.bin" bs=1M count=8 status=none 2>/dev/null
sync
reh reserve.create $? "size=$(stat -c %s "$ROOT/reserve.bin")"

manifest_tree "$ROOT/state" "$ROOT/evidence/S0.manifest"
s0_sha=$(manifest_sha "$ROOT/evidence/S0.manifest")
reh manifest.s0 0 "sha=$s0_sha"

# Negative: bounded cap reached WITHOUT ENOSPC (no infinite loop).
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

# Main: genuine ENOSPC on the tmpfs.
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

# Recovery: free reserve only, probe write+fsync, then filler only.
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
if [ "$(df_avail)" -gt "$avail_before" ] || [ $((avail_before - $(df_avail))) -lt 8388608 ]; then
  reh recovery.space-restored 0 "avail=$(df_avail) before=$avail_before"
else
  reh recovery.space-restored 1 "avail=$(df_avail) before=$avail_before"
fi

# Negative: tampered pre-existing data must be detected.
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
