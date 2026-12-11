//! Strict manifest v1 types and parsing.
//!
//! Parsing goes through hand-written `Deserialize` implementations so
//! duplicate keys, unknown fields and missing fields are rejected at
//! every nesting level — `serde_json::Value`/derive would silently keep
//! the last duplicate. Semantic checks (patterns, enums, ranges, the
//! component name set) run afterwards in [`validate_semantics`].

use serde::de::{self, MapAccess, Visitor};
use std::fmt;

use crate::{ComponentName, Result, VerificationError};

/// Sentinel prefixes inside `serde::de::Error::custom` messages, used to
/// classify failures after `serde_json` has boxed them into its own error.
const SENT_DUP: &str = "U0DUP:";
const SENT_UNKNOWN: &str = "U0UNK:";
const SENT_MISSING: &str = "U0MISS:";
const SENT_VALUE: &str = "U0VAL:";
const SENT_TYPE: &str = "U0FTY:";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RootfsProfile {
    Ext4,
    Btrfs,
    BtrfsZstd,
}

impl RootfsProfile {
    pub fn as_str(&self) -> &'static str {
        match self {
            RootfsProfile::Ext4 => "ext4",
            RootfsProfile::Btrfs => "btrfs",
            RootfsProfile::BtrfsZstd => "btrfs-zstd",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnvironmentProfile {
    Console,
    Ladentra,
}

impl EnvironmentProfile {
    pub fn as_str(&self) -> &'static str {
        match self {
            EnvironmentProfile::Console => "console",
            EnvironmentProfile::Ladentra => "ladentra",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentEntry {
    pub name: String,
    pub size_bytes: u64,
    pub sha256: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StateCompatibility {
    pub state_schema_min_readable: u64,
    pub state_schema_target: u64,
    pub rollback_compatible_with_previous: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ManifestV1 {
    pub schema_version: u64,
    pub version_id: String,
    pub release_counter: u64,
    pub architecture: String,
    pub rootfs_profile: RootfsProfile,
    pub environment_profile: EnvironmentProfile,
    pub usrhash: String,
    pub signing_key_id: String,
    pub components: Vec<ComponentEntry>,
    pub state_compatibility: StateCompatibility,
}

macro_rules! dup_or {
    ($slot:expr) => {
        if $slot.is_some() {
            return Err(de::Error::custom(format!("{SENT_DUP}duplicate")));
        }
    };
}

macro_rules! missing_or {
    ($slot:expr, $name:expr) => {
        match $slot {
            Some(v) => v,
            None => return Err(de::Error::custom(format!("{SENT_MISSING}{}", $name))),
        }
    };
}

impl<'de> Deserialize<'de> for RootfsProfile {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = RootfsProfile;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("rootfs_profile string")
            }
            fn visit_str<E: de::Error>(self, v: &str) -> std::result::Result<Self::Value, E> {
                match v {
                    "ext4" => Ok(RootfsProfile::Ext4),
                    "btrfs" => Ok(RootfsProfile::Btrfs),
                    "btrfs-zstd" => Ok(RootfsProfile::BtrfsZstd),
                    _ => Err(de::Error::custom(format!("{SENT_VALUE}rootfs_profile"))),
                }
            }
        }
        deserializer.deserialize_string(V)
    }
}

impl<'de> Deserialize<'de> for EnvironmentProfile {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = EnvironmentProfile;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("environment_profile string")
            }
            fn visit_str<E: de::Error>(self, v: &str) -> std::result::Result<Self::Value, E> {
                match v {
                    "console" => Ok(EnvironmentProfile::Console),
                    "ladentra" => Ok(EnvironmentProfile::Ladentra),
                    _ => Err(de::Error::custom(format!("{SENT_VALUE}environment_profile"))),
                }
            }
        }
        deserializer.deserialize_string(V)
    }
}

impl<'de> Deserialize<'de> for ComponentEntry {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = ComponentEntry;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("component entry object")
            }
            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> std::result::Result<Self::Value, A::Error> {
                let mut name: Option<String> = None;
                let mut size_bytes: Option<u64> = None;
                let mut sha256: Option<String> = None;
                while let Some(key) = map.next_key::<String>()? {
                    match key.as_str() {
                        "name" => {
                            dup_or!(name);
                            name = Some(map.next_value()?);
                        }
                        "size_bytes" => {
                            dup_or!(size_bytes);
                            size_bytes = Some(map.next_value::<StrictU64>()?.0);
                        }
                        "sha256" => {
                            dup_or!(sha256);
                            sha256 = Some(map.next_value()?);
                        }
                        other => {
                            return Err(de::Error::custom(format!("{SENT_UNKNOWN}{other}")));
                        }
                    }
                }
                Ok(ComponentEntry {
                    name: missing_or!(name, "components[].name"),
                    size_bytes: missing_or!(size_bytes, "components[].size_bytes"),
                    sha256: missing_or!(sha256, "components[].sha256"),
                })
            }
        }
        deserializer.deserialize_map(V)
    }
}

impl<'de> Deserialize<'de> for StateCompatibility {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = StateCompatibility;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("state_compatibility object")
            }
            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> std::result::Result<Self::Value, A::Error> {
                let mut min_readable: Option<u64> = None;
                let mut target: Option<u64> = None;
                let mut rollback: Option<bool> = None;
                while let Some(key) = map.next_key::<String>()? {
                    match key.as_str() {
                        "state_schema_min_readable" => {
                            dup_or!(min_readable);
                            min_readable = Some(map.next_value::<StrictU64>()?.0);
                        }
                        "state_schema_target" => {
                            dup_or!(target);
                            target = Some(map.next_value::<StrictU64>()?.0);
                        }
                        "rollback_compatible_with_previous" => {
                            dup_or!(rollback);
                            rollback = Some(map.next_value()?);
                        }
                        other => {
                            return Err(de::Error::custom(format!("{SENT_UNKNOWN}{other}")));
                        }
                    }
                }
                Ok(StateCompatibility {
                    state_schema_min_readable: missing_or!(min_readable, "state_schema_min_readable"),
                    state_schema_target: missing_or!(target, "state_schema_target"),
                    rollback_compatible_with_previous: missing_or!(
                        rollback,
                        "rollback_compatible_with_previous"
                    ),
                })
            }
        }
        deserializer.deserialize_map(V)
    }
}

impl<'de> Deserialize<'de> for ManifestV1 {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = ManifestV1;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("manifest object")
            }
            fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> std::result::Result<Self::Value, A::Error> {
                let mut schema_version: Option<u64> = None;
                let mut version_id: Option<String> = None;
                let mut release_counter: Option<u64> = None;
                let mut architecture: Option<String> = None;
                let mut rootfs_profile: Option<RootfsProfile> = None;
                let mut environment_profile: Option<EnvironmentProfile> = None;
                let mut usrhash: Option<String> = None;
                let mut signing_key_id: Option<String> = None;
                let mut components: Option<Vec<ComponentEntry>> = None;
                let mut state_compatibility: Option<StateCompatibility> = None;
                while let Some(key) = map.next_key::<String>()? {
                    match key.as_str() {
                        "schema_version" => {
                            dup_or!(schema_version);
                            schema_version = Some(map.next_value::<StrictU64>()?.0);
                        }
                        "version_id" => {
                            dup_or!(version_id);
                            version_id = Some(map.next_value()?);
                        }
                        "release_counter" => {
                            dup_or!(release_counter);
                            release_counter = Some(map.next_value::<StrictU64>()?.0);
                        }
                        "architecture" => {
                            dup_or!(architecture);
                            architecture = Some(map.next_value()?);
                        }
                        "rootfs_profile" => {
                            dup_or!(rootfs_profile);
                            rootfs_profile = Some(map.next_value()?);
                        }
                        "environment_profile" => {
                            dup_or!(environment_profile);
                            environment_profile = Some(map.next_value()?);
                        }
                        "usrhash" => {
                            dup_or!(usrhash);
                            usrhash = Some(map.next_value()?);
                        }
                        "signing_key_id" => {
                            dup_or!(signing_key_id);
                            signing_key_id = Some(map.next_value()?);
                        }
                        "components" => {
                            dup_or!(components);
                            components = Some(map.next_value()?);
                        }
                        "state_compatibility" => {
                            dup_or!(state_compatibility);
                            state_compatibility = Some(map.next_value()?);
                        }
                        other => {
                            return Err(de::Error::custom(format!("{SENT_UNKNOWN}{other}")));
                        }
                    }
                }
                Ok(ManifestV1 {
                    schema_version: missing_or!(schema_version, "schema_version"),
                    version_id: missing_or!(version_id, "version_id"),
                    release_counter: missing_or!(release_counter, "release_counter"),
                    architecture: missing_or!(architecture, "architecture"),
                    rootfs_profile: missing_or!(rootfs_profile, "rootfs_profile"),
                    environment_profile: missing_or!(environment_profile, "environment_profile"),
                    usrhash: missing_or!(usrhash, "usrhash"),
                    signing_key_id: missing_or!(signing_key_id, "signing_key_id"),
                    components: missing_or!(components, "components"),
                    state_compatibility: missing_or!(state_compatibility, "state_compatibility"),
                })
            }
        }
        deserializer.deserialize_map(V)
    }
}

use serde::Deserialize;

/// Strict u64: floats are a type error; values above u64::MAX (which
/// serde_json would otherwise surface as f64) and negatives are range
/// (value) errors, matching the specification's error taxonomy.
struct StrictU64(u64);

impl<'de> Deserialize<'de> for StrictU64 {
    fn deserialize<D>(deserializer: D) -> std::result::Result<Self, D::Error>
    where
        D: serde::Deserializer<'de>,
    {
        struct V;
        impl<'de> Visitor<'de> for V {
            type Value = StrictU64;
            fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
                f.write_str("u64 integer")
            }
            fn visit_u64<E: de::Error>(self, v: u64) -> std::result::Result<Self::Value, E> {
                Ok(StrictU64(v))
            }
            fn visit_i64<E: de::Error>(self, v: i64) -> std::result::Result<Self::Value, E> {
                if v >= 0 {
                    Ok(StrictU64(v as u64))
                } else {
                    Err(de::Error::custom(format!("{SENT_VALUE}number-range")))
                }
            }
            fn visit_f64<E: de::Error>(self, v: f64) -> std::result::Result<Self::Value, E> {
                if v >= 18446744073709551616.0 {
                    Err(de::Error::custom(format!("{SENT_VALUE}number-range")))
                } else {
                    Err(de::Error::custom(format!("{SENT_TYPE}float")))
                }
            }
        }
        deserializer.deserialize_any(V)
    }
}

/// Parse strict JSON text into a manifest. UTF-8 and size limits are the
/// caller's responsibility (they need the raw bytes for signing anyway).
pub fn parse_manifest(text: &str) -> Result<ManifestV1> {
    match serde_json::from_str::<ManifestV1>(text) {
        Ok(m) => Ok(m),
        Err(e) => {
            let msg = e.to_string();
            if let Some(rest) = msg.split(SENT_DUP).nth(1) {
                let _ = rest;
                Err(VerificationError::JsonDuplicateField)
            } else if let Some(rest) = msg.split(SENT_UNKNOWN).nth(1) {
                let name = leaked_name(rest);
                Err(VerificationError::FieldUnknown(name))
            } else if let Some(rest) = msg.split(SENT_MISSING).nth(1) {
                let name = leaked_name(rest);
                Err(VerificationError::FieldMissing(name))
            } else if let Some(rest) = msg.split(SENT_VALUE).nth(1) {
                let name = leaked_name(rest);
                Err(VerificationError::FieldValue(name))
            } else if msg.contains(SENT_TYPE) {
                Err(VerificationError::FieldType("number"))
            } else if msg.contains("out of range") {
                Err(VerificationError::FieldValue("number-range"))
            } else if e.is_syntax() || e.is_eof() {
                Err(VerificationError::JsonMalformed)
            } else {
                Err(VerificationError::FieldType("manifest"))
            }
        }
    }
}

fn leaked_name(s: &str) -> &'static str {
    // Map the extracted token to a static name where known; arbitrary
    // attacker-controlled unknown-field names collapse to "?".
    let end = s
        .find(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.' | '[' | ']')))
        .unwrap_or(s.len());
    match &s[..end] {
        "schema_version" => "schema_version",
        "version_id" => "version_id",
        "release_counter" => "release_counter",
        "architecture" => "architecture",
        "rootfs_profile" => "rootfs_profile",
        "environment_profile" => "environment_profile",
        "usrhash" => "usrhash",
        "signing_key_id" => "signing_key_id",
        "components" => "components",
        "components[].name" => "components[].name",
        "components[].size_bytes" => "components[].size_bytes",
        "components[].sha256" => "components[].sha256",
        "state_compatibility" => "state_compatibility",
        "state_schema_min_readable" => "state_schema_min_readable",
        "state_schema_target" => "state_schema_target",
        "rollback_compatible_with_previous" => "rollback_compatible_with_previous",
        _ => "?",
    }
}

/// `^[0-9a-f]{64}$`
pub fn valid_hex64(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub fn hex64_decode(s: &str) -> Option<[u8; 32]> {
    if !valid_hex64(s) {
        return None;
    }
    let mut out = [0u8; 32];
    for (i, chunk) in s.as_bytes().chunks(2).enumerate() {
        let hi = char::from(chunk[0]).to_digit(16)? as u8;
        let lo = char::from(chunk[1]).to_digit(16)? as u8;
        out[i] = (hi << 4) | lo;
    }
    Some(out)
}

/// `^[a-z0-9][a-z0-9_-]{0,63}$`
pub fn valid_key_id(s: &str) -> bool {
    let b = s.as_bytes();
    !b.is_empty()
        && b.len() <= 64
        && (b[0].is_ascii_lowercase() || b[0].is_ascii_digit())
        && b.iter()
            .all(|&c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_' || c == b'-')
}

fn valid_version_core(part: &str) -> bool {
    !part.is_empty()
        && part.bytes().all(|b| b.is_ascii_digit())
        && (part.len() == 1 || !part.starts_with('0'))
}

fn valid_version_suffix(s: &str) -> bool {
    !s.is_empty()
        && s
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'.'))
        && s.as_bytes()[0].is_ascii_alphanumeric()
}

/// `MAJOR.MINOR.PATCH[-pre][+build]`, total length ≤ 64.
pub fn valid_version_id(s: &str) -> bool {
    if s.is_empty() || s.len() > 64 {
        return false;
    }
    let (core_pre, build) = match s.split_once('+') {
        Some((a, b)) => (a, Some(b)),
        None => (s, None),
    };
    if let Some(b) = build {
        if !valid_version_suffix(b) {
            return false;
        }
    }
    let (core, pre) = match core_pre.split_once('-') {
        Some((a, b)) => (a, Some(b)),
        None => (core_pre, None),
    };
    if let Some(p) = pre {
        if !valid_version_suffix(p) {
            return false;
        }
    }
    let parts: Vec<&str> = core.split('.').collect();
    parts.len() == 3 && parts.iter().all(|p| valid_version_core(p))
}

/// Semantic schema checks that do not need local state/policy inputs.
pub fn validate_semantics(m: &ManifestV1) -> Result<()> {
    if m.schema_version != 1 {
        return Err(VerificationError::UnsupportedSchema(m.schema_version));
    }
    if m.release_counter == 0 {
        return Err(VerificationError::FieldValue("release_counter"));
    }
    if !valid_version_id(&m.version_id) {
        return Err(VerificationError::FieldValue("version_id"));
    }
    if m.architecture != "x86-64" {
        return Err(VerificationError::FieldValue("architecture"));
    }
    if !valid_hex64(&m.usrhash) {
        return Err(VerificationError::FieldValue("usrhash"));
    }
    if !valid_key_id(&m.signing_key_id) {
        return Err(VerificationError::FieldValue("signing_key_id"));
    }
    let sc = &m.state_compatibility;
    if sc.state_schema_target < sc.state_schema_min_readable {
        return Err(VerificationError::FieldValue("state_schema_target"));
    }
    // Path safety first so traversal names report E_FIELD_VALUE.
    for c in &m.components {
        if c.name.contains('/')
            || c.name.contains('\\')
            || c.name.starts_with('.')
            || c.name.is_empty()
        {
            return Err(VerificationError::FieldValue("components[].name"));
        }
        if c.size_bytes == 0 {
            return Err(VerificationError::FieldValue("components[].size_bytes"));
        }
        if !valid_hex64(&c.sha256) {
            return Err(VerificationError::FieldValue("components[].sha256"));
        }
    }
    let mut names: Vec<&str> = m.components.iter().map(|c| c.name.as_str()).collect();
    names.sort_unstable();
    let expected: Vec<&str> = ComponentName::ALL.iter().map(|c| c.as_str()).collect();
    let mut expected_sorted = expected.clone();
    expected_sorted.sort_unstable();
    if names != expected_sorted {
        return Err(VerificationError::ComponentSet);
    }
    Ok(())
}
