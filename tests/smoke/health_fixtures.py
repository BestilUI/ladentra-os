#!/usr/bin/env python3
"""Autonomous fail-closed fixtures for the Ladentra boot health gate.

Each fixture runs the real health script in a private mount namespace with
fake /proc, /sys, /etc, /var and mocked bootctl/findmnt/dmsetup/systemctl/
journalctl.  No VM and no host mutation outside the namespace are used.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HEALTH = ROOT / "os/image/l0-o-f/mkosi.extra/usr/lib/ladentra/boot-health"
USRHASH = "a" * 64
WRONG_HASH = "f" * 64
BOOTCOUNT_PATH = r"\EFI\Linux\ladentra-7.3.7-arch1-1+2-1.efi"
MACHINE_ID = "a417927efdb742f49222f7c6516f0010"

MOCKS = {
    "bootctl": """#!/bin/sh
printf 'Current Entry: %s\\n' "${FIX_BOOTCTL:-}"
exit 0
""",
    "findmnt": """#!/bin/sh
for last; do :; done
case "$last" in
  /usr) printf '%s\\n' "${FIX_USR_LINE:-}";;
  /) printf '%s\\n' "${FIX_ROOT_OPTS:-}";;
  *) exit 1;;
esac
""",
    "dmsetup": """#!/bin/sh
case "$1" in
  table) printf '%s\\n' "${FIX_TABLE:-}";;
  status) printf '%s\\n' "${FIX_STATUS:-}";;
  *) exit 1;;
esac
""",
    "systemctl": """#!/bin/sh
if [ "${1:-}" = "--failed" ]; then
  printf '%s\\n' "${FIX_FAILED:-}"
  exit 0
fi
if [ "${1:-}" = "is-active" ]; then
  unit=""
  for a in "$@"; do
    case "$a" in --quiet|is-active) ;; *) unit="$a";; esac
  done
  case " ${FIX_ACTIVE_UNITS:-} " in
    *" $unit "*) exit 0;;
    *) exit 1;;
  esac
fi
exit 1
""",
    "journalctl": """#!/bin/sh
exit 0
""",
    "mktemp": """#!/bin/sh
if [ "${FIX_MKTEMP_FAIL:-0}" = "1" ]; then
  exit 1
fi
exec /usr/bin/mktemp "$@"
""",
}


def write(path: Path, text: str, mode: int = 0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def make_fixture(base: Path, name: str, health: Path, env_extra: dict,
                 var_mode: str = "dir", with_machine_id: bool = True):
    fix = base / name
    for d in ("proc/1", "sys/firmware/efi/efivars", "usr/lib", "etc", "var", "bin"):
        (fix / d).mkdir(parents=True, exist_ok=True)
    write(fix / "proc/1/comm", "systemd\n")
    write(fix / "proc/cmdline", env_extra.get(
        "FIX_CMDLINE",
        f"usrhash={USRHASH} console=ttyS0 rw root=gpt-auto mount.usr=dissect mount.usrflags=ro\n"))
    write(fix / "usr/lib/os-release",
          'NAME="Ladentra OS"\nID=ladentra\nIMAGE_ID="ladentra"\n')
    if with_machine_id:
        write(fix / "etc/machine-id", MACHINE_ID + "\n")
    var = fix / "var"
    if var_mode == "file":
        if var.is_dir():
            shutil.rmtree(var)
        write(var, "not-a-directory\n")
    else:
        var.mkdir(exist_ok=True)
    efi = fix / "sys/firmware/efi/efivars/LoaderBootCountPath-4a67b082-0a4c-41cf-b6c7-440b29bb8c4f"
    efi.write_bytes(b"\x06\x00\x00\x00" + BOOTCOUNT_PATH.encode("utf-16le") + b"\x00\x00")
    for name_, text in MOCKS.items():
        write(fix / "bin" / name_, text, 0o755)

    env = os.environ.copy()
    env.update({
        "FIX_ROOT": str(fix),
        "HEALTH": str(health),
        "FIX_BOOTCTL": "ladentra-7.3.7-arch1-1+2-1.efi",
        "FIX_USR_LINE": "/dev/mapper/usr erofs ro,relatime",
        "FIX_ROOT_OPTS": "rw,relatime",
        "FIX_TABLE": f"0 100 verity 1 254:2 254:3 4096 4096 100 1 sha256 {USRHASH} salt",
        "FIX_STATUS": "0 100 verity V -",
        "FIX_ACTIVE_UNITS": (
            "systemd-journald.service dbus-broker.service dbus.socket "
            "systemd-logind.service serial-getty@ttyS0.service getty@tty1.service"),
        "FIX_FAILED": "",
    })
    env.update(env_extra)
    script = f"""
set -e
mount --bind "$FIX_ROOT/sys" /sys
mount --bind "$FIX_ROOT/etc" /etc
mount --bind "$FIX_ROOT/usr/lib/os-release" /usr/lib/os-release
mount --bind "$FIX_ROOT/var" /var
mount --bind "$FIX_ROOT/proc" /proc
export PATH="$FIX_ROOT/bin:$PATH"
exec /bin/sh "$HEALTH"
"""
    proc = subprocess.run(["unshare", "-r", "-m", "/bin/sh", "-c", script],
                          env=env, capture_output=True, text=True, timeout=60)
    return proc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--health", type=Path, default=DEFAULT_HEALTH)
    ap.add_argument("--output", type=Path,
                    default=ROOT / "build/l0/o-f/fixtures/health-fixtures.json")
    args = ap.parse_args(argv)
    if not args.health.is_file():
        print(f"error: health script not found: {args.health}", file=sys.stderr)
        return 1

    fixtures = {
        "healthy": ({}, "dir", True, 0, ""),
        "missing-usrhash": ({"FIX_CMDLINE": "rw root=gpt-auto mount.usr=dissect\n"},
                            "dir", True, 1, "usrhash"),
        "wrong-verity-mapping": ({"FIX_TABLE": f"0 100 verity 1 254:2 254:3 4096 4096 100 1 sha256 {WRONG_HASH} salt"},
                                 "dir", True, 1, "does not match usrhash"),
        "erofs-without-verity": ({"FIX_USR_LINE": "/dev/vda2 erofs ro,relatime"},
                                 "dir", True, 1, "unexpected /usr source"),
        "var-unwritable": ({"FIX_MKTEMP_FAIL": "1"}, "dir", True, 1, "cannot create /var"),
        "mandatory-service-down": ({"FIX_ACTIVE_UNITS": (
            "systemd-journald.service dbus-broker.service dbus.socket "
            "systemd-logind.service serial-getty@ttyS0.service")},
            "dir", True, 1, "getty@tty1.service"),
        "missing-machine-id": ({}, "dir", False, 1, "machine-id"),
        "incomplete-bootctl": ({"FIX_BOOTCTL": ""}, "dir", True, 1, "current entry"),
        "malformed-dmsetup": ({"FIX_TABLE": "garbage"}, "dir", True, 1, "not a verity"),
        "failed-units": ({"FIX_FAILED": "foo.service loaded failed failed Foo"}, "dir", True, 1, "failed units"),
    }

    results = []
    with tempfile.TemporaryDirectory(prefix="ladentra-health-fixtures-") as td:
        base = Path(td)
        for name, (extra, var_mode, with_mid, want_rc, want_text) in fixtures.items():
            proc = make_fixture(base, name, args.health, extra, var_mode, with_mid)
            text = proc.stdout + proc.stderr
            ok = proc.returncode == want_rc and (want_text == "" or want_text in text)
            results.append({
                "fixture": name,
                "expected_rc": want_rc,
                "actual_rc": proc.returncode,
                "expected_text": want_text,
                "text_present": want_text in text if want_text else True,
                "pass": ok,
                "output": text[-3000:],
            })
            print(f"{'PASS' if ok else 'FAIL'} {name} rc={proc.returncode} expected={want_rc}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=2) + "\n")
    return 0 if all(r["pass"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
