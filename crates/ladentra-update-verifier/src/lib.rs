//! Read-only verifier for Ladentra OS atomic update bundles (manifest v1).
//!
//! Contract: `docs/u0-manifest-v1.md`. The verifier never writes to the
//! bundle and exposes no device-write interfaces. `VerifiedBundle` values
//! can only be produced by [`verify_bundle`]; their component file
//! descriptors stay open so a later installer reads the very inodes that
//! were hashed. That protects against path substitution, but NOT against
//! a writer modifying the same inode afterwards — installers must
//! re-verify the bytes they actually write (see specification §9).

use std::collections::BTreeMap;
use std::fmt;
use std::fs::File;

use ed25519_dalek::VerifyingKey;

pub mod manifest;
mod verify;

pub use manifest::{ComponentEntry, EnvironmentProfile, ManifestV1, RootfsProfile,
                   StateCompatibility};
pub use verify::verify_bundle;

/// Maximum accepted size of `manifest.json` in bytes.
pub const MAX_MANIFEST_BYTES: usize = 16_384;

/// Typed verification failures. Variant names mirror the `E_*` codes of
/// `docs/u0-manifest-v1.md` §7.
#[derive(Debug)]
pub enum VerificationError {
    /// Underlying OS I/O failure.
    Io(std::io::Error),
    /// Bundle directory/entry set is not exactly the five expected files.
    BundleStructure(&'static str),
    /// An expected entry is a symlink or a non-regular file (FIFO etc.).
    ComponentType(&'static str),
    /// `manifest.json` exceeds [`MAX_MANIFEST_BYTES`].
    ManifestTooLarge,
    /// Manifest is not valid UTF-8 (including a BOM).
    InvalidUtf8,
    /// Manifest is not well-formed JSON.
    JsonMalformed,
    /// A JSON object repeats a key (any nesting level).
    JsonDuplicateField,
    /// A required field is absent.
    FieldMissing(&'static str),
    /// An unknown field is present.
    FieldUnknown(&'static str),
    /// A field has the wrong JSON type.
    FieldType(&'static str),
    /// A field value is outside its allowed set/range/pattern.
    FieldValue(&'static str),
    /// `schema_version` is not supported by this verifier.
    UnsupportedSchema(u64),
    /// Component name set is not exactly the three expected names.
    ComponentSet,
    /// Component file size differs from the manifest.
    ComponentSizeMismatch(&'static str),
    /// Component SHA-256 differs from the manifest.
    ComponentDigestMismatch(&'static str),
    /// `manifest.sig` is not exactly 64 bytes.
    SignatureLength,
    /// Ed25519 verification failed.
    SignatureInvalid,
    /// `signing_key_id` is not present in the trusted keyring.
    UnknownKey,
    /// The signing key is present but marked revoked by trusted policy.
    RevokedKey,
    /// Keyring entry could not be constructed (bad key material).
    InvalidKeyMaterial,
    /// `release_counter` is below the trusted keyring counter floor.
    CounterBelowFloor { counter: u64, floor: u64 },
    /// Bundle profile differs from the required local profile.
    ProfileMismatch,
    /// Environment is not qualified for installation (only `console` is).
    EnvironmentUnsupported,
    /// State-schema compatibility requirements are not met.
    StateIncompatible(&'static str),
    /// Counter equals the already-accepted counter.
    CounterReplay,
    /// Counter is below the accepted counter.
    CounterDowngrade,
    /// Counter equals pending, but the manifest digest differs.
    CounterPendingMismatch,
    /// A pending transaction exists and this bundle has a newer counter.
    CounterPendingConflict,
    /// Counter is ahead of accepted but behind the pending counter.
    CounterStale,
    /// Local counter state is inconsistent (`pending.counter <= accepted`).
    CounterStateInconsistent,
}

impl fmt::Display for VerificationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        use VerificationError::*;
        match self {
            Io(e) => write!(f, "i/o error: {e}"),
            BundleStructure(w) => write!(f, "bundle structure invalid: {w}"),
            ComponentType(n) => write!(f, "component is not a regular file: {n}"),
            ManifestTooLarge => write!(f, "manifest exceeds size limit"),
            InvalidUtf8 => write!(f, "manifest is not valid UTF-8"),
            JsonMalformed => write!(f, "manifest is malformed JSON"),
            JsonDuplicateField => write!(f, "duplicate JSON field"),
            FieldMissing(n) => write!(f, "missing required field: {n}"),
            FieldUnknown(n) => write!(f, "unknown field: {n}"),
            FieldType(n) => write!(f, "field has wrong type: {n}"),
            FieldValue(n) => write!(f, "field value not allowed: {n}"),
            UnsupportedSchema(v) => write!(f, "unsupported schema_version: {v}"),
            ComponentSet => write!(f, "component set is not exactly the expected three names"),
            ComponentSizeMismatch(n) => write!(f, "component size mismatch: {n}"),
            ComponentDigestMismatch(n) => write!(f, "component SHA-256 mismatch: {n}"),
            SignatureLength => write!(f, "manifest.sig is not exactly 64 bytes"),
            SignatureInvalid => write!(f, "Ed25519 signature verification failed"),
            UnknownKey => write!(f, "signing key is not in the trusted keyring"),
            RevokedKey => write!(f, "signing key has been revoked by trusted policy"),
            InvalidKeyMaterial => write!(f, "invalid trusted key material"),
            CounterBelowFloor { counter, floor } => {
                write!(f, "release_counter {counter} below trusted floor {floor}")
            }
            ProfileMismatch => write!(f, "bundle profile does not match local profile"),
            EnvironmentUnsupported => {
                write!(f, "environment profile is not qualified for installation")
            }
            StateIncompatible(w) => write!(f, "state compatibility not met: {w}"),
            CounterReplay => write!(f, "release_counter already accepted (replay)"),
            CounterDowngrade => write!(f, "release_counter below accepted counter (downgrade)"),
            CounterPendingMismatch => {
                write!(f, "counter equals pending but manifest digest differs")
            }
            CounterPendingConflict => {
                write!(f, "a pending transaction exists; newer counter conflicts")
            }
            CounterStale => write!(f, "counter is behind the pending counter"),
            CounterStateInconsistent => write!(f, "local counter state is inconsistent"),
        }
    }
}

impl std::error::Error for VerificationError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            VerificationError::Io(e) => Some(e),
            _ => None,
        }
    }
}

impl From<std::io::Error> for VerificationError {
    fn from(e: std::io::Error) -> Self {
        VerificationError::Io(e)
    }
}

pub type Result<T> = std::result::Result<T, VerificationError>;

/// One trusted keyring entry.
#[derive(Debug, Clone)]
pub struct TrustedKeyEntry {
    key: VerifyingKey,
    revoked: bool,
}

/// Independently obtained trusted keys plus revocation/floor policy.
///
/// Keys only ever enter through [`TrustedKeyring::add_key`] called by the
/// embedding application with material obtained outside any bundle.
/// There is deliberately no enrollment/rotation API.
#[derive(Debug, Clone)]
pub struct TrustedKeyring {
    keys: BTreeMap<String, TrustedKeyEntry>,
    counter_floor: u64,
}

impl TrustedKeyring {
    pub fn new(counter_floor: u64) -> Self {
        TrustedKeyring {
            keys: BTreeMap::new(),
            counter_floor,
        }
    }

    pub fn add_key(
        &mut self,
        key_id: &str,
        public_key: [u8; 32],
        revoked: bool,
    ) -> Result<()> {
        if !manifest::valid_key_id(key_id) {
            return Err(VerificationError::FieldValue("signing_key_id"));
        }
        let key = VerifyingKey::from_bytes(&public_key)
            .map_err(|_| VerificationError::InvalidKeyMaterial)?;
        self.keys.insert(
            key_id.to_owned(),
            TrustedKeyEntry { key, revoked },
        );
        Ok(())
    }

    pub fn counter_floor(&self) -> u64 {
        self.counter_floor
    }

    fn get(&self, key_id: &str) -> Option<&TrustedKeyEntry> {
        self.keys.get(key_id)
    }
}

/// Required local system profile a bundle must match exactly.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LocalProfile {
    pub rootfs: RootfsProfile,
    pub environment: EnvironmentProfile,
}

/// A prepared-but-unconfirmed update recorded by the (future) installer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PendingRecord {
    pub counter: u64,
    pub manifest_sha256: [u8; 32],
}

/// Local release-counter state. `accepted` is the highest counter ever
/// confirmed good; it never decreases (rollback does not lower it).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CounterState {
    pub accepted: u64,
    pub pending: Option<PendingRecord>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CounterDecision {
    /// Install this bundle as a new update.
    NewInstall,
    /// Resume the already-prepared pending transaction (identical manifest).
    ResumePending,
}

/// Fixed component identities of a v1 bundle.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ComponentName {
    UsrErofs,
    UsrVerity,
    LadentraEfi,
}

impl ComponentName {
    pub fn as_str(&self) -> &'static str {
        match self {
            ComponentName::UsrErofs => "usr.erofs",
            ComponentName::UsrVerity => "usr-verity.raw",
            ComponentName::LadentraEfi => "ladentra.efi",
        }
    }

    pub(crate) const ALL: [ComponentName; 3] = [
        ComponentName::UsrErofs,
        ComponentName::UsrVerity,
        ComponentName::LadentraEfi,
    ];
}

/// A component whose size and SHA-256 were verified against the signed
/// manifest. The descriptor is the very file that was hashed; its content
/// may still be modified by a third party afterwards (see crate docs).
#[derive(Debug)]
pub struct VerifiedComponent {
    name: ComponentName,
    size_bytes: u64,
    sha256: [u8; 32],
    file: File,
}

impl VerifiedComponent {
    pub fn name(&self) -> ComponentName {
        self.name
    }

    pub fn size_bytes(&self) -> u64 {
        self.size_bytes
    }

    pub fn sha256(&self) -> &[u8; 32] {
        &self.sha256
    }

    /// The open descriptor of the verified component, rewound to offset 0.
    pub fn file(&self) -> &File {
        &self.file
    }

    pub fn into_file(self) -> File {
        self.file
    }
}

/// Result of a successful verification. Instances can only be created by
/// [`verify_bundle`]; there is no public constructor.
#[derive(Debug)]
pub struct VerifiedBundle {
    manifest: ManifestV1,
    manifest_bytes: Vec<u8>,
    manifest_sha256: [u8; 32],
    components: Vec<VerifiedComponent>,
    decision: CounterDecision,
}

impl VerifiedBundle {
    pub fn manifest(&self) -> &ManifestV1 {
        &self.manifest
    }

    /// The exact manifest bytes that were signature-verified.
    pub fn manifest_bytes(&self) -> &[u8] {
        &self.manifest_bytes
    }

    pub fn manifest_sha256(&self) -> &[u8; 32] {
        &self.manifest_sha256
    }

    pub fn components(&self) -> &[VerifiedComponent] {
        &self.components
    }

    pub fn component(&self, name: ComponentName) -> &VerifiedComponent {
        self.components
            .iter()
            .find(|c| c.name == name)
            .expect("verified bundle always carries all three components")
    }

    pub fn decision(&self) -> CounterDecision {
        self.decision
    }
}
