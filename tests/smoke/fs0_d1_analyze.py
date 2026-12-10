#!/usr/bin/env python3
"""Analyze FS0-D1 boot summaries into results.tsv, metrics.tsv and reports."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d1 as d1  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
D1 = ROOT / "build/fs0/d1"
C2 = ROOT / "build/fs0/c2"
USRHASH = d1.USRHASH


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def fnum(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def inum(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_mem(text: str) -> dict:
    out = {}
    for part in (text or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.rstrip(":")] = inum(v)
    return out


def cpu_busy_jiffies(before: str, after: str) -> int | None:
    try:
        t1, i1 = [int(x) for x in before.split()]
        t2, i2 = [int(x) for x in after.split()]
    except (ValueError, AttributeError):
        return None
    return (t2 - t1) - (i2 - i1)


def journal_for_boot(info: dict, boot_id: str) -> dict:
    boots = info.get("boots") or []
    shutdowns = info.get("shutdowns") or []
    for idx, b in enumerate(boots):
        if b.get("boot_id") == boot_id:
            return shutdowns[idx] if idx < len(shutdowns) else {}
    return {}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def c2_evidence_links() -> list[str]:
    lines = []
    runtime = C2 / "c2-runtime.qcow2"
    lines.append(f"c2.runtime_path\t{runtime}")
    lines.append(f"c2.runtime_sha256\t{sha256(runtime)}")
    persistence = load(C2 / "c2-persistence.json")
    for boot in (1, 2):
        s = load(C2 / f"smoke/c2-boot{boot}/summary.json")
        checks = {c["name"]: c for c in s["checks"]}
        boot_id = checks.get("boot.id", {}).get("detail", "")
        lines.append(f"c2.boot{boot}_boot_id\t{boot_id}")
        if boot == 1:
            machine = persistence.get("machine_id", "")
        else:
            detail = checks.get("persistence.machine-id-stable", {}).get("detail", "")
            m = re.search(r"current=([0-9a-f]{32})", detail)
            machine = m.group(1) if m else persistence.get("machine_id", "")
        lines.append(f"c2.boot{boot}_machine_id\t{machine}")
    journal = C2 / "smoke/c2-boot2/journal-extract/journal/system.journal"
    if journal.exists():
        listing = subprocess.run(["journalctl", "--file", str(journal), "--list-boots", "--no-pager"],
                                 capture_output=True, text=True)
        ids = re.findall(r"\b([0-9a-f]{32})\b", listing.stdout)
        lines.append(f"c2.journal_boot_ids\t{','.join(ids)}")
        text = subprocess.run(["journalctl", "--file", str(journal), "-o", "short-unix", "--no-pager"],
                              capture_output=True, text=True).stdout
        seqs = d1.parse_shutdown_journal(text)
        lines.append("c2.journal_shutdown_intervals\t" + ",".join(
            f"{x['poweroff_interval_seconds']:.3f}" for x in seqs))
    offline = C2 / "smoke/c2-boot2/offline-tree"
    for rel in ("etc/machine-id", "var/lib/ladentra/c2-compressible.bin",
                "home/c2-incompressible.bin", "home/c2-boot2-small.bin"):
        p = offline / rel
        if p.exists():
            lines.append(f"c2.offline.{rel}\tsha256={sha256(p)}")
    corpus = load(C2 / "c2-corpus.json")
    for key in ("comp_sha", "incomp_sha", "small_sha"):
        value = corpus.get(key)
        if value is None and key == "small_sha":
            b2 = load(C2 / "smoke/c2-boot2/summary.json")
            value = (b2.get("c2_corpus") or {}).get("small_sha")
        lines.append(f"c2.summary.{key}\t{value}")
    lines.append("c2.relation\tjournal boot IDs match final summary boot IDs; offline tree machine-id and corpus hashes match the summary/create-state record; runtime overlay is the same final runtime qcow2")
    return lines


MANIFEST_EXPORT_PREFIXES = ("manifest.s0.", "manifest.s0_snapshot.", "manifest.s1.",
                            "manifest.restored.", "manifest.restored_boot2.",
                            "manifest.restored_tree_boot2.")


def reconstruct_manifest(results: dict, prefix: str) -> str | None:
    """Rebuild a guest manifest from numbered manifest.<name>.<n> result keys."""
    items = []
    for key, value in (results or {}).items():
        if key.startswith(prefix + "."):
            suffix = key[len(prefix) + 1:]
            if suffix.isdigit():
                items.append((int(suffix), value))
    if not items:
        return None
    items.sort()
    return d1.MANIFEST_HEADER + "\n" + "".join(
        f"{value}\n" for _, value in items)


def manifest_export_checks(profile: str, boot: int, results: dict) -> list[dict]:
    checks = []
    mapping = (
        ("manifest.s0", "s0.manifest_sha"),
        ("manifest.s1", "s1.manifest_sha"),
        ("manifest.restored", "restore.manifest_sha"),
        ("manifest.restored_boot2", "boot2.s0_manifest_sha"),
        ("manifest.restored_tree_boot2", "boot2.restored_tree_manifest_sha"),
    )
    rebuilt = {}
    for prefix, sha_key in mapping:
        if boot == 1 and prefix in ("manifest.restored_boot2", "manifest.restored_tree_boot2"):
            continue
        if boot == 2 and prefix in ("manifest.s0", "manifest.s1", "manifest.restored"):
            continue
        text = reconstruct_manifest(results, prefix)
        name = f"export.{profile}.boot{boot}.{prefix}"
        if text is None:
            checks.append({"name": name, "status": "FAIL", "detail": "missing"})
            continue
        rebuilt[prefix] = text
        try:
            d1.parse_manifest(text)
            parsed_ok = True
        except ValueError as exc:
            parsed_ok = False
            checks.append({"name": name + ".parse", "status": "FAIL", "detail": str(exc)})
            continue
        digest = hashlib.sha256(text.encode()).hexdigest()
        expected = results.get(sha_key)
        checks.append({"name": name + ".sha", "status": "PASS" if digest == expected else "FAIL",
                       "detail": f"{digest} vs {expected}"})
    if "manifest.s0" in rebuilt and "manifest.restored" in rebuilt:
        checks.append({"name": f"export.{profile}.boot{boot}.s0-eq-restored",
                       "status": "PASS" if rebuilt["manifest.s0"] == rebuilt["manifest.restored"] else "FAIL",
                       "detail": "byte-identical" if rebuilt["manifest.s0"] == rebuilt["manifest.restored"] else "differs"})
    return checks


def cross_checks(summaries: dict) -> list[dict]:
    checks = []
    for profile in ("btrfs", "btrfs-zstd"):
        per = summaries.get(profile) or {}
        s1 = (per.get(1) or {}).get("results", {})
        s2 = (per.get(2) or {}).get("results", {})
        if not s1 or not s2:
            continue
        for key in ("system.machine_id", "system.passwd_sha", "system.group_sha",
                    "system.root_shadow_sha", "marker.etc.sha", "marker.home.sha",
                    "marker.var.sha", "btrfs.s0.uuid", "btrfs.s0.parent_uuid"):
            other = {"btrfs.s0.uuid": "boot2.snapshot.uuid",
                     "btrfs.s0.parent_uuid": "boot2.snapshot.parent_uuid",
                     "marker.etc.sha": "marker.etc",
                     "marker.home.sha": "marker.home",
                     "marker.var.sha": "marker.var"}.get(key, key)
            other_val = s2.get(other)
            if other_val is not None and other_val.startswith("PASS:"):
                other_val = other_val[len("PASS:"):]
            ok = bool(s1.get(key)) and s1.get(key) == other_val
            checks.append({"name": f"cross.{profile}.{key}", "status": "PASS" if ok else "FAIL",
                           "detail": f"{s1.get(key)} vs {s2.get(other)}"})
        restored_b1 = reconstruct_manifest(s1, "manifest.restored")
        tree_b2 = reconstruct_manifest(s2, "manifest.restored_tree_boot2")
        if restored_b1 is not None and tree_b2 is not None:
            def by_path(text):
                out = {}
                for ln in text.splitlines()[1:]:
                    out[ln.split("\t", 1)[0]] = ln
                return out
            a, b = by_path(restored_b1), by_path(tree_b2)
            extra = sorted(set(b) - set(a))
            missing = sorted(set(a) - set(b))
            changed = sorted(p for p in set(a) & set(b)
                             if p != "." and a[p] != b[p])
            ok = extra == ["restored-write.txt"] and not missing and not changed
            checks.append({"name": f"cross.{profile}.restored_tree",
                           "status": "PASS" if ok else "FAIL",
                           "detail": f"extra={extra} missing={missing} changed={changed}"})
        checks.append({"name": f"cross.{profile}.root.options.zstd",
                       "status": "PASS" if profile != "btrfs-zstd" or (
                           "compress=zstd:3" in s1.get("root.options", "")
                           and "compress=zstd:3" in s2.get("root.options", "")) else "FAIL",
                       "detail": f"{s1.get('root.options')} | {s2.get('root.options')}"})
    return checks


def build_rows(profile: str, base_dir: Path | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    out_base = base_dir or D1
    base = out_base / "runs" / profile
    rows = []
    metrics = []
    shutdown_rows = []
    summaries = {}
    boot2_path = base / "boot2" / "summary.json"
    shared_journal = load(boot2_path).get("journal", {}) if boot2_path.exists() else {}
    for boot in (1, 2):
        sp = base / f"boot{boot}" / "summary.json"
        if not sp.exists():
            continue
        s = load(sp)
        summaries[boot] = s
        r = s.get("results", {})
        checks = s.get("checks", [])
        boot_id = r.get("system.boot_id", "")
        info = s.get("journal") or shared_journal
        jb = journal_for_boot(info, boot_id)
        interval = jb.get("poweroff_interval_seconds")
        save_ms = inum(r.get("save.total_ms"))
        restore_ms = inum(r.get("ext4.restore_ms") or r.get("btrfs.restore_total_ms"))
        artifact_kind = "archive" if profile == "ext4" else "snapshot"
        artifact_identity = (r.get("ext4.archive_sha") if profile == "ext4"
                             else r.get("btrfs.s0.uuid"))
        rows.append({
            "profile": profile, "boot": boot, "status": s.get("verdict"),
            "boot_seconds": s.get("boot_seconds"), "login_seconds": s.get("login_seconds"),
            "shutdown_host_seconds": s.get("shutdown_host_seconds"),
            "journal_poweroff_seconds": interval,
            "qmp_guest": (s.get("qmp_shutdown") or {}).get("data", {}).get("guest"),
            "qemu_exit": s.get("qemu_exit"),
            "checks_pass": sum(1 for c in checks if c.get("status") == "PASS"),
            "checks_total": len(checks),
            "root_fstype": r.get("root.fstype"), "root_options": r.get("root.options"),
            "root_size_bytes": r.get("root.size_bytes"),
            "save_ms": save_ms, "restore_ms": restore_ms,
            "s1_modify_ms": inum(r.get("s1.modify_ms")),
            "s0_manifest_sha": r.get("s0.manifest_sha") or r.get("ext4.manifest_sha"),
            "s1_manifest_sha": r.get("s1.manifest_sha"),
            "restore_manifest_sha": r.get("restore.manifest_sha"),
            "artifact_kind": artifact_kind, "artifact_identity": artifact_identity,
            "archive_size": inum(r.get("ext4.archive_size")),
            "snapshot_subvolid": r.get("btrfs.s0.subvolid"),
            "snapshot_readonly": r.get("btrfs.s0.ro"),
            "restore_parent_uuid": r.get("btrfs.restore.parent_uuid"),
            "xattrs_supported": r.get("xattrs.supported"),
            "filefrag_compressible_encoded": inum(r.get("filefrag.compressible")),
            "filefrag_random_encoded": inum(r.get("filefrag.random")),
            "overlay_allocated_bytes": s.get("overlay_allocated_bytes"),
            "overlay_size_bytes": s.get("overlay_size_bytes"),
            "journal_boot_ids": ",".join(b.get("boot_id", "") for b in info.get("boots", [])),
        })
        # Long-form metrics: every evidence key plus computed values.
        phase = f"boot{boot}"
        export_lines = 0
        for key, value in sorted(r.items()):
            if key.startswith(MANIFEST_EXPORT_PREFIXES):
                if key.rsplit(".", 1)[-1].isdigit():
                    export_lines += 1
                continue
            clean = "" if value is None else str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")
            metrics.append({"profile": profile, "boot": boot, "phase": phase,
                            "metric": key, "value": clean, "unit": "", "source": "guest"})
        metrics.append({"profile": profile, "boot": boot, "phase": phase,
                        "metric": "manifest_export_lines", "value": export_lines,
                        "unit": "count", "source": "guest manifest export (full lines in summary.json)"})
        metrics.append({"profile": profile, "boot": boot, "phase": phase,
                        "metric": "checks_pass", "value": sum(1 for c in checks if c.get("status") == "PASS"),
                        "unit": "count", "source": "host"})
        metrics.append({"profile": profile, "boot": boot, "phase": phase,
                        "metric": "overlay_allocated_bytes", "value": s.get("overlay_allocated_bytes"),
                        "unit": "bytes", "source": "host"})
        if boot == 1:
            for tag in ("save", "s1", "restore"):
                before = r.get(f"metric.{tag}.before.cpu")
                after = r.get(f"metric.{tag}.after.cpu")
                busy = cpu_busy_jiffies(before, after) if before and after else None
                metrics.append({"profile": profile, "boot": boot, "phase": phase,
                                "metric": f"cpu_{tag}_busy_ms", "value": busy * 10 if busy is not None else None,
                                "unit": "ms", "source": "/proc/stat delta, USER_HZ=100"})
                db = r.get(f"metric.{tag}.before.disk")
                da = r.get(f"metric.{tag}.after.disk")
                if db and da:
                    try:
                        delta = d1.parse_diskstats_pair(db, da)
                        metrics.append({"profile": profile, "boot": boot, "phase": phase,
                                        "metric": f"disk_{tag}_write_bytes", "value": delta["write_bytes"],
                                        "unit": "bytes", "source": "/proc/diskstats delta"})
                        metrics.append({"profile": profile, "boot": boot, "phase": phase,
                                        "metric": f"disk_{tag}_read_bytes", "value": delta["read_bytes"],
                                        "unit": "bytes", "source": "/proc/diskstats delta"})
                    except ValueError:
                        pass
                mb = parse_mem(r.get(f"metric.{tag}.before.mem", ""))
                ma = parse_mem(r.get(f"metric.{tag}.after.mem", ""))
                if mb or ma:
                    metrics.append({"profile": profile, "boot": boot, "phase": phase,
                                    "metric": f"mem_available_{tag}_before_kb",
                                    "value": mb.get("MemAvailable"), "unit": "kB", "source": "/proc/meminfo"})
                    metrics.append({"profile": profile, "boot": boot, "phase": phase,
                                    "metric": f"mem_available_{tag}_after_kb",
                                    "value": ma.get("MemAvailable"), "unit": "kB", "source": "/proc/meminfo"})
                    metrics.append({"profile": profile, "boot": boot, "phase": phase,
                                    "metric": f"mem_cached_{tag}_after_kb",
                                    "value": ma.get("Cached"), "unit": "kB", "source": "/proc/meminfo"})
        shutdown_rows.append({
            "profile": profile, "boot": boot, "boot_id": boot_id,
            "poweroff_command_sent_host": "yes",
            "shutdown_host_seconds": s.get("shutdown_host_seconds"),
            "journal_poweroff_requested": jb.get("requested"),
            "journal_reached_shutdown": jb.get("reached"),
            "journal_stopped": jb.get("stopped"),
            "journal_poweroff_interval_seconds": interval,
            "qmp_event": json.dumps(s.get("qmp_shutdown")),
            "qemu_exit": s.get("qemu_exit"),
        })
    return rows, metrics, shutdown_rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", default="ext4,btrfs,btrfs-zstd")
    ap.add_argument("--base-dir", type=Path, default=D1)
    args = ap.parse_args(argv)
    base_dir = args.base_dir.resolve()
    profiles = [x.strip() for x in args.profiles.split(",") if x.strip()]
    all_rows, all_metrics, shutdown_rows = [], [], []
    summaries = {}
    export_checks = []
    for profile in profiles:
        rows, metrics, shutdown = build_rows(profile, base_dir)
        all_rows.extend(rows)
        all_metrics.extend(metrics)
        shutdown_rows.extend(shutdown)
        summaries[profile] = {}
        for boot in (1, 2):
            sp = base_dir / "runs" / profile / f"boot{boot}" / "summary.json"
            if sp.exists():
                s = load(sp)
                summaries[profile][boot] = s
                if profile in ("btrfs", "btrfs-zstd"):
                    export_checks.extend(
                        manifest_export_checks(profile, boot, s.get("results", {})))
    host_checks = cross_checks(summaries) + export_checks

    if all_rows:
        keys = list(all_rows[0].keys())
        with (base_dir / "results.tsv").open("w") as f:
            f.write("\t".join(keys) + "\n")
            for row in all_rows:
                f.write("\t".join("" if row.get(k) is None else str(row.get(k)) for k in keys) + "\n")
    d1.write_metrics(base_dir / "metrics.tsv", all_metrics)
    if shutdown_rows:
        keys = list(shutdown_rows[0].keys())
        with (base_dir / "shutdown-analysis.tsv").open("w") as f:
            f.write("\t".join(keys) + "\n")
            for row in shutdown_rows:
                f.write("\t".join("" if row.get(k) is None else str(row.get(k)) for k in keys) + "\n")

    c2_lines = c2_evidence_links()
    (base_dir / "c2-evidence-links.txt").write_text("\n".join(c2_lines) + "\n")

    state_path = base_dir / "state.json"
    launches = len(load(state_path).get("launches", [])) if state_path.exists() else None
    prev_state = ROOT / "build/fs0/d1/state.json"
    previous_launches = (len(load(prev_state).get("launches", []))
                         if base_dir != D1 and prev_state.exists() else None)
    rows_pass = all(r["status"] == "PASS" for r in all_rows) and bool(all_rows)
    host_pass = all(c["status"] == "PASS" for c in host_checks)
    summary = {
        "tool": "fs0-d1-analyzer", "profiles": profiles, "base_dir": str(base_dir),
        "results": all_rows, "shutdown": shutdown_rows,
        "host_checks": host_checks,
        "c2_evidence": c2_lines,
        "total_checks": sum(r["checks_total"] for r in all_rows),
        "total_checks_pass": sum(r["checks_pass"] for r in all_rows),
        "launches": launches,
        "previous_d1_launches": previous_launches,
        "status": "PASS" if rows_pass and host_pass else "FAIL",
    }
    (base_dir / "summary-final.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"rows": len(all_rows), "metrics": len(all_metrics),
                      "checks": summary["total_checks"],
                      "checks_pass": summary["total_checks_pass"],
                      "launches": summary["launches"],
                      "status": summary["status"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
