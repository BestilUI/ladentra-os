# Updates, Rollback and Recovery Architecture

This document records the approved architectural requirements for updating Ladentra OS, confirming a successful boot, rolling back a system image, and recovering a system. It does not define the implementation, update artifact format, boot-counting mechanism, or recovery environment.

## Image-Based Updates

Approved requirements:

- Updates are applied at the level of a complete system image.
- Preparing a new image does not modify the active system image.
- Integrity and authenticity of an update are verified before activation.
- The last confirmed working image is retained.
- A new system image is activated on reboot.
- Interruption of update preparation, including power loss, must not damage the confirmed image.

## Boot Lifecycle

The system image has the following logical states:

- **Confirmed** — an image confirmed as working.
- **Prepared** — an image that has been prepared and verified.
- **Pending** — an image awaiting confirmation of a successful boot.
- **Failed** — an image that did not pass boot verification.

Approved requirements:

- An unconfirmed image has a limited number of boot attempts.
- A new version is confirmed only after it passes the applicable boot-health profile.

The number of boot attempts is not fixed by this document.

## Boot-Health Profiles

### Base profile

The base profile for the first console version of the operating system requires:

- `multi-user.target` has been reached.
- A getty is available.
- System journaling is working.
- `/var` is writable.
- Required local system services are running.

The absence of network or internet access is not a reason to refuse boot confirmation for the base system.

### Future graphical profile

A future graphical profile additionally requires:

- A working Wayland session.
- Confirmed output of graphical frames.

Graphical requirements do not apply to the console version of the operating system.

## Rollback

Approved requirements:

- Automatic rollback is provided when the boot attempts of an unconfirmed image are exhausted.
- Rollback is possible only when persistent state is compatible.
- Rolling back the system image does not mean rolling back user data.
- If a safe rollback is not possible, the system must enter the recovery environment.
- Automatically destroying or resetting user data to restore boot is not permitted.

## Recovery

An independent recovery environment is required for:

- diagnosing boot failures;
- viewing logs;
- checking system images;
- restoring an available working version;
- safe access to persistent data.

The concrete implementation of the recovery environment is not yet defined.

## Open Questions

The following points are not decided:

- A/B partitions or versioned storage.
- Update artifact format.
- Mechanism for authenticity verification and key management.
- Application of dm-verity.
- Concrete implementation of boot counting and bless-boot.
- Number of boot attempts and timeouts.
- Migration of persistent state.
- Physical placement of the recovery environment.

## Current Implementation Status

| Area | Status |
|---|---|
| Image-based update mechanism | Not implemented |
| Boot lifecycle states | Requirements defined; no implementation |
| Boot-health checks | Not implemented |
| Automatic rollback | Not implemented |
| Recovery environment | Not implemented |
| Update artifact format and signing | Not decided |

No update, rollback, or recovery mechanism described here is implemented. The repository currently contains documentation and placeholder directories only.

## Related Documentation

- [Project overview](../README.md)
- [Base system architecture](architecture.md)
- [Storage and system image architecture](storage.md)
- [Licensing policy](licensing.md)
