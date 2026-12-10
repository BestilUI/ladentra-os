# L0 remaining work — decomposition after LAD-002O-A

This is a plan only. No storage implementation, image build or VM was performed
by LAD-002O-A. The design candidate is `docs/l0-disk-layout.md`; it is not an
approved product disk format. A/B rollback and the updater remain U0.

Baseline:

- L0 criteria: `docs/L0_FIRST_BOOT.md`
  (SHA-256 `72ec7943a4452de4263668955af11bb785472a2dc0eee876d8d6235860855c52`).
- Architecture: `docs/OS_ARCHITECTURE.md` v0.2.2
  (SHA-256 `dd77fc3db9b3453ffdc2abbdd5f202b4e70804a61d56d6557c75dd29635b2ae7`),
  §12/§14/§16/§18.
- Accepted R6C reference remains immutable:
  `build/shutdown-diagnostics/r8b-r5-auto-r6c/mkosi-out/ladentra-r6c-fixed.raw`
  (SHA-256 `d356dfc4caeac3f0a81583cd0c8d9b2f951653c23382bc9ab6e7f83b65add5dc`).
- Design sizes are based on the measured R6C image: 772 MiB `/usr`, 222 MiB
  UKI, 512 MiB ESP with 288 MiB free, 822.7 MiB used root. See
  `docs/l0-disk-layout.md` §2/§6.

## O-B — Experimental GPT and separate `/usr` system partition

- **Goal:** build one pure-GPT L0 image with ESP, EROFS `/usr` A, writable
  ext4 root and merged-/usr symlinks; boot it in QEMU/OVMF without verity.
- **Depends on:** LAD-002O-A design; `docs/L0_FIRST_BOOT.md`; installed
  mkosi 27.1, systemd 262.2, erofs-utils 1.9.4; no new packages.
- **Changes:** add `os/image/mkosi.repart/` definitions, `mkosi.seed`,
  `RepartDirectories`, `OutputSize`, `ElTorito=no`, `KernelCommandLine`
  (`root=gpt-auto mount.usr=dissect mount.usrflags=ro`), `KernelInitrdModules`,
  `UnifiedKernelImageFormat`, and a separate `ladentra-l0` output. Keep R6C
  `mkosi.conf`/packages/patches and the accepted RAW untouched.
- **Acceptance:** documented build command succeeds from a clean-enough
  cache; GPT has the designed ESP/usr/root partitions; `/usr` is a separate
  read-only mount; `/` is writable; merged-/usr symlinks resolve; PID 1,
  getty, journal and `/var` work; QEMU/OVMF reaches the console within the
  120 s limit; clean shutdown.
- **Tests:** inspect `fdisk`/`lsblk` on the image, `findmnt`, `bootctl`,
  serial login, journal, `/var` write; one positive VM. Budget: 1–2 builds,
  1–2 VMs, ~1.5 h active.
- **Risks/blockers:** `systemd-repart` offline EROFS; `CopyFiles=/usr:/` target
  semantics; `MakeSymlinks` order; `mount.usr=dissect` with mkosi; EROFS
  module in initrd. Do not use sudo/loop devices; report an offline blocker.
  Fallback is ext4-ro only as an experiment, not a product decision.

## O-C — dm-verity for `/usr` and `usrhash` in the UKI

- **Goal:** add the matching `usr-verity` hash partition and bind its root
  hash into the UKI; prove read-only/write rejection and fail-closed verity.
- **Depends on:** O-B.
- **Changes:** add `Verity=data`/`Verity=hash`/`VerityMatchKey` to the usr
  definitions; fixed hash size; rely on systemd-repart's first/last-128-bit
  partition UUID derivation; let mkosi parse the repart JSON and add
  `usrhash=` to the UKI `.cmdline`; keep the UKI unsigned (no Secure Boot).
- **Acceptance:** `findmnt /usr` shows `/dev/mapper/usr` and `ro`;
  `dmsetup table`/`veritysetup status` show verity; `ukify inspect`/`.cmdline`
  contains the same `usrhash` as `/proc/cmdline`; a write to `/usr` is
  rejected; a deliberately corrupted disposable image fails before
  health/bless; the accepted R6C image is unchanged.
- **Tests:** positive VM with the commands above; one corruption-negative
  disposable VM; inspect build JSON/roothash. Budget: 1–2 builds, 2 VMs,
  ~2.5 h active.
- **Risks/blockers:** mkosi 27.1 does not emit `usrhash` for the custom
  layout; repart offline verity needs loop devices; systemd 262 `/usr`
  discovery/mount order differs; EROFS initrd module absent. If the upstream
  mechanism has to change, adjust only the documented mkosi/repart inputs.
  Do not sign the UKI or claim authentication in L0.

## O-D — Empty `/etc` and `/var` initialization

- **Goal:** first boot from structurally empty state creates the minimum
  documented configuration/users, supports PAM console login, and does not
  require a pre-populated `/etc`.
- **Depends on:** O-B (O-C can proceed in parallel if `/usr` is stable).
- **Changes:** move distribution `/etc` defaults into
  `/usr/share/factory/etc`; add sysusers/tmpfiles/first-boot provisioning;
  create PAM/nsswitch/login/shell defaults, machine-id, journal directories;
  add a QEMU test credential for root (not in the image); keep `/etc`/`/var`
  empty in the image; no host machine-id/password/keys.
- **Acceptance:** first boot with empty state reaches multi-user and serial
  getty; PAM login works only with the documented test credential; no
  sysusers/tmpfiles errors; required users/dirs exist; journald persistent;
  no host data or secrets in the image; second boot does not overwrite user
  changes.
- **Tests:** one first-boot VM, one repeat-boot VM, image inspection for
  `/etc`/`/var` emptiness and secrets; budget 1–2 builds, 2 VMs, ~2.5 h.
- **Risks/blockers:** PAM factory copy ordering before getty; QEMU credential
  support; sysusers root creation; package `/etc` files; avoid "just fill
  `/etc`" as a workaround. Credential mechanism must be documented and
  testable, or use a local first-boot provision that is not committed.

## O-E — State persistence and repeat boot

- **Goal:** prove a marker and a user configuration change survive a normal
  reboot without being reinitialized or overwritten.
- **Depends on:** O-D.
- **Changes:** extend the smoke/harness with a marker under `/var/lib/ladentra`
  and a documented `/etc` change; boot ID/journal checks; no image rebuild
  unless a state-init defect is found.
- **Acceptance:** marker hash and content present after reboot; PAM/login
  still works; sysusers/tmpfiles do not overwrite the marker/config; journal
  spans both boots; clean shutdown.
- **Tests:** two boots on the same image, marker before/after, journal;
  budget 0–1 build, 2 VMs, ~1 h.
- **Risks/blockers:** volatile mount accidentally used; journal not
  persistent; test fixture modifying the golden image instead of the
  persistent root. Do not use host data.

## O-F — Boot counting, health check and blessing

- **Goal:** implement one UKI with boot counting, a health gate before
  `boot-complete.target`, and `systemd-bless-boot`; prove positive
  confirmation and negative non-confirmation.
- **Depends on:** O-C, O-D.
- **Changes:** UKI filename `ladentra-<kver>+3-0.efi`; health unit ordered
  after multi-user/local-fs and before boot-complete, with a target drop-in
  requiring multi-user; health checks for `/usr` verity/mount, writable state,
  journald/getty/journal and no network; `boot-complete.target`/
  `systemd-bless-boot` integration; test-only failing health variant.
- **Acceptance:** before health, counter is visible and bless status is
  indeterminate; successful health removes the counter and marks good; failed
  health never blesses; `bootctl list/status` and journal record the result;
  no A/B fallback claimed.
- **Tests:** positive VM, reboot check, one disposable negative VM with a
  `+1-0` counter, ESP inspection and restore/discard; budget 1–2 builds,
  3–4 VMs, ~2.5 h.
- **Risks/blockers:** systemd-bless-boot runs before multi-user; health unit
  failure does not fail boot-complete; one-slot negative test bricks the
  disposable copy; UKI naming/boot counting format. Manually investigate a
  hang; do not add watchdog or U0 fallback to L0.

## O-G — Final automated L0 acceptance and reproducibility

- **Goal:** one documented command/profile covers every original L0
  criterion and records PASS/FAIL/NOT RUN, manifest, checksums and clean
  shutdown.
- **Depends on:** O-B–O-F.
- **Changes:** extend `tests/smoke/ladentra_smoke.py` with L0 storage/verity/
  health/state profiles; capture `findmnt`, `dmsetup`, `ukify inspect`,
  `bootctl`, sysusers/tmpfiles, marker, journal and shutdown evidence; add a
  clean-build command and manifest/checksum capture; supplement the current
  manifest's `size: 0` package entries with actual artifact/package sizes and
  hashes; document limitations.
- **Acceptance:** all original L0 criteria PASS with evidence; negative
  health and write tests PASS; no false PASS from missing/other-boot journal;
  clean shutdown; artifact size/manifest/pinned versions/provenance; L0 status
  updated by the architect, not self-closed by the executor.
- **Tests:** clean build, positive/negative QEMU runs, reboot persistence,
  checksum/manifest audit; budget 1 build, 2–3 VMs, ~1.5 h.
- **Risks/blockers:** scope creep into U0; test runtime/disk; flaky serial;
  treating a design or partial boot as PASS. Stop at the agreed 12 h L0
  budget and report BLOCKED with logs rather than weakening criteria.

## Cross-task constraints

- No sudo, package installation, physical-disk writes, R6C patch/package
  changes, or deletion/compaction of historical artifacts.
- Use only file-backed virtual disks/VMs; keep at least 10 GiB free on C:.
- Keep the accepted R6C RAW and its checksum unchanged.
- Do not publish a public image/repository or close L0 in these tasks without
  the architect's decision.
- If `mkosi`/`systemd-repart` cannot build offline without loop devices, stop
  and report the exact blocker; do not silently switch to privileged builds.
- Bash/Readline remain a matched `5.3.20-3` / `8.3.6-3` pair; preserve the
  GPL source/license obligations described in `docs/l0-disk-layout.md` §12.

## Explicit non-goals

Installer, GUI, Secure Boot, TPM, signed extensions, physical hardware,
full A/B rollback, updater, own package manager, AUR, separate `/var`/`/home`
partitions, Btrfs, and rewriting upstream tools are not L0 acceptance
requirements for this plan.
