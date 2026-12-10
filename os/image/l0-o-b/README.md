# L0 O-B build profile

Experimental L0 profile: pure GPT with separate EROFS `/usr` A, writable
ext4 root, ESP and UKI. No dm-verity, usrhash or boot counting yet.

- Output: `build/l0/o-b/`
- ESP: 1024 MiB, VFAT, `/boot`
- `/usr` A: 1280 MiB, EROFS, `/usr`, read-only
- root: 1024 MiB, ext4, `/`
- reserve: unallocated tail for O-C hash partition/U0

`/etc` and `/var` are copied from the build rootfs in this intermediate
profile. This is a documented O-B limitation; O-B does not prove empty-state
initialization. A private local root-password provision is used only for the
authorized smoke login; no plaintext password is stored in the repository or
the image (mkosi writes a hashed credential).
