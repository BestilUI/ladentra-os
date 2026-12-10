#!/usr/bin/env python3
"""Analyze FS0-B2-B guest output into results.tsv, metrics.tsv, stats.tsv."""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

PROFILES = ("ext4", "btrfs", "zstd")
REPEATS = ("1", "2", "3")
R1_OUT = "rev=1 bytes=167936 hash=76fbc1b699009c58"
R2_OUT = "rev=2 bytes=167936 hash=3d059986e661fd22"
L1_BYTES = 201326592
V1_BYTES = 134217728


def parse_guest(path: Path):
    rec = {}
    for line in path.read_text(errors="replace").splitlines():
        if not line.startswith("B2B\t"):
            continue
        p = line.split("\t", 5)
        if len(p) != 6:
            continue
        _, rep, fs, wl, key, val = p
        rec[(rep, fs, wl, key)] = val.strip()
    return rec


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def ints(s):
    try:
        return [int(x) for x in s.split()]
    except Exception:
        return []


def kv(s):
    out = {}
    for tok in s.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            try:
                out[k] = int(v)
            except ValueError:
                out[k] = v
    return out


def cpu_delta(before, after, tck):
    b, a = ints(before), ints(after)
    if len(b) != 10 or len(a) != 10:
        return {}
    d = [y - x for x, y in zip(b, a)]
    total = sum(d)
    busy = total - d[3] - d[4]
    return {"cpu_busy_ms": busy * 1000 / tck, "cpu_user_ms": d[0] * 1000 / tck,
            "cpu_system_ms": d[2] * 1000 / tck, "cpu_iowait_ms": d[4] * 1000 / tck}


def disk_delta(before, after):
    b, a = ints(before), ints(after)
    if len(b) != 4 or len(a) != 4:
        return {}
    d = [y - x for x, y in zip(b, a)]
    return {"io_read_ops": d[0], "io_read_bytes": d[1] * 512,
            "io_write_ops": d[2], "io_write_bytes": d[3] * 512}


def phase_ms(rec, rep, fs, wl, phase):
    a = num(rec.get((rep, fs, wl, f"{phase}_start_now_ns"), ""))
    b = num(rec.get((rep, fs, wl, f"{phase}_end_now_ns"), ""))
    return (b - a) / 1_000_000 if a is not None and b is not None else None


def phase_delta(rec, rep, fs, wl, first, last, suffix):
    a = num(rec.get((rep, fs, wl, f"{first}_start_{suffix}"), ""))
    b = num(rec.get((rep, fs, wl, f"{last}_end_{suffix}"), ""))
    return b - a if a is not None and b is not None else None


def phase_delta2(rec, rep, fs, wl_first, first, wl_last, last, suffix):
    a = num(rec.get((rep, fs, wl_first, f"{first}_start_{suffix}"), ""))
    b = num(rec.get((rep, fs, wl_last, f"{last}_end_{suffix}"), ""))
    return b - a if a is not None and b is not None else None


def g(rec, rep, fs, wl, key):
    return rec.get((rep, fs, wl, key), "")


def numeric(rec, rep, fs, wl, key):
    return num(g(rec, rep, fs, wl, key))


def build_workload_row(rec, rep, fs, wl, phases):
    tck = int(num(g(rec, "0", "system", "system", "clock_tck")) or 100)
    first, last = phases[0], phases[-1]
    snap_first = first if wl == "R2" else wl
    snap_last = last if wl == "R2" else wl
    cpu = cpu_delta(g(rec, rep, fs, snap_first, f"{first}_start_cpu_stat"),
                    g(rec, rep, fs, snap_last, f"{last}_end_cpu_stat"), tck)
    io = disk_delta(g(rec, rep, fs, snap_first, f"{first}_start_disk"),
                    g(rec, rep, fs, snap_last, f"{last}_end_disk"))
    mb = kv(g(rec, rep, fs, snap_first, f"{first}_start_mem"))
    ma = kv(g(rec, rep, fs, snap_last, f"{last}_end_mem"))
    total_ms = None
    total = 0.0
    for ph in phases:
        v = phase_ms(rec, rep, fs, wl, ph)
        if v is not None:
            total += v
    if phases:
        total_ms = total
    row = {
        "profile": fs, "workload": wl, "repeat": rep,
        "status": g(rec, rep, fs, wl, "status") or "MISSING",
        "build_ms": numeric(rec, rep, fs, wl, "build_ms"),
        "build_rc": numeric(rec, rep, fs, wl, "build_rc"),
        "proc_real_s": numeric(rec, rep, fs, wl, "proc_real_s"),
        "proc_user_s": numeric(rec, rep, fs, wl, "proc_user_s"),
        "proc_sys_s": numeric(rec, rep, fs, wl, "proc_sys_s"),
        "build_hwm_kb": numeric(rec, rep, fs, wl, "build_hwm_kb"),
        "target_files": numeric(rec, rep, fs, wl, "target_files"),
        "target_logical_bytes": numeric(rec, rep, fs, wl, "target_logical_bytes"),
        "target_alloc_bytes": numeric(rec, rep, fs, wl, "target_alloc_bytes"),
        "program_output": g(rec, rep, fs, wl, "program_output"),
        "program_expected": g(rec, rep, fs, wl, "program_expected"),
        "cpu_busy_ms": cpu.get("cpu_busy_ms"),
        "cpu_user_ms": cpu.get("cpu_user_ms"),
        "cpu_system_ms": cpu.get("cpu_system_ms"),
        "io_read_bytes": io.get("io_read_bytes"),
        "io_write_bytes": io.get("io_write_bytes"),
        "io_write_ops": io.get("io_write_ops"),
        "df_delta_bytes": phase_delta2(rec, rep, fs, snap_first, first, snap_last, last, "df_used"),
        "mem_available_before": mb.get("MemAvailable"),
        "mem_available_after": ma.get("MemAvailable"),
        "sync_ms": numeric(rec, rep, fs, snap_first, "sync_ms"),
    }
    for ph in phases:
        row[f"{ph}_ms"] = phase_ms(rec, rep, fs, wl, ph)
    return row


def build_rows(rec):
    rows = []
    for rep in REPEATS:
        for fs in PROFILES:
            r1 = build_workload_row(rec, rep, fs, "R1", ["R1"])
            r1["runtime_ok"] = (r1["program_output"] == R1_OUT)
            rows.append(r1)

            r2 = build_workload_row(rec, rep, fs, "R2", ["R2_noop", "R2_inc"])
            r2["status"] = g(rec, rep, fs, "R2", "status") or "MISSING"
            r2["noop_ms"] = phase_ms(rec, rep, fs, "R2_noop", "R2_noop")
            r2["incremental_ms"] = phase_ms(rec, rep, fs, "R2_inc", "R2_inc")
            r2["target_files_final"] = numeric(rec, rep, fs, "R2", "target_files_final")
            r2["target_logical_final"] = numeric(rec, rep, fs, "R2", "target_logical_final")
            r2["sync_ms"] = sum(x for x in [numeric(rec, rep, fs, "R2_noop", "sync_ms"),
                                            numeric(rec, rep, fs, "R2_inc", "sync_ms")] if x is not None)
            r2["build_hwm_kb"] = max(x for x in [numeric(rec, rep, fs, "R2_noop", "build_hwm_kb"),
                                                 numeric(rec, rep, fs, "R2_inc", "build_hwm_kb")] if x is not None) if any(
                numeric(rec, rep, fs, k, "build_hwm_kb") is not None for k in ("R2_noop", "R2_inc")) else None
            r2["program_output_final"] = g(rec, rep, fs, "R2_inc", "program_output")
            r2["program_expected_final"] = g(rec, rep, fs, "R2_inc", "program_expected")
            r2["runtime_ok"] = (r2["program_output_final"] == R2_OUT)
            rows.append(r2)

            def data_row(wl, first, last, phases):
                tck = int(num(g(rec, "0", "system", "system", "clock_tck")) or 100)
                cpu = cpu_delta(g(rec, rep, fs, wl, f"{first}_start_cpu_stat"),
                                g(rec, rep, fs, wl, f"{last}_end_cpu_stat"), tck)
                io = disk_delta(g(rec, rep, fs, wl, f"{first}_start_disk"),
                                g(rec, rep, fs, wl, f"{last}_end_disk"))
                mb = kv(g(rec, rep, fs, wl, f"{first}_start_mem"))
                ma = kv(g(rec, rep, fs, wl, f"{last}_end_mem"))
                total = sum(v for ph in phases for v in [phase_ms(rec, rep, fs, wl, ph)] if v is not None)
                return {
                    "profile": fs, "workload": wl, "repeat": rep,
                    "status": g(rec, rep, fs, wl, "status") or "MISSING",
                    "write_ms": numeric(rec, rep, fs, wl, "write_ms"),
                    "read_ms": numeric(rec, rep, fs, wl, "read_ms"),
                    "rewrite_ms": numeric(rec, rep, fs, wl, "rewrite_ms"),
                    "total_ms": total,
                    "logical_bytes": numeric(rec, rep, fs, wl, "logical_bytes"),
                    "alloc_bytes": numeric(rec, rep, fs, wl, "alloc_bytes"),
                    "file_bytes": numeric(rec, rep, fs, wl, "file_bytes"),
                    "file_bytes_after": numeric(rec, rep, fs, wl, "file_bytes_after"),
                    "extents": numeric(rec, rep, fs, wl, "compressible_extents") if wl == "L1"
                               else numeric(rec, rep, fs, wl, "extents"),
                    "encoded": numeric(rec, rep, fs, wl, "compressible_encoded") if wl == "L1"
                               else numeric(rec, rep, fs, wl, "encoded"),
                    "hash": g(rec, rep, fs, wl, "final_hash"),
                    "expected_hash": g(rec, rep, fs, wl, "expected_hash"),
                    "read_hash": g(rec, rep, fs, wl, "read_hash"),
                    "proc_real_s": numeric(rec, rep, fs, wl, "proc_real_s"),
                    "proc_user_s": numeric(rec, rep, fs, wl, "proc_user_s"),
                    "proc_sys_s": numeric(rec, rep, fs, wl, "proc_sys_s"),
                    "cpu_busy_ms": cpu.get("cpu_busy_ms"),
                    "cpu_user_ms": cpu.get("cpu_user_ms"),
                    "cpu_system_ms": cpu.get("cpu_system_ms"),
                    "io_read_bytes": io.get("io_read_bytes"),
                    "io_write_bytes": io.get("io_write_bytes"),
                    "io_write_ops": io.get("io_write_ops"),
                    "df_delta_bytes": phase_delta(rec, rep, fs, wl, first, last, "df_used"),
                    "mem_available_before": mb.get("MemAvailable"),
                    "mem_available_after": ma.get("MemAvailable"),
                    "remount_state": g(rec, rep, fs, "META", "l1_remount_state" if wl == "L1" else "v1_remount_state"),
                }
            rows.append(data_row("L1", "L1_write", "L1_rewrite", ["L1_write", "L1_read", "L1_rewrite"]))
            rows.append(data_row("V1", "V1_write", "V1_rewrite", ["V1_write", "V1_rewrite"]))
    return rows


COLS = [
    "profile", "workload", "repeat", "status",
    "build_ms", "build_rc", "sync_ms", "noop_ms", "incremental_ms",
    "proc_real_s", "proc_user_s", "proc_sys_s", "build_hwm_kb",
    "target_files", "target_logical_bytes", "target_alloc_bytes", "target_files_final",
    "target_logical_final",
    "program_output", "program_expected", "program_output_final", "program_expected_final",
    "runtime_ok",
    "write_ms", "read_ms", "rewrite_ms", "total_ms",
    "logical_bytes", "alloc_bytes", "file_bytes", "file_bytes_after",
    "extents", "encoded", "hash", "expected_hash", "read_hash", "remount_state",
    "cpu_busy_ms", "cpu_user_ms", "cpu_system_ms",
    "io_read_bytes", "io_write_bytes", "io_write_ops",
    "df_delta_bytes", "mem_available_before", "mem_available_after",
    "R1_ms", "R2_noop_ms", "R2_inc_ms",
    "L1_write_ms", "L1_read_ms", "L1_rewrite_ms",
    "V1_write_ms", "V1_rewrite_ms",
]

STAT_METRICS = {
    "R1": ["build_ms", "sync_ms", "proc_user_s", "proc_sys_s", "build_hwm_kb", "target_files",
           "target_logical_bytes", "target_alloc_bytes", "cpu_busy_ms", "io_write_bytes", "df_delta_bytes"],
    "R2": ["noop_ms", "incremental_ms", "sync_ms", "proc_user_s", "proc_sys_s", "build_hwm_kb",
           "target_files_final", "target_logical_final", "cpu_busy_ms", "io_write_bytes", "df_delta_bytes"],
    "L1": ["write_ms", "read_ms", "rewrite_ms", "total_ms", "logical_bytes", "alloc_bytes",
           "cpu_busy_ms", "io_write_bytes", "df_delta_bytes", "extents", "encoded"],
    "V1": ["write_ms", "rewrite_ms", "total_ms", "file_bytes", "alloc_bytes",
           "cpu_busy_ms", "io_write_bytes", "df_delta_bytes", "extents", "encoded"],
}


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6f}"
    return str(v)


def write_results(rows, d):
    lines = ["\t".join(COLS)]
    for r in rows:
        lines.append("\t".join(fmt(r.get(c)) for c in COLS))
    (d / "results.tsv").write_text("\n".join(lines) + "\n")


def write_metrics(rec, rows, d):
    lines = ["profile\tworkload\trepeat\tmetric\tvalue"]
    for (rep, fs, wl, key), val in sorted(rec.items(), key=lambda x: (x[0][2], x[0][1], x[0][0], x[0][3])):
        lines.append(f"{fs}\t{wl}\t{rep}\t{key}\t{val}")
    for r in rows:
        for k, v in r.items():
            if k in ("profile", "workload", "repeat", "status"):
                continue
            if v is not None:
                lines.append(f"{r['profile']}\t{r['workload']}\t{r['repeat']}\tcalc_{k}\t{fmt(v)}")
    (d / "metrics.tsv").write_text("\n".join(lines) + "\n")


def write_stats(rows, d):
    lines = ["workload\tmetric\tprofile\tn\tmedian\tmin\tmax\trelative_to_ext4_pct"]
    for wl, metrics in STAT_METRICS.items():
        for metric in metrics:
            med = {}
            for fs in PROFILES:
                vals = [r.get(metric) for r in rows if r["workload"] == wl and r["profile"] == fs]
                vals = [float(v) for v in vals if isinstance(v, (int, float))]
                if vals:
                    med[fs] = statistics.median(vals)
            for fs in PROFILES:
                vals = [r.get(metric) for r in rows if r["workload"] == wl and r["profile"] == fs]
                vals = [float(v) for v in vals if isinstance(v, (int, float))]
                if not vals:
                    continue
                m = statistics.median(vals)
                rel = ""
                if fs != "ext4" and med.get("ext4") not in (None, 0):
                    rel = f"{(m - med['ext4']) / med['ext4'] * 100.0:.6f}"
                lines.append(f"{wl}\t{metric}\t{fs}\t{len(vals)}\t{m:.6f}\t{min(vals):.6f}\t{max(vals):.6f}\t{rel}")
    (d / "stats.tsv").write_text("\n".join(lines) + "\n")


def write_space(rows, d):
    lines = ["workload\tmetric\tprofile\tmedian"]
    for wl, metric in (("R1", "target_alloc_bytes"), ("R1", "df_delta_bytes"),
                       ("L1", "alloc_bytes"), ("L1", "df_delta_bytes"),
                       ("V1", "file_bytes"), ("V1", "df_delta_bytes")):
        for fs in PROFILES:
            vals = [float(r[metric]) for r in rows if r["workload"] == wl and r["profile"] == fs
                    and isinstance(r.get(metric), (int, float))]
            lines.append(f"{wl}\t{metric}\t{fs}\t{statistics.median(vals):.0f}" if vals else
                         f"{wl}\t{metric}\t{fs}\t")
    (d / "space-summary.tsv").write_text("\n".join(lines) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, default=Path("build/fs0/b2-b"))
    args = ap.parse_args(argv)
    d = args.run_dir.resolve()
    rec = parse_guest(d / "guest-results.txt")
    rows = build_rows(rec)
    write_results(rows, d)
    write_metrics(rec, rows, d)
    write_stats(rows, d)
    write_space(rows, d)

    checks = []
    def add(name, ok, detail=""):
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})
    def sysrec(k): return rec.get(("0", "system", "system", k), "")

    add("tooling.rustc", bool(sysrec("rustc_version")), sysrec("rustc_version"))
    add("tooling.cargo", bool(sysrec("cargo_version")), sysrec("cargo_version"))
    add("tooling.cc", bool(sysrec("cc_version")), sysrec("cc_version"))
    add("tooling.selfcheck", sysrec("tooling_selfcheck") == "tooling-ok", sysrec("tooling_selfcheck"))
    add("system.commands", sysrec("commands_missing") == "", sysrec("commands_missing"))
    add("system.root-ext4", sysrec("root_fstype") == "ext4", sysrec("root_fstype"))
    add("system.usr-erofs-ro", sysrec("usr_fstype") == "erofs" and "ro" in sysrec("usr_options"),
        f"{sysrec('usr_fstype')}; {sysrec('usr_options')}")
    add("system.usrhash", "88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb" in sysrec("usr_verity"),
        sysrec("usr_verity")[:180])
    add("system.health", sysrec("health_active") == "active" and sysrec("health_result") == "success",
        f"{sysrec('health_active')}/{sysrec('health_result')}")
    add("system.failed-units", sysrec("failed_units") == "0", sysrec("failed_units"))
    add("system.main-journal", sysrec("main_journal_active") == "active", sysrec("main_journal_active"))
    add("system.test-devices", "rootdev" not in sysrec("test_devices"), sysrec("test_devices"))
    for fs in PROFILES:
        fst = sysrec(f"mount_{fs}_fstype"); opts = sysrec(f"mount_{fs}_options")
        want = "ext4" if fs == "ext4" else "btrfs"
        opt_ok = "noatime" in opts and "discard" not in opts.replace("nodiscard", "")
        if fs == "zstd":
            opt_ok = opt_ok and "compress=zstd:3" in opts
        add(f"mount.{fs}", fst == want and opt_ok, f"{fst}; {opts}")
    add("mount.tooling-erofs-ro", sysrec("mount_tooling_fstype") == "erofs" and "ro" in sysrec("mount_tooling_options"),
        f"{sysrec('mount_tooling_fstype')}; {sysrec('mount_tooling_options')}")
    add("workload.disk-image-raw", sysrec("qemu_img_present") == "absent", sysrec("qemu_img_present"))

    for r in rows:
        tag = f"{r['profile']}.{r['workload']}.r{r['repeat']}"
        add(f"status.{tag}", r["status"] == "PASS", r["status"])
    r1s = [r for r in rows if r["workload"] == "R1"]
    r2s = [r for r in rows if r["workload"] == "R2"]
    l1s = [r for r in rows if r["workload"] == "L1"]
    v1s = [r for r in rows if r["workload"] == "V1"]
    add("r1.outputs-all", all(r["runtime_ok"] for r in r1s), str([r["runtime_ok"] for r in r1s]))
    add("r2.outputs-all", all(r["runtime_ok"] for r in r2s), str([r["runtime_ok"] for r in r2s]))
    add("r1.target-present-all", all((r["target_files"] or 0) > 0 for r in r1s), str([r["target_files"] for r in r1s]))
    add("r2.incremental-positive-all", all((r["incremental_ms"] or 0) > 0 for r in r2s),
        str([r["incremental_ms"] for r in r2s]))
    add("l1.hashes-all", all(r["hash"] == r["expected_hash"] for r in l1s),
        ",".join(sorted({str(r["hash"]) for r in l1s})))
    add("l1.sizes-all", all(r["logical_bytes"] == L1_BYTES for r in l1s),
        str(sorted({r["logical_bytes"] for r in l1s})))
    add("v1.hashes-all", all(r["hash"] == r["expected_hash"] for r in v1s),
        ",".join(sorted({str(r["hash"]) for r in v1s})))
    add("v1.sizes-all", all(r["file_bytes"] == V1_BYTES and r["file_bytes_after"] == V1_BYTES for r in v1s),
        str(sorted({(r["file_bytes"], r["file_bytes_after"]) for r in v1s})))
    add("remount.rust-all", all(rec.get((r["repeat"], r["profile"], "META", "rust_remount_state")) == "PASS" for r in r1s),
        str(sorted({rec.get((r["repeat"], r["profile"], "META", "rust_remount_state")) for r in r1s})))
    add("remount.l1-all", all(r["remount_state"] == "PASS" for r in l1s),
        str(sorted({r["remount_state"] for r in l1s})))
    add("remount.v1-all", all(r["remount_state"] == "PASS" for r in v1s),
        str(sorted({r["remount_state"] for r in v1s})))

    summary_path = d / "summary.json"
    host = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    add("host.verdict", host.get("verdict") == "PASS", str(host.get("verdict")))
    add("host.image-sha", host.get("image_sha256_before") == host.get("image_sha256_after") ==
        "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315",
        f"{host.get('image_sha256_before')} / {host.get('image_sha256_after')}")
    qe = [c for c in host.get("checks", []) if c.get("name") == "shutdown.qemu-exit"]
    add("host.qemu-exit", bool(qe) and qe[0].get("status") == "PASS", str(qe))
    add("host.qemu-launches", host.get("qemu_launches") == 1, str(host.get("qemu_launches")))

    verdict = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
    out = {"tool": "ladentra-fs0-b2b-analyze", "verdict": verdict,
           "checks": checks, "rows": len(rows), "r1_output": R1_OUT, "r2_output": R2_OUT}
    (d / "summary-final.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({"verdict": verdict, "rows": len(rows),
                      "failed": [c for c in checks if c["status"] == "FAIL"]}, indent=2))
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
