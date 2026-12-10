#!/usr/bin/env python3
"""Autonomous FS0-B2-A harness tests (no QEMU, no host package changes).

The guest script is sourced with B2A_LIB_ONLY=1 and executed on small local
fixtures: argument checks, path/space helpers, command detection, the real
SQLite DB1 phase set in a temporary directory, the real deterministic J1
corpus, SQL failure handling, the test-device/system-disk guard, and the
Python result parser/statistics.  Journald namespaces themselves need the
Ladentra guest; only their argument/safety guards are exercised here.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GUEST = ROOT / "fs0_b2a_guest.sh"
ANALYZE = ROOT / "fs0_b2a_analyze.py"


def run_bash_tests(work: Path) -> int:
    test = r'''#!/bin/bash
set -u
export B2A_LIB_ONLY=1
export B2A_BASE="$WORK/base"
export B2A_SKIP_MOUNT_DIRS=1
source "$GUEST"
fail=0
check() { if [ "$1" -eq 0 ]; then echo "SELFTEST $2 PASS"; else echo "SELFTEST $2 FAIL"; fail=1; fi; }
TMP="$WORK/tmp"
mkdir -p "$TMP" "$WORK/mnt"

out=$(emit 1 ext4 w1 key value)
[ "$out" = "$(printf 'B2A\t1\text4\tw1\tkey\tvalue')" ]; check $? emit-5-args
( emit 1 ext4 w1 key ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? emit-4-args-rejected

prepare_dirs; check $? prepare-dirs
[ -d "$BASE/sql" ] && [ -d "$BASE/j1" ]; check $? work-dirs
write_snap_helper; check $? snap-helper
[ -x "$BASE/snap.sh" ]; check $? snap-helper-executable

printf 'a\n' > "$TMP/a"; printf 'b\n' > "$TMP/b"
mkdir -p "$TMP/hash"; cp "$TMP/a" "$TMP/hash/a"; cp "$TMP/b" "$TMP/hash/b"
h1=$(hash_dir "$TMP/hash")
h2=$( (cd "$TMP/hash" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}') )
[ -n "$h1" ] && [ "$h1" = "$h2" ]; check $? hash-dir
[ "$(hash_file "$TMP/a")" = "$(sha256sum "$TMP/a" | awk '{print $1}')" ]; check $? hash-file
[ "$(stat_size "$TMP/a")" = 2 ]; check $? stat-size
df_used /tmp | grep -Eq '^[0-9]+$'; check $? df-used
du_app "$TMP/hash" | grep -Eq '^[0-9]+$'; check $? du-app
du_alloc "$TMP/hash" | grep -Eq '^[0-9]+$'; check $? du-alloc
[ -n "$(cpu_now)" ]; check $? cpu-now
mem_now | grep -q 'MemAvailable='; check $? mem-now
vm_now | grep -q 'pgpgin='; check $? vm-now
disk_now sdd | grep -Eq '^[0-9]+ [0-9]+ [0-9]+ [0-9]+$'; check $? disk-now
check_space /tmp; check $? check-space

out=$(check_commands); rc=$?
[ "$rc" -eq 0 ]; check $? host-command-detection
echo "$out" | grep -q $'commands_missing\t$'; check $? host-commands-complete
( PATH=/nonexistent; check_commands ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? missing-command-detected

# Real SQL generator and real DB1 phases on a temporary local directory.
generate_sql; check $? generate-sql
[ -s "$BASE/sql/all.sql" ]; check $? sql-present
out=$(run_db_job 1 selftest "$WORK/mnt" sdd); rc=$?
echo "DEBUG db rc=$rc"; echo "$out" | tail -20
[ "$rc" -eq 0 ]; check $? db1-real-run
echo "$out" | grep -q $'DB1\tstatus\tPASS'; check $? db1-status-pass
[ "$(sqlite3 "$WORK/mnt/db1/bench.db" 'SELECT count(*) FROM records;')" = 20000 ]; check $? db1-count-20000
[ "$(sqlite3 "$WORK/mnt/db1/bench.db" 'PRAGMA integrity_check;')" = ok ]; check $? db1-integrity
out=$(verify_db_after_remount 1 selftest "$WORK/mnt"); rc=$?
[ "$rc" -eq 0 ]; check $? db1-verify-after-remount
echo "$out" | grep -q $'verify_status\tPASS'; check $? db1-verify-status
grep -q 'create_start_now_ns' "$BASE/metrics.raw"; check $? db1-snapshot-present
grep -q 'checkpoint_end_now_ns' "$BASE/metrics.raw"; check $? db1-checkpoint-snapshot
grep -q 'sqlite_pid' "$BASE/metrics.raw"; check $? db1-process-snapshot
out=$(flush_snapshots)
echo "$out" | grep -q 'create_start_now_ns'; check $? snapshots-flushed-to-stdout

# Deliberate SQL failure must be reported, not treated as a pass.
cp "$BASE/sql/all.sql" "$BASE/sql/all.sql.good"
printf 'THIS IS NOT VALID SQL;\n' > "$BASE/sql/all.sql"
out=$(run_db 2 selftest "$WORK/mnt2" sdd 2>&1); rc=$?
mv "$BASE/sql/all.sql.good" "$BASE/sql/all.sql"
[ "$rc" -ne 0 ]; check $? db1-failure-detected
echo "$out" | grep -q $'sqlite_error\t'; check $? db1-failure-emitted

# Real deterministic journald corpus.
generate_j1_corpus; rc=$?
[ "$rc" -eq 0 ]; check $? j1-corpus-generated
[ "$(wc -l < "$J1_MESSAGES")" = 10000 ]; check $? j1-corpus-10000
[ "$(grep -oE 'seq=[0-9]{6}' "$J1_MESSAGES" | sort -u | wc -l)" = 10000 ]; check $? j1-corpus-unique
[ "$(grep -c 'class=noise' "$J1_MESSAGES")" = 1000 ]; check $? j1-corpus-noise
[ "$(sha256sum "$J1_MESSAGES" | awk '{print $1}')" = 49c76e875efe791cc4ca2f24414fa2eb57b8e36246585c36521025c87bf408de ]; check $? j1-corpus-hash

# Argument guards for the journald workload (no namespace is started here).
( run_journal 1 selftest ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? j1-arg-guard
( run_db 1 selftest ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? db-arg-guard
JOURNAL_PATH=/var/log/journal/fs0-b2a-selftest-not-a-j1; journal_clean_path; [ $? -ne 0 ]; check $? journal-path-guard

# Test-device/system-disk guard with a fake 2 GiB file tree.
FS0_TEST_DEV_ALLOW_FILE=1
FS0_TEST_DEV_BASE="$TMP/by-id"; mkdir -p "$FS0_TEST_DEV_BASE"
for id in FS0EXT4 FS0BTRFS FS0ZSTD; do truncate -s 2G "$TMP/$id"; ln -s "$TMP/$id" "$FS0_TEST_DEV_BASE/virtio-$id"; done
(
  findmnt() { case "$*" in *SOURCE*) echo /dev/vdd4 ;; *TARGET*) return 1 ;; *) return 1 ;; esac; }
  lsblk() { case "$*" in *PKNAME*) echo vdd ;; *TYPE*) echo disk ;; *) echo "vda 2G disk";; esac; }
  blockdev() { stat -c %s "$2"; }
  out=$(check_test_devices); rc=$?
  echo "$out" | grep -q $'test_devices\t$'; [ "$rc" -eq 0 ]
); check $? device-guard-good
truncate -s 1G "$TMP/FS0EXT4"
(
  findmnt() { case "$*" in *SOURCE*) echo /dev/vdd4 ;; *TARGET*) return 1 ;; *) return 1 ;; esac; }
  lsblk() { case "$*" in *PKNAME*) echo vdd ;; *TYPE*) echo disk ;; *) echo "vda 2G disk";; esac; }
  blockdev() { stat -c %s "$2"; }
  check_test_devices >/dev/null 2>&1
); [ $? -ne 0 ]; check $? device-guard-bad-size
truncate -s 2G "$TMP/FS0EXT4"
(
  FAKE_ROOT="$TMP/FS0EXT4"
  findmnt() { case "$*" in *SOURCE*) echo "$FAKE_ROOT" ;; *TARGET*) return 1 ;; *) return 1 ;; esac; }
  lsblk() { case "$*" in *PKNAME*) return 0 ;; *TYPE*) echo disk ;; *) echo "vda 2G disk";; esac; }
  blockdev() { stat -c %s "$2"; }
  check_test_devices >/dev/null 2>&1
); [ $? -ne 0 ]; check $? device-guard-root-device

check_system_facts > "$WORK/facts.txt" 2>&1; rc=$?
[ "$rc" -eq 0 ]; check $? system-facts
grep -q $'sqlite_version\t' "$WORK/facts.txt"; check $? system-facts-sqlite

echo "SELFTEST_RESULT $([ "$fail" -eq 0 ] && echo PASS || echo FAIL)"
exit "$fail"
'''
    (work / "test.sh").write_text(test)
    env = dict(os.environ, WORK=str(work), GUEST=str(GUEST))
    r = subprocess.run(["bash", str(work / "test.sh")], text=True, capture_output=True,
                       env=env, timeout=900)
    print(r.stdout)
    if r.stderr:
        print(r.stderr, file=sys.stderr)
    return r.returncode


def run_python_tests(work: Path) -> int:
    spec = importlib.util.spec_from_file_location("fs0_b2a_analyze", ANALYZE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fail = 0

    def check(name, cond):
        nonlocal fail
        print(f"SELFTEST {name} {'PASS' if cond else 'FAIL'}")
        if not cond:
            fail = 1

    rec = {
        ("1", "ext4", "DB1", "create_start_now_ns"): "1000000000",
        ("1", "ext4", "DB1", "create_end_now_ns"): "1001000000",
        ("1", "ext4", "DB1", "create_start_df_used"): "1000",
        ("1", "ext4", "DB1", "create_end_df_used"): "2000",
        ("0", "system", "system", "clock_tck"): "100",
    }
    check("analyzer-phase-ms", mod.phase_ms(rec, "1", "ext4", "DB1", "create") == 1.0)
    check("analyzer-df-delta", mod.df_delta(rec, "1", "ext4", "DB1", "create") == 1000.0)
    rows = mod.build_rows(rec)
    check("analyzer-row-count", len(rows) == 18)
    check("analyzer-row-db-status", rows[0]["status"] == "MISSING")

    med_rows = []
    for fs in mod.PROFILES:
        for v in (1, 2, 3):
            med_rows.append({"profile": fs, "workload": "DB1", "repeat": "1",
                             "db_create_ms": float(v if fs == "ext4" else v * 2)})
    out = work / "stats-fixture.tsv"
    mod.write_stats(med_rows, work)
    text = (work / "stats.tsv").read_text()
    (work / "stats.tsv").unlink()
    check("analyzer-stats-median", "DB1\tdb_create_ms\text4\t3\t2.000000\t1.000000\t3.000000\t" in text)
    check("analyzer-stats-relative", "DB1\tdb_create_ms\tzstd\t3\t4.000000\t2.000000\t6.000000\t100.000000" in text)

    fixture = work / "guest-fixture.txt"
    fixture.write_text("B2A\t1\text4\tDB1\tstatus\tPASS\nignored\n")
    parsed = mod.parse_guest(fixture)
    check("analyzer-parse-guest", parsed[("1", "ext4", "DB1", "status")] == "PASS")
    return fail


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="fs0-b2a-selftest-", dir="/tmp/opencode"))
    try:
        bash_rc = run_bash_tests(work)
        py_rc = run_python_tests(work)
        ok = bash_rc == 0 and py_rc == 0
        print(f"SELFTEST_OVERALL {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
