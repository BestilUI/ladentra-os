#!/usr/bin/env python3
"""Analyze FS0-D2-B2 boot summaries into results.tsv / metrics.tsv."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d2b2 as d2  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "build/fs0/d2/b2"
D2A_RESULTS = ROOT / "build/fs0/d2/a/results.tsv"
D2B1_RESULTS = ROOT / "build/fs0/d2/b1/results.tsv"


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


def manifest_checks(boot: int, results: dict, boot1_results: dict | None = None) -> list[dict]:
    checks = []
    mapping = {1: (("manifest.s0", "s0.manifest_sha"), ("manifest.s0_after", "s0.manifest_sha")),
               2: (("manifest.s0_boot2", "boot2.s0_manifest_sha"),)}
    for prefix, sha_key in mapping.get(boot, ()):
        text = reconstruct_manifest(results, prefix)
        name = f"export.boot{boot}.{prefix}"
        if text is None:
            checks.append({"name": name, "status": "FAIL", "detail": "missing"})
            continue
        digest = hashlib.sha256(text.encode()).hexdigest()
        expected = results.get(sha_key)
        if expected is None and boot1_results is not None:
            expected = boot1_results.get("s0.manifest_sha")
        checks.append({"name": name + ".sha", "status": "PASS" if digest == expected else "FAIL",
                       "detail": f"{digest} vs {expected}"})
    if boot == 1:
        s0 = reconstruct_manifest(results, "manifest.s0")
        after = reconstruct_manifest(results, "manifest.s0_after")
        if s0 is not None and after is not None:
            checks.append({"name": "export.boot1.s0-eq-after",
                           "status": "PASS" if s0 == after else "FAIL",
                           "detail": "byte-identical" if s0 == after else "differs"})
    return checks


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-dir", type=Path, default=BASE)
    args = ap.parse_args(argv)
    base = args.base_dir.resolve()
    rows, metrics, host_checks = [], [], []
    summaries = {}
    for boot in (1, 2):
        sp = base / "runs/btrfs-zstd" / f"boot{boot}" / "summary.json"
        if not sp.exists():
            continue
        s = load(sp)
        summaries[boot] = s
        r = s.get("results", {})
        info = s.get("journal") or {}
        interval = None
        boots = info.get("boots") or []
        for idx, b in enumerate(boots):
            if b.get("boot_id") == r.get("system.boot_id"):
                sh = info.get("shutdowns") or []
                interval = sh[idx].get("poweroff_interval_seconds") if idx < len(sh) else None
        rows.append({
            "profile": "btrfs-zstd", "boot": boot, "status": s.get("verdict"),
            "boot_seconds": s.get("boot_seconds"), "login_seconds": s.get("login_seconds"),
            "shutdown_host_seconds": s.get("shutdown_host_seconds"),
            "journal_poweroff_seconds": interval,
            "qmp_guest": (s.get("qmp_shutdown") or {}).get("data", {}).get("guest"),
            "qemu_exit": s.get("qemu_exit"),
            "checks_pass": sum(1 for c in s.get("checks", []) if c.get("status") == "PASS"),
            "checks_total": len(s.get("checks", [])),
            "root_fstype": r.get("root.fstype"), "root_options": r.get("root.options"),
            "root_size_bytes": r.get("root.size_bytes"), "root_device": r.get("root.device"),
            "compression_zstd3": r.get("root.compression_zstd3"),
            "machine_id": r.get("system.machine_id"), "boot_id": r.get("system.boot_id"),
            "enospc_rc": r.get("fill.rc"), "enospc_avail_before": r.get("fill.avail_before"),
            "enospc_avail_at_stop": r.get("fill.avail_at_stop"),
            "enospc_filler_size": r.get("fill.filler_size"),
            "fill_elapsed_ms": r.get("fill.elapsed_ms"),
            "reserve_size": r.get("reserve.size"),
            "avail_after_cleanup": r.get("recovery.avail_after_cleanup"),
            "space_restore_delta": r.get("recovery.avail_vs_before_fill_delta"),
            "device_unallocated_pre": r.get("alloc.prefill.device_unallocated"),
            "device_unallocated_enospc": r.get("alloc.enospc.device_unallocated"),
            "device_unallocated_post": r.get("alloc.post.device_unallocated"),
            "device_unallocated_afterreserve": r.get("alloc.afterreserve.device_unallocated"),
            "data_line_afterreserve": r.get("alloc.afterreserve.data_line"),
            "data_line_enospc": r.get("alloc.enospc.data_line"),
            "metadata_line_enospc": r.get("alloc.enospc.metadata_line"),
            "globalreserve_line_enospc": r.get("alloc.enospc.globalreserve_line"),
            "s0_manifest_sha": r.get("s0.manifest_sha"),
            "overlay_allocated_bytes": s.get("overlay_allocated_bytes"),
            "btrfs_check_rc": (s.get("offline") or {}).get("btrfs_check_rc"),
            "btrfs_error_lines": r.get("kernel.btrfs_error_lines"),
            "journal_boot_ids": ",".join(b.get("boot_id", "") for b in boots),
        })
        for key, value in sorted(r.items()):
            if re.match(r"^manifest\.s0(_after|_boot2)?\.\d+$", key):
                continue
            clean = "" if value is None else str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")
            metrics.append({"profile": "btrfs-zstd", "boot": boot, "metric": key, "value": clean,
                            "unit": "", "source": "guest"})
        metrics.append({"profile": "btrfs-zstd", "boot": boot, "metric": "checks_pass",
                        "value": rows[-1]["checks_pass"], "unit": "count", "source": "host"})
        metrics.append({"profile": "btrfs-zstd", "boot": boot, "metric": "overlay_allocated_bytes",
                        "value": s.get("overlay_allocated_bytes"), "unit": "bytes", "source": "host"})
        host_checks.extend(manifest_checks(boot, r, summaries.get(1, {}).get("results")))
    if 1 in summaries and 2 in summaries:
        r1 = summaries[1].get("results", {})
        r2 = summaries[2].get("results", {})
        for key, other in (("system.machine_id", "system.machine_id"),
                           ("system.passwd_sha", "system.passwd_sha"),
                           ("system.group_sha", "system.group_sha"),
                           ("system.root_shadow_sha", "system.root_shadow_sha"),
                           ("marker.etc.sha", "marker.etc"),
                           ("marker.home.sha", "marker.home"),
                           ("marker.var.sha", "marker.var"),
                           ("root.source", "root.source")):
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
    rows_pass = bool(rows) and all(r["status"] == "PASS" for r in rows)
    host_pass = all(c["status"] == "PASS" for c in host_checks)
    d2b1_ref = []
    if D2B1_RESULTS.exists():
        with D2B1_RESULTS.open() as f:
            for row in csv.DictReader(f, delimiter="\t"):
                d2b1_ref.append({"boot": row["boot"], "enospc_rc": row["enospc_rc"],
                                 "avail_before": row["enospc_avail_before"],
                                 "avail_at_stop": row["enospc_avail_at_stop"],
                                 "filler_size": row["enospc_filler_size"],
                                 "avail_after_cleanup": row["avail_after_cleanup"],
                                 "device_unallocated_enospc": row.get("device_unallocated_enospc"),
                                 "data_line_enospc": row.get("data_line_enospc")})
    off = (summaries.get(2, {}).get("offline") or {})
    d2a_ref = []
    if D2A_RESULTS.exists():
        with D2A_RESULTS.open() as f:
            for row in csv.DictReader(f, delimiter="\t"):
                d2a_ref.append({"boot": row["boot"], "enospc_rc": row["enospc_rc"],
                                "avail_before": row["enospc_avail_before"],
                                "avail_at_stop": row["enospc_avail_at_stop"],
                                "filler_size": row["enospc_filler_size"],
                                "fill_elapsed_ms": row["fill_elapsed_ms"],
                                "avail_after_cleanup": row["avail_after_cleanup"]})
    summary = {"tool": "fs0-d2b2-analyzer", "results": rows, "host_checks": host_checks,
               "total_checks_pass": sum(r["checks_pass"] for r in rows),
               "total_checks": sum(r["checks_total"] for r in rows),
               "launches": launches, "btrfs_check_rc": off.get("btrfs_check_rc"),
               "d2a_ext4_reference": d2a_ref,
               "d2b1_btrfs_reference": d2b1_ref,
               "status": "PASS" if rows_pass and host_pass else "FAIL"}
    (base / "summary-final.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"rows": len(rows), "metrics": len(metrics),
                      "checks_pass": summary["total_checks_pass"],
                      "checks": summary["total_checks"], "launches": launches,
                      "status": summary["status"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
