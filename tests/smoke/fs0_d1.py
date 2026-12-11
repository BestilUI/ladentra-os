#!/usr/bin/env python3
"""LAD-FS0-D1 runner: ext4 archive/restore and Btrfs snapshot/restore.

The guest owns all recovery state under /var/lib/ladentra/fs0-d1/.  The host
only prepares disposable QCOW2 overlays, the OVMF variable stores, a minimal
read-only Btrfs/attr tooling disk, and collects evidence.  No existing image
is written.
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
from pathlib import PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ladentra_smoke import QMP, SmokeError, VM  # noqa: E402
from vm0_credential import validate_hash_bytes, write_hash_file  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
_D1_OUT = os.environ.get("FS0_D1_OUT")
D1 = Path(_D1_OUT).expanduser().resolve() if _D1_OUT else ROOT / "build/fs0/d1"
TMP = Path("/tmp/opencode/fs0-d1")
TOOLING_BUILD = TMP / "tooling-build"
TOOLING = ROOT / "build/fs0/d1/tooling-ext4.img"
STATE = D1 / "state.json"
LAUNCH_LIMIT = int(os.environ.get("FS0_D1_LAUNCH_LIMIT", "8"))
PLANNED_LAUNCHES = int(os.environ.get("FS0_D1_PLANNED", "6"))
DATA_LIMIT = 2 * (1 << 30)
C_HARD_STOP = 15 * (1 << 30)
C_MIN_FORECAST = 10 * (1 << 30)
VHDX_WARN = 65 * (1 << 30)
VHDX_STOP = 70 * (1 << 30)

O_F = ROOT / "build/l0/o-f/ladentra-l0-o-f.raw"
C1 = ROOT / "build/fs0/c1/o-f-btrfs-clean.qcow2"
C2 = ROOT / "build/fs0/c2/o-f-btrfs-c2.qcow2"
O_F_SHA = "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315"
C1_SHA = "1e09dafd10a2f59a44240b51828561b6296d9e03a5569dd330c1dd670cfdfed8"
C2_SHA = "d240f3c3b55fc95d1cc985ace788be186bd14979d35dce1e5dcb00e46eb2b3b4"
USRHASH = "88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb"
ROOT_OFFSET = 2450522112
ROOT_SIZE = 1073741824

PROFILES = {
    "ext4": {"base": O_F, "base_sha": O_F_SHA, "fmt": "raw", "fstype": "ext4"},
    "btrfs": {"base": C1, "base_sha": C1_SHA, "fmt": "qcow2", "fstype": "btrfs"},
    "btrfs-zstd": {"base": C2, "base_sha": C2_SHA, "fmt": "qcow2", "fstype": "btrfs"},
}

GUEST_ROOT = "/var/lib/ladentra/fs0-d1"
MANIFEST_HEADER = "FORMAT\tladentra-fs0-d1-manifest-v1"


def guest_path_ok(path: str, root: str = GUEST_ROOT) -> bool:
    """Only recovery paths at or below the approved guest scope are legal."""
    p = PurePosixPath(path)
    if not p.is_absolute():
        return False
    if any(part in (".", "..") for part in p.parts):
        return False
    try:
        p.relative_to(PurePosixPath(root))
    except ValueError:
        return False
    return True


def parse_manifest(text: str) -> list[dict]:
    lines = text.splitlines()
    if not lines or lines[0] != MANIFEST_HEADER:
        raise ValueError("manifest header mismatch")
    entries = []
    seen = set()
    for lineno, line in enumerate(lines[1:], 2):
        parts = line.split("\t")
        if len(parts) != 9:
            raise ValueError(f"manifest line {lineno}: expected 9 fields, got {len(parts)}")
        rel, typ, digest, size, uid, gid, mode, target, xattrs = parts
        if not rel or rel.startswith("/") or ".." in PurePosixPath(rel).parts:
            raise ValueError(f"manifest line {lineno}: unsafe path {rel!r}")
        if rel in seen:
            raise ValueError(f"manifest line {lineno}: duplicate path {rel!r}")
        seen.add(rel)
        if typ not in ("f", "d", "l", "o"):
            raise ValueError(f"manifest line {lineno}: bad type {typ!r}")
        if typ == "f" and not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"manifest line {lineno}: bad file hash")
        if not re.fullmatch(r"[0-7]{3,4}", mode):
            raise ValueError(f"manifest line {lineno}: bad mode {mode!r}")
        for value, name in ((size, "size"), (uid, "uid"), (gid, "gid")):
            if not value.isdigit():
                raise ValueError(f"manifest line {lineno}: bad {name}")
        entries.append({
            "path": rel, "type": typ, "sha256": digest, "size": int(size),
            "uid": int(uid), "gid": int(gid), "mode": mode, "target": target,
            "xattrs": xattrs,
        })
    return entries


def archive_identity_ok(actual_sha: str, expected_sha: str, actual_size: int,
                        expected_size: int, checksum_sha: str | None = None) -> bool:
    if checksum_sha is not None and checksum_sha != actual_sha:
        return False
    return actual_sha == expected_sha and actual_size == expected_size


def parse_subvol_show(text: str) -> dict:
    fields = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key:
            fields[key] = value.strip()
    return fields


def snapshot_identity_ok(show_text: str, expected_uuid: str, expected_parent: str,
                         readonly: bool = True) -> bool:
    f = parse_subvol_show(show_text)
    flags = f.get("Flags", "")
    return (
        f.get("UUID") == expected_uuid
        and f.get("Parent UUID") == expected_parent
        and ((flags == "readonly") == readonly)
    )


def require_evidence(paths: list[Path]) -> None:
    missing = [str(p) for p in paths if not Path(p).is_file()]
    if missing:
        raise FileNotFoundError("missing evidence: " + ", ".join(missing))


def recovery_manifest_ok(manifest: dict, expected_manifest_sha: str,
                         actual_manifest_sha: str) -> bool:
    required = {"profile", "artifact_sha256", "artifact_size", "manifest_sha256"}
    if not required.issubset(manifest):
        return False
    if manifest["manifest_sha256"] != expected_manifest_sha:
        return False
    return expected_manifest_sha == actual_manifest_sha


def machine_id_positive(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{32}", value or "")) and value != "0" * 32


def machine_id_evidence(statuses: dict, first_boot: bool) -> bool:
    offline_ok = statuses.get("offline.machine-id") == "PASS"
    if first_boot:
        live_ok = statuses.get("runtime.machine-id") == "PASS"
        commit_ok = statuses.get("runtime.systemd-machine-id-commit") == "PASS"
        return live_ok and commit_ok and offline_ok
    return (statuses.get("persistence.machine-id-stable") == "PASS"
            and statuses.get("persistence.machine-id-stable-after-rerun") == "PASS"
            and offline_ok)


def budget_decision(current: int, expected: int, c_free: int | None, vhdx: int | None,
                    limit: int = DATA_LIMIT, min_c: int = C_MIN_FORECAST,
                    hard_c: int = C_HARD_STOP, vhdx_stop: int = VHDX_STOP) -> str:
    projected = current + expected
    if projected > limit:
        return "STOP:data-limit"
    if c_free is not None and c_free - projected < min_c:
        return "STOP:c-forecast"
    if c_free is not None and c_free < hard_c:
        return "STOP:c-free"
    if vhdx is not None and vhdx >= vhdx_stop:
        return "STOP:vhdx"
    return "PASS"


def parse_shutdown_journal(text: str) -> list[dict]:
    pending = None
    out = []
    for line in text.splitlines():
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
            try:
                pending["stopped"] = float(line.split()[0])
            except (ValueError, IndexError):
                pending = None
                continue
            pending["poweroff_interval_seconds"] = round(pending["stopped"] - pending["reached"], 6)
            out.append(pending)
            pending = None
    return out


def parse_diskstats_pair(before: str, after: str) -> dict:
    def pair(s):
        vals = [int(x) for x in s.split()]
        if len(vals) != 2:
            raise ValueError("diskstats pair needs two integers")
        return vals
    b = pair(before)
    a = pair(after)
    return {"read_sectors": a[0] - b[0], "write_sectors": a[1] - b[1],
            "read_bytes": (a[0] - b[0]) * 512, "write_bytes": (a[1] - b[1]) * 512}


def parse_time_output(text: str) -> dict:
    vals = text.split()
    if len(vals) != 3:
        raise ValueError("time output needs real user sys")
    return {"real_s": float(vals[0]), "user_s": float(vals[1]), "sys_s": float(vals[2])}


def write_metrics(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("")
        return
    keys = []
    for row in rows:
        for key in row:
            if key not in keys:
                keys.append(key)
    with path.open("w") as f:
        f.write("\t".join(keys) + "\n")
        for row in rows:
            f.write("\t".join(
                "" if row.get(k) is None else str(row.get(k)).replace("\t", " ").replace("\r", " ").replace("\n", " ")
                for k in keys) + "\n")


def now_utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd, check=True, timeout=300, capture=True):
    result = subprocess.run(cmd, capture_output=capture, text=True, timeout=timeout)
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


def find_vhdx() -> Path | None:
    import glob
    patterns = [
        "/mnt/c/Users/*/AppData/Local/wsl/*/*.vhdx",
        "/mnt/c/Users/*/AppData/Local/wsl/*.vhdx",
        "/mnt/c/Users/*/AppData/Local/Temp/*/*.vhdx",
    ]
    found = []
    for pattern in patterns:
        found.extend(Path(p) for p in glob.glob(pattern))
    return max(found, key=lambda p: p.stat().st_size) if found else None


def vhdx_bytes() -> int | None:
    p = find_vhdx()
    return p.stat().st_size if p else None


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {"launches": [], "profiles": {}, "created": now_utc()}


def save_state(state: dict) -> None:
    D1.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2) + "\n")


def budget(phase: str, expected: int, note: str = "") -> dict:
    current = du_bytes(D1) + du_bytes(TMP)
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
    row = {
        "timestamp_utc": now_utc(), "phase": phase,
        "current_allocated_bytes": current, "expected_addition_bytes": expected,
        "projected_peak_bytes": projected, "limit_bytes": DATA_LIMIT,
        "headroom_bytes": DATA_LIMIT - projected, "c_free_bytes": c_free,
        "vhdx_bytes": vhdx, "status": status, "note": note,
    }
    path = D1 / "allocation-timeline.tsv"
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


def preflight() -> dict:
    D1.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    facts = {"time_utc": now_utc(), "profiles": {}}
    problems = []
    warnings = []
    for name, p in PROFILES.items():
        actual = sha256_file(p["base"])
        facts["profiles"][name] = {
            "base": str(p["base"]), "expected_sha256": p["base_sha"],
            "actual_sha256": actual, "size": p["base"].stat().st_size,
        }
        if actual != p["base_sha"]:
            problems.append(f"{name} base SHA-256 mismatch")
    for name, base in (("c1", C1), ("c2", C2)):
        info = run(["qemu-img", "info", "--backing-chain", str(base)], check=False).stdout
        facts[f"{name}_backing_chain"] = info
        if "ladentra-l0-o-f.raw" not in info:
            problems.append(f"{name} backing chain does not reach O-F")
    facts["o_f_sha256"] = sha256_file(O_F)
    if facts["o_f_sha256"] != O_F_SHA:
        problems.append("O-F SHA-256 mismatch")
    sfdisk = run(["sfdisk", "-d", str(O_F)], check=False).stdout
    facts["sfdisk"] = sfdisk
    root_line = next((l for l in sfdisk.splitlines() if "4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709" in l.upper()), "")
    facts["root_partition_line"] = root_line
    if "size=     2097152" not in root_line and "size=2097152" not in root_line:
        problems.append("root partition is not 1 GiB")
    facts["c_free_bytes"] = df_c()
    vhdx = find_vhdx()
    facts["vhdx"] = {"path": str(vhdx) if vhdx else None,
                     "size": vhdx.stat().st_size if vhdx else None}
    if facts["c_free_bytes"] is not None and facts["c_free_bytes"] < C_HARD_STOP:
        problems.append(f"Windows C free below hard stop: {facts['c_free_bytes']}")
    if vhdx and vhdx.stat().st_size >= VHDX_STOP:
        problems.append(f"VHDX at/above hard stop: {vhdx.stat().st_size}")
    if facts["c_free_bytes"] is not None and facts["c_free_bytes"] < 25 * (1 << 30):
        warnings.append(f"Windows C free below warning: {facts['c_free_bytes']}")
    if vhdx and vhdx.stat().st_size >= VHDX_WARN:
        warnings.append(f"VHDX at/above warning: {vhdx.stat().st_size}")
    facts["warnings"] = warnings
    facts["problems"] = problems
    facts["qemu"] = run(["qemu-system-x86_64", "--version"], check=False).stdout.splitlines()[0]
    facts["qemu_img"] = run(["qemu-img", "--version"], check=False).stdout.strip()
    facts["btrfs_progs"] = run(["btrfs", "--version"], check=False).stdout.strip()
    e2 = run(["mkfs.ext4", "-V"], check=False)
    facts["e2fsprogs"] = (e2.stdout + e2.stderr).strip().splitlines()[0]
    facts["python"] = sys.version.splitlines()[0]
    facts["ovmf_code"] = Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd").is_file()
    facts["ovmf_vars"] = Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd").is_file()
    if not facts["ovmf_code"] or not facts["ovmf_vars"]:
        problems.append("OVMF 4m files missing")
    facts["build_du"] = run(["du", "-s", "-B1", "build"], check=False).stdout.strip()
    facts["tmp_du"] = run(["du", "-s", "-B1", "/tmp/opencode"], check=False).stdout.strip()
    facts["qcow2_count"] = len(list(ROOT.glob("**/*.qcow2")))
    facts["launch_limit"] = LAUNCH_LIMIT
    facts["planned_launches"] = PLANNED_LAUNCHES
    facts["data_limit_bytes"] = DATA_LIMIT
    main = D1 / "preflight.txt"
    main.write_text(json.dumps(facts, indent=2) + "\n" + sfdisk + "\n")
    if problems:
        raise SmokeError("preflight stop: " + "; ".join(problems))
    budget("preflight", 64 << 20, "before tooling/build artifacts")
    return facts


def ldd_paths(binary: Path) -> list[Path]:
    out = run(["ldd", str(binary)], check=False).stdout
    paths = []
    for line in out.splitlines():
        m = re.search(r"=>\s+(/\S+)", line)
        if m:
            paths.append(Path(m.group(1)))
        elif line.strip().startswith("/"):
            paths.append(Path(line.strip().split()[0]))
    return sorted(set(paths))


def tooling_manifest() -> dict:
    entries = {}
    for p in sorted([*TOOLING_BUILD.rglob("*")]):
        if p.is_file():
            entries[str(p.relative_to(TOOLING_BUILD))] = {
                "size": p.stat().st_size, "sha256": sha256_file(p),
                "mode": oct(p.stat().st_mode & 0o7777),
            }
    return entries


def prepare_tooling() -> dict:
    digest_file = TOOLING.parent / "tooling-sha256.txt"
    manifest_file = TOOLING.parent / "tooling-manifest.json"
    prov_file = TOOLING.parent / "tooling-provenance.txt"
    if TOOLING.exists() and digest_file.exists():
        expected = digest_file.read_text().split()[0]
        actual = sha256_file(TOOLING)
        if actual != expected:
            raise SmokeError("existing tooling image SHA-256 mismatch")
        return {"path": str(TOOLING), "sha256": actual, "size": TOOLING.stat().st_size,
                "reused": True, "manifest": json.loads(manifest_file.read_text()) if manifest_file.exists() else {}}

    budget("tooling-build", 80 << 20, "minimal btrfs/attr payload and ext4 image")
    if TOOLING_BUILD.exists():
        shutil.rmtree(TOOLING_BUILD)
    for d in ("usr/bin", "usr/lib", "lib64", "corpus"):
        (TOOLING_BUILD / d).mkdir(parents=True, exist_ok=True)
    binaries = [Path("/usr/bin/btrfs"), Path("/usr/sbin/getfattr"), Path("/usr/sbin/setfattr"),
                Path("/usr/sbin/lsattr"), Path("/usr/sbin/chattr")]
    copied = {}
    for b in binaries:
        if not b.is_file():
            raise SmokeError(f"tooling binary missing: {b}")
        dest = TOOLING_BUILD / "usr/bin" / b.name
        shutil.copy2(b, dest)
        dest.chmod(0o755)
        copied[str(dest.relative_to(TOOLING_BUILD))] = sha256_file(dest)
    for b in binaries:
        for lib in ldd_paths(b):
            if lib.name.startswith("ld-linux"):
                continue
            dest = TOOLING_BUILD / "usr/lib" / lib.name
            if not dest.exists():
                shutil.copy2(lib, dest)
                dest.chmod(0o644)
                copied[str(dest.relative_to(TOOLING_BUILD))] = sha256_file(dest)
    loader = Path("/usr/lib64/ld-linux-x86-64.so.2")
    if not loader.is_file():
        loader = Path("/lib64/ld-linux-x86-64.so.2")
    dest = TOOLING_BUILD / "lib64/ld-linux-x86-64.so.2"
    shutil.copy2(loader, dest)
    dest.chmod(0o755)
    copied[str(dest.relative_to(TOOLING_BUILD))] = sha256_file(dest)
    # Deterministic, poorly compressible 4 MiB corpus seed.
    import random
    rnd = random.Random(0xD1)
    seed = TOOLING_BUILD / "corpus/random-4m.bin"
    seed.write_bytes(rnd.randbytes(4 << 20))
    seed.chmod(0o644)
    copied[str(seed.relative_to(TOOLING_BUILD))] = sha256_file(seed)
    manifest = tooling_manifest()
    manifest_file.write_text(json.dumps(manifest, indent=2) + "\n")

    prov = []
    prov.append(f"created_utc\t{now_utc()}")
    prov.append(f"host_glibc\t{run(['getconf', 'GNU_LIBC_VERSION'], check=False).stdout.strip()}")
    prov.append(f"host_kernel\t{run(['uname', '-r'], check=False).stdout.strip()}")
    for pkg in ("btrfs-progs", "attr", "glibc"):
        q = run(["pacman", "-Q", pkg], check=False)
        prov.append(f"pacman\t{q.stdout.strip() or q.stderr.strip()}")
    for b in binaries:
        q = run(["pacman", "-Qo", str(b)], check=False)
        prov.append(f"owner\t{b}\t{q.stdout.strip() or q.stderr.strip()}")
        prov.append(f"binary\t{b}\t{sha256_file(b)}\t{run(['file', '-b', str(b)], check=False).stdout.strip()}")
        for lib in ldd_paths(b):
            prov.append(f"lib\t{b.name}\t{lib}\t{sha256_file(lib)}")
        vi = run(["readelf", "--version-info", str(b)], check=False).stdout
        versions = sorted(set(re.findall(r"GLIBC_([0-9.]+)", vi)), key=lambda s: [int(x) for x in s.split(".")])
        prov.append(f"glibc_symbols\t{b.name}\t{versions[-1] if versions else 'none'}")
    prov.append(f"loader\t{loader}\t{sha256_file(loader)}")
    prov.append(f"corpus_seed_sha256\t{sha256_file(seed)}")
    prov.append(f"tooling_manifest_entries\t{len(manifest)}")
    prov_file.write_text("\n".join(prov) + "\n")

    TOOLING.unlink(missing_ok=True)
    run(["truncate", "-s", "32M", str(TOOLING)])
    run(["mkfs.ext4", "-F", "-L", "FS0D1TOOL", "-b", "4096", "-d", str(TOOLING_BUILD), str(TOOLING)])
    fsck = run(["e2fsck", "-fn", str(TOOLING)], check=False, timeout=120)
    (TOOLING.parent / "tooling-fsck.txt").write_text(fsck.stdout + fsck.stderr)
    if fsck.returncode != 0:
        raise SmokeError("tooling ext4 fsck failed")
    digest = sha256_file(TOOLING)
    digest_file.write_text(f"{digest}  {TOOLING.name}\n")
    shutil.rmtree(TOOLING_BUILD)
    budget("tooling-built", 0, "payload image committed")
    return {"path": str(TOOLING), "sha256": digest, "size": TOOLING.stat().st_size,
            "reused": False, "manifest": manifest}


def factory_etc() -> Path:
    cache = TMP / "factory-etc"
    marker = cache / ".complete"
    if marker.exists():
        return cache
    if cache.exists():
        shutil.rmtree(cache)
    cache.parent.mkdir(parents=True, exist_ok=True)
    run(["fsck.erofs", f"--offset={1074790400}", "--path=/share/factory/etc",
         f"--extract={cache}", "--no-preserve-owner", "--preserve-perms",
         str(O_F)], timeout=300)
    marker.write_text("factory etc extracted from the EROFS /usr partition\n")
    return cache


def debugfs_seed_commands(root_img: Path, factory: Path, hash_file: Path,
                          machine_id: str) -> tuple[list[str], dict]:
    cmds = []
    shadow_src = factory / "shadow"
    shadow_tmp = TMP / "seed-shadow"
    root_hash = hash_file.read_text().strip()
    lines = []
    for line in shadow_src.read_text().splitlines():
        if line.startswith("root:"):
            fields = line.split(":")
            fields[1] = root_hash
            line = ":".join(fields)
        lines.append(line)
    shadow_tmp.write_text("\n".join(lines) + "\n")
    machine_tmp = TMP / "seed-machine-id"
    machine_tmp.write_text(machine_id + "\n")

    dirs = []
    files = []
    for p in sorted(factory.rglob("*")):
        rel = p.relative_to(factory)
        if p.is_dir():
            dirs.append((rel, p))
        elif p.is_file():
            files.append((rel, p))
    # Directories, parents first.
    for rel, p in sorted(dirs, key=lambda x: (len(x[0].parts), str(x[0]))):
        mode = 0o040000 | (p.stat().st_mode & 0o7777)
        cmds.append(f"mkdir /etc/{rel.as_posix()}")
        cmds.append(f"sif /etc/{rel.as_posix()} mode 0{mode:o}")
        cmds.append(f"sif /etc/{rel.as_posix()} uid 0")
        cmds.append(f"sif /etc/{rel.as_posix()} gid 0")
    for rel, p in sorted(files, key=lambda x: str(x[0])):
        if rel.as_posix() == ".complete":
            continue
        src = p
        if rel.as_posix() == "shadow":
            src = shadow_tmp
        mode = 0o100000 | (p.stat().st_mode & 0o7777)
        cmds.append(f"write {src} /etc/{rel.as_posix()}")
        cmds.append(f"sif /etc/{rel.as_posix()} mode 0{mode:o}")
        cmds.append(f"sif /etc/{rel.as_posix()} uid 0")
        cmds.append(f"sif /etc/{rel.as_posix()} gid 0")
    cmds.append(f"write {machine_tmp} /etc/machine-id")
    cmds.append("sif /etc/machine-id mode 0100444")
    cmds.append("sif /etc/machine-id uid 0")
    cmds.append("sif /etc/machine-id gid 0")
    # First-boot preset state is otherwise skipped when /etc is pre-seeded;
    # enable the serial/tty1 getty explicitly, matching the normal preset.
    cmds.extend([
        "mkdir /etc/systemd",
        "mkdir /etc/systemd/system",
        "mkdir /etc/systemd/system/getty.target.wants",
        "sif /etc/systemd mode 040755",
        "sif /etc/systemd/system mode 040755",
        "symlink /etc/systemd/system/getty.target.wants/getty@tty1.service /usr/lib/systemd/system/getty@tty1.service",
        "sif /etc/systemd/system/getty.target.wants mode 040755",
        "sif /etc/systemd/system/getty.target.wants/getty@tty1.service mode 0120777",
        "sif /etc/systemd/system/getty.target.wants/getty@tty1.service uid 0",
        "sif /etc/systemd/system/getty.target.wants/getty@tty1.service gid 0",
    ])
    return cmds, {"factory_files": len(files), "factory_dirs": len(dirs),
                  "machine_id": machine_id, "root_hash_injected": True}


def seed_ext4_overlay(overlay: Path, hash_file: Path) -> dict:
    budget("seed-ext4-overlay", 64 << 20, "factory /etc and root password hash in disposable overlay")
    seed_dir = TMP / "seed-ext4"
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    seed_dir.mkdir(parents=True)
    root_img = seed_dir / "root.img"
    image_opts = (
        f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},"
        f"file.driver=file,file.filename={O_F}"
    )
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         image_opts, str(root_img)], timeout=300)
    factory = factory_etc()
    machine_id = os.urandom(16).hex()
    cmds, meta = debugfs_seed_commands(root_img, factory, hash_file, machine_id)
    cmd_file = seed_dir / "debugfs.cmds"
    cmd_file.write_text("\n".join(cmds) + "\n")
    run(["debugfs", "-w", "-f", str(cmd_file), str(root_img)], timeout=300)
    # Rebuild the overlay root data from the seeded sparse image, leaving
    # everything outside the root partition at the O-F backing.
    with root_img.open("rb") as f:
        fd = f.fileno()
        pos = 0
        chunk_path = seed_dir / "chunk.bin"
        extents = 0
        copied = 0
        while True:
            try:
                data = os.lseek(fd, pos, os.SEEK_DATA)
            except OSError:
                break
            hole = os.lseek(fd, data, os.SEEK_HOLE)
            length = hole - data
            f.seek(data)
            payload = f.read(length)
            chunk_path.write_bytes(payload)
            run(["qemu-io", "-f", "qcow2", "-c",
                 f"write -s {chunk_path} {ROOT_OFFSET + data} {length}", str(overlay)],
                timeout=120)
            extents += 1
            copied += length
            pos = hole
    chunk_path.unlink(missing_ok=True)
    # Verify the root partition window against the seeded image.
    verify = seed_dir / "verify.img"
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},file.driver=qcow2,"
         f"file.file.driver=file,file.file.filename={overlay}", str(verify)], timeout=300)
    if sha256_file(verify) != sha256_file(root_img):
        raise SmokeError("seeded ext4 overlay root verification failed")
    meta.update({"extents_copied": extents, "bytes_copied": copied,
                 "root_sha256": sha256_file(root_img),
                 "overlay_sha256": sha256_file(overlay),
                 "overlay_allocated": overlay.stat().st_blocks * 512})
    (D1 / "seed-ext4.json").write_text(json.dumps(meta, indent=2) + "\n")
    shutil.rmtree(seed_dir)
    budget("seeded-ext4-overlay", 0, "seed image removed")
    return meta


def build_seeded_btrfs_image(hash_file: Path) -> Path:
    image = D1 / "btrfs-seeded.img"
    meta_path = D1 / "btrfs-seeded.json"
    if image.exists() and meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if sha256_file(image) == meta.get("image_sha256"):
            return image
    budget("seed-btrfs-image", 64 << 20, "new Btrfs root skeleton with factory /etc")
    seed_dir = TMP / "seed-btrfs"
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    seed_dir.mkdir(parents=True)
    root_img = seed_dir / "root-ext4.img"
    image_opts = (
        f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},"
        f"file.driver=file,file.filename={O_F}"
    )
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         image_opts, str(root_img)], timeout=300)
    factory = factory_etc()
    shadow_tmp = seed_dir / "shadow"
    root_hash = hash_file.read_text().strip()
    lines = []
    for line in (factory / "shadow").read_text().splitlines():
        if line.startswith("root:"):
            fields = line.split(":")
            fields[1] = root_hash
            line = ":".join(fields)
        lines.append(line)
    shadow_tmp.write_text("\n".join(lines) + "\n")
    machine_tmp = seed_dir / "machine-id"
    machine_id = os.urandom(16).hex()
    machine_tmp.write_text(machine_id + "\n")
    tree = seed_dir / "tree"
    script = seed_dir / "build.sh"
    script.write_text(f"""set -e
mkdir -p {tree}
debugfs -R "rdump / {tree}" {root_img} >/dev/null 2>&1
cp -a {factory}/. {tree}/etc/
cp {shadow_tmp} {tree}/etc/shadow
chmod 0600 {tree}/etc/shadow
cp {machine_tmp} {tree}/etc/machine-id
chmod 0444 {tree}/etc/machine-id
mkdir -p {tree}/etc/systemd/system/getty.target.wants
ln -sfn /usr/lib/systemd/system/getty@tty1.service {tree}/etc/systemd/system/getty.target.wants/getty@tty1.service
chown -R 0:0 {tree}
truncate -s 1073741824 {image}
mkfs.btrfs -f -L ladentra-root -d single -m dup -s 4096 -n 16384 -r {tree} {image}
""")
    run(["unshare", "-r", "bash", str(script)], timeout=300)
    chk = run(["btrfs", "check", "--readonly", "--force", str(image)], check=False, timeout=300)
    (D1 / "btrfs-seeded-check.txt").write_text(chk.stdout + chk.stderr)
    if chk.returncode != 0:
        raise SmokeError("seeded Btrfs image check failed")
    meta = {"image": str(image), "image_sha256": sha256_file(image),
            "size": image.stat().st_size, "allocated": image.stat().st_blocks * 512,
            "machine_id": machine_id, "factory_files": len(list(factory.rglob("*"))),
            "check": chk.stdout.splitlines()[-5:]}
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    shutil.rmtree(seed_dir)
    budget("seeded-btrfs-image", 0, "temporary tree removed")
    return image


def seed_btrfs_overlay(profile: str, overlay: Path, hash_file: Path) -> dict:
    budget(f"seed-btrfs-overlay-{profile}", 64 << 20, "zero and replace root partition in disposable overlay")
    image = build_seeded_btrfs_image(hash_file)
    run(["qemu-io", "-f", "qcow2", "-c",
         f"write -z {ROOT_OFFSET} {ROOT_SIZE}", str(overlay)], timeout=300)
    seed_dir = TMP / "seed-btrfs-write"
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    seed_dir.mkdir(parents=True)
    chunk_path = seed_dir / "chunk.bin"
    with image.open("rb") as f:
        fd = f.fileno()
        pos = 0
        extents = 0
        copied = 0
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
                 f"write -s {chunk_path} {ROOT_OFFSET + data} {length}", str(overlay)],
                timeout=120)
            extents += 1
            copied += length
            pos = hole
    chunk_path.unlink(missing_ok=True)
    verify = seed_dir / "verify.img"
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},file.driver=qcow2,"
         f"file.file.driver=file,file.file.filename={overlay}", str(verify)], timeout=300)
    if sha256_file(verify) != sha256_file(image):
        raise SmokeError(f"seeded {profile} Btrfs overlay root verification failed")
    meta = {"profile": profile, "image_sha256": sha256_file(image),
            "extents_copied": extents, "bytes_copied": copied,
            "overlay_sha256": sha256_file(overlay),
            "overlay_allocated": overlay.stat().st_blocks * 512,
            "machine_id": json.loads((D1 / "btrfs-seeded.json").read_text())["machine_id"]}
    (D1 / f"seed-{profile}.json").write_text(json.dumps(meta, indent=2) + "\n")
    shutil.rmtree(seed_dir)
    budget(f"seeded-btrfs-overlay-{profile}-done", 0, "verification image removed")
    return meta


def ensure_credentials(password_file: Path, hash_file: Path) -> None:
    """Write the root hash EXACTLY as sha512crypt bytes (no trailing LF).

    A trailing newline in the passwd.hashed-password.root credential makes
    glibc putspent() fail with EINVAL inside systemd-sysusers, aborting the
    whole account write phase (VM0-A-R1 root cause).  Validate before any
    QEMU launch and stop on violation.
    """
    if not password_file.is_file():
        raise SmokeError(f"password file missing: {password_file}")
    if hash_file.exists() and hash_file.stat().st_size > 0:
        try:
            validate_hash_bytes(hash_file.read_bytes())
        except ValueError as exc:
            raise SmokeError(f"invalid existing root password hash file: {exc}") from exc
        return
    password = password_file.read_text().strip()
    if not password:
        raise SmokeError("password file is empty")
    try:
        write_hash_file(hash_file, password)
    except (ValueError, RuntimeError) as exc:
        raise SmokeError(f"cannot generate root password hash: {exc}") from exc
    hash_file.chmod(0o600)


def profile_dir(profile: str) -> Path:
    return D1 / "runs" / profile


def profile_overlay(profile: str) -> Path:
    return profile_dir(profile) / "runtime.qcow2"


def profile_vars(profile: str) -> Path:
    return profile_dir(profile) / "OVMF_VARS.fd"


def prepare_profile(profile: str, fresh: bool = False, seed: bool = False,
                    hash_file: Path | None = None) -> None:
    p = PROFILES[profile]
    d = profile_dir(profile)
    d.mkdir(parents=True, exist_ok=True)
    overlay = profile_overlay(profile)
    vars_path = profile_vars(profile)
    if fresh:
        overlay.unlink(missing_ok=True)
        vars_path.unlink(missing_ok=True)
    created = False
    if not overlay.exists():
        budget(f"overlay-create-{profile}", 32 << 20, "empty runtime overlay")
        run(["qemu-img", "create", "-f", "qcow2", "-F", p["fmt"],
             "-b", str(p["base"].resolve()), str(overlay)])
        created = True
    if created and seed and profile == "ext4":
        if hash_file is None:
            raise SmokeError("seed requested without password hash file")
        seed_ext4_overlay(overlay, hash_file)
    if created and seed and profile in ("btrfs", "btrfs-zstd"):
        if hash_file is None:
            raise SmokeError("seed requested without password hash file")
        seed_btrfs_overlay(profile, overlay, hash_file)
    if not vars_path.exists():
        shutil.copyfile("/usr/share/edk2/x64/OVMF_VARS.4m.fd", vars_path)
    info = run(["qemu-img", "info", "--backing-chain", str(overlay)], check=False).stdout
    if str(p["base"].resolve()) not in info:
        raise SmokeError(f"{profile} overlay backing chain does not contain base")
    chk = run(["qemu-img", "check", str(overlay)], check=False)
    if chk.returncode != 0:
        raise SmokeError(f"{profile} overlay qemu-img check failed")


class D1VM(VM):
    def __init__(self, args, run_dir: Path, tooling: Path | None):
        super().__init__(args, run_dir, f"d1-{args.d1_profile}-boot{args.d1_boot}")
        self.tooling = tooling

    def start(self):
        self.started_at = time.monotonic()
        cmd = [
            self.args.qemu_binary, "-name", f"ladentra-fs0-d1-{self.args.d1_profile}-b{self.args.d1_boot}",
            "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={self.args.ovmf_code}",
            "-drive", f"if=pflash,format=raw,file={self.vars}",
            "-drive", f"id=d1root,file={self.overlay},if=none,format=qcow2,cache=writeback",
            "-device", "virtio-blk-pci,drive=d1root,serial=FS0D1ROOT",
            "-nic", "none", "-display", "none",
            "-chardev", f"socket,id=d1-serial,path={self.serial_path},server=on,wait=off",
            "-serial", "chardev:d1-serial",
            "-qmp", f"unix:{self.qmp_path},server=on,wait=off",
        ]
        if self.tooling is not None:
            cmd += [
                "-drive", f"id=d1tool,file={self.tooling},if=none,format=raw,readonly=on",
                "-device", "virtio-blk-pci,drive=d1tool,serial=FS0D1TOOL",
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


def transfer_guest(vm: D1VM, data: bytes) -> None:
    b64 = base64.b64encode(data).decode()
    rc, out = vm.command("rm -f /tmp/fs0-d1-guest.b64 /tmp/fs0-d1-guest.sh; echo CLEAN_OK", timeout=30)
    if rc != 0 or "CLEAN_OK" not in out:
        raise SmokeError("guest cleanup before transfer failed")
    for i in range(0, len(b64), 2048):
        rc, out = vm.command(f"printf '%s' '{b64[i:i+2048]}' >> /tmp/fs0-d1-guest.b64", timeout=30)
        if rc != 0:
            raise SmokeError(f"guest transfer chunk {i} failed")
    rc, out = vm.command(
        "base64 -d /tmp/fs0-d1-guest.b64 > /tmp/fs0-d1-guest.sh && "
        "chmod +x /tmp/fs0-d1-guest.sh && bash -n /tmp/fs0-d1-guest.sh && echo SCRIPT_OK",
        timeout=60,
    )
    if rc != 0 or "SCRIPT_OK" not in out:
        raise SmokeError(f"guest script install failed: rc={rc} {out[-500:]}")


def parse_guest_results(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[0] == "D1":
            out[parts[1]] = parts[2]
    return out


def boot_summary(profile: str, boot: int, results: dict, rc: int, boot_seconds: float,
                 login_seconds: float, shutdown_seconds: float, qmp_event, qemu_exit,
                 image_sha_before: str, image_sha_after: str,
                 require_shutdown: bool = True) -> dict:
    checks = []
    def add(name, ok, detail=""):
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": str(detail)})

    add("guest.script", rc == 0, f"rc={rc}")
    add("guest.result", str(results.get("RESULT", "")).startswith("PASS"),
        results.get("RESULT", "missing"))
    add("root.fstype", results.get("root.fstype") == PROFILES[profile]["fstype"],
        results.get("root.fstype"))
    add("root.capacity", results.get("root.capacity_ok") == "yes", results.get("root.capacity_ok"))
    add("root.options", bool(results.get("root.options")), results.get("root.options"))
    if profile == "btrfs-zstd":
        add("root.compress", "compress=zstd:3" in results.get("root.options", ""),
            results.get("root.options"))
    add("system.failed", results.get("system.failed_units") == "0", results.get("system.failed_units"))
    add("system.health", results.get("system.health") in ("active/success", "inactive/success"),
        results.get("system.health"))
    add("system.usr-ro", results.get("system.usr_ro") == "yes", results.get("system.usr_ro"))
    add("system.usrhash", results.get("system.usrhash") == USRHASH, results.get("system.usrhash"))
    add("system.verity", USRHASH in results.get("system.verity", ""), "dm-verity usr")
    add("system.machine-id", bool(re.fullmatch(r"[0-9a-f]{32}", results.get("system.machine_id", ""))),
        results.get("system.machine_id"))
    add("image.sha256", image_sha_before == image_sha_after,
        f"{image_sha_before}->{image_sha_after}")
    if require_shutdown:
        add("qemu.exit", qemu_exit == 0, qemu_exit)
        add("qmp.shutdown", bool(qmp_event and qmp_event.get("data", {}).get("guest") is True),
            json.dumps(qmp_event))
        add("shutdown.within-30s", shutdown_seconds <= 30, f"{shutdown_seconds:.3f}")

    if boot == 1:
        add("save.s0", results.get("s1.differs", "").startswith("PASS"),
            results.get("s1.differs"))
        add("restore.matches-s0", results.get("restore.matches_s0", "").startswith("PASS"),
            results.get("restore.matches_s0"))
        add("restore.write", results.get("restore.write", "").startswith("PASS"),
            results.get("restore.write"))
        add("restore.s0-unchanged", results.get("restore.s0_unchanged", "").startswith("PASS"),
            results.get("restore.s0_unchanged"))
        add("restore.s1-preserved", results.get("restore.s1_preserved", "").startswith("PASS"),
            results.get("restore.s1_preserved"))
        if profile == "ext4":
            add("ext4.archive", results.get("ext4.archive", "").startswith("PASS"),
                results.get("ext4.archive"))
            add("ext4.archive-preserved", results.get("ext4.archive_preserved", "").startswith("PASS"),
                results.get("ext4.archive_preserved"))
            for key in ("neg.ext4.truncated", "neg.ext4.truncated_valid_checksum",
                        "neg.ext4.corrupt", "neg.ext4.missing_checksum",
                        "neg.ext4.missing_archive"):
                add(key, results.get(key, "").startswith("PASS"), results.get(key))
        else:
            add("btrfs.snapshot", results.get("btrfs.snapshot_manifest", "").startswith("PASS"),
                results.get("btrfs.snapshot_manifest"))
            add("btrfs.readonly", results.get("btrfs.s0.ro") == "true",
                results.get("btrfs.s0.ro"))
            add("btrfs.nested-scope", results.get("btrfs.nested_scope", "").startswith("PASS"),
                results.get("btrfs.nested_scope"))
            add("btrfs.restore", results.get("btrfs.restore", "").startswith("PASS"),
                results.get("btrfs.restore"))
            add("btrfs.nested-demo", results.get("btrfs.nested_demo", "").startswith("PASS"),
                results.get("btrfs.nested_demo"))
            add("btrfs.restore-readonly", results.get("btrfs.s0_preserved", "").startswith("PASS"),
                results.get("btrfs.s0_preserved"))
            add("restore.s0-readonly", results.get("restore.s0_readonly", "").startswith("PASS"),
                results.get("restore.s0_readonly"))
            for key in ("neg.btrfs.readonly_write", "neg.btrfs.missing",
                        "neg.btrfs.wrong_uuid", "neg.btrfs.manifest_mismatch"):
                add(key, results.get(key, "").startswith("PASS"), results.get(key))
            for key in ("neg.btrfs.neg-restore-missing", "neg.btrfs.neg-restore-wrong-uuid",
                        "neg.btrfs.neg-restore-manifest"):
                add(key, results.get(key, "").startswith("PASS"), results.get(key))
    else:
        for key in ("boot2.machine_id", "boot2.accounts", "boot2.root_shadow",
                    "boot2.s0_manifest", "boot2.s1_manifest", "boot2.s1_tree",
                    "boot2.restored_manifest", "boot2.restored_tree", "boot2.restored_write_marker",
                    "boot2.restored_write", "boot2.s0_after_write", "boot2.neg_targets",
                    "boot2.journal_previous", "boot2.journal_both_boots"):
            add(key, results.get(key, "").startswith("PASS"), results.get(key))
        if profile == "ext4":
            add("boot2.archive", results.get("boot2.archive", "").startswith("PASS"),
                results.get("boot2.archive"))
        else:
            for key in ("boot2.snapshot_identity", "boot2.snapshot_ro", "boot2.restore_writable",
                        "boot2.restore_parent", "boot2.snapshot_manifest"):
                add(key, results.get(key, "").startswith("PASS"), results.get(key))
            if profile == "btrfs-zstd":
                add("boot2.zstd_extents", results.get("boot2.zstd_extents", "").startswith("PASS"),
                    results.get("boot2.zstd_extents"))

    verdict = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
    return {
        "profile": profile, "boot": boot, "verdict": verdict,
        "boot_seconds": boot_seconds, "login_seconds": login_seconds,
        "shutdown_host_seconds": shutdown_seconds,
        "qmp_shutdown": qmp_event, "qemu_exit": qemu_exit,
        "checks": checks, "results": results,
        "image_sha256_before": image_sha_before, "image_sha256_after": image_sha_after,
        "finished_utc": now_utc(),
    }


def extract_journal(profile: str, overlay: Path, machine_id: str, boot_dir: Path) -> dict:
    budget(f"journal-extract-{profile}", 80 << 20, "root partition and journal only")
    root_img = boot_dir / "offline-root.img"
    root_img.unlink(missing_ok=True)
    image_opts = (
        f"driver=raw,offset={ROOT_OFFSET},size={ROOT_SIZE},"
        f"file.driver=qcow2,file.file.driver=file,file.file.filename={overlay}"
    )
    run(["qemu-img", "convert", "-O", "raw", "-S", "64k", "--image-opts",
         image_opts, str(root_img)], timeout=300)
    info = {"profile": profile, "root_image_bytes": root_img.stat().st_size,
            "root_image_allocated": root_img.stat().st_blocks * 512}
    journal_path = boot_dir / "journal-extract"
    if journal_path.exists():
        shutil.rmtree(journal_path)
    journal_path.mkdir(parents=True)
    if PROFILES[profile]["fstype"] == "ext4":
        ls = run(["debugfs", "-R", "ls -l /var/log/journal", str(root_img)], check=False).stdout
        info["debugfs_journal_listing"] = ls
        candidates = re.findall(r"\b([0-9a-f]{32})\b", ls)
        jid = machine_id if machine_id in candidates else (candidates[0] if candidates else machine_id)
        dest = journal_path / "system.journal"
        dump = run(["debugfs", "-R", f"dump /var/log/journal/{jid}/system.journal {dest}", str(root_img)],
                   check=False)
        info["debugfs_dump"] = dump.stdout + dump.stderr
        if not dest.exists():
            raise SmokeError(f"journal dump failed for {profile}: {info['debugfs_dump']}")
        fsck = run(["e2fsck", "-fn", str(root_img)], check=False, timeout=120)
        (boot_dir / "offline-e2fsck.txt").write_text(fsck.stdout + fsck.stderr)
        info["e2fsck_rc"] = fsck.returncode
    else:
        restore = boot_dir / "btrfs-restore"
        if restore.exists():
            shutil.rmtree(restore)
        restore.mkdir()
        rr = run(["btrfs", "restore", "--path-regex",
                  r"^/(|var(|/log(|/journal(|/.*))))$", "-i", "-m", "-S", "-x",
                  str(root_img), str(restore)], check=False, timeout=300)
        info["btrfs_restore_rc"] = rr.returncode
        found = list((restore / "var/log/journal").glob("*/system.journal")) if (restore / "var/log/journal").exists() else []
        if not found:
            raise SmokeError(f"btrfs journal restore failed for {profile}: {rr.stderr[-500:]}")
        shutil.copy2(found[0], journal_path / "system.journal")
        check = run(["btrfs", "check", "--readonly", "--force", str(root_img)],
                    check=False, timeout=300)
        (boot_dir / "offline-btrfs-check.txt").write_text(check.stdout + check.stderr)
        info["btrfs_check_rc"] = check.returncode
        dump = run(["btrfs", "inspect-internal", "dump-tree", "-t", "5", str(root_img)],
                   check=False, timeout=300)
        (boot_dir / "btrfs-dump-tree.txt").write_text(dump.stdout)
        info["btrfs_dump_tree_rc"] = dump.returncode
        shutil.rmtree(restore)

    journal = journal_path / "system.journal"
    listing = run(["journalctl", "--file", str(journal), "--list-boots", "--no-pager"], check=False)
    (boot_dir / "journal-list-boots.txt").write_text(listing.stdout + listing.stderr)
    full = run(["journalctl", "--file", str(journal), "-o", "short-unix", "--no-pager"], check=False)
    (boot_dir / "journal-all.txt").write_text(full.stdout + full.stderr)
    lines = full.stdout.splitlines()
    boots = []
    for line in listing.stdout.splitlines():
        m = re.match(r"\s*(-?\d+)\s+([0-9a-f]{32})\s+", line)
        if m:
            boots.append({"idx": int(m.group(1)), "boot_id": m.group(2), "line": line})
    shutdowns = []
    pending = None
    for line in lines:
        if "poweroff requested" in line:
            pending = {"requested": float(line.split()[0])}
        elif "Reached target Shutdown" in line and pending is not None:
            pending["reached"] = float(line.split()[0])
        elif "Journal stopped" in line and pending is not None and "reached" in pending:
            pending["stopped"] = float(line.split()[0])
            pending["poweroff_interval_seconds"] = round(pending["stopped"] - pending["reached"], 6)
            shutdowns.append(pending)
            pending = None
    info["boots"] = boots
    info["shutdowns"] = shutdowns
    (boot_dir / "journal-analysis.json").write_text(json.dumps(info, indent=2) + "\n")
    root_img.unlink(missing_ok=True)
    budget(f"journal-extracted-{profile}", 0, "temporary root image removed")
    return info


def run_boot(profile: str, boot: int, password_file: Path, hash_file: Path,
             tooling: dict, state: dict) -> dict:
    p = PROFILES[profile]
    overlay = profile_overlay(profile)
    vars_path = profile_vars(profile)
    boot_dir = profile_dir(profile) / f"boot{boot}"
    boot_dir.mkdir(parents=True, exist_ok=True)
    summary_path = boot_dir / "summary.json"
    if summary_path.exists():
        old = json.loads(summary_path.read_text())
        if old.get("verdict") == "PASS":
            return old
    if len(state["launches"]) >= LAUNCH_LIMIT:
        raise SmokeError(f"QEMU launch limit reached: {len(state['launches'])}/{LAUNCH_LIMIT}")
    budget(f"qemu-{profile}-boot{boot}", 128 << 20, "guest writes and journal")
    image_before = sha256_file(p["base"])
    guest_script = (Path(__file__).resolve().parent / "fs0_d1_guest.sh").read_bytes()
    args = argparse.Namespace(
        image=p["base"], overlay=overlay, ovmf_vars_state=vars_path,
        ovmf_vars=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
        ovmf_code=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"),
        root_password_hash_file=hash_file if boot == 1 else None,
        qemu_binary="qemu-system-x86_64", qemu_img="qemu-img",
        d1_profile=profile, d1_boot=boot,
    )
    vm = D1VM(args, boot_dir, Path(tooling["path"]) if profile != "ext4" else None)
    vm.stream.keep = 8_000_000
    launch = {"profile": profile, "boot": boot, "started_utc": now_utc(),
              "qemu_pid": None, "status": "started"}
    state["launches"].append(launch)
    save_state(state)
    summary = None
    try:
        vm.prepare()
        vm.start()
        launch["qemu_pid"] = vm.proc.pid
        if not vm.wait(r"login:\s*$", 120, description="login prompt"):
            raise SmokeError("login prompt not reached")
        boot_seconds = vm.elapsed()
        login_seconds = vm.login(password_file.read_text().strip(), 120)
        transfer_guest(vm, guest_script)
        rc, out = vm.command(f"/tmp/fs0-d1-guest.sh {profile} boot{boot}", timeout=900)
        (boot_dir / "guest-results.txt").write_text(out)
        results = parse_guest_results(out)
        vm.command("sync", 60)
        t0 = time.monotonic()
        shutdown_seconds = vm.shutdown_and_wait("systemctl poweroff", 60)
        qmp_event = vm.shutdown_event()
        qemu_exit = vm.qemu_exit
        image_after = sha256_file(p["base"])
        summary = boot_summary(profile, boot, results, rc, boot_seconds, login_seconds,
                               shutdown_seconds, qmp_event, qemu_exit, image_before, image_after)
        summary["launch"] = launch
        summary["tooling"] = tooling
        summary["overlay"] = str(overlay)
        summary["overlay_allocated_bytes"] = overlay.stat().st_blocks * 512
        summary["overlay_size_bytes"] = overlay.stat().st_size
        summary["vars"] = str(vars_path)
        (boot_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        launch["status"] = summary["verdict"]
        launch["finished_utc"] = now_utc()
        launch["shutdown_host_seconds"] = shutdown_seconds
        launch["qmp_shutdown"] = qmp_event
        save_state(state)
        if summary["verdict"] != "PASS":
            failed = [c for c in summary["checks"] if c["status"] == "FAIL"]
            raise SmokeError(f"{profile} boot{boot} FAIL: {failed}")
        return summary
    except Exception:
        if summary is None:
            launch["status"] = "FAIL"
            launch["finished_utc"] = now_utc()
            save_state(state)
        try:
            vm.save_logs(password_file.read_text().strip())
        except Exception:
            pass
        raise
    finally:
        vm.close()
        budget(f"qemu-{profile}-boot{boot}-done", 0, "overlay retained")


def run_pair(profile: str, password_file: Path, tooling: dict, state: dict) -> tuple[dict, dict]:
    """Boot1 -> in-guest reboot -> boot2 in one QEMU launch.

    Used for the Btrfs profiles to stay inside the eight-launch budget while
    still verifying persistence across a real reboot of the same overlay.
    The seeded root already has a crypt root password and machine-id, so no
    credential is injected on either boot.
    """
    p = PROFILES[profile]
    run_dir = profile_dir(profile)
    boot1_dir = run_dir / "boot1"
    boot2_dir = run_dir / "boot2"
    boot1_dir.mkdir(parents=True, exist_ok=True)
    boot2_dir.mkdir(parents=True, exist_ok=True)
    s1_path = boot1_dir / "summary.json"
    s2_path = boot2_dir / "summary.json"
    if s1_path.exists() and s2_path.exists():
        a = json.loads(s1_path.read_text())
        b = json.loads(s2_path.read_text())
        if a.get("verdict") == "PASS" and b.get("verdict") == "PASS":
            return a, b
    if len(state["launches"]) >= LAUNCH_LIMIT:
        raise SmokeError(f"QEMU launch limit reached: {len(state['launches'])}/{LAUNCH_LIMIT}")
    budget(f"qemu-pair-{profile}", 192 << 20, "two guest boots in one QEMU process")
    image_before = sha256_file(p["base"])
    guest_script = (Path(__file__).resolve().parent / "fs0_d1_guest.sh").read_bytes()
    args = argparse.Namespace(
        image=p["base"], overlay=profile_overlay(profile), ovmf_vars_state=profile_vars(profile),
        ovmf_vars=Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd"),
        ovmf_code=Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd"),
        root_password_hash_file=None,
        qemu_binary="qemu-system-x86_64", qemu_img="qemu-img",
        d1_profile=profile, d1_boot="1+2",
    )
    vm = D1VM(args, run_dir, Path(tooling["path"]))
    vm.stream.keep = 16_000_000
    launch = {"profile": profile, "boot": "1+2", "started_utc": now_utc(),
              "qemu_pid": None, "status": "started", "credential_injected": False}
    state["launches"].append(launch)
    save_state(state)
    password = password_file.read_text().strip()
    summary1 = summary2 = None
    try:
        vm.prepare()
        vm.start()
        launch["qemu_pid"] = vm.proc.pid
        if not vm.wait(r"login:\s*$", 120, description="login prompt boot1"):
            raise SmokeError("boot1 login prompt not reached")
        boot1_seconds = vm.elapsed()
        login1_seconds = vm.login(password, 120)
        transfer_guest(vm, guest_script)
        rc, out = vm.command(f"/tmp/fs0-d1-guest.sh {profile} boot1", timeout=900)
        (boot1_dir / "guest-results.txt").write_text(out)
        results1 = parse_guest_results(out)
        vm.command("sync", 60)
        image_after1 = sha256_file(p["base"])
        summary1 = boot_summary(profile, 1, results1, rc, boot1_seconds, login1_seconds,
                                0.0, None, None, image_before, image_after1,
                                require_shutdown=False)
        summary1["launch"] = launch
        summary1["tooling"] = tooling
        summary1["overlay"] = str(profile_overlay(profile))
        summary1["overlay_allocated_bytes"] = profile_overlay(profile).stat().st_blocks * 512
        summary1["overlay_size_bytes"] = profile_overlay(profile).stat().st_size
        summary1["pair_member"] = "boot1"
        (boot1_dir / "summary.json").write_text(json.dumps(summary1, indent=2) + "\n")
        if summary1["verdict"] != "PASS":
            failed = [c for c in summary1["checks"] if c["status"] == "FAIL"]
            raise SmokeError(f"{profile} boot1 FAIL: {failed}")

        # A real guest reboot; the QEMU process and runtime overlay persist.
        reboot_at = time.monotonic()
        reboot_start = len(vm.stream.visible)
        vm.send("sync; systemctl reboot\n")
        if not vm.wait(r"login:\s*$", 150, start=reboot_start, description="login prompt after reboot"):
            raise SmokeError("boot2 login prompt not reached after reboot")
        boot2_seconds = time.monotonic() - reboot_at
        vm.login(password, 120)
        login2_seconds = time.monotonic() - reboot_at
        transfer_guest(vm, guest_script)
        rc, out = vm.command(f"/tmp/fs0-d1-guest.sh {profile} boot2", timeout=900)
        (boot2_dir / "guest-results.txt").write_text(out)
        results2 = parse_guest_results(out)
        vm.command("sync", 60)
        shutdown_seconds = vm.shutdown_and_wait("systemctl poweroff", 60)
        qmp_event = vm.shutdown_event()
        qemu_exit = vm.qemu_exit
        image_after2 = sha256_file(p["base"])
        summary2 = boot_summary(profile, 2, results2, rc, boot2_seconds, login2_seconds,
                                shutdown_seconds, qmp_event, qemu_exit,
                                image_before, image_after2, require_shutdown=True)
        summary2["launch"] = launch
        summary2["tooling"] = tooling
        summary2["overlay"] = str(profile_overlay(profile))
        summary2["overlay_allocated_bytes"] = profile_overlay(profile).stat().st_blocks * 512
        summary2["overlay_size_bytes"] = profile_overlay(profile).stat().st_size
        summary2["pair_member"] = "boot2"
        (boot2_dir / "summary.json").write_text(json.dumps(summary2, indent=2) + "\n")
        launch["status"] = "PASS" if summary2["verdict"] == "PASS" else "FAIL"
        launch["finished_utc"] = now_utc()
        launch["boot1_seconds"] = boot1_seconds
        launch["boot2_seconds"] = boot2_seconds
        launch["shutdown_host_seconds"] = shutdown_seconds
        launch["qmp_shutdown"] = qmp_event
        save_state(state)
        if summary2["verdict"] != "PASS":
            failed = [c for c in summary2["checks"] if c["status"] == "FAIL"]
            raise SmokeError(f"{profile} boot2 FAIL: {failed}")
        return summary1, summary2
    except Exception:
        if launch["status"] == "started":
            launch["status"] = "FAIL"
            launch["finished_utc"] = now_utc()
            save_state(state)
        try:
            vm.save_logs(password)
        except Exception:
            pass
        raise
    finally:
        vm.close()
        budget(f"qemu-pair-{profile}-done", 0, "overlay retained")


def main(argv=None):
    ap = argparse.ArgumentParser(description="LAD-FS0-D1 runner")
    ap.add_argument("--password-file", type=Path,
                    default=ROOT / "build/private-runtime-test-wsl-r8b/secrets/root-password")
    ap.add_argument("--root-password-hash-file", type=Path,
                    default=D1 / "private/root-password-hash")
    ap.add_argument("--profiles", default="ext4,btrfs,btrfs-zstd")
    ap.add_argument("--boots", default="1,2")
    ap.add_argument("--fresh", action="store_true", help="recreate runtime overlays")
    ap.add_argument("--no-seed-firstboot", action="store_true",
                    help="do not pre-seed ext4 /etc factory state")
    ap.add_argument("--pair", action="store_true",
                    help="run Btrfs boot1 and an in-guest reboot/boot2 in one QEMU launch")
    ap.add_argument("--skip-preflight", action="store_true")
    args = ap.parse_args(argv)

    for d in (D1, TMP):
        d.mkdir(parents=True, exist_ok=True)
    if not args.skip_preflight:
        preflight()
    ensure_credentials(args.password_file, args.root_password_hash_file)
    tooling = prepare_tooling()
    state = load_state()
    profiles = [x.strip() for x in args.profiles.split(",") if x.strip()]
    boots = [int(x) for x in args.boots.split(",") if x.strip()]
    for profile in profiles:
        if profile not in PROFILES:
            raise SystemExit(f"unknown profile: {profile}")
        prepare_profile(profile, fresh=args.fresh, seed=not args.no_seed_firstboot,
                        hash_file=args.root_password_hash_file)
        if args.pair and profile in ("btrfs", "btrfs-zstd"):
            if boots != [1, 2]:
                raise SystemExit("--pair requires --boots 1,2")
            print(f"RUN {profile} boot1+reboot+boot2 (launches {len(state['launches'])}/{LAUNCH_LIMIT})", flush=True)
            summary1, summary2 = run_pair(profile, args.password_file, tooling, state)
            info = extract_journal(profile, profile_overlay(profile),
                                   summary2["results"].get("system.machine_id", ""),
                                   profile_dir(profile) / "boot2")
            summary1["journal"] = info
            summary2["journal"] = info
            (profile_dir(profile) / "boot1" / "summary.json").write_text(json.dumps(summary1, indent=2) + "\n")
            (profile_dir(profile) / "boot2" / "summary.json").write_text(json.dumps(summary2, indent=2) + "\n")
            continue
        for boot in boots:
            print(f"RUN {profile} boot{boot} (launches {len(state['launches'])}/{LAUNCH_LIMIT})", flush=True)
            run_boot(profile, boot, args.password_file, args.root_password_hash_file, tooling, state)
            if boot == 2:
                summary = json.loads((profile_dir(profile) / "boot2" / "summary.json").read_text())
                info = extract_journal(profile, profile_overlay(profile),
                                       summary["results"].get("system.machine_id", ""),
                                       profile_dir(profile) / "boot2")
                summary["journal"] = info
                (profile_dir(profile) / "boot2" / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print("D1_RUNS_COMPLETE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
