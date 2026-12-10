#!/bin/bash
set -u
BASE=/tmp/fs0-b1
mkdir -p "$BASE" /mnt/fs0/ext4 /mnt/fs0/btrfs /mnt/fs0/zstd
TIMEFORMAT='%R %U %S'
emit() { printf 'B1\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5"; }
df_used() { df -B1 "$1" | awk 'NR==2{print $3}'; }
du_app() { du -sb "$1" | cut -f1; }
du_alloc() { du -s --block-size=1 "$1" | cut -f1; }
hash_dir() { (cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}'); }
cpu_now() { awk '/^cpu /{print $2,$3,$4,$5,$6,$7,$8,$9,$10,$11}' /proc/stat; }
mem_now() { awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SwapCached):/{gsub(" kB","",$2); sub(":","",$1); printf "%s=%s ",$1,$2}' /proc/meminfo; }
disk_now() { awk -v d="$1" '$3==d{print $4,$6,$8,$10}' /proc/diskstats; }
vm_now() { awk '/^(pgpgin|pgpgout|pswpin|pswpout) /{printf "%s=%s ",$1,$2}' /proc/vmstat; }
filefrag_encoded() { filefrag -v "$1" 2>&1 | grep -c 'encoded' || true; }
check_commands() {
  local missing=""
  for c in awk blkid blockdev cp cut date dd df dmsetup du find findmnt filefrag getconf grep head lsblk mkdir mount mv readlink rm seq sha256sum sort stat sync systemctl tr umount wc xargs yes; do
    command -v "$c" >/dev/null 2>&1 || missing="$missing $c"
  done
  emit 0 system commands_missing missing "$missing"
  [ -z "$missing" ]
}

check_test_devices() {
  local root_src rootdev base id dev size type mnt issues
  root_src=$(findmnt -no SOURCE / 2>/dev/null || true)
  rootdev=""
  if [ -n "$root_src" ]; then
    rootdev=$(lsblk -no PKNAME "$root_src" 2>/dev/null | head -1)
    [ -n "$rootdev" ] && rootdev="/dev/$rootdev"
    [ -n "$rootdev" ] || rootdev="$root_src"
  fi
  emit 0 system root_device dev "$rootdev"
  base=${FS0_TEST_DEV_BASE:-/dev/disk/by-id}
  issues=""
  for id in FS0EXT4 FS0BTRFS FS0ZSTD; do
    dev=$(readlink -f "$base/virtio-$id" 2>/dev/null || true)
    if [ -z "$dev" ] || { [ ! -b "$dev" ] && [ "${FS0_TEST_DEV_ALLOW_FILE:-0}" != "1" ]; }; then
      emit 0 system device "$id" "missing"
      issues="$issues $id:missing"
      continue
    fi
    size=$(blockdev --getsize64 "$dev" 2>/dev/null || echo 0)
    type=$(lsblk -no TYPE "$dev" 2>/dev/null | head -1)
    mnt=$(findmnt -no TARGET -S "$dev" 2>/dev/null || true)
    emit 0 system device "$id" "dev=$dev size=$size type=$type mounted=${mnt:-no}"
    [ "$size" = "2147483648" ] || issues="$issues $id:size"
    [ "$type" = "disk" ] || issues="$issues $id:type"
    [ -z "$mnt" ] || issues="$issues $id:mounted"
    [ "$dev" != "$rootdev" ] || issues="$issues $id:rootdev"
  done
  emit 0 system test_devices issues "$issues"
  [ -z "$issues" ]
}

run_timed() {
  local tag=$1; shift
  { time "$@" ; } 2>"$BASE/time.tmp"
  local rc=$?
  local t; t=$(tail -1 "$BASE/time.tmp")
  set -- $t
  emit "$rep" "$fs" "$wl" "${tag}_proc_real_s" "${1:-}"
  emit "$rep" "$fs" "$wl" "${tag}_proc_user_s" "${2:-}"
  emit "$rep" "$fs" "$wl" "${tag}_proc_sys_s" "${3:-}"
  return $rc
}
metric_start() {
  cpu_before=$(cpu_now)
  mem_before=$(mem_now)
  disk_before=$(disk_now "$dev")
  vm_before=$(vm_now)
  df_before=$(df_used "$mnt")
}
metric_end() {
  cpu_after=$(cpu_now)
  mem_after=$(mem_now)
  disk_after=$(disk_now "$dev")
  vm_after=$(vm_now)
  df_after=$(df_used "$mnt")
  emit "$rep" "$fs" "$wl" cpu_before "$cpu_before"
  emit "$rep" "$fs" "$wl" cpu_after "$cpu_after"
  emit "$rep" "$fs" "$wl" mem_before "$mem_before"
  emit "$rep" "$fs" "$wl" mem_after "$mem_after"
  emit "$rep" "$fs" "$wl" disk_before "$disk_before"
  emit "$rep" "$fs" "$wl" disk_after "$disk_after"
  emit "$rep" "$fs" "$wl" vm_before "$vm_before"
  emit "$rep" "$fs" "$wl" vm_after "$vm_after"
  emit "$rep" "$fs" "$wl" df_before "$df_before"
  emit "$rep" "$fs" "$wl" df_after "$df_after"
  emit "$rep" "$fs" "$wl" df_delta "$((df_after-df_before))"
}

# System facts
emit 0 system system kernel "$(uname -r)"
emit 0 system system btrfs_filesystems "$(grep -w btrfs /proc/filesystems 2>/dev/null || true)"
emit 0 system system clock_tck "$(getconf CLK_TCK 2>/dev/null || echo 100)"
emit 0 system system root_fstype "$(findmnt -no FSTYPE / 2>/dev/null || true)"
emit 0 system system root_options "$(findmnt -no OPTIONS / 2>/dev/null || true)"
emit 0 system system usr_fstype "$(findmnt -no FSTYPE /usr 2>/dev/null || true)"
emit 0 system system usr_options "$(findmnt -no OPTIONS /usr 2>/dev/null || true)"
emit 0 system system usr_source "$(findmnt -no SOURCE /usr 2>/dev/null || true)"
emit 0 system system usr_verity "$(dmsetup table usr 2>/dev/null | tr '\n' ';' || true)"
emit 0 system system health_active "$(systemctl is-active ladentra-boot-health 2>/dev/null || true)"
emit 0 system system health_result "$(systemctl show -p Result --value ladentra-boot-health 2>/dev/null || true)"
emit 0 system system failed_units "$(systemctl list-units --state=failed --no-legend --no-pager 2>/dev/null | wc -l)"
emit 0 system system cmdline "$(cat /proc/cmdline)"
if ! check_commands; then exit 4; fi
for id in FS0EXT4 FS0BTRFS FS0ZSTD; do
  d=/dev/disk/by-id/virtio-$id
  emit 0 system device "dev_$id" "$(readlink -f "$d" 2>/dev/null || echo missing)"
  emit 0 system device "size_$id" "$(blockdev --getsize64 "$d" 2>/dev/null || echo missing)"
  emit 0 system device "blkid_$id" "$(blkid -s TYPE -o value "$d" 2>/dev/null || echo missing)"
done
lsblk -o NAME,SIZE,TYPE,SERIAL 2>/dev/null | while IFS= read -r line; do emit 0 system lsblk line "$line"; done
if ! check_test_devices; then exit 5; fi

# Prepare corpora once; excluded from measured intervals.
rm -rf "$BASE/w1-corpus" "$BASE/w2-corpus"
mkdir -p "$BASE/w1-corpus" "$BASE/w2-corpus"
yes 'LADENTRA-FS0-B1-COMPRESSIBLE-PATTERN-0123456789ABCDEF' | head -c 33554432 > "$BASE/w1-corpus/compressible.bin"
dd if=/dev/urandom of="$BASE/w1-corpus/incompressible.bin" bs=1M count=32 status=none
cp --reflink=never "$BASE/w1-corpus/compressible.bin" "$BASE/w1-corpus/mixed.bin"
dd if="$BASE/w1-corpus/incompressible.bin" of="$BASE/w1-corpus/mixed.bin" bs=1M seek=16 count=16 conv=notrunc status=none
cp --reflink=never "$BASE/w1-corpus/mixed.bin" "$BASE/w4-src.bin"
head -c 4194304 "$BASE/w1-corpus/compressible.bin" > "$BASE/w4-block.bin"
cp --reflink=never "$BASE/w4-src.bin" "$BASE/w4-expected.bin"
dd if="$BASE/w4-block.bin" of="$BASE/w4-expected.bin" bs=1M seek=8 count=4 conv=notrunc status=none
dd if="$BASE/w4-block.bin" of="$BASE/w4-expected.bin" bs=1M seek=16 count=4 conv=notrunc status=none
sha256sum "$BASE/w4-expected.bin" | awk '{print $1}' > "$BASE/w4-expected.sha"
emit 0 corpus w1 logical "$(du -sb "$BASE/w1-corpus" | cut -f1)"
emit 0 corpus w1 allocated "$(du -s --block-size=1 "$BASE/w1-corpus" | cut -f1)"
emit 0 corpus w1 hash "$(hash_dir "$BASE/w1-corpus")"
emit 0 corpus w1 compressible_hash "$(sha256sum "$BASE/w1-corpus/compressible.bin" | awk '{print $1}')"
emit 0 corpus w1 incompressible_hash "$(sha256sum "$BASE/w1-corpus/incompressible.bin" | awk '{print $1}')"
emit 0 corpus w1 mixed_hash "$(sha256sum "$BASE/w1-corpus/mixed.bin" | awk '{print $1}')"
emit 0 corpus w4 expected_hash "$(cat "$BASE/w4-expected.sha")"

# W2: non-secret system data, capped at 120 MiB.
for f in /usr/lib/os-release /usr/share/factory/etc/nsswitch.conf /usr/share/factory/etc/login.defs /usr/share/factory/etc/inputrc /usr/share/factory/etc/profile /usr/share/factory/etc/bash.bashrc /usr/share/factory/etc/shells /usr/share/factory/etc/securetty; do
  [ -f "$f" ] || continue
  rel=${f#/usr/}
  mkdir -p "$BASE/w2-corpus/$(dirname "$rel")"
  cp -a --reflink=never "$f" "$BASE/w2-corpus/$rel"
done
for d in /usr/share/man /usr/share/doc /usr/share/licenses /usr/share/zoneinfo /usr/share/terminfo /usr/share/i18n /usr/share/locale; do
  [ -d "$d" ] || continue
  name=$(basename "$d")
  cp -a --reflink=never "$d" "$BASE/w2-corpus/" 2>/dev/null || true
  sz=$(du -sb "$BASE/w2-corpus" | cut -f1)
  if [ "$sz" -gt 125829120 ]; then
    rm -rf "$BASE/w2-corpus/$name"
    break
  fi
done
emit 0 corpus w2 files "$(find "$BASE/w2-corpus" -type f | wc -l)"
emit 0 corpus w2 logical "$(du -sb "$BASE/w2-corpus" | cut -f1)"
emit 0 corpus w2 allocated "$(du -s --block-size=1 "$BASE/w2-corpus" | cut -f1)"
emit 0 corpus w2 hash "$(hash_dir "$BASE/w2-corpus")"
(cd "$BASE/w2-corpus" && find . -type f -printf '%P\t%s\n' | sort) | while IFS=$'\t' read -r p s; do printf 'W2M\t%s\t%s\n' "$p" "$s"; done

# Mount all three with aligned noatime/nodiscard; zstd adds compression.
mount_all() {
  mount -t ext4 -o rw,noatime,nodiscard /dev/disk/by-id/virtio-FS0EXT4 /mnt/fs0/ext4 || return 1
  mount -t btrfs -o rw,noatime,nodiscard /dev/disk/by-id/virtio-FS0BTRFS /mnt/fs0/btrfs || return 1
  mount -t btrfs -o rw,noatime,nodiscard,compress=zstd:3 /dev/disk/by-id/virtio-FS0ZSTD /mnt/fs0/zstd || return 1
  return 0
}
if ! mount_all; then
  emit 0 system mount_all status fail
  exit 1
fi
emit 0 system mount_all status ok
for name in ext4 btrfs zstd; do
  m=/mnt/fs0/$name
  emit 0 system options "$name" "$(findmnt -no OPTIONS "$m" 2>/dev/null || true)"
  emit 0 system mounts "$name" "$(grep " $m " /proc/mounts | awk '{print $4}' | tr '\n' ';')"
done

create_w3() {
  mkdir -p "$mnt/w3"
  for i in $(seq 0 1999); do
    n=$(printf '%04d' "$i")
    { printf 'W3-CREATE-%s\n' "$n"; head -c 4081 /dev/zero | tr '\0' 'C'; } > "$mnt/w3/file-$n.bin"
  done
}
update_w3() {
  for i in $(seq 0 499); do
    n=$(printf '%04d' "$i")
    { printf 'W3-UPDATE-%s\n' "$n"; head -c 4081 /dev/zero | tr '\0' 'U'; } > "$mnt/w3/file-$n.bin"
  done
}
rename_w3() {
  for i in $(seq 500 999); do
    n=$(printf '%04d' "$i")
    mv "$mnt/w3/file-$n.bin" "$mnt/w3/renamed-$n.bin"
  done
}
delete_w3() {
  for i in $(seq 1000 1499); do
    n=$(printf '%04d' "$i")
    rm -f "$mnt/w3/file-$n.bin"
  done
}

run_w1() {
  rep=$1; fs=$2; mnt=$3; dev=$4; wl=w1
  if [ "$rep" -lt 3 ]; then rm -rf "$mnt/w1"; sync; fi
  metric_start
  t0=$(date +%s%N)
  run_timed w1_write cp -a --reflink=never "$BASE/w1-corpus/." "$mnt/w1/"
  sync
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" write_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" "$wl" logical "$(du -sb "$mnt/w1" | cut -f1)"
  emit "$rep" "$fs" "$wl" du_alloc "$(du -s --block-size=1 "$mnt/w1" | cut -f1)"
  emit "$rep" "$fs" "$wl" encoded_lines "$(filefrag_encoded "$mnt/w1/compressible.bin")"
  t0=$(date +%s%N)
  run_timed w1_read bash -c 'cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum' _ "$mnt/w1" > "$BASE/hash.tmp"
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" read_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" "$wl" hash "$(awk '{print $1}' "$BASE/hash.tmp")"
  metric_end
  if [ "$rep" -lt 3 ]; then rm -rf "$mnt/w1"; sync; fi
}

run_w2() {
  rep=$1; fs=$2; mnt=$3; dev=$4; wl=w2
  rm -rf "$mnt/w2"; sync
  metric_start
  t0=$(date +%s%N)
  run_timed w2_write cp -a --reflink=never "$BASE/w2-corpus/." "$mnt/w2/"
  sync
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" write_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" "$wl" logical "$(du -sb "$mnt/w2" | cut -f1)"
  emit "$rep" "$fs" "$wl" du_alloc "$(du -s --block-size=1 "$mnt/w2" | cut -f1)"
  emit "$rep" "$fs" "$wl" files "$(find "$mnt/w2" -type f | wc -l)"
  t0=$(date +%s%N)
  run_timed w2_read bash -c 'cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum' _ "$mnt/w2" > "$BASE/hash.tmp"
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" read_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" "$wl" hash "$(awk '{print $1}' "$BASE/hash.tmp")"
  df_after=$(df_used "$mnt")
  emit "$rep" "$fs" "$wl" ratio "$(awk -v a="$(du -sb "$mnt/w2" | cut -f1)" -v b="$((df_after-df_before))" 'BEGIN{if(b>0)printf "%.4f",a/b; else print "nan"}')"
  metric_end
  rm -rf "$mnt/w2"; sync
}

run_w3() {
  rep=$1; fs=$2; mnt=$3; dev=$4; wl=w3
  rm -rf "$mnt/w3"; sync
  metric_start
  t0=$(date +%s%N); run_timed w3_create create_w3; sync; t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" create_ms "$(( (t1-t0)/1000000 ))"
  t0=$(date +%s%N)
  run_timed w3_read bash -c 'cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum' _ "$mnt/w3" > "$BASE/hash.tmp"
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" read_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" "$wl" initial_hash "$(awk '{print $1}' "$BASE/hash.tmp")"
  t0=$(date +%s%N); run_timed w3_update update_w3; sync; t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" update_ms "$(( (t1-t0)/1000000 ))"
  t0=$(date +%s%N); run_timed w3_rename rename_w3; sync; t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" rename_ms "$(( (t1-t0)/1000000 ))"
  t0=$(date +%s%N); run_timed w3_delete delete_w3; sync; t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" delete_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" "$wl" remaining_files "$(find "$mnt/w3" -type f | wc -l)"
  emit "$rep" "$fs" "$wl" remaining_hash "$(hash_dir "$mnt/w3")"
  emit "$rep" "$fs" "$wl" logical "$(du -sb "$mnt/w3" | cut -f1)"
  emit "$rep" "$fs" "$wl" du_alloc "$(du -s --block-size=1 "$mnt/w3" | cut -f1)"
  metric_end
  rm -rf "$mnt/w3"; sync
}

run_w4() {
  rep=$1; fs=$2; mnt=$3; dev=$4; wl=w4
  rm -rf "$mnt/w4"; mkdir -p "$mnt/w4"; sync
  metric_start
  t0=$(date +%s%N)
  run_timed w4_buffered dd if="$BASE/w4-src.bin" of="$mnt/w4/data.bin" bs=1M count=32 conv=notrunc status=none
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" buffered_ms "$(( (t1-t0)/1000000 ))"
  t0=$(date +%s%N); sync; t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" batch_sync_ms "$(( (t1-t0)/1000000 ))"
  t0=$(date +%s%N)
  run_timed w4_fdatasync dd if="$BASE/w4-block.bin" of="$mnt/w4/data.bin" bs=1M seek=8 count=4 conv=notrunc,fdatasync status=none
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" fdatasync_ms "$(( (t1-t0)/1000000 ))"
  t0=$(date +%s%N)
  run_timed w4_fsync dd if="$BASE/w4-block.bin" of="$mnt/w4/data.bin" bs=1M seek=16 count=4 conv=notrunc,fsync status=none
  t1=$(date +%s%N)
  emit "$rep" "$fs" "$wl" fsync_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" "$wl" logical "$(du -sb "$mnt/w4" | cut -f1)"
  emit "$rep" "$fs" "$wl" du_alloc "$(du -s --block-size=1 "$mnt/w4" | cut -f1)"
  emit "$rep" "$fs" "$wl" file_size "$(stat -c %s "$mnt/w4/data.bin")"
  emit "$rep" "$fs" "$wl" hash "$(sha256sum "$mnt/w4/data.bin" | awk '{print $1}')"
  emit "$rep" "$fs" "$wl" expected_hash "$(cat "$BASE/w4-expected.sha")"
  metric_end
  rm -rf "$mnt/w4"; sync
}

for rep in 1 2 3; do
  case $rep in
    1) order="ext4 btrfs zstd" ;;
    2) order="btrfs zstd ext4" ;;
    3) order="zstd ext4 btrfs" ;;
  esac
  for fs in $order; do
    mnt=/mnt/fs0/$fs
    case $fs in
      ext4) dev=vda ;;
      btrfs) dev=vdb ;;
      zstd) dev=vdc ;;
    esac
    run_w1 "$rep" "$fs" "$mnt" "$dev"
    run_w2 "$rep" "$fs" "$mnt" "$dev"
    run_w3 "$rep" "$fs" "$mnt" "$dev"
    run_w4 "$rep" "$fs" "$mnt" "$dev"
  done
done

# Final W1 remains on disks for host compression evidence. Remount and verify.
for name in ext4 btrfs zstd; do
  m=/mnt/fs0/$name
  sync
  if umount "$m"; then emit 3 final "$name" remount_prepare ok; else emit 3 final "$name" remount_prepare fail; fi
done
mount_all || emit 0 system remount_all status fail
for name in ext4 btrfs zstd; do
  m=/mnt/fs0/$name
  emit 3 final "$name" w1_hash_after "$(hash_dir "$m/w1")"
  emit 3 final "$name" w1_encoded_lines "$(filefrag_encoded "$m/w1/compressible.bin")"
done
for name in ext4 btrfs zstd; do
  umount "/mnt/fs0/$name" && emit 3 final "$name" umount_final ok || emit 3 final "$name" umount_final fail
done
sync
emit 3 final system done 1
