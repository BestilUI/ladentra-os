# Ladentra OS

Ladentra OS is an independent Linux-based operating system under development. It is intended to be a complete system with its own image build, boot, update, recovery, installer, and desktop components.

## Project Status

Ladentra OS is at an early engineering stage. The L0 foundation is closed: an experimental QEMU/UEFI image (`O-F`, ext4 writable root, read-only EROFS `/usr` with dm-verity) boots, logs in, and shuts down cleanly. FS0 (comparison of writable root filesystems: ext4, Btrfs, Btrfs `compress=zstd:3`) is closed with documented limitations; ADR-011 defines supported root profiles for future stages and is recorded in architecture v0.2.6. There is still no installer, no desktop environment, and no product-ready system: U0 (updates), the installer, and D0 (desktop) are not implemented. Features described below are planned unless explicitly marked as implemented. Binary OS images are not published from this repository; the publication plan covers source code, configurations, patches, tests, and documentation.

## Goals

The project aims to:

- Build on the Linux kernel.
- Use Rust as the primary language for Ladentra's own system components.
- Use Arch Linux as a package source during image builds.
- Use glibc as the primary C library, with musl for selected static recovery utilities.
- Use systemd for system and service management and systemd-boot for booting.
- Build system images with mkosi.
- Provide image-based atomic updates with rollback.
- Keep system components immutable while preserving persistent user data.
- Provide a Wayland-based desktop.
- Develop a context-oriented working environment.
- Produce reproducible builds.
- Eventually support developing and building Ladentra on Ladentra itself.

These are goals, not claims about the current implementation.

## Non-Goals

- Ladentra OS is not a fork of Arch Linux. Arch Linux is used as a source of packages during image builds.
- It does not aim to run all Windows applications.
- It does not aim to support all available hardware.
- It does not promise release dates or a fixed release schedule.

## Architecture Overview

The current project direction is:

- Kernel: Linux kernel.
- User space: a glibc-based system assembled from Arch Linux packages at build time; musl is reserved for selected static recovery utilities.
- Init and services: systemd.
- Boot: systemd-boot.
- Image building: mkosi.
- Updates: image-based atomic updates and rollback, with immutable system components and persistent user data.
- Desktop: a Wayland-based compositor, shell, and framework, including a context-oriented working environment.
- Builds: reproducible builds are a target.
- Self-hosting: developing and building Ladentra on Ladentra is a long-term goal.

Supported writable root profiles (ADR-011, `docs/OS_ARCHITECTURE.md` §23): Btrfs single-device with `compress=zstd:3` is the recommended engineering default; Btrfs without compression and ext4 remain selectable alternatives. At future installation the user chooses the supported root filesystem; upgrades preserve the chosen profile. The protected EROFS `/usr` with dm-verity is independent of the root filesystem choice. This is an engineering recommendation from QEMU experiments, not a final product qualification: physical power-loss, cold-cache/real-SSD, metadata-ENOSPC, Secure Boot trust, and hardware qualification are still open. See `docs/fs0-qualification.md` for measurements and exact guarantee boundaries.

## Repository Structure

```
.
├── os/
│   ├── image/
│   ├── boot/
│   ├── updates/
│   ├── recovery/
│   └── installer/
├── desktop/
│   ├── compositor/
│   ├── shell/
│   └── framework/
├── crates/
├── apps/
├── tools/
├── tests/
├── docs/
│   ├── architecture.md
│   ├── desktop.md
│   ├── licensing.md
│   ├── storage.md
│   └── updates.md
├── .gitignore
├── AGENTS.md
├── LICENSE-APACHE
├── LICENSE-MIT
└── README.md
```

| Path | Purpose |
|---|---|
| `os/image` | System image build definitions and image-related assets |
| `os/boot` | Boot configuration and integration with systemd-boot |
| `os/updates` | Atomic update, rollback, and related system logic |
| `os/recovery` | Recovery environment and static recovery utilities |
| `os/installer` | Installer for Ladentra systems |
| `desktop/compositor` | Wayland compositor |
| `desktop/shell` | Desktop shell |
| `desktop/framework` | Shared framework for desktop components |
| `crates` | Rust crates and libraries used by the project |
| `apps` | User-facing applications |
| `tools` | Development, build, and maintenance tooling |
| `tests` | Unit, integration, and system tests |
| `docs` | Project documentation, including architecture, storage, updates, desktop, and licensing documents |

The `desktop/`, `crates/`, and `apps/` directories are placeholders with no implementation yet. `os/image/` contains the L0 experimental image build definitions (`l0-o-b/` … `l0-o-f/`), locally patched Bash/Readline package definitions (`os/image/packages/`), plus empty placeholder leaves elsewhere. `tests/` contains host-side smoke/unit harnesses (`tests/smoke/`, `tests/bash-readline/`) that run without a VM or OS rebuild. `docs/` contains project documentation.

## Documentation

- [Architectural registry (current version)](docs/OS_ARCHITECTURE.md)
- [FS0 qualification summary and matrix](docs/fs0-qualification.md), [matrix (TSV)](docs/fs0-qualification-matrix.tsv)
- [FS0 test plan and stage results](docs/fs0-test-plan.md)
- [Base system architecture](docs/architecture.md)
- [Storage and system image architecture](docs/storage.md)
- [Updates, rollback and recovery architecture](docs/updates.md)
- [Desktop architecture](docs/desktop.md)
- [Testing and smoke test](docs/testing.md)
- [L0 first-boot criteria](docs/L0_FIRST_BOOT.md)
- [L0 experimental disk layout](docs/l0-disk-layout.md)
- [L0 remaining work plan](docs/l0-plan.md)
- [Bash/Readline maintenance](docs/bash-readline.md)
- [Licensing policy](docs/licensing.md)
- [Development rules](AGENTS.md)

## Development Status

| Area | Status |
|---|---|
| Repository structure | Initialized |
| Licensing | Dual licensing established (MIT OR Apache-2.0) |
| Documentation | Architectural registry (v0.2.6), L0 and FS0 evidence, licensing policy |
| Development rules | Established in AGENTS.md |
| System image build | Experimental L0 image (O-F) built and qualified in QEMU; product base pending (ADR-002) |
| Boot | L0 stand boots under QEMU/UEFI (systemd-boot, UKI, EROFS `/usr` + dm-verity); Secure Boot trust not qualified |
| Updates and rollback | ADR-009 model approved; U0 not implemented |
| Recovery | L0-era recovery basics only; product recovery not implemented |
| Installer | Not implemented (future user choice of root FS per ADR-011) |
| Desktop environment | Not implemented (D0/D1 planned) |
| Rust crates | None yet |
| Applications and tools | Build/smoke tooling in `tools/` and `tests/smoke/` |
| Automated tests | Host unit/smoke harnesses without VM (no CI yet) |
| Build instructions | Image build definitions under `os/image/`; full product build not available yet |

In place today: repository, licensing, documentation, L0 experimental bootable image definitions, FS0 filesystem qualification evidence, patched Bash/Readline package definitions, and host test harnesses. Still missing: installer, U0 updates, desktop, and any product-ready system image.

## Licensing

Ladentra OS is dual-licensed under the [MIT License](LICENSE-MIT) or the [Apache License, Version 2.0](LICENSE-APACHE), at your option. The SPDX expression is `MIT OR Apache-2.0`.

Third-party components retain their original licenses. See the [licensing policy](docs/licensing.md) for scope and compliance details.
