# Storage policy

**Status:** active policy for development artifacts. This document does not
authorize deletion by itself; each cleanup needs an approved manifest.
Introduced by LAD-MAINT-001B after the LAD-MAINT-001A audit.

## 1. Protected artifacts

Keep permanently unless a later architecture decision explicitly supersedes
them:

- final accepted L0 image and its manifests, provenance, build logs, smoke
  summaries, journals, serial/QMP evidence and checkpoint;
- R6C control image, matrix, journals, tests and checkpoint;
- R1 image while any saved O-E-A/O-E-B overlay uses it as backing;
- O-B, O-C, O-D-B common images and O-C corruption-negative/missing-usrhash
  evidence;
- actual final O-F positive/negative runtime overlays;
- O-E-A/O-E-B/O-G overlays and OVMF_VARS;
- accepted R6C packages, Bash/Readline patches, `build/package-work`,
  `build/packages-r6c`;
- `mkosi.cache` and package cache;
- source, `.git`, configs, docs, checkpoints, manifests, provenance, logs;
- credentials and OpenCode history/config.

## 2. Retention tiers

- **A — keep:** accepted images, evidence, source, caches, credentials.
- **B — reproducible temporary:** extracts, disposable QCOW2, offline copies,
  completed-task `/tmp/opencode` entries. May be deleted only after the
  evidence and source recipe are confirmed.
- **C — historical:** old images/intermediate work images. Requires a separate
  architect decision; not deleted by routine cleanup.
- **D — unknown/active:** keep until identified. Never delete a file with an
  unclear owner, purpose or active use.

## 3. QCOW2 rules

- Prefer QCOW2 overlays with an explicit backing image over full RAW copies.
- Never delete a backing image while a retained overlay references it.
- Before deletion, run `qemu-img info --backing-chain` on every retained
  QCOW2; require zero missing backing files.
- Delete disposable overlays before their disposable backing image.
- Do not rebase, flatten or commit a chain during routine cleanup.
- If a dependency is ambiguous, keep the whole chain.

## 4. Temporary files

- Keep `/tmp/opencode` as a working area, but do not treat it as durable
  storage.
- After a task, preserve small logs/scripts that are unique evidence; delete
  large re-creatable images/extracts only through an approved manifest.
- Never delete `/tmp/opencode` wholesale.
- Never touch `/home/vladislav/.opencode`, credentials, OpenCode config or
  session history.
- Do not use broad wildcard deletion; delete exact approved paths only.

## 5. Caches

- Reuse `mkosi.cache` and the package cache.
- Do not clear package caches as part of routine cleanup.
- Keep cache provenance and signatures with the cache.

## 6. Monitoring

After every substantial task, record:

- Windows C: free/used;
- Arch WSL VHDX length;
- WSL `df` used/available;
- `du -s` for `build/`, `build/l0`, `build/shutdown-diagnostics`,
  `/tmp/opencode`;
- count of QCOW2 files and any broken backing chain.

Thresholds:

- warning at `build/` > 25 GiB;
- stop resource-intensive work if Windows C: free < 15 GiB;
- minimum forecast 10 GiB.

## 7. Windows and VHDX

Deleting files inside WSL does not guarantee immediate Windows C: free space.
The Arch VHDX is non-sparse at the time of MAINT-001B (68,179,460,096 bytes).
Do not run fstrim, compact the VHDX, change Windows storage settings or shut
down WSL as part of routine cleanup. VHDX compaction is a separate,
explicitly approved task.

## 8. Approval and automation

- A cleanup requires an audit, an exact `approved-deletions.tsv`, a
  `skipped-deletions.tsv` and a post-cleanup checkpoint.
- No new paths outside the audited deletion manifest.
- Do not automate deletion yet. Automation requires a separate design and
  approval.
- Tier 3/historical deletion requires an explicit architecture decision.

## 9. Current baseline after MAINT-001B

- Windows C: free 18,966,650,880 bytes (17.66 GiB) at final measurement;
  the decrease versus preflight is due to `pagefile.sys` growth, not WSL
  retention.
- WSL used: 59,874,471,936 bytes (55.76 GiB), down from 81.51 GiB.
- `build/`: 55,277,133,824 bytes (51.48 GiB), down from 58.36 GiB.
- `/tmp/opencode`: 11,243,520 bytes (10.7 MiB), down from 18.87 GiB.
- Arch VHDX: 68,179,460,096 bytes, unchanged.
- QCOW2: 79 retained, 0 broken chains.

See `build/maintenance/001b/CHECKPOINT.md` for the exact approved/deleted
lists and checksums.
