# Locally patched bash and readline packages

These package definitions produce the local packages used by the Ladentra
image:

- `bash-5.3.20-3`
- `readline-8.3.6-3`

The packages fix the interactive-shell shutdown race: a terminating signal can
be consumed by bash while it is not inside readline, after which readline blocks
in `pselect6()` with no pending signal.

## R6C fix

1. `ladentra-sighup.patch` (bash): `termsig_sighandler()` sets the private
   `_rl_pending_eof` flag.  The flag is `volatile sig_atomic_t`; the public
   `rl_pending_input` type remains `int`.
2. `ladentra-eof.patch` (readline):
   - `rl_getc()` and `readline()` honor `_rl_pending_eof`;
   - `rl_getc()` still honors the public `rl_pending_input == EOF` request;
   - readline blocks the signals it handles for the short check/entry window
     before `pselect(2)`.  `pselect(2)` atomically installs the application's
     original signal mask;
   - all exit paths restore the mask, including the `READLINE_CALLBACKS`
     `goto postproc_signal` path (the R6A defect).

Readline is built first.  The build script extracts that exact package into a
staging directory and builds bash against its `readline.h`, `libreadline`, and
an explicit staged `libreadline.so.8.3` path.  This is required because R6C adds
the internal `_rl_pending_eof` symbol that the system readline does not have.

## Build

```
tools/build-shutdown-fix-packages.sh
```

The script writes unsigned packages to `build/packages-r6c/`, which is the
directory referenced by `os/image/mkosi.conf`.  It uses
`makepkg --nodeps --nocheck` because the host already provides the Arch build
toolchain.  It does not use `--skippgpcheck`.

Upstream source signatures are verified with Chet Ramey's public key
`7C0135FB088AAF6C66C650B9BB5869F064EA74AB`, imported from
`keys/chet-ramey.asc`.  The package `b2sums` protect all sources, including the
Ladentra patches.  `os/image/mkosi.prepare` requires the R6C provenance markers,
so an R6/R6A package cannot satisfy the check.

R6 and R6A use `pkgrel=2`; R6C uses `pkgrel=3` and lives in a separate package
directory to avoid cache mixing.

## Provenance and licensing

The `PKGBUILD` files and their auxiliary files are derived from the Arch Linux
packaging repositories:

- bash: commit `45f3f3f99f3211563f70fe8018429c90caaf9e03`
- readline: commit `049f7ab6d370ac4b09bd26ebb065d443fb6ca818`

Those files are distributed under the 0BSD license; see `LICENSE-0BSD`.
The Ladentra patches (`ladentra-sighup.patch`, `ladentra-eof.patch`) are
original work under `MIT OR Apache-2.0`.  `keys/chet-ramey.asc` is the public
key published by the upstream maintainer; it contains no private key material.
