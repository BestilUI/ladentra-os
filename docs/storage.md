# Storage and System Image Architecture

This document defines the logical storage architecture of Ladentra OS. It describes the roles of the system image and of persistent and runtime state. It does not define physical disk layout, filesystems, encryption, or update and rollback mechanisms.

## System Image

Approved decisions:

- System components are delivered as one coherent system image.
- `/usr` is immutable and read-only during normal operation.
- System components are updated at the image level, not as individual packages.
- The system image is logically separated from persistent state.

## Persistent State

Approved decisions:

- `/etc` holds persistent, writable system configuration.
- `/var` holds persistent, writable state of system services and applications.
- `/home` holds persistent user data.
- Updating the system image must not destroy persistent state.
- Rolling back the system image does not imply an automatic rollback of user data.

## Runtime State

Approved decisions:

- `/run` is intended for temporary state of the current boot.
- Temporary state is not to be treated as persistent storage.

## State Initialization

Approved decisions:

- The system must support first boot with empty persistent state.
- Required directories, configurations, and initial data are created in a controlled way.
- Initialization must not overwrite existing user data.

## State Compatibility

Approved decisions:

- Persistent state may depend on the version of the system image.
- Compatibility of configurations and data formats must be checked separately.
- Rolling back an image does not guarantee compatibility with state that was modified by a newer version.
- Specific compatibility-check and migration mechanisms will be developed later.

## Logical and Physical Separation

This document defines logical roles only. It does not decide:

- whether system images use A/B partitions or versioned storage;
- the physical disk layout;
- which filesystems are used;
- whether dm-verity is applied;
- where the EFI System Partition is placed;
- how user and vendor `/etc` configuration are merged;
- whether and how user data is encrypted;
- how persistent state is migrated.

These points remain open questions. See below.

## Open Questions

The following are not decided:

1. A/B partitions or versioned storage for system images.
2. Physical disk layout.
3. Filesystem selection.
4. Application of dm-verity.
5. Placement of the EFI System Partition.
6. Mechanism for merging user and vendor `/etc` configuration.
7. Encryption of user data.
8. Specific mechanisms for migrating persistent state.

## Current Implementation Status

| Area | Status |
|---|---|
| System image build | Not implemented |
| Immutable, read-only `/usr` | Not implemented |
| Separation of image and persistent state | Logical policy only |
| Runtime state handling | Policy defined; no custom mechanism implemented |
| First-boot state initialization | Not implemented |
| State compatibility checks | Not implemented |
| State migration | Not implemented |
| Physical layout, filesystems, encryption | Not decided |

No storage mechanism described here is implemented. The repository currently contains documentation and placeholder directories only.

## Related Documentation

- [Project overview](../README.md)
- [Base system architecture](architecture.md)
- [Licensing policy](licensing.md)
