#!/usr/bin/env python3
"""Fake QEMU used by the smoke-test self-tests.

Creates the same serial/QMP Unix sockets as QEMU and speaks a small scripted
guest shell.  It never boots a kernel and never touches a real disk.
"""

import json
import os
import re
import select
import signal
import socket
import sys
import time

SCENARIO = os.environ.get("FAKE_QEMU_SCENARIO", "good")
STATE = os.environ.get("FAKE_QEMU_STATE")
MODE = "a"
FAKE_USRHASH = "0123456789abcdef" * 4


def parse_paths(argv):
    global MODE
    serial = qmp = None
    for i, arg in enumerate(argv):
        if arg == "-chardev":
            m = re.search(r"path=([^,]+)", argv[i + 1])
            if m:
                serial = m.group(1)
        elif arg == "-qmp":
            qmp = argv[i + 1].split("unix:", 1)[1].split(",", 1)[0]
        elif arg == "-name" and i + 1 < len(argv):
            name = argv[i + 1]
            if name.endswith("-b"):
                MODE = "b"
            elif name.endswith("-c"):
                MODE = "c"
            else:
                MODE = "a"
    if not serial or not qmp:
        sys.exit("fake-qemu: socket paths missing")
    return serial, qmp


def main():
    serial_path, qmp_path = parse_paths(sys.argv[1:])
    if STATE:
        try:
            with open(STATE + ".pid", "w") as f:
                f.write(str(os.getpid()))
        except OSError:
            pass
    sl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sl.bind(serial_path); sl.listen(1)
    ql = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ql.bind(qmp_path); ql.listen(1)
    sl.settimeout(5); ql.settimeout(5)
    try:
        serial, _ = sl.accept()
        qmp, _ = ql.accept()
    except socket.timeout:
        return 2
    serial.setblocking(False); qmp.setblocking(False)
    serial_buf = b""
    qmp_buf = b""
    qmp.sendall(b'{"QMP": {"version": {"qemu": {"micro": 0, "minor": 0, "major": 11}}, "capabilities": []}}\r\n')

    def ssend(text, fragmented=False):
        if fragmented and SCENARIO == "fragment":
            data = text.encode()
            for i in range(0, len(data), 7):
                serial.sendall(data[i:i + 7])
                time.sleep(0.002)
        else:
            serial.sendall(text.encode())

    def qsend(payload):
        qmp.sendall((json.dumps(payload) + "\r\n").encode())

    def exit_guest(rc=0):
        if SCENARIO == "qemu_exit_nonzero":
            rc = 7
        if SCENARIO == "shutdown_hang":
            while True:
                time.sleep(0.2)
        time.sleep(0.15)
        sys.exit(rc)

    def shutdown_event():
        if SCENARIO == "no_qmp":
            return
        guest = SCENARIO != "qmp_guest_false"
        qsend({"timestamp": {"seconds": int(time.time()), "microseconds": 0},
               "event": "SHUTDOWN", "data": {"guest": guest, "reason": "guest-shutdown"}})

    def complete_shutdown():
        ssend("\r\n[  OK  ] Stopping Serial Getty on ttyS0...\r\n")
        ssend("[  OK  ] Stopped Serial Getty on ttyS0.\r\n")
        ssend("[  OK  ] Reached target System Power Off.\r\n")
        shutdown_event()
        ssend("reboot: Power down\r\n")
        exit_guest()

    if SCENARIO == "serial_loss":
        serial.close()
        while True:
            time.sleep(0.2)

    if SCENARIO == "boot_timeout":
        ssend("Booting...\r\n")
        while True:
            time.sleep(0.2)

    ssend("\r\nBooting Ladentra...\r\n", True)
    if SCENARIO != "sparse_serial":
        ssend("[  OK  ] Reached target Multi-User System.\r\n", True)
        ssend("[  OK  ] Started Serial Getty on ttyS0.\r\n", True)
    ssend("Arch Linux 7.3.7-arch1-1 (ttyS0)\r\n\r\nlogin:")

    def handle_line(line):
        text = line.decode("utf-8", "replace").strip("\r\n")
        if MODE == "a":
            return
        if text == "root":
            handle_line.awaiting_password = True
            ssend("\r\nPassword: ")
            return
        if not getattr(handle_line, "authenticated", False):
            if MODE == "c" or SCENARIO == "auth_fail":
                handle_line.awaiting_password = False
                ssend("\r\nLogin incorrect\r\n\r\nlogin:")
                return
            handle_line.authenticated = True
            ssend(f"\r\n[root@archlinux ~]# ")
            return
        if text in ("poweroff", "systemctl poweroff"):
            complete_shutdown()
            return
        m = re.search(r"__SMOKE_BEGIN_([0-9a-f]+)__", text)
        if not m:
            ssend("\r\n[root@archlinux ~]# ")
            return
        ident = m.group(1)
        # Simulate terminal echo of the command, including the markers, so
        # the parser must not accept echoed markers as command output.
        ssend(f"\r\n[root@archlinux ~]# {text}\r\n")
        cmd = text
        rc = 0
        if SCENARIO == "nonzero" and "uname -r" in cmd:
            rc = 1
        if SCENARIO == "bad_output" and "uname -r" in cmd:
            rc = 0
        out = ""
        if "id -u" in cmd:
            out = "0"
        elif "cat /proc/sys/kernel/random/boot_id" in cmd:
            out = os.environ.get("FAKE_BOOT_ID", "0123456789abcdef0123456789abcdef")
        elif "/etc/os-release" in cmd:
            if SCENARIO == "bad_output":
                out = "NAME=\"Wrong OS\"\nID=wrong"
            else:
                out = 'NAME="Ladentra OS"\nPRETTY_NAME="Ladentra OS (Development)"\nID=ladentra\nID_LIKE=arch'
        elif "uname -r" in cmd:
            out = "7.3.7-arch1-1"
        elif "/proc/1/comm" in cmd:
            out = "systemd"
        elif "test -d /sys/firmware/efi" in cmd:
            out = "EFI_OK"
        elif "bootctl status" in cmd:
            out = "System:\n    Firmware: UEFI\nBoot Loader:\n    systemd-boot"
            if SCENARIO != "boot_uki_missing":
                out += "\nCurrent Entry: ladentra-7.3.7-arch1-1.efi"
        elif "multi-user.target" in cmd:
            out = "active"
        elif "serial-getty@ttyS0" in cmd:
            out = "active"
        elif "systemd-journald" in cmd:
            out = "active"
        elif "--failed" in cmd:
            out = ""
        elif "findmnt" in cmd:
            usr = "/usr /dev/vda2 erofs ro,relatime"
            if SCENARIO == "usr_wrong_fs":
                usr = "/usr /dev/vda2 ext4 rw,relatime"
            elif SCENARIO == "usr_writable":
                usr = "/usr /dev/vda2 erofs rw,relatime"
            elif SCENARIO in ("verity_good", "verity_mismatch"):
                usr = "/usr /dev/mapper/usr erofs ro,relatime"
            elif SCENARIO == "verity_missing":
                usr = "/usr /dev/vda2 erofs ro,relatime"
            out = f"/ /dev/vda4 ext4 rw,relatime\n/var /dev/vda4 ext4 rw,relatime\n{usr}\nFINDMNT_DONE"
        elif "readlink /bin" in cmd:
            out = "bin=usr/bin\nsbin=usr/bin\nlib=usr/lib\nlib64=usr/lib64"
            if SCENARIO == "merged_usr_bad":
                out = "bin=bin\nsbin=bin\nlib=lib\nlib64=lib"
        elif "touch /usr" in cmd:
            out = "WRITE_REJECTED\nNO_WRITE_LEFTOVER"
            if SCENARIO == "usr_writable":
                out = "WRITE_UNEXPECTED"
        elif "usrhash" in cmd:
            if SCENARIO == "verity_good":
                out = f"usrhash={FAKE_USRHASH}\n0 177027 verity 1 254:2 254:3 4096 4096 177027 1 sha256 {FAKE_USRHASH} 00\n0 177027 V"
            elif SCENARIO == "verity_mismatch":
                out = f"usrhash={'f' * 64}\n0 177027 verity 1 254:2 254:3 4096 4096 177027 1 sha256 {'f' * 64} 00\n0 177027 V"
            elif SCENARIO == "verity_missing":
                out = ""
            else:
                out = ""
        elif "logger -t ladentra-smoke" in cmd:
            marker = re.search(r"LADENTRA_SMOKE_[0-9a-f]+", cmd)
            out = marker.group(0) if marker else "MARKER_MISSING"
        elif "ladentra-smoke-$$" in cmd:
            out = "LADENTRA_SMOKE_VAR\nVARFILE_OK"
        elif "bash --version" in cmd:
            out = "GNU bash, version 5.3.20(1)-release\nbash 5.3.20-3\nreadline 8.3.6-3"
        elif "_rl_pending_eof" in cmd:
            out = "READLINE_SYMBOL_OK\nBASH_SYMBOL_OK"
        elif text.startswith("true") or True:
            out = "OK" if SCENARIO != "bad_output" else "WRONG"
        ssend("\r\n__SMOKE_BEGIN_" + ident + "__\r\n")
        ssend(out + "\r\n")
        ssend(f"__SMOKE_END_{ident}__ rc={rc}\r\n")
        ssend("[root@archlinux ~]# ")

    while True:
        r, _, _ = select.select([serial, qmp], [], [], 0.1)
        if serial in r:
            try:
                data = serial.recv(65536)
            except BlockingIOError:
                data = b""
            if not data:
                return 0
            serial_buf += data
            while b"\n" in serial_buf:
                line, serial_buf = serial_buf.split(b"\n", 1)
                if line.strip() or (MODE == "c" and getattr(handle_line, "awaiting_password", False)):
                    handle_line(line)
        if qmp in r:
            try:
                data = qmp.recv(65536)
            except BlockingIOError:
                data = b""
            if not data:
                return 0
            qmp_buf += data
            while b"\n" in qmp_buf:
                line, qmp_buf = qmp_buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                if msg.get("execute") == "system_powerdown":
                    ssend("\r\n[  OK  ] Power key pressed.\r\n")
                    complete_shutdown()
                elif msg.get("execute") == "qmp_capabilities":
                    qsend({"return": {}})
                elif "id" in msg:
                    qsend({"return": {}, "id": msg["id"]})


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenPipeError, ConnectionResetError):
        sys.exit(0)
