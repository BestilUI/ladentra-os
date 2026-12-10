#!/usr/bin/env python3
"""Autonomous FS0-B2-B harness tests (no QEMU, no host package changes)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
GUEST = ROOT / "fs0_b2b_guest.sh"
TOOLROOT = Path("/tmp/opencode/fs0-b2b-tooling/root")


def main() -> int:
    if not (TOOLROOT / "bin/rustc").exists():
        print("missing tooling staging tree: " + str(TOOLROOT), file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="fs0-b2b-selftest-", dir="/tmp/opencode"))
    try:
        test = r'''#!/bin/bash
set -u
export B2B_LIB_ONLY=1
export B2B_BASE="$WORK/base"
export B2B_TOOLROOT="$TOOLROOT"
export B2B_SKIP_MOUNT_DIRS=1
source "$GUEST"
fail=0
check() { if [ "$1" -eq 0 ]; then echo "SELFTEST $2 PASS"; else echo "SELFTEST $2 FAIL"; fail=1; fi; }
TMP="$WORK/tmp"
mkdir -p "$TMP" "$WORK/mnt"

out=$(emit 1 ext4 R1 key value)
[ "$out" = "$(printf 'B2B\t1\text4\tR1\tkey\tvalue')" ]; check $? emit-5-args
( emit 1 ext4 R1 key ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? emit-4-args-rejected
prepare_dirs; check $? prepare-dirs
write_snap_helper; check $? snap-helper
write_sampler; check $? sampler-helper
[ -x "$BASE/snap.sh" ] && [ -x "$BASE/sampler.sh" ]; check $? helpers-executable

toolchain_env
check_commands; check $? host-command-detection
out=$(check_commands); echo "$out" | grep -q $'commands_missing\t$'; check $? host-commands-complete
( PATH=/nonexistent; check_commands ) >/dev/null 2>&1; [ $? -ne 0 ]; check $? missing-command-detected
check_tmp_space; check $? tmp-space
toolchain_check; rc=$?; check $? toolchain-selfcheck

write_input; check $? rust-input
[ "$(stat -c %s "$BASE/input.bin")" = 167936 ]; check $? rust-input-size
write_workspace "$WORK/src"; check $? workspace-written
[ -f "$WORK/src/Cargo.lock" ]; check $? cargo-lock-present

export REP=1 FS=selftest MNT="$WORK/mnt" DEV=sdd
run_rust_workload 1 selftest "$WORK/mnt" sdd; rc=$?
[ "$rc" -eq 0 ]; check $? rust-r1-r2-run
[ -x "$WORK/mnt/r1-target/debug/bench_cli" ]; check $? rust-binary-present
out=$("$WORK/mnt/r1-target/debug/bench_cli" "$BASE/input.bin")
[ "$out" = "$R2_EXPECTED" ]; check $? rust-r2-output

write_l1_corpus; check $? l1-corpus
[ "$(sum_file_bytes "$BASE/l1-corpus")" = "$L1_TOTAL_BYTES" ]; check $? l1-size
[ -n "$L1_EXPECTED_HASH" ]; check $? l1-expected-hash
write_v1_expected; check $? v1-expected
[ "$(stat -c %s "$BASE/v1-expected.img")" = "$V1_BYTES" ]; check $? v1-size
[ -n "$V1_EXPECTED_HASH" ]; check $? v1-expected-hash

run_l1_job 1 selftest "$WORK/mnt" sdd; rc=$?
[ "$rc" -eq 0 ]; check $? l1-workload
run_v1_job 1 selftest "$WORK/mnt" sdd; rc=$?
[ "$rc" -eq 0 ]; check $? v1-workload
verify_after_remount 1 selftest "$WORK/mnt"; rc=$?
[ "$rc" -eq 0 ]; check $? post-workload-verification

# Deliberate Cargo failure must be reported, not treated as success.
mkdir -p "$WORK/bad-src"
printf 'this is not toml\n' > "$WORK/bad-src/Cargo.toml"
out=$(REP=2 FS=bad MNT="$WORK/mnt" DEV=sdd run_cargo_build Rbad "$WORK/bad-src" "$WORK/bad-target" 2>&1); rc=$?
[ "$rc" -ne 0 ]; check $? cargo-failure-detected
echo "$out" | grep -q $'build_error\t'; check $? cargo-failure-emitted

out=$(flush_snapshots)
echo "$out" | grep -q 'R1_start_now_ns'; check $? snapshots-flushed

# Fake device guard, including a read-only tooling device.
FS0_TEST_DEV_ALLOW_FILE=1
FS0_TEST_DEV_BASE="$TMP/by-id"; mkdir -p "$FS0_TEST_DEV_BASE"
for id in FS0EXT4 FS0BTRFS FS0ZSTD; do truncate -s 2G "$TMP/$id"; ln -s "$TMP/$id" "$FS0_TEST_DEV_BASE/virtio-$id"; done
truncate -s 700M "$TMP/FS0TOOL"; ln -s "$TMP/FS0TOOL" "$FS0_TEST_DEV_BASE/virtio-FS0TOOL"
(
  findmnt() { case "$*" in *SOURCE*) echo /dev/vdd4 ;; *TARGET*) return 1 ;; *) return 1 ;; esac; }
  lsblk() { case "$*" in *PKNAME*) echo vdd ;; *TYPE*) echo disk ;; *) echo "vda 2G disk";; esac; }
  blockdev() { case "$*" in *--getro*) echo 1 ;; *--getsize64*) stat -c %s "${@: -1}" ;; *) echo 0 ;; esac; }
  out=$(check_test_devices); rc=$?
  echo "$out" | grep -q $'test_devices\t$'; [ "$rc" -eq 0 ]
); check $? device-guard-good
(
  findmnt() { case "$*" in *SOURCE*) echo /dev/vdd4 ;; *TARGET*) return 1 ;; *) return 1 ;; esac; }
  lsblk() { case "$*" in *PKNAME*) echo vdd ;; *TYPE*) echo disk ;; *) echo "vda 2G disk";; esac; }
  blockdev() { case "$*" in *--getro*) echo 1 ;; *--getsize64*) stat -c %s "${@: -1}" ;; *) echo 0 ;; esac; }
  check_test_devices >/dev/null 2>&1
); [ $? -eq 0 ]; check $? device-guard-tooling-ro

echo "SELFTEST_RESULT $([ "$fail" -eq 0 ] && echo PASS || echo FAIL)"
exit "$fail"
'''
        (work / "test.sh").write_text(test)
        env = dict(os.environ, WORK=str(work), GUEST=str(GUEST), TOOLROOT=str(TOOLROOT))
        r = subprocess.run(["bash", str(work / "test.sh")], text=True, capture_output=True,
                           env=env, timeout=1200)
        print(r.stdout)
        if r.stderr:
            print(r.stderr, file=sys.stderr)
        return r.returncode
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
