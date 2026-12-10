#!/usr/bin/env python3
"""Offline inspection of an interrupted Ladentra overlay.

The overlay is read-only for this tool: qemu-img converts it to a temporary
sparse RAW, the root partition is extracted to a temporary image, and ext4
journal replay (if any) is performed only on that temporary derivative.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FACTORY_PATHS = [
    *(f"/etc/pam.d/{name}" for name in (
        "chfn", "chpasswd", "chsh", "login", "newusers", "other", "passwd",
        "remote", "runuser", "runuser-l", "su", "su-l", "system-auth",
        "system-local-login", "system-login", "system-remote-login",
        "system-services", "vlock")),
    *(f"/etc/security/{name}" for name in (
        "access.conf", "faillock.conf", "group.conf", "limits.conf",
        "namespace.conf", "namespace.init", "pam_env.conf", "pwhistory.conf",
        "time.conf")),
    "/etc/skel/.bash_logout", "/etc/skel/.bash_profile", "/etc/skel/.bashrc",
    "/etc/profile.d/locale.sh",
    "/etc/login.defs", "/etc/inputrc", "/etc/bash.bashrc",
    "/etc/bash.bash_logout", "/etc/profile", "/etc/environment",
    "/etc/nsswitch.conf", "/etc/shells", "/etc/securetty", "/etc/issue",
    "/etc/ld.so.conf", "/etc/host.conf", "/etc/hosts", "/etc/fstab",
    "/etc/crypttab", "/etc/arch-release", "/etc/subuid", "/etc/subgid",
    "/etc/passwd", "/etc/group", "/etc/shadow", "/etc/gshadow",
    "/etc/locale.conf", "/etc/vconsole.conf",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def debugfs_cat(img: Path, path: str) -> str:
    proc = subprocess.run(["debugfs", "-R", f"cat {path}", str(img)],
                          capture_output=True, text=True)
    return proc.stdout


def debugfs_ls(img: Path, path: str) -> str:
    proc = subprocess.run(["debugfs", "-R", f"ls -l {path}", str(img)],
                          capture_output=True, text=True)
    return proc.stdout


def debugfs_exists(img: Path, path: str) -> bool:
    proc = subprocess.run(["debugfs", "-R", f"stat {path}", str(img)],
                          capture_output=True, text=True)
    return "Inode:" in proc.stdout


def walk_symlinks(img: Path, path: str, depth: int = 0) -> int:
    if depth > 4:
        return 0
    count = 0
    for line in debugfs_ls(img, path).splitlines():
        m = re.match(r"^\s*\d+\s+(\d+)\s+\(\d+\)\s+\d+\s+\d+\s+\d+\s+\S+\s+\S+\s+(.+)$", line)
        if not m:
            continue
        mode = m.group(1)
        name = m.group(2).strip()
        if name in (".", ".."):
            continue
        full = f"{path.rstrip('/')}/{name}"
        if mode.startswith("120"):
            count += 1
        elif mode.startswith("40"):
            count += walk_symlinks(img, full, depth + 1)
    return count


def root_partition(image: Path) -> tuple[int, int]:
    sf = subprocess.run(["sfdisk", "-d", str(image)], check=True,
                        capture_output=True, text=True).stdout
    for line in sf.splitlines():
        m = re.search(r"start=\s*(\d+),\s*size=\s*(\d+)", line)
        if not m:
            continue
        if ("4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709" in line.upper()
                or re.search(r'name="(?:.*[-_])?root(?:[-_].*)?"', line)):
            return int(m.group(1)), int(m.group(2))
    raise SystemExit("root partition not found")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Inspect interrupted overlay state")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--overlay", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--run-id", required=True)
    args = ap.parse_args(argv)

    result = {
        "tool": "ladentra-overlay-state",
        "run_id": args.run_id,
        "image": str(args.image),
        "image_sha256": sha256_file(args.image),
        "overlay": str(args.overlay),
        "overlay_size_bytes": args.overlay.stat().st_size,
    }
    with tempfile.TemporaryDirectory(prefix="ladentra-oeb-state-") as td:
        tmp = Path(td)
        disk = tmp / "disk.raw"
        root = tmp / "root.img"
        subprocess.run(["qemu-img", "convert", "-O", "raw", "-S", "4k",
                        str(args.overlay), str(disk)],
                       check=True, capture_output=True, text=True)
        start, size = root_partition(args.image)
        with disk.open("rb") as src, root.open("wb") as dst:
            src.seek(start * 512)
            remaining = size * 512
            while remaining:
                chunk = src.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                dst.write(chunk)
                remaining -= len(chunk)
        # Journal replay only on the temporary derivative.
        fsck = subprocess.run(["e2fsck", "-fy", str(root)],
                              capture_output=True, text=True)
        result["e2fsck_rc"] = fsck.returncode
        result["e2fsck_output"] = (fsck.stdout + fsck.stderr)[-4000:]

        machine_id = debugfs_cat(root, "/etc/machine-id").strip()
        result["machine_id_raw"] = machine_id
        result["machine_id_committed"] = bool(
            re.fullmatch(r"[0-9a-f]{32}", machine_id)) and machine_id != "uninitialized"

        passwd = debugfs_cat(root, "/etc/passwd")
        group = debugfs_cat(root, "/etc/group")
        shadow = debugfs_cat(root, "/etc/shadow")
        result["passwd_lines"] = len(passwd.splitlines())
        result["group_lines"] = len(group.splitlines())
        result["passwd_sha256"] = hashlib.sha256(passwd.encode()).hexdigest()
        result["group_sha256"] = hashlib.sha256(group.encode()).hexdigest()
        result["root_passwd"] = next((l for l in passwd.splitlines()
                                      if l.startswith("root:")), "")
        result["root_group"] = next((l for l in group.splitlines()
                                     if l.startswith("root:")), "")
        sample_users = ("root", "bin", "daemon", "mail", "ftp", "http", "nobody")
        sample_groups = ("root", "wheel", "utmp", "tty", "users", "systemd-journal")
        result["passwd_sample"] = [l for l in passwd.splitlines()
                                   if l.split(":", 1)[0] in sample_users]
        result["group_sample"] = [l for l in group.splitlines()
                                  if l.split(":", 1)[0] in sample_groups]
        root_shadow = next((l for l in shadow.splitlines()
                            if l.startswith("root:")), "")
        field = root_shadow.split(":", 2)[1] if root_shadow.count(":") >= 1 else ""
        if not root_shadow:
            kind = "missing"
        elif field.startswith("$"):
            kind = "hash"
        elif field.startswith("!unprovisioned"):
            kind = "unprovisioned"
        elif field.startswith(("!", "*")):
            kind = "locked"
        elif field == "":
            kind = "empty"
        else:
            kind = "other"
        result["root_shadow_kind"] = kind
        result["root_shadow_sha256"] = hashlib.sha256(field.encode()).hexdigest()

        result["pam_files"] = len([l for l in debugfs_ls(root, "/etc/pam.d").splitlines()
                                   if re.search(r"\b(?:login|system-auth|other|passwd|su|chfn|chsh|remote|runuser|vlock)\b", l)])
        result["security_files"] = len([l for l in debugfs_ls(root, "/etc/security").splitlines()
                                        if re.search(r"\.conf\b|namespace\.init", l)])
        present = [p for p in FACTORY_PATHS if debugfs_exists(root, p)]
        result["factory_files_present"] = len(present)
        result["factory_files_expected"] = len(FACTORY_PATHS)
        result["factory_files_missing"] = [p for p in FACTORY_PATHS if p not in present]
        result["ld_so_cache_present"] = debugfs_exists(root, "/etc/ld.so.cache")
        result["getty_tty1_symlink"] = debugfs_exists(
            root, "/etc/systemd/system/getty.target.wants/getty@tty1.service")
        result["preset_symlink_count"] = walk_symlinks(root, "/etc/systemd/system")
        result["journal_entries"] = debugfs_ls(root, "/var/log/journal").splitlines()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
