#!/bin/bash
# LAD-FS0-D1 guest harness. Runs only inside the disposable D1 VM.
# All recovery state lives under /var/lib/ladentra/fs0-d1/.
set -uo pipefail
LC_ALL=C
export LC_ALL

PROFILE=${1:-}
PHASE=${2:-}
ROOT=/var/lib/ladentra/fs0-d1
TOOL=/mnt/fs0-d1-tool
TOOLDEV=/dev/disk/by-id/virtio-FS0D1TOOL
BTRFS=
ROOT_DEV=vda4

log() { printf 'D1\t%s\t%s\n' "$1" "$2"; }
NEG_EXPECT=0
bad() {
  if [ "$NEG_EXPECT" = 1 ]; then
    log "$1" "PASS:rejected:$2"
  else
    log "$1" "FAIL:$2"
    FAILED=$((FAILED + 1))
  fi
}
good() { log "$1" "PASS:$2"; }
FAILED=0
STATE_FILE="$ROOT/evidence/boot1-state.tsv"

guard_path() {
  local p=$1
  case "$p" in
    "$ROOT"|"$ROOT"/*) ;;
    *) bad guard.path "outside:$p"; return 1 ;;
  esac
  case "/$p/" in
    *"/../"*|*"/./"*) bad guard.path "dotdot:$p"; return 1 ;;
  esac
  return 0
}

state_set() {
  [ "${PHASE:-}" = boot1 ] || return 0
  local tmp="$STATE_FILE.tmp"
  awk -F'\t' -v k="$1" '$1 != k' "$STATE_FILE" > "$tmp" 2>/dev/null || : > "$tmp"
  printf '%s\t%s\n' "$1" "$2" >> "$tmp"
  mv "$tmp" "$STATE_FILE"
}

state_get() {
  awk -F'\t' -v k="$1" '$1 == k { print $2; found=1; exit } END { if (!found) exit 1 }' "$STATE_FILE"
}

now_ns() { date +%s%N; }
cpu_now() { awk '/^cpu /{t=0; for(i=2;i<=NF;i++) t+=$i; print t, $5+$6}' /proc/stat; }
mem_now() { awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached):/{printf "%s=%s;", $1, $2}' /proc/meminfo; }
disk_now() {
  local dev=$1
  awk -v d="$dev" '$3 == d { print $6, $10 }' /proc/diskstats
}
tree_du() { du -sb "$1" 2>/dev/null | awk '{print $1}'; }
tree_alloc() { du -s -B1 "$1" 2>/dev/null | awk '{print $1}'; }
manifest_sha() { sha256sum "$1" | awk '{print $1}'; }
files_equal() { [ "$(manifest_sha "$1")" = "$(manifest_sha "$2")" ]; }

sample_metrics() {
  local tag=$1
  cpu_now > "$ROOT/evidence/metrics.$tag.cpu"
  mem_now > "$ROOT/evidence/metrics.$tag.mem"
  disk_now "$ROOT_DEV" > "$ROOT/evidence/metrics.$tag.disk"
  log "metric.$tag.cpu" "$(cat "$ROOT/evidence/metrics.$tag.cpu")"
  log "metric.$tag.mem" "$(cat "$ROOT/evidence/metrics.$tag.mem")"
  log "metric.$tag.disk" "$(cat "$ROOT/evidence/metrics.$tag.disk")"
}

toolrun() {
  if [ -n "${TOOL:-}" ] && [ -x "$TOOL/lib64/ld-linux-x86-64.so.2" ]; then
    "$TOOL/lib64/ld-linux-x86-64.so.2" --library-path "$TOOL/usr/lib:$TOOL/lib" "$@"
  else
    "$@"
  fi
}

manifest_tree() {
  local tree=$1
  local out=$2
  local tmp="$out.tmp"
  local p rel st type rest size uid gid mode hash target xattrs
  printf 'FORMAT\tladentra-fs0-d1-manifest-v1\n' > "$tmp" || return 1
  while IFS= read -r -d '' p; do
    rel=${p#"$tree"}
    if [ -z "$rel" ]; then rel=.; else rel=${rel#/}; fi
    st=$(stat -c '%F|%s|%u|%g|%a' -- "$p") || return 1
    type=${st%%|*}; rest=${st#*|}
    size=${rest%%|*}; rest=${rest#*|}
    uid=${rest%%|*}; rest=${rest#*|}
    gid=${rest%%|*}; mode=${rest#*|}
    target=-
    case "$type" in
      'regular file') type=f; hash=$(sha256sum -- "$p" | awk '{print $1}') ;;
      'directory') type=d; hash=- ;;
      'symbolic link') type=l; hash=-; target=$(readlink -- "$p") ;;
      *) type=o; hash=- ;;
    esac
    xattrs=$(toolrun "$TOOL/usr/bin/getfattr" -d -m - -h --absolute-names --encoding=base64 -- "$p" 2>/dev/null \
      | grep -v '^# file:' | tr '\n' ',' | sed 's/,$//')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$rel" "$type" "$hash" "$size" "$uid" "$gid" "$mode" "$target" "$xattrs" >> "$tmp" || return 1
  done < <(find "$tree" -print0 | sort -z)
  mv "$tmp" "$out"
}

manifest_counts() {
  awk -F'\t' 'NR>1 { n++; if ($2=="f") f++; else if ($2=="d") d++; else if ($2=="l") l++; if ($9!="") x++ }
    END { printf "%d %d %d %d %d\n", n, f, d, l, x }' "$1"
}

restored_tree_compare() {
  local a=$1 b=$2
  awk -F'\t' '
    FNR==1 { file++; next }
    file==1 { a_line[$1]=$0; a_path[$1]=1; next }
    file==2 { b_line[$1]=$0; b_path[$1]=1 }
    END {
      extra=0; changed=0; missing=0; ep=""
      for (p in b_path) {
        if (!(p in a_path)) { extra++; ep=p }
        else if (p != "." && b_line[p] != a_line[p]) { changed++ }
      }
      for (p in a_path) { if (!(p in b_path)) missing++ }
      printf "%d %d %d %s\n", extra, changed, missing, ep
    }' "$a" "$b"
}

manifest_diff_count() {
  # Guest image has no diffutils (no diff/cmp); count symmetric line
  # differences with awk instead.
  awk 'FNR==NR{a[$0]=1;next}{b[$0]=1} END{n=0; for(k in a) if(!(k in b)) n++; for(k in b) if(!(k in a)) n++; print n}' "$1" "$2"
}

export_manifest() {
  local prefix=$1 file=$2 n
  n=$(awk 'END{print NR-1}' "$file")
  awk -v p="$prefix" 'NR>1 {printf "D1\t%s.%d\t%s\n", p, NR-1, $0}' "$file"
  log "$prefix.lines" "$n"
}

timed() {
  local label=$1; shift
  local t0 t1 rc
  t0=$(now_ns)
  TIMEFORMAT='%R %U %S'
  { time "$@" ; } 2> "$ROOT/evidence/time-$label.txt"
  rc=$?
  t1=$(now_ns)
  echo $(( (t1 - t0) / 1000000 )) > "$ROOT/evidence/ms-$label.txt"
  return $rc
}

check_tools() {
  local c rc
  for c in bash tar sha256sum stat sync find sort awk sed grep du df date chmod chown ln mkdir rm cp dd head tr printf readlink findmnt blockdev getconf filefrag journalctl systemctl dmsetup mount umount; do
    if command -v "$c" >/dev/null 2>&1; then log "tool.guest.$c" "$(command -v "$c")"; else log "tool.guest.$c" absent; fi
  done
  for c in btrfs getfattr setfattr; do
    if [ -n "${BTRFS:-}" ] || [ "$c" != btrfs ]; then
      if toolrun "$TOOL/usr/bin/$c" --version >/dev/null 2>&1; then
        log "tool.payload.$c" "$(toolrun "$TOOL/usr/bin/$c" --version 2>&1 | head -1)"
      else
        log "tool.payload.$c" absent
      fi
    fi
  done
  if [ -n "${TOOL:-}" ]; then
    log tool.loader "$("$TOOL/lib64/ld-linux-x86-64.so.2" --version 2>&1 | head -1)"
  else
    log tool.loader guest
  fi
  log tool.guest_glibc "$(getconf GNU_LIBC_VERSION 2>/dev/null || echo unknown)"
  log tool.guest_tar "$(tar --version 2>/dev/null | head -1)"
  log tool.guest_filefrag "$(filefrag --version 2>&1 | head -1)"
  log tool.guest_btrfs_progs "$(command -v btrfs 2>/dev/null || echo absent)"
}

mount_tooling() {
  local dev
  dev=$(readlink -f "$TOOLDEV" 2>/dev/null || true)
  if [ -z "$dev" ] || [ ! -b "$dev" ]; then
    if [ "$PROFILE" = ext4 ]; then
      TOOL=
      BTRFS=
      log tooling.device absent
      log tooling.fallback guest-getfattr-setfattr
      return 0
    fi
    bad tooling.device "missing:$TOOLDEV"
    return 1
  fi
  mkdir -p "$TOOL" || { bad tooling.mkdir "$TOOL"; return 1; }
  if ! mount -t ext4 -o ro,nodev,nosuid "$dev" "$TOOL"; then
    bad tooling.mount "$dev"
    return 1
  fi
  if [ ! -x "$TOOL/lib64/ld-linux-x86-64.so.2" ] || [ ! -x "$TOOL/usr/bin/btrfs" ]; then
    bad tooling.content "loader-or-btrfs-missing"
    return 1
  fi
  BTRFS="$TOOL/usr/bin/btrfs"
  log tooling.device "$dev"
  log tooling.fstype "$(findmnt -no FSTYPE "$TOOL")"
  log tooling.options "$(findmnt -no OPTIONS "$TOOL")"
  log tooling.btrfs "$(toolrun "$BTRFS" --version 2>&1 | head -1)"
  log tooling.corpus_sha "$(sha256sum "$TOOL/corpus/random-4m.bin" | awk '{print $1}')"
  return 0
}

root_facts() {
  local src part fstype opts size
  src=$(findmnt -no SOURCE /)
  part=${src##*/}
  ROOT_DEV=$part
  fstype=$(findmnt -no FSTYPE /)
  opts=$(findmnt -no OPTIONS /)
  size=$(blockdev --getsize64 "$src" 2>/dev/null || echo 0)
  log root.source "$src"
  log root.device "$part"
  log root.fstype "$fstype"
  log root.options "$opts"
  log root.size_bytes "$size"
  log root.df "$(df -B1 / | awk 'NR==2{print $2" "$3" "$4}')"
  log root.capacity_ok "$([ "$size" = 1073741824 ] && echo yes || echo no)"
  case "$PROFILE" in
    ext4) [ "$fstype" = ext4 ] || bad root.profile "expected ext4 got $fstype" ;;
    btrfs) [ "$fstype" = btrfs ] || bad root.profile "expected btrfs got $fstype" ;;
    btrfs-zstd)
      [ "$fstype" = btrfs ] || bad root.profile "expected btrfs got $fstype"
      case "$opts" in *compress=zstd:3*) ;; *) bad root.profile "compress=zstd:3 missing" ;; esac
      ;;
    *) bad root.profile "unknown profile:$PROFILE" ;;
  esac
}

system_facts() {
  local mid bid failed health hactive hresult passwd_sha group_sha shadow_sha
  mid=$(cat /etc/machine-id 2>/dev/null | tr -d '\n')
  bid=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '-' | tr -d '\n')
  failed=$(systemctl list-units --state=failed --no-legend --no-pager 2>/dev/null | wc -l)
  hactive=$(systemctl is-active ladentra-boot-health 2>/dev/null || true)
  hresult=$(systemctl show -p Result --value ladentra-boot-health 2>/dev/null || true)
  health="$hactive/$hresult"
  passwd_sha=$(sha256sum /etc/passwd | awk '{print $1}')
  group_sha=$(sha256sum /etc/group | awk '{print $1}')
  shadow_sha=$(sha256sum /etc/shadow | awk '{print $1}')
  log system.machine_id "$mid"
  log system.boot_id "$bid"
  log system.failed_units "$failed"
  log system.health "$health"
  log system.passwd_sha "$passwd_sha"
  log system.group_sha "$group_sha"
  log system.root_shadow_sha "$shadow_sha"
  log system.accounts "$(awk -F: 'END{print NR}' /etc/passwd) $(awk -F: 'END{print NR}' /etc/group) $(grep -c '^root:' /etc/passwd) $(grep -c '^root:' /etc/group)"
  state_set system.machine_id "$mid"
  state_set system.boot_id "$bid"
  state_set system.passwd_sha "$passwd_sha"
  state_set system.group_sha "$group_sha"
  state_set system.root_shadow_sha "$shadow_sha"
  state_set system.accounts "$(awk -F: 'END{print NR}' /etc/passwd) $(awk -F: 'END{print NR}' /etc/group) $(grep -c '^root:' /etc/passwd) $(grep -c '^root:' /etc/group)"
  log system.usr "$(findmnt -no SOURCE,FSTYPE,OPTIONS /usr | tr '\n' ';')"
  log system.usr_ro "$(findmnt -no OPTIONS /usr | grep -q 'ro' && echo yes || echo no)"
  log system.verity "$(dmsetup table usr 2>/dev/null | head -1)"
  log system.usrhash "$(tr '\0' '\n' < /proc/cmdline | grep -o 'usrhash=[0-9a-f]*' | head -1 | cut -d= -f2)"
  log system.cmdline "$(tr '\0' ' ' < /proc/cmdline)"
  log system.os_release "$(grep -E '^(NAME|ID)=' /etc/os-release | tr '\n' ';')"
  log system.presets "$(find /etc/systemd/system -type l 2>/dev/null | wc -l)"
  log system.journal_boots "$(journalctl --list-boots --no-pager 2>/dev/null | tail -n +2 | awk '{print $2}' | tr '\n' ',')"
  log system.journal_disk_usage "$(journalctl --disk-usage 2>/dev/null | tr '\n' ';')"
  log system.uptime "$(cut -d' ' -f1 /proc/uptime)"
  [ "$failed" = 0 ] || bad system.failed_units "$failed"
}

create_marker() {
  local name=$1 path=$2 content=$3
  printf '%s\n' "$content" > "$path" || { bad "marker.$name" "create-failed"; return 1; }
  chmod 0644 "$path"
  chown 0:0 "$path"
  sync
  log "marker.$name.sha" "$(sha256sum "$path" | awk '{print $1}')"
  log "marker.$name.stat" "$(stat -c '%a %u %g %s' "$path")"
  state_set "marker.$name.sha" "$(sha256sum "$path" | awk '{print $1}')"
  state_set "marker.$name.stat" "$(stat -c '%a %u %g %s' "$path")"
}

check_marker() {
  local name=$1 path=$2 want got wstat gstat
  want=$(state_get "marker.$name.sha") || { bad "marker.$name" "no-state"; return 1; }
  wstat=$(state_get "marker.$name.stat") || { bad "marker.$name" "no-stat"; return 1; }
  if [ ! -f "$path" ]; then bad "marker.$name" "missing"; return 1; fi
  got=$(sha256sum "$path" | awk '{print $1}')
  gstat=$(stat -c '%a %u %g %s' "$path")
  if [ "$got" = "$want" ] && [ "$gstat" = "$wstat" ]; then
    good "marker.$name" "$got"
  else
    bad "marker.$name" "want=$want/$wstat got=$got/$gstat"
  fi
}

make_state() {
  local state=$1 i n
  mkdir -p "$state"/{config,config/nested,data/small,links,permissions,xattrs,nested/a/b,empty-dir} || return 1
  cat > "$state/config/app.conf" <<'EOF'
# Ladentra FS0-D1 application configuration
mode = "S0"
recovery_scope = "/var/lib/ladentra/fs0-d1"
EOF
  cat > "$state/config/network.conf" <<'EOF'
# deterministic S0 network configuration
interface = "none"
address = "192.0.2.10/24"
EOF
  cat > "$state/config/nested/deep.conf" <<'EOF'
deep = true
EOF
  i=0
  while [ "$i" -lt 100 ]; do
    n=$(printf '%03d' "$i")
    { printf 'LADENTRA-FS0-D1-SMALL-%s\n' "$n"; head -c 4064 /dev/zero | tr '\0' 'A'; } > "$state/data/small/file-$n.txt"
    i=$((i + 1))
  done
  yes 'LADENTRA-FS0-D1-COMPRESSIBLE-PATTERN-0123456789ABCDEF' | head -c 16777216 > "$state/data/compressible.bin"
  if [ -n "${TOOL:-}" ] && [ -f "$TOOL/corpus/random-4m.bin" ]; then
    cp "$TOOL/corpus/random-4m.bin" "$state/data/poorly-compressible.bin" || return 1
  else
    dd if=/dev/urandom of="$state/data/poorly-compressible.bin" bs=1M count=4 status=none || return 1
  fi
  printf 'LADENTRA-FS0-D1-NESTED-DEEP\n' > "$state/nested/a/b/deep-file.txt"
  ln -s ../config/app.conf "$state/links/current"
  ln -s ../data "$state/links/data"
  ln -s missing-target "$state/links/broken"
  printf 'public\n' > "$state/permissions/public.txt"
  printf 'private\n' > "$state/permissions/private.txt"
  printf 'group-readable\n' > "$state/permissions/group-readable.txt"
  printf '#!/bin/sh\nprintf "executable\\n"\n' > "$state/permissions/executable.sh"
  printf 'readonly\n' > "$state/permissions/readonly.txt"
  chmod 0644 "$state/permissions/public.txt"
  chmod 0600 "$state/permissions/private.txt"
  chmod 0640 "$state/permissions/group-readable.txt"
  chmod 0750 "$state/permissions/executable.sh"
  chmod 0444 "$state/permissions/readonly.txt"
  chown 1000:1000 "$state/permissions/private.txt"
  chown 1000:100 "$state/permissions/group-readable.txt"
  printf 'xattr payload\n' > "$state/xattrs/with-xattrs.txt"
  if toolrun "$TOOL/usr/bin/setfattr" -n user.ladentra.note -v 'fs0-d1-s0' "$state/xattrs/with-xattrs.txt" 2>/dev/null \
     && toolrun "$TOOL/usr/bin/setfattr" -n user.ladentra.kind -v 'metadata-test' "$state/xattrs/with-xattrs.txt" 2>/dev/null; then
    log xattrs.supported yes
    state_set xattrs.supported yes
  else
    log xattrs.supported no
    state_set xattrs.supported no
  fi
  chmod 0755 "$state/config" "$state/config/nested" "$state/data" "$state/data/small" "$state/links" \
    "$state/permissions" "$state/xattrs" "$state/nested" "$state/nested/a" "$state/nested/a/b" "$state/empty-dir"
  sync
  log corpus.compressible_sha "$(sha256sum "$state/data/compressible.bin" | awk '{print $1}')"
  log corpus.random_sha "$(sha256sum "$state/data/poorly-compressible.bin" | awk '{print $1}')"
  log corpus.logical_bytes "$(tree_du "$state")"
  log corpus.allocated_bytes "$(tree_alloc "$state")"
}

modify_state() {
  local state=$1
  printf 'mode = "S1"\nchanged = true\n' >> "$state/config/app.conf"
  printf 'S1-CHANGE\n' >> "$state/data/small/file-005.txt"
  printf 'S1-PRIVATE-CHANGE\n' > "$state/permissions/private.txt"
  rm -f "$state/config/network.conf" "$state/data/small/file-010.txt" "$state/links/broken"
  printf 'new in S1\n' > "$state/config/new-s1.conf"
  { printf 'LADENTRA-FS0-D1-S1-NEW\n'; head -c 2097100 /dev/zero | tr '\0' 'S'; } > "$state/data/new-s1.bin"
  printf 'S1 nested\n' > "$state/nested/a/b/s1.txt"
  chmod 0600 "$state/data/small/file-020.txt"
  chown 1000:1000 "$state/permissions/group-readable.txt"
  toolrun "$TOOL/usr/bin/setfattr" -n user.ladentra.changed -v 's1' "$state/xattrs/with-xattrs.txt" 2>/dev/null || true
  ln -sfn ../config/new-s1.conf "$state/links/current"
  sync
}

archive_ext4() {
  local state=$1 archive=$2
  local t0 t1
  t0=$(now_ns)
  manifest_tree "$state" "$ROOT/evidence/S0.manifest" || { bad ext4.manifest "build-failed"; return 1; }
  manifest_sha "$ROOT/evidence/S0.manifest" > "$ROOT/evidence/S0.manifest.sha256"
  timed ext4-save tar --xattrs --xattrs-include='*' --numeric-owner -C "$state" -cf "$archive" . || { bad ext4.archive "tar-failed"; return 1; }
  sync
  t1=$(now_ns)
  sha256sum "$archive" > "$archive.sha256"
  tar -tf "$archive" > "$ROOT/evidence/S0.archive.list" || { bad ext4.archive "list-failed"; return 1; }
  if grep -Eq '^/|(^|/)\.\.($|/)' "$ROOT/evidence/S0.archive.list"; then
    bad ext4.archive "unsafe-path"
  else
    good ext4.archive "safe-list"
  fi
  log ext4.archive_path "$archive"
  log ext4.archive_sha "$(sha256sum "$archive" | awk '{print $1}')"
  log ext4.archive_size "$(stat -c %s "$archive")"
  log ext4.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"
  log ext4.save_ms "$(( (t1 - t0) / 1000000 ))"
  log ext4.save_time "$(cat "$ROOT/evidence/time-ext4-save.txt" 2>/dev/null | tr '\n' ' ')"
  state_set s0.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"
  log s0.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"
  state_set ext4.archive_sha "$(sha256sum "$archive" | awk '{print $1}')"
  state_set ext4.archive_size "$(stat -c %s "$archive")"
  state_set s0.logical_bytes "$(tree_du "$state")"
  state_set s0.allocated_bytes "$(tree_alloc "$state")"
  return 0
}

restore_ext4() {
  local archive=$1 checksum=$2 expected_manifest=$3 target=$4 label=$5
  local tmp want actual
  guard_path "$archive" || return 1
  guard_path "$target" || return 1
  if [ -e "$target" ]; then bad "$label" "target-exists"; return 1; fi
  if [ ! -f "$archive" ]; then bad "$label" "archive-missing"; return 1; fi
  if [ ! -f "$checksum" ]; then bad "$label" "checksum-missing"; return 1; fi
  want=$(awk 'NR==1{print $1}' "$checksum")
  actual=$(sha256sum "$archive" | awk '{print $1}')
  if [ "$want" != "$actual" ]; then bad "$label" "checksum-mismatch"; return 1; fi
  if [ ! -f "$ROOT/evidence/S0.manifest" ]; then bad "$label" "manifest-missing"; return 1; fi
  actual=$(manifest_sha "$ROOT/evidence/S0.manifest")
  if [ "$actual" != "$expected_manifest" ]; then bad "$label" "manifest-identity-mismatch"; return 1; fi
  tmp="$ROOT/.restore-tmp-$$-$RANDOM"
  rm -rf "$tmp"
  mkdir -p "$tmp" || { bad "$label" "tmp-mkdir"; return 1; }
  if ! tar --xattrs --xattrs-include='*' --numeric-owner --same-owner -xpf "$archive" -C "$tmp" 2>"$ROOT/evidence/$label.tar.err"; then
    rm -rf "$tmp"
    bad "$label" "extract-failed"
    return 1
  fi
  if ! manifest_tree "$tmp" "$tmp.manifest"; then
    rm -rf "$tmp" "$tmp.manifest"
    bad "$label" "manifest-build-failed"
    return 1
  fi
  if ! files_equal "$tmp.manifest" "$ROOT/evidence/S0.manifest"; then
    rm -rf "$tmp" "$tmp.manifest"
    bad "$label" "manifest-mismatch"
    return 1
  fi
  mv "$tmp" "$target" || { rm -rf "$tmp" "$tmp.manifest"; bad "$label" "mv-failed"; return 1; }
  rm -f "$tmp.manifest"
  good "$label" "restored-and-verified"
  return 0
}

btrfs_show_field() {
  local path=$1 field=$2
  toolrun "$BTRFS" subvolume show "$path" 2>/dev/null | awk -v f="$field" '
    {
      line=$0
      sub(/^[ \t]+/, "", line)
      if (index(line, ":") == 0) next
      key=substr(line, 1, index(line, ":")-1)
      sub(/[ \t]+$/, "", key)
      if (key != f) next
      val=substr(line, index(line, ":")+1)
      sub(/^[ \t]+/, "", val)
      print val
      exit
    }'
}

btrfs_identity() {
  local path=$1 prefix=$2 uuid parent sid flags ro
  uuid=$(btrfs_show_field "$path" UUID)
  parent=$(btrfs_show_field "$path" 'Parent UUID')
  sid=$(btrfs_show_field "$path" 'Subvolume ID')
  flags=$(btrfs_show_field "$path" Flags)
  ro=$(toolrun "$BTRFS" property get -ts "$path" ro 2>/dev/null | awk -F= '{print $2}')
  log "$prefix.uuid" "$uuid"
  log "$prefix.parent_uuid" "$parent"
  log "$prefix.subvolid" "$sid"
  log "$prefix.flags" "$flags"
  log "$prefix.ro" "$ro"
  if [ -n "$uuid" ] && [ -n "$sid" ]; then return 0; else return 1; fi
}

snapshot_btrfs() {
  local state=$1 snap=$2
  mkdir -p "$ROOT/snapshots" || return 1
  manifest_tree "$state" "$ROOT/evidence/S0.manifest" || { bad btrfs.manifest "state-build-failed"; return 1; }
  manifest_sha "$ROOT/evidence/S0.manifest" > "$ROOT/evidence/S0.manifest.sha256"
  sync
  log btrfs.s0_manifest_before_snapshot "sha=$(manifest_sha "$ROOT/evidence/S0.manifest")"
  export_manifest manifest.s0 "$ROOT/evidence/S0.manifest"
  timed btrfs-save toolrun "$BTRFS" subvolume snapshot -r "$state" "$snap" || { bad btrfs.snapshot "create-failed"; return 1; }
  sync
  btrfs_identity "$snap" btrfs.s0 || { bad btrfs.identity "show-failed"; return 1; }
  if [ "$(btrfs_show_field "$snap" Flags)" != readonly ]; then bad btrfs.snapshot "not-readonly"; fi
  log btrfs.snapshot_ms "$(cat "$ROOT/evidence/ms-btrfs-save.txt" 2>/dev/null || echo 0)"
  log btrfs.snapshot_time "$(cat "$ROOT/evidence/time-btrfs-save.txt" 2>/dev/null | tr '\n' ' ')"
  manifest_tree "$snap" "$ROOT/evidence/S0.snapshot.manifest" || { bad btrfs.manifest "snapshot-build-failed"; return 1; }
  export_manifest manifest.s0_snapshot "$ROOT/evidence/S0.snapshot.manifest"
  if files_equal "$ROOT/evidence/S0.manifest" "$ROOT/evidence/S0.snapshot.manifest"; then
    good btrfs.snapshot_manifest "matches-S0"
  else
    bad btrfs.snapshot_manifest "differs-from-S0"
  fi
  if [ -z "$(toolrun "$BTRFS" subvolume list -o "$state" 2>/dev/null)" ]; then
    good btrfs.nested_scope "none"
    log btrfs.nested_scope.list ""
  else
    bad btrfs.nested_scope "nested-subvolume-present"
    log btrfs.nested_scope.list "$(toolrun "$BTRFS" subvolume list -o "$state" 2>/dev/null | tr '\n' ';')"
  fi
  toolrun "$BTRFS" subvolume list "$ROOT" > "$ROOT/evidence/btrfs-subvolumes.txt" 2>&1 || true
  state_set btrfs.s0.uuid "$(btrfs_show_field "$snap" UUID)"
  state_set btrfs.s0.parent_uuid "$(btrfs_show_field "$snap" 'Parent UUID')"
  state_set btrfs.s0.subvolid "$(btrfs_show_field "$snap" 'Subvolume ID')"
  state_set btrfs.state.uuid "$(btrfs_show_field "$state" UUID)"
  state_set s0.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"
  log s0.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"
  state_set s0.logical_bytes "$(tree_du "$state")"
  state_set s0.allocated_bytes "$(tree_alloc "$state")"
  return 0
}

restore_btrfs() {
  local snap=$1 target=$2 expected_uuid=$3 expected_parent=$4 expected_manifest=$5 label=$6
  local uuid parent ro actual
  guard_path "$snap" || return 1
  guard_path "$target" || return 1
  if [ -e "$target" ]; then bad "$label" "target-exists"; return 1; fi
  if [ ! -d "$snap" ]; then bad "$label" "snapshot-missing"; return 1; fi
  if ! toolrun "$BTRFS" subvolume show "$snap" >/dev/null 2>&1; then bad "$label" "snapshot-invalid"; return 1; fi
  uuid=$(btrfs_show_field "$snap" UUID)
  parent=$(btrfs_show_field "$snap" 'Parent UUID')
  ro=$(toolrun "$BTRFS" property get -ts "$snap" ro 2>/dev/null | awk -F= '{print $2}')
  if [ "$uuid" != "$expected_uuid" ]; then bad "$label" "identity-uuid-mismatch"; return 1; fi
  if [ "$parent" != "$expected_parent" ]; then bad "$label" "identity-parent-mismatch"; return 1; fi
  if [ "$ro" != true ]; then bad "$label" "snapshot-not-readonly"; return 1; fi
  if [ ! -f "$ROOT/evidence/S0.manifest" ]; then bad "$label" "manifest-missing"; return 1; fi
  actual=$(manifest_sha "$ROOT/evidence/S0.manifest")
  if [ "$actual" != "$expected_manifest" ]; then bad "$label" "manifest-identity-mismatch"; return 1; fi
  manifest_tree "$snap" "$ROOT/evidence/.$label.snapshot.manifest" || { bad "$label" "snapshot-manifest-failed"; return 1; }
  if ! files_equal "$ROOT/evidence/.$label.snapshot.manifest" "$ROOT/evidence/S0.manifest"; then
    rm -f "$ROOT/evidence/.$label.snapshot.manifest"
    bad "$label" "manifest-mismatch"
    return 1
  fi
  rm -f "$ROOT/evidence/.$label.snapshot.manifest"
  timed "$label" toolrun "$BTRFS" subvolume snapshot "$snap" "$target" || { bad "$label" "snapshot-create-failed"; return 1; }
  manifest_tree "$target" "$ROOT/evidence/.$label.manifest" || { bad "$label" "restore-manifest-failed"; return 1; }
  if ! files_equal "$ROOT/evidence/.$label.manifest" "$ROOT/evidence/S0.manifest"; then
    rm -f "$ROOT/evidence/.$label.manifest"
    toolrun "$BTRFS" subvolume delete "$target" >/dev/null 2>&1 || true
    bad "$label" "restored-manifest-mismatch"
    return 1
  fi
  rm -f "$ROOT/evidence/.$label.manifest"
  if [ "$(toolrun "$BTRFS" property get -ts "$target" ro 2>/dev/null | awk -F= '{print $2}')" != false ]; then
    bad "$label" "restored-not-writable"
    return 1
  fi
  log "$label.restore_ms" "$(cat "$ROOT/evidence/ms-$label.txt" 2>/dev/null || echo 0)"
  log "$label.restore_time" "$(cat "$ROOT/evidence/time-$label.txt" 2>/dev/null | tr '\n' ' ')"
  log "$label.uuid" "$(btrfs_show_field "$target" UUID)"
  log "$label.parent_uuid" "$(btrfs_show_field "$target" 'Parent UUID')"
  good "$label" "restored-and-verified"
  return 0
}

nested_demo() {
  local base="$ROOT/nested-demo"
  rm -rf "$base"
  mkdir -p "$base"
  toolrun "$BTRFS" subvolume create "$base/outer" >/dev/null 2>&1 || { bad btrfs.nested_demo "outer-create-failed"; return 1; }
  toolrun "$BTRFS" subvolume create "$base/outer/inner" >/dev/null 2>&1 || { bad btrfs.nested_demo "inner-create-failed"; return 1; }
  printf 'outer\n' > "$base/outer/outer.txt"
  printf 'inner\n' > "$base/outer/inner/inner.txt"
  sync
  toolrun "$BTRFS" subvolume snapshot -r "$base/outer" "$base/outer-snap" >/dev/null 2>&1 || { bad btrfs.nested_demo "snapshot-failed"; return 1; }
  if [ -f "$base/outer-snap/outer.txt" ] && [ ! -f "$base/outer-snap/inner/inner.txt" ]; then
    good btrfs.nested_demo "nested-subvolume-excluded"
    log btrfs.nested_demo.detail "outer.txt=present; inner/inner.txt=absent"
  else
    bad btrfs.nested_demo "unexpected-snapshot-content"
  fi
  log btrfs.nested_demo.list "$(toolrun "$BTRFS" subvolume list -o "$base/outer" 2>/dev/null | tr '\n' ';')"
}

measure_space() {
  local tag=$1 path=${2:-$ROOT/state}
  log "space.$tag.df" "$(df -B1 / | awk 'NR==2{print $2" "$3" "$4}')"
  log "space.$tag.state_logical" "$(tree_du "$path")"
  log "space.$tag.state_allocated" "$(tree_alloc "$path")"
  if [ "$(findmnt -no FSTYPE /)" = btrfs ]; then
    local du
    du=$(toolrun "$BTRFS" filesystem du -s --raw "$path" 2>/dev/null | awk 'NR==2{print $1" "$2" "$3}')
    log "space.$tag.btrfs_du" "$du"
    log "space.$tag.btrfs_usage" "$(toolrun "$BTRFS" filesystem usage -b / 2>/dev/null | grep -E 'Device size|Used:|Free \\(estimated\\)' | tr '\n' ';')"
  fi
}

phase_boot1() {
  local state="$ROOT/state" snap="$ROOT/snapshots/S0" archive="$ROOT/evidence/S0.tar" target="$ROOT/restore"
  local t0 t1 s0_sha s1_sha archive_sha snap_uuid snap_parent mntcpu_before mntcpu_after
  if [ -e "$ROOT" ]; then
    bad root.clean "scope-already-exists"
    return 1
  fi
  mkdir -p "$ROOT/evidence" || { bad root.evidence "mkdir"; return 1; }
  : > "$STATE_FILE"
  state_set profile "$PROFILE"
  state_set phase boot1
  log profile "$PROFILE"
  log phase boot1

  root_facts
  check_tools
  system_facts
  log pre.root_allocated "$(tree_alloc /var/lib/ladentra)"
  log pre.root_df "$(df -B1 / | awk 'NR==2{print $2" "$3" "$4}')"
  sample_metrics pre

  create_marker etc /etc/ladentra-fs0-d1-marker "LADENTRA-FS0-D1-ETC-$PROFILE"
  create_marker home /home/ladentra-fs0-d1-marker "LADENTRA-FS0-D1-HOME-$PROFILE"
  create_marker var /var/lib/ladentra/fs0-d1-marker "LADENTRA-FS0-D1-VAR-$PROFILE"

  if [ "$(findmnt -no FSTYPE /)" = btrfs ]; then
    toolrun "$BTRFS" subvolume create "$state" >/dev/null 2>&1 || { bad btrfs.state "create-failed"; return 1; }
  else
    mkdir -p "$state" || { bad ext4.state "mkdir"; return 1; }
  fi

  log prepare.start "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  make_state "$state" || { bad corpus.create "failed"; return 1; }
  log prepare.end "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  sync
  sample_metrics save.before
  t0=$(now_ns)

  if [ "$PROFILE" = ext4 ]; then
    archive_ext4 "$state" "$archive" || return 1
    s0_sha=$(state_get s0.manifest_sha)
  else
    snapshot_btrfs "$state" "$snap" || return 1
    s0_sha=$(state_get s0.manifest_sha)
    snap_uuid=$(state_get btrfs.s0.uuid)
    snap_parent=$(state_get btrfs.s0.parent_uuid)
  fi
  t1=$(now_ns)
  log save.total_ms "$(( (t1 - t0) / 1000000 ))"
  measure_space s0 "$state"
  sync
  sample_metrics save.after

  sync
  sample_metrics s1.before
  t0=$(now_ns)
  modify_state "$state"
  sync
  t1=$(now_ns)
  manifest_tree "$state" "$ROOT/evidence/S1.manifest" || { bad s1.manifest "build-failed"; return 1; }
  export_manifest manifest.s1 "$ROOT/evidence/S1.manifest"
  s1_sha=$(manifest_sha "$ROOT/evidence/S1.manifest")
  log s1.manifest_sha "$s1_sha"
  log s1.modify_ms "$(( (t1 - t0) / 1000000 ))"
  log s1.diff_lines "$(manifest_diff_count "$ROOT/evidence/S0.manifest" "$ROOT/evidence/S1.manifest")"
  if [ "$s0_sha" != "$s1_sha" ]; then good s1.differs "yes"; else bad s1.differs "identical"; fi
  state_set s1.manifest_sha "$s1_sha"
  state_set s1.logical_bytes "$(tree_du "$state")"
  state_set s1.allocated_bytes "$(tree_alloc "$state")"
  measure_space s1 "$state"
  sync
  sample_metrics s1.after

  if [ "$PROFILE" = ext4 ]; then
    archive_sha=$(state_get ext4.archive_sha)
    if [ "$(sha256sum "$archive" | awk '{print $1}')" = "$archive_sha" ]; then good ext4.archive_preserved "yes"; else bad ext4.archive_preserved "changed"; fi
    if [ "$(manifest_sha "$ROOT/evidence/S0.manifest")" = "$s0_sha" ]; then good ext4.s0_preserved "yes"; else bad ext4.s0_preserved "changed"; fi
    mkdir -p "$ROOT/evidence/negative"
    head -c $(( $(stat -c %s "$archive") / 2 )) "$archive" > "$ROOT/evidence/negative/truncated.tar"
    cp "$archive" "$ROOT/evidence/negative/corrupt.tar"
    printf '\000' | dd of="$ROOT/evidence/negative/corrupt.tar" bs=1 seek=5120 count=1 conv=notrunc status=none
    cp "$archive" "$ROOT/evidence/negative/truncated-checksum.tar"
    head -c $(( $(stat -c %s "$archive") / 2 )) "$archive" > "$ROOT/evidence/negative/truncated-checksum.tar"
    sha256sum "$ROOT/evidence/negative/truncated-checksum.tar" > "$ROOT/evidence/negative/truncated-checksum.tar.sha256"
    sha256sum "$archive" > "$ROOT/evidence/negative/missing-checksum.tar.sha256"
    cp "$archive" "$ROOT/evidence/negative/missing-checksum.tar"
    # 1. truncated archive with the original checksum.
    cp "$archive.sha256" "$ROOT/evidence/negative/truncated.tar.sha256"
    NEG_EXPECT=1
    restore_ext4 "$ROOT/evidence/negative/truncated.tar" "$ROOT/evidence/negative/truncated.tar.sha256" "$s0_sha" "$ROOT/neg-restore-truncated" neg.ext4.truncated
    # 2. truncated archive with a self-consistent checksum; extraction must fail.
    restore_ext4 "$ROOT/evidence/negative/truncated-checksum.tar" "$ROOT/evidence/negative/truncated-checksum.tar.sha256" "$s0_sha" "$ROOT/neg-restore-truncated-valid" neg.ext4.truncated_valid_checksum
    # 3. corrupted archive.
    cp "$archive.sha256" "$ROOT/evidence/negative/corrupt.tar.sha256"
    restore_ext4 "$ROOT/evidence/negative/corrupt.tar" "$ROOT/evidence/negative/corrupt.tar.sha256" "$s0_sha" "$ROOT/neg-restore-corrupt" neg.ext4.corrupt
    # 4. missing checksum and missing archive.
    restore_ext4 "$ROOT/evidence/negative/missing-checksum.tar" "$ROOT/evidence/negative/no-such.sha256" "$s0_sha" "$ROOT/neg-restore-nosha" neg.ext4.missing_checksum
    restore_ext4 "$ROOT/evidence/negative/no-such.tar" "$ROOT/evidence/negative/no-such.sha256" "$s0_sha" "$ROOT/neg-restore-noarchive" neg.ext4.missing_archive
    NEG_EXPECT=0
    for p in neg-restore-truncated neg-restore-truncated-valid neg-restore-corrupt neg-restore-nosha neg-restore-noarchive; do
      if [ -e "$ROOT/$p" ]; then bad "neg.ext4.$p" "target-created"; else good "neg.ext4.$p" "no-target"; fi
    done
    if [ "$(manifest_sha "$ROOT/evidence/S1.manifest")" = "$(state_get s1.manifest_sha)" ]; then good neg.ext4.active_state "unchanged"; else bad neg.ext4.active_state "changed"; fi
    rm -f "$ROOT/evidence/negative/truncated.tar" "$ROOT/evidence/negative/corrupt.tar" "$ROOT/evidence/negative/truncated-checksum.tar" "$ROOT/evidence/negative/missing-checksum.tar"
    # Actual restore to a new directory.
    sync
    sample_metrics restore.before
    t0=$(now_ns)
    restore_ext4 "$archive" "$archive.sha256" "$s0_sha" "$target" ext4.restore || return 1
    t1=$(now_ns)
    log ext4.restore_ms "$(( (t1 - t0) / 1000000 ))"
    state_set restore.manifest_sha "$(manifest_tree "$target" "$ROOT/evidence/Restored.manifest" >/dev/null 2>&1; manifest_sha "$ROOT/evidence/Restored.manifest")"
    sync
    sample_metrics restore.after
  else
    if [ "$(btrfs_show_field "$snap" UUID)" = "$snap_uuid" ] && [ "$(toolrun "$BTRFS" property get -ts "$snap" ro 2>/dev/null | awk -F= '{print $2}')" = true ]; then
      good btrfs.s0_preserved "yes"
    else
      bad btrfs.s0_preserved "changed"
    fi
    if grep -q 'snapshots' "$ROOT/evidence/S0.manifest"; then bad btrfs.snapshot_nested "snapshot-inside-source"; else good btrfs.snapshot_nested "not-inside-source"; fi
    # Negative: write to the read-only snapshot.
    if touch "$snap/forbidden-write" 2>/dev/null; then
      rm -f "$snap/forbidden-write"
      bad neg.btrfs.readonly_write "write-succeeded"
    else
      good neg.btrfs.readonly_write "write-rejected"
    fi
    rm -f "$snap/forbidden-write" 2>/dev/null || true
    # Negative: missing snapshot and wrong identity.
    NEG_EXPECT=1
    restore_btrfs "$ROOT/snapshots/does-not-exist" "$ROOT/neg-restore-missing" "$snap_uuid" "$snap_parent" "$s0_sha" neg.btrfs.missing
    restore_btrfs "$snap" "$ROOT/neg-restore-wrong-uuid" "00000000-0000-0000-0000-000000000000" "$snap_parent" "$s0_sha" neg.btrfs.wrong_uuid
    # Negative: a read-only snapshot of S1 has a different manifest.
    toolrun "$BTRFS" subvolume snapshot -r "$state" "$ROOT/snapshots/S1-bad" >/dev/null 2>&1 || bad neg.btrfs.s1_bad "create-failed"
    restore_btrfs "$ROOT/snapshots/S1-bad" "$ROOT/neg-restore-manifest" "$(btrfs_show_field "$ROOT/snapshots/S1-bad" UUID)" "$(btrfs_show_field "$ROOT/snapshots/S1-bad" 'Parent UUID')" "$s0_sha" neg.btrfs.manifest_mismatch
    NEG_EXPECT=0
    for p in neg-restore-missing neg-restore-wrong-uuid neg-restore-manifest; do
      if [ -e "$ROOT/$p" ]; then bad "neg.btrfs.$p" "target-created"; else good "neg.btrfs.$p" "no-target"; fi
    done
    if [ "$(manifest_sha "$ROOT/evidence/S1.manifest")" = "$(state_get s1.manifest_sha)" ]; then good neg.btrfs.active_state "unchanged"; else bad neg.btrfs.active_state "changed"; fi
    nested_demo
    # Actual restore: writable snapshot of the read-only S0.
    sync
    sample_metrics restore.before
    t0=$(now_ns)
    restore_btrfs "$snap" "$target" "$snap_uuid" "$snap_parent" "$s0_sha" btrfs.restore || return 1
    t1=$(now_ns)
    log btrfs.restore_total_ms "$(( (t1 - t0) / 1000000 ))"
    manifest_tree "$target" "$ROOT/evidence/Restored.manifest" || { bad btrfs.restore_manifest "build-failed"; return 1; }
    export_manifest manifest.restored "$ROOT/evidence/Restored.manifest"
    state_set restore.manifest_sha "$(manifest_sha "$ROOT/evidence/Restored.manifest")"
    state_set btrfs.restore.uuid "$(btrfs_show_field "$target" UUID)"
    state_set btrfs.restore.parent_uuid "$(btrfs_show_field "$target" 'Parent UUID')"
    log btrfs.restore.parent_uuid "$(btrfs_show_field "$target" 'Parent UUID')"
    log btrfs.restore.uuid "$(btrfs_show_field "$target" UUID)"
    sync
    sample_metrics restore.after
  fi

  # Verify the restored logical state against S0.
  if [ "$(manifest_sha "$ROOT/evidence/Restored.manifest")" = "$s0_sha" ]; then good restore.matches_s0 "yes"; else bad restore.matches_s0 "no"; fi
  for p in config/new-s1.conf data/new-s1.bin nested/a/b/s1.txt; do
    if [ -e "$target/$p" ]; then bad "restore.s1_added_absent.$p" "present"; else good "restore.s1_added_absent.$p" "absent"; fi
  done
  for p in config/network.conf data/small/file-010.txt; do
    if [ -e "$target/$p" ]; then good "restore.deleted_present.$p" "present"; else bad "restore.deleted_present.$p" "missing"; fi
  done
  if [ -L "$target/links/current" ] && [ "$(readlink "$target/links/current")" = ../config/app.conf ]; then good restore.symlink "ok"; else bad restore.symlink "bad"; fi
  if [ "$(stat -c '%u:%g' "$target/permissions/private.txt")" = 1000:1000 ] && [ "$(stat -c '%a' "$target/permissions/private.txt")" = 600 ]; then good restore.ownership "ok"; else bad restore.ownership "bad"; fi
  if [ "$(stat -c '%a' "$target/permissions/group-readable.txt")" = 640 ]; then good restore.mode "ok"; else bad restore.mode "bad"; fi
  if [ "$(state_get xattrs.supported)" = yes ]; then
    if toolrun "$TOOL/usr/bin/getfattr" -n user.ladentra.note --only-values "$target/xattrs/with-xattrs.txt" 2>/dev/null | grep -q fs0-d1-s0; then
      good restore.xattr "ok"
    else
      bad restore.xattr "missing"
    fi
  else
    log restore.xattr "SKIP:unsupported"
  fi
  printf 'write into restored state\n' > "$target/restored-write.txt" || bad restore.write "failed"
  sync
  if [ -f "$target/restored-write.txt" ]; then good restore.write "ok"; else bad restore.write "failed"; fi
  if [ "$(manifest_sha "$ROOT/evidence/S0.manifest")" = "$s0_sha" ]; then good restore.s0_unchanged "yes"; else bad restore.s0_unchanged "changed"; fi
  if [ "$PROFILE" != ext4 ] && [ "$(toolrun "$BTRFS" property get -ts "$snap" ro 2>/dev/null | awk -F= '{print $2}')" = true ]; then good restore.s0_readonly "yes"; else true; fi
  measure_space restored "$target"
  if [ "$PROFILE" != ext4 ]; then
    measure_space s0snap "$snap"
  fi

  # S1 must still exist after verification.
  if [ -f "$state/config/new-s1.conf" ] && [ "$(manifest_sha "$ROOT/evidence/S1.manifest")" = "$(state_get s1.manifest_sha)" ]; then
    good restore.s1_preserved "yes"
  else
    bad restore.s1_preserved "changed"
  fi

  if [ "$PROFILE" = ext4 ]; then
    if [ "$(sha256sum "$archive" | awk '{print $1}')" = "$(state_get ext4.archive_sha)" ]; then good restore.archive_unchanged "yes"; else bad restore.archive_unchanged "changed"; fi
  fi

  # Compression / extent observations.
  if command -v filefrag >/dev/null 2>&1; then
    log filefrag.compressible "$(filefrag -v "$state/data/compressible.bin" 2>/dev/null | grep -c encoded)"
    log filefrag.random "$(filefrag -v "$state/data/poorly-compressible.bin" 2>/dev/null | grep -c encoded)"
    filefrag -v "$state/data/compressible.bin" > "$ROOT/evidence/filefrag-compressible.txt" 2>&1 || true
    filefrag -v "$state/data/poorly-compressible.bin" > "$ROOT/evidence/filefrag-random.txt" 2>&1 || true
  fi
  if [ "$PROFILE" = btrfs-zstd ]; then
    if [ "$(filefrag -v "$state/data/compressible.bin" 2>/dev/null | grep -c encoded)" -gt 0 ]; then
      good btrfs.zstd_extents "encoded"
    else
      bad btrfs.zstd_extents "no-encoded-extents"
    fi
  fi

  system_facts
  sample_metrics final
  log s0.manifest "$ROOT/evidence/S0.manifest"
  log s1.manifest "$ROOT/evidence/S1.manifest"
  log restored.manifest "$ROOT/evidence/Restored.manifest"
  log restore.manifest_sha "$(state_get restore.manifest_sha)"
  log final.failed "$FAILED"
  sync
  if [ "$FAILED" -ne 0 ]; then
    log RESULT "FAIL:$FAILED"
    return 1
  fi
  log RESULT PASS
  return 0
}

phase_boot2() {
  local state="$ROOT/state" snap="$ROOT/snapshots/S0" archive="$ROOT/evidence/S0.tar" target="$ROOT/restore"
  local s0_sha s1_sha archive_sha snap_uuid snap_parent
  if [ ! -f "$STATE_FILE" ]; then bad boot2.state "missing-boot1-state"; log RESULT "FAIL:1"; return 1; fi
  s0_sha=$(state_get s0.manifest_sha) || { bad boot2.state "s0-sha"; return 1; }
  s1_sha=$(state_get s1.manifest_sha) || { bad boot2.state "s1-sha"; return 1; }
  local b1_machine_id b1_boot_id b1_passwd_sha b1_group_sha b1_shadow_sha
  b1_machine_id=$(state_get system.machine_id) || { bad boot2.state "machine-id"; return 1; }
  b1_boot_id=$(state_get system.boot_id) || { bad boot2.state "boot-id"; return 1; }
  b1_passwd_sha=$(state_get system.passwd_sha) || { bad boot2.state "passwd-sha"; return 1; }
  b1_group_sha=$(state_get system.group_sha) || { bad boot2.state "group-sha"; return 1; }
  b1_shadow_sha=$(state_get system.root_shadow_sha) || { bad boot2.state "shadow-sha"; return 1; }
  log boot1.machine_id "$b1_machine_id"
  log boot1.boot_id "$b1_boot_id"
  log boot2.s0_manifest_sha "$s0_sha"
  log boot2.s1_manifest_sha "$s1_sha"
  log profile "$PROFILE"
  log phase boot2
  root_facts
  check_tools
  system_facts

  check_marker etc /etc/ladentra-fs0-d1-marker
  check_marker home /home/ladentra-fs0-d1-marker
  check_marker var /var/lib/ladentra/fs0-d1-marker

  if [ "$(state_get profile)" != "$PROFILE" ]; then bad boot2.profile "mismatch"; fi
  local mid
  mid=$(cat /etc/machine-id)
  if [ "$mid" = "$b1_machine_id" ]; then good boot2.machine_id "stable"; else bad boot2.machine_id "changed"; fi
  if [ "$mid" = "$(state_get system.machine_id)" ]; then good boot2.machine_id_current "matches-state"; else bad boot2.machine_id_current "mismatch"; fi
  if [ "$b1_passwd_sha" = "$(sha256sum /etc/passwd | awk '{print $1}')" ]; then good boot2.accounts "stable"; else bad boot2.accounts "changed"; fi
  if [ "$b1_group_sha" = "$(sha256sum /etc/group | awk '{print $1}')" ]; then good boot2.group "stable"; else bad boot2.group "changed"; fi
  if [ "$b1_shadow_sha" = "$(sha256sum /etc/shadow | awk '{print $1}')" ]; then good boot2.root_shadow "stable"; else bad boot2.root_shadow "changed"; fi

  if [ ! -f "$ROOT/evidence/S0.manifest" ]; then bad boot2.s0_manifest "missing"; else
    if [ "$(manifest_sha "$ROOT/evidence/S0.manifest")" = "$s0_sha" ]; then good boot2.s0_manifest "stable"; else bad boot2.s0_manifest "changed"; fi
  fi
  if [ "$(manifest_sha "$ROOT/evidence/S1.manifest")" = "$s1_sha" ]; then good boot2.s1_manifest "stable"; else bad boot2.s1_manifest "changed"; fi
  manifest_tree "$state" "$ROOT/evidence/S1.boot2.manifest" || { bad boot2.s1_tree "manifest-failed"; return 1; }
  if files_equal "$ROOT/evidence/S1.boot2.manifest" "$ROOT/evidence/S1.manifest"; then good boot2.s1_tree "stable"; else bad boot2.s1_tree "changed"; fi
  if [ "$(manifest_sha "$ROOT/evidence/Restored.manifest")" = "$(state_get restore.manifest_sha)" ] && [ "$(state_get restore.manifest_sha)" = "$s0_sha" ]; then
    good boot2.restored_manifest "stable"
  else
    bad boot2.restored_manifest "changed"
  fi
  export_manifest manifest.restored_boot2 "$ROOT/evidence/Restored.manifest"
  manifest_tree "$target" "$ROOT/evidence/Restored.boot2.manifest" || { bad boot2.restored_tree "manifest-failed"; return 1; }
  export_manifest manifest.restored_tree_boot2 "$ROOT/evidence/Restored.boot2.manifest"
  log boot2.restored_tree_manifest_sha "$(manifest_sha "$ROOT/evidence/Restored.boot2.manifest")"
  local cmp_out extra_count changed_count missing_count extra_path extra_ok
  cmp_out=$(restored_tree_compare "$ROOT/evidence/Restored.manifest" "$ROOT/evidence/Restored.boot2.manifest")
  extra_count=${cmp_out%% *}; cmp_out=${cmp_out#* }
  changed_count=${cmp_out%% *}; cmp_out=${cmp_out#* }
  missing_count=${cmp_out%% *}; extra_path=${cmp_out#* }
  extra_ok=no
  if [ "$extra_count" = 1 ] && [ "$extra_path" = restored-write.txt ] \
     && [ "$changed_count" = 0 ] && [ "$missing_count" = 0 ]; then
    if [ ! -e "$target/restored-write-boot2.txt" ]; then extra_ok=yes; fi
  fi
  log boot2.restored_tree.compare "extra=$extra_count changed=$changed_count missing=$missing_count path=$extra_path"
  if [ "$extra_ok" = yes ]; then good boot2.restored_tree "only-boot1-write-marker"; else bad boot2.restored_tree "extra=$extra_count changed=$changed_count missing=$missing_count path=$extra_path"; fi
  if [ -f "$target/restored-write.txt" ]; then good boot2.restored_write_marker "present"; else bad boot2.restored_write_marker "missing"; fi
  printf 'write into restored state on boot2\n' > "$target/restored-write-boot2.txt" || bad boot2.restored_write "failed"
  sync
  if [ -f "$target/restored-write-boot2.txt" ]; then good boot2.restored_write "ok"; else bad boot2.restored_write "failed"; fi
  if [ "$(manifest_sha "$ROOT/evidence/S0.manifest")" = "$s0_sha" ]; then good boot2.s0_after_write "unchanged"; else bad boot2.s0_after_write "changed"; fi

  if [ "$PROFILE" = ext4 ]; then
    archive_sha=$(state_get ext4.archive_sha)
    if [ ! -f "$archive" ]; then
      bad boot2.archive "missing"
    elif [ "$(sha256sum "$archive" | awk '{print $1}')" = "$archive_sha" ]; then
      good boot2.archive "stable"
    else
      bad boot2.archive "changed"
    fi
    if [ -e "$ROOT/neg-restore-truncated" ]; then bad boot2.neg_targets "present"; else good boot2.neg_targets "absent"; fi
  else
    snap_uuid=$(state_get btrfs.s0.uuid)
    snap_parent=$(state_get btrfs.s0.parent_uuid)
    if [ ! -d "$snap" ]; then
      bad boot2.snapshot "missing"
    else
      if [ "$(btrfs_show_field "$snap" UUID)" = "$snap_uuid" ] && [ "$(btrfs_show_field "$snap" 'Parent UUID')" = "$snap_parent" ]; then
        good boot2.snapshot_identity "stable"
      else
        bad boot2.snapshot_identity "changed"
      fi
      if [ "$(toolrun "$BTRFS" property get -ts "$snap" ro 2>/dev/null | awk -F= '{print $2}')" = true ]; then
        good boot2.snapshot_ro "true"
      else
        bad boot2.snapshot_ro "false"
      fi
      if [ "$(toolrun "$BTRFS" property get -ts "$target" ro 2>/dev/null | awk -F= '{print $2}')" = false ]; then
        good boot2.restore_writable "true"
      else
        bad boot2.restore_writable "false"
      fi
      if [ "$(btrfs_show_field "$target" 'Parent UUID')" = "$snap_uuid" ]; then
        good boot2.restore_parent "matches-S0"
      else
        bad boot2.restore_parent "mismatch"
      fi
      log boot2.snapshot.uuid "$(btrfs_show_field "$snap" UUID)"
      log boot2.snapshot.parent_uuid "$(btrfs_show_field "$snap" 'Parent UUID')"
      log boot2.snapshot.ro "$(toolrun "$BTRFS" property get -ts "$snap" ro 2>/dev/null | awk -F= '{print $2}')"
      log boot2.restore.uuid "$(btrfs_show_field "$target" UUID)"
      log boot2.restore.parent_uuid "$(btrfs_show_field "$target" 'Parent UUID')"
      manifest_tree "$snap" "$ROOT/evidence/S0.boot2.manifest" || { bad boot2.snapshot_manifest "build-failed"; return 1; }
      if files_equal "$ROOT/evidence/S0.boot2.manifest" "$ROOT/evidence/S0.manifest"; then
        good boot2.snapshot_manifest "matches-S0"
      else
        bad boot2.snapshot_manifest "differs"
      fi
    fi
    if [ -e "$ROOT/neg-restore-missing" ] || [ -e "$ROOT/neg-restore-wrong-uuid" ] || [ -e "$ROOT/neg-restore-manifest" ]; then
      bad boot2.neg_targets "present"
    else
      good boot2.neg_targets "absent"
    fi
  fi

  journalctl -b -1 -o short-unix --no-pager > "$ROOT/evidence/journal-boot1.txt" 2>/dev/null || true
  if grep -q 'poweroff requested' "$ROOT/evidence/journal-boot1.txt" 2>/dev/null; then good boot2.journal_previous "present"; else bad boot2.journal_previous "missing"; fi
  local boots_list
  boots_list=$(journalctl --list-boots --no-pager 2>/dev/null || true)
  if printf '%s\n' "$boots_list" | grep -q "$b1_boot_id" && printf '%s\n' "$boots_list" | grep -q "$(state_get system.boot_id)"; then good boot2.journal_both_boots "yes"; else bad boot2.journal_both_boots "no"; fi

  if [ "$PROFILE" = btrfs-zstd ]; then
    log boot2.filefrag.compressible "$(filefrag -v "$state/data/compressible.bin" 2>/dev/null | grep -c encoded)"
    log boot2.filefrag.random "$(filefrag -v "$state/data/poorly-compressible.bin" 2>/dev/null | grep -c encoded)"
    filefrag -v "$state/data/compressible.bin" > "$ROOT/evidence/filefrag-compressible-boot2.txt" 2>&1 || true
    if [ "$(filefrag -v "$state/data/compressible.bin" 2>/dev/null | grep -c encoded)" -gt 0 ]; then
      good boot2.zstd_extents "encoded"
    else
      bad boot2.zstd_extents "no-encoded-extents"
    fi
    measure_space boot2state "$state"
  fi

  if [ "$FAILED" -ne 0 ]; then
    log final.failed "$FAILED"
    log RESULT "FAIL:$FAILED"
    return 1
  fi
  system_facts
  sync
  sample_metrics boot2
  log final.failed 0
  log RESULT PASS
  sync
  return 0
}

main() {
  case "$PROFILE" in ext4|btrfs|btrfs-zstd) ;; *) echo "invalid profile: $PROFILE" >&2; exit 2 ;; esac
  case "$PHASE" in boot1|boot2) ;; *) echo "invalid phase: $PHASE" >&2; exit 2 ;; esac
  mount_tooling || { log RESULT "FAIL:tooling"; exit 1; }
  if [ "$PHASE" = boot1 ]; then
    phase_boot1
  else
    phase_boot2
  fi
  rc=$?
  umount "$TOOL" 2>/dev/null || true
  exit "$rc"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main
fi
