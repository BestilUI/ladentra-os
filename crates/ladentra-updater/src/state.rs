//! Durable updater state, schema v2.
//!
//! Concepts are kept separate:
//! - `accepted_counter` / `floor_record`: anti-replay floor = highest
//!   release counter ever accepted. It never decreases, including on
//!   rollback. The floor record is historical; it may point at a release
//!   whose slot was later reused (destroyed) — `status` must not present
//!   it as a rollback option in that case.
//! - `slots[]`: physical slot registry (stable GPT position identity:
//!   slot_id from partition-name suffix + first LBAs), each with the
//!   release currently *contained* in that slot (or None).
//! - `prev_good`: the other slot's release available for explicit
//!   rollback (kept in sync by accept/rollback transitions).
//! - `pending`: the in-flight transaction, if any.
//!
//! Schema v1 files (U0-4 attempt12 era) are migrated in memory on load
//! and persisted as v2 on the next mutating save. Migration never resets
//! the accepted counter or the keyring; if slot reconstruction from the
//! real GPT is ambiguous it fails closed and writes nothing.

use crate::paths::Paths;
use ladentra_update_verifier::{CounterState, PendingRecord};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::Path;

pub fn hex_encode(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn hex_decode_32(s: &str) -> Option<[u8; 32]> {
    if s.len() != 64 {
        return None;
    }
    let mut out = [0u8; 32];
    for i in 0..32 {
        out[i] = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).ok()?;
    }
    Some(out)
}

pub fn sha256_hex(data: &[u8]) -> String {
    hex_encode(&Sha256::digest(data))
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SlotRecord {
    pub slot_id: String,
    pub version_id: String,
    pub usrhash: String,
    pub uki_entry_id: String,
    pub release_counter: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TargetPair {
    pub slot_id: String,
    pub usr_uuid: String,
    pub verity_uuid: String,
    pub usr_first_lba: u64,
    pub verity_first_lba: u64,
    pub usr_sectors: u64,
    pub verity_sectors: u64,
    /// true when the pair was found in staging types (needs finalization)
    /// or its current UUIDs differ from the candidate's derived UUIDs.
    pub was_staging: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SlotState {
    pub slot_id: String,
    pub usr_first_lba: u64,
    pub verity_first_lba: u64,
    pub usr_sectors: u64,
    pub verity_sectors: u64,
    pub usr_uuid: String,
    pub verity_uuid: String,
    pub release: Option<SlotRecord>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CompRec {
    pub name: String,
    pub size_bytes: u64,
    pub sha256: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Pending {
    pub transaction_id: String,
    pub phase: String,
    pub manifest_sha256: String,
    pub release_counter: u64,
    pub version_id: String,
    pub usrhash: String,
    pub uki_entry_id: String,
    pub counted_uki_name: String,
    pub target: TargetPair,
    pub prev_good: SlotRecord,
    #[serde(default)]
    pub state_schema_target: u64,
    #[serde(default)]
    pub evicted_release: Option<SlotRecord>,
    pub components: Vec<CompRec>,
}

/// Durable boot-assessment proof written by the assess unit after all
/// mandatory health checks pass in a counted candidate boot. Bound to
/// the transaction, manifest, counter, physical slot, usrhash, version,
/// UKI digest/entry and the actual boot ID. Acceptance requires a
/// matching assessment (see ops::acceptance_proofs).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Assessment {
    pub schema: u64,
    pub transaction_id: String,
    pub manifest_sha256: String,
    pub release_counter: u64,
    pub slot_id: String,
    pub usrhash: String,
    pub version_id: String,
    pub uki_sha256: String,
    pub uki_entry_id: String,
    pub boot_id: String,
    pub checks: Vec<String>,
}

impl Assessment {
    pub fn load(paths: &Paths) -> Option<Assessment> {
        let bytes = std::fs::read(paths.assessment_file()).ok()?;
        serde_json::from_slice(&bytes)
            .ok()
            .filter(|a: &Assessment| a.schema == 1)
    }

    pub fn save_atomic(&self, paths: &Paths) -> Result<(), String> {
        std::fs::create_dir_all(&paths.state_dir).map_err(|e| format!("create state dir: {e}"))?;
        let tmp = paths
            .state_dir
            .join(format!("assessment.json.tmp.{}", std::process::id()));
        let data = serde_json::to_vec_pretty(self).map_err(|e| e.to_string())?;
        {
            let mut f = OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(true)
                .open(&tmp)
                .map_err(|e| format!("open assessment tmp: {e}"))?;
            f.write_all(&data)
                .map_err(|e| format!("write assessment tmp: {e}"))?;
            f.sync_all()
                .map_err(|e| format!("fsync assessment tmp: {e}"))?;
        }
        std::fs::rename(&tmp, paths.assessment_file())
            .map_err(|e| format!("rename assessment: {e}"))?;
        fsync_dir(&paths.state_dir)
    }

    pub fn delete(paths: &Paths) {
        let p = paths.assessment_file();
        if p.exists() {
            let _ = std::fs::remove_file(&p);
            let _ = fsync_dir(&paths.state_dir);
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HistoryEntry {
    pub transaction_id: String,
    pub result: String,
    pub version_id: String,
    pub release_counter: u64,
    pub detail: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct State {
    pub schema: u64,
    /// Anti-replay floor; monotonic, never lowered.
    pub accepted_counter: u64,
    /// Historical record of the release that set the floor.
    pub floor_record: Option<SlotRecord>,
    /// Release in the other slot available for explicit rollback.
    pub prev_good: Option<SlotRecord>,
    pub slots: Vec<SlotState>,
    pub pending: Option<Pending>,
    pub history: Vec<HistoryEntry>,
    #[serde(skip)]
    pub slots_synced: bool,
}

impl Default for State {
    fn default() -> Self {
        State {
            schema: 2,
            accepted_counter: 0,
            floor_record: None,
            prev_good: None,
            slots: Vec::new(),
            pending: None,
            history: Vec::new(),
            slots_synced: false,
        }
    }
}

// ---- schema v1 (migration source only) ----
#[derive(Debug, Deserialize)]
struct V1State {
    schema: u64,
    accepted_counter: u64,
    accepted: Option<V1Slot>,
    prev_good: Option<V1Slot>,
    pending: Option<V1Pending>,
    history: Vec<HistoryEntry>,
}
#[derive(Debug, Clone, Deserialize)]
struct V1Slot {
    version_id: String,
    usrhash: String,
    uki_entry_id: String,
    release_counter: u64,
}
#[derive(Debug, Deserialize)]
struct V1Pending {
    transaction_id: String,
    phase: String,
    manifest_sha256: String,
    release_counter: u64,
    version_id: String,
    usrhash: String,
    uki_entry_id: String,
    counted_uki_name: String,
    target: V1Target,
    prev_good: V1Slot,
    components: Vec<CompRec>,
}
#[derive(Debug, Deserialize)]
struct V1Target {
    usr_uuid: String,
    verity_uuid: String,
    usr_first_lba: u64,
    verity_first_lba: u64,
    usr_sectors: u64,
    verity_sectors: u64,
    was_staging: bool,
}

impl From<V1Slot> for SlotRecord {
    fn from(v: V1Slot) -> Self {
        SlotRecord {
            slot_id: String::new(),
            version_id: v.version_id,
            usrhash: v.usrhash,
            uki_entry_id: v.uki_entry_id,
            release_counter: v.release_counter,
        }
    }
}

fn migrate_v1(v1: V1State) -> State {
    State {
        schema: 2,
        accepted_counter: v1.accepted_counter,
        floor_record: v1.accepted.map(Into::into),
        prev_good: v1.prev_good.map(Into::into),
        slots: Vec::new(),
        slots_synced: false,
        pending: v1.pending.map(|p| Pending {
            transaction_id: p.transaction_id,
            phase: p.phase,
            manifest_sha256: p.manifest_sha256,
            release_counter: p.release_counter,
            version_id: p.version_id,
            usrhash: p.usrhash,
            uki_entry_id: p.uki_entry_id,
            counted_uki_name: p.counted_uki_name,
            target: TargetPair {
                slot_id: String::new(),
                usr_uuid: p.target.usr_uuid,
                verity_uuid: p.target.verity_uuid,
                usr_first_lba: p.target.usr_first_lba,
                verity_first_lba: p.target.verity_first_lba,
                usr_sectors: p.target.usr_sectors,
                verity_sectors: p.target.verity_sectors,
                was_staging: p.target.was_staging,
            },
            prev_good: p.prev_good.into(),
            state_schema_target: 0,
            evicted_release: None,
            components: p.components,
        }),
        history: v1.history,
    }
}

impl State {
    pub fn load(paths: &Paths) -> Result<State, String> {
        let p = paths.state_file();
        match std::fs::read(&p) {
            Ok(bytes) => {
                let probe: serde_json::Value = serde_json::from_slice(&bytes)
                    .map_err(|e| format!("state corrupt ({}): {e}", p.display()))?;
                let schema = probe.get("schema").and_then(|v| v.as_u64()).unwrap_or(0);
                match schema {
                    2 => {
                        let st: State = serde_json::from_value(probe)
                            .map_err(|e| format!("state v2 parse ({}): {e}", p.display()))?;
                        Ok(st)
                    }
                    1 => {
                        let v1: V1State = serde_json::from_value(probe)
                            .map_err(|e| format!("state v1 parse ({}): {e}", p.display()))?;
                        Ok(migrate_v1(v1))
                    }
                    other => Err(format!("unsupported state schema {other}")),
                }
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(State::default()),
            Err(e) => Err(format!("read state {}: {e}", p.display())),
        }
    }

    pub fn save_atomic(&self, paths: &Paths) -> Result<(), String> {
        std::fs::create_dir_all(&paths.state_dir).map_err(|e| format!("create state dir: {e}"))?;
        let tmp = paths
            .state_dir
            .join(format!("state.json.tmp.{}", std::process::id()));
        let data = serde_json::to_vec_pretty(self).map_err(|e| e.to_string())?;
        {
            let mut f = OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(true)
                .open(&tmp)
                .map_err(|e| format!("open state tmp: {e}"))?;
            f.write_all(&data)
                .map_err(|e| format!("write state tmp: {e}"))?;
            f.sync_all().map_err(|e| format!("fsync state tmp: {e}"))?;
        }
        std::fs::rename(&tmp, paths.state_file()).map_err(|e| format!("rename state: {e}"))?;
        fsync_dir(&paths.state_dir)?;
        Ok(())
    }

    pub fn counter_state(&self) -> CounterState {
        CounterState {
            accepted: self.accepted_counter,
            pending: self.pending.as_ref().map(|p| PendingRecord {
                counter: p.release_counter,
                manifest_sha256: hex_decode_32(&p.manifest_sha256).unwrap_or([0u8; 32]),
            }),
        }
    }

    pub fn push_history(&mut self, h: HistoryEntry) {
        self.history.push(h);
        const MAX: usize = 8;
        if self.history.len() > MAX {
            let cut = self.history.len() - MAX;
            self.history.drain(0..cut);
        }
    }

    pub fn slot(&self, slot_id: &str) -> Option<&SlotState> {
        self.slots.iter().find(|s| s.slot_id == slot_id)
    }

    pub fn slot_by_lba(&self, usr_first_lba: u64) -> Option<&SlotState> {
        self.slots.iter().find(|s| s.usr_first_lba == usr_first_lba)
    }
}

pub fn fsync_dir(path: &Path) -> Result<(), String> {
    let f = File::open(path).map_err(|e| format!("open dir {}: {e}", path.display()))?;
    f.sync_all()
        .map_err(|e| format!("fsync dir {}: {e}", path.display()))?;
    // Filesystem-wide flush (U0-6-R2): a directory fsync alone does
    // not guarantee data+FAT/indirection metadata durability on all
    // filesystems (observed: counted UKI on the FAT ESP lost its
    // contents after abrupt VM termination despite file+dir fsync
    // returning success). syncfs(2) flushes the whole superblock.
    // EINVAL (fs does not support syncfs) falls back to the fsync
    // already performed; any other error is fatal so a durable
    // phase is never reported on a failed flush.
    let rc = unsafe { libc::syncfs(f.as_raw_fd()) };
    if rc != 0 {
        let e = std::io::Error::last_os_error();
        if e.raw_os_error() != Some(libc::EINVAL) {
            return Err(format!("syncfs dir {}: {e}", path.display()));
        }
    }
    Ok(())
}

/// Exclusive non-blocking transaction lock (flock).
pub struct TxLock {
    #[allow(dead_code)]
    file: File,
}

impl TxLock {
    pub fn acquire(paths: &Paths) -> Result<TxLock, String> {
        std::fs::create_dir_all(&paths.state_dir).map_err(|e| format!("create state dir: {e}"))?;
        let f = OpenOptions::new()
            .write(true)
            .create(true)
            .open(paths.lock_file())
            .map_err(|e| format!("open lock file: {e}"))?;
        let rc = unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            return Err("transaction lock held by another updater process".to_string());
        }
        Ok(TxLock { file: f })
    }
}

use std::os::unix::io::AsRawFd;

pub fn read_file_string(path: &Path) -> Result<String, String> {
    let mut s = String::new();
    File::open(path)
        .and_then(|mut f| f.read_to_string(&mut s))
        .map_err(|e| format!("read {}: {e}", path.display()))?;
    Ok(s)
}
