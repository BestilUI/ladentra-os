#!/usr/bin/env python3
"""Provision the disposable VM0-equivalent source: first boot O-F overlay
in QEMU with systemd credential (hash file, no LF), login, clean poweroff;
second ordinary boot (no credential) login proves shadow persistence."""
import importlib.util, pathlib, sys
ROOT = pathlib.Path(__file__).resolve().parents[3]
specm = importlib.util.spec_from_file_location("u06faults", ROOT / "tools/u0/6/run_u06_faults.py")
mf = importlib.util.module_from_spec(specm); specm.loader.exec_module(mf)
pw = open(ROOT / "build/u0/7a/private/test-password.txt").read().rstrip("\n")
mf.PASSWORD = pw
class A: pass
a = A(); a.attempt_dir = "/tmp/opencode/u07a-src"; a.watchdog_device = False
# Args expects attempt_dir with disk-overlay.qcow2 + OVMF_VARS.fd + session
import shutil
src_disk = pathlib.Path("/tmp/opencode/u07a-src/source.qcow2")
link_disk = pathlib.Path("/tmp/opencode/u07a-src/disk-overlay.qcow2")
if not link_disk.exists():
    link_disk.symlink_to(src_disk)
ovmf = pathlib.Path("/tmp/opencode/u07a-src/OVMF_VARS.fd")
if not ovmf.exists():
    shutil.copyfile("/usr/share/edk2/x64/OVMF_VARS.4m.fd", ovmf)
mf.args = a
hashfile = str(ROOT / "build/u0/7a/private/passwd.hashed-password.root")

def boot(suffix, with_cred):
    vm = mf.fresh_vm(suffix)
    vm.extra = []
    if with_cred:
        vm.extra = ["-fw_cfg", f"name=opt/io.systemd.credentials/passwd.hashed-password.root,file={hashfile}"]
    vm.start_vm(); vm.login(pw)
    def cmd(n, c, t=180):
        r = vm.run_commands([(n, c, t)])
        print(f"--- {n} rc={r[0]['rc']}\n{r[0]['output'][-2000:]}", flush=True)
        return r[0]["output"]
    out = cmd("checks", "id; cat /etc/machine-id; getent passwd root; grep -c . /etc/shadow; ls /var/lib/ladentra/ 2>&1; cat /proc/cmdline; findmnt -n -o SOURCE,FSTYPE,OPTIONS /; sfdisk -d /dev/vda 2>/dev/null | grep -E 'label-id|name='; echo CHECKS_DONE")
    rc, secs = vm.poweroff()
    print(f"boot{suffix} poweroff rc={rc} secs={secs:.1f}")
    vm.save_logs(pw)
    return out, rc

o1, rc1 = boot("prov1", True)
assert "CHECKS_DONE" in o1 and rc1 == 0, "first provisioning boot failed"
o2, rc2 = boot("prov2", False)
assert "CHECKS_DONE" in o2 and rc2 == 0, "ordinary second boot (no credential) failed"
print("PROVISION_OK")
