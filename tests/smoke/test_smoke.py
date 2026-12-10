#!/usr/bin/env python3
"""Self-tests for the Ladentra smoke-test CLI.

These tests invoke the real entrypoint with a fake QEMU and fake journal
extractor.  They never boot a kernel or touch a real image.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
SMOKE = ROOT / "tests" / "smoke" / "ladentra_smoke.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ladentra_smoke import PASS, FAIL, SmokeError, SmokeTest  # noqa: E402
from ladentra_interrupt import (  # noqa: E402
    backing_matches, classify_events, classify_interrupt, classify_serial,
)
from negative_classify import classify_negative  # noqa: E402
FAKE_QEMU = ROOT / "tests" / "smoke" / "fake_qemu.py"
FAKE_JOURNAL = ROOT / "tests" / "smoke" / "fake_journal.py"
OVMF_CODE = Path("/usr/share/edk2/x64/OVMF_CODE.4m.fd")
OVMF_VARS = Path("/usr/share/edk2/x64/OVMF_VARS.4m.fd")


class HarnessParsingTests(unittest.TestCase):
    def test_factory_shadow_good(self):
        ok, details = SmokeTest._check_factory_shadow("*\n0\n0\n")
        self.assertTrue(ok, details)

    def test_factory_shadow_missing(self):
        ok, details = SmokeTest._check_factory_shadow("*\n0\n")
        self.assertFalse(ok, details)

    def test_factory_shadow_wrong(self):
        for text in ("$6$fake-hash\n0\n0\n", "*\n1\n0\n", "*\n0\n1\n", "!\n0\n0\n"):
            ok, details = SmokeTest._check_factory_shadow(text)
            self.assertFalse(ok, (text, details))

    def test_journal_firstboot_good(self):
        ok, details = SmokeTest._check_journal_firstboot(
            "Starting Initial Setup...\nFinished Initial Setup.\n")
        self.assertTrue(ok, details)

    def test_journal_firstboot_missing(self):
        ok, details = SmokeTest._check_journal_firstboot("")
        self.assertFalse(ok, details)

    def test_journal_firstboot_skipped_only(self):
        ok, details = SmokeTest._check_journal_firstboot(
            "Initial Setup skipped, unmet condition check ConditionFirstBoot=yes\n")
        self.assertFalse(ok, details)

    def test_journal_firstboot_failed(self):
        ok, details = SmokeTest._check_journal_firstboot(
            "Starting Initial Setup...\nFailed to initialize machine-id\n")
        self.assertFalse(ok, details)

    def test_journal_firstboot_requires_both_markers(self):
        for text in ("Starting Initial Setup...\n", "Finished Initial Setup.\n"):
            ok, details = SmokeTest._check_journal_firstboot(text)
            self.assertFalse(ok, (text, details))

    def test_machine_id_first_boot_complete(self):
        ok, detail = SmokeTest._machine_id_evidence({
            "runtime.machine-id": PASS,
            "runtime.systemd-machine-id-commit": PASS,
            "offline.machine-id": PASS,
        }, True)
        self.assertTrue(ok, detail)

    def test_machine_id_first_boot_missing_commit(self):
        ok, detail = SmokeTest._machine_id_evidence({
            "runtime.machine-id": PASS,
            "offline.machine-id": PASS,
        }, True)
        self.assertFalse(ok, detail)

    def test_machine_id_ordinary_complete_without_firstboot_unit(self):
        ok, detail = SmokeTest._machine_id_evidence({
            "persistence.machine-id-stable": PASS,
            "persistence.machine-id-stable-after-rerun": PASS,
            "offline.machine-id": PASS,
        }, False)
        self.assertTrue(ok, detail)

    def test_machine_id_ordinary_changed(self):
        ok, detail = SmokeTest._machine_id_evidence({
            "persistence.machine-id-stable": FAIL,
            "persistence.machine-id-stable-after-rerun": PASS,
            "offline.machine-id": PASS,
        }, False)
        self.assertFalse(ok, detail)

    def test_machine_id_missing_evidence_not_pass(self):
        ok, detail = SmokeTest._machine_id_evidence({}, False)
        self.assertFalse(ok, detail)

    def test_cmdline_good(self):
        text = ("usrhash=" + "0" * 64 + "\nconsole=ttyS0\nrw\nroot=gpt-auto\n"
                "mount.usr=dissect\nmount.usrflags=ro\n")
        ok, details = SmokeTest._check_cmdline(text)
        self.assertTrue(ok, details)

    def test_cmdline_missing_rw(self):
        text = "usrhash=" + "0" * 64 + "\nroot=gpt-auto\nmount.usrflags=ro\n"
        ok, details = SmokeTest._check_cmdline(text)
        self.assertFalse(ok, details)

    def test_cmdline_conflicting_ro(self):
        text = "rw\nro\nroot=gpt-auto\nmount.usrflags=ro\n"
        ok, details = SmokeTest._check_cmdline(text)
        self.assertFalse(ok, details)

    def test_early_rw_good(self):
        text = ("[    3.493836] systemd[1]: Mounted Root Partition.\n"
                "[    3.770077] systemd[1]: Reached target Switch Root.\n"
                "[    5.581454] systemd[1]: Applying preset policy.\n"
                "[    5.582191] systemd[1]: Populated /etc with preset unit settings.\n"
                "[    5.583386] systemd[1]: Starting Remount Root and Kernel File Systems...\n")
        ok, details = SmokeTest._early_rw_order(text)
        self.assertTrue(ok, details)

    def test_early_rw_missing(self):
        ok, details = SmokeTest._early_rw_order("[    3.0] systemd[1]: Mounted Root Partition.\n")
        self.assertFalse(ok, details)

    def test_early_rw_wrong_order(self):
        text = ("[    5.0] systemd[1]: Starting Remount Root and Kernel File Systems...\n"
                "[    3.4] systemd[1]: Mounted Root Partition.\n"
                "[    3.7] systemd[1]: Reached target Switch Root.\n"
                "[    5.1] systemd[1]: Applying preset policy.\n"
                "[    5.2] systemd[1]: Populated /etc with preset unit settings.\n")
        ok, details = SmokeTest._early_rw_order(text)
        self.assertFalse(ok, details)

    def test_early_rw_read_only_error(self):
        text = ("[    3.493836] systemd[1]: Mounted Root Partition.\n"
                "[    3.770077] systemd[1]: Reached target Switch Root.\n"
                "[    5.581454] systemd[1]: Applying preset policy.\n"
                "[    5.582191] systemd[1]: Populated /etc with preset unit settings.\n"
                "[    5.583386] systemd[1]: Starting Remount Root and Kernel File Systems...\n"
                "[    5.6] systemd[1]: System cannot boot: Missing /etc/machine-id and /etc/ is read-only.\n")
        ok, details = SmokeTest._early_rw_order(text)
        self.assertFalse(ok, details)


class StubVM:
    def __init__(self, responses):
        self.responses = responses

    def command(self, command, timeout):
        for key, value in self.responses:
            if key in command:
                return 0, value
        return 0, "OK"


class PersistenceParsingTests(unittest.TestCase):
    def make_smoke(self, responses):
        args = SimpleNamespace(
            results_dir=Path(tempfile.mkdtemp(prefix="ladentra-persist-unit-")),
            run_id="unit", mode="b", force=True, command_timeout=3,
            root_password_hash_file=None, persistence_create=None,
            persistence_check=None, expected_root_hash_sha256=None,
        )
        st = SmokeTest(args)
        st.vm = StubVM(responses)
        return st

    def test_marker_state_good(self):
        content = "TOKEN_ETC\n"
        sha = "a" * 64
        st = self.make_smoke([("printf 'HASH='",
                               f"HASH={sha}\nMODE=644 0 0\nCONTENT={content}END\n")])
        state = st._marker_state("/etc/ladentra-persistence-test")
        self.assertEqual(state, {"sha256": sha, "mode": "644", "uid": "0",
                                 "gid": "0", "content": content})

    def test_marker_state_missing(self):
        st = self.make_smoke([("printf 'HASH='", "MISSING\n")])
        with self.assertRaises(SmokeError):
            st._marker_state("/etc/ladentra-persistence-test")

    def test_login_defs_good_and_bad(self):
        state = {"login_defs_sha256": "a" * 64, "login_defs_comment": "# COMMENT"}
        good = self.make_smoke([("sha256sum /etc/login.defs", "a" * 64 + "\n# COMMENT\n")])
        self.assertTrue(good._check_login_defs(state))
        self.assertEqual(good.checks[-1].status, PASS)
        bad = self.make_smoke([("sha256sum /etc/login.defs", "b" * 64 + "\n# COMMENT\n")])
        self.assertFalse(bad._check_login_defs(state))
        self.assertEqual(bad.checks[-1].status, FAIL)

    def test_accounts_good_and_bad(self):
        accounts = "root:x:0:0:root:/root:/bin/bash\nroot:x:0:"
        state = {
            "accounts": accounts,
            "passwd_sha256": "a" * 64,
            "group_sha256": "b" * 64,
            "counts": {"passwd": 18, "group": 50, "rootp": 1, "rootg": 1},
        }
        responses = [
            ("getent passwd root bin", accounts),
            ("sha256sum /etc/passwd", "a" * 64),
            ("sha256sum /etc/group", "b" * 64),
            ("printf 'PASSWD='", "PASSWD=18\nGROUP=50\nROOTP=1\nROOTG=1\n"),
        ]
        good = self.make_smoke(responses)
        self.assertTrue(good._check_accounts(state))
        self.assertEqual(good.checks[-1].status, PASS)
        bad = self.make_smoke(responses[:-1] + [
            ("printf 'PASSWD='", "PASSWD=19\nGROUP=50\nROOTP=1\nROOTG=1\n")])
        self.assertFalse(bad._check_accounts(state))
        self.assertEqual(bad.checks[-1].status, FAIL)

    def test_interrupt_marker_good(self):
        result = classify_serial(
            "Starting Switch Root...\nStarting Create System Users...\n",
            r"Starting Create System Users\.\.\.", r"Starting Switch Root\.\.\.")
        self.assertTrue(result["valid"], result)
        self.assertTrue(result["marker_seen"])
        self.assertFalse(result["too_late"])

    def test_interrupt_marker_missing(self):
        result = classify_serial(
            "Starting Switch Root...\n",
            r"Starting Create System Users\.\.\.", r"Starting Switch Root\.\.\.")
        self.assertFalse(result["valid"], result)
        self.assertFalse(result["marker_seen"])

    def test_interrupt_too_late(self):
        result = classify_serial(
            "Starting Switch Root...\nStarting Create System Users...\nlogin:",
            r"Starting Create System Users\.\.\.", r"Starting Switch Root\.\.\.")
        self.assertFalse(result["valid"], result)
        self.assertTrue(result["too_late"])

    def test_interrupt_ordinary_guest_shutdown_is_invalid(self):
        result = classify_events([
            {"event": "STOP"},
            {"event": "SHUTDOWN", "data": {"guest": True, "reason": "guest-shutdown"}},
        ])
        self.assertFalse(result["valid"], result)
        self.assertTrue(result["guest_shutdown"])

    def test_interrupt_host_quit_is_not_guest_shutdown(self):
        result = classify_events([
            {"event": "STOP"},
            {"event": "SHUTDOWN", "data": {"guest": False, "reason": "host-qmp-quit"}},
        ])
        self.assertTrue(result["valid"], result)
        self.assertFalse(result["guest_shutdown"])
        self.assertTrue(result["host_quit"])

    def test_interrupt_wrong_overlay_backing(self):
        info = "backing file: /home/vladislav/Ladentra/build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw\n"
        self.assertTrue(backing_matches(info, Path(
            "/home/vladislav/Ladentra/build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw")))
        self.assertFalse(backing_matches(info, Path(
            "/home/vladislav/Ladentra/build/l0/o-d-b/ladentra-l0-o-d.raw")))

    def test_interrupt_valid_combination(self):
        serial = "Starting Switch Root...\nStarting Create System Users...\n"
        events = [
            {"event": "STOP"},
            {"event": "SHUTDOWN", "data": {"guest": False, "reason": "host-qmp-quit"}},
        ]
        info = "backing file: /home/vladislav/Ladentra/build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw\n"
        result = classify_interrupt(
            events, serial, r"Starting Create System Users\.\.\.",
            r"Starting Switch Root\.\.\.",
            Path("/home/vladislav/Ladentra/build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw"),
            info,
        )
        self.assertTrue(result["valid"], result)

    def test_journal_dir_prefers_persisted_machine_id(self):
        stale = "a" * 32
        current = "b" * 32
        self.assertEqual(
            SmokeTest._select_journal_id([stale, current], current), current)

    def test_journal_dir_falls_back_to_first(self):
        stale = "a" * 32
        self.assertEqual(SmokeTest._select_journal_id([stale], "b" * 32), stale)
        self.assertIsNone(SmokeTest._select_journal_id([], "b" * 32))

    def test_journal_boot_id_expected(self):
        a, b = "a" * 32, "b" * 32
        self.assertEqual(SmokeTest._select_boot_id([a, b], b), b)

    def test_journal_boot_id_mismatch(self):
        with self.assertRaises(SmokeError):
            SmokeTest._select_boot_id(["a" * 32], "b" * 32)

    def test_journal_boot_id_missing(self):
        with self.assertRaises(SmokeError):
            SmokeTest._select_boot_id([], None)

    @staticmethod
    def negative_base():
        summary = {
            "checks": [
                {"name": "runtime.failed", "status": FAIL, "detail": "rc=0; failed_units=1"},
                {"name": "offline.machine-id", "status": PASS, "detail": "valid"},
                {"name": "firstboot.machine-id", "status": FAIL, "detail": "live=False; commit=False; offline=True"},
            ],
            "evidence": {
                "failed": "● ladentra-boot-health.service loaded failed failed Ladentra Boot Health Check",
            },
            "results_dir": "/tmp/negative",
        }
        journal = (
            "ladentra-boot-health: FAIL: getty@tty1.service is not active\n"
            "Dependency failed for Boot Completion Check\n"
            "Dependency failed for Mark the Current Boot Loader Entry as Good\n"
            "systemd-bless-boot.service: Job systemd-bless-boot.service/start failed with result 'dependency'\n"
        )
        analysis = {
            "counter_after": "ladentra-7.3.7-arch1-1+2-1.efi",
            "uncounted_uki_present": False,
            "serial_console_available": True,
            "qmp_guest_shutdown": "guest=True",
            "qemu_exit": "exit=0",
            "bless_marked_good": False,
        }
        return summary, journal, analysis

    def test_negative_expected_health_failure_passes(self):
        summary, journal, analysis = self.negative_base()
        out = classify_negative(summary, journal, analysis)
        self.assertEqual(out["verdict"], PASS)
        checks = {c["name"]: c["status"] for c in out["checks"]}
        self.assertEqual(checks["firstboot.machine-id"], "N/A")
        self.assertEqual(checks["negative.expected-health-failure"], PASS)
        self.assertEqual(out["unexpected_failures"], [])

    def test_negative_unexpected_failure_fails(self):
        summary, journal, analysis = self.negative_base()
        summary["checks"].append({"name": "runtime.dbus", "status": FAIL, "detail": "down"})
        out = classify_negative(summary, journal, analysis)
        self.assertEqual(out["verdict"], FAIL)
        self.assertIn("runtime.dbus", out["unexpected_failures"])

    def test_negative_missing_mandatory_evidence_fails(self):
        summary, _, analysis = self.negative_base()
        out = classify_negative(summary, "", analysis)
        self.assertEqual(out["verdict"], FAIL)
        self.assertTrue(out["missing_mandatory_evidence"])

    def test_negative_real_firstboot_failure_is_not_na(self):
        summary, journal, analysis = self.negative_base()
        summary["checks"].append({"name": "runtime.machine-id", "status": PASS, "detail": "valid"})
        out = classify_negative(summary, journal, analysis)
        self.assertEqual(out["verdict"], FAIL)
        self.assertIn("firstboot.machine-id", out["unexpected_failures"])

    def test_negative_unexpected_failed_unit_fails(self):
        summary, journal, analysis = self.negative_base()
        summary["evidence"]["failed"] += "\n● dbus-broker.service loaded failed failed D-Bus"
        out = classify_negative(summary, journal, analysis)
        self.assertEqual(out["verdict"], FAIL)
        self.assertIn("only_expected_failed_unit", out["missing_mandatory_evidence"])

    def test_recovery_counts_good_and_bad(self):
        ok, details = SmokeTest._check_recovery_counts(
            "PASSWD=18\nGROUP=50\nROOTP=1\nROOTG=1\n")
        self.assertTrue(ok, details)
        for text in ("PASSWD=17\nGROUP=50\nROOTP=1\nROOTG=1\n",
                     "PASSWD=18\nGROUP=50\nROOTP=2\nROOTG=1\n",
                     "PASSWD=18\nGROUP=50\nROOTP=1\nROOTG=0\n"):
            ok, details = SmokeTest._check_recovery_counts(text)
            self.assertFalse(ok, (text, details))

    def test_markers_compare(self):
        expected = {"sha256": "a" * 64, "mode": "644", "uid": "0", "gid": "0",
                    "content": "TOKEN_ETC\n"}
        state = {"markers": {"/etc/ladentra-persistence-test": expected}}
        good = self.make_smoke([("printf 'HASH='",
                                 f"HASH={expected['sha256']}\nMODE=644 0 0\n"
                                 f"CONTENT={expected['content']}END\n")])
        self.assertTrue(good._check_markers(state))
        bad = self.make_smoke([("printf 'HASH='",
                                f"HASH={'b' * 64}\nMODE=644 0 0\n"
                                f"CONTENT={expected['content']}END\n")])
        self.assertFalse(bad._check_markers(state))


class SmokeCliTests(unittest.TestCase):
    def run_cli(self, mode="a", scenario="good", journal="good", boot_timeout=4,
                shutdown_timeout=3, extra=None, env_extra=None):
        tmp = tempfile.TemporaryDirectory(prefix="ladentra-smoke-test-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        image = base / "image.raw"
        with image.open("wb") as f:
            f.truncate(64 * 1024 * 1024)
        results = base / "results"
        password = base / "password"
        password.write_text("test-password-not-real\n")
        state = base / "fake"
        env = os.environ.copy()
        env["FAKE_QEMU_SCENARIO"] = scenario
        env["FAKE_QEMU_STATE"] = str(state)
        env["FAKE_JOURNAL_SCENARIO"] = journal
        env["LADENTRA_SMOKE_JOURNAL_EXTRACTOR"] = str(FAKE_JOURNAL)
        if env_extra:
            env.update(env_extra)
        cmd = [
            sys.executable, str(SMOKE),
            "--image", str(image), "--mode", mode,
            "--results-dir", str(results), "--run-id", "run",
            "--qemu-binary", str(FAKE_QEMU),
            "--boot-timeout", str(boot_timeout),
            "--shutdown-timeout", str(shutdown_timeout),
            "--command-timeout", "3",
            "--ovmf-code", str(OVMF_CODE),
            "--ovmf-vars", str(OVMF_VARS),
            "--force",
        ]
        if mode == "b":
            cmd += ["--password-file", str(password)]
        if extra:
            cmd += extra
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
        summary_path = results / "run" / "summary.json"
        summary = json.loads(summary_path.read_text()) if summary_path.exists() else None
        return proc, summary, results / "run", base, password, state

    def assert_verdict(self, summary, verdict):
        self.assertIsNotNone(summary)
        self.assertEqual(summary["verdict"], verdict, summary.get("reasons"))
        statuses = {c["name"]: c["status"] for c in summary["checks"]}
        return statuses

    def test_mode_a_reuses_overlay_and_vars(self):
        tmp = tempfile.TemporaryDirectory(prefix="ladentra-reuse-test-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        image = base / "image.raw"
        image.write_bytes(b"\0" * (1024 * 1024))
        overlay = base / "disk.qcow2"
        overlay.write_bytes(b"fake persistent overlay")
        vars_path = base / "OVMF_VARS.fd"
        shutil.copyfile(OVMF_VARS, vars_path)
        results = base / "results"
        env = os.environ.copy()
        env["FAKE_QEMU_SCENARIO"] = "good"
        env["FAKE_JOURNAL_SCENARIO"] = "good"
        env["LADENTRA_SMOKE_JOURNAL_EXTRACTOR"] = str(FAKE_JOURNAL)
        cmd = [
            sys.executable, str(SMOKE), "--image", str(image), "--mode", "a",
            "--results-dir", str(results), "--run-id", "reuse",
            "--qemu-binary", str(FAKE_QEMU),
            "--boot-timeout", "4", "--shutdown-timeout", "3",
            "--command-timeout", "3",
            "--overlay", str(overlay), "--ovmf-vars-state", str(vars_path),
            "--force",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        summary = json.loads((results / "reuse" / "summary.json").read_text())
        self.assertEqual(summary["verdict"], "PASS")
        self.assertEqual(summary["overlay"], str(overlay))
        self.assertEqual(summary["ovmf_vars"], str(vars_path))

    def test_mode_a_good(self):
        proc, summary, run, base, _, _ = self.run_cli("a")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        statuses = self.assert_verdict(summary, "PASS")
        self.assertEqual(statuses["boot.login"], "PASS")
        self.assertEqual(statuses["shutdown.qmp"], "PASS")
        self.assertEqual(statuses["shutdown.qemu-exit"], "PASS")
        self.assertTrue((run / "journal.txt").exists())
        self.assertTrue((run / "serial.log").exists())

    def test_mode_b_good(self):
        proc, summary, run, base, password, _ = self.run_cli("b")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        statuses = self.assert_verdict(summary, "PASS")
        for name in ("runtime.os-release", "runtime.pid1", "runtime.bootloader",
                     "runtime.root-fs", "runtime.usr-fs", "runtime.usr-write",
                     "runtime.merged-usr", "runtime.boot-uki",
                     "runtime.journal-marker", "runtime.var-file",
                     "runtime.versions", "runtime.readline-symbol",
                     "shutdown.time", "journal.session"):
            self.assertEqual(statuses.get(name), "PASS", name)
        for name in ("serial.log", "journal.txt", "summary.json", "qmp-events.json"):
            text = (run / name).read_text(errors="replace")
            self.assertNotIn("test-password-not-real", text)

    FAKE_USRHASH = "0123456789abcdef" * 4

    def test_verity_good(self):
        proc, summary, *_ = self.run_cli(
            "b", scenario="verity_good",
            extra=["--expect-verity", "--expected-usrhash", self.FAKE_USRHASH])
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        statuses = self.assert_verdict(summary, "PASS")
        self.assertEqual(statuses["runtime.usr-fs"], "PASS")
        self.assertEqual(statuses["runtime.usr-verity"], "PASS")

    def test_erofs_without_verity_is_fail(self):
        proc, summary, *_ = self.run_cli(
            "b", scenario="verity_missing",
            extra=["--expect-verity", "--expected-usrhash", self.FAKE_USRHASH])
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["runtime.usr-fs"], "FAIL")
        self.assertEqual(statuses["runtime.usr-verity"], "FAIL")

    def test_mismatched_usrhash_is_fail(self):
        proc, summary, *_ = self.run_cli(
            "b", scenario="verity_mismatch",
            extra=["--expect-verity", "--expected-usrhash", self.FAKE_USRHASH])
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["runtime.usr-verity"], "FAIL")

    def test_missing_usrhash_is_fail(self):
        proc, summary, *_ = self.run_cli(
            "b", scenario="verity_missing",
            extra=["--expect-verity", "--expected-usrhash", self.FAKE_USRHASH])
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["runtime.usr-verity"], "FAIL")

    def test_wrong_usr_filesystem_is_fail(self):
        proc, summary, *_ = self.run_cli("b", scenario="usr_wrong_fs")
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["runtime.usr-fs"], "FAIL")

    def test_writable_usr_is_fail(self):
        proc, summary, *_ = self.run_cli("b", scenario="usr_writable")
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["runtime.usr-fs"], "FAIL")
        self.assertEqual(statuses["runtime.usr-write"], "FAIL")

    def test_missing_current_uki_is_fail(self):
        proc, summary, *_ = self.run_cli("b", scenario="boot_uki_missing")
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["runtime.boot-uki"], "FAIL")

    def test_broken_merged_usr_is_fail(self):
        proc, summary, *_ = self.run_cli("b", scenario="merged_usr_bad")
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["runtime.merged-usr"], "FAIL")

    def test_mode_b_external_root_credential_fw_cfg(self):
        with tempfile.NamedTemporaryFile("w", prefix="ladentra-hash-", delete=False) as f:
            f.write("$6$test$fake-hash\n")
            hash_path = Path(f.name)
        self.addCleanup(hash_path.unlink, missing_ok=True)
        proc, summary, *_ = self.run_cli(
            "b", extra=["--root-password-hash-file", str(hash_path)])
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assert_verdict(summary, "PASS")

    def test_mode_c_negative_good(self):
        proc, summary, run, base, _, _ = self.run_cli("c")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        statuses = self.assert_verdict(summary, "PASS")
        for name in ("auth.rejected-wrong", "auth.rejected-empty", "auth.no-shell",
                     "shutdown.time", "journal.auth-failure"):
            self.assertEqual(statuses.get(name), "PASS", name)
        serial = (run / "serial.log").read_text(errors="replace")
        self.assertNotIn("[root@", serial)

    def test_auth_failure(self):
        proc, summary, *_ = self.run_cli("b", scenario="auth_fail")
        self.assertNotEqual(proc.returncode, 0)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["harness"], "FAIL")

    def test_boot_timeout(self):
        proc, summary, *_ = self.run_cli("a", scenario="boot_timeout", boot_timeout=1)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_verdict(summary, "FAIL")

    def test_serial_loss(self):
        proc, summary, *_ = self.run_cli("a", scenario="serial_loss")
        self.assertNotEqual(proc.returncode, 0)
        self.assert_verdict(summary, "FAIL")

    def test_shutdown_hang_and_cleanup(self):
        proc, summary, run, base, _, state = self.run_cli("a", scenario="shutdown_hang", shutdown_timeout=1)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_verdict(summary, "FAIL")
        pidfile = Path(str(state) + ".pid")
        if pidfile.exists():
            pid = int(pidfile.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_no_qmp_is_unknown(self):
        proc, summary, *_ = self.run_cli("a", scenario="no_qmp")
        self.assertEqual(proc.returncode, 3)
        self.assert_verdict(summary, "UNKNOWN")

    def test_qmp_guest_false_is_fail(self):
        proc, summary, *_ = self.run_cli("a", scenario="qmp_guest_false")
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["shutdown.qmp"], "FAIL")

    def test_qemu_exit_nonzero(self):
        proc, summary, *_ = self.run_cli("a", scenario="qemu_exit_nonzero")
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["shutdown.qemu-exit"], "FAIL")

    def test_missing_journal_is_unknown(self):
        proc, summary, *_ = self.run_cli("a", journal="empty")
        self.assertEqual(proc.returncode, 3)
        self.assert_verdict(summary, "UNKNOWN")

    def test_stop_timeout_only_in_journal(self):
        proc, summary, *_ = self.run_cli("a", journal="stop_timeout")
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["journal.stop"], "FAIL")

    def test_truncated_journal_is_unknown(self):
        proc, summary, *_ = self.run_cli("a", journal="truncated")
        self.assertEqual(proc.returncode, 3)
        self.assert_verdict(summary, "UNKNOWN")

    def test_nonzero_command_and_bad_output(self):
        proc, summary, *_ = self.run_cli("b", scenario="nonzero")
        self.assertEqual(proc.returncode, 1)
        self.assert_verdict(summary, "FAIL")
        proc, summary, *_ = self.run_cli("b", scenario="bad_output")
        self.assertEqual(proc.returncode, 1)
        self.assert_verdict(summary, "FAIL")

    def test_fragmented_serial(self):
        proc, summary, *_ = self.run_cli("a", scenario="fragment")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assert_verdict(summary, "PASS")

    def test_sparse_serial_uses_guest_journal(self):
        proc, summary, *_ = self.run_cli("a", scenario="sparse_serial")
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        statuses = self.assert_verdict(summary, "PASS")
        self.assertEqual(statuses["journal.multi-user"], "PASS")
        self.assertEqual(statuses["journal.getty-start"], "PASS")

    def test_other_boot_journal_is_not_pass(self):
        proc, summary, *_ = self.run_cli(
            "b", env_extra={"FAKE_JOURNAL_BOOT_ID": "ffffffffffffffffffffffffffffffff"})
        self.assertEqual(proc.returncode, 1)
        statuses = self.assert_verdict(summary, "FAIL")
        self.assertEqual(statuses["journal.boot-id"], "FAIL")


if __name__ == "__main__":
    unittest.main(verbosity=2)
