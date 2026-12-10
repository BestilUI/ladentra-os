#!/usr/bin/env python3
"""Analyze FS0-D3-A summaries into results.tsv / metrics.tsv."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d3b2 as d3  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "build/fs0/d3/b2"


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def reconstruct_manifest(results: dict, prefix: str) -> str | None:
    items = []
    for key, value in (results or {}).items():
        if key.startswith(prefix + "."):
            suffix = key[len(prefix) + 1:]
            if suffix.isdigit():
                items.append((int(suffix), value))
    if not items:
        return None
    items.sort()
    return "FORMAT\tladentra-fs0-d1-manifest-v1\n" + "".join(f"{v}\n" for _, v in items)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-dir", type=Path, default=BASE)
    args = ap.parse_args(argv)
    base = args.base_dir.resolve()
    expected = load(base / "expected-state.json") if (base / "expected-state.json").exists() else {}
    rows, metrics, host_checks = [], [], []
    summaries = {}
    for boot in (1, 2):
        sp = base / "runs/btrfs-zstd" / f"boot{boot}" / "summary.json"
        if not sp.exists():
            continue
        s = load(sp)
        summaries[boot] = s
        r = s.get("results", {})
        kill = s.get("kill") or {}
        rows.append({
            "profile": "btrfs-zstd", "boot": boot, "kind": "crash" if boot == 1 else "recovery",
            "status": s.get("verdict"),
            "boot_seconds": s.get("boot_seconds"), "login_seconds": s.get("login_seconds"),
            "shutdown_host_seconds": s.get("shutdown_host_seconds"),
            "qmp_guest": (s.get("qmp_shutdown") or {}).get("data", {}).get("guest") if boot == 2 else None,
            "qemu_exit": s.get("qemu_exit"), "kill_exit_status": kill.get("exit_status"),
            "checks_pass": sum(1 for c in s.get("checks", []) if c.get("status") == "PASS"),
            "checks_total": len(s.get("checks", [])),
            "root_fstype": r.get("root.fstype"), "root_options": r.get("root.options"),
            "machine_id": r.get("system.machine_id"), "boot_id": r.get("system.boot_id"),
            "db_s0_sha": r.get("db.s0.sha"), "db_s0_count": r.get("db.s0.count"),
            "db_s1_sha": r.get("db.s1.sha"), "db_s1_count": r.get("db.s1.count"),
            "db_s1_sums": r.get("db.s1.sums"),
            "db_t2_visible": r.get("db.t2.visible"), "db_t2_wal_bytes": r.get("db.t2.wal_bytes"),
            "db_recovered_sha": r.get("db.recovered.sha"), "db_recovered_count": r.get("db.recovered.count"),
            "db_t2_residue": r.get("db.t2_residue_count"),
            "db_t2_updated_actual": r.get("db.t2.updated_actual"),
            "db_t2_deleted_actual": r.get("db.t2.deleted_actual"),
            "db_t2_inserted_actual": r.get("db.t2.inserted_actual"),
            "db_t2_deleted_restored": r.get("db.t2_deleted_restored_count"),
            "db_s2_sha": r.get("db.s2.sha"), "db_s2_count": r.get("db.s2.count"),
            "db_integrity": r.get("db.integrity"),
            "dbfiles_pre_wal": r.get("dbfiles.pre.db-wal"),
            "overlay_allocated_bytes": s.get("overlay_allocated_bytes"),
            "btrfs_check_rc": (s.get("offline") or {}).get("btrfs_check_rc"),
            "e2fsck_n_rc": (s.get("offline") or {}).get("e2fsck_n_rc"),
            "qemu_img_check_rc": (s.get("offline") or {}).get("qemu_img_check_rc"),
        })
        for key, value in sorted(r.items()):
            if re.match(r"^manifest\.s0(_boot2)?\.\d+$", key):
                continue
            clean = "" if value is None else str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")
            metrics.append({"profile": "btrfs-zstd", "boot": boot, "metric": key, "value": clean,
                            "unit": "", "source": "guest"})
        metrics.append({"profile": "btrfs-zstd", "boot": boot, "metric": "checks_pass",
                        "value": rows[-1]["checks_pass"], "unit": "count", "source": "host"})
        metrics.append({"profile": "btrfs-zstd", "boot": boot, "metric": "overlay_allocated_bytes",
                        "value": s.get("overlay_allocated_bytes"), "unit": "bytes", "source": "host"})
    # Host mirror expectations vs guest-recorded states.
    r1 = summaries.get(1, {}).get("results", {})
    r2 = summaries.get(2, {}).get("results", {})
    for tag, guest_sha, guest_count in (
            ("s0", r1.get("db.s0.sha"), r1.get("db.s0.count")),
            ("s1", r1.get("db.s1.sha"), r1.get("db.s1.count"))):
        exp = expected.get(tag) or {}
        ok = guest_sha == exp.get("sha") and str(exp.get("count")) == str(guest_count)
        host_checks.append({"name": f"mirror.{tag}", "status": "PASS" if ok else "FAIL",
                            "detail": f"guest={guest_sha}/{guest_count} expected={exp.get('sha')}/{exp.get('count')}"})
    exp2 = expected.get("s2") or {}
    ok = r2.get("db.s2.sha") == exp2.get("sha") and str(exp2.get("count")) == str(r2.get("db.s2.count"))
    host_checks.append({"name": "mirror.s2", "status": "PASS" if ok else "FAIL",
                        "detail": f"guest={r2.get('db.s2.sha')}/{r2.get('db.s2.count')} expected={exp2.get('sha')}/{exp2.get('count')}"})
    t2exp = expected.get("t2_expectations") or {}
    for label, got, want in (
            ("t2.updated", r1.get("db.t2.updated_actual"), t2exp.get("updated_actual")),
            ("t2.deleted", r1.get("db.t2.deleted_actual"), t2exp.get("deleted_actual")),
            ("t2.inserted", r1.get("db.t2.inserted_actual"), t2exp.get("inserted_actual"))):
        host_checks.append({"name": f"mirror.{label}", "status": "PASS" if str(got) == str(want) else "FAIL",
                            "detail": f"guest={got} expected={want}"})
    ok = r2.get("db.recovered.sha") == (expected.get("s1") or {}).get("sha")
    host_checks.append({"name": "mirror.recovered-eq-s1", "status": "PASS" if ok else "FAIL",
                        "detail": f"{r2.get('db.recovered.sha')}"})
    # Manifest exports. Guest boot1 does not log s0.manifest_sha as a
    # result key (it is only in guest state); fall back to cross-boot
    # digest equality, which is also checked separately below.
    digests = {}
    for boot, r in ((1, r1), (2, r2)):
        prefix = "manifest.s0" if boot == 1 else "manifest.s0_boot2"
        text = reconstruct_manifest(r, prefix)
        if text is None:
            host_checks.append({"name": f"export.boot{boot}.manifest", "status": "FAIL", "detail": "missing"})
            continue
        digests[boot] = hashlib.sha256(text.encode()).hexdigest()
    for boot, r in ((1, r1), (2, r2)):
        if boot not in digests:
            continue
        digest = digests[boot]
        exp_sha = r.get("s0.manifest_sha") or digests.get(3 - boot)
        host_checks.append({"name": f"export.boot{boot}.manifest.sha",
                            "status": "PASS" if exp_sha is not None and digest == exp_sha else "FAIL",
                            "detail": f"{digest} vs {exp_sha}"})
    if r1 and r2:
        for key, other in (("system.machine_id", "boot1.machine_id"),
                           ("system.passwd_sha", "system.passwd_sha"),
                           ("marker.etc.sha", "marker.etc")):
            v2 = r2.get(other)
            if v2 is not None and v2.startswith("PASS:"):
                v2 = v2[len("PASS:"):]
            ok = bool(r1.get(key)) and r1.get(key) == v2
            host_checks.append({"name": f"cross.{key}", "status": "PASS" if ok else "FAIL",
                                "detail": f"{r1.get(key)} vs {v2}"})
        m1 = reconstruct_manifest(r1, "manifest.s0")
        m2 = reconstruct_manifest(r2, "manifest.s0_boot2")
        if m1 is not None and m2 is not None:
            host_checks.append({"name": "cross.s0-manifest.boot1-boot2",
                                "status": "PASS" if m1 == m2 else "FAIL",
                                "detail": "byte-identical" if m1 == m2 else "differs"})

    if rows:
        keys = list(rows[0].keys())
        with (base / "results.tsv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys, delimiter="\t")
            w.writeheader()
            w.writerows(rows)
    if metrics:
        keys = list(metrics[0].keys())
        with (base / "metrics.tsv").open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys, delimiter="\t")
            w.writeheader()
            w.writerows(metrics)
    state_path = base / "state.json"
    launches = len(load(state_path).get("launches", [])) if state_path.exists() else None
    crash_ok = (summaries.get(1, {}).get("verdict") == "CRASHED_EXPECTED")
    rows_pass = bool(rows) and all(r["status"] in ("PASS", "CRASHED_EXPECTED") for r in rows)
    host_pass = all(c["status"] == "PASS" for c in host_checks)
    off = (summaries.get(2, {}).get("offline") or {})
    summary = {"tool": "fs0-d3b2-analyzer", "results": rows, "host_checks": host_checks,
               "expected_state": expected,
               "total_checks_pass": sum(r["checks_pass"] for r in rows),
               "total_checks": sum(r["checks_total"] for r in rows),
               "launches": launches, "crash_ok": crash_ok,
               "btrfs_check_rc": off.get("btrfs_check_rc"),
               "e2fsck_n_rc": off.get("e2fsck_n_rc"),
               "qemu_img_check_rc": off.get("qemu_img_check_rc"),
               "status": "PASS" if crash_ok and rows_pass and host_pass else "FAIL"}
    (base / "summary-final.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"rows": len(rows), "metrics": len(metrics),
                      "checks_pass": summary["total_checks_pass"],
                      "checks": summary["total_checks"], "launches": launches,
                      "status": summary["status"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
