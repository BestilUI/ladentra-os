# L0 experimental disk layout

**Status:** design proposal for LAD-002O-A. **NOT IMPLEMENTED.** No image was
built and no VM was started for this task. This document is not an approved
product storage format and does not close L0; A/B rollback remains U0.

## 1. Sources and scope

- Acceptance source: `docs/L0_FIRST_BOOT.md`
  (SHA-256 `72ec7943a4452de4263668955af11bb785472a2dc0eee876d8d6235860855c52`).
- Architecture source: `docs/OS_ARCHITECTURE.md` v0.2.2
  (SHA-256 `dd77fc3db9b3453ffdc2abbdd5f202b4e70804a61d56d6557c75dd29635b2ae7`),
  especially §12, §14, §16 and §18. The approved ADRs are not rewritten here.
  The L0 document header still cites the historical v0.2.0 reference; the
  restored v0.2.2 document was used for the architecture mapping, and the L0
  acceptance text was not changed.
- Current immutable reference image:
  `build/shutdown-diagnostics/r8b-r5-auto-r6c/mkosi-out/ladentra-r6c-fixed.raw`
  (SHA-256 `d356dfc4caeac3f0a81583cd0c8d9b2f951653c23382bc9ab6e7f83b65add5dc`).
  It is used only as a measurement/test reference.
- The accepted R6C Bash/Readline packages and patches are not changed or
  rebuilt.

The L0 requirement is a minimal UEFI-first-boot experiment: systemd-boot,
UKI, read-only `/usr` protected by dm-verity, a matching `usrhash` in the UKI,
writable state, empty-state initialization, boot counting/health confirmation
and clean shutdown. It does not require A/B, an updater or Secure Boot.

## 2. Measured facts from the R6C reference

Measurements were read from the immutable RAW file without mounting or
booting it:

| Fact | Value |
|---|---|
| RAW virtual size | 1,786,262,016 bytes (1.66 GiB) |
| GPT | ESP + one root partition; no separate `/usr` |
| ESP | 1,048,576 sectors = 512 MiB; QEMU/OVMF booted it |
| Root partition | 2,438,136 sectors = 1.1626 GiB |
| Root filesystem | ext4, 4,096-byte blocks, 304,767 blocks |
| Root filesystem used | 862,760,960 bytes = 822.7 MiB |
| Root filesystem free | 385,564,672 bytes = 367.7 MiB |
| `/usr` | 727,493,832 bytes apparent = 693.8 MiB; 772 MiB on disk |
| `/etc` (populated prototype) | 1,565,868 bytes = 1.5 MiB apparent; 3.7 MiB on disk |
| `/var` (populated prototype) | 3,868,365 bytes = 3.7 MiB apparent; 5.7 MiB on disk |
| UKI | 232,796,160 bytes = 222.0 MiB |
| UKI initrd (` .initrd`) | 215,206,808 bytes = 205.2 MiB |
| UKI kernel (` .linux`) | 17,453,568 bytes = 16.6 MiB |
| ESP free space | 302,182,400 bytes = 288.2 MiB |
| UKI kernel version | `7.3.7-arch1-1` |
| Current UKI command line | `console=tty0 console=ttyS0,115200n8 systemd.firstboot=headless` |
| Current `usrhash` | absent |
| Current boot counter | absent; UKI is named `ladentra-7.3.7-arch1-1.efi` |
| Merged `/usr` symlinks | `/bin -> usr/bin`, `/sbin -> usr/bin`, `/lib -> usr/lib`, `/lib64 -> usr/lib64` |

The current image is a hybrid El Torito/ISO image (`file` reports ISO 9660)
with a valid GPT. The L0 experiment should use a pure GPT image
(`ElTorito=no`) so the disk layout is unambiguous. This is a build choice, not
a change to the accepted R6C image.

The current root filesystem has `/usr` on the writable root ext4, so it cannot
satisfy `findmnt /usr` read-only or dm-verity criteria. That is the problem the
proposed split layout solves.

## 3. Tool and feature audit

Versions and paths on the current host:

| Component | Version / evidence |
|---|---|
| mkosi | 27.1-1 |
| systemd / systemd-repart / bootctl / ukify | 262.2-1 (systemd 262) |
| veritysetup / cryptsetup | 2.8.9-1 |
| e2fsprogs | 1.47.4-1 |
| erofs-utils | 1.9.4-2 (`mkfs.erofs` present) |
| squashfs-tools | 4.7.5-1 |
| dosfstools | 4.2-5 |
| QEMU | 11.1.4 |
| OVMF | edk2-ovmf 202611-1 |
| Kernel in R6C image | 7.3.7-arch1-1 |
| Host kernel modules/config | `CONFIG_DM_VERITY=y`, `CONFIG_EXT4_FS=y`, `CONFIG_EROFS_FS=m`, `CONFIG_SQUASHFS=y` |
| Initrd generators in current R6C initrd | `systemd-gpt-auto-generator`, `systemd-veritysetup-generator`, `systemd-fstab-generator`, `systemd-veritysetup` |
| Current image kernel modules | `erofs.ko.zst`, `squashfs.ko.zst`, `dm-verity.ko.zst` |
| Host initrd generators | `mkinitcpio` and `dracut` are **not installed**; mkosi 27.1's built-in initrd is available |

Verified tool capabilities relevant to this design:

- **systemd-repart 262** has `Verity=data`, `Verity=hash`,
  `Verity=signature`, `VerityMatchKey=`, `Type=usr`, `Type=usr-verity`,
  `Format=erofs`, `CopyFiles=`, `MakeDirectories=`, `MakeSymlinks=`,
  `--offline=`, `--json=`, and `--split=`.
- `repart.d(5)` states that if verity UUIDs are not explicitly configured,
  the data partition UUID is the first 128 bits of the verity root hash and
  the hash partition UUID is the final 128 bits. This is the DPS discovery
  rule that `usrhash=` uses.
- **mkosi 27.1** supports `Format=disk` with custom `RepartDirectories=`,
  `Seed=`, `OutputSize=`, `RepartOffline=`, `SplitArtifacts=roothash`,
  `UnifiedKernelImageFormat=` and `KernelInitrdModules=`. Its source
  (`mkosi/partition.py`) collects a verity roothash and emits `usrhash=` for
  a `usr*` partition, or `roothash=` for a `root*` partition.
- **mkosi documentation** explicitly says that when root or `/usr` is created
  with verity, mkosi automatically adds `roothash=` or `usrhash=` to the
  kernel command line. `mount.usr=` should then not be set to a partition
  UUID.
- For the L0 disk image the verity pair is defined directly with
  `systemd-repart`'s `Verity=` settings. The `mkosi --verity=` option is aimed
  at extension/portable images and is not the switch that creates this disk
  layout; mkosi's role is to pass the repart definitions through and parse
  the resulting `usrhash`.
- **systemd-gpt-auto-generator 262** understands `mount.usr=dissect` and
  `usrhash=`, discovers the `usr` and `usr-verity` partitions by their GPT
  type UUIDs, and synthesizes a `/sysusr/usr` mount plus a bind mount to
  `/sysroot/usr`. This is the upstream split-/usr initrd mechanism.
- **systemd-veritysetup-generator 262** supports `usrhash`,
  `systemd.verity_usr_data=`, `systemd.verity_usr_hash=` and
  `systemd.verity_usr_options=`.
- **systemd-stub / ukify 262** pass the UKI's `.cmdline` content to the
  kernel. `ukify` itself does not compute a verity hash; mkosi adds the
  `usrhash=` command-line argument before building the UKI. The hash is
  therefore inside the UKI's `.cmdline` section, not a separate `.roothash`
  PE section. That satisfies "UKI contains the corresponding usrhash" for the
  L0 test.
- **systemd-boot 262** implements boot counting, `LoaderBootCountPath`, and
  `systemd-bless-boot.service`; the service is pulled in by
  `systemd-bless-boot-generator` when boot counting is active.
- The current R6C main initrd already contains the required gpt-auto/veritysetup
  generators, but does not show `erofs.ko` in that archive. The mkosi 27.1
  default initrd configuration (`mkosi cat-config`) already lists `erofs` and
  `dm-verity` in `KernelModules`; the proposed explicit
  `KernelInitrdModules=erofs dm-verity` is a safety net. The current image
  contains `erofs.ko` and `dm-verity.ko`, so no package installation is
  needed on the host.

A temporary `mkosi cat-config` run accepted the proposed key names
(`RepartDirectories`, `Seed`, `OutputSize`, `ElTorito`, `RepartOffline`,
`KernelInitrdModules`, `UnifiedKernelImageFormat`) with exit code 0. This was
configuration parsing only, not a build or VM.

Not assumed:

- No claim that `mkosi`/systemd-repart/verity/bless works end-to-end yet.
  Every item below is a design hypothesis to be tested in O-B–O-G.
- No host package installation, sudo, loop device, physical disk or VM is
  used by this design task.

## 4. Layout and filesystem alternatives

| Option | Result for L0 |
|---|---|
| Current R6C: one writable ext4 root, `/usr` inside it | Fails read-only `/usr`, dm-verity and usrhash. |
| Whole root read-only + separate `/etc`/`/var` | More partitions and machine-id/state binding than L0 needs; root writable is explicitly allowed for the writable state in this experiment. |
| Full A/B root or A/B `/usr` + updater | U0 scope; not L0. |
| **Selected: ESP + one read-only `/usr` A + matching verity hash + writable ext4 root** | Directly targets the L0 criteria; one slot only; leaves room for B in U0. |

Filesystem comparison for the read-only system partition:

| Candidate | Advantages | Disadvantages for L0 |
|---|---|---|
| ext4 mounted `ro` over dm-verity | Mature, current tooling, simple recovery; current `/usr` is 772 MiB on disk. | No compression; journal/clean-mount concerns; larger partition; read-only is a mount policy, not a filesystem property. |
| **EROFS over dm-verity** | Read-only by design, compressed, supported by `systemd-repart` `Format=erofs`, `mkfs.erofs` 1.9.4, kernel module present in image; systemd DDI tooling uses it. | Needs `erofs` module in the initrd; `mkfs.erofs` is a host build tool; no in-place repair. |
| SquashFS over dm-verity | Mature read-only compressed FS; kernel module present. | Fewer systemd/DDI-specific advantages than EROFS; no reason to prefer it here. |
| Btrfs read-only subvolume | Snapshots/rollback later. | Not needed for L0; more complexity; no A/B here. |

**Main L0 option: EROFS for the `/usr` data partition.** It makes read-only
semantics structural, compresses the current 772 MiB tree, and is directly
supported by the already installed `systemd-repart` and `mkfs.erofs`.
**Fallback for O-B/O-C:** ext4 mounted read-only, if EROFS cannot be mounted
early enough in the initrd. The fallback is not a product decision.

The writable root remains ext4: it is the current format, is supported by
systemd-repart, and keeps `/etc`, `/var` and `/home` simple. Btrfs and separate
`/var`/`/home` partitions are deferred.

## 5. Proposed GPT layout (L0 A set)

All sizes are fixed and 1 MiB aligned. Partition numbers follow the
`systemd-repart` file-name order; discovery is by GPT type, not number.

| # | Purpose | Minimum / L0 fixed | GPT type UUID / type | Label | Filesystem | Mount | Access | Content source | Created by | Boot dependency |
|---:|---|---:|---|---|---|---|---|---|---|---|
| 1 | ESP | 768 MiB / 1024 MiB | `c12a7328-f81f-11d2-ba4b-00a0c93ec93b` / `esp` | `ladentra-esp` | VFAT | `/boot` | rw | mkosi-installed systemd-boot, UKI, loader entries | mkosi + systemd-repart at image build | UEFI firmware; systemd-boot |
| 2 | `/usr` A data | 1024 MiB / 1280 MiB | `8484680c-9521-48c6-9c11-b0720656f69e` / `usr-x86-64` | `ladentra-usr-a` | EROFS | `/usr` | ro | build-root `/usr` (merged-/usr) | systemd-repart at image build | usr-verity partition; UKI `usrhash=` |
| 3 | `/usr` A verity hash | 16 MiB / 32 MiB | `77ff5f63-e7b6-4633-acf4-1565b864c0e6` / `usr-x86-64-verity` | `ladentra-usr-a-verity` | none (dm-verity hash blob) | none | ro | generated from partition 2 by systemd-repart | systemd-repart at image build | partition 2; `systemd-veritysetup` |
| 4 | Writable root | 512 MiB / 1024 MiB | `4f68bce3-e8cd-4db1-96e7-fbcaf984b709` / `root-x86-64` | `ladentra-root` | ext4 | `/` | rw | empty structural tree only (`MakeDirectories`/`MakeSymlinks`) | systemd-repart at image build | GPT root discovery; systemd |
| — | Reserved U0 tail | none / 1504 MiB | no GPT entry in L0 | — | unallocated | — | — | future B `/usr` data + hash only | U0, not L0 | U0 |

The total image size is **4864 MiB (4.75 GiB)**:
1024 + 1280 + 32 + 1024 + 1504 = 4864 MiB. A minimal L0 image without the U0
reserve is 3360 MiB (3.28125 GiB); that smaller variant is allowed for an
early experiment but is not the recommended test image.

The table's minimum sizes (768 + 1024 + 16 + 512 = 2320 MiB) are a tight
experimental floor: 768 MiB ESP still fits one UKI plus the bootloader,
1 GiB `/usr` fits the current 772 MiB tree with only modest ext4 headroom,
16 MiB hashes cover 1 GiB of data with about a 2× margin, and 512 MiB root is
enough for initial state. The fixed L0 sizes above are recommended because
they also cover the ext4 fallback, two UKIs and a larger state/journal; the
minimum set is not the default build configuration.

The reserved tail is not a second slot and has no GPT partition. U0 may add:

- `ladentra-usr-b` (`usr-x86-64`, EROFS, verity data);
- `ladentra-usr-b-verity` (`usr-x86-64-verity`, verity hash);
- a second UKI on the ESP with its own `usrhash=`;
- no second root partition: the writable root is shared, matching the
  preferred §14 direction of A/B only for `/usr`.

ESP size is enough for two 222 MiB UKIs plus systemd-boot and loader entries:
1024 MiB - 2 × 222.0 MiB ≈ 580 MiB free. The current 512 MiB ESP has only
288.2 MiB free and cannot hold a second full UKI.

The root partition is deliberately **not** a copy of the current populated
root. It contains only structural directories and merged-/usr symlinks; the
actual `/etc` and `/var` content is created from documented factory/sysusers/
tmpfiles provision on first boot. This avoids carrying host data, passwords or
machine-id into the image.

## 6. Size derivation

The sizes are derived from the measured R6C image, not invented:

- **ESP 1024 MiB.** Current ESP 512 MiB with a 222.0 MiB UKI and 288.2 MiB
  free. Two UKIs need at least ~444 MiB plus bootloader/entries; 1024 MiB
  provides ~580 MiB margin for U0 and future kernel/initrd growth.
- **`/usr` data 1280 MiB.** Current `/usr` is 772 MiB on disk and 693.8 MiB
  apparent, containing a 177 MiB kernel-module tree. A separate ext4
  fallback needs at least ~1 GiB after metadata and headroom; 1280 MiB gives
  about 500 MiB (65%) headroom. EROFS compression should use substantially
  less, but the fixed size also covers the ext4 fallback without resizing.
- **Verity hash 32 MiB.** For 4096-byte data/hash blocks and SHA-256:
  - 1 GiB data = 262,144 data blocks;
  - level 0 = ⌈262,144 / 128⌉ = 2,048 blocks;
  - level 1 = ⌈2,048 / 128⌉ = 16 blocks;
  - level 2 = 1 block;
  - total = 2,065 blocks = 8,458,240 bytes ≈ 8.1 MiB.
  32 MiB is about four times that and still covers a 2 GiB `/usr` data
  partition (about 16.9 MiB of hashes). It does not cover a 4 GiB data
  partition, which is outside L0.
- **Writable root 1024 MiB.** The current populated `/etc` and `/var` are
  only 3.7 MiB and 5.7 MiB on disk, and all non-`/usr` root usage is about
  51 MiB. One GiB is roughly twenty times the observed non-`/usr` usage and
  leaves room for persistent journal, first-boot state and reboot tests.
  A 512 MiB minimum is possible for a throw-away experiment, but not the
  recommended test size.
- **Reserved tail 1504 MiB.** B `/usr` 1280 MiB + B hash 32 MiB = 1312 MiB;
  the tail is 1504 MiB, leaving 192 MiB alignment/growth margin. No B
  partition exists until U0.

All partition sizes are multiples of 4096 bytes and 1 MiB aligned. Labels fit
the GPT 36-character limit.

## 7. GPT identity and partition UUID rules

Discovery is by GPT type UUID and, for verity, by the hash-derived partition
UUIDs. Labels are human-readable only.

- **ESP:** type `esp` (UEFI UUID above); label `ladentra-esp`. Its partition
  UUID may be derived by systemd-repart from a fixed `Seed=`; it is not used
  for `/usr` discovery.
- **`/usr` data A:** type `usr-x86-64`; label `ladentra-usr-a`; data UUID is
  the first 128 bits of the verity root hash. Do **not** set an explicit
  `UUID=` on this partition; an explicit UUID would break `usrhash=`
  discovery.
- **`/usr` verity A:** type `usr-x86-64-verity`; label
  `ladentra-usr-a-verity`; partition UUID is the final 128 bits of the
  verity root hash. Again, do not set `UUID=`.
- **Writable root:** type `root-x86-64`; label `ladentra-root`; UUID derived
  from the fixed `Seed=` (or explicitly recorded in the manifest). It is not
  verity-protected.
- **GPT disk GUID:** derived from `Seed=`; fixed in `mkosi.seed` for
  reproducible non-verity partition metadata. The seed is not a secret.
- **Verity match key:** `VerityMatchKey=ladentra-usr-a` on both data and hash.
  U0 uses a distinct key and distinct labels for B; a UKI's `usrhash=` selects
  the correct pair without ambiguity.
- **Future B:** `ladentra-usr-b` / `ladentra-usr-b-verity`, same type UUIDs,
  different hash-derived UUIDs, match key `ladentra-usr-b`.
- **No `/var` partition in L0.** `/var` lives on the writable root. A future
  separate `/var` partition would require the DPS machine-id HMAC rule; that
  is deliberately not added to L0.

## 8. Boot chain and mount order

Expected chain (to be verified in O-B/O-C; this is not a claim that it has
already run):

1. **UEFI/OVMF** loads `EFI/BOOT/BOOTX64.EFI` or the NVRAM systemd-boot
   entry from the ESP. Secure Boot is not enabled and no protection is
   claimed.
2. **systemd-boot** reads the ESP/loader configuration, finds the UKI under
   `EFI/Linux/`, selects it, decrements the boot counter in the UKI filename
   and records `LoaderBootCountPath` (and `LoaderDevicePartUUID`).
3. **systemd-stub** inside the UKI loads `.linux`, `.initrd` and `.cmdline`.
   The command line contains `root=gpt-auto mount.usr=dissect` and the
   mkosi-generated `usrhash=<64 hex>`. The UKI/`usrhash` is unsigned; no
   authenticated boot chain is claimed.
4. **Linux/initramfs** starts systemd in the initrd; udev and the systemd
   generators run.
5. **Root discovery:** `systemd-gpt-auto-generator` finds the `root-x86-64`
   partition on the disk reported by `LoaderDevicePartUUID` and creates
   `sysroot.mount` for `/sysroot`.
6. **`/usr` discovery:** with `mount.usr=dissect` and `usrhash=`,
   `systemd-gpt-auto-generator`/`systemd-veritysetup-generator` find the
   `usr-x86-64` and `usr-x86-64-verity` partitions by the UUIDs derived from
   the hash.
7. **Verity activation:** `systemd-veritysetup@usr.service` opens
   `/dev/mapper/usr` using the data/hash devices and the supplied root hash.
   A missing, wrong or corrupted hash must fail closed, not fall back to a
   writable or unverified `/usr`.
8. **`/usr` mount:** the verity device is mounted read-only at `/sysusr/usr`
   (the systemd 262 split-/usr mount point), then bind-mounted to
   `/sysroot/usr`. `initrd-usr-fs.target` is reached.
9. **Switch root:** `initrd-switch-root.target` switches to `/sysroot`. `/usr`
   remains the verity-backed EROFS mount and `/` is the writable ext4 root.
10. **Host userspace:** systemd starts; `systemd-sysusers` creates users,
    `systemd-tmpfiles-setup` creates `/etc`/`/var` structure and factory
    files; machine-id/first-boot provisioning runs; journald and getty start.
11. **Health gate:** a L0 health unit ordered before `boot-complete.target`
    verifies `/usr` source/mount/verity, writable state, required services,
    console/getty and journal. Only then may `boot-complete.target` complete.
12. **Bless:** `systemd-bless-boot.service`, ordered after
    `boot-complete.target`, removes the boot counters and marks the UKI good.
    A failed health check leaves the counters and does not bless. No automatic
    A/B fallback or watchdog is implemented in L0.

Root is mounted before `/usr`; `/usr` is mounted in the initrd before
switch-root. The `/sysusr/usr` intermediate mount and bind are required by
the current upstream systemd split-/usr mechanism; they are not a custom
mount script. The design does not assume that `/usr` can be mounted after
switch-root.

## 9. dm-verity and UKI `usrhash` integration

Build-time chain:

1. `systemd-repart` formats the `usr` data partition (EROFS), copies the
   build-root `/usr` into it, and computes the dm-verity hash tree from the
   data partition.
2. It writes the hash tree and verity superblock into the
   `usr-x86-64-verity` partition. For each unique `VerityMatchKey` there must
   be exactly one `Verity=data` and one `Verity=hash` partition.
3. systemd-repart reports the root hash in its `--json` output. mkosi parses
   the `usr` roothash and appends `usrhash=<hex>` to the UKI command line
   (source: `mkosi/partition.py::finalize_roothash`).
4. `ukify` builds the UKI with that `.cmdline`; `bootctl`/mkosi installs the
   UKI on the ESP. `usrhash` is therefore inside the UKI, not supplied by an
   unverified external file.
5. At boot, systemd-veritysetup opens `/dev/mapper/usr`; `findmnt /usr`
   reports the mapper device and `ro`; `dmsetup table usr`/`veritysetup
   status usr` report the verity target.

Verification commands for O-C (not run here):

```sh
findmnt -no SOURCE,FSTYPE,OPTIONS /usr
# expected: /dev/mapper/usr erofs ro,...
dmsetup table usr
dmsetup status usr
veritysetup status usr
tr '\0' '\n' </proc/cmdline | grep '^usrhash='
objcopy --dump-section .cmdline=/tmp/uki-cmdline /boot/EFI/Linux/<uki>.efi
tr '\0' '\n' </tmp/uki-cmdline | grep '^usrhash='
```

The write-rejection test is a normal root attempt to create a file under
`/usr`; EROFS/verity must return an error. A disposable copy of the image may
be used for a corruption-negative test: alter one data or hash block, boot it,
and confirm that verity fails before health/bless. The original immutable
image is never modified.

**Integrity vs authentication.** dm-verity proves that data matches the root
hash supplied in the UKI. Without Secure Boot/UKI signing, a local privileged
attacker can replace both the UKI and the data; this is integrity relative to
the UKI, not authenticated boot. L0 must not claim otherwise. No verity
signature partition is required for L0.

## 10. Writable state and empty `/etc`/`/var`

Policy: the writable ext4 root holds persistent `/etc`, `/var` and `/home`.
`/tmp` and `/run` remain volatile. `/var` is not a separate partition in L0,
so there is no DPS machine-id HMAC binding and no host machine-id in the
image.

Initial image state:

- `/etc` and `/var` are empty directories (only mount points/structural
  directories), not populated copies of the host or the build host.
- The root partition is created with `MakeDirectories=` for `/usr`, `/etc`,
  `/var`, `/home`, `/root`, `/srv`, `/opt`, `/mnt`, `/boot`, `/efi`, plus
  `/proc`, `/sys`, `/dev`, `/run`, `/tmp`.
- Merged-/usr symlinks are created in the root partition before
  `systemd-tmpfiles`: `/bin -> usr/bin`, `/sbin -> usr/bin`,
  `/lib -> usr/lib`, `/lib64 -> usr/lib64`. Without these, merged-/usr paths
  break after switch-root.
- `/usr` contains the read-only factory tree: `/usr/lib/os-release`,
  `/usr/lib/sysusers.d/*`, `/usr/lib/tmpfiles.d/*`, and documented
  `/usr/share/factory/etc/*` defaults.
- The build must move distribution `/etc` defaults into the factory tree,
  rather than pre-populating `/etc` wholesale. This is the systemd
  "empty root" model and is the intended implementation of ADR-009
  invariant 8, not a workaround.

First boot sequence:

1. `systemd-sysusers.service` processes `/usr/lib/sysusers.d` and creates
   `/etc/passwd`, `/etc/group` and `/etc/shadow` as needed. Root and required
   system users must be present. A test-only root password may be provided as
   the `passwd.plaintext-password.root` / `passwd.hashed-password.root`
   credential (systemd-sysusers supports credentials); the credential is
   passed by the QEMU harness, not stored in the image.
2. `systemd-tmpfiles-setup.service` creates `/etc`, `/var`, journal and
   runtime directories, and copies documented factory defaults into `/etc`
   only if the destination does not exist (`C`-style copy). It must not
   overwrite user changes.
3. Machine-id/first-boot provisioning creates a fresh `/etc/machine-id`; no
   host machine-id is included. Hostname/locale/keymap can be headless
   defaults; a root password is not baked into the golden image.
4. PAM configuration (`/etc/pam.d`), NSS configuration
   (`/etc/nsswitch.conf`), login defaults and shells are factory-provisioned
   before getty/login starts.
5. `/var/log/journal` exists if persistent journal is required; journald and
   the console getty start; `/var` write/read/sync works.
6. A state marker written by the health/smoke test (for example
   `/var/lib/ladentra/state-marker` with a boot-unique value) must survive a
   normal reboot and must not be recreated/overwritten.

The minimum documented provision list for O-D is: machine-id, root/system
users, passwd/group/shadow, PAM, nsswitch, login.defs/shells,
inputrc/bash/factory defaults, os-release link/symlink, sysusers/tmpfiles and
journald directories, console/serial-getty access, and a documented local
test credential. systemd unit settings stay in `/usr/lib/systemd`; do not
carry host-specific `/etc/systemd` overrides. No host passwords, SSH keys,
machine-id or user data are copied. Factory reset is explicitly out of scope
for L0.

Idempotence tests: boot with empty state, create marker/config change, reboot,
verify the marker and user changes persist, and verify sysusers/tmpfiles do not
report errors or overwrite. Interrupted first boot is a later robustness item,
not a reason to pre-fill state.

## 11. Boot counting, health check and blessing

L0 uses one UKI with boot counting enabled; there is no B slot and no
automatic rollback.

- Initial UKI filename: `ladentra-<kver>+3-0.efi` (three tries left, zero
  done) via `UnifiedKernelImageFormat=ladentra-&k+3-0.efi` or an equivalent
  `bootctl link --tries-left=3` build step. The exact `mkosi` formatting is
  to be verified in O-F.
- On each boot systemd-boot decrements the counter and sets
  `LoaderBootCountPath`. Before confirmation, `bootctl list` must show the
  counter. `systemd-bless-boot status` must be `indeterminate` while the
  health gate is pending.
- Health unit `ladentra-health-check.service` is a oneshot service, ordered
  after `multi-user.target`/`local-fs.target` and before
  `boot-complete.target`, and is required by that target. A target drop-in
  adds `Requires=multi-user.target` and `After=multi-user.target` so the
  boot-complete point cannot be reached before getty/console and the health
  check. `systemd-bless-boot.service` is already ordered after
  `boot-complete.target`; if the target fails, bless must not run.
- Health checks:
  - `/usr` is a separate mount from `/dev/mapper/usr`, type EROFS (or the
    declared fallback), options `ro`;
  - `dmsetup table`/`status` shows dm-verity for `usr`, and the root hash
    matches the `usrhash=` in `/proc/cmdline` (and the UKI `.cmdline`);
  - a write to `/usr` is rejected;
  - `/var` (and the state marker) is writable; `/etc` is writable for
    first-boot state;
  - `systemd-journald`, `systemd-udevd`, `systemd-logind` as required,
    `multi-user.target`, and `serial-getty@ttyS0` are active; no failed units;
  - the journal is readable and contains a boot-unique health marker;
  - no network dependency: the health script must not wait for
    `network-online.target` or an external server.
- On success the unit writes a boot-ID-specific marker under `/var/lib` and
  exits 0. On failure it exits non-zero; `boot-complete.target` fails, and
  `systemd-bless-boot` does not confirm the slot.

Positive test: boot the `+3-0` UKI, let health pass, wait for
`boot-complete.target`, verify `systemd-bless-boot status` is `good`/`clean`,
verify the `+` counters are gone from the UKI filename, reboot and verify the
state marker persists. No counter should remain after confirmation.

Negative test: use a disposable image/copy with a deliberately failing
health condition (for example a test-only `ladentra.health=fail` command-line
switch or a test fixture unit) and initial `+1-0`. The health unit must fail,
`boot-complete.target` must not complete, and `systemd-bless-boot status`
must remain `indeterminate`/not good while the counter is `+0-1`. Power off
and inspect the ESP; do not claim an automatic fallback. Restore or discard
the disposable copy. This is the required L0 negative scenario, not U0 A/B.

Watchdog/reset-on-hang is not implemented in L0; a hang is investigated
manually. A/B fallback and attempt exhaustion are U0.

## 12. Build integration

Proposed tree (not created by this task):

```
os/image/
  mkosi.conf
  mkosi.seed
  mkosi.prepare
  mkosi.repart/
    00-esp.conf
    10-usr.conf
    11-usr-verity.conf
    20-root.conf
  mkosi.extra/
    usr/lib/ladentra/health-check
    usr/lib/systemd/system/ladentra-health-check.service
    usr/lib/systemd/system/boot-complete.target.d/10-ladentra-health.conf
    usr/lib/sysusers.d/...
    usr/lib/tmpfiles.d/...
    usr/share/factory/etc/...
```

`mkosi.conf` changes from the R6C configuration:

```ini
[Output]
Format=disk
Output=ladentra-l0
OutputDirectory=../../build/mkosi-l0
OutputSize=4864M
Seed=...                 # fixed non-secret UUID from mkosi.seed
RepartDirectories=mkosi.repart
ElTorito=no              # pure GPT, not the accepted hybrid R6C image
SplitArtifacts=uki kernel initrd roothash repart-definitions
ManifestFormat=json

[Content]
Bootable=yes
Bootloader=systemd-boot
UnifiedKernelImages=unsigned
UnifiedKernelImageFormat=ladentra-&k+3-0.efi
KernelModulesInitrd=yes
KernelInitrdModules=erofs dm-verity
KernelCommandLine=console=tty0 console=ttyS0,115200n8 systemd.firstboot=headless root=gpt-auto mount.usr=dissect mount.usrflags=ro
Packages=base linux
PackageDirectories=../../build/packages-r6c

[Build]
RepartOffline=yes
PrepareScripts=mkosi.prepare
```

The exact `mkosi` option section/name must be checked with `mkosi cat-config`
before O-B; the installed 27.1 help and documentation support these options.

Sketch of the repart definitions:

```ini
# 00-esp.conf
[Partition]
Type=esp
Format=vfat
Label=ladentra-esp
CopyFiles=/boot:/
SizeMinBytes=1024M
SizeMaxBytes=1024M

# 10-usr.conf
[Partition]
Type=usr-x86-64
Format=erofs
Label=ladentra-usr-a
CopyFiles=/usr:/
Verity=data
VerityMatchKey=ladentra-usr-a
SizeMinBytes=1280M
SizeMaxBytes=1280M

# 11-usr-verity.conf
[Partition]
Type=usr-x86-64-verity
Label=ladentra-usr-a-verity
Verity=hash
VerityMatchKey=ladentra-usr-a
SizeMinBytes=32M
SizeMaxBytes=32M

# 20-root.conf
[Partition]
Type=root-x86-64
Format=ext4
Label=ladentra-root
SizeMinBytes=1024M
SizeMaxBytes=1024M
MakeDirectories=/usr /etc /var /home /root /srv /opt /mnt /boot /efi /proc /sys /dev /run /tmp
MakeSymlinks=/bin:usr/bin /sbin:usr/bin /lib:usr/lib /lib64:usr/lib64
```

The `CopyFiles=/usr:/` form (source `usr`, target `/`) must be confirmed in
O-B; an incorrect target would place the tree under `/usr/usr`. The
`MakeSymlinks=` first path is the symlink path in the new filesystem and the
second is its target; this was checked against the systemd 262.2 repart source
(`do_make_symlinks`), and the build test remains O-B.

Build and provenance requirements:

- Use `Snapshot=2026/12/06` (or a new pinned snapshot) and the local R6C
  package directory; record the manifest and package hashes. Do not silently
  mix Arch rolling versions. The current R6C JSON manifest records package
  versions but `size: 0`; O-G must supplement it with actual package/artifact
  sizes and checksums so the L0 "artifact size and provenance" criterion has
  real evidence.
- Keep `mkosi.prepare` marker checks and add a file-level
  `_rl_pending_eof` check for the matched Bash/Readline pair: verify the
  symbol is exported by the staged `libreadline.so.8.3` and referenced by the
  staged `bash` binary (for example with `readelf`/`grep -a`). Add a negative
  build test: patched Bash with stock Readline must fail image preparation.
  Do not alter the accepted patches.
- Use `RepartOffline=yes`; no loop device, sudo or host partition changes.
  This is the expected mkosi 27.1 unprivileged path. If offline verity/repart
  cannot produce the image, report the concrete blocker rather than using
  loop devices without permission.
- Do not overwrite the accepted R6C RAW. The L0 output is a separate
  `ladentra-l0` image; R6C remains the immutable control.
- Record QEMU 11.1.4, OVMF 202611, mkosi 27.1-1, systemd 262.2-1,
  cryptsetup/veritysetup 2.8.9-1, erofs-utils 1.9.4-2, e2fsprogs 1.47.4-1,
  kernel 7.3.7-arch1-1, and all local package versions/hashes in the build
  log/manifest.
- Boot counting is part of the image build, but positive/negative health
  results are runtime evidence; the manifest alone is not a PASS.

Licensing for the patched packages:

- Bash and Readline are `GPL-3.0-or-later`; the Ladentra patches are
  derivative works of those programs. Distribution must satisfy GPLv3
  obligations: provide the corresponding source (including patches), the
  license text and notices, and do not impose additional restrictions.
- Declaring the original patch files `MIT OR Apache-2.0` does not relicense
  Bash, Readline or the combined binaries. The MIT/Apache declaration applies
  only to Ladentra's original patch/configuration code. `LICENSE-0BSD` covers
  the Arch-derived packaging files, not upstream Bash/Readline.
- No public image/repository publication is part of L0; before any
  publication, perform the full source-offer/license/SBOM audit. Do not treat
  ADR-010's `MIT OR Apache-2.0` as the license of third-party code.

## 13. Follow-up tasks

The detailed task boundaries are in `docs/l0-plan.md`. Summary:

| Task | Goal | Depends on | Main evidence |
|---|---|---|---|
| O-B | Create experimental GPT, ESP, EROFS `/usr` A, writable root; boot | L0 doc, O-A | `lsblk`, `findmnt`, `bootctl`, QEMU console |
| O-C | Add dm-verity hash and UKI `usrhash`; verify read-only/write rejection | O-B | `dmsetup`, `veritysetup`, `ukify inspect`, corruption-negative |
| O-D | Empty `/etc`/`/var`, sysusers/tmpfiles/factory, first-boot credential/login | O-B | first boot, PAM login, no errors |
| O-E | State persistence across reboot | O-D | marker hash before/after |
| O-F | Boot counting, health unit, boot-complete/bless positive and negative | O-C, O-D | `bootctl list`, bless status, counter, no false confirmation |
| O-G | Final automated L0 matrix and reproducible command/artifacts | O-B–O-F | full matrix, manifest/checksums, clean shutdown |

O-B may need to adjust the exact `CopyFiles`/`MakeSymlinks` syntax if the
installed upstream tool disagrees with this design; O-C may need to combine
the hash/UKI step if mkosi 27.1 requires the verity pair to be present in the
same repart invocation. That is an acceptable boundary adjustment, not an
expansion into U0.

## 14. Open questions and risks

| Item | Current status | Mitigation / decision needed |
|---|---|---|
| `mkosi` auto `usrhash` with separate `/usr` | Verified in source/docs, not run | O-C: inspect `.cmdline`; if absent, fix build integration, not hand-write an untrusted hash file. |
| `mount.usr=dissect` + `systemd-gpt-auto-generator` ordering | Upstream docs/strings observed, not run | O-C: `systemd-analyze`/journal; if the 262.2 mechanism differs, use documented `mount.usr=`/veritytab behavior rather than a custom mount script. |
| EROFS module in initrd | Module exists in image, not in current main initrd | O-B: add `KernelInitrdModules=erofs`; verify `findmnt` sees EROFS; fallback ext4-ro if needed. |
| `systemd-repart` offline verity | Tool supports `--offline`; not run with verity | O-B/O-C: one unprivileged build; if it needs loop devices, report blocker; do not use sudo. |
| Empty `/etc` and PAM before getty | Design only | O-D: verify factory copy ordering; no pre-filled `/etc` workaround. |
| Test root password without image secret | `systemd-sysusers` credentials / `systemd-firstboot` options exist | O-D: use QEMU test credential or documented first-boot provisioning; never commit the password. |
| Boot-complete ordering and bless | Units observed; target drop-in design only | O-F: verify counter remains after failed health; adjust drop-ins only if upstream ordering requires it. |
| One-slot negative test | Design only | Use a disposable image and `+1-0`; verify no bless; do not claim fallback. Restore/discard copy. |
| Verity salt/reproducibility | Root hash may vary with random salt; not measured | Record root hash/manifest; reproducibility of non-verity metadata via `Seed=`; do not promise bit-identical verity yet. |
| 1 GiB ESP / 1.25 GiB `/usr` | Based on R6C measurements | Re-measure after first L0 build; if a two-UKI or ext4 test does not fit, report size evidence before changing layout. |
| `OS_ARCHITECTURE.md` source | Restored v0.2.2, hash verified | Use §12/§14/§16/§18 as design constraints; do not silently change ADRs. |
| Secure Boot/TPM | Not in L0 | No protection claim; do not add signed verity/signature partition to L0. |
| Full A/B rollback | U0 | Reserved tail only; no updater, second slot or fallback implemented here. |

## 15. L0 boundaries versus U0

L0 in this design:

- one `/usr` A data partition and one verity hash partition;
- one UKI with `usrhash` and boot counting;
- writable shared root with `/etc`, `/var`, `/home`;
- empty-state initialization, health gate and clean shutdown;
- no updater, no B slot, no automatic rollback, no signed verity, no Secure
  Boot/TPM, no GUI/installer.

U0, not designed here:

- B `/usr` data + hash in the reserved tail;
- second UKI and `usrhash` for B;
- updater/manifest/signature policy;
- automatic fallback, attempt exhaustion and state migration;
- secure/verified boot chain if approved later.

## 16. References

- `docs/L0_FIRST_BOOT.md`, `docs/OS_ARCHITECTURE.md` v0.2.2.
- `repart.d(5)` and `systemd-repart(8)` 262.2 (installed man pages).
- `systemd-gpt-auto-generator(8)`, `systemd-veritysetup-generator(8)`,
  `systemd-fstab-generator(8)`, `systemd-stub(7)`, `systemd-boot(7)`,
  `systemd-bless-boot.service(8)` 262.2.
- `mkosi.1.md` 27.1 and `/usr/share/doc/mkosi/root-verity.md`.
- UAPI Discoverable Partitions Specification, systemd v262.2
  `src/systemd/sd-gpt.h` (type UUIDs).
- R6C evidence: `build/smoke-runs/r6c/`, `build/smoke-runs/r6c-r1/`,
  `tests/smoke/L0_STATUS.md`.
- Bash/Readline provenance and patches: `os/image/packages/README.md`,
  `os/image/packages/bash/PKGBUILD`,
  `os/image/packages/readline/PKGBUILD`.
