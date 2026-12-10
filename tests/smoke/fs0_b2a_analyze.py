#!/usr/bin/env python3
"""Analyze FS0-B2-A guest output into results.tsv, metrics.tsv and stats.tsv."""
from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path

PROFILES = ("ext4", "btrfs", "zstd")
REPEATS = ("1", "2", "3")
DB_EXPECTED_SHA = "be857734dddb9ab43143e9e2799722598586c017a5007bec31a7b2b441e808c5"
J1_EXPECTED_SHA = "49c76e875efe791cc4ca2f24414fa2eb57b8e36246585c36521025c87bf408de"
DB_EXPECTED_COUNT = 20000
J1_EXPECTED_COUNT = 10000


def parse_guest(path: Path):
    rec = {}
    for line in path.read_text(errors="replace").splitlines():
        if not line.startswith("B2A\t"):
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
    return {
        "cpu_total_ms": total * 1000 / tck,
        "cpu_busy_ms": busy * 1000 / tck,
        "cpu_user_ms": d[0] * 1000 / tck,
        "cpu_system_ms": d[2] * 1000 / tck,
        "cpu_idle_ms": d[3] * 1000 / tck,
        "cpu_iowait_ms": d[4] * 1000 / tck,
    }


def disk_delta(before, after):
    b, a = ints(before), ints(after)
    if len(b) != 4 or len(a) != 4:
        return {}
    d = [y - x for x, y in zip(b, a)]
    return {
        "io_read_ops": d[0],
        "io_read_bytes": d[1] * 512,
        "io_write_ops": d[2],
        "io_write_bytes": d[3] * 512,
    }


def phase_ms(rec, rep, fs, wl, phase):
    a = num(rec.get((rep, fs, wl, f"{phase}_start_now_ns"), ""))
    b = num(rec.get((rep, fs, wl, f"{phase}_end_now_ns"), ""))
    if a is None or b is None:
        return None
    return (b - a) / 1_000_000


def df_delta(rec, rep, fs, wl, phase):
    a = num(rec.get((rep, fs, wl, f"{phase}_start_df_used"), ""))
    b = num(rec.get((rep, fs, wl, f"{phase}_end_df_used"), ""))
    if a is None or b is None:
        return None
    return b - a


def max_metric(rec, rep, fs, wl, phases, edge, suffix):
    vals = []
    for ph in phases:
        v = num(rec.get((rep, fs, wl, f"{ph}_{edge}_{suffix}"), ""))
        if v is not None:
            vals.append(v)
    return max(vals) if vals else None


def g(rec, rep, fs, wl, key):
    return rec.get((rep, fs, wl, key), "")


def build_rows(rec):
    tck = int(num(g(rec, "0", "system", "system", "clock_tck")) or 100)
    rows = []
    for rep in REPEATS:
        for fs in PROFILES:
            # ---------------- DB1 ----------------
            phases = ("create", "insert", "update", "delete", "select", "checkpoint")
            cpu = cpu_delta(g(rec, rep, fs, "DB1", "create_start_cpu_stat"),
                            g(rec, rep, fs, "DB1", "checkpoint_end_cpu_stat"), tck)
            io = disk_delta(g(rec, rep, fs, "DB1", "create_start_disk"),
                            g(rec, rep, fs, "DB1", "checkpoint_end_disk"))
            mb = kv(g(rec, rep, fs, "DB1", "create_start_mem"))
            ma = kv(g(rec, rep, fs, "DB1", "checkpoint_end_mem"))
            db = {
                "profile": fs, "workload": "DB1", "repeat": rep,
                "status": g(rec, rep, fs, "DB1", "status") or "MISSING",
                "db_create_ms": phase_ms(rec, rep, fs, "DB1", "create"),
                "db_insert_ms": phase_ms(rec, rep, fs, "DB1", "insert"),
                "db_update_ms": phase_ms(rec, rep, fs, "DB1", "update"),
                "db_delete_ms": phase_ms(rec, rep, fs, "DB1", "delete"),
                "db_select_ms": phase_ms(rec, rep, fs, "DB1", "select"),
                "db_checkpoint_ms": phase_ms(rec, rep, fs, "DB1", "checkpoint"),
                "db_reopen_ms": num(g(rec, rep, fs, "DB1", "reopen_ms")),
                "db_total_wall_ms": num(g(rec, rep, fs, "DB1", "total_wall_ms")),
                "db_rows_initial": 16000, "db_rows_inserted": 5000,
                "db_rows_updated": 5000, "db_rows_deleted": 1000,
                "db_rows_selected": 2000, "db_rows_final": 20000,
                "db_bytes": num(g(rec, rep, fs, "DB1", "db_bytes")),
                "db_wal_bytes": num(g(rec, rep, fs, "DB1", "checkpoint_end_wal_bytes")),
                "db_shm_bytes": num(g(rec, rep, fs, "DB1", "checkpoint_end_shm_bytes")),
                "db_wal_peak_bytes": max_metric(rec, rep, fs, "DB1",
                                                ("create", "insert", "update", "delete"), "end", "wal_bytes"),
                "db_dir_alloc_bytes": num(g(rec, rep, fs, "DB1", "db_dir_alloc_bytes")),
                "db_df_delta_create": df_delta(rec, rep, fs, "DB1", "create"),
                "db_df_delta_insert": df_delta(rec, rep, fs, "DB1", "insert"),
                "db_df_delta_update": df_delta(rec, rep, fs, "DB1", "update"),
                "db_df_delta_delete": df_delta(rec, rep, fs, "DB1", "delete"),
                "db_df_delta_select": df_delta(rec, rep, fs, "DB1", "select"),
                "db_df_delta_checkpoint": df_delta(rec, rep, fs, "DB1", "checkpoint"),
                "db_df_delta_total": (num(g(rec, rep, fs, "DB1", "checkpoint_end_df_used")) -
                                      num(g(rec, rep, fs, "DB1", "create_start_df_used"))
                                      if num(g(rec, rep, fs, "DB1", "checkpoint_end_df_used")) is not None and
                                      num(g(rec, rep, fs, "DB1", "create_start_df_used")) is not None else None),
                "db_integrity": g(rec, rep, fs, "DB1", "verify_integrity"),
                "db_run_integrity": g(rec, rep, fs, "DB1", "run_integrity"),
                "db_count": num(g(rec, rep, fs, "DB1", "verify_count")),
                "db_updated": num(g(rec, rep, fs, "DB1", "verify_updated")),
                "db_deleted_absent": num(g(rec, rep, fs, "DB1", "verify_deleted_absent")),
                "db_logical_sha256": g(rec, rep, fs, "DB1", "verify_logical_sha256"),
                "db_reopen_count": num(g(rec, rep, fs, "DB1", "reopen_count")),
                "db_pragma_journal_mode": g(rec, rep, fs, "DB1", "final_pragma_journal_mode"),
                "db_pragma_synchronous": g(rec, rep, fs, "DB1", "final_pragma_synchronous"),
                "db_pragma_page_size": num(g(rec, rep, fs, "DB1", "final_pragma_page_size")),
                "db_pragma_cache_size": num(g(rec, rep, fs, "DB1", "final_pragma_cache_size")),
                "db_pragma_wal_autocheckpoint": num(g(rec, rep, fs, "DB1", "final_pragma_wal_autocheckpoint")),
                "db_cpu_busy_ms": cpu.get("cpu_busy_ms"),
                "db_cpu_user_ms": cpu.get("cpu_user_ms"),
                "db_cpu_system_ms": cpu.get("cpu_system_ms"),
                "db_proc_real_s": num(g(rec, rep, fs, "DB1", "proc_real_s")),
                "db_proc_user_s": num(g(rec, rep, fs, "DB1", "proc_user_s")),
                "db_proc_sys_s": num(g(rec, rep, fs, "DB1", "proc_sys_s")),
                "db_sqlite_hwm_kb": max_metric(rec, rep, fs, "DB1",
                                                ("create", "insert", "update", "delete", "select", "checkpoint"),
                                                "end", "sqlite_hwm_kb"),
                "db_io_read_bytes": io.get("io_read_bytes"),
                "db_io_write_bytes": io.get("io_write_bytes"),
                "db_io_write_ops": io.get("io_write_ops"),
                "db_mem_available_before": mb.get("MemAvailable"),
                "db_mem_available_after": ma.get("MemAvailable"),
            }
            for key in ("create", "insert", "update", "delete"):
                t = db.get(f"db_{key}_ms")
                n = {"create": 160, "insert": 100, "update": 100, "delete": 50}[key]
                db[f"db_{key}_tps"] = (n / (t / 1000.0)) if t else None
            t = db.get("db_select_ms")
            db["db_select_qps"] = (2000 / (t / 1000.0)) if t else None
            rows.append(db)

            # ---------------- J1 ----------------
            jcpu = cpu_delta(g(rec, rep, fs, "J1", "send_start_cpu_stat"),
                             g(rec, rep, fs, "J1", "sync_end_cpu_stat"), tck)
            jio = disk_delta(g(rec, rep, fs, "J1", "send_start_disk"),
                             g(rec, rep, fs, "J1", "sync_end_disk"))
            jb = kv(g(rec, rep, fs, "J1", "send_start_mem"))
            ja = kv(g(rec, rep, fs, "J1", "sync_end_mem"))
            ju = num(g(rec, rep, fs, "J1", "send_start_journald_utime"))
            jsu = num(g(rec, rep, fs, "J1", "send_start_journald_stime"))
            jeu = num(g(rec, rep, fs, "J1", "sync_end_journald_utime"))
            jes = num(g(rec, rep, fs, "J1", "sync_end_journald_stime"))
            jcpu_proc = ((jeu - ju) + (jes - jsu)) * 1000 / tck if None not in (ju, jsu, jeu, jes) else None
            jd = {
                "profile": fs, "workload": "J1", "repeat": rep,
                "status": g(rec, rep, fs, "J1", "status") or "MISSING",
                "j1_send_ms": num(g(rec, rep, fs, "J1", "send_ms")),
                "j1_ingest_ms": num(g(rec, rep, fs, "J1", "ingest_ms")),
                "j1_sync_ms": num(g(rec, rep, fs, "J1", "sync_ms")),
                "j1_persist_total_ms": num(g(rec, rep, fs, "J1", "persist_total_ms")),
                "j1_total_to_disk_ms": (
                    (num(g(rec, rep, fs, "J1", "send_ms")) or 0) +
                    (num(g(rec, rep, fs, "J1", "ingest_ms")) or 0) +
                    (num(g(rec, rep, fs, "J1", "sync_ms")) or 0)
                    if all(num(g(rec, rep, fs, "J1", k)) is not None
                           for k in ("send_ms", "ingest_ms", "sync_ms")) else None),
                "j1_read_ms": num(g(rec, rep, fs, "J1", "read_ms")),
                "j1_filter_ms": num(g(rec, rep, fs, "J1", "filter_ms")),
                "j1_stop_ms": num(g(rec, rep, fs, "J1", "stop_ms")),
                "j1_verify_ms": num(g(rec, rep, fs, "J1", "verify_ms")),
                "j1_messages": num(g(rec, rep, fs, "J1", "count_after_sync")),
                "j1_unique_seq": num(g(rec, rep, fs, "J1", "unique_seq")),
                "j1_unique_lines": num(g(rec, rep, fs, "J1", "unique_lines")),
                "j1_filter_count": num(g(rec, rep, fs, "J1", "filter_count")),
                "j1_seq_sum": num(g(rec, rep, fs, "J1", "seq_sum")),
                "j1_journal_files": num(g(rec, rep, fs, "J1", "journal_files")),
                "j1_journal_bytes": num(g(rec, rep, fs, "J1", "journal_bytes")),
                "j1_df_delta": (num(g(rec, rep, fs, "J1", "sync_end_df_used")) -
                                num(g(rec, rep, fs, "J1", "send_start_df_used"))
                                if num(g(rec, rep, fs, "J1", "sync_end_df_used")) is not None and
                                num(g(rec, rep, fs, "J1", "send_start_df_used")) is not None else None),
                "j1_verify_rc": num(g(rec, rep, fs, "J1", "verify_rc")),
                "j1_verify_remount_rc": num(g(rec, rep, fs, "J1", "remount_verify_rc")),
                "j1_remount_count": num(g(rec, rep, fs, "J1", "remount_count")),
                "j1_logical_sha256": g(rec, rep, fs, "J1", "logical_sha256"),
                "j1_remount_logical_sha256": g(rec, rep, fs, "J1", "remount_logical_sha256"),
                "j1_cpu_busy_ms": jcpu.get("cpu_busy_ms"),
                "j1_cpu_user_ms": jcpu.get("cpu_user_ms"),
                "j1_cpu_system_ms": jcpu.get("cpu_system_ms"),
                "j1_journald_cpu_ms": jcpu_proc,
                "j1_journald_hwm_kb": max_metric(rec, rep, fs, "J1",
                                                  ("send", "sync", "read"), "end", "journald_hwm_kb"),
                "j1_proc_real_s": num(g(rec, rep, fs, "J1", "send_proc_real_s")),
                "j1_proc_user_s": num(g(rec, rep, fs, "J1", "send_proc_user_s")),
                "j1_proc_sys_s": num(g(rec, rep, fs, "J1", "send_proc_sys_s")),
                "j1_io_read_bytes": jio.get("io_read_bytes"),
                "j1_io_write_bytes": jio.get("io_write_bytes"),
                "j1_io_write_ops": jio.get("io_write_ops"),
                "j1_mem_available_before": jb.get("MemAvailable"),
                "j1_mem_available_after": ja.get("MemAvailable"),
            }
            rows.append(jd)
    return rows


DB_COLS = [
    "profile", "workload", "repeat", "status",
    "db_create_ms", "db_insert_ms", "db_update_ms", "db_delete_ms",
    "db_select_ms", "db_checkpoint_ms", "db_reopen_ms", "db_total_wall_ms",
    "db_create_tps", "db_insert_tps", "db_update_tps", "db_delete_tps", "db_select_qps",
    "db_rows_initial", "db_rows_inserted", "db_rows_updated", "db_rows_deleted",
    "db_rows_selected", "db_rows_final",
    "db_bytes", "db_wal_bytes", "db_shm_bytes", "db_wal_peak_bytes", "db_dir_alloc_bytes",
    "db_df_delta_create", "db_df_delta_insert", "db_df_delta_update", "db_df_delta_delete",
    "db_df_delta_select", "db_df_delta_checkpoint", "db_df_delta_total",
    "db_integrity", "db_run_integrity", "db_count", "db_updated", "db_deleted_absent",
    "db_logical_sha256", "db_reopen_count",
    "db_pragma_journal_mode", "db_pragma_synchronous", "db_pragma_page_size",
    "db_pragma_cache_size", "db_pragma_wal_autocheckpoint",
    "db_cpu_busy_ms", "db_cpu_user_ms", "db_cpu_system_ms",
    "db_proc_real_s", "db_proc_user_s", "db_proc_sys_s", "db_sqlite_hwm_kb",
    "db_io_read_bytes", "db_io_write_bytes", "db_io_write_ops",
    "db_mem_available_before", "db_mem_available_after",
    "j1_send_ms", "j1_ingest_ms", "j1_sync_ms", "j1_persist_total_ms", "j1_total_to_disk_ms",
    "j1_read_ms", "j1_filter_ms", "j1_stop_ms", "j1_verify_ms",
    "j1_messages", "j1_unique_seq", "j1_unique_lines", "j1_filter_count", "j1_seq_sum",
    "j1_journal_files", "j1_journal_bytes", "j1_df_delta",
    "j1_verify_rc", "j1_verify_remount_rc", "j1_remount_count",
    "j1_logical_sha256", "j1_remount_logical_sha256",
    "j1_cpu_busy_ms", "j1_cpu_user_ms", "j1_cpu_system_ms", "j1_journald_cpu_ms",
    "j1_journald_hwm_kb",
    "j1_proc_real_s", "j1_proc_user_s", "j1_proc_sys_s",
    "j1_io_read_bytes", "j1_io_write_bytes", "j1_io_write_ops",
    "j1_mem_available_before", "j1_mem_available_after",
]

STAT_METRICS = {
    "DB1": [
        "db_create_ms", "db_insert_ms", "db_update_ms", "db_delete_ms",
        "db_select_ms", "db_checkpoint_ms", "db_reopen_ms", "db_total_wall_ms",
        "db_create_tps", "db_insert_tps", "db_update_tps", "db_delete_tps", "db_select_qps",
        "db_bytes", "db_wal_peak_bytes", "db_dir_alloc_bytes", "db_df_delta_total",
        "db_cpu_busy_ms", "db_proc_user_s", "db_proc_sys_s", "db_sqlite_hwm_kb",
        "db_io_write_bytes",
    ],
    "J1": [
        "j1_send_ms", "j1_ingest_ms", "j1_sync_ms", "j1_persist_total_ms", "j1_total_to_disk_ms",
        "j1_read_ms", "j1_filter_ms", "j1_verify_ms",
        "j1_journal_bytes", "j1_df_delta", "j1_cpu_busy_ms", "j1_journald_cpu_ms",
        "j1_journald_hwm_kb", "j1_io_write_bytes",
    ],
}


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6f}"
    return str(v)


def write_results(rows, out_dir: Path):
    lines = ["\t".join(DB_COLS)]
    for r in rows:
        lines.append("\t".join(fmt(r.get(c)) for c in DB_COLS))
    (out_dir / "results.tsv").write_text("\n".join(lines) + "\n")


def write_metrics(rec, rows, out_dir: Path):
    lines = ["profile\tworkload\trepeat\tmetric\tvalue"]
    for (rep, fs, wl, key), val in sorted(rec.items(), key=lambda x: (x[0][2], x[0][1], x[0][0], x[0][3])):
        lines.append(f"{fs}\t{wl}\t{rep}\t{key}\t{val}")
    for r in rows:
        for k, v in r.items():
            if k in ("profile", "workload", "repeat", "status"):
                continue
            if v is not None:
                lines.append(f"{r['profile']}\t{r['workload']}\t{r['repeat']}\tcalc_{k}\t{fmt(v)}")
    (out_dir / "metrics.tsv").write_text("\n".join(lines) + "\n")


def write_stats(rows, out_dir: Path):
    lines = ["workload\tmetric\tprofile\tn\tmedian\tmin\tmax\trelative_to_ext4_pct"]
    for wl, metrics in STAT_METRICS.items():
        for metric in metrics:
            med = {}
            for fs in PROFILES:
                vals = [r.get(metric) for r in rows if r["workload"] == wl and r["profile"] == fs]
                vals = [v for v in vals if isinstance(v, (int, float))]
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
    (out_dir / "stats.tsv").write_text("\n".join(lines) + "\n")


def write_space(rows, out_dir: Path):
    lines = ["workload\tmetric\tprofile\tmedian"]
    for wl, metric in (("DB1", "db_bytes"), ("DB1", "db_df_delta_total"),
                       ("J1", "j1_journal_bytes"), ("J1", "j1_df_delta")):
        for fs in PROFILES:
            vals = [float(r[metric]) for r in rows
                    if r["workload"] == wl and r["profile"] == fs and isinstance(r.get(metric), (int, float))]
            lines.append(f"{wl}\t{metric}\t{fs}\t{statistics.median(vals):.0f}" if vals else
                         f"{wl}\t{metric}\t{fs}\t")
    (out_dir / "space-summary.tsv").write_text("\n".join(lines) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, default=Path("build/fs0/b2-a"))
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

    sysrec = lambda k: rec.get(("0", "system", "system", k), "")
    add("tooling.sqlite", bool(sysrec("sqlite_version").strip()), sysrec("sqlite_version"))
    add("tooling.systemd", "systemd" in sysrec("systemd_version"), sysrec("systemd_version"))
    add("system.commands", sysrec("commands_missing") == "", sysrec("commands_missing"))
    add("system.root-ext4", sysrec("root_fstype") == "ext4", sysrec("root_fstype"))
    add("system.usr-erofs-ro", sysrec("usr_fstype") == "erofs" and "ro" in sysrec("usr_options"),
        f"{sysrec('usr_fstype')}; {sysrec('usr_options')}")
    add("system.usr-verity", "verity" in sysrec("usr_verity"), sysrec("usr_verity")[:160])
    add("system.usrhash", "88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb" in sysrec("usr_verity"),
        sysrec("usr_verity")[:200])
    add("system.health", sysrec("health_active") == "active" and sysrec("health_result") == "success",
        f"{sysrec('health_active')}/{sysrec('health_result')}")
    add("system.failed-units", sysrec("failed_units") == "0", sysrec("failed_units"))
    add("system.main-journal", sysrec("main_journal_active") == "active", sysrec("main_journal_active"))
    add("system.test-devices", "rootdev" not in sysrec("test_devices"), sysrec("test_devices"))
    for fs in PROFILES:
        fst = sysrec(f"mount_{fs}_fstype")
        opts = sysrec(f"mount_{fs}_options")
        want = "ext4" if fs == "ext4" else "btrfs"
        opt_ok = "noatime" in opts and "discard" not in opts.replace("nodiscard", "")
        if fs == "zstd":
            opt_ok = opt_ok and "compress=zstd:3" in opts
        add(f"mount.{fs}", fst == want and opt_ok, f"{fst}; {opts}")

    for r in rows:
        tag = f"{r['profile']}.{r['workload']}.r{r['repeat']}"
        add(f"status.{tag}", r["status"] == "PASS", r["status"])
    dbs = [r for r in rows if r["workload"] == "DB1"]
    j1s = [r for r in rows if r["workload"] == "J1"]
    j1_expected = rec.get(("0", "corpus", "J1", "messages_sorted_sha256"), "")
    add("j1.corpus-reference", j1_expected == J1_EXPECTED_SHA,
        f"{j1_expected} / {J1_EXPECTED_SHA}")
    add("db.logical-sha-all", all(r["db_logical_sha256"] == DB_EXPECTED_SHA for r in dbs),
        ",".join(sorted({r["db_logical_sha256"] for r in dbs})))
    add("db.count-all", all(r["db_count"] == DB_EXPECTED_COUNT for r in dbs),
        str(sorted({r["db_count"] for r in dbs})))
    add("db.updated-all", all(r["db_updated"] == 5000 for r in dbs),
        str(sorted({r["db_updated"] for r in dbs})))
    add("db.deleted-absent-all", all(r["db_deleted_absent"] == 0 for r in dbs),
        str(sorted({r["db_deleted_absent"] for r in dbs})))
    add("db.integrity-all", all(r["db_integrity"] == "ok" for r in dbs),
        str(sorted({r["db_integrity"] for r in dbs})))
    add("db.pragma-wal-all", all(r["db_pragma_journal_mode"] == "wal" for r in dbs),
        str(sorted({r["db_pragma_journal_mode"] for r in dbs})))
    add("db.pragma-sync-full-all", all(r["db_pragma_synchronous"] == "2" for r in dbs),
        str(sorted({r["db_pragma_synchronous"] for r in dbs})))
    add("db.pragma-page-size-all", all(r["db_pragma_page_size"] == 4096 for r in dbs),
        str(sorted({r["db_pragma_page_size"] for r in dbs})))
    add("db.pragma-cache-all", all(r["db_pragma_cache_size"] == -8192 for r in dbs),
        str(sorted({r["db_pragma_cache_size"] for r in dbs})))
    add("db.pragma-autocheckpoint-all", all(r["db_pragma_wal_autocheckpoint"] == 0 for r in dbs),
        str(sorted({r["db_pragma_wal_autocheckpoint"] for r in dbs})))
    add("db.checkpoint-truncated-all", all(r["db_wal_bytes"] == 0 for r in dbs),
        str(sorted({r["db_wal_bytes"] for r in dbs})))
    add("db.wal-generated-all", all((r["db_wal_peak_bytes"] or 0) > 0 for r in dbs),
        str(sorted({r["db_wal_peak_bytes"] for r in dbs})))
    add("db.reopen-count-all", all(r["db_reopen_count"] == 20000 for r in dbs),
        str(sorted({r["db_reopen_count"] for r in dbs})))
    add("j1.logical-sha-all", all(r["j1_logical_sha256"] == j1_expected for r in j1s),
        ",".join(sorted({r["j1_logical_sha256"] for r in j1s})))
    add("j1.count-all", all(r["j1_messages"] == J1_EXPECTED_COUNT for r in j1s),
        str(sorted({r["j1_messages"] for r in j1s})))
    add("j1.unique-seq-all", all(r["j1_unique_seq"] == J1_EXPECTED_COUNT for r in j1s),
        str(sorted({r["j1_unique_seq"] for r in j1s})))
    add("j1.unique-lines-all", all(r["j1_unique_lines"] == J1_EXPECTED_COUNT for r in j1s),
        str(sorted({r["j1_unique_lines"] for r in j1s})))
    add("j1.seq-sum-all", all(r["j1_seq_sum"] == 50005000 for r in j1s),
        str(sorted({r["j1_seq_sum"] for r in j1s})))
    add("j1.filter-all", all(r["j1_filter_count"] == 1000 for r in j1s),
        str(sorted({r["j1_filter_count"] for r in j1s})))
    add("j1.verify-all", all(r["j1_verify_rc"] == 0 for r in j1s),
        str(sorted({r["j1_verify_rc"] for r in j1s})))
    add("j1.remount-verify-all", all(r["j1_verify_remount_rc"] == 0 for r in j1s),
        str(sorted({r["j1_verify_remount_rc"] for r in j1s})))
    add("j1.remount-count-all", all(r["j1_remount_count"] == J1_EXPECTED_COUNT for r in j1s),
        str(sorted({r["j1_remount_count"] for r in j1s})))
    add("j1.remount-sha-all", all(r["j1_remount_logical_sha256"] == j1_expected for r in j1s),
        ",".join(sorted({r["j1_remount_logical_sha256"] for r in j1s})))

    summary_path = d / "summary.json"
    host = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    add("host.verdict", host.get("verdict") == "PASS", str(host.get("verdict")))
    add("host.image-sha", host.get("image_sha256_before") == host.get("image_sha256_after"),
        f"{host.get('image_sha256_before')} / {host.get('image_sha256_after')}")
    add("host.image-sha-expected", host.get("image_sha256_after") ==
        "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315",
        str(host.get("image_sha256_after")))
    qemu_exit = [c for c in host.get("checks", []) if c.get("name") == "shutdown.qemu-exit"]
    add("host.qemu-exit", bool(qemu_exit) and qemu_exit[0].get("status") == "PASS",
        str(qemu_exit))
    add("host.qemu-launches", host.get("qemu_launches") == 1, str(host.get("qemu_launches")))

    verdict = "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL"
    out = {"tool": "ladentra-fs0-b2a-analyze", "verdict": verdict,
           "checks": checks, "rows": len(rows),
           "db_expected_sha": DB_EXPECTED_SHA, "j1_expected_sha": J1_EXPECTED_SHA}
    (d / "summary-final.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({"verdict": verdict, "rows": len(rows),
                      "failed": [c for c in checks if c["status"] == "FAIL"]}, indent=2))
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
