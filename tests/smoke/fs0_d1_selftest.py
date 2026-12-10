#!/usr/bin/env python3
"""Autonomous FS0-D1 selftests: guards, parsers, budgets and fixtures."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fs0_d1 as d1  # noqa: E402

PASS = "PASS"
FAIL = "FAIL"
RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    status = PASS if ok else FAIL
    RESULTS.append((name, status, detail))
    print(f"SELFTEST {name} {status}" + (f" {detail}" if detail else ""))
    if not ok:
        raise SystemExit(f"selftest failure: {name}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=Path("/tmp/opencode/fs0-d1-selftest"))
    args = ap.parse_args(argv)
    work = args.work
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)

    check("arguments.help", subprocess.run(
        [sys.executable, str(Path(d1.__file__)), "--help"],
        capture_output=True, text=True).returncode == 0)
    check("workdir.create", work.is_dir() and work.parent.exists(), str(work))
    check("host.command.qemu-img", shutil.which("qemu-img") is not None)
    check("host.command.qemu", shutil.which("qemu-system-x86_64") is not None)
    check("host.command.btrfs", shutil.which("btrfs") is not None)
    check("host.command.mkfs.ext4", shutil.which("mkfs.ext4") is not None)
    check("host.command.debugfs", shutil.which("debugfs") is not None)
    check("host.command.journalctl", shutil.which("journalctl") is not None)
    check("host.command.openssl", shutil.which("openssl") is not None)

    # Path confinement: no arbitrary restore targets.
    check("path.scope-root", d1.guest_path_ok("/var/lib/ladentra/fs0-d1"))
    check("path.scope-child", d1.guest_path_ok("/var/lib/ladentra/fs0-d1/restore"))
    check("path.reject-etc", not d1.guest_path_ok("/etc/passwd"))
    check("path.reject-parent", not d1.guest_path_ok("/var/lib/ladentra/fs0-d1/../etc"))
    check("path.reject-relative", not d1.guest_path_ok("restore"))
    check("path.reject-prefix-lookalike", not d1.guest_path_ok("/var/lib/ladentra/fs0-d1-evil"))

    header = d1.MANIFEST_HEADER + "\n"
    good_manifest = header + "\n".join([
        ".\td\t-\t4096\t0\t0\t755\t-\t",
        "config\tf\t" + "a" * 64 + "\t12\t0\t0\t644\t-\t",
        "links\tl\t-\t7\t0\t0\t777\t../config\t",
        "xattrs\tf\t" + "b" * 64 + "\t8\t1000\t100\t640\t-\tuser.note=0saGk=",
    ]) + "\n"
    parsed = d1.parse_manifest(good_manifest)
    check("manifest.parse-count", len(parsed) == 4, str(len(parsed)))
    check("manifest.parse-xattr", parsed[3]["xattrs"] == "user.note=0saGk=")
    check("manifest.parse-symlink", parsed[2]["target"] == "../config")
    for name, text in (
        ("manifest.bad-header", "WRONG\n"),
        ("manifest.bad-fields", header + ".\tf\t-\t1\t0\t0\t755\n"),
        ("manifest.bad-path", header + "../etc\tf\t" + "a" * 64 + "\t1\t0\t0\t644\t-\t\n"),
        ("manifest.bad-hash", header + "f\tf\txyz\t1\t0\t0\t644\t-\t\n"),
        ("manifest.bad-mode", header + "f\tf\t" + "a" * 64 + "\t1\t0\t0\t999\t-\t\n"),
    ):
        try:
            d1.parse_manifest(text)
            ok = False
        except ValueError:
            ok = True
        check(name, ok)

    sha = "c" * 64
    check("archive.identity-ok", d1.archive_identity_ok(sha, sha, 100, 100, sha))
    check("archive.identity-bad-sha", not d1.archive_identity_ok("d" * 64, sha, 100, 100, sha))
    check("archive.identity-bad-size", not d1.archive_identity_ok(sha, sha, 99, 100, sha))
    check("archive.identity-bad-checksum", not d1.archive_identity_ok(sha, sha, 100, 100, "e" * 64))

    show = "\n".join([
        "Name: S0", "UUID: 11111111-1111-1111-1111-111111111111",
        "Parent UUID: 22222222-2222-2222-2222-222222222222",
        "Subvolume ID: 256", "Flags: readonly",
    ]) + "\n"
    # Real btrfs-progs 7.3 show format (tab-indented, from strings in the
    # payload binary): "\tUUID: \t\t\t%s" etc. Attempt 1 failed on this.
    real_show = (
        "\tName: \t\t\tS0\n"
        "\tUUID: \t\t\ta3fc7bc0-b790-6847-a396-4875c1f59bc7\n"
        "\tParent UUID: \t\t2f44be20-b1ff-0b4e-afcb-721813abf758\n"
        "\tReceived UUID: \t\t-\n"
        "\tCreation time: \t\t2026-12-09 19:56:07 +0000\n"
        "\tSubvolume ID: \t\t260\n"
        "\tGeneration: \t\t21\n"
        "\tFlags: \t\t\treadonly\n"
    )
    real_fields = d1.parse_subvol_show(real_show)
    check("snapshot.real-format-uuid",
          real_fields.get("UUID") == "a3fc7bc0-b790-6847-a396-4875c1f59bc7",
          str(real_fields.get("UUID")))
    check("snapshot.real-format-parent",
          real_fields.get("Parent UUID") == "2f44be20-b1ff-0b4e-afcb-721813abf758")
    check("snapshot.real-format-id", real_fields.get("Subvolume ID") == "260")
    check("snapshot.real-format-ro", d1.snapshot_identity_ok(
        real_show, "a3fc7bc0-b790-6847-a396-4875c1f59bc7",
        "2f44be20-b1ff-0b4e-afcb-721813abf758", True))
    writable_show = real_show.replace("readonly", "-")
    check("snapshot.real-format-writable", d1.snapshot_identity_ok(
        writable_show, "a3fc7bc0-b790-6847-a396-4875c1f59bc7",
        "2f44be20-b1ff-0b4e-afcb-721813abf758", False))
    # Guest awk parser on the same real format (executable, stub btrfs).
    stub = work / "btrfs-stub"
    stub.write_text("#!/bin/sh\ncat <<'EOF'\n" + real_show + "EOF\n")
    stub.chmod(0o755)
    guest_sh = Path(d1.__file__).resolve().parent / "fs0_d1_guest.sh"
    probe = (
        f"source {guest_sh}; BTRFS={stub}; TOOL=; "
        "printf '%s|%s|%s|%s\\n' "
        "\"$(btrfs_show_field x UUID)\" "
        "\"$(btrfs_show_field x 'Parent UUID')\" "
        "\"$(btrfs_show_field x 'Subvolume ID')\" "
        "\"$(btrfs_show_field x Flags)\""
    )
    out = subprocess.run(["bash", "-c", probe], capture_output=True, text=True)
    parsed = out.stdout.strip()
    check("guest.btrfs-show-field-real",
          parsed == "a3fc7bc0-b790-6847-a396-4875c1f59bc7|"
                     "2f44be20-b1ff-0b4e-afcb-721813abf758|260|readonly",
          parsed or out.stderr.strip()[-200:])
    check("snapshot.identity-ro", d1.snapshot_identity_ok(
        show, "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222", True))
    check("snapshot.identity-wrong-parent", not d1.snapshot_identity_ok(
        show, "11111111-1111-1111-1111-111111111111",
        "33333333-3333-3333-3333-333333333333", True))
    check("snapshot.identity-wrong-ro", not d1.snapshot_identity_ok(
        show, "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222", False))

    evidence = work / "evidence"
    evidence.mkdir()
    (evidence / "S0.manifest").write_text(good_manifest)
    try:
        d1.require_evidence([evidence / "S0.manifest"])
        ok = True
    except FileNotFoundError:
        ok = False
    check("evidence.present", ok)
    try:
        d1.require_evidence([evidence / "missing"])
        ok = False
    except FileNotFoundError:
        ok = True
    check("evidence.fail-closed", ok)

    manifest = {"profile": "ext4", "artifact_sha256": sha, "artifact_size": 100,
                "manifest_sha256": "f" * 64}
    check("recovery.manifest-ok", d1.recovery_manifest_ok(manifest, "f" * 64, "f" * 64))
    check("recovery.manifest-bad-expected", not d1.recovery_manifest_ok(manifest, "e" * 64, "f" * 64))
    check("recovery.manifest-missing-key", not d1.recovery_manifest_ok({"profile": "ext4"}, "f" * 64, "f" * 64))

    check("machine-id.valid", d1.machine_id_positive("0123456789abcdef0123456789abcdef"))
    check("machine-id.reject-zero", not d1.machine_id_positive("0" * 32))
    check("machine-id.reject-short", not d1.machine_id_positive("0123456789abcdef"))
    fixtures = [
        ({"offline.machine-id": PASS, "runtime.machine-id": PASS,
          "runtime.systemd-machine-id-commit": PASS}, True, True),
        ({"offline.machine-id": PASS, "runtime.machine-id": PASS}, True, False),
        ({"offline.machine-id": PASS, "persistence.machine-id-stable": PASS,
          "persistence.machine-id-stable-after-rerun": PASS}, False, True),
        ({"offline.machine-id": PASS, "persistence.machine-id-stable": FAIL,
          "persistence.machine-id-stable-after-rerun": PASS}, False, False),
        ({}, False, False),
    ]
    for idx, (statuses, first, expected) in enumerate(fixtures, 1):
        check(f"machine-id.fixture-{idx}", d1.machine_id_evidence(statuses, first) is expected)

    check("budget.under", d1.budget_decision(100, 100, 40 << 30, 60 << 30) == "PASS")
    check("budget.data-limit", d1.budget_decision(d1.DATA_LIMIT, 1, 40 << 30, 60 << 30) == "STOP:data-limit")
    check("budget.c-forecast", d1.budget_decision(0, 1 << 30, 10 << 30, 60 << 30) == "STOP:c-forecast")
    check("budget.c-hard", d1.budget_decision(0, 1, 14 << 30, 60 << 30) == "STOP:c-free")
    check("budget.vhdx", d1.budget_decision(0, 1, 40 << 30, 70 << 30) == "STOP:vhdx")

    journal = "\n".join([
        "100.000000 host systemd-logind: poweroff requested from client",
        "100.300000 host systemd: Reached target Shutdown.",
        "101.092000 host systemd-journald: Journal stopped",
        "200.000000 host systemd-logind: poweroff requested from client",
        "200.400000 host systemd: Reached target Shutdown.",
        "200.836000 host systemd-journald: Journal stopped",
    ])
    seq = d1.parse_shutdown_journal(journal)
    check("shutdown.parse-count", len(seq) == 2, str(len(seq)))
    check("shutdown.first-interval", abs(seq[0]["poweroff_interval_seconds"] - 0.792) < 1e-6,
          str(seq[0]["poweroff_interval_seconds"]))
    check("shutdown.second-interval", abs(seq[1]["poweroff_interval_seconds"] - 0.436) < 1e-6,
          str(seq[1]["poweroff_interval_seconds"]))

    delta = d1.parse_diskstats_pair("100 200", "150 260")
    check("diskstats.write-bytes", delta["write_bytes"] == 60 * 512, str(delta["write_bytes"]))
    timing = d1.parse_time_output("1.5 0.2 0.1")
    check("time.parse", timing["real_s"] == 1.5 and timing["user_s"] == 0.2 and timing["sys_s"] == 0.1)

    rows = [{"profile": "ext4", "metric": "save_ms", "value": 12},
            {"profile": "ext4", "metric": "restore_ms", "value": 7}]
    metrics = work / "metrics.tsv"
    d1.write_metrics(metrics, rows)
    text = metrics.read_text()
    check("metrics.export", text.splitlines()[0] == "profile\tmetric\tvalue" and len(text.splitlines()) == 3)
    d1.write_metrics(metrics, [{"profile": "btrfs", "metric": "x.y", "value": "a\tb\nc"}])
    check("metrics.tab-sanitize",
          all(len(line.split("\t")) == 3 for line in metrics.read_text().splitlines()))
    import fs0_d1_analyze as analyzer  # noqa: E402
    export_results = {}
    for idx, line in enumerate(good_manifest.splitlines()[1:], 1):
        export_results[f"manifest.s0.{idx}"] = line
    rebuilt = analyzer.reconstruct_manifest(export_results, "manifest.s0")
    check("manifest.export-reconstruct", rebuilt == good_manifest)
    try:
        analyzer.d1.parse_manifest(rebuilt)
        export_ok = True
    except ValueError:
        export_ok = False
    check("manifest.export-parse", export_ok)

    # boot2.restored_tree awk logic (guest has no diffutils): lines in the
    # boot2 tree manifest that are absent from the boot1 restored manifest.
    m_a = work / "m-a"; m_b = work / "m-b"
    m_a.write_text(good_manifest)
    m_b.write_text(good_manifest + "restored-write.txt\tf\t" + "d" * 64 + "\t3\t0\t0\t644\t-\t\n")
    awk_probe = (
        f"source {Path(d1.__file__).resolve().parent / 'fs0_d1_guest.sh'}; "
        f"manifest_diff_count {m_a} {m_b}")
    out = subprocess.run(["bash", "-c", awk_probe], capture_output=True, text=True)
    check("guest.manifest-diff-count", out.stdout.strip().splitlines()[-1:] == ["1"],
          out.stdout.strip()[-120:] or out.stderr.strip()[-120:])
    # B also has a changed "." directory size (94 -> 130 when a file is
    # added on btrfs); the compare must ignore that single line.
    m_b.write_text(m_b.read_text().replace("\t4096\t", "\t130\t", 1))
    cmp_probe = (
        f"source {Path(d1.__file__).resolve().parent / 'fs0_d1_guest.sh'}; "
        f"restored_tree_compare {m_a} {m_b}")
    out = subprocess.run(["bash", "-c", cmp_probe], capture_output=True, text=True)
    check("guest.restored-tree-compare", out.stdout.strip() == "1 0 0 restored-write.txt",
          out.stdout.strip() or out.stderr.strip()[-200:])

    guest_text = "D1\tRESULT\tPASS\nD1\troot.fstype\text4\nD1\troot.fstype\tbtrfs\n"
    guest = d1.parse_guest_results(guest_text)
    check("guest-results.parse", guest["RESULT"] == "PASS" and guest["root.fstype"] == "btrfs")
    check("guest-results.ignore-noise", d1.parse_guest_results("noise\n") == {})

    print(f"SELFTEST_RESULT {PASS}")
    print(f"SELFTEST_CHECKS {len(RESULTS)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
