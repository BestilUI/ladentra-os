#!/usr/bin/env python3
"""LAD-FS0-D3-A runner: ext4 crash (SIGKILL QEMU) during open SQLite T2.

Disposable seeded overlay over O-F RAW in build/fs0/d3/a/. Boot1 holds an
uncommitted WAL transaction and emits a per-launch crash-ready marker on
serial; the host then SIGKILLs only its own QEMU child (PID-verified).
Boot2 reloads the same overlay and verifies SQLite recovery to the
confirmed S1 state. Budget: 2 planned launches, hard maximum 4.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ladentra_smoke import QMP, SmokeError, VM  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "build/fs0/d3/b2"
TMP = Path("/tmp/opencode/fs0-d3b2")
STATE = BASE / "state.json"
ATTEMPTS = BASE / "attempts.tsv"
O_F = ROOT / "build/l0/o-f/ladentra-l0-o-f.raw"
O_F_SHA = "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315"
C2 = ROOT / "build/fs0/c2/o-f-btrfs-c2.qcow2"
C2_SHA = "d240f3c3b55fc95d1cc985ace788be186bd14979d35dce1e5dcb00e46eb2b3b4"
SEEDED_SRC = ROOT / "build/fs0/d1/runs/btrfs-zstd/runtime.qcow2"
SEEDED_SHA = "2563feedcdd96f8209210b3c682216980385e2f552f1c4db11155b14edc0a362"
TOOLING = ROOT / "build/fs0/d1/r1/tooling-ext4.img"
TOOLING_SHA = "891b645ace55bddb45409ac2c09069e17c1cab347f845c9505523253e7849896"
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
REP700 = ("0123456789" * 80)[:700]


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
              "checks_total", "qemu_pid", "exit_status", "note"]
    tmp = ATTEMPTS.with_suffix(".tsv.tmp")
    with tmp.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, delimiter="\t")
        w.writeheader()
        for i, l in enumerate(state.get("launches", []), 1):
            w.writerow({"n": i, "boot": l.get("boot"), "started_utc": l.get("started_utc"),
                        "finished_utc": l.get("finished_utc"), "verdict": l.get("status"),
                        "checks_pass": l.get("checks_pass"), "checks_total": l.get("checks_total"),
                        "qemu_pid": l.get("qemu_pid"), "exit_status": l.get("exit_status"),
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


def marker_valid(stream_text: str, token: str, start: int = 0) -> bool:
    if not token:
        return False
    return f"crash_ready\t{token}" in (stream_text or "")[start:]


def qemu_cmdline_ok(cmdline: str, overlay: Path) -> bool:
    return ("qemu-system" in cmdline and str(overlay) in cmdline
            and "ladentra-fs0-d3" in cmdline)


# ---- deterministic mirror of the guest SQLite states (host side) ----
def payload_s0(i: int) -> str:
    return f"r{i:05d}:" + REP700 + f":{i % 89}"


def payload_new1(i: int) -> str:
    return f"new1-{i}:" + REP700 + f":{i % 89}"


def _logical(con) -> dict:
    rows = con.execute(
        "SELECT id||'|'||grp||'|'||payload||'|'||val FROM items ORDER BY id").fetchall()
    h = hashlib.sha256()
    for (line,) in rows:
        h.update((line + "\n").encode())
    agg = con.execute("SELECT count(*), sum(id), sum(val) FROM items").fetchone()
    return {"count": agg[0], "sum_id": agg[1], "sum_val": agg[2], "sha": h.hexdigest()}


def mirror_expected() -> dict:
    TMP.mkdir(parents=True, exist_ok=True)
    dbpath = TMP / "mirror.db"
    dbpath.unlink(missing_ok=True)
    con = sqlite3.connect(dbpath)
    try:
        con.execute("PRAGMA page_size=4096")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=FULL")
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("PRAGMA cache_size=100")
        con.execute("CREATE TABLE items(id INTEGER PRIMARY KEY, grp TEXT NOT NULL, "
                    "payload TEXT NOT NULL, val INTEGER NOT NULL)")
        con.execute("CREATE INDEX idx_grp ON items(grp)")
        con.executemany("INSERT INTO items VALUES(?,?,?,?)",
                        [(i, f"g{i % 10}", payload_s0(i), (i * 3) % 10007)
                         for i in range(1, 12001)])
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        s0 = _logical(con)
        s0["db_bytes"] = dbpath.stat().st_size
        con.execute("BEGIN IMMEDIATE")
        con.execute("UPDATE items SET payload = payload || '-S1', val = val + 1 WHERE id % 10 = 0")
        con.execute("DELETE FROM items WHERE id % 100 = 0")
        con.executemany("INSERT INTO items VALUES(?,?,?,?)",
                        [(i, f"g{i % 10}", payload_new1(i), (i * 3) % 10007)
                         for i in range(20001, 20201)])
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        s1 = _logical(con)
        s1["db_bytes"] = dbpath.stat().st_size
        s1["integrity"] = con.execute("PRAGMA integrity_check").fetchone()[0]
        con.execute("BEGIN IMMEDIATE")
        con.execute("INSERT INTO items VALUES(40001,'probe','probe-after-recovery-40001',777)")
        con.execute("INSERT INTO items VALUES(40002,'probe','probe-after-recovery-40002',778)")
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        s2 = _logical(con)
        s2["db_bytes"] = dbpath.stat().st_size
    finally:
        con.close()
    out = {"s0": s0, "s1": s1, "s2": s2,
           "t2_expectations": {"visible_new_rows": 2000, "updated_actual": 5940,
                               "deleted_actual": 99, "inserted_actual": 2000,
                               "delete_range": [11001, 11100],
                               "ids_inserted": [30001, 32000]}}
    dbpath.unlink(missing_ok=True)
    for suffix in ("-wal", "-shm"):
        Path(str(dbpath) + suffix).unlink(missing_ok=True)
    return out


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


def seed_overlay(overlay: Path) -> dict:
    budget("seed-overlay", 64 << 20, "factory /etc seeding of NEW overlay (D1 procedure)")
    seed_dir = TMP / "seed-ext4"
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    seed_dir.mkdir(parents=True)
    root_img = seed_dir / "root.img"
    image_opts = (f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},"
                  f"file.driver=file,file.filename={O_F}")
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts", image_opts, str(root_img)], timeout=300)
    factory = factory_etc()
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
    machine_id = os.urandom(16).hex()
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
    for name, path, want in (("c2", C2, C2_SHA), ("seeded_btrfs_zstd", SEEDED_SRC, SEEDED_SHA),
                             ("tooling", TOOLING, TOOLING_SHA)):
        got = sha256_file(path)
        facts[f"input_{name}"] = {"path": str(path), "expected": want, "actual": got, "ok": got == want}
        if got != want:
            raise SmokeError(f"input SHA-256 mismatch {name}: {got} != {want}")
    for name, p in (("password_file", PASSWORD_FILE), ("hash_file", HASH_FILE)):
        facts[name] = {"path": str(p), "exists": p.is_file(),
                       "sha256": sha256_file(p) if p.is_file() else None}
        if not p.is_file():
            raise SmokeError(f"missing {name}: {p}")
    # Guest sqlite3 presence in the O-F EROFS (single-file extract, deleted).
    probe = TMP / "sqlite3-probe"
    probe.unlink(missing_ok=True)
    r = run(["fsck.erofs", f"--offset={1074790400}", "--path=/bin/sqlite3",
             f"--extract={probe}", str(O_F)], check=False, timeout=120)
    facts["guest_sqlite3_in_erofs"] = bool(probe.exists() and probe.stat().st_size > 0)
    facts["guest_sqlite3_probe_rc"] = r.returncode
    probe.unlink(missing_ok=True)
    if not facts["guest_sqlite3_in_erofs"]:
        raise SmokeError("guest sqlite3 not found in O-F /usr")
    expected = mirror_expected()
    (BASE / "expected-state.json").write_text(json.dumps(expected, indent=2) + "\n")
    facts["expected_state"] = expected
    facts["qemu"] = run(["qemu-system-x86_64", "--version"], check=False).stdout.splitlines()[0]
    facts["ovmf_code"] = Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd").is_file()
    facts["ovmf_vars"] = Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd").is_file()
    if not facts["ovmf_code"] or not facts["ovmf_vars"]:
        raise SmokeError("OVMF files missing")
    facts["c_free_bytes"] = df_c()
    facts["vhdx_bytes"] = vhdx_bytes()
    facts["launch_budget"] = {"planned": PLANNED_LAUNCHES, "max_total": LAUNCH_LIMIT}
    facts["data_limit_bytes"] = DATA_LIMIT
    (BASE / "preflight.json").write_text(json.dumps(facts, indent=2) + "\n")
    if not ATTEMPTS.exists():
        write_attempts(load_state())
    budget("preflight", 64 << 20, "D3-A preflight incl. host mirror")
    return facts


def prepare() -> dict:
    BASE.mkdir(parents=True, exist_ok=True)
    facts = preflight()
    run_dir = BASE / "runs" / "btrfs-zstd"
    run_dir.mkdir(parents=True, exist_ok=True)
    overlay = profile_overlay()
    vars_path = profile_vars()
    created = False
    if not overlay.exists():
        budget("seed-copy", 32 << 20, "copy of verified seeded Btrfs runtime overlay")
        shutil.copy2(SEEDED_SRC, overlay)
        created = True
        if sha256_file(overlay) != SEEDED_SHA:
            raise SmokeError("seeded overlay copy SHA mismatch")
    if not vars_path.exists():
        shutil.copyfile("/usr/share/edk2/x64/OVMF_VARS.4m.fd", vars_path)
    info = run(["qemu-img", "info", "--backing-chain", str(overlay)], check=False).stdout
    if str(C2.resolve()) not in info:
        raise SmokeError("overlay backing chain does not contain C2")
    if run(["qemu-img", "check", str(overlay)], check=False).returncode != 0:
        raise SmokeError("overlay qemu-img check failed")
    facts["overlay"] = {"path": str(overlay), "allocated": overlay.stat().st_blocks * 512,
                        "seeded_now": created}
    (BASE / "preflight.json").write_text(json.dumps(facts, indent=2) + "\n")
    return facts


def profile_overlay() -> Path:
    return BASE / "runs" / "btrfs-zstd" / "runtime.qcow2"


def profile_vars() -> Path:
    return BASE / "runs" / "btrfs-zstd" / "OVMF_VARS.fd"


class D3VM(VM):
    def __init__(self, args, run_dir: Path):
        super().__init__(args, run_dir, f"d3b2-ext4-boot{args.d3_boot}")

    def start(self):
        self.started_at = time.monotonic()
        cmd = [
            self.args.qemu_binary, "-name", f"ladentra-fs0-d3b2-btrfs-zstd-b{self.args.d3_boot}",
            "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={self.args.ovmf_code}",
            "-drive", f"if=pflash,format=raw,file={self.vars}",
            "-drive", f"id=d3root,file={self.overlay},if=none,format=qcow2,cache=writeback",
            "-device", "virtio-blk-pci,drive=d3root,serial=FS0D3ROOT",
            "-drive", f"id=d3tool,file={TOOLING},if=none,format=raw,readonly=on",
            "-device", "virtio-blk-pci,drive=d3tool,serial=FS0D1TOOL",
            "-nic", "none", "-display", "none",
            "-chardev", f"socket,id=d3b2-serial,path={self.serial_path},server=on,wait=off",
            "-serial", "chardev:d3b2-serial",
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


def transfer_guest(vm: D3VM, data: bytes) -> None:
    import base64
    b64 = base64.b64encode(data).decode()
    rc, out = vm.command("rm -f /tmp/fs0-d3b2-guest.b64 /tmp/fs0-d3b2-guest.sh; echo CLEAN_OK", timeout=30)
    if rc != 0 or "CLEAN_OK" not in out:
        raise SmokeError("guest cleanup before transfer failed")
    for i in range(0, len(b64), 2048):
        rc, out = vm.command(f"printf '%s' '{b64[i:i+2048]}' >> /tmp/fs0-d3b2-guest.b64", timeout=30)
        if rc != 0:
            raise SmokeError(f"guest transfer chunk {i} failed")
    rc, out = vm.command(
        "base64 -d /tmp/fs0-d3b2-guest.b64 > /tmp/fs0-d3b2-guest.sh && "
        "chmod +x /tmp/fs0-d3b2-guest.sh && bash -n /tmp/fs0-d3b2-guest.sh && echo SCRIPT_OK", timeout=60)
    if rc != 0 or "SCRIPT_OK" not in out:
        raise SmokeError(f"guest script install failed: rc={rc} {out[-500:]}")


def parse_guest_results(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[0] == "D3":
            out[parts[1]] = parts[2]
    return out


def _common_checks(checks: list, results: dict, rc, boot_seconds, login_seconds,
                   shutdown_seconds, qmp_event, qemu_exit, image_before, image_after):
    def add(name, ok, detail=""):
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": str(detail)})

    def passed(key):
        return results.get(key, "").startswith("PASS")

    add("guest.script", rc == 0, f"rc={rc}")
    add("guest.result", results.get("RESULT", "").startswith("PASS"), results.get("RESULT", "missing"))
    add("root.fstype", results.get("root.fstype") == "btrfs", results.get("root.fstype"))
    add("root.compression-zstd", results.get("root.compression_zstd") == "yes",
        results.get("root.options"))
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
    return add, passed


def run_boot2(state: dict) -> dict:
    overlay = profile_overlay()
    vars_path = profile_vars()
    boot_dir = BASE / "runs" / "btrfs-zstd" / "boot2"
    boot_dir.mkdir(parents=True, exist_ok=True)
    summary_path = boot_dir / "summary.json"
    if summary_path.exists():
        old = json.loads(summary_path.read_text())
        if old.get("verdict") == "PASS":
            print("CACHED PASS btrfs-zstd boot2 (no launch)", flush=True)
            return old
    if len(state["launches"]) >= LAUNCH_LIMIT:
        raise SmokeError(f"QEMU launch limit reached: {len(state['launches'])}/{LAUNCH_LIMIT}")
    n = len(state["launches"]) + 1
    budget("qemu-ext4-boot2", 64 << 20, "recovery boot writes")
    image_before = sha256_file(C2)
    guest_script = (Path(__file__).resolve().parent / "fs0_d3b2_guest.sh").read_bytes()
    args = argparse.Namespace(
        image=C2, overlay=overlay, ovmf_vars_state=vars_path,
        ovmf_vars=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
        ovmf_code=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"),
        root_password_hash_file=None,
        qemu_binary="qemu-system-x86_64", qemu_img="qemu-img", d3_boot=2)
    vm = D3VM(args, boot_dir)
    vm.stream.keep = 24_000_000
    launch = {"profile": "btrfs-zstd", "boot": 2, "started_utc": now_utc(), "qemu_pid": None,
              "status": "started",
              "note": "planned" if n <= PLANNED_LAUNCHES else "extra-justified-fix"}
    state["launches"].append(launch)
    save_state(state)
    write_attempts(state)
    print(f"RUN d3 #{n}/4 btrfs-zstd boot2 recovery (attempts pre-launch)", flush=True)
    summary = None
    password = PASSWORD_FILE.read_text().strip()
    try:
        vm.prepare()
        vm.start()
        launch["qemu_pid"] = vm.proc.pid
        save_state(state)
        write_attempts(state)
        if not vm.wait(r"login:\s*$", 120, description="login prompt boot2"):
            raise SmokeError("login prompt not reached")
        boot_seconds = vm.elapsed()
        login_seconds = vm.login(password, 120)
        transfer_guest(vm, guest_script)
        rc, out = vm.command("/tmp/fs0-d3b2-guest.sh btrfs-zstd boot2 none", timeout=900)
        (boot_dir / "guest-results.txt").write_text(out)
        results = parse_guest_results(out)
        vm.command("sync", 60)
        shutdown_seconds = vm.shutdown_and_wait("systemctl poweroff", 60)
        qmp_event = vm.shutdown_event()
        qemu_exit = vm.qemu_exit
        image_after = sha256_file(C2)
        checks: list = []
        add, passed = _common_checks(checks, results, rc, boot_seconds, login_seconds,
                                     shutdown_seconds, qmp_event, qemu_exit,
                                     image_before, image_after)
        add("shutdown.within-30s", shutdown_seconds <= 30, f"{shutdown_seconds:.3f}")
        for key in ("boot2.machine_id", "boot2.accounts", "boot2.group", "boot2.root_shadow",
                    "boot2.root_identity", "marker.etc", "marker.home", "marker.var",
                    "boot2.data_intact", "db.integrity_ok", "db.recovered_s1", "db.t2_absent",
                    "db.probe_txn", "db.t2_deleted_restored", "boot2.journal_boot1_no_poweroff", "boot2.journal_both_boots"):
            add(key, passed(key), results.get(key))
        verdict = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
        summary = {"profile": "btrfs-zstd", "boot": 2, "verdict": verdict,
                   "boot_seconds": boot_seconds, "login_seconds": login_seconds,
                   "shutdown_host_seconds": shutdown_seconds, "qmp_shutdown": qmp_event,
                   "qemu_exit": qemu_exit, "checks": checks, "results": results,
                   "image_sha256_before": image_before, "image_sha256_after": image_after,
                   "overlay": str(overlay), "overlay_allocated_bytes": overlay.stat().st_blocks * 512,
                   "overlay_size_bytes": overlay.stat().st_size, "finished_utc": now_utc()}
        (boot_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        launch["status"] = verdict
        launch["finished_utc"] = now_utc()
        launch["shutdown_host_seconds"] = shutdown_seconds
        launch["exit_status"] = qemu_exit
        launch["checks_pass"] = sum(1 for c in summary["checks"] if c["status"] == "PASS")
        launch["checks_total"] = len(summary["checks"])
        save_state(state)
        write_attempts(state)
        if verdict != "PASS":
            failed = [c for c in summary["checks"] if c["status"] == "FAIL"]
            raise SmokeError(f"btrfs-zstd boot2 FAIL: {failed}")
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
        budget("qemu-ext4-boot2-done", 0, "overlay retained")


def run_boot1_crash(state: dict) -> dict:
    overlay = profile_overlay()
    vars_path = profile_vars()
    boot_dir = BASE / "runs" / "btrfs-zstd" / "boot1"
    boot_dir.mkdir(parents=True, exist_ok=True)
    crash_path = boot_dir / "summary.json"
    if crash_path.exists():
        old = json.loads(crash_path.read_text())
        if old.get("verdict") == "CRASHED_EXPECTED":
            print("CACHED CRASHED_EXPECTED boot1 (no launch)", flush=True)
            return old
    if len(state["launches"]) >= LAUNCH_LIMIT:
        raise SmokeError(f"QEMU launch limit reached: {len(state['launches'])}/{LAUNCH_LIMIT}")
    n = len(state["launches"]) + 1
    budget("qemu-ext4-boot1-crash", 128 << 20, "DB build + WAL growth in overlay")
    token = uuid.uuid4().hex
    image_before = sha256_file(C2)
    guest_script = (Path(__file__).resolve().parent / "fs0_d3b2_guest.sh").read_bytes()
    args = argparse.Namespace(
        image=C2, overlay=overlay, ovmf_vars_state=vars_path,
        ovmf_vars=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
        ovmf_code=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"),
        root_password_hash_file=HASH_FILE,
        qemu_binary="qemu-system-x86_64", qemu_img="qemu-img", d3_boot=1)
    vm = D3VM(args, boot_dir)
    vm.stream.keep = 24_000_000
    launch = {"profile": "btrfs-zstd", "boot": 1, "started_utc": now_utc(), "qemu_pid": None,
              "status": "started", "token": token,
              "note": "planned" if n <= PLANNED_LAUNCHES else "extra-justified-fix"}
    state["launches"].append(launch)
    save_state(state)
    write_attempts(state)
    print(f"RUN d3 #{n}/4 btrfs-zstd boot1 crash (attempts pre-launch, token={token[:8]}...)", flush=True)
    password = PASSWORD_FILE.read_text().strip()
    summary = None
    killinfo = {}
    try:
        vm.prepare()
        vm.start()
        launch["qemu_pid"] = vm.proc.pid
        save_state(state)
        write_attempts(state)
        if not vm.wait(r"login:\s*$", 120, description="login prompt boot1"):
            raise SmokeError("login prompt not reached")
        boot_seconds = vm.elapsed()
        login_seconds = vm.login(password, 120)
        transfer_guest(vm, guest_script)
        start = len(vm.stream.visible)
        vm.send(f"/tmp/fs0-d3b2-guest.sh btrfs-zstd boot1 {token}\n")
        pattern = rf"crash_ready\t{token}"
        if not vm.wait(pattern, 900, start=start, description="crash-ready marker"):
            raise SmokeError("crash-ready marker not observed")
        marker_ts = now_utc()
        text = vm.stream.visible[start:]
        if not marker_valid(text, token):
            raise SmokeError("marker validation failed")
        pid = vm.proc.pid
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="ignore")
        killinfo = {"pid": pid, "cmdline_ok": qemu_cmdline_ok(cmdline, overlay),
                    "marker_seen_utc": marker_ts,
                    "signal": "SIGKILL", "token": token}
        if not killinfo["cmdline_ok"]:
            raise SmokeError(f"refusing to kill pid {pid}: cmdline identity mismatch: {cmdline[:200]}")
        os.kill(pid, signal.SIGKILL)
        killinfo["kill_sent_utc"] = now_utc()
        rc = vm.proc.wait(timeout=30)
        vm.qemu_exit = rc
        killinfo["exit_status"] = rc
        killinfo["finished_utc"] = now_utc()
        # Collect evidence from accumulated stream (guest died instantly).
        try:
            vm.pump()
        except Exception:
            pass
        results = parse_guest_results(vm.stream.visible[start:])
        (boot_dir / "guest-results.txt").write_text(
            vm.stream.visible[start:])
        try:
            vm.save_logs(password)
        except Exception:
            pass
        qmp_events = list(vm.qmp.events) if vm.qmp else []
        has_guest_shutdown = any(e.get("event") == "SHUTDOWN" and e.get("data", {}).get("guest") is True
                                 for e in qmp_events)
        image_after = sha256_file(C2)
        checks = []

        def add(name, ok, detail=""):
            checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": str(detail)})

        add("marker.observed-and-valid", True, token[:8])
        add("qemu.cmdline-identity", killinfo["cmdline_ok"], killinfo["cmdline_ok"])
        add("qemu.sigkill-exit", rc == -signal.SIGKILL, rc)
        add("qmp.no-guest-shutdown", not has_guest_shutdown, json.dumps(qmp_events))
        add("db.t2.visible", results.get("db.t2.visible") == "T2VISIBLE:2000",
            results.get("db.t2.visible"))
        add("db.t2.updated-actual", results.get("db.t2.updated_actual") == "5940",
            results.get("db.t2.updated_actual"))
        add("db.t2.deleted-actual", results.get("db.t2.deleted_actual") == "99",
            results.get("db.t2.deleted_actual"))
        add("db.t2.inserted-actual", results.get("db.t2.inserted_actual") == "2000",
            results.get("db.t2.inserted_actual"))
        try:
            wal = int(results.get("db.t2.wal_bytes", "0"))
        except ValueError:
            wal = 0
        add("db.t2.wal-grown", wal > 1048576, wal)
        add("db.s0.recorded", bool(results.get("db.s0.sha")), results.get("db.s0.sha"))
        add("db.s1.recorded", bool(results.get("db.s1.sha")), results.get("db.s1.sha"))
        add("image.sha256", image_before == image_after, f"{image_before}->{image_after}")
        verdict = "CRASHED_EXPECTED" if all(c["status"] == "PASS" for c in checks) else "FAIL"
        summary = {"profile": "btrfs-zstd", "boot": 1, "verdict": verdict,
                   "boot_seconds": boot_seconds, "login_seconds": login_seconds,
                   "qemu_exit": rc, "kill": killinfo, "qmp_events": qmp_events,
                   "checks": checks, "results": results,
                   "image_sha256_before": image_before, "image_sha256_after": image_after,
                   "overlay": str(overlay),
                   "overlay_allocated_bytes": overlay.stat().st_blocks * 512,
                   "overlay_size_bytes": overlay.stat().st_size, "finished_utc": now_utc()}
        (boot_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        launch["status"] = verdict
        launch["finished_utc"] = killinfo["finished_utc"]
        launch["exit_status"] = rc
        launch["checks_pass"] = sum(1 for c in summary["checks"] if c["status"] == "PASS")
        launch["checks_total"] = len(summary["checks"])
        save_state(state)
        write_attempts(state)
        if verdict != "CRASHED_EXPECTED":
            failed = [c for c in summary["checks"] if c["status"] == "FAIL"]
            raise SmokeError(f"boot1 crash FAIL: {failed}")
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
        budget("qemu-ext4-boot1-crash-done", 0, "overlay retained after SIGKILL")


def offline_checks() -> dict:
    summary = json.loads((BASE / "runs/btrfs-zstd/boot2/summary.json").read_text())
    if summary.get("verdict") != "PASS":
        raise SmokeError("boot2 is not PASS; refusing offline final checks")
    boot_dir = BASE / "runs/btrfs-zstd/boot2"
    budget("offline-extract", 96 << 20, "targeted sparse root window only")
    TMP.mkdir(parents=True, exist_ok=True)
    root_img = TMP / "offline-root.img"
    root_img.unlink(missing_ok=True)
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},"
         f"file.driver=qcow2,file.file.driver=file,file.file.filename={profile_overlay()}",
         str(root_img)], timeout=600)
    info = {"root_image_bytes": root_img.stat().st_size,
            "root_image_allocated": root_img.stat().st_blocks * 512}
    chk = run(["btrfs", "check", "--readonly", "--force", str(root_img)], check=False, timeout=600)
    (boot_dir / "offline-btrfs-check.txt").write_text(chk.stdout + chk.stderr)
    info["btrfs_check_rc"] = chk.returncode
    qchk = run(["qemu-img", "check", str(profile_overlay())], check=False, timeout=120)
    (boot_dir / "offline-qemu-img-check.txt").write_text(qchk.stdout + qchk.stderr)
    info["qemu_img_check_rc"] = qchk.returncode
    restore = TMP / "btrfs-restore"
    if restore.exists():
        shutil.rmtree(restore)
    restore.mkdir()
    rr = run(["btrfs", "restore", "--path-regex",
             r"^/(|var(|/log(|/journal(|/.*))))$", "-i", "-m", "-S", "-x",
             str(root_img), str(restore)], check=False, timeout=600)
    info["btrfs_restore_rc"] = rr.returncode
    journal_path = boot_dir / "journal-extract"
    if journal_path.exists():
        shutil.rmtree(journal_path)
    journal_path.mkdir(parents=True)
    found = list((restore / "var/log/journal").glob("*/system.journal")) \
        if (restore / "var/log/journal").exists() else []
    if not found:
        raise SmokeError(f"btrfs journal restore failed: {rr.stderr[-500:]}")
    shutil.copy2(found[0], journal_path / "system.journal")
    shutil.rmtree(restore)
    listing = run(["journalctl", "--file", str(journal_path / "system.journal"),
                   "--list-boots", "--no-pager"], check=False)
    (boot_dir / "journal-list-boots.txt").write_text(listing.stdout + listing.stderr)
    boots = []
    for line in listing.stdout.splitlines():
        m = re.match(r"\s*(-?\d+)\s+([0-9a-f]{32})\s+", line)
        if m:
            boots.append({"idx": int(m.group(1)), "boot_id": m.group(2), "line": line})
    info["boots"] = boots
    (boot_dir / "journal-analysis.json").write_text(json.dumps(info, indent=2) + "\n")
    root_img.unlink(missing_ok=True)
    budget("offline-extracted", 0, "temporary root image removed")
    summary["journal"] = info
    summary["offline"] = {"btrfs_check_rc": info["btrfs_check_rc"],
                          "qemu_img_check_rc": info["qemu_img_check_rc"]}
    (boot_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"OFFLINE btrfs_check_rc={info['btrfs_check_rc']} "
          f"qemu_img_check_rc={info['qemu_img_check_rc']} boots={len(boots)}", flush=True)
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LAD-FS0-D3-A crash-recovery runner (ext4 only)")
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--boot", type=int, choices=(1, 2), default=None)
    ap.add_argument("--offline", action="store_true")
    args = ap.parse_args(argv)
    BASE.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    if args.prepare:
        facts = prepare()
        print(json.dumps({"prepared": True, "o_f_ok": facts["o_f"]["ok"],
                          "guest_sqlite3": facts["guest_sqlite3_in_erofs"],
                          "expected_s1": facts["expected_state"]["s1"],
                          "overlay": facts["overlay"]}, indent=2))
        return 0
    if args.offline:
        offline_checks()
        return 0
    if args.boot is not None:
        if not (BASE / "preflight.json").exists():
            prepare()
        state = load_state()
        if args.boot == 1:
            summary = run_boot1_crash(state)
        else:
            summary = run_boot2(state)
        print(f"RESULT boot{args.boot} {summary['verdict']}", flush=True)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
