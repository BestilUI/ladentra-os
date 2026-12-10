# L0 readiness status — after LAD-002O-C / O-D-A / O-D-B / O-D-B-R1 / O-E-A / O-E-B / O-F / O-G

## Sources

- Authoritative criteria: `docs/L0_FIRST_BOOT.md`
  SHA-256 `72ec7943a4452de4263668955af11bb785472a2dc0eee876d8d6235860855c52`.
  The criteria were not changed.
- Architecture: `docs/OS_ARCHITECTURE.md` v0.2.4
  SHA-256 `06e948af6cea5e1cac4fb37f96a1993c04a454d1d951c0ec5b68a970011d9936`.
  Sections 12, 14, 16, 18 and the v0.2.4 FS0/roadmap changes were reviewed.
- Roadmap: `docs/LADENTRA_ROADMAP.md` (navigation only; it does not replace
  the original L0 acceptance gates).
- O-C layout design: `docs/l0-disk-layout.md`
  SHA-256 `c0964d19fab6de0555cc5da5324ac34bf8e35e888b68eaebb638f1a810046caa`.
  That accepted O-A document cites the historical v0.2.2 architecture; the
  current architecture is v0.2.4. No L0 criterion changed.
- O-C profile: `os/image/l0-o-c/`
- O-C common image: `build/l0/o-c/ladentra-l0-o-c.raw`
  SHA-256 `d43ba78dae797b198645b743b65fc7f2ae3df79dd8f1948ee0dd2850f6af258c`.
- O-B and R6C images remain unchanged; their hashes are listed below.
- O-D-A empty-state/disk design: `docs/l0-empty-state-plan.md`.
  This is a design/audit artifact; it does not claim runtime empty-state PASS.

## O-C result

**O-C is DONE at the technical level; L0 remains open.**

| O-C criterion | Status | Evidence |
|---|---|---|
| Clean build by documented profile; no post-build RAW edits | PASS | one mkosi build; `os/image/l0-o-c/`; `build/l0/o-c/build.log`; no manual RAW edits |
| ESP, systemd-boot and UKI produced by build | PASS | `/EFI/BOOT/BOOTX64.EFI`, `/EFI/systemd/systemd-bootx64.efi`, `/EFI/Linux/ladentra-7.3.7-arch1-1.efi` |
| Separate EROFS `/usr` | PASS | partition 2, 1280 MiB EROFS; `fsck.erofs` rc 0 |
| Separate dm-verity hash partition | PASS | partition 3, 32 MiB, type `usr-x86-64-verity`, label `ladentra-usr-a-verity` |
| `usrhash` in UKI, exactly one | PASS | `.cmdline`: `usrhash=5727e308...ae66`; exactly one occurrence; `.osrel` Ladentra |
| `usrhash` matches GPT UUIDs | PASS | data UUID `5727E308-3412-014E-EF16-F2D8A6E9ABAE` = first 128 bits; hash UUID `76E3E6B9-2DE7-9D2E-DD87-A89D21A6AE66` = last 128 bits |
| EROFS without verity is not accepted | PASS (negative) | `--expect-verity` requires `/dev/mapper/usr`; missing-usrhash variant does not reach a normal system |
| Corrupt protected data is rejected | PASS (negative) | block 0 of data changed; offline verify fails at position 0; VM logs `data block 0 is corrupted` and `reached maximum errors` |
| Writable ext4 root | PASS | `/` = `/dev/vda4 ext4 rw,nodev,relatime` |
| `/usr` read-only on dm-verity | PASS | `/usr` = `/dev/mapper/usr erofs ro,...`; `dmsetup table/status` verity |
| `/usr` write rejected | PASS | `WRITE_REJECTED`, no leftover |
| `/var` create/read/sync/remove | PASS | `runtime.var-file` |
| PAM login, PID1, getty, journald, no failed units | PASS | positive run 37/37 checks |
| Bash/Readline R6C | PASS | 5.3.20-3 / 8.3.6-3; both symbol checks; 25 autonomous tests |
| Clean shutdown ≤30 s; QMP guest=true; QEMU exit 0 | PASS | 3.361 s; QMP guest=true; QEMU exit 0 |
| Full current-boot journal without stop-timeout/SIGKILL | PASS | positive summary + journal |
| Ladentra identity in `/etc`, `/usr/lib` and UKI `.osrel` | PASS | root `/etc/os-release` symlink → `/usr/lib/os-release`; UKI `.osrel` Ladentra; `ImageId=ladentra`; `bootctl Current Entry` |
| No embedded test password/hash in common image | PASS | `/etc/shadow` root `*`; `/usr/lib/credstore` empty; no plaintext match; positive test used a private test-state copy, not common RAW |
| Empty `/etc`/`/var` initialization | NOT RUN | O-C still copies populated build-root `/etc` and `/var`; O-D |
| sysusers/tmpfiles empty-state proof | NOT RUN | populated state only |
| Boot counting/health/bless | NOT IMPLEMENTED | O-F |
| State marker persistence | NOT RUN | O-E |
| Full A/B rollback | OUT OF SCOPE | U0 |

## dm-verity facts

- `veritysetup dump`:
  - hash type 1, SHA-256;
  - **177,027 data blocks × 4,096 bytes = 725,102,592 bytes protected**;
  - 1,396 hash blocks × 4,096 bytes;
  - hash device size 5,722,112 bytes;
  - salt `860f08c6a5ec51f0b5d608187cbd374c16ba09b312ee6ece89bc87527654eddf`.
- `veritysetup verify <data> <hash> <usrhash>`: **rc 0** over the full protected range.
- Runtime `dmsetup table usr`:
  `0 1416216 verity 1 254:2 254:3 4096 4096 177027 1 sha256 5727e308...860f08c...`
- Runtime `dmsetup status usr`: `0 1416216 verity V -` (no errors).
- The protected range ends before the full 1280 MiB data partition; the
  unallocated EROFS tail is not read by EROFS and is not represented as
  writable free space.
- Data/hash GPT UUIDs follow the DPS root-hash rule; no conflicting UUID was
  set by hand.

## Negative tests

### Corruption

- Disposable sparse copy: `build/l0/o-c/negative-corrupt.raw`.
- Changed data block 0 at absolute offset **1,074,790,400 bytes**; offset
  belongs to partition 2 and is inside the protected 177,027-block range.
- Block SHA-256 before:
  `6859fd281a06372352f2cfd1a607e06f288313ce395f90bfe8803b6ea581cbf3`.
- Block SHA-256 after:
  `219836b1948b88f4c7b391ccfb7342b8dc6a895bb9522cec0ee66824dcc4f1b3`.
- `usrhash` was not recomputed.
- Offline `veritysetup verify`: **failed at position 0**, rc 2.
- Real VM serial: `device-mapper: verity: 254:2: data block 0 is corrupted`
  and `reached maximum errors`; the system did not reach login/normal state.
- The 60 s smoke timeout alone is not the PASS evidence; the verity diagnostics
  and offline failure are.

### Missing usrhash

- Disposable copy: `build/l0/o-c/negative-missing-usrhash.raw`, with the UKI
  `.cmdline` rewritten without `usrhash=`; no common RAW change.
- `.cmdline` contains no `usrhash`; `usrhash` count = 0.
- Real VM: `Integrity Protection Setup for usr` fails;
  `systemd-veritysetup@usr.service` fails; `/usr` never appears as a normal
  EROFS mount; boot waits for `/dev/disk/by-designator/usr` and does not
  reach login. No silent fallback to plain EROFS was observed.
- The standard systemd 262 behavior is fail-closed in this configuration;
  no custom initrd guard was needed.
- Autonomous smoke tests also cover missing and mismatched `usrhash` and wrong
  mapping; see `tests/smoke/TEST_RESULTS.md`.

## Positive runtime evidence

- Final positive run: `build/l0/o-c/smoke/positive-final3/` — **PASS**, 37/37
  checks.
- Boot to login **15.992 s**; PAM root shell 16.349 s.
- Shutdown **3.361 s**; QMP `guest=true`; QEMU exit 0.
- `/` = `/dev/vda4 ext4 rw,nodev,relatime`.
- `/usr` = `/dev/mapper/usr erofs ro,nodev,relatime,user_xattr,acl`.
- `runtime.usr-verity` PASS: expected `usrhash` matches and `verity` target
  present.
- `/usr` write rejected; `/var` write/read/sync/delete PASS.
- Journal mount order:
  `Mounted /usr/ Partition` → `Mounted Root Partition` →
  `Reached target Initrd /usr File System` → `Mounted /usr/ Partition (Final)` →
  `Reached target Switch Root` → `Switching root`.
- QEMU/OVMF Q35/KVM, 4 vCPU, 4096 MiB, virtio-blk QCOW2 overlay, no network,
  no shared host directories, UEFI-only.

The positive authorized run used a **private test-state copy**
`build/l0/o-c/smoke-positive-hash.raw`
(SHA-256 `1ed1bc2eceb63b04fed39f3fe1e256d0d7345d9e20964f8e83b7dfe8942fb37e`)
with only a test root hash in `/etc/shadow`; the common O-C RAW and its
`/usr`/verity/UKI were not modified. The common image contains no test
password hashes. QEMU fw_cfg support for an external hashed credential was
added to the smoke tool and exercised by autonomous tests, but the populated
root account means `systemd-sysusers` does not apply it; the documented
private test-state copy was therefore used for the authorized login. PAM was
not bypassed.

## Build and provenance

- Profile: `os/image/l0-o-c/` (one clean full build).
- Build log: `build/l0/o-c/build.log`.
- Manifest: `build/l0/o-c/ladentra-l0-o-c.manifest` (138 packages).
- Checksums: `build/l0/o-c/packages.sha256` (all 138; no `NOT_CACHED`).
- Provenance: `build/l0/o-c/PROVENANCE.md`.
- Checkpoint: `build/l0/o-c/CHECKPOINT.md`.
- Bash/Readline package hashes:
  - bash `a5c909c190bcbfe9cf9299dcb3fea7a49721b8d483c73d04bf54fdfb781dee0c`;
  - readline `f7a364a70112bb408d520dd1f02fd7702fe7908fa4b2d80cc24814b91d754fcd`.
- `mkosi.prepare` checks both markers and `_rl_pending_eof` in the library and
  bash binary; the incompatible-pair autonomous test passes (bad pair is
  rejected without a full image build).

## Controls and checks not performed

- No empty-state first boot; `/etc`/`/var` are populated from build rootfs.
- No sysusers/tmpfiles empty-state errors test.
- No state marker across reboot.
- No boot counting, `boot-complete`, health gate or `systemd-bless-boot`.
- No A/B second slot, updater, Secure Boot, TPM or Btrfs/FS0.
- No physical hardware test.
- O-C common RAW itself was not modified after build; test variants are
  disposable copies.

## O-D-A disk and empty-state design (no runtime)

O-D-A completed a disk audit and a first-boot design without any image build
or QEMU launch:

- current Windows C: **54 GiB free**, WSL **884 GiB free**;
- WSL logical usage 73 GiB, dominated by `build/` 50 GiB and reproducible
  `/tmp/opencode` 19 GiB;
- ext4 VHDX 52.1 GiB (fully allocated), Docker data VHDX 10.5 GiB;
- previous C: 28 GiB reading was not reproduced; the historical 31 GiB drop
  and a ~10.4 GiB WSL/VHDX accounting gap remain unexplained;
- current O-C `/etc` is 3.7 MiB/262 files and `/var` is 5.7 MiB/431 files,
  including 5.2 MiB package DB and populated package/service state;
- proposed O-D-B removes `CopyFiles=/etc:/etc` and `/var:/var`, builds a
  complete factory tree under `/usr/share/factory`, leaves `/etc` and `/var`
  empty, and uses sysusers/tmpfiles/firstboot (headless), a `systemctl
  preset-all` first-boot wrapper, factory PAM/NSS/login defaults and an
  external QEMU fw_cfg `passwd.hashed-password.root` credential;
- recommended O-D-B budget: 2 full builds, 3 QEMU boots, 8–12 GiB peak; all
  launches count.

**Runtime empty-state, sysusers/tmpfiles empty-state proof, PAM on empty
state, persistence and interrupted-init recovery remain NOT RUN.** L0 is not
closed. Full A/B is U0.

## Conclusion

The L0 storage chain now has a clean build, separate EROFS `/usr`, a real
dm-verity mapping, a matching `usrhash` embedded in the UKI, positive runtime
PASS, and both corruption and missing-usrhash fail-closed negative evidence.
L0 is still **not closed**: empty-state initialization, persistence, boot
counting/health/bless and the final L0 matrix remain. Full A/B is U0.

## O-D-B result (LAD-002O-D-B) — PARTIAL

**Status: PARTIAL. L0 remains open.** 2/2 builds and 3/3 QEMU launches were
used; no further runtime attempt was made. O-B/O-C/R6C images are unchanged.

- Profile: `os/image/l0-o-d/`.
- Common image: `build/l0/o-d-b/ladentra-l0-o-d.raw`
  SHA-256 `07e5e76d65ffe96c87c9219b0851f6bf4055b99f2a3b6225e7409d33c7e19f77`.
- `usrhash`/roothash: `c7a6b5e22ee4558b19977cb723fbf9ed81c300102f0ad55b5ce3ecfcf855cf7b`.
- GPT/EROFS/dm-verity/UKI: unchanged layout; `fsck.erofs` rc 0,
  `veritysetup verify` rc 0, UKI `.cmdline` has exactly one matching
  `usrhash`, `.osrel` Ladentra.
- Pre-boot root: `/etc` empty; `/var` only empty `log/journal`; no
  passwd/group/shadow/gshadow, machine-id, PAM/security, package DB, journals,
  caches or test credentials.
- Factory: 55-file explicit whitelist, `factory-manifest.tsv`,
  `package-manifest.tsv` (138 packages), `binary-provenance.tsv`; R6C hashes
  unchanged.
- Fixtures: tmpfiles empty/partial/existing/rerun and `C`/`C+` semantics PASS;
  sysusers empty/credential/rerun PASS.
- Positive runtime (common image): boot 11.94 s; PAM login with external
  fw_cfg hash PASS; sysusers/tmpfiles/firstboot/ldconfig PASS; factory
  provenance PASS; `/usr` verity/EROFS/write rejection PASS; Bash/Readline
  R6C PASS; shutdown 4.49 s, QMP guest=true, QEMU exit 0.
- Positive runtime FAIL: `/etc/machine-id` missing; PID 1's preset pass ran
  before the root was remounted rw and failed; `systemd-machine-id-commit`
  skipped; dbus-broker/dbus.socket failed; journald used
  `/var/log/journal/system.journal` instead of a machine-id directory;
  tmpfiles logged an uninitialized-`/etc` `%m` skip.
- Negative runtime (fresh overlay, no credential): wrong and empty passwords
  rejected; no root shell/autologin; offline root shadow `!*` locked; root
  shell `/bin/bash`; 18 users, 50 groups, PAM/security files present.
  ACPI/QMP powerdown did not complete within 45 s (POWERDOWN received, no
  guest SHUTDOWN), likely because dbus/logind failed from the missing
  machine-id. Negative auth result is valid; negative shutdown is NOT met.
- Preset conclusion: PID 1 `manager_preset_all()` exists and runs, but too
  early for a read-only root. A custom first-boot preset service is required
  unless `rw` is added to the kernel command line. A diagnostic loader-entry
  `options rw` was displayed but not selected by systemd-boot, so it is
  inconclusive.
- Required next step: rebuild with `rw` (preferred) or empty
  `/etc/machine-id` + first-boot preset service after
  `systemd-remount-fs.service`; rerun positive/negative. Do not start O-E,
  FS0 or U0 from this result.

The 25 original autonomous tests plus one new mode-C negative test pass:
**26/26** (`tests/smoke/TEST_RESULTS.md`).

## O-D-B-R1 result (LAD-002O-D-B-R1) — DONE

**Status: DONE for the early-rw fix. L0 remains open.** 1/2 builds and 3/3
QEMU launches were used. O-D-B/O-C/O-B/R6C images are unchanged.

- Profile: `os/image/l0-o-d-r1/`; the O-D-B profile is preserved.
- Change: standalone `rw` in `KernelCommandLine`; no standalone `ro`;
  `mount.usrflags=ro` retained.
- Common image: `build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw`
  SHA-256 `660e2bad93232cd47db683af3659496661818ec8bf41001d2ac8dfeb89740f6b`.
- `usrhash`/roothash:
  `027cd771b6f230ef8b9d5917977f8b0ccee3659bff76abec0596b23c13e3205e`.
- Static: GPT/EROFS/verity/usrhash/UKI all PASS; actual UKI `.cmdline`
  contains standalone `rw`; root pre-boot `/etc` empty and `/var` only empty
  `log/journal`; factory 55 files; 138 packages; factory shadow `*`;
  credstore empty; R6C package/binary hashes match.
- Positive runtime: **PASS, 72/72**; boot 15.590 s, shutdown 5.106 s,
  QMP `guest=true`, QEMU exit 0. machine-id valid/persisted/committed;
  presets populated; `getty@tty1` enabled/active; dbus/logind work; no failed
  units; journald machine-id directory; no tmpfiles `%m` errors; PAM login
  with external credential; `/usr` EROFS ro + verity; write rejected;
  Bash/Readline R6C; full journal; no stop-timeout/SIGKILL.
- Negative runtime: **PASS, 26/26**; wrong and empty passwords rejected;
  root locked `!*`; no autologin; machine-id valid; preset symlink present;
  dbus/logind work; QMP `POWERDOWN` → `SHUTDOWN guest=true`; shutdown 5.508 s;
  QEMU exit 0; full journal; no timeout.
- Early rw evidence: `Mounted Root Partition` before `Switch Root`; preset
  policy/populated `/etc` before `systemd-remount-fs`; no read-only
  machine-id error.
- Smoke regressions: `runtime.factory-shadow` and `runtime.journal-firstboot`
  fixed; `firstboot.machine-id` now requires live+commit+offline machine-id;
  new `runtime.cmdline`/`journal.early-rw`. Autonomous suite **41/41 PASS**.
- Budget: builds 1/2; QEMU 3/3. Windows C: 26 GiB free at end (above 15 GiB
  stop threshold); peak exceeded 12 GiB estimate, current-task temporaries
  removed, historical artifacts preserved.
- Residual: PAM `nullok` left unchanged by instruction; O-E persistence/
  repeat boot, FS0, U0, Btrfs, Secure Boot/TPM, boot counting/health/bless
  remain NOT RUN / out of scope. L0 is not closed; no ACCEPTED claim.

## O-E-A result (LAD-002O-E-A) — DONE

**Status: DONE for normal two-boot persistence. L0 remains open.** 0 OS
builds, 2/2 QEMU launches. The accepted R1 RAW was reused unchanged as a
QCOW2 backing image; one overlay and one OVMF_VARS were reused for both boots.

- Backing image: `build/l0/o-d-b-r1/ladentra-l0-o-d-r1.raw`
  SHA-256 `660e2bad93232cd47db683af3659496661818ec8bf41001d2ac8dfeb89740f6b`
  before and after.
- Overlay: `build/l0/o-e-a/disk.qcow2` (7.9 MiB after both boots; backing R1).
- OVMF_VARS: `build/l0/o-e-a/OVMF_VARS.fd` (same file both boots).
- Boot 1: 65/65 PASS; boot ID `bd32023df81d4c68b1a54dc2df3590f8`;
  boot 15.957 s, shutdown 5.965 s; credential injected once.
- Boot 2: 63/63 PASS; boot ID `610b4e2f40064a9c9b1c50026a60236e`;
  boot 14.383 s, shutdown 4.675 s; no credential injection.
- Machine-id stable `a417927efdb742f49222f7c6516f0010`; boot ID changed.
- Markers `/etc/ladentra-persistence-test`,
  `/var/lib/ladentra/persistence-test`, `/home/ladentra-persistence-test`
  preserved with content, mode 644 and uid/gid 0:0; offline overlay check
  matched.
- `/etc/login.defs` unique comment preserved; SHA-256
  `d332cfdd13d4a65231b5c1109c4f83e2b05cf533065e53b293fe7e9db9dcfc81`
  unchanged after a safe `systemd-sysusers` and
  `systemd-tmpfiles --create --boot` rerun (no `--remove`, no preset-all,
  no forced firstboot).
- Accounts stable: 18 passwd / 50 group, one root entry; passwd/group
  checksums and UID/GIDs unchanged; root password hash unchanged.
- Presets 48/48; `getty@tty1` enabled/linked; boot 2 `Initial Setup skipped`,
  no preset-all, machine-id commit skipped (already persisted).
- Journald retains both boots; `journalctl --list-boots` shows both IDs;
  dbus/logind work; failed units 0.
- `/usr` EROFS ro + dm-verity; usrhash `027cd771...3205e`; `/usr` write
  rejected; `/var` writable; Bash/Readline R6C.
- QMP `SHUTDOWN guest=true`, QEMU exit 0 on both boots.
- Autonomous tests: **47/47 PASS** (41 previous + 6 persistence regressions).

O-E-B controlled interruption/recovery is **NOT RUN**; see the O-E-A
checkpoint for the plan. L0 is not closed; no ACCEPTED claim.

## O-E-B result (LAD-002O-E-B) — DONE

**Status: DONE for two interrupted-first-boot recovery scenarios. L0 remains
open.** 0 OS builds, 4/4 QEMU launches. R1 reused unchanged; separate fresh
overlay and OVMF_VARS per scenario.

- Scenario A interruption: after switch-root at
  `Starting Create System Users...`; QMP stop confirmed `paused`, then quit;
  no guest shutdown, no login/multi-user/poweroff.
- A pre-state: machine-id `uninitialized`; 0 passwd/group; root shadow
  missing; 0/55 factory files; 0 PAM/security; 48 preset symlinks; no console.
- A recovery: 50/50 PASS after host-side journal re-extraction; boot 15.027 s,
  shutdown 4.104 s; QMP guest=true; QEMU exit 0. Machine-id generated
  `a5a0ae2fa6dd48babe2871cf94fc436a`; credential re-passed and provision
  completed; factory 55/55; accounts 18/50; presets 48/48.
- Scenario B interruption: after switch-root at
  `Starting Create System Files and Directories...`; QMP stop/quit; no guest
  shutdown.
- B pre-state: machine-id `uninitialized`; 18 passwd/50 group; root shadow
  hash (credential saved); 4/55 factory files; 0 PAM/security; 48 preset
  symlinks; no console.
- B recovery: 48/48 PASS; boot 15.009 s, shutdown 4.115 s; QMP guest=true;
  QEMU exit 0. Machine-id generated `52c73c80acbb4dc389eb2f8824ddc2d1`;
  no credential injection; previously provisioned password worked; factory
  55/55; accounts 18/50; presets 48/48.
- Both recoveries: no duplicate accounts, UID/GIDs stable for existing
  accounts, failed units 0, dbus/logind/journald, `/var` writable, EROFS +
  dm-verity with R1 usrhash, Bash/Readline R6C.
- QMP `SHUTDOWN guest=false` reason `host-qmp-quit` is host quit, not a guest
  shutdown; no `guest=true` SHUTDOWN occurred during interruptions.
- Offline state used temporary root extraction; ext4 journal replay only on
  the temporary derivative.
- Autonomous tests: **55/55 PASS** (47 O-E-A + 1 recovery-count + 7 interrupt classification regressions).
- Budget: 0 builds, 4/4 QEMU. C: preflight 46.77 GiB free; final 38.23 GiB
  (41,055,993,856 bytes at final measurement). Overlays A/B 5.9/7.6 MiB; no full
  RAW clone.

O-F, FS0, U0, Btrfs, Secure Boot/TPM and boot counting/health/bless remain
NOT RUN / out of scope. L0 is not closed; no ACCEPTED claim.

## O-F result (LAD-002O-F) — DONE

**Status: DONE for minimal one-slot boot counting + mandatory health gate +
bless. L0 remains open.** 2/2 builds, 3/3 QEMU.

- Profile: `os/image/l0-o-f/`; common image
  `build/l0/o-f/ladentra-l0-o-f.raw`
  SHA-256 `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`.
- usrhash `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`.
- Counted UKI `ladentra-7.3.7-arch1-1+3.efi`; no uncounted duplicate in the
  initial ESP. `rw` root and `mount.usrflags=ro` retained; EROFS + dm-verity.
- Health service in protected `/usr`:
  `/usr/lib/ladentra/boot-health`,
  `ladentra-boot-health.service`,
  `boot-complete.target.d/50-ladentra-health.conf`.
  `After=multi-user.target`, `Before=boot-complete.target`; boot-complete
  target `Requires=` and `After=` health; bless keeps
  `Requires=boot-complete.target` and `After=target`. `systemd-analyze
  verify` rc 0.
- Health fixtures: 10/10 PASS (healthy, missing usrhash, wrong verity,
  EROFS without verity, unwritable /var, missing getty/service, missing
  machine-id, incomplete bootctl, malformed dmsetup, failed units).
- Autonomous smoke: **60/60 PASS** (55 prior + 5 journal-extractor
  regressions).
- Positive runtime: initial `+3`; health saw `+2-1`; health PASS; boot-complete
  reached after health; bless ran and removed counters; final ESP only
  `ladentra-7.3.7-arch1-1.efi`. Boot 16.043 s; shutdown 5.387 s; QMP
  guest=true; QEMU exit 0; failed units 0; verity/empty-state/PAM/R6C PASS.
- Negative runtime: fresh overlay with test-only
  `getty@tty1.service.d/override.conf` (`ConditionPathExists` false);
  serial getty available. Health fails at getty; boot-complete dependency
  fails; bless dependency fails; no "Marked boot as good"; ESP remains
  `ladentra-7.3.7-arch1-1+2-1.efi`; no uncounted copy. PAM/serial console
  worked; shutdown 3.250 s; QMP guest=true; QEMU exit 0.
- Negative smoke summary FAIL is expected (health unit failed and
  `firstboot.machine-id` was not applicable because empty-state checks were
  not requested); 43 other checks PASS.
- Budget: 2/2 builds, 3/3 QEMU. C: final **29.63 GiB free**
  (31,810,363,392 bytes); negative overlay 791 MiB test-only; no full RAW
  clone.

O-F does not claim A/B fallback, automatic reset, updater correctness,
interrupted-write safety or trusted boot. O-G was subsequently executed (see
below); FS0 and U0 remain NOT RUN. L0 is not closed; no ACCEPTED claim.

## O-G result (LAD-002O-G) — DONE

**Status: DONE for final L0 acceptance evidence. L0 remains open pending
architectural acceptance.** 0/0 builds, 2/2 QEMU; same fresh overlay and
OVMF_VARS for both boots.

- Final candidate: `build/l0/o-f/ladentra-l0-o-f.raw`
  SHA-256 `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`;
  usrhash `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`.
- Candidate SHA-256 before/after O-G unchanged. R1/O-D-B/O-C/O-B/R6C
  unchanged.
- Boot 1: fresh overlay + external credential; 65/65 PASS; first boot empty
  state; counted UKI `+3` → health sees `+2-1`; all 12 health checks PASS;
  boot-complete; bless; final ESP only uncounted
  `ladentra-7.3.7-arch1-1.efi`; boot 16.405 s; shutdown 6.393 s; QMP
  guest=true; QEMU exit 0; failed units 0.
- Boot 2: same overlay/OVMF, no credential; 63/63 PASS; loads uncounted
  blessed UKI; no `LoaderBootCountPath`; no boot-counting reinit; health/
  bless not activated because no counter; no dependency failure; failed
  units 0; new boot ID; stable machine-id; all 3 markers, `login.defs`,
  accounts 18/50, root hash, presets 48/48, both journals preserved; boot
  14.546 s; shutdown 5.079 s; QMP guest=true; QEMU exit 0.
- EROFS ro + dm-verity, usrhash, `/usr` write rejected, `/var` writable,
  Bash/Readline R6C PASS on both boots.
- Negative reclassification: original O-F summary preserved (FAIL, 43/2);
  reclassified summary 51 PASS / 1 expected FAIL / 2 N/A, unexpected none,
  missing mandatory evidence none. New 5 regressions; autonomous suite
  **65/65 PASS**; health fixtures **10/10 PASS**.
- Build/provenance: exact command
  `mkosi -C os/image/l0-o-f --force build`; 138 packages; package checksums
  138/138; package-size table 138 rows; build log keyring/integrity checks;
  factory 55; binary provenance mismatch 0; common RAW has no test
  password/hash.
- Static: GPT/UKI cmdline/usrhash-UUID linkage/initial `+3`/empty `/etc` and
  `/var`/health files/`systemd-analyze verify` rc 0/`fsck.erofs` rc 0/
  `veritysetup verify` rc 0.
- Budget: 0 builds, 2/2 QEMU. C: final **17.86 GiB free**
  (19,184,746,496 bytes); overlay 7.8 MiB; no persistent full RAW clone.
- Artifacts: `docs/l0-acceptance.md`, `build/l0/o-g/CHECKPOINT.md`,
  `build/l0/o-g/evidence/`, `build/l0/o-g/smoke/boot1|boot2/`.

A/B fallback, automatic reset, updater, Secure Boot/TPM, trusted boot,
Btrfs/FS0, U0, GUI and VM0 are NOT RUN / out of scope. L0 is not closed; no
ACCEPTED claim.
