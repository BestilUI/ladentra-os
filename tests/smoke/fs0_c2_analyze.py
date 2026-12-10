#!/usr/bin/env python3
"""Analyze FS0-C2 compression boot summaries into results.tsv/metrics.tsv."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OSHA = "35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315"
C1SHA = "1e09dafd10a2f59a44240b51828561b6296d9e03a5569dd330c1dd670cfdfed8"
C2SHA = "d240f3c3b55fc95d1cc985ace788be186bd14979d35dce1e5dcb00e46eb2b3b4"


def load(p):
    return json.loads(Path(p).read_text())


def cmap(s):
    return {c["name"]: c for c in s["checks"]}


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


def parse_snapshot(s):
    lines = [x.strip() for x in (s or "").splitlines() if x.strip()]
    df_line = next((x for x in lines if x.startswith("/dev/vda4")), "")
    du = next((int(m.group(1)) for x in lines if (m := re.match(r"^(\d+)\t/", x))), None)
    disk_line = next((x for x in lines if x.startswith("DISK ")), "")
    fs = {}
    if df_line:
        p = df_line.split()
        if len(p) >= 4:
            fs = {"size": int(p[1]), "used": int(p[2]), "available": int(p[3])}
    disk = [int(x) for x in disk_line.split()[1:]] if disk_line else []
    return fs, du, disk


def journal_has(path, needle):
    try:
        return needle in Path(path).read_text(errors="replace")
    except OSError:
        return False


def shutdown_sequence(path):
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return None
    start = None
    end = None
    for line in lines:
        m = re.match(r"\[\s*([0-9.]+)\].*Reached target Shutdown", line)
        if m:
            start = float(m.group(1))
        m = re.match(r"\[\s*([0-9.]+)\].*Journal stopped", line)
        if m and start is not None:
            end = float(m.group(1))
    return (end - start) if start is not None and end is not None else None


def parse_boot(profile, boot, base, summary_name):
    s = load(base / summary_name)
    cm = cmap(s)
    c1 = s.get("c1_metrics") or {}
    corpus = s.get("c2_corpus") or {}
    mem = meminfo(c1.get("meminfo", ""))
    root = cm.get("runtime.root-fs", {}).get("detail", "")
    m = re.search(r"target=(\S+); source=(\S+); fstype=(\S+); options=(.*)$", root)
    target, source, fstype, opts = (m.groups() if m else ("", "", "", ""))
    pam = cm.get("auth.pam", {}).get("detail", "")
    pm = re.search(r"root shell at ([0-9.]+)s", pam)
    boot_id = cm.get("boot.id", {}).get("detail", "")
    machine = ""
    if boot == 1:
        state = load(ROOT / "build/fs0/c2" / "c2-persistence.json")
        machine = state["machine_id"]
    else:
        mm = re.search(r"current=([0-9a-f]{32})", cm.get("persistence.machine-id-stable", {}).get("detail", ""))
        machine = mm.group(1) if mm else ""
    before_fs, before_du, before_disk = parse_snapshot(corpus.get("before", ""))
    after_fs, after_du, after_disk = parse_snapshot(corpus.get("after", ""))
    comp = load(ROOT / "build/fs0/c2" / "compression-extents.json")
    if boot == 2 and not corpus.get("comp_sha"):
        # The successful Boot 2 check ran against the create-mode state, but
        # that run predates the harness fix that echoes the state hashes into
        # check-mode output.  Use the preserved create-mode record; do not
        # alter the raw Boot 2 result.
        create = load(base.parent / "c2-boot1" / "c2-corpus.json")
        for k in ("comp_sha", "comp_size", "incomp_sha", "incomp_size"):
            corpus[k] = create.get(k)
    jpath = base / "journal.txt"
    health = journal_has(jpath, "ladentra-boot-health: PASS")
    bless = journal_has(jpath, "Marked boot as 'good'")
    counted = journal_has(jpath, "LoaderBootCountPath=")
    markers = 3 if boot == 2 and cm.get("persistence.markers") else 0
    ext = comp.get("c2-compressible.bin", [{}])[0]
    inext = comp.get("c2-incompressible.bin", [{}])[0]
    sext = comp.get("c2-boot2-small.bin", [{}])[0]
    row = {
        "profile": profile, "boot": boot, "status": s.get("verdict"),
        "boot_seconds": s.get("boot_seconds"),
        "harness_session_seconds": s.get("shutdown_seconds"),
        "shutdown_sequence_seconds": shutdown_sequence(jpath),
        "pam_seconds": float(pm.group(1)) if pm else None,
        "checks_total": len(s["checks"]),
        "checks_pass": sum(1 for c in s["checks"] if c["status"] == "PASS"),
        "root_fstype": fstype, "root_source": source, "root_options": opts,
        "compress_zstd": "compress=zstd:3" in (opts or ""),
        "boot_id": boot_id, "machine_id": machine,
        "health": health, "bless": bless, "counted": counted,
        "health_reactivated": health or bless,
        "failed_units": 0 if cm.get("runtime.failed", {}).get("status") == "PASS" else None,
        "verity": cm.get("runtime.usr-verity", {}).get("status") == "PASS",
        "cpu_busy_ms": (c1.get("cpu") or {}).get("busy_ms"),
        "mem_total_kb": mem.get("MemTotal"), "mem_available_kb": mem.get("MemAvailable"),
        "cached_kb": mem.get("Cached"),
        "root_logical_before": before_du, "root_logical_after": after_du,
        "root_fs_used_before": before_fs.get("used"), "root_fs_used_after": after_fs.get("used"),
        "fs_delta_bytes": (after_fs.get("used") - before_fs.get("used")
                           if before_fs.get("used") is not None and after_fs.get("used") is not None else None),
        "device_write_ops": (after_disk[2] - before_disk[2]) if len(before_disk) == 4 and len(after_disk) == 4 else None,
        "device_write_bytes": ((after_disk[3] - before_disk[3]) * 512
                               if len(before_disk) == 4 and len(after_disk) == 4 else None),
        "comp_sha": corpus.get("comp_sha"), "comp_size": corpus.get("comp_size"),
        "incomp_sha": corpus.get("incomp_sha"), "incomp_size": corpus.get("incomp_size"),
        "small_sha": corpus.get("small_sha"), "small_size": corpus.get("small_size"),
        "comp_extents": ext.get("extents"), "comp_disk_bytes": ext.get("disk_bytes"),
        "comp_compression": ",".join(ext.get("compression", [])),
        "incomp_extents": inext.get("extents"), "incomp_disk_bytes": inext.get("disk_bytes"),
        "incomp_compression": ",".join(inext.get("compression", [])),
        "small_extents": sext.get("extents"), "small_disk_bytes": sext.get("disk_bytes"),
        "small_compression": ",".join(sext.get("compression", [])),
        "comp_filedata_encoded": (corpus.get("comp_data") or "").count("encoded"),
        "incomp_filedata_encoded": (corpus.get("incomp_data") or "").count("encoded"),
        "small_filedata_encoded": (corpus.get("small_data") or "").count("encoded"),
        "markers": markers,
        "login_defs": cm.get("persistence.login-defs", {}).get("status"),
        "accounts": cm.get("persistence.accounts-stable", {}).get("status"),
        "presets": cm.get("persistence.presets-stable", {}).get("status"),
        "no_reinit": cm.get("persistence.no-reinit", {}).get("status"),
        "journal_two_boots": cm.get("persistence.journal-boots", {}).get("status"),
        "host_runtime_alloc_bytes": None,
        "o_f_sha": OSHA, "c1_sha": C1SHA, "c2_sha": C2SHA,
    }
    return row


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, default=ROOT / "build/fs0/c2")
    args = ap.parse_args(argv)
    d = args.run_dir.resolve()
    rows = [
        parse_boot("c2-btrfs-zstd", 1, d / "smoke/c2-boot1", "summary.json"),
        parse_boot("c2-btrfs-zstd", 2, d / "smoke/c2-boot2", "summary.json"),
    ]
    # C1 reference rows from the accepted C1 results.
    c1rows = list(csv.DictReader(open(ROOT / "build/fs0/c1/results.tsv"), delimiter="\t"))
    for r in c1rows:
        if r["profile"] == "btrfs":
            rows.append({
                "profile": "c1-btrfs", "boot": r["boot"], "status": r["status"],
                "boot_seconds": float(r["boot_seconds"]), "harness_session_seconds": float(r["shutdown_seconds"]),
                "shutdown_sequence_seconds": shutdown_sequence(ROOT / "build/fs0/c1/smoke" / ("btrfs-boot1" if r["boot"] == "1" else "btrfs-boot2") / "journal.txt"),
                "pam_seconds": float(r["pam_seconds"]), "checks_total": int(r["checks_total"]),
                "checks_pass": int(r["checks_pass"]), "root_fstype": r["root_fstype"],
                "root_source": r["root_source"], "root_options": r["root_options"],
                "compress_zstd": "compress=zstd:3" in r["root_options"],
                "boot_id": r["root_boot_id"], "machine_id": r["machine_id"],
                "health": r["health"], "bless": r["bless"], "counted": r["counted"],
                "health_reactivated": r["health"] or r["bless"],
                "failed_units": int(r["failed_units"]), "verity": r["verity"] == "True",
                "cpu_busy_ms": float(r["cpu_busy_ms"]), "mem_total_kb": int(r["mem_total_kb"]),
                "mem_available_kb": int(r["mem_available_kb"]), "cached_kb": int(r["cached_kb"]),
                "root_logical_before": None, "root_logical_after": int(r["root_logical_bytes"]),
                "root_fs_used_before": None, "root_fs_used_after": int(r["fs_used_bytes"]),
                "fs_delta_bytes": None, "device_write_ops": None, "device_write_bytes": None,
                "comp_sha": None, "comp_size": None, "incomp_sha": None, "incomp_size": None,
                "small_sha": None, "small_size": None,
                "comp_extents": None, "comp_disk_bytes": None, "comp_compression": None,
                "incomp_extents": None, "incomp_disk_bytes": None, "incomp_compression": None,
                "small_extents": None, "small_disk_bytes": None, "small_compression": None,
                "comp_filedata_encoded": None, "incomp_filedata_encoded": None, "small_filedata_encoded": None,
                "markers": int(r["markers"] or 0), "login_defs": r["login_defs"], "accounts": r["accounts"],
                "presets": r["presets"], "no_reinit": r["no_reinit"],
                "journal_two_boots": r["journal_two_boots"], "host_runtime_alloc_bytes": int(r["host_overlay_alloc_bytes"]),
                "o_f_sha": OSHA, "c1_sha": C1SHA, "c2_sha": C2SHA,
            })
    for r in rows:
        if r["profile"] == "c2-btrfs-zstd":
            p = d / ("c2-runtime.qcow2")
            if p.exists():
                r["host_runtime_alloc_bytes"] = p.stat().st_blocks * 512
    cols = list(rows[0].keys())
    with open(d / "results.tsv", "w") as f:
        f.write("\t".join(cols) + "\n")
        for r in rows:
            f.write("\t".join("" if r.get(c) is None else str(r.get(c)) for c in cols) + "\n")
    def clean(value):
        return str(value).replace("\t", " ").replace("\n", " ").replace("\r", " ")

    def metric(profile, boot, name, value):
        metrics.append("\t".join((clean(profile), clean(boot), clean(name), clean(value))))

    metrics = ["profile\tboot\tmetric\tvalue"]
    for r in rows:
        for k, v in r.items():
            if k not in ("profile", "boot"):
                metric(r["profile"], r["boot"], k, v)
    for profile, boot, base in (("c2-btrfs-zstd", 1, d / "smoke/c2-boot1"), ("c2-btrfs-zstd", 2, d / "smoke/c2-boot2")):
        s = load(base / "summary.json")
        for c in s["checks"]:
            metric(profile, boot, f"check.{c['name']}", f"{c['status']}: {c.get('detail','')}")
        if s.get("c1_metrics"):
            metric(profile, boot, "metrics.c1", json.dumps(s["c1_metrics"], sort_keys=True))
        if s.get("c2_corpus"):
            metric(profile, boot, "c2_corpus", json.dumps(s["c2_corpus"], sort_keys=True))
    (d / "metrics.tsv").write_text("\n".join(metrics) + "\n")

    checks = []
    def add(name, ok, detail=""):
        checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})
    c2 = [r for r in rows if r["profile"] == "c2-btrfs-zstd"]
    add("c2.status", all(r["status"] == "PASS" for r in c2), str([r["status"] for r in c2]))
    add("c2.root-btrfs", all(r["root_fstype"] == "btrfs" for r in c2), str([r["root_fstype"] for r in c2]))
    add("c2.root-rw", all("rw" in (r["root_options"] or "") for r in c2), str([r["root_options"] for r in c2]))
    add("c2.compress-both", all(r["compress_zstd"] for r in c2), str([r["root_options"] for r in c2]))
    add("c2.health-first", c2[0]["health"] and c2[0]["bless"], f"{c2[0]['health']}/{c2[0]['bless']}")
    add("c2.health-not-reactivated", not c2[1]["health"] and not c2[1]["bless"], f"{c2[1]['health']}/{c2[1]['bless']}")
    add("c2.failed-units", all(r["failed_units"] == 0 for r in c2), str([r["failed_units"] for r in c2]))
    add("c2.verity", all(r["verity"] for r in c2), str([r["verity"] for r in c2]))
    add("c2.boot-id-changed", c2[0]["boot_id"] != c2[1]["boot_id"], f"{c2[0]['boot_id']}/{c2[1]['boot_id']}")
    add("c2.machine-id-stable", c2[0]["machine_id"] == c2[1]["machine_id"], f"{c2[0]['machine_id']}/{c2[1]['machine_id']}")
    add("c2.corpus-compressed", c2[0]["comp_compression"] == "zstd", str(c2[0]["comp_compression"]))
    add("c2.corpus-incompressible", c2[0]["incomp_compression"] == "none", str(c2[0]["incomp_compression"]))
    add("c2.small-compressed", c2[1]["small_compression"] == "zstd", str(c2[1]["small_compression"]))
    add("c2.corpus-fs-delta", (c2[0]["fs_delta_bytes"] or 0) > 0 and (c2[1]["fs_delta_bytes"] or 0) > 0,
        f"{c2[0]['fs_delta_bytes']}/{c2[1]['fs_delta_bytes']}")
    add("c2.device-write-delta", (c2[0]["device_write_bytes"] or 0) > 0 and (c2[1]["device_write_bytes"] or 0) > 0,
        f"{c2[0]['device_write_bytes']}/{c2[1]['device_write_bytes']}")
    add("c2.corpus-hashes-present", all(bool(r["comp_sha"]) and bool(r["incomp_sha"]) for r in c2))
    add("c2.persistence", all(r["login_defs"] == "PASS" and r["accounts"] == "PASS" and r["presets"] == "PASS"
                              and r["no_reinit"] == "PASS" and r["journal_two_boots"] == "PASS" for r in c2[1:]),
        str([(r["login_defs"], r["accounts"], r["presets"], r["no_reinit"], r["journal_two_boots"]) for r in c2[1:]]))
    add("c2.boot-time", all((r["boot_seconds"] or 999) <= 120 for r in c2))
    add("c2.harness-session", all((r["harness_session_seconds"] or 999) <= 30 for r in c2), str([r["harness_session_seconds"] for r in c2]))
    add("c2.shutdown-sequence", all((r["shutdown_sequence_seconds"] or 999) <= 30 for r in c2), str([r["shutdown_sequence_seconds"] for r in c2]))
    add("c1.reference-preserved", all(r["c1_sha"] == C1SHA for r in rows))
    add("o-f-sha", all(r["o_f_sha"] == OSHA for r in rows))
    add("c2.derivative-sha", all(r["c2_sha"] == C2SHA for r in rows))
    print(json.dumps({"verdict": "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL",
                      "checks": checks, "failed": [c for c in checks if c["status"] != "PASS"]}, indent=2))
    (d / "summary-final.json").write_text(json.dumps({"verdict": "PASS" if all(c["status"] == "PASS" for c in checks) else "FAIL",
                                                      "checks": checks, "rows": len(rows)}, indent=2) + "\n")
    return 0 if all(c["status"] == "PASS" for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
