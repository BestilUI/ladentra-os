# Base System Architecture

This document records the approved base-system architecture for Ladentra OS. It covers the kernel, user space, package source, system management, and development environment.

The decisions below are approved. Details that have not been decided are listed as open questions rather than assumed.

## Kernel and Boot

Approved decisions:

- The operating system uses the Linux kernel.
- The initial target architecture is x86_64.
- UEFI is the initial boot platform.
- Ladentra does not develop its own kernel.

## User Space

Approved decisions:

- Rust is the primary language for Ladentra's own system components.
- glibc is the primary system C library.
- musl is used for selected statically compiled recovery utilities.
- Existing system components are not rewritten in Rust without a justified need.

## Package Source

Approved decisions:

- Arch Linux is used as a package source at build time.
- Ladentra is not a fork of Arch Linux.
- Using Arch Linux packages does not require pacman to be present in the target system.

The policy for managing user applications in the target system has not been approved. It is listed under open questions below.

## System Management

Approved decisions:

- systemd is PID 1 and manages system services.
- systemd-boot is the bootloader.
- mkosi is the tool used to build system images.
- Current stable components are used.
- Component versions and build inputs are pinned for a specific build to support reproducibility.

## Development Environment

Approved decisions:

- Development is native on Linux.
- CachyOS is the current development host.
- QEMU/KVM is the primary environment for initial testing of Ladentra.
- A long-term goal is to develop and build Ladentra directly on Ladentra.

## Long-Term Goals

- Self-hosting: Ladentra can eventually be developed and built on Ladentra itself.

Long-term goals describe intended direction. They are not implemented capabilities.

## Open Technical Questions

The following points are not decided:

1. User application management in the target system, including the role, if any, of a package manager.
2. The concrete mechanism for recording and pinning component versions and build inputs for reproducible builds.
3. Filesystem layout and partitioning. This is deferred to a separate design task.
4. Details of the update and rollback mechanism. This is deferred to a separate design task.
5. Design of the recovery environment. This is deferred to a separate design task.
6. Design of the graphical desktop environment. This is deferred to a separate design task.
7. Hardware support scope beyond the initial x86_64/UEFI target.

## Current Implementation Status

| Area | Status |
|---|---|
| Repository structure | Initialized with placeholder directories |
| Documentation | README, licensing policy, and this architecture document |
| Kernel integration | Not implemented |
| UEFI boot and systemd-boot integration | Not implemented |
| User space assembly | Not implemented |
| mkosi image build | Not implemented |
| Rust system components | None |
| QEMU/KVM test configuration | Not present in the repository |
| Bootable image | None |

No bootable image or usable system exists. This document describes the intended architecture, not implemented capabilities.

## Related Documentation

- [Project overview](../README.md)
- [Licensing policy](licensing.md)
