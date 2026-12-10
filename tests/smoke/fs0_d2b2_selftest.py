#!/usr/bin/env python3
"""Autonomous FS0-D2-B2 selftests: budgets, caps, parsers, input guards."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d2b2 as d2  # noqa: E402
import fs0_d1 as d1  # noqa: E402

RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"SELFTEST {name} {'PASS' if ok else 'FAIL'}" + (f" {detail}" if detail else ""))
    if not ok:
        raise SystemExit(f"selftest failure: {name}")


def main() -> int:
    here = Path(d2.__file__).resolve().parent
    check("arguments.help-ravno", subprocess.run(
        [sys.executable, str(here / "fs0_d2b2.py"), "--help"], capture_output=True, text=True).returncode == 0)
    check("arguments.help-analyze", subprocess.run(
        [sys.executable, str(here / "fs0_d2b2_analyze.py"), "--help"], capture_output=True, text=True).returncode == 0)
    check("guest.syntax", subprocess.run(["bash", "-n", str(here / "fs0_d2b2_guest.sh")],
                                         capture_output=True, text=True).returncode == 0)
    guest_text = (here / "fs0_d2b2_guest.sh").read_text()
    for fn in ("now_ns", "fill_until_enospc", "capture_alloc", "usage_field", "mount_tooling"):
        check(f"guest.defines.{fn}", f"{fn}()" in guest_text)
    check("rehearsal.syntax", subprocess.run(["bash", "-n", str(here / "fs0_d2b2_rehearsal.sh")],
                                             capture_output=True, text=True).returncode == 0)
    check("launch.limit", d2.LAUNCH_LIMIT == 4 and d2.PLANNED_LAUNCHES == 2)
    check("budget.under", d2.budget_decision(100, 100, 50 << 30, 60 << 30) == "PASS")
    check("budget.data-limit", d2.budget_decision(d2.DATA_LIMIT, 1, 50 << 30, 60 << 30) == "STOP:data-limit")
    check("budget.c-hard", d2.budget_decision(0, 1, 14 << 30, 60 << 30) == "STOP:c-free")
    check("budget.vhdx-stop", d2.budget_decision(0, 1, 50 << 30, 70 << 30) == "STOP:vhdx")
    check("fill.cap-normal", d2.fill_cap(700 << 20) == (700 << 20) + d2.FILL_SLACK)
    check("fill.cap-bounded-root", d2.fill_cap(1000 << 20) == d2.ROOT_SIZE)
    check("inputs.c2-exists", d2.C2.is_file() and len(d2.C2_SHA) == 64)
    check("inputs.seeded-exists", d2.SEEDED_SRC.is_file() and len(d2.SEEDED_SHA) == 64)
    check("inputs.tooling-exists", d2.TOOLING.is_file() and len(d2.TOOLING_SHA) == 64)
    # Manifest compatibility with the D1 parser (same format as D2-A).
    header = d1.MANIFEST_HEADER + "\n"
    manifest = header + ".\td\t-\t4096\t0\t0\t755\t-\t\n" + \
        "f\tf\t" + "a" * 64 + "\t3\t0\t0\t644\t-\t\n"
    check("manifest.d1-parse-compat", len(d1.parse_manifest(manifest)) == 2)
    guest = d2.parse_guest_results("noise\nD2\tRESULT\tPASS\nD2\tfill.rc\t10\n")
    check("guest-results.parse", guest == {"RESULT": "PASS", "fill.rc": "10"})
    import fs0_d2b2_analyze as az
    export = {f"manifest.s0.{i}": ln for i, ln in enumerate(manifest.splitlines()[1:], 1)}
    check("manifest.export-reconstruct", az.reconstruct_manifest(export, "manifest.s0") == manifest)
    # Guest Btrfs usage parser on a realistic fixture.
    probe = (
        f"source {here / 'fs0_d2b2_guest.sh'}; "
        "USAGE_OUT=$(printf 'Overall:\\n\\tDevice size:\\t\\t\\t1073741824\\n"
        "\\tDevice unallocated:\\t\\t97517568\\n\\tUsed:\\t\\t\\t\\t1006632960\\n"
        "\\tFree (estimated):\\t\\t0\\nData,single: Size:1005586432, Used:950009856\\n'); "
        "printf '%s|%s|%s|%s\\n' \"$(usage_field '^[ ]*Device size:')\" "
        "\"$(usage_field '^[ ]*Device unallocated:')\" "
        "\"$(usage_field '^[ ]*Used:')\" \"$(usage_field 'Free \\\\(estimated\\\\):')\""
    )
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True)
    check("guest.usage-parser", out.stdout.strip() == "1073741824|97517568|1006632960|0",
          out.stdout.strip() or out.stderr.strip()[-200:])
    # now_ns must exist and actually measure elapsed time (B1 defect).
    timing_probe = (
        f"source {here / 'fs0_d2b2_guest.sh'}; t0=$(now_ns); sleep 0.3; t1=$(now_ns); "
        "if [ -n \"$t0\" ] && [ -n \"$t1\" ] && [ \"$t1\" -ge \"$t0\" ]; then echo $(( (t1-t0)/1000000 )); else echo NA; fi"
    )
    out = subprocess.run(["bash", "-c", timing_probe], capture_output=True, text=True)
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
