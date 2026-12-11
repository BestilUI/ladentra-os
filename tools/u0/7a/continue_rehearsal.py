#!/usr/bin/env python3
"""Continuation of U0-7A rehearsal on the live test VM after driver8's
login race at candidate counted boot. Windows python only."""
import importlib.util, json, pathlib, re, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[3]
specm = importlib.util.spec_from_file_location("rehearse", ROOT / "build/u0/7a/rehearse_vbox.py")
rh = importlib.util.module_from_spec(specm)
# prevent main() execution on import: module guard is __main__ only - safe
specm.loader.exec_module(rh)
summary = rh.summary
s = rh.Serial()
assert s.connect(120), "serial connect failed"

def login_at(start=0):
    s.send_line("")
    a, b = s.wait_for(r"login:\s*$", 240, start=start)
    s.send_line("root"); time.sleep(1)
    s.wait_for(r"Password:\s*$", 30, start=b); time.sleep(1)
    s.send_line(rh.PW)
    s.wait_for(r"\[root@[^\n]*#", 60, start=b)
    print("LOGIN_AT_OK", flush=True)

def assert_in(text, needle, label):
    if needle not in text:
        raise RuntimeError(f"ASSERT FAIL {label}: missing {needle!r}:\n{text[-2500:]}")

try:
    off = len(s.buf)
    login_at(off)
    man = json.loads(pathlib.Path(sys.argv[1], "bundle-u07a", "manifest.json").read_text()) if len(sys.argv) > 1 else None
    cand = man["usrhash"] if man else "aca3097f087807ab30684c7888f92703340315ddb68a28925d11766d1ee91933"
    out, rc = s.cmd("candidate-window", f"cat /proc/cmdline; grep VERSION_ID= /usr/lib/os-release; findmnt -n -o SOURCE,FSTYPE,OPTIONS /usr; findmnt -n -o SOURCE,FSTYPE,OPTIONS /; /usr/bin/ladentra-update status; ls -l /boot/EFI/Linux/; cat /var/lib/ladentra/update/assessment.json 2>&1 | head -20; cat /etc/u07a-marker; cat /etc/machine-id; echo WINDOW_DONE", timeout=600)
    summary["phases"]["candidate_window_cont"] = out[-2500:]
    assert_in(out, f"usrhash={cand}", "candidate usrhash booted")
    assert_in(out, 'VERSION_ID="0.7.0"', "candidate version")
    assert_in(out, "U07A_MARKER_ETC", "marker preserved on candidate")
    if "accepted_counter=110" in out:
        summary["phases"]["accepted_on_candidate_boot"] = True
        assert_in(out, "pending=none", "accepted implies pending cleared")
    elif "accepted_counter=105" in out or "accepted_counter=0" in out:
        summary["phases"]["accepted_on_candidate_boot"] = False
    # ordinary reboot -> accept (if not already)
    off2 = len(s.buf)
    s.send_line("systemctl reboot")
    a, b = s.wait_for(r"login:\s*$", 300, start=off2)
    time.sleep(1)
    s.send_line("root"); time.sleep(1)
    s.wait_for(r"Password:\s*$", 30, start=b); time.sleep(1)
    s.send_line(rh.PW)
    s.wait_for(r"\[root@[^\n]*#", 60, start=b)
    print("ORDINARY_LOGIN_OK", flush=True)
    out, rc = s.cmd("wait-accept", "for i in $(seq 1 30); do /usr/bin/ladentra-update status | grep -q 'accepted_counter=110' && break; sleep 2; done; /usr/bin/ladentra-update status; test ! -e /var/lib/ladentra/update/assessment.json && echo ASSESSMENT_CONSUMED_OK", timeout=600)
    assert_in(out, "accepted_counter=110", "cross-boot accept floor110")
    out, rc = s.cmd("anti-replay", "/usr/bin/ladentra-update install --bundle /var/tmp/bundle-u07a; echo REPLAY_RC=$?", timeout=900)
    assert_in(out, "REPLAY_RC=2", "anti-replay rc2")
    off3 = len(s.buf)
    s.cmd("rollback", "/usr/bin/ladentra-update rollback --reboot; echo ROLLBACK_SENT", timeout=300)
    a, b = s.wait_for(r"login:\s*$", 300, start=off3)
    time.sleep(1)
    s.send_line("root"); time.sleep(1)
    s.wait_for(r"Password:\s*$", 30, start=b); time.sleep(1)
    s.send_line(rh.PW)
    s.wait_for(r"\[root@[^\n]*#", 60, start=b)
    print("ROLLBACK_LOGIN_OK", flush=True)
    out, rc = s.cmd("rollback-check", "cat /proc/cmdline; /opt/ladentra/updater/ladentra-update status; cat /etc/u07a-marker /var/lib/u07a-marker /home/u07a-marker 2>&1; cat /etc/machine-id; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); echo ROLLBACK_DONE", timeout=300)
    assert_in(out, "usrhash=88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb", "rolled back to O-F slot a")
    assert_in(out, "accepted_counter=110", "floor110 after rollback")
    assert_in(out, "U07A_MARKER_ETC", "marker etc preserved after rollback")
    assert_in(out, "U07A_MARKER_HOME", "marker home preserved after rollback")
    s.cmd("stability60", "sleep 60; echo FAILED=$(systemctl --failed --no-legend --no-pager | wc -l); cat /proc/sys/kernel/random/boot_id; echo STAB60_DONE", timeout=180)
    s.send_line("systemctl poweroff")
    time.sleep(3)
    for _ in range(60):
        rcv, outv = rh.vbm("showvminfo", rh.VM, "--machinereadable")
        if 'VMState="poweroff"' in outv:
            print("VM_POWEROFF_OK"); break
        time.sleep(2)
    summary["phases"]["final_vm_state"] = rh.vm_state()
    rh.save_summary()
    print("CONTINUATION_DONE")
except Exception as e:
    import traceback; traceback.print_exc()
    summary["error"] = str(e)
    try: rh.save_summary()
    except Exception: pass
    print(f"CONTINUATION_ERROR {e}")
    sys.exit(1)
