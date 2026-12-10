#!/usr/bin/env python3
"""Fake journal extractor for smoke-test self-tests."""

import argparse
import os
import sys

SCENARIO = os.environ.get("FAKE_JOURNAL_SCENARIO", "good")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image")
    ap.add_argument("--overlay")
    ap.add_argument("--output-dir")
    ap.add_argument("--mode", choices=("a", "b", "c"), default="b")
    args = ap.parse_args()
    if args.output_dir:
        from pathlib import Path
        Path(args.output_dir, "journal-boot-id.txt").write_text(
            os.environ.get("FAKE_JOURNAL_BOOT_ID", os.environ.get("FAKE_BOOT_ID", "0123456789abcdef0123456789abcdef")))
    if SCENARIO == "empty":
        sys.stdout.write("")
        return 0
    if SCENARIO == "truncated":
        sys.stdout.write("[    5.0] systemd[1]: Reached target Multi-User System.\n")
        return 0
    lines = []
    if args.mode == "b":
        lines += ["[   10.0] systemd-logind[400]: New session '1' of user 'root' class 'user' type 'tty'."]
    if args.mode == "c":
        lines += [
            "[    9.0] systemd[1]: Started dbus-broker.service - D-Bus System Message Bus.",
            "[    9.1] systemd[1]: Started User Login Management.",
            "[   10.0] login[400]: FAILED LOGIN (1) on 'ttyS0' FOR 'root', Authentication failure",
        ]
    lines += [
        "[    5.0] systemd[1]: Reached target Multi-User System.",
        "[    5.1] audit[1]: SERVICE_START pid=1 uid=0 ses=4294967295 msg='unit=serial-getty@ttyS0 comm=\"systemd\" res=success'",
        "[   11.0] systemd[1]: serial-getty@ttyS0.service: Deactivated successfully.",
    ]
    if args.mode == "b":
        lines += ["[   11.2] systemd[1]: session-1.scope: Deactivated successfully."]
    if SCENARIO == "stop_timeout":
        lines += [
            "[   11.3] systemd[1]: serial-getty@ttyS0.service: stop-sigterm timed out.",
            "[   11.4] systemd[1]: session-1.scope: Stopping timed out. Killing.",
            "[   11.5] systemd[1]: login.service: Failed with result 'timeout'.",
        ]
    elif SCENARIO == "sigkill":
        lines += ["[   11.5] systemd[1]: Killing process 419 (login) with signal SIGKILL."]
    elif SCENARIO == "no_poweroff":
        pass
    else:
        lines += []
    if SCENARIO not in ("no_poweroff", "truncated", "stop_timeout"):
        lines += ["[   11.5] systemd[1]: Reached target System Power Off."]
    if SCENARIO not in ("no_poweroff", "truncated"):
        lines += ["[   11.6] systemd-journald[269]: Journal stopped"]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
