#!/usr/bin/env python3
"""Two-boot persistence harness for Ladentra L0 O-E-A.

Reuses one accepted R1 RAW as an immutable QCOW2 backing image and one
persistent OVMF_VARS.  The first boot creates markers and a safe login.defs
change; the second boot reuses exactly the same overlay and OVMF_VARS, without
injecting the root password credential again.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SMOKE = ROOT / "tests" / "smoke" / "ladentra_smoke.py"
DEFAULT_OVMF_TEMPLATE = Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_detail(summary: dict, name: str) -> str:
    for check in summary.get("checks", []):
        if check.get("name") == name:
            return check.get("detail", "")
    return ""


def run(cmd: list[str], log: Path) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w") as f:
        f.write("$ " + " ".join(cmd) + "\n\n")
        f.flush()
        proc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT)
    return proc.returncode


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Ladentra two-boot persistence harness")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--overlay", type=Path, required=True)
    ap.add_argument("--ovmf-vars", type=Path, required=True)
    ap.add_argument("--ovmf-template", type=Path, default=DEFAULT_OVMF_TEMPLATE)
    ap.add_argument("--password-file", type=Path, required=True)
    ap.add_argument("--root-password-hash-file", type=Path, required=True)
    ap.add_argument("--expected-usrhash", required=True)
    ap.add_argument("--results-dir", type=Path, default=ROOT / "build/l0/o-e-a/smoke")
    ap.add_argument("--state", type=Path, default=ROOT / "build/l0/o-e-a/persistence-state.json")
    ap.add_argument("--marker-etc", default="/etc/ladentra-persistence-test")
    ap.add_argument("--marker-var", default="/var/lib/ladentra/persistence-test")
    ap.add_argument("--marker-home", default="/home/ladentra-persistence-test")
    ap.add_argument("--comment-prefix", default="LADENTRA_OE_A_PERSISTENCE")
    ap.add_argument("--boot-timeout", type=float, default=120)
    ap.add_argument("--shutdown-timeout", type=float, default=45)
    ap.add_argument("--max-shutdown", type=float, default=30)
    ap.add_argument("--command-timeout", type=float, default=30)
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not args.image.is_file():
        print(f"error: image not found: {args.image}", file=sys.stderr)
        return 1
    if not args.password_file.is_file() or not args.root_password_hash_file.is_file():
        print("error: password/hash file missing", file=sys.stderr)
        return 1
    args.results_dir.mkdir(parents=True, exist_ok=True)
    args.state.parent.mkdir(parents=True, exist_ok=True)
    args.overlay.parent.mkdir(parents=True, exist_ok=True)
    args.ovmf_vars.parent.mkdir(parents=True, exist_ok=True)

    image_sha_before = sha256_file(args.image)
    if not args.overlay.exists():
        subprocess.run(
            ["qemu-img", "create", "-f", "qcow2", "-F", "raw",
             "-b", str(args.image.resolve()), str(args.overlay)],
            check=True,
        )
    if not args.ovmf_vars.exists():
        shutil.copyfile(args.ovmf_template, args.ovmf_vars)

    info = subprocess.run(
        ["qemu-img", "info", "--backing-chain", str(args.overlay)],
        capture_output=True, text=True, check=True,
    ).stdout
    (args.results_dir / "overlay-info.txt").write_text(info)

    common = [
        sys.executable, str(SMOKE),
        "--image", str(args.image.resolve()),
        "--mode", "b",
        "--overlay", str(args.overlay.resolve()),
        "--ovmf-vars-state", str(args.ovmf_vars.resolve()),
        "--password-file", str(args.password_file.resolve()),
        "--expect-verity", "--expected-usrhash", args.expected_usrhash,
        "--expect-bash", "5.3.20-3", "--expect-readline", "8.3.6-3",
        "--results-dir", str(args.results_dir.resolve()),
        "--boot-timeout", str(args.boot_timeout),
        "--shutdown-timeout", str(args.shutdown_timeout),
        "--max-shutdown", str(args.max_shutdown),
        "--command-timeout", str(args.command_timeout),
        "--force",
    ]

    boot1_cmd = common + [
        "--root-password-hash-file", str(args.root_password_hash_file.resolve()),
        "--expect-empty-state",
        "--persistence-marker-etc", args.marker_etc,
        "--persistence-marker-var", args.marker_var,
        "--persistence-marker-home", args.marker_home,
        "--persistence-comment-prefix", args.comment_prefix,
        "--persistence-create", str(args.state.resolve()),
        "--run-id", "boot1",
    ]
    boot1_rc = run(boot1_cmd, args.results_dir / "boot1-console.log")
    boot1_summary_path = args.results_dir / "boot1" / "summary.json"
    if boot1_rc != 0 or not boot1_summary_path.is_file():
        print(f"error: boot1 failed rc={boot1_rc}", file=sys.stderr)
        return 1
    boot1 = json.loads(boot1_summary_path.read_text())
    if boot1.get("verdict") != "PASS":
        print(f"error: boot1 verdict {boot1.get('verdict')}", file=sys.stderr)
        return 1
    state = json.loads(args.state.read_text())
    for key in ("boot_id", "machine_id", "root_hash_sha256", "markers",
                "login_defs_sha256", "login_defs_comment"):
        if key not in state:
            print(f"error: state missing {key}", file=sys.stderr)
            return 1

    boot2_cmd = common + [
        # No --root-password-hash-file: no credential is injected on reboot.
        "--persistence-check", str(args.state.resolve()),
        "--expected-root-hash-sha256", state["root_hash_sha256"],
        "--previous-boot-id", state["boot_id"],
        "--expected-machine-id", state["machine_id"],
        "--run-id", "boot2",
    ]
    boot2_rc = run(boot2_cmd, args.results_dir / "boot2-console.log")
    boot2_summary_path = args.results_dir / "boot2" / "summary.json"
    if boot2_rc != 0 or not boot2_summary_path.is_file():
        print(f"error: boot2 failed rc={boot2_rc}", file=sys.stderr)
        return 1
    boot2 = json.loads(boot2_summary_path.read_text())
    if boot2.get("verdict") != "PASS":
        print(f"error: boot2 verdict {boot2.get('verdict')}", file=sys.stderr)
        return 1

    boot1_id = check_detail(boot1, "boot.id")
    boot2_id = check_detail(boot2, "boot.id")
    summary = {
        "tool": "ladentra-persistence",
        "started": started,
        "image": str(args.image),
        "image_sha256_before": image_sha_before,
        "image_sha256_after": sha256_file(args.image),
        "overlay": str(args.overlay),
        "ovmf_vars": str(args.ovmf_vars),
        "state": str(args.state),
        "boot1": {"verdict": boot1.get("verdict"), "boot_id": boot1_id,
                  "summary": str(boot1_summary_path)},
        "boot2": {"verdict": boot2.get("verdict"), "boot_id": boot2_id,
                  "summary": str(boot2_summary_path),
                  "credential_injected": boot2.get("credential_injected")},
        "boot_id_changed": bool(boot1_id and boot2_id and boot1_id != boot2_id),
        "machine_id_stable": check_detail(boot2, "persistence.machine-id-stable"),
        "verdict": "PASS" if (boot1.get("verdict") == "PASS"
                              and boot2.get("verdict") == "PASS"
                              and boot1_id and boot2_id and boot1_id != boot2_id
                              and boot2.get("credential_injected") is False)
                   else "FAIL",
    }
    (args.results_dir / "persistence-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
