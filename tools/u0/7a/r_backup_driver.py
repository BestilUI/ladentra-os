#!/usr/bin/env python3
"""U0-7A-R disposable backup/restore driver. Windows python.
Modes: seed = boot, create data markers, clean poweroff.
verify = boot (restored), login, check markers/machine-id, clean poweroff."""
import pathlib, re, socket, subprocess, sys, time
VM = "Ladentra-U07A-R-Test"
VBM = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
PW = pathlib.Path(r"C:\Users\user\ladentra-u07a-r-test\test-password.txt").read_text().strip()
OUT = pathlib.Path(r"\\wsl.localhost\archlinux\home\vladislav\Ladentra\build\u0\7a\r-backup-summary.txt")
lines = []
def log(s):
    print(s, flush=True); lines.append(s); OUT.write_text("\n".join(lines) + "\n")
def vbm(*a):
    r = subprocess.run([VBM, *a], capture_output=True, text=True, timeout=180)
    return r.returncode, r.stdout + r.stderr
def vm_state():
    rc, out = vbm("showvminfo", VM, "--machinereadable")
    m = re.search(r'VMState="([^"]+)"', out)
    return m.group(1) if m else "?"
class Serial:
    def __init__(self):
        self.buf = ""; self.sock = None
    def connect(self, timeout=240):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                self.sock = socket.create_connection(("127.0.0.1", 45102), timeout=5)
                self.sock.settimeout(2); return True
            except OSError:
                time.sleep(2)
        return False
    def pump(self, seconds=3):
        end = time.time() + seconds
        while time.time() < end:
            try:
                d = self.sock.recv(65536)
                if d:
                    self.buf += d.decode("utf-8", "ignore"); end = time.time() + 1.0
            except socket.timeout:
                pass
        self.buf = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.buf)
        self.buf = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", self.buf)
        self.buf = self.buf.replace("\r\n", "\n").replace("\r", "\n")
        return self.buf
    def send_line(self, line):
        self.sock.sendall((line + "\n").encode())
    def cmd(self, name, command, timeout=300):
        token = f"__R{int(time.time()*1000):x}__"
        start = len(self.buf)
        self.send_line(f"echo {token}B; {{ {command}; }} 2>&1; echo {token}E rc=$?")
        end = time.time() + timeout
        while time.time() < end:
            self.pump(2)
            m = re.search(rf"{token}B\n(.*)\n{token}E rc=(\d+)", self.buf[start:], re.S)
            if m:
                log(f"--- {name} rc={m.group(2)}\n{m.group(1)[-2500:]}")
                return m.group(1), int(m.group(2))
        raise TimeoutError(f"cmd {name} timeout tail={self.buf[-1200:]!r}")
def login_stepwise(s):
    for _ in range(5):
        s.pump(3)
        if re.search(r"\[root@[^\n]*#", s.buf[-2000:]):
            return
        s.send_line(""); s.pump(3)
        if re.search(r"\[root@[^\n]*#", s.buf[-2000:]):
            return
        if "login:" in s.buf[-2000:]:
            s.send_line("root"); s.pump(4)
            if "Password" in s.buf[-2000:]:
                s.send_line(PW); s.pump(6)
                if re.search(r"\[root@[^\n]*#", s.buf[-2000:]):
                    return
    raise TimeoutError("login failed tail=" + repr(s.buf[-800:]))
mode = sys.argv[1]
assert mode in ("seed", "verify")
if vm_state() == "running":
    log("VM already running (previous seed session); attaching to console")
elif vm_state() == "poweroff":
    rc, out = vbm("startvm", VM, "--type", "headless")
    log(f"startvm rc={rc}")
else:
    raise AssertionError(vm_state())
s = Serial(); assert s.connect(240), "serial connect failed"
login_stepwise(s); log("LOGIN_OK")
if mode == "seed":
    out, rc = s.cmd("seed", "echo U07AR_MARKER_VARLIB > /var/lib/u07a-r-marker.txt; echo U07AR_MARKER_ROOT > /root/u07a-r-marker.txt; mkdir -p /home/u07a-r && echo U07AR_MARKER_HOME > /home/u07a-r/data.txt; sync; cat /etc/machine-id; cat /var/lib/u07a-r-marker.txt; cat /proc/cmdline; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); echo SEED_DONE")
    assert "SEED_DONE" in out and "U07AR_MARKER_VARLIB" in out
else:
    out, rc = s.cmd("verify", "cat /proc/cmdline; cat /etc/machine-id; cat /var/lib/u07a-r-marker.txt /root/u07a-r-marker.txt /home/u07a-r/data.txt; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); echo VERIFY_DONE")
    assert "usrhash=88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb" in out, "O-F usrhash"
    assert "U07AR_MARKER_VARLIB" in out and "U07AR_MARKER_ROOT" in out and "U07AR_MARKER_HOME" in out
    assert "VERIFY_DONE" in out
s.send_line("systemctl poweroff"); time.sleep(3)
for _ in range(60):
    if vm_state() == "poweroff":
        break
    time.sleep(2)
log(f"FINAL_STATE mode={mode} state={vm_state()}")
assert vm_state() == "poweroff"
log(f"R_BACKUP_{mode.upper()}_OK")
