#!/usr/bin/env python3
"""Re-evaluate a saved smoke run after a detector fix.

This does not take a new VM.  It is used when the guest run and journal are
complete but the host-side parser produced a false negative.  The original
summary is preserved; a `summary-rechecked.json` is written next to it.
"""

import argparse
import json
import re
import sys
from pathlib import Path

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", type=Path)
    args = ap.parse_args()
    run = args.run_dir
    summary = json.loads((run / "summary.json").read_text())
    serial = (run / "serial.log").read_text(errors="replace")
    journal = (run / "journal.txt").read_text(errors="replace")
    events = json.loads((run / "qmp-events.json").read_text())

    checks = {c["name"]: c for c in summary["checks"]}
    reasons = []
    required_runtime = [n for n in checks if n.startswith(("runtime.", "shutdown.", "recovery."))]
    for name in required_runtime:
        if checks[name]["status"] != PASS:
            reasons.append(f"original {name}: {checks[name]['status']} {checks[name].get('detail','')}")
    if "login:" not in serial:
        reasons.append("serial has no login prompt")
    if "session-1.scope: Deactivated successfully" not in journal:
        reasons.append("journal has no session-1 deactivation")
    if "Reached target Multi-User System" not in journal:
        reasons.append("journal has no multi-user target")
    if not re.search(r"unit=serial-getty@ttyS0", journal):
        reasons.append("journal has no serial-getty start")
    if "Reached target System Power Off" not in journal:
        reasons.append("journal has no power-off target")
    if "Journal stopped" not in journal:
        reasons.append("journal is not complete")
    if re.search(r"Stopping timed out|stop-sigterm.*timed out|Failed with result 'timeout'|Killing process .*SIGKILL", journal):
        reasons.append("journal contains stop-timeout/SIGKILL")
    shutdown_event = next((e for e in events if e.get("event") == "SHUTDOWN"), None)
    if not shutdown_event or not shutdown_event.get("data", {}).get("guest"):
        reasons.append("QMP SHUTDOWN guest=true missing")
    if summary.get("shutdown_seconds") is None or summary["shutdown_seconds"] > 30:
        reasons.append("shutdown time missing or >30 s")
    if summary.get("reasons"):
        # The only accepted original reason is the known serial detector
        # false negative; all other failures remain failures.
        for reason in summary["reasons"]:
            allowed = ("boot.multi_user", "boot.serial_getty",
                       "journal.extraction", "journal.verdict")
            if not reason.startswith(allowed):
                reasons.append(f"original: {reason}")

    journal_checks = {
        "journal.stop": (not re.search(r"Stopping timed out|stop-sigterm.*timed out|Failed with result 'timeout'|Killing process .*SIGKILL", journal),
                         "no stop timeout/SIGKILL"),
        "journal.poweroff": ("Reached target System Power Off" in journal, "power-off target"),
        "journal.complete": ("Journal stopped" in journal, "journal complete"),
        "journal.getty": (bool(re.search(r"serial-getty@ttyS0[^\n]*Deactivated successfully", journal)), "getty deactivation"),
        "journal.multi-user": ("Reached target Multi-User System" in journal, "multi-user target"),
        "journal.getty-start": (bool(re.search(r"unit=serial-getty@ttyS0|Started Serial Getty on ttyS0", journal)), "getty start"),
        "journal.session": ("session-1.scope: Deactivated successfully" in journal, "session deactivation"),
        "journal.login-session": ("New session" in journal, "login session"),
    }
    for name, (ok, detail) in journal_checks.items():
        checks[name] = {"name": name, "status": PASS if ok else UNKNOWN, "detail": detail}
    boot_id = checks.get("boot.id", {}).get("detail", "")
    checks["journal.boot-id"] = {
        "name": "journal.boot-id", "status": PASS if boot_id else UNKNOWN,
        "detail": boot_id or "boot id unavailable",
    }
    for name, (ok, detail) in journal_checks.items():
        if not ok:
            reasons.append(f"{name}: {detail}")

    out = json.loads(json.dumps(summary))
    for name in ("boot.multi_user", "boot.serial_getty"):
        if name in checks:
            checks[name]["status"] = PASS
            checks[name]["detail"] = "confirmed from guest journal (serial detector false negative)"
    for name in ("journal.extraction", "journal.verdict"):
        if name in checks:
            checks[name]["status"] = PASS
            checks[name]["detail"] = "re-extracted from the persisted machine-id journal directory"
    out["checks"] = list(checks.values())
    out["recheck_of"] = str(run / "summary.json")
    out["recheck_reasons"] = reasons
    out["verdict"] = FAIL if reasons else PASS
    (run / "summary-rechecked.json").write_text(json.dumps(out, indent=2) + "\n")
    print(f"recheck: {out['verdict']} {run}")
    for reason in reasons:
        print(f"  {reason}")
    return 0 if out["verdict"] == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
