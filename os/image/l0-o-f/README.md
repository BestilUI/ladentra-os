# L0 O-D-R1 profile — empty `/etc` and `/var` with early rw root

This profile is the LAD-002O-D-B-R1 build. It keeps the accepted O-B/O-C storage
chain (GPT, ESP, separate EROFS `/usr`, dm-verity hash partition, UKI with
`usrhash`, writable ext4 root, merged `/usr`) and changes only the mutable
root content:

- the root partition no longer copies the build-root `/etc`, `/var` or `/home`;
- the built RAW has an empty `/etc` and a `/var` containing only the empty
  structural `log/journal` directory;
- package defaults needed for login are moved to an explicit
  `/usr/share/factory/etc` whitelist;
- `systemd-sysusers`, `systemd-tmpfiles`, PID 1 preset policy and
  `systemd-firstboot` perform the first-boot initialization;
- the root password is supplied only by the external QEMU fw_cfg credential
  `passwd.hashed-password.root`; the image contains no test hash;
- the kernel command line contains a standalone `rw` so the writable root is
  rw before switch-root and host PID 1; `/usr` remains EROFS ro on dm-verity
  via `mount.usrflags=ro`.

## Files

| File | Purpose |
|---|---|
| `mkosi.conf` | O-D profile; same snapshot, package set, layout and R6C packages as O-C |
| `mkosi.prepare` | R6C marker and `_rl_pending_eof` build guard (same as O-C) |
| `mkosi.postinst` | builds the explicit factory whitelist and read-only provenance manifests |
| `mkosi.repart/00-esp.conf` | 1024 MiB VFAT ESP, copies `/boot` and `/efi` |
| `mkosi.repart/10-usr.conf` | 1280 MiB EROFS `/usr`, `Verity=data` |
| `mkosi.repart/11-usr-verity.conf` | 32 MiB verity hash, `Verity=hash` |
| `mkosi.repart/20-root.conf` | 1024 MiB ext4 root, 1504 MiB reserve, empty `/etc`/`/var` |
| `mkosi.extra/usr/lib/tmpfiles.d/ladentra-factory.conf` | explicit factory copy/merge rules |
| `mkosi.extra/usr/lib/tmpfiles.d/audit.conf` | removes audit factory copies not in the L0 whitelist |
| `mkosi.extra/usr/lib/tmpfiles.d/tpm2-tss.conf` | removes TPM2 FAPI factory copies not in the L0 whitelist |

## Factory whitelist

The build-time manifest `/usr/share/ladentra/factory-manifest.tsv` records each
file, source package/version, mode, intended owner and SHA-256. The list is:

- `/etc/pam.d/*` — full PAM stack from `pambase`, `util-linux`, `shadow`, `kbd`;
- `/etc/security/*` — `access.conf`, `faillock.conf`, `group.conf`,
  `limits.conf`, `namespace.conf`, `namespace.init`, `pam_env.conf`,
  `pwhistory.conf`, `time.conf` from `pam`;
- `/etc/login.defs` (`shadow`), `/etc/inputrc` (`readline` 8.3.6-3),
  `/etc/bash.bashrc` and `/etc/bash.bash_logout` (`bash` 5.3.20-3);
- `/etc/profile`, `/etc/profile.d/locale.sh`, `/etc/nsswitch.conf`,
  `/etc/shells`, `/etc/securetty`, `/etc/issue`, `/etc/ld.so.conf`,
  `/etc/host.conf`, `/etc/hosts`, `/etc/fstab`, `/etc/crypttab`,
  `/etc/arch-release`, `/etc/subuid`, `/etc/subgid` (`filesystem`);
- `/etc/environment` (`pam`);
- `/etc/skel/.bash_logout`, `.bash_profile`, `.bashrc` (`bash` 5.3.20-3);
- `/etc/locale.conf`, `/etc/vconsole.conf` (`systemd` factory fallback);
- `/etc/passwd`, `/etc/group`, `/etc/shadow`, `/etc/gshadow` — minimal
  root-only fallback from the `filesystem` package; not a populated account
  database and not used when sysusers succeeds.

Explicitly excluded: CA/TLS, audit policy, TPM2 FAPI profiles, SSH, udev,
X11, pacman/makepkg, systemd `/etc` overrides, `/etc/machine-id`,
`/etc/ld.so.cache`, `/var/lib/pacman`, journals, caches, credentials and all
test data.

## First boot

1. PID 1 detects first boot from missing `/etc/machine-id`, writes
   `uninitialized` and bind-mounts a transient `/run/machine-id`; it applies
   the preset policy (`getty@.service`, `getty@tty1`, sockets, etc.).
2. `systemd-sysusers` creates root and system users/groups from
   `/usr/lib/sysusers.d`; root shell resolves to `/bin/bash` through the
   merged-`/usr` symlink. If `passwd.hashed-password.root` is present it is
   applied exactly when root is created; otherwise root is
   `!unprovisioned`.
3. `systemd-tmpfiles-setup-dev-early` (graceful) and
   `systemd-tmpfiles-setup-dev` handle `/dev`; sysusers is ordered before the
   non-graceful dev pass.
4. `systemd-tmpfiles-setup` copies the factory whitelist into `/etc`, creates
   `/var` state directories and the persistent journal directory, using
   `C`/`C+` merge semantics that never overwrite an existing user file.
5. `systemd-firstboot` runs headless (`systemd.firstboot=headless`), imports
   `passwd.hashed-password.root` if needed, and does not prompt.
6. `ldconfig.service` rebuilds `/etc/ld.so.cache` after the factory
   `ld.so.conf` is present.
7. `systemd-machine-id-commit.service` commits the transient machine ID to
   `/etc/machine-id` after `first-boot-complete.target`.
8. journald, serial getty, `getty@tty1`, login/PAM and multi-user start.

No custom preset wrapper is used. systemd 262.2 PID 1 calls
`manager_preset_all()` on first boot; `systemd-firstboot(1)` documents this
behavior, and the unit files contain no `systemd-preset-all.service`.

## Build

```
cd /home/vladislav/Ladentra
mkosi -C os/image/l0-o-d-r1 --force build
```

The build uses the same Arch snapshot `2026/12/06`, `CacheOnly=always`,
`RepartOffline=yes`, `base linux` and the local R6C Bash/Readline packages as
O-C. No Btrfs, Secure Boot, TPM, second slot or updater is added.
