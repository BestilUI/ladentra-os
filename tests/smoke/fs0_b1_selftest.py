#!/usr/bin/env python3
"""Autonomous function tests for the FS0-B1 guest shell harness.

Extracts the actual shell functions from fs0_b1_guest.sh, sources them with
`set -u`, and exercises argument counts, timing/hash helpers, W3 phases,
metric snapshots, command detection and (with a fake device tree) the test
device/system-disk guard. No QEMU is used.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GUEST = ROOT / "fs0_b1_guest.sh"
NAMES = [
    "emit", "df_used", "du_app", "du_alloc", "hash_dir", "cpu_now",
    "mem_now", "disk_now", "vm_now", "filefrag_encoded", "run_timed",
    "metric_start", "metric_end", "check_commands", "check_test_devices",
    "create_w3", "update_w3", "rename_w3", "delete_w3", "run_w4",
]

def extract(text: str, name: str) -> str:
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(rf"^{re.escape(name)}\(\) \{{", line):
            start = i
            break
    if start is None:
        raise SystemExit(f"function not found: {name}")
    first = lines[start]
    brace = first.find("{")
    if brace != -1 and "}" in first[brace + 1:]:
        return first
    block = [first]
    for line in lines[start + 1:]:
        block.append(line)
        if line == "}":
            return "\n".join(block)
    raise SystemExit(f"unterminated function: {name}")

def main() -> int:
    text = GUEST.read_text()
    funcs = "\n\n".join(extract(text, n) for n in NAMES)
    work = Path(tempfile.mkdtemp(prefix="fs0-b1-selftest-"))
    try:
        (work / "lib.sh").write_text(funcs + "\n")
        test = r'''#!/bin/bash
set -u
TIMEFORMAT='%R %U %S'
source "$WORK/lib.sh"
TMP="$WORK/tmp"
mkdir -p "$TMP"
fail=0
check() { if [ "$1" -eq 0 ]; then echo "SELFTEST $2 PASS"; else echo "SELFTEST $2 FAIL"; fail=1; fi; }

out=$(emit 1 ext4 w1 key value)
[ "$out" = "$(printf 'B1\t1\text4\tw1\tkey\tvalue')" ]; check $? emit-5-args

( emit 1 ext4 w1 key ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? emit-4-args-rejected

rep=1; fs=selftest; wl=selftest; BASE="$TMP"
out=$(run_timed test true); echo "$out" | grep -q $'test_proc_real_s\t'; check $? run_timed-args

mkdir -p "$TMP/hash"; printf 'a\n' > "$TMP/hash/a"; printf 'b\n' > "$TMP/hash/b"
h1=$(hash_dir "$TMP/hash")
h2=$( (cd "$TMP/hash" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}') )
[ -n "$h1" ] && [ "$h1" = "$h2" ]; check $? hash_dir

df_used /tmp | grep -Eq '^[0-9]+$'; check $? df_used
du_app "$TMP/hash" | grep -Eq '^[0-9]+$'; check $? du_app
du_alloc "$TMP/hash" | grep -Eq '^[0-9]+$'; check $? du_alloc
filefrag_encoded "$TMP/hash/a" | grep -Eq '^[0-9]+$'; check $? filefrag_encoded
[ -n "$(cpu_now)" ]; check $? cpu_now
mem_now | grep -q 'MemAvailable='; check $? mem_now
vm_now | grep -q 'pgpgin='; check $? vm_now
disk_now sdd | grep -Eq '^[0-9]+ [0-9]+ [0-9]+ [0-9]+$'; check $? disk_now

rep=1; fs=selftest; wl=selftest; dev=sdd; mnt=/tmp
metric_start
metric_end
out=$(emit 1 selftest selftest marker 1)
echo "$out" | grep -q marker; check $? metric_functions

mnt="$TMP"; mkdir -p "$mnt"
rep=1; fs=selftest; wl=selftest
create_w3
[ "$(find "$TMP/w3" -type f | wc -l)" = 2000 ]; check $? w3-create-2000
initial=$(hash_dir "$TMP/w3")
update_w3; rename_w3; delete_w3
[ "$(find "$TMP/w3" -type f | wc -l)" = 1500 ]; check $? w3-remaining-1500
remaining=$(hash_dir "$TMP/w3")
[ -n "$initial" ] && [ -n "$remaining" ]; check $? w3-hashes

# W4 function smoke test on /tmp (not a test filesystem).
BASE="$TMP"
yes 'W4-PATTERN' | head -c 33554432 > "$BASE/w4-src.bin"
head -c 4194304 "$BASE/w4-src.bin" > "$BASE/w4-block.bin"
cp --reflink=never "$BASE/w4-src.bin" "$BASE/w4-expected.bin"
dd if="$BASE/w4-block.bin" of="$BASE/w4-expected.bin" bs=1M seek=8 count=4 conv=notrunc status=none
dd if="$BASE/w4-block.bin" of="$BASE/w4-expected.bin" bs=1M seek=16 count=4 conv=notrunc status=none
sha256sum "$BASE/w4-expected.bin" | awk '{print $1}' > "$BASE/w4-expected.sha"
rep=1; fs=selftest; wl=selftest; dev=sdd; mnt="$TMP"
out=$(run_w4 1 selftest "$TMP" sdd); rc=$?; echo "DEBUG W4 rc=$rc out=$out"
echo "$out" | grep -q $'file_size\t33554432'; check $? w4-file-size
echo "$out" | grep -q $'hash\t' ; check $? w4-hash-present
expected=$(cat "$BASE/w4-expected.sha")
echo "$out" | grep -q $'hash\t'"$expected"; check $? w4-hash-matches

# Fake device tree: 2 GiB regular files; function test allows regular files.
FS0_TEST_DEV_ALLOW_FILE=1
FS0_TEST_DEV_BASE="$TMP/by-id"; mkdir -p "$FS0_TEST_DEV_BASE"
for id in FS0EXT4 FS0BTRFS FS0ZSTD; do truncate -s 2G "$TMP/$id"; ln -s "$TMP/$id" "$FS0_TEST_DEV_BASE/virtio-$id"; done
findmnt() { case "$*" in *SOURCE*) echo /dev/vdd4 ;; *TARGET*) return 1 ;; *) return 1 ;; esac; }
lsblk() { case "$*" in *PKNAME*) echo vdd ;; *TYPE*) echo disk ;; *) echo "vda 2G disk FS0EXT4";; esac; }
blockdev() { stat -c %s "$2"; }
out=$(check_test_devices); rc=$?; echo "DEBUG device-guard rc=$rc out=$out"; [ "$rc" -eq 0 ]; check $? device-guard-good
echo "$out" | grep -q $'test_devices\tissues\t$'; check $? device-guard-no-issues

truncate -s 1G "$TMP/FS0EXT4"
( check_test_devices ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? device-guard-bad-size

# Command detection is a function-level smoke test; report missing as a fail.
out=$(check_commands); rc=$?; echo "DEBUG commands rc=$rc out=$out"; [ "$rc" -eq 0 ]; check $? host-command-detection
echo "$out" | grep -q $'commands_missing\tmissing\t$'; check $? host-commands-complete

echo "SELFTEST_RESULT $([ "$fail" -eq 0 ] && echo PASS || echo FAIL)"
exit "$fail"
'''
        (work / "test.sh").write_text(test)
        env = dict(**__import__("os").environ, WORK=str(work))
        r = subprocess.run(["bash", str(work / "test.sh")], text=True, capture_output=True, env=env, timeout=300)
        print(r.stdout)
        if r.stderr:
            print(r.stderr, file=sys.stderr)
        return r.returncode
    finally:
        shutil.rmtree(work, ignore_errors=True)

if __name__ == "__main__":
    sys.exit(main())
