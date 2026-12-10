#!/bin/bash
# LAD-FS0-D2-A guest harness. Runs only inside the disposable D2 VM.
# All test state lives under /var/lib/ladentra/fs0-d2/.
set -uo pipefail
LC_ALL=C
export LC_ALL

PROFILE=${1:-}
PHASE=${2:-}
ROOT=/var/lib/ladentra/fs0-d2
ROOT_DEV=vda4

log() { printf 'D2\t%s\t%s\n' "$1" "$2"; }
FAILED=0
bad() { log "$1" "FAIL:$2"; FAILED=$((FAILED + 1)); }
good() { log "$1" "PASS:$2"; }
STATE_FILE="$ROOT/evidence/boot1-state.tsv"

state_set() {
  [ "${PHASE:-}" = boot1 ] || return 0
  local tmp="$STATE_FILE.tmp"
  awk -F'\t' -v k="$1" '$1 != k' "$STATE_FILE" > "$tmp" 2>/dev/null || : > "$tmp"
  printf '%s\t%s\n' "$1" "$2" >> "$tmp" 2>/dev/null || return 0
  [ -s "$tmp" ] || return 0
  mv "$tmp" "$STATE_FILE" 2>/dev/null || return 0
}

state_get() {
  awk -F'\t' -v k="$1" '$1 == k { print $2; found=1; exit } END { if (!found) exit 1 }' "$STATE_FILE"
}

now_ns() { date +%s%N; }
manifest_sha() { sha256sum "$1" | awk '{print $1}'; }
tree_du() { du -sb "$1" 2>/dev/null | awk '{print $1}'; }
tree_alloc() { du -s -B1 "$1" 2>/dev/null | awk '{print $1}'; }
df_avail() { df -B1 / | awk 'NR==2{print $4}'; }
df_used() { df -B1 / | awk 'NR==2{print $3}'; }

manifest_tree() {
  local tree=$1 out=$2 tmp="$2.tmp"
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
    xattrs=$(getfattr -d -m - -h --absolute-names --encoding=base64 -- "$p" 2>/dev/null \
      | grep -v '^# file:' | tr '\n' ',' | sed 's/,$//')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$rel" "$type" "$hash" "$size" "$uid" "$gid" "$mode" "$target" "$xattrs" >> "$tmp" || return 1
  done < <(find "$tree" -print0 | sort -z)
  mv "$tmp" "$out"
}

export_manifest() {
  local prefix=$1 file=$2 n
  n=$(awk 'END{print NR-1}' "$file")
  awk -v p="$prefix" 'NR>1 {printf "D2\t%s.%d\t%s\n", p, NR-1, $0}' "$file"
  log "$prefix.lines" "$n"
}

check_tools() {
  local c
  for c in bash dd sync sha256sum stat df dumpe2fs tune2fs journalctl systemctl dmsetup findmnt blockdev getfattr setfattr awk grep sed du id head; do
    if command -v "$c" >/dev/null 2>&1; then log "tool.guest.$c" "$(command -v "$c")"; else log "tool.guest.$c" absent; bad "tool.guest.$c" "missing"; fi
  done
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
  log root.df_total_used_avail "$(df -B1 / | awk 'NR==2{print $2" "$3" "$4}')"
  log root.capacity_ok "$([ "$size" = 1073741824 ] && echo yes || echo no)"
  [ "$fstype" = ext4 ] || bad root.profile "expected ext4 got $fstype"
  case "$opts" in *rw*) ;; *) bad root.rw "not rw: $opts" ;; esac
  state_set root.source "$src"
  state_set root.device "$part"
  state_set root.fstype "$fstype"
  state_set root.size_bytes "$size"
}

system_facts() {
  local mid bid failed hactive hresult
  mid=$(cat /etc/machine-id 2>/dev/null | tr -d '\n')
  bid=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null | tr -d '-' | tr -d '\n')
  failed=$(systemctl list-units --state=failed --no-legend --no-pager 2>/dev/null | wc -l)
  hactive=$(systemctl is-active ladentra-boot-health 2>/dev/null || true)
  hresult=$(systemctl show -p Result --value ladentra-boot-health 2>/dev/null || true)
  log system.machine_id "$mid"
  log system.boot_id "$bid"
  log system.failed_units "$failed"
  log system.health "$hactive/$hresult"
  log system.passwd_sha "$(sha256sum /etc/passwd | awk '{print $1}')"
  log system.group_sha "$(sha256sum /etc/group | awk '{print $1}')"
  log system.root_shadow_sha "$(sha256sum /etc/shadow | awk '{print $1}')"
  log system.accounts "$(awk -F: 'END{print NR}' /etc/passwd) $(awk -F: 'END{print NR}' /etc/group)"
  log system.usr "$(findmnt -no SOURCE,FSTYPE,OPTIONS /usr | tr '\n' ';')"
  log system.usr_ro "$(findmnt -no OPTIONS /usr | grep -q 'ro' && echo yes || echo no)"
  log system.verity "$(dmsetup table usr 2>/dev/null | head -1)"
  log system.usrhash "$(tr '\0' '\n' < /proc/cmdline | grep -o 'usrhash=[0-9a-f]*' | head -1 | cut -d= -f2)"
  state_set system.machine_id "$mid"
  state_set system.boot_id "$bid"
  state_set system.passwd_sha "$(sha256sum /etc/passwd | awk '{print $1}')"
  state_set system.group_sha "$(sha256sum /etc/group | awk '{print $1}')"
  state_set system.root_shadow_sha "$(sha256sum /etc/shadow | awk '{print $1}')"
  [ "$failed" = 0 ] || bad system.failed_units "$failed"
}

create_marker() {
  local name=$1 path=$2 content=$3
  printf '%s\n' "$content" > "$path" || { bad "marker.$name" "create-failed"; return 1; }
  chmod 0644 "$path"; chown 0:0 "$path"; sync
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
  if [ "$got" = "$want" ] && [ "$gstat" = "$wstat" ]; then good "marker.$name" "$got"; else bad "marker.$name" "want=$want/$wstat got=$got/$gstat"; fi
}

make_state() {
  local state=$1 i n
  mkdir -p "$state"/{config,data/small,links,permissions,nested/a/b,empty-dir} || return 1
  cat > "$state/config/app.conf" <<'EOF'
# Ladentra FS0-D2 application configuration
mode = "pre-enospc"
recovery_scope = "/var/lib/ladentra/fs0-d2"
EOF
  printf 'deterministic D2 data\n' > "$state/config/notes.txt"
  i=0
  while [ "$i" -lt 100 ]; do
    n=$(printf '%03d' "$i")
    { printf 'LADENTRA-FS0-D2-SMALL-%s\n' "$n"; head -c 4064 /dev/zero | tr '\0' 'B'; } > "$state/data/small/file-$n.txt"
    i=$((i + 1))
  done
  yes 'LADENTRA-FS0-D2-COMPRESSIBLE-PATTERN-0123456789ABCDEF' | head -c 8388608 > "$state/data/compressible.bin"
  dd if=/dev/urandom of="$state/data/random.bin" bs=1M count=4 status=none || return 1
  printf 'LADENTRA-FS0-D2-NESTED-DEEP\n' > "$state/nested/a/b/deep-file.txt"
  ln -s ../config/app.conf "$state/links/current"
  ln -s ../data "$state/links/data"
  ln -s missing-target "$state/links/broken"
  printf 'public\n' > "$state/permissions/public.txt"
  printf 'private\n' > "$state/permissions/private.txt"
  chmod 0644 "$state/permissions/public.txt"
  chmod 0600 "$state/permissions/private.txt"
  chown 1000:1000 "$state/permissions/private.txt" 2>/dev/null || true
  chmod 0755 "$state/config" "$state/data" "$state/data/small" "$state/links" \
    "$state/permissions" "$state/nested" "$state/nested/a" "$state/nested/a/b" "$state/empty-dir"
  sync
  log corpus.compressible_sha "$(sha256sum "$state/data/compressible.bin" | awk '{print $1}')"
  log corpus.random_sha "$(sha256sum "$state/data/random.bin" | awk '{print $1}')"
  log corpus.logical_bytes "$(tree_du "$state")"
  log corpus.allocated_bytes "$(tree_alloc "$state")"
}

# fill_until_enospc FILLER CAP_BYTES CHUNK_MB
# Returns 10 on ENOSPC (expected), 12 on cap reached, 11 on other error.
# Logs only to stdout; never writes evidence files (fs may be full).
fill_until_enospc() {
  local filler=$1 cap=$2 chunk_mb=${3:-4}
  local written=0 err rc chunk_bytes=$((chunk_mb * 1024 * 1024)) seek_blocks
  while [ "$written" -lt "$cap" ]; do
    seek_blocks=$((written / 1048576))
    err=$(dd if=/dev/urandom of="$filler" bs=1M count="$chunk_mb" seek="$seek_blocks" conv=notrunc,fsync status=none 2>&1 >/dev/null)
    rc=$?
    if [ "$rc" -ne 0 ]; then
      log fill.error "rc=$rc err=$err"
      if printf '%s' "$err" | grep -q 'No space left'; then
        log fill.result "ENOSPC committed_bytes=$written"
        return 10
      fi
      log fill.result "OTHER_ERROR rc=$rc committed_bytes=$written"
      return 11
    fi
    written=$((written + chunk_bytes))
  done
  log fill.result "CAP committed_bytes=$written"
  return 12
}

phase_boot1() {
  local state="$ROOT/state" reserve="$ROOT/reserve.bin" filler="$ROOT/filler.bin"
  local avail_before cap rc slack
  if [ -e "$ROOT" ]; then bad root.clean "scope-already-exists"; return 1; fi
  mkdir -p "$ROOT/evidence" || { bad root.evidence "mkdir"; return 1; }
  : > "$STATE_FILE"
  state_set profile ext4
  log profile ext4
  log phase boot1

  root_facts
  check_tools
  system_facts
  log pre.df_total_used_avail "$(df -B1 / | awk 'NR==2{print $2" "$3" "$4}')"

  create_marker etc /etc/ladentra-fs0-d2-marker "LADENTRA-FS0-D2-ETC"
  create_marker home /home/ladentra-fs0-d2-marker "LADENTRA-FS0-D2-HOME"
  create_marker var /var/lib/ladentra/fs0-d2-marker "LADENTRA-FS0-D2-VAR"

  make_state "$state" || { bad corpus.create "failed"; return 1; }
  # Emergency reserve: poorly compressible, freed first during recovery.
  dd if=/dev/urandom of="$reserve" bs=1M count=16 status=none || { bad reserve.create "dd-failed"; return 1; }
  sync
  log reserve.size "$(stat -c %s "$reserve")"
  log reserve.sha "$(manifest_sha "$reserve")"
  state_set reserve.size "$(stat -c %s "$reserve")"
  state_set reserve.sha "$(manifest_sha "$reserve")"
  manifest_tree "$state" "$ROOT/evidence/S0.manifest" || { bad s0.manifest "build-failed"; return 1; }
  export_manifest manifest.s0 "$ROOT/evidence/S0.manifest"
  state_set s0.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"
  log s0.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"
  state_set corpus.logical_bytes "$(tree_du "$state")"
  state_set corpus.allocated_bytes "$(tree_alloc "$state")"
  : > "$filler"
  sync
  avail_before=$(df_avail)
  log fill.avail_before "$avail_before"
  log fill.used_before "$(df_used)"
  state_set avail_before_fill "$avail_before"
  cap=$((avail_before + 268435456))
  log fill.cap_bytes "$cap"
  log fill.root_size_bytes "$(state_get root.size_bytes)"
  log reserved.detail "$(dumpe2fs -h "/dev/$ROOT_DEV" 2>/dev/null | grep -E 'Block count:|Reserved block count:|Block size:' | tr '\n' ';' | tr '\t' ' ')"
  log writer.uid "$(id -u)"

  local t0 t1
  t0=$(now_ns)
  fill_until_enospc "$filler" "$cap" 4
  rc=$?
  t1=$(now_ns)
  log fill.elapsed_ms "$(( (t1 - t0) / 1000000 ))"
  log fill.rc "$rc"
  local enospc_avail filler_size_stop
  enospc_avail=$(df_avail)
  filler_size_stop=$(stat -c %s "$filler" 2>/dev/null || echo 0)
  log fill.filler_size "$filler_size_stop"
  log fill.avail_at_stop "$enospc_avail"
  log fill.used_at_stop "$(df_used)"
  if [ "$rc" = 10 ]; then
    good enospc.confirmed "dd ENOSPC"
  else
    bad enospc.confirmed "rc=$rc not ENOSPC"
  fi

  # First recovery step: free ONLY the emergency reserve. State is only
  # persisted after this point (no evidence writes while the fs is full).
  rm -f "$reserve"
  sync
  state_set fill.rc "$rc"
  state_set enospc.avail_at_stop "$enospc_avail"
  state_set filler.size_at_stop "$filler_size_stop"
  log recovery.avail_after_reserve_free "$(df_avail)"
  log recovery.used_after_reserve_free "$(df_used)"
  # Probe write + fsync must succeed with the freed reserve space.
  printf 'write after reserve freed\n' > "$ROOT/after-recovery.txt" || bad recovery.probe_write "failed"
  sync
  log recovery.probe_sha "$(manifest_sha "$ROOT/after-recovery.txt")"
  state_set probe.sha "$(manifest_sha "$ROOT/after-recovery.txt")"
  printf 'write after reserve freed\n' > "$ROOT/evidence/probe-copy.txt.tmp" 2>/dev/null || true
  if dd if="$ROOT/after-recovery.txt" of="$ROOT/probe-copy.bin" bs=1K count=1 conv=fsync status=none 2>/dev/null \
     && [ "$(manifest_sha "$ROOT/probe-copy.bin")" = "$(state_get probe.sha)" ]; then
    good recovery.probe_fsync "ok"
  else
    bad recovery.probe_fsync "failed"
  fi
  rm -f "$ROOT/evidence/probe-copy.txt.tmp"

  # Second recovery step: delete ONLY the test filler.
  rm -f "$filler"
  sync
  log recovery.avail_after_cleanup "$(df_avail)"
  log recovery.used_after_cleanup "$(df_used)"
  state_set avail_after_cleanup "$(df_avail)"
  slack=$((avail_before - $(df_avail)))
  log recovery.avail_vs_before_fill_delta "$slack"
  if [ -e "$filler" ]; then bad recovery.filler_removed "still-present"; else good recovery.filler_removed "yes"; fi
  if [ -e "$reserve" ]; then bad recovery.reserve_removed "still-present"; else good recovery.reserve_removed "yes"; fi
  if [ "$slack" -le 67108864 ]; then good recovery.space_restored "within-64MiB-of-before-fill"; else bad recovery.space_restored "delta=$slack"; fi
  if [ "$(df_avail)" -gt 268435456 ]; then good recovery.avail_positive "yes"; else bad recovery.avail_positive "avail=$(df_avail)"; fi

  # Pre-existing data must be intact after the full episode.
  manifest_tree "$state" "$ROOT/evidence/S0.after.manifest" || { bad s0.after_manifest "build-failed"; return 1; }
  export_manifest manifest.s0_after "$ROOT/evidence/S0.after.manifest"
  if [ "$(manifest_sha "$ROOT/evidence/S0.after.manifest")" = "$(state_get s0.manifest_sha)" ]; then
    good data.intact_after_enospc "yes"
  else
    bad data.intact_after_enospc "manifest differs"
  fi
  check_marker etc /etc/ladentra-fs0-d2-marker
  check_marker home /home/ladentra-fs0-d2-marker
  check_marker var /var/lib/ladentra/fs0-d2-marker

  # Kernel/journal evidence (space is available again now).
  journalctl -k --no-pager -n 300 > "$ROOT/evidence/kernel-after.txt" 2>/dev/null || true
  log kernel.ext4_error_lines "$(grep -c 'EXT4-fs error' "$ROOT/evidence/kernel-after.txt" 2>/dev/null || true)"
  log kernel.nospace_lines "$(grep -c 'No space left' "$ROOT/evidence/kernel-after.txt" 2>/dev/null || true)"
  log kernel.journal_sha "$(manifest_sha "$ROOT/evidence/kernel-after.txt")"

  system_facts
  log final.failed "$FAILED"
  sync
  if [ "$FAILED" -ne 0 ]; then log RESULT "FAIL:$FAILED"; return 1; fi
  log RESULT PASS
  return 0
}

phase_boot2() {
  local state="$ROOT/state" reserve="$ROOT/reserve.bin" filler="$ROOT/filler.bin"
  local b1_machine_id b1_boot_id b1_passwd_sha b1_group_sha b1_shadow_sha
  local b1_root_source b1_avail_cleanup
  if [ ! -f "$STATE_FILE" ]; then bad boot2.state "missing-boot1-state"; log RESULT "FAIL:1"; return 1; fi
  b1_machine_id=$(state_get system.machine_id) || { bad boot2.state "machine-id"; return 1; }
  b1_boot_id=$(state_get system.boot_id) || { bad boot2.state "boot-id"; return 1; }
  b1_passwd_sha=$(state_get system.passwd_sha) || { bad boot2.state "passwd-sha"; return 1; }
  b1_group_sha=$(state_get system.group_sha) || { bad boot2.state "group-sha"; return 1; }
  b1_shadow_sha=$(state_get system.root_shadow_sha) || { bad boot2.state "shadow-sha"; return 1; }
  b1_root_source=$(state_get root.source) || { bad boot2.state "root-source"; return 1; }
  b1_avail_cleanup=$(state_get avail_after_cleanup) || { bad boot2.state "avail-cleanup"; return 1; }
  log boot1.machine_id "$b1_machine_id"
  log boot1.boot_id "$b1_boot_id"
  log profile ext4
  log phase boot2
  root_facts
  check_tools
  system_facts

  check_marker etc /etc/ladentra-fs0-d2-marker
  check_marker home /home/ladentra-fs0-d2-marker
  check_marker var /var/lib/ladentra/fs0-d2-marker

  if [ "$(findmnt -no SOURCE /)" = "$b1_root_source" ]; then good boot2.root_identity "stable"; else bad boot2.root_identity "changed"; fi
  local mid
  mid=$(cat /etc/machine-id)
  if [ "$mid" = "$b1_machine_id" ]; then good boot2.machine_id "stable"; else bad boot2.machine_id "changed"; fi
  if [ "$b1_passwd_sha" = "$(sha256sum /etc/passwd | awk '{print $1}')" ]; then good boot2.accounts "stable"; else bad boot2.accounts "changed"; fi
  if [ "$b1_group_sha" = "$(sha256sum /etc/group | awk '{print $1}')" ]; then good boot2.group "stable"; else bad boot2.group "changed"; fi
  if [ "$b1_shadow_sha" = "$(sha256sum /etc/shadow | awk '{print $1}')" ]; then good boot2.root_shadow "stable"; else bad boot2.root_shadow "changed"; fi

  if [ -e "$filler" ]; then bad boot2.filler_absent "present"; else good boot2.filler_absent "absent"; fi
  if [ -e "$reserve" ]; then bad boot2.reserve_absent "present"; else good boot2.reserve_absent "absent"; fi
  if [ -f "$ROOT/after-recovery.txt" ] && [ "$(manifest_sha "$ROOT/after-recovery.txt")" = "$(state_get probe.sha)" ]; then
    good boot2.probe "stable"
  else
    bad boot2.probe "missing-or-changed"
  fi

  manifest_tree "$state" "$ROOT/evidence/S0.boot2.manifest" || { bad boot2.s0_manifest "build-failed"; return 1; }
  export_manifest manifest.s0_boot2 "$ROOT/evidence/S0.boot2.manifest"
  if [ "$(manifest_sha "$ROOT/evidence/S0.boot2.manifest")" = "$(state_get s0.manifest_sha)" ]; then
    good boot2.data_intact "yes"
  else
    bad boot2.data_intact "changed"
  fi
  log boot2.avail "$(df_avail)"
  log boot2.avail_vs_cleanup_delta "$((b1_avail_cleanup - $(df_avail)))"
  if [ "$(df_avail)" -gt 268435456 ]; then good boot2.avail_positive "yes"; else bad boot2.avail_positive "avail=$(df_avail)"; fi
  printf 'write on boot2\n' > "$ROOT/after-recovery-boot2.txt" || bad boot2.write "failed"
  sync
  if [ -f "$ROOT/after-recovery-boot2.txt" ]; then good boot2.write "ok"; else bad boot2.write "failed"; fi

  journalctl -b -1 -o short-unix --no-pager > "$ROOT/evidence/journal-boot1.txt" 2>/dev/null || true
  if grep -q 'poweroff requested' "$ROOT/evidence/journal-boot1.txt" 2>/dev/null; then good boot2.journal_previous "present"; else bad boot2.journal_previous "missing"; fi
  local boots_list
  boots_list=$(journalctl --list-boots --no-pager 2>/dev/null || true)
  if printf '%s\n' "$boots_list" | grep -q "$b1_boot_id" && printf '%s\n' "$boots_list" | grep -q "$(state_get system.boot_id)"; then good boot2.journal_both_boots "yes"; else bad boot2.journal_both_boots "no"; fi

  if [ "$FAILED" -ne 0 ]; then
    log final.failed "$FAILED"
    log RESULT "FAIL:$FAILED"
    return 1
  fi
  system_facts
  sync
  log final.failed 0
  log RESULT PASS
  return 0
}

main() {
  case "$PROFILE" in ext4) ;; *) echo "invalid profile: $PROFILE" >&2; exit 2 ;; esac
  case "$PHASE" in boot1|boot2) ;; *) echo "invalid phase: $PHASE" >&2; exit 2 ;; esac
  if [ "$PHASE" = boot1 ]; then phase_boot1; else phase_boot2; fi
  exit $?
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main
fi
