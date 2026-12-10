# L0 empty-state plan and disk audit

**Status:** design/audit only for LAD-002O-D-A. No image build, no QEMU boot, no
change to any accepted image. This document does **not** claim runtime
empty-state PASS and does not close L0.

**O-D-B update (LAD-002O-D-B):** the profile, factory whitelist, manifests,
fixtures and runtime checks were executed. The result was **PARTIAL**: the
empty-state sysusers/tmpfiles/factory/PAM/external-credential path worked, but
PID 1's early machine-id and preset pass ran while the initrd still had `/etc`
read-only. See section 10.

**O-D-B-R1 update (LAD-002O-D-B-R1):** adding the standalone `rw` kernel
command line fixed the early read-only root. The final image passed the full
positive (72/72 checks) and negative (26/26 checks) runtime on the same common
RAW. **DONE for O-D-B-R1; L0 remains open for O-E and later.** See section 11.

## 1. Sources and scope

- `docs/L0_FIRST_BOOT.md` SHA-256
  `72ec7943a4452de4263668955af11bb785472a2dc0eee876d8d6235860855c52`;
  criteria unchanged.
- `docs/OS_ARCHITECTURE.md` v0.2.4 SHA-256
  `06e948af6cea5e1cac4fb37f96a1993c04a454d1d951c0ec5b68a970011d9936`.
- `docs/LADENTRA_ROADMAP.md` SHA-256
  `288e737f0fc73f58114302dca77db3513d7148c8362e5888f6c9ced8ce5bded4`
  (navigation only).
- `docs/l0-disk-layout.md` SHA-256
  `c0964d19fab6de0555cc5da5324ac34bf8e35e888b68eaebb638f1a810046caa`.
- O-C common image `build/l0/o-c/ladentra-l0-o-c.raw` SHA-256
  `d43ba78dae797b198645b743b65fc7f2ae3df79dd8f1948ee0dd2850f6af258c`.
- O-C checkpoint `build/l0/o-c/CHECKPOINT.md` SHA-256
  `6d314103849f9a3990f72946f29be6e9f8eff68e8bc4ec228143aa0dd8ef7e46`.
- O-B and R6C images were not changed.

Scope: disk-usage audit, empty-state design, upstream systemd mechanism audit,
future O-D-B/O-E test matrix and budget. No implementation, no FS0, no U0.

## 2. Disk audit

### 2.1 Current values

Measured at 2026-12-09 12:13 local time:

| Item | Value |
|---|---:|
| Windows C: free | **54 GiB** (57,326,104,576 bytes) |
| Windows C: used | 423 GiB |
| WSL `/` free | **884 GiB** |
| WSL `/` used | **73 GiB** |
| WSL ext4 VHDX apparent | 55,965,646,848 bytes (52.1 GiB) |
| WSL ext4 VHDX allocated | 109,307,904 × 512 = 55,965,646,848 bytes (fully allocated) |
| Docker data VHDX | 11,234,443,264 bytes (10.5 GiB) |
| Docker main VHDX | 100,663,296 bytes (96 MiB) |
| WSL swap VHDX | 37,748,736 bytes (36 MiB) |
| `build/` allocated | 50 GiB (apparent 80 GiB) |
| `/tmp/opencode/` allocated | 19 GiB (apparent 23 GiB) |
| `mkosi.cache/` | 290 MiB |
| `/usr` | 3.1 GiB |
| `/var` | 0.58 GiB |
| `/home/vladislav/Ladentra` | 50 GiB |
| `build/l0/o-c` allocated | 4.3 GiB (apparent 25 GiB) |
| `build/l0/o-b` allocated | 1.1 GiB (apparent 5.1 GiB) |
| `build/shutdown-diagnostics` allocated | 30 GiB (apparent 34 GiB) |

The previous report recorded C: 59 GiB at O-C start and 28 GiB at O-C end.
**The 28 GiB value was not reproduced now**: current free space is 54 GiB.
No VHDX compaction, fstrim, WSL shutdown or deletion was performed by this
task. The 31 GiB apparent drop therefore cannot be attributed to a confirmed
operation from here.

### 2.2 Confirmed usage

- WSL logical filesystem is 73 GiB used; this matches approximately:
  `build/` 50 GiB + `/tmp/opencode` 19 GiB + `/usr` 3.1 GiB + `/var` 0.58 GiB.
- `build/` is dominated by historical `build/shutdown-diagnostics` (30 GiB),
  `build/l0` (5.3 GiB), `build/mkosi` (2.1 GiB), and several 2 GiB private
  runtime test outputs.
- `build/l0/o-c` contains five sparse 5.1 GiB-apparent RAW states
  (common 0.8 GiB allocated, four test states about 0.8 GiB each) plus small
  QCOW2 overlays; allocated total about 4.3 GiB.
- `/tmp/opencode` contains reproducible extracted root/usr/hash/ESP images,
  cpio archives and test copies; allocated 19 GiB.
- `mkosi.cache` 290 MiB is reusable build input and should not be removed
  casually.
- The visible ext4 VHDX is **fully allocated** at 52.1 GiB, not sparse.
- Docker's separate data VHDX is 10.5 GiB. It is outside the Ladentra tree.

### 2.3 Likely explanation

- The C: free-space change from 59 to 54 GiB (5 GiB) is plausibly explained by
  WSL VHDX growth and current O-C build/test artifacts. The exact block-level
  attribution is not available without host-level VHDX inspection.
- The old 28 GiB reading was likely transient free-space/measurement or
  temporary QCOW2/VHDX growth; it is not confirmed now.
- A conservative interpretation is: C: has 54 GiB free, but the WSL VHDX is
  already 52.1 GiB and Docker is 10.5 GiB. Free space inside WSL is not
  interchangeable with free space on Windows C:.

### 2.4 Unexplained remainder

- WSL logical usage 73 GiB versus visible ext4 VHDX 52.1 GiB + Docker 10.5 GiB
  + swap 0.036 GiB = 62.6 GiB leaves about **10.4 GiB** not explained by the
  visible VHDX files. Possible causes include other Windows/WSL backing files,
  VHDX metadata/overhead, or current-distro VHDX identification; this is not
  proven.
- The historical 31 GiB C: drop is **not reproducible** and is left
  unexplained rather than assigned to a guessed cause.
- No claim is made that all space differences are understood.

### 2.5 Potentially removable reproducible temporaries (not removed)

| Path | Allocated/apparent | Nature |
|---|---:|---|
| `/tmp/opencode` | 19 GiB / 23 GiB | extracted roots, usr/hash images, cpio, temporary test states |
| `build/l0/o-c/smoke-positive-state.raw` | ~0.8 GiB / 5.1 GiB | failed test-state copy; reproducible |
| `build/l0/o-c/smoke-positive-hash.raw` | ~0.8 GiB / 5.1 GiB | private positive-state copy; reproducible from common + hash |
| `build/l0/o-c/negative-corrupt.raw` | ~0.8 GiB / 5.1 GiB | negative evidence copy |
| `build/l0/o-c/negative-missing-usrhash.raw` | ~0.8 GiB / 5.1 GiB | negative evidence copy |
| `build/l0/o-c/ladentra-l0-o-c.raw` | ~0.8 GiB / 5.1 GiB | O-C accepted common image; keep |
| `build/package-work` | 120 MiB | reproducible package build work |
| `build/mkosi` | 2.1 GiB | historical prototype output; preserve by policy |
| `build/shutdown-diagnostics` | 30 GiB | historical R6 evidence; preserve by policy |

Do not delete historical images/journals. The test-state copies could be
removed after evidence review, but **nothing was deleted in this task**.

### 2.6 Next-stage peak estimate

O-D-B is expected to need one empty-state image build, temporary root/usr
extraction and 2–3 VM runs. Conservative peak:

- new image: ~0.8 GiB allocated (5.1 GiB apparent);
- extraction/test copies: 3–5 GiB;
- QCOW2 overlays: <0.1 GiB;
- build/cache/log churn: 1–2 GiB.

**Estimated WSL growth: 6–10 GiB; conservative budget 12 GiB.** With C: at
54 GiB, expected free after O-D-B is about 42 GiB or more, above the 10 GiB
minimum. The 10.4 GiB VHDX/WSL accounting uncertainty is a risk; if C: falls
below 15 GiB, stop and reassess before building.

## 3. Current `/etc` and `/var` inventory

### 3.1 `/etc`

Current populated O-C root `/etc`: **262 files, 3.7 MiB** (plus directories and
symlinks). Major categories:

| Category | Current | Required for O-D-B? | Source/mechanism |
|---|---:|---|---|
| `/etc/pam.d` | 18 files, 76 KiB | Yes, full set | factory tree; `systemd-tmpfiles` |
| `/etc/security` | 9 files, 44 KiB | Yes (PAM access/env/limits) | factory tree |
| passwd/group/shadow/gshadow | 4 KiB each | Created; not image | `systemd-sysusers`; factory fallback |
| nsswitch.conf | 359 B | Yes | factory; `etc.conf` |
| login.defs | 10.5 KiB | Yes | factory; new tmpfiles line |
| shells | 172 B | Yes (`pam_shells`) | factory; `arch.conf` |
| securetty | 139 B | Yes for root console | factory; `arch.conf` |
| inputrc | 714 B | Yes for Bash Readline | factory; new tmpfiles line |
| bash.bashrc / bash_logout | <1 KiB | Yes for interactive shell | factory; new tmpfiles line |
| profile, profile.d | 1.2 KiB + 24 KiB | Yes for login shell | factory; `arch.conf` |
| skel | 16 KiB | Yes for account defaults | factory; add |
| ld.so.conf | 154 B | Yes | factory; `ldconfig.service` builds cache |
| ld.so.cache | 20 KiB | Generated | `ldconfig.service`; do not copy |
| os-release | symlink | Yes (or `/usr` fallback) | `etc.conf` `L /etc/os-release` |
| machine-id | 14 B placeholder | **No** | remove; firstboot/machine-id-setup |
| systemd config | 14 files, 144 KiB | Mostly no | `/usr/lib` defaults; preset service |
| issue | 25 B | Optional getty | factory |
| locale.conf/vconsole.conf | <1 KiB | Optional | factory; firstboot |
| hosts/resolv.conf | <1 KiB | Optional/no network | factory |
| fstab/crypttab | <1 KiB | No (GPT auto) | factory comment files optional |
| arch-release, subuid/subgid | tiny/empty | Optional | factory |
| CA certificates | 1.4 MiB | No network; not required | omit |
| TLS/SSL config | 1.2 MiB | Not required | omit |
| services (300 KiB), protocols/rpc/netconfig | ~304 KiB | Not required | omit |
| pacman/pacman.d/makepkg | ~43 KiB | Not runtime | omit; read-only manifest |
| audit/ssh/udev/X11/tpm2 | ~108 KiB | Not L0 | omit |
| systemd systemd.conf | 144 KiB | No | `/usr/lib` defaults |

The existing `/usr/share/factory/etc` is only **168 KiB / 35 entries** and is
incomplete: it has `pam.d/other`, `pam.d/system-auth`, passwd/group/shadow
root `*`, nsswitch, shells, securetty, profile, ld.so.conf and some optional
files, but it lacks full PAM, `security`, `login.defs`, `inputrc`,
`bash.bashrc`, `skel` and other login defaults. It must be completed at build
time, not by copying populated `/etc`.

### 3.2 `/var`

Current populated O-C `/var`: **431 files, 5.7 MiB**.

| Category | Current | Required for O-D-B? | Mechanism |
|---|---:|---|---|
| `/var/lib/pacman` | 5.2 MiB, 424 files | **No** runtime DB | omit; use read-only `/usr/share/ladentra` manifest |
| `/var/lib/systemd/catalog` | 320 KiB | No | catalog update can regenerate |
| `/var/lib/dbus` | 4 KiB | Yes (machine-id symlink) | `tmpfiles.d/dbus.conf` |
| `/var/lib/systemd` | 320 KiB incl. catalog | random-seed/system dirs | systemd services/tmpfiles |
| `/var/lib/private`, portables, machines | dirs | systemd dirs | tmpfiles/systemd |
| `/var/log` | 20 KiB | Yes | tmpfiles; wtmp/btmp/lastlog |
| `/var/log/journal` | 4 KiB dir | Yes, persistent journal | journald/tmpfiles |
| `/var/cache` | 36 KiB | Structural | tmpfiles |
| `/var/db` | 12 KiB, Makefile | No | omit |
| `/var/spool` | 8 KiB | Structural | tmpfiles; mail |
| `/var/tmp` | 4 KiB | Yes | tmpfiles |
| `/var/lock`, `/var/run`, `/var/mail` | symlinks | Yes | tmpfiles |
| `/var/empty`, games, local, opt | dirs | Structural | tmpfiles |
| `/var/lib/tpm2-tss`, krb5kdc, audit | 12/8/4 KiB | No L0 | omit |

The package database is intentionally not part of empty state. If later smoke
checks need package versions, use a read-only build manifest under
`/usr/share/ladentra/`, not `/var/lib/pacman`.

## 4. First-boot architecture

### 4.1 Image content transformation (future O-D build)

Start from the O-C profile and change only mutable root content:

- remove `CopyFiles=/etc:/etc` and `CopyFiles=/var:/var` from the root
  partition;
- keep root `MakeDirectories=/etc /var /home ...` and merged-/usr symlinks;
- populate `/usr/share/factory/etc` with the documented defaults;
- leave `/etc` and `/var` empty in the built RAW;
- keep EROFS `/usr`, dm-verity, hash, UKI, GPT, ext4 root and Bash/Readline
  unchanged.

The factory tree is populated at build time from package defaults, not by
copying the populated runtime `/etc` under a new name. A `mkosi` finalize step
should:

1. move whitelisted `/etc` defaults into `/usr/share/factory/etc`;
2. remove non-whitelisted `/etc` content;
3. remove `/etc/passwd`, `/etc/group`, `/etc/shadow`, `/etc/gshadow`,
   `/etc/machine-id`, `/etc/ld.so.cache` and `/var/lib/pacman` from the image;
4. leave only structural directories in `/etc`/`/var`;
5. copy or generate the read-only package manifest under
   `/usr/share/ladentra/`, if version checks need it.

The current `systemd-tmpfiles.d/arch.conf` already copies `passwd`, `group`,
`gshadow`, `shadow`, `securetty`, `shells`, `ld.so.conf`, `profile`,
`profile.d/locale.sh`; `etc.conf` copies `nsswitch.conf`, `pam.d`,
`locale.conf`, `vconsole.conf`, `issue`, and creates `os-release`. A small
`ladentra-factory.conf` should add:

```ini
C /etc/login.defs 0644 root root - /usr/share/factory/etc/login.defs
C /etc/inputrc 0644 root root - /usr/share/factory/etc/inputrc
C /etc/bash.bashrc 0644 root root - /usr/share/factory/etc/bash.bashrc
C /etc/bash.bash_logout 0644 root root - /usr/share/factory/etc/bash.bash_logout
C /etc/security - - - - /usr/share/factory/etc/security
C /etc/skel - - - - /usr/share/factory/etc/skel
d /var/log/journal 2755 root systemd-journal -
d /var/spool/mail 0755 root root -
```

The `C` lines copy only when the target does not exist; they do not overwrite
existing user configuration. The full PAM directory must be in the factory
tree; the current two-file `pam.d` factory is insufficient for `login`.

### 4.2 Order of systemd units

The installed systemd 262.2 already has these in
`/usr/lib/systemd/system/sysinit.target.wants`:

- `systemd-sysusers.service`;
- `systemd-tmpfiles-setup-dev-early.service`;
- `systemd-tmpfiles-setup-dev.service`;
- `systemd-tmpfiles-setup.service`;
- `systemd-firstboot.service`;
- `ldconfig.service`;
- journald/udevd and other sysinit units.

Therefore no `/etc/systemd/system` symlink is required for sysusers, tmpfiles
or firstboot. Expected order:

1. initrd mounts root and verity `/usr`; switch-root.
2. `systemd-sysusers` creates root and system users from
   `/usr/lib/sysusers.d`; the root hash credential is applied when root is
   newly created. It runs before tmpfiles.
3. `systemd-tmpfiles-setup-dev-early`/`dev` handle `/dev`.
4. `systemd-tmpfiles-setup` copies factory defaults into `/etc`, creates
   `/var` directories, journal/lastlog files and symlinks. `C` is
   no-overwrite; `C!` is boot-only, not a force overwrite.
5. `systemd-firstboot` runs headless with `systemd.firstboot=headless`;
   noninteractive auto-configuration and external credentials are applied;
   no console prompts. It creates/updates machine-id and first-boot settings.
6. A small first-boot oneshot runs `systemctl preset-all` after sysusers,
   tmpfiles and firstboot, before `multi-user.target`/getty; it writes the
   preset enablement symlinks under `/etc/systemd/system` and a completion
   marker under `/var/lib/ladentra/`. It is idempotent and safe to rerun if
   interrupted.
7. `ldconfig.service` builds `/etc/ld.so.cache` from the factory `ld.so.conf`
   and `/usr/lib`; if needed, order it after tmpfiles.
8. journald/getty/multi-user start; `systemd-getty-generator` provides the
   serial getty; `getty@tty1` comes from the preset pass.
9. PAM login works using factory PAM/NSS/login files and sysusers-created
   passwd/shadow.

`systemd-preset-all` has no built-in oneshot unit in this systemd version;
the first-boot wrapper is a minimal upstream command wrapper, not a custom
init subsystem. The alternative is to factory-copy only the required
`/etc/systemd/system` symlinks, but that is more brittle for package preset
changes.

## 5. Authorization / credentials

Separate three operations:

1. **Account creation:** `systemd-sysusers` creates root from
   `/usr/lib/sysusers.d/basic.conf`; other system users come from package
   sysusers files.
2. **Password assignment:** an external
   `passwd.hashed-password.root` credential is imported by
   `systemd-sysusers` (unit `ImportCredential=`) and, if still needed, by
   `systemd-firstboot` (also imports the credential). With an initially empty
   `/etc`, root is newly created, so the credential applies. The O-C failure
   is explained: the root account already existed in the populated `/etc`, and
   `systemd-sysusers` deliberately does not change existing accounts.
3. **PAM authorization:** login uses factory `/etc/pam.d` and
   `/etc/security`; no autologin, empty password or PAM bypass.

For O-D-B, use QEMU fw_cfg:
`opt/io.systemd.credentials/passwd.hashed-password.root` with a private hash
file. The key is 54 characters, within QEMU's 55-character limit. The common
image contains no hash; the credential exists only in the QEMU invocation.
If the credential is absent, root remains locked (`*`) and PAM login must
fail; that is the negative test.

The private test-state hash injection used in O-C is **not** the preferred
O-D mechanism; O-D-B should prove the empty-state sysusers/firstboot path
with fw_cfg.

## 6. Empty-state and persistence tests

### 6.1 O-D-B acceptance matrix

| Check | Expected evidence |
|---|---|
| Before boot `/etc` is empty except structural dirs | root image inspection before QEMU; no passwd/shadow/machine-id/PAM files |
| Before boot `/var` is empty except structural dirs | root image inspection; no pacman DB/journal/state |
| `/usr` EROFS + dm-verity + UKI unchanged | static GPT/UUID/usrhash and runtime `findmnt`/`dmsetup` |
| UEFI systemd-boot/UKI boot ≤120 s | serial, `bootctl`, current entry |
| sysusers produces users/groups without errors | `systemctl status systemd-sysusers`, journal, UID/GID checks |
| tmpfiles creates `/etc`/`/var` factory defaults without errors | `systemctl status`, journal, file list |
| machine-id generated and stable for this boot | `/etc/machine-id`, `machine-id`/boot checks |
| PAM login with external hashed credential | serial login; no autologin |
| getty/journald/workable `/var`; no failed units | `systemctl`, journal, var write |
| R6C Bash/Readline pair | versions and `_rl_pending_eof` checks |
| normal shutdown ≤30 s; QMP guest=true; QEMU exit 0 | smoke summary/qmp |
| no test password/hash in common RAW | static credential scan |
| negative: missing credential does not authenticate | PAM failure, no normal login |

### 6.2 O-E persistence / interruption matrix

- Create a test marker in `/var/lib/ladentra` and a documented `/etc` change;
  reboot; marker/config survive unchanged; machine-id same; verity/UKI same.
- Re-run sysusers/tmpfiles/preset on second boot; no overwrite of existing
  config; no duplicate/conflicting users; no errors.
- Controlled interruption after sysusers, after tmpfiles, and before preset
  completion; rerun; initialization completes idempotently; no data loss.
- User changes to `/etc` factory-managed files are not overwritten on reboot.
- No runtime test is executed in O-D-A.

### 6.3 Recommended O-D-B budget

- 2 full image builds maximum.
- 3 QEMU/KVM boots maximum: positive empty-state, no-credential/PAM negative,
  one reserve; **all launches count**, including failed/preparatory.
- Active estimate: 2–3 hours; disk peak 8–12 GiB.
- Stop and report BLOCKED if a firstboot/preset/factory failure cannot be
  fixed within this budget. Do not silently add VMs.

O-E after O-D-B: 0–1 build, 2 VM boots (reboot + interrupted-init recovery),
active 1–2 hours; no FS0.

## 7. Disk cleanup policy for next stage

Do not delete historical accepted artifacts. The following are candidates for
post-evidence cleanup, not actions in this task:

- `/tmp/opencode` extracted/test images: 19 GiB allocated; reproducible.
- disposable O-C positive/negative test states: about 3.2 GiB allocated;
  common O-C image and evidence keep.
- `build/package-work`: 120 MiB; reproducible.
- old QCOW2 overlays: small.
- do not remove `mkosi.cache` (290 MiB), accepted O-B/O-C images, historical
  shutdown diagnostics, or R6 evidence without explicit instruction.

## 8. Open questions / risks

- `systemd.firstboot=headless` suppresses prompts but still performs
  noninteractive setup; O-D-B must verify no console prompt and that machine-id
  is generated.
- `systemd-preset-all` has no built-in unit; the first-boot wrapper is a small
  custom unit. Verify it runs before getty and is idempotent.
- The factory PAM/security/login set is currently incomplete; the build-time
  whitelist must be verified, especially `pam_shells`, `pam_access`,
  `pam_env`, `/etc/securetty`, `/etc/login.defs`.
- `systemd-tmpfiles` unit accepts `DATAERR CANTCREAT` as success; O-D-B must
  inspect journal/status, not just exit code.
- The package database is intentionally omitted. Smoke version checks need a
  read-only manifest or direct binary checks.
- `getty@tty1` depends on preset enablement; serial getty is provided by the
  generator.
- `ldconfig.service` may run before `/etc/ld.so.conf` is copied; order or
  cache generation needs verification.
- The 10.4 GiB WSL/VHDX accounting gap and the old 31 GiB reading remain
  unexplained. C: currently has 54 GiB free; a 12 GiB O-D-B peak leaves ample
  margin but the next task must re-check before building.
- L0 remains open; empty-state runtime has not been tested.

## 9. Artifacts and checksums

- This document: `docs/l0-empty-state-plan.md`.
- Checkpoint: `build/l0/o-d-a/CHECKPOINT.md`.
- O-C common image and checkpoint unchanged; O-B/R6C unchanged.
- `tests/smoke/L0_STATUS.md` updated to record O-D-A design only and keep
  runtime empty-state **NOT RUN**.

## 10. O-D-B implementation result (LAD-002O-D-B)

**Status: PARTIAL. L0 remains open. Budget exhausted (2/2 builds, 3/3 QEMU
launches).** No accepted O-B/O-C/R6C image was changed.

### 10.1 Built profile and artifacts

- Profile: `os/image/l0-o-d/` (`mkosi.conf`, `mkosi.prepare`,
  `mkosi.postinst`, repart definitions, `mkosi.extra/usr/lib/tmpfiles.d/`).
- Common image: `build/l0/o-d-b/ladentra-l0-o-d.raw`
  SHA-256 `07e5e76d65ffe96c87c9219b0851f6bf4055b99f2a3b6225e7409d33c7e19f77`.
- `roothash` / `usrhash`: `c7a6b5e22ee4558b19977cb723fbf9ed81c300102f0ad55b5ce3ecfcf855cf7b`.
- GPT: ESP 1024 MiB, EROFS `/usr` 1280 MiB, verity hash 32 MiB, ext4 root
  1024 MiB, reserve 1504 MiB. `veritysetup verify` rc 0; `fsck.erofs` rc 0.
- UKI `.cmdline` has exactly one `usrhash=` matching the roothash and the GPT
  data/hash UUIDs; `.osrel` is Ladentra.
- Root pre-boot: `/etc` empty (only `.`/`..`), `/var` contains only the empty
  structural `/var/log/journal`; no passwd/group/shadow/gshadow, machine-id,
  PAM/security, package DB, journals, caches or test credentials.

### 10.2 Factory whitelist and provenance

The postinstall script builds an explicit 55-file `/usr/share/factory/etc`
tree from package defaults and writes:

- `/usr/share/ladentra/factory-manifest.tsv` — path, source, package/version,
  mode, intended owner 0:0, SHA-256;
- `/usr/share/ladentra/package-manifest.tsv` — 138 packages;
- `/usr/share/ladentra/binary-provenance.tsv` — bash, readline, login,
  `pam_unix` hashes;
- `/usr/share/ladentra/factory-whitelist.txt`.

Included: full `pam.d` (18 files), `security` (9), `login.defs`, `inputrc`,
`bash.bashrc`, `bash.bash_logout`, `profile`, `profile.d/locale.sh`, `skel`
(3), `nsswitch.conf`, `shells`, `securetty`, `issue`, `ld.so.conf`,
`host.conf`, `hosts`, `fstab`, `crypttab`, `arch-release`, `subuid`,
`subgid`, `environment`, `locale.conf`, `vconsole.conf`, and a minimal
root-only `passwd/group/shadow/gshadow` fallback. Excluded: CA/TLS, audit
policy, TPM2 FAPI, SSH, udev, X11, pacman/makepkg, systemd `/etc` overrides,
machine-id, `ld.so.cache`, package DB, journals, caches, credentials.

The R6C package hashes are unchanged:
bash `a5c909c190bcbfe9cf9299dcb3fea7a49721b8d483c73d04bf54fdfb781dee0c`,
readline `f7a364a70112bb408d520dd1f02fd7702fe7908fa4b2d80cc24814b91d754fcd`.
`mkosi.prepare` verified both markers and `_rl_pending_eof`; runtime
`binary-provenance` matched the manifest.

### 10.3 Fixtures

Before the image build, disposable fixtures passed:

- tmpfiles empty target: 55 files created;
- partial target: missing PAM/security/login/skel files filled, modified
  files preserved;
- existing modified `login.defs`: preserved;
- rerun: byte-identical;
- `C` skipped a non-empty directory; `C+` merged missing files without
  overwriting.
- sysusers empty `/etc`: root and system users/groups created; root shell
  `/bin/bash`; root shadow `!unprovisioned` without a credential;
- sysusers with `passwd.hashed-password.root`: the exact external hash was
  written;
- sysusers rerun: idempotent, no duplicate accounts.

Evidence: `build/l0/o-d-b/fixtures/`.

### 10.4 Real first-boot order and defect

The positive QEMU run booted in 11.94 s, authenticated root through PAM with
the external fw_cfg hash, and shut down cleanly in 4.49 s (QMP guest=true,
QEMU exit 0). The empty-state core worked:

- `systemd-sysusers` created root and system users/groups; fixed UID/GIDs
  matched `basic.conf`/`arch.conf`; root shell `/bin/bash`;
- `systemd-tmpfiles-setup` copied all 55 factory files; runtime hashes matched
  the factory manifest; `/var` state directories and the journal directory
  exist;
- `systemd-firstboot` ran headless and finished successfully;
- `ldconfig` built `/etc/ld.so.cache`;
- PAM login accepted only the external credential; no autologin; `/usr`
  verity/EROFS and write rejection unchanged; Bash/Readline R6C unchanged.

However, the run is **FAIL** for machine-id/preset/dbus:

```
systemd[1]: System cannot boot: Missing /etc/machine-id and /etc/ is read-only.
systemd[1]: Applying preset policy.
systemd[1]: Failed to preset all unit: Unit /etc/systemd/system/getty.target.wants/getty@tty1.service does not exist
...
dbus-broker.service: Failed with result 'exit-code'.
dbus.socket: failed
```

PID 1 performs `machine_id_setup()` and `manager_preset_all()` immediately
after switch-root, before `systemd-remount-fs.service` has remounted the root
filesystem read-write. The initrd mounts the root read-only. With an empty
`/etc`, PID 1 cannot create `/etc/machine-id`, cannot bind-mount a transient
ID, and cannot write preset symlinks. Consequences:

- `/etc/machine-id` and `/run/machine-id` are missing;
- `systemd-machine-id-commit.service` is skipped (not a mount point);
- preset symlinks are absent; `getty@tty1` is not enabled (serial getty still
  works through the generator);
- dbus-broker/dbus.socket fail because dbus requires a machine ID;
- journald writes `/var/log/journal/system.journal` directly instead of a
  32-hex machine-id directory;
- `systemd-tmpfiles` logs `Failed to resolve specifier: uninitialized /etc/`
  for `journal-nocow.conf` `%m` and skips that rule.

This is a real design gap, not a test-only artifact. The architect's O-D-A
assumption that PID 1 initializes machine-id before firstboot is correct in
ordering, but the root is still read-only at that point. The standard PID 1
preset pass is therefore not sufficient for this layout.

### 10.5 Preset wrapper conclusion

The standard `systemd` 262.2 PID 1 preset pass exists
(`manager_preset_all()`), and there is no `systemd-preset-all.service`.
However, it runs before `/etc` is writable in this initrd/root layout. A custom
first-boot preset service is therefore necessary **unless** the root is
mounted read-write before PID 1's early setup. The recommended fix is to add
`rw` to the kernel command line (the root is writable by design; `/usr` stays
on dm-verity read-only). A second option is an empty `/etc/machine-id`
placeholder plus a first-boot preset service ordered after
`systemd-remount-fs.service`; the placeholder fixes machine-id/dbus/journal
but not the preset pass.

A diagnostic disposable copy with a systemd-boot loader entry
`options rw` was created and booted. systemd-boot displayed the entry but
selected the auto UKI (`Current Entry: ladentra-7.3.7-arch1-1.efi`), so the
diagnostic did not apply `rw`; it is **inconclusive**, not evidence that `rw`
fails. The common image was not modified.

### 10.6 Negative runtime

A fresh overlay of the common image was booted without the external
credential. Serial evidence:

```
archlinux login: root
Password:
Login incorrect
archlinux login: root
Password:
Login incorrect
```

- wrong password rejected;
- empty password rejected;
- no root shell and no autologin;
- offline root shadow root field `!*` (locked), root shell `/bin/bash`;
- 18 passwd/shadow entries, 50 groups, PAM/security factory files present.

The negative run's ACPI/QMP powerdown did **not** complete within 45 s
(`POWERDOWN` received, no guest `SHUTDOWN`). The likely cause is the same
missing machine-id: dbus-broker failed, so `systemd-logind` could not process
the power button. The negative auth result is valid; the shutdown criterion
for the negative scenario is NOT met.

### 10.7 Required next step

Rebuild with `rw` in the kernel command line (preferred), or with an empty
`/etc/machine-id` placeholder plus a minimal first-boot preset service after
`systemd-remount-fs.service`. Then rerun the positive and negative runs. Do
not close L0 or start O-E/FS0/U0 from this result. The budget is exhausted;
no further QEMU launch was attempted.

### 10.8 Residual risks

- `pambase` `system-auth` retains the stock `nullok` option. No account has an
  empty password field; root is locked/unprovisioned in the negative run and
  empty/wrong passwords were rejected. A stricter build should remove
  `nullok`.
- The positive run's `factory-shadow` and `journal-firstboot` checks were
  harness false negatives (the raw output was `*`, `0`, `0`, and the service
  logged `Initial Setup`); they are not system failures.
- The positive run's journal was extracted manually from
  `/var/log/journal/system.journal` because the machine-id directory is
  absent.
- C: free space is 22 GiB after cleanup, above the 15 GiB stop threshold but
  the O-D-B peak exceeded the 12 GiB estimate. Current-task temporary images
  were removed; historical artifacts were not.

## 11. O-D-B-R1 result (LAD-002O-D-B-R1)

**Status: DONE for the O-D-B-R1 fix. L0 remains open.** One full build and
three QEMU launches were used (budget 2/3). The accepted O-B/O-C/R6C images
were not changed.

### 11.1 Configuration change

Profile: `os/image/l0-o-d-r1/` (copy of the O-D-B candidate; O-D-B profile
preserved). The only boot-path change is:

```
KernelCommandLine=console=tty0 console=ttyS0,115200n8 systemd.firstboot=headless rw root=gpt-auto mount.usr=dissect mount.usrflags=ro
```

`rw` is a standalone token. There is no standalone `ro`; `mount.usrflags=ro`
continues to protect `/usr`.

### 11.2 Image and UKI

- Common image: `build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw`
  SHA-256 `660e2bad93232cd47db683af3659496661818ec8bf41001d2ac8dfeb89740f6b`.
- `roothash` / `usrhash`:
  `027cd771b6f230ef8b9d5917977f8b0ccee3659bff76abec0596b23c13e3205e`.
- Actual UKI `.cmdline`:

```
usrhash=027cd771b6f230ef8b9d5917977f8b0ccee3659bff76abec0596b23c13e3205e
console=tty0 console=ttyS0,115200n8 systemd.firstboot=headless rw
root=gpt-auto mount.usr=dissect mount.usrflags=ro
```

- GPT: ESP 1024 MiB, EROFS `/usr` 1280 MiB, verity hash 32 MiB, ext4 root
  1024 MiB, reserve 1504 MiB.
- `fsck.erofs` rc 0; `veritysetup verify` rc 0; `usrhash` matches the GPT
  data/hash UUIDs.
- Root pre-boot: `/etc` empty, `/var` only empty `log/journal`; no
  machine-id, credentials, package DB, journals or caches.

### 11.3 Early rw evidence

From `build/l0/o-d-b-r1/evidence/early-rw-evidence.txt`:

```
[    3.306875] Mounting Root Partition...
[    3.343443] Mounted Root Partition.
[    3.614652] Reached target Switch Root.
[    5.352939] Applying preset policy.
[    5.353616] Populated /etc with preset unit settings.
[    5.354484] Starting Remount Root and Kernel File Systems...
```

The preset write succeeds before `systemd-remount-fs.service`, and there is
no `System cannot boot: Missing /etc/machine-id and /etc/ is read-only` line.
The live `/proc/cmdline` check also passed with standalone `rw`, no standalone
`ro`, `root=gpt-auto`, and `mount.usrflags=ro`.

### 11.4 Positive runtime

`build/l0/o-d-b-r1/smoke/positive-final/` — **PASS, 72/72 checks**.

- boot 15.590 s; shutdown 5.106 s; QMP `SHUTDOWN guest=true`; QEMU exit 0.
- `/` ext4 rw; `/usr` `/dev/mapper/usr` EROFS ro; dm-verity mapping; `/usr`
  write rejected.
- `/etc/machine-id` valid, `/etc` == `/run`, not host; mode 444.
- `systemd-machine-id-commit` active/success; offline machine-id persisted.
- PID 1 preset policy applied and `/etc` populated; `getty@tty1` enabled and
  active; `getty.target.wants/getty@tty1.service` exists.
- sysusers/tmpfiles/firstboot/ldconfig success; 55 factory files and runtime
  hashes match; no tmpfiles `%m` errors.
- dbus-broker and logind work; `systemctl --failed` empty; journald uses
  `/var/log/journal/<machine-id>/`.
- PAM login with the external fw_cfg hash; no autologin; `/var` writable;
  Bash/Readline R6C; full current-boot journal; no stop-timeout/SIGKILL.

### 11.5 Negative runtime

`build/l0/o-d-b-r1/smoke/negative/` — **PASS, 26/26 checks**.

- Fresh overlay, no password credential; boot to serial console in 16.074 s.
- Wrong password and empty password both rejected; journal records
  `pam_unix(login:auth): authentication failure` and `FAILED LOGIN`.
- No root shell, no autologin.
- Offline root shadow `!*` locked; root shell `/bin/bash`; machine-id valid
  and persisted; preset `getty@tty1` symlink exists; journald machine-id
  directory exists.
- dbus-broker and logind work; QMP `POWERDOWN` → `SHUTDOWN guest=true`;
  shutdown 5.508 s; QEMU exit 0; full journal; no timeout/SIGKILL.

### 11.6 Smoke harness regressions

Fixed the two O-D-B false negatives and added autonomous regressions:

- `runtime.factory-shadow` now parses non-empty lines and checks factory
  root `*`, empty credstore and absent credential name.
- `runtime.journal-firstboot` now requires both `Starting Initial Setup` and
  `Finished Initial Setup`, rejects `Initial Setup skipped` only and any
  `Failed` line.
- `firstboot.machine-id` requires the live machine-id check, the
  machine-id-commit unit and the persisted offline machine-id; a successful
  Initial Setup alone is not enough.
- New `runtime.cmdline` and `journal.early-rw` checks assert standalone `rw`,
  no standalone `ro`, `mount.usrflags=ro`, and the initrd/preset/remount
  ordering.
- `tests/smoke/test_smoke.py`: **41/41 PASS** (26 runtime/CLI tests + 15
  parsing regressions).

### 11.7 Budget and disk

- Full builds: **1/2**.
- QEMU launches: **3/3** (positive, negative, positive-final).
- Windows C: preflight 41.98 GiB free; after runs 26 GiB free; above the
  15 GiB stop threshold and above the 10 GiB minimum forecast.
- Actual peak (~16 GiB) exceeded the earlier 12 GiB estimate; current-task
  temporary images were removed after evidence was saved. Historical
  artifacts and accepted images were not deleted.

### 11.8 Residual risks

- `pambase` `system-auth` still carries `nullok`; no account has an empty
  password field and empty/wrong passwords were rejected. Remove `nullok` in
  a separate hardening change, not here.
- `rw` makes the writable root writable from early boot; `/usr` remains
  dm-verity protected and read-only. The root partition was already writable
  by design.
- O-E persistence/repeat boot/interrupted-init, FS0, U0, Btrfs, Secure Boot,
  TPM, boot counting/health/bless remain NOT RUN / out of scope.
- L0 is not closed; ACCEPTED is an architectural review result.

## 12. O-E-A persistence result (LAD-002O-E-A)

**Status: DONE for the normal two-boot persistence test. L0 remains open.**
No OS build was performed. The accepted R1 RAW was reused as an immutable
QCOW2 backing image.

- Backing image: `build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw`
  SHA-256 `660e2bad93232cd47db683af3659496661818ec8bf41001d2ac8dfeb89740f6b`
  (unchanged before/after).
- One persistent overlay: `build/l0/o-e-a/disk.qcow2` (7.9 MiB after both
  boots; backing file R1).
- One OVMF_VARS: `build/l0/o-e-a/OVMF_VARS.fd`, reused for both boots.
- Boot 1: 65/65 checks PASS; boot ID
  `bd32023df81d4c68b1a54dc2df3590f8`; boot 15.957 s, shutdown 5.965 s.
- Boot 2: 63/63 checks PASS; boot ID
  `610b4e2f40064a9c9b1c50026a60236e`; boot 14.383 s, shutdown 4.675 s;
  `credential_injected=false`.
- Machine-id stable: `a417927efdb742f49222f7c6516f0010`.
- Markers preserved with content, mode 644, uid/gid 0:0:
  - `/etc/ladentra-persistence-test`
  - `/var/lib/ladentra/persistence-test`
  - `/home/ladentra-persistence-test`
- `/etc/login.defs` modified with a unique comment; SHA-256
  `d332cfdd13d4a65231b5c1109c4f83e2b05cf533065e53b293fe7e9db9dcfc81`
  preserved before and after a safe sysusers/tmpfiles rerun.
- Accounts: 18 passwd, 50 group, one root entry; fixed UID/GIDs and passwd/
  group checksums unchanged; root password hash unchanged.
- Preset symlinks: 48/48, `getty@tty1` enabled and linked; no preset-all on
  boot 2; `Initial Setup skipped`; machine-id commit skipped (already
  persisted).
- Journald retains both boots in
  `/var/log/journal/a417927efdb742f49222f7c6516f0010/`; `journalctl
  --list-boots` shows both IDs.
- dbus-broker and logind work; failed units 0; `/usr` EROFS ro + dm-verity,
  usrhash `027cd771...3205e`; `/usr` write rejected; `/var` writable;
  Bash/Readline R6C preserved.
- QMP `SHUTDOWN guest=true`, QEMU exit 0 on both boots.
- Budget: 0 builds, 2/2 QEMU launches. C: preflight 46.61 GiB free; final
  38 GiB free (40,756,297,728 bytes at 11:17 UTC); safe.
- Autonomous tests: 47/47 PASS (41 previous + 6 persistence regressions).

O-E-B (controlled interruption/recovery) is **NOT RUN**; the plan is in the
O-E-A checkpoint. Do not start O-E-B or close L0 from this result.

## 13. O-E-B interrupted-first-boot recovery (LAD-002O-E-B)

**Status: DONE for two interrupted-first-boot recovery scenarios. L0 remains
open.** No OS build was performed. R1 was reused as an immutable QCOW2
backing image; each scenario had its own fresh overlay and OVMF_VARS.

### 13.1 Interruption points

- Scenario A: after `Starting Switch Root...`, at
  `Starting Create System Users...`.
- Scenario B: after `Starting Switch Root...`, at
  `Starting Create System Files and Directories...`.

Both interruptions used QMP `stop`, confirmed `query-status=paused`, then QMP
`quit`. No guest poweroff/ACPI shutdown was used. QMP `SHUTDOWN guest=false`
with reason `host-qmp-quit` is the host-side quit, not a guest shutdown; no
`guest=true` SHUTDOWN occurred.

### 13.2 Pre-recovery states

| Item | A | B |
|---|---|---|
| machine-id | `uninitialized` | `uninitialized` |
| passwd/group lines | 0 / 0 | 18 / 50 |
| root shadow | missing | hash (credential saved) |
| factory files present | 0 / 55 | 4 / 55 |
| PAM/security files | 0 / 0 | 0 / 0 |
| preset symlinks | 48 | 48 |
| getty@tty1 symlink | yes | yes |
| console reached | no | no |

A had machine-id/preset started but no accounts/factory/firstboot. B had
accounts and saved credential, but factory/firstboot/machine-id commit
incomplete. Offline inspection used a temporary root extraction; ext4 journal
replay (`e2fsck -fy`, rc 1) was performed only on the temporary derivative,
not on the overlay.

### 13.3 Recovery

- Recovery A: 50/50 checks PASS after host-side journal re-extraction; boot
  15.027 s, shutdown 4.104 s; QMP guest=true; QEMU exit 0.
- Recovery B: 48/48 checks PASS; boot 15.009 s, shutdown 4.115 s; QMP
  guest=true; QEMU exit 0.
- Both: machine-id valid/committed, presets 48/48, accounts 18/50 with one
  root entry, factory 55/55, PAM/security present, dbus/logind/journald,
  failed units 0, `/var` writable, EROFS + dm-verity with R1 usrhash,
  Bash/Readline R6C.
- Machine-id was not saved before either interruption; recovery generated
  new valid IDs (`a5a0ae2f...` for A, `52c73c80...` for B). This is allowed
  because the pre-state was `uninitialized`.
- A credential was not saved (shadow missing); the same external credential
  was re-passed on recovery and the provision completed. B credential was
  saved (root shadow hash); recovery omitted the credential and the
  previously provisioned password worked.

### 13.4 Budget and disk

- OS builds: 0.
- QEMU: 4/4 (A interrupt, A recovery, B interrupt, B recovery).
- Windows C: preflight 46.77 GiB free; final 38.23 GiB free
  (41,055,993,856 bytes at final measurement). Overlays A/B 5.9/7.6 MiB; no full
  RAW clone.
- Autonomous tests: **55/55 PASS** (47 O-E-A + 1 recovery-count + 7 interrupt classification regressions).

### 13.5 Limits

QMP quit models abrupt guest stop with the host still running; it is not
physical power-loss testing. The interrupted boot journal may be lost because
it was not yet flushed; serial/QMP/offline state are the interruption
evidence. O-E-B does not cover repeated interruption, hardware power loss,
boot counting/health/bless, or U0.

## 14. O-F boot counting, health gate and bless (LAD-002O-F)

**Status: DONE for the minimal one-slot boot-assessment profile. L0 remains
open.** Two full builds and three QEMU launches were used.

- Profile: `os/image/l0-o-f/`; common image:
  `build/l0/o-f/ladentra-l0-o-f.raw`
  SHA-256 `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`.
- UKI counted filename: `ladentra-7.3.7-arch1-1+3.efi`; initial ESP contains
  only this counted UKI (no uncounted duplicate).
- `UnifiedKernelImageFormat=ladentra-&k+3`; `rw` root and
  `mount.usrflags=ro` retained; usrhash
  `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`.
- Health component in protected `/usr`:
  `/usr/lib/ladentra/boot-health`,
  `/usr/lib/systemd/system/ladentra-boot-health.service`, and
  `/usr/lib/systemd/system/boot-complete.target.d/50-ladentra-health.conf`.
- Health unit: `After=multi-user.target`, `Before=boot-complete.target`;
  boot-complete target `Requires=ladentra-boot-health.service` and
  `After=ladentra-boot-health.service`. `systemd-bless-boot.service` keeps
  `Requires=boot-complete.target` and `After=boot-complete.target`.
- `systemd-analyze verify` on the built root: rc 0, no dependency cycle.
- Health fixtures: 10/10 PASS (healthy, missing usrhash, wrong verity, EROFS
  without verity, unwritable /var, missing service/getty, missing machine-id,
  incomplete bootctl output, malformed dmsetup, failed units).
- Autonomous smoke suite: **60/60 PASS** (55 prior + 5 journal-extractor
  regressions for stale transient vs persisted machine-id directories and
  expected/mismatched/missing boot IDs).

Positive runtime (fresh overlay, external credential):

- Initial ESP `ladentra-...+3.efi`.
- `LoaderBootCountPath=/EFI/Linux/ladentra-...+2-1.efi`; `bootctl` current
  entry is the counter-stripped `ladentra-7.3.7-arch1-1.efi`.
- Health logs all 12 checks PASS at 11.353 s; boot-complete reached at
  11.358 s; bless ran at 11.387 s and logged
  `Marked boot as 'good'. (Boot attempt counter is at 1.)`.
- Final ESP contains only `ladentra-7.3.7-arch1-1.efi`; no uncounted
  duplicate. Boot 16.043 s; shutdown 5.387 s; QMP guest=true; QEMU exit 0;
  failed units 0.

Negative runtime (fresh overlay with test-only writable provision):

- `/etc/systemd/system/getty@tty1.service.d/override.conf` adds
  `ConditionPathExists=/run/ladentra-test-getty-unavailable`; serial getty
  remains available.
- Counted UKI loaded; `LoaderBootCountPath=...+2-1.efi`; health fails at
  `getty@tty1.service is not active`; `boot-complete.target` dependency
  fails; `systemd-bless-boot.service` fails with dependency; no
  `Marked boot as 'good'`.
- Final ESP still contains only `ladentra-7.3.7-arch1-1+2-1.efi`; no
  uncounted copy. Diagnostic serial console and PAM login worked; shutdown
  3.250 s; QMP guest=true; QEMU exit 0.
- The negative smoke summary is FAIL by design (one failed health unit and a
  non-applicable `firstboot.machine-id` harness check because empty-state
  checks were not requested); all other 43 checks PASS, including verity,
  `/var`, Bash/Readline, PAM and journal.

Limits: one slot, no A/B fallback, no automatic reset, no updater, no
Secure Boot/TPM. L0 remains open; O-G, FS0 and U0 are not started.

## 15. O-G final acceptance evidence (LAD-002O-G)

**Status: DONE for final L0 acceptance evidence. L0 remains open pending
architectural acceptance.** No OS rebuild; 2/2 QEMU; one fresh overlay and
OVMF_VARS reused for both boots.

- Candidate unchanged: `build/l0/o-f/ladentra-l0-o-f.raw`
  SHA-256 `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`;
  usrhash `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`.
- Boot 1: external credential; 65/65 PASS; first boot empty state; counted
  UKI `+3` → health `+2-1`; health PASS; boot-complete; bless; final ESP
  uncounted; 16.405 s boot, 6.393 s shutdown; QMP guest=true; QEMU exit 0.
- Boot 2: same overlay/OVMF, no credential; 63/63 PASS; uncounted blessed
  UKI; no `LoaderBootCountPath`; no boot-counting reinit; health/bless not
  activated because no counter; no dependency failure; failed units 0;
  new boot ID, stable machine-id; markers/login.defs/accounts/presets/
  journals preserved; 14.546 s boot, 5.079 s shutdown; QMP guest=true;
  QEMU exit 0.
- Negative reclassification: original O-F summary preserved; reclassified
  51 PASS / 1 expected FAIL / 2 N/A; no unexpected failures or missing
  mandatory evidence. Autonomous suite 65/65 PASS; health fixtures 10/10.
- Full matrix, provenance, static checks and limits:
  `docs/l0-acceptance.md`; checkpoint: `build/l0/o-g/CHECKPOINT.md`.

A/B fallback, automatic reset, updater, Secure Boot/TPM, trusted boot,
Btrfs/FS0, U0, GUI and VM0 remain NOT RUN / out of scope. L0 is not closed;
no ACCEPTED claim.
