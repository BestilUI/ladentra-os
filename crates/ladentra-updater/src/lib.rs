//! Ladentra OS atomic A/B updater library (manifest v1).
//!
//! Trust boundary: the trusted keyring and local policy live in the
//! installed system state directory (`Paths::keyring_dir`), never in a
//! bundle. Bundles are untrusted input verified with
//! `ladentra-update-verifier` before any write. There is no Secure Boot
//! in the current stand image, so this software provides integrity and
//! anti-replay against corrupted/forged *bundles*, not against a local
//! root attacker who can rewrite the keyring, state, or bootloader.

pub mod gpt;
pub mod ops;
pub mod paths;
pub mod state;
pub mod system;
pub mod uki;
