#!/usr/bin/env python3
"""Reclassify a saved expected-health-failure negative run.

The original summary is preserved.  A separate reclassified summary marks
non-applicable empty-state checks as N/A, keeps the expected health failure as
FAIL but explicitly justified, and fails on any unexpected failure or missing
mandatory evidence.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PASS, FAIL, NA = "PASS", "FAIL", "N/A"

EXPECTED_HEALTH = "ladentra-boot-health: FAIL: getty@tty1.service is not active"
EXPECTED_COUNTER = "ladentra-7.3.7-arch1-1+2-1.efi"


def classify_negative(summary: dict, journal: str, analysis: dict) -> dict:
    checks = {c["name"]: dict(c) for c in summary.get("checks", [])}
    evidence = summary.get("evidence", {})
    failed_units = evidence.get("failed", "")

    health_ok = EXPECTED_HEALTH in journal
    boot_blocked = "Dependency failed for Boot Completion Check" in journal
    bless_blocked = (
        "systemd-bless-boot.service: Job" in journal
        and "failed with result 'dependency'" in journal
        and "Marked boot as 'good'" not in journal
    )
    counter_ok = (
        analysis.get("counter_after") == EXPECTED_COUNTER
        and analysis.get("uncounted_uki_present") is False
    )
    serial_ok = analysis.get("serial_console_available") is True
    qmp_ok = (
        analysis.get("qmp_guest_shutdown") == "guest=True"
        and analysis.get("qemu_exit") == "exit=0"
    )

    failed_lines = [line for line in failed_units.splitlines() if line.strip()]
    expected_unit_ok = (
        len(failed_lines) == 1 and "ladentra-boot-health.service" in failed_lines[0]
    )

    # An empty-state check is N/A only if the empty-state checks were not run.
    firstboot = checks.get("firstboot.machine-id")
    firstboot_na = bool(
        firstboot
        and firstboot.get("status") == FAIL
        and "runtime.machine-id" not in checks
        and "runtime.systemd-machine-id-commit" not in checks
        and checks.get("offline.machine-id", {}).get("status") == PASS
    )

    allowed_failures = {"runtime.failed"}
    if firstboot_na:
        allowed_failures.add("firstboot.machine-id")
    unexpected = [
        name for name, c in checks.items()
        if c.get("status") == FAIL and name not in allowed_failures
    ]

    mandatory = {
        "expected_health_failure": health_ok,
        "boot_complete_blocked": boot_blocked,
        "bless_blocked": bless_blocked,
        "counter_remains": counter_ok,
        "serial_console": serial_ok,
        "qmp_and_qemu_exit": qmp_ok,
        "only_expected_failed_unit": expected_unit_ok,
    }
    missing = [name for name, ok in mandatory.items() if not ok]

    if firstboot_na:
        checks["firstboot.machine-id"]["status"] = NA
        checks["firstboot.machine-id"]["detail"] = (
            "N/A: empty-state checks were not requested; offline.machine-id PASS"
        )

    checks["negative.expected-health-failure"] = {
        "name": "negative.expected-health-failure",
        "status": PASS if health_ok else FAIL,
        "detail": EXPECTED_HEALTH if health_ok else "expected health failure evidence missing",
    }
    checks["negative.boot-complete-blocked"] = {
        "name": "negative.boot-complete-blocked",
        "status": PASS if boot_blocked else FAIL,
        "detail": "boot-complete dependency failed" if boot_blocked else "missing",
    }
    checks["negative.bless-blocked"] = {
        "name": "negative.bless-blocked",
        "status": PASS if bless_blocked else FAIL,
        "detail": "bless dependency failed; no good marker" if bless_blocked else "missing or bless ran",
    }
    checks["negative.counter-remains"] = {
        "name": "negative.counter-remains",
        "status": PASS if counter_ok else FAIL,
        "detail": f"counter_after={analysis.get('counter_after')}; uncounted={analysis.get('uncounted_uki_present')}",
    }
    checks["negative.serial-console"] = {
        "name": "negative.serial-console",
        "status": PASS if serial_ok else FAIL,
        "detail": f"serial_console_available={serial_ok}",
    }
    checks["negative.qmp"] = {
        "name": "negative.qmp",
        "status": PASS if qmp_ok else FAIL,
        "detail": f"qmp={analysis.get('qmp_guest_shutdown')}; qemu={analysis.get('qemu_exit')}",
    }
    checks["negative.firstboot-na"] = {
        "name": "negative.firstboot-na",
        "status": NA if firstboot_na else PASS,
        "detail": "N/A: empty-state checks not requested" if firstboot_na else "no N/A needed",
    }
    checks["negative.unexpected-failures"] = {
        "name": "negative.unexpected-failures",
        "status": FAIL if unexpected else PASS,
        "detail": f"unexpected={unexpected}" if unexpected else "none",
    }
    checks["negative.mandatory-evidence"] = {
        "name": "negative.mandatory-evidence",
        "status": FAIL if missing else PASS,
        "detail": f"missing={missing}" if missing else "all present",
    }

    verdict = FAIL if unexpected or missing else PASS
    out = json.loads(json.dumps(summary))
    out["checks"] = list(checks.values())
    out["reclassified_of"] = summary.get("results_dir", "")
    out["expected_failures"] = ["runtime.failed: ladentra-boot-health.service"]
    out["na_checks"] = ["firstboot.machine-id: empty-state checks not requested"] if firstboot_na else []
    out["unexpected_failures"] = unexpected
    out["missing_mandatory_evidence"] = missing
    out["verdict"] = verdict
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--summary", type=Path, required=True)
    ap.add_argument("--journal", type=Path, required=True)
    ap.add_argument("--analysis", type=Path, required=True)
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args(argv)
    summary = json.loads(args.summary.read_text())
    journal = args.journal.read_text(errors="replace")
    analysis = json.loads(args.analysis.read_text())
    out = classify_negative(summary, journal, analysis)
    args.output.write_text(json.dumps(out, indent=2) + "\n")
    print(f"reclassified: {out['verdict']} -> {args.output}")
    for name, check in ((c["name"], c) for c in out["checks"]):
        if check["status"] != PASS:
            print(f"  {check['status']} {name}: {check['detail']}")
    return 0 if out["verdict"] == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
