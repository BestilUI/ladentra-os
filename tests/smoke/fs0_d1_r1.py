#!/usr/bin/env python3
"""LAD-FS0-D1-R1 runner: Btrfs and Btrfs Zstd snapshot/restore only.

All R1 evidence lives under build/fs0/d1/r1/. The verified D1 tooling payload
and the pristine seeded runtime overlays in build/fs0/d1/runs/ are reused
read-only: seeded overlays are copied into r1/runs/ (plain file copy keeps the
absolute backing chain) so a failed attempt never destroys the pristine seed.

Budget for R1: 4 planned QEMU launches (btrfs boot1/boot2, btrfs-zstd
boot1/boot2 as separate launches on the same per-profile overlay), up to 6
additional launches for justified harness fixes. One VM at a time. Ext4 is
not retested.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
R1 = ROOT / "build/fs0/d1/r1"
ORIG = ROOT / "build/fs0/d1"

os.environ["FS0_D1_OUT"] = str(R1)
os.environ["FS0_D1_LAUNCH_LIMIT"] = "10"
os.environ["FS0_D1_PLANNED"] = "4"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d1 as d1  # noqa: E402

PASSWORD_FILE = ROOT / "build/private-runtime-test-wsl-r8b/secrets/root-password"
HASH_FILE = ORIG / "private/root-password-hash"
SEEDED = {
    "btrfs": ORIG / "runs/btrfs/runtime.qcow2",
    "btrfs-zstd": ORIG / "runs/btrfs-zstd/runtime.qcow2",
}
SEEDED_SHA = {
    "btrfs": "a1e224a83c68fb8fea3740c39f488622985cad36e9ae0fbc9b7bf9a77f678c3e",
    "btrfs-zstd": "2563feedcdd96f8209210b3c682216980385e2f552f1c4db11155b14edc0a362",
}
TOOLING_SHA_ORIGINAL = "158e958e3080acfd217354afe14c61d01bf1bcf673c5b2660cf2eacd20a191d5"
# Deviation recorded 2026-12-09 during R1 prepare: the first R1 prepare run
# rebuilt the payload in place (digest lookup followed the R1 output dir).
# File contents are identical (tooling-manifest.json in the D1 root and in
# r1/ are byte-identical; provenance differs only in created_utc; e2fsck
# clean); only ext4 image metadata differs. The R1 boots use a copy of this
# rebuilt image in r1/, verified by the hash below. The original D1 hash
# remains recorded in the D1 summaries and tooling-sha256.txt.
TOOLING_SHA = "891b645ace55bddb45409ac2c09069e17c1cab347f845c9505523253e7849896"
C1_SHA = d1.C1_SHA
C2_SHA = d1.C2_SHA


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def du(path: Path) -> int:
    return d1.du_bytes(path)


def verify_sources() -> dict:
    facts = {"time_utc": d1.now_utc(), "sources": {}}
    expected = {
        "c1": (d1.C1, C1_SHA),
        "c2": (d1.C2, C2_SHA),
        "tooling": (d1.TOOLING, TOOLING_SHA),
        "seeded-btrfs": (SEEDED["btrfs"], SEEDED_SHA["btrfs"]),
        "seeded-btrfs-zstd": (SEEDED["btrfs-zstd"], SEEDED_SHA["btrfs-zstd"]),
    }
    for name, (path, want) in expected.items():
        got = sha256(path)
        facts["sources"][name] = {"path": str(path), "expected": want, "actual": got,
                                  "ok": got == want, "size": path.stat().st_size}
        if got != want:
            raise SystemExit(f"source SHA-256 mismatch: {name} {got} != {want}")
    for name, base in (("c1", d1.C1), ("c2", d1.C2),
                       ("seeded-btrfs", SEEDED["btrfs"]),
                       ("seeded-btrfs-zstd", SEEDED["btrfs-zstd"])):
        info = d1.run(["qemu-img", "info", "--backing-chain", str(base)], check=False).stdout
        facts[f"{name}_backing_chain"] = info
        if "ladentra-l0-o-f.raw" not in info:
            raise SystemExit(f"{name} backing chain does not reach O-F")
        chk = d1.run(["qemu-img", "check", str(base)], check=False)
        facts[f"{name}_qemu_img_check_rc"] = chk.returncode
        if chk.returncode != 0:
            raise SystemExit(f"{name} qemu-img check failed")
    facts["tooling_deviation"] = {
        "original_d1_sha256": TOOLING_SHA_ORIGINAL,
        "current_image_sha256": facts["sources"]["tooling"]["actual"],
        "note": "payload rebuilt once during first R1 prepare (digest path bug), "
                "content manifest byte-identical to D1 tooling-manifest.json, "
                "provenance differs only in created_utc; R1 uses r1/ copy",
    }
    facts["r1_allocated_bytes_before"] = du(R1)
    facts["c_free_bytes"] = d1.df_c()
    facts["vhdx_bytes"] = d1.vhdx_bytes()
    facts["data_limit_bytes"] = d1.DATA_LIMIT
    facts["launch_budget"] = {"planned": 4, "max_total": 10}
    facts["original_d1_launches"] = len(
        json.loads((ORIG / "state.json").read_text()).get("launches", []))
    return facts


def prepare() -> dict:
    R1.mkdir(parents=True, exist_ok=True)
    (R1 / "runs").mkdir(exist_ok=True)
    facts = verify_sources()
    copied = {}
    for profile in ("btrfs", "btrfs-zstd"):
        dest_dir = R1 / "runs" / profile
        dest_dir.mkdir(parents=True, exist_ok=True)
        overlay = dest_dir / "runtime.qcow2"
        vars_path = dest_dir / "OVMF_VARS.fd"
        if not overlay.exists():
            d1.budget(f"r1-seed-copy-{profile}", 64 << 20,
                      "copy of verified seeded runtime overlay")
            shutil.copy2(SEEDED[profile], overlay)
            copied[profile] = "copied"
        else:
            copied[profile] = "present"
        # Verify copy integrity only while pristine (before any boot writes).
        boot1 = dest_dir / "boot1" / "summary.json"
        if not boot1.exists():
            got = sha256(overlay)
            if got != SEEDED_SHA[profile]:
                raise SystemExit(f"r1 {profile} overlay copy SHA mismatch: {got}")
        if not vars_path.exists():
            shutil.copyfile("/usr/share/edk2/x64/OVMF_VARS.4m.fd", vars_path)
        info = d1.run(["qemu-img", "info", "--backing-chain", str(overlay)],
                      check=False).stdout
        base = d1.PROFILES[profile]["base"].resolve()
        if str(base) not in info:
            raise SystemExit(f"r1 {profile} overlay backing missing {base}")
        chk = d1.run(["qemu-img", "check", str(overlay)], check=False)
        if chk.returncode != 0:
            raise SystemExit(f"r1 {profile} overlay qemu-img check failed")
        copied[profile + "_overlay_sha256"] = sha256(overlay)
        copied[profile + "_allocated"] = overlay.stat().st_blocks * 512
    facts["overlay_copies"] = copied
    # R1-local tooling copy (rebuilt payload, see TOOLING_SHA note). Its
    # digest/manifest/provenance files already live in r1/ from the rebuild.
    r1_tooling = R1 / "tooling-ext4.img"
    if not r1_tooling.exists():
        d1.budget("r1-tooling-copy", 32 << 20, "copy of current tooling payload image")
        shutil.copy2(d1.TOOLING, r1_tooling)
    if sha256(r1_tooling) != TOOLING_SHA:
        raise SystemExit("r1 tooling copy SHA mismatch")
    d1.TOOLING = r1_tooling
    facts["tooling_r1_copy"] = str(r1_tooling)
    facts["r1_allocated_bytes_after_prepare"] = du(R1)
    (R1 / "preflight-r1.json").write_text(json.dumps(facts, indent=2) + "\n")
    tooling = d1.prepare_tooling()
    if tooling.get("sha256") != TOOLING_SHA:
        raise SystemExit("tooling payload SHA mismatch after prepare_tooling")
    if not tooling.get("reused"):
        raise SystemExit("tooling was rebuilt again; refusing to proceed")
    facts["tooling"] = {"path": tooling["path"], "sha256": tooling["sha256"],
                        "reused": tooling.get("reused")}
    (R1 / "preflight-r1.json").write_text(json.dumps(facts, indent=2) + "\n")
    return facts


def archive_failed(profile: str, boot: int) -> Path | None:
    boot_dir = R1 / "runs" / profile / f"boot{boot}"
    summary = boot_dir / "summary.json"
    if not summary.exists():
        return None
    try:
        verdict = json.loads(summary.read_text()).get("verdict")
    except (OSError, ValueError):
        verdict = "unreadable"
    if verdict == "PASS":
        return None
    attempts = R1 / "attempts"
    attempts.mkdir(parents=True, exist_ok=True)
    existing = sorted(attempts.glob(f"{profile}-boot{boot}-*"))
    seq = len(existing) + 1
    dest = attempts / f"{profile}-boot{boot}-{seq}-{d1.now_utc().replace(':', '')}"
    shutil.move(str(boot_dir), str(dest))
    (dest / "archive-note.txt").write_text(
        f"archived failed r1 attempt before relaunch; prior verdict={verdict}\n")
    print(f"ARCHIVED {boot_dir} -> {dest}", flush=True)
    return dest


def run_one(profile: str, boot: int) -> dict:
    if profile == "ext4":
        raise SystemExit("ext4 is accepted separately and must not be retested in R1")
    if profile not in ("btrfs", "btrfs-zstd"):
        raise SystemExit(f"unknown profile: {profile}")
    facts_path = R1 / "preflight-r1.json"
    if not facts_path.exists():
        prepare()
    d1.ensure_credentials(PASSWORD_FILE, HASH_FILE)
    r1_tooling = R1 / "tooling-ext4.img"
    if r1_tooling.exists():
        if sha256(r1_tooling) != TOOLING_SHA:
            raise SystemExit("r1 tooling copy SHA mismatch")
        d1.TOOLING = r1_tooling
    tooling = d1.prepare_tooling()
    if tooling.get("sha256") != TOOLING_SHA or not tooling.get("reused"):
        raise SystemExit("tooling payload is not the verified reused R1 copy")
    state = d1.load_state()
    boot_dir = R1 / "runs" / profile / f"boot{boot}"
    summary_path = boot_dir / "summary.json"
    if summary_path.exists():
        old = json.loads(summary_path.read_text())
        if old.get("verdict") == "PASS":
            print(f"CACHED PASS {profile} boot{boot} (no launch)", flush=True)
            return old
    if len(state.get("launches", [])) >= d1.LAUNCH_LIMIT:
        raise SystemExit(
            f"R1 launch limit reached: {len(state['launches'])}/{d1.LAUNCH_LIMIT}")
    archive_failed(profile, boot)
    n = len(state.get("launches", [])) + 1
    planned = "planned" if n <= 4 else "extra"
    print(f"RUN r1 #{n} ({planned}) {profile} boot{boot}", flush=True)
    d1.budget(f"r1-{profile}-boot{boot}", 128 << 20, "guest writes and journal")
    summary = d1.run_boot(profile, boot, PASSWORD_FILE, HASH_FILE, tooling, state)
    print(f"RESULT {profile} boot{boot} {summary['verdict']} "
          f"checks={sum(1 for c in summary['checks'] if c['status'] == 'PASS')}"
          f"/{len(summary['checks'])}", flush=True)
    return summary


def reseed(profile: str) -> dict:
    """Archive a failed pair (boot dirs + overlay) and install a fresh copy
    of the pristine seeded overlay. Used only after a diagnosed failure."""
    if profile not in ("btrfs", "btrfs-zstd"):
        raise SystemExit(f"unknown profile: {profile}")
    dest_dir = R1 / "runs" / profile
    attempts = R1 / "attempts"
    attempts.mkdir(parents=True, exist_ok=True)
    stamp = d1.now_utc().replace(":", "")
    archive = attempts / f"{profile}-reseed-{stamp}"
    archive.mkdir(parents=True)
    moved = []
    for name in ("boot1", "boot2", "runtime.qcow2", "OVMF_VARS.fd", "qemu.log",
                 "serial.log", "qmp-events.json"):
        src = dest_dir / name
        if src.exists():
            shutil.move(str(src), str(archive / name))
            moved.append(name)
    (archive / "archive-note.txt").write_text(
        "archived failed r1 pair before clean reseed; see CHECKPOINT.md\n")
    d1.budget(f"r1-reseed-{profile}", 64 << 20, "fresh copy of seeded overlay")
    shutil.copy2(SEEDED[profile], dest_dir / "runtime.qcow2")
    shutil.copyfile("/usr/share/edk2/x64/OVMF_VARS.4m.fd", dest_dir / "OVMF_VARS.fd")
    got = sha256(dest_dir / "runtime.qcow2")
    if got != SEEDED_SHA[profile]:
        raise SystemExit(f"reseeded {profile} overlay SHA mismatch: {got}")
    info = d1.run(["qemu-img", "info", "--backing-chain",
                   str(dest_dir / "runtime.qcow2")], check=False).stdout
    if str(d1.PROFILES[profile]["base"].resolve()) not in info:
        raise SystemExit(f"reseeded {profile} backing chain wrong")
    chk = d1.run(["qemu-img", "check", str(dest_dir / "runtime.qcow2")], check=False)
    if chk.returncode != 0:
        raise SystemExit(f"reseeded {profile} qemu-img check failed")
    record = {"archive": str(archive), "moved": moved,
              "overlay_sha256": got, "time_utc": d1.now_utc()}
    (R1 / f"reseed-{profile}.json").write_text(json.dumps(record, indent=2) + "\n")
    print(f"RESEED {profile} archive={archive} moved={moved}", flush=True)
    return record


def extract(profile: str) -> dict:
    if profile not in ("btrfs", "btrfs-zstd"):
        raise SystemExit(f"unknown profile: {profile}")
    summary = json.loads(
        (R1 / "runs" / profile / "boot2" / "summary.json").read_text())
    if summary.get("verdict") != "PASS":
        raise SystemExit(f"{profile} boot2 is not PASS; refusing journal extract as final evidence")
    machine_id = summary["results"].get("system.machine_id", "")
    info = d1.extract_journal(profile, R1 / "runs" / profile / "runtime.qcow2",
                              machine_id, R1 / "runs" / profile / "boot2")
    summary["journal"] = info
    (R1 / "runs" / profile / "boot2" / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n")
    print(f"JOURNAL {profile} boots={info.get('boots')} "
          f"shutdowns={info.get('shutdowns')} "
          f"btrfs_check_rc={info.get('btrfs_check_rc')}", flush=True)
    return info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="LAD-FS0-D1-R1 runner (Btrfs profiles only)")
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--boot", type=int, choices=(1, 2), default=None)
    ap.add_argument("--profile", default="btrfs", choices=("btrfs", "btrfs-zstd", "ext4"))
    ap.add_argument("--extract-journal", action="store_true")
    ap.add_argument("--reseed", action="store_true",
                    help="archive failed pair and install fresh seeded overlay copy")
    args = ap.parse_args(argv)
    if args.prepare:
        facts = prepare()
        print(json.dumps({"prepared": True,
                          "r1_allocated": facts["r1_allocated_bytes_after_prepare"],
                          "sources_ok": all(s["ok"] for s in facts["sources"].values())},
                         indent=2))
        return 0
    if args.reseed:
        reseed(args.profile)
        return 0
    if args.extract_journal:
        extract(args.profile)
        return 0
    if args.boot is not None:
        run_one(args.profile, args.boot)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
