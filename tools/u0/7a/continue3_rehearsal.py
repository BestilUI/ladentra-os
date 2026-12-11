#!/usr/bin/env python3
"""Continuation v3 from live accepted-candidate state: status, anti-replay,
rollback to O-F, markers, stability, poweroff. Windows python."""
import importlib.util, json, pathlib, re, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[3]
specm = importlib.util.spec_from_file_location("rehearse", ROOT / "build/u0/7a/rehearse_vbox.py")
rh = importlib.util.module_from_spec(specm); specm.loader.exec_module(rh)
summary = rh.summary
s = rh.Serial()
assert s.connect(120), "connect failed"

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

def assert_in(text, needle, label):
    if needle not in text:
        raise RuntimeError(f"ASSERT FAIL {label}: missing {needle!r}:\n{text[-2500:]}")

try:
    login_stepwise()
    print("LOGIN_OK", flush=True)
    out, rc = s.cmd("accepted-status", "cat /proc/cmdline; /usr/bin/ladentra-update status; ls -l /boot/EFI/Linux/; cat /etc/machine-id; echo STATUS_DONE", timeout=300)
    assert_in(out, "accepted_counter=110", "floor110 after manual-diagnostic reconcile acceptance")
    assert_in(out, "pending=none", "pending cleared")
    assert_in(out, "running_slot=b", "running candidate slot b")
    out, rc = s.cmd("anti-replay", "/usr/bin/ladentra-update install --bundle /var/tmp/bundle-u07a; echo REPLAY_RC=$?", timeout=900)
    assert_in(out, "REPLAY_RC=2", "anti-replay rc2")
    summary["phases"]["anti_replay_tail"] = out[-1200:]
    off = len(s.buf)
    s.cmd("rollback", "/usr/bin/ladentra-update rollback --reboot; echo ROLLBACK_SENT", timeout=300)
    s.wait_for(r"login:\s*$", 300, start=off)
    login_stepwise()
    out, rc = s.cmd("rollback-check", "cat /proc/cmdline; /opt/ladentra/updater/ladentra-update status; cat /etc/u07a-marker /var/lib/u07a-marker /home/u07a-marker 2>&1; cat /etc/machine-id; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); echo ROLLBACK_DONE", timeout=300)
    assert_in(out, "usrhash=88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb", "rolled back to O-F slot a")
    assert_in(out, "accepted_counter=110", "floor110 after rollback")
    assert_in(out, "U07A_MARKER_ETC", "marker etc after rollback")
    assert_in(out, "U07A_MARKER_HOME", "marker home after rollback")
    s.cmd("stability60", "sleep 60; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); cat /proc/sys/kernel/random/boot_id; echo STAB60_DONE", timeout=180)
    s.send_line("systemctl poweroff")
    time.sleep(3)
    for _ in range(60):
        if rh.vm_state() == "poweroff": break
        time.sleep(2)
    summary["phases"]["final_vm_state"] = rh.vm_state()
    print("FINAL VM STATE", rh.vm_state())
    rh.save_summary()
    print("CONTINUATION3_DONE")
except Exception as e:
    import traceback; traceback.print_exc()
    summary["error"] = str(e)
    try: rh.save_summary()
    except Exception: pass
    print(f"CONTINUATION3_ERROR {e}")
    sys.exit(1)
