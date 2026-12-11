#!/usr/bin/env python3
"""Windows-side VBox serial probe/login (run with Windows python.exe)."""
import re, socket, subprocess, sys, time, pathlib

VM = "Ladentra-U07A-Test"
VBM = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
PW = pathlib.Path(r"C:\Users\user\ladentra-u07a-test\test-password.txt").read_text().strip() if pathlib.Path(r"C:\Users\user\ladentra-u07a-test\test-password.txt").exists() else sys.argv[1]
PORT = 45101

def vbm(*args):
    r = subprocess.run([VBM, *args], capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr)

class Serial:
    def __init__(self):
        self.buf = ""
        self.sock = None
    def connect(self, timeout=180):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                self.sock = socket.create_connection(("127.0.0.1", PORT), timeout=5)
                self.sock.settimeout(2)
                return True
            except OSError:
                time.sleep(2)
        return False
    def pump(self, seconds=3):
        end = time.time() + seconds
        while time.time() < end:
            try:
                d = self.sock.recv(65536)
                if d:
                    self.buf += d.decode("utf-8", "ignore")
                    end = time.time() + 1.0
            except socket.timeout:
                pass
        # strip ANSI CSI/OSC crudely (chunk boundaries may split; acceptable for probe)
        self.buf = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.buf)
        self.buf = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", self.buf)
        self.buf = self.buf.replace("\r\n", "\n").replace("\r", "\n")
        return self.buf
    def wait_for(self, pattern, timeout=180, start=0):
        rx = re.compile(pattern)
        end = time.time() + timeout
        while time.time() < end:
            m = rx.search(self.buf[start:])
            if m: return start + m.start(), start + m.end()
            self.pump(2)
        raise TimeoutError(f"timeout waiting {pattern}; tail={self.buf[-600:]!r}")
    def send_line(self, line):
        self.sock.sendall((line + "\n").encode())
    def login(self):
        self.send_line("")  # nudge console to emit a prompt (shell or login)
        self.pump(3)
        if re.search(r"\[root@[^\n]*#", self.buf):
            return  # shell session already active on this console
        s, e = self.wait_for(r"login:\s*$", 240)
        self.send_line("root"); time.sleep(1)
        self.wait_for(r"Password:\s*$", 30, start=e)
        time.sleep(1)
        self.send_line(PW)
        self.wait_for(r"\[root@[^\n]*#", 60, start=e)
    def wait_idle(self, quiet=1.5):
        last = len(self.buf); t0 = time.time()
        while time.time() - t0 < 30:
            self.pump(1)
            if len(self.buf) == last and time.time() - t0 > quiet:
                return
            last = len(self.buf)
    def cmd(self, name, command, timeout=180):
        self.wait_idle()
        token = f"__U07A_{int(time.time()*1000):x}__"
        start = len(self.buf)
        self.send_line(f"echo {token}B; {{ {command}; }} 2>&1; echo {token}E rc=$?")
        end = time.time() + timeout
        out = ""
        while time.time() < end:
            self.pump(2)
            seg = self.buf[start:]
            m = re.search(rf"{token}B\n(.*)\n{token}E rc=(\d+)", seg, re.S)
            if m:
                out = m.group(1); rc = int(m.group(2)); break
        else:
            raise TimeoutError(f"command {name} timeout; tail={self.buf[-1500:]!r}")
        print(f"--- {name} rc={rc}\n{out[-3000:]}", flush=True)
        self.wait_for(r"\[root@[^\n]*#", 30, start=start)
        return out, rc

def main():
    rc, out = vbm("showvminfo", VM, "--machinereadable")
    state = re.search(r'VMState="([^"]+)"', out)
    print("state:", state.group(1) if state else "?")
    if not state or state.group(1) != "running":
        rc, out = vbm("startvm", VM, "--type", "headless")
        print("startvm rc", rc, out[-300:])
    s = Serial()
    assert s.connect(180), "serial connect failed"
    s.login()
    print("LOGIN_OK")
    s.cmd("tools", "ls -l /boot/EFI/Linux/; ls /usr/lib/boot/ 2>&1; journalctl -b --no-pager 2>/dev/null | grep -iE 'autolink|bootctl|sysupdate' | head -20; /opt/ladentra/updater/ladentra-update status 2>&1 | grep -E 'rollback_available|rollback_entry|accepted_counter|running_slot'; echo ESPCHECK_DONE")
    s.cmd("poweroff", "systemctl poweroff; echo POWEROFF_SENT")
    time.sleep(3)
    for _ in range(30):
        rc, out = vbm("showvminfo", VM, "--machinereadable")
        if 'VMState="poweroff"' in out:
            print("VM_POWEROFF_OK"); break
        time.sleep(2)
    try: s.sock.close()
    except Exception: pass
    print("VBOX_PROBE_DONE")

if __name__ == "__main__":
    main()
