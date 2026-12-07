# Licensing

Ladentra OS is dual-licensed under the MIT License OR the Apache License,
Version 2.0. The corresponding SPDX expression is:

```
MIT OR Apache-2.0
```

You may choose either license, at your option. Both license texts are
provided in the repository root:

- `LICENSE-MIT`
- `LICENSE-APACHE`

## Scope

This policy applies to original code owned by the Ladentra project unless a
file or component explicitly states otherwise.

Third-party components included in or used by Ladentra OS remain under their
original licenses. The project's dual licensing does not change those terms.
In particular, the Linux kernel and other GPL/LGPL-licensed components are not
relicensed by Ladentra.

When distributing system images, all license obligations of the included
components must be fulfilled, including applicable notice, source-code, and
redistribution requirements.

## Conventions for project code

- Rust crates should declare `license = "MIT OR Apache-2.0"` in `Cargo.toml`.
- Original source files should carry the identifier
  `SPDX-License-Identifier: MIT OR Apache-2.0`.

## Third-party license compliance

Mechanisms for tracking third-party licenses, producing an SBOM, and providing
the corresponding source code must be implemented separately before Ladentra
OS images are distributed publicly.
