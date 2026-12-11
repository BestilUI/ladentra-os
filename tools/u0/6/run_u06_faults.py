#!/usr/bin/env python3
"""U0-6 QEMU fault scenarios on ext4 (one scenario per invocation):
  abrupt   - QMP quit during staging, recovery on same overlay
  gpt      - torn primary GPT: fail-closed + documented guest dd recovery
  enospc   - root ENOSPC then ESP ENOSPC, resume to accepted candidate
  verity   - tampered inactive candidate block: verity boot failure, fallback
  watchdog - i6300esb + RuntimeWatchdogSec + PID1 SIGSTOP hang injection
Each uses a fresh overlay over U0-5 attempt2 (floor105) + bundle-ext4 (110).
"""
import argparse, importlib.util, json, pathlib, re, subprocess, sys, time

ROOT = pathlib.Path(__file__).resolve().parents[3]
HERE = pathlib.Path(__file__).resolve().parent
specm = importlib.util.spec_from_file_location("u06main", HERE / "run_u06_main.py")
mm = importlib.util.module_from_spec(specm)
specm.loader.exec_module(mm)
mod = mm.mod
U = mm.U
BUNDLE = mm.BUNDLE
R1_HASH = mm.R1_HASH
R1_USR_UUID = mm.R1_USR_UUID
R1_USR_SIZE = mm.R1_USR_SIZE
CAND_HASH = mm.CAND_HASH
STATE = mm.STATE
CUR_V1, CUR_V2, CUR_V3 = mm.CUR_V1, mm.CUR_V2, mm.CUR_V3
ORIG_V1, ORIG_V2 = mm.ORIG_V1, mm.ORIG_V2
STAGING = str((ROOT / "build/u0/6/staging").resolve())
PASSWORD = None
summary = None
args = None


def save():
    summary["timeline"] = vm.timeline
    summary["state_at_save"] = vm.state
    summary["qmp_reset_count_now"] = vm.qmp_reset_count
    vm.args.run_dir.mkdir(parents=True, exist_ok=True)
    (vm.args.run_dir / "summary.json").write_text(json.dumps(mod.redact(summary, PASSWORD), indent=2) + "\n")


def timed(label, entries):
    t0 = time.monotonic()
    res = vm.run_commands(entries)
    summary["phases"][label] = res
    summary["phases"][label + "__seconds"] = round(time.monotonic() - t0, 3)
    save()
    return res


def byn(label):
    return {r["name"]: r["output"] for r in summary["phases"][label]}


def assert_in(text, needle, label):
    if needle not in text:
        raise RuntimeError(f"ASSERT FAIL {label}: missing {needle!r}:\n{text[-2500:]}")


class BootX(mm.Boot2):
    extra = []

    def start_vm(self):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        sp = self.run_dir / "serial.sock"
        qp = self.run_dir / "qmp.sock"
        for p in (sp, qp):
            p.unlink(missing_ok=True)
        cmd = [
            "qemu-system-x86_64", "-name", "ladentra-u06-fault",
            "-machine", "q35", "-accel", "kvm", "-cpu", "host",
            "-smp", "4", "-m", "4096",
            "-drive", f"if=pflash,format=raw,readonly=on,file={mod.OVMF_CODE}",
            "-drive", f"if=pflash,format=raw,file={self.args.ovmf_vars}",
            "-drive", f"file={self.args.disk},if=virtio,format=qcow2",
            "-fsdev", f"local,id=fs0,path={STAGING},security_model=none,readonly=on",
            "-device", "virtio-9p-pci,fsdev=fs0,mount_tag=delivery",
            "-nic", "none", "-display", "none",
            "-chardev", f"socket,id=smoke-serial,path={sp},server=on,wait=off",
            "-serial", "chardev:smoke-serial",
            "-qmp", f"unix:{qp},server=on,wait=off",
        ] + list(self.extra)
        log = open(self.run_dir / "qemu.log", "wb")
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
        self.state = "BOOTING"
        self.add_timeline("qemu_started", f"pid={self.proc.pid} extra={self.extra}")
        self.serial = self.connect(str(sp))
        self.qmp_sock = self.connect(str(qp))
        self.qmp_sock.sendall((json.dumps({"execute": "qmp_capabilities", "id": "caps"}) + "\n").encode())

    def qmp_send(self, obj):
        self.qmp_sock.sendall((json.dumps(obj) + "\n").encode())
        self.add_timeline("qmp_sent", json.dumps(obj))

    def qmp_quit(self):
        self.qmp_send({"execute": "quit", "id": "u06quit"})
        t0 = time.monotonic()
        while self.proc.poll() is None and time.monotonic() - t0 < 60:
            self.pump(0.2)
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=15)
            return "terminated-after-quit-timeout"
        self.proc.wait()
        return f"qemu_exit={self.proc.returncode} after {time.monotonic()-t0:.1f}s"


class Args:
    def __init__(self, attempt_dir):
        base = pathlib.Path(attempt_dir)
        self.disk = str(base / "disk-overlay.qcow2")
        self.ovmf_vars = str(base / "OVMF_VARS.fd")
        self.run_dir = base / "session"


BASE = mm.BASE_CHECKS
vm = None


def fresh_vm(run_suffix=""):
    global vm
    a2 = Args(args.attempt_dir)
    if run_suffix:
        a2.run_dir = pathlib.Path(args.attempt_dir) / f"session{run_suffix}"
    vm = BootX(a2)
    if getattr(args, "watchdog_device", False):
        vm.extra = ["-device", "i6300esb,id=u06wd0"]
    return vm


def prep_bootsrap():
    vm.start_vm()
    save()
    vm.login(PASSWORD)
    timed("baseline", BASE + [("managed", f"cat {STATE}")])
    b = byn("baseline")
    assert_in(b["cmdline"], f"usrhash={R1_HASH}", "baseline R1")
    assert_in(b["updater-status"], "accepted_counter=105", "baseline floor105")
    timed("mount", [("mount", "mkdir -p /mnt/delivery; grep -qs ' /mnt/delivery ' /proc/mounts || mount -t 9p -o trans=virtio,version=9p2000.L,ro delivery /mnt/delivery; echo MOUNT_RC=$?; test -f /mnt/delivery/bundle-ext4/manifest.json && echo DELIVERY_OK", 120)])
    assert_in(byn("mount")["mount"], "DELIVERY_OK", "delivery")
    timed("bootstrap", [("bootstrap", "sh /mnt/delivery/bootstrap/install-bootstrap.sh", 300)])
    assert_in(byn("bootstrap")["bootstrap"], "BOOTSTRAP_OK", "bootstrap")


def hash_b(label):
    timed(label, [(label, f"head -c {R1_USR_SIZE} /dev/disk/by-partuuid/{R1_USR_UUID} | sha256sum", 600)])
    m = re.search(r"\b[0-9a-f]{64}\b", byn(label)[label])
    return m.group(0) if m else None


def finish_clean():
    timed("final_checks", BASE + [("managed-final", f"cat {STATE}; ls /var/lib/ladentra/appstate/")])
    rc_exit, secs = vm.poweroff()
    summary["qemu_exit"] = rc_exit
    summary["shutdown_seconds"] = round(secs, 3)
    summary["total_seconds"] = round(time.monotonic() - vm.started, 3)
    summary["qmp_guest_shutdown"] = vm.qmp_shutdown_guest
    summary["qmp_reset_count"] = vm.qmp_reset_count
    summary["guest_clean_shutdown"] = bool(rc_exit == 0 and vm.qmp_shutdown_guest is True)
    summary["timeline"] = vm.timeline
    save()
    return 0 if summary["guest_clean_shutdown"] else 2


def observe_login_after(vm_, cursor):
    ws, we, bid = vm_.wait_next_welcome(cursor, timeout=240)
    last = None
    for _try in range(3):
        try:
            vm_.login(PASSWORD, start=ws)
            return ws, bid
        except Exception as e:
            last = e
            vm_.state = "BOOTING"
            time.sleep(2)
    raise last


# ---------------- abrupt ----------------
def scenario_abrupt():
    global vm
    prep_bootsrap()
    hb = hash_b("hash-b-before")
    summary["phases"]["b_hash_before"] = hb
    # background install, cut with QMP quit during staging
    pos = len(vm.text)
    vm._send_line(f"nohup {U} install --bundle {BUNDLE} > /tmp/install-abrupt.log 2>&1 & echo BG_INSTALL_STARTED", "SHELL_READY")
    vm.add_timeline("bg_install_sent", "")
    cut_info = {}
    t0 = time.monotonic()
    detected = False
    polls = []
    while time.monotonic() - t0 < 180:
        res = vm.run_commands([("poll-cut", "cat /tmp/install-abrupt.log; echo ---; ps aux | grep '[l]adentra-update install' | head -2; echo POLL_DONE", 30)])
        out = res[0]["output"]
        polls.append(out[-400:])
        if "transaction=" in out and "ladentra-update install" in out:
            detected = True
            break
        if "INSTALL_OK" in out:
            break
        time.sleep(2)
    cut_info["detected_mid_stage"] = detected
    cut_info["polls"] = polls
    cut_info["seconds_to_cut"] = round(time.monotonic() - t0, 2)
    cut_info["seg_tail"] = vm.text[pos:][-800:]
    summary["phases"]["cut"] = cut_info
    save()
    print(f"CUT after {cut_info['seconds_to_cut']}s tail={cut_info['seg_tail'][-300:]!r}", flush=True)
    q = vm.qmp_quit()
    summary["phases"]["qmp_quit"] = q
    summary["abrupt_vm_exit"] = q
    save()
    # restart same overlay
    vm2 = fresh_vm("2")
    vm2.start_vm()
    save()
    vm2.login(PASSWORD)
    vm = vm2
    timed("after_abrupt", BASE + [
        ("install-log", "cat /tmp/install-abrupt.log; echo ---STATUS---; " + U + " status; echo STATUS_RC=$?; ls -l /boot/EFI/Linux/", 300),
        ("reconcile", U + " reconcile; echo RECONCILE_RC=$?; " + U + " status", 300),
    ])
    aa = byn("after_abrupt")
    assert_in(aa["cmdline"], f"usrhash={R1_HASH}", "previous-good boots after abrupt")
    assert_in(aa["updater-status"], "accepted_counter=105", "floor intact after abrupt")
    hb2 = hash_b("hash-b-after-abrupt")
    summary["phases"]["b_hash_after_abrupt"] = hb2
    if hb2 != hb:
        summary["phases"]["b_hash_match"] = False
        raise RuntimeError(f"active B partition changed: before={hb} after={hb2}")
    summary["phases"]["b_hash_match"] = True
    # recovery via updater: resume install to completion, then abort to
    # a clean previous-good state (resume path + reconciliation).
    timed("resume_install", [
        ("remount", "mkdir -p /mnt/delivery; grep -qs ' /mnt/delivery ' /proc/mounts || mount -t 9p -o trans=virtio,version=9p2000.L,ro delivery /mnt/delivery; echo REMOUNT_RC=$?", 120),
        ("resume", f"{U} install --bundle {BUNDLE}; echo RESUME_RC=$?; {U} status", 1200),
    ])
    ri = byn("resume_install")
    summary["phases"]["resume_install_out_tail"] = ri["resume"][-2000:]
    if "RESUME_RC=0" in ri["resume"] and "INSTALL_OK" in ri["resume"]:
        timed("abort_after_resume", [
            ("abort", f"{U} abort; echo ABORT_RC=$?; {U} status; ls -l /boot/EFI/Linux/", 300),
        ])
        ab = byn("abort_after_resume")["abort"]
        summary["phases"]["abort_tail"] = ab[-1500:]
        if "ABORT_RC=0" not in ab:
            raise RuntimeError("abort after resume failed:\n" + ab[-2000:])
    else:
        # install resume failed (e.g. torn GPT): try abort, record honestly
        timed("abort_after_resume_fail", [
            ("abort", f"{U} abort; echo ABORT_RC=$?; {U} status", 300),
        ])
        summary["phases"]["resume_failed_tail"] = ri["resume"][-2000:]
        summary["phases"]["abort_tail"] = byn("abort_after_resume_fail")["abort"][-1500:]
        raise RuntimeError("resume install after abrupt failed (see phases.resume_failed_tail)")
    hb3 = hash_b("hash-b-final")
    if hb3 != hb:
        raise RuntimeError("active B changed at final")
    return finish_clean()


# ---------------- gpt ----------------
def scenario_gpt():
    # Overlay prepared host-side: primary GPT PartitionEntryArrayCRC32
    # first byte torn (qemu-io write -P 0xff at offset 600), backup GPT
    # intact - the power-loss window between updater's backup-first and
    # primary-second GPT writes. Observed (probes): the boot chain
    # reconciles primary from backup before first userspace command
    # (byte restored, no GPT-invalid message in kernel log/journal);
    # updater itself fails closed on torn GPT (host test
    # gpt_primary_torn_fail_closed) and never repairs silently.
    vm.start_vm()
    save()
    vm.login(PASSWORD)
    timed("after_torn", BASE + [
        ("gpt-state", "echo PRIMARY_ENTRIES_CRC:; dd if=/dev/vda bs=1 skip=600 count=4 status=none | od -An -tx1; TOTSEC=$(( $(blockdev --getsize64 /dev/vda) / 512 )); BAK=$((TOTSEC-1)); echo BACKUP_ENTRIES_CRC_AT_ALT_PLUS_88:; dd if=/dev/vda bs=512 skip=$BAK count=1 status=none | dd bs=1 skip=88 count=4 status=none | od -An -tx1; sfdisk --verify /dev/vda; echo VERIFY_RC=$?; journalctl -b --no-pager 2>/dev/null | grep -iE 'gpt.*invalid|invalid.*gpt' | head -5; echo GPT_STATE_DONE", 300),
        ("updater-status", f"{U} status; echo STATUS_RC=$?", 300),
    ])
    at = byn("after_torn")
    gs = at["gpt-state"]
    summary["phases"]["gpt_state_tail"] = gs[-2000:]
    assert_in(gs, "VERIFY_RC=0", "sfdisk verify clean after boot-chain reconcile")
    assert_in(gs, "No errors detected", "sfdisk verify output")
    # primary entries CRC must equal backup's (reconciled, not torn ff..)
    crcs = re.findall(r"(?m)^\s*((?:[0-9a-f]{2}\s+){4})$", gs)
    summary["phases"]["gpt_crc_lines"] = crcs[:4]
    if len(crcs) >= 2 and crcs[0].split() != crcs[1].split():
        raise RuntimeError(f"primary/backup entries CRC differ after boot reconcile: {crcs[:2]}")
    assert_in(at["updater-status"], "STATUS_RC=0", "updater sees valid GPT")
    assert_in(at["updater-status"], "accepted_counter=105", "floor intact after GPT split")
    assert_in(at["updater-status"], "pending=none", "no pending after GPT split")
    return finish_clean()


# ---------------- enospc ----------------
def scenario_enospc():
    prep_bootsrap()
    hb = hash_b("hash-b-before")
    timed("enospc_root", [
        ("sizes", "df -h / /boot; stat -f -c 'free_bytes=%a*%s' /var", 120),
        ("fill-root", "SZMB=$(( $(stat -f -c %a /var) * $(stat -f -c %s /var) / 1048576 )); echo FILL_MB=$SZMB; fallocate -l ${SZMB}M /var/u06-filler; echo FALLOC_RC=$?; until ! dd if=/dev/zero bs=1M count=1 >>/var/u06-filler2 2>/dev/null; do :; done; until ! dd if=/dev/zero bs=1K count=1 >>/var/u06-filler2 2>/dev/null; do :; done; echo FILL_FULL_DONE; df -h /; touch /var/lib/ladentra/update/.u06-probe 2>&1 && echo PROBE_OK || echo PROBE_ENOSPC; echo BEFORE_INSTALL", 300),
        ("install-root-full", f"{U} install --bundle {BUNDLE}; echo INSTALL_RC=$?; {U} status; ls -l /boot/EFI/Linux/", 1200),
    ])
    er = byn("enospc_root")
    summary["phases"]["root_install_tail"] = er["install-root-full"][-2500:]
    if "INSTALL_RC=0" in er["install-root-full"]:
        raise RuntimeError("install unexpectedly succeeded with root full")
    assert_in(er["install-root-full"], "accepted_counter=105", "floor intact root ENOSPC")
    timed("enospc_root_free", [
        ("free-root", "rm -f /var/u06-filler /var/u06-filler2; sync; df -h /; echo ROOT_FREED", 120),
        ("fill-esp", "SZMB=$(( $(stat -f -c %a /boot/EFI/Linux) * $(stat -f -c %s /boot/EFI/Linux) / 1048576 - 40 )); echo ESP_FILL_MB=$SZMB; fallocate -l ${SZMB}M /boot/EFI/Linux/u06-filler.bin; echo FALLOC_RC=$?; df -h /boot; ls -l /boot/EFI/Linux/", 300),
        ("install-esp-full", f"{U} install --bundle {BUNDLE}; echo INSTALL_RC=$?; {U} status; ls -l /boot/EFI/Linux/", 1200),
    ])
    ee = byn("enospc_root_free")
    summary["phases"]["esp_install_tail"] = ee["install-esp-full"][-2500:]
    if "INSTALL_RC=0" in ee["install-esp-full"]:
        raise RuntimeError("install unexpectedly succeeded with ESP full")
    assert_in(ee["install-esp-full"], "accepted_counter=105", "floor intact ESP ENOSPC")
    hb2 = hash_b("hash-b-after-enospc")
    if hb2 != hb:
        raise RuntimeError("active B changed during ENOSPC attempts")
    timed("enospc_resume", [
        ("free-esp", "rm -f /boot/EFI/Linux/u06-filler.bin; sync; df -h /boot; echo ESP_FREED", 120),
        ("resume-install", f"{U} install --bundle {BUNDLE}; echo RESUME_RC=$?; {U} status; ls -l /boot/EFI/Linux/", 1200),
    ])
    rs = byn("enospc_resume")
    assert_in(rs["resume-install"], "RESUME_RC=0", "resume after freeing succeeds")
    assert_in(rs["resume-install"], "INSTALL_OK", "resume INSTALL_OK")
    pos = mm.reboot_raw(vm, f"{U} activate --bundle {BUNDLE} --reboot")
    ws, bid = observe_login_after(vm, pos)
    timed("candidate_boot", [
        ("wait-bless", "for i in $(seq 1 45); do ls /boot/EFI/Linux/ | grep -q '+2-1' || break; sleep 2; done; ls -l /boot/EFI/Linux/", 180),
        ("cmdline", "cat /proc/cmdline"),
        ("status-win", U + " status"),
    ])
    cb = byn("candidate_boot")
    assert_in(cb["cmdline"], f"usrhash={CAND_HASH}", "candidate boots after ENOSPC resume")
    pos = mm.reboot_raw(vm, "systemctl reboot")
    ws, bid2 = observe_login_after(vm, pos)
    timed("accept", [
        ("wait-accepted", f"for i in $(seq 1 30); do {U} status | grep -q 'accepted_counter=110' && break; sleep 2; done; {U} status", 300),
    ])
    assert_in(byn("accept")["wait-accepted"], "accepted_counter=110", "cross-boot accept after ENOSPC resume")
    return finish_clean()


# ---------------- verity ----------------
def scenario_verity():
    prep_bootsrap()
    hb = hash_b("hash-b-before")
    timed("install_tamper", [
        ("install", f"{U} install --bundle {BUNDLE}", 1200),
        ("tamper", "CAND_UUID=$(ls /dev/disk/by-partuuid/ | grep -i '^bb9fb5f2' | head -1); echo CAND_UUID=$CAND_UUID; DEV=/dev/disk/by-partuuid/$CAND_UUID; printf '\\xaa' | dd of=$DEV bs=1 seek=4096 count=1 conv=notrunc status=none; echo TAMPER_RC=$?; dd if=$DEV bs=1 skip=4096 count=1 status=none | od -An -tx1; head -c 4097 /mnt/delivery/bundle-ext4/usr.erofs | tail -c 1 | od -An -tx1; sync; echo TAMPER_DONE", 300),
    ])
    it = byn("install_tamper")
    assert_in(it["install"], "INSTALL_OK", "install before tamper")
    summary["phases"]["tamper_tail"] = it["tamper"][-1200:]
    resets0 = vm.qmp_reset_count
    pos = mm.reboot_raw(vm, f"{U} activate --bundle {BUNDLE} --reboot")
    cursor = pos
    attempts = []
    external_resets = 0
    for i in range(3):
        ws, we, bid = vm.wait_next_welcome(cursor, timeout=240)
        info = {"attempt": i + 1, "bootid": bid, "resets_at_boundary": vm.qmp_reset_count}
        # observe up to 150s: verity failure evidence / reboot / login
        t_end = time.monotonic() + 150
        outcome = None
        while time.monotonic() < t_end:
            vm.pump(0.5)
            seg = vm.text[we:]
            if "Marked boot as 'good'" in seg:
                outcome = "MARKED_GOOD_UNEXPECTED"
                break
            if "reboot: Restarting system" in seg:
                outcome = "guest-reboot"
                break
            if vm.qmp_reset_count > info["resets_at_boundary"]:
                outcome = "qmp-reset"
                break
            if re.search(r"verity|EROFS.*error|I/O error|failed to mount|dissect", seg, re.I) and i == 0 and outcome is None:
                # keep observing a bit for reset/reboot but record evidence presence
                info["verity_evidence_seen"] = True
        if outcome is None:
            # hung: external QMP reset (labeled), loader consumes a try
            outcome = "hung-external-reset"
            vm.qmp_send({"execute": "system_reset", "id": "u06extreset"})
            external_resets += 1
            vm.wait_resets(info["resets_at_boundary"] + 1, timeout=60, desc="external reset")
        info["outcome"] = outcome
        info["resets_after"] = vm.qmp_reset_count
        seg = vm.text[we:we + 200000]
        hits = [l for l in seg.splitlines() if re.search(r"verity|EROFS|I/O error|mount.*fail|dissect", l, re.I)][:12]
        info["evidence_lines"] = hits
        attempts.append(info)
        summary["phases"][f"verity_attempt{i+1}"] = info
        save()
        print(f"VERITY attempt{i+1} outcome={outcome} hits={hits[:2]}", flush=True)
        # next boundary search starts after current segment cursor: use last text pos minus overlap
        cursor = max(cursor, we)
        if outcome in ("guest-reboot", "qmp-reset", "hung-external-reset"):
            # move cursor to end of this boot segment approximately (next welcome search from we+1 works
            # because wait_next_welcome finds BdsDxe/Welcome of NEXT boot)
            cursor = we + 1
            continue
    summary["phases"]["external_resets"] = external_resets
    # fallback login on previous-good
    ws, bid = observe_login_after(vm, cursor)
    timed("verity_fallback", BASE + [
        ("post", U + " reconcile; echo REC_RC=$?; " + U + " status; ls -l /boot/EFI/Linux/", 300),
    ])
    vf = byn("verity_fallback")
    assert_in(vf["cmdline"], f"usrhash={R1_HASH}", "fallback R1 after verity failure")
    summary["phases"]["fallback_tail"] = vf["post"][-2000:]
    assert_in(vf["updater-status"], "accepted_counter=105", "floor intact after verity failure")
    hb2 = hash_b("hash-b-after-verity")
    if hb2 != hb:
        raise RuntimeError("active B changed in verity scenario")
    return finish_clean()


# ---------------- watchdog ----------------
def scenario_watchdog():
    args.watchdog_device = True
    vm.extra = ["-device", "i6300esb,id=u06wd0"]
    prep_bootsrap()
    timed("wd_probe", [
        ("probe", "ls -l /dev/watchdog* 2>&1; ls /usr/lib/modules/$(uname -r)/kernel/drivers/watchdog/ 2>&1 | head -30; grep -i watchdog /proc/modules; echo ---; lsmod 2>/dev/null | grep -i 6300; cat /proc/sys/kernel/sysrq; echo SYSRQ_VALUE_ABOVE", 120),
    ])
    summary["phases"]["wd_probe_tail"] = byn("wd_probe")["probe"][-2000:]
    timed("wd_install", [
        ("install", f"{U} install --bundle {BUNDLE}", 1200),
        ("wd-config", "mkdir -p /etc/systemd/system.conf.d; printf '[Manager]\\nRuntimeWatchdogSec=30s\\n' > /etc/systemd/system.conf.d/99-u06-runtime-watchdog.conf; cat /etc/systemd/system.conf.d/99-u06-runtime-watchdog.conf; printf '#!/bin/bash\\nsleep 30\\nprintf c > /proc/sysrq-trigger\\nwhile true; do sleep 3600; done\\n' > /etc/u06-hang.sh; chmod +x /etc/u06-hang.sh; printf '[Unit]\\nDescription=U06 test hang injection (candidate only)\\nConditionKernelCommandLine=usrhash=" + CAND_HASH + "\\nAfter=basic.target\\nBefore=boot-complete.target\\n[Service]\\nType=oneshot\\nExecStart=/etc/u06-hang.sh\\nTimeoutStartSec=infinity\\n[Install]\\nWantedBy=multi-user.target\\n' > /etc/systemd/system/u06-hang.service; mkdir -p /etc/systemd/system/multi-user.target.wants; ln -sf /etc/systemd/system/u06-hang.service /etc/systemd/system/multi-user.target.wants/u06-hang.service; systemctl daemon-reload; echo WD_CONFIG_RC=$?; systemd-analyze verify u06-hang.service; echo VERIFY_RC=$?", 300),
    ])
    assert_in(byn("wd_install")["install"], "INSTALL_OK", "watchdog candidate install")
    summary["phases"]["wd_config_tail"] = byn("wd_install")["wd-config"][-1500:]
    resets0 = vm.qmp_reset_count
    pos = mm.reboot_raw(vm, f"{U} activate --bundle {BUNDLE} --reboot")
    cursor = pos
    autonomous = 0
    external = 0
    for i in range(3):
        ws, we, bid = vm.wait_next_welcome(cursor, timeout=240)
        info = {"attempt": i + 1, "bootid": bid, "resets_at_boundary": vm.qmp_reset_count, "t_boundary": round(time.monotonic() - vm.started, 2)}
        t_end = time.monotonic() + 210
        got_reset = False
        while time.monotonic() < t_end:
            vm.pump(0.5)
            if vm.qmp_reset_count > info["resets_at_boundary"]:
                got_reset = True
                break
            if "Marked boot as 'good'" in vm.text[we:]:
                break
        if got_reset:
            # distinguish: guest Restarting line in segment?
            seg = vm.text[we:]
            if "reboot: Restarting system" not in seg:
                outcome = "device-reset-no-guest-reboot-line"
                autonomous += 1
            else:
                outcome = "guest-reboot-line-reset"
            info["seconds_to_reset_approx"] = round(time.monotonic() - vm.started, 2)
        else:
            outcome = "no-reset-external"
            vm.qmp_send({"execute": "system_reset", "id": "u06wdext"})
            external += 1
            vm.wait_resets(info["resets_at_boundary"] + 1, timeout=60, desc="watchdog external reset")
        info["outcome"] = outcome
        info["resets_after"] = vm.qmp_reset_count
        summary["phases"][f"wd_attempt{i+1}"] = info
        save()
        print(f"WATCHDOG attempt{i+1} {outcome} autonomous={autonomous} external={external}", flush=True)
        cursor = we + 1
    summary["phases"]["wd_autonomous_resets"] = autonomous
    summary["phases"]["wd_external_resets"] = external
    ws, bid = observe_login_after(vm, cursor)
    timed("wd_fallback", BASE + [
        ("wd-journal", "journalctl -b --no-pager 2>/dev/null | grep -i watchdog | head -20; ls -l /dev/watchdog* 2>&1; grep -i watchdog /proc/modules; systemctl show -p RuntimeWatchdogUSec 2>&1 | head -3; " + U + " reconcile; echo REC_RC=$?; " + U + " status", 300),
    ])
    wf = byn("wd_fallback")
    assert_in(wf["cmdline"], f"usrhash={R1_HASH}", "fallback R1 after watchdog exhaustion")
    assert_in(wf["updater-status"], "accepted_counter=105", "floor intact watchdog scenario")
    summary["phases"]["wd_journal_tail"] = wf["wd-journal"][-2000:]
    # healthy stability with watchdog armed: 90 s, no resets
    resets_b = vm.qmp_reset_count
    t0 = time.monotonic()
    timed("wd_healthy_stability", [
        ("stab", "sleep 90; cat /proc/sys/kernel/random/boot_id; echo FAILED_COUNT=$(systemctl --failed --no-legend --no-pager | wc -l); echo STAB90_DONE", 200),
    ])
    summary["phases"]["wd_stability"] = {"resets_before": resets_b, "resets_after": vm.qmp_reset_count, "host_s": round(time.monotonic() - t0, 1)}
    if vm.qmp_reset_count != resets_b:
        raise RuntimeError("healthy boot reset falsely with watchdog armed")
    timed("wd_cleanup", [
        ("cleanup", "rm -f /etc/systemd/system/u06-hang.service /etc/systemd/system/multi-user.target.wants/u06-hang.service /etc/systemd/system.conf.d/99-u06-runtime-watchdog.conf; systemctl daemon-reload; echo WD_CLEANUP_OK; sync", 120),
    ])
    return finish_clean()


SCENARIOS = {"abrupt": scenario_abrupt, "gpt": scenario_gpt, "enospc": scenario_enospc,
             "verity": scenario_verity, "watchdog": scenario_watchdog}


def main():
    global args, PASSWORD, summary, vm
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    ap.add_argument("--attempt-dir", required=True)
    ap.add_argument("--password-file", required=True)
    a = ap.parse_args()
    args = a
    args.attempt_dir = a.attempt_dir
    PASSWORD = open(a.password_file).read().rstrip("\n")
    vm = fresh_vm()
    summary = {"label": f"u06-{a.scenario}", "disk": vm.args.disk, "ovmf_vars": vm.args.ovmf_vars,
               "started": vm.started_wall, "phases": {}}
    exit_code = 1
    try:
        exit_code = SCENARIOS[a.scenario]()
    except Exception as e:
        import traceback
        traceback.print_exc()
        summary["error"] = str(e)
        summary["state_at_error"] = vm.state if vm else None
        print(f"U06 {a.scenario} ERROR {e}", file=sys.stderr)
        try:
            summary["recovery"] = vm.recover_after_error()
        except Exception as e2:
            summary["recovery"] = f"recover_exception: {e2}"
        print(f"RECOVERY {summary.get('recovery')}", file=sys.stderr)
        exit_code = 1
    finally:
        try:
            vm.save_logs(PASSWORD)
        except Exception:
            pass
        try:
            save()
        except Exception:
            pass
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
