#!/usr/bin/env python3
"""Ladentra OS smoke test.

Boots the accepted disk image under QEMU/KVM, optionally authenticates and
checks the runtime, performs a guest shutdown, and verifies the guest journal.

The tool is intentionally self-contained (Python standard library) and uses the
host utilities qemu-img, sfdisk, debugfs and journalctl only for the real
journal extraction path.  A private password file is read but never written to
the results, serial log or command line.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

DEFAULT_OVMF_CODE = "/usr/share/edk2/x64/OVMF_CODE.4m.fd"
DEFAULT_OVMF_VARS = "/usr/share/edk2/x64/OVMF_VARS.4m.fd"
DEFAULT_QEMU = os.environ.get("LADENTRA_SMOKE_QEMU", "qemu-system-x86_64")
DEFAULT_QEMU_IMG = os.environ.get("LADENTRA_SMOKE_QEMU_IMG", "qemu-img")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Check:
    def __init__(self, name: str, status: str, detail: str = ""):
        self.name = name
        self.status = status
        self.detail = detail

    def as_dict(self):
        return {"name": self.name, "status": self.status, "detail": self.detail}


class SmokeError(RuntimeError):
    pass


class TextStream:
    """Incremental ANSI/OSC stripper with a bounded visible tail."""

    def __init__(self, keep: int = 1_000_000):
        self.state = "normal"
        self.visible = ""
        self.keep = keep

    def feed(self, data: bytes) -> str:
        out = []
        for b in data:
            c = chr(b)
            if self.state == "normal":
                if b == 0x1B:
                    self.state = "esc"
                elif b == 0x0D:
                    out.append("\n")
                else:
                    out.append(c)
            elif self.state == "esc":
                if c == "[":
                    self.state = "csi"
                elif c == "]":
                    self.state = "osc"
                elif c == "P":
                    self.state = "dcs"
                elif c in "()":
                    self.state = "charset"
                else:
                    self.state = "normal"
            elif self.state == "csi":
                if 0x40 <= b <= 0x7E:
                    self.state = "normal"
            elif self.state == "osc":
                if b == 0x07:
                    self.state = "normal"
                elif b == 0x1B:
                    self.state = "osc_esc"
            elif self.state == "osc_esc":
                self.state = "normal" if c == "\\" else "osc"
            elif self.state == "dcs":
                if b == 0x1B:
                    self.state = "dcs_esc"
            elif self.state == "dcs_esc":
                self.state = "normal" if c == "\\" else "dcs"
            elif self.state == "charset":
                self.state = "normal"
        text = "".join(out)
        self.visible += text
        if len(self.visible) > self.keep:
            self.visible = self.visible[-self.keep // 2:]
        return text


class QMP:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buf = b""
        self.events = []
        self.responses = {}

    def send(self, payload: dict):
        self.sock.sendall((json.dumps(payload) + "\r\n").encode())

    def feed(self):
        try:
            data = self.sock.recv(65536)
        except BlockingIOError:
            return
        if not data:
            self.closed = True
            return
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if "event" in msg:
                self.events.append(msg)
            elif "return" in msg and "id" in msg:
                self.responses[msg["id"]] = msg["return"]


class VM:
    def __init__(self, args, run_dir: Path, mode: str):
        self.args = args
        self.run_dir = run_dir
        self.mode = mode
        self.overlay = args.overlay or (run_dir / "disk.qcow2")
        self.vars = args.ovmf_vars_state or (run_dir / "OVMF_VARS.fd")
        self.serial_path = run_dir / "serial.sock"
        self.qmp_path = run_dir / "qmp.sock"
        self.qemu_log_path = run_dir / "qemu.log"
        self.serial_log_path = run_dir / "serial.log"
        self.qmp_log_path = run_dir / "qmp-events.json"
        self.stream = TextStream()
        self.serial = None
        self.qmp = None
        self.proc = None
        self.serial_closed = False
        self.qmp_closed = False
        self.qemu_exit = None
        self.started_at = None
        self.qemu_log = None

    def prepare(self):
        for p in (self.serial_path, self.qmp_path):
            p.unlink(missing_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        if self.args.overlay:
            if not self.overlay.is_file():
                raise SmokeError(f"persistent overlay not found: {self.overlay}")
        else:
            self.overlay.unlink(missing_ok=True)
            self._run([self.args.qemu_img, "create", "-f", "qcow2", "-F", "raw",
                       "-b", str(self.args.image.resolve()), str(self.overlay)])
        if self.args.ovmf_vars_state:
            if not self.vars.is_file():
                raise SmokeError(f"persistent OVMF_VARS not found: {self.vars}")
        else:
            self.vars.unlink(missing_ok=True)
            shutil.copyfile(self.args.ovmf_vars, self.vars)

    def _run(self, cmd):
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise SmokeError(f"command failed ({cmd[0]}): {result.stderr.strip() or result.stdout.strip()}")

    def start(self):
        self.started_at = time.monotonic()
        cmd = [
            self.args.qemu_binary, "-name", f"ladentra-smoke-{self.mode}",
            "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={self.args.ovmf_code}",
            "-drive", f"if=pflash,format=raw,file={self.vars}",
            "-drive", f"file={self.overlay},if=virtio,format=qcow2",
            "-nic", "none", "-display", "none",
            "-chardev", f"socket,id=smoke-serial,path={self.serial_path},server=on,wait=off",
            "-serial", "chardev:smoke-serial",
            "-qmp", f"unix:{self.qmp_path},server=on,wait=off",
        ]
        if self.args.root_password_hash_file:
            cmd += [
                "-fw_cfg",
                "name=opt/io.systemd.credentials/passwd.hashed-password.root,"
                f"file={self.args.root_password_hash_file}",
            ]
        self.qemu_log = self.qemu_log_path.open("wb")
        self.proc = subprocess.Popen(cmd, stdout=self.qemu_log, stderr=subprocess.STDOUT)
        self.serial = self._connect(self.serial_path)
        self.qmp_sock = self._connect(self.qmp_path)
        self.qmp = QMP(self.qmp_sock)
        self.qmp.send({"execute": "qmp_capabilities", "id": "caps"})

    def _connect(self, path: Path, timeout: float = 20.0):
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(str(path))
                s.setblocking(False)
                return s
            except (FileNotFoundError, ConnectionRefusedError) as exc:
                last = exc
                s.close()
                if self.proc and self.proc.poll() is not None:
                    raise SmokeError(f"QEMU exited before {path.name}: {self.proc.returncode}")
                time.sleep(0.05)
        raise SmokeError(f"cannot connect {path.name}: {last}")

    def elapsed(self):
        return time.monotonic() - self.started_at if self.started_at else 0.0

    def pump(self, timeout: float = 0.05):
        socks = []
        if self.serial and not self.serial_closed:
            socks.append(self.serial)
        if self.qmp_sock and not self.qmp_closed:
            socks.append(self.qmp_sock)
        if not socks:
            time.sleep(timeout)
            return
        try:
            ready, _, _ = select.select(socks, [], [], timeout)
        except (OSError, ValueError):
            ready = []
        for s in ready:
            try:
                if s is self.serial:
                    data = s.recv(65536)
                    if not data:
                        self.serial_closed = True
                    else:
                        self.stream.feed(data)
                elif s is self.qmp_sock:
                    try:
                        self.qmp.feed()
                    except SmokeError:
                        self.qmp_closed = True
            except (BlockingIOError, OSError):
                if s is self.serial:
                    self.serial_closed = True
                else:
                    self.qmp_closed = True

    def wait(self, pattern: str, timeout: float, start: int = 0, description: str = ""):
        rx = re.compile(pattern)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if rx.search(self.stream.visible[start:]):
                return True
            if self.serial_closed:
                raise SmokeError(f"serial connection lost while waiting for {description or pattern}")
            self.pump()
        return False

    def send(self, text: str):
        if not self.serial or self.serial_closed:
            raise SmokeError("serial connection unavailable")
        self.serial.sendall(text.encode())

    def wait_exit(self, timeout: float):
        end = time.monotonic() + timeout
        while self.proc.poll() is None and time.monotonic() < end:
            self.pump(0.05)
        return self.proc.poll() is not None

    def login(self, password: str, timeout: float):
        if not self.wait(r"login:\s*$", timeout, description="login prompt"):
            raise SmokeError("login prompt not reached")
        self.send("root\n")
        if not self.wait(r"Password:\s*$", 20, description="password prompt"):
            raise SmokeError("password prompt not reached")
        self.send(password + "\n")
        if not self.wait(r"\[root@[^\n]*#\s*$", timeout, description="root shell prompt"):
            if re.search(r"Login incorrect", self.stream.visible):
                raise SmokeError("authentication failed")
            raise SmokeError("root shell prompt not reached")
        return self.elapsed()

    def login_failure(self, password: str, timeout: float):
        """Attempt a root login that must be rejected; never accepts a shell."""
        if not self.wait(r"login:\s*$", timeout, description="login prompt"):
            raise SmokeError("login prompt not reached")
        self.send("root\n")
        if not self.wait(r"Password:\s*$", 20, description="password prompt"):
            raise SmokeError("password prompt not reached")
        self.send(password + "\n")
        rejected = self.wait(r"Login incorrect|Authentication failure", timeout, description="login rejection")
        if not rejected:
            raise SmokeError("login was not rejected")
        if not self.wait(r"login:\s*$", timeout, description="login prompt after rejection"):
            raise SmokeError("login prompt not restored after rejection")
        if re.search(r"\[root@[^\n]*#\s*$", self.stream.visible):
            raise SmokeError("root shell appeared after rejected login")
        return self.elapsed()

    def command(self, command: str, timeout: float):
        ident = f"{int(time.time()*1000):x}{os.urandom(3).hex()}"
        begin = f"__SMOKE_BEGIN_{ident}__"
        end = f"__SMOKE_END_{ident}__"
        start = len(self.stream.visible)
        wrapped = f"printf '\\n{begin}\\n'; {{ {command}; }}; printf '\\n{end} rc=%s\\n' \"$?\"\n"
        self.send(wrapped)
        end_rx = re.compile(rf"(?m)^{re.escape(end)} rc=(\d+)$")
        begin_rx = re.compile(rf"(?m)^{re.escape(begin)}$")
        end_time = time.monotonic() + timeout
        parsed = None
        while time.monotonic() < end_time:
            text = self.stream.visible[start:]
            bm = begin_rx.search(text)
            if bm:
                em = end_rx.search(text, bm.end())
                if em:
                    parsed = (text[bm.end():em.start()], int(em.group(1)), em.end())
                    break
            if self.serial_closed:
                raise SmokeError("serial connection lost during command")
            self.pump()
        if parsed is None:
            raise SmokeError("command marker timeout")
        output, rc, end_pos = parsed
        if not self.wait(r"\[root@[^\n]*#\s*$", timeout, start + end_pos, description="shell prompt after command"):
            raise SmokeError("shell prompt not restored after command")
        return rc, output

    def shutdown_and_wait(self, method: str, timeout: float):
        start = time.monotonic()
        if method == "qmp":
            self.qmp.send({"execute": "system_powerdown", "id": "powerdown"})
        elif method in ("poweroff", "systemctl poweroff"):
            self.send(method + "\n")
        else:
            raise SmokeError(f"unknown shutdown method {method}")
        if not self.wait_exit(timeout):
            raise SmokeError(f"QEMU did not exit within {timeout}s")
        self.qemu_exit = self.proc.returncode
        return time.monotonic() - start

    def shutdown_event(self):
        if not self.qmp:
            return None
        for event in self.qmp.events:
            if event.get("event") == "SHUTDOWN":
                return event
        return None

    def save_logs(self, password: str | None):
        raw = self.stream.visible
        if password:
            raw = raw.replace(password, "<redacted>")
        # The external hash must never reach saved evidence.
        raw = re.sub(r"\$[0-9a-zA-Z]+\$[^\s:]+", "<redacted-hash>", raw)
        self.serial_log_path.write_text(raw)
        self.qmp_log_path.write_text(json.dumps(self.qmp.events if self.qmp else [], indent=2))

    def close(self):
        for s in (getattr(self, "serial", None), getattr(self, "qmp_sock", None)):
            try:
                if s:
                    s.close()
            except OSError:
                pass
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        if self.qemu_log:
            self.qemu_log.close()
        for p in (self.serial_path, self.qmp_path):
            p.unlink(missing_ok=True)


class SmokeTest:
    def __init__(self, args):
        self.args = args
        self.checks = []
        self.run_dir = args.results_dir / (args.run_id or f"run-{time.strftime('%Y%m%d-%H%M%S')}-{args.mode}")
        if self.run_dir.exists() and any(self.run_dir.iterdir()) and not args.force:
            raise SmokeError(f"results directory is not empty: {self.run_dir} (use --force)")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.password = None
        self.vm = None
        self.journal_text = ""
        self.boot_seconds = None
        self.shutdown_seconds = None
        self.boot_id = None
        self.journal_boot_id = None
        self.evidence = {}
        self.root_hash = None
        self.root_hash_sha256 = None
        self.guest_machine_id = None
        self.offline_root = None
        self.offline_disk = None
        self.offline_tree = None
        self.credential_injected = bool(args.root_password_hash_file)
        self.journal_boot_ids = []
        self.c1_metrics = None
        self.c2_corpus = None

    def add(self, name: str, status: str, detail: str = ""):
        self.checks.append(Check(name, status, detail))
        return status

    def fail(self, name: str, detail: str):
        return self.add(name, FAIL, detail)

    def unknown(self, name: str, detail: str):
        return self.add(name, UNKNOWN, detail)

    def run(self):
        try:
            if not self.args.image.is_file():
                raise SmokeError(f"image not found: {self.args.image}")
            image_hash = sha256_file(self.args.image)
            if self.args.mode == "b":
                if not self.args.password_file:
                    raise SmokeError("--password-file is required for mode b")
                self.password = self.args.password_file.read_text().strip()
                if not self.password:
                    raise SmokeError("password file is empty")
            if self.args.root_password_hash_file:
                raw_hash = self.args.root_password_hash_file.read_text().strip()
                if raw_hash:
                    self.root_hash = raw_hash
                    self.root_hash_sha256 = hashlib.sha256(raw_hash.encode()).hexdigest()
            if self.args.expected_root_hash_sha256:
                self.root_hash_sha256 = self.args.expected_root_hash_sha256.strip().lower()
            self.vm = VM(self.args, self.run_dir, self.args.mode)
            self.vm.prepare()
            self.vm.start()
            self.check_boot()
            if self.args.mode == "a":
                self.run_mode_a()
            elif self.args.mode == "c":
                self.run_mode_c()
            else:
                self.run_mode_b()
            self.check_shutdown()
            if self.args.offline_evidence:
                self.extract_offline_root()
                self.run_offline_checks()
            self.extract_journal()
            self.check_journal()
        except SmokeError as exc:
            if not self.checks:
                self.fail("harness", str(exc))
            else:
                self.fail("harness", str(exc))
        except Exception as exc:
            self.fail("harness", f"unexpected error: {exc}")
        finally:
            if self.vm:
                self.vm.save_logs(self.password)
                self.vm.close()
        return self.finish()

    def check_boot(self):
        start = 0
        milestones = {"multi_user": None, "serial_getty": None, "login": None}
        rx = {
            "multi_user": re.compile(r"Reached target Multi-User System|Reached target multi-user\.target", re.I),
            "serial_getty": re.compile(r"Started Serial Getty on ttyS0|serial-getty@ttyS0", re.I),
            "login": re.compile(r"login:\s*$"),
        }
        end = time.monotonic() + self.args.boot_timeout
        while time.monotonic() < end:
            text = self.vm.stream.visible[start:]
            for key, pattern in rx.items():
                if milestones[key] is None and pattern.search(text):
                    milestones[key] = self.vm.elapsed()
            if milestones["login"] is not None:
                break
            if self.vm.serial_closed:
                self.fail("boot.serial", "serial connection lost during boot")
                return
            self.vm.pump()
        for key, value in milestones.items():
            if value is not None:
                self.add(f"boot.{key}", PASS, f"{value:.3f}s")
        if milestones["login"] is None:
            self.fail("boot.login", "login prompt not reached within boot timeout")
            return
        self.boot_seconds = self.vm.elapsed()

    def run_mode_a(self):
        self.vm.shutdown_and_wait("qmp", self.args.shutdown_timeout)
        self.shutdown_seconds = self.vm.elapsed() - (self.boot_seconds or 0)

    def redact(self, text: str) -> str:
        if self.password:
            text = text.replace(self.password, "<redacted>")
        if self.root_hash:
            text = text.replace(self.root_hash, "<redacted-hash>")
        text = re.sub(r"\$[0-9a-zA-Z]+\$[^\s:]+", "<redacted-hash>", text)
        return text

    def run_mode_c(self):
        """Negative runtime: no external credential, root must stay locked."""
        try:
            self.vm.login_failure("ladentra-not-the-password", self.args.boot_timeout)
            self.add("auth.rejected-wrong", PASS, "wrong password rejected")
        except SmokeError as exc:
            self.fail("auth.rejected-wrong", str(exc))
        try:
            self.vm.login_failure("", self.args.boot_timeout)
            self.add("auth.rejected-empty", PASS, "empty password rejected")
        except SmokeError as exc:
            self.fail("auth.rejected-empty", str(exc))
        if re.search(r"\[root@[^\n]*#\s*$", self.vm.stream.visible):
            self.fail("auth.no-shell", "root shell appeared without credential")
        else:
            self.add("auth.no-shell", PASS, "no root shell without credential")
        self.vm.shutdown_and_wait("qmp", self.args.shutdown_timeout)
        self.shutdown_seconds = self.vm.elapsed() - (self.boot_seconds or 0)

    def run_mode_b(self):
        if self.password is None:
            raise SmokeError("password not loaded")
        auth_at = self.vm.login(self.password, self.args.boot_timeout)
        self.add("auth.pam", PASS, f"root shell at {auth_at:.3f}s")
        marker = "LADENTRA_SMOKE_" + os.urandom(8).hex()
        boot_rc, boot_out = self.vm.command("cat /proc/sys/kernel/random/boot_id", self.args.command_timeout)
        m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", boot_out)
        if not m:
            m = re.search(r"([0-9a-f]{32})", boot_out)
        if boot_rc == 0 and m:
            self.boot_id = m.group(1).replace("-", "")
            self.add("boot.id", PASS, self.boot_id)
        else:
            self.unknown("boot.id", f"guest boot id unavailable: rc={boot_rc}")
        commands = [
            ("os-release", "cat /etc/os-release 2>/dev/null || cat /usr/lib/os-release", [("NAME=\"Ladentra OS\"", "Ladentra name"), ("ID=ladentra", "ID=ladentra")]),
            ("kernel", "uname -r", [(r".+", "kernel version")]),
            ("pid1", "cat /proc/1/comm", [("systemd", "systemd PID 1")]),
            ("efi", "test -d /sys/firmware/efi && echo EFI_OK", [("EFI_OK", "EFI firmware")]),
            ("bootloader", "bootctl status --no-pager", [("systemd-boot", "systemd-boot")]),
            ("multi-user", "systemctl is-active multi-user.target", [("active", "active")]),
            ("getty", "systemctl is-active serial-getty@ttyS0.service", [("active", "active")]),
            ("journald", "systemctl is-active systemd-journald.service", [("active", "active")]),
            ("failed", "systemctl --failed --no-legend --no-pager", []),
            ("mounts", "findmnt -rn -o TARGET,FSTYPE,OPTIONS /; findmnt -rn -o TARGET,FSTYPE,OPTIONS /var 2>/dev/null; findmnt -rn -o TARGET,FSTYPE,OPTIONS /usr 2>/dev/null; echo FINDMNT_DONE", [("FINDMNT_DONE", "findmnt completed")]),
            ("root-fs", "findmnt -rn -o TARGET,SOURCE,FSTYPE,OPTIONS /", []),
            ("usr-fs", "findmnt -rn -o TARGET,SOURCE,FSTYPE,OPTIONS /usr", []),
            ("boot-uki", "bootctl status --no-pager", [("Current Entry:.*ladentra-7\\.3\\.7-arch1-1\\.efi", "current UKI entry")]),
            ("merged-usr", "printf 'bin='; readlink /bin; printf 'sbin='; readlink /sbin; printf 'lib='; readlink /lib; printf 'lib64='; readlink /lib64", [("bin=usr/bin", "bin link"), ("sbin=usr/bin", "sbin link"), ("lib=usr/lib", "lib link"), ("lib64=usr/lib64", "lib64 link")]),
            ("usr-write", "if touch /usr/.ladentra-smoke-$$ 2>/dev/null; then echo WRITE_UNEXPECTED; else echo WRITE_REJECTED; fi; test ! -e /usr/.ladentra-smoke-$$ && echo NO_WRITE_LEFTOVER", [("WRITE_REJECTED", "write rejected"), ("NO_WRITE_LEFTOVER", "no leftover")]),
            ("journal-marker", f"m={marker}; logger -t ladentra-smoke \"$m\"; sleep 0.2; journalctl -t ladentra-smoke --no-pager -n 1", [(marker, "unique journal marker")]),
            ("var-file", "f=/var/lib/ladentra-smoke-$$; printf 'LADENTRA_SMOKE_VAR\\n' > \"$f\"; sync; cat \"$f\"; rm -f \"$f\"; test ! -e \"$f\" && echo VARFILE_OK", [("LADENTRA_SMOKE_VAR", "var write/read"), ("VARFILE_OK", "var cleanup")]),
            ("versions", "bash --version | head -1; if command -v pacman >/dev/null 2>&1; then pacman -Q bash readline 2>/dev/null || true; fi; awk -F'\\t' '$1==\"bash\"||$1==\"readline\"{print $1\" \"$2}' /usr/share/ladentra/package-manifest.tsv 2>/dev/null; sha256sum /usr/bin/bash /usr/lib/libreadline.so.8.3", []),
            ("readline-symbol", "grep -aq _rl_pending_eof /usr/lib/libreadline.so.8.3 && echo READLINE_SYMBOL_OK; grep -aq _rl_pending_eof /usr/bin/bash && echo BASH_SYMBOL_OK", [("READLINE_SYMBOL_OK", "readline symbol"), ("BASH_SYMBOL_OK", "bash reference")]),
        ]
        if self.args.expect_verity:
            commands.append(
                ("usr-verity",
                 "tr '\\0' '\\n' </proc/cmdline | grep '^usrhash='; dmsetup table usr; dmsetup status usr",
                 []),
            )
        for name, command, expectations in commands:
            try:
                rc, out = self.vm.command(command, self.args.command_timeout)
            except SmokeError as exc:
                self.fail(f"runtime.{name}", str(exc))
                continue
            self.evidence[name] = self.redact(out)
            ok = rc == 0
            details = [f"rc={rc}"]
            for needle, label in expectations:
                present = bool(re.search(needle, out))
                ok = ok and present
                details.append(f"{label}={present}")
            if name == "failed":
                failed_lines = [l for l in out.splitlines() if l.strip()]
                ok = rc == 0 and not failed_lines
                details.append(f"failed_units={len(failed_lines)}")
            if name == "mounts":
                root_lines = [l for l in out.splitlines() if l.startswith("/ ")]
                ok = ok and any("rw" in l for l in root_lines)
                details.append(f"root_rw={any('rw' in l for l in root_lines)}")
            if name in ("root-fs", "usr-fs"):
                target = "/" if name == "root-fs" else "/usr"
                fields = next(
                    (line.split() for line in out.splitlines()
                     if line.split() and line.split()[0] == target and len(line.split()) >= 4),
                    [],
                )
                if name == "root-fs":
                    ok = rc == 0 and len(fields) >= 4 and fields[2] == self.args.root_fstype and "rw" in fields[3]
                    if self.args.expected_root_option:
                        ok = ok and self.args.expected_root_option in fields[3]
                        details.append(f"expected_option={self.args.expected_root_option in fields[3]}")
                else:
                    ok = (rc == 0 and len(fields) >= 4
                          and fields[1].startswith("/dev/") and fields[1] != "/"
                          and fields[2] == "erofs" and "ro" in fields[3])
                details.append(f"target={fields[0] if fields else 'missing'}; source={fields[1] if len(fields) > 1 else 'missing'}; fstype={fields[2] if len(fields) > 2 else 'missing'}; options={fields[3] if len(fields) > 3 else 'missing'}")
                if name == "usr-fs" and self.args.expect_verity:
                    ok = ok and len(fields) >= 4 and fields[1] == "/dev/mapper/usr"
                    details.append(f"verity_source={fields[1] == '/dev/mapper/usr' if len(fields) > 1 else False}")
            if name == "usr-verity":
                lines = [l.strip() for l in out.splitlines() if l.strip()]
                hash_line = next((l for l in lines if l.startswith("usrhash=")), "")
                actual = hash_line.partition("=")[2].split()[0] if hash_line else ""
                expected = self.args.expected_usrhash or ""
                verity = any(" verity " in f" {l} " for l in lines)
                ok = rc == 0 and bool(actual) and actual == expected and verity
                details.append(f"usrhash={actual or 'missing'}; expected_match={actual == expected}; verity_target={verity}")
            if name == "versions":
                bash_gnu = re.search(r"GNU bash, version ([^\s]+)", out)
                bash_pkg = re.search(r"(?m)^bash\s+(\S+)", out)
                readline_pkg = re.search(r"(?m)^readline\s+(\S+)", out)
                if self.args.expect_bash:
                    ok = ok and bool(bash_pkg and self.args.expect_bash in bash_pkg.group(1))
                details.append(f"bash_gnu={bash_gnu.group(1) if bash_gnu else 'unknown'}")
                details.append(f"bash_pkg={bash_pkg.group(1) if bash_pkg else 'unknown'}")
                if self.args.expect_readline:
                    ok = ok and bool(readline_pkg and self.args.expect_readline in readline_pkg.group(1))
                details.append(f"readline={readline_pkg.group(1) if readline_pkg else 'unknown'}")
            self.add(f"runtime.{name}", PASS if ok else FAIL, "; ".join(details))
            if name == "os-release" and not ok:
                self.unknown("runtime.os-release-evidence", "Ladentra identification not fully confirmed")
        if self.args.expect_empty_state:
            self.run_empty_state_checks()
        if self.args.recovery_check:
            self.run_recovery_checks()
        if self.args.persistence_create:
            self.run_persistence_create()
        if self.args.persistence_check:
            self.run_persistence_check()
        if self.args.c2_corpus_mode:
            self.run_c2_corpus(self.args.c2_corpus_mode,
                               self.args.c2_corpus_state,
                               self.args.c2_corpus_output)
        if self.args.c1_metrics_output:
            self.run_c1_metrics(self.args.c1_metrics_output)
        self.vm.shutdown_and_wait(self.args.shutdown_method, self.args.shutdown_timeout)
        self.shutdown_seconds = self.vm.elapsed() - (self.boot_seconds or 0)

    def run_c2_corpus(self, mode: str, state_path: Path | None, output: Path | None):
        comp = "/var/lib/ladentra/c2-compressible.bin"
        incomp = "/home/c2-incompressible.bin"
        small = "/home/c2-boot2-small.bin"

        def cmd(command, timeout=60):
            return self.vm.command(command, timeout)

        def dfdu():
            rc, out = cmd("df -B1 /; du -sbx /; stat -f -c '%T %s %b %f %a %c' /", timeout=60)
            return out.strip()

        def diskstats():
            rc, out = cmd("d=$(findmnt -no SOURCE /); "
                          "b=$(basename $d | sed 's/[0-9]*$//'); "
                          "awk -v d=$b '$3==d{print $4,$6,$8,$10}' /proc/diskstats", timeout=20)
            return out.strip()

        def snapshot():
            return dfdu() + "\nDISK " + diskstats()

        def filedata(path):
            rc, out = cmd("sha256sum " + path + " 2>/dev/null; stat -c %s " + path + " 2>/dev/null; "
                          "du -B1 " + path + " 2>/dev/null; filefrag -v " + path + " 2>/dev/null | head -20", timeout=30)
            return out.strip()

        def hashsize(path):
            rc, out = cmd("sha256sum " + path + " 2>/dev/null; stat -c %s " + path + " 2>/dev/null", timeout=30)
            lines = [x.strip() for x in out.splitlines() if x.strip()]
            return (lines[0].split()[0] if lines else "", lines[1] if len(lines) > 1 else "")

        if mode == "create":
            before = snapshot()
            rc, out = cmd("rm -f " + comp + " " + incomp + " " + small +
                          "; mkdir -p /var/lib/ladentra; "
                          "dd if=/dev/zero bs=1M count=16 status=none | tr '\0' 'C' > " + comp + "; "
                          "dd if=/dev/urandom of=" + incomp + " bs=1M count=16 status=none; sync; echo CORPUS_OK",
                          timeout=120)
            after = snapshot()
            csha, csize = hashsize(comp); isha, isize = hashsize(incomp)
            data = {"mode": "create", "comp": comp, "incomp": incomp,
                    "comp_sha": csha, "comp_size": csize,
                    "incomp_sha": isha, "incomp_size": isize,
                    "comp_data": filedata(comp), "incomp_data": filedata(incomp),
                    "before": before, "after": after}
            ok = rc == 0 and "CORPUS_OK" in out
            for p, sha, size in ((comp, csha, csize), (incomp, isha, isize)):
                rc2, out2 = cmd("stat -c %s " + p, timeout=10)
                ok = ok and rc2 == 0 and out2.strip() == size and bool(sha)
            self.add("c2.corpus-create", PASS if ok else FAIL, f"rc={rc}; after={after[:200]}")
        else:
            state = json.loads(Path(state_path).read_text())
            ok = True
            for p, shak, sizek in ((comp, "comp_sha", "comp_size"),
                                   (incomp, "incomp_sha", "incomp_size")):
                sha, size = hashsize(p)
                ok = ok and sha == state.get(shak) and size == state.get(sizek)
            before = snapshot()
            rc, out = cmd("dd if=/dev/zero bs=1M count=1 status=none | tr '\0' 'S' > " + small + "; sync; echo SMALL_OK", timeout=60)
            after = snapshot()
            ssha, ssize = hashsize(small)
            data = {"mode": "check", "before": before, "after": after,
                    "comp_sha": state.get("comp_sha"), "comp_size": state.get("comp_size"),
                    "incomp_sha": state.get("incomp_sha"), "incomp_size": state.get("incomp_size"),
                    "small": small, "small_sha": ssha, "small_size": ssize,
                    "small_data": filedata(small),
                    "comp_data": filedata(comp), "incomp_data": filedata(incomp)}
            ok = ok and rc == 0 and "SMALL_OK" in out
            rc2, out2 = cmd("stat -c %s " + small, timeout=10)
            ok = ok and rc2 == 0 and out2.strip() == str(1048576)
            self.add("c2.corpus-check", PASS if ok else FAIL, f"rc={rc}; after={after[:200]}")
        if state_path:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(data, indent=2) + "\n")
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(data, indent=2) + "\n")
        self.c2_corpus = data

    def run_c1_metrics(self, output: Path):
        def guest(command, timeout=60):
            rc, out = self.vm.command(command, timeout)
            return rc, out
        rc, cpu_out = guest("cat /proc/stat; sleep 5; cat /proc/stat", timeout=30)
        cpu_lines = [l for l in cpu_out.splitlines() if l.startswith("cpu ")]
        rc2, tck_out = guest("getconf CLK_TCK", timeout=10)
        tck = int(tck_out.strip()) if rc2 == 0 and tck_out.strip().isdigit() else 100
        cpu = {}
        if len(cpu_lines) >= 2:
            a = [int(x) for x in cpu_lines[0].split()[1:11]]
            b = [int(x) for x in cpu_lines[1].split()[1:11]]
            d = [y - x for x, y in zip(a, b)]
            total = sum(d)
            busy = total - d[3] - d[4]
            cpu = {"total_ms": total * 1000 / tck, "busy_ms": busy * 1000 / tck,
                   "user_ms": d[0] * 1000 / tck, "system_ms": d[2] * 1000 / tck,
                   "iowait_ms": d[4] * 1000 / tck}
        rc, mem = guest("awk '/^(MemTotal|MemFree|MemAvailable|Buffers|Cached|SwapCached):/{gsub(\" kB\",\"\",$2); sub(\":\",\"\",$1); printf \"%s=%s \",$1,$2}' /proc/meminfo", timeout=20)
        rc, mount = guest("findmnt -rn -o TARGET,SOURCE,FSTYPE,OPTIONS /", timeout=20)
        rc, statf = guest("stat -f -c '%T %s %b %f %a %c' /; df -B1 /; du -sbx / 2>/dev/null | cut -f1", timeout=60)
        rc, btrfs_df = guest("command -v btrfs >/dev/null 2>&1 && btrfs filesystem df / 2>&1 || echo BTRFS_TOOL_ABSENT", timeout=20)
        rc, uptime = guest("cat /proc/uptime; cat /proc/loadavg", timeout=10)
        data = {"cpu": cpu, "meminfo": mem.strip(), "mount": mount.strip(),
                "stat_df_du": statf.strip(), "btrfs_df": btrfs_df.strip(),
                "uptime_loadavg": uptime.strip()}
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(data, indent=2) + "\n")
        self.c1_metrics = data
        self.add("metrics.c1", PASS, str(output))

    def command_check(self, name, command, expectations=(), custom=None):
        try:
            rc, out = self.vm.command(command, self.args.command_timeout)
        except SmokeError as exc:
            self.fail(f"runtime.{name}", str(exc))
            return None
        self.evidence[name] = self.redact(out)
        ok = rc == 0
        details = [f"rc={rc}"]
        for needle, label in expectations:
            present = bool(re.search(needle, out))
            ok = ok and present
            details.append(f"{label}={present}")
        if custom is not None:
            extra_ok, extra_details = custom(out)
            ok = ok and extra_ok
            details.extend(extra_details)
        self.add(f"runtime.{name}", PASS if ok else FAIL, "; ".join(details))
        return out

    def run_empty_state_checks(self):
        """Extra checks for the empty-state first boot (positive run)."""
        self.command_check(
            "cmdline",
            "tr '\\0' '\\n' < /proc/cmdline",
            custom=self._check_cmdline,
        )
        self.command_check(
            "accounts",
            "getent passwd root bin daemon mail ftp http nobody; "
            "getent group root wheel utmp tty users systemd-journal; echo ACCOUNTS_DONE",
            [
                (r"(?m)^root:x:0:0:", "root-passwd"),
                (r"(?m)^root:x:0:", "root-group"),
                (r"(?m)^bin:x:1:1:", "bin"),
                (r"(?m)^daemon:x:2:2:", "daemon"),
                (r"(?m)^mail:x:8:12:", "mail"),
                (r"(?m)^ftp:x:14:11:", "ftp"),
                (r"(?m)^http:x:33:33:", "http"),
                (r"(?m)^nobody:x:65534:65534:", "nobody"),
                (r"(?m)^wheel:x:", "wheel"),
                (r"(?m)^utmp:x:", "utmp"),
                (r"(?m)^tty:x:5:", "tty"),
                (r"(?m)^users:x:", "users"),
                (r"(?m)^systemd-journal:x:", "systemd-journal"),
                (r"ACCOUNTS_DONE", "completed"),
            ],
        )
        self.command_check(
            "shadow-credential",
            "getent shadow root | cut -d: -f2 | tr -d '\\n' | sha256sum | cut -d' ' -f1",
            custom=lambda out: (
                (out.strip() == self.root_hash_sha256),
                [f"external_credential_hash_match={out.strip() == self.root_hash_sha256}"],
            ),
        )
        self.command_check(
            "machine-id",
            "cat /etc/machine-id; echo; cat /run/machine-id; echo; stat -c '%a' /etc/machine-id",
            custom=self._check_machine_id,
        )
        for unit in (
            "systemd-sysusers.service",
            "systemd-tmpfiles-setup.service",
            "systemd-tmpfiles-setup-dev.service",
            "systemd-tmpfiles-setup-dev-early.service",
            "systemd-firstboot.service",
            "systemd-machine-id-commit.service",
            "ldconfig.service",
        ):
            self.command_check(
                unit.replace(".service", ""),
                f"systemctl show -p Result -p ExecMainStatus -p ActiveState {unit}",
                [
                    (r"Result=success", "result-success"),
                    (r"ExecMainStatus=0", "exit-0"),
                    (r"ActiveState=active", "active"),
                ],
            )
        self.command_check(
            "factory-files",
            "while read -r p; do test -e \"$p\" || echo MISSING:$p; done "
            "< /usr/share/ladentra/factory-whitelist.txt; echo FACTORY_FILES_OK",
            [(r"FACTORY_FILES_OK", "completed")],
            custom=lambda out: (("MISSING:" not in out), [f"missing={out.count('MISSING:')}"]),
        )
        self.command_check(
            "factory-provenance",
            "bad=0; while IFS=\"$(printf '\\t')\" read -r path src pkg ver mode uid gid hash rel; do "
            "[ \"$path\" = path ] && continue; "
            "case \"$path\" in /etc/passwd|/etc/group|/etc/shadow|/etc/gshadow) continue;; esac; "
            "if [ ! -f \"$path\" ]; then echo MISSING:$path; bad=1; continue; fi; "
            "actual=$(sha256sum \"$path\" | cut -d' ' -f1); "
            "[ \"$actual\" = \"$hash\" ] || { echo MISMATCH:$path; bad=1; }; "
            "done < /usr/share/ladentra/factory-manifest.tsv; "
            "[ \"$bad\" -eq 0 ] && echo FACTORY_PROVENANCE_OK",
            [(r"FACTORY_PROVENANCE_OK", "completed")],
            custom=lambda out: (
                ("MISMATCH:" not in out and "MISSING:" not in out),
                [f"mismatch={out.count('MISMATCH:')}; missing={out.count('MISSING:')}"],
            ),
        )
        self.command_check(
            "preset",
            "journalctl -b --no-pager | grep -E 'Applying preset policy|Populated /etc with preset unit settings'; "
            "systemctl is-enabled getty@tty1.service; "
            "systemctl is-active getty@tty1.service; "
            "ls -l /etc/systemd/system/getty.target.wants/getty@tty1.service",
            [
                (r"Applying preset policy", "preset-policy"),
                (r"Populated /etc with preset unit settings", "preset-populated"),
                (r"(?m)^enabled$", "getty-enabled"),
                (r"(?m)^active$", "getty-active"),
                (r"getty@tty1\.service", "getty-symlink"),
            ],
        )
        self.command_check(
            "journal-persistent",
            "test -d /var/log/journal && echo JOURNAL_DIR_OK; "
            "ls -1 /var/log/journal; journalctl --disk-usage",
            [
                (r"JOURNAL_DIR_OK", "journal-dir"),
                (r"(?m)^[0-9a-f]{32}$", "machine-id-journal-dir"),
                (r"Journals take up|Archived and active journals", "disk-usage"),
            ],
        )
        self.command_check(
            "var-dirs",
            "for d in /var/log /var/log/journal /var/lib /var/cache /var/spool "
            "/var/spool/mail /var/tmp /var/lib/systemd /var/lib/dbus /var/lib/lastlog; do "
            "test -d \"$d\" || echo MISSING:$d; done; echo VARDIRS_OK",
            [(r"VARDIRS_OK", "completed")],
            custom=lambda out: (("MISSING:" not in out), [f"missing={out.count('MISSING:')}"]),
        )
        self.command_check(
            "no-autologin",
            "test ! -e /etc/systemd/system/getty@tty1.service.d/autologin.conf && echo NO_GETTY_AUTOLOGIN; "
            "test ! -e /etc/systemd/system/serial-getty@ttyS0.service.d/autologin.conf && echo NO_SERIAL_AUTOLOGIN; "
            "test ! -e /etc/systemd/system/autologin@.service && echo NO_AUTOLOGIN_UNIT; "
            "test ! -e /etc/systemd/system/getty@.service.d/autologin.conf && echo NO_TEMPLATE_AUTOLOGIN",
            [
                (r"NO_GETTY_AUTOLOGIN", "no-getty-autologin"),
                (r"NO_SERIAL_AUTOLOGIN", "no-serial-autologin"),
                (r"NO_AUTOLOGIN_UNIT", "no-autologin-unit"),
                (r"NO_TEMPLATE_AUTOLOGIN", "no-template-autologin"),
            ],
        )
        self.command_check(
            "factory-shadow",
            "cut -d: -f2 /usr/share/factory/etc/shadow; "
            "find /usr/lib/credstore -mindepth 1 | wc -l; "
            "grep -R 'passwd.hashed-password.root' /etc /usr/share/factory 2>/dev/null | wc -l",
            [(r"(?m)^\*$", "factory-root-star")],
            custom=self._check_factory_shadow,
        )
        self.command_check(
            "binary-provenance",
            "ok=1; while IFS=\"$(printf '\\t')\" read -r path pkg ver hash; do "
            "[ \"$path\" = path ] && continue; "
            "actual=$(sha256sum \"$path\" | cut -d' ' -f1); "
            "[ \"$actual\" = \"$hash\" ] || { echo BIN_MISMATCH:$path; ok=0; }; "
            "done < /usr/share/ladentra/binary-provenance.tsv; "
            "[ \"$ok\" -eq 1 ] && echo BIN_PROVENANCE_OK",
            [(r"BIN_PROVENANCE_OK", "completed")],
            custom=lambda out: (("BIN_MISMATCH:" not in out), [f"mismatch={out.count('BIN_MISMATCH:')}"]),
        )
        self.command_check(
            "manifest-counts",
            "wc -l < /usr/share/ladentra/package-manifest.tsv; "
            "find /usr/share/factory/etc -type f | wc -l",
            custom=self._check_manifest_counts,
        )
        self.command_check(
            "login-files",
            "test -f /etc/login.defs && test -f /etc/inputrc && test -f /etc/bash.bashrc "
            "&& test -f /etc/profile && test -f /etc/shells && test -f /etc/securetty "
            "&& test -f /etc/nsswitch.conf && test -f /etc/pam.d/login "
            "&& test -f /etc/security/access.conf && test -f /etc/skel/.bashrc && echo LOGIN_FILES_OK",
            [(r"LOGIN_FILES_OK", "completed")],
        )
        self.command_check(
            "ldconfig-cache",
            "test -s /etc/ld.so.cache && echo LDCACHE_OK; ldconfig -p | head -3",
            [(r"LDCACHE_OK", "cache")],
        )
        self.command_check(
            "journal-sysusers",
            "journalctl -u systemd-sysusers -b --no-pager -n 100",
            [(r"Creating user 'root'|Creating group 'root'", "root-created")],
            custom=lambda out: (("Failed" not in out), [f"failed={out.count('Failed')}"]),
        )
        self.command_check(
            "journal-tmpfiles",
            "journalctl -u systemd-tmpfiles-setup -b --no-pager -n 200",
            [(r"Create System Files|systemd-tmpfiles|Finished", "unit")],
            custom=lambda out: (
                ("Failed to" not in out and "Failed with result" not in out),
                [f"failed={out.count('Failed to') + out.count('Failed with result')}"],
            ),
        )
        self.command_check(
            "journal-firstboot",
            "journalctl -u systemd-firstboot -b --no-pager -n 100",
            [(r"Initial Setup|systemd-firstboot", "unit")],
            custom=self._check_journal_firstboot,
        )
        self.command_check(
            "journal-machine-id",
            "journalctl -u systemd-machine-id-commit -b --no-pager -n 100",
            [(r"machine-id", "machine-id")],
            custom=lambda out: (("Failed" not in out), [f"failed={out.count('Failed')}"]),
        )

    def run_recovery_checks(self):
        self.command_check(
            "recovery.machine-id",
            "cat /etc/machine-id; echo; cat /run/machine-id; echo; stat -c '%a' /etc/machine-id",
            custom=self._check_machine_id,
        )
        self.command_check(
            "recovery.accounts",
            "getent passwd root bin daemon mail ftp http nobody; "
            "getent group root wheel utmp tty users systemd-journal; echo ACCOUNTS_DONE",
            [
                (r"(?m)^root:x:0:0:", "root-passwd"),
                (r"(?m)^root:x:0:", "root-group"),
                (r"(?m)^bin:x:1:1:", "bin"),
                (r"(?m)^daemon:x:2:2:", "daemon"),
                (r"(?m)^mail:x:8:12:", "mail"),
                (r"(?m)^ftp:x:14:11:", "ftp"),
                (r"(?m)^http:x:33:33:", "http"),
                (r"(?m)^nobody:x:65534:65534:", "nobody"),
                (r"(?m)^wheel:x:", "wheel"),
                (r"(?m)^utmp:x:", "utmp"),
                (r"(?m)^tty:x:5:", "tty"),
                (r"(?m)^users:x:", "users"),
                (r"(?m)^systemd-journal:x:", "systemd-journal"),
                (r"ACCOUNTS_DONE", "completed"),
            ],
        )
        self.command_check(
            "recovery.factory-files",
            "while read -r p; do test -e \"$p\" || echo MISSING:$p; done "
            "< /usr/share/ladentra/factory-whitelist.txt; echo FACTORY_FILES_OK",
            [(r"FACTORY_FILES_OK", "completed")],
            custom=lambda out: (("MISSING:" not in out), [f"missing={out.count('MISSING:')}"]),
        )
        self.command_check(
            "recovery.factory-provenance",
            "bad=0; while IFS=\"$(printf '\\t')\" read -r path src pkg ver mode uid gid hash rel; do "
            "[ \"$path\" = path ] && continue; "
            "case \"$path\" in /etc/passwd|/etc/group|/etc/shadow|/etc/gshadow) continue;; esac; "
            "if [ ! -f \"$path\" ]; then echo MISSING:$path; bad=1; continue; fi; "
            "actual=$(sha256sum \"$path\" | cut -d' ' -f1); "
            "[ \"$actual\" = \"$hash\" ] || { echo MISMATCH:$path; bad=1; }; "
            "done < /usr/share/ladentra/factory-manifest.tsv; "
            "[ \"$bad\" -eq 0 ] && echo FACTORY_PROVENANCE_OK",
            [(r"FACTORY_PROVENANCE_OK", "completed")],
            custom=lambda out: (
                ("MISMATCH:" not in out and "MISSING:" not in out),
                [f"mismatch={out.count('MISMATCH:')}; missing={out.count('MISSING:')}"],
            ),
        )
        self.command_check(
            "recovery.presets",
            "systemctl is-enabled getty@tty1.service; "
            "systemctl is-active getty@tty1.service; "
            "test -L /etc/systemd/system/getty.target.wants/getty@tty1.service && echo SYMLINK_OK",
            [
                (r"(?m)^enabled$", "enabled"),
                (r"(?m)^active$", "active"),
                (r"SYMLINK_OK", "symlink"),
            ],
        )
        self.command_check(
            "recovery.no-duplicates",
            "printf 'PASSWD='; getent passwd | wc -l; "
            "printf 'GROUP='; getent group | wc -l; "
            "printf 'ROOTP='; getent passwd root | wc -l; "
            "printf 'ROOTG='; getent group root | wc -l",
            custom=self._check_recovery_counts,
        )
        self.command_check(
            "recovery.sysusers",
            "systemctl show -p Result -p ExecMainStatus systemd-sysusers.service",
            [(r"Result=success", "result-success"), (r"ExecMainStatus=0", "exit-0")],
        )
        self.command_check(
            "recovery.tmpfiles",
            "systemctl show -p Result -p ExecMainStatus systemd-tmpfiles-setup.service",
            [(r"Result=success", "result-success"), (r"ExecMainStatus=0", "exit-0")],
        )
        self.command_check(
            "recovery.firstboot",
            "systemctl show -p Result -p ExecMainStatus systemd-firstboot.service",
            [(r"Result=success", "result-success"), (r"ExecMainStatus=0", "exit-0")],
        )
        self.command_check(
            "recovery.machine-id-commit",
            "systemctl show -p Result -p ExecMainStatus systemd-machine-id-commit.service",
            [(r"Result=success", "result-success"), (r"ExecMainStatus=0", "exit-0")],
        )
        if self.root_hash_sha256:
            self.command_check(
                "recovery.credential",
                "getent shadow root | cut -d: -f2 | tr -d '\\n' | sha256sum | cut -d' ' -f1",
                custom=lambda out: (
                    (out.strip() == self.root_hash_sha256),
                    [f"credential_hash_match={out.strip() == self.root_hash_sha256}"],
                ),
            )

    @staticmethod
    def _check_recovery_counts(out):
        values = {}
        for key in ("PASSWD", "GROUP", "ROOTP", "ROOTG"):
            m = re.search(rf"{key}=(\d+)", out)
            values[key.lower()] = int(m.group(1)) if m else -1
        ok = (values.get("passwd", 0) >= 18
              and values.get("group", 0) >= 50
              and values.get("rootp") == 1
              and values.get("rootg") == 1)
        return ok, [f"counts={values}"]

    @staticmethod
    def _select_journal_id(jids, machine_id):
        if machine_id in jids:
            return machine_id
        return jids[0] if jids else None

    @staticmethod
    def _select_boot_id(ids, expected):
        if not ids:
            raise SmokeError("no journal boot id")
        if expected:
            if expected not in ids:
                raise SmokeError("journal for current boot not found")
            return expected
        return ids[-1]

    def _guest_required(self, name, command):
        try:
            rc, out = self.vm.command(command, self.args.command_timeout)
        except SmokeError:
            raise
        self.evidence[name] = self.redact(out)
        if rc != 0:
            raise SmokeError(f"{name} rc={rc}: {out[:300]}")
        return out

    def _marker_state(self, path):
        command = (
            f"p={path}; test -f \"$p\" || exit 1; "
            "printf 'HASH='; sha256sum \"$p\" | cut -d' ' -f1; "
            "printf 'MODE='; stat -c '%a %u %g' \"$p\"; "
            "printf 'CONTENT='; cat \"$p\"; printf 'END\\n'"
        )
        out = self._guest_required("marker-" + path.replace("/", "-").strip("-"), command)
        m = re.search(
            r"HASH=([0-9a-f]{64})\s+MODE=(\d+)\s+(\d+)\s+(\d+)\s+CONTENT=(.*?)END",
            out, re.S,
        )
        if not m:
            raise SmokeError(f"cannot parse marker state for {path}: {out[:200]}")
        return {
            "sha256": m.group(1),
            "mode": m.group(2),
            "uid": m.group(3),
            "gid": m.group(4),
            "content": m.group(5),
        }

    def _guest_sha(self, path):
        return self._guest_required(
            "sha-" + path.replace("/", "-").strip("-"),
            f"sha256sum {path} | cut -d' ' -f1",
        ).strip()

    def _guest_accounts(self):
        return self._guest_required(
            "accounts-state",
            "getent passwd root bin daemon mail ftp http nobody; "
            "getent group root wheel utmp tty users systemd-journal",
        ).strip()

    def _guest_counts(self):
        out = self._guest_required(
            "counts-state",
            "printf 'PASSWD='; getent passwd | wc -l; "
            "printf 'GROUP='; getent group | wc -l; "
            "printf 'ROOTP='; getent passwd root | wc -l; "
            "printf 'ROOTG='; getent group root | wc -l",
        )
        values = {}
        for key in ("PASSWD", "GROUP", "ROOTP", "ROOTG"):
            m = re.search(rf"{key}=(\d+)", out)
            values[key.lower()] = int(m.group(1)) if m else -1
        return values

    def _guest_root_shadow_sha(self):
        return self._guest_required(
            "root-shadow-sha",
            "getent shadow root | cut -d: -f2 | tr -d '\\n' | sha256sum | cut -d' ' -f1",
        ).strip()

    def _guest_symlink_count(self):
        out = self._guest_required(
            "preset-symlink-count",
            "find /etc/systemd/system -type l | wc -l",
        )
        return int(out.strip() or 0)

    def _grep_count(self, command, pattern):
        out = self._guest_required(
            "grep-" + re.sub(r"[^a-zA-Z0-9]+", "-", pattern).strip("-"),
            f"{command} | grep -c '{pattern}' || true",
        )
        return int(out.strip() or 0)

    def run_persistence_create(self):
        token = "LADENTRA_OE_A_" + os.urandom(8).hex()
        markers = {
            self.args.persistence_marker_etc: f"{token}_ETC",
            self.args.persistence_marker_var: f"{token}_VAR",
            self.args.persistence_marker_home: f"{token}_HOME",
        }
        login_comment = f"# {self.args.persistence_comment_prefix} {token}"
        self._guest_required(
            "persistence.mkdir-var-lib",
            "mkdir -p /var/lib/ladentra && chmod 0755 /var/lib/ladentra "
            "&& chown 0:0 /var/lib/ladentra && echo MKDIR_OK",
        )
        for path, content in markers.items():
            out = self._guest_required(
                "persistence.create-" + path.replace("/", "-").strip("-"),
                f"printf '%s\\n' '{content}' > {path} && chmod 0644 {path} "
                f"&& chown 0:0 {path} && echo MARKER_OK",
            )
            if "MARKER_OK" not in out:
                raise SmokeError(f"marker creation failed: {path}")
        self._guest_required(
            "persistence.modify-login-defs",
            f"printf '\\n%s\\n' '{login_comment}' >> /etc/login.defs "
            "&& sync && echo LOGIN_DEFS_OK",
        )
        state = {
            "token": token,
            "boot_id": self.boot_id,
            "machine_id": self.guest_machine_id,
            "root_hash_sha256": self.root_hash_sha256,
            "login_defs_comment": login_comment,
            "login_defs_sha256": self._guest_sha("/etc/login.defs"),
            "passwd_sha256": self._guest_sha("/etc/passwd"),
            "group_sha256": self._guest_sha("/etc/group"),
            "counts": self._guest_counts(),
            "accounts": self._guest_accounts(),
            "root_shadow_sha256": self._guest_root_shadow_sha(),
            "preset_symlink_count": self._guest_symlink_count(),
            "markers": {},
        }
        for path in markers:
            state["markers"][path] = self._marker_state(path)
        Path(self.args.persistence_create).write_text(json.dumps(state, indent=2) + "\n")
        self.add(
            "persistence.created",
            PASS,
            f"token={token}; markers={len(state['markers'])}; login_defs_sha256={state['login_defs_sha256']}",
        )

    def _check_markers(self, state, suffix=""):
        ok_all = True
        for path, expected in state["markers"].items():
            label = path.replace("/", "-").strip("-")
            try:
                actual = self._marker_state(path)
            except SmokeError as exc:
                self.fail(f"persistence.marker-{label}{suffix}", str(exc))
                ok_all = False
                continue
            ok = actual == expected
            ok_all = ok_all and ok
            self.add(
                f"persistence.marker-{label}{suffix}",
                PASS if ok else FAIL,
                f"sha256={actual['sha256']}; mode={actual['mode']}; uid={actual['uid']}; gid={actual['gid']}",
            )
        return ok_all

    def _check_login_defs(self, state, suffix=""):
        out = self._guest_required(
            "persistence.login-defs" + suffix,
            "sha256sum /etc/login.defs | cut -d' ' -f1; "
            f"grep -F '{state['login_defs_comment']}' /etc/login.defs || true",
        )
        lines = [line for line in out.splitlines() if line.strip()]
        sha = lines[0].strip() if lines else ""
        comment_present = state["login_defs_comment"] in out
        ok = sha == state["login_defs_sha256"] and comment_present
        self.add(
            "persistence.login-defs" + suffix,
            PASS if ok else FAIL,
            f"sha256_match={sha == state['login_defs_sha256']}; comment_present={comment_present}",
        )
        return ok

    def _check_accounts(self, state, suffix=""):
        accounts = self._guest_accounts()
        passwd_sha = self._guest_sha("/etc/passwd")
        group_sha = self._guest_sha("/etc/group")
        counts = self._guest_counts()
        ok_accounts = accounts == state["accounts"]
        ok_files = passwd_sha == state["passwd_sha256"] and group_sha == state["group_sha256"]
        ok_counts = counts == state["counts"] and counts.get("rootp") == 1 and counts.get("rootg") == 1
        self.add(
            "persistence.accounts-stable" + suffix,
            PASS if ok_accounts and ok_files and ok_counts else FAIL,
            f"accounts={ok_accounts}; passwd_group={ok_files}; counts={ok_counts}; {counts}",
        )
        return ok_accounts and ok_files and ok_counts

    def run_persistence_check(self):
        state = json.loads(Path(self.args.persistence_check).read_text())
        self.add(
            "persistence.no-credential-reinjection",
            PASS if not self.credential_injected else FAIL,
            f"credential_injected={self.credential_injected}",
        )
        mid = self._guest_required("persistence.machine-id", "cat /etc/machine-id").strip()
        self.guest_machine_id = mid
        self.add(
            "persistence.boot-id-changed",
            PASS if self.boot_id and self.boot_id != state.get("boot_id") else FAIL,
            f"previous={state.get('boot_id')}; current={self.boot_id}",
        )
        self.add(
            "persistence.machine-id-stable",
            PASS if mid == state.get("machine_id") else FAIL,
            f"previous={state.get('machine_id')}; current={mid}",
        )
        self._check_markers(state)
        self._check_login_defs(state)
        self._check_accounts(state)

        root_sha = self._guest_root_shadow_sha()
        self.add(
            "persistence.root-hash-stable",
            PASS if root_sha == state.get("root_hash_sha256") else FAIL,
            f"root_shadow_sha256_match={root_sha == state.get('root_hash_sha256')}",
        )

        enabled = self._guest_required(
            "persistence.getty-enabled",
            "systemctl is-enabled getty@tty1.service; "
            "test -L /etc/systemd/system/getty.target.wants/getty@tty1.service && echo SYMLINK_OK",
        )
        symlink_count = self._guest_symlink_count()
        presets_ok = (
            "enabled" in enabled
            and "SYMLINK_OK" in enabled
            and symlink_count == state.get("preset_symlink_count")
        )
        self.add(
            "persistence.presets-stable",
            PASS if presets_ok else FAIL,
            f"enabled={'enabled' in enabled}; symlink={'SYMLINK_OK' in enabled}; "
            f"count={symlink_count}/{state.get('preset_symlink_count')}",
        )

        preset_count = self._grep_count("journalctl -b --no-pager", "Applying preset policy")
        skipped_count = self._grep_count(
            "journalctl -b -u systemd-firstboot --no-pager", "Initial Setup skipped")
        firstboot_state = self._guest_required(
            "persistence.firstboot-state",
            "systemctl show -p ActiveState systemd-firstboot.service",
        )
        no_reinit = preset_count == 0 and (
            skipped_count > 0 or "ActiveState=inactive" in firstboot_state)
        self.add(
            "persistence.no-reinit",
            PASS if no_reinit else FAIL,
            f"preset_policy_count={preset_count}; firstboot_skipped={skipped_count}; "
            f"firstboot_state={firstboot_state.strip()}",
        )

        boots_out = self._guest_required(
            "persistence.journal-boots",
            "journalctl --list-boots --no-pager",
        )
        two_boots = (
            state.get("boot_id") in boots_out
            and self.boot_id in boots_out
        )
        self.add(
            "persistence.journal-boots",
            PASS if two_boots else FAIL,
            f"previous_present={state.get('boot_id') in boots_out}; "
            f"current_present={self.boot_id in boots_out}",
        )

        dbus_out = self._guest_required(
            "persistence.dbus",
            "journalctl -b -u dbus-broker --no-pager -n 50",
        )
        dbus_ok = ("dbus-broker" in dbus_out or "D-Bus System Message Bus" in dbus_out) and not re.search(
            r"dbus-broker[^\n]*(?:Failed|ERROR)", dbus_out)
        self.add("persistence.dbus", PASS if dbus_ok else FAIL, f"dbus_ok={dbus_ok}")

        logind_out = self._guest_required(
            "persistence.logind",
            "journalctl -b -u systemd-logind --no-pager -n 50",
        )
        logind_ok = "Started User Login Management" in logind_out and not re.search(
            r"systemd-logind[^\n]*Failed", logind_out)
        self.add("persistence.logind", PASS if logind_ok else FAIL, f"logind_ok={logind_ok}")

        # Safe declarative rerun: no --remove, no preset-all, no forced firstboot.
        sysusers_rc, sysusers_out = self.vm.command("systemd-sysusers", self.args.command_timeout)
        self.evidence["persistence.sysusers-rerun"] = self.redact(sysusers_out)
        sysusers_ok = (
            sysusers_rc == 0
            and "Failed" not in sysusers_out
            and "Creating user 'root'" not in sysusers_out
        )
        self.add("persistence.sysusers-rerun", PASS if sysusers_ok else FAIL,
                 f"rc={sysusers_rc}; failed={'Failed' in sysusers_out}")

        tmpfiles_rc, tmpfiles_out = self.vm.command(
            "systemd-tmpfiles --create --boot", self.args.command_timeout)
        self.evidence["persistence.tmpfiles-rerun"] = self.redact(tmpfiles_out)
        tmpfiles_ok = (
            tmpfiles_rc in (0, 65)  # 65 = DATAERR, allowed by the unit
            and "Failed to copy" not in tmpfiles_out
            and "Failed to resolve" not in tmpfiles_out
            and "Failed with result" not in tmpfiles_out
        )
        self.add("persistence.tmpfiles-rerun", PASS if tmpfiles_ok else FAIL,
                 f"rc={tmpfiles_rc}; failed={'Failed' in tmpfiles_out}")

        self._check_markers(state, "-after-rerun")
        self._check_login_defs(state, "-after-rerun")
        self._check_accounts(state, "-after-rerun")

        root_sha_after = self._guest_root_shadow_sha()
        self.add(
            "persistence.root-hash-stable-after-rerun",
            PASS if root_sha_after == state.get("root_hash_sha256") else FAIL,
            f"root_shadow_sha256_match={root_sha_after == state.get('root_hash_sha256')}",
        )
        mid_after = self._guest_required(
            "persistence.machine-id-after-rerun", "cat /etc/machine-id").strip()
        self.add(
            "persistence.machine-id-stable-after-rerun",
            PASS if mid_after == state.get("machine_id") else FAIL,
            f"previous={state.get('machine_id')}; current={mid_after}",
        )

        failed_rc, failed_out = self.vm.command(
            "systemctl --failed --no-legend --no-pager", self.args.command_timeout)
        self.evidence["persistence.failed-after-rerun"] = self.redact(failed_out)
        failed_lines = [line for line in failed_out.splitlines() if line.strip()]
        self.add(
            "persistence.failed-after-rerun",
            PASS if failed_rc == 0 and not failed_lines else FAIL,
            f"rc={failed_rc}; failed_units={len(failed_lines)}",
        )

        auth_ok = any(c.name == "auth.pam" and c.status == PASS for c in self.checks)
        password_ok = auth_ok and not self.credential_injected and root_sha == state.get("root_hash_sha256")
        self.add(
            "persistence.password-without-reprovision",
            PASS if password_ok else FAIL,
            f"pam={auth_ok}; credential_injected={self.credential_injected}; hash_stable={root_sha == state.get('root_hash_sha256')}",
        )

    @staticmethod
    def _machine_id_evidence(statuses, first_boot):
        offline_ok = statuses.get("offline.machine-id") == PASS
        if first_boot:
            live_ok = statuses.get("runtime.machine-id") == PASS
            commit_ok = statuses.get("runtime.systemd-machine-id-commit") == PASS
            ok = live_ok and commit_ok and offline_ok
            detail = f"live={live_ok}; commit={commit_ok}; offline={offline_ok}; first_boot=True"
        else:
            live_ok = (statuses.get("persistence.machine-id-stable") == PASS
                       and statuses.get("persistence.machine-id-stable-after-rerun") == PASS)
            ok = live_ok and offline_ok
            detail = f"live={live_ok}; live_source=persistence.machine-id-stable; offline={offline_ok}; first_boot=False"
        return ok, detail

    @staticmethod
    def _check_cmdline(out):
        tokens = out.split()
        standalone_rw = "rw" in tokens
        standalone_ro = "ro" in tokens
        usr_ro = "mount.usrflags=ro" in tokens
        root_gpt = "root=gpt-auto" in tokens
        ok = standalone_rw and not standalone_ro and usr_ro and root_gpt
        return ok, [
            f"standalone_rw={standalone_rw}",
            f"standalone_ro={standalone_ro}",
            f"mount_usrflags_ro={usr_ro}",
            f"root_gpt_auto={root_gpt}",
        ]

    @staticmethod
    def _early_rw_order(text):
        def stamp(pattern):
            m = re.search(r"\[\s*([0-9.]+)\].*" + pattern, text)
            return float(m.group(1)) if m else None
        mounted = stamp(r"Mounted Root Partition")
        switch = stamp(r"Reached target Switch Root")
        preset = stamp(r"Applying preset policy")
        populated = stamp(r"Populated /etc with preset unit settings")
        remount = stamp(r"Starting Remount Root and Kernel File Systems")
        read_only = bool(re.search(
            r"System cannot boot: Missing /etc/machine-id and /etc/ is read-only", text))
        values = (mounted, switch, preset, populated, remount)
        ok = (all(v is not None for v in values)
              and mounted < switch < preset < populated < remount
              and not read_only)
        return ok, [
            f"mounted={mounted}", f"switch={switch}", f"preset={preset}",
            f"populated={populated}", f"remount={remount}",
            f"read_only_error={read_only}",
        ]

    def _check_machine_id(self, out):
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        details = []
        if len(lines) < 2:
            return False, ["machine-id lines missing"]
        etc_id, run_id = lines[0], lines[1]
        mode = lines[2] if len(lines) > 2 else "?"
        valid = bool(re.fullmatch(r"[0-9a-f]{32}", etc_id)) and etc_id != "0" * 32
        same = etc_id == run_id
        host = ""
        try:
            host = Path("/etc/machine-id").read_text().strip()
        except OSError:
            pass
        not_host = (not host) or etc_id != host
        self.guest_machine_id = etc_id
        details.append(f"valid={valid}; etc_eq_run={same}; not_host={not_host}; mode={mode}")
        return valid and same and not_host, details

    @staticmethod
    def _check_factory_shadow(out):
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        details = [f"lines={lines}"]
        if len(lines) < 3:
            return False, details + ["expected three values"]
        factory_star = lines[0] == "*"
        credstore_empty = lines[1] == "0"
        credential_name_absent = lines[2] == "0"
        return factory_star and credstore_empty and credential_name_absent, details + [
            f"factory_root_star={factory_star}",
            f"credstore_empty={credstore_empty}",
            f"credential_name_absent={credential_name_absent}",
        ]

    @staticmethod
    def _check_journal_firstboot(out):
        started = "Starting Initial Setup" in out
        finished = "Finished Initial Setup" in out
        failed = "Failed" in out
        skipped_only = "Initial Setup skipped" in out and not (started and finished)
        return started and finished and not failed, [
            f"started={started}",
            f"finished={finished}",
            f"failed={failed}",
            f"skipped_only={skipped_only}",
        ]

    def _check_manifest_counts(self, out):
        nums = [int(x) for x in re.findall(r"(?m)^(\d+)$", out)]
        details = [f"counts={nums}"]
        if len(nums) < 2:
            return False, details + ["expected two counts"]
        return nums[0] >= 139 and nums[1] == 55, details + ["package_rows>=139", "factory_files==55"]

    def check_shutdown(self):
        if self.shutdown_seconds is None:
            self.unknown("shutdown.time", "shutdown was not measured")
            return
        if self.shutdown_seconds > self.args.max_shutdown:
            self.fail("shutdown.time", f"{self.shutdown_seconds:.3f}s > {self.args.max_shutdown:.1f}s")
        else:
            self.add("shutdown.time", PASS, f"{self.shutdown_seconds:.3f}s")
        event = self.vm.shutdown_event()
        if event is None:
            self.unknown("shutdown.qmp", "QMP SHUTDOWN event not captured")
        else:
            guest = bool(event.get("data", {}).get("guest"))
            self.add("shutdown.qmp", PASS if guest else FAIL, f"guest={guest}")
        if self.vm.qemu_exit is None:
            self.unknown("shutdown.qemu-exit", "QEMU exit code not captured")
        elif self.vm.qemu_exit == 0:
            self.add("shutdown.qemu-exit", PASS, "exit=0")
        else:
            self.fail("shutdown.qemu-exit", f"exit={self.vm.qemu_exit}")

    def _root_partition(self):
        sf = subprocess.run(["sfdisk", "-d", str(self.args.image)], check=True, capture_output=True, text=True).stdout
        for line in sf.splitlines():
            m = re.search(r"start=\s*(\d+),\s*size=\s*(\d+)", line)
            if not m:
                continue
            if ("4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709" in line.upper()
                    or re.search(r'name="(?:.*[-_])?root(?:[-_].*)?"', line)):
                return int(m.group(1)), int(m.group(2))
        raise SmokeError("root partition not found")

    def _extract_partition(self, disk: Path, out: Path, start: int, size: int):
        with disk.open("rb") as src, out.open("wb") as dst:
            src.seek(start * 512)
            remaining = size * 512
            while remaining:
                chunk = src.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                dst.write(chunk)
                remaining -= len(chunk)

    def extract_offline_root(self):
        work = self.run_dir
        disk = work / "offline-disk.raw"
        root = work / "offline-root.img"
        subprocess.run(
            [self.args.qemu_img, "convert", "-O", "raw", "-S", "4k", str(self.vm.overlay), str(disk)],
            check=True, capture_output=True, text=True,
        )
        start, size = self._root_partition()
        self._extract_partition(disk, root, start, size)
        self.offline_disk = disk
        self.offline_root = root
        if self.args.root_fstype == "btrfs":
            self._ensure_btrfs_tree()

    def _ensure_btrfs_tree(self):
        if self.offline_tree is not None and self.offline_tree.exists():
            return
        if self.offline_root is None:
            raise SmokeError("offline Btrfs root unavailable")
        tree = self.run_dir / "offline-tree"
        if tree.exists():
            shutil.rmtree(tree)
        tree.mkdir()
        proc = subprocess.run(
            ["unshare", "-r", "--", "btrfs", "restore", "-i", "-S",
             str(self.offline_root), str(tree)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise SmokeError(f"btrfs restore: {proc.stderr.strip() or proc.stdout.strip()}")
        self.offline_tree = tree

    def debugfs_cat(self, path: str) -> str:
        if self.args.root_fstype == "btrfs":
            self._ensure_btrfs_tree()
            p = self.offline_tree / path.lstrip("/")
            if not p.is_file():
                raise SmokeError(f"btrfs cat {path}: not found")
            return p.read_text(errors="replace")
        proc = subprocess.run(
            ["debugfs", "-R", f"cat {path}", str(self.offline_root)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise SmokeError(f"debugfs cat {path}: {proc.stderr.strip()}")
        return proc.stdout

    def debugfs_ls(self, path: str) -> str:
        if self.args.root_fstype == "btrfs":
            self._ensure_btrfs_tree()
            p = self.offline_tree / path.lstrip("/")
            if not p.is_dir():
                raise SmokeError(f"btrfs ls {path}: not found")
            return "\n".join(sorted(os.listdir(p)))
        proc = subprocess.run(
            ["debugfs", "-R", f"ls -l {path}", str(self.offline_root)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise SmokeError(f"debugfs ls {path}: {proc.stderr.strip()}")
        return proc.stdout

    def offline_dump(self, path: str, dest: Path):
        if self.args.root_fstype == "btrfs":
            self._ensure_btrfs_tree()
            src = self.offline_tree / path.lstrip("/")
            if not src.is_file():
                raise SmokeError(f"btrfs dump {path}: not found")
            shutil.copyfile(src, dest)
            return
        proc = subprocess.run(
            ["debugfs", "-R", f"dump {path} {dest}", str(self.offline_root)],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise SmokeError(f"debugfs dump {path}: {proc.stderr.strip()}")

    def run_offline_checks(self):
        if self.offline_root is None:
            self.unknown("offline.root", "offline root image unavailable")
            return
        # Root shadow: never store the raw field.
        try:
            shadow = self.debugfs_cat("/etc/shadow")
            root_line = next((line for line in shadow.splitlines() if line.startswith("root:")), "")
            root_field = root_line.split(":", 2)[1] if root_line.count(":") >= 1 else ""
        except SmokeError as exc:
            self.fail("offline.shadow", str(exc))
            root_field = ""
        if root_field:
            if self.args.mode == "c":
                locked = root_field.startswith(("!", "*")) and not root_field.startswith("$")
                self.add("offline.shadow-locked", PASS if locked else FAIL, f"locked={locked}")
            else:
                match = self.root_hash_sha256 is not None and hashlib.sha256(root_field.encode()).hexdigest() == self.root_hash_sha256
                self.add("offline.shadow-credential", PASS if match else FAIL, f"external_credential_match={match}")
        else:
            self.fail("offline.shadow", "root shadow entry missing")

        # Accounts and machine-id.
        try:
            passwd = self.debugfs_cat("/etc/passwd")
            group = self.debugfs_cat("/etc/group")
            accounts_ok = all(
                re.search(pattern, passwd)
                for pattern in (
                    r"(?m)^root:x:0:0:", r"(?m)^bin:x:1:1:", r"(?m)^daemon:x:2:2:",
                    r"(?m)^mail:x:8:12:", r"(?m)^ftp:x:14:11:", r"(?m)^http:x:33:33:",
                    r"(?m)^nobody:x:65534:65534:",
                )
            ) and all(
                re.search(pattern, group)
                for pattern in (r"(?m)^root:x:0:", r"(?m)^wheel:x:", r"(?m)^utmp:x:", r"(?m)^systemd-journal:x:")
            )
            self.add("offline.accounts", PASS if accounts_ok else FAIL, f"fixed_ids={accounts_ok}")
            self.evidence["offline-passwd"] = self.redact(passwd)
            self.evidence["offline-group"] = self.redact(group)
        except SmokeError as exc:
            self.fail("offline.accounts", str(exc))

        try:
            mid = self.debugfs_cat("/etc/machine-id").strip()
            valid = bool(re.fullmatch(r"[0-9a-f]{32}", mid)) and mid != "uninitialized"
            same_guest = self.guest_machine_id is None or mid == self.guest_machine_id
            host = ""
            try:
                host = Path("/etc/machine-id").read_text().strip()
            except OSError:
                pass
            not_host = (not host) or mid != host
            self.add("offline.machine-id", PASS if valid and same_guest and not_host else FAIL,
                     f"valid={valid}; same_guest={same_guest}; not_host={not_host}")
        except SmokeError as exc:
            self.fail("offline.machine-id", str(exc))

        if self.args.mode != "c":
            statuses = {c.name: c.status for c in self.checks}
            ok, detail = self._machine_id_evidence(statuses, self.args.expect_empty_state)
            self.add("firstboot.machine-id", PASS if ok else FAIL, detail)

        try:
            getty_ls = self.debugfs_ls("/etc/systemd/system/getty.target.wants")
            multi_ls = self.debugfs_ls("/etc/systemd/system/multi-user.target.wants")
            preset_ok = "getty@tty1.service" in getty_ls and len(
                [line for line in multi_ls.splitlines() if re.search(r"\.(service|target)$", line)]
            ) > 0
            self.add("offline.preset", PASS if preset_ok else FAIL, f"getty_tty1={('getty@tty1.service' in getty_ls)}")
        except SmokeError as exc:
            self.fail("offline.preset", str(exc))

        try:
            pam_ls = self.debugfs_ls("/etc/pam.d")
            sec_ls = self.debugfs_ls("/etc/security")
            skel_ls = self.debugfs_ls("/etc/skel")
            pam_count = len(re.findall(r"\b(?:login|system-auth|system-login|other|passwd|su)\b", pam_ls))
            sec_count = len(re.findall(r"\b(?:access|faillock|limits|pam_env|time)\.conf\b", sec_ls))
            skel_ok = all(name in skel_ls for name in (".bashrc", ".bash_profile", ".bash_logout"))
            self.add("offline.factory", PASS if pam_count >= 6 and sec_count >= 5 and skel_ok else FAIL,
                     f"pam={pam_count}; security={sec_count}; skel={skel_ok}")
        except SmokeError as exc:
            self.fail("offline.factory", str(exc))

        # Persistent journal directory.
        try:
            journal_ls = self.debugfs_ls("/var/log/journal")
            journal_ok = bool(re.search(r"\b[0-9a-f]{32}\b", journal_ls))
            self.add("offline.journal", PASS if journal_ok else FAIL, f"machine_journal_dir={journal_ok}")
        except SmokeError as exc:
            self.fail("offline.journal", str(exc))

        # No autologin configuration in the persisted root.
        try:
            system_ls = self.debugfs_ls("/etc/systemd/system")
            no_autologin = "autologin" not in system_ls
            self.add("offline.no-autologin", PASS if no_autologin else FAIL, f"no_autologin={no_autologin}")
        except SmokeError as exc:
            self.fail("offline.no-autologin", str(exc))

    def extract_journal(self):
        extractor = os.environ.get("LADENTRA_SMOKE_JOURNAL_EXTRACTOR")
        try:
            if extractor:
                proc = subprocess.run(
                    [extractor, "--image", str(self.args.image), "--overlay", str(self.vm.overlay),
                     "--output-dir", str(self.run_dir), "--mode", self.args.mode],
                    capture_output=True, text=True, timeout=120,
                )
                if proc.returncode != 0:
                    raise SmokeError(proc.stderr.strip() or f"extractor exit {proc.returncode}")
                text = proc.stdout
                boot_file = self.run_dir / "journal-boot-id.txt"
                if boot_file.exists():
                    self.journal_boot_id = boot_file.read_text().strip()
            else:
                text, self.journal_boot_id = self.extract_journal_default(self.boot_id)
            (self.run_dir / "journal.txt").write_text(text)
            self.journal_text = text
        except Exception as exc:
            self.journal_text = ""
            self.unknown("journal.extraction", str(exc))

    def extract_journal_default(self, expected_boot_id=None):
        work = self.run_dir / "journal-extract"
        work.mkdir(exist_ok=True)
        disk = work / "disk.raw"
        root = self.offline_root or (work / "root.img")
        own_root = self.offline_root is None
        try:
            if own_root:
                subprocess.run([self.args.qemu_img, "convert", "-O", "raw", "-S", "4k", str(self.vm.overlay), str(disk)],
                               check=True, capture_output=True, text=True)
                start, size = self._root_partition()
                self._extract_partition(disk, root, start, size)
            if self.args.root_fstype == "btrfs" and self.offline_root is None:
                self.offline_root = root
                self._ensure_btrfs_tree()
            listing = self.debugfs_ls("/var/log/journal")
            out = work / "journal"
            out.mkdir()
            jids = re.findall(r"\b([0-9a-f]{32})\b", listing)
            if jids:
                # Prefer the persisted machine-id directory.  An interrupted
                # first boot may leave an older transient journal directory;
                # the current machine-id directory is the recovery journal.
                mid = self.debugfs_cat("/etc/machine-id").strip()
                jid = self._select_journal_id(jids, mid)
                files = self.debugfs_ls(f"/var/log/journal/{jid}")
                names = re.findall(r"\b([A-Za-z0-9_.-]+\.journal)\b", files)
                if not names:
                    raise SmokeError("journal files not found")
                for name in names:
                    self.offline_dump(f"/var/log/journal/{jid}/{name}", out / name)
            else:
                # An uninitialized /etc/machine-id makes journald write
                # /var/log/journal/system.journal directly.  Accept that
                # layout so the negative run still has journal evidence.
                names = re.findall(r"\b([A-Za-z0-9_.-]+\.journal)\b", listing)
                if not names:
                    raise SmokeError("persistent journal directory not found")
                for name in names:
                    self.offline_dump(f"/var/log/journal/{name}", out / name)
            boots = subprocess.run(["journalctl", f"--directory={out}", "--list-boots", "--no-pager"],
                                    check=True, capture_output=True, text=True).stdout
            ids = re.findall(r"\b([0-9a-f]{32})\b", boots)
            self.journal_boot_ids = ids
            selected = self._select_boot_id(ids, expected_boot_id)
            journalctl = subprocess.run(["journalctl", f"--directory={out}", f"--boot={selected}",
                                         "--no-pager", "-o", "short-monotonic"],
                                        check=True, capture_output=True, text=True)
            return journalctl.stdout, selected
        finally:
            if own_root:
                disk.unlink(missing_ok=True)
                root.unlink(missing_ok=True)

    def check_journal(self):
        if not self.journal_text:
            self.unknown("journal.verdict", "journal unavailable")
            return
        text = self.journal_text
        if self.args.expect_empty_state:
            early_ok, early_details = self._early_rw_order(text)
            self.add("journal.early-rw", PASS if early_ok else FAIL, "; ".join(early_details))
        timeout = bool(re.search(r"stop-sigterm.*timed out|Stopping timed out", text))
        failed = bool(re.search(r"Failed with result 'timeout'", text))
        sigkill = bool(re.search(r"Killing process .*with signal SIGKILL", text))
        power_off = bool(re.search(r"Reached target System Power Off", text))
        complete = bool(re.search(r"Journal stopped", text))
        getty = bool(re.search(r"serial-getty@ttyS0[^\n]*Deactivated successfully", text))
        session = bool(re.search(r"session-\d+\.scope[^\n]*Deactivated successfully", text))
        if timeout or failed or sigkill:
            self.fail("journal.stop", f"timeout={timeout} failed={failed} sigkill={sigkill}")
        else:
            self.add("journal.stop", PASS, "no stop timeout/SIGKILL")
        if not power_off:
            self.unknown("journal.poweroff", "Reached target System Power Off not found")
        else:
            self.add("journal.poweroff", PASS)
        if not complete:
            self.unknown("journal.complete", "Journal stopped marker not found")
        else:
            self.add("journal.complete", PASS)
        if not getty:
            self.unknown("journal.getty", "serial-getty deactivation not found")
        else:
            self.add("journal.getty", PASS)
        if re.search(r"Reached target Multi-User System", text):
            self.add("journal.multi-user", PASS)
        else:
            self.unknown("journal.multi-user", "multi-user target evidence not found")
        if re.search(r"unit=serial-getty@ttyS0|Started Serial Getty on ttyS0", text):
            self.add("journal.getty-start", PASS)
        else:
            self.unknown("journal.getty-start", "serial-getty start evidence not found")
        if self.args.mode == "b":
            if not session:
                self.unknown("journal.session", "session scope deactivation not found")
            else:
                self.add("journal.session", PASS)
            if self.boot_id is None:
                self.unknown("journal.boot-id", "guest boot id unavailable")
            elif self.journal_boot_id is None:
                self.unknown("journal.boot-id", "journal boot id unavailable")
            elif self.journal_boot_id != self.boot_id:
                self.fail("journal.boot-id", f"journal {self.journal_boot_id} != guest {self.boot_id}")
            else:
                self.add("journal.boot-id", PASS, self.boot_id)
            if self.args.persistence_check and self.journal_boot_ids:
                state = json.loads(Path(self.args.persistence_check).read_text())
                prev = state.get("boot_id")
                ids = set(self.journal_boot_ids)
                ok = len(ids) >= 2 and prev in ids and (self.boot_id in ids if self.boot_id else True)
                self.add(
                    "persistence.journal-two-boots",
                    PASS if ok else FAIL,
                    f"boots={sorted(ids)}; previous={prev}; current={self.boot_id}",
                )
        elif self.args.mode == "c":
            if re.search(r"authentication failure|FAILED LOGIN|Login incorrect", text, re.I):
                self.add("journal.auth-failure", PASS, "login rejection recorded")
            else:
                # login/PAM may not write failed attempts to the journal;
                # the serial transcript and the offline locked shadow are the
                # required evidence.  Do not turn this into a PASS/FAIL claim.
                self.evidence["journal-auth-note"] = "login rejection not logged; serial + offline shadow used"
            dbus_ok = ("dbus-broker" in text or "D-Bus System Message Bus" in text) and not re.search(
                r"dbus-broker[^\n]*(?:Failed|ERROR)", text
            )
            if dbus_ok:
                self.add("journal.dbus", PASS, "dbus-broker present without failure")
            else:
                self.fail("journal.dbus", "dbus-broker missing or failed")
            if "Started User Login Management" in text:
                self.add("journal.logind", PASS, "logind started")
            else:
                self.fail("journal.logind", "logind start not found")
            if self.journal_boot_id:
                self.add("journal.boot-id", PASS, self.journal_boot_id)
            else:
                self.unknown("journal.boot-id", "journal boot id unavailable")
        elif self.journal_boot_id:
            self.add("journal.boot-id", PASS, self.journal_boot_id)
        else:
            self.unknown("journal.boot-id", "journal boot id unavailable")
        if self.args.mode == "b":
            if re.search(r"New session", text):
                self.add("journal.login-session", PASS, "New session found")
            else:
                self.unknown("journal.login-session", "login session evidence not found")

    def finish(self):
        if not self.journal_text and not any(c.status == FAIL for c in self.checks):
            self.unknown("journal.verdict", "journal unavailable")
        statuses = [c.status for c in self.checks]
        verdict = FAIL if FAIL in statuses else (UNKNOWN if UNKNOWN in statuses else PASS)
        summary = {
            "tool": "ladentra-smoke",
            "version": "1",
            "mode": self.args.mode,
            "verdict": verdict,
            "started": now_iso(),
            "image": str(self.args.image),
            "image_sha256": sha256_file(self.args.image) if self.args.image.is_file() else None,
            "overlay": str(self.vm.overlay) if self.vm else None,
            "ovmf_vars": str(self.vm.vars) if self.vm else None,
            "credential_injected": self.credential_injected,
            "results_dir": str(self.run_dir),
            "boot_seconds": self.boot_seconds,
            "shutdown_seconds": self.shutdown_seconds,
            "checks": [c.as_dict() for c in self.checks],
            "evidence": self.evidence,
            "c1_metrics": self.c1_metrics,
            "c2_corpus": self.c2_corpus,
            "reasons": [f"{c.name}: {c.detail}" for c in self.checks if c.status in (FAIL, UNKNOWN)],
        }
        (self.run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(f"ladentra-smoke: {verdict} mode={self.args.mode} "
              f"boot={self.boot_seconds if self.boot_seconds is not None else 'NA'} "
              f"shutdown={self.shutdown_seconds if self.shutdown_seconds is not None else 'NA'} "
              f"results={self.run_dir}")
        for reason in summary["reasons"]:
            print(f"  {reason}")
        return 0 if verdict == PASS else (3 if verdict == UNKNOWN else 1)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Ladentra OS smoke test")
    ap.add_argument("--image", type=Path, required=True, help="immutable raw disk image")
    ap.add_argument("--mode", choices=("a", "b", "c"), required=True)
    ap.add_argument("--results-dir", type=Path, default=Path("build/smoke-results"))
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--password-file", type=Path)
    ap.add_argument("--root-password-hash-file", type=Path,
                    help="external hashed root credential passed via QEMU fw_cfg")
    ap.add_argument("--expect-verity", action="store_true",
                    help="require /usr to be backed by /dev/mapper/usr and dm-verity")
    ap.add_argument("--expected-usrhash", default=None,
                    help="expected 64-hex usrhash for --expect-verity")
    ap.add_argument("--expect-empty-state", action="store_true",
                    help="add empty-state sysusers/tmpfiles/firstboot/factory checks")
    ap.add_argument("--root-fstype", choices=("ext4", "btrfs"), default="ext4",
                    help="expected root filesystem type")
    ap.add_argument("--offline-evidence", action="store_true",
                    help="extract the root partition from the overlay and check persisted state")
    ap.add_argument("--overlay", type=Path,
                    help="reuse this existing QCOW2 overlay instead of creating one")
    ap.add_argument("--ovmf-vars-state", type=Path,
                    help="reuse this existing writable OVMF_VARS instead of copying the template")
    ap.add_argument("--recovery-check", action="store_true",
                    help="add interrupted-first-boot recovery checks")
    ap.add_argument("--persistence-marker-etc", default="/etc/ladentra-persistence-test")
    ap.add_argument("--persistence-marker-var", default="/var/lib/ladentra/persistence-test")
    ap.add_argument("--persistence-marker-home", default="/home/ladentra-persistence-test")
    ap.add_argument("--persistence-comment-prefix", default="LADENTRA_OE_A_PERSISTENCE")
    ap.add_argument("--persistence-create", type=Path,
                    help="create persistence markers/login.defs change and write state JSON")
    ap.add_argument("--persistence-check", type=Path,
                    help="verify persistence state JSON and rerun sysusers/tmpfiles safely")
    ap.add_argument("--previous-boot-id", default=None,
                    help="expected previous boot ID for a persistence second boot")
    ap.add_argument("--expected-machine-id", default=None,
                    help="expected stable machine-id for a persistence second boot")
    ap.add_argument("--expected-root-hash-sha256", default=None,
                    help="expected SHA-256 of the root shadow field without re-injection")
    ap.add_argument("--boot-timeout", type=float, default=90)
    ap.add_argument("--shutdown-timeout", type=float, default=45)
    ap.add_argument("--max-shutdown", type=float, default=30)
    ap.add_argument("--command-timeout", type=float, default=20)
    ap.add_argument("--shutdown-method", choices=("poweroff", "systemctl poweroff"), default="poweroff")
    ap.add_argument("--expect-bash", default=None, help="optional substring of installed bash version")
    ap.add_argument("--expect-readline", default=None, help="optional substring of installed readline version")
    ap.add_argument("--qemu-binary", default=DEFAULT_QEMU)
    ap.add_argument("--qemu-img", default=DEFAULT_QEMU_IMG)
    ap.add_argument("--ovmf-code", type=Path, default=Path(os.environ.get("LADENTRA_OVMF_CODE", DEFAULT_OVMF_CODE)))
    ap.add_argument("--ovmf-vars", type=Path, default=Path(os.environ.get("LADENTRA_OVMF_VARS", DEFAULT_OVMF_VARS)))
    ap.add_argument("--c1-metrics-output", type=Path, default=None,
                    help="write FS0-C1 steady-state CPU/RAM/space metrics JSON")
    ap.add_argument("--expected-root-option", default=None,
                    help="require this substring in the root mount options")
    ap.add_argument("--c2-corpus-mode", choices=("create", "check"), default=None,
                    help="create or verify the FS0-C2 compression corpus")
    ap.add_argument("--c2-corpus-state", type=Path, default=None)
    ap.add_argument("--c2-corpus-output", type=Path, default=None)
    ap.add_argument("--require-session-marker", action="store_true")
    ap.add_argument("--keep-workdir", action="store_true")
    args = ap.parse_args(argv)
    if args.mode == "b" and not args.password_file:
        ap.error("--password-file is required for mode b")
    if args.root_password_hash_file and not args.root_password_hash_file.is_file():
        ap.error(f"root password hash file not found: {args.root_password_hash_file}")
    if args.expect_verity and not args.expected_usrhash:
        ap.error("--expected-usrhash is required with --expect-verity")
    if not args.ovmf_code.is_file():
        ap.error(f"OVMF code not found: {args.ovmf_code}")
    if not args.ovmf_vars.is_file():
        ap.error(f"OVMF vars not found: {args.ovmf_vars}")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        return SmokeTest(args).run()
    except SmokeError as exc:
        print(f"ladentra-smoke: FAIL {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
