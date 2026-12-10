#!/bin/bash
# FS0-B2-A guest harness: SQLite DB1 + journald namespace J1 on three
# pre-formatted test filesystems.  The script is sourced by the autonomous
# selftest with B2A_LIB_ONLY=1; the real run starts through main().
set -u
set -o pipefail
export LC_ALL=C

BASE=${B2A_BASE:-/tmp/fs0-b2a}
SNAP_FILE="$BASE/metrics.raw"
SQLDIR="$BASE/sql"
J1DIR="$BASE/j1"
J1_MESSAGES="$J1DIR/messages.txt"
TIMEFORMAT='%R %U %S'
rep=0
fs=system
wl=system
MACHINE_ID=""
JOURNAL_PATH=""
JPID=""
SNAP_FLUSHED=0

DB_ROWS_INITIAL=16000
DB_TX_INITIAL=160
DB_ROWS_INSERT=5000
DB_TX_INSERT=100
DB_ROWS_UPDATE=5000
DB_TX_UPDATE=100
DB_ROWS_DELETE=1000
DB_TX_DELETE=50
DB_SELECTS=2000
DB_ROWS_FINAL=20000
DB_UPDATED=5000
DB_DELETED_RANGE_START=16001
DB_DELETED_RANGE_END=17000
J1_COUNT=10000
J1_NOISE=1000
J1_MESSAGE_FILE_BYTES=20805222

emit() {
  if [ "$#" -ne 5 ]; then
    printf 'B2A\t0\terror\temit_arity\tgot_%s_expected_5\n' "$#"
    return 1
  fi
  printf 'B2A\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5"
}

now_ns() { date +%s%N; }

df_used() {
  [ "$#" -eq 1 ] || return 2
  df -B1 "$1" | awk 'NR==2{print $3}'
}

du_app() {
  [ "$#" -eq 1 ] || return 2
  du -sb "$1" | cut -f1
}

du_alloc() {
  [ "$#" -eq 1 ] || return 2
  du -s --block-size=1 "$1" | cut -f1
}

hash_dir() {
  [ "$#" -eq 1 ] || return 2
  (cd "$1" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')
}

hash_file() {
  [ "$#" -eq 1 ] || return 2
  sha256sum "$1" | awk '{print $1}'
}

stat_size() {
  [ "$#" -eq 1 ] || return 2
  stat -c %s "$1" 2>/dev/null || echo 0
}

cpu_now() {
  awk '/^cpu /{print $2,$3,$4,$5,$6,$7,$8,$9,$10,$11}' /proc/stat
}

mem_now() {
  awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SwapCached):/{gsub(" kB","",$2); sub(":","",$1); printf "%s=%s ",$1,$2}' /proc/meminfo
}

disk_now() {
  [ "$#" -eq 1 ] || return 2
  awk -v d="$1" '$3==d{print $4,$6,$8,$10}' /proc/diskstats
}

vm_now() {
  awk '/^(pgpgin|pgpgout|pswpin|pswpout) /{printf "%s=%s ",$1,$2}' /proc/vmstat
}

check_commands() {
  local c missing=""
  for c in awk base64 basename blkid blockdev cat cp cut date df du find findmnt \
           getconf grep head journalctl lsblk mkdir mount mountpoint mv \
           pgrep readlink rm sed seq sha256sum sleep sort stat sync \
           systemctl systemd-cat tail tr umount wc xargs sqlite3; do
    command -v "$c" >/dev/null 2>&1 || missing="$missing $c"
  done
  emit 0 system system commands_missing "$missing"
  [ -z "$missing" ]
}

check_test_devices() {
  local root_src rootdev base id dev size type mnt issues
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
  for id in FS0EXT4 FS0BTRFS FS0ZSTD; do
    dev=$(readlink -f "$base/virtio-$id" 2>/dev/null || true)
    if [ -z "$dev" ] || { [ ! -b "$dev" ] && [ "${FS0_TEST_DEV_ALLOW_FILE:-0}" != "1" ]; }; then
      emit 0 system system "device_$id" "missing"
      issues="$issues $id:missing"
      continue
    fi
    size=$(blockdev --getsize64 "$dev" 2>/dev/null || echo 0)
    type=$(lsblk -no TYPE "$dev" 2>/dev/null | head -1 || true)
    mnt=$(findmnt -no TARGET -S "$dev" 2>/dev/null || true)
    emit 0 system system "device_$id" "dev=$dev size=$size type=$type mounted=${mnt:-no}"
    [ "$size" = "2147483648" ] || issues="$issues $id:size"
    [ "$type" = "disk" ] || issues="$issues $id:type"
    [ -z "$mnt" ] || issues="$issues $id:mounted"
    [ "$dev" != "$rootdev" ] || issues="$issues $id:rootdev"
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
  local free need=268435456
  free=$(df -B1 /tmp | awk 'NR==2{print $4}')
  emit 0 system system tmp_free "$free"
  [ "$free" -ge "$need" ]
}

flush_snapshots() {
  if [ "${SNAP_FLUSHED:-0}" != "1" ] && [ -f "$SNAP_FILE" ]; then
    cat "$SNAP_FILE"
    SNAP_FLUSHED=1
  fi
}

prepare_dirs() {
  mkdir -p "$BASE" "$SQLDIR" "$J1DIR" || return 1
  if [ "${B2A_SKIP_MOUNT_DIRS:-0}" != "1" ]; then
    mkdir -p /mnt/fs0/ext4 /mnt/fs0/btrfs /mnt/fs0/zstd || return 1
  fi
  [ -w "$BASE" ] || return 1
  : > "$SNAP_FILE" || return 1
  return 0
}

write_snap_helper() {
  cat > "$BASE/snap.sh" <<'SNAP'
#!/bin/bash
set -u
edge=${1:-}
phase=${2:-}
[ -n "$edge" ] && [ -n "$phase" ] || exit 2
: "${REP:?}" "${FS:?}" "${WL:?}" "${SNAP_FILE:?}"
out() {
  printf 'B2A\t%s\t%s\t%s\t%s\t%s\n' "$REP" "$FS" "$WL" "$1" "$2" >> "$SNAP_FILE"
}
now=$(date +%s%N)
out "${phase}_${edge}_now_ns" "$now"
out "${phase}_${edge}_cpu_stat" "$(awk '/^cpu /{print $2,$3,$4,$5,$6,$7,$8,$9,$10,$11}' /proc/stat)"
out "${phase}_${edge}_mem" "$(awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SwapCached):/{gsub(" kB","",$2); sub(":","",$1); printf "%s=%s ",$1,$2}' /proc/meminfo)"
out "${phase}_${edge}_vm" "$(awk '/^(pgpgin|pgpgout|pswpin|pswpout) /{printf "%s=%s ",$1,$2}' /proc/vmstat)"
if [ -n "${DEV:-}" ]; then
  out "${phase}_${edge}_disk" "$(awk -v d="$DEV" '$3==d{print $4,$6,$8,$10}' /proc/diskstats)"
fi
if [ -n "${MNT:-}" ]; then
  out "${phase}_${edge}_df_used" "$(df -B1 "$MNT" | awk 'NR==2{print $3}')"
fi
if [ -n "${DBDIR:-}" ]; then
  out "${phase}_${edge}_du_alloc" "$(du -s --block-size=1 "$DBDIR" | cut -f1)"
fi
if [ -n "${DB:-}" ]; then
  out "${phase}_${edge}_db_bytes" "$(stat -c %s "$DB" 2>/dev/null || echo 0)"
  out "${phase}_${edge}_wal_bytes" "$(stat -c %s "$DB-wal" 2>/dev/null || echo 0)"
  out "${phase}_${edge}_shm_bytes" "$(stat -c %s "$DB-shm" 2>/dev/null || echo 0)"
fi
if [ "${SQLITE_MODE:-0}" = "1" ]; then
  pid=$(pgrep -n -x sqlite3 2>/dev/null || true)
  if [ -n "$pid" ] && [ -r "/proc/$pid/stat" ]; then
    out "${phase}_${edge}_sqlite_pid" "$pid"
    set -- $(awk '{print $14,$15}' "/proc/$pid/stat" 2>/dev/null || echo 0 0)
    out "${phase}_${edge}_sqlite_utime" "${1:-0}"
    out "${phase}_${edge}_sqlite_stime" "${2:-0}"
    set -- $(awk '/^(VmHWM|VmRSS):/{gsub(" kB","",$2); printf "%s ",$2}' "/proc/$pid/status" 2>/dev/null || echo 0 0)
    out "${phase}_${edge}_sqlite_hwm_kb" "${1:-0}"
    out "${phase}_${edge}_sqlite_rss_kb" "${2:-0}"
  fi
fi
if [ -n "${JPID:-}" ] && [ -r "/proc/$JPID/stat" ]; then
  out "${phase}_${edge}_journald_pid" "$JPID"
  set -- $(awk '{print $14,$15}' "/proc/$JPID/stat" 2>/dev/null || echo 0 0)
  out "${phase}_${edge}_journald_utime" "${1:-0}"
  out "${phase}_${edge}_journald_stime" "${2:-0}"
  set -- $(awk '/^(VmHWM|VmRSS):/{gsub(" kB","",$2); printf "%s ",$2}' "/proc/$JPID/status" 2>/dev/null || echo 0 0)
  out "${phase}_${edge}_journald_hwm_kb" "${1:-0}"
  out "${phase}_${edge}_journald_rss_kb" "${2:-0}"
fi
SNAP
  chmod +x "$BASE/snap.sh" || return 1
  return 0
}

make_compressible() {
  local i comp=""
  for i in $(seq 1 24); do
    comp="${comp}LADENTRA-B2A-COMPRESSIBLE-PATTERN-0123456789ABCDEF-"
  done
  printf '%s' "$comp"
}

generate_sql() {
  local comp noise_expr i t base a b
  comp=$(make_compressible)
  [ "${#comp}" -ge 760 ] || return 1
  noise_expr=""
  for i in $(seq 1 8); do
    [ -n "$noise_expr" ] && noise_expr="$noise_expr || "
    noise_expr="${noise_expr}hex(sha3(x||':n$i',256))"
  done
  mkdir -p "$SQLDIR" || return 1
  {
    echo '.bail on'
    echo '.output /dev/null'
    echo 'PRAGMA busy_timeout=5000;'
    echo 'PRAGMA page_size=4096;'
    echo 'PRAGMA journal_mode=WAL;'
    echo 'PRAGMA synchronous=FULL;'
    echo 'PRAGMA cache_size=-8192;'
    echo 'PRAGMA wal_autocheckpoint=0;'
    echo 'PRAGMA temp_store=MEMORY;'
    echo ".shell \"$BASE/snap.sh\" start create"
    echo 'CREATE TABLE noise(n INTEGER PRIMARY KEY, s TEXT NOT NULL);'
    printf 'WITH RECURSIVE c(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM c WHERE x<255) INSERT INTO noise(n,s) SELECT x+1, %s FROM c;\n' "$noise_expr"
    echo 'CREATE TABLE records(id INTEGER PRIMARY KEY, key TEXT NOT NULL, num1 INTEGER NOT NULL, num2 REAL NOT NULL, payload TEXT NOT NULL, filler TEXT NOT NULL);'
    echo 'CREATE UNIQUE INDEX idx_records_key ON records(key);'
    echo 'CREATE INDEX idx_records_num1 ON records(num1);'
    for t in $(seq 0 $((DB_TX_INITIAL-1))); do
      base=$((t*100+1))
      echo 'BEGIN IMMEDIATE;'
      printf 'WITH RECURSIVE c(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM c WHERE x<99) INSERT INTO records(id,key,num1,num2,payload,filler) SELECT %d+x, printf(\x27key-%%06d\x27,%d+x), (%d+x)%%100000, ((%d+x)%%1000)/10.0, substr(\x27%s\x27,1,760), (SELECT s FROM noise WHERE n=(((%d+x)-1)%%256)+1) FROM c;\n' "$base" "$base" "$base" "$base" "$comp" "$base"
      echo 'COMMIT;'
    done
    echo ".shell \"$BASE/snap.sh\" end create"
    echo ".output \"$BASE/pragma-create.txt\""
    echo 'PRAGMA journal_mode;'
    echo 'PRAGMA synchronous;'
    echo 'PRAGMA page_size;'
    echo 'PRAGMA cache_size;'
    echo 'PRAGMA wal_autocheckpoint;'
    echo 'PRAGMA temp_store;'
    echo '.output /dev/null'
    echo ".shell \"$BASE/snap.sh\" start insert"
    for t in $(seq 0 $((DB_TX_INSERT-1))); do
      base=$((DB_ROWS_INITIAL+t*50+1))
      echo 'BEGIN IMMEDIATE;'
      printf 'WITH RECURSIVE c(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM c WHERE x<49) INSERT INTO records(id,key,num1,num2,payload,filler) SELECT %d+x, printf(\x27key-%%06d\x27,%d+x), (%d+x)%%100000, ((%d+x)%%1000)/10.0, substr(\x27%s\x27,1,760), (SELECT s FROM noise WHERE n=(((%d+x)-1)%%256)+1) FROM c;\n' "$base" "$base" "$base" "$base" "$comp" "$base"
      echo 'COMMIT;'
    done
    echo ".shell \"$BASE/snap.sh\" end insert"
    echo ".shell \"$BASE/snap.sh\" start update"
    for t in $(seq 0 $((DB_TX_UPDATE-1))); do
      a=$((t*50+1))
      b=$((a+49))
      echo 'BEGIN IMMEDIATE;'
      printf "UPDATE records SET payload='UPDATED-'||substr(payload,1,700), num1=num1+1000, num2=num2+0.5 WHERE id BETWEEN %d AND %d;\n" "$a" "$b"
      echo 'COMMIT;'
    done
    echo ".shell \"$BASE/snap.sh\" end update"
    echo ".shell \"$BASE/snap.sh\" start delete"
    for t in $(seq 0 $((DB_TX_DELETE-1))); do
      a=$((DB_DELETED_RANGE_START+t*20))
      b=$((a+19))
      echo 'BEGIN IMMEDIATE;'
      printf 'DELETE FROM records WHERE id BETWEEN %d AND %d;\n' "$a" "$b"
      echo 'COMMIT;'
    done
    echo ".shell \"$BASE/snap.sh\" end delete"
    echo ".shell \"$BASE/snap.sh\" start select"
    echo "WITH RECURSIVE c(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM c WHERE x<$((DB_SELECTS-1))) SELECT count(*) FROM (SELECT (SELECT id FROM records WHERE key=printf('key-%06d',x+1)) AS id FROM c);"
    echo ".shell \"$BASE/snap.sh\" end select"
    echo ".shell \"$BASE/snap.sh\" start checkpoint"
    echo 'PRAGMA wal_checkpoint(TRUNCATE);'
    echo ".shell \"$BASE/snap.sh\" end checkpoint"
    echo ".output \"$BASE/pragma-final.txt\""
    echo 'PRAGMA journal_mode;'
    echo 'PRAGMA synchronous;'
    echo 'PRAGMA page_size;'
    echo 'PRAGMA cache_size;'
    echo 'PRAGMA wal_autocheckpoint;'
    echo 'PRAGMA temp_store;'
    echo '.output /dev/null'
    echo ".output \"$BASE/integrity-run.txt\""
    echo 'PRAGMA integrity_check;'
    echo '.output /dev/null'
  } > "$SQLDIR/all.sql" || return 1
  [ -s "$SQLDIR/all.sql" ] || return 1
  return 0
}

generate_j1_corpus() {
  local lines uniq noise sha sorted_sha gen_start gen_end
  gen_start=$(now_ns)
  mkdir -p "$J1DIR" || return 1
  awk 'BEGIN{srand(12345); for(i=0;i<65536;i++){ printf "%02x", int(rand()*256) }}' > "$J1DIR/random.hex" || return 1
  [ "$(stat_size "$J1DIR/random.hex")" = "131072" ] || return 1
  awk -v rf="$J1DIR/random.hex" 'BEGIN{
    while ((getline line < rf) > 0) rnd=rnd line;
    close(rf);
    pat="LADENTRA-J1-COMPRESSIBLE-PATTERN-0123456789ABCDEF-";
    rlen=length(rnd);
    for (s=1; s<=10000; s++) {
      total=64+((s*131)%4033);
      cls=(s%10==0)?"noise":"text";
      prefix=sprintf("seq=%06d class=%s size=%d payload=",s,cls,total);
      need=total-length(prefix);
      if (need<0) need=0;
      if (cls=="noise") {
        off=((s*97)%(rlen-need))+1;
        payload=substr(rnd,off,need);
      } else {
        payload="";
        while (length(payload)<need) payload=payload pat;
        payload=substr(payload,1,need);
      }
      print prefix payload;
    }
  }' > "$J1_MESSAGES" || return 1
  gen_end=$(now_ns)
  lines=$(wc -l < "$J1_MESSAGES")
  uniq=$(grep -oE 'seq=[0-9]{6}' "$J1_MESSAGES" | sort -u | wc -l)
  noise=$(grep -c 'class=noise' "$J1_MESSAGES")
  sha=$(hash_file "$J1_MESSAGES")
  sorted_sha=$(sort "$J1_MESSAGES" | sha256sum | awk '{print $1}')
  emit 0 corpus J1 messages_gen_ms "$(( (gen_end-gen_start)/1000000 ))"
  emit 0 corpus J1 messages_lines "$lines"
  emit 0 corpus J1 messages_bytes "$(stat_size "$J1_MESSAGES")"
  emit 0 corpus J1 messages_unique_seq "$uniq"
  emit 0 corpus J1 messages_noise "$noise"
  emit 0 corpus J1 messages_sha256 "$sha"
  emit 0 corpus J1 messages_sorted_sha256 "$sorted_sha"
  [ "$lines" -eq "$J1_COUNT" ] || return 1
  [ "$uniq" -eq "$J1_COUNT" ] || return 1
  [ "$noise" -eq "$J1_NOISE" ] || return 1
  [ "$(stat_size "$J1_MESSAGES")" -ge 20000000 ] || return 1
  return 0
}

mount_all() {
  mount -t ext4 -o rw,noatime,nodiscard /dev/disk/by-id/virtio-FS0EXT4 /mnt/fs0/ext4 || return 1
  mount -t btrfs -o rw,noatime,nodiscard /dev/disk/by-id/virtio-FS0BTRFS /mnt/fs0/btrfs || return 1
  mount -t btrfs -o rw,noatime,nodiscard,compress=zstd:3 /dev/disk/by-id/virtio-FS0ZSTD /mnt/fs0/zstd || return 1
  return 0
}

emit_mount_facts() {
  local name m fstype opts
  for name in ext4 btrfs zstd; do
    m=/mnt/fs0/$name
    fstype=$(findmnt -no FSTYPE "$m" 2>/dev/null || true)
    opts=$(findmnt -no OPTIONS "$m" 2>/dev/null || true)
    emit 0 system system "mount_${name}_fstype" "$fstype"
    emit 0 system system "mount_${name}_options" "$opts"
    emit 0 system system "mount_${name}_source" "$(findmnt -no SOURCE "$m" 2>/dev/null || true)"
  done
}

umount_test() {
  local m=$1
  [ "$#" -eq 1 ] || return 2
  if mountpoint -q "$m"; then
    umount "$m" || return 1
  fi
  return 0
}

mount_test_one() {
  local fs=$1 mnt=$2 dev=$3 fstype=$4 opts=$5
  [ "$#" -eq 5 ] || return 2
  mount -t "$fstype" -o "$opts" "/dev/disk/by-id/virtio-$dev" "$mnt" || return 1
  return 0
}

remount_test_one() {
  local fs=$1 mnt=$2 dev=$3 fstype=$4 opts=$5
  [ "$#" -eq 5 ] || return 2
  sync || return 1
  umount_test "$mnt" || return 1
  mount_test_one "$fs" "$mnt" "$dev" "$fstype" "$opts" || return 1
  emit 0 system system "remount_${fs}_fstype" "$(findmnt -no FSTYPE "$mnt" 2>/dev/null || true)"
  emit 0 system system "remount_${fs}_options" "$(findmnt -no OPTIONS "$mnt" 2>/dev/null || true)"
  return 0
}

fs_serial() {
  case "$1" in
    ext4) echo FS0EXT4 ;;
    btrfs) echo FS0BTRFS ;;
    zstd) echo FS0ZSTD ;;
    *) return 1 ;;
  esac
}

fs_dev() {
  case "$1" in
    ext4) echo vda ;;
    btrfs) echo vdb ;;
    zstd) echo vdc ;;
    *) return 1 ;;
  esac
}

fs_mount() { echo "/mnt/fs0/$1"; }

fs_fstype() {
  case "$1" in
    ext4) echo ext4 ;;
    btrfs|zstd) echo btrfs ;;
    *) return 1 ;;
  esac
}

fs_opts() {
  case "$1" in
    ext4|btrfs) echo "rw,noatime,nodiscard" ;;
    zstd) echo "rw,noatime,nodiscard,compress=zstd:3" ;;
    *) return 1 ;;
  esac
}

run_db() {
  local rep=$1 fs=$2 mnt=$3 dev=$4 dbdir db rc t0 t1 real user sys line
  [ "$#" -eq 4 ] || { emit 0 error run_db_args detail "got_$#_expected_4"; return 2; }
  dbdir="$mnt/db1"
  db="$dbdir/bench.db"
  rm -rf "$dbdir" || return 1
  mkdir -p "$dbdir" || return 1
  sync || true
  export REP="$rep" FS="$fs" WL="DB1" MNT="$mnt" DEV="$dev" DBDIR="$dbdir" DB="$db" SNAP_FILE SQLITE_MODE=1 JPID=
  : > "$BASE/db-stdout.tmp"
  : > "$BASE/db-stderr.tmp"
  t0=$(now_ns)
  { time sqlite3 -bail -batch "$db" < "$SQLDIR/all.sql" >"$BASE/db-stdout.tmp" 2>"$BASE/db-stderr.tmp"; } 2>"$BASE/db-time.tmp"
  rc=$?
  t1=$(now_ns)
  emit "$rep" "$fs" DB1 sqlite_rc "$rc"
  emit "$rep" "$fs" DB1 total_wall_ms "$(( (t1-t0)/1000000 ))"
  read -r real user sys < "$BASE/db-time.tmp" || true
  emit "$rep" "$fs" DB1 proc_real_s "${real:-0}"
  emit "$rep" "$fs" DB1 proc_user_s "${user:-0}"
  emit "$rep" "$fs" DB1 proc_sys_s "${sys:-0}"
  if [ "$rc" -ne 0 ]; then
    emit "$rep" "$fs" DB1 sqlite_error "$(tail -1 "$BASE/db-stderr.tmp" 2>/dev/null | tr '\t' ' ' | cut -c1-300)"
    return 1
  fi
  # Reopen with a new sqlite3 process; only the open + count is timed.
  t0=$(now_ns)
  line=$(sqlite3 -bail -batch "$db" 'SELECT count(*) FROM records;' 2>"$BASE/db-reopen.err") || {
    emit "$rep" "$fs" DB1 reopen_error "$(tail -1 "$BASE/db-reopen.err" 2>/dev/null | tr '\t' ' ' | cut -c1-300)"
    return 1
  }
  t1=$(now_ns)
  emit "$rep" "$fs" DB1 reopen_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" DB1 reopen_count "$line"
  [ "$line" = "$DB_ROWS_FINAL" ] || return 1
  emit "$rep" "$fs" DB1 create_pragma_journal_mode "$(sed -n '1p' "$BASE/pragma-create.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 create_pragma_synchronous "$(sed -n '2p' "$BASE/pragma-create.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 create_pragma_page_size "$(sed -n '3p' "$BASE/pragma-create.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 create_pragma_cache_size "$(sed -n '4p' "$BASE/pragma-create.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 create_pragma_wal_autocheckpoint "$(sed -n '5p' "$BASE/pragma-create.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 create_pragma_temp_store "$(sed -n '6p' "$BASE/pragma-create.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 final_pragma_journal_mode "$(sed -n '1p' "$BASE/pragma-final.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 final_pragma_synchronous "$(sed -n '2p' "$BASE/pragma-final.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 final_pragma_page_size "$(sed -n '3p' "$BASE/pragma-final.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 final_pragma_cache_size "$(sed -n '4p' "$BASE/pragma-final.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 final_pragma_wal_autocheckpoint "$(sed -n '5p' "$BASE/pragma-final.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 final_pragma_temp_store "$(sed -n '6p' "$BASE/pragma-final.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 run_integrity "$(head -1 "$BASE/integrity-run.txt" 2>/dev/null)"
  emit "$rep" "$fs" DB1 db_bytes "$(stat_size "$db")"
  emit "$rep" "$fs" DB1 wal_bytes "$(stat_size "$db-wal")"
  emit "$rep" "$fs" DB1 shm_bytes "$(stat_size "$db-shm")"
  emit "$rep" "$fs" DB1 db_dir_alloc_bytes "$(du_alloc "$dbdir")"
  return 0
}

run_db_job() {
  local rc=0
  if run_db "$@"; then
    emit "$1" "$2" DB1 status PASS
  else
    emit "$1" "$2" DB1 status FAIL
    rc=1
  fi
  return "$rc"
}

journal_cfg() {
  cat > /etc/systemd/journald@j1.conf <<'CONF'
[Journal]
Storage=persistent
Compress=yes
Seal=no
RateLimitIntervalSec=0
RateLimitBurst=0
SystemMaxUse=256M
SystemKeepFree=512M
SystemMaxFileSize=64M
SystemMaxFiles=100
SyncIntervalSec=5min
CONF
  chmod 0644 /etc/systemd/journald@j1.conf || return 1
  return 0
}

journal_stop() {
  local i
  systemctl stop systemd-journald@j1.service >/dev/null 2>&1 || true
  systemctl stop systemd-journald@j1.socket systemd-journald-varlink@j1.socket >/dev/null 2>&1 || true
  for i in $(seq 1 50); do
    systemctl is-active --quiet systemd-journald@j1.service || return 0
    sleep 0.1
  done
  return 1
}

journal_unbind() {
  if mountpoint -q "$JOURNAL_PATH"; then
    umount "$JOURNAL_PATH" || return 1
  fi
  return 0
}

journal_clean_path() {
  case "$JOURNAL_PATH" in
    /var/log/journal/*.j1) ;;
    *) return 1 ;;
  esac
  if mountpoint -q "$JOURNAL_PATH"; then
    return 1
  fi
  rm -rf "$JOURNAL_PATH" || return 1
  return 0
}

journal_prepare() {
  local mnt=$1 t0 t1 i
  [ "$#" -eq 1 ] || return 2
  journal_stop || return 1
  journal_unbind || return 1
  journal_clean_path || return 1
  mkdir -p "$JOURNAL_PATH" || return 1
  rm -rf "/run/log/journal/$MACHINE_ID.j1" 2>/dev/null || true
  mkdir -p "$mnt/j1" || return 1
  rm -rf "$mnt/j1"/* 2>/dev/null || true
  journal_cfg || return 1
  mount --bind "$mnt/j1" "$JOURNAL_PATH" || return 1
  [ "$(stat -c %d "$JOURNAL_PATH" 2>/dev/null || echo 0)" = "$(stat -c %d "$mnt/j1" 2>/dev/null || echo 1)" ] || return 1
  [ -n "$(findmnt -no SOURCE -T "$JOURNAL_PATH" 2>/dev/null || true)" ] || return 1
  t0=$(now_ns)
  systemctl start systemd-journald@j1.service || {
    emit 0 error journal_start detail "$(systemctl status systemd-journald@j1.service --no-pager 2>&1 | tail -5 | tr '\t' ' ' | cut -c1-500)"
    return 1
  }
  for i in $(seq 1 100); do
    if systemctl is-active --quiet systemd-journald@j1.service; then break; fi
    sleep 0.1
  done
  systemctl is-active --quiet systemd-journald@j1.service || return 1
  t1=$(now_ns)
  JPID=$(systemctl show -p MainPID --value systemd-journald@j1.service 2>/dev/null || true)
  export JPID
  emit 0 system system journal_start_ms "$(( (t1-t0)/1000000 ))"
  emit 0 system system journal_main_pid "$JPID"
  emit 0 system system journal_path "$JOURNAL_PATH"
  emit 0 system system journal_mount "$(findmnt -no SOURCE -T "$JOURNAL_PATH" 2>/dev/null || true)"
  emit 0 system system journal_mount_fstype "$(findmnt -no FSTYPE -T "$JOURNAL_PATH" 2>/dev/null || true)"
  emit 0 system system journal_mount_options "$(findmnt -no OPTIONS -T "$JOURNAL_PATH" 2>/dev/null || true)"
  emit 0 system system journal_mount_fsroot "$(findmnt -no FSROOT -T "$JOURNAL_PATH" 2>/dev/null || true)"
  emit 0 system system journal_stat_dev "$(stat -c %d "$JOURNAL_PATH" 2>/dev/null || echo 0)"
  emit 0 system system journal_src_dev "$(stat -c %d "$mnt/j1" 2>/dev/null || echo 0)"
  return 0
}

run_journal() {
  local rep=$1 fs=$2 mnt=$3 dev=$4 t0 t1
  local send_rc sync_rc read_rc verify_rc send_ms sync_ms stop_ms verify_ms
  local count ingest_count read_count send_real send_user send_sys
  local expected_sorted actual_sorted unique_seq unique_lines sum_seq
  local jbytes jfiles filter_count
  [ "$#" -eq 4 ] || { emit 0 error run_journal_args detail "got_$#_expected_4"; return 2; }
  journal_prepare "$mnt" || return 1
  export REP="$rep" FS="$fs" WL="J1" MNT="$mnt" DEV="$dev" DBDIR= DB= SNAP_FILE SQLITE_MODE=0
  "$BASE/snap.sh" start send || return 1
  t0=$(now_ns)
  { time systemd-cat --namespace=j1 -t j1test < "$J1_MESSAGES" >/dev/null 2>"$BASE/j1-send.err"; } 2>"$BASE/j1-send.time"
  send_rc=$?
  t1=$(now_ns)
  "$BASE/snap.sh" end send || return 1
  send_ms=$(( (t1-t0)/1000000 ))
  emit "$rep" "$fs" J1 send_rc "$send_rc"
  emit "$rep" "$fs" J1 send_ms "$send_ms"
  read -r send_real send_user send_sys < "$BASE/j1-send.time" || true
  emit "$rep" "$fs" J1 send_proc_real_s "${send_real:-0}"
  emit "$rep" "$fs" J1 send_proc_user_s "${send_user:-0}"
  emit "$rep" "$fs" J1 send_proc_sys_s "${send_sys:-0}"
  if [ "$send_rc" -ne 0 ]; then
    emit "$rep" "$fs" J1 send_error "$(tail -1 "$BASE/j1-send.err" 2>/dev/null | tr '\t' ' ' | cut -c1-300)"
    return 1
  fi
  t0=$(now_ns)
  count=0
  while :; do
    count=$(journalctl --namespace=j1 -t j1test -o cat 2>/dev/null | wc -l)
    [ "$count" -ge "$J1_COUNT" ] && break
    [ "$(( $(now_ns) - t0 ))" -ge 60000000000 ] && break
    sleep 0.2
  done
  t1=$(now_ns)
  ingest_count=$count
  emit "$rep" "$fs" J1 ingest_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" J1 ingest_count "$ingest_count"
  "$BASE/snap.sh" start sync || return 1
  t0=$(now_ns)
  journalctl --namespace=j1 --sync >/dev/null 2>"$BASE/j1-sync.err"
  sync_rc=$?
  sync
  t1=$(now_ns)
  "$BASE/snap.sh" end sync || return 1
  sync_ms=$(( (t1-t0)/1000000 ))
  emit "$rep" "$fs" J1 sync_rc "$sync_rc"
  emit "$rep" "$fs" J1 sync_ms "$sync_ms"
  emit "$rep" "$fs" J1 persist_total_ms "$(( send_ms + sync_ms ))"
  journalctl --namespace=j1 -t j1test -o cat 2>/dev/null > "$BASE/j1-read.txt"
  read_count=$(wc -l < "$BASE/j1-read.txt")
  emit "$rep" "$fs" J1 count_after_sync "$read_count"
  jbytes=$(find "$JOURNAL_PATH" -type f -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print s+0}')
  jfiles=$(find "$JOURNAL_PATH" -type f 2>/dev/null | wc -l)
  emit "$rep" "$fs" J1 journal_files "$jfiles"
  emit "$rep" "$fs" J1 journal_bytes "$jbytes"
  emit "$rep" "$fs" J1 disk_usage "$(journalctl --namespace=j1 --disk-usage 2>/dev/null | tr '\t' ' ' | cut -c1-300)"
  "$BASE/snap.sh" start read || return 1
  t0=$(now_ns)
  journalctl --namespace=j1 -t j1test -o cat >/dev/null 2>"$BASE/j1-read.err"
  read_rc=$?
  t1=$(now_ns)
  "$BASE/snap.sh" end read || return 1
  emit "$rep" "$fs" J1 read_rc "$read_rc"
  emit "$rep" "$fs" J1 read_ms "$(( (t1-t0)/1000000 ))"
  t0=$(now_ns)
  filter_count=$(journalctl --namespace=j1 -t j1test --grep='class=noise' -o cat 2>/dev/null | wc -l)
  t1=$(now_ns)
  emit "$rep" "$fs" J1 filter_ms "$(( (t1-t0)/1000000 ))"
  emit "$rep" "$fs" J1 filter_count "$filter_count"
  t0=$(now_ns)
  journal_stop || true
  rm -rf "/run/log/journal/$MACHINE_ID.j1" 2>/dev/null || true
  sync || true
  t1=$(now_ns)
  stop_ms=$(( (t1-t0)/1000000 ))
  emit "$rep" "$fs" J1 stop_ms "$stop_ms"
  t0=$(now_ns)
  journalctl --namespace=j1 --verify > "$BASE/j1-verify.txt" 2>&1
  verify_rc=$?
  t1=$(now_ns)
  verify_ms=$(( (t1-t0)/1000000 ))
  emit "$rep" "$fs" J1 verify_ms "$verify_ms"
  emit "$rep" "$fs" J1 verify_rc "$verify_rc"
  emit "$rep" "$fs" J1 verify_text "$(tail -1 "$BASE/j1-verify.txt" | tr '\t' ' ' | cut -c1-300)"
  expected_sorted=$(sort "$J1_MESSAGES" | sha256sum | awk '{print $1}')
  actual_sorted=$(sort "$BASE/j1-read.txt" | sha256sum | awk '{print $1}')
  unique_seq=$(grep -oE 'seq=[0-9]{6}' "$BASE/j1-read.txt" | sort -u | wc -l)
  unique_lines=$(sort -u "$BASE/j1-read.txt" | wc -l)
  sum_seq=$(grep -oE 'seq=[0-9]{6}' "$BASE/j1-read.txt" | sed 's/seq=//' | awk '{s+=$1} END{print s+0}')
  emit "$rep" "$fs" J1 logical_sha256 "$actual_sorted"
  emit "$rep" "$fs" J1 expected_sha256 "$expected_sorted"
  emit "$rep" "$fs" J1 unique_seq "$unique_seq"
  emit "$rep" "$fs" J1 unique_lines "$unique_lines"
  emit "$rep" "$fs" J1 seq_sum "$sum_seq"
  journal_unbind || true
  [ "$send_rc" -eq 0 ] || return 1
  [ "$sync_rc" -eq 0 ] || return 1
  [ "$read_rc" -eq 0 ] || return 1
  [ "$jfiles" -gt 0 ] || return 1
  [ "$jbytes" -gt 0 ] || return 1
  [ "$read_count" -eq "$J1_COUNT" ] || return 1
  [ "$unique_seq" -eq "$J1_COUNT" ] || return 1
  [ "$unique_lines" -eq "$J1_COUNT" ] || return 1
  [ "$filter_count" -eq "$J1_NOISE" ] || return 1
  [ "$verify_rc" -eq 0 ] || return 1
  [ "$actual_sorted" = "$expected_sorted" ] || return 1
  [ "$sum_seq" -eq 50005000 ] || return 1
  return 0
}

run_journal_job() {
  local rc=0
  if run_journal "$@"; then
    emit "$1" "$2" J1 status PASS
  else
    emit "$1" "$2" J1 status FAIL
    rc=1
  fi
  journal_stop >/dev/null 2>&1 || true
  journal_unbind >/dev/null 2>&1 || true
  return "$rc"
}

journal_bind_read() {
  local mnt=$1
  [ "$#" -eq 1 ] || return 2
  mountpoint -q "$JOURNAL_PATH" && umount "$JOURNAL_PATH" >/dev/null 2>&1 || true
  mount --bind "$mnt/j1" "$JOURNAL_PATH" || return 1
  return 0
}

verify_db_after_remount() {
  local rep=$1 fs=$2 mnt=$3 db integ count updated deleted_absent noise
  local logical sum_num1 sum_payload sum_filler agg
  [ "$#" -eq 3 ] || return 2
  db="$mnt/db1/bench.db"
  [ -f "$db" ] || { emit "$rep" "$fs" DB1 verify_status FAIL; return 1; }
  integ=$(sqlite3 -bail -batch "$db" 'PRAGMA integrity_check;' 2>&1 | head -1)
  updated=$(sqlite3 -bail -batch "$db" "SELECT count(*) FROM records WHERE payload LIKE 'UPDATED-%';" 2>/dev/null)
  deleted_absent=$(sqlite3 -bail -batch "$db" "SELECT count(*) FROM records WHERE id BETWEEN $DB_DELETED_RANGE_START AND $DB_DELETED_RANGE_END;" 2>/dev/null)
  noise=$(sqlite3 -bail -batch "$db" 'SELECT count(*) FROM noise;' 2>/dev/null)
  agg=$(sqlite3 -bail -noheader -separator '|' "$db" 'SELECT count(*), sum(num1), sum(length(payload)), sum(length(filler)) FROM records;' 2>/dev/null)
  IFS='|' read -r count sum_num1 sum_payload sum_filler <<< "$agg"
  logical=$(sqlite3 -bail -noheader -separator '|' "$db" 'SELECT id,key,num1,num2,payload,filler FROM records ORDER BY id;' 2>/dev/null | sha256sum | awk '{print $1}')
  emit "$rep" "$fs" DB1 verify_integrity "$integ"
  emit "$rep" "$fs" DB1 verify_count "$count"
  emit "$rep" "$fs" DB1 verify_updated "$updated"
  emit "$rep" "$fs" DB1 verify_deleted_absent "$deleted_absent"
  emit "$rep" "$fs" DB1 verify_noise "$noise"
  emit "$rep" "$fs" DB1 verify_logical_sha256 "$logical"
  emit "$rep" "$fs" DB1 verify_sum_num1 "$sum_num1"
  emit "$rep" "$fs" DB1 verify_sum_payload "$sum_payload"
  emit "$rep" "$fs" DB1 verify_sum_filler "$sum_filler"
  [ "$integ" = "ok" ] || return 1
  [ "$count" = "$DB_ROWS_FINAL" ] || return 1
  [ "$updated" = "$DB_UPDATED" ] || return 1
  [ "$deleted_absent" = "0" ] || return 1
  [ "$noise" = "256" ] || return 1
  [ -n "$logical" ] || return 1
  emit "$rep" "$fs" DB1 verify_status PASS
  return 0
}

verify_journal_after_remount() {
  local rep=$1 fs=$2 mnt=$3 rc count logical expected unique_seq sum_seq
  [ "$#" -eq 3 ] || return 2
  journal_bind_read "$mnt" || { emit "$rep" "$fs" J1 verify_remount_status FAIL; return 1; }
  journalctl --namespace=j1 --verify > "$BASE/j1-verify-remount.txt" 2>&1
  rc=$?
  count=$(journalctl --namespace=j1 -t j1test -o cat 2>/dev/null | wc -l)
  journalctl --namespace=j1 -t j1test -o cat 2>/dev/null > "$BASE/j1-read-remount.txt"
  logical=$(sort "$BASE/j1-read-remount.txt" | sha256sum | awk '{print $1}')
  expected=$(sort "$J1_MESSAGES" | sha256sum | awk '{print $1}')
  unique_seq=$(grep -oE 'seq=[0-9]{6}' "$BASE/j1-read-remount.txt" | sort -u | wc -l)
  sum_seq=$(grep -oE 'seq=[0-9]{6}' "$BASE/j1-read-remount.txt" | sed 's/seq=//' | awk '{s+=$1} END{print s+0}')
  emit "$rep" "$fs" J1 remount_verify_rc "$rc"
  emit "$rep" "$fs" J1 remount_count "$count"
  emit "$rep" "$fs" J1 remount_logical_sha256 "$logical"
  emit "$rep" "$fs" J1 remount_unique_seq "$unique_seq"
  emit "$rep" "$fs" J1 remount_seq_sum "$sum_seq"
  journal_unbind || true
  [ "$rc" -eq 0 ] || return 1
  [ "$count" -eq "$J1_COUNT" ] || return 1
  [ "$logical" = "$expected" ] || return 1
  [ "$unique_seq" -eq "$J1_COUNT" ] || return 1
  [ "$sum_seq" -eq 50005000 ] || return 1
  emit "$rep" "$fs" J1 verify_remount_status PASS
  return 0
}

check_system_facts() {
  emit 0 system system kernel "$(uname -r)"
  emit 0 system system sqlite_version "$(sqlite3 --version 2>&1 | head -1)"
  emit 0 system system systemd_version "$(systemctl --version 2>&1 | head -1)"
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
}

main() {
  local rc=0 rep fs mnt dev order
  local t0 t1
  prepare_dirs || { emit 0 error prepare_dirs state fail; return 2; }
  write_snap_helper || { emit 0 error snap_helper state fail; return 2; }
  check_system_facts
  check_commands || { emit 0 error commands state fail; return 3; }
  check_test_devices || { emit 0 error test_devices state fail; return 4; }
  check_tmp_space || { emit 0 error tmp_space state fail; return 5; }
  generate_sql || { emit 0 error generate_sql state fail; return 5; }
  generate_j1_corpus || { emit 0 error generate_j1_corpus state fail; return 6; }
  MACHINE_ID=$(cat /etc/machine-id 2>/dev/null) || return 7
  [ -n "$MACHINE_ID" ] || return 7
  JOURNAL_PATH="/var/log/journal/$MACHINE_ID.j1"
  export MACHINE_ID JOURNAL_PATH
  emit 0 system system journal_namespace "$JOURNAL_PATH"
  emit 0 system system journal_default_path "/var/log/journal/$MACHINE_ID"
  mount_all || { emit 0 error mount_all state fail; return 8; }
  emit 0 system system mount_all ok
  emit_mount_facts
  check_space /mnt/fs0/ext4 /mnt/fs0/btrfs /mnt/fs0/zstd || { emit 0 error space state fail; return 9; }
  for rep in 1 2 3; do
    case "$rep" in
      1) order="ext4 btrfs zstd" ;;
      2) order="btrfs zstd ext4" ;;
      3) order="zstd ext4 btrfs" ;;
    esac
    for fs in $order; do
      mnt=$(fs_mount "$fs")
      dev=$(fs_dev "$fs")
      emit "$rep" "$fs" META order_order "$order"
      if ! run_db_job "$rep" "$fs" "$mnt" "$dev"; then rc=1; fi
      if ! run_journal_job "$rep" "$fs" "$mnt" "$dev"; then rc=1; fi
      journal_stop >/dev/null 2>&1 || true
      journal_unbind >/dev/null 2>&1 || true
      if remount_test_one "$fs" "$mnt" "$(fs_serial "$fs")" "$(fs_fstype "$fs")" "$(fs_opts "$fs")"; then
        verify_db_after_remount "$rep" "$fs" "$mnt" || rc=1
        verify_journal_after_remount "$rep" "$fs" "$mnt" || rc=1
      else
        emit "$rep" "$fs" META remount FAIL
        rc=1
      fi
      if [ "$rep" -lt 3 ]; then
        rm -rf "$mnt/db1" "$mnt/j1" || true
        sync || true
      fi
    done
  done
  for fs in ext4 btrfs zstd; do
    mnt=$(fs_mount "$fs")
    journal_stop >/dev/null 2>&1 || true
    journal_unbind >/dev/null 2>&1 || true
    sync || true
    umount_test "$mnt" || { emit 0 system system "final_umount_$fs" FAIL; rc=1; }
  done
  flush_snapshots
  emit 0 final done state "$([ "$rc" -eq 0 ] && echo PASS || echo FAIL)"
  return "$rc"
}

cleanup() {
  local rc=$?
  flush_snapshots || true
  journal_stop >/dev/null 2>&1 || true
  journal_unbind >/dev/null 2>&1 || true
  for m in /mnt/fs0/ext4 /mnt/fs0/btrfs /mnt/fs0/zstd; do
    if mountpoint -q "$m"; then
      umount "$m" >/dev/null 2>&1 || true
    fi
  done
  return "$rc"
}

if [ "${B2A_LIB_ONLY:-0}" != "1" ]; then
  trap cleanup EXIT
  main "$@"
fi
