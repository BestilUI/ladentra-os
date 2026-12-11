# Ladentra-DEV — engineering VM (public-safe)

Status: created and qualified for automated serial control in PERF0-A
(`build/perf0/a/CHECKPOINT.md`). No passwords, hashes, or private
machine data are recorded here.

## Separation of machines

| | Ladentra-VM0 | Ladentra-DEV |
|---|---|---|
| Purpose | Personal VM of the user | Engineering VM for automated tests |
| Disk | own VDI (provisioned in VM0-A-R2) | own VDI (provisioned in PERF0-A) |
| machine-id / passwords / data | independent | independent |
| Control | interactive GUI by the user | headless, automated via serial pipe |

One writable VDI must never be attached to two machines.

## Serial automation (DEV)

VirtualBox UART1 is configured as a named-pipe server:

```text
VBoxManage modifyvm Ladentra-DEV --uart1 0x3f8 4
VBoxManage modifyvm Ladentra-DEV --uart-mode1 server \\.\pipe\Ladentra-DEV-serial
```

Note the grammar: the mode word is `server`, followed directly by the
pipe path (there is no literal `pipe` token). A small PowerShell relay
(`pipe_relay.ps1` next to the VM) bridges the Windows named pipe to its
stdin/stdout (`CopyToAsync` both directions); WSL-side automation
spawns that relay and speaks to the guest serial console (login,
commands, unique marker echo, clean poweroff). The DEV password is
read from a local private file by the driver and is never passed via
command-line arguments, logs, or git.

## Future update scheme (documented, not implemented in PERF0)

1. One repository and one versioned system artifact (signed image
   manifest with hashes/version identifier, per ADR-009).
2. The update is installed and verified **first on Ladentra-DEV**
   (automated: boot, health checks, smoke tests, rollback check).
3. Only a DEV-verified artifact is offered to Ladentra-VM0, and only
   with the user's consent; VM0 keeps its own writable state,
   credentials, and user data independent from DEV.
4. OS rollback never silently rolls back user data; state migrations
   follow explicit compatibility rules (ADR-009 invariants 3 and 6).

U0 (the update mechanism) is not implemented yet; this section only
fixes the intended rollout order.
