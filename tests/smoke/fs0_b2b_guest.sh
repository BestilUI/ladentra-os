#!/bin/bash
# FS0-B2-B guest harness: real Rust clean/incremental builds, large files,
# and a bounded raw disk-image workload on three pre-formatted test filesystems.
# Sourced by the autonomous selftest with B2B_LIB_ONLY=1.
set -u
set -o pipefail
export LC_ALL=C

BASE=${B2B_BASE:-/tmp/fs0-b2b}
SNAPFILE="$BASE/metrics.raw"
export SNAPFILE
TOOLROOT=${B2B_TOOLROOT:-/mnt/tooling}
TOOLBIN="$TOOLROOT/bin"
TIMEFORMAT='%R %U %S'
rep=0
fs=system
wl=system
SNAP_FLUSHED=0
SAMPLER_PID=""
MACHINE_ID=""
TOOLING_MOUNTED=0

L1_DIR_BYTES=67108864
L1_TOTAL_BYTES=201326592
V1_BYTES=134217728
L1_EXPECTED_HASH=""
V1_EXPECTED_HASH=""
R1_EXPECTED='rev=1 bytes=167936 hash=76fbc1b699009c58'
R2_EXPECTED='rev=2 bytes=167936 hash=3d059986e661fd22'

emit() {
  if [ "$#" -ne 5 ]; then
    printf 'B2B\t0\terror\temit_arity\tgot_%s_expected_5\n' "$#"
    return 1
  fi
  printf 'B2B\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5"
}

now_ns() { date +%s%N; }

df_used() { [ "$#" -eq 1 ] || return 2; df -B1 "$1" | awk 'NR==2{print $3}'; }
du_app() { [ "$#" -eq 1 ] || return 2; du -sb "$1" | cut -f1; }
du_alloc() { [ "$#" -eq 1 ] || return 2; du -s --block-size=1 "$1" | cut -f1; }
stat_size() { [ "$#" -eq 1 ] || return 2; stat -c %s "$1" 2>/dev/null || echo 0; }
sum_file_bytes() { [ "$#" -eq 1 ] || return 2; find "$1" -type f -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print s+0}'; }
hash_file() { [ "$#" -eq 1 ] || return 2; sha256sum "$1" | awk '{print $1}'; }
hash_dir() {
  [ "$#" -eq 1 ] || return 2
  (cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')
}
cpu_now() { awk '/^cpu /{print $2,$3,$4,$5,$6,$7,$8,$9,$10,$11}' /proc/stat; }
mem_now() { awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SwapCached):/{gsub(" kB","",$2); sub(":","",$1); printf "%s=%s ",$1,$2}' /proc/meminfo; }
vm_now() { awk '/^(pgpgin|pgpgout|pswpin|pswpout) /{printf "%s=%s ",$1,$2}' /proc/vmstat; }
disk_now() { [ "$#" -eq 1 ] || return 2; awk -v d="$1" '$3==d{print $4,$6,$8,$10}' /proc/diskstats; }

flush_snapshots() {
  if [ "${SNAP_FLUSHED:-0}" != "1" ] && [ -f "$SNAPFILE" ]; then
    cat "$SNAPFILE"
    SNAP_FLUSHED=1
  fi
}

prepare_dirs() {
  mkdir -p "$BASE" || return 1
  if [ "${B2B_SKIP_MOUNT_DIRS:-0}" != "1" ]; then
    mkdir -p /mnt/fs0/ext4 /mnt/fs0/btrfs /mnt/fs0/zstd /mnt/tooling || return 1
  fi
  [ -w "$BASE" ] || return 1
  : > "$SNAPFILE" || return 1
  return 0
}

write_snap_helper() {
  cat > "$BASE/snap.sh" <<'SNAP'
#!/bin/bash
set -u
edge=${1:-}
phase=${2:-}
[ -n "$edge" ] && [ -n "$phase" ] || exit 2
: "${REP:?}" "${FS:?}" "${WL:?}" "${SNAPFILE:?}"
out() { printf 'B2B\t%s\t%s\t%s\t%s\t%s\n' "$REP" "$FS" "$WL" "$1" "$2" >> "$SNAPFILE"; }
out "${phase}_${edge}_now_ns" "$(date +%s%N)"
out "${phase}_${edge}_cpu_stat" "$(awk '/^cpu /{print $2,$3,$4,$5,$6,$7,$8,$9,$10,$11}' /proc/stat)"
out "${phase}_${edge}_mem" "$(awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SwapCached):/{gsub(" kB","",$2); sub(":","",$1); printf "%s=%s ",$1,$2}' /proc/meminfo)"
out "${phase}_${edge}_vm" "$(awk '/^(pgpgin|pgpgout|pswpin|pswpout) /{printf "%s=%s ",$1,$2}' /proc/vmstat)"
if [ -n "${DEV:-}" ]; then
  out "${phase}_${edge}_disk" "$(awk -v d="$DEV" '$3==d{print $4,$6,$8,$10}' /proc/diskstats)"
fi
if [ -n "${MNT:-}" ]; then
  out "${phase}_${edge}_df_used" "$(df -B1 "$MNT" | awk 'NR==2{print $3}')"
fi
if [ -n "${TARGETDIR:-}" ] && [ -e "$TARGETDIR" ]; then
  out "${phase}_${edge}_target_files" "$(find "$TARGETDIR" -type f 2>/dev/null | wc -l)"
  out "${phase}_${edge}_target_logical_bytes" "$(du -sb "$TARGETDIR" 2>/dev/null | cut -f1)"
  out "${phase}_${edge}_target_alloc_bytes" "$(du -s --block-size=1 "$TARGETDIR" 2>/dev/null | cut -f1)"
fi
if [ -n "${DATADIR:-}" ] && [ -e "$DATADIR" ]; then
  out "${phase}_${edge}_data_files" "$(find "$DATADIR" -type f 2>/dev/null | wc -l)"
  out "${phase}_${edge}_data_logical_bytes" "$(du -sb "$DATADIR" 2>/dev/null | cut -f1)"
  out "${phase}_${edge}_data_alloc_bytes" "$(du -s --block-size=1 "$DATADIR" 2>/dev/null | cut -f1)"
fi
if [ -n "${PROC_MODE:-}" ]; then
  total=0; max=0; ids=""
  for d in /proc/[0-9]*; do
    [ -r "$d/status" ] || continue
    comm=$(cat "$d/comm" 2>/dev/null || true)
    case "$comm" in
      rustc*|cargo*|gcc*|cc1*|collect2*|ld|ld.*|as|lld*|cc) ;;
      *) continue ;;
    esac
    rss=$(awk '/^VmHWM:/{print $2; exit}' "$d/status" 2>/dev/null || echo 0)
    [ -n "$rss" ] || rss=0
    total=$((total+rss))
    [ "$rss" -gt "$max" ] && max="$rss"
    ids="$ids $comm:$rss"
  done
  out "${phase}_${edge}_proc_hwm_sum_kb" "$total"
  out "${phase}_${edge}_proc_hwm_max_kb" "$max"
  out "${phase}_${edge}_proc_hwm_ids" "$ids"
fi
SNAP
  chmod +x "$BASE/snap.sh" || return 1
  return 0
}

write_sampler() {
  cat > "$BASE/sampler.sh" <<'SAMPLER'
#!/bin/bash
set -u
out=$1
max=0
while :; do
  cur=0
  for d in /proc/[0-9]*; do
    [ -r "$d/status" ] || continue
    comm=$(cat "$d/comm" 2>/dev/null || true)
    case "$comm" in
      rustc*|cargo*|gcc*|cc1*|collect2*|ld|ld.*|as|lld*|cc) ;;
      *) continue ;;
    esac
    rss=$(awk '/^VmHWM:/{print $2; exit}' "$d/status" 2>/dev/null || echo 0)
    [ -n "$rss" ] || rss=0
    cur=$((cur+rss))
  done
  [ "$cur" -gt "$max" ] && max="$cur"
  printf '%s\n' "$max" > "$out"
  sleep 0.02
done
SAMPLER
  chmod +x "$BASE/sampler.sh" || return 1
  return 0
}

start_sampler() {
  local out=$1
  : > "$out"
  "$BASE/sampler.sh" "$out" &
  SAMPLER_PID=$!
}

stop_sampler() {
  if [ -n "${SAMPLER_PID:-}" ]; then
    kill "$SAMPLER_PID" 2>/dev/null || true
    wait "$SAMPLER_PID" 2>/dev/null || true
    SAMPLER_PID=""
  fi
}

check_commands() {
  local c missing=""
  for c in awk as base64 basename blkid blockdev cat cargo cc cp cut date dd df du find findmnt \
           filefrag gcc getconf grep head ld lsblk mkdir mount mountpoint mv pgrep readlink rm \
           rustc sed seq sha256sum sleep sort stat sync systemctl tail tr umount wc xargs; do
    command -v "$c" >/dev/null 2>&1 || missing="$missing $c"
  done
  emit 0 system system commands_missing "$missing"
  [ -z "$missing" ]
}

check_test_devices() {
  local root_src rootdev base id dev size type mnt ro issues
  root_src=$(findmnt -no SOURCE / 2>/dev/null || true)
  rootdev=""
  if [ -n "$root_src" ]; then
    rootdev=$(lsblk -no PKNAME "$root_src" 2>/dev/null | head -1 || true)
    [ -n "$rootdev" ] && rootdev="/dev/$rootdev"
    [ -n "$rootdev" ] || rootdev="$root_src"
  fi
  emit 0 system system root_device "$rootdev"
  base=${FS0_TEST_DEV_BASE:-/dev/disk/by-id}
  issues=""
  for id in FS0EXT4 FS0BTRFS FS0ZSTD FS0TOOL; do
    dev=$(readlink -f "$base/virtio-$id" 2>/dev/null || true)
    if [ -z "$dev" ] || { [ ! -b "$dev" ] && [ "${FS0_TEST_DEV_ALLOW_FILE:-0}" != "1" ]; }; then
      emit 0 system system "device_$id" "missing"
      issues="$issues $id:missing"
      continue
    fi
    size=$(blockdev --getsize64 "$dev" 2>/dev/null || echo 0)
    type=$(lsblk -no TYPE "$dev" 2>/dev/null | head -1 || true)
    mnt=$(findmnt -no TARGET -S "$dev" 2>/dev/null || true)
    ro=$(blockdev --getro "$dev" 2>/dev/null || echo 0)
    emit 0 system system "device_$id" "dev=$dev size=$size type=$type mounted=${mnt:-no} ro=$ro"
    [ "$dev" != "$rootdev" ] || issues="$issues $id:rootdev"
    [ "$type" = "disk" ] || issues="$issues $id:type"
    [ -z "$mnt" ] || issues="$issues $id:mounted"
    if [ "$id" = "FS0TOOL" ]; then
      [ "$ro" = "1" ] || issues="$issues $id:not-ro"
    else
      [ "$size" = "2147483648" ] || issues="$issues $id:size"
    fi
  done
  emit 0 system system test_devices "$issues"
  [ -z "$issues" ]
}

check_space() {
  local m free need=536870912
  [ "$#" -ge 1 ] || return 2
  for m in "$@"; do
    free=$(df -B1 "$m" | awk 'NR==2{print $4}')
    emit 0 system system "free_$(basename "$m")" "$free"
    [ "$free" -ge "$need" ] || return 1
  done
}

check_tmp_space() {
  local free need=805306368
  free=$(df -B1 /tmp | awk 'NR==2{print $4}')
  emit 0 system system tmp_free "$free"
  [ "$free" -ge "$need" ]
}

mount_all() {
  mount -t ext4 -o rw,noatime,nodiscard /dev/disk/by-id/virtio-FS0EXT4 /mnt/fs0/ext4 || return 1
  mount -t btrfs -o rw,noatime,nodiscard /dev/disk/by-id/virtio-FS0BTRFS /mnt/fs0/btrfs || return 1
  mount -t btrfs -o rw,noatime,nodiscard,compress=zstd:3 /dev/disk/by-id/virtio-FS0ZSTD /mnt/fs0/zstd || return 1
  mount -t erofs -o ro /dev/disk/by-id/virtio-FS0TOOL /mnt/tooling || return 1
  TOOLING_MOUNTED=1
  return 0
}

emit_mount_facts() {
  local name m fstype opts
  for name in ext4 btrfs zstd tooling; do
    case "$name" in
      tooling) m=/mnt/tooling ;;
      *) m=/mnt/fs0/$name ;;
    esac
    fstype=$(findmnt -no FSTYPE "$m" 2>/dev/null || true)
    opts=$(findmnt -no OPTIONS "$m" 2>/dev/null || true)
    emit 0 system system "mount_${name}_fstype" "$fstype"
    emit 0 system system "mount_${name}_options" "$opts"
    emit 0 system system "mount_${name}_source" "$(findmnt -no SOURCE "$m" 2>/dev/null || true)"
  done
}

fs_serial() {
  case "$1" in
    ext4) echo FS0EXT4 ;;
    btrfs) echo FS0BTRFS ;;
    zstd) echo FS0ZSTD ;;
    *) return 1 ;;
  esac
}
fs_dev() { case "$1" in ext4) echo vda ;; btrfs) echo vdb ;; zstd) echo vdc ;; *) return 1 ;; esac; }
fs_mount() { echo "/mnt/fs0/$1"; }
fs_fstype() { case "$1" in ext4) echo ext4 ;; btrfs|zstd) echo btrfs ;; *) return 1 ;; esac; }
fs_opts() { case "$1" in ext4|btrfs) echo "rw,noatime,nodiscard" ;; zstd) echo "rw,noatime,nodiscard,compress=zstd:3" ;; *) return 1 ;; esac; }

remount_test_one() {
  local fs=$1 mnt=$2 dev=$3 fstype=$4 opts=$5
  [ "$#" -eq 5 ] || return 2
  sync || return 1
  umount "$mnt" || return 1
  mount -t "$fstype" -o "$opts" "/dev/disk/by-id/virtio-$dev" "$mnt" || return 1
  emit 0 system system "remount_${fs}_fstype" "$(findmnt -no FSTYPE "$mnt" 2>/dev/null || true)"
  emit 0 system system "remount_${fs}_options" "$(findmnt -no OPTIONS "$mnt" 2>/dev/null || true)"
  return 0
}

toolchain_env() {
  export PATH="$TOOLBIN:$PATH"
  export B2B_TOOLROOT="$TOOLROOT"
  export RUSTC="$TOOLBIN/rustc"
  export RUSTFLAGS="-C linker=$TOOLBIN/cc"
  export CARGO_HOME="$BASE/cargo-home"
  export CARGO_NET_OFFLINE=true
  export CARGO_BUILD_JOBS=4
  export CARGO_INCREMENTAL=1
  return 0
}

toolchain_check() {
  local out
  mkdir -p "$BASE/cargo-home" || return 1
  toolchain_env
  rustc --version > "$BASE/toolchain-rustc.txt" 2>&1 || return 1
  cargo --version > "$BASE/toolchain-cargo.txt" 2>&1 || return 1
  cc --version > "$BASE/toolchain-cc.txt" 2>&1 || return 1
  emit 0 system system rustc_version "$(head -1 "$BASE/toolchain-rustc.txt")"
  emit 0 system system cargo_version "$(head -1 "$BASE/toolchain-cargo.txt")"
  emit 0 system system cc_version "$(head -1 "$BASE/toolchain-cc.txt")"
  printf 'fn main(){println!("tooling-ok");}\n' > "$BASE/tooling-check.rs" || return 1
  rustc "$BASE/tooling-check.rs" -o "$BASE/tooling-check" -C "linker=$TOOLBIN/cc" > "$BASE/tooling-check.log" 2>&1 || {
    emit 0 system system tooling_selfcheck FAIL
    emit 0 system system tooling_error "$(tail -3 "$BASE/tooling-check.log" | tr '\t' ' ' | cut -c1-400)"
    return 1
  }
  out=$("$BASE/tooling-check" 2>&1) || return 1
  emit 0 system system tooling_selfcheck "$out"
  [ "$out" = "tooling-ok" ]
}

write_workspace() {
  local src=$1
  [ "$#" -eq 1 ] || return 2
  rm -rf "$src" || return 1
  mkdir -p "$src/crates/core/src" "$src/crates/util/src" "$src/crates/cli/src" || return 1
  cat > "$src/Cargo.toml" <<'EOF'
[workspace]
members = ["crates/core", "crates/util", "crates/cli"]
resolver = "2"

[workspace.package]
version = "0.1.0"
edition = "2021"

[profile.dev]
debug = 2
incremental = true
EOF
  cat > "$src/crates/core/Cargo.toml" <<'EOF'
[package]
name = "bench_core"
version.workspace = true
edition.workspace = true
EOF
  cat > "$src/crates/util/Cargo.toml" <<'EOF'
[package]
name = "bench_util"
version.workspace = true
edition.workspace = true
EOF
  cat > "$src/crates/cli/Cargo.toml" <<'EOF'
[package]
name = "bench_cli"
version.workspace = true
edition.workspace = true

[dependencies]
bench_core = { path = "../core" }
bench_util = { path = "../util" }
EOF
  cat > "$src/crates/core/src/lib.rs" <<'EOF'
pub const REVISION: u32 = 1;

pub fn fnv1a(data: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for &b in data {
        h ^= b as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

pub fn mix(x: u64) -> u64 {
    x.rotate_left(17) ^ 0x9e3779b97f4a7c15
}
EOF
  cat > "$src/crates/util/src/lib.rs" <<'EOF'
pub fn hex_u64(v: u64) -> String {
    format!("{:016x}", v)
}

pub fn describe(n: usize) -> String {
    format!("bytes={n}")
}
EOF
  cat > "$src/crates/cli/src/main.rs" <<'EOF'
use bench_core::{fnv1a, mix, REVISION};
use bench_util::{describe, hex_u64};
use std::env;
use std::fs;

fn main() {
    let path = env::args().nth(1).expect("input path");
    let data = fs::read(&path).expect("read input");
    let h = mix(fnv1a(&data));
    println!("rev={} {} hash={}", REVISION, describe(data.len()), hex_u64(h));
}
EOF
  cat > "$src/Cargo.lock" <<'EOF'
# This file is automatically @generated by Cargo.
# It is not intended for manual editing.
version = 4

[[package]]
name = "bench_cli"
version = "0.1.0"
dependencies = [
 "bench_core",
 "bench_util",
]

[[package]]
name = "bench_core"
version = "0.1.0"

[[package]]
name = "bench_util"
version = "0.1.0"
EOF
  return 0
}

write_input() {
  awk 'BEGIN{p="LADENTRA-B2B-RUST-INPUT-0123456789ABCDEF\n"; o=""; while(length(o)<167936) o=o p; printf "%s", substr(o,1,167936)}' > "$BASE/input.bin" || return 1
  [ "$(stat_size "$BASE/input.bin")" = "167936" ]
}

write_l1_corpus() {
  local d="$BASE/l1-corpus" e="$BASE/l1-expected"
  mkdir -p "$d" || return 1
  dd if=/dev/zero bs=1M count=64 status=none | tr '\0' 'C' > "$d/compressible.bin" || return 1
  dd if=/dev/urandom of="$d/incompressible.bin" bs=1M count=64 status=none || return 1
  cp --reflink=never "$d/compressible.bin" "$d/mixed.bin" || return 1
  dd if="$d/incompressible.bin" of="$d/mixed.bin" bs=1M seek=32 count=32 conv=notrunc status=none || return 1
  [ "$(sum_file_bytes "$d")" = "$L1_TOTAL_BYTES" ] || return 1
  rm -rf "$e" || return 1
  cp -a --reflink=never "$d" "$e" || return 1
  dd if="$d/compressible.bin" of="$e/compressible.bin" bs=1M seek=8 count=16 conv=notrunc status=none || return 1
  emit 0 corpus L1 total_bytes "$(sum_file_bytes "$d")"
  emit 0 corpus L1 hash "$(hash_dir "$d")"
  L1_EXPECTED_HASH=$(hash_dir "$e") || return 1
  emit 0 corpus L1 expected_hash "$L1_EXPECTED_HASH"
  emit 0 corpus L1 compressible_hash "$(hash_file "$d/compressible.bin")"
  emit 0 corpus L1 incompressible_hash "$(hash_file "$d/incompressible.bin")"
  emit 0 corpus L1 mixed_hash "$(hash_file "$d/mixed.bin")"
  return 0
}

write_v1_expected() {
  local d="$BASE/l1-corpus" e="$BASE/v1-expected.img"
  cat "$d/compressible.bin" "$d/incompressible.bin" > "$e" || return 1
  [ "$(stat_size "$e")" = "$V1_BYTES" ] || return 1
  local i off src
  i=0
  while [ "$i" -lt 16 ]; do
    off=$(( (i*11) % 112 ))
    src=$(( (i*3) % 63 ))
    dd if="$d/compressible.bin" of="$e" bs=1M skip="$src" seek="$off" count=1 conv=notrunc status=none || return 1
    i=$((i+1))
  done
  emit 0 corpus V1 bytes "$(stat_size "$e")"
  V1_EXPECTED_HASH=$(hash_file "$e") || return 1
  emit 0 corpus V1 expected_hash "$V1_EXPECTED_HASH"
  return 0
}

filefrag_stats() {
  local f=$1 extents encoded
  [ "$#" -eq 1 ] || return 2
  extents=$(filefrag -v "$f" 2>/dev/null | grep -cE '^[[:space:]]*[0-9]+:' || true)
  encoded=$(filefrag -v "$f" 2>&1 | grep -c 'encoded' || true)
  printf '%s %s' "$extents" "$encoded"
}

start_phase() {
  local phase=$1
  "$BASE/snap.sh" start "$phase" || return 1
}

end_phase() {
  local phase=$1
  "$BASE/snap.sh" end "$phase" || return 1
}

run_cargo_build() {
  local tag=$1 src=$2 target=$3
  local t0 t1 rc real user sys hwm
  [ "$#" -eq 3 ] || return 2
  export CARGO_TARGET_DIR="$target"
  export TARGETDIR="$target"
  export DATADIR=
  export PROC_MODE=build
  export REP FS WL="$tag" MNT DEV
  start_sampler "$BASE/${tag}-hwm.tmp" || return 1
  start_phase "$tag" || return 1
  t0=$(now_ns)
  { time ( cd "$src" && cargo build --offline --locked --workspace --jobs 4 >"$BASE/${tag}.out" 2>"$BASE/${tag}.err" ); } 2>"$BASE/${tag}.time"
  rc=$?
  t1=$(now_ns)
  { time sync; } 2>"$BASE/${tag}-sync.time"
  t2=$(now_ns)
  end_phase "$tag" || return 1
  stop_sampler
  hwm=$(cat "$BASE/${tag}-hwm.tmp" 2>/dev/null || echo 0)
  emit "$REP" "$FS" "$tag" build_rc "$rc"
  emit "$REP" "$FS" "$tag" build_ms "$(( (t1-t0)/1000000 ))"
  emit "$REP" "$FS" "$tag" sync_ms "$(( (t2-t1)/1000000 ))"
  read -r real user sys < "$BASE/${tag}.time" || true
  emit "$REP" "$FS" "$tag" proc_real_s "${real:-0}"
  emit "$REP" "$FS" "$tag" proc_user_s "${user:-0}"
  emit "$REP" "$FS" "$tag" proc_sys_s "${sys:-0}"
  read -r sreal suser ssys < "$BASE/${tag}-sync.time" || true
  emit "$REP" "$FS" "$tag" sync_real_s "${sreal:-0}"
  emit "$REP" "$FS" "$tag" build_hwm_kb "${hwm:-0}"
  emit "$REP" "$FS" "$tag" target_files "$(find "$target" -type f 2>/dev/null | wc -l)"
  emit "$REP" "$FS" "$tag" target_logical_bytes "$(du_app "$target" 2>/dev/null || echo 0)"
  emit "$REP" "$FS" "$tag" target_alloc_bytes "$(du_alloc "$target" 2>/dev/null || echo 0)"
  if [ "$rc" -ne 0 ]; then
    emit "$REP" "$FS" "$tag" build_error "$(tail -2 "$BASE/${tag}.err" | tr '\t' ' ' | cut -c1-400)"
    return 1
  fi
  return 0
}

run_binary_expect() {
  local bin=$1 input=$2 expected=$3
  local out
  [ "$#" -eq 3 ] || return 2
  out=$("$bin" "$input" 2>&1) || return 1
  emit "$REP" "$FS" "$WL" program_output "$out"
  emit "$REP" "$FS" "$WL" program_expected "$expected"
  [ "$out" = "$expected" ]
}

run_rust_workload() {
  local rep=$1 fs=$2 mnt=$3 dev=$4
  local src="$mnt/r1-src" target="$mnt/r1-target"
  local t0 t1 out
  [ "$#" -eq 4 ] || return 2
  export REP="$rep" FS="$fs" MNT="$mnt" DEV="$dev"
  rm -rf "$src" "$target" || return 1
  write_workspace "$src" || return 1
  toolchain_env
  export WL=R1 TARGETDIR="$target" DATADIR= PROC_MODE=build
  run_cargo_build R1 "$src" "$target" || return 1
  run_binary_expect "$target/debug/bench_cli" "$BASE/input.bin" "$R1_EXPECTED" || return 1
  emit "$rep" "$fs" R1 status PASS

  export WL=R2 TARGETDIR="$target" DATADIR= PROC_MODE=build
  run_cargo_build R2_noop "$src" "$target" || return 1
  sed -i 's/REVISION: u32 = 1/REVISION: u32 = 2/; s/rotate_left(17)/rotate_left(19)/' "$src/crates/core/src/lib.rs" || return 1
  run_cargo_build R2_inc "$src" "$target" || return 1
  run_binary_expect "$target/debug/bench_cli" "$BASE/input.bin" "$R2_EXPECTED" || return 1
  emit "$rep" "$fs" R2 target_files_final "$(find "$target" -type f 2>/dev/null | wc -l)"
  emit "$rep" "$fs" R2 target_logical_final "$(du_app "$target" 2>/dev/null || echo 0)"
  emit "$rep" "$fs" R2 status PASS
  return 0
}

run_rust_job() {
  local rc=0
  if run_rust_workload "$@"; then
    :
  else
    emit "$1" "$2" R1 status FAIL
    emit "$1" "$2" R2 status FAIL
    rc=1
  fi
  return "$rc"
}

run_l1_workload() {
  local rep=$1 fs=$2 mnt=$3 dev=$4
  local d="$mnt/l1" t0 t1 extents encoded hash expected
  [ "$#" -eq 4 ] || return 2
  export REP="$rep" FS="$fs" MNT="$mnt" DEV="$dev" WL=L1 TARGETDIR= DATADIR="$d" PROC_MODE=
  rm -rf "$d" || return 1
  mkdir -p "$d" || return 1
  start_phase L1_write || return 1
  t0=$(now_ns)
  { time cp -a --reflink=never "$BASE/l1-corpus/." "$d/" && sync; } 2>"$BASE/l1-write.time"
  t1=$(now_ns)
  end_phase L1_write || return 1
  emit "$rep" "$fs" L1 write_ms "$(( (t1-t0)/1000000 ))"
  read -r real user sys < "$BASE/l1-write.time" || true
  emit "$rep" "$fs" L1 proc_real_s "${real:-0}"
  emit "$rep" "$fs" L1 proc_user_s "${user:-0}"
  emit "$rep" "$fs" L1 proc_sys_s "${sys:-0}"
  emit "$rep" "$fs" L1 logical_bytes "$(sum_file_bytes "$d")"
  emit "$rep" "$fs" L1 alloc_bytes "$(du_alloc "$d")"
  emit "$rep" "$fs" L1 hash "$(hash_dir "$d")"
  start_phase L1_read || return 1
  t0=$(now_ns)
  hash=$(hash_dir "$d")
  t1=$(now_ns)
  end_phase L1_read || return 1
  emit "$rep" "$fs" L1 read_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" L1 read_hash "$hash"
  start_phase L1_rewrite || return 1
  t0=$(now_ns)
  { time dd if="$BASE/l1-corpus/compressible.bin" of="$d/compressible.bin" bs=1M seek=8 count=16 conv=notrunc,fdatasync status=none && sync; } 2>"$BASE/l1-rewrite.time"
  t1=$(now_ns)
  end_phase L1_rewrite || return 1
  emit "$rep" "$fs" L1 rewrite_ms "$(( (t1-t0)/1000000 ))"
  read -r real user sys < "$BASE/l1-rewrite.time" || true
  emit "$rep" "$fs" L1 rewrite_user_s "${user:-0}"
  emit "$rep" "$fs" L1 rewrite_sys_s "${sys:-0}"
  hash=$(hash_dir "$d")
  expected=$L1_EXPECTED_HASH
  emit "$rep" "$fs" L1 final_hash "$hash"
  emit "$rep" "$fs" L1 expected_hash "$expected"
  set -- $(filefrag_stats "$d/compressible.bin")
  emit "$rep" "$fs" L1 compressible_extents "${1:-0}"
  emit "$rep" "$fs" L1 compressible_encoded "${2:-0}"
  set -- $(filefrag_stats "$d/incompressible.bin")
  emit "$rep" "$fs" L1 incompressible_extents "${1:-0}"
  emit "$rep" "$fs" L1 incompressible_encoded "${2:-0}"
  [ "$hash" = "$expected" ] || return 1
  emit "$rep" "$fs" L1 status PASS
  return 0
}

run_l1_job() {
  local rc=0
  if run_l1_workload "$@"; then :; else emit "$1" "$2" L1 status FAIL; rc=1; fi
  return "$rc"
}

run_v1_workload() {
  local rep=$1 fs=$2 mnt=$3 dev=$4
  local d="$mnt/v1" img="$mnt/v1/disk.img" t0 t1 hash expected i off src extents encoded
  [ "$#" -eq 4 ] || return 2
  export REP="$rep" FS="$fs" MNT="$mnt" DEV="$dev" WL=V1 TARGETDIR= DATADIR="$d" PROC_MODE=
  rm -rf "$d" || return 1
  mkdir -p "$d" || return 1
  start_phase V1_write || return 1
  t0=$(now_ns)
  { time { cat "$BASE/l1-corpus/compressible.bin" "$BASE/l1-corpus/incompressible.bin" > "$img" && sync; }; } 2>"$BASE/v1-write.time"
  t1=$(now_ns)
  end_phase V1_write || return 1
  emit "$rep" "$fs" V1 write_ms "$(( (t1-t0)/1000000 ))"
  read -r real user sys < "$BASE/v1-write.time" || true
  emit "$rep" "$fs" V1 proc_real_s "${real:-0}"
  emit "$rep" "$fs" V1 proc_user_s "${user:-0}"
  emit "$rep" "$fs" V1 proc_sys_s "${sys:-0}"
  emit "$rep" "$fs" V1 file_bytes "$(stat_size "$img")"
  emit "$rep" "$fs" V1 alloc_bytes "$(du_alloc "$d")"
  start_phase V1_rewrite || return 1
  t0=$(now_ns)
  i=0
  while [ "$i" -lt 16 ]; do
    off=$(( (i*11) % 112 ))
    src=$(( (i*3) % 63 ))
    dd if="$BASE/l1-corpus/compressible.bin" of="$img" bs=1M skip="$src" seek="$off" count=1 conv=notrunc,fdatasync status=none || return 1
    i=$((i+1))
  done
  sync || return 1
  t1=$(now_ns)
  end_phase V1_rewrite || return 1
  emit "$rep" "$fs" V1 rewrite_ms "$(( (t1-t0)/1000000 ))"
  hash=$(hash_file "$img")
  expected=$V1_EXPECTED_HASH
  emit "$rep" "$fs" V1 final_hash "$hash"
  emit "$rep" "$fs" V1 expected_hash "$expected"
  emit "$rep" "$fs" V1 file_bytes_after "$(stat_size "$img")"
  set -- $(filefrag_stats "$img")
  emit "$rep" "$fs" V1 extents "${1:-0}"
  emit "$rep" "$fs" V1 encoded "${2:-0}"
  [ "$hash" = "$expected" ] || return 1
  emit "$rep" "$fs" V1 status PASS
  return 0
}

run_v1_job() {
  local rc=0
  if run_v1_workload "$@"; then :; else emit "$1" "$2" V1 status FAIL; rc=1; fi
  return "$rc"
}

verify_after_remount() {
  local rep=$1 fs=$2 mnt=$3
  local img="$mnt/v1/disk.img" bin="$mnt/r1-target/debug/bench_cli" out hash expected
  [ "$#" -eq 3 ] || return 2
  hash=$(hash_dir "$mnt/l1" 2>/dev/null || echo missing)
  expected=$L1_EXPECTED_HASH
  emit "$rep" "$fs" META l1_remount_hash "$hash"
  emit "$rep" "$fs" META l1_expected_hash "$expected"
  emit "$rep" "$fs" META l1_remount_state "$([ "$hash" = "$expected" ] && echo PASS || echo FAIL)"
  [ "$hash" = "$expected" ] || return 1
  hash=$(hash_file "$img" 2>/dev/null || echo missing)
  expected=$V1_EXPECTED_HASH
  emit "$rep" "$fs" META v1_remount_hash "$hash"
  emit "$rep" "$fs" META v1_expected_hash "$expected"
  emit "$rep" "$fs" META v1_remount_state "$([ "$hash" = "$expected" ] && echo PASS || echo FAIL)"
  [ "$hash" = "$expected" ] || return 1
  out=$("$bin" "$BASE/input.bin" 2>&1) || { emit "$rep" "$fs" META rust_remount_state FAIL; return 1; }
  emit "$rep" "$fs" META rust_remount_output "$out"
  [ "$out" = "$R2_EXPECTED" ] || { emit "$rep" "$fs" META rust_remount_state FAIL; return 1; }
  emit "$rep" "$fs" META rust_remount_state PASS
  return 0
}

cleanup_workload_data() {
  local mnt=$1
  rm -rf "$mnt/r1-src" "$mnt/r1-target" "$mnt/l1" "$mnt/v1" || return 1
  sync || true
  return 0
}

check_system_facts() {
  emit 0 system system kernel "$(uname -r)"
  emit 0 system system machine_id "$(cat /etc/machine-id 2>/dev/null || true)"
  emit 0 system system root_fstype "$(findmnt -no FSTYPE / 2>/dev/null || true)"
  emit 0 system system root_options "$(findmnt -no OPTIONS / 2>/dev/null || true)"
  emit 0 system system usr_fstype "$(findmnt -no FSTYPE /usr 2>/dev/null || true)"
  emit 0 system system usr_options "$(findmnt -no OPTIONS /usr 2>/dev/null || true)"
  emit 0 system system usr_source "$(findmnt -no SOURCE /usr 2>/dev/null || true)"
  emit 0 system system usr_verity "$(dmsetup table usr 2>/dev/null | tr '\n' ';' || true)"
  emit 0 system system health_active "$(systemctl is-active ladentra-boot-health 2>/dev/null || true)"
  emit 0 system system health_result "$(systemctl show -p Result --value ladentra-boot-health 2>/dev/null || true)"
  emit 0 system system failed_units "$(systemctl list-units --state=failed --no-legend --no-pager 2>/dev/null | wc -l)"
  emit 0 system system main_journal_active "$(systemctl is-active systemd-journald 2>/dev/null || true)"
  emit 0 system system main_journal_path "$(findmnt -no TARGET,FSTYPE,SOURCE -T /var/log/journal/$(cat /etc/machine-id 2>/dev/null) 2>/dev/null | tr '\t' ' ' || true)"
  emit 0 system system main_journal_read "$(journalctl -n 1 -o cat 2>/dev/null | head -1 | cut -c1-120)"
  emit 0 system system clock_tck "$(getconf CLK_TCK 2>/dev/null || echo 100)"
  emit 0 system system mem_total "$(mem_now | tr ' ' '\n' | grep '^MemTotal=' | cut -d= -f2)"
  emit 0 system system cpu_count "$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 0)"
  emit 0 system system tmp_free "$(df -B1 /tmp | awk 'NR==2{print $4}')"
  emit 0 system system qemu_img_present "$(command -v qemu-img 2>/dev/null || echo absent)"
  emit 0 system system qemu_io_present "$(command -v qemu-io 2>/dev/null || echo absent)"
}

main() {
  local rc=0 rep fs mnt dev order
  prepare_dirs || { emit 0 error prepare_dirs status FAIL; return 2; }
  write_snap_helper || { emit 0 error snap_helper status FAIL; return 2; }
  write_sampler || { emit 0 error sampler status FAIL; return 2; }
  check_system_facts
  check_test_devices || { emit 0 error test_devices status FAIL; return 3; }
  check_tmp_space || { emit 0 error tmp_space status FAIL; return 4; }
  mount_all || { emit 0 error mount_all status FAIL; return 5; }
  emit 0 system system mount_all PASS
  emit_mount_facts
  toolchain_env
  check_commands || { emit 0 error commands status FAIL; return 6; }
  check_space /mnt/fs0/ext4 /mnt/fs0/btrfs /mnt/fs0/zstd || { emit 0 error space status FAIL; return 7; }
  toolchain_check || { emit 0 error toolchain status FAIL; return 8; }
  MACHINE_ID=$(cat /etc/machine-id 2>/dev/null) || return 9
  write_input || { emit 0 error rust_input status FAIL; return 9; }
  write_l1_corpus || { emit 0 error l1_corpus status FAIL; return 10; }
  write_v1_expected || { emit 0 error v1_expected status FAIL; return 10; }
  for rep in 1 2 3; do
    case "$rep" in
      1) order="ext4 btrfs zstd" ;;
      2) order="btrfs zstd ext4" ;;
      3) order="zstd ext4 btrfs" ;;
    esac
    for fs in $order; do
      mnt=$(fs_mount "$fs"); dev=$(fs_dev "$fs")
      emit "$rep" "$fs" META order "$order"
      if ! run_rust_job "$rep" "$fs" "$mnt" "$dev"; then rc=1; fi
      if ! run_l1_job "$rep" "$fs" "$mnt" "$dev"; then rc=1; fi
      if ! run_v1_job "$rep" "$fs" "$mnt" "$dev"; then rc=1; fi
      if remount_test_one "$fs" "$mnt" "$(fs_serial "$fs")" "$(fs_fstype "$fs")" "$(fs_opts "$fs")"; then
        verify_after_remount "$rep" "$fs" "$mnt" || rc=1
      else
        emit "$rep" "$fs" META remount FAIL; rc=1
      fi
      if [ "$rc" -eq 0 ] || [ "$rep" -lt 3 ]; then
        # Keep only the final zstd data for host extent evidence.
        if [ "$rep" -eq 3 ] && [ "$fs" = "zstd" ]; then
          :
        else
          cleanup_workload_data "$mnt" || rc=1
        fi
      fi
    done
  done
  sync || true
  for fs in ext4 btrfs zstd; do
    mnt=$(fs_mount "$fs")
    umount "$mnt" 2>/dev/null || { emit 0 system system "final_umount_$fs" FAIL; rc=1; }
  done
  if [ "$TOOLING_MOUNTED" = "1" ]; then umount /mnt/tooling 2>/dev/null || true; fi
  flush_snapshots
  emit 0 final done status "$([ "$rc" -eq 0 ] && echo PASS || echo FAIL)"
  return "$rc"
}

cleanup() {
  local rc=$?
  flush_snapshots || true
  stop_sampler 2>/dev/null || true
  if [ "${TOOLING_MOUNTED:-0}" = "1" ]; then umount /mnt/tooling 2>/dev/null || true; fi
  for m in /mnt/fs0/ext4 /mnt/fs0/btrfs /mnt/fs0/zstd; do
    if mountpoint -q "$m"; then umount "$m" >/dev/null 2>&1 || true; fi
  done
  return "$rc"
}

if [ "${B2B_LIB_ONLY:-0}" != "1" ]; then
  trap cleanup EXIT
  main "$@"
fi
