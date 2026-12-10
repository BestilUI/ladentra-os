#!/usr/bin/env python3
"""Autonomous FS0-D3-A selftests: mirror, marker guard, budgets, timing."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d3b1 as d3  # noqa: E402
import fs0_d1 as d1  # noqa: E402

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"SELFTEST {name} {'PASS' if ok else 'FAIL'}" + (f" {detail}" if detail else ""))
    if not ok:
        raise SystemExit(f"selftest failure: {name}")


def main() -> int:
    here = Path(d3.__file__).resolve().parent
    check("arguments.help-ravno", subprocess.run(
        [sys.executable, str(here / "fs0_d3b1.py"), "--help"], capture_output=True, text=True).returncode == 0)
    check("arguments.help-analyze", subprocess.run(
        [sys.executable, str(here / "fs0_d3b1_analyze.py"), "--help"], capture_output=True, text=True).returncode == 0)
    check("guest.syntax", subprocess.run(["bash", "-n", str(here / "fs0_d3b1_guest.sh")],
                                         capture_output=True, text=True).returncode == 0)
    check("rehearsal.syntax", subprocess.run(["bash", "-n", str(here / "fs0_d3b1_rehearsal.sh")],
                                             capture_output=True, text=True).returncode == 0)
    guest_text = (here / "fs0_d3b1_guest.sh").read_text()
    for fn in ("now_ns", "db_session_phases", "db_recovery_checks", "sql_start", "sql_wait", "capture_alloc", "mount_tooling", "usage_field"):
        check(f"guest.defines.{fn}", f"{fn}()" in guest_text)
    check("launch.limit", d3.LAUNCH_LIMIT == 4 and d3.PLANNED_LAUNCHES == 2)
    check("budget.under", d3.budget_decision(100, 100, 50 << 30, 60 << 30) == "PASS")
    check("budget.data-limit", d3.budget_decision(d3.DATA_LIMIT, 1, 50 << 30, 60 << 30) == "STOP:data-limit")
    check("budget.c-hard", d3.budget_decision(0, 1, 14 << 30, 60 << 30) == "STOP:c-free")
    check("budget.vhdx-stop", d3.budget_decision(0, 1, 50 << 30, 70 << 30) == "STOP:vhdx")
    # Marker validation: valid / stale (previous launch) / missing / empty.
    tok = "ab" * 16
    stream = f"noise\nD3\tcrash_ready\t{tok} wal_bytes=123\n"
    check("marker.valid", d3.marker_valid(stream, tok))
    check("marker.stale-rejected", not d3.marker_valid(stream, "cd" * 16))
    check("marker.missing-rejected", not d3.marker_valid("no marker here", tok))
    check("marker.empty-token-rejected", not d3.marker_valid(stream, ""))
    check("marker.before-offset-rejected", not d3.marker_valid(stream, tok, start=len(stream) - 1))
    # QEMU identity guard.
    fake_cmdline = f"/usr/bin/qemu-system-x86_64 -name ladentra-fs0-d3b1-ext4-b1 -drive file=/x/runtime.qcow2"
    check("qemu.cmdline-ok", d3.qemu_cmdline_ok(fake_cmdline, Path("/x/runtime.qcow2")))
    check("qemu.cmdline-wrong-overlay", not d3.qemu_cmdline_ok(fake_cmdline, Path("/x/other.qcow2")))
    check("qemu.cmdline-wrong-name", not d3.qemu_cmdline_ok("/usr/bin/qemu-system-x86_64 -name other", Path("/x/runtime.qcow2")))
    # Host mirror determinism + expected counts.
    m1 = d3.mirror_expected()
    m2 = d3.mirror_expected()
    check("mirror.deterministic", m1 == m2)
    check("mirror.s0-count", m1["s0"]["count"] == 12000)
    check("mirror.s1-count", m1["s1"]["count"] == 12080, str(m1["s1"]["count"]))
    check("mirror.s2-count", m1["s2"]["count"] == 12082, str(m1["s2"]["count"]))
    check("mirror.s1-integrity", m1["s1"]["integrity"] == "ok")
    check("mirror.s0-sha-differs-s1", m1["s0"]["sha"] != m1["s1"]["sha"])
    check("mirror.db-size-range", 4 * 1024 * 1024 < m1["s1"]["db_bytes"] < 32 * 1024 * 1024,
          str(m1["s1"]["db_bytes"]))
    t2e = m1.get("t2_expectations") or {}
    check("mirror.t2-updated", t2e.get("updated_actual") == 5940, str(t2e))
    check("mirror.t2-deleted", t2e.get("deleted_actual") == 99, str(t2e))
    check("mirror.t2-inserted", t2e.get("inserted_actual") == 2000, str(t2e))
    # Manifest format compatibility with D1 parser.
    manifest = d1.MANIFEST_HEADER + "\n.\td\t-\t4096\t0\t0\t755\t-\t\n"
    check("manifest.d1-parse-compat", len(d1.parse_manifest(manifest)) == 1)
    check("guest-results.parse",
          d3.parse_guest_results("noise\nD3\tRESULT\tPASS\n") == {"RESULT": "PASS"})
    # now_ns executes and measures (B1/B2 guard).
    probe = (f"source {here / 'fs0_d3b1_guest.sh'}; t0=$(now_ns); sleep 0.3; t1=$(now_ns); "
             "if [ -n \"$t0\" ] && [ -n \"$t1\" ] && [ \"$t1\" -ge \"$t0\" ]; then echo $(( (t1-t0)/1000000 )); else echo NA; fi")
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True)
    try:
        elapsed = int(out.stdout.strip())
        timing_ok = elapsed >= 200
    except ValueError:
        timing_ok = False
    check("guest.now-ns-measures", timing_ok, out.stdout.strip() or out.stderr.strip()[-200:])

    print("SELFTEST_RESULT PASS")
    print(f"SELFTEST_CHECKS {len(RESULTS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
