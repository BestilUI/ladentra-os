#!/usr/bin/env python3
"""Interrupted-boot harness for Ladentra L0 O-E-B.

Boots R1 on an existing fresh overlay, waits for a serial phase marker, stops
the vCPUs with QMP stop, confirms the paused state, then quits QEMU.  It never
uses guest poweroff/ACPI shutdown; this models an abrupt guest stop while the
host remains running, not physical power loss.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ladentra_smoke import SmokeError, VM  # noqa: E402

DEFAULT_OVMF_CODE = "/usr/share/edk2/x64/OVMF_CODE.4m.fd"
DEFAULT_OVMF_TEMPLATE = "/usr/share/edk2/x64/OVMF_VARS.4m.fd"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def classify_events(events: list[dict]) -> dict:
    guest_shutdown = any(
        e.get("event") == "SHUTDOWN" and e.get("data", {}).get("guest") is True
        for e in events
    )
    host_shutdown_before_quit = any(
        e.get("event") == "SHUTDOWN" and e.get("data", {}).get("guest") is False
        and e.get("data", {}).get("reason") != "host-qmp-quit"
        for e in events
    )
    host_quit = any(
        e.get("event") == "SHUTDOWN"
        and e.get("data", {}).get("reason") == "host-qmp-quit"
        for e in events
    )
    return {
        "guest_shutdown": guest_shutdown,
        "host_shutdown_before_quit": host_shutdown_before_quit,
        "host_quit": host_quit,
        "valid": not guest_shutdown and not host_shutdown_before_quit,
    }


def classify_serial(serial: str, marker: str, pre_marker: str) -> dict:
    marker_seen = re.search(marker, serial) is not None
    pre_seen = re.search(pre_marker, serial) is not None
    login = "login:" in serial
    multi_user = "Reached target Multi-User System" in serial
    poweroff = any(x in serial for x in (
        "Reached target System Power Off", "Journal stopped",
        "reboot: Power down", "Power down"))
    too_late = login or multi_user or poweroff
    return {
        "pre_marker_seen": pre_seen,
        "marker_seen": marker_seen,
        "login": login,
        "multi_user": multi_user,
        "poweroff": poweroff,
        "too_late": too_late,
        "valid": pre_seen and marker_seen and not too_late,
    }


def backing_matches(info_text: str, image: Path) -> bool:
    return f"backing file: {image.resolve()}" in info_text


def classify_interrupt(events, serial, marker, pre_marker, image, overlay_info):
    ev = classify_events(events)
    ser = classify_serial(serial, marker, pre_marker)
    backing = backing_matches(overlay_info, image)
    return {
        "events": ev,
        "serial": ser,
        "backing_matches": backing,
        "valid": ev["valid"] and ser["valid"] and backing,
    }


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Ladentra interrupted-boot harness")
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--overlay", type=Path, required=True)
    ap.add_argument("--ovmf-vars", type=Path, required=True)
    ap.add_argument("--ovmf-code", type=Path, default=Path(DEFAULT_OVMF_CODE))
    ap.add_argument("--ovmf-template", type=Path, default=Path(DEFAULT_OVMF_TEMPLATE))
    ap.add_argument("--root-password-hash-file", type=Path, required=True)
    ap.add_argument("--marker", required=True)
    ap.add_argument("--pre-marker", default=r"Starting Switch Root\.\.\.")
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--results-dir", type=Path, default=ROOT / "build/l0/o-e-b")
    ap.add_argument("--run-id", required=True)
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if not args.image.is_file():
        print(f"error: image not found: {args.image}", file=sys.stderr)
        return 1
    if not args.overlay.is_file():
        print(f"error: overlay not found: {args.overlay}", file=sys.stderr)
        return 1
    if not args.ovmf_vars.is_file():
        print(f"error: OVMF_VARS not found: {args.ovmf_vars}", file=sys.stderr)
        return 1
    if not args.root_password_hash_file.is_file():
        print(f"error: hash file not found: {args.root_password_hash_file}", file=sys.stderr)
        return 1
    args.results_dir.mkdir(parents=True, exist_ok=True)
    run_dir = args.results_dir / args.run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    image_sha_before = sha256_file(args.image)
    vm_args = SimpleNamespace(
        qemu_binary=os.environ.get("LADENTRA_SMOKE_QEMU", "qemu-system-x86_64"),
        qemu_img=os.environ.get("LADENTRA_SMOKE_QEMU_IMG", "qemu-img"),
        ovmf_code=args.ovmf_code,
        ovmf_vars=args.ovmf_template,
        ovmf_vars_state=args.ovmf_vars,
        overlay=args.overlay,
        image=args.image,
        root_password_hash_file=args.root_password_hash_file,
        mode="b",
    )
    vm = VM(vm_args, run_dir, "b")
    result = {
        "tool": "ladentra-interrupt",
        "run_id": args.run_id,
        "image": str(args.image),
        "image_sha256_before": image_sha_before,
        "overlay": str(args.overlay),
        "ovmf_vars": str(args.ovmf_vars),
        "marker": args.marker,
        "pre_marker": args.pre_marker,
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    rc = 1
    try:
        vm.prepare()
        vm.start()
        if not vm.wait(args.pre_marker, args.timeout, description="pre-marker"):
            raise SmokeError("pre-marker not reached")
        start = len(vm.stream.visible)
        if not vm.wait(args.marker, args.timeout, start=start, description="interrupt marker"):
            raise SmokeError("interrupt marker not reached")
        result["marker_elapsed_seconds"] = vm.elapsed()
        result["marker_serial_offset"] = start
        tail_start = start

        vm.qmp.send({"execute": "stop", "id": "stop"})
        deadline = time.monotonic() + 10.0
        stop_event = False
        while time.monotonic() < deadline:
            vm.pump()
            if any(e.get("event") == "STOP" for e in vm.qmp.events):
                stop_event = True
                break
            if vm.proc.poll() is not None:
                break
        result["stop_event"] = stop_event
        if not stop_event:
            raise SmokeError("QMP STOP event not observed")

        vm.qmp.send({"execute": "query-status", "id": "status"})
        deadline = time.monotonic() + 5.0
        status = None
        while time.monotonic() < deadline:
            vm.pump()
            if "status" in vm.qmp.responses:
                status = vm.qmp.responses["status"].get("status")
                break
        result["query_status"] = status
        if status != "paused":
            raise SmokeError(f"guest is not paused after stop: {status}")

        guest_shutdown = any(
            e.get("event") == "SHUTDOWN" and e.get("data", {}).get("guest") is True
            for e in vm.qmp.events
        )
        host_shutdown_before_quit = any(
            e.get("event") == "SHUTDOWN" and e.get("data", {}).get("guest") is False
            for e in vm.qmp.events
        )
        tail = vm.stream.visible[tail_start:]
        clean_markers = [
            marker for marker in
            ("Reached target System Power Off", "Journal stopped", "reboot: Power down",
             "Power down")
            if marker in tail
        ]
        result["guest_shutdown_event"] = guest_shutdown
        result["host_shutdown_before_quit"] = host_shutdown_before_quit
        result["guest_shutdown_markers"] = clean_markers
        if guest_shutdown:
            raise SmokeError("guest SHUTDOWN event observed; this is not an interruption")
        if host_shutdown_before_quit:
            raise SmokeError("host SHUTDOWN event observed before QMP quit")
        if clean_markers:
            raise SmokeError(f"guest clean-shutdown markers observed: {clean_markers}")

        vm.qmp.send({"execute": "quit", "id": "quit"})
        exited = vm.wait_exit(10.0)
        result["qemu_exited"] = exited
        result["qemu_exit"] = vm.proc.returncode
        host_quit_shutdown = any(
            e.get("event") == "SHUTDOWN"
            and e.get("data", {}).get("reason") == "host-qmp-quit"
            for e in vm.qmp.events
        )
        guest_shutdown_after_quit = any(
            e.get("event") == "SHUTDOWN" and e.get("data", {}).get("guest") is True
            for e in vm.qmp.events
        )
        result["host_quit_shutdown_event"] = host_quit_shutdown
        result["guest_shutdown_after_quit"] = guest_shutdown_after_quit
        if guest_shutdown_after_quit:
            raise SmokeError("guest SHUTDOWN event observed after QMP quit")
        if not exited:
            raise SmokeError("QEMU did not exit after QMP quit")
        if vm.proc.returncode != 0:
            raise SmokeError(f"QEMU exit {vm.proc.returncode}")
        rc = 0
    except SmokeError as exc:
        result["error"] = str(exc)
    finally:
        vm.save_logs(None)
        vm.close()
        result["image_sha256_after"] = sha256_file(args.image)
        result["overlay_size_bytes"] = args.overlay.stat().st_size if args.overlay.exists() else None
        result["verdict"] = "PASS" if rc == 0 else "FAIL"
        (run_dir / "interrupt-summary.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    return rc


if __name__ == "__main__":
    sys.exit(main())
