#!/usr/bin/env python3
"""Autonomous FS0-D2-A selftests: budgets, caps, parsers, source guards."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d2 as d2  # noqa: E402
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
        [sys.executable, str(here / "fs0_d2.py"), "--help"], capture_output=True, text=True).returncode == 0)
    check("arguments.help-analyze", subprocess.run(
        [sys.executable, str(here / "fs0_d2_analyze.py"), "--help"], capture_output=True, text=True).returncode == 0)
    check("guest.syntax", subprocess.run(["bash", "-n", str(here / "fs0_d2_guest.sh")],
                                         capture_output=True, text=True).returncode == 0)
    check("rehearsal.syntax", subprocess.run(["bash", "-n", str(here / "fs0_d2_rehearsal.sh")],
                                             capture_output=True, text=True).returncode == 0)
    check("launch.limit", d2.LAUNCH_LIMIT == 4 and d2.PLANNED_LAUNCHES == 2)
    check("budget.under", d2.budget_decision(100, 100, 50 << 30, 60 << 30) == "PASS")
    check("budget.data-limit", d2.budget_decision(d2.DATA_LIMIT, 1, 50 << 30, 60 << 30) == "STOP:data-limit")
    check("budget.c-hard", d2.budget_decision(0, 1, 14 << 30, 60 << 30) == "STOP:c-free")
    check("budget.vhdx-stop", d2.budget_decision(0, 1, 50 << 30, 70 << 30) == "STOP:vhdx")
    check("fill.cap-normal", d2.fill_cap(700 << 20) == (700 << 20) + d2.FILL_SLACK)
    check("fill.cap-bounded-root", d2.fill_cap(1000 << 20) == d2.ROOT_SIZE)
    check("fill.cap-small-avail", d2.fill_cap(10 << 20) == (10 << 20) + d2.FILL_SLACK)
    dumpe = ("Block count:              262144\nReserved block count:     13107\nBlock size:               4096\n")
    check("dumpe2fs.reserved-parse", d2.parse_reserved_blocks(dumpe) == 13107)
    check("dumpe2fs.blocksize-parse", d2.parse_block_size(dumpe) == 4096)
    check("source.o-f-sha-recorded", len(d2.O_F_SHA) == 64 and d2.O_F.is_file())
    check("path.scope", d2.BASE.name == "a" and (d2.BASE.parent.name == "d2"))
    # Manifest compatibility with the D1 parser (same format).
    header = d1.MANIFEST_HEADER + "\n"
    manifest = header + ".\td\t-\t4096\t0\t0\t755\t-\t\n" + \
        "f\tf\t" + "a" * 64 + "\t3\t0\t0\t644\t-\t\n"
    parsed = d1.parse_manifest(manifest)
    check("manifest.d1-parse-compat", len(parsed) == 2 and parsed[1]["path"] == "f")
    # Guest results parsing (D2 prefix, noise ignored).
    guest = d2.parse_guest_results("noise\nD2\tRESULT\tPASS\nD2\tfill.rc\t10\n")
    check("guest-results.parse", guest == {"RESULT": "PASS", "fill.rc": "10"})
    # Analyzer manifest reconstruction round-trip.
    import fs0_d2_analyze as az
    export = {f"manifest.s0.{i}": ln for i, ln in enumerate(manifest.splitlines()[1:], 1)}
    check("manifest.export-reconstruct", az.reconstruct_manifest(export, "manifest.s0") == manifest)

    print("SELFTEST_RESULT PASS")
    print(f"SELFTEST_CHECKS {len(RESULTS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
