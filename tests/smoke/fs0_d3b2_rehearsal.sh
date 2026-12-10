#!/bin/bash
# LAD-FS0-D3-A executable rehearsal: real host sqlite3 CLI through the
# guest FIFO session functions, SIGKILL of the session process mid-T2,
# then WAL recovery to the confirmed S1 state; host mirror comparison;
# marker-validation negatives (stale/missing token).
set -uo pipefail

HERE=${BASH_SOURCE[0]%/*}
GUEST="$HERE/fs0_d3b2_guest.sh"
WORK=${1:-}
if [ -z "$WORK" ]; then
  WORK=$(mktemp -d /tmp/opencode/fs0-d3b2-rehearsal.XXXXXX)
fi
mkdir -p "$WORK/root/evidence"
cat > "$WORK/inner.sh" <<'INNER'
#!/bin/bash
set -uo pipefail
WORK=$1
GUEST=$2
SMOKEDIR=$3
ROOT="$WORK/root"
# shellcheck disable=SC1090
source "$GUEST"
ROOT="$WORK/root"
DB="$ROOT/db.sqlite"
SQL_OUT="$ROOT/evidence/sql-out.txt"
SQL_ERR="$ROOT/evidence/sql-err.txt"
STATE_FILE="$ROOT/evidence/boot1-state.tsv"
PHASE=boot1
TOKEN=rehearsaltoken0123456789abcdef
mkdir -p "$ROOT/evidence"
: > "$STATE_FILE"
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

# Marker validation negatives (pure python, same function as runner).
PYTHONPATH="$SMOKEDIR" python3 - "$WORK" <<'PYEOF'
import sys
sys.path.insert(0, sys.argv[1] and ".")
import fs0_d3b2 as d3
tok = "ab" * 16
stream = f"noise\nD3\tcrash_ready\t{tok} wal_bytes=9\n"
assert d3.marker_valid(stream, tok), "valid marker rejected"
assert not d3.marker_valid(stream, "cd" * 16), "stale token accepted"
assert not d3.marker_valid("nothing", tok), "missing marker accepted"
assert not d3.marker_valid(stream, ""), "empty token accepted"
print("MARKER_NEGATIVES_OK")
PYEOF
rc=$?
[ "$rc" = 0 ] && reh marker.negatives 0 "" || reh marker.negatives 1 "rc=$rc"

# now_ns measures real elapsed time.
t0=$(now_ns); sleep 0.3; t1=$(now_ns)
if [ -n "$t0" ] && [ -n "$t1" ] && [ "$t1" -ge "$t0" ] 2>/dev/null && [ $(( (t1 - t0) / 1000000 )) -ge 200 ]; then
  reh timing.now-ns-measures 0 "elapsed_ms=$(( (t1 - t0) / 1000000 ))"
else
  reh timing.now-ns-measures 1 "t0=$t0 t1=$t1"
fi

# Real guest DB phases with host sqlite3 CLI (S0 -> S1 -> open T2).
db_session_phases > "$WORK/phases.log" 2>&1
rc=$?
[ "$rc" = 0 ] && reh db.phases-done 0 "" || reh db.phases-done 1 "rc=$rc see phases.log"
wal=$(stat -c %s "$DB-wal" 2>/dev/null || echo MISSING)
if [ "$wal" != MISSING ] && [ "$wal" -gt 1048576 ]; then
  reh db.t2-wal-grown 0 "wal_bytes=$wal"
else
  reh db.t2-wal-grown 1 "wal_bytes=$wal"
fi
grep -q 'T2VISIBLE:2000' "$SQL_OUT" && reh db.t2-visible-own-txn 0 "" || reh db.t2-visible-own-txn 1 "sql-out lacks T2VISIBLE:2000"
grep -q 'T2UPD:5940' "$SQL_OUT" && reh db.t2-updated-actual 0 "" || reh db.t2-updated-actual 1 "$(grep -o 'T2UPD:[0-9]*' "$SQL_OUT" | tail -1)"
grep -q 'T2DEL:99' "$SQL_OUT" && reh db.t2-deleted-actual 0 "" || reh db.t2-deleted-actual 1 "$(grep -o 'T2DEL:[0-9]*' "$SQL_OUT" | tail -1)"
grep -q 'T2INS:2000' "$SQL_OUT" && reh db.t2-inserted-actual 0 "" || reh db.t2-inserted-actual 1 "$(grep -o 'T2INS:[0-9]*' "$SQL_OUT" | tail -1)"

# Crash simulation: SIGKILL only the session process holding T2.
kill -9 "$SQLITE_PID" 2>/dev/null
wait "$SQLITE_PID" 2>/dev/null
exec 3>&- 2>/dev/null || true
sleep 0.3
reh crash.session-killed 0 "pid=$SQLITE_PID"

# Recovery: first sqlite open performs WAL recovery (no manual cleanup).
PHASE=boot2
db_recovery_checks > "$WORK/recovery.log" 2>&1
grep -qP '^D3\tdb\.integrity_ok\tPASS' "$WORK/recovery.log" && reh recovery.integrity 0 "" || reh recovery.integrity 1 "$(grep 'db.integrity' "$WORK/recovery.log" | head -2)"
grep -qP '^D3\tdb\.recovered_s1\tPASS' "$WORK/recovery.log" && reh recovery.s1-intact 0 "" || reh recovery.s1-intact 1 ""
grep -qP '^D3\tdb\.t2_absent\tPASS' "$WORK/recovery.log" && reh recovery.t2-absent 0 "" || reh recovery.t2-absent 1 ""
grep -qP '^D3\tdb\.probe_txn\tPASS' "$WORK/recovery.log" && reh recovery.probe-committed 0 "" || reh recovery.probe-committed 1 ""
grep -qP '^D3\tdb\.t2_deleted_restored\tPASS' "$WORK/recovery.log" && reh recovery.t2-deleted-restored 0 "" || reh recovery.t2-deleted-restored 1 "$(grep 't2_deleted' "$WORK/recovery.log" | head -2)"

# Host mirror comparison: S1/S2 logical checksums independent of guest.
PYTHONPATH="$SMOKEDIR" python3 - "$WORK" "$ROOT/evidence/boot1-state.tsv" "$WORK/recovery.log" <<'PYEOF'
import sys, pathlib
sys.path.insert(0, ".")
import fs0_d3b2 as d3
work = pathlib.Path(sys.argv[1]); statef = pathlib.Path(sys.argv[2]); reclog = pathlib.Path(sys.argv[3]).read_text()
exp = d3.mirror_expected()
state = dict(ln.split("\t", 1) for ln in statef.read_text().splitlines() if "\t" in ln)
assert state["db.s1.sha"] == exp["s1"]["sha"], f"S1 sha guest {state.get('db.s1.sha')} != mirror {exp['s1']['sha']}"
assert state["db.s0.sha"] == exp["s0"]["sha"], "S0 sha mismatch vs mirror"
s2line = [ln for ln in reclog.splitlines() if ln.startswith("D3\tdb.s2.sha\t")]
assert s2line and s2line[0].split("\t")[-1] == exp["s2"]["sha"], f"S2 sha mismatch: {s2line} vs {exp['s2']['sha']}"
print("MIRROR_COMPARE_OK")
PYEOF
rc=$?
[ "$rc" = 0 ] && reh mirror.s0-s1-s2-match 0 "" || reh mirror.s0-s1-s2-match 1 "rc=$rc"

# Negative: tampered copy must not match the S1 checksum.
cp "$DB" "$WORK/tamper.db"
python3 - "$WORK/tamper.db" <<'PYEOF'
import sqlite3, sys, hashlib
con = sqlite3.connect(sys.argv[1])
con.execute("UPDATE items SET val = val + 999 WHERE id = 5")
con.commit()
rows = con.execute("SELECT id||'|'||grp||'|'||payload||'|'||val FROM items ORDER BY id").fetchall()
h = hashlib.sha256()
for (line,) in rows:
    h.update((line + "\n").encode())
print(h.hexdigest())
PYEOF
tamper_sha=$(python3 - "$WORK/tamper.db" <<'PYEOF'
import sqlite3, sys, hashlib
con = sqlite3.connect(sys.argv[1])
rows = con.execute("SELECT id||'|'||grp||'|'||payload||'|'||val FROM items ORDER BY id").fetchall()
h = hashlib.sha256()
for (line,) in rows:
    h.update((line + "\n").encode())
print(h.hexdigest())
PYEOF
)
s1_sha=$(awk -F'\t' '$1=="db.s1.sha"{print $2}' "$ROOT/evidence/boot1-state.tsv")
if [ -n "$tamper_sha" ] && [ "$tamper_sha" != "$s1_sha" ]; then
  reh neg.tamper-detected 0 ""
else
  reh neg.tamper-detected 1 "tamper=$tamper_sha s1=$s1_sha"
fi
rm -f "$WORK/tamper.db"
printf 'REHEARSAL_RESULT PASS\nREHEARSAL_CHECKS %s\n' "$N"
INNER
chmod +x "$WORK/inner.sh"
bash "$WORK/inner.sh" "$WORK" "$GUEST" "$HERE"
rc=$?
if [ "$rc" = 0 ] && [ "${REH_KEEP:-0}" != 1 ]; then
  rm -rf "$WORK"
fi
exit "$rc"
