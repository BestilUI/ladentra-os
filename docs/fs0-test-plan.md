# FS0 test plan — ext4 vs Btrfs (pilots A and B1-R1)

**Status:** LAD-FS0-A, LAD-FS0-B1-R1, LAD-FS0-B2-A, LAD-FS0-B2-B and
LAD-FS0-C1 completed; LAD-FS0-C2 functional PASS with a resource-budget
deviation. LAD-FS0-D1 was **BLOCKED by the 8/8 QEMU budget** (ext4 complete, Btrfs
partial, Zstd not launched). **LAD-FS0-D1-R1 completed the Btrfs and
Btrfs Zstd snapshot/restore verification** (functional PASS for both
profiles; PARTIAL only for the tooling-image byte deviation recorded
in §22). This is not a final filesystem decision.
The accepted L0 image remains ext4-root; `/usr` remains EROFS + dm-verity.
Btrfs is not approved for U0 by this pilot.

## 1. Sources and scope

- Architecture: `docs/OS_ARCHITECTURE.md` v0.2.4, §22.
- Roadmap: `docs/LADENTRA_ROADMAP.md`, FS0 gate.
- Candidate: `build/l0/o-f/ladentra-l0-o-f.raw`
  SHA-256 `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`.
- Three profiles:
  1. ext4 — control;
  2. Btrfs without compression;
  3. Btrfs with `compress=zstd:3`.
- All profiles use the same O-F kernel, EROFS `/usr`, packages, QEMU/OVMF
  profile, 4 vCPU, 4096 MiB, no network, and three separate 2 GiB sparse test
  disks.

## 2. Preflight: Btrfs and tools

- Guest kernel: Btrfs is **built in** (`modules.builtin` contains
  `kernel/fs/btrfs/btrfs.ko`); `/proc/filesystems` exposes `btrfs`.
- Guest userspace: `filefrag` present; `mkfs.btrfs` and `btrfs` are **absent**.
- Host: `btrfs-progs v7.3` (`mkfs.btrfs`, `btrfs`, `btrfs inspect-internal`),
  `e2fsprogs 1.47.4` (`mkfs.ext4`, `filefrag`).
- Decision: prepare the three test filesystems on the host; the guest only
  mounts, writes, reads, syncs and remounts them. Protected `/usr` was not
  changed and no host package was installed.
- Compression evidence: guest `filefrag -v` plus host
  `btrfs inspect-internal dump-tree -t 5` on the unmounted test images.

## 3. VM and disks

- One QEMU/KVM launch, Q35, 4 vCPU, 4096 MiB, `-nic none`, OVMF.
- System disk: fresh QCOW2 overlay backed by the accepted O-F RAW.
- Test disks: three separate 2 GiB sparse RAW files on the same WSL ext4
  storage, attached as virtio-blk with stable serials:
  - `FS0EXT4` -> `/dev/vda`
  - `FS0BTRFS` -> `/dev/vdb`
  - `FS0ZSTD` -> `/dev/vdc`
  - system disk -> `/dev/vdd` (root `/dev/vdd4`, 4.8G).
- All test disks: same 2 GiB virtual capacity, same controller, same
  `cache=writeback`.
- No full RAW clone; no host/physical disk formatting; only the three explicit
  test files were formatted.

## 4. Test corpus

Identical corpus generated once in the guest and copied to each test filesystem:

- 32 MiB compressible nonzero data: repeated text pattern
  `LADENTRA-FS0-COMPRESSIBLE-PATTERN-...`;
- 32 MiB poorly compressible data: `/dev/urandom`;
- 1000 small files, 4096 bytes each, deterministic pattern + index.

Rules:

- no sparse test files for the corpus;
- `cp --reflink=never` to avoid Btrfs reflink;
- same corpus hash before/after;
- same `sync` policy after writes.

Corpus logical size: **71,204,864 bytes**.
Aggregate corpus hash:
`cdae402ff755436f822db28817b3cf2c9d597c27b9da294750fb4b5b9e808c3d`.

## 5. Mount options

| Profile | Device | FS | Options |
|---|---|---|---|
| ext4 | FS0EXT4 | ext4 | `rw,noatime` |
| Btrfs | FS0BTRFS | btrfs | `rw,noatime,discard=async,space_cache=v2,subvolid=5,subvol=/` |
| Btrfs+Zstd | FS0ZSTD | btrfs | `rw,noatime,compress=zstd:3,discard=async,space_cache=v2,subvolid=5,subvol=/` |

All profiles mounted, wrote, read, synced, unmounted and remounted without
error. The zstd mount option was visible in both `findmnt` and `/proc/mounts`.
The no-compression Btrfs profile did not have a `compress=zstd...` option.

## 6. Space results

Host backing sizes are for the sparse 2 GiB RAW test files; they are not full
2 GiB allocations. Guest `du -s` is filesystem-reported allocation; for Btrfs
zstd it is not a reliable compression metric, so `df` delta and host
`dump-tree` are used.

| Profile | Logical | `du` allocated | FS used delta | Host before | Host after | Host delta |
|---|---:|---:|---:|---:|---:|---:|
| ext4 | 71,204,864 | 71,245,824 | 71,245,824 | 68,861,952 | 140,365,824 | 71,503,872 |
| Btrfs no compression | 71,204,864 | 71,204,864 | 72,679,424 | 4,874,240 | 80,535,552 | 75,661,312 |
| Btrfs zstd:3 | 71,204,864 | 71,204,864 | **36,044,800** | 4,874,240 | **41,476,096** | **36,601,856** |

Interpretation:

- ext4 allocation tracks logical data plus a small metadata difference.
- Btrfs without compression has the largest metadata/CoW overhead in this
  small corpus.
- Btrfs zstd halves the allocated space for this compressible corpus:
  FS-used delta 36.0 MB vs 71.2 MB logical; host backing delta 36.6 MB vs
  75.7 MB for uncompressed Btrfs.
- Host deltas include filesystem metadata and QEMU/raw representation; do not
  equate them with application data size.

## 7. Compression evidence

Guest `filefrag -v` on the zstd compressible file showed `encoded` extents
(9 lines), while ext4 and uncompressed Btrfs showed no `encoded` extents.

Host `btrfs inspect-internal dump-tree -t 5` on the unmounted images:

| Profile | File | Extents | Disk bytes | RAM bytes | Compression |
|---|---|---:|---:|---:|---|
| Btrfs no compression | `compressible.bin` | 1 | 33,554,432 | 33,554,432 | none |
| Btrfs no compression | `incompressible.bin` | 1 | 33,554,432 | 33,554,432 | none |
| Btrfs zstd:3 | `compressible.bin` | 256 | **1,048,576** | 33,554,432 | **zstd (32:1)** |
| Btrfs zstd:3 | `incompressible.bin` | 1 | 33,554,432 | 33,554,432 | none |

Btrfs superblock `bytes_used`:

- no compression: 72,105,984;
- zstd:3: 35,487,744.

This is direct evidence of compressed extents, not only a mount option.

## 8. Preliminary timings

One run, warm caches, VM/WSL host; treat as preliminary, not a benchmark.

| Profile | Write + sync | Read + hash |
|---|---:|---:|
| ext4 | 328 ms | 61 ms |
| Btrfs no compression | 385 ms | 61 ms |
| Btrfs zstd:3 | 218 ms | 62 ms |

No CPU/RAM/PSS profiling was performed. The zstd write path benefits from
compression of the repeated text in this corpus; this does not predict
incompressible or database workloads.

## 9. Data integrity

For every profile:

- aggregate corpus hash before copy:
  `cdae402ff755436f822db28817b3cf2c9d597c27b9da294750fb4b5b9e808c3d`;
- same hash after copy and after unmount/remount;
- compressible file hash:
  `1381d61642d7067ee400ee59ca9faaf5b352d1e34615d76e5d28dba9a1836c80`;
- incompressible file hash:
  `635e6e1a4532d9ec8f88ecb803f85b1481d591e688c0b1c8304ab274671e105a`.

## 10. Ladentra preservation

- O-F RAW SHA-256 before/after:
  `35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`.
- System root: ext4, rw.
- `/usr`: EROFS ro on `/dev/mapper/usr`, dm-verity active, usrhash
  `88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`.
- Health: all checks PASS, `health_active=active`, `health_result=success`.
- PAM: root login through the normal serial login/PAM path succeeded.
- Boot: 16.445 s; shutdown 1.445 s; QMP `SHUTDOWN guest=true`; QEMU exit 0;
  failed units 0.
- No system disk or accepted RAW was formatted or modified.

## 11. Budget and disk

- QEMU: **1/1**.
- OS builds: **0**.
- Test disks: **3/3** (2 GiB sparse each).
- Host peak of test artifacts: 271,904,768 B (~259 MiB), far below 2 GiB.
- Temporary test disks, system overlay and OVMF_VARS were deleted after
  evidence; logs, guest results, dumps, summaries and checkpoint remain.
- Windows C: free before ~39.135 GB, after ~38.900 GB; VHDX length unchanged
  at 68,179,460,096 B. No compaction/fstrim.

## 12. Limitations

- One run only; no repetitions, medians or tail latency.
- VM/WSL, not physical SSD; no power-loss or hardware cache effects.
- Corpus is small and synthetic; no database, Rust build, journald, VM image,
  snapshot, ENOSPC or crash tests.
- Guest lacks Btrfs userspace; filesystems were prepared on the host and
  compression extents were inspected on the host after shutdown.
- No CPU/RAM/PSS measurement.
- Btrfs snapshots and rollback are not tested.
- Result does not select ext4 or Btrfs; it only establishes feasibility and
  gives preliminary space/compression evidence.

## 13. Further FS0 plan

### Can reuse the current O-F image (test disks only)

- Larger corpus and repeated runs with the same three test disks.
- ENOSPC on 2 GiB (or larger) disposable test disks.
- Crash/interruption with QEMU reset/kill on disposable test disks.
- Large-file copy/rewrite and filesystem fragmentation, if test disk size is
  increased.
- Journald/database-like write patterns if the needed binaries are already in
  O-F; otherwise use a separate tool environment.

### Requires a new/adjusted build or extra tooling

- Btrfs snapshots and rollback: guest has no `btrfs` userspace. Need a test
  image/profile with btrfs-progs, or a supported host-side workflow; then test
  `/etc`, `/var`, `/home` snapshot policy and restore semantics.
- Rust build workload: needs Rust/Cargo/toolchain and enough writable
  workspace; current O-F root is 1 GiB and has no dev toolchain.
- Real database workload (SQLite/PostgreSQL): depends on installed binaries
  and writable storage; likely needs a dedicated test image or tool disk.
- CPU/RAM/PSS and latency: needs guest profiling tools and a repeatable harness.
- Comparative boot with ext4/Btrfs writable root: requires a new image/profile
  with Btrfs root, UKI/initrd adaptation and new boot tests. This is not a
  test-disk-only experiment.
- Physical SSD comparison: separate hardware stage; not equivalent to WSL/QEMU.
- A/B update/rollback and snapshot interaction: belongs to U0 after FS0.

### Decision discipline

Do not select the writable filesystem from FS0-A alone. A defensible decision
needs repeated runs, real workloads, durability/fsync semantics, ENOSPC,
crash recovery, snapshot/rollback behavior, boot/shutdown, CPU/RAM cost and
operational complexity. Btrfs zstd shows a clear space benefit on this
compressible corpus, but that is not sufficient for U0.

## 14. Artifacts

- `build/fs0/a/CHECKPOINT.md`
- `build/fs0/a/summary-final.json`, `summary-qemu.json`
- `build/fs0/a/guest-results.txt`, `serial.log`, `qmp-events.json`
- `build/fs0/a/space-timings.tsv`, `host-backing.tsv`
- `build/fs0/a/compression-evidence.json`
- `build/fs0/a/btrfs-dump-tree-nocompress.txt`, `btrfs-dump-tree-zstd.txt`
- `build/fs0/a/preflight.txt`, `test-disks-before.txt`, `host-post.txt`,
  `disk-after.txt`, `temp-before-cleanup.txt`

## 15. FS0-B1 attempt — PARTIAL (harness failure, no measurements)

The FS0-B1 repeated-run attempt used its single allowed QEMU launch but failed
before mounting any test filesystem. Root cause: the guest harness `emit`
helper required five arguments, while the device/lsblk/mount/options lines
called it with four; `set -u` aborted at `$5: unbound variable` after the
system facts. No W1/W2/W3/W4 measurements were collected.

What did succeed before the abort:

- O-F booted; health PASS; PAM login; `/usr` EROFS+dm-verity; root ext4.
- QMP `SHUTDOWN guest=true`; QEMU exit 0; boot 16.658 s; shutdown 1.452 s.
- O-F SHA-256 unchanged.
- Three 2 GiB test disks were created and formatted, but never mounted or
  written; they were deleted after evidence.

The harness was corrected to pass five arguments to `emit`, but it was not
rerun: the QEMU budget was 1/1 and a second launch is not allowed. FS0-B1
therefore has **no comparative measurements** and cannot support a filesystem
choice. A new QEMU budget is required for a validated B1 rerun.

Artifacts: `build/fs0/b1/CHECKPOINT.md`, `pilot-console.log`, `serial.log`,
`guest-results.txt`, `summary.json`, `results.tsv`, `metrics.tsv`.

## 16. FS0-B1-R1 — validated repeated pilot

**Status: DONE for the repeated pilot; not a final filesystem decision.**
Three repeats per workload/filesystem, 36 measurements, one final QEMU launch.
R1 used 3/5 allowed QEMU launches (two harness corrections before the final
run); the original B1 failure remains separately preserved.

### Harness corrections

- `emit` argument count fixed for all device/lsblk/mount/options calls.
- W2 corpus changed to explicit `/usr/share` data directories and capped at
  120 MiB; 14,001 files, 50,534,337 B.
- W3 create directory created before writing; W4 directory created before dd.
- `mem_now` colon parsing fixed.
- Added guest command-presence check and test-device/system-disk guard.
- Autonomous function selftest: **24/24 PASS** with `set -u`; covers emit
  arity, run_timed, hashing, /proc snapshots, W3 phases, W4, device guard and
  command detection.

### Parameters

- ext4: `mkfs.ext4 -F -L FS0EXT4 -b 4096`; mount `rw,noatime,nodiscard`.
- Btrfs: `mkfs.btrfs -f -L FS0BTRFS -s 4096 -n 4096 -m single -d single`;
  mount `rw,noatime,nodiscard`.
- Btrfs+zstd: same mkfs, label `FS0ZSTD`; mount
  `rw,noatime,nodiscard,compress=zstd:3`.
- `findmnt` showed no `discard=async`; ext4/Btrfs options were `rw,noatime`
  and `rw,noatime,space_cache=v2,...`; zstd showed `compress=zstd:3`.
- Three 2 GiB sparse disks, same virtio-blk controller and `cache=writeback`.
- System disk `/dev/vdd`; test disks `/dev/vda` (ext4), `/dev/vdb` (Btrfs),
  `/dev/vdc` (zstd).

### Median results (3 repeats; min–max in `stats.tsv`)

| Workload | Metric | ext4 | Btrfs | Btrfs zstd |
|---|---|---:|---:|---:|
| W1 96 MiB | write+sync ms | 173 | 156 | 144 |
| W1 | read+hash ms | 68 | 69 | 68 |
| W1 | FS used delta B | 100,667,392 | 100,765,696 | 52,051,968 |
| W2 50.5 MiB/14,001 files | write+sync ms | 971 | 1,144 | 1,114 |
| W2 | read+hash ms | 255 | 248 | 246 |
| W2 | FS used delta B | 84,627,456 | 72,253,440 | 48,046,080 |
| W3 2000 files | create ms | 4,415 | 4,445 | 4,503 |
| W3 | update ms | 1,170 | 1,179 | 1,147 |
| W3 | rename ms | 1,032 | 1,038 | 1,024 |
| W3 | delete ms | 956 | 975 | 970 |
| W3 | FS used delta B | 6,213,632 | 7,245,824 | 970,752 |
| W4 32 MiB | buffered ms | 19 | 15 | 15 |
| W4 | batch sync ms | 41 | 40 | 37 |
| W4 | fdatasync ms | 15 | 20 | 15 |
| W4 | fsync ms | 18 | 19 | 17 |
| W4 | FS used delta B | 33,554,432 | 33,591,296 | 17,358,848 |

Relative to ext4 medians:

- W1 FS delta: Btrfs +0.1%, zstd **−48.3%**.
- W2 FS delta: Btrfs −14.6%, zstd **−43.2%**.
- W3 FS delta: Btrfs +16.6%, zstd **−84.4%**.
- W4 FS delta: Btrfs +0.1%, zstd **−48.3%**.

### Host backing and compression

Host backing after all repeats (final W1 remains; W2/W3/W4 cleaned):

| Profile | Host bytes | Btrfs `bytes_used` |
|---|---:|---:|
| ext4 | 264,409,088 | — |
| Btrfs | 278,777,856 | 100,814,848 |
| Btrfs zstd | 253,476,864 | 52,105,216 |

Host backing is cumulative and not attributable per workload; it includes
filesystem metadata/chunk allocation. zstd is only −4.1% vs ext4 and −9.1% vs
uncompressed Btrfs because W2 contains already-compressed man/locale data.

W1 host `btrfs inspect-internal dump-tree -t 5`:

- no compression: compressible/incompressible/mixed each one extent,
  33,554,432 B disk = 33,554,432 B RAM, compression none;
- zstd: `compressible.bin` 256 extents, **1,048,576 B disk / 33,554,432 B RAM
  = 32:1 zstd**; `incompressible.bin` 33,554,432/33,554,432 none;
  `mixed.bin` 17,301,504/33,554,432 with mixed zstd/none.
- Guest `filefrag` showed 256 `encoded` lines for zstd W1; 0 for ext4/Btrfs.
- W2 logical/FS-delta ratio: ext4 0.597, Btrfs 0.699, zstd **1.052**;
  zstd W2 is only ~5% smaller than its logical size because the corpus is
  mostly already-compressed data.

### CPU, RAM, I/O

Median whole-guest busy CPU (ms):

| Workload | ext4 | Btrfs | zstd |
|---|---:|---:|---:|
| W1 | 200 | 200 | 230 |
| W2 | 1,420 | 2,060 | 2,440 |
| W3 | 10,760 | 10,950 | 11,000 |
| W4 | 130 | 160 | 160 |

Median test-device write bytes:

| Workload | ext4 | Btrfs | zstd |
|---|---:|---:|---:|
| W1 | 100,728,832 | 100,810,752 | 52,125,696 |
| W2 | 96,796,672 | 72,691,712 | 48,832,512 |
| W3 | 12,677,120 | 13,119,488 | 2,863,104 |
| W4 | 42,004,480 | 42,078,208 | 17,727,488 |

- Guest `MemTotal`: 3,993,588 kB (~3.81 GiB); QEMU configured 4096 MiB.
- Observed minimum `MemAvailable`: 3,194,972 kB (~3.05 GiB); observed maximum
  `Cached`: 1,250,312 kB (~1.19 GiB). These are before/after samples, not an
  exact peak.
- Process-level CPU is preserved in `metrics.tsv` raw keys (W1/W2/W3/W4
  `*_proc_*`).
- Read I/O was ~0 because the guest page cache was warm; no host cache
  clearing. Cold-cache behavior is not claimed.

### Integrity and Ladentra

- W1 hash `c8bd905e...e90b`; W2 `86cbf9f5...e066`; W3 remaining
  `6670a66e...dad`; W4 `a8e7373d...0814`; all three profiles/repeats match.
- W1 final hash after remount matches; W3 remaining count 1500; W4 file size
  33,554,432 and expected hash matches.
- No filesystem errors in the kernel log; no destructive fsck.
- O-F SHA-256 unchanged; root ext4 rw; `/usr` EROFS ro + dm-verity; health
  PASS; PAM login; failed units 0; QMP `SHUTDOWN guest=true`; QEMU exit 0.
- Boot 16.321 s; shutdown 1.464 s.

### Limitations

- One VM, three repeats; same disks reused, so allocation history/fragmentation
  is shared; not independent fresh-filesystem experiments.
- Warm guest cache after the first repeat; no host cache clearing; cold cache
  not guaranteed.
- W2 is real `/usr/share` data but mostly already-compressed man/locale data;
  it is not a Rust build or database workload.
- Host backing is measured after all repeats, not per workload.
- No p95/p99 from three samples; no final filesystem ranking.

## 17. FS0-B2-A — real SQLite and journald workloads

**Status: DONE for the comparative measurements; not a final filesystem
decision and not ACCEPTED.** Eighteen measured units (3 filesystems × 3
repeats × DB1/J1), all `PASS`; analyzer 61/61 checks PASS. QEMU budget 2/5:
attempt 1 found a harness defect (snapshots left in guest tmpfs), attempt 2
passed after the flush fix.

### Tooling and filesystems

- Guest already contains real `sqlite3` 3.54.1, `libsqlite3` 3.54.1,
  systemd 262.2-1, `journalctl`, `systemd-cat` and journald namespace units;
  no tooling payload, host package install or protected `/usr` change.
- Same VM profile as B1: Q35, 4 vCPU, 4096 MiB, no network, fresh QCOW2
  system overlay, three 2 GiB sparse test disks, virtio-blk
  `cache=writeback`.
- ext4 `mkfs.ext4 -F -L FS0EXT4 -b 4096`, mount `rw,noatime,nodiscard`.
- Btrfs `mkfs.btrfs -f -L FS0BTRFS -s 4096 -n 4096 -m single -d single`,
  mount `rw,noatime,nodiscard`.
- Btrfs zstd same mkfs, label FS0ZSTD, mount
  `rw,noatime,nodiscard,compress=zstd:3`.

### DB1 — SQLite

Real SQLite, one process per workload unit. Schema includes primary key, text,
numeric fields, unique key index, num1 index, 760-byte compressible payload and
512-char `sha3()`-derived poorly compressible filler. Settings: page_size 4096,
WAL, `synchronous=FULL`, cache_size −8192 pages, `wal_autocheckpoint=0`
(explicit `wal_checkpoint(TRUNCATE)` phase), temp_store MEMORY. Phases: create +
16,000-row fill (160 tx), insert 5,000 (100 tx), update 5,000 (100 tx), delete
1,000 (50 tx), 2,000 indexed selects, checkpoint, close/reopen. Final DB
logical size 29,626,368 B; WAL peak 51,261,072 B.

Median phase times (ms; ext4 / Btrfs / zstd): create 1,472.5 / 1,129.7 /
860.7; insert 843.6 / 435.4 / 482.2; update 835.9 / 417.4 / 476.2; delete
448.0 / 272.8 / 279.3; select 41.4 / 42.3 / 41.3; checkpoint 184.6 / 175.2 /
148.5; reopen 5 / 5 / 5. zstd is −41.5% create, −42.8% insert, −43.0% update,
−37.7% delete vs ext4. Median DB FS-used delta: ext4 29,753,344 B, Btrfs
51,580,928 B (+73.4%), zstd 13,987,840 B (−53.0%). Host cumulative allocation
after all repeats: ext4 157.6 MB, Btrfs 171.0 MB, zstd 42.6 MB; zstd host delta
−56.8% vs ext4 and −77.0% vs uncompressed Btrfs.

Integrity after close/sync/umount/remount for all nine units: integrity_check
`ok`, 20,000 rows, 5,000 updated rows, deleted range absent, reopen count
20,000, WAL truncated to 0, and identical logical query SHA-256
`be857734dddb9ab43143e9e2799722598586c017a5007bec31a7b2b441e808c5`.
Binary DB SHA-256 equality between filesystems was not required.

### J1 — systemd-journald namespace

Real `systemd-journald@j1.service`; persistent namespace path
`/var/log/journal/<machine-id>.j1` bind-mounted on the selected test
filesystem. Main journal (`/var/log/journal/<machine-id>` on root ext4) was not
mounted over or deleted and remained active. Same config on all profiles:
`Storage=persistent`, `Compress=yes`, `Seal=no`, rate limiting disabled,
`SystemMaxUse=256M`, `SystemKeepFree=512M`, `SystemMaxFileSize=64M`,
`SystemMaxFiles=100`, `SyncIntervalSec=5min`.

Deterministic corpus: 10,000 messages, 20,805,222 B, unique seq 000001–010000,
1,000 poorly compressible and 9,000 repeated-text messages, SHA-256
`49c76e875efe791cc4ca2f24414fa2eb57b8e36246585c36521025c87bf408de`.
Measured separately: send, ingest, explicit sync, read, filtered read, stop,
verify, remount. Journal file 16,777,216 B (1 file), `--disk-usage` 16M on all
profiles; ext4 journal header shows `COMPRESSED-ZSTD KEYED-HASH COMPACT`.

Median (ms; ext4 / Btrfs / zstd): send 186 / 188 / 188; ingest 245 / 236 / 241;
sync 68 / 55 / 49; send→disk 500 / 481 / 494; read 196 / 194 / 200; filtered
read 271 / 269 / 270. Journald CPU 320 / 320 / 330 ms; whole-guest busy CPU
710 / 710 / 740 ms; test-device write bytes 7,974,912 / 8,179,712 / 8,224,768.
J1 has no meaningful compression win from Btrfs zstd because journald already
compresses with zstd; the zstd Btrfs dump-tree shows `system.journal` extents
`none`.

Integrity for all nine units: 10,000 messages, 10,000 unique seq IDs/lines,
seq sum 50,005,000, filtered count 1,000, `journalctl --verify` PASS, and after
stop/sync/umount/remount the same count/checksum and `--verify` PASS. Logical
SHA-256 `49c76e875efe791cc4ca2f24414fa2eb57b8e36246585c36521025c87bf408de`.
No rate-limiting loss.

### CPU, RAM, I/O and limitations

DB whole-guest busy CPU median 780 / 1,140 / 1,390 ms (Btrfs +46.2%, zstd
+78.2% vs ext4); sqlite process peak RSS 13.6 MB. DB write bytes 91.1 / 92.9 /
31.3 MB (zstd −65.6%). J1 whole-guest CPU 710 / 710 / 740 ms; journald peak RSS
17.2 / 17.5 / 17.4 MB. Read I/O was 0 because the guest page cache was warm; no
cold-cache claim. Reused disks mean Btrfs `df` deltas can be negative/zero from
allocation history; J1 df delta starts after journald preallocates its file, so
journal file size/disk-usage and cumulative host backing are the reliable
space figures. A Btrfs repeat-3 DB create outlier (7,894 ms) and a guest kernel
watchdog timeout were observed and retained; no filesystem error was found.
Three samples only; no p95/p99, no per-transaction latency, no power-loss,
ENOSPC, snapshot/rollback, physical-SSD or cold-cache test.

### Preservation and artifacts

O-F SHA-256 unchanged
`35615503a78e2b73918ea8bfa98b820e5e2f0921581c756aa55b3c25e7041315`;
root ext4 rw; `/usr` EROFS ro + dm-verity, usrhash
`88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`; PAM login,
health active/success, failed units 0; QMP `SHUTDOWN guest=true`, QEMU exit 0,
shutdown 1.429 s.

Artifacts in `build/fs0/b2-a/`: `CHECKPOINT.md`, `results.tsv` (18 rows),
`metrics.tsv` (3,718 rows), `stats.tsv` (108 rows), `summary.json`,
`summary-final.json`, `space-summary.tsv`, `host-allocation.tsv`,
`host-backing.tsv`, `compression-evidence.json`, `btrfs-dump-tree-*.txt`,
`journal-ext4-header.txt`, `journal-ext4-verify.txt`,
`journal-ext4.system.journal`, `guest-results.txt`, `serial.log`,
`qmp-events.json`, `selftest.txt`, and `attempt1/` evidence. No filesystem was
selected for U0 by B2-A; ext4/Btrfs/Btrfs zstd remain candidates pending
further gates.

## 18. FS0-B2-B — Rust, large files and disk-image workload

**Status: DONE for the comparative measurements; not a final filesystem
decision and not ACCEPTED.** Three filesystems × three repeats × R1/R2/L1/V1
= 36 measured units, all `PASS`; analyzer 68/68 checks PASS. QEMU budget 3/5:
attempts 1 and 2 were harness/budget corrections, attempt 3 is final.

### Tooling

Rust was run from a read-only EROFS tooling disk, not from protected `/usr`:
`rustc/cargo 1.100.1`, GCC 16.2.1, binutils 2.47, guest glibc 2.44. Tooling
image 719,732,736 B, SHA-256
`cb89636ab039597e089f46badff0fe9031abad03174c9537334d263a43d1d9c5`; guest
self-check compiled and ran a real hello program. The Rust project is a
deterministic synthetic three-crate workspace (`bench_core`, `bench_util`,
`bench_cli`), no external crates, `cargo --offline --locked`.

### R1/R2

R1 clean builds (empty target; target on tested FS) median wall:
ext4 319 ms, Btrfs 318 ms, zstd 313 ms. Output identical on every profile:
`rev=1 bytes=167936 hash=76fbc1b699009c58`. Target allocated: ext4
2,220,032 B, Btrfs 2,129,920 B (−4.1%), zstd 2,125,824 B (−4.2%); FS-used
delta: ext4 2,220,032 B, Btrfs 2,109,440 B (−5.0%), zstd 1,581,056 B
(−28.8%).

R2 no-op median 367–383 ms; incremental median ext4 555.8 ms, Btrfs
555.6 ms, zstd 565.1 ms; final output
`rev=2 bytes=167936 hash=3d059986e661fd22` on all profiles. Target was kept
between R1/R2; no Cargo cache/target clearing inside R2. The synthetic
workspace is small, so cargo startup dominates and FS differences are modest.

### L1

192 MiB per profile (64 MiB compressible, 64 MiB incompressible, 64 MiB
mixed), no sparse/reflink. Median write+sync: ext4 439 ms (one 2,861 ms
outlier), Btrfs 252 ms, zstd 196 ms. Read+hash ~125 ms on all. Rewrite+sync:
ext4 42 ms, Btrfs 40 ms, zstd 23 ms. FS-used delta: ext4 201,326,592 B,
Btrfs 218,337,280 B (+8.4%), zstd 104,079,360 B (−48.3%). `filefrag`:
ext4 1 extent/0 encoded, Btrfs 3/0, zstd 512/512. Host dump-tree:
compressible 67,108,864 B → 2,097,152 B disk (32:1 zstd); incompressible
67,108,864 B none; mixed 34,603,008 B disk, mixed zstd/none.

### V1

Guest has no `qemu-img`/`qemu-io`, so V1 is explicitly a **raw 128 MiB
disk-image file workload**, not nested VM/QCOW2. Initial write+sync median:
ext4 306 ms (one 3,662 ms outlier), Btrfs 161 ms, zstd 131 ms; 16
deterministic 1 MiB rewrites + fdatasync: ext4 78 ms, Btrfs 141 ms, zstd
128 ms. FS-used delta: ext4 134,217,728 B, Btrfs 151,158,784 B (+12.6%),
zstd 64,352,256 B (−52.1%); write bytes zstd −53.3%. `filefrag`: ext4 2
extents, Btrfs 32, zstd 560 (552 encoded). NOCOW remains a separate future
direction.

### Integrity and preservation

All 36 units PASS. L1 logical SHA-256
`c0a028cbb48975b2dca7eaf7650ec9fa3e806ff48e1b6f850da60651a473fafd`;
V1 `c9dacedd866c0e4e5b7ee72cbb231aab91e0e6b4d91919dd7897787db77eff4b`;
both identical across FS/repeats and after remount. R1/R2 binaries re-ran
successfully after remount; all remount states PASS. No filesystem errors.
O-F SHA-256 unchanged; root ext4 rw; `/usr` EROFS ro + dm-verity; usrhash
`88e7ec770b49c1e2721e94e16a4ce4dfe083dabe7d0302442453f428718fadcb`; PAM,
health, failed units 0; QMP guest=true, QEMU exit 0, shutdown 1.485 s.

Final-run peak new allocated data including tooling was ~1.62 GiB; attempts
1/2 corrections and artifacts are preserved. Test disks/overlay/OVMF were
deleted; tooling EROFS image retained for provenance. Windows C free after
cleanup 40,229,945,344 B; VHDX unchanged 68,179,460,096 B; QCOW2 count 79.
No filesystem was selected for U0 by B2-B.

## 19. FS0-C1 — Btrfs as the real writable root

**Status: DONE for the C1 bootability/persistence comparison; not a final
filesystem decision and not ACCEPTED.** ext4 Boot 1/2 and Btrfs Boot 1/2 all
passed; QEMU budget 5/5; 0 OS builds; 0 UKI/initrd changes.

- O-F UKI uses `rw root=gpt-auto` with no `rootfstype`; GPT root partition is
  type `4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709`, 1,024 MiB at byte
  2,450,522,112. initrd contains `systemd-gpt-auto-generator`, `fsck.btrfs`
  and Btrfs userspace; kernel has Btrfs built in. No UKI/initrd change was
  required.
- Pre-boot ext4 skeleton was extracted with `debugfs rdump` in a user
  namespace (uid/gid 0 preserved) and recreated with a same-size 1 GiB
  Btrfs image: `mkfs.btrfs -f -L ladentra-root -d single -m dup -s 4096
  -n 16384 -r root-skeleton`; features extref/skinny-metadata/no-holes/
  free-space-tree/block-group-tree; crc32c; no compression.
- Clean derivative:
  `build/fs0/c1/o-f-btrfs-clean.qcow2`, SHA-256
  `1e09dafd10a2f59a44240b51828561b6296d9e03a5569dd330c1dd670cfdfed8`,
  backing O-F RAW. Whole root partition was zeroed then only Btrfs data
  extents were written. Root bytes equal `btrfs-root.img`; ESP, `/usr` and
  verity partition hashes equal O-F; no ext4 magic remains; GPT/backing
  unchanged. Runtime used separate `btrfs-runtime.qcow2`; ext4 control used
  `ext4-runtime.qcow2` and the same separate OVMF_VARS policy.
- Pre-boot equivalence manifests match: same directories, merged-/usr
  symlinks, uid/gid 0, modes, empty `/etc`, `/var/log/journal` only, no
  machine-id/shadow/credentials/user data; no O-G initialized root imported.
- ext4 Boot 1: 15.692 s, PAM 16.022 s, shutdown 11.310 s, 74/74 smoke
  checks; ext4 Boot 2: 14.341 s, PAM 14.683 s, shutdown 10.138 s, 72/72
  after a documented harness-rule reclassification (ordinary boot used
  persistence machine-id, not first-boot-only commit unit).
- Btrfs Boot 1: 15.849 s, PAM 16.191 s, shutdown 11.402 s, 74/74; root
  `/dev/vda4` fstype `btrfs`, rw, no ext4 fallback. Btrfs Boot 2: 14.368 s,
  PAM 14.699 s, shutdown 10.025 s, 72/72. Both Btrfs boots passed health (Boot
  1), bless, sysusers/tmpfiles/factory, machine-id, presets, PAM, EROFS +
  dm-verity, no failed units.
- Persistence: three markers in `/etc`, `/var/lib/ladentra`, `/home`;
  `login.defs` comment; accounts 18 passwd/50 group; presets 48/48; root
  shadow hash stable; machine-id stable; both boot IDs in journal; no
  first-boot reinit. Btrfs mount options differ from ext4 by default:
  `rw,nodev,relatime,discard=async,space_cache=v2,subvolid=5,subvol=/`
  vs `rw,nodev,relatime`; no compression enabled.
- Final ESP contains only the uncounted `ladentra-7.3.7-arch1-1.efi` for
  both FS. O-F SHA-256 unchanged; root ext4/Btrfs rw; `/usr` EROFS ro +
  dm-verity; usrhash unchanged; PAM, failed units 0; QMP `guest=true`;
  QEMU exit 0.
- Calculated peak new data including offline extraction ~1.94 GiB < 2 GiB;
  final retained `build/fs0/c1` ~88 MB; QCOW2 82 (79 historical + clean
  derivative + two runtime overlays), backing chains verified. Clean
  derivative retained as the control artifact.

No final filesystem was selected for U0 by C1; Btrfs compression, snapshots,
ENOSPC, crash recovery and U0 remain separate work.

## 20. FS0-C2 — Btrfs root with persistent `compress=zstd:3`

**Status: functional qualification PASS, resource-budget PARTIAL; not a
final filesystem decision and not ACCEPTED.** Two final boots (Boot 1/2)
passed, QEMU 4/5, OS/kernel/initrd packages were not rebuilt. The 2 GiB
temporary-data limit was exceeded during staging/offline extraction; see
“Budget” below.

### Derivative and UKI

- C2 is a separate QCOW2 derivative
  `build/fs0/c2/o-f-btrfs-c2.qcow2`, SHA-256
  `d240f3c3b55fc95d1cc985ace788be186bd14979d35dce1e5dcb00e46eb2b3b4`,
  backing the unchanged C1 clean derivative
  `build/fs0/c1/o-f-btrfs-clean.qcow2`
  (`1e09dafd...dfed8`) and O-F
  (`35615503...41315`). Runtime writes went to a separate
  `c2-runtime.qcow2`; O-F, C1 and the C2 derivative were not written by the
  boots.
- The UKI was rebuilt with the original `.linux`, `.initrd`, `.osrel`,
  `.uname`, `.sbat` and PE stub sections. Only `.cmdline` changed, by adding
  `rootflags=compress=zstd:3` to the original token sequence. Original UKI
  SHA-256 `720faa84...ae664`; C2 UKI `0a9481f3...3f1c`.
- ESP partition hash `6998143c...e646`; `/usr` `81d9d472...b2b8` and verity
  `07c78121...4df3` remained equal to O-F; root `79d714d7...cfe` remained
  equal to the C1 Btrfs image. ESP `fsck.fat -n` clean; C2 backing chain and
  `qemu-img check` clean.

### Boots and persistence

- Boot 1: 15.801 s, PAM 16.154 s, 75/75 checks; real first boot, health PASS,
  boot counted `+2-1`, bless `good`, machine-id commit success, empty-state
  factory/accounts/presets/PAM/verity PASS. Root `/dev/vda4`, btrfs, rw,
  actual options included `compress=zstd:3` at the first shell before any
  remount.
- Boot 2: 14.183 s, PAM 14.511 s, 73/73 checks; no credential reinjection,
  stable machine-id `e346c12b...69923`, markers/login.defs/accounts/presets/
  root hash/journals persisted, no first-boot reinit. Root options again
  included `compress=zstd:3`.
- Machine-id rules are automated: first boot requires commit + offline
  evidence; ordinary boot accepts stable persistence evidence without the
  first-boot-only unit; changed machine-id fails; missing evidence is
  not-pass. The harness suite is 70/70 tests, including five fixtures.

### Compression evidence

Corpus: 16 MiB repeated nonzero bytes in
`/var/lib/ladentra/c2-compressible.bin` (SHA-256 `080acf35...9643e`) and
16 MiB `/dev/urandom` in `/home/c2-incompressible.bin` (`cc502cc8...0fbf`);
no sparse/reflink/compress-force. Boot 2 created a 1 MiB compressible file
(`30e14955...cb58`).

| Boot | FS used before | FS used after | Delta | Device write bytes |
|---|---:|---:|---:|---:|
| Boot 1 corpus | 17,494,016 | 34,992,128 | 17,498,112 | 18,259,968 |
| Boot 2 1 MiB file | 36,089,856 | 36,212,736 | 122,880 | 1,298,432 |

Host-side offline inspection (runtime converted to raw, root extracted
unmounted, btrfs-progs 7.3):

| File | Extents | Disk bytes | Logical | Compression |
|---|---:|---:|---:|---|
| `c2-compressible.bin` | 128 | **524,288** | 16,777,216 | **zstd** |
| `c2-incompressible.bin` | 1 | 16,777,216 | 16,777,216 | **none** |
| `c2-boot2-small.bin` | 8 | **32,768** | 1,048,576 | **zstd** |

`btrfs check --readonly` reported `found 30707712 bytes used, no error
found`; superblock `bytes_used=30,707,712`, 4 KiB sectors, 16 KiB nodes.
The 16 MiB compressible file is 32:1; the random file is uncompressed. This
is direct extent evidence, not a `du`/mount-option inference.

### C1 comparison and shutdown

C2 vs C1 Btrfs (Boot 1 / Boot 2): boot 15.801/14.183 s vs 15.849/14.368 s;
PAM 16.154/14.511 s vs 16.191/14.699 s; journal poweroff 0.792/0.436 s vs
0.807/0.453 s. C2 root FS used is larger only because of the added corpus
(34.99/36.21 MB vs 17.61/19.21 MB); C2 logical `du` is 42.34/43.39 MB vs
8.79/8.79 MB.

The smoke field `shutdown_seconds` (10–13 s) is a harness session from the
login prompt to QEMU exit, not a systemd shutdown duration. C1’s 10–11 s
consists of ~9.2–10.2 s of post-login smoke commands (including the mandatory
5 s `/proc/stat` sample), ~0.3 s authentication, the actual 0.4–0.8 s
poweroff, and ~0.1 s QEMU teardown. See
`build/fs0/c2/shutdown-analysis.tsv`.

### Budget and artifacts

QEMU 4/5 (two initial runs without the diskstats delta fields, two final
runs). OS builds 0. Retained `build/fs0/c2` is ~497 MiB (including the final UKI).
`/tmp/opencode/fs0-c2` staging measured ~1.70 GiB before cleanup, and the
offline full-raw/root extraction temporarily added ~0.8 GiB, so the 2 GiB
peak-data planning limit was exceeded. This is a budget deviation, not a
functional failure; temporary files were removed after evidence collection.

Artifacts: `build/fs0/c2/CHECKPOINT.md`, `results.tsv`, `metrics.tsv`,
`summary-final.json`, `compression-evidence.json`, `compression-extents.json`,
`btrfs-dump-tree-zstd-root.txt`, `btrfs-check-latest.txt`,
`shutdown-analysis.tsv`, `selftest.txt`, `smoke-selftest.txt`, partition and
UKI evidence, and the final/attempt smoke result directories. No filesystem
was selected for U0 by C2.

## 21. FS0-D1 — state save and recovery (BLOCKED by QEMU budget)

**Status: BLOCKED. Not ACCEPTED and not a filesystem decision.** Ext4
archive/restore passed; Btrfs snapshot creation/identity/read-only and
negative checks were observed but the writable-snapshot restore and boot2
were not completed; Btrfs Zstd was prepared but not launched. The final
blocker is the QEMU limit: **8/8 launches used**, four of them failed
bring-up/harness attempts.

### Scope and setup

- Scope: only `/var/lib/ladentra/fs0-d1/` in disposable guests. The real
  `/etc`, `/home`, account database and accepted images were not rolled back
  or rewritten.
- Sources: O-F RAW `35615503...41315`, C1 clean Btrfs
  `1e09dafd...dfed8`, C2 Btrfs Zstd `d240f3c3...b3b4`; all unchanged.
- VM: Q35/KVM, 4 vCPU, 4096 MiB, virtio-blk, no network, separate OVMF_VARS,
  1 GiB root. Kernel/initrd/UKI/EROFS `/usr`/dm-verity unchanged.
- Guest tooling: no package installation. A 32 MiB read-only ext4 payload
  carries `btrfs-progs 7.3`, `attr 2.6.0`, required libraries and the
  included glibc 2.44 loader. Ext4 used the guest's own `getfattr`/`setfattr`
  and did not need the payload.
- Ext4 was seeded with the image's factory `/etc` plus a crypt root password,
  machine-id and `getty@tty1` enablement; this avoided a first-boot
  `systemd-sysusers` race observed in four unseeded attempts. Btrfs used an
  equivalent seeded root skeleton built by `mkfs.btrfs -r` and written into a
  disposable overlay.

### Ext4 archive/restore

- S0 corpus: 128 manifest entries; 112 files, 12 directories, 3 symlinks;
  logical 21,380,870 B; allocated 21,475,328 B; 16 MiB compressible, 4 MiB
  random, 100 small files, modes, uid/gid and 2 `user.*` xattrs.
- Archive: 21,585,920 B, SHA-256
  `75985f8f27294a47e79d8c020a89051af77e8bafd233819decb4ba10266e2d33`.
  S0 manifest SHA-256 `ba19e2cd...4ae8c`; S1 manifest
  `137f59a9...3443c`.
- Save: 1,080 ms wall; restore: 948 ms wall. Restored manifest is byte-equal
  to S0; S1-only files absent; deleted files restored; modes, uid/gid,
  symlinks and xattrs match. Writing into the restore directory did not change
  the archive or S0 evidence; S1 was preserved.
- Negative: truncated archive, truncated archive with self-consistent
  checksum, corrupted archive, missing checksum and missing archive were all
  rejected before a target directory was created; active S1 stayed unchanged.
- Boot 2 (same overlay, no credential reinjection): all 29 checks PASS;
  machine-id `eb02fffde7141a0be4e1136aab06773f`, new boot ID
  `0c49e1f60b9245ebab0a3520cf0456e1`, accounts 18/50, 3 markers, `/usr`
  EROFS ro + dm-verity, usrhash `88e7ec77...fdabcb`, 0 failed units.

### Btrfs snapshot (partial)

- Attempt 2 (launch 8) created `/state` as a subvolume, then a read-only S0
  snapshot: UUID `a3fc7bc0-b790-6847-a396-4875c1f59bc7`, parent
  `2f44be20-b1ff-0b4e-afcb-721813abf758`, subvolid 260, `Flags: readonly`,
  `ro=true`; logical 21,380,870 B; `btrfs du` total 21,381,120 B with
  exclusive 0 and set-shared 21,381,120 B.
- Read-only write was rejected; wrong UUID and missing snapshot were rejected
  without creating a target; no nested subvolumes were present in `/state`;
  a disposable nested-subvolume demo confirmed the inner subvolume is not
  included in its parent's snapshot.
- The actual writable snapshot from S0 and boot2 were **not executed**: the
  harness had not written `S0.manifest` before taking the snapshot. The defect
  was fixed (`snapshot_btrfs` now writes the manifest first), but no launch
  remained. Offline `btrfs check --readonly` on the attempt-2 root image is
  clean; `btrfs restore -s` extracts the S0 snapshot with 112 files, 12
  directories and 3 symlinks.
- Btrfs snapshot/restore is therefore **PARTIAL**, not a PASS.

### Btrfs Zstd

- A seeded Btrfs root and a disposable overlay over the C2 derivative were
  prepared; `compress=zstd:3` remains in the C2 UKI and in the root mount
  options. No D1 Zstd boot was launched. C2's earlier boot/compression
  evidence remains valid for the C2 gate but does not substitute for D1
  snapshot/restore or reboot persistence.
- Btrfs Zstd D1 is **NOT RUN**.

### Measurements and budget

- Ext4: boot1 11.404 s / boot2 10.400 s; login 11.730 / 10.728 s; host
  shutdown 0.954 / 0.946 s; journal poweroff interval 0.356 / 0.361 s;
  QMP `guest=true`, QEMU exit 0.
- Ext4 CPU busy deltas: save 1,790 ms, restore 3,290 ms (whole guest, 100 Hz);
  disk write deltas: save 21,770,240 B, restore 4,096 B (page cache makes the
  restore I/O delta unrepresentative).
- Ext4 allocation: S0 21,475,328 B, S1 23,576,576 B, restored 21,479,424 B;
  runtime overlay allocated 84.7 MB.
- QEMU: **8/8**. OS builds 0. One VM at a time.
- Artifact peak: max projected 455,503,872 B; max observed 298,827,776 B;
  strict 2 GiB limit not approached. `build/fs0/d1` 298,602,496 B;
  `/tmp/opencode` 477,814,784 B. Windows C free 40,214,917,120 B before the
  final analysis; VHDX 68,179,460,096 B unchanged.

### Attempts and corrections

| # | Profile | Result | Cause / correction |
|---:|---|---|---|
| 1 | ext4 | FAIL | login failed; unseeded `/etc`, `systemd-sysusers` exit 1 |
| 2 | ext4 | FAIL | same; explicit vda root did not fix it |
| 3 | ext4 | FAIL | same without tooling disk; not a device-order issue |
| 4 | ext4 | FAIL | seeded `/etc` fixed accounts; getty preset missing; `cmp` absent; negative statuses counted as failures |
| 5 | ext4 | PASS 27/27 | getty seed + harness fixes |
| 6 | ext4 | PASS 29/29 | boot 2, same overlay |
| 7 | btrfs | FAIL | `btrfs subvolume show` parser did not handle indented output |
| 8 | btrfs | PARTIAL | `S0.manifest` missing before snapshot; restore not run; QEMU budget exhausted |

All failed overlays/logs are preserved under `build/fs0/d1/runs/*/attempt*/`.

### Artifacts

`build/fs0/d1/CHECKPOINT.md`, `results.tsv`, `metrics.tsv`,
`allocation-timeline.tsv`, `attempts.tsv`, `shutdown-analysis.tsv`,
`summary-final.json`, `preflight.txt`, `selftest.txt`, `tooling-*.txt/json`,
`seed-ext4.json`, `btrfs-seeded.img`/`.json`, `btrfs-partial-evidence.txt`,
`c2-evidence-links.txt`, `runs/ext4/` (boot1/boot2 + four attempts),
`runs/btrfs/` (two attempts + seeded overlay), `runs/btrfs-zstd/` (prepared,
not booted).

No filesystem was selected for U0. ACCEPTED is not assigned.

## 22. FS0-D1-R1 — Btrfs snapshot/restore completion (Btrfs + Zstd only)

**Status: functional PASS for both Btrfs profiles; overall PARTIAL because
of a recorded tooling-image deviation (below) and QEMU budget exceeded
(8 launches vs limit 6; corrected in REL-001A). Not ACCEPTED and
not a filesystem decision.** Ext4 was not retested. Evidence:
`build/fs0/d1/r1/`; the D1 evidence in §21 is preserved.

### Pre-QEMU verification

- Selftests **67/67 PASS** (`r1/selftest.txt`), including real
  btrfs-progs 7.3 `subvolume show` format fixtures (tab-indented;
  live host capture impossible — unprivileged btrfs mount denied) and
  the executable guest-awk parser.
- Executable scenario rehearsal **17/17 PASS** (`r1/rehearsal.txt`):
  real guest save → mutate → negatives → restore → verify → export on
  the host with a format-accurate stub btrfs; stub log proves
  `S0.manifest` (with its SHA-256) existed before snapshot creation.
  The old D1 ordering defect (manifest written after the snapshot, so
  restore correctly failed closed with `manifest-missing`) is fixed
  and was not reconstructed from mutated state.
- Analyzer export verified on saved D1 evidence without a VM
  (ext4 rows reproduced exactly from a copy).

### Tooling deviation

The first R1 prepare rebuilt `tooling-ext4.img` in place through a
path-parameterisation bug; the original bytes (`158e958e...`) could not
be recovered (no copy; mkfs UUID/timestamps unrecorded). The rebuilt
image (SHA-256 `891b645a...`) is content-identical — file manifest
byte-identical, provenance differs only in `created_utc`, fsck clean —
and R1 asserted verified reuse of its `r1/` copy on every launch. The
bug was fixed before any VM launch. Recorded in
`build/fs0/d1/CHECKPOINT.md` §18 and `r1/preflight-r1.json`.

### Results

- **Btrfs**: read-only S0 (UUID `0be0c2f3...`, parent `116e996e...`,
  subvolid 260, `ro=true`), writable restore from S0, restored manifest
  byte-equal to S0 (`bcfc7c1d...`), S1 preserved, write-into-restored
  leaves S0 unchanged, boot2 persistence PASS. Boot1/2: 34/34 checks.
- **Btrfs Zstd**: same scenario PASS (35/35, 36/36); `compress=zstd:3`
  present in root options on both boots and `filefrag` shows 128
  encoded extents for the compressible file on both boots (random: 0),
  so compression survives snapshot/restore/reboot.
- **Negatives** (both): read-only write, missing snapshot, wrong UUID
  and S1-manifest mismatch all rejected before target creation; no
  nested subvolumes in scope; nested-demo exclusion confirmed.
- **Metadata/persistence/system** (both boots, separate launches):
  modes/uid/gid/symlinks/xattrs match S0; machine-id stable
  (compared to captured boot1 value), accounts/markers stable;
  root rw, PAM, EROFS `/usr` ro, dm-verity, usrhash `88e7ec77...`,
  failed units 0, QMP `guest=true`, QEMU exit 0; offline
  `btrfs check --readonly` clean. Seeded overlays were disposable test
  configuration only; the `systemd-sysusers` first-boot race remains a
  separate engineering remark, not claimed fixed.
- **Metrics**: snapshot op 13 ms (zstd 54 ms); save total 2,567 ms
  (zstd 2,488 ms); restore 1,932 ms (zstd 1,901 ms). Post-sync disk
  writes save/restore: 1,998,848/1,114,112 B (zstd
  1,720,320/1,073,152 B); reads 21,381,120 B vs 4,718,592 B. S0
  `btrfs du` exclusive 0 in both profiles; set-shared 21,381,120 B vs
  5,357,568 B compressed. Final overlay allocation 54,267,904 B vs
  34,148,352 B. One run per profile; descriptive only.

### Budget and attempts

8 R1 launches (4 planned + 4 extras; allowed limit was 6 — **QEMU budget
exceeded**, corrected in REL-001A): two failed btrfs
boot2 attempts root-caused and redone clean from fresh seeded copies
(guest lacks diffutils, so a `diff`-based check silently counted 0;
then a literal manifest compare failed on the restored root directory
size change 94→130). Analyzer defects were fixed offline with no VM
rerun (guest 139/139, host cross/export 34/34). Peak projected new
data 366,346,240 B < 2 GiB; final `r1/` 252,616,704 B; OS builds 0.
Sources O-F/C1/C2 and pristine seeded overlays hash-unchanged.

No filesystem was selected for U0 by D1-R1. ACCEPTED is not assigned.
D2 was not started.

## 23. FS0-D2-A — ENOSPC on ext4 writable root

**Status: DONE for the D2-A measurements; not ACCEPTED.** Only ext4 was
tested (Btrfs/Zstd not in scope). Evidence: `build/fs0/d2/a/`.

- Preflight: guest command inventory verified in the O-F `/usr`;
  selftests 19/19; executable tmpfs rehearsal 12/12 including genuine
  ENOSPC, bounded-cap and tamper negatives (one pre-QEMU fix:
  `dd oflag=append` truncates under coreutils 9.12, filler now uses
  `conv=notrunc,fsync` + `seek=`). Fresh overlay seeded by the verified
  D1 procedure; O-F and all D1 artifacts unchanged.
- ENOSPC on `/dev/vda4` (1 GiB ext4 rw, reserved blocks 0): filler
  (urandom, 4 MiB fsync chunks, volume-capped) failed with
  `No space left on device` after 960,495,616 B committed whole chunks
  (filler 963,641,344 B with partial final chunk); avail fell from
  964,468,736 B to 823,296 B; writer uid 0; kernel journal shows no
  EXT4-fs errors.
- Recovery: freeing only the 16 MiB reserve restored probe
  write+fsync; deleting only the filler restored avail to
  981,237,760 B; pre-existing data manifest byte-identical to S0;
  out-of-scope markers unchanged; failed units 0 after recovery.
  Interrupted-write atomicity and full-disk service guarantees are
  explicitly not claimed.
- Reboot on the same overlay (no credential reinjection) PASS:
  data/probe/markers/accounts/machine-id stable, root rw, PAM,
  EROFS `/usr` ro + dm-verity, usrhash unchanged, failed units 0,
  QMP `guest=true`, QEMU exit 0. Offline `e2fsck -n` rc=0 (no repair).
- Budget: 2/2 planned launches (max 4), 0 OS builds; peak projected
  new data 1,275,891,712 B < 2 GiB. D2-B/D3 not started.

## 24. FS0-D2-B1 — ENOSPC on Btrfs root without compression

**Status: DONE for the D2-B1 measurements; not ACCEPTED.** Only Btrfs
without compression was tested (ext4 not retested, Zstd not in scope).
Evidence: `build/fs0/d2/b1/`.

- Preflight: guest dependencies verified (Btrfs userspace via the
  verified read-only D1 tooling payload, SHA `891b645a...` unchanged;
  not recreated); selftests 23/23 including the guest `filesystem
  usage` parser; executable tmpfs rehearsal 18/18 including parser
  fixtures and genuine ENOSPC/cleanup negatives. Disposable runtime
  overlay is a verified copy of the pristine D1 seeded overlay over
  C1 (`1e09dafd...` unchanged).
- ENOSPC: bounded urandom filler (4 MiB fsync chunks) failed with
  `No space left on device` after 905,969,664 B committed chunks
  (filler 908,328,960 B). At ENOSPC: Data,single Used 948,367,360 B
  of 948,568,064 B (99.98%) — **data-profile exhaustion**;
  Metadata,DUP only 2.75% used, Device unallocated 1,048,576 B,
  GlobalReserve (filesystem df) 5.75 MiB total / 0 used; sysfs
  allocation counters agree. df alone was not used as the space
  metric; raw usage/df/sysfs were captured pre-fill, at ENOSPC and
  post-recovery. The 16 MiB reserve was verified non-sparse and
  exclusively owned (`btrfs du`: total=exclusive=16,777,216 B).
  `fill.elapsed_ms` from boot1 is invalid (missing `now_ns` helper,
  fixed after boot1 without spending a relaunch; duration bounded
  by host wall time in the checkpoint).
- Recovery in order: reserve freed (probe write+sync OK), filler
  deleted, sync → avail 925,306,880 B, Data Used 23,261,184 B;
  pre-existing manifest byte-identical, out-of-scope markers intact,
  failed units 0, no BTRFS kernel errors. No balance/resize/repair;
  CoW/checksums untouched.
- Reboot (same overlay, no credential reinjection) PASS: compression
  still off, data/probe/markers/accounts/machine-id stable, new
  write+sync OK, PAM, EROFS `/usr` ro + dm-verity, usrhash unchanged,
  failed units 0, QMP `guest=true`, QEMU exit 0. Targeted offline
  `btrfs check --readonly` rc=0 (no repair).
- Budget: 2/2 planned launches (max 4; one pre-launch budget STOP
  consumed no launch), 0 OS builds; maximum observed new allocation
  1,004,683,264 B < 2 GiB. Btrfs Zstd/D3 not started.

## 25. FS0-D2-B2 — ENOSPC on Btrfs root with compress=zstd:3

**Status: DONE for the D2-B2 measurements; not ACCEPTED.** Only Btrfs
Zstd was tested (ext4/uncompressed Btrfs not retested). Evidence:
`build/fs0/d2/b2/`.

- Preflight: selftests 24/24 including an executable `now_ns`
  measurement test (D2-B1 defect guard; missing measurements are
  logged `NA`, never 0); tmpfs rehearsal 19/19 with genuine ENOSPC.
  Disposable overlay copies the pristine seeded Zstd runtime over C2
  (`d240f3c3...` unchanged); tooling payload `891b645a...` reused
  read-only and re-verified unchanged.
- ENOSPC: bounded urandom filler (4 MiB fsync chunks, filefrag
  encoded = 0) failed with `No space left on device` after
  914,358,272 B committed (logical filler 917,241,856 B, elapsed
  7,771 ms). At ENOSPC: Data,single Used 948,506,624 B (99.99%),
  Metadata,DUP 2.69%, Device unallocated 1,048,576 B, GlobalReserve
  5.75 MiB total / 0 used (filesystem df) — data-profile exhaustion,
  not metadata. Raw usage/df/sysfs captured pre-fill, at ENOSPC,
  after reserve release and after cleanup.
- Reserve (16 MiB urandom): allocated = exclusive = 16,777,216 B,
  encoded 0, no shared references; freeing it dropped Data Used by
  exactly 16,777,216 B and the probe write+sync succeeded; deleting
  only the filler restored avail to 934,080,512 B. Data manifest
  byte-identical, markers intact, failed units 0, no BTRFS errors.
- Reboot PASS with `compress=zstd:3` still present, data/probe/
  accounts/machine-id stable, PAM, EROFS `/usr` ro + dm-verity, failed 0,
  QMP `guest=true`, QEMU exit 0. Targeted offline `btrfs check --readonly`
  rc=0 (no repair).
- Three-profile summary (D2-A ext4 / D2-B1 Btrfs / D2-B2 Zstd):
  committed filler 960,495,616 / 905,969,664 / 914,358,272 B;
  ENOSPC avail 823,296 / 200,704 / 61,440 B; recovery avail
  981,237,760 / 925,306,880 / 934,080,512 B; offline checks rc=0 in
  all three. Budget: 2/2 planned launches (max 4), 0 OS builds,
  maximum observed new allocation 1,003,921,408 B < 2 GiB (≥ final
  retained volume). D3 not started.

## 26. FS0-D3-A — emergency recovery of ext4 root (SQLite crash)

**Status: DONE for the D3-A measurements; not ACCEPTED.** Only ext4
was tested. Evidence: `build/fs0/d3/a/`.

- Preflight: guest sqlite3 3.54.1 verified in O-F `/usr`; selftests
  32/32 (host mirror determinism, crash-marker stale/missing-token
  negatives, QEMU cmdline identity guard, executable `now_ns`);
  executable rehearsal 12/12 with the real sqlite3 CLI — FIFO session
  S0→S1→open T2 (WAL 6,299,512 B), `kill -9` of the session, then
  first-open recovery to S1 with all logical checksums matching the
  independent host mirror.
- Confirmed states (host mirror computed before launch, guest
  matched byte-for-byte): S0 12000 rows sha `28cc9947...`; S1
  (committed + checkpoint + sync) 12080 rows sha `5c4e5330...`.
  Settings: WAL, synchronous=FULL, wal_autocheckpoint=0,
  cache_size=100.
- T2 evidence: own-transaction visibility `T2VISIBLE:2000`, WAL
  6,299,512 B held open, no COMMIT/ROLLBACK, connection held;
  crash-ready marker with the per-launch token observed on serial.
- Crash: host verified its own QEMU PID by cmdline and sent SIGKILL
  only to it (exit −9, no QMP guest shutdown, no graceful quit).
- Recovery boot (same overlay/OVMF, no credential/reseed, WAL/SHM
  untouched pre-open, no fs repair): integrity_check ok, recovered
  state = S1 exactly (sha `5c4e5330...`), T2 residue 0, new probe
  transaction committed and reopened (S2 sha `41da7cb7...` = mirror),
  corpus/markers intact, machine-id/accounts stable, PAM, EROFS ro +
  dm-verity, failed units 0, boot1 journal has no poweroff record;
  clean shutdown QMP guest=true exit 0. Offline `e2fsck -n` rc=0 and
  `qemu-img check` rc=0 on the crash-experienced overlay (no repair,
  no substitution).
- Budget: 2/2 planned launches (max 4), 0 OS builds; observed peak
  allocation 67,842,048 B < 2 GiB. This SIGKILL experiment does not
  establish physical power-loss durability. D3-B1 not started.

## 27. FS0-D3-B1 — emergency recovery of Btrfs root (SQLite crash)

**Status: DONE for the D3-B1 measurements; not ACCEPTED.** Only Btrfs
without compression was tested. Evidence: `build/fs0/d3/b1/`.

- Preflight: selftests 38/38; executable rehearsal 16/16 with
  factual T2 counts (the D3-A no-op DELETE arm is corrected: DELETE
  id 11001–11100 now removes 99 real rows, disjoint from UPDATE
  id≤6000 and INSERT 30001–32000 arms). Disposable overlay copies
  the pristine seeded Btrfs runtime over C1; tooling payload reused
  read-only (`891b645a...` unchanged).
- Confirmed S1 (host mirror = guest, byte-identical): 12080 rows,
  sha `5c4e5330...`. T2 actuals via `changes()`: UPDATE 5940,
  DELETE 99, INSERT 2000; WAL 6,340,712 B held open, own-transaction
  visibility 2000 rows.
- Crash: per-launch serial marker observed; host SIGKILLed only its
  cmdline-verified QEMU (exit −9, no QMP guest shutdown).
- Recovery (same overlay, no credential/reseed/WAL deletion/repair):
  integrity ok, recovered = S1 exactly, T2 residue 0, T2-deleted
  rows restored (99), probe transaction S2 sha `41da7cb7...` =
  mirror. Btrfs root rw, compression off, machine-id/accounts stable,
  PAM, EROFS ro + dm-verity, failed units 0, boot1 journal without
  poweroff record; clean shutdown QMP guest=true exit 0. Targeted
  offline `btrfs check --readonly` rc=0 and `qemu-img check` rc=0.
- Budget: 2/2 planned launches (max 4), 0 OS builds; observed peak
  allocation 90,161,152 B < 2 GiB. No physical power-loss claim.
  D3-B2 not started.

## 28. FS0-D3-B2 — emergency recovery of Btrfs Zstd root (SQLite crash)

**Status: DONE for the D3-B2 measurements; not ACCEPTED.** Only Btrfs
with `compress=zstd:3` was tested. Evidence: `build/fs0/d3/b2/`.

- Preflight: selftests 38/38; executable rehearsal 16/16 (SQL
  workload and host mirror unchanged from D3-B1). Disposable overlay
  copies the pristine seeded Btrfs-Zstd runtime over C2; C2
  `d240f3c3...` and tooling `891b645a...` unchanged before/after.
- Confirmed S1 (host mirror = guest): 12080 rows, sha
  `5c4e5330...`. T2 actuals via `changes()`: UPDATE 5940, DELETE 99,
  INSERT 2000; WAL 6,340,712 B held open, own-transaction visibility
  2000 rows.
- Crash: per-launch serial marker observed; host SIGKILLed only its
  cmdline-verified QEMU (exit −9, no QMP guest shutdown).
- Recovery (same overlay, no credential/reseed/WAL deletion/repair):
  integrity ok, recovered = S1 exactly, T2 residue 0, T2-deleted
  rows restored (99), probe S2 sha `41da7cb7...` = mirror.
  `compress=zstd:3` present in root mount options on both boots;
  Btrfs root rw, machine-id/accounts stable, PAM, EROFS ro +
  dm-verity, failed units 0, boot1 journal without poweroff record;
  clean shutdown QMP guest=true exit 0. Targeted offline
  `btrfs check --readonly` rc=0 (23,834,624 B used) and
  `qemu-img check` rc=0.
- Three-profile D3 comparison: identical S0/S1/S2 logical checksums
  and equivalent recovery semantics on ext4, Btrfs and Btrfs-Zstd;
  Zstd physical bytes-used is smaller for the same logical content.
  No filesystem selection is made.
- Budget: 2/2 planned launches (max 4), 0 OS builds; observed peak
  allocation 37,584,896 B < 2 GiB. No physical power-loss claim.

## 29. FS0-E — итоговая квалификация файловых систем

**Status: DONE (technical); not ACCEPTED.** Documentation-only: QEMU 0,
OS builds 0, new disks 0, no Git mutations. `docs/OS_ARCHITECTURE.md`
unchanged (actual version v0.2.4, 2026-12-09) — the architectural change
is prepared as a DRAFT only, not applied.

- Sources verified against evidence files (not only DONE statements):
  checkpoints of A/B1/B1-R1/B2-A/B2-B/C1/C2/D1(+R1)/D2/D3, spot-checked
  medians in `stats.tsv`, A `space-timings.tsv`, D2/D3/D1-R1
  `summary-final.json`. Outliers retained (Btrfs DB create 7,894 ms;
  ext4 L1/V1 repeat-3; kernel watchdog notes); no single score computed.
- Deliverables: `docs/fs0-qualification.md`, `docs/fs0-qualification-matrix.tsv`
  (26 dimensions × 3 profiles; functional and engineering-budget statuses
  separated; historical PARTIAL/budget violations preserved, not upgraded),
  `docs/adr/ADR-011-writable-root-filesystem.md` (DRAFT),
  `build/fs0/e/CHECKPOINT.md`.
- Recommendation (draft, pending architect review): Btrfs `compress=zstd:3`
  (single-device, data single, metadata DUP, CRC32C, heuristic compression,
  no compress-force) as default engineering profile −48…−53% FS-used on
  compressible corpora; ext4 (conservative) and uncompressed Btrfs kept as
  alternatives; user chooses root FS at future installation; NOCOW/quotas/
  new subvolume layout not mandated; O-F unchanged; C2 derivative not
  auto-promoted to a product image.
- NOT TESTED on all profiles: metadata ENOSPC, physical power loss,
  cold cache/real SSD, large real Rust project, NOCOW, guest btrfs
  userspace, Secure Boot trust, VirtualBox/physical hardware,
  committed-only-WAL recovery. `systemd-sysusers` first-boot failure
  root cause still open (seeded runtime is a workaround, not a fix).
- REL-001/VM0/U0/D0 not started; OS not declared product-ready.

## 30. REL-001A — publication preparation (docs corrections, arch v0.2.6)

**Status: DONE (preparation); not a release.** QEMU 0, OS builds 0,
no Git mutations (no add/commit/push). Evidence: `build/release/001a/`.

- FS0 documentation corrections applied to living docs
  (`docs/fs0-qualification.md`, `docs/fs0-qualification-matrix.tsv`,
  this test-plan): C1 counts fixed to 74/74 first boot and 72/72
  ordinary boot (C2 stays 75/75 and 73/73); D1-R1 corrected to
  8 launches vs allowed limit 6 (budget exceeded) in addition to the
  tooling overwrite. Historical checkpoint files under `build/fs0/`
  are preserved unchanged; these corrections supersede the affected
  statements. Matrix statuses recounted after corrections: unchanged
  (12 PASS / 5 PASS WITH LIMITATIONS / 9 NOT TESTED per profile);
  historical PARTIAL/BLOCKED/process violations preserved.
- `docs/OS_ARCHITECTURE.md` updated v0.2.4 → **v0.2.6**: v0.2.5
  clarification folded in (user independently chooses the supported
  writable root FS at installation; U0 must not depend solely on
  Btrfs); ADR-011 approved by the architect (Btrfs single-device,
  data single, metadata DUP, CRC32C, `compress=zstd:3`, plain CoW,
  no compress-force; ext4 and uncompressed Btrfs remain selectable
  alternatives). New §23; EROFS/dm-verity `/usr` and ADR-009 unchanged;
  O-F unchanged. Mandatory before U0 acceptance: `systemd-sysusers`
  root cause and real unseeded first-boot qualification. Metadata
  ENOSPC and hardware tests are required before the respective product
  qualification but do not block starting U0.
- Git audit: branch `main`, HEAD `0e2a0f0`, upstream `origin/main`,
  25 tracked files, 3 modified (`.gitignore`, `README.md`,
  `os/image/mkosi.conf`), `git diff --check` clean, `git fsck` clean.
  Exact proposed publication file list, secrets-scan result (no private
  keys/crypt hashes/literal passwords in tracked+proposed set; only
  env-access, prompt-regex, bool-state and synthetic test fixtures;
  `chet-ramey.asc` is a PGP public key), and licensing audit
  (own code MIT OR Apache-2.0; patched Bash 5.3.20 / Readline 8.3.6 are
  GPL-3.0-or-later with patches + PKGBUILDs included in the proposed
  set; no binary images published) are recorded in the REL-001A
  checkpoint. Autonomous tests: `py_compile` OK, `bash -n` OK,
  `test_smoke.py` 70 tests OK, `fs0_d3b2_selftest.py` 38/38 PASS.
- REL-001B (commit/push) not started; no GitHub Release created.

## 31. VM0-A-R1/R2 — sysusers root cause proven and fixed; genuine first boot

**Status: DONE for VM0-A-R2; not a filesystem requalification.**
Evidence: `build/vm0/a-r1/`, `build/vm0/a-r2/`. Historical evidence
(including seeded FS0-D1 runs) is preserved unchanged and is not
retroactively reclassified as genuine first-boot PASS.

- Root cause (PROVEN in isolated fixture with the exact guest
  systemd-sysusers 262.2): a trailing LF in the
  `passwd.hashed-password.root` credential file makes glibc
  `putspent()` fail with EINVAL inside `systemd-sysusers`
  (`Failed to add new user "root" to temporary shadow file:
  Invalid argument`, debug-level only); the atomic account write
  aborts, root stays LOCKED. This was the mechanism behind the
  FS0-D1 attempts 1–3 failures (harness wrote `strip() + "\n"`)
  and VM0-A attempts 1–2. The earlier "ordering race" framing is
  superseded; fixture A (hash+LF) → FAIL, B (fixed writer) → PASS,
  C (no credential) → LOCKED.
- Fix (no guest/systemd/O-F changes): `tests/smoke/vm0_credential.py`
  writer writes exact sha512crypt bytes (no LF/CR/NUL) with format +
  roundtrip validation; `fs0_d1.py:ensure_credentials` uses it and
  validates pre-existing hash files before any QEMU launch.
  Autonomous regression before VM: credential selftest 16/16 PASS,
  fixture A/B/C PASS, `fs0_d1_selftest` 67/67 PASS.
- Genuine unseeded first boot on fresh O-F overlay (new local
  password, user copy only on the owner's Windows disk): sysusers
  exit 0 / Finished, root hash matches provisioning hash (boolean
  offline check), PAM PASS, health PASS, bless "good", EROFS ro +
  dm-verity + usrhash, ext4 root rw, failed units 0; clean shutdown
  QMP guest=true. Harness verdict UNKNOWN only from host-side offline
  journal extraction (`persistent journal directory not found`);
  in-guest journal checks PASS (55 PASS / 0 FAIL) and offline journal
  extraction verified sysusers/bless directly. Ordinary boot on the
  same overlay (no credential): PAM PASS, machine-id stable, new
  boot ID, markers/accounts stable, health PASS, clean shutdown
  (53 PASS / 0 FAIL guest checks). This qualifies unseeded first
  boot for the ext4 O-F baseline in QEMU; unseeded first boot on
  Btrfs remains a separate task.
- Verified stopped private overlay preserved at
  `build/vm0/a-r2/ladentra-vm0-provisioned.qcow2` (backing O-F RAW,
  `qemu-img check` clean) for a future standalone VDI export.
  VDI/VirtualBox not created in R2. QEMU used: 2 planned launches
  (max 3); VirtualBox 0; O-F SHA-256 unchanged.

## 32. U0-0A — genuine unseeded first boot on Btrfs compress=zstd:3 (C2 image)

Evidence: `build/u0/0a/` (CHECKPOINT.md, results.tsv, attempts.tsv,
allocation-timeline.tsv). This section qualifies the Btrfs-zstd profile
left open by §31; historical C2/FS0 runs are not reclassified.

- Source image `build/fs0/c2/o-f-btrfs-c2.qcow2` SHA-256
  `d240f3c3…3b4` verified before and after; backing chain
  C2 -> C1 clean -> O-F RAW intact; fresh disposable overlay + new
  OVMF_VARS for this task only. No seeded runtime: extracted source
  root (sparse, read-only) had empty `/etc`, `/var` with only
  `log/journal`, and no passwd/shadow/group/machine-id. Source ESP
  contained only the counted UKI `ladentra-7.3.7-arch1-1+3.efi`
  (SHA-256 `0a9481f3…f23f1c`) with exactly one `usrhash=` and one
  `rootflags=compress=zstd:3` token; ESP/root partition hashes match
  the FS0-C2 checkpoint.
- Credential: new unique test password generated for this task via the
  fixed writer `tests/smoke/vm0_credential.py` (hash file 106 bytes,
  no LF/CR/NUL, validated before launch; secret values not recorded).
  Autonomous preflight: credential selftest 16/16 PASS,
  `test_smoke.py` 70 tests OK. (`fs0_c2_selftest.py` requires the
  deleted FS0 staging tree in /tmp and was superseded by the direct
  partition-hash/UKI/empty-state preflight above.)
- Boot 1 (genuine first boot, credential injected): 55 PASS / 0 FAIL
  guest checks (harness verdict UNKNOWN only from host-side journal
  extraction against the qcow2 `--image`). systemd-sysusers
  Result=success ExecMainStatus=0; factory 55/55; root provisioned
  and PAM login PASS; Btrfs root rw with `compress=zstd:3` on the
  initial mount (no remount); EROFS `/usr` ro on dm-verity mapper,
  expected usrhash; health PASS (`Reached target Boot Completion
  Check`); persistence markers created; accounts 18/50; machine-id
  `67c8dc88…` committed; failed units 0; clean shutdown QMP
  guest=true, QEMU exit 0 (16.621 s boot).
- Boot 2 (ordinary boot, same overlay/OVMF_VARS, no credential):
  53 PASS / 0 FAIL guest checks. PAM PASS without re-provisioning;
  new boot ID (`489662da…` -> `c0b04130…`, both IDs present in the
  persistent journal); machine-id stable; markers/login.defs/
  accounts/root hash stable; no re-initialisation; `compress=zstd:3`
  preserved; EROFS/dm-verity PASS; failed units 0; clean shutdown
  (15.308 s boot).
- Offline after shutdown (no repair): final ESP from the overlay
  contains only the uncounted UKI — counted `+2-1` gone, proving
  bless; `fsck.fat -n` clean. `btrfs check --readonly` on the
  extracted root partition: rc 0, no errors (13,914,112 bytes used).
  `qemu-img check` on the overlay: no errors. Restored tree verified
  shadow root hash matches the provisioning credential (boolean),
  accounts 18/50, stable machine-id, marker hashes, both journal
  boot IDs. Transient extracts deleted after verification.
- Budget: QEMU 2/3 planned launches used (third not needed; no
  specific failure); VirtualBox 0; OS builds 0; Git mutations 0.
  New WSL allocations peaked at ~0.3 GiB transient extracts during
  preflight/offline checks (limit 2 GiB); retained `build/u0/0a`
  ~20 MB. Source C2/C1-clean/O-F SHA-256 unchanged. Windows C: free
  ~51.8 GB throughout (thresholds intact). This qualifies genuine
  unseeded first boot on the Btrfs-zstd (C2) profile in QEMU; the
  plain-Btrfs profile remains unqualified for unseeded first boot,
  and no U0 implementation was started.

## 33. U0-0B — genuine unseeded first boot on plain Btrfs (no compression)

Evidence: `build/u0/0b/` (CHECKPOINT.md, results.tsv, attempts.tsv,
allocation-timeline.tsv, `journal_extractor.py`). Same procedure as
U0-0A (§32) on the C1 clean image; historical FS0-C1 runs (which used
the pre-fix credential path) are not reclassified.

- Source `build/fs0/c1/o-f-btrfs-clean.qcow2` SHA-256
  `1e09dafd…dfed8` verified before/after; chain C1clean -> O-F RAW
  intact; fresh overlay + new OVMF_VARS. Source root extracted
  read-only: empty `/etc`, `/var` only `log/journal`, no
  passwd/shadow/group/machine-id (root partition SHA-256
  `79d714d7…cfe` == FS0-C1). Source ESP (SHA-256 `8c25db0e…e931` ==
  FS0-C1): only counted UKI `ladentra-7.3.7-arch1-1+3.efi`
  (SHA-256 `720faa84…e664`, the original O-F UKI) with exactly one
  `usrhash=` and **zero** compress/rootflags tokens — compression
  off by construction.
- U0-0A analyzer fix, validated **before any VM launch** on the
  stopped U0-0A overlay: `build/u0/0b/journal_extractor.py`
  (harness `LADENTRA_SMOKE_JOURNAL_EXTRACTOR` hook) converts the
  overlay logical view to sparse raw (backing chain respected),
  reads GPT geometry with `sfdisk -d` on the RAW file (not on the
  qcow2 — the U0-0A failure), sparse-extracts the root partition,
  `btrfs restore` via unshare, then `journalctl --boot=<latest>`.
  On U0-0A evidence: rc 0, both boots listed, latest selected.
- Credential: new unique test password via the fixed writer
  (106 bytes, no LF/CR/NUL, validated pre-launch; not recorded).
  Selftests: credential 16/16 PASS, `test_smoke.py` 70 OK.
- Boot 1 (genuine, credential): harness verdict **PASS rc=0,
  65 PASS / 0 FAIL including journal.***. sysusers success/Finished;
  factory PASS; root provisioned, PAM PASS; Btrfs root rw with
  `rw,nodev,relatime,discard=async,space_cache=v2,subvolid=5,subvol=/`
  — **no compress token on the initial mount**; EROFS ro + dm-verity
  + expected usrhash; journal: health PASS, Boot Completion,
  `Marked boot as 'good' (Boot attempt counter is at 1.)`; markers
  created+synced; accounts 18/50; machine-id `dd2dc9eb…`; failed
  units 0; QMP guest=true, exit 0 (boot 23.897 s under host load).
- Boot 2 (ordinary, same overlay/OVMF, no credential): verdict
  **PASS rc=0, 62 PASS / 0 FAIL including journal.***. PAM PASS
  without re-provisioning; new boot ID (`b5339710…` -> `d80f92f6…`,
  both in journal-list-boots); machine-id stable; markers/accounts/
  root hash stable; no re-init; compression still absent; EROFS/
  dm-verity PASS; failed 0; clean shutdown (boot 14.744 s).
- Offline (no repair): final ESP only uncounted UKI (bless);
  `btrfs check --readonly` rc 0 no errors (13,598,720 bytes used);
  `qemu-img check` clean; restored tree: shadow matches credential
  (boolean), accounts 18/50, stable machine-id, marker/login.defs
  hashes, both boot IDs in journal files.
- Budget: QEMU 2/3 (one VM at a time; third not needed and not
  spent on the analyzer); VirtualBox/builds/Git mutations 0; peak
  transient allocations ~0.2 GiB (limit 2 GiB); Windows C free
  ~51.8 GB throughout. C1-clean/C2/O-F SHA-256 unchanged. With
  §31 (ext4) and §32 (Btrfs zstd), genuine unseeded first boot is
  now qualified on all three ADR-011 root profiles in QEMU.
  Power-loss/cold-cache/hardware qualification remains open per
  FS0 §8; no U0 implementation was started.
