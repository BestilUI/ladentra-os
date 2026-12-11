//! Reference-fixture matrix for manifest v1 (tests/u0-manifest-v1).
//! Expectations follow the U0-1B architectural corrections, which
//! supersede the U0-1A Python results for: pending conflict, state
//! schema equality, and `ladentra` not being installable.

use std::fs;
use std::path::PathBuf;

use ladentra_update_verifier::{
    verify_bundle, CounterDecision, CounterState, EnvironmentProfile, LocalProfile,
    PendingRecord, RootfsProfile, TrustedKeyring, VerificationError,
};
use sha2::{Digest, Sha256};

const fn hexval(c: u8) -> u8 {
    match c {
        b'0'..=b'9' => c - b'0',
        b'a'..=b'f' => c - b'a' + 10,
        b'A'..=b'F' => c - b'A' + 10,
        _ => 0,
    }
}

const fn hex32(s: &str) -> [u8; 32] {
    let b = s.as_bytes();
    let mut out = [0u8; 32];
    let mut i = 0;
    while i < 32 {
        out[i] = (hexval(b[2 * i]) << 4) | hexval(b[2 * i + 1]);
        i += 1;
    }
    out
}

const TEST_KEY_RAW: [u8; 32] = hex32("fcbfedbce5f170f16692c3e76645a26abc68c1d0ac661cdb1552c99cc3b3aff7");

fn keyring() -> TrustedKeyring {
    let mut kr = TrustedKeyring::new(0);
    kr.add_key("test-key-1", TEST_KEY_RAW, false).unwrap();
    kr
}

fn fixture(case: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/u0-manifest-v1/fixtures")
        .join(case)
}

fn manifest_sha(case: &str) -> [u8; 32] {
    let bytes = fs::read(fixture(case).join("manifest.json")).unwrap();
    Sha256::digest(&bytes).into()
}

fn local(rootfs: RootfsProfile, env: EnvironmentProfile) -> LocalProfile {
    LocalProfile { rootfs, environment: env }
}

const EXT4: LocalProfile = LocalProfile {
    rootfs: RootfsProfile::Ext4,
    environment: EnvironmentProfile::Console,
};

fn counters(accepted: u64, pending: Option<PendingRecord>) -> CounterState {
    CounterState { accepted, pending }
}

fn expect_err(
    case: &str,
    lp: &LocalProfile,
    schema: u64,
    cs: &CounterState,
    check: impl Fn(&VerificationError) -> bool,
    label: &str,
) {
    let r = verify_bundle(&fixture(case), &keyring(), lp, schema, cs);
    match r {
        Ok(b) => panic!("{case}: expected {label}, got Ok({:?})", b.decision()),
        Err(e) => assert!(check(&e), "{case}: expected {label}, got {e}"),
    }
}

#[test]
fn valid_and_counter_decisions() {
    let b = verify_bundle(&fixture("valid-ext4-console"), &keyring(), &EXT4, 1, &counters(0, None)).unwrap();
    assert_eq!(b.decision(), CounterDecision::NewInstall);
    assert_eq!(b.manifest().release_counter, 42);
    assert_eq!(b.manifest().signing_key_id, "test-key-1");
    assert_eq!(b.components().len(), 3);
    assert_eq!(b.manifest_sha256(), &manifest_sha("valid-ext4-console"));

    let p = PendingRecord { counter: 42, manifest_sha256: manifest_sha("valid-ext4-console") };
    let b = verify_bundle(&fixture("valid-ext4-console"), &keyring(), &EXT4, 1, &counters(0, Some(p))).unwrap();
    assert_eq!(b.decision(), CounterDecision::ResumePending);

    expect_err("valid-ext4-console", &EXT4, 1, &counters(42, None),
        |e| matches!(e, VerificationError::CounterReplay), "CounterReplay");
    expect_err("valid-ext4-console", &EXT4, 1, &counters(0, Some(PendingRecord { counter: 42, manifest_sha256: [0; 32] })),
        |e| matches!(e, VerificationError::CounterPendingMismatch), "CounterPendingMismatch");
    // Newer counter while pending exists -> conflict (not supersede).
    expect_err("valid-ext4-console", &EXT4, 1, &counters(0, Some(PendingRecord { counter: 41, manifest_sha256: [0; 32] })),
        |e| matches!(e, VerificationError::CounterPendingConflict), "CounterPendingConflict");
    // Behind pending -> stale.
    expect_err("valid-ext4-console", &EXT4, 1, &counters(0, Some(PendingRecord { counter: 99, manifest_sha256: [0; 32] })),
        |e| matches!(e, VerificationError::CounterStale), "CounterStale");
    // Inconsistent local state fails closed before anything else.
    expect_err("valid-ext4-console", &EXT4, 1, &counters(42, Some(p)),
        |e| matches!(e, VerificationError::CounterStateInconsistent), "CounterStateInconsistent");
    expect_err("counter-downgrade", &EXT4, 1, &counters(42, None),
        |e| matches!(e, VerificationError::CounterDowngrade), "CounterDowngrade");
}

#[test]
fn profile_and_state_policy() {
    let zstd_ladentra = local(RootfsProfile::BtrfsZstd, EnvironmentProfile::Ladentra);
    // ladentra is schema-valid but not qualified for installation.
    expect_err("valid-btrfs-zstd-ladentra", &zstd_ladentra, 1, &counters(0, None),
        |e| matches!(e, VerificationError::EnvironmentUnsupported), "EnvironmentUnsupported");
    expect_err("valid-btrfs-zstd-ladentra", &EXT4, 1, &counters(0, None),
        |e| matches!(e, VerificationError::EnvironmentUnsupported), "EnvironmentUnsupported");
    expect_err("valid-ext4-console", &local(RootfsProfile::Btrfs, EnvironmentProfile::Console), 1, &counters(0, None),
        |e| matches!(e, VerificationError::ProfileMismatch), "ProfileMismatch");
    // State schema must equal the local schema (initial U0).
    expect_err("valid-ext4-console", &EXT4, 2, &counters(0, None),
        |e| matches!(e, VerificationError::StateIncompatible(_)), "StateIncompatible");
    expect_err("state-irreversible", &EXT4, 1, &counters(0, None),
        |e| matches!(e, VerificationError::StateIncompatible(_)), "StateIncompatible");
}

#[test]
fn signature_and_trust_negatives() {
    let cs = counters(0, None);
    expect_err("bad-signature", &EXT4, 1, &cs, |e| matches!(e, VerificationError::SignatureInvalid), "SignatureInvalid");
    expect_err("unknown-key", &EXT4, 1, &cs, |e| matches!(e, VerificationError::UnknownKey), "UnknownKey");
    expect_err("wrong-key-signature", &EXT4, 1, &cs, |e| matches!(e, VerificationError::SignatureInvalid), "SignatureInvalid");
    expect_err("truncated-signature", &EXT4, 1, &cs, |e| matches!(e, VerificationError::SignatureLength), "SignatureLength");
}

#[test]
fn schema_and_parse_negatives() {
    let cs = counters(0, None);
    expect_err("unsupported-schema", &EXT4, 1, &cs, |e| matches!(e, VerificationError::UnsupportedSchema(2)), "UnsupportedSchema");
    expect_err("missing-field", &EXT4, 1, &cs, |e| matches!(e, VerificationError::FieldMissing(_)), "FieldMissing");
    expect_err("unknown-field", &EXT4, 1, &cs, |e| matches!(e, VerificationError::FieldUnknown(_)), "FieldUnknown");
    expect_err("duplicate-field", &EXT4, 1, &cs, |e| matches!(e, VerificationError::JsonDuplicateField), "JsonDuplicateField");
    expect_err("malformed-json", &EXT4, 1, &cs, |e| matches!(e, VerificationError::JsonMalformed), "JsonMalformed");
    expect_err("non-object-manifest", &EXT4, 1, &cs, |e| matches!(e, VerificationError::FieldType(_)), "FieldType");
    expect_err("bad-utf8", &EXT4, 1, &cs, |e| matches!(e, VerificationError::InvalidUtf8), "InvalidUtf8");
    expect_err("oversize-manifest", &EXT4, 1, &cs, |e| matches!(e, VerificationError::ManifestTooLarge), "ManifestTooLarge");
    expect_err("counter-overflow", &EXT4, 1, &cs, |e| matches!(e, VerificationError::FieldValue(_)), "FieldValue");
    expect_err("counter-float", &EXT4, 1, &cs, |e| matches!(e, VerificationError::FieldType(_)), "FieldType");
    expect_err("counter-string", &EXT4, 1, &cs, |e| matches!(e, VerificationError::FieldType(_)), "FieldType");
    for case in ["unknown-rootfs-profile", "unknown-environment-profile", "bad-usrhash",
                 "bad-version-id", "bad-architecture", "state-target-below-min",
                 "path-traversal-component"] {
        expect_err(case, &EXT4, 1, &cs, |e| matches!(e, VerificationError::FieldValue(_)), "FieldValue");
    }
}

#[test]
fn component_negatives() {
    let cs = counters(0, None);
    expect_err("component-size-mismatch", &EXT4, 1, &cs, |e| matches!(e, VerificationError::ComponentSizeMismatch(_)), "ComponentSizeMismatch");
    expect_err("component-set-incomplete", &EXT4, 1, &cs, |e| matches!(e, VerificationError::ComponentSet), "ComponentSet");
    expect_err("component-set-extra", &EXT4, 1, &cs, |e| matches!(e, VerificationError::ComponentSet), "ComponentSet");
    expect_err("component-byte-flipped", &EXT4, 1, &cs, |e| matches!(e, VerificationError::ComponentDigestMismatch(_)), "ComponentDigestMismatch");
    expect_err("symlink-component", &EXT4, 1, &cs, |e| matches!(e, VerificationError::ComponentType(_)), "ComponentType");
    expect_err("extra-file-in-bundle", &EXT4, 1, &cs, |e| matches!(e, VerificationError::BundleStructure(_)), "BundleStructure");
    expect_err("missing-component-file", &EXT4, 1, &cs, |e| matches!(e, VerificationError::BundleStructure(_)), "BundleStructure");
}
