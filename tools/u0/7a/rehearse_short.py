#!/usr/bin/env python3
"""U0-7A short rehearsal with shipped attempt5 bundle: the ONLY new assertion
vs driver10 is boot-service acceptance on ordinary boot WITHOUT any manual
reconcile call (retry-window fix). Windows python."""
import importlib.util, json, pathlib, re, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[3]
specm = importlib.util.spec_from_file_location("rehearse", ROOT / "build/u0/7a/rehearse_vbox.py")
rh = importlib.util.module_from_spec(specm); specm.loader.exec_module(rh)
summary = {"label": "u07a-rehearsal-short-attempt5", "phases": {}}
rh.summary = summary
s = rh.Serial()
CAND = "218d859f98b8d65617a1651e7c61bc601506bec61eabcbeda638499a937e4582"
U_OPT = "/opt/ladentra/updater/ladentra-update"
U_USR = "/usr/bin/ladentra-update"

def assert_in(text, needle, label):
    if needle not in text:
        raise RuntimeError(f"ASSERT FAIL {label}: missing {needle!r}:\n{text[-2500:]}")

def login_stepwise():
    for attempt in range(5):
        s.pump(3)
        if re.search(r"\[root@[^\n]*#", s.buf[-2000:]):
            return
        s.send_line(""); s.pump(3)
        if re.search(r"\[root@[^\n]*#", s.buf[-2000:]):
            return
        if "login:" in s.buf[-2000:]:
            s.send_line("root"); s.pump(4)
            if "Password" in s.buf[-2000:]:
                s.send_line(rh.PW); s.pump(6)
                if re.search(r"\[root@[^\n]*#", s.buf[-2000:]):
                    return
    raise TimeoutError("stepwise login failed; tail=" + repr(s.buf[-800:]))

def reboot_login():
    off = len(s.buf)
    s.send_line("systemctl reboot")
    s.wait_for(r"login:\s*$", 300, start=off)
    login_stepwise()

try:
    rc, out = rh.vbm("showvminfo", rh.VM, "--machinereadable")
    assert 'VMState="poweroff"' in out, rh.vm_state()
    rc, out = rh.vbm("startvm", rh.VM, "--type", "headless")
    print("startvm", rc)
    assert s.connect(240), "serial connect failed"
    login_stepwise()
    print("LOGIN_OK", flush=True)
    out, rc = s.cmd("baseline", "cat /proc/cmdline; ls /var/lib/ladentra 2>&1; grep -c ladentra-usr /proc/partitions 2>/dev/null; sfdisk -d /dev/sda | grep name=; echo BASE_DONE")
    assert_in(out, "ladentra-usr-a", "single pair baseline")
    out, rc = s.cmd("fetch", "rm -rf /var/tmp/bundle-u07a /var/tmp/delivery /var/tmp/negatives /var/tmp/neg; mkdir -p /mnt/delivery /var/tmp/delivery && mount -t vfat -o ro /dev/sdb /mnt/delivery; echo MOUNT_RC=$?; cp -r /mnt/delivery/delivery-u07a/. /var/tmp/delivery/ && cp -r /mnt/delivery/bundle-u07a /var/tmp/bundle-u07a && cp -r /mnt/delivery/negatives /var/tmp/negatives; chmod +x /var/tmp/delivery/migrate-layout.sh /var/tmp/delivery/bootstrap/install-bootstrap.sh; ls -l /var/tmp/bundle-u07a/; echo FETCH_DONE", timeout=900)
    assert_in(out, "FETCH_DONE", "fetch done")
    out, rc = s.cmd("bootstrap", "bash /var/tmp/delivery/bootstrap/install-bootstrap.sh /var/tmp/delivery/bootstrap; echo BOOTSTRAP_RC=$?", timeout=600)
    assert_in(out, "BOOTSTRAP_OK", "bootstrap")
    assert_in(out, "appstate initialized (schema2)", "appstate init schema2")
    out, rc = s.cmd("migrate", "bash /var/tmp/delivery/migrate-layout.sh /var/tmp/delivery/bootstrap; echo MIGRATE_RC=$?", timeout=900)
    assert_in(out, "LAYOUT_MIGRATION_OK", "layout migration")
    assert_in(out, "accepted_counter=0", "floor0 after init")
    out, rc = s.cmd("install", f"{U_OPT} install --bundle /var/tmp/bundle-u07a; echo INSTALL_RC=$?", timeout=1800)
    assert_in(out, "INSTALL_OK", "install attempt5")
    off = len(s.buf)
    out, rc = s.cmd("activate", f"{U_OPT} activate --bundle /var/tmp/bundle-u07a --reboot; echo ACTIVATE_SENT", timeout=300)
    assert_in(out, "ACTIVATE_OK", "activate attempt5")
    s.wait_for(r"login:\s*$", 300, start=off)
    login_stepwise()
    out, rc = s.cmd("candidate-window", "cat /proc/cmdline; grep VERSION_ID= /usr/lib/os-release; /usr/bin/ladentra-update status; echo WINDOW_DONE", timeout=300)
    assert_in(out, f"usrhash={CAND}", "candidate booted")
    assert_in(out, 'VERSION_ID="0.7.0"', "candidate version")
    summary["phases"]["candidate_window"] = out[-2500:]
    # ordinary reboot: acceptance must happen via BOOT SERVICE (no manual reconcile issued by driver)
    reboot_login()
    out, rc = s.cmd("wait-accept-service", "for i in $(seq 1 90); do /usr/bin/ladentra-update status | grep -q 'accepted_counter=110' && break; sleep 2; done; /usr/bin/ladentra-update status; journalctl -b --no-pager -u ladentra-update-reconcile.service 2>&1 | tail -12; echo ACCEPT_CHECK_DONE", timeout=600)
    assert_in(out, "accepted_counter=110", "boot-service cross-boot accept (no manual reconcile)")
    assert_in(out, "pending=none", "pending cleared by boot service")
    summary["phases"]["accept_tail"] = out[-2000:]
    out, rc = s.cmd("anti-replay", "/usr/bin/ladentra-update install --bundle /var/tmp/bundle-u07a; echo REPLAY_RC=$?", timeout=900)
    assert_in(out, "REPLAY_RC=2", "anti-replay")
    off = len(s.buf)
    s.cmd("rollback", "/usr/bin/ladentra-update rollback --reboot; echo ROLLBACK_SENT", timeout=300)
    s.wait_for(r"login:\s*$", 300, start=off)
    login_stepwise()
    out, rc = s.cmd("rollback-check", "cat /proc/cmdline; /opt/ladentra/updater/ladentra-update status | grep -E 'accepted_counter|running_slot|pending='; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); echo ROLLBACK_DONE", timeout=300)
    assert_in(out, "usrhash=88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb", "rollback to O-F")
    assert_in(out, "accepted_counter=110", "floor110 after rollback")
    s.cmd("stability60", "sleep 60; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); echo STAB60_DONE", timeout=180)
    s.send_line("systemctl poweroff"); time.sleep(3)
    for _ in range(60):
        if rh.vm_state() == "poweroff": break
        time.sleep(2)
    summary["phases"]["final_vm_state"] = rh.vm_state()
    print("FINAL VM STATE", rh.vm_state())
    rh.save_summary()
    print("SHORT_REHEARSAL_DONE")
except Exception as e:
    import traceback; traceback.print_exc()
    summary["error"] = str(e)
    try: rh.save_summary()
    except Exception: pass
    print(f"SHORT_REHEARSAL_ERROR {e}")
    sys.exit(1)
