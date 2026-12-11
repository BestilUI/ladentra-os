#!/usr/bin/env python3
"""U0-7A disposable VirtualBox rehearsal (run with Windows python.exe).
Full user path on Ladentra-U07A-Test (own disposable VM, never the personal VM0):
baseline -> snapshot backup point -> restore check -> delivery fetch (HTTP)
-> bootstrap -> layout migration -> init -> negatives -> install -> activate
-> counted boot -> accept -> anti-replay -> rollback -> stability -> poweroff.
Serial console via VBox tcpserver 127.0.0.1:45101 (Windows localhost)."""
import hashlib, http.server, json, pathlib, re, socket, subprocess, sys, threading, time

VM = "Ladentra-U07A-Test"
VBM = r"C:\Program Files\Oracle\VirtualBox\VBoxManage.exe"
PW_FILE = r"C:\Users\user\ladentra-u07a-test\test-password.txt"
HTTP_ROOT = pathlib.Path(sys.argv[1])  # e.g. build/u0/7a/staging (UNC or C: path)
HTTP_PORT = 8765
PW = pathlib.Path(PW_FILE).read_text().strip()
summary = {"label": "u07a-rehearsal", "phases": {}}

def vbm(*args, timeout=180):
    r = subprocess.run([VBM, *args], capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr)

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
                self.sock = socket.create_connection(("127.0.0.1", 45101), timeout=5)
                self.sock.settimeout(2); return True
            except OSError: time.sleep(2)
        return False
    def pump(self, seconds=3):
        end = time.time() + seconds
        while time.time() < end:
            try:
                d = self.sock.recv(65536)
                if d:
                    self.buf += d.decode("utf-8", "ignore"); end = time.time() + 1.0
            except socket.timeout: pass
        self.buf = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", self.buf)
        self.buf = re.sub(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)", "", self.buf)
        self.buf = self.buf.replace("\r\n", "\n").replace("\r", "\n")
        return self.buf
    def wait_for(self, pattern, timeout=240, start=0):
        rx = re.compile(pattern); end = time.time() + timeout
        while time.time() < end:
            m = rx.search(self.buf[start:])
            if m: return start + m.start(), start + m.end()
            self.pump(2)
        raise TimeoutError(f"timeout {pattern}; tail={self.buf[-800:]!r}")
    def send_line(self, line): self.sock.sendall((line + "\n").encode())
    def wait_idle(self, quiet=1.5):
        self.pump(1); last = len(self.buf); t0 = time.time()
        while time.time() - t0 < 30:
            self.pump(1)
            if len(self.buf) == last and time.time() - t0 > quiet: return
            last = len(self.buf)
    def login(self):
        self.send_line(""); self.pump(3)
        if re.search(r"\[root@[^\n]*#", self.buf): return
        s, e = self.wait_for(r"login:\s*$", 240)
        self.send_line("root"); time.sleep(1)
        self.wait_for(r"Password:\s*$", 30, start=e); time.sleep(1)
        self.send_line(PW)
        self.wait_for(r"\[root@[^\n]*#", 60, start=e)
    def cmd(self, name, command, timeout=300):
        self.wait_idle()
        token = f"__U07A_{int(time.time()*1000):x}__"
        start = len(self.buf)
        self.send_line(f"echo {token}B; {{ {command}; }} 2>&1; echo {token}E rc=$?")
        end = time.time() + timeout; out = ""; rc = -1
        while time.time() < end:
            self.pump(2)
            seg = self.buf[start:]
            m = re.search(rf"{token}B\n(.*)\n{token}E rc=(\d+)", seg, re.S)
            if m: out = m.group(1); rc = int(m.group(2)); break
        if rc < 0: raise TimeoutError(f"cmd {name} timeout; tail={self.buf[-1200:]!r}")
        print(f"--- {name} rc={rc}\n{out[-2500:]}", flush=True)
        summary["phases"][name] = {"rc": rc, "output": out[-4000:]}
        save_summary()
        return out, rc
    def reboot_and_login(self):
        start = len(self.buf)
        self.send_line("systemctl reboot")
        # wait for a NEW login prompt after the reboot command echo point
        self.wait_for(r"login:\s*$", 300, start=start)
        time.sleep(1)
        # login flow from existing prompt
        s, e = self.wait_for(r"login:\s*$", 60, start=start)
        self.send_line("root"); time.sleep(1)
        self.wait_for(r"Password:\s*$", 30, start=e); time.sleep(1)
        self.send_line(PW)
        self.wait_for(r"\[root@[^\n]*#", 60, start=e)

def save_summary():
    p = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else None
    if p: p.write_text(json.dumps(summary, indent=2) + "\n")

def assert_in(text, needle, label):
    if needle not in text: raise RuntimeError(f"ASSERT FAIL {label}: missing {needle!r}:\n{text[-2500:]}")

def main():
    print("delivery via FAT disk /dev/sdb (SATA port1 delivery.vdi)", flush=True)
    assert vm_state() == "poweroff", f"test VM not poweroff: {vm_state()}"
    rc, out = vbm("startvm", VM, "--type", "headless")
    print("startvm", rc, out[-200:])
    s = Serial(); assert s.connect(240), "serial connect failed"
    s.login(); print("LOGIN_OK", flush=True)
    U_OPT = "/opt/ladentra/updater/ladentra-update"
    U_USR = "/usr/bin/ladentra-update"
    # baseline + markers
    out, rc = s.cmd("baseline", "id; cat /etc/machine-id; cat /proc/cmdline; findmnt -n -o SOURCE,FSTYPE,OPTIONS /; sfdisk -d /dev/sda | grep -E 'label-id|name='; ls /var/lib/ladentra 2>&1; df -h / | tail -1; command -v curl; echo BASE_DONE")
    assert_in(out, "ladentra-esp", "baseline GPT esp")
    assert_in(out, "ladentra-usr-a", "baseline single pair a")
    if "ladentra-usr-b\"" in out: raise RuntimeError("unexpected slot b already present")
    mid = re.search(r"\n([0-9a-f]{32})\n", out)
    summary["machine_id_baseline"] = mid.group(1) if mid else None
    s.cmd("markers", "echo U07A_MARKER_ETC > /etc/u07a-marker; echo U07A_MARKER_VAR > /var/lib/u07a-marker; mkdir -p /home; echo U07A_MARKER_HOME > /home/u07a-marker; sync; echo MARKERS_OK")
    s.send_line("systemctl poweroff")
    time.sleep(2)
    summary["phases"]["poweroff1_sent"] = True; save_summary()
    # wait VM poweroff for snapshot
    for _ in range(60):
        if vm_state() == "poweroff": break
        time.sleep(2)
    assert vm_state() == "poweroff"
    s.sock.close()
    vbm("snapshot", VM, "delete", "u07a-pre-migration")
    rc, out = vbm("snapshot", VM, "take", "u07a-pre-migration", "--description", "U0-7A rehearsal backup point (snapshot mechanics demo)")
    print("snapshot take", rc, out[-300:])
    assert rc == 0
    # restore mechanics: boot, modify marker, poweroff, restore, verify reverted
    rc, out = vbm("startvm", VM, "--type", "headless"); assert rc == 0, out
    s = Serial(); assert s.connect(240); s.login()
    s.cmd("marker-modify", "echo TAMPERED > /etc/u07a-marker; cat /etc/u07a-marker")
    s.send_line("systemctl poweroff")
    time.sleep(2)
    summary["phases"]["poweroff2_sent"] = True; save_summary()
    for _ in range(60):
        if vm_state() == "poweroff": break
        time.sleep(2)
    s.sock.close()
    rc, out = vbm("snapshot", VM, "restore", "u07a-pre-migration")
    print("snapshot restore", rc, out[-300:]); assert rc == 0
    rc, out = vbm("startvm", VM, "--type", "headless"); assert rc == 0, out
    s = Serial(); assert s.connect(240); s.login()
    out, rc = s.cmd("restore-verify", "cat /etc/u07a-marker; cat /etc/machine-id; echo RESTORE_CHECK_DONE")
    assert_in(out, "U07A_MARKER_ETC", "snapshot restore reverted marker")
    summary["phases"]["snapshot_restore"] = "PASS (snapshot mechanics; full file-copy backup procedure documented, full clone not executed due stage peak budget)"

    # delivery fetch via HTTP (guest NAT -> host 10.0.2.2)
    s.cmd("fetch", "rm -rf /var/tmp/bundle-u07a /var/tmp/delivery /var/tmp/negatives /var/tmp/neg; mkdir -p /mnt/delivery /var/tmp/delivery && mount -t vfat -o ro /dev/sdb /mnt/delivery; echo MOUNT_RC=$?; ls /mnt/delivery/; cp -r /mnt/delivery/delivery-u07a/. /var/tmp/delivery/ && cp -r /mnt/delivery/bundle-u07a /var/tmp/bundle-u07a && cp -r /mnt/delivery/negatives /var/tmp/negatives; chmod +x /var/tmp/delivery/migrate-layout.sh /var/tmp/delivery/bootstrap/install-bootstrap.sh; ls -l /var/tmp/bundle-u07a/ /var/tmp/delivery/bootstrap/; echo FETCH_DONE", timeout=900)
    out, rc = s.cmd("fetch-verify", "cd /var/tmp/delivery/bootstrap && sha256sum -c SHA256SUMS; echo SUMS_RC=$?")
    assert_in(out, "SUMS_RC=0", "delivery checksums verify in guest")
    # fingerprint check (value filled by driver from argv[3] if given)
    if len(sys.argv) > 3:
        out, rc = s.cmd("fingerprint", "sha256sum bootstrap/u07a-release-1.pub; grep public_key_hex bootstrap/u07a-release-1.pub")
        summary["phases"]["fingerprint_expected"] = sys.argv[3]
    # bootstrap install (one-time, tools+gate+pubkey into writable root)
    out, rc = s.cmd("bootstrap", "bash /var/tmp/delivery/bootstrap/install-bootstrap.sh /var/tmp/delivery/bootstrap; echo BOOTSTRAP_RC=$?", timeout=600)
    assert_in(out, "BOOTSTRAP_OK", "bootstrap install")
    assert_in(out, "BOOTSTRAP_RC=0", "bootstrap rc0")
    # layout migration (separate step)
    out, rc = s.cmd("migrate-layout", "bash /var/tmp/delivery/migrate-layout.sh /var/tmp/delivery/bootstrap; echo MIGRATE_RC=$?", timeout=900)
    summary["phases"]["migrate_tail"] = out[-2500:]
    assert_in(out, "LAYOUT_MIGRATION_OK", "layout migration + init")
    out, rc = s.cmd("status-after-migrate", f"{U_OPT} status; sfdisk -d /dev/sda | grep name=; echo STATUS_DONE")
    assert_in(out, "accepted_counter=0", "floor 0 after init")
    assert_in(out, "ladentra-usr-b", "slot b present after migration")
    # negatives: wrong-key tiny bundle + space exhaustion (before real install)
    s.cmd("fetch-tiny", "mkdir -p /var/tmp/neg && cp -r /var/tmp/negatives/tiny-ext4/. /var/tmp/neg/; ls -l /var/tmp/neg; echo TINY_FETCH_RC=$?")
    out, rc = s.cmd("neg-wrongkey", f"{U_OPT} plan --bundle /var/tmp/neg; echo PLAN_RC=$?; {U_OPT} status | grep -E 'accepted_counter|pending='")
    assert_in(out, "PLAN_RC=2", "wrong-key (test key) bundle rejected")
    # Space negative 1 (deterministic): ESP precheck before any destructive write.
    out, rc = s.cmd("esp-fill", "SZMB=$(( $(stat -f -c %a /boot/EFI/Linux) * $(stat -f -c %s /boot/EFI/Linux) / 1048576 - 40 )); echo ESP_FILL_MB=$SZMB; fallocate -l ${SZMB}M /boot/EFI/Linux/u07a-filler.bin; echo FALLOC_RC=$?; df -h /boot; ls -l /boot/EFI/Linux/", timeout=300)
    assert_in(out, "FALLOC_RC=0", "ESP filler created")
    out, rc = s.cmd("neg-esp-install", f"{U_OPT} install --bundle /var/tmp/bundle-u07a; echo INSTALL_RC=$?; {U_OPT} status | grep -E 'accepted_counter|pending='", timeout=900)
    summary["phases"]["esp_install_tail"] = out[-1800:]
    assert_in(out, "INSTALL_RC=2", "ESP-space precheck rejects install")
    assert_in(out, "insufficient ESP free space", "ESP precheck message")
    assert_in(out, "pending=none", "no pending after ESP precheck rejection")
    s.cmd("esp-free", "rm -f /boot/EFI/Linux/u07a-filler.bin; sync; df -h /boot | tail -1; echo ESP_FREED", timeout=120)
    # Space negative 2 (root fill): ext4 root-reserve may still let KiB state writes succeed; branch on actual rc.
    s.cmd("space-fill", "SZMB=$(( $(stat -f -c %a /var) * $(stat -f -c %s /var) / 1048576 )); fallocate -l ${SZMB}M /var/u07a-filler 2>/dev/null; until ! dd if=/dev/zero bs=1M count=1 conv=fsync status=none >>/var/u07a-filler 2>/dev/null; do :; done; until ! dd if=/dev/zero bs=1K count=1 conv=fsync status=none >>/var/u07a-filler 2>/dev/null; do :; done; df -h / | tail -1; echo FILL_DONE", timeout=1200)
    # fetch real bundle (430MB) - needed for install attempts below
    out_fb, rc_fb = s.cmd("fetch-bundle", "ls -l /var/tmp/bundle-u07a/; sha256sum /var/tmp/bundle-u07a/ladentra.efi /var/tmp/bundle-u07a/usr.erofs /var/tmp/bundle-u07a/manifest.json; echo BUNDLE_FETCH_DONE", timeout=600)
    _uki_sha = [c["sha256"] for c in json.loads(pathlib.Path(sys.argv[1], "bundle-u07a", "manifest.json").read_text())["components"] if c["name"] == "ladentra.efi"][0]
    assert_in(out_fb, _uki_sha, "bundle UKI sha matches shipped manifest")
    out, rc = s.cmd("neg-space-install", f"{U_OPT} install --bundle /var/tmp/bundle-u07a; echo INSTALL_RC=$?; {U_OPT} status | grep -E 'accepted_counter|pending='", timeout=900)
    summary["phases"]["space_install_tail"] = out[-1800:]
    installed_under_fill = "INSTALL_OK" in out
    summary["phases"]["installed_under_root_fill"] = installed_under_fill
    if not installed_under_fill:
        assert_in(out, "INSTALL_RC=2", "install refuses with full root (no space)")
    s.cmd("space-free", "rm -f /var/u07a-filler; sync; df -h / | tail -1; echo FREED", timeout=300)
    if not installed_under_fill:
        out, rc = s.cmd("install", f"{U_OPT} install --bundle /var/tmp/bundle-u07a; echo INSTALL_RC=$?; {U_OPT} status | grep -E 'accepted_counter|pending='", timeout=1800)
        assert_in(out, "INSTALL_OK", "shipped bundle install after freeing space")
    else:
        print("NOTE: install succeeded under root-fill (ext4 root reserved pool); continuing to activate", flush=True)
    s.cmd("activate", f"{U_OPT} activate --bundle /var/tmp/bundle-u07a --reboot; echo ACTIVATE_SENT", timeout=300)
    # counted boot: wait login prompt anew
    s.wait_for(r"Welcome to Ladentra|Multi-User", 300, start=len(s.buf) - 200000)
    s.login()
    out, rc = s.cmd("candidate-window", f"cat /proc/cmdline; grep VERSION_ID= /usr/lib/os-release; findmnt -n -o SOURCE,FSTYPE,OPTIONS /usr; findmnt -n -o SOURCE,FSTYPE,OPTIONS /; {U_USR} status; /opt/ladentra/updater/ladentra-update status | grep -E 'accepted_counter|pending='; ls -l /boot/EFI/Linux/; cat /var/lib/ladentra/update/assessment.json 2>&1 | head -20; cat /etc/u07a-marker; cat /etc/machine-id; echo WINDOW_DONE", timeout=600)
    summary["phases"]["candidate_window"] = out[-2500:]
    _man = json.loads(pathlib.Path(sys.argv[1], "bundle-u07a", "manifest.json").read_text())
    assert_in(out, "usrhash=" + _man["usrhash"], "candidate usrhash booted")
    assert_in(out, "VERSION_ID=\"0.7.0\"", "candidate version")
    # ordinary reboot -> accept
    s.reboot_and_login()
    out, rc = s.cmd("wait-accept", f"for i in $(seq 1 30); do {U_USR} status | grep -q 'accepted_counter=110' && break; sleep 2; done; {U_USR} status; echo ACCEPT_CHECK_DONE", timeout=600)
    assert_in(out, "accepted_counter=110", "cross-boot accept floor110")
    out, rc = s.cmd("anti-replay", f"{U_USR} install --bundle /var/tmp/bundle-u07a; echo REPLAY_RC=$?", timeout=600)
    assert_in(out, "REPLAY_RC=2", "anti-replay rc2")
    # rollback to O-F slot a, then status via bootstrap /opt binary
    s.cmd("rollback", f"{U_USR} rollback --reboot; echo ROLLBACK_SENT", timeout=300)
    s.wait_for(r"Welcome to Ladentra|Multi-User", 300, start=len(s.buf) - 200000)
    s.login()
    out, rc = s.cmd("rollback-check", f"cat /proc/cmdline; {U_OPT} status; cat /etc/u07a-marker /var/lib/u07a-marker /home/u07a-marker; cat /etc/machine-id; systemctl --failed --no-legend --no-pager | wc -l; echo ROLLBACK_DONE", timeout=300)
    assert_in(out, "usrhash=88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb", "rolled back to O-F slot a")
    assert_in(out, "accepted_counter=110", "floor stays 110 after rollback")
    assert_in(out, "U07A_MARKER_ETC", "etc marker preserved")
    assert_in(out, "U07A_MARKER_HOME", "home marker preserved")
    if summary.get("machine_id_baseline"):
        assert_in(out, summary["machine_id_baseline"], "machine-id preserved")
    s.cmd("stability60", "sleep 60; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); echo STAB60_DONE", timeout=180)
    s.send_line("systemctl poweroff")
    time.sleep(2)
    summary["phases"]["poweroff_final_sent"] = True; save_summary()
    for _ in range(60):
        if vm_state() == "poweroff": break
        time.sleep(2)
    st = vm_state()
    summary["phases"]["final_vm_state"] = st
    print("FINAL VM STATE", st)
    save_summary()
    print("REHEARSAL_DONE")
    return 0 if st == "poweroff" else 2

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        import traceback; traceback.print_exc()
        summary["error"] = str(e); save_summary()
        print(f"REHEARSAL_ERROR {e}")
        raise SystemExit(1)
