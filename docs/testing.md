# Testing Ladentra OS

## Smoke test

`tests/smoke/ladentra_smoke.py` is the maintained boot/runtime/shutdown smoke
test. It uses only the Python standard library at runtime, plus the host tools
`qemu-system-x86_64`, `qemu-img`, `sfdisk`, `debugfs` and `journalctl` for the
real image path.

Requirements:

- Linux host with KVM (`/dev/kvm`);
- Python 3.11 or newer;
- QEMU/KVM;
- OVMF firmware:
  `/usr/share/edk2/x64/OVMF_CODE.4m.fd` and `OVMF_VARS.4m.fd` (overridable);
- `qemu-img`, `sfdisk`, `debugfs`, `journalctl` for journal extraction;
- a private test password file for mode B.

The tool does not contain a password, does not pass one on the QEMU command
line, and redacts it from saved serial output. The password file is read once
and never written to results.

### Modes

**Mode A** boots to the serial login prompt without authentication, then sends
a QMP `system_powerdown`. It checks UEFI/kernel/systemd boot, multi-user target,
serial getty and login prompt, QMP `SHUTDOWN guest=true`, QEMU exit 0, shutdown
time <= 30 s, and the guest journal.

**Mode B** authenticates through the normal login/PAM path, runs runtime
checks, then performs the configured guest poweroff. It checks:

- OS identity and kernel;
- PID 1 = systemd;
- EFI firmware and systemd-boot;
- `multi-user.target`, `serial-getty@ttyS0`, `systemd-journald`;
- no failed system units;
- actual mount lines (`/`, `/var`, `/usr`; reports root `rw` but does not claim
  read-only `/usr`);
- a unique journal marker through journald;
- `/var/lib` create/read/sync/delete;
- installed bash/readline versions (optionally expected);
- `_rl_pending_eof` in both the R6C readline library and bash;
- shutdown criteria and the full guest journal.

### Usage

Mode A:

```
python3 tests/smoke/ladentra_smoke.py \
  --image build/shutdown-diagnostics/r8b-r5-auto-r6c/mkosi-out/ladentra-r6c-fixed.raw \
  --mode a \
  --results-dir build/smoke-runs/r6c \
  --run-id mode-a
```

Mode B:

```
python3 tests/smoke/ladentra_smoke.py \
  --image build/shutdown-diagnostics/r8b-r5-auto-r6c/mkosi-out/ladentra-r6c-fixed.raw \
  --mode b \
  --password-file /path/to/private/root-password \
  --results-dir build/smoke-runs/r6c \
  --run-id mode-b \
  --expect-bash 5.3.20-3 \
  --expect-readline 8.3.6-3
```

Common options:

```
--boot-timeout SECONDS         default 90
--shutdown-timeout SECONDS     hard observation limit, default 45
--max-shutdown SECONDS         acceptance limit, default 30
--command-timeout SECONDS      default 20
--shutdown-method poweroff|systemctl poweroff
--qemu-binary PATH             useful for the fake-QEMU self-tests
--qemu-img PATH
--ovmf-code PATH
--ovmf-vars PATH
--force                        replace a non-empty results run directory
```

The tool creates a fresh QCOW2 overlay from the immutable image and a fresh
`OVMF_VARS.fd`, uses Q35/KVM, `-cpu host`, 4 vCPU, 4096 MiB, virtio-blk, no
network and no host shared directories.

### Results

`--results-dir/--run-id` contains:

- `summary.json` — machine-readable verdict, checks, timing and reasons;
- `serial.log` — redacted serial console (password redacted if present);
- `qmp-events.json` — full QMP events;
- `journal.txt` — extracted guest journal;
- `qemu.log`, `disk.qcow2`, `OVMF_VARS.fd`.

Exit codes:

- `0` — PASS;
- `1` — FAIL;
- `3` — UNKNOWN (missing evidence, e.g. journal or QMP unavailable).

A technical QEMU exit after the tool's timeout is FAIL, never PASS. A missing
journal is UNKNOWN, not PASS.

### Self-tests

```
python3 -m unittest -v tests/smoke/test_smoke.py
```

The self-tests invoke this actual CLI with `fake_qemu.py` and
`fake_journal.py`. They cover fragmented serial output, login prompt without a
newline, echoed markers, authentication failure, command failure, boot and
shutdown timeouts, serial loss, missing QMP, `guest=false`, nonzero QEMU exit,
missing/truncated journal, stop-timeout only in journal, and process cleanup.

`tests/smoke/recheck_saved_run.py` can re-evaluate a saved run after a host
parser fix without using another VM; it preserves `summary.json` and writes
`summary-rechecked.json`.

### Bash/Readline regressions

The accepted R6C regression sources are maintained in
`build/shutdown-diagnostics/r8b-r5-auto-r6c/tests/` and are listed in its
`CHECKPOINT.md`. The critical reproducible checks are:

- `target_race.c` + `pselect_raise.c` + `run_target_test.py` — check-to-pselect
  window;
- `callback_mask_test.c` / `callback_mask_blocked_test.c` — callback signal
  mask restoration and preservation of pre-blocked signals;
- `callback_plain_test.c` — callback input/EOF/timeout/install-remove;
- `trap_signal_test.py`, `rl_behavior_test.py` — Bash behavior.

R6C Bash and Readline must be updated together: bash references the readline
symbol `_rl_pending_eof`. Do not install a mismatched pair.

## Current accepted evidence

The accepted R6C evidence:

- `build/smoke-runs/r6c/mode-a/summary.json` — PASS; boot 18.217 s,
  shutdown 1.573 s;
- `build/smoke-runs/r6c-r1/mode-b/summary.json` — direct final-CLI PASS; boot
  17.498 s, shutdown 2.821 s; QMP guest=true; QEMU exit 0; all runtime,
  journal and boot-ID checks PASS.

The earlier mode-B serial-detector false negative is covered by the regression
`test_sparse_serial_uses_guest_journal`; the original artifacts are preserved.

`tests/smoke/L0_STATUS.md` maps the restored
`docs/L0_FIRST_BOOT.md` (SHA-256
`72ec7943a4452de4263668955af11bb785472a2dc0eee876d8d6235860855c52`)
to the current prototype. L0 is not closed.

### Health fixtures

```
python3 tests/smoke/health_fixtures.py \
  --output build/l0/o-g/evidence/health-fixtures.json
```

The 10 fixtures cover healthy, missing `usrhash`, wrong verity mapping,
EROFS without verity, unwritable `/var`, missing mandatory getty/service,
missing machine-id, incomplete `bootctl`, malformed `dmsetup`, and failed
units. The healthy case must exit 0; every unhealthy case must exit non-zero
(fail-closed).

### Negative classification

```
python3 tests/smoke/negative_classify.py \
  --summary build/l0/o-f/smoke/negative/summary.json \
  --journal build/l0/o-f/smoke/negative/journal.txt \
  --analysis build/l0/o-f/negative-analysis.json \
  --output build/l0/o-f/smoke/negative/summary-reclassified.json
```

The original summary is not modified. The classifier marks non-applicable
empty-state checks as `N/A`, keeps the expected health failure as an explicit
`FAIL` with justification, and fails on any unexpected failure, unexpected
failed unit, or missing mandatory evidence. Exit code 0 means the expected
negative scenario is fully evidenced; 1 means a real problem or missing
evidence.

### Persistence integration

```
python3 tests/smoke/ladentra_persistence.py \
  --image build/l0/o-f/ladentra-l0-o-f.raw \
  --overlay build/l0/o-g/disk.qcow2 \
  --ovmf-vars build/l0/o-g/OVMF_VARS.fd \
  --password-file build/l0/o-f/private/root-password \
  --root-password-hash-file build/l0/o-f/private/root-password-hash \
  --expected-usrhash "$(cat build/l0/o-f/ladentra-l0-o-f.roothash)" \
  --results-dir build/l0/o-g/smoke \
  --state build/l0/o-g/persistence-state.json \
  --marker-etc /etc/ladentra-l0-final-test \
  --marker-var /var/lib/ladentra/l0-final-test \
  --marker-home /home/ladentra-l0-final-test \
  --comment-prefix LADENTRA_L0_FINAL
```

Boot 1 uses the external credential and creates markers; Boot 2 reuses the
same overlay/OVMF_VARS without the credential. The tool writes
`smoke/persistence-summary.json` and the two boot summaries. It does not
clone the full RAW image.

### Full autonomous suite

```
python3 -m unittest -v tests/smoke/test_smoke.py
```

Current result: **65/65 PASS**. This is a plain `unittest` run with no CI
service or external orchestrator; exit code 0 means PASS. The suite uses the
fake QEMU/journal fixtures for parser regressions and does not require KVM.
The real-image runs above require QEMU/KVM and OVMF.

The O-G final acceptance evidence is:

- `build/l0/o-g/smoke/boot1/summary.json` — PASS, 65/65; first boot,
  external credential, counted UKI, health, bless;
- `build/l0/o-g/smoke/boot2/summary.json` — PASS, 63/63; same overlay/OVMF,
  no credential, uncounted blessed UKI, persistence;
- `build/l0/o-g/evidence/autonomous-tests-final.log` — 65/65;
- `build/l0/o-g/evidence/health-fixtures.json` — 10/10.

Full matrix: `docs/l0-acceptance.md`; checkpoint:
`build/l0/o-g/CHECKPOINT.md`.
