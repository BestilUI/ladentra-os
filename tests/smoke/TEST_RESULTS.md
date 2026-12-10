# Ladentra smoke test results

## Autonomous suite (final)

Command:

```
python3 -m unittest -v tests/smoke/test_smoke.py
```

Result: **65/65 PASS** (23.752 s).

- 60 tests from O-F retained.
- 5 negative-classification regressions added:
  expected health failure accepted; unexpected failure rejected; missing
  mandatory evidence rejected; real `firstboot.machine-id` failure not
  converted to N/A; unexpected failed unit rejected.
- Health fixtures: **10/10 PASS** (`tests/smoke/health_fixtures.py`):
  healthy, missing usrhash, wrong verity mapping, EROFS without verity,
  unwritable `/var`, missing mandatory getty/service, missing machine-id,
  incomplete bootctl output, malformed dmsetup output, failed units.

Logs:

- `build/l0/o-g/evidence/autonomous-tests-final.log`
- `build/l0/o-g/evidence/health-fixtures.log`
- `build/l0/o-g/evidence/health-fixtures.json`

## O-F positive runtime (prior accepted)

`build/l0/o-f/smoke/positive-final/` — **PASS, 72/72 checks**.

- Initial ESP: `ladentra-7.3.7-arch1-1+3.efi`.
- `LoaderBootCountPath=/EFI/Linux/ladentra-7.3.7-arch1-1+2-1.efi`;
  `bootctl` current entry `ladentra-7.3.7-arch1-1.efi`.
- Health all 12 checks PASS; boot-complete reached after health; bless logged
  `Marked boot as 'good'. (Boot attempt counter is at 1.)`.
- Final ESP: only `ladentra-7.3.7-arch1-1.efi`; no uncounted duplicate.
- Boot 16.043 s; shutdown 5.387 s; QMP guest=true; QEMU exit 0; failed units
  0; verity, empty-state, PAM, `/var`, Bash/Readline R6C PASS.

## O-F negative runtime (reclassified)

`build/l0/o-f/smoke/negative/`:

- Original summary preserved: **FAIL, 43 PASS / 2 FAIL**.
- Reclassified summary: **51 PASS / 1 expected FAIL / 2 N/A; verdict PASS**;
  unexpected failures none; missing mandatory evidence none.
- Fresh overlay with test-only writable provision:
  `/etc/systemd/system/getty@tty1.service.d/override.conf` sets
  `ConditionPathExists=/run/ladentra-test-getty-unavailable`; serial getty
  remains available.
- Counted UKI loaded; counter `+2-1`; real health failure
  `ladentra-boot-health: FAIL: getty@tty1.service is not active`;
  `boot-complete.target` dependency failed; `systemd-bless-boot.service`
  dependency failed; no `Marked boot as 'good'`.
- Final ESP remains only `ladentra-7.3.7-arch1-1+2-1.efi`; no uncounted
  copy. Serial/PAM console worked; shutdown 3.250 s; QMP guest=true; QEMU
  exit 0.
- `firstboot.machine-id` is N/A because empty-state checks were not
  requested; `offline.machine-id` PASS. This is not a hidden real failure.

## O-G Boot 1

`build/l0/o-g/smoke/boot1/` — **PASS, 65/65 checks**.

- Fresh overlay + OVMF_VARS; external credential.
- First boot with empty state; PAM login; counted UKI `+3` → health sees
  `+2-1`; health PASS; boot-complete; bless; final ESP uncounted.
- Markers created in `/etc`, `/var/lib/ladentra`, `/home`; `login.defs`
  modified; state recorded.
- Boot 16.405 s; shutdown 6.393 s; QMP guest=true; QEMU exit 0; failed units
  0.

## O-G Boot 2

`build/l0/o-g/smoke/boot2/` — **PASS, 63/63 checks**.

- Same overlay/OVMF; no credential reinjection.
- Loads uncounted blessed UKI; no `LoaderBootCountPath`; no boot-counting
  reinitialization; health/bless not activated (no counter), no dependency
  failure; failed units 0.
- New boot ID; stable machine-id; PAM works; all markers, `login.defs`,
  accounts 18/50, root hash, presets 48/48, both journals preserved.
- EROFS ro + dm-verity, usrhash, `/usr` write rejected, `/var` writable,
  Bash/Readline R6C PASS.
- Boot 14.546 s; shutdown 5.079 s; QMP guest=true; QEMU exit 0.

## Evidence

- `docs/l0-acceptance.md`
- `build/l0/o-g/CHECKPOINT.md`
- `build/l0/o-g/evidence/checksums.txt`
- `build/l0/o-g/evidence/persistence-evidence.txt`
- `build/l0/o-g/evidence/negative-reclassification.txt`
- `build/l0/o-g/evidence/boot1-health-bless.txt`
- `build/l0/o-g/evidence/boot2-normal-boot.txt`
- `build/l0/o-g/evidence/static-checks.txt`
- `build/l0/o-g/package-sizes.tsv`

## Status

**DONE for LAD-002O-G.** L0 remains open pending architectural acceptance:
A/B fallback, automatic reset, updater, Secure Boot/TPM, trusted boot,
Btrfs/FS0, U0, GUI and VM0 are NOT RUN / out of scope. No ACCEPTED claim.
