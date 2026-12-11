#!/usr/bin/env python3
"""Build the shipped U0-7A ext4 release bundle (counter 110, VERSION 0.7.0):
product /usr recipe (updater+tools+units in immutable /usr, release key),
no failpoint code (release binaries are cfg-gated), signed with the new
release key (host only). Tree base: build/u0/2b1/bundle/usr.erofs."""
import hashlib, json, os, pathlib, shutil, stat as statmod, subprocess

ROOT = pathlib.Path(__file__).resolve().parents[3]
OUT = ROOT / "build/u0/7a"
STAGING = OUT / "staging"
WORK = OUT / "uki-work"
REL = ROOT / "target/release"
KEY_ID = "u07a-release-1"
PRIV = ROOT / "build/u0/7a/private/u07a-release-1.key.pem"
VERSION = "0.7.0"
COUNTER = 110

def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        raise SystemExit(f"FAIL {cmd}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}")
    return r

def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 22), b""):
            h.update(c)
    return h.hexdigest()

RECONCILE_UNIT = """[Unit]
Description=Ladentra Update Reconcile
DefaultDependencies=no
After=local-fs.target systemd-udevd.service
Before=shutdown.target
Conflicts=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/ladentra-update reconcile
TimeoutStartSec=120s
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
"""
# (health/assess units adapted from qualified stand units with /usr paths in code below)
HEALTH_UNIT = """[Unit]
Description=Ladentra Update Version Health Check
DefaultDependencies=no
After=multi-user.target
Before=boot-complete.target ladentra-boot-health.service
OnFailure=ladentra-update-health-reboot.service
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/ladentra-update health-check
TimeoutStartSec=60s
StandardOutput=journal+console
StandardError=journal+console

[Install]
RequiredBy=boot-complete.target
"""
ASSESS_UNIT = """[Unit]
Description=Ladentra Update Assessment
DefaultDependencies=no
After=multi-user.target ladentra-boot-health.service ladentra-update-health.service
Before=boot-complete.target
OnFailure=ladentra-update-health-reboot.service
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/ladentra-update assess
TimeoutStartSec=60s
StandardOutput=journal+console
StandardError=journal+console

[Install]
RequiredBy=boot-complete.target
"""
HEALTH_REBOOT_UNIT = """[Unit]
Description=Ladentra Update Health Failure Reboot Policy
DefaultDependencies=no
After=basic.target
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=oneshot
ExecStart=/usr/bin/ladentra-update health-failure-reboot
TimeoutStartSec=30s
StandardOutput=journal+console
StandardError=journal+console
"""
GATE_UNIT = """[Unit]
Description=Ladentra Managed State Gate (journal recovery before writers)
DefaultDependencies=no
After=local-fs.target ladentra-state-migrate.service
Before=basic.target boot-complete.target multi-user.target
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/lib/ladentra/state-gate.sh
TimeoutStartSec=60s
StandardOutput=journal+console
StandardError=journal+console

[Install]
RequiredBy=boot-complete.target
"""
MIGRATE_UNIT = """[Unit]
Description=Ladentra Managed State Migration
DefaultDependencies=no
After=local-fs.target
Before=boot-complete.target
OnFailure=ladentra-update-health-reboot.service
Conflicts=shutdown.target
Before=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/lib/ladentra/state-tool migrate /var/lib/ladentra/appstate/state.json
TimeoutStartSec=60s
StandardOutput=journal+console
StandardError=journal+console

[Install]
RequiredBy=boot-complete.target
"""
GATE_SH = """#!/bin/bash
# Resolve a prepared migration journal before supported writers run.
S=/var/lib/ladentra/appstate/state.json
if [ -e "$S.migration" ]; then
  TOOL=/opt/ladentra/state-tool-v3
  [ -x "$TOOL" ] || TOOL=/usr/lib/ladentra/state-tool
  "$TOOL" recover-rollback "$S"
fi
"""
HEALTH_DROPIN = """[Unit]
OnFailure=ladentra-update-health-reboot.service
"""
TMPFILES = """d /etc/ladentra/updater/keyring 0755 root root -
C /etc/ladentra/updater/keyring/u07a-release-1.pub - - - - /usr/lib/ladentra/updater/keyring/u07a-release-1.pub
"""

def main():
    tree = OUT / "tmp-tree"
    bundle_dir = STAGING / "bundle-u07a"
    WORK.mkdir(parents=True, exist_ok=True)
    if tree.exists(): shutil.rmtree(tree)
    tree.mkdir(parents=True)
    print("extracting base tree...", flush=True)
    run(["fsck.erofs", f"--extract={tree}", str(ROOT / "build/u0/2b1/bundle/usr.erofs")])
    for rel in ("share/doc", "share/man", "share/info", "share/gir-1.0", "include", "lib/debug", "share/gtk-doc"):
        p = tree / rel
        if p.exists(): shutil.rmtree(p)
    loc = tree / "share/locale"
    if loc.exists():
        for child in list(loc.iterdir()):
            if not child.name.startswith("en_US"):
                shutil.rmtree(child) if child.is_dir() else child.unlink()
    for x in tree.rglob("*.a"): x.unlink()
    for root_, _dirs, files in os.walk(tree):
        for fn in files:
            fp = pathlib.Path(root_) / fn
            try: mode = fp.stat().st_mode
            except OSError: continue
            if not (mode & statmod.S_IRUSR):
                try: fp.chmod(mode | statmod.S_IRUSR)
                except OSError: pass
    # version
    osrel_path = tree / "lib/os-release"
    lines = osrel_path.read_text().splitlines()
    out_lines = []; done = False
    for line in lines:
        if line.startswith("VERSION_ID="):
            if not done:
                out_lines.append(f'VERSION_ID="{VERSION}"'); done = True
            continue
        out_lines.append(line)
    if not done: out_lines.append(f'VERSION_ID="{VERSION}"')
    osrel_path.write_text("\n".join(out_lines) + "\n")
    (tree / "share/ladentra/version-marker").write_text("ladentra-u07a-release-0.7.0\n")
    (tree / "share/ladentra/u04r-release").write_text("U07A\n")
    # product /usr payload
    (tree / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(REL / "ladentra-update", tree / "bin/ladentra-update")
    (tree / "bin/ladentra-update").chmod(0o755)
    lad = tree / "lib/ladentra"; lad.mkdir(parents=True, exist_ok=True)
    for src, dst in [("state-tool-v3", "state-tool"), ("state-tool-v1", "state-tool-v1"), ("state-tool-v2", "state-tool-v2")]:
        shutil.copyfile(REL / src, lad / dst); (lad / dst).chmod(0o755)
    (lad / "state-gate.sh").write_text(GATE_SH); (lad / "state-gate.sh").chmod(0o755)
    kr = lad / "updater/keyring"; kr.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "build/u0/7a/private/u07a-release-1.pub", kr / "u07a-release-1.pub")
    units = {
        "ladentra-update-reconcile.service": RECONCILE_UNIT,
        "ladentra-update-health.service": HEALTH_UNIT,
        "ladentra-update-health-reboot.service": HEALTH_REBOOT_UNIT,
        "ladentra-update-assess.service": ASSESS_UNIT,
        "ladentra-state-gate.service": GATE_UNIT,
        "ladentra-state-migrate.service": MIGRATE_UNIT,
    }
    sysd = tree / "lib/systemd/system"; sysd.mkdir(parents=True, exist_ok=True)
    for name, text in units.items():
        (sysd / name).write_text(text)
    drop = sysd / "ladentra-boot-health.service.d"; drop.mkdir(parents=True, exist_ok=True)
    (drop / "50-ladentra-update-reboot.conf").write_text(HEALTH_DROPIN)
    def link(dirpath, target, name):
        d = sysd / dirpath; d.mkdir(parents=True, exist_ok=True)
        l = d / name
        if l.exists() or l.is_symlink(): l.unlink()
        l.symlink_to(target)
    link("basic.target.wants", "/usr/lib/systemd/system/ladentra-state-gate.service", "ladentra-state-gate.service")
    for u in ("ladentra-update-assess.service", "ladentra-update-health.service", "ladentra-state-gate.service", "ladentra-state-migrate.service"):
        link("boot-complete.target.requires", f"../{u}", u)
    link("multi-user.target.wants", "../ladentra-update-reconcile.service", "ladentra-update-reconcile.service")
    tf = tree / "lib/tmpfiles.d"; tf.mkdir(parents=True, exist_ok=True)
    (tf / "ladentra-updater.conf").write_text(TMPFILES)
    print("tree ready (product units/tools)", flush=True)
    # verify shipped binaries carry no failpoint hooks
    for b in [REL / "ladentra-update", REL / "state-tool-v3"]:
        data = b.read_bytes()
        assert b"LAT_UPDATE_FAILPOINT" not in data and b"LAT_STATE_FAILPOINT" not in data, f"failpoint string in {b}"
    print("failpoint strings absent in shipped release binaries: OK")
    tag = "u07a"
    img = WORK / f"usr-{tag}.erofs"; ver = WORK / f"usr-{tag}-verity.raw"
    for p in (img, ver):
        if p.exists(): p.unlink()
    run(["mkfs.erofs", "-d0", "-zlz4hc", "-b", "4096", "--all-root", str(img), str(tree)])
    run(["veritysetup", "format", "--data-block-size=4096", "--hash-block-size=4096",
         str(img), str(ver), f"--root-hash-file={WORK}/root-hash-{tag}"])
    usrhash = (WORK / f"root-hash-{tag}").read_text().strip()
    for sec, fn in [(".linux", "linux"), (".initrd", "initrd")]:
        if not (WORK / fn).exists():
            run(["objcopy", f"--dump-section={sec}={WORK/fn}", str(ROOT / "build/u0/2b1/bundle/ladentra.efi"), str(WORK / "uki-dump-out.efi")])
    osrel = WORK / f"osrel-{tag}"; osrel.write_text(osrel_path.read_text())
    cmdline = (f"usrhash={usrhash} console=tty0 console=ttyS0,115200n8 "
               f"systemd.firstboot=headless rw root=gpt-auto mount.usr=dissect mount.usrflags=ro")
    uki = WORK / f"ladentra-{tag}.efi"
    run(["ukify", "build", f"--linux={WORK/'linux'}", f"--initrd={WORK/'initrd'}",
         f"--cmdline={cmdline}", f"--os-release=@{osrel}",
         "--stub=/usr/lib/systemd/boot/efi/linuxx64.efi.stub", f"--output={uki}"])
    print(tag, "usr", img.stat().st_size, "usrhash", usrhash, "uki", uki.stat().st_size, sha256_file(uki), flush=True)
    from cryptography.hazmat.primitives import serialization
    priv = serialization.load_pem_private_key(PRIV.read_bytes(), password=None)
    comps = []
    for name, path in [("usr.erofs", img), ("usr-verity.raw", ver), ("ladentra.efi", uki)]:
        comps.append({"name": name, "size_bytes": path.stat().st_size, "sha256": sha256_file(path)})
    manifest = {
        "schema_version": 1, "version_id": VERSION, "release_counter": COUNTER,
        "architecture": "x86-64", "rootfs_profile": "ext4", "environment_profile": "console",
        "usrhash": usrhash, "signing_key_id": KEY_ID, "components": comps,
        "state_compatibility": {"state_schema_min_readable": 2, "state_schema_target": 3,
                                "rollback_compatible_with_previous": True},
    }
    data = (json.dumps(manifest, indent=2) + "\n").encode()
    if bundle_dir.exists(): shutil.rmtree(bundle_dir)
    bundle_dir.mkdir(parents=True)
    (bundle_dir / "manifest.json").write_bytes(data)
    (bundle_dir / "manifest.sig").write_bytes(priv.sign(data))
    shutil.copyfile(img, bundle_dir / "usr.erofs")
    shutil.copyfile(ver, bundle_dir / "usr-verity.raw")
    shutil.copyfile(uki, bundle_dir / "ladentra.efi")
    for c in comps:
        p = bundle_dir / c["name"]
        assert sha256_file(p) == c["sha256"] and p.stat().st_size == c["size_bytes"], c["name"]
    total = sum(p.stat().st_size for p in bundle_dir.iterdir())
    print(f"bundle {bundle_dir} total={total} manifest_sha256={hashlib.sha256(data).hexdigest()}")
    shutil.rmtree(tree)
    for p in (img, ver, uki):
        p.unlink(missing_ok=True)
    print("BUILD_U07A_OK")

if __name__ == "__main__":
    main()
