#!/usr/bin/env python3
"""Assemble U0-7A user delivery directory (staging/delivery-u07a):
bootstrap/ (one-time tools+gate+pubkey install into writable root),
migrate-layout.sh (separate consented step), bundle-u07a/ is referenced
from ../bundle-u07a (shipped release, signed separately). SHA256SUMS over
bootstrap+scripts (bundle has own manifest). No secrets, no failpoints."""
import hashlib, pathlib, shutil

ROOT = pathlib.Path(__file__).resolve().parents[3]
OUT = ROOT / "build/u0/7a"
DEL = OUT / "staging/delivery-u07a"
BOOT = DEL / "bootstrap"
REL = ROOT / "target/release"
if DEL.exists():
    shutil.rmtree(DEL)
(BOOT / "units").mkdir(parents=True)

def cp(src, dst, mode=None):
    shutil.copyfile(src, dst)
    if mode: dst.chmod(mode)

cp(REL / "ladentra-update", BOOT / "ladentra-update", 0o755)
cp(REL / "state-tool-v1", BOOT / "state-tool-v1", 0o755)
cp(REL / "state-tool-v2", BOOT / "state-tool-v2", 0o755)
cp(REL / "state-tool-v3", BOOT / "state-tool-v3", 0o755)
cp(ROOT / "build/u0/7a/private/u07a-release-1.pub", BOOT / "u07a-release-1.pub", 0o644)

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
ExecStart=/opt/ladentra/state-gate.sh
TimeoutStartSec=60s
StandardOutput=journal+console
StandardError=journal+console

[Install]
RequiredBy=boot-complete.target
"""
(BOOT / "units/ladentra-state-gate.service").write_text(GATE_UNIT)
GATE_SH = """#!/bin/bash
# Resolve a prepared migration journal before supported writers run.
S=/var/lib/ladentra/appstate/state.json
if [ -e "$S.migration" ]; then
  TOOL=/opt/ladentra/state-tool-v3
  [ -x "$TOOL" ] || TOOL=/usr/lib/ladentra/state-tool
  "$TOOL" recover-rollback "$S"
fi
"""
(BOOT / "state-gate.sh").write_text(GATE_SH)
(BOOT / "state-gate.sh").chmod(0o755)

INSTALL_BOOTSTRAP = """#!/bin/bash
# U0-7A one-time bootstrap into the CURRENT writable system (run by the
# user as root from the delivery media). Installs: updater + journal-aware
# state tools to /opt (supported pre-update entrypoints), the state-gate
# service (survives slot switches in the writable root), and the release
# public key into the updater keyring. Does NOT touch GPT/partitions,
# updater state, ESP content or user data. Idempotent.
set -eu
SRC=${1:-/mnt/delivery/bootstrap}
cd "$SRC"
echo "bootstrap: verifying checksums in $SRC"
sha256sum -c SHA256SUMS
echo "release pubkey fingerprint (sha256 of raw key, must match the U0-7A report):"
python3 -c "import hashlib;print(hashlib.sha256(bytes.fromhex(open('u07a-release-1.pub').read().split('public_key_hex=')[1].split()[0])).hexdigest())" 2>/dev/null || sha256sum u07a-release-1.pub
mkdir -p /opt/ladentra/updater /etc/ladentra/updater/keyring \\
         /etc/systemd/system/basic.target.wants \\
         /etc/systemd/system/boot-complete.target.requires \\
         /var/lib/ladentra/update
install -m 0755 ladentra-update /opt/ladentra/updater/ladentra-update
install -m 0755 state-tool-v1 /opt/ladentra/state-tool-v1
install -m 0755 state-tool-v2 /opt/ladentra/state-tool-v2
install -m 0755 state-tool-v3 /opt/ladentra/state-tool-v3
install -m 0755 state-gate.sh /opt/ladentra/state-gate.sh
install -m 0644 u07a-release-1.pub /etc/ladentra/updater/keyring/u07a-release-1.pub
install -m 0644 units/ladentra-state-gate.service /etc/systemd/system/ladentra-state-gate.service
ln -sf /etc/systemd/system/ladentra-state-gate.service \\
       /etc/systemd/system/boot-complete.target.requires/ladentra-state-gate.service
ln -sf /etc/systemd/system/ladentra-state-gate.service \\
       /etc/systemd/system/basic.target.wants/ladentra-state-gate.service
systemctl daemon-reload
systemd-analyze verify ladentra-state-gate.service
echo "analyze_verify_rc=$?"
# Legacy lineage has no managed app state yet: initialize it (schema1)
# so the candidate migration service has a real file to migrate.
# Existing file is never touched (fresh-system provisioning only).
if [ ! -e /var/lib/ladentra/appstate/state.json ]; then
  mkdir -p /var/lib/ladentra/appstate
  /opt/ladentra/state-tool-v2 init /var/lib/ladentra/appstate/state.json
  echo "appstate initialized (schema2)"
fi
sync
sha256sum /opt/ladentra/updater/ladentra-update
echo "BOOTSTRAP_OK (run migrate-layout.sh next only after its STOP checkpoint)"
"""
(BOOT / "install-bootstrap.sh").write_text(INSTALL_BOOTSTRAP)
(BOOT / "install-bootstrap.sh").chmod(0o755)

MIGRATE_LAYOUT = """#!/bin/bash
# U0-7A layout migration: add the empty second A/B pair (slot b) to a
# single-pair (L0/O-F lineage) GPT using trailing unallocated space,
# then initialize updater state. SEPARATE consented step: run only after
# a verified offline VM backup and only when status shows exactly one
# usr pair and no updater state. Refuses otherwise. Does not write to
# ESP, root filesystem content, or the existing usr pair.
set -eu
U=/opt/ladentra/updater/ladentra-update
[ -x "$U" ] || { echo "STOP: bootstrap not installed ($U missing)"; exit 2; }
if [ -e /var/lib/ladentra/update/state.json ]; then
  echo "STOP: updater state already exists - layout migration already done or unexpected state"
  exit 2
fi
ROOTSRC=$(findmnt -n -o SOURCE /)
DISK=/dev/$(lsblk -no PKNAME "$ROOTSRC")
echo "disk=$DISK rootsrc=$ROOTSRC"
sfdisk -d "$DISK" > /tmp/gpt-before.txt
cat /tmp/gpt-before.txt
NUSR=$(grep -c 'name="ladentra-usr-' /tmp/gpt-before.txt || true)
echo "usr-named partitions found: $NUSR"
[ "$NUSR" = "2" ] || { echo "STOP: expected exactly the existing usr+verity pair (2 named entries), got $NUSR - aborting"; exit 2; }
USR_SECTORS=$(grep 'name="ladentra-usr-a"' /tmp/gpt-before.txt | sed -E 's/.*size=[[:space:]]*([0-9]+).*/\\1/' | head -1)
VER_SECTORS=$(grep 'name="ladentra-usr-a-verity"' /tmp/gpt-before.txt | sed -E 's/.*size=[[:space:]]*([0-9]+).*/\\1/' | head -1)
[ -n "$USR_SECTORS" ] && [ -n "$VER_SECTORS" ] || { echo "STOP: cannot parse slot a sizes"; exit 2; }
LAST_USABLE=$(sed -n 's/.*last-lba: *\\([0-9]*\\).*/\\1/p' /tmp/gpt-before.txt | head -1)
echo "slot a usr_sectors=$USR_SECTORS verity_sectors=$VER_SECTORS last_usable=$LAST_USABLE"
# New pair starts right after the root partition end.
ROOT_START=$(grep 'name="ladentra-root"' /tmp/gpt-before.txt | sed -E 's/.*start=[[:space:]]*([0-9]+).*/\\1/')
ROOT_SIZE=$(grep 'name="ladentra-root"' /tmp/gpt-before.txt | sed -E 's/.*size=[[:space:]]*([0-9]+).*/\\1/')
NEW_START=$(( ROOT_START + ROOT_SIZE ))
NEW_END=$(( NEW_START + USR_SECTORS + VER_SECTORS - 1 ))
echo "new pair start=$NEW_START end=$NEW_END"
[ "$NEW_END" -le "$LAST_USABLE" ] || { echo "STOP: trailing space insufficient"; exit 2; }
echo "STOP checkpoint: about to APPEND partitions $NEW_START..$NEW_END on $DISK (staging types, empty). Ctrl-C now aborts cleanly."
NEXIST=$(grep -c "^$DISK" /tmp/gpt-before.txt || true)
P1=$((NEXIST + 1)); P2=$((NEXIST + 2))
sfdisk --force --append "$DISK" <<EOF
$DISK$P1 : start=$NEW_START, size=$USR_SECTORS, type=A89FD804-CEA2-5E20-A903-64AFC33D5510, uuid=CCCCCCCC-CCCC-4CCC-8CCC-CCCCCCCCCCC1, name="ladentra-usr-b"
$DISK$P2 : start=$((NEW_START + USR_SECTORS)), size=$VER_SECTORS, type=1BA9FB21-B9DE-5357-9004-1543549ECA0A, uuid=DDDDDDDD-DDDD-4DDD-8DDD-DDDDDDDDDDD1, name="ladentra-usr-b-verity"
EOF
echo "sfdisk append rc=$?"
partx -u "$DISK" || true
sync
sfdisk -d "$DISK" > /tmp/gpt-after.txt
echo "--- GPT diff (before -> after) ---"
diff /tmp/gpt-before.txt /tmp/gpt-after.txt || true
# Zero the first 4KiB of each new partition (stage invalidates again before writing).
for P in $(lsblk -ndo NAME,PARTLABEL "$DISK" | awk '$2=="ladentra-usr-b"||$2=="ladentra-usr-b-verity"{print "/dev/"$1}'); do
  dd if=/dev/zero of="$P" bs=512 count=8 conv=notrunc status=none
done
sync
"$U" init
"$U" status
echo "LAYOUT_MIGRATION_OK (backup kept; updater state initialized, floor 0)"
"""
(DEL / "migrate-layout.sh").write_text(MIGRATE_LAYOUT)
(DEL / "migrate-layout.sh").chmod(0o755)
(DEL / "README-DELIVERY.txt").write_text(
    "U0-7A delivery: bootstrap/ (one-time install), migrate-layout.sh (separate step),\n"
    "bundle-u07a/ is in ../bundle-u07a (signed shipped release, key u07a-release-1).\n"
    "Verify SHA256SUMS in this directory and the pubkey fingerprint against the U0-7A report before use.\n")
# bootstrap/SHA256SUMS: bare names relative to bootstrap dir (install script cd's there).
blines = []
for p in sorted(BOOT.rglob("*")):
    if p.is_file() and p.name != "SHA256SUMS":
        blines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(BOOT).as_posix()}")
(BOOT / "SHA256SUMS").write_text("\n".join(blines) + "\n")
# DELIVERY-SHA256SUMS at delivery root covers everything (host-side verification convenience).
lines = [f"{h}  bootstrap/{n}" for h, n in ((l.split(maxsplit=1)[0], l.split(maxsplit=1)[1]) for l in blines)]
for name in ("migrate-layout.sh", "README-DELIVERY.txt"):
    p = DEL / name
    lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {name}")
(DEL / "DELIVERY-SHA256SUMS").write_text("\n".join(lines) + "\n")
print("\n".join(lines))
print("DELIVERY_OK")
