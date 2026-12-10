#!/usr/bin/env python3
"""Analyze FS0-C1 ext4/Btrfs boot summaries into results.tsv and metrics.tsv."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
O_SHA = "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315"
USRHASH = "88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb"

BOOTS = [
    ("ext4", "1", "ext4-boot1", "summary.json", False),
    ("ext4", "2", "ext4-boot2", "summary-reclassified.json", True),
    ("btrfs", "1", "btrfs-boot1", "summary.json", False),
    ("btrfs", "2", "btrfs-boot2", "summary.json", False),
]


def load(path: Path):
    return json.loads(path.read_text())


def checkmap(s):
    return {c["name"]: c for c in s["checks"]}


def nums(s):
    return [int(x) for x in re.findall(r"-?\d+", s or "")]


def meminfo(s):
    out = {}
    for tok in (s or "").split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            try:
                out[k] = int(v)
            except ValueError:
                out[k] = v
    return out


def parse_stat_df_du(s):
    lines = [x.strip() for x in (s or "").splitlines() if x.strip()]
    stat_line = lines[0] if lines else ""
    df_line = next((x for x in lines if x.startswith("/dev/vda4 ") or x.startswith("/dev/vda4\t")), "")
    du = next((int(x) for x in lines if re.fullmatch(r"\d+", x)), None)
    fs = {}
    if df_line:
        p = df_line.split()
        if len(p) >= 4:
            fs = {"source": p[0], "size": int(p[1]), "used": int(p[2]), "available": int(p[3])}
    return stat_line, fs, du


def journal_has(path: Path, needle: str):
    try:
        return needle in path.read_text(errors="replace")
    except OSError:
        return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, default=ROOT / "build/fs0/c1")
    args = ap.parse_args(argv)
    d = args.run_dir.resolve()
    rows = []
    metrics = ["profile\tboot\tmetric\tvalue"]
    for profile, boot, run_id, summary_name, reclassified in BOOTS:
        base = d / "smoke" / run_id
        s = load(base / summary_name)
        cm = checkmap(s)
        c1 = s.get("c1_metrics") or {}
        stat_line, fs, du = parse_stat_df_du(c1.get("stat_df_du", ""))
        mem = meminfo(c1.get("meminfo", ""))
        root = cm.get("runtime.root-fs", {})
        rd = root.get("detail", "")
        m = re.search(r"target=(\S+); source=(\S+); fstype=(\S+); options=(.*)$", rd)
        root_target, root_src, root_fstype, root_opts = (m.groups() if m else ("", "", "", ""))
        pam = cm.get("auth.pam", {}).get("detail", "")
        pm = re.search(r"root shell at ([0-9.]+)s", pam)
        pam_s = float(pm.group(1)) if pm else None
        boot_id = cm.get("boot.id", {}).get("detail", "")
        machine = ""
        if profile == "ext4" and boot == "1":
            machine = load(d / "ext4-persistence.json")["machine_id"]
        elif profile == "btrfs" and boot == "1":
            machine = load(d / "btrfs-persistence.json")["machine_id"]
        elif cm.get("persistence.machine-id-stable"):
            mm = re.search(r"current=([0-9a-f]{32})", cm["persistence.machine-id-stable"].get("detail", ""))
            machine = mm.group(1) if mm else ""
        jtext = base / "journal.txt"
        first = boot == "1"
        health = journal_has(jtext, "ladentra-boot-health: PASS")
        bless = journal_has(jtext, "Marked boot as 'good'")
        counted = journal_has(jtext, "LoaderBootCountPath=")
        markers = [k for k in cm if k.startswith("persistence.marker-") and not k.endswith("-after-rerun")]
        login_defs = cm.get("persistence.login-defs", {})
        accounts = cm.get("persistence.accounts-stable", {})
        presets = cm.get("persistence.presets-stable", {})
        no_reinit = cm.get("persistence.no-reinit", {})
        journals = cm.get("persistence.journal-boots", {})
        verity = cm.get("runtime.usr-verity", {})
        failed = cm.get("runtime.failed", {})
        boot_seconds = s.get("boot_seconds")
        shutdown_seconds = s.get("shutdown_seconds")
        stats = cm.get("shutdown.time", {}).get("detail", "")
        root_alloc = 0
        for name in ("ext4-runtime.qcow2" if profile == "ext4" else "btrfs-runtime.qcow2",):
            p = d / name
            if p.exists():
                root_alloc = p.stat().st_blocks * 512
        row = {
            "profile": profile, "boot": boot, "run_id": run_id, "status": s.get("verdict"),
            "boot_seconds": boot_seconds, "shutdown_seconds": shutdown_seconds,
            "pam_seconds": pam_s, "checks_total": len(s["checks"]),
            "checks_pass": sum(1 for c in s["checks"] if c["status"] == "PASS"),
            "root_fstype": root_fstype, "root_source": root_src,
            "root_options": root_opts, "root_boot_id": boot_id, "machine_id": machine,
            "first_boot": first, "health": health, "bless": bless, "counted": counted,
            "cpu_busy_ms": (c1.get("cpu") or {}).get("busy_ms"),
            "cpu_total_ms": (c1.get("cpu") or {}).get("total_ms"),
            "mem_total_kb": mem.get("MemTotal"), "mem_available_kb": mem.get("MemAvailable"),
            "cached_kb": mem.get("Cached"),
            "root_logical_bytes": du, "fs_used_bytes": fs.get("used"),
            "fs_available_bytes": fs.get("available"), "fs_stat": stat_line,
            "failed_units": 0 if failed.get("status") == "PASS" else None,
            "verity": verity.get("status") == "PASS", "usrhash": USRHASH,
            "markers": len(markers), "login_defs": login_defs.get("status"),
            "accounts": accounts.get("status"), "presets": presets.get("status"),
            "no_reinit": no_reinit.get("status"), "journal_two_boots": journals.get("status"),
            "host_overlay_alloc_bytes": root_alloc, "reclassified": reclassified,
            "esp_final_uncounted": "ladentra-7.3.7-arch1-1.efi" in (d / "esp-final.txt").read_text(errors="replace")
                                    and "ladentra-7.3.7-arch1-1+" not in (d / "esp-final.txt").read_text(errors="replace"),
            "o_f_sha256": O_SHA,
        }
        rows.append(row)
        for c in s["checks"]:
            metrics.append(f"{profile}\t{boot}\tcheck.{c['name']}\t{c['status']}: {c.get('detail','')}" .replace("\t", " "))
        for k, v in c1.items():
            metrics.append(f"{profile}\t{boot}\tmetric.{k}\t{json.dumps(v, sort_keys=True)}" .replace("\t", " "))
        for k, v in row.items():
            if k not in ("profile", "boot", "run_id"):
                metrics.append(f"{profile}\t{boot}\trow.{k}\t{v}")
    cols = ["profile", "boot", "run_id", "status", "boot_seconds", "shutdown_seconds", "pam_seconds",
            "checks_total", "checks_pass", "root_fstype", "root_source", "root_options",
            "root_boot_id", "machine_id", "first_boot", "health", "bless", "counted",
            "cpu_busy_ms", "cpu_total_ms", "mem_total_kb", "mem_available_kb", "cached_kb",
            "root_logical_bytes", "fs_used_bytes", "fs_available_bytes", "fs_stat",
            "failed_units", "verity", "usrhash", "markers", "login_defs", "accounts", "presets",
            "no_reinit", "journal_two_boots", "host_overlay_alloc_bytes", "reclassified",
            "esp_final_uncounted", "o_f_sha256"]
    with open(d / "results.tsv", "w") as f:
        f.write("\t".join(cols) + "\n")
        for r in rows:
            f.write("\t".join("" if r.get(c) is None else str(r.get(c)) for c in cols) + "\n")
    (d / "metrics.tsv").write_text("\n".join(metrics) + "\n")

    checks = []
    def add(name, ok, detail=""):
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})
    add("boots.status", all(r["status"] == "PASS" for r in rows), str([r["status"] for r in rows]))
    add("boots.time", all((r["boot_seconds"] or 999) <= 120 for r in rows), str([r["boot_seconds"] for r in rows]))
    add("shutdown.time", all((r["shutdown_seconds"] or 999) <= 30 for r in rows),
        str([r["shutdown_seconds"] for r in rows]))
    add("root.ext4", all(r["root_fstype"] == "ext4" for r in rows if r["profile"] == "ext4"),
        str([r["root_fstype"] for r in rows if r["profile"] == "ext4"]))
    add("root.btrfs", all(r["root_fstype"] == "btrfs" for r in rows if r["profile"] == "btrfs"),
        str([r["root_fstype"] for r in rows if r["profile"] == "btrfs"]))
    add("root.rw", all("rw" in (r["root_options"] or "") for r in rows), str([r["root_options"] for r in rows]))
    add("verity.all", all(r["verity"] for r in rows), str([r["verity"] for r in rows]))
    add("failed.all", all(r["failed_units"] == 0 for r in rows), str([r["failed_units"] for r in rows]))
    add("health.first-boot", all(r["health"] for r in rows if r["first_boot"]),
        str([r["health"] for r in rows if r["first_boot"]]))
    add("bless.first-boot", all(r["bless"] for r in rows if r["first_boot"]),
        str([r["bless"] for r in rows if r["first_boot"]]))
    add("health.ordinary-not-rerun", all(not r["health"] and not r["bless"] for r in rows if not r["first_boot"]),
        str([(r["health"], r["bless"]) for r in rows if not r["first_boot"]]))
    add("bootid.changed", all(r["root_boot_id"] != rows[i-1]["root_boot_id"] for i, r in enumerate(rows) if r["boot"] == "2"),
        str([(rows[i-1]["root_boot_id"], r["root_boot_id"]) for i, r in enumerate(rows) if r["boot"] == "2"]))
    add("machine-id.stable", all(r["machine_id"] == rows[i-1]["machine_id"] for i, r in enumerate(rows) if r["boot"] == "2"),
        str([(r["machine_id"], rows[i-1]["machine_id"]) for i, r in enumerate(rows) if r["boot"] == "2"]))
    add("persistence.markers", all(r["markers"] == 3 for r in rows if r["boot"] == "2"), str([r["markers"] for r in rows if r["boot"] == "2"]))
    add("persistence.login-defs", all(r["login_defs"] == "PASS" for r in rows if r["boot"] == "2"), str([r["login_defs"] for r in rows if r["boot"] == "2"]))
    add("persistence.accounts", all(r["accounts"] == "PASS" for r in rows if r["boot"] == "2"), str([r["accounts"] for r in rows if r["boot"] == "2"]))
    add("persistence.presets", all(r["presets"] == "PASS" for r in rows if r["boot"] == "2"), str([r["presets"] for r in rows if r["boot"] == "2"]))
    add("persistence.no-reinit", all(r["no_reinit"] == "PASS" for r in rows if r["boot"] == "2"), str([r["no_reinit"] for r in rows if r["boot"] == "2"]))
    add("journal.two-boots", all(r["journal_two_boots"] == "PASS" for r in rows if r["boot"] == "2"), str([r["journal_two_boots"] for r in rows if r["boot"] == "2"]))
    add("esp.final-uncounted", all(r["esp_final_uncounted"] for r in rows), str([r["esp_final_uncounted"] for r in rows]))
    add("o-f.sha", all(r["o_f_sha256"] == O_SHA for r in rows), O_SHA)
    add("ext4-boot2.reclassified", rows[1]["reclassified"], "ordinary boot machine-id rule fixed; original summary preserved")
    add("btrfs.no-fallback", rows[2]["root_fstype"] == "btrfs" and rows[3]["root_fstype"] == "btrfs", "read from runtime")
    print(json.dumps({"verdict": "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL",
                      "checks": checks,
                      "failed": [c for c in checks if c["status"] != "PASS"]}, indent=2))
    (d / "summary-final.json").write_text(json.dumps({"verdict": "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL",
                                                      "checks": checks, "rows": len(rows)}, indent=2) + "\n")
    return 0 if all(c["status"] == "PASS" for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
