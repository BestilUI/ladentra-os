#!/usr/bin/env python3
"""LAD-FS0-D2-A runner: ext4 ENOSPC on the real writable Ladentra root.

Disposable overlay over the accepted O-F RAW in build/fs0/d2/a/. The
overlay is seeded with the verified D1 procedure (factory /etc + crypt
root password + machine-id + getty preset) applied to a NEW overlay;
no existing D1-D1 artifact is modified. Budget: 2 planned QEMU launches,
hard maximum 4 for the whole task. One VM at a time.
"""
from __future__ import annotations

import argparse
import csv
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

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "build/fs0/d2/a"
TMP = Path("/tmp/opencode/fs0-d2")
STATE = BASE / "state.json"
ATTEMPTS = BASE / "attempts.tsv"
O_F = ROOT / "build/l0/o-f/ladentra-l0-o-f.raw"
O_F_SHA = "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315"
USRHASH = "88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb"
ROOT_OFFSET = 2450522112
ROOT_SIZE = 1073741824
PASSWORD_FILE = ROOT / "build/private-runtime-test-wsl-r8b/secrets/root-password"
HASH_FILE = ROOT / "build/fs0/d1/private/root-password-hash"
FACTORY_CACHE = Path("/tmp/opencode/fs0-d1/factory-etc")
LAUNCH_LIMIT = 4
PLANNED_LAUNCHES = 2
DATA_LIMIT = 2 * (1 << 30)
C_HARD_STOP = 15 * (1 << 30)
C_MIN_FORECAST = 10 * (1 << 30)
VHDX_WARN = 65 * (1 << 30)
VHDX_STOP = 70 * (1 << 30)
FILL_SLACK = 256 << 20


def now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, check=True, timeout=300):
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode != 0:
        raise SmokeError(f"command failed ({cmd[0]}): {result.stderr.strip() or result.stdout.strip()}")
    return result


def du_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    out = run(["du", "-s", "-B1", str(path)], check=False).stdout.split()
    return int(out[0]) if out else 0


def df_c() -> int | None:
    try:
        line = run(["df", "-B1", "/mnt/c"], check=False).stdout.splitlines()[1]
        return int(line.split()[3])
    except Exception:
        return None


def vhdx_bytes() -> int | None:
    import glob
    found = []
    for pat in ("/mnt/c/Users/*/AppData/Local/wsl/*/*.vhdx",
                "/mnt/c/Users/*/AppData/Local/wsl/*.vhdx"):
        found.extend(Path(p) for p in glob.glob(pat))
    return max((p.stat().st_size for p in found), default=None)


def budget(phase: str, expected: int, note: str = "") -> dict:
    current = du_bytes(BASE) + du_bytes(TMP)
    projected = current + expected
    c_free = df_c()
    vhdx = vhdx_bytes()
    status = "PASS"
    if projected > DATA_LIMIT:
        status = "STOP:data-limit"
    elif c_free is not None and c_free - projected < C_MIN_FORECAST:
        status = "STOP:c-forecast"
    elif c_free is not None and c_free < C_HARD_STOP:
        status = "STOP:c-free"
    elif vhdx is not None and vhdx >= VHDX_STOP:
        status = "STOP:vhdx"
    if status == "PASS" and c_free is not None and c_free < 25 * (1 << 30):
        status = "WARN:c-free"
    if status == "PASS" and vhdx is not None and vhdx >= VHDX_WARN:
        status = "WARN:vhdx"
    row = {"timestamp_utc": now_utc(), "phase": phase,
           "current_allocated_bytes": current, "expected_addition_bytes": expected,
           "projected_peak_bytes": projected, "limit_bytes": DATA_LIMIT,
           "headroom_bytes": DATA_LIMIT - projected, "c_free_bytes": c_free,
           "vhdx_bytes": vhdx, "status": status, "note": note}
    path = BASE / "allocation-timeline.tsv"
    new = not path.exists()
    with path.open("a") as f:
        if new:
            f.write("timestamp_utc\tphase\tcurrent_allocated_bytes\texpected_addition_bytes\t"
                    "projected_peak_bytes\tlimit_bytes\theadroom_bytes\tc_free_bytes\tvhdx_bytes\tstatus\tnote\n")
        f.write("\t".join(str(row[k]) for k in (
            "timestamp_utc", "phase", "current_allocated_bytes", "expected_addition_bytes",
            "projected_peak_bytes", "limit_bytes", "headroom_bytes", "c_free_bytes",
            "vhdx_bytes", "status", "note")) + "\n")
    if status.startswith("STOP"):
        raise SmokeError(f"disk budget stop at {phase}: {status} ({row})")
    return row


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"launches": [], "created": now_utc()}


def save_state(state: dict) -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2) + "\n")


def write_attempts(state: dict) -> None:
    fields = ["n", "boot", "started_utc", "finished_utc", "verdict", "checks_pass",
              "checks_total", "qemu_pid", "shutdown_host_seconds", "note"]
    tmp = ATTEMPTS.with_suffix(".tsv.tmp")
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, delimiter="\t")
        w.writeheader()
        for i, l in enumerate(state.get("launches", []), 1):
            w.writerow({"n": i, "boot": l.get("boot"), "started_utc": l.get("started_utc"),
                        "finished_utc": l.get("finished_utc"), "verdict": l.get("status"),
                        "checks_pass": l.get("checks_pass"), "checks_total": l.get("checks_total"),
                        "qemu_pid": l.get("qemu_pid"),
                        "shutdown_host_seconds": l.get("shutdown_host_seconds"),
                        "note": l.get("note", "")})
    tmp.replace(ATTEMPTS)


def budget_decision(current: int, expected: int, c_free: int | None, vhdx: int | None,
                    limit: int = DATA_LIMIT) -> str:
    if current + expected > limit:
        return "STOP:data-limit"
    if c_free is not None and c_free < C_HARD_STOP:
        return "STOP:c-free"
    if vhdx is not None and vhdx >= VHDX_STOP:
        return "STOP:vhdx"
    return "PASS"


def fill_cap(avail_before: int, root_size: int = ROOT_SIZE, slack: int = FILL_SLACK) -> int:
    return min(avail_before + slack, root_size)


def parse_reserved_blocks(dumpe2fs_h: str) -> int | None:
    m = re.search(r"Reserved block count:\s+(\d+)", dumpe2fs_h)
    return int(m.group(1)) if m else None


def parse_block_size(dumpe2fs_h: str) -> int | None:
    m = re.search(r"Block size:\s+(\d+)", dumpe2fs_h)
    return int(m.group(1)) if m else None


def factory_etc() -> Path:
    cache = TMP / "factory-etc"
    if (FACTORY_CACHE / ".complete").exists():
        return FACTORY_CACHE
    if (cache / ".complete").exists():
        return cache
    run(["fsck.erofs", f"--offset={1074790400}", "--path=/share/factory/etc",
         f"--extract={cache}", "--no-preserve-owner", "--preserve-perms", str(O_F)],
        timeout=300)
    (cache / ".complete").write_text("factory etc extracted from EROFS /usr\n")
    return cache


def debugfs_seed_commands(factory: Path, machine_id: str) -> tuple[list[str], Path]:
    shadow_tmp = TMP / "seed-shadow"
    root_hash = HASH_FILE.read_text().strip()
    lines = []
    for line in (factory / "shadow").read_text().splitlines():
        if line.startswith("root:"):
            f = line.split(":")
            f[1] = root_hash
            line = ":".join(f)
        lines.append(line)
    shadow_tmp.write_text("\n".join(lines) + "\n")
    machine_tmp = TMP / "seed-machine-id"
    machine_tmp.write_text(machine_id + "\n")
    dirs, files = [], []
    for p in sorted(factory.rglob("*")):
        rel = p.relative_to(factory)
        (dirs if p.is_dir() else files).append((rel, p))
    cmds = []
    for rel, p in sorted(dirs, key=lambda x: (len(x[0].parts), str(x[0]))):
        mode = 0o040000 | (p.stat().st_mode & 0o7777)
        cmds += [f"mkdir /etc/{rel.as_posix()}", f"sif /etc/{rel.as_posix()} mode 0{mode:o}",
                 f"sif /etc/{rel.as_posix()} uid 0", f"sif /etc/{rel.as_posix()} gid 0"]
    for rel, p in sorted(files, key=lambda x: str(x[0])):
        if rel.as_posix() == ".complete":
            continue
        src = shadow_tmp if rel.as_posix() == "shadow" else p
        mode = 0o100000 | (p.stat().st_mode & 0o7777)
        cmds += [f"write {src} /etc/{rel.as_posix()}", f"sif /etc/{rel.as_posix()} mode 0{mode:o}",
                 f"sif /etc/{rel.as_posix()} uid 0", f"sif /etc/{rel.as_posix()} gid 0"]
    cmds += [f"write {machine_tmp} /etc/machine-id", "sif /etc/machine-id mode 0100444",
             "sif /etc/machine-id uid 0", "sif /etc/machine-id gid 0",
             "mkdir /etc/systemd", "mkdir /etc/systemd/system",
             "mkdir /etc/systemd/system/getty.target.wants",
             "sif /etc/systemd mode 040755", "sif /etc/systemd/system mode 040755",
             "symlink /etc/systemd/system/getty.target.wants/getty@tty1.service /usr/lib/systemd/system/getty@tty1.service",
             "sif /etc/systemd/system/getty.target.wants mode 040755",
             "sif /etc/systemd/system/getty.target.wants/getty@tty1.service mode 0120777",
             "sif /etc/systemd/system/getty.target.wants/getty@tty1.service uid 0",
             "sif /etc/systemd/system/getty.target.wants/getty@tty1.service gid 0"]
    return cmds, shadow_tmp


def seed_overlay(overlay: Path) -> dict:
    budget("seed-overlay", 64 << 20, "factory /etc + password hash + machine-id in NEW overlay")
    TMP.mkdir(parents=True, exist_ok=True)
    seed_dir = TMP / "seed-ext4"
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    seed_dir.mkdir(parents=True)
    root_img = seed_dir / "root.img"
    image_opts = (f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},"
                  f"file.driver=file,file.filename={O_F}")
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts", image_opts, str(root_img)], timeout=300)
    factory = factory_etc()
    machine_id = os.urandom(16).hex()
    cmds, _ = debugfs_seed_commands(factory, machine_id)
    cmd_file = seed_dir / "debugfs.cmds"
    cmd_file.write_text("\n".join(cmds) + "\n")
    run(["debugfs", "-w", "-f", str(cmd_file), str(root_img)], timeout=300)
    with root_img.open("rb") as f:
        fd = f.fileno()
        pos = extents = copied = 0
        chunk_path = seed_dir / "chunk.bin"
        while True:
            try:
                data = os.lseek(fd, pos, os.SEEK_DATA)
            except OSError:
                break
            hole = os.lseek(fd, data, os.SEEK_HOLE)
            length = hole - data
            f.seek(data)
            chunk_path.write_bytes(f.read(length))
            run(["qemu-io", "-f", "qcow2", "-c",
                 f"write -s {chunk_path} {ROOT_OFFSET + data} {length}", str(overlay)], timeout=120)
            extents += 1
            copied += length
            pos = hole
        chunk_path.unlink(missing_ok=True)
    verify = seed_dir / "verify.img"
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},file.driver=qcow2,"
         f"file.file.driver=file,file.file.filename={overlay}", str(verify)], timeout=300)
    if sha256_file(verify) != sha256_file(root_img):
        raise SmokeError("seeded overlay root verification failed")
    meta = {"machine_id": machine_id, "extents_copied": extents, "bytes_copied": copied,
            "root_sha256": sha256_file(root_img), "overlay_sha256": sha256_file(overlay),
            "overlay_allocated": overlay.stat().st_blocks * 512,
            "hash_file_sha256": sha256_file(HASH_FILE)}
    (BASE / "seed-ext4.json").write_text(json.dumps(meta, indent=2) + "\n")
    shutil.rmtree(seed_dir)
    budget("seeded-overlay", 0, "staging removed")
    return meta


def preflight() -> dict:
    BASE.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    facts = {"time_utc": now_utc()}
    actual = sha256_file(O_F)
    facts["o_f"] = {"path": str(O_F), "expected": O_F_SHA, "actual": actual, "ok": actual == O_F_SHA}
    if actual != O_F_SHA:
        raise SmokeError("O-F SHA-256 mismatch")
    for name, p in (("password_file", PASSWORD_FILE), ("hash_file", HASH_FILE)):
        facts[name] = {"path": str(p), "exists": p.is_file(),
                       "sha256": sha256_file(p) if p.is_file() else None}
        if not p.is_file():
            raise SmokeError(f"missing {name}: {p}")
    facts["qemu"] = run(["qemu-system-x86_64", "--version"], check=False).stdout.splitlines()[0]
    facts["ovmf_code"] = Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd").is_file()
    facts["ovmf_vars"] = Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd").is_file()
    if not facts["ovmf_code"] or not facts["ovmf_vars"]:
        raise SmokeError("OVMF files missing")
    facts["c_free_bytes"] = df_c()
    facts["vhdx_bytes"] = vhdx_bytes()
    facts["launch_budget"] = {"planned": PLANNED_LAUNCHES, "max_total": LAUNCH_LIMIT}
    facts["data_limit_bytes"] = DATA_LIMIT
    facts["guest_commands_expected"] = ["bash", "dd", "sync", "sha256sum", "stat", "df",
                                        "dumpe2fs", "tune2fs", "journalctl", "systemctl",
                                        "dmsetup", "findmnt", "blockdev", "awk", "grep", "id"]
    facts["factory_etc_cache_reused"] = (FACTORY_CACHE / ".complete").exists()
    (BASE / "preflight.json").write_text(json.dumps(facts, indent=2) + "\n")
    if not ATTEMPTS.exists():
        write_attempts(load_state())
    budget("preflight", 64 << 20, "D2-A preflight")
    return facts


def prepare() -> dict:
    BASE.mkdir(parents=True, exist_ok=True)
    facts = preflight()
    run_dir = BASE / "runs" / "ext4"
    run_dir.mkdir(parents=True, exist_ok=True)
    overlay = run_dir / "runtime.qcow2"
    vars_path = run_dir / "OVMF_VARS.fd"
    created = False
    if not overlay.exists():
        budget("overlay-create", 32 << 20, "empty runtime overlay over O-F RAW")
        run(["qemu-img", "create", "-f", "qcow2", "-F", "raw", "-b", str(O_F.resolve()), str(overlay)])
        created = True
    if created:
        seed_overlay(overlay)
    if not vars_path.exists():
        shutil.copyfile("/usr/share/edk2/x64/OVMF_VARS.4m.fd", vars_path)
    info = run(["qemu-img", "info", "--backing-chain", str(overlay)], check=False).stdout
    if str(O_F.resolve()) not in info:
        raise SmokeError("overlay backing chain does not contain O-F")
    if run(["qemu-img", "check", str(overlay)], check=False).returncode != 0:
        raise SmokeError("overlay qemu-img check failed")
    facts["overlay"] = {"path": str(overlay), "allocated": overlay.stat().st_blocks * 512,
                        "seeded_now": created}
    (BASE / "preflight.json").write_text(json.dumps(facts, indent=2) + "\n")
    return facts


def profile_overlay() -> Path:
    return BASE / "runs" / "ext4" / "runtime.qcow2"


def profile_vars() -> Path:
    return BASE / "runs" / "ext4" / "OVMF_VARS.fd"


class D2VM(VM):
    def __init__(self, args, run_dir: Path):
        super().__init__(args, run_dir, f"d2-ext4-boot{args.d2_boot}")

    def start(self):
        self.started_at = time.monotonic()
        cmd = [
            self.args.qemu_binary, "-name", f"ladentra-fs0-d2-ext4-b{self.args.d2_boot}",
            "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={self.args.ovmf_code}",
            "-drive", f"if=pflash,format=raw,file={self.vars}",
            "-drive", f"id=d2root,file={self.overlay},if=none,format=qcow2,cache=writeback",
            "-device", "virtio-blk-pci,drive=d2root,serial=FS0D2ROOT",
            "-nic", "none", "-display", "none",
            "-chardev", f"socket,id=d2-serial,path={self.serial_path},server=on,wait=off",
            "-serial", "chardev:d2-serial",
            "-qmp", f"unix:{self.qmp_path},server=on,wait=off",
        ]
        if self.args.root_password_hash_file:
            cmd += ["-fw_cfg",
                    "name=opt/io.systemd.credentials/passwd.hashed-password.root,"
                    f"file={self.args.root_password_hash_file}"]
        self.qemu_log = self.qemu_log_path.open("wb")
        self.proc = subprocess.Popen(cmd, stdout=self.qemu_log, stderr=subprocess.STDOUT)
        self.serial = self._connect(self.serial_path)
        self.qmp_sock = self._connect(self.qmp_path)
        self.qmp = QMP(self.qmp_sock)
        self.qmp.send({"execute": "qmp_capabilities", "id": "caps"})


def transfer_guest(vm: D2VM, data: bytes) -> None:
    import base64
    b64 = base64.b64encode(data).decode()
    rc, out = vm.command("rm -f /tmp/fs0-d2-guest.b64 /tmp/fs0-d2-guest.sh; echo CLEAN_OK", timeout=30)
    if rc != 0 or "CLEAN_OK" not in out:
        raise SmokeError("guest cleanup before transfer failed")
    for i in range(0, len(b64), 2048):
        rc, out = vm.command(f"printf '%s' '{b64[i:i+2048]}' >> /tmp/fs0-d2-guest.b64", timeout=30)
        if rc != 0:
            raise SmokeError(f"guest transfer chunk {i} failed")
    rc, out = vm.command(
        "base64 -d /tmp/fs0-d2-guest.b64 > /tmp/fs0-d2-guest.sh && "
        "chmod +x /tmp/fs0-d2-guest.sh && bash -n /tmp/fs0-d2-guest.sh && echo SCRIPT_OK", timeout=60)
    if rc != 0 or "SCRIPT_OK" not in out:
        raise SmokeError(f"guest script install failed: rc={rc} {out[-500:]}")


def parse_guest_results(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[0] == "D2":
            out[parts[1]] = parts[2]
    return out


def boot_summary(boot: int, results: dict, rc: int, boot_seconds: float,
                 login_seconds: float, shutdown_seconds: float, qmp_event, qemu_exit,
                 image_before: str, image_after: str) -> dict:
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": str(detail)})

    def passed(key):
        return results.get(key, "").startswith("PASS")

    add("guest.script", rc == 0, f"rc={rc}")
    add("guest.result", results.get("RESULT", "").startswith("PASS"), results.get("RESULT", "missing"))
    add("root.fstype", results.get("root.fstype") == "ext4", results.get("root.fstype"))
    add("root.capacity", results.get("root.capacity_ok") == "yes", results.get("root.capacity_ok"))
    add("root.rw", "rw" in results.get("root.options", ""), results.get("root.options"))
    add("system.failed", results.get("system.failed_units") == "0", results.get("system.failed_units"))
    add("system.health", results.get("system.health") in ("active/success", "inactive/success"),
        results.get("system.health"))
    add("system.usr-ro", results.get("system.usr_ro") == "yes", results.get("system.usr_ro"))
    add("system.usrhash", results.get("system.usrhash") == USRHASH, results.get("system.usrhash"))
    add("system.verity", USRHASH in results.get("system.verity", ""), "dm-verity usr")
    add("system.machine-id", bool(re.fullmatch(r"[0-9a-f]{32}", results.get("system.machine_id", ""))),
        results.get("system.machine_id"))
    add("image.sha256", image_before == image_after, f"{image_before}->{image_after}")
    add("qemu.exit", qemu_exit == 0, qemu_exit)
    add("qmp.shutdown", bool(qmp_event and qmp_event.get("data", {}).get("guest") is True),
        json.dumps(qmp_event))
    add("shutdown.within-30s", shutdown_seconds <= 30, f"{shutdown_seconds:.3f}")
    if boot == 1:
        add("enospc.confirmed", passed("enospc.confirmed"), results.get("enospc.confirmed"))
        add("fill.rc", results.get("fill.rc") == "10", results.get("fill.rc"))
        for key in ("recovery.filler_removed", "recovery.reserve_removed",
                    "recovery.space_restored", "recovery.avail_positive",
                    "recovery.probe_fsync", "data.intact_after_enospc",
                    "marker.etc", "marker.home", "marker.var"):
            add(key, passed(key), results.get(key))
    else:
        for key in ("boot2.machine_id", "boot2.accounts", "boot2.group", "boot2.root_shadow",
                    "boot2.root_identity", "boot2.filler_absent", "boot2.reserve_absent",
                    "boot2.probe", "boot2.data_intact", "boot2.avail_positive", "boot2.write",
                    "boot2.journal_previous", "boot2.journal_both_boots",
                    "marker.etc", "marker.home", "marker.var"):
            add(key, passed(key), results.get(key))
    verdict = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
    return {"profile": "ext4", "boot": boot, "verdict": verdict,
            "boot_seconds": boot_seconds, "login_seconds": login_seconds,
            "shutdown_host_seconds": shutdown_seconds, "qmp_shutdown": qmp_event,
            "qemu_exit": qemu_exit, "checks": checks, "results": results,
            "image_sha256_before": image_before, "image_sha256_after": image_after,
            "finished_utc": now_utc()}


def run_boot(boot: int, state: dict) -> dict:
    overlay = profile_overlay()
    vars_path = profile_vars()
    boot_dir = BASE / "runs" / "ext4" / f"boot{boot}"
    boot_dir.mkdir(parents=True, exist_ok=True)
    summary_path = boot_dir / "summary.json"
    if summary_path.exists():
        old = json.loads(summary_path.read_text())
        if old.get("verdict") == "PASS":
            print(f"CACHED PASS ext4 boot{boot} (no launch)", flush=True)
            return old
    if len(state["launches"]) >= LAUNCH_LIMIT:
        raise SmokeError(f"QEMU launch limit reached: {len(state['launches'])}/{LAUNCH_LIMIT}")
    n = len(state["launches"]) + 1
    budget(f"qemu-ext4-boot{boot}", 256 << 20, "guest writes incl. filler (overlay growth)")
    image_before = sha256_file(O_F)
    guest_script = (Path(__file__).resolve().parent / "fs0_d2_guest.sh").read_bytes()
    args = argparse.Namespace(
        image=O_F, overlay=overlay, ovmf_vars_state=vars_path,
        ovmf_vars=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
        ovmf_code=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"),
        root_password_hash_file=HASH_FILE if boot == 1 else None,
        qemu_binary="qemu-system-x86_64", qemu_img="qemu-img", d2_boot=boot)
    vm = D2VM(args, boot_dir)
    vm.stream.keep = 16_000_000
    launch = {"profile": "ext4", "boot": boot, "started_utc": now_utc(), "qemu_pid": None,
              "status": "started",
              "note": "planned" if n <= PLANNED_LAUNCHES else "extra-justified-fix"}
    state["launches"].append(launch)
    save_state(state)
    write_attempts(state)  # attempt row exists BEFORE the launch
    print(f"RUN d2 #{n}/4 ext4 boot{boot} (attempts.tsv updated pre-launch)", flush=True)
    summary = None
    password = PASSWORD_FILE.read_text().strip()
    try:
        vm.prepare()
        vm.start()
        launch["qemu_pid"] = vm.proc.pid
        save_state(state)
        write_attempts(state)
        if not vm.wait(r"login:\s*$", 120, description="login prompt"):
            raise SmokeError("login prompt not reached")
        boot_seconds = vm.elapsed()
        login_seconds = vm.login(password, 120)
        transfer_guest(vm, guest_script)
        rc, out = vm.command(f"/tmp/fs0-d2-guest.sh ext4 boot{boot}", timeout=1200)
        (boot_dir / "guest-results.txt").write_text(out)
        results = parse_guest_results(out)
        vm.command("sync", 60)
        shutdown_seconds = vm.shutdown_and_wait("systemctl poweroff", 60)
        qmp_event = vm.shutdown_event()
        qemu_exit = vm.qemu_exit
        image_after = sha256_file(O_F)
        summary = boot_summary(boot, results, rc, boot_seconds, login_seconds,
                               shutdown_seconds, qmp_event, qemu_exit, image_before, image_after)
        summary["overlay"] = str(overlay)
        summary["overlay_allocated_bytes"] = overlay.stat().st_blocks * 512
        summary["overlay_size_bytes"] = overlay.stat().st_size
        (boot_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        launch["status"] = summary["verdict"]
        launch["finished_utc"] = now_utc()
        launch["shutdown_host_seconds"] = shutdown_seconds
        launch["checks_pass"] = sum(1 for c in summary["checks"] if c["status"] == "PASS")
        launch["checks_total"] = len(summary["checks"])
        save_state(state)
        write_attempts(state)
        if summary["verdict"] != "PASS":
            failed = [c for c in summary["checks"] if c["status"] == "FAIL"]
            raise SmokeError(f"ext4 boot{boot} FAIL: {failed}")
        return summary
    except Exception:
        if summary is None:
            launch["status"] = "FAIL"
            launch["finished_utc"] = now_utc()
            save_state(state)
            write_attempts(state)
        try:
            vm.save_logs(password)
        except Exception:
            pass
        raise
    finally:
        vm.close()
        budget(f"qemu-ext4-boot{boot}-done", 0, "overlay retained")


def offline_checks() -> dict:
    summary = json.loads((BASE / "runs/ext4/boot2/summary.json").read_text())
    if summary.get("verdict") != "PASS":
        raise SmokeError("boot2 is not PASS; refusing offline final checks")
    boot_dir = BASE / "runs/ext4/boot2"
    budget("offline-extract", 80 << 20, "root partition window and journal only")
    TMP.mkdir(parents=True, exist_ok=True)
    root_img = TMP / "offline-root.img"
    root_img.unlink(missing_ok=True)
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},"
         f"file.driver=qcow2,file.file.driver=file,file.file.filename={profile_overlay()}",
         str(root_img)], timeout=300)
    info = {"root_image_bytes": root_img.stat().st_size,
            "root_image_allocated": root_img.stat().st_blocks * 512}
    # Journal extract (ext4 via debugfs, read-only).
    machine_id = summary["results"].get("system.machine_id", "")
    journal_path = boot_dir / "journal-extract"
    if journal_path.exists():
        shutil.rmtree(journal_path)
    journal_path.mkdir(parents=True)
    ls = run(["debugfs", "-R", "ls -l /var/log/journal", str(root_img)], check=False).stdout
    info["debugfs_journal_listing"] = ls
    candidates = re.findall(r"\b([0-9a-f]{32})\b", ls)
    jid = machine_id if machine_id in candidates else (candidates[0] if candidates else machine_id)
    dest = journal_path / "system.journal"
    dump = run(["debugfs", "-R", f"dump /var/log/journal/{jid}/system.journal {dest}", str(root_img)], check=False)
    info["debugfs_dump"] = dump.stdout + dump.stderr
    if not dest.exists():
        raise SmokeError(f"journal dump failed: {info['debugfs_dump']}")
    listing = run(["journalctl", "--file", str(dest), "--list-boots", "--no-pager"], check=False)
    (boot_dir / "journal-list-boots.txt").write_text(listing.stdout + listing.stderr)
    full = run(["journalctl", "--file", str(dest), "-o", "short-unix", "--no-pager"], check=False)
    (boot_dir / "journal-all.txt").write_text(full.stdout + full.stderr)
    boots = []
    for line in listing.stdout.splitlines():
        m = re.match(r"\s*(-?\d+)\s+([0-9a-f]{32})\s+", line)
        if m:
            boots.append({"idx": int(m.group(1)), "boot_id": m.group(2), "line": line})
    shutdowns, pending = [], None
    for line in full.stdout.splitlines():
        if "poweroff requested" in line:
            try:
                pending = {"requested": float(line.split()[0])}
            except (ValueError, IndexError):
                pending = None
        elif "Reached target Shutdown" in line and pending is not None:
            try:
                pending["reached"] = float(line.split()[0])
            except (ValueError, IndexError):
                pending = None
        elif "Journal stopped" in line and pending is not None and "reached" in pending:
            pending["stopped"] = float(line.split()[0])
            pending["poweroff_interval_seconds"] = round(pending["stopped"] - pending["reached"], 6)
            shutdowns.append(pending)
            pending = None
    info["boots"] = boots
    info["shutdowns"] = shutdowns
    # Targeted offline checks: e2fsck -n (never repair) + reserved blocks.
    fsck = run(["e2fsck", "-fn", str(root_img)], check=False, timeout=300)
    (boot_dir / "offline-e2fsck-n.txt").write_text(fsck.stdout + fsck.stderr)
    info["e2fsck_n_rc"] = fsck.returncode
    de = run(["dumpe2fs", "-h", str(root_img)], check=False, timeout=120)
    (boot_dir / "offline-dumpe2fs-h.txt").write_text(de.stdout + de.stderr)
    reserved = parse_reserved_blocks(de.stdout + de.stderr)
    bsize = parse_block_size(de.stdout + de.stderr)
    info["reserved_blocks"] = reserved
    info["block_size"] = bsize
    info["reserved_bytes"] = reserved * bsize if reserved is not None and bsize else None
    (boot_dir / "journal-analysis.json").write_text(json.dumps(info, indent=2) + "\n")
    root_img.unlink(missing_ok=True)
    budget("offline-extracted", 0, "temporary root image removed")
    summary["journal"] = info
    summary["offline"] = {"e2fsck_n_rc": info["e2fsck_n_rc"],
                          "reserved_bytes": info["reserved_bytes"],
                          "reserved_blocks": reserved, "block_size": bsize}
    (boot_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"OFFLINE e2fsck_rc={info['e2fsck_n_rc']} reserved_bytes={info['reserved_bytes']} "
          f"boots={len(boots)} shutdowns={len(shutdowns)}", flush=True)
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LAD-FS0-D2-A ENOSPC runner (ext4 only)")
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--boot", type=int, choices=(1, 2), default=None)
    ap.add_argument("--offline", action="store_true", help="journal extract + e2fsck -n after boot2")
    args = ap.parse_args(argv)
    BASE.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    if args.prepare:
        facts = prepare()
        print(json.dumps({"prepared": True, "o_f_ok": facts["o_f"]["ok"],
                          "overlay": facts["overlay"]}, indent=2))
        return 0
    if args.offline:
        offline_checks()
        return 0
    if args.boot is not None:
        if not (BASE / "preflight.json").exists():
            prepare()
        state = load_state()
        summary = run_boot(args.boot, state)
        print(f"RESULT ext4 boot{args.boot} {summary['verdict']} "
              f"checks={sum(1 for c in summary['checks'] if c['status'] == 'PASS')}"
              f"/{len(summary['checks'])}", flush=True)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
