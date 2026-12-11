//! Security-focused tests: known Ed25519 vector, revocation/floor,
//! nested duplicates, FIFO handling, TOCTOU boundaries, bundle mutability.

use std::fs;
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU32, Ordering};

use ed25519_dalek::{Signer, SigningKey};
use ladentra_update_verifier::{
    verify_bundle, ComponentName, CounterState, EnvironmentProfile, LocalProfile,
    RootfsProfile, TrustedKeyring, VerificationError,
};
use sha2::{Digest, Sha256};

static SEQ: AtomicU32 = AtomicU32::new(0);

fn fixtures_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../tests/u0-manifest-v1/fixtures")
}

struct TempBundle(PathBuf);

impl TempBundle {
    fn from_fixture(case: &str) -> Self {
        let n = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir()
            .join(format!("u0-1b-{}-{n}-{case}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let src = fixtures_root().join(case);
        for entry in fs::read_dir(&src).unwrap() {
            let entry = entry.unwrap();
            let p = entry.path();
            if p.is_file() && !entry.path().is_symlink() {
                fs::copy(&p, dir.join(entry.file_name())).unwrap();
            }
        }
        TempBundle(dir)
    }
    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempBundle {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn hex_bytes(s: &str) -> Vec<u8> {
    (0..s.len() / 2)
        .map(|i| u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).unwrap())
        .collect()
}

fn raw32(s: &str) -> [u8; 32] {
    hex_bytes(s).try_into().unwrap()
}

const TEST_KEY_RAW: [u8; 32] = [
    0xfc, 0xbf, 0xed, 0xbc, 0xe5, 0xf1, 0x70, 0xf1, 0x66, 0x92, 0xc3, 0xe7, 0x66, 0x45, 0xa2, 0x6a,
    0xbc, 0x68, 0xc1, 0xd0, 0xac, 0x66, 0x1c, 0xdb, 0x15, 0x52, 0xc9, 0x9c, 0xc3, 0xb3, 0xaf, 0xf7,
];

fn ext4_console() -> LocalProfile {
    LocalProfile {
        rootfs: RootfsProfile::Ext4,
        environment: EnvironmentProfile::Console,
    }
}

fn fresh_counters() -> CounterState {
    CounterState { accepted: 0, pending: None }
}

fn keyring_with(key_id: &str, raw: [u8; 32], revoked: bool, floor: u64) -> TrustedKeyring {
    let mut kr = TrustedKeyring::new(floor);
    kr.add_key(key_id, raw, revoked).unwrap();
    kr
}

#[test]
fn rfc8032_known_answer_and_bundle() {
    // RFC 8032 §7.1 TEST 1 (ALICE, empty message).
    let seed = raw32("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60");
    let signing = SigningKey::from_bytes(&seed);
    assert_eq!(
        signing.verifying_key().to_bytes(),
        raw32("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    );
    let sig = signing.sign(b"");
    assert_eq!(
        sig.to_bytes().iter().map(|b| format!("{b:02x}")).collect::<String>(),
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb882\
         1590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
            .replace(char::is_whitespace, "")
    );

    // Same key signs a bundle manifest; verifier must accept it.
    let t = TempBundle::from_fixture("valid-ext4-console");
    let mut manifest = fs::read(t.path().join("manifest.json")).unwrap();
    let text = String::from_utf8(manifest.clone()).unwrap()
        .replace("test-key-1", "rfc8032-test");
    manifest = text.into_bytes();
    fs::write(t.path().join("manifest.json"), &manifest).unwrap();
    fs::write(t.path().join("manifest.sig"), signing.sign(&manifest).to_bytes()).unwrap();
    let kr = keyring_with(
        "rfc8032-test",
        raw32("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"),
        false,
        0,
    );
    let b = verify_bundle(t.path(), &kr, &ext4_console(), 1, &fresh_counters()).unwrap();
    assert_eq!(b.manifest().signing_key_id, "rfc8032-test");

    // Corrupted signature is rejected.
    let mut bad = signing.sign(&manifest).to_bytes();
    bad[10] ^= 0x01;
    fs::write(t.path().join("manifest.sig"), bad).unwrap();
    let r = verify_bundle(t.path(), &kr, &ext4_console(), 1, &fresh_counters());
    assert!(matches!(r, Err(VerificationError::SignatureInvalid)));
}

#[test]
fn revoked_key_and_counter_floor() {
    let src = fixtures_root().join("valid-ext4-console");
    let kr = keyring_with("test-key-1", TEST_KEY_RAW, true, 0);
    let r = verify_bundle(&src, &kr, &ext4_console(), 1, &fresh_counters());
    assert!(matches!(r, Err(VerificationError::RevokedKey)), "{r:?}");

    let kr = keyring_with("test-key-1", TEST_KEY_RAW, false, 43);
    let r = verify_bundle(&src, &kr, &ext4_console(), 1, &fresh_counters());
    assert!(matches!(r, Err(VerificationError::CounterBelowFloor { counter: 42, floor: 43 })), "{r:?}");
}

#[test]
fn nested_duplicate_field_rejected() {
    let t = TempBundle::from_fixture("valid-ext4-console");
    let text = fs::read_to_string(t.path().join("manifest.json")).unwrap()
        .replace(
            "\"name\": \"usr.erofs\"",
            "\"name\": \"usr.erofs\", \"name\": \"usr.erofs\"",
        );
    fs::write(t.path().join("manifest.json"), text).unwrap();
    let kr = keyring_with("test-key-1", TEST_KEY_RAW, false, 0);
    let r = verify_bundle(t.path(), &kr, &ext4_console(), 1, &fresh_counters());
    assert!(matches!(r, Err(VerificationError::JsonDuplicateField)), "{r:?}");
}

#[test]
fn fifo_component_rejected_without_blocking() {
    let t = TempBundle::from_fixture("valid-ext4-console");
    fs::remove_file(t.path().join("usr.erofs")).unwrap();
    let st = Command::new("mkfifo").arg(t.path().join("usr.erofs")).status().unwrap();
    assert!(st.success());
    let kr = keyring_with("test-key-1", TEST_KEY_RAW, false, 0);
    // Must return promptly with ComponentType, not block on open.
    let r = verify_bundle(t.path(), &kr, &ext4_console(), 1, &fresh_counters());
    assert!(matches!(r, Err(VerificationError::ComponentType(_))), "{r:?}");
}

#[test]
fn inode_content_change_after_verify_shows_toctou_boundary() {
    let t = TempBundle::from_fixture("valid-ext4-console");
    let kr = keyring_with("test-key-1", TEST_KEY_RAW, false, 0);
    let bundle = verify_bundle(t.path(), &kr, &ext4_console(), 1, &fresh_counters()).unwrap();
    let comp = bundle.component(ComponentName::UsrErofs);
    let recorded = *comp.sha256();
    let manifest_copy = bundle.manifest_bytes().to_vec();
    let manifest_sha_copy = *bundle.manifest_sha256();

    // A third party rewrites the same inode (same length) afterwards.
    let path = t.path().join("usr.erofs");
    let mut data = fs::read(&path).unwrap();
    data[0] ^= 0xFF;
    fs::write(&path, &data).unwrap();
    let now: [u8; 32] = Sha256::digest(&data).into();
    // The retained descriptor/digest still describe the verified bytes,
    // and no longer match the current content: an installer MUST
    // re-verify the bytes it writes against the recorded digest.
    assert_ne!(now, recorded);
    let mut via_fd = Vec::new();
    let file = comp.file();
    let mut locked = file;
    locked.seek(SeekFrom::Start(0)).unwrap();
    locked.read_to_end(&mut via_fd).unwrap();
    assert_eq!(via_fd, data, "fd follows the same inode (content may diverge)");

    // Manifest bytes retained by the bundle are equally immutable-by-copy:
    // editing the file afterwards does not change what was verified.
    fs::write(t.path().join("manifest.json"), b"{}").unwrap();
    assert_eq!(bundle.manifest_bytes(), manifest_copy.as_slice());
    assert_eq!(bundle.manifest_sha256(), &manifest_sha_copy);
}

#[test]
fn verification_does_not_modify_bundle() {
    let t = TempBundle::from_fixture("valid-ext4-console");
    let snapshot = |root: &Path| -> Vec<(String, [u8; 32])> {
        let mut v = vec![];
        for name in ["manifest.json", "manifest.sig", "usr.erofs", "usr-verity.raw", "ladentra.efi"] {
            let bytes = fs::read(root.join(name)).unwrap();
            v.push((name.to_string(), Sha256::digest(&bytes).into()));
        }
        v
    };
    let before = snapshot(t.path());
    let kr = keyring_with("test-key-1", TEST_KEY_RAW, false, 0);
    let _ = verify_bundle(t.path(), &kr, &ext4_console(), 1, &fresh_counters()).unwrap();
    assert_eq!(before, snapshot(t.path()));
}
