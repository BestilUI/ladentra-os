//! Filesystem pipeline of [`verify_bundle`].
//!
//! Safety properties: the bundle directory is pinned by an open
//! descriptor; every entry is opened relative to it with
//! `openat(O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_NOFOLLOW)` so symlinks are
//! rejected and FIFOs cannot block the open. Regular-file type is
//! confirmed with `fstat` on the opened descriptor before any reading.
//! Descriptors handed out in `VerifiedBundle` are the ones that were
//! hashed. This does not protect against a writer modifying an inode's
//! contents afterwards — see the crate-level documentation.

use std::collections::BTreeMap;
use std::ffi::{CStr, CString};
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::os::unix::io::{AsRawFd, FromRawFd};
use std::path::Path;

use ed25519_dalek::Signature;
use sha2::{Digest, Sha256};

use crate::manifest::{hex64_decode, parse_manifest, validate_semantics};
use crate::{
    ComponentName, CounterDecision, CounterState, EnvironmentProfile, LocalProfile,
    Result, TrustedKeyring, VerificationError, VerifiedBundle, VerifiedComponent,
    MAX_MANIFEST_BYTES,
};

const FILE_MANIFEST: &str = "manifest.json";
const FILE_SIGNATURE: &str = "manifest.sig";
const EXPECTED_ENTRIES: [&str; 5] = [
    "ladentra.efi",
    "manifest.json",
    "manifest.sig",
    "usr-verity.raw",
    "usr.erofs",
];

fn static_entry_name(name: &str) -> &'static str {
    match name {
        "manifest.json" => "manifest.json",
        "manifest.sig" => "manifest.sig",
        "usr.erofs" => "usr.erofs",
        "usr-verity.raw" => "usr-verity.raw",
        "ladentra.efi" => "ladentra.efi",
        _ => "bundle",
    }
}

fn list_entry_names(dir_fd: i32) -> Result<Vec<String>> {
    let dup_fd = unsafe { libc::dup(dir_fd) };
    if dup_fd < 0 {
        return Err(io::Error::last_os_error().into());
    }
    let dir = unsafe { libc::fdopendir(dup_fd) };
    if dir.is_null() {
        let e = io::Error::last_os_error();
        unsafe { libc::close(dup_fd) };
        return Err(e.into());
    }
    let mut names = Vec::new();
    loop {
        let ent = unsafe { libc::readdir(dir) };
        if ent.is_null() {
            break;
        }
        let cname = unsafe { CStr::from_ptr((*ent).d_name.as_ptr()) };
        if cname.to_bytes() == b"." || cname.to_bytes() == b".." {
            continue;
        }
        names.push(
            String::from_utf8_lossy(cname.to_bytes()).into_owned(),
        );
    }
    unsafe { libc::closedir(dir) };
    Ok(names)
}

fn open_at(dir_fd: i32, name: &str) -> Result<File> {
    let cname = CString::new(name).expect("fixed entry names contain no NUL");
    let fd = unsafe {
        libc::openat(
            dir_fd,
            cname.as_ptr(),
            libc::O_RDONLY | libc::O_NONBLOCK | libc::O_CLOEXEC | libc::O_NOFOLLOW,
        )
    };
    if fd < 0 {
        let e = io::Error::last_os_error();
        return Err(match e.raw_os_error() {
            Some(libc::ENOENT) => {
                VerificationError::BundleStructure(static_entry_name(name))
            }
            Some(libc::ELOOP) => {
                VerificationError::ComponentType(static_entry_name(name))
            }
            _ => VerificationError::Io(e),
        });
    }
    Ok(unsafe { File::from_raw_fd(fd) })
}

fn require_regular(file: &File, name: &'static str) -> Result<()> {
    let md = file.metadata()?;
    if !md.is_file() {
        return Err(VerificationError::ComponentType(name));
    }
    Ok(())
}

/// Read at most `limit + 1` bytes so an oversized file is detected
/// without unbounded allocation.
fn read_bounded(file: &File, limit: usize) -> Result<Vec<u8>> {
    let mut buf = Vec::new();
    let mut limited = file.take((limit + 1) as u64);
    limited.read_to_end(&mut buf)?;
    if buf.len() > limit {
        return Err(VerificationError::ManifestTooLarge);
    }
    Ok(buf)
}

fn hash_component(file: &File) -> Result<([u8; 32], u64)> {
    let mut f = file;
    f.seek(SeekFrom::Start(0))?;
    let mut hasher = Sha256::new();
    let mut total: u64 = 0;
    let mut chunk = [0u8; 65536];
    loop {
        let n = f.read(&mut chunk)?;
        if n == 0 {
            break;
        }
        hasher.update(&chunk[..n]);
        total += n as u64;
    }
    f.seek(SeekFrom::Start(0))?;
    Ok((hasher.finalize().into(), total))
}

/// Verify a bundle directory end to end. Read-only: never writes to the
/// bundle and exposes no device-write capability.
///
/// Pipeline (specification §7): structure → manifest bytes → strict
/// JSON/schema → signature & trust policy → component size/digest →
/// profile → state compatibility → release-counter policy.
pub fn verify_bundle(
    directory: &Path,
    trusted_keyring: &TrustedKeyring,
    local_profile: &LocalProfile,
    local_state_schema: u64,
    counter_state: &CounterState,
) -> Result<VerifiedBundle> {
    // 1. Pin the directory and enumerate it through the descriptor.
    let dir_file = match File::open(directory) {
        Ok(f) => f,
        Err(e) if e.kind() == io::ErrorKind::NotFound => {
            return Err(VerificationError::BundleStructure("directory"))
        }
        Err(e) => return Err(e.into()),
    };
    if !dir_file.metadata()?.is_dir() {
        return Err(VerificationError::BundleStructure("directory"));
    }
    let dir_fd = dir_file.as_raw_fd();
    let mut names = list_entry_names(dir_fd)?;
    names.sort();
    let mut expected_sorted = EXPECTED_ENTRIES.to_vec();
    expected_sorted.sort_unstable();
    if names != expected_sorted {
        return Err(VerificationError::BundleStructure("entries"));
    }

    // Open every expected entry relative to the pinned directory.
    let mut files: BTreeMap<&'static str, File> = BTreeMap::new();
    for name in EXPECTED_ENTRIES {
        let f = open_at(dir_fd, name)?;
        require_regular(&f, name)?;
        files.insert(name, f);
    }

    // 2. Manifest bytes: bounded, UTF-8, no BOM.
    let manifest_bytes = {
        let f = &files[FILE_MANIFEST];
        if f.metadata()?.len() > MAX_MANIFEST_BYTES as u64 {
            return Err(VerificationError::ManifestTooLarge);
        }
        read_bounded(f, MAX_MANIFEST_BYTES)?
    };
    if manifest_bytes.starts_with(b"\xef\xbb\xbf") {
        return Err(VerificationError::InvalidUtf8);
    }
    let text = std::str::from_utf8(&manifest_bytes)
        .map_err(|_| VerificationError::InvalidUtf8)?;

    // 3+4. Strict JSON and schema semantics.
    let manifest = parse_manifest(text)?;
    validate_semantics(&manifest)?;

    // 5. Signature and trust policy. The key comes only from the
    // independently provided keyring.
    let entry = trusted_keyring
        .get(&manifest.signing_key_id)
        .ok_or(VerificationError::UnknownKey)?;
    if entry.revoked {
        return Err(VerificationError::RevokedKey);
    }
    let sig_bytes = {
        let f = &files[FILE_SIGNATURE];
        let mut buf = Vec::new();
        f.take(65).read_to_end(&mut buf)?;
        buf
    };
    if sig_bytes.len() != 64 {
        return Err(VerificationError::SignatureLength);
    }
    let sig_array: [u8; 64] = sig_bytes.as_slice().try_into().unwrap();
    let signature = Signature::from_bytes(&sig_array);
    entry
        .key
        .verify_strict(&manifest_bytes, &signature)
        .map_err(|_| VerificationError::SignatureInvalid)?;
    if manifest.release_counter < trusted_keyring.counter_floor() {
        return Err(VerificationError::CounterBelowFloor {
            counter: manifest.release_counter,
            floor: trusted_keyring.counter_floor(),
        });
    }

    // 6. Component sizes and digests, streamed from the open descriptors.
    let mut components: Vec<VerifiedComponent> = Vec::with_capacity(3);
    for cname in ComponentName::ALL {
        let entry = manifest
            .components
            .iter()
            .find(|c| c.name == cname.as_str())
            .expect("component set validated");
        let name = cname.as_str();
        let file = files
            .remove(name)
            .expect("every expected entry was opened");
        let actual_size = file.metadata()?.len();
        if actual_size != entry.size_bytes {
            return Err(VerificationError::ComponentSizeMismatch(name));
        }
        let (digest, hashed) = hash_component(&file)?;
        if hashed != entry.size_bytes {
            return Err(VerificationError::ComponentSizeMismatch(name));
        }
        let expected_digest = hex64_decode(&entry.sha256)
            .expect("sha256 pattern validated");
        if digest != expected_digest {
            return Err(VerificationError::ComponentDigestMismatch(name));
        }
        components.push(VerifiedComponent {
            name: cname,
            size_bytes: entry.size_bytes,
            sha256: digest,
            file,
        });
    }

    // 7. Profile policy: only `console` is qualified for installation.
    if manifest.environment_profile != EnvironmentProfile::Console {
        return Err(VerificationError::EnvironmentUnsupported);
    }
    if manifest.rootfs_profile != local_profile.rootfs
        || manifest.environment_profile != local_profile.environment
    {
        return Err(VerificationError::ProfileMismatch);
    }

    // 8. State compatibility (initial U0: schema must not change).
    let sc = &manifest.state_compatibility;
    if sc.state_schema_target != local_state_schema {
        return Err(VerificationError::StateIncompatible("state_schema_target"));
    }
    if sc.state_schema_min_readable > local_state_schema {
        return Err(VerificationError::StateIncompatible(
            "state_schema_min_readable",
        ));
    }
    if !sc.rollback_compatible_with_previous {
        return Err(VerificationError::StateIncompatible(
            "rollback_compatible_with_previous",
        ));
    }

    // 9. Release-counter policy. Inconsistent local state fails closed
    // before any decision.
    let counter = manifest.release_counter;
    let accepted = counter_state.accepted;
    if let Some(p) = &counter_state.pending {
        if p.counter <= accepted {
            return Err(VerificationError::CounterStateInconsistent);
        }
    }
    let manifest_sha256: [u8; 32] = Sha256::digest(&manifest_bytes).into();
    let decision = if counter < accepted {
        return Err(VerificationError::CounterDowngrade);
    } else if counter == accepted {
        return Err(VerificationError::CounterReplay);
    } else if let Some(p) = &counter_state.pending {
        if counter == p.counter {
            if manifest_sha256 == p.manifest_sha256 {
                CounterDecision::ResumePending
            } else {
                return Err(VerificationError::CounterPendingMismatch);
            }
        } else if counter > p.counter {
            return Err(VerificationError::CounterPendingConflict);
        } else {
            return Err(VerificationError::CounterStale);
        }
    } else {
        CounterDecision::NewInstall
    };

    Ok(VerifiedBundle {
        manifest,
        manifest_bytes,
        manifest_sha256,
        components,
        decision,
    })
}
