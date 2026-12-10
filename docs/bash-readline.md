# Bash/Readline R6C maintenance note

R6C bash/readline are a **narrow engineering exception** for the boot stand,
not the beginning of a distribution with its own package set.

## Pairing

- bash `5.3.20-3` references readline's new internal symbol
  `_rl_pending_eof`.
- readline `8.3.6-3` exports that symbol and contains the callback mask fix.
- A patched bash with stock readline (or a mismatched package pair) must not be
  installed.

Current checks:

- packages carry `r6c-bash-sighup` / `r6c-readline-eof` markers;
- `os/image/mkosi.prepare` requires both markers;
- the smoke runtime checks both `_rl_pending_eof` in the library and bash.

## Recommended hardening

1. Add an explicit runtime dependency/constraint (`readline=8.3.6-3` or a
   `ladentra-readline-r6c` provide) and a matching bash constraint.
2. In `mkosi.prepare`, additionally verify the symbol:
   `grep -a _rl_pending_eof $BUILDROOT/usr/lib/libreadline.so.8.3` and the
   bash reference. This catches a file-level mix even if package metadata is
   wrong.
3. Add a negative build test: patched bash + stock readline must fail image
   preparation.
4. Upgrade order: build/test readline first, then bash against its staged
   header/library; validate the pair with `tests/bash-readline/run.sh`; only
   then build the image.
5. When upstream bash/readline includes equivalent behavior, drop these local
   patches, remove `_rl_pending_eof` coupling, and re-run the full smoke and
   shutdown matrices. Do not keep the local exception after upstream adoption
   without evidence.

## Licence obligations

Bash and Readline are `GPL-3.0-or-later`; the Ladentra patches are derivative
works of those programs. Distributing an image that contains them requires the
GPLv3 source-offer, licence text/notice and no-additional-restrictions
obligations, including the corresponding upstream source and the patches.
The `MIT OR Apache-2.0` declaration for the original patch files does not
relicense Bash, Readline or the combined binaries; it applies only to
Ladentra's original patch/configuration material. `LICENSE-0BSD` covers the
Arch-derived packaging files, not upstream Bash/Readline. Perform the full
source/licence/SBOM audit before any public image publication.

Do not rebuild or change the accepted R6C packages in LAD-002O-A or without
explicit permission.
