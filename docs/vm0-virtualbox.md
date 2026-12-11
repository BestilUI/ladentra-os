# Ladentra-VM0 — VirtualBox setup (public-safe)

Status: provisioning completed in VM0-A-R2 and VDI export + first
VirtualBox boot completed in VM0-A-R3 (see
`build/vm0/a-r3/CHECKPOINT.md`). VM `Ladentra-VM0` was left running at
the login prompt for interactive user login. This document describes
the layout and configuration. It contains no passwords, hashes, or
private machine data.

## Intended layout (Windows host)

- VM name: `Ladentra-VM0`
- Folder: `D:\VirtualBox VMs\Ladentra-VM0\`
- Disk: one standalone dynamic VDI converted from a provisioned QCOW2
  overlay over the accepted O-F image (`qemu-img convert -O vdi`, no
  intermediate raw copy, no backing file). The VDI is a private local
  artifact — do not publish it.
- Local root password for first login is delivered in a private file next
  to the VM (`Ladentra-VM0-password.txt`); never commit it.

## VirtualBox configuration

- Guest OS: Linux x86_64 (64-bit)
- Firmware: EFI, Secure Boot off
- CPU: 4 vCPU; RAM: 4096 MiB
- Storage: SATA (AHCI) controller, disk on port 0 device 0
  (kernel has `ahci`, `libahci`, `libata`, `sd_mod` built in)
- Graphics: VMSVGA, 3D acceleration off; ACPI on
- Boot order: hard disk first (EFI fallback `BOOTX64.EFI` exists in the
  image ESP, so a fresh NVRAM can find the bootloader)
- Network: none; shared folders/clipboard/drag-and-drop: disabled
- Serial (optional diagnostics): COM1 to a host file to observe the
  `console=ttyS0` boot log up to the login prompt

Create with VBoxManage (adjust paths to the installed version):

```text
VBoxManage createvm --name Ladentra-VM0 --ostype Linux_64 \
  --basefolder "D:\VirtualBox VMs" --register
VBoxManage modifyvm Ladentra-VM0 --firmware efi --memory 4096 --cpus 4 \
  --graphicscontroller vmsvga --accelerate-3d off --nic1 none \
  --clipboard-mode disabled --drag-and-drop disabled --boot1 disk
VBoxManage storagectl Ladentra-VM0 --name SATA --add sata --controller IntelAhci
VBoxManage storageattach Ladentra-VM0 --storagectl SATA --port 0 --device 0 \
  --type hdd --medium "D:\VirtualBox VMs\Ladentra-VM0\Ladentra-VM0.vdi"
VBoxManage startvm Ladentra-VM0 --type gui
```

## First boot expectations

The exported disk is already provisioned (first boot done under QEMU
with an external systemd credential, PAM login verified, health PASS,
clean shutdown). In VirtualBox it performs an ordinary boot to the
tty1 login prompt; log in with the local password file
(`Ladentra-VM0-password.txt` next to the VM). VM0-A-R3 evidence: serial
log reaches Multi-User System, getty on tty1 and serial getty started,
`archlinux login:` prompt presented, machine-id matches the
provisioned disk. A successful VirtualBox boot of a pre-provisioned
disk is **not** evidence of genuine first boot inside VirtualBox itself.

## Provisioning root cause and fix (VM0-A-R1/R2)

VM0-A first boots failed because the `passwd.hashed-password.root`
credential file ended with a trailing LF: glibc `putspent()` inside
`systemd-sysusers` rejects LF in the password field (EINVAL, debug-only
log), the atomic account write aborts, and root stays locked. The fix
is in the provisioning writers (`tests/smoke/vm0_credential.py`,
`tests/smoke/fs0_d1.py:ensure_credentials`): write the sha512crypt hash
as exact bytes with no LF/CR/NUL and validate format and roundtrip
before any QEMU launch. With the fixed writer, genuine unseeded first
boot and ordinary boot both pass (VM0-A-R2). Do not edit `/etc/shadow`
manually or seed credentials by bypassing this procedure.
