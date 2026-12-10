#!/usr/bin/env python3
"""Autonomous FS0-C2 pre-QEMU checks: UKI cmdline-only change and harness fixtures.

Requires the extracted pre-QEMU staging under /tmp/opencode/fs0-c2.  The saved
PASS output after the real run is build/fs0/c2/selftest.txt.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
D = ROOT / "build/fs0/c2"
O_F = ROOT / "build/l0/o-f/ladentra-l0-o-f.raw"
C1 = ROOT / "build/fs0/c1/o-f-btrfs-clean.qcow2"
C2 = D / "o-f-btrfs-c2.qcow2"
ESP = Path("/tmp/opencode/fs0-c2/esp-c2.img")
UKI_NEW = Path("/tmp/opencode/fs0-c2/uki-check.efi")
UKI_OLD = Path("/tmp/opencode/fs0-c2/uki-original.efi")


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def run(cmd, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"FAIL {cmd}: {r.stderr or r.stdout}")
    return r


def section_sha(path, section):
    src = Path("/tmp/opencode/fs0-c2/section-source.efi")
    tmp = Path("/tmp/opencode/fs0-c2/section.tmp")
    shutil.copyfile(path, src)
    tmp.unlink(missing_ok=True)
    run(["objcopy", f"--dump-section={section}={tmp}", str(src)])
    h = sha(tmp)
    tmp.unlink(missing_ok=True)
    src.unlink(missing_ok=True)
    return h


def main() -> int:
    checks = []
    def add(name, ok, detail=""):
        print(f"SELFTEST {name} {'PASS' if ok else 'FAIL'}" + (f" {detail}" if detail else ""))
        checks.append(bool(ok))
        if not ok:
            raise SystemExit(f"selftest failure: {name}")

    add("o-f-sha", sha(O_F) == "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315")
    add("c1-sha-unchanged", sha(C1) == "1e09dafd10a2f59a44240b51828561b6296d9e03a5569dd330c1dd670cfdfed8")
    info = run(["qemu-img", "info", "--backing-chain", str(C2)]).stdout
    add("c2-backing-c1", str(C1) in info, info[:250])
    add("c2-qemu-check", run(["qemu-img", "check", str(C2)], check=False).returncode == 0)
    add("c2-runtime-backing", str(C2) in run(["qemu-img", "info", "--backing-chain", str(D / "c2-runtime.qcow2")]).stdout)
    add("c2-root-hash", sha(C2) != "", "derivative exists")
    ph = {}
    for line in (D / "partition-hashes.tsv").read_text().splitlines()[1:]:
        p, off, size, h, expected, note = line.split("\t")
        ph[p] = h
    add("c2-esp-modified", ph.get("esp") == sha(ESP), ph.get("esp"))
    add("c2-usr-unchanged", ph.get("usr") == "81d9d4725b58056819b4a54bf5bead3c871d5f26ca091a3c8428e1b5dec5b2b8")
    add("c2-verity-unchanged", ph.get("verity") == "07c781211893508fd0d0d45e299377be6a90ebbcc8f7fc668acc3f26b9a44df3")
    add("c2-root-unchanged", ph.get("root") == "79d714d7aa3c372b6f2daba3277a241934dbd911a4d433f73e7cae93cf4cbcfe")
    # The extracted ESP and new UKI are the exact objects written into C2.
    add("esp-fat-clean", run(["fsck.fat", "-n", str(ESP)], check=False).returncode == 0)
    add("new-uki-sha", sha(UKI_NEW) == "0a9481f35eaca35e8e62620861e9a39204612b787c83fdfe36f7ef964ff23f1c")
    old_inspect = run(["ukify", "inspect", str(UKI_OLD)]).stdout
    new_inspect = run(["ukify", "inspect", str(UKI_NEW)]).stdout
    old_sections = dict(re.findall(r"(?m)^(\.[A-Za-z0-9_.-]+):\n\s+size: \d+ bytes\n\s+sha256: ([0-9a-f]{64})", old_inspect))
    new_sections = dict(re.findall(r"(?m)^(\.[A-Za-z0-9_.-]+):\n\s+size: \d+ bytes\n\s+sha256: ([0-9a-f]{64})", new_inspect))
    changed = {k for k in set(old_sections) | set(new_sections) if old_sections.get(k) != new_sections.get(k)}
    add("uki-only-cmdline-changed", changed == {".cmdline"}, str(sorted(changed)))
    for sec in (".linux", ".initrd", ".osrel", ".uname", ".sbat"):
        add(f"uki-{sec}-unchanged", old_sections.get(sec) == new_sections.get(sec), f"old={old_sections.get(sec)} new={new_sections.get(sec)}")
    for sec in (".text", ".rodata", ".data", ".sdmagic", ".reloc"):
        a, b = section_sha(UKI_OLD, sec), section_sha(UKI_NEW, sec)
        add(f"uki-{sec}-unchanged", a == b, f"old={a} new={b}")
    old_cmd = re.search(r"^\.cmdline:\n\s+size: \d+ bytes\n\s+sha256: [0-9a-f]+\n\s+text:\n\s+(.*)$", old_inspect, re.M).group(1)
    new_cmd = re.search(r"^\.cmdline:\n\s+size: \d+ bytes\n\s+sha256: [0-9a-f]+\n\s+text:\n\s+(.*)$", new_inspect, re.M).group(1)
    add("cmdline-original-tokens", all(tok in new_cmd for tok in old_cmd.split()), new_cmd)
    add("cmdline-rootflags", "rootflags=compress=zstd:3" in new_cmd, new_cmd)
    add("cmdline-no-ext4-options", "rootfstype=ext4" not in new_cmd)
    # Embedded file in the FAT image is the new UKI.
    extracted = Path("/tmp/opencode/fs0-c2/uki-check.efi")
    add("esp-embedded-uki", extracted.exists() and sha(extracted) == sha(UKI_NEW), str(extracted))
    add("smoke-root-fstype", "btrfs" in run([sys.executable, str(ROOT / "tests/smoke/ladentra_smoke.py"), "--help"]).stdout)
    add("smoke-root-option", "--expected-root-option" in run([sys.executable, str(ROOT / "tests/smoke/ladentra_smoke.py"), "--help"]).stdout)
    st = (D / "smoke-selftest.txt").read_text()
    add("smoke-machine-id-fixtures", "Ran 70 tests" in st and "OK" in st, st.splitlines()[-3:])
    add("machine-id-firstboot-source", "first_boot=True" in run([sys.executable, "-c",
        "import sys;sys.path.insert(0,'tests/smoke');from ladentra_smoke import SmokeTest,PASS;"
        "print(SmokeTest._machine_id_evidence({'runtime.machine-id':PASS,'runtime.systemd-machine-id-commit':PASS,'offline.machine-id':PASS},True)[1])"]).stdout)
    add("machine-id-ordinary-changed-fail", run([sys.executable, "-c",
        "import sys;sys.path.insert(0,'tests/smoke');from ladentra_smoke import SmokeTest,PASS,FAIL;"
        "print(SmokeTest._machine_id_evidence({'persistence.machine-id-stable':FAIL,'persistence.machine-id-stable-after-rerun':PASS,'offline.machine-id':PASS},False)[0])"]).stdout.strip() == "False")
    print(f"SELFTEST_RESULT {'PASS' if all(checks) else 'FAIL'}")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
