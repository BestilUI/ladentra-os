#!/usr/bin/env python3
"""FS0-B1 repeated ext4/Btrfs pilot: one VM, three test disks, 3 repeats."""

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
from ladentra_smoke import SmokeError, VM  # noqa: E402

PASS, FAIL = "PASS", "FAIL"
DISKS = [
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


def prepare(args, run_dir: Path):
    overlay = run_dir / "system-overlay.qcow2"
    if not overlay.exists():
        run([args.qemu_img, "create", "-f", "qcow2", "-F", "raw",
             "-b", str(args.image.resolve()), str(overlay)])
    vars_path = run_dir / "OVMF_VARS.fd"
    if not vars_path.exists():
        shutil.copyfile(args.ovmf_vars, vars_path)
    disks = []
    for serial, name in DISKS:
        path = run_dir / name
        if not path.exists():
            run(["truncate", "-s", "2G", str(path)])
            if serial == "FS0EXT4":
                run(["mkfs.ext4", "-F", "-L", serial, "-b", "4096", str(path)])
            else:
                run(["mkfs.btrfs", "-f", "-L", serial, "-s", "4096", "-n", "4096",
                     "-m", "single", "-d", "single", str(path)])
        disks.append((serial, path))
    return overlay, vars_path, disks


def main(argv=None):
    ap = argparse.ArgumentParser(description="FS0-B1 repeated ext4/Btrfs pilot")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--run-dir", type=Path, default=Path("build/fs0/b1"))
    ap.add_argument("--password-file", type=Path, required=True)
    ap.add_argument("--root-password-hash-file", type=Path, required=True)
    ap.add_argument("--expected-usrhash", required=True)
    ap.add_argument("--qemu-binary", default="qemu-system-x86_64")
    ap.add_argument("--qemu-img", default="qemu-img")
    ap.add_argument("--ovmf-code", type=Path, default=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"))
    ap.add_argument("--ovmf-vars", type=Path, default=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"))
    ap.add_argument("--boot-timeout", type=float, default=120)
    ap.add_argument("--shutdown-timeout", type=float, default=45)
    ap.add_argument("--command-timeout", type=float, default=1800)
    args = ap.parse_args(argv)

    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    image_before = sha256_file(args.image)
    if image_before != "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315":
        raise SystemExit(f"unexpected O-F SHA-256: {image_before}")
    overlay, vars_path, disks = prepare(args, run_dir)
    password = args.password_file.read_text().strip()
    guest_script = (Path(__file__).resolve().parent / "fs0_b1_guest.sh").read_text()

    vm_args = argparse.Namespace(
        image=args.image, overlay=overlay, ovmf_vars_state=vars_path,
        ovmf_vars=args.ovmf_vars, ovmf_code=args.ovmf_code,
        root_password_hash_file=args.root_password_hash_file,
        qemu_binary=args.qemu_binary, qemu_img=args.qemu_img,
    )
    vm = PilotVM(vm_args, run_dir, disks)
    vm.stream.keep = 2_000_000
    summary = {
        "tool": "ladentra-fs0-b1",
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "image": str(args.image), "image_sha256_before": image_before,
        "image_sha256_after": None, "run_dir": str(run_dir),
        "test_disks": [{"serial": s, "path": str(p)} for s, p in disks],
        "checks": [], "timings": {}, "guest_script_sha256": hashlib.sha256(guest_script.encode()).hexdigest(),
    }

    def add(name, status, detail=""):
        summary["checks"].append({"name": name, "status": status, "detail": detail})

    try:
        vm.prepare()
        vm.start()
        login_seconds = vm.login(password, args.boot_timeout)
        summary["timings"]["login_seconds"] = login_seconds
        b64 = base64.b64encode(guest_script.encode()).decode()
        rc, out = vm.command(
            f"printf '%s' '{b64}' | base64 -d > /tmp/fs0-b1-guest.sh && chmod +x /tmp/fs0-b1-guest.sh && echo SCRIPT_OK",
            timeout=120,
        )
        add("guest.script-transfer", PASS if rc == 0 and "SCRIPT_OK" in out else FAIL, f"rc={rc}")
        if rc == 0 and "SCRIPT_OK" in out:
            rc, out = vm.command("/tmp/fs0-b1-guest.sh", timeout=args.command_timeout)
            add("guest.script-run", PASS if rc == 0 else FAIL, f"rc={rc}; bytes={len(out)}")
            (run_dir / "guest-results.txt").write_text(out)
        # Basic post-run system check.
        rc, out = vm.command("systemctl is-active ladentra-boot-health; systemctl show -p Result --value ladentra-boot-health; systemctl list-units --state=failed --no-legend --no-pager | wc -l", timeout=30)
        summary["post_system"] = out
        add("system.post", PASS if rc == 0 and "active" in out and "success" in out and out.strip().endswith("0") else FAIL, out.strip()[:400])
        shutdown_seconds = vm.shutdown_and_wait("systemctl poweroff", args.shutdown_timeout)
        summary["timings"]["shutdown_seconds"] = shutdown_seconds
        event = vm.shutdown_event()
        summary["timings"]["qmp_shutdown"] = event
        add("shutdown.qmp-guest-true", PASS if event and event.get("data", {}).get("guest") is True else FAIL, json.dumps(event))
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
    for serial, path in disks:
        st = path.stat()
        summary.setdefault("host_disks_after", []).append({
            "serial": serial, "path": str(path), "size": st.st_size, "blocks": st.st_blocks,
        })
    summary["verdict"] = FAIL if any(c["status"] == FAIL for c in summary["checks"]) else PASS
    summary["finished"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"verdict": summary["verdict"], "checks": len(summary["checks"]),
                      "failed": [c for c in summary["checks"] if c["status"] == FAIL],
                      "timings": summary["timings"]}, indent=2))
    return 0 if summary["verdict"] == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
