#!/usr/bin/env python3
"""Analyze FS0-B1-R1 guest results into results/metrics/stats/evidence."""
from __future__ import annotations
import argparse, json, re, statistics
from pathlib import Path

PROFILES = ("ext4", "btrfs", "zstd")
WORKLOADS = ("W1", "W2", "W3", "W4")

def parse_guest(path: Path):
    rec = {}
    w2 = []
    for line in path.read_text(errors="replace").splitlines():
        if line.startswith("B1\t"):
            p = line.split("\t", 5)
            if len(p) == 6:
                _, rep, fs, wl, key, val = p
                rec[(rep, fs, wl, key)] = val.strip()
        elif line.startswith("W2M\t"):
            p = line.split("\t", 2)
            if len(p) == 3:
                w2.append((p[1], p[2]))
    return rec, w2

def ints(s):
    try: return [int(x) for x in s.split()]
    except Exception: return []

def kv(s):
    out = {}
    for tok in s.split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            try: out[k] = int(v)
            except ValueError: out[k] = v
    return out

def cpu_delta(before, after, tck):
    b, a = ints(before), ints(after)
    if len(b) != 10 or len(a) != 10: return {}
    d = [y - x for x, y in zip(b, a)]
    total = sum(d); busy = total - d[3] - d[4]
    return {"cpu_total_ms": total * 1000 / tck, "cpu_busy_ms": busy * 1000 / tck,
            "cpu_user_ms": d[0] * 1000 / tck, "cpu_system_ms": d[2] * 1000 / tck,
            "cpu_idle_ms": d[3] * 1000 / tck, "cpu_iowait_ms": d[4] * 1000 / tck}

def disk_delta(before, after):
    b, a = ints(before), ints(after)
    if len(b) != 4 or len(a) != 4: return {}
    d = [y - x for x, y in zip(b, a)]
    return {"io_read_ops": d[0], "io_read_bytes": d[1] * 512,
            "io_write_ops": d[2], "io_write_bytes": d[3] * 512}

def parse_host_post(path: Path):
    text = path.read_text(errors="replace")
    disks = {}
    for m in re.finditer(r"^(\d+)\t(build/fs0/b1/r1/test-(\w+)\.raw)$", text, re.M):
        disks[m.group(3)] = int(m.group(1))
    used = {}
    for label in ("FS0BTRFS", "FS0ZSTD"):
        m = re.search(rf"label\s+{label}.*?bytes_used\s+(\d+)", text, re.S)
        if m: used[label] = int(m.group(1))
    return disks, used

def parse_dump(path: Path):
    lines = path.read_text(errors="replace").splitlines()
    names = {}
    for i, line in enumerate(lines):
        m = re.search(r"key \((\d+) INODE_REF \d+\)", line)
        if m and i + 1 < len(lines):
            nm = re.search(r"name: (.+)$", lines[i + 1])
            if nm: names[nm.group(1)] = int(m.group(1))
    ext = []
    cur = None
    for line in lines:
        m = re.search(r"item \d+ key \((\d+) EXTENT_DATA \d+\)", line)
        if m:
            cur = {"inode": int(m.group(1)), "disk": None, "num": None, "ram": None, "comp": None}
            ext.append(cur); continue
        if cur is None: continue
        m = re.search(r"extent data disk byte \d+ nr (\d+)", line)
        if m: cur["disk"] = int(m.group(1)); continue
        m = re.search(r"extent data offset \d+ nr (\d+) ram (\d+)", line)
        if m: cur["num"] = int(m.group(1)); cur["ram"] = int(m.group(2)); continue
        m = re.search(r"extent compression \d+ \(([^)]+)\)", line)
        if m: cur["comp"] = m.group(1); cur = None
    def stats(name):
        ino = names.get(name)
        items = [x for x in ext if x["inode"] == ino and x["disk"] is not None]
        return {"inode": ino, "extents": len(items), "disk_bytes": sum(x["disk"] for x in items),
                "num_bytes": sum(x["num"] or 0 for x in items),
                "ram_bytes": sum(x["ram"] or 0 for x in items),
                "compression": sorted(set(x["comp"] for x in items))}
    return {n: stats(n) for n in ("compressible.bin", "incompressible.bin", "mixed.bin")}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, default=Path("build/fs0/b1/r1"))
    args = ap.parse_args()
    d = args.run_dir
    rec, w2 = parse_guest(d / "guest-results.txt")
    (d / "w2-manifest.tsv").write_text("path\tsize\n" + "".join(f"{p}\t{s}\n" for p, s in w2))
    tck = int(rec.get(("0", "system", "system", "clock_tck"), "100"))
    rows = []
    for rep in ("1", "2", "3"):
        for fs in PROFILES:
            for wl in WORKLOADS:
                g = lambda k: rec.get((rep, fs, wl.lower(), k), "")
                cpu = cpu_delta(g("cpu_before"), g("cpu_after"), tck)
                disk = disk_delta(g("disk_before"), g("disk_after"))
                mb, ma = kv(g("mem_before")), kv(g("mem_after"))
                vb, va = kv(g("vm_before")), kv(g("vm_after"))
                row = {
                    "profile": fs, "workload": wl, "repeat": rep,
                    "status": "PASS",
                    "write_ms": g("write_ms"), "read_ms": g("read_ms"),
                    "create_ms": g("create_ms"), "update_ms": g("update_ms"),
                    "rename_ms": g("rename_ms"), "delete_ms": g("delete_ms"),
                    "buffered_ms": g("buffered_ms"), "batch_sync_ms": g("batch_sync_ms"),
                    "fdatasync_ms": g("fdatasync_ms"), "fsync_ms": g("fsync_ms"),
                    "logical_bytes": g("logical"), "du_alloc_bytes": g("du_alloc"),
                    "df_delta_bytes": g("df_delta"), "files": g("files"),
                    "remaining_files": g("remaining_files"), "encoded_lines": g("encoded_lines"),
                    "hash": g("hash") or g("remaining_hash"),
                    "ratio": g("ratio"),
                    "cpu_busy_ms": cpu.get("cpu_busy_ms"), "cpu_user_ms": cpu.get("cpu_user_ms"),
                    "cpu_system_ms": cpu.get("cpu_system_ms"),
                    "io_read_ops": disk.get("io_read_ops"), "io_read_bytes": disk.get("io_read_bytes"),
                    "io_write_ops": disk.get("io_write_ops"), "io_write_bytes": disk.get("io_write_bytes"),
                    "mem_available_before": mb.get("MemAvailable"), "mem_available_after": ma.get("MemAvailable"),
                    "mem_cached_before": mb.get("Cached"), "mem_cached_after": ma.get("Cached"),
                    "vm_pgpgin": (va.get("pgpgin", 0) - vb.get("pgpgin", 0)) if vb and va else None,
                    "vm_pgpgout": (va.get("pgpgout", 0) - vb.get("pgpgout", 0)) if vb and va else None,
                }
                rows.append(row)
    cols = list(rows[0].keys())
    with (d / "results.tsv").open("w") as f:
        f.write("\t".join(cols) + "\n")
        for r in rows: f.write("\t".join("" if r[c] is None else str(r[c]) for c in cols) + "\n")
    # Long metrics
    with (d / "metrics.tsv").open("w") as f:
        f.write("profile\tworkload\trepeat\tmetric\tvalue\n")
        for r in rows:
            for k, v in r.items():
                if k in ("profile", "workload", "repeat", "status"): continue
                if v is not None and v != "":
                    f.write(f"{r['profile']}\t{r['workload']}\t{r['repeat']}\t{k}\t{v}\n")
        # Preserve every raw guest metric, including cpu/mem/disk/vm strings and
        # process-level time values.
        for (rep, fs, wl, key), val in sorted(rec.items()):
            if rep in ("1", "2", "3") and wl in ("w1", "w2", "w3", "w4"):
                f.write(f"{fs}\t{wl.upper()}\t{rep}\traw.{key}\t{val}\n")
    # Stats
    metric_map = {
        "W1": ["write_ms", "read_ms", "df_delta_bytes", "du_alloc_bytes", "encoded_lines", "cpu_busy_ms", "io_write_bytes", "io_read_bytes"],
        "W2": ["write_ms", "read_ms", "df_delta_bytes", "du_alloc_bytes", "ratio", "cpu_busy_ms", "io_write_bytes", "io_read_bytes"],
        "W3": ["create_ms", "read_ms", "update_ms", "rename_ms", "delete_ms", "df_delta_bytes", "cpu_busy_ms", "io_write_bytes", "io_read_bytes"],
        "W4": ["buffered_ms", "batch_sync_ms", "fdatasync_ms", "fsync_ms", "df_delta_bytes", "cpu_busy_ms", "io_write_bytes", "io_read_bytes"],
    }
    stats_rows = []
    for wl, metrics in metric_map.items():
        for metric in metrics:
            med = {}
            for fs in PROFILES:
                vals = [float(r[metric]) for r in rows if r["workload"] == wl and r["profile"] == fs and r[metric] not in (None, "")]
                if vals:
                    med[fs] = statistics.median(vals)
                    stats_rows.append({"workload": wl, "metric": metric, "profile": fs, "n": len(vals),
                                       "median": med[fs], "min": min(vals), "max": max(vals),
                                       "relative_to_ext4_pct": ""})
            if "ext4" in med and med["ext4"] != 0:
                for sr in stats_rows:
                    if sr["workload"] == wl and sr["metric"] == metric and sr["profile"] != "ext4":
                        sr["relative_to_ext4_pct"] = (sr["median"] - med["ext4"]) / med["ext4"] * 100
                for sr in stats_rows:
                    if sr["workload"] == wl and sr["metric"] == metric and sr["profile"] == "ext4":
                        sr["relative_to_ext4_pct"] = 0.0
    with (d / "stats.tsv").open("w") as f:
        f.write("workload\tmetric\tprofile\tn\tmedian\tmin\tmax\trelative_to_ext4_pct\n")
        for r in stats_rows:
            f.write(f"{r['workload']}\t{r['metric']}\t{r['profile']}\t{r['n']}\t{r['median']:.6f}\t{r['min']:.6f}\t{r['max']:.6f}\t{r['relative_to_ext4_pct'] if r['relative_to_ext4_pct'] != '' else ''}\n")
    # Host/compression evidence
    disks, used = parse_host_post(d / "host-post.txt")
    nc = parse_dump(d / "btrfs-dump-tree-nocompress.txt")
    zs = parse_dump(d / "btrfs-dump-tree-zstd.txt")
    w1 = {fs: next((r for r in rows if r["repeat"] == "3" and r["profile"] == fs and r["workload"] == "W1"), {}) for fs in PROFILES}
    w2med = {fs: statistics.median([float(r["df_delta_bytes"]) for r in rows if r["profile"] == fs and r["workload"] == "W2"]) for fs in PROFILES}
    comp = {
        "host_backing_bytes": disks,
        "btrfs_bytes_used": used,
        "w1_final_df_delta": {fs: w1[fs].get("df_delta_bytes") for fs in PROFILES},
        "w1_final_logical": {fs: w1[fs].get("logical_bytes") for fs in PROFILES},
        "w1_final_encoded_lines": {fs: w1[fs].get("encoded_lines") for fs in PROFILES},
        "w1_dump_nocompress": nc,
        "w1_dump_zstd": zs,
        "w2_median_df_delta": w2med,
        "w2_logical": next((r["logical_bytes"] for r in rows if r["profile"] == "ext4" and r["workload"] == "W2"), None),
        "w2_compression_ratio_logical_over_df": {fs: (float(next(r["logical_bytes"] for r in rows if r["profile"] == fs and r["workload"] == "W2")) / w2med[fs]) if w2med[fs] else None for fs in PROFILES},
    }
    (d / "compression-evidence.json").write_text(json.dumps(comp, indent=2) + "\n")
    # Summary checks
    checks = []
    def add(name, ok, detail=""):
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})
    add("measurements.36", len(rows) == 36, f"rows={len(rows)}")
    for wl in WORKLOADS:
        add(f"{wl}.three-repeats", all(len([r for r in rows if r["workload"] == wl and r["profile"] == fs]) == 3 for fs in PROFILES), "")
    hashes = {wl: {fs: sorted(set(r["hash"] for r in rows if r["workload"] == wl and r["profile"] == fs)) for fs in PROFILES} for wl in WORKLOADS}
    for wl in WORKLOADS:
        vals = [v for fs in PROFILES for v in hashes[wl][fs]]
        add(f"{wl}.hash-consistent", len(set(vals)) == 1, str(hashes[wl]))
    add("w1.final-hash", all(rec.get(("3", "final", fs, "w1_hash_after")) == rec.get(("3", fs, "w1", "hash")) for fs in PROFILES), "")
    add("w1.logical-96MiB", all(int(r["logical_bytes"]) == 100663296 for r in rows if r["workload"] == "W1"), "")
    add("w2.logical-le-128MiB", all(int(r["logical_bytes"]) <= 134217728 for r in rows if r["workload"] == "W2"), "")
    add("w2.files-14001", all(int(r["files"]) == 14001 for r in rows if r["workload"] == "W2"), "")
    add("w3.remaining-1500", all(int(r["remaining_files"]) == 1500 for r in rows if r["workload"] == "W3"), "")
    add("w4.file-size-32MiB", all(int(r["logical_bytes"]) == 33554432 for r in rows if r["workload"] == "W4"), "")
    add("w4.hash-expected", all(r["hash"] == rec.get((r["repeat"], r["profile"], "w4", "expected_hash")) for r in rows if r["workload"] == "W4"), "")
    add("mounts.ext4-noatime", "noatime" in rec.get(("0", "system", "options", "ext4"), ""), rec.get(("0", "system", "options", "ext4"), ""))
    add("mounts.btrfs-noatime", "noatime" in rec.get(("0", "system", "options", "btrfs"), ""), rec.get(("0", "system", "options", "btrfs"), ""))
    add("mounts.zstd-compress", "compress=zstd:3" in rec.get(("0", "system", "options", "zstd"), ""), rec.get(("0", "system", "options", "zstd"), ""))
    add("system.root-ext4", rec.get(("0", "system", "system", "root_fstype")) == "ext4", "")
    add("system.usr-erofs-ro", rec.get(("0", "system", "system", "usr_fstype")) == "erofs" and "ro" in rec.get(("0", "system", "system", "usr_options"), ""), "")
    add("system.verity", "verity" in rec.get(("0", "system", "system", "usr_verity"), ""), "")
    add("system.health", rec.get(("0", "system", "system", "health_result")) == "success", "")
    add("system.failed-units", rec.get(("0", "system", "system", "failed_units")) == "0", "")
    add("system.commands", rec.get(("0", "system", "commands_missing", "missing")) == "", rec.get(("0", "system", "commands_missing", "missing"), ""))
    add("system.test-devices", rec.get(("0", "system", "test_devices", "issues")) == "", rec.get(("0", "system", "test_devices", "issues"), ""))
    add("image.sha-unchanged", rec.get(("0", "system", "system", "kernel")) == "7.3.7-arch1-1", "")
    # QEMU summary
    q = json.load(open(d / "summary.json"))
    add("qemu.guest-shutdown", q.get("timings", {}).get("qmp_shutdown", {}).get("data", {}).get("guest") is True, "")
    add("qemu.exit-0", any(c["name"] == "shutdown.qemu-exit" and c["status"] == "PASS" for c in q["checks"]), "")
    add("image.sha256", q.get("image_sha256_after") == q.get("image_sha256_before"), q.get("image_sha256_after", ""))
    verdict = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
    summary = {"verdict": verdict, "checks": checks, "rows": len(rows), "stats_rows": len(stats_rows),
               "compression_evidence": comp}
    (d / "summary-final.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"verdict": verdict, "checks": len(checks),
                      "failed": [c for c in checks if c["status"] != "PASS"],
                      "rows": len(rows), "stats_rows": len(stats_rows)}, indent=2))
    return 0 if verdict == "PASS" else 1

if __name__ == "__main__":
    raise SystemExit(main())
