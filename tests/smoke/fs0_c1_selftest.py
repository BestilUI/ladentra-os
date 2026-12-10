#!/usr/bin/env python3
"""Autonomous FS0-C1 pre-QEMU checks: Btrfs derivative and smoke adaptation."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
D = ROOT / "build/fs0/c1"
O_F = ROOT / "build/l0/o-f/ladentra-l0-o-f.raw"


def run(cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"FAIL {cmd}: {r.stderr or r.stdout}")
    return r


def main() -> int:
    checks = []
    def add(name, ok, detail=""):
        print(f"SELFTEST {name} {'PASS' if ok else 'FAIL'}" + (f" {detail}" if detail else ""))
        checks.append(bool(ok))
        if not ok:
            raise SystemExit(f"selftest failure: {name}")
    add("o-f-sha", hashlib.sha256(O_F.read_bytes()).hexdigest() ==
        "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315")
    sf = run(["sfdisk", "-d", str(O_F)]).stdout
    rootline = next(l for l in sf.splitlines() if "4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709" in l.upper())
    add("root-partition-size", "size=     2097152" in rootline or "size=2097152" in rootline, rootline)
    f = run(["file", str(D / "btrfs-root.img")]).stdout
    add("btrfs-file", "BTRFS Filesystem" in f and "ladentra-root" in f, f.strip())
    bl = run(["blkid", "-p", str(D / "btrfs-root.img")]).stdout
    add("btrfs-blkid", 'TYPE="btrfs"' in bl, bl.strip())
    raw = (D / "btrfs-root.img").read_bytes()
    add("no-ext4-magic", raw[1080:1082] != b"\x53\xef", raw[1080:1082].hex())
    add("btrfs-magic", raw[65600:65608] == b"_BHRfS_M", raw[65600:65608].hex())
    ck = run(["btrfs", "check", "--readonly", str(D / "btrfs-root.img")], check=False)
    add("btrfs-check", ck.returncode == 0, ck.stdout.splitlines()[-12:])
    diff = run(["diff", "-u", str(D / "ext4-skeleton-manifest.txt"),
                str(D / "btrfs-skeleton-manifest.txt")], check=False)
    add("skeleton-equivalence", diff.returncode == 0, diff.stdout[:300])
    hashes = {}
    for line in (D / "partition-hashes.tsv").read_text().splitlines()[1:]:
        p, off, size, before, after, match = line.split("\t")
        hashes[p] = (before, after, match == "True")
    add("esp-unchanged", hashes["esp"][2])
    add("usr-unchanged", hashes["usr"][2])
    add("verity-unchanged", hashes["verity"][2])
    add("root-replaced", not hashes["root"][2])
    add("root-matches-btrfs", hashes["root"][1] == hashes["btrfs-image"][0] == hashes["btrfs-image"][1])
    for name, parent in (("o-f-btrfs-clean.qcow2", "ladentra-l0-o-f.raw"),
                         ("btrfs-runtime.qcow2", "o-f-btrfs-clean.qcow2"),
                         ("ext4-runtime.qcow2", "ladentra-l0-o-f.raw")):
        info = run(["qemu-img", "info", "--backing-chain", str(D / name)]).stdout
        add(f"backing-{name}", parent in info, info[:200])
        add(f"qemu-img-check-{name}", run(["qemu-img", "check", str(D / name)], check=False).returncode == 0)
    add("smoke-root-fstype-btrfs", "btrfs" in run([sys.executable, str(ROOT / "tests/smoke/ladentra_smoke.py"), "--help"]).stdout)
    # Root skeleton must be uninitialized.
    sk = D / "btrfs-skeleton-manifest.txt"
    text = sk.read_text()
    add("no-machine-id", "machine-id" not in text)
    add("no-shadow", "shadow" not in text)
    add("etc-empty", "./etc -> " in text and text.count("./etc") == 1)
    add("var-minimal", "./var -> " in text and "./var/log -> " in text and "./var/log/journal -> " in text)
    for link in ("bin -> usr/bin", "lib -> usr/lib", "lib64 -> usr/lib64", "sbin -> usr/bin"):
        add(f"merged-usr-{link.split()[0]}", link in text)
    print(f"SELFTEST_RESULT {'PASS' if all(checks) else 'FAIL'}")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
