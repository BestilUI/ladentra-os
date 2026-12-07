# Desktop Architecture

This document records the concept for the Ladentra graphical environment. It describes a direction and working names for architectural components. Detailed contracts are not approved, and no desktop component is implemented.

## Graphics Stack

Approved direction:

- Wayland is the primary graphics protocol.
- Rust is the primary language for Ladentra's own components.
- Existing graphics libraries are used where justified.

Candidates and open choices:

- Smithay is the leading candidate for the compositor implementation. The final choice depends on prototyping.
- Mesa and libinput are candidates for the graphics stack and input handling.
- A specific 2D renderer has not been selected.

| Area | Status |
|---|---|
| Graphics protocol | Wayland (primary) |
| Language for own components | Rust (primary) |
| Compositor library | Smithay (candidate; final choice depends on prototyping) |
| Graphics stack | Mesa (candidate) |
| Input handling | libinput (candidate) |
| 2D renderer | Not selected |

## Architectural Components

The following are conceptual directions. Their names are working names, and detailed contracts are not approved.

This document does not decide that these directions must be six separate processes or system services.

### Context Engine

- A workspace as a persisted context of activity.
- Related applications, documents, window placement, and supported state.
- Creating, switching, saving, and restoring contexts.
- Universal state preservation for arbitrary processes is not promised.

### Surface Engine

- Window management and placement.
- Focus, resizing, and window groups.
- Free, tiled, and hybrid layouts.

### State Engine

- History of supported changes.
- Selective state restoration.
- Safe undo of changes.
- Universal rollback of all files and processes is not promised.

### Action Engine

- A typed catalog of application actions.
- Discovery of available actions and automation.
- Validation of arguments and required permissions.

### Permission Engine

- Access policy for applications to resources and context data.
- Actual enforcement of permissions, not only display of settings in a UI.
- Access auditing.
- Use of existing Linux isolation mechanisms and portals.
- Switching context is not, by itself, isolation.

### Native Framework

- Shared user interface components.
- A unified visual system.
- An SDK for Ladentra's own applications.
- Use of existing rendering and text-processing libraries.

## Application Compatibility

- Third-party Linux applications are not required to use the Ladentra Native Framework.
- Standard Wayland, XDG, D-Bus, and desktop portal interfaces are to be provided.
- Running Qt and GTK applications is a goal that requires verification.
- Restoration of unsaved data from third-party applications is not guaranteed.
- Universal Windows compatibility is not promised.
- XWayland support remains an open question.

## Development Sequence

The graphical environment is to be developed independently of a full system image rebuild.

First graphical prototype:

- A nested Wayland compositor on a Linux host.
- Two real Wayland clients.
- Focus, moving, and resizing windows.
- Confirmed frame output.

Next functional prototype:

- Two named contexts.
- Separate window placement.
- Saving and restoring context descriptions.
- Restoring supported state.

Integration of the graphical environment into the Ladentra system image is performed later.

## Open Questions

The following points are not decided:

- Final choice of compositor library.
- Choice of 2D renderer.
- Concrete APIs and IPC.
- Context storage model.
- Implementation of window layouts.
- Permission enforcement mechanisms.
- XWayland support.
- Process and system service boundaries.

## Current Implementation Status

| Area | Status |
|---|---|
| Wayland compositor | Not implemented |
| Desktop shell | Not implemented |
| Native framework and SDK | Not implemented |
| Context Engine | Concept only |
| Surface Engine | Concept only |
| State Engine | Concept only |
| Action Engine | Concept only |
| Permission Engine | Concept only |
| Application compatibility | Not implemented |
| Prototypes | None |

No graphical component is implemented. The `desktop/compositor`, `desktop/shell`, and `desktop/framework` directories in the repository are placeholders.

## Related Documentation

- [Project overview](../README.md)
- [Base system architecture](architecture.md)
- [Updates, rollback and recovery architecture](updates.md)
- [Licensing policy](licensing.md)
