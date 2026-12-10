#!/bin/bash
# LAD-FS0-D3-B2 guest harness. Runs only inside the disposable D3-B2 VM.
# All test state lives under /var/lib/ladentra/fs0-d3/.
# Boot1 ends by holding an open, uncommitted SQLite transaction (T2);
# the host then SIGKILLs the QEMU process. Boot2 verifies recovery.
set -uo pipefail
LC_ALL=C
export LC_ALL

PROFILE=${1:-}
PHASE=${2:-}
TOKEN=${3:-}
ROOT=/var/lib/ladentra/fs0-d3
TOOL=/mnt/fs0-d3-tool
TOOLDEV=/dev/disk/by-id/virtio-FS0D1TOOL
BTRFS=
USAGE_OUT=
DB="$ROOT/db.sqlite"
SQL_OUT="$ROOT/evidence/sql-out.txt"
SQL_ERR="$ROOT/evidence/sql-err.txt"
SQLITE_PID=

log() { printf 'D3\t%s\t%s\n' "$1" "$2"; }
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

manifest_sha() { sha256sum "$1" | awk '{print $1}'; }
tree_du() { du -sb "$1" 2>/dev/null | awk '{print $1}'; }

toolrun() {
  if [ -n "${TOOL:-}" ] && [ -x "$TOOL/lib64/ld-linux-x86-64.so.2" ]; then
    "$TOOL/lib64/ld-linux-x86-64.so.2" --library-path "$TOOL/usr/lib:$TOOL/lib" "$@"
  else
    "$@"
  fi
}

mount_tooling() {
  local dev
  dev=$(readlink -f "$TOOLDEV" 2>/dev/null || true)
  if [ -z "$dev" ] || [ ! -b "$dev" ]; then bad tooling.device "missing:$TOOLDEV"; return 1; fi
  mkdir -p "$TOOL" || { bad tooling.mkdir "$TOOL"; return 1; }
  mount -t ext4 -o ro,nodev,nosuid "$dev" "$TOOL" || { bad tooling.mount "$dev"; return 1; }
  if [ ! -x "$TOOL/lib64/ld-linux-x86-64.so.2" ] || [ ! -x "$TOOL/usr/bin/btrfs" ]; then
    bad tooling.content "loader-or-btrfs-missing"; return 1
  fi
  BTRFS="$TOOL/usr/bin/btrfs"
  log tooling.device "$dev"
  log tooling.btrfs "$(toolrun "$BTRFS" --version 2>&1 | head -1)"
  return 0
}

usage_field() {
  local pat=$1
  printf '%s\n' "$USAGE_OUT" | awk -v pat="$pat" '
    { line=$0; gsub(/\t/, " ", line) }
    line ~ pat { n=split(line, parts, ":"); v=parts[n]; gsub(/[^0-9]/, "", v); print v; exit }'
}

capture_alloc() {
  local tag=$1 f
  log "alloc.$tag.df" "$(df -B1 / | awk 'NR==2{print $2" "$3" "$4}')"
  USAGE_OUT=$(toolrun "$BTRFS" filesystem usage -b / 2>/dev/null)
  log "alloc.$tag.usage_raw" "$(printf '%s' "$USAGE_OUT" | tr '\n' ';' | tr '\t' ' ')"
  log "alloc.$tag.device_size" "$(usage_field '^[ ]*Device size:')"
  log "alloc.$tag.device_allocated" "$(usage_field '^[ ]*Device allocated:')"
  log "alloc.$tag.device_unallocated" "$(usage_field '^[ ]*Device unallocated:')"
  log "alloc.$tag.used_total" "$(usage_field '^[ ]*Used:')"
  log "alloc.$tag.free_estimated" "$(usage_field 'Free \\(estimated\\):')"
  log "alloc.$tag.data_line" "$(printf '%s\n' "$USAGE_OUT" | grep -E '^Data,' | head -1 | tr '\t' ' ' | sed 's/  */ /g')"
  log "alloc.$tag.metadata_line" "$(printf '%s\n' "$USAGE_OUT" | grep -E '^Metadata,' | head -1 | tr '\t' ' ' | sed 's/  */ /g')"
  log "alloc.$tag.system_line" "$(printf '%s\n' "$USAGE_OUT" | grep -E '^System,' | head -1 | tr '\t' ' ' | sed 's/  */ /g')"
  log "alloc.$tag.globalreserve_line" "$(printf '%s\n' "$USAGE_OUT" | grep -E 'GlobalReserve' | head -1 | tr '\t' ' ' | sed 's/  */ /g')"
  log "alloc.$tag.fsdf_raw" "$(toolrun "$BTRFS" filesystem df / 2>/dev/null | tr '\n' ';' | tr '\t' ' ')"
  log "alloc.$tag.sysfs_dirs" "$(ls /sys/fs/btrfs 2>/dev/null | tr '\n' ',')"
  for f in $(find /sys/fs/btrfs -type f \( -name 'bytes_*' -o -name '*_used' -o -name '*_limit' \) 2>/dev/null | head -40); do
    log "alloc.$tag.sysfs.$(printf '%s' "$f" | tr '/' '_')" "$(cat "$f" 2>/dev/null)"
  done
  if [ "$tag" != enospc ]; then
    printf '%s\n' "$USAGE_OUT" > "$ROOT/evidence/alloc-$tag-usage.txt" 2>/dev/null || true
  fi
}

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
    xattrs=$(toolrun "$TOOL/usr/bin/getfattr" -d -m - -h --absolute-names --encoding=base64 -- "$p" 2>/dev/null \
      | grep -v '^# file:' | tr '\n' ',' | sed 's/,$//')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
      "$rel" "$type" "$hash" "$size" "$uid" "$gid" "$mode" "$target" "$xattrs" >> "$tmp" || return 1
  done < <(find "$tree" -print0 | sort -z)
  mv "$tmp" "$out"
}

export_manifest() {
  local prefix=$1 file=$2 n
  n=$(awk 'END{print NR-1}' "$file")
  awk -v p="$prefix" 'NR>1 {printf "D3\t%s.%d\t%s\n", p, NR-1, $0}' "$file"
  log "$prefix.lines" "$n"
}

now_ns() { date +%s%N; }

check_tools() {
  local c
  for c in bash sqlite3 sha256sum stat df journalctl systemctl dmsetup findmnt blockdev awk grep sed du id head mkfifo seq sleep sync getfattr mount umount; do
    if command -v "$c" >/dev/null 2>&1; then log "tool.guest.$c" "$(command -v "$c")"; else log "tool.guest.$c" absent; bad "tool.guest.$c" "missing"; fi
  done
  log tool.sqlite3_version "$(sqlite3 --version 2>/dev/null | head -1)"
  if [ -n "$BTRFS" ]; then log tool.payload.btrfs "$(toolrun "$BTRFS" --version 2>&1 | head -1)"; else bad tool.payload.btrfs "not-mounted"; fi
}

root_facts() {
  local src part fstype opts size
  src=$(findmnt -no SOURCE /)
  part=${src##*/}
  fstype=$(findmnt -no FSTYPE /)
  opts=$(findmnt -no OPTIONS /)
  size=$(blockdev --getsize64 "$src" 2>/dev/null || echo 0)
  log root.source "$src"
  log root.device "$part"
  log root.fstype "$fstype"
  log root.options "$opts"
  log root.size_bytes "$size"
  log root.capacity_ok "$([ "$size" = 1073741824 ] && echo yes || echo no)"
  [ "$fstype" = btrfs ] || bad root.profile "expected btrfs got $fstype"
  case "$opts" in *rw*) ;; *) bad root.rw "not rw: $opts" ;; esac
  case "$opts" in *compress=zstd:3*) log root.compression_zstd yes ;; *) bad root.compression_zstd "missing: $opts" ;; esac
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
  state_set "marker.$name.sha" "$(sha256sum "$path" | awk '{print $1}')"
}

check_marker() {
  local name=$1 path=$2 want got
  want=$(state_get "marker.$name.sha") || { bad "marker.$name" "no-state"; return 1; }
  if [ ! -f "$path" ]; then bad "marker.$name" "missing"; return 1; fi
  got=$(sha256sum "$path" | awk '{print $1}')
  if [ "$got" = "$want" ]; then good "marker.$name" "$got"; else bad "marker.$name" "want=$want got=$got"; fi
}

make_state() {
  local state=$1 i n
  mkdir -p "$state"/{config,data/small,links,nested/a/b} || return 1
  printf '# Ladentra FS0-D3 deterministic data\nmode = "pre-crash"\n' > "$state/config/app.conf"
  i=0
  while [ "$i" -lt 100 ]; do
    n=$(printf '%03d' "$i")
    { printf 'LADENTRA-FS0-D3-SMALL-%s\n' "$n"; head -c 4064 /dev/zero | tr '\0' 'C'; } > "$state/data/small/file-$n.txt"
    i=$((i + 1))
  done
  yes 'LADENTRA-FS0-D3-PATTERN-0123456789' | head -c 4194304 > "$state/data/pattern.bin"
  printf 'deep\n' > "$state/nested/a/b/deep-file.txt"
  ln -s ../config/app.conf "$state/links/current"
  ln -s missing-target "$state/links/broken"
  chmod 0755 "$state/config" "$state/data" "$state/data/small" "$state/links" "$state/nested" "$state/nested/a" "$state/nested/a/b"
  sync
  log corpus.logical_bytes "$(tree_du "$state")"
}

# ---- deterministic SQL generation (mirrored host-side in fs0_d3.py) ----
payload700() {
  local rep=$1 i=$2 prefix=$3 p
  printf -v p '%s:%s:%d' "$prefix" "${rep:0:700}" "$((i % 89))"
  printf '%s' "$p"
}

gen_s0_sql() {
  local out=$1 rep i p
  rep=$(printf '0123456789%.0s' $(seq 1 80))
  {
    printf 'CREATE TABLE items(id INTEGER PRIMARY KEY, grp TEXT NOT NULL, payload TEXT NOT NULL, val INTEGER NOT NULL);\n'
    printf 'CREATE INDEX idx_grp ON items(grp);\n'
    for ((i = 1; i <= 12000; i++)); do
      printf -v p 'r%05d:%s:%d' "$i" "${rep:0:700}" "$((i % 89))"
      printf "INSERT INTO items VALUES(%d,'g%d','%s',%d);\n" "$i" "$((i % 10))" "$p" "$(((i * 3) % 10007))"
    done
  } > "$out"
}

gen_s1_sql() {
  local out=$1 rep i p
  rep=$(printf '0123456789%.0s' $(seq 1 80))
  {
    printf "UPDATE items SET payload = payload || '-S1', val = val + 1 WHERE id %% 10 = 0;\n"
    printf 'DELETE FROM items WHERE id %% 100 = 0;\n'
    for ((i = 20001; i <= 20200; i++)); do
      printf -v p 'new1-%d:%s:%d' "$i" "${rep:0:700}" "$((i % 89))"
      printf "INSERT INTO items VALUES(%d,'g%d','%s',%d);\n" "$i" "$((i % 10))" "$p" "$(((i * 3) % 10007))"
    done
  } > "$out"
}

gen_t2_sql() {
  local out=$1 rep i p first=1
  rep=$(printf '0123456789%.0s' $(seq 1 80))
  {
    printf "UPDATE items SET payload = payload || '-T2', val = -1 WHERE id <= 6000;\n"
    printf "SELECT 'T2UPD:' || changes();\n"
    printf 'DELETE FROM items WHERE id BETWEEN 11001 AND 11100;\n'
    printf "SELECT 'T2DEL:' || changes();\n"
    printf 'INSERT INTO items VALUES'
    for ((i = 30001; i <= 32000; i++)); do
      printf -v p 't2row-%d:%s:%d' "$i" "${rep:0:700}" "$((i % 89))"
      if [ "$first" = 1 ]; then first=0; else printf ','; fi
      printf "\n(%d,'g0','%s',%d)" "$i" "$p" "$i"
    done
    printf ';\n'
    printf "SELECT 'T2INS:' || changes();\n"
  } > "$out"
}

sql_start() {
  rm -f "$ROOT/sql-in.fifo"
  mkfifo "$ROOT/sql-in.fifo" || return 1
  : > "$SQL_OUT"; : > "$SQL_ERR"
  sqlite3 "$DB" < "$ROOT/sql-in.fifo" > "$SQL_OUT" 2> "$SQL_ERR" &
  SQLITE_PID=$!
  exec 3> "$ROOT/sql-in.fifo"
}

sql_send() { printf '%s\n' "$1" >&3; }

sql_wait() {
  local i
  for i in $(seq 1 250); do
    grep -q "$1" "$SQL_OUT" 2>/dev/null && return 0
    sleep 0.2
  done
  log sql.timeout "pattern=$1"
  return 1
}

db_query() { sqlite3 -batch -noheader -list "$DB" "$1" 2>/dev/null; }
db_count() { db_query "SELECT count(*) FROM items;"; }
db_sums() { db_query "SELECT sum(id)||'/'||sum(val) FROM items;"; }
db_sha() {
  sqlite3 -batch -noheader -list "$DB" \
    "SELECT id||'|'||grp||'|'||payload||'|'||val FROM items ORDER BY id;" 2>/dev/null \
    | sha256sum | awk '{print $1}'
}
db_integrity() { sqlite3 -batch "$DB" "PRAGMA integrity_check;" 2>/dev/null | head -1; }

record_db_state() {
  local tag=$1
  log "db.$tag.count" "$(db_count)"
  log "db.$tag.sums" "$(db_sums)"
  log "db.$tag.sha" "$(db_sha)"
  log "db.$tag.integrity" "$(db_integrity)"
  log "db.$tag.bytes" "$(stat -c %s "$DB" 2>/dev/null || echo missing)"
  state_set "db.$tag.count" "$(db_count)"
  state_set "db.$tag.sums" "$(db_sums)"
  state_set "db.$tag.sha" "$(db_sha)"
}

db_session_phases() {
  gen_s0_sql "$ROOT/s0.sql" || { bad db.gen_s0 "failed"; return 1; }
  gen_s1_sql "$ROOT/s1.sql" || { bad db.gen_s1 "failed"; return 1; }
  gen_t2_sql "$ROOT/t2.sql" || { bad db.gen_t2 "failed"; return 1; }
  log db.sqlgen_done "s0=$(stat -c %s "$ROOT/s0.sql") s1=$(stat -c %s "$ROOT/s1.sql") t2=$(stat -c %s "$ROOT/t2.sql")"
  sql_start || { bad db.session_start "fifo-failed"; return 1; }
  log db.session_pid "$SQLITE_PID"
  sql_send "PRAGMA journal_mode=WAL;"
  sql_send "PRAGMA synchronous=FULL;"
  sql_send "PRAGMA wal_autocheckpoint=0;"
  sql_send "PRAGMA cache_size=100;"
  sql_send "BEGIN IMMEDIATE;"
  sql_send ".read $ROOT/s0.sql"
  sql_send "SELECT 'S0_LOADED';"
  sql_wait S0_LOADED || { bad db.s0_load "timeout"; return 1; }
  sql_send "COMMIT;"
  sql_send "SELECT 'S0_COMMITTED';"
  sql_wait S0_COMMITTED || { bad db.s0_commit "timeout"; return 1; }
  sql_send "PRAGMA wal_checkpoint(TRUNCATE);"
  sql_send "SELECT 'S0_CKPT';"
  sql_wait S0_CKPT || { bad db.s0_ckpt "timeout"; return 1; }
  record_db_state s0
  sync
  log db.s0_done "sqlerr=$(wc -c < "$SQL_ERR")"

  sql_send "BEGIN IMMEDIATE;"
  sql_send ".read $ROOT/s1.sql"
  sql_send "SELECT 'S1_LOADED';"
  sql_wait S1_LOADED || { bad db.s1_load "timeout"; return 1; }
  sql_send "COMMIT;"
  sql_send "SELECT 'S1_COMMITTED';"
  sql_wait S1_COMMITTED || { bad db.s1_commit "timeout"; return 1; }
  sql_send "PRAGMA wal_checkpoint(TRUNCATE);"
  sql_send "SELECT 'S1_CKPT';"
  sql_wait S1_CKPT || { bad db.s1_ckpt "timeout"; return 1; }
  record_db_state s1
  sync
  log db.s1_done "sqlerr=$(wc -c < "$SQL_ERR")"

  # T2: open transaction, never committed, connection held open.
  sql_send "PRAGMA cache_size=100;"
  sql_send "BEGIN IMMEDIATE;"
  sql_send ".read $ROOT/t2.sql"
  sql_send "SELECT 'T2_OPEN';"
  sql_wait T2_OPEN || { bad db.t2_open "timeout"; return 1; }
  sql_send "SELECT 'T2VISIBLE:'||count(*) FROM items WHERE id>=30001;"
  sql_wait 'T2VISIBLE:' || { bad db.t2_visible "timeout"; return 1; }
  log db.t2.visible "$(grep -o 'T2VISIBLE:[0-9]*' "$SQL_OUT" | tail -1)"
  log db.t2.updated_actual "$(grep -o 'T2UPD:[0-9]*' "$SQL_OUT" | tail -1 | cut -d: -f2)"
  log db.t2.deleted_actual "$(grep -o 'T2DEL:[0-9]*' "$SQL_OUT" | tail -1 | cut -d: -f2)"
  log db.t2.inserted_actual "$(grep -o 'T2INS:[0-9]*' "$SQL_OUT" | tail -1 | cut -d: -f2)"
  log db.t2.wal_bytes "$(stat -c %s "$DB-wal" 2>/dev/null || echo MISSING)"
  log db.t2.shm_bytes "$(stat -c %s "$DB-shm" 2>/dev/null || echo MISSING)"
  log db.t2.db_bytes "$(stat -c %s "$DB" 2>/dev/null || echo MISSING)"
  log db.t2.pragmas "cache=100 wal_autocheckpoint=0 synchronous=FULL journal=WAL"
  rm -f "$ROOT/s0.sql" "$ROOT/s1.sql" "$ROOT/t2.sql"
  return 0
}

db_recovery_checks() {
  # Capture db file state BEFORE any sqlite open (recovery happens on open).
  local f
  for f in "$DB" "$DB-wal" "$DB-shm"; do
    if [ -e "$f" ]; then log "dbfiles.pre.$(basename "$f")" "$(stat -c %s "$f")"
    else log "dbfiles.pre.$(basename "$f")" "ABSENT"; fi
  done
  local integ
  integ=$(db_integrity)
  log db.integrity "$integ"
  if [ "$integ" = ok ]; then good db.integrity_ok "ok"; else bad db.integrity_ok "got=$integ"; fi
  local cnt sums sha
  cnt=$(db_count); sums=$(db_sums); sha=$(db_sha)
  log db.recovered.count "$cnt"
  log db.recovered.sums "$sums"
  log db.recovered.sha "$sha"
  if [ "$cnt" = "$(state_get db.s1.count)" ] && [ "$sums" = "$(state_get db.s1.sums)" ] \
     && [ "$sha" = "$(state_get db.s1.sha)" ]; then
    good db.recovered_s1 "matches-S1"
  else
    bad db.recovered_s1 "count=$cnt sums=$sums sha=$sha"
  fi
  local t2n
  t2n=$(db_query "SELECT count(*) FROM items WHERE payload LIKE '%-T2' OR (id>=30001 AND id<=32000);")
  log db.t2_residue_count "$t2n"
  if [ "$t2n" = 0 ]; then good db.t2_absent "0"; else bad db.t2_absent "count=$t2n"; fi
  local deln
  deln=$(db_query "SELECT count(*) FROM items WHERE id BETWEEN 11001 AND 11100;")
  log db.t2_deleted_restored_count "$deln"
  if [ "$deln" = 99 ]; then good db.t2_deleted_restored "99"; else bad db.t2_deleted_restored "count=$deln"; fi

  # New committed transaction after recovery, then reopen-verify.
  cat > "$ROOT/probe.sql" <<'SQL'
BEGIN IMMEDIATE;
INSERT INTO items VALUES(40001,'probe','probe-after-recovery-40001',777);
INSERT INTO items VALUES(40002,'probe','probe-after-recovery-40002',778);
COMMIT;
SQL
  sqlite3 -batch "$DB" < "$ROOT/probe.sql" 2>/dev/null
  local prc=$?
  log db.probe_txn_rc "$prc"
  if [ "$prc" = 0 ]; then good db.probe_txn "committed"; else bad db.probe_txn "rc=$prc"; fi
  rm -f "$ROOT/probe.sql"
  log db.s2.count "$(db_count)"
  log db.s2.sums "$(db_sums)"
  log db.s2.sha "$(db_sha)"
  log db.s2.integrity "$(db_integrity)"
  sqlite3 -batch "$DB" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
  log db.final_wal_bytes "$(stat -c %s "$DB-wal" 2>/dev/null || echo ABSENT)"
}

phase_boot1() {
  local state="$ROOT/state"
  if [ -z "$TOKEN" ]; then echo "missing crash token" >&2; return 2; fi
  if [ -e "$ROOT" ]; then bad root.clean "scope-already-exists"; return 1; fi
  mkdir -p "$ROOT/evidence" || { bad root.evidence "mkdir"; return 1; }
  : > "$STATE_FILE"
  state_set profile btrfs-zstd
  log profile btrfs-zstd
  log phase boot1
  log launch.token "$TOKEN"

  root_facts
  check_tools
  system_facts
  capture_alloc pre
  create_marker etc /etc/ladentra-fs0-d3-marker "LADENTRA-FS0-D3-ETC"
  create_marker home /home/ladentra-fs0-d3-marker "LADENTRA-FS0-D3-HOME"
  create_marker var /var/lib/ladentra/fs0-d3-marker "LADENTRA-FS0-D3-VAR"
  make_state "$state" || { bad corpus.create "failed"; return 1; }
  manifest_tree "$state" "$ROOT/evidence/S0.manifest" || { bad s0.manifest "build-failed"; return 1; }
  export_manifest manifest.s0 "$ROOT/evidence/S0.manifest"
  state_set s0.manifest_sha "$(manifest_sha "$ROOT/evidence/S0.manifest")"

  db_session_phases || { log RESULT "FAIL:db-phases"; return 1; }
  sync
  # Crash-ready: T2 is open and uncommitted in the held sqlite session.
  log crash_ready "$TOKEN wal_bytes=$(stat -c %s "$DB-wal" 2>/dev/null || echo MISSING) session_pid=$SQLITE_PID"
  log crash_ready.hold "holding open T2; awaiting host SIGKILL"
  sleep 3600
  log RESULT "FAIL:hold-returned-unexpectedly"
  return 1
}

phase_boot2() {
  local state="$ROOT/state"
  local b1_machine_id b1_boot_id b1_passwd_sha b1_group_sha b1_shadow_sha b1_root_source
  if [ ! -f "$STATE_FILE" ]; then bad boot2.state "missing-boot1-state"; log RESULT "FAIL:1"; return 1; fi
  b1_machine_id=$(state_get system.machine_id) || { bad boot2.state "machine-id"; return 1; }
  b1_boot_id=$(state_get system.boot_id) || { bad boot2.state "boot-id"; return 1; }
  b1_passwd_sha=$(state_get system.passwd_sha) || { bad boot2.state "passwd-sha"; return 1; }
  b1_group_sha=$(state_get system.group_sha) || { bad boot2.state "group-sha"; return 1; }
  b1_shadow_sha=$(state_get system.root_shadow_sha) || { bad boot2.state "shadow-sha"; return 1; }
  b1_root_source=$(state_get root.source) || { bad boot2.state "root-source"; return 1; }
  log boot1.machine_id "$b1_machine_id"
  log boot1.boot_id "$b1_boot_id"
  log profile btrfs-zstd
  log phase boot2
  root_facts
  check_tools
  system_facts
  capture_alloc boot2

  check_marker etc /etc/ladentra-fs0-d3-marker
  check_marker home /home/ladentra-fs0-d3-marker
  check_marker var /var/lib/ladentra/fs0-d3-marker

  if [ "$(findmnt -no SOURCE /)" = "$b1_root_source" ]; then good boot2.root_identity "stable"; else bad boot2.root_identity "changed"; fi
  local mid
  mid=$(cat /etc/machine-id)
  if [ "$mid" = "$b1_machine_id" ]; then good boot2.machine_id "stable"; else bad boot2.machine_id "changed"; fi
  if [ "$b1_passwd_sha" = "$(sha256sum /etc/passwd | awk '{print $1}')" ]; then good boot2.accounts "stable"; else bad boot2.accounts "changed"; fi
  if [ "$b1_group_sha" = "$(sha256sum /etc/group | awk '{print $1}')" ]; then good boot2.group "stable"; else bad boot2.group "changed"; fi
  if [ "$b1_shadow_sha" = "$(sha256sum /etc/shadow | awk '{print $1}')" ]; then good boot2.root_shadow "stable"; else bad boot2.root_shadow "changed"; fi

  manifest_tree "$state" "$ROOT/evidence/S0.boot2.manifest" || { bad boot2.s0_manifest "build-failed"; return 1; }
  export_manifest manifest.s0_boot2 "$ROOT/evidence/S0.boot2.manifest"
  if [ "$(manifest_sha "$ROOT/evidence/S0.boot2.manifest")" = "$(state_get s0.manifest_sha)" ]; then
    good boot2.data_intact "yes"
  else
    bad boot2.data_intact "changed"
  fi

  db_recovery_checks

  journalctl -b -1 -o short-unix --no-pager > "$ROOT/evidence/journal-boot1.txt" 2>/dev/null || true
  if grep -q 'poweroff requested' "$ROOT/evidence/journal-boot1.txt" 2>/dev/null; then
    bad boot2.journal_boot1_no_poweroff "poweroff-found-unexpected"
  else
    good boot2.journal_boot1_no_poweroff "absent (crash boot)"
  fi
  local boots_list
  boots_list=$(journalctl --list-boots --no-pager 2>/dev/null || true)
  if printf '%s\n' "$boots_list" | grep -q "$b1_boot_id" && printf '%s\n' "$boots_list" | grep -q "$(state_get system.boot_id)"; then
    good boot2.journal_both_boots "yes"
  else
    bad boot2.journal_both_boots "no"
  fi
  journalctl -k --no-pager -n 200 > "$ROOT/evidence/kernel-boot2.txt" 2>/dev/null || true
  log kernel.btrfs_error_lines "$(grep -c 'BTRFS error' "$ROOT/evidence/kernel-boot2.txt" 2>/dev/null || true)"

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
  case "$PROFILE" in btrfs-zstd) ;; *) echo "invalid profile: $PROFILE" >&2; exit 2 ;; esac
  case "$PHASE" in boot1|boot2) ;; *) echo "invalid phase: $PHASE" >&2; exit 2 ;; esac
  mount_tooling || { log RESULT "FAIL:tooling"; exit 1; }
  if [ "$PHASE" = boot1 ]; then phase_boot1; else phase_boot2; fi
  rc=$?
  umount "$TOOL" 2>/dev/null || true
  exit "$rc"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main
fi
