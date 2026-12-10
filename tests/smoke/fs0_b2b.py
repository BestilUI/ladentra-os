#!/usr/bin/env python3
"""FS0-B2-B: Rust builds, large files, and a bounded raw disk-image workload.

One QEMU/KVM VM with the accepted O-F RAW through a fresh QCOW2 overlay,
three 2 GiB writable test disks and one read-only EROFS tooling disk.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fs0_pilot import PilotVM  # noqa: E402
from ladentra_smoke import SmokeError  # noqa: E402

PASS, FAIL = "PASS", "FAIL"
IMAGE_SHA256 = "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315"
USRHASH = "88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb"
DISKS = [
    ("FS0EXT4", "test-ext4.raw"),
    ("FS0BTRFS", "test-btrfs.raw"),
    ("FS0ZSTD", "test-zstd.raw"),
]


class B2BVM(PilotVM):
    def __init__(self, args, run_dir: Path, test_disks, tooling: Path):
        super().__init__(args, run_dir, test_disks)
        self.tooling = tooling

    def start(self):
        self.started_at = time.monotonic()
        cmd = [
            self.args.qemu_binary, "-name", "ladentra-fs0-b2b",
            "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={self.args.ovmf_code}",
            "-drive", f"if=pflash,format=raw,file={self.vars}",
            "-drive", f"file={self.overlay},if=virtio,format=qcow2",
            "-nic", "none", "-display", "none",
            "-chardev", f"socket,id=b2b-serial,path={self.serial_path},server=on,wait=off",
            "-serial", "chardev:b2b-serial",
            "-qmp", f"unix:{self.qmp_path},server=on,wait=off",
        ]
        for serial, path in self.test_disks:
            drive_id = "b2b" + serial.lower()
            cmd += [
                "-drive", f"id={drive_id},file={path},if=none,format=raw,cache=writeback",
                "-device", f"virtio-blk-pci,drive={drive_id},serial={serial}",
            ]
        cmd += [
            "-drive", f"id=b2btooling,file={self.tooling},if=none,format=raw,readonly=on",
            "-device", "virtio-blk-pci,drive=b2btooling,serial=FS0TOOL",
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
        self.qmp = __import__("ladentra_smoke").QMP(self.qmp_sock)
        self.qmp.send({"execute": "qmp_capabilities", "id": "caps"})


def run(cmd, check=True, timeout=120):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise SmokeError(f"command failed ({cmd[0]}): {result.stderr.strip() or result.stdout.strip()}")
    return result


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_vhdx() -> Path | None:
    patterns = [
        "/mnt/c/Users/*/AppData/Local/wsl/*/*.vhdx",
        "/mnt/c/Users/*/AppData/Local/wsl/*.vhdx",
        "/mnt/c/Users/*/AppData/Local/Temp/*/*.vhdx",
    ]
    found = []
    for pattern in patterns:
        found.extend(Path(p) for p in __import__("glob").glob(pattern))
    return max(found, key=lambda p: p.stat().st_size) if found else None


def preflight(run_dir: Path, image: Path, tooling: Path) -> dict:
    facts = {"time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    df_c = run(["df", "-B1", "/mnt/c"], check=False)
    df_root = run(["df", "-B1", "/"], check=False)
    facts["df_c"] = df_c.stdout.strip()
    facts["df_root"] = df_root.stdout.strip()
    try:
        c_free = int(df_c.stdout.splitlines()[1].split()[3])
    except Exception:
        c_free = None
    facts["c_free_bytes"] = c_free
    vhdx = find_vhdx()
    facts["vhdx"] = {"path": str(vhdx) if vhdx else None, "size": vhdx.stat().st_size if vhdx else None}
    facts["image"] = str(image)
    facts["image_sha256"] = sha256_file(image)
    facts["tooling"] = str(tooling)
    facts["tooling_sha256"] = sha256_file(tooling)
    facts["tooling_size"] = tooling.stat().st_size
    fsck = run(["fsck.erofs", str(tooling)], check=False)
    facts["tooling_fsck"] = {"rc": fsck.returncode, "stdout": fsck.stdout, "stderr": fsck.stderr}
    facts["qemu"] = run(["qemu-system-x86_64", "--version"], check=False).stdout.splitlines()[0]
    facts["qemu_img"] = run(["qemu-img", "--version"], check=False).stdout.strip()
    facts["btrfs_progs"] = run(["btrfs", "--version"], check=False).stdout.strip()
    e2 = run(["mkfs.ext4", "-V"], check=False)
    facts["e2fsprogs"] = (e2.stdout + e2.stderr).strip()
    facts["rustc"] = run(["rustc", "--version"], check=False).stdout.strip()
    facts["cargo"] = run(["cargo", "--version"], check=False).stdout.strip()
    facts["qcow2_count"] = len(list(Path(".").glob("**/*.qcow2")))
    facts["build_du"] = run(["du", "-s", "build"], check=False).stdout.strip()
    facts["tmp_du"] = run(["du", "-s", "/tmp/opencode"], check=False).stdout.strip()
    problems = []
    if facts["image_sha256"] != IMAGE_SHA256:
        problems.append("O-F SHA-256 mismatch")
    if c_free is not None and c_free < 15 * (1 << 30):
        problems.append(f"Windows C free below hard stop: {c_free}")
    if vhdx and vhdx.stat().st_size >= 70 * (1 << 30):
        problems.append(f"VHDX at/above hard stop: {vhdx.stat().st_size}")
    if not tooling.exists():
        problems.append("tooling image missing")
    if facts["tooling_fsck"]["rc"] != 0:
        problems.append("tooling EROFS fsck failed")
    facts["warnings"] = []
    if c_free is not None and c_free < 25 * (1 << 30):
        facts["warnings"].append(f"Windows C free below warning: {c_free}")
    if vhdx and vhdx.stat().st_size >= 65 * (1 << 30):
        facts["warnings"].append(f"VHDX at/above warning: {vhdx.stat().st_size}")
    facts["problems"] = problems
    (run_dir / "preflight.txt").write_text(json.dumps(facts, indent=2) + "\n" + df_c.stdout + "\n" + df_root.stdout + "\n")
    if problems:
        raise SystemExit("preflight stop: " + "; ".join(problems))
    return facts


def prepare(args, run_dir: Path):
    overlay = run_dir / "system-overlay.qcow2"
    vars_path = run_dir / "OVMF_VARS.fd"
    for p in (overlay, vars_path):
        if p.exists():
            p.unlink()
    run([args.qemu_img, "create", "-f", "qcow2", "-F", "raw",
         "-b", str(args.image.resolve()), str(overlay)])
    shutil.copyfile(args.ovmf_vars, vars_path)
    disks = []
    for serial, name in DISKS:
        path = run_dir / name
        if path.exists():
            path.unlink()
        run(["truncate", "-s", "2G", str(path)])
        if serial == "FS0EXT4":
            run(["mkfs.ext4", "-F", "-L", serial, "-b", "4096", str(path)])
        else:
            run(["mkfs.btrfs", "-f", "-L", serial, "-s", "4096", "-n", "4096",
                 "-m", "single", "-d", "single", str(path)])
        disks.append((serial, path))
    return overlay, vars_path, disks


def transfer_guest(vm, data: bytes) -> None:
    b64 = base64.b64encode(data).decode()
    rc, out = vm.command("rm -f /tmp/fs0-b2b-guest.b64 /tmp/fs0-b2b-guest.sh; echo CLEAN_OK", timeout=30)
    if rc != 0 or "CLEAN_OK" not in out:
        raise SmokeError("guest cleanup before transfer failed")
    for i in range(0, len(b64), 2048):
        chunk = b64[i:i + 2048]
        rc, out = vm.command(f"printf '%s' '{chunk}' >> /tmp/fs0-b2b-guest.b64", timeout=30)
        if rc != 0:
            raise SmokeError(f"guest transfer chunk {i} failed: rc={rc}")
    rc, out = vm.command(
        "base64 -d /tmp/fs0-b2b-guest.b64 > /tmp/fs0-b2b-guest.sh && "
        "chmod +x /tmp/fs0-b2b-guest.sh && bash -n /tmp/fs0-b2b-guest.sh && echo SCRIPT_OK",
        timeout=60,
    )
    if rc != 0 or "SCRIPT_OK" not in out:
        raise SmokeError(f"guest script install/branch check failed: rc={rc} out={out[-500:]}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="FS0-B2-B Rust/large-file/disk-image benchmark")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--tooling", type=Path, default=Path("build/fs0/b2-b/tooling.erofs"))
    ap.add_argument("--run-dir", type=Path, default=Path("build/fs0/b2-b"))
    ap.add_argument("--password-file", type=Path, required=True)
    ap.add_argument("--root-password-hash-file", type=Path, required=True)
    ap.add_argument("--expected-usrhash", default=USRHASH)
    ap.add_argument("--qemu-binary", default="qemu-system-x86_64")
    ap.add_argument("--qemu-img", default="qemu-img")
    ap.add_argument("--ovmf-code", type=Path, default=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"))
    ap.add_argument("--ovmf-vars", type=Path, default=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"))
    ap.add_argument("--boot-timeout", type=float, default=120)
    ap.add_argument("--shutdown-timeout", type=float, default=45)
    ap.add_argument("--command-timeout", type=float, default=3600)
    ap.add_argument("--skip-dump-tree", action="store_true")
    args = ap.parse_args(argv)

    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    preflight_facts = preflight(run_dir, args.image, args.tooling)
    image_before = sha256_file(args.image)
    if image_before != IMAGE_SHA256:
        raise SystemExit(f"unexpected O-F SHA-256: {image_before}")

    overlay, vars_path, disks = prepare(args, run_dir)
    password = args.password_file.read_text().strip()
    guest_data = (Path(__file__).resolve().parent / "fs0_b2b_guest.sh").read_bytes()

    vm_args = argparse.Namespace(
        image=args.image, overlay=overlay, ovmf_vars_state=vars_path,
        ovmf_vars=args.ovmf_vars, ovmf_code=args.ovmf_code,
        root_password_hash_file=args.root_password_hash_file,
        qemu_binary=args.qemu_binary, qemu_img=args.qemu_img,
    )
    vm = B2BVM(vm_args, run_dir, disks, args.tooling.resolve())
    vm.stream.keep = 8_000_000
    summary = {
        "tool": "ladentra-fs0-b2b",
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "image": str(args.image), "image_sha256_before": image_before,
        "image_sha256_after": None, "expected_usrhash": args.expected_usrhash,
        "preflight": preflight_facts, "run_dir": str(run_dir),
        "tooling": {"path": str(args.tooling), "sha256": preflight_facts["tooling_sha256"],
                    "size": preflight_facts["tooling_size"]},
        "test_disks": [{"serial": s, "path": str(p), "size": p.stat().st_size,
                        "blocks": p.stat().st_blocks} for s, p in disks],
        "checks": [], "timings": {}, "qemu_launches": 1,
    }

    def add(name, status, detail=""):
        summary["checks"].append({"name": name, "status": status, "detail": detail})

    try:
        vm.prepare()
        vm.start()
        login_seconds = vm.login(password, args.boot_timeout)
        summary["timings"]["login_seconds"] = login_seconds
        add("guest.login", PASS, f"{login_seconds:.3f}s")
        transfer_guest(vm, guest_data)
        add("guest.script-transfer", PASS, f"bytes={len(guest_data)}")
        rc, out = vm.command("/tmp/fs0-b2b-guest.sh", timeout=args.command_timeout)
        (run_dir / "guest-results.txt").write_text(out)
        add("guest.script-run", PASS if rc == 0 else FAIL, f"rc={rc}; bytes={len(out)}")

        rc, health = vm.command(
            "systemctl is-active ladentra-boot-health; "
            "systemctl show -p Result --value ladentra-boot-health",
            timeout=30,
        )
        rc, failed = vm.command(
            "systemctl list-units --state=failed --no-legend --no-pager | wc -l", timeout=30)
        rc, mounts = vm.command(
            "findmnt -no FSTYPE,OPTIONS /; findmnt -no FSTYPE,OPTIONS /usr; "
            "dmsetup table usr 2>/dev/null | head -1", timeout=30)
        summary["post_system"] = {"health": health, "failed": failed, "mounts": mounts}
        add("system.health", PASS if "active" in health and "success" in health else FAIL, health.strip()[:300])
        add("system.failed-units", PASS if failed.strip() == "0" else FAIL, failed.strip()[:100])
        add("system.mounts", PASS if all(x in mounts for x in ("ext4", "erofs", "ro", "verity")) else FAIL,
            mounts.strip()[:500])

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
    add("image.sha256-unchanged", PASS if summary["image_sha256_after"] == image_before else FAIL,
        summary["image_sha256_after"])
    summary["host_disks_after"] = []
    for serial, path in disks:
        st = path.stat()
        summary["host_disks_after"].append({"serial": serial, "path": str(path),
                                            "size": st.st_size, "blocks": st.st_blocks})
    if not args.skip_dump_tree:
        dump_ok = True
        for serial, path in disks:
            if serial in ("FS0BTRFS", "FS0ZSTD"):
                label = "nocompress" if serial == "FS0BTRFS" else "zstd"
                out_path = run_dir / f"btrfs-dump-tree-{label}.txt"
                res = run(["btrfs", "inspect-internal", "dump-tree", "-t", "5", str(path)],
                          check=False, timeout=300)
                out_path.write_text(res.stdout)
                (run_dir / f"btrfs-dump-tree-{label}.err").write_text(res.stderr)
                if res.returncode != 0:
                    dump_ok = False
        add("host.btrfs-dump-tree", PASS if dump_ok else FAIL, "tree 5 saved")
    summary["verdict"] = FAIL if any(c["status"] == FAIL for c in summary["checks"]) else PASS
    summary["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (run_dir / "host-backing.tsv").write_text(
        "serial\tpath\tsize_bytes\tallocated_bytes\n" +
        "".join(f"{d['serial']}\t{d['path']}\t{d['size']}\t{d['blocks']*512}\n"
                for d in summary["host_disks_after"]))
    print(json.dumps({"verdict": summary["verdict"], "checks": len(summary["checks"]),
                      "failed": [c for c in summary["checks"] if c["status"] == FAIL],
                      "timings": summary["timings"]}, indent=2))
    return 0 if summary["verdict"] == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
