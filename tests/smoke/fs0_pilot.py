#!/usr/bin/env python3
"""FS0-A pilot: mount ext4/Btrfs/Btrfs+zstd test disks in one Ladentra VM.

The Ladentra system disk is the accepted O-F RAW via a fresh QCOW2 overlay.
Three separate 2 GiB sparse RAW test disks are attached with stable virtio
serials. The guest does not format the system disk; the three test filesystems
are prepared on the host because the accepted Ladentra /usr has no mkfs.btrfs
or btrfs userspace, while the guest kernel has Btrfs built in.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ladentra_smoke import QMP, SmokeError, VM  # noqa: E402

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"
TEST_DISKS = [
    ("FS0EXT4", "test-ext4.raw"),
    ("FS0BTRFS", "test-btrfs.raw"),
    ("FS0ZSTD", "test-zstd.raw"),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, check=True, timeout=120):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise SmokeError(f"command failed ({cmd[0]}): {result.stderr.strip() or result.stdout.strip()}")
    return result


class PilotVM(VM):
    def __init__(self, args, run_dir: Path, test_disks):
        super().__init__(args, run_dir, "fs0")
        self.test_disks = test_disks

    def start(self):
        self.started_at = time.monotonic()
        cmd = [
            self.args.qemu_binary, "-name", "ladentra-fs0-a",
            "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={self.args.ovmf_code}",
            "-drive", f"if=pflash,format=raw,file={self.vars}",
            "-drive", f"file={self.overlay},if=virtio,format=qcow2",
            "-nic", "none", "-display", "none",
            "-chardev", f"socket,id=fs0-serial,path={self.serial_path},server=on,wait=off",
            "-serial", "chardev:fs0-serial",
            "-qmp", f"unix:{self.qmp_path},server=on,wait=off",
        ]
        for serial, path in self.test_disks:
            drive_id = "fs0" + serial.lower()
            cmd += [
                "-drive", f"id={drive_id},file={path},if=none,format=raw,cache=writeback",
                "-device", f"virtio-blk-pci,drive={drive_id},serial={serial}",
            ]
        if self.args.root_password_hash_file:
            cmd += [
                "-fw_cfg",
                "name=opt/io.systemd.credentials/passwd.hashed-password.root,"
                f"file={self.args.root_password_hash_file}",
            ]
        self.qemu_log = self.qemu_log_path.open("wb")
        self.proc = subprocess.Popen(cmd, stdout=self.qemu_log, stderr=subprocess.STDOUT)
        self.serial = self._connect(self.serial_path)
        self.qmp_sock = self._connect(self.qmp_path)
        self.qmp = QMP(self.qmp_sock)
        self.qmp.send({"execute": "qmp_capabilities", "id": "caps"})


def prepare_overlay(args, run_dir: Path):
    overlay = run_dir / "system-overlay.qcow2"
    if not overlay.exists():
        run([args.qemu_img, "create", "-f", "qcow2", "-F", "raw",
             "-b", str(args.image.resolve()), str(overlay)])
    vars_path = run_dir / "OVMF_VARS.fd"
    if not vars_path.exists():
        shutil.copyfile(args.ovmf_vars, vars_path)
    return overlay, vars_path


def prepare_test_disks(args, run_dir: Path):
    disks = []
    for serial, name in TEST_DISKS:
        path = run_dir / name
        if not path.exists():
            run(["truncate", "-s", "2G", str(path)])
            if serial == "FS0EXT4":
                run(["mkfs.ext4", "-F", "-L", serial, str(path)])
            else:
                run(["mkfs.btrfs", "-f", "-L", serial, str(path)])
        disks.append((serial, path))
    return disks


def guest_script() -> str:
    return r'''#!/bin/sh
set -u
emit() { printf 'FS0\t%s\t%s\n' "$1" "$2"; }
mkdir -p /tmp/fs0-results /mnt/fs0
emit kernel "$(uname -r)"
emit btrfs_filesystems "$(grep -w btrfs /proc/filesystems 2>/dev/null || true)"
emit btrfs_builtin "$(grep -c 'btrfs.ko' /usr/lib/modules/$(uname -r)/modules.builtin 2>/dev/null || true)"
emit filefrag "$(command -v filefrag 2>/dev/null || echo absent)"
emit mkfs_btrfs "$(command -v mkfs.btrfs 2>/dev/null || echo absent)"
emit btrfs_tool "$(command -v btrfs 2>/dev/null || echo absent)"
emit root_fstype "$(findmnt -no FSTYPE / 2>/dev/null || true)"
emit root_options "$(findmnt -no OPTIONS / 2>/dev/null || true)"
emit usr_fstype "$(findmnt -no FSTYPE /usr 2>/dev/null || true)"
emit usr_options "$(findmnt -no OPTIONS /usr 2>/dev/null || true)"
emit usr_source "$(findmnt -no SOURCE /usr 2>/dev/null || true)"
emit usr_verity "$(dmsetup table usr 2>/dev/null | tr '\n' ';' || true)"
emit cmdline "$(cat /proc/cmdline)"
emit health_active "$(systemctl is-active ladentra-boot-health 2>/dev/null || true)"
emit health_result "$(systemctl show -p Result --value ladentra-boot-health 2>/dev/null || true)"
emit boot_complete "$(systemctl is-active boot-complete.target 2>/dev/null || true)"
emit failed_units "$(systemctl list-units --state=failed --no-legend --no-pager 2>/dev/null | wc -l)"

for id in FS0EXT4 FS0BTRFS FS0ZSTD; do
  dev=/dev/disk/by-id/virtio-$id
  emit dev_$id "$(readlink -f "$dev" 2>/dev/null || echo missing)"
  emit size_$id "$(blockdev --getsize64 "$dev" 2>/dev/null || echo missing)"
  emit blkid_$id "$(blkid -s TYPE -o value "$dev" 2>/dev/null || echo missing)"
done
lsblk -o NAME,SIZE,TYPE,SERIAL 2>/dev/null | while IFS= read -r line; do emit LSBLK "$line"; done

rm -rf /tmp/fs0-corpus
mkdir -p /tmp/fs0-corpus/small
yes 'LADENTRA-FS0-COMPRESSIBLE-PATTERN-0123456789ABCDEF' | head -c 33554432 > /tmp/fs0-corpus/compressible.bin
dd if=/dev/urandom of=/tmp/fs0-corpus/incompressible.bin bs=1M count=32 status=none
i=0
while [ "$i" -lt 1000 ]; do
  n=$(printf '%04d' "$i")
  { printf 'LADENTRA-FS0-SMALL-%s\n' "$n"; head -c 4072 /dev/zero | tr '\0' 'B'; } > /tmp/fs0-corpus/small/file-$n.bin
  i=$((i+1))
done
corpus_hash() { (cd /tmp/fs0-corpus && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}'); }
emit corpus_apparent "$(du -sb /tmp/fs0-corpus | cut -f1)"
emit corpus_allocated "$(du -s --block-size=1 /tmp/fs0-corpus | cut -f1)"
emit corpus_hash "$(corpus_hash)"
emit corpus_big1 "$(sha256sum /tmp/fs0-corpus/compressible.bin | awk '{print $1}')"
emit corpus_big2 "$(sha256sum /tmp/fs0-corpus/incompressible.bin | awk '{print $1}')"

test_fs() {
  name=$1
  dev=/dev/disk/by-id/virtio-$2
  fstype=$3
  opts=$4
  mnt=/mnt/fs0/$name
  mkdir -p "$mnt"
  if ! mount -t "$fstype" -o "$opts" "$dev" "$mnt"; then
    emit ${name}_mount fail
    return
  fi
  emit ${name}_mount ok
  emit ${name}_source "$(readlink -f "$dev")"
  emit ${name}_size "$(blockdev --getsize64 "$dev" 2>/dev/null || echo missing)"
  emit ${name}_fstype "$(findmnt -no FSTYPE "$mnt" 2>/dev/null || true)"
  emit ${name}_options "$(findmnt -no OPTIONS "$mnt" 2>/dev/null || true)"
  emit ${name}_mounts "$(grep " $mnt " /proc/mounts | awk '{print $4}' | tr '\n' ';')"
  df_before=$(df -B1 "$mnt" | awk 'NR==2{print $3}')
  emit ${name}_df_before "$df_before"
  mkdir -p "$mnt/corpus"
  t0=$(date +%s%N)
  cp -a --reflink=never /tmp/fs0-corpus/. "$mnt/corpus/" 2>/tmp/fs0-cp.err
  cp_rc=$?
  sync
  t1=$(date +%s%N)
  emit ${name}_cp_rc "$cp_rc"
  emit ${name}_write_ms "$(( (t1-t0)/1000000 ))"
  df_after=$(df -B1 "$mnt" | awk 'NR==2{print $3}')
  emit ${name}_df_after "$df_after"
  emit ${name}_df_delta "$((df_after-df_before))"
  emit ${name}_du_apparent "$(du -sb "$mnt/corpus" | cut -f1)"
  emit ${name}_du_allocated "$(du -s --block-size=1 "$mnt/corpus" | cut -f1)"
  emit ${name}_hash "$(cd "$mnt/corpus" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')"
  emit ${name}_hash_big1 "$(sha256sum "$mnt/corpus/compressible.bin" | awk '{print $1}')"
  emit ${name}_hash_big2 "$(sha256sum "$mnt/corpus/incompressible.bin" | awk '{print $1}')"
  t0=$(date +%s%N)
  read_hash=$(cd "$mnt/corpus" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')
  t1=$(date +%s%N)
  emit ${name}_read_ms "$(( (t1-t0)/1000000 ))"
  emit ${name}_read_hash "$read_hash"
  filefrag -v "$mnt/corpus/compressible.bin" 2>&1 | sed -n '1,12p' | while IFS= read -r line; do printf 'FFRAG\t%s\t%s\n' "$name" "$line"; done
  sync
  if umount "$mnt"; then emit ${name}_umount ok; else emit ${name}_umount fail; return; fi
  if ! mount -t "$fstype" -o "$opts" "$dev" "$mnt"; then emit ${name}_remount fail; return; fi
  emit ${name}_remount ok
  emit ${name}_options_after "$(findmnt -no OPTIONS "$mnt" 2>/dev/null || true)"
  emit ${name}_hash_after "$(cd "$mnt/corpus" && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | awk '{print $1}')"
  emit ${name}_hash_big1_after "$(sha256sum "$mnt/corpus/compressible.bin" | awk '{print $1}')"
  emit ${name}_hash_big2_after "$(sha256sum "$mnt/corpus/incompressible.bin" | awk '{print $1}')"
  emit ${name}_df_after_remount "$(df -B1 "$mnt" | awk 'NR==2{print $3}')"
  sync
  if umount "$mnt"; then emit ${name}_umount2 ok; else emit ${name}_umount2 fail; fi
}

test_fs ext4 FS0EXT4 ext4 noatime
test_fs btrfs FS0BTRFS btrfs noatime
test_fs zstd FS0ZSTD btrfs noatime,compress=zstd:3
sync
emit done 1
'''


def parse_guest(text: str):
    results = {}
    ffrag = []
    for line in text.splitlines():
        if line.startswith("FS0\t"):
            parts = line.split("\t", 2)
            if len(parts) == 3:
                results[parts[1]] = parts[2]
        elif line.startswith("FFRAG\t"):
            parts = line.split("\t", 2)
            if len(parts) == 3:
                ffrag.append((parts[1], parts[2]))
    return results, ffrag


def main(argv=None):
    ap = argparse.ArgumentParser(description="FS0-A ext4/Btrfs pilot")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, default=Path("build/fs0/a"))
    ap.add_argument("--password-file", type=Path, required=True)
    ap.add_argument("--root-password-hash-file", type=Path, required=True)
    ap.add_argument("--expected-usrhash", required=True)
    ap.add_argument("--qemu-binary", default="qemu-system-x86_64")
    ap.add_argument("--qemu-img", default="qemu-img")
    ap.add_argument("--ovmf-code", type=Path, default=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"))
    ap.add_argument("--ovmf-vars", type=Path, default=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"))
    ap.add_argument("--boot-timeout", type=float, default=120)
    ap.add_argument("--shutdown-timeout", type=float, default=45)
    ap.add_argument("--command-timeout", type=float, default=600)
    args = ap.parse_args(argv)

    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    image_sha_before = sha256_file(args.image)
    if image_sha_before != "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315":
        raise SystemExit(f"unexpected O-F SHA-256: {image_sha_before}")

    overlay, vars_path = prepare_overlay(args, run_dir)
    test_disks = prepare_test_disks(args, run_dir)
    password = args.password_file.read_text().strip()

    vm_args = argparse.Namespace(
        image=args.image,
        overlay=overlay,
        ovmf_vars_state=vars_path,
        ovmf_vars=args.ovmf_vars,
        ovmf_code=args.ovmf_code,
        root_password_hash_file=args.root_password_hash_file,
        qemu_binary=args.qemu_binary,
        qemu_img=args.qemu_img,
    )
    vm = PilotVM(vm_args, run_dir, test_disks)
    summary = {
        "tool": "ladentra-fs0-pilot",
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "image": str(args.image),
        "image_sha256_before": image_sha_before,
        "image_sha256_after": None,
        "run_dir": str(run_dir),
        "test_disks": [{"serial": s, "path": str(p)} for s, p in test_disks],
        "checks": [],
        "timings": {},
        "guest": {},
        "filefrag": [],
    }

    def add(name, status, detail=""):
        summary["checks"].append({"name": name, "status": status, "detail": detail})

    try:
        vm.prepare()
        vm.start()
        boot_seconds = vm.login(password, args.boot_timeout)
        summary["timings"]["login_seconds"] = boot_seconds

        b64 = base64.b64encode(guest_script().encode()).decode()
        rc, out = vm.command(
            f"printf '%s' '{b64}' | base64 -d > /tmp/fs0-test.sh && chmod +x /tmp/fs0-test.sh && echo SCRIPT_OK",
            timeout=60,
        )
        add("guest.script-transfer", PASS if rc == 0 and "SCRIPT_OK" in out else FAIL, f"rc={rc}")
        if rc == 0 and "SCRIPT_OK" in out:
            rc, out = vm.command("/tmp/fs0-test.sh", timeout=args.command_timeout)
            add("guest.script-run", PASS if rc == 0 else FAIL, f"rc={rc}; bytes={len(out)}")
            results, ffrag = parse_guest(out)
            summary["guest"] = results
            summary["filefrag"] = ffrag
            (run_dir / "guest-results.txt").write_text(out)

        # System/health/PAM checks after the guest test script.
        for label, command in [
            ("system.health-active", "systemctl is-active ladentra-boot-health 2>/dev/null || true"),
            ("system.health-result", "systemctl show -p Result --value ladentra-boot-health 2>/dev/null || true"),
            ("system.boot-complete", "systemctl is-active boot-complete.target 2>/dev/null || true"),
            ("system.failed-units", "systemctl list-units --state=failed --no-legend --no-pager 2>/dev/null | wc -l"),
            ("system.usr-fstype", "findmnt -no FSTYPE /usr 2>/dev/null || true"),
            ("system.usr-options", "findmnt -no OPTIONS /usr 2>/dev/null || true"),
            ("system.root-fstype", "findmnt -no FSTYPE / 2>/dev/null || true"),
            ("system.usr-verity", "dmsetup table usr 2>/dev/null | tr '\\n' ';' || true"),
        ]:
            rc, out = vm.command(command, timeout=30)
            add(label, PASS if rc == 0 else FAIL, out.strip()[:300])

        shutdown_seconds = vm.shutdown_and_wait("systemctl poweroff", args.shutdown_timeout)
        summary["timings"]["shutdown_seconds"] = shutdown_seconds
        event = vm.shutdown_event()
        summary["timings"]["qmp_shutdown"] = event
        add("shutdown.qmp-guest-true", PASS if event and event.get("data", {}).get("guest") is True else FAIL,
            json.dumps(event))
        add("shutdown.qemu-exit", PASS if vm.qemu_exit == 0 else FAIL, f"exit={vm.qemu_exit}")
        add("shutdown.within-30s", PASS if shutdown_seconds <= 30 else FAIL, f"{shutdown_seconds:.3f}s")
        vm.save_logs(password)
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
        add("pilot.exception", FAIL, summary["error"])
        try:
            vm.save_logs(password)
        except Exception:
            pass
    finally:
        vm.close()

    summary["image_sha256_after"] = sha256_file(args.image)
    add("image.sha256-unchanged", PASS if summary["image_sha256_after"] == image_sha_before else FAIL,
        summary["image_sha256_after"])
    # Derive guest checks.
    g = summary["guest"]
    add("guest.btrfs-kernel", PASS if "btrfs" in g.get("btrfs_filesystems", "") or g.get("btrfs_builtin", "0") not in ("0", "") else FAIL,
        f"filesystems={g.get('btrfs_filesystems')}; builtin={g.get('btrfs_builtin')}")
    add("guest.root-ext4", PASS if g.get("root_fstype") == "ext4" else FAIL, g.get("root_fstype", ""))
    add("guest.usr-erofs-ro", PASS if g.get("usr_fstype") == "erofs" and "ro" in g.get("usr_options", "") else FAIL,
        f"{g.get('usr_fstype')}; {g.get('usr_options')}")
    add("guest.usr-verity", PASS if "verity" in g.get("usr_verity", "") else FAIL, g.get("usr_verity", ""))
    add("guest.health-success", PASS if g.get("health_result") == "success" and g.get("health_active") == "active" else FAIL,
        f"result={g.get('health_result')}; active={g.get('health_active')}")
    add("guest.no-failed-units", PASS if g.get("failed_units", "").strip() in ("0", "") else FAIL,
        g.get("failed_units", ""))
    for name, fstype in (("ext4", "ext4"), ("btrfs", "btrfs"), ("zstd", "btrfs")):
        mount_ok = g.get(f"{name}_mount") == "ok"
        add(f"fs.{name}.mount", PASS if mount_ok else FAIL, g.get(f"{name}_mount", "missing"))
        add(f"fs.{name}.type", PASS if g.get(f"{name}_fstype") == fstype else FAIL, g.get(f"{name}_fstype", ""))
        add(f"fs.{name}.umount", PASS if g.get(f"{name}_umount") == "ok" and g.get(f"{name}_umount2") == "ok" else FAIL,
            f"{g.get(f'{name}_umount')}/{g.get(f'{name}_umount2')}")
        add(f"fs.{name}.remount", PASS if g.get(f"{name}_remount") == "ok" else FAIL, g.get(f"{name}_remount", ""))
        add(f"fs.{name}.data-hash", PASS if g.get(f"{name}_hash") == g.get("corpus_hash") else FAIL,
            f"{g.get(f'{name}_hash')} vs {g.get('corpus_hash')}")
        add(f"fs.{name}.data-hash-after-remount", PASS if g.get(f"{name}_hash_after") == g.get("corpus_hash") else FAIL,
            f"{g.get(f'{name}_hash_after')} vs {g.get('corpus_hash')}")
        add(f"fs.{name}.big-hashes", PASS if (g.get(f"{name}_hash_big1") == g.get("corpus_big1") and
                                              g.get(f"{name}_hash_big2") == g.get("corpus_big2")) else FAIL,
            "compressible/incompressible")
    add("fs.ext4.noatime", PASS if "noatime" in g.get("ext4_options", "") else FAIL, g.get("ext4_options", ""))
    add("fs.btrfs.no-compress-option", PASS if "compress" not in g.get("btrfs_options", "") else FAIL,
        g.get("btrfs_options", ""))
    add("fs.zstd.compress-option", PASS if "compress=zstd:3" in g.get("zstd_options", "") or
        "compress=zstd:3" in g.get("zstd_mounts", "") else FAIL,
        f"options={g.get('zstd_options')}; mounts={g.get('zstd_mounts')}")
    for name in ("ext4", "btrfs", "zstd"):
        add(f"fs.{name}.sizes", PASS if g.get(f"{name}_du_apparent") and g.get(f"{name}_du_allocated") and
            g.get(f"{name}_df_delta") else FAIL,
            f"apparent={g.get(f'{name}_du_apparent')}; allocated={g.get(f'{name}_du_allocated')}; df_delta={g.get(f'{name}_df_delta')}")
    add("fs.zstd.actual-compressed-extents", UNKNOWN,
        "host btrfs dump-tree evidence is collected after QEMU shutdown")

    summary["verdict"] = FAIL if any(c["status"] == FAIL for c in summary["checks"]) else PASS
    summary["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"verdict": summary["verdict"],
                      "checks": len(summary["checks"]),
                      "failed": [c for c in summary["checks"] if c["status"] == FAIL],
                      "timings": summary["timings"]}, indent=2))
    return 0 if summary["verdict"] == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
