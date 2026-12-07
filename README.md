# Ladentra OS

Ladentra OS is an independent Linux-based operating system under development. It is intended to be a complete system with its own image build, boot, update, recovery, installer, and desktop components.

## Project Status

Ladentra OS is at an early stage of development. The monorepo structure has been prepared, licensing has been defined, the initial architecture documentation has been written, and development rules are recorded in `AGENTS.md`. Implementation of the system components has not started: there is no bootable image yet, and no installer, desktop environment, or other usable system components. Features described below are planned unless explicitly marked as implemented.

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

Specific architectural decisions are not final. Details will be documented as they are decided and implemented.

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

The `os/`, `desktop/`, `crates/`, `apps/`, `tools/`, and `tests/` directories are placeholders and contain no implementation; empty leaf directories hold a `.gitkeep` file to preserve them in Git. `docs/` contains project documentation.

## Documentation

- [Base system architecture](docs/architecture.md)
- [Storage and system image architecture](docs/storage.md)
- [Updates, rollback and recovery architecture](docs/updates.md)
- [Desktop architecture](docs/desktop.md)
- [Licensing policy](docs/licensing.md)
- [Development rules](AGENTS.md)

## Development Status

| Area | Status |
|---|---|
| Repository structure | Initialized |
| Licensing | Dual licensing established (MIT OR Apache-2.0) |
| Documentation | Initial architecture documents, licensing policy, and README |
| Development rules | Established in AGENTS.md |
| System image build | Not implemented |
| Boot | Not implemented |
| Updates and rollback | Not implemented |
| Recovery | Not implemented |
| Installer | Not implemented |
| Desktop environment | Not implemented |
| Rust crates | None |
| Applications and tools | None |
| Automated tests | None |
| Build instructions | Not available yet |

Only repository scaffolding, licensing, documentation, and development rules are in place. Implementation of the system components has not started. There is no bootable image and no usable operating system.

## Licensing

Ladentra OS is dual-licensed under the [MIT License](LICENSE-MIT) or the [Apache License, Version 2.0](LICENSE-APACHE), at your option. The SPDX expression is `MIT OR Apache-2.0`.

Third-party components retain their original licenses. See the [licensing policy](docs/licensing.md) for scope and compliance details.
