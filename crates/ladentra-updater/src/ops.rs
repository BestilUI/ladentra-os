//! Transaction operations (schema v2):
//! verify/plan, stage (evict -> GPT finalize -> write -> verify),
//! publish, activate, reconcile (strong bless proof), rollback, abort,
//! health policy. Physical slot identity (GPT position) is kept separate
//! from release identity (usrhash); the inactive physical slot is reused
//! for every update and its GPT UUIDs are rewritten to the candidate's.

use crate::gpt::{self, Gpt};
use crate::paths::Paths;
use crate::state::{
    hex_encode, Assessment, CompRec, Pending, SlotRecord, SlotState, State, TargetPair, TxLock,
};
use crate::system::{self, CmdRunner, PhysicalSlot, SystemInfo};
use crate::uki;
use ladentra_update_verifier::{
    verify_bundle, ComponentName, CounterDecision, EnvironmentProfile, LocalProfile, RootfsProfile,
    TrustedKeyring, VerifiedBundle,
};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{Read, Seek, SeekFrom, Write};
use std::os::unix::fs::FileExt;
use std::path::{Path, PathBuf};

pub const PHASE_VERIFIED: &str = "verified";
pub const PHASE_EVICTING: &str = "evicting";
pub const PHASE_EVICTED: &str = "evicted";
pub const PHASE_GPT_FINALIZED: &str = "gpt-finalized";
pub const PHASE_STAGING: &str = "staging";
pub const PHASE_STAGED: &str = "staged";
pub const PHASE_PUBLISHING: &str = "publishing";
pub const PHASE_PUBLISHED: &str = "published";
pub const PHASE_ACTIVATING: &str = "activating";
pub const PHASE_ACTIVATED: &str = "activated";
pub const PHASE_BOOTED: &str = "booted";

#[derive(Debug, Clone)]
pub struct Plan {
    pub target: TargetPair,
    pub target_slot: PhysicalSlot,
    pub active_slot: PhysicalSlot,
    pub decision: CounterDecision,
    pub prev_good_current: SlotRecord,
    pub evicted_release: Option<SlotRecord>,
    pub evict_files: Vec<String>,
}

pub fn load_keyring(paths: &Paths) -> Result<TrustedKeyring, String> {
    let dir = paths.keyring_dir.clone();
    let mut kr = TrustedKeyring::new(0);
    let mut any = false;
    let rd = std::fs::read_dir(&dir).map_err(|e| format!("read keyring {}: {e}", dir.display()))?;
    for entry in rd.flatten() {
        let p = entry.path();
        if !p.is_file() {
            continue;
        }
        let text = crate::state::read_file_string(&p)?;
        let (mut kid, mut hex, mut revoked) = (None::<String>, None::<String>, false);
        for line in text.lines() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            if let Some(v) = line.strip_prefix("key_id=") {
                kid = Some(v.trim().to_string());
            } else if let Some(v) = line.strip_prefix("public_key_hex=") {
                hex = Some(v.trim().to_string());
            } else if let Some(v) = line.strip_prefix("revoked=") {
                revoked = v.trim() == "true";
            } else {
                return Err(format!("keyring file {}: unknown line", p.display()));
            }
        }
        let (kid, hex) = match (kid, hex) {
            (Some(k), Some(h)) => (k, h),
            _ => {
                return Err(format!(
                    "keyring file {}: missing key_id/public_key_hex",
                    p.display()
                ))
            }
        };
        let raw = crate::state::hex_decode_32(&hex)
            .ok_or_else(|| format!("keyring file {}: bad public key hex", p.display()))?;
        kr.add_key(&kid, raw, revoked).map_err(|e| e.to_string())?;
        any = true;
    }
    if !any {
        return Err("trusted keyring is empty".to_string());
    }
    Ok(kr)
}

pub fn local_profile(sys: &SystemInfo) -> Result<LocalProfile, String> {
    let rootfs = match sys.rootfs_profile.as_str() {
        "ext4" => RootfsProfile::Ext4,
        "btrfs" => RootfsProfile::Btrfs,
        "btrfs-zstd" => RootfsProfile::BtrfsZstd,
        other => return Err(format!("unsupported local rootfs profile {other}")),
    };
    Ok(LocalProfile {
        rootfs,
        environment: EnvironmentProfile::Console,
    })
}

pub fn verified_bundle(
    paths: &Paths,
    _runner: &dyn CmdRunner,
    bundle_dir: &Path,
    state: &State,
    sys: &SystemInfo,
) -> Result<VerifiedBundle, String> {
    let keyring = load_keyring(paths)?;
    let profile = local_profile(sys)?;
    if sys.arch != "x86-64" {
        return Err(format!("unsupported local architecture {}", sys.arch));
    }
    verify_bundle(
        bundle_dir,
        &keyring,
        &profile,
        crate::paths::LOCAL_STATE_SCHEMA,
        &state.counter_state(),
    )
    .map_err(|e| e.to_string())
}

pub fn disk_and_gpt(paths: &Paths, sys: &SystemInfo) -> Result<(PathBuf, Gpt), String> {
    let (disk, ss) = disk_path_and_sector_size(paths, sys)?;
    let f = File::open(&disk).map_err(|e| format!("open disk {}: {e}", disk.display()))?;
    let g = gpt::parse_gpt(&f, ss)?;
    Ok((disk, g))
}

fn disk_path_and_sector_size(paths: &Paths, sys: &SystemInfo) -> Result<(PathBuf, u64), String> {
    let disk = match &paths.gpt_disk_override {
        Some(p) => p.clone(),
        None => sys
            .disk_device
            .clone()
            .ok_or_else(|| "cannot determine system disk device".to_string())?,
    };
    let f = File::open(&disk).map_err(|e| format!("open disk {}: {e}", disk.display()))?;
    let ss = if paths.gpt_disk_override.is_some() {
        512
    } else {
        gpt::detect_sector_size(&f)
    };
    Ok((disk, ss))
}

/// Test-only deterministic crash injection (U0-6-R): exit 75 when
/// LAT_UPDATE_FAILPOINT exactly matches `name`. Compiled OUT of
/// release builds (`debug_assertions` off): shipped binaries contain
/// no failpoint hooks at all (U0-7A). It grants no trust/policy bypass.
#[allow(unused_variables)]
fn failpoint(name: &str) {
    #[cfg(debug_assertions)]
    if std::env::var("LAT_UPDATE_FAILPOINT").ok().as_deref() == Some(name) {
        eprintln!("FAILPOINT {name}: exiting 75");
        std::process::exit(75);
    }
}

/// Validated GPT split recovery (U0-6-R): if primary and backup GPT
/// entry arrays diverge, recover ONLY when the backup copy exactly
/// equals the entry array derived from the durable pending
/// transaction target (validated transaction evidence) patched onto
/// the primary copy. Otherwise refuse without writing. This never
/// blindly trusts the newer copy on a mounted/live-booted disk: the
/// caller (main) holds the updater lock and the decision is derived
/// from durable pending state, not from copy timestamps.
pub fn gpt_reconcile(paths: &Paths, runner: &dyn CmdRunner) -> Result<(), String> {
    let state = State::load(paths)?;
    let pending = state
        .pending
        .clone()
        .ok_or("gpt-reconcile refused: no pending transaction to validate against")?;
    let sys = system::collect(paths, runner)?;
    let (disk, ss) = disk_path_and_sector_size(paths, &sys)?;
    let f = File::open(&disk).map_err(|e| format!("open disk {}: {e}", disk.display()))?;
    let copies = gpt::parse_gpt_copies(&f, ss)?;
    if copies.primary_entries == copies.backup_entries {
        println!("GPT_CONSISTENT tx={}", pending.transaction_id);
        return Ok(());
    }
    let es = copies.entry_size as usize;
    let find_idx = |first_lba: u64| -> Option<usize> {
        (0..copies.num_entries as usize).find(|&i| {
            u64::from_le_bytes(
                copies.primary_entries[i * es + 32..i * es + 40]
                    .try_into()
                    .unwrap(),
            ) == first_lba
        })
    };
    let usr_idx = find_idx(pending.target.usr_first_lba)
        .ok_or("gpt-reconcile refused: pending target usr entry not in primary GPT")?;
    let ver_idx = find_idx(pending.target.verity_first_lba)
        .ok_or("gpt-reconcile refused: pending target verity entry not in primary GPT")?;
    let expected = gpt::patch_entries(
        &copies.primary_entries,
        copies.entry_size,
        usr_idx,
        ver_idx,
        gpt::TYPE_USR_X86_64,
        gpt::TYPE_USR_VERITY_X86_64,
        &pending.target.usr_uuid,
        &pending.target.verity_uuid,
    )?;
    if copies.backup_entries != expected {
        return Err(
            "gpt-reconcile refused: backup GPT does not match durable pending target (no validated transaction evidence; refusing to trust either copy)"
                .to_string(),
        );
    }
    gpt::write_primary_entries(
        &disk,
        ss,
        &copies.primary_header_bytes,
        copies.primary_entries_lba,
        &copies.backup_entries,
    )?;
    println!(
        "GPT_RECONCILED tx={} target_slot={} backup->primary per pending target",
        pending.transaction_id, pending.target.slot_id
    );
    Ok(())
}

fn current_slot_record(
    paths: &Paths,
    sys: &SystemInfo,
    state: &State,
    active: &PhysicalSlot,
) -> Result<SlotRecord, String> {
    let entry_id = sys
        .current_entry
        .clone()
        .ok_or_else(|| "cannot determine current boot entry".to_string())?;
    let counter = if let Some(fl) = &state.floor_record {
        if fl.usrhash == sys.active.usrhash {
            fl.release_counter
        } else if let Some(p) = &state.prev_good {
            if p.usrhash == sys.active.usrhash {
                p.release_counter
            } else {
                0
            }
        } else {
            0
        }
    } else if let Some(p) = &state.prev_good {
        if p.usrhash == sys.active.usrhash {
            p.release_counter
        } else {
            0
        }
    } else {
        0
    };
    let mut version_id = sys.running_version_id.clone();
    if version_id.is_none() {
        let uki_path = paths.esp_linux_dir.join(&entry_id);
        if let Ok(f) = File::open(&uki_path) {
            if let Ok(Some(mut osrel)) = uki::uki_osrel(&f) {
                version_id = osrel.remove("VERSION_ID");
            }
        }
    }
    let version_id = version_id.unwrap_or_else(|| {
        entry_id
            .strip_suffix(".efi")
            .unwrap_or(&entry_id)
            .to_string()
    });
    Ok(SlotRecord {
        slot_id: active.slot_id.clone(),
        version_id,
        usrhash: sys.active.usrhash.clone(),
        uki_entry_id: entry_id,
        release_counter: counter,
    })
}

fn record_matches_slot_uuids(rec: &SlotRecord, slot: &PhysicalSlot) -> bool {
    match gpt::usrhash_guids(&rec.usrhash) {
        Ok((u, v)) => u == slot.usr_uuid && v == slot.verity_uuid,
        Err(_) => false,
    }
}

/// Synchronise the persisted slot registry with the *actual* GPT layout
/// and runtime-active mapping. Runtime facts win for the active slot's
/// release identity; stored releases are carried over only when their
/// usrhash still matches the slot's current GPT UUIDs. Persists when
/// `persist` is set and anything changed (v1->v2 migration included).
/// Returns (sysinfo, gpt, physical slots, active slot).
pub fn sync_slots(
    paths: &Paths,
    runner: &dyn CmdRunner,
    state: &mut State,
    persist: bool,
) -> Result<(SystemInfo, PathBuf, Gpt, Vec<PhysicalSlot>, PhysicalSlot), String> {
    let before = serde_json::to_string(state).unwrap_or_default();
    let sys = system::collect(paths, runner)?;
    let (disk, gpt) = disk_and_gpt(paths, &sys)?;
    let physical = system::discover_slots(&gpt)?;
    let active = system::active_slot(&physical, &sys)?.clone();

    // Pool of known release records for assignment by usrhash->UUID match.
    let mut pool: Vec<SlotRecord> = Vec::new();
    if let Some(r) = &state.floor_record {
        pool.push(r.clone());
    }
    if let Some(r) = &state.prev_good {
        pool.push(r.clone());
    }
    if let Some(p) = &state.pending {
        pool.push(p.prev_good.clone());
        pool.push(SlotRecord {
            slot_id: String::new(),
            version_id: p.version_id.clone(),
            usrhash: p.usrhash.clone(),
            uki_entry_id: p.uki_entry_id.clone(),
            release_counter: p.release_counter,
        });
        if let Some(ev) = &p.evicted_release {
            pool.push(ev.clone());
        }
    }

    let mut new_slots: Vec<SlotState> = Vec::new();
    for phys in &physical {
        let mut release: Option<SlotRecord> = None;
        // Carry over stored release for this physical slot if still matching.
        if let Some(old) = state.slots.iter().find(|s| s.slot_id == phys.slot_id) {
            if let Some(rel) = &old.release {
                if record_matches_slot_uuids(rel, phys) {
                    let mut r = rel.clone();
                    r.slot_id = phys.slot_id.clone();
                    release = Some(r);
                }
            }
        }
        if release.is_none() {
            if let Some(rec) = pool.iter().find(|r| record_matches_slot_uuids(r, phys)) {
                let mut r = rec.clone();
                r.slot_id = phys.slot_id.clone();
                release = Some(r);
            }
        }
        new_slots.push(SlotState {
            slot_id: phys.slot_id.clone(),
            usr_first_lba: phys.usr_first_lba,
            verity_first_lba: phys.verity_first_lba,
            usr_sectors: phys.usr_sectors,
            verity_sectors: phys.verity_sectors,
            usr_uuid: phys.usr_uuid.clone(),
            verity_uuid: phys.verity_uuid.clone(),
            release,
        });
    }
    // Runtime truth for the active slot.
    {
        let idx = new_slots
            .iter()
            .position(|s| s.slot_id == active.slot_id)
            .unwrap();
        let needs = match &new_slots[idx].release {
            Some(r) => r.usrhash != sys.active.usrhash,
            None => true,
        };
        if needs {
            new_slots[idx].release = Some(current_slot_record(paths, &sys, state, &active)?);
        }
    }
    // Fill slot_ids on historical records by usrhash where unambiguous.
    let mut fix = |rec: &mut SlotRecord, slots: &[SlotState]| {
        if rec.slot_id.is_empty() {
            if let Some(s) = slots.iter().find(|s| {
                s.release
                    .as_ref()
                    .map(|r| r.usrhash == rec.usrhash)
                    .unwrap_or(false)
            }) {
                rec.slot_id = s.slot_id.clone();
            }
        }
    };
    if let Some(f) = &mut state.floor_record {
        fix(f, &new_slots);
    }
    if let Some(p) = &mut state.prev_good {
        fix(p, &new_slots);
    }
    if let Some(p) = &mut state.pending {
        fix(&mut p.prev_good, &new_slots);
        if p.target.slot_id.is_empty() {
            if let Some(s) = new_slots
                .iter()
                .find(|s| s.usr_first_lba == p.target.usr_first_lba)
            {
                p.target.slot_id = s.slot_id.clone();
            }
        }
        if let Some(ev) = &mut p.evicted_release {
            fix(ev, &new_slots);
        }
    }
    state.slots = new_slots;
    state.slots_synced = true;
    let after = serde_json::to_string(state).unwrap_or_default();
    if persist && after != before {
        state.save_atomic(paths)?;
    }
    Ok((sys, disk, gpt, physical, active))
}

fn usrhash_from_slot_uuids(slot: &PhysicalSlot) -> Option<String> {
    // Only meaningful for final-typed slots whose UUIDs are usrhash halves.
    let u: String = slot.usr_uuid.chars().filter(|c| *c != '-').collect();
    let v: String = slot.verity_uuid.chars().filter(|c| *c != '-').collect();
    if u.len() == 32 && v.len() == 32 {
        Some(format!("{}{}", u.to_lowercase(), v.to_lowercase()))
    } else {
        None
    }
}

/// Scan ESP for UKI files owned by the evicted release (by cmdline usrhash
/// or entry-id patterns), validating ownership. Returns names slated for
/// removal. Fails closed on ambiguous ownership.
fn scan_eviction_files(
    paths: &Paths,
    sys: &SystemInfo,
    pending: &Pending,
    target_slot: &PhysicalSlot,
) -> Result<Vec<String>, String> {
    let evicted = pending.evicted_release.clone();
    let mut evicted_hashes: Vec<String> = Vec::new();
    if let Some(ev) = &evicted {
        evicted_hashes.push(ev.usrhash.clone());
    }
    if let Some(h) = usrhash_from_slot_uuids(target_slot) {
        // Only counts if the slot is final-typed (UUIDs are usrhash halves).
        if target_slot.usr_type == gpt::TYPE_USR_X86_64
            && target_slot.verity_type == gpt::TYPE_USR_VERITY_X86_64
            && !evicted_hashes.contains(&h)
        {
            evicted_hashes.push(h);
        }
    }
    let protected: Vec<String> = vec![
        sys.current_entry.clone().unwrap_or_default(),
        pending.prev_good.uki_entry_id.clone(),
        pending.uki_entry_id.clone(),
        pending.counted_uki_name.clone(),
    ];
    let mut slated: Vec<String> = Vec::new();
    let rd = std::fs::read_dir(&paths.esp_linux_dir).map_err(|e| format!("read ESP dir: {e}"))?;
    for entry in rd.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if !name.ends_with(".efi") {
            continue;
        }
        // The candidate's own UKI files are never eviction targets
        // (relevant when re-planning at activate/resume time).
        if name == pending.uki_entry_id || name == pending.counted_uki_name {
            continue;
        }
        let path = entry.path();
        let cmd_hash: Option<String> = File::open(&path).ok().and_then(|f| {
            uki::uki_cmdline(&f).ok().and_then(|toks| {
                toks.iter()
                    .find_map(|t| t.strip_prefix("usrhash=").map(|s| s.to_string()))
            })
        });
        let mut owned = false;
        if let Some(ch) = &cmd_hash {
            if evicted_hashes.contains(ch) {
                owned = true;
            }
        }
        if let Some(ev) = &evicted {
            if name == ev.uki_entry_id || name.starts_with(&format!("ladentra-{}+", ev.version_id))
            {
                owned = true;
            }
        }
        if !owned {
            continue;
        }
        // Ownership validation before slated removal.
        if protected.contains(&name) {
            return Err(format!(
                "ambiguous ownership: protected UKI {name} matches eviction pattern"
            ));
        }
        if let Some(ch) = &cmd_hash {
            // A different-basename file sharing the candidate's usrhash is
            // the evicted predecessor release (respins share usrhash);
            // candidate-owned basenames are already protected above.
            if *ch == sys.active.usrhash {
                return Err(format!(
                    "ambiguous ownership: UKI {name} cmdline usrhash {ch} is the active release"
                ));
            }
        }
        slated.push(name);
    }
    slated.sort();
    Ok(slated)
}

/// Highest numeric managed-state schema readable by previous-release
/// (original v1/v2) readers. Proven empirically against the unmodified
/// U0-5 staging binaries (U0-5-R2, re-qualified in U0-6): they accept
/// numeric schema <= 2 and reject 3 with or without `format_rev`.
pub const PREVIOUS_READER_MAX_NUMERIC_SCHEMA: u64 = 2;
/// Highest effective format reachable in a rollback-compatible way:
/// effective revisions above the numeric ceiling are carried only in
/// the additive `format_rev` field while numeric schema stays <= 2.
pub const MAX_ROLLBACK_COMPATIBLE_FORMAT: u64 = 3;

/// Preflight invariant (U0-6), evaluated in `build_plan` before any
/// pending/GPT/ESP/EFI/managed-state mutation: a candidate transition
/// is destructive-migration-safe only if ALL of the following hold on
/// the ACTUAL current state (not merely the signed flag):
/// - signed manifest verified (done by caller), profile matches local,
///   `rollback_compatible_with_previous == true` (verifier-enforced);
/// - target format is rollback-compatible by construction
///   (<= MAX_ROLLBACK_COMPATIBLE_FORMAT, so numeric schema stays
///   readable by previous-release readers);
/// - no migration journal is in flight;
/// - if a managed file exists: numeric schema <= previous-reader max,
///   `format_rev` (when present) is an integer, and the effective
///   format lies within [state_schema_min_readable, target].
/// Absence of a managed file is allowed here (fresh state); the boot
/// assess gate then requires the candidate migration to have produced
/// a readable, target-matching file before bless.
/// Actual previous-release gate capability (U0-6-R2): presence of
/// files alone is not enough. Require (a) the gate unit with the real
/// ExecStart and RequiredBy graph, (b) the boot-complete requires
/// link resolving to that unit, (c) the helper script present and
/// owner-executable. Anything else is treated as "gate not provided
/// by the running release" and the migration is refused pre-mutation.
fn gate_capability_ok(paths: &Paths) -> bool {
    let unit_text = match crate::state::read_file_string(&paths.gate_unit_file) {
        Ok(t) => t,
        Err(_) => return false,
    };
    if !unit_text.contains("ExecStart=/opt/ladentra/state-gate.sh")
        || !unit_text.contains("RequiredBy=boot-complete.target")
        || !unit_text.contains("Before=basic.target")
    {
        return false;
    }
    let link_target = match std::fs::canonicalize(&paths.gate_requires_link) {
        Ok(p) => p,
        Err(_) => return false,
    };
    let unit_canon = match std::fs::canonicalize(&paths.gate_unit_file) {
        Ok(p) => p,
        Err(_) => return false,
    };
    if link_target != unit_canon {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        match std::fs::metadata(&paths.gate_script_file) {
            Ok(md) => md.permissions().mode() & 0o100 != 0,
            Err(_) => false,
        }
    }
    #[cfg(not(unix))]
    {
        paths.gate_script_file.exists()
    }
}

fn preflight_managed_state_compat(paths: &Paths, bundle: &VerifiedBundle) -> Result<(), String> {
    let m = bundle.manifest();
    let sc = &m.state_compatibility;
    // U0-6-R actual previous-release capability: the shared state-gate
    // service must already be installed by the running release (via
    // bootstrap into the writable root, which persists across slots).
    // Without it, a crashed candidate migration could leave a journal
    // that supported writers on previous-good cannot safely resolve,
    // so the transition is refused before any mutation. A signed flag
    // or target<=3 alone is not capability evidence.
    if !gate_capability_ok(paths) {
        return Err(format!(
            "preflight: state-gate capability not verified in running release (unit {} / link {} / script {}); unsupported migration path",
            paths.gate_unit_file.display(),
            paths.gate_requires_link.display(),
            paths.gate_script_file.display()
        ));
    }
    if sc.state_schema_target > MAX_ROLLBACK_COMPATIBLE_FORMAT {
        return Err(format!(
            "preflight: state_schema_target {} has no rollback-compatible format (max {MAX_ROLLBACK_COMPATIBLE_FORMAT})",
            sc.state_schema_target
        ));
    }
    if paths.managed_journal_file().exists() {
        return Err(
            "preflight: migration journal present (resolve recovery before installing)".to_string(),
        );
    }
    let p = paths.managed_state_file();
    if !p.exists() {
        return Ok(());
    }
    let text = crate::state::read_file_string(&p)
        .map_err(|e| format!("preflight: managed state unreadable: {e}"))?;
    let v: serde_json::Value =
        serde_json::from_str(&text).map_err(|e| format!("preflight: managed state parse: {e}"))?;
    let mschema = v
        .get("schema")
        .and_then(|s| s.as_u64())
        .ok_or("preflight: managed state has no integer schema")?;
    if mschema > PREVIOUS_READER_MAX_NUMERIC_SCHEMA {
        return Err(format!(
            "preflight: managed numeric schema {mschema} > {PREVIOUS_READER_MAX_NUMERIC_SCHEMA} (unreadable by previous-release readers; rollback already broken)"
        ));
    }
    let effective = match v.get("format_rev") {
        Some(f) => f
            .as_u64()
            .ok_or("preflight: managed state format_rev is not an integer")?,
        None => mschema,
    };
    if effective < sc.state_schema_min_readable || effective > sc.state_schema_target {
        return Err(format!(
            "preflight: managed effective format {effective} (schema {mschema}) outside candidate range [min {}, target {}]",
            sc.state_schema_min_readable, sc.state_schema_target
        ));
    }
    Ok(())
}

pub fn build_plan(
    paths: &Paths,
    sys: &SystemInfo,
    physical: &[PhysicalSlot],
    active: &PhysicalSlot,
    state: &State,
    bundle: &VerifiedBundle,
) -> Result<Plan, String> {
    let m = bundle.manifest();
    let decision = bundle.decision();
    preflight_managed_state_compat(paths, bundle)?;
    if sys.arch != "x86-64" || m.architecture != sys.arch {
        return Err(format!(
            "architecture mismatch: bundle {} local {}",
            m.architecture, sys.arch
        ));
    }
    let resuming = matches!(decision, CounterDecision::ResumePending);
    // Duplicate-release checks are sha-aware: same usrhash with a
    // *different* UKI (e.g. a fault-injection respin) is a distinct
    // candidate gated by the release counter; identical usrhash+UKI is
    // a true duplicate of the running / previous-good release.
    let uki_sha = hex_encode(bundle.component(ComponentName::LadentraEfi).sha256());
    let uki_file_sha =
        |entry_id: &str| -> Option<String> { hash_file(&paths.esp_linux_dir.join(entry_id)).ok() };
    if m.usrhash == sys.active.usrhash && !resuming {
        if let Some(cur) = &sys.current_entry {
            if uki_file_sha(cur).as_deref() == Some(uki_sha.as_str()) {
                return Err("candidate duplicates the active release (usrhash+UKI)".into());
            }
        } else {
            return Err("candidate usrhash duplicates the active slot".into());
        }
    }
    if !resuming {
        if let Some(pg) = &state.prev_good {
            if pg.usrhash == m.usrhash {
                if let Some(s) = state.slot(&pg.slot_id) {
                    if s.release
                        .as_ref()
                        .map(|r| r.usrhash == pg.usrhash)
                        .unwrap_or(false)
                        && uki_file_sha(&pg.uki_entry_id).as_deref() == Some(uki_sha.as_str())
                    {
                        return Err(
                            "candidate duplicates the previous-good release (usrhash+UKI)".into(),
                        );
                    }
                }
            }
        }
    }
    // UKI consistency.
    let uki_file = bundle
        .component(ComponentName::LadentraEfi)
        .file()
        .try_clone()
        .map_err(|e| format!("clone uki fd: {e}"))?;
    let osrel =
        uki::uki_osrel(&uki_file)?.ok_or_else(|| "UKI has no .osrel section".to_string())?;
    let osrel_version = osrel
        .get("VERSION_ID")
        .ok_or_else(|| "UKI .osrel has no VERSION_ID (production path requires it)".to_string())?;
    if *osrel_version != m.version_id {
        return Err(format!(
            "UKI .osrel VERSION_ID {osrel_version} != manifest version_id {}",
            m.version_id
        ));
    }
    let cmdline = uki::uki_cmdline(&uki_file)?;
    let cmd_hashes: Vec<&String> = cmdline
        .iter()
        .filter(|t| t.starts_with("usrhash="))
        .collect();
    if cmd_hashes.len() != 1 || cmd_hashes[0] != &format!("usrhash={}", m.usrhash) {
        return Err(format!(
            "UKI .cmdline usrhash tokens {:?} != manifest usrhash {}",
            cmd_hashes.iter().map(|s| s.as_str()).collect::<Vec<_>>(),
            m.usrhash
        ));
    }
    // Target = the other physical slot.
    let target_slot = physical
        .iter()
        .find(|s| s.slot_id != active.slot_id)
        .ok_or("no inactive physical slot found")?
        .clone();
    if physical
        .iter()
        .filter(|s| s.slot_id != active.slot_id)
        .count()
        != 1
    {
        return Err("ambiguous slot layout: not exactly one inactive slot".into());
    }
    let usr_size = bundle.component(ComponentName::UsrErofs).size_bytes();
    let ver_size = bundle.component(ComponentName::UsrVerity).size_bytes();
    let ss = 512u64; // sizes are compared in bytes via sectors from GPT (512-sector images; checked again against actual GPT in stage)
    let _ = ss;
    // Capacity check uses GPT sector size through slot sectors recorded in sectors;
    // byte capacity = sectors * 512 for the qualified 512b-sector layouts.
    if target_slot.usr_sectors * 512 < usr_size || target_slot.verity_sectors * 512 < ver_size {
        return Err("candidate components do not fit inactive slot partitions".into());
    }
    let (want_u, want_v) = gpt::usrhash_guids(&m.usrhash)?;
    let needs_finalize = target_slot.usr_type != gpt::TYPE_USR_X86_64
        || target_slot.verity_type != gpt::TYPE_USR_VERITY_X86_64
        || target_slot.usr_uuid != want_u
        || target_slot.verity_uuid != want_v;
    let target = TargetPair {
        slot_id: target_slot.slot_id.clone(),
        usr_uuid: want_u,
        verity_uuid: want_v,
        usr_first_lba: target_slot.usr_first_lba,
        verity_first_lba: target_slot.verity_first_lba,
        usr_sectors: target_slot.usr_sectors,
        verity_sectors: target_slot.verity_sectors,
        was_staging: needs_finalize,
    };
    // ESP checks.
    let prev_good_current = current_slot_record(paths, sys, state, active)?;
    if !sys
        .esp_entries
        .iter()
        .any(|e| e == &prev_good_current.uki_entry_id)
    {
        return Err(format!(
            "current UKI {} missing on ESP",
            prev_good_current.uki_entry_id
        ));
    }
    let entry_id = entry_id_for(&m.version_id);
    let counted_name = counted_name_for(&m.version_id);
    if !resuming {
        if sys.esp_entries.iter().any(|e| e == &entry_id) {
            // May still be the evicted release's file with a *different*
            // version: entry_id derives from candidate version, so a file
            // with this name is an entry-id collision -> fail closed.
            return Err(format!(
                "ESP already contains entry {entry_id} (duplicate entry id)"
            ));
        }
        if sys.esp_entries.iter().any(|e| e == &counted_name) {
            return Err(format!(
                "ESP already contains counted entry {counted_name} without pending transaction"
            ));
        }
    }
    let uki_size = bundle.component(ComponentName::LadentraEfi).size_bytes();
    if sys.esp_free_bytes < uki_size + 1024 * 1024 {
        return Err("insufficient ESP free space for candidate UKI".into());
    }
    // Eviction scan (read-only): determines files to decommission and
    // validates ownership before any pending/destructive step.
    let evicted_release = state
        .slot(&target_slot.slot_id)
        .and_then(|s| s.release.clone());
    let probe_pending = Pending {
        transaction_id: String::new(),
        phase: String::new(),
        manifest_sha256: String::new(),
        release_counter: m.release_counter,
        version_id: m.version_id.clone(),
        usrhash: m.usrhash.clone(),
        uki_entry_id: entry_id.clone(),
        counted_uki_name: counted_name.clone(),
        target: target.clone(),
        prev_good: prev_good_current.clone(),
        state_schema_target: 0,
        evicted_release: evicted_release.clone(),
        components: Vec::new(),
    };
    let evict_files = scan_eviction_files(paths, sys, &probe_pending, &target_slot)?;
    Ok(Plan {
        target,
        target_slot,
        active_slot: active.clone(),
        decision,
        prev_good_current,
        evicted_release,
        evict_files,
    })
}

pub fn counted_name_for(version_id: &str) -> String {
    format!("ladentra-{version_id}+3-0.efi")
}

pub fn entry_id_for(version_id: &str) -> String {
    format!("ladentra-{version_id}.efi")
}

fn save_pending(paths: &Paths, state: &mut State) -> Result<(), String> {
    state.save_atomic(paths)
}

pub fn begin_or_resume(
    paths: &Paths,
    state: &mut State,
    bundle: &VerifiedBundle,
    plan: &Plan,
) -> Result<Pending, String> {
    let m = bundle.manifest();
    match plan.decision {
        CounterDecision::ResumePending => {
            let p = state
                .pending
                .clone()
                .ok_or("resume decision without pending state")?;
            if p.release_counter != m.release_counter
                || p.manifest_sha256 != hex_encode(bundle.manifest_sha256())
            {
                return Err("pending transaction does not match bundle digest".into());
            }
            Ok(p)
        }
        CounterDecision::NewInstall => {
            if state.pending.is_some() {
                return Err("pending transaction already exists".into());
            }
            // A stale assessment from a previous transaction/boot must
            // never satisfy this transaction's acceptance proof.
            Assessment::delete(paths);
            let p = Pending {
                transaction_id: format!(
                    "tx-{}-{}",
                    m.release_counter,
                    &hex_encode(bundle.manifest_sha256())[..12]
                ),
                phase: PHASE_VERIFIED.to_string(),
                manifest_sha256: hex_encode(bundle.manifest_sha256()),
                release_counter: m.release_counter,
                version_id: m.version_id.clone(),
                usrhash: m.usrhash.clone(),
                uki_entry_id: entry_id_for(&m.version_id),
                counted_uki_name: counted_name_for(&m.version_id),
                target: plan.target.clone(),
                prev_good: plan.prev_good_current.clone(),
                state_schema_target: m.state_compatibility.state_schema_target,
                evicted_release: plan.evicted_release.clone(),
                components: m
                    .components
                    .iter()
                    .map(|c| CompRec {
                        name: c.name.clone(),
                        size_bytes: c.size_bytes,
                        sha256: c.sha256.clone(),
                    })
                    .collect(),
            };
            state.pending = Some(p.clone());
            save_pending(paths, state)?;
            Ok(p)
        }
    }
}

/// Stream a verified component to a target file/device, hashing the bytes
/// actually written; fsync;then hash the read-back prefix.
pub fn write_component(
    src: &File,
    dst_path: &Path,
    expected_size: u64,
    expected_sha: &str,
) -> Result<String, String> {
    let mut s = src
        .try_clone()
        .map_err(|e| format!("clone component fd: {e}"))?;
    s.seek(SeekFrom::Start(0))
        .map_err(|e| format!("seek component: {e}"))?;
    write_component_from(&mut s, dst_path, expected_size, expected_sha)
}

pub fn write_component_from<R: Read + Seek>(
    s: &mut R,
    dst_path: &Path,
    expected_size: u64,
    expected_sha: &str,
) -> Result<String, String> {
    s.seek(SeekFrom::Start(0))
        .map_err(|e| format!("seek component: {e}"))?;
    let mut d = OpenOptions::new()
        .read(true)
        .write(true)
        .open(dst_path)
        .map_err(|e| format!("open target {}: {e}", dst_path.display()))?;
    d.seek(SeekFrom::Start(0))
        .map_err(|e| format!("seek target: {e}"))?;
    let mut hasher = Sha256::new();
    let mut total: u64 = 0;
    let mut buf = vec![0u8; 1024 * 1024];
    loop {
        let n = s
            .read(&mut buf)
            .map_err(|e| format!("read component: {e}"))?;
        if n == 0 {
            break;
        }
        total += n as u64;
        if total > expected_size {
            return Err(format!(
                "component stream exceeds manifest size {expected_size}"
            ));
        }
        hasher.update(&buf[..n]);
        d.write_all(&buf[..n])
            .map_err(|e| format!("write target: {e}"))?;
    }
    if total != expected_size {
        return Err(format!(
            "component short stream: {total} != {expected_size}"
        ));
    }
    let digest = hex_encode(&hasher.finalize());
    if digest != expected_sha {
        return Err(format!(
            "component mutated during write: stream sha {digest} != manifest {expected_sha}"
        ));
    }
    d.sync_all().map_err(|e| format!("fsync target: {e}"))?;
    let mut rb = File::open(dst_path).map_err(|e| format!("open target readback: {e}"))?;
    let mut h2 = Sha256::new();
    let mut remaining = expected_size;
    let mut buf2 = vec![0u8; 1024 * 1024];
    while remaining > 0 {
        let want = std::cmp::min(remaining, buf2.len() as u64) as usize;
        let n = rb
            .read(&mut buf2[..want])
            .map_err(|e| format!("readback: {e}"))?;
        if n == 0 {
            return Err("readback short".to_string());
        }
        h2.update(&buf2[..n]);
        remaining -= n as u64;
    }
    let rb_digest = hex_encode(&h2.finalize());
    if rb_digest != expected_sha {
        return Err(format!("readback mismatch: {rb_digest} != {expected_sha}"));
    }
    Ok(digest)
}

pub fn hash_file(path: &Path) -> Result<String, String> {
    let mut f = File::open(path).map_err(|e| format!("open {}: {e}", path.display()))?;
    let mut h = Sha256::new();
    let mut buf = vec![0u8; 1024 * 1024];
    loop {
        let n = f
            .read(&mut buf)
            .map_err(|e| format!("read {}: {e}", path.display()))?;
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    Ok(hex_encode(&h.finalize()))
}

fn hash_device_prefix(path: &Path, size: u64) -> Result<String, String> {
    let mut f = File::open(path).map_err(|e| format!("open {}: {e}", path.display()))?;
    let mut h = Sha256::new();
    let mut remaining = size;
    let mut buf = vec![0u8; 1024 * 1024];
    while remaining > 0 {
        let want = std::cmp::min(remaining, buf.len() as u64) as usize;
        let n = f
            .read(&mut buf[..want])
            .map_err(|e| format!("read {}: {e}", path.display()))?;
        if n == 0 {
            return Err("short read on device".to_string());
        }
        h.update(&buf[..n]);
        remaining -= n as u64;
    }
    Ok(hex_encode(&h.finalize()))
}

fn invalidate_target_dev(path: &Path) -> Result<(), String> {
    let mut f = OpenOptions::new()
        .write(true)
        .open(path)
        .map_err(|e| format!("open target for invalidate {}: {e}", path.display()))?;
    f.write_all_at(&[0u8; 4096], 0)
        .map_err(|e| format!("invalidate write: {e}"))?;
    f.sync_all().map_err(|e| format!("fsync invalidate: {e}"))?;
    Ok(())
}

pub fn rescan_partition_table(
    paths: &Paths,
    runner: &dyn CmdRunner,
    disk: &Path,
    target: &TargetPair,
) -> Result<(), String> {
    let disk_s = disk.to_string_lossy().to_string();
    match runner.run("partx", &["-u", &disk_s]) {
        Ok(_) => {}
        Err(e1) => {
            use std::os::unix::io::AsRawFd;
            let f = OpenOptions::new()
                .read(true)
                .open(disk)
                .map_err(|e| format!("partx failed ({e1}); open disk for BLKRRPART: {e}"))?;
            const BLKRRPART: libc::c_ulong = 0x125F;
            let rc = unsafe { libc::ioctl(f.as_raw_fd(), BLKRRPART) };
            if rc != 0 {
                return Err(format!(
                    "partition rescan failed: partx: {e1}; BLKRRPART errno {}",
                    std::io::Error::last_os_error()
                ));
            }
        }
    }
    let u_link = system::device_for_uuid(paths, &target.usr_uuid.to_lowercase());
    let v_link = system::device_for_uuid(paths, &target.verity_uuid.to_lowercase());
    for _ in 0..50 {
        if u_link.exists() && v_link.exists() {
            return Ok(());
        }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
    Err(format!(
        "by-partuuid links for converted pair did not appear after rescan ({} / {})",
        u_link.display(),
        v_link.display()
    ))
}

/// Decommission the evicted release's UKI(s): validate ownership, move
/// Preferred/OneShot away from any slated entry, remove files, fsync ESP.
fn decommission_evicted(
    paths: &Paths,
    runner: &dyn CmdRunner,
    sys: &SystemInfo,
    pending: &Pending,
    target_slot: &PhysicalSlot,
) -> Result<Vec<String>, String> {
    let slated = scan_eviction_files(paths, sys, pending, target_slot)?;
    if slated.is_empty() {
        return Ok(slated);
    }
    // Preferred protection.
    let preferred = system::read_efivar_string(paths, "LoaderEntryPreferred").unwrap_or_default();
    if slated.contains(&preferred) {
        let running_entry = sys
            .current_entry
            .clone()
            .ok_or("cannot determine running entry to protect Preferred")?;
        runner.run("bootctl", &["set-preferred", &running_entry])?;
        let got = system::read_efivar_string(paths, "LoaderEntryPreferred");
        if got.as_deref() != Some(running_entry.as_str()) {
            return Err(format!(
                "Preferred protection readback {:?} != {running_entry}",
                got
            ));
        }
        eprintln!("evict: Preferred moved from {preferred} to running {running_entry}");
    }
    let oneshot = system::read_efivar_string(paths, "LoaderBootOneshot").unwrap_or_default();
    if slated.contains(&oneshot) {
        let p = paths.efivar_path("LoaderBootOneshot");
        std::fs::remove_file(&p).map_err(|e| format!("remove LoaderBootOneshot: {e}"))?;
        eprintln!("evict: OneShot cleared ({oneshot})");
    }
    for name in &slated {
        let fp = paths.esp_linux_dir.join(name);
        std::fs::remove_file(&fp).map_err(|e| format!("remove evicted UKI {name}: {e}"))?;
        eprintln!("evict: removed {name}");
    }
    crate::state::fsync_dir(&paths.esp_linux_dir)?;
    Ok(slated)
}

pub fn stage_transaction(
    paths: &Paths,
    runner: &dyn CmdRunner,
    state: &mut State,
    bundle: &VerifiedBundle,
    sys: &SystemInfo,
) -> Result<(), String> {
    let pending = state
        .pending
        .clone()
        .ok_or("no pending transaction to stage")?;
    // Re-derive physical slots and active slot from current GPT/runtime.
    let (disk, g) = disk_and_gpt(paths, sys)?;
    let physical = system::discover_slots(&g)?;
    let active = system::active_slot(&physical, sys)?.clone();
    if pending.target.slot_id == active.slot_id {
        return Err(format!(
            "refusing to write active slot {} (target slot)",
            active.slot_id
        ));
    }
    let target_slot = physical
        .iter()
        .find(|s| s.slot_id == pending.target.slot_id)
        .ok_or_else(|| {
            format!(
                "target slot {} not found in current GPT",
                pending.target.slot_id
            )
        })?
        .clone();
    if target_slot.usr_first_lba != pending.target.usr_first_lba
        || target_slot.verity_first_lba != pending.target.verity_first_lba
    {
        return Err("target slot position changed since plan (ambiguous GPT)".into());
    }
    let usr_dev = system::device_for_uuid(paths, &pending.target.usr_uuid.to_lowercase());
    let ver_dev = system::device_for_uuid(paths, &pending.target.verity_uuid.to_lowercase());

    // 1) Eviction (idempotent) unless already past it.
    let phase = pending.phase.clone();
    if !matches!(
        phase.as_str(),
        PHASE_GPT_FINALIZED
            | PHASE_STAGING
            | PHASE_STAGED
            | PHASE_PUBLISHING
            | PHASE_PUBLISHED
            | PHASE_ACTIVATING
            | PHASE_ACTIVATED
            | PHASE_BOOTED
    ) {
        {
            let p = state.pending.as_mut().unwrap();
            p.phase = PHASE_EVICTING.to_string();
            save_pending(paths, state)?;
        }
        decommission_evicted(paths, runner, sys, &pending, &target_slot)?;
        if let Some(s) = state
            .slots
            .iter_mut()
            .find(|s| s.slot_id == pending.target.slot_id)
        {
            s.release = None;
        }
        let p = state.pending.as_mut().unwrap();
        p.phase = PHASE_EVICTED.to_string();
        save_pending(paths, state)?;
    }

    // 2) GPT finalization for the target slot (idempotent by re-inspection).
    let needs_finalize = target_slot.usr_type != gpt::TYPE_USR_X86_64
        || target_slot.verity_type != gpt::TYPE_USR_VERITY_X86_64
        || target_slot.usr_uuid != pending.target.usr_uuid
        || target_slot.verity_uuid != pending.target.verity_uuid;
    if needs_finalize {
        eprintln!(
            "gpt: finalizing slot {} entries {}/{} to candidate usrhash UUIDs",
            target_slot.slot_id, target_slot.usr_index, target_slot.verity_index
        );
        gpt::convert_staging_pair(
            &disk,
            &g,
            target_slot.usr_index,
            target_slot.verity_index,
            &pending.target.usr_uuid,
            &pending.target.verity_uuid,
        )?;
        rescan_partition_table(paths, runner, &disk, &pending.target)?;
    }
    if state.pending.as_ref().unwrap().phase != PHASE_GPT_FINALIZED
        && state.pending.as_ref().unwrap().phase != PHASE_STAGING
        && state.pending.as_ref().unwrap().phase != PHASE_STAGED
    {
        state.pending.as_mut().unwrap().phase = PHASE_GPT_FINALIZED.to_string();
        save_pending(paths, state)?;
    }

    // 3) Writes (skip if already staged and readback still verifies).
    let usr_comp = bundle.component(ComponentName::UsrErofs);
    let ver_comp = bundle.component(ComponentName::UsrVerity);
    let already_staged = state.pending.as_ref().unwrap().phase == PHASE_STAGED;
    let mut skip_write = false;
    if already_staged {
        if hash_device_prefix(&usr_dev, usr_comp.size_bytes())
            .ok()
            .as_deref()
            == Some(hex_encode(usr_comp.sha256()).as_str())
            && hash_device_prefix(&ver_dev, ver_comp.size_bytes())
                .ok()
                .as_deref()
                == Some(hex_encode(ver_comp.sha256()).as_str())
        {
            skip_write = true;
        }
    }
    if !skip_write {
        state.pending.as_mut().unwrap().phase = PHASE_STAGING.to_string();
        save_pending(paths, state)?;
        invalidate_target_dev(&usr_dev)?;
        invalidate_target_dev(&ver_dev)?;
        write_component(
            usr_comp.file(),
            &usr_dev,
            usr_comp.size_bytes(),
            &hex_encode(usr_comp.sha256()),
        )?;
        write_component(
            ver_comp.file(),
            &ver_dev,
            ver_comp.size_bytes(),
            &hex_encode(ver_comp.sha256()),
        )?;
    }
    runner.run(
        "veritysetup",
        &[
            "verify",
            &usr_dev.to_string_lossy(),
            &ver_dev.to_string_lossy(),
            &pending.usrhash,
        ],
    )?;
    // Record slot contents (physically present + verified, not yet accepted).
    if let Some(s) = state
        .slots
        .iter_mut()
        .find(|s| s.slot_id == pending.target.slot_id)
    {
        s.usr_uuid = pending.target.usr_uuid.clone();
        s.verity_uuid = pending.target.verity_uuid.clone();
        s.release = Some(SlotRecord {
            slot_id: pending.target.slot_id.clone(),
            version_id: pending.version_id.clone(),
            usrhash: pending.usrhash.clone(),
            uki_entry_id: pending.uki_entry_id.clone(),
            release_counter: pending.release_counter,
        });
    }
    state.pending.as_mut().unwrap().phase = PHASE_STAGED.to_string();
    save_pending(paths, state)?;
    Ok(())
}

pub fn publish_transaction(
    paths: &Paths,
    state: &mut State,
    bundle: &VerifiedBundle,
) -> Result<(), String> {
    let pending = state
        .pending
        .clone()
        .ok_or("no pending transaction to publish")?;
    let counted_path = paths.esp_linux_dir.join(&pending.counted_uki_name);
    let uki_comp = bundle.component(ComponentName::LadentraEfi);
    let expected = hex_encode(uki_comp.sha256());
    if counted_path.exists() {
        let got = hash_file(&counted_path)?;
        if got == expected {
            let p = state.pending.as_mut().unwrap();
            p.phase = PHASE_PUBLISHED.to_string();
            save_pending(paths, state)?;
            return Ok(());
        }
        if pending.phase == PHASE_PUBLISHED
            || pending.phase == PHASE_ACTIVATING
            || pending.phase == PHASE_ACTIVATED
        {
            return Err(format!(
                "counted UKI {} exists with wrong digest (post-publish corruption)",
                counted_path.display()
            ));
        }
        eprintln!(
            "publish: removing stale counted UKI with wrong digest {}",
            counted_path.display()
        );
        std::fs::remove_file(&counted_path)
            .map_err(|e| format!("remove stale counted UKI: {e}"))?;
        crate::state::fsync_dir(&paths.esp_linux_dir)?;
    }
    {
        let p = state.pending.as_mut().unwrap();
        p.phase = PHASE_PUBLISHING.to_string();
        save_pending(paths, state)?;
    }
    if let Ok(rd) = std::fs::read_dir(&paths.esp_linux_dir) {
        for e in rd.flatten() {
            let name = e.file_name().to_string_lossy().to_string();
            if name.starts_with(&format!(".{}.tmp", pending.uki_entry_id)) {
                let _ = std::fs::remove_file(e.path());
            }
        }
    }
    let tmp_name = format!(".{}.tmp-{}", pending.uki_entry_id, std::process::id());
    let tmp_path = paths.esp_linux_dir.join(&tmp_name);
    {
        let mut s = uki_comp
            .file()
            .try_clone()
            .map_err(|e| format!("clone uki fd: {e}"))?;
        s.seek(SeekFrom::Start(0))
            .map_err(|e| format!("seek uki: {e}"))?;
        let mut d = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&tmp_path)
            .map_err(|e| format!("create ESP temp UKI: {e}"))?;
        std::io::copy(&mut s, &mut d).map_err(|e| format!("copy UKI to ESP: {e}"))?;
        d.sync_all()
            .map_err(|e| format!("fsync ESP temp UKI: {e}"))?;
    }
    failpoint("publish-before-rename");
    std::fs::rename(&tmp_path, &counted_path).map_err(|e| format!("rename counted UKI: {e}"))?;
    crate::state::fsync_dir(&paths.esp_linux_dir)?;
    failpoint("publish-after-rename");
    let got = hash_file(&counted_path)?;
    if got != expected {
        return Err(format!(
            "counted UKI readback digest {got} != expected {expected}"
        ));
    }
    let p = state.pending.as_mut().unwrap();
    p.phase = PHASE_PUBLISHED.to_string();
    save_pending(paths, state)?;
    Ok(())
}

fn ensure_loader_default(paths: &Paths, prev_entry: &str) -> Result<(), String> {
    let conf = &paths.loader_conf;
    let text = crate::state::read_file_string(conf)?;
    let mut lines: Vec<String> = text.lines().map(|l| l.to_string()).collect();
    let mut patched = false;
    for line in lines.iter_mut() {
        let t = line.trim();
        if t.starts_with("default ") || t.starts_with("default\t") {
            let cur = t.split_whitespace().nth(1).unwrap_or("");
            if cur != prev_entry {
                *line = format!("default {prev_entry}");
                patched = true;
            }
            break;
        }
    }
    if !lines.iter().any(|l| l.trim_start().starts_with("default ")) && !patched {
        lines.push(format!("default {prev_entry}"));
        patched = true;
    }
    if !patched {
        return Ok(());
    }
    let dir = conf.parent().ok_or("loader.conf has no parent dir")?;
    let tmp = dir.join("loader.conf.tmp");
    {
        let mut f = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(&tmp)
            .map_err(|e| format!("write loader.conf tmp: {e}"))?;
        f.write_all(lines.join("\n").as_bytes())
            .map_err(|e| format!("write loader.conf tmp: {e}"))?;
        f.write_all(b"\n").ok();
        f.sync_all()
            .map_err(|e| format!("fsync loader.conf tmp: {e}"))?;
    }
    std::fs::rename(&tmp, conf).map_err(|e| format!("rename loader.conf: {e}"))?;
    crate::state::fsync_dir(dir)?;
    Ok(())
}

pub fn activate_transaction(
    paths: &Paths,
    runner: &dyn CmdRunner,
    state: &mut State,
    bundle: &VerifiedBundle,
    reboot: bool,
) -> Result<(), String> {
    if state.pending.is_none() {
        return Err("no pending transaction to activate".into());
    }
    publish_transaction(paths, state, bundle)?;
    let pending = state.pending.clone().unwrap();
    let counted_path = paths.esp_linux_dir.join(&pending.counted_uki_name);
    if !counted_path.exists() {
        return Err("counted UKI missing at activation".into());
    }
    if !paths
        .esp_linux_dir
        .join(&pending.prev_good.uki_entry_id)
        .exists()
    {
        return Err("previous-good UKI missing at activation (refusing)".into());
    }
    // Durable activation intent BEFORE any EFI/loader policy mutation
    // (U0-6-R2): if power is lost after Preferred is written but
    // before `activated` commits, the next boot can distinguish
    // "candidate actually booted under an unfinished activation"
    // (assess/reconcile may validate and promote) from a plain
    // published-but-never-activated transaction.
    {
        let p = state.pending.as_mut().unwrap();
        p.phase = PHASE_ACTIVATING.to_string();
        save_pending(paths, state)?;
    }
    ensure_loader_default(paths, &pending.prev_good.uki_entry_id)?;
    runner.run("bootctl", &["set-preferred", &pending.uki_entry_id])?;
    let got = system::read_efivar_string(paths, "LoaderEntryPreferred");
    if got.as_deref() != Some(pending.uki_entry_id.as_str()) {
        return Err(format!(
            "LoaderEntryPreferred readback {:?} != {}",
            got, pending.uki_entry_id
        ));
    }
    failpoint("activate-after-preferred");
    let p = state.pending.as_mut().unwrap();
    p.phase = PHASE_ACTIVATED.to_string();
    save_pending(paths, state)?;
    if reboot {
        runner.run("systemctl", &["reboot", "--no-block"])?;
        println!("REBOOT_REQUESTED=1");
    }
    Ok(())
}

pub fn init_state(paths: &Paths, runner: &dyn CmdRunner) -> Result<State, String> {
    if paths.state_file().exists() {
        return Err("state already initialized".into());
    }
    let mut st = State::default();
    let (sys, _disk, _gpt, _slots, active) = sync_slots(paths, runner, &mut st, false)?;
    st.prev_good = None; // other slot has no installed release yet on a factory system
    st.save_atomic(paths)?;
    let _ = sys;
    let _ = active;
    Ok(st)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReconcileOutcome {
    NoPending,
    CandidateBooted,
    CandidateBootNotAccepted(String),
    Accepted,
    FailedDeclared,
    FallbackTriesRemaining,
    UnrelatedNoAction,
    AnomalousNoAction,
    PendingResumable,
}

impl ReconcileOutcome {
    pub fn as_str(&self) -> &'static str {
        match self {
            ReconcileOutcome::NoPending => "no-pending",
            ReconcileOutcome::CandidateBooted => "candidate-booted-not-yet-accepted",
            ReconcileOutcome::CandidateBootNotAccepted(_) => "candidate-booted-not-accepted",
            ReconcileOutcome::Accepted => "accepted",
            ReconcileOutcome::FailedDeclared => "failed-declared",
            ReconcileOutcome::FallbackTriesRemaining => "fallback-tries-remaining-no-action",
            ReconcileOutcome::UnrelatedNoAction => "unrelated-boot-no-action",
            ReconcileOutcome::AnomalousNoAction => "anomalous-no-action",
            ReconcileOutcome::PendingResumable => "pending-resumable-no-action",
        }
    }
}

fn find_counted_file(paths: &Paths, version_id: &str) -> Option<(String, u32)> {
    let prefix = format!("ladentra-{version_id}+");
    let rd = std::fs::read_dir(&paths.esp_linux_dir).ok()?;
    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().to_string();
        if name.starts_with(&prefix) && name.ends_with(".efi") {
            if let Some(left) = counted_tries_left(&name) {
                return Some((name, left));
            }
        }
    }
    None
}

fn counted_tries_left(name: &str) -> Option<u32> {
    let base = name.strip_suffix(".efi")?;
    let plus = base.rfind('+')?;
    let rest = &base[plus + 1..];
    let (left, _) = rest.split_once('-')?;
    left.parse().ok()
}

fn bless_unit_success(runner: &dyn CmdRunner) -> bool {
    match runner.run(
        "systemctl",
        &["show", "systemd-bless-boot.service", "-p", "Result"],
    ) {
        Ok(out) => out.lines().any(|l| l.trim() == "Result=success"),
        Err(_) => false,
    }
}

/// Strong acceptance proof for a booted candidate. Returns list of failed
/// proof names (empty = all proved). See docs/u0-updater.md.
fn acceptance_proofs(
    paths: &Paths,
    runner: &dyn CmdRunner,
    sys: &SystemInfo,
    active: &PhysicalSlot,
    pending: &Pending,
) -> Vec<&'static str> {
    let mut fails: Vec<&'static str> = Vec::new();
    if sys.active.usrhash != pending.usrhash {
        fails.push("usrhash");
    }
    if active.slot_id != pending.target.slot_id {
        fails.push("slot");
    }
    if active.usr_uuid != pending.target.usr_uuid
        || active.verity_uuid != pending.target.verity_uuid
    {
        fails.push("partuuid");
    }
    if sys.running_version_id.as_deref() != Some(pending.version_id.as_str()) {
        fails.push("version_id");
    }
    // uncounted UKI: exists, sha matches signed component, osrel+cmdline match.
    let uncounted = paths.esp_linux_dir.join(&pending.uki_entry_id);
    let uki_sha_expected = pending
        .components
        .iter()
        .find(|c| c.name == "ladentra.efi")
        .map(|c| c.sha256.clone());
    let mut uncounted_ok = false;
    if let (Ok(f), Some(exp)) = (File::open(&uncounted), &uki_sha_expected) {
        let sha_ok = hash_file(&uncounted).map(|h| h == *exp).unwrap_or(false);
        let osrel_ok = uki::uki_osrel(&f)
            .ok()
            .flatten()
            .and_then(|m| m.get("VERSION_ID").cloned())
            .map(|v| v == pending.version_id)
            .unwrap_or(false);
        let cmd_ok = uki::uki_cmdline(&f)
            .map(|toks| {
                let hs: Vec<&String> = toks.iter().filter(|t| t.starts_with("usrhash=")).collect();
                hs.len() == 1 && hs[0] == &format!("usrhash={}", pending.usrhash)
            })
            .unwrap_or(false);
        uncounted_ok = sha_ok && osrel_ok && cmd_ok;
    }
    if !uncounted_ok {
        fails.push("uncounted-uki");
    }
    if sys.current_entry.as_deref() != Some(pending.uki_entry_id.as_str()) {
        fails.push("current-entry");
    }
    let counted_present = find_counted_file(paths, &pending.version_id).is_some();
    let bless_ok =
        !counted_present && (bless_unit_success(runner) || sys.boot_count_path.is_none());
    if !bless_ok {
        fails.push("bless");
    }
    // Durable assessment proof: bound to transaction, manifest digest,
    // counter, slot, usrhash, version, UKI digest+entry and boot ID.
    // Same-boot: assessment boot_id must equal the current boot ID.
    // Cross-boot (crash between bless and accepted save): assessment
    // boot_id is the counted boot's ID, allowed only when the current
    // boot is ordinary (no LoaderBootCountPath).
    let current_boot_id =
        crate::state::read_file_string(&paths.boot_id_file).map(|s| s.trim().to_string());
    let assessment_ok = match Assessment::load(paths) {
        Some(a) => {
            let uki_sha_ok = uki_sha_expected
                .as_ref()
                .map(|exp| a.uki_sha256 == *exp)
                .unwrap_or(false);
            let boot_binding = match &current_boot_id {
                Ok(cur) if a.boot_id == *cur => true,
                _ => sys.boot_count_path.is_none(),
            };
            a.schema == 1
                && a.transaction_id == pending.transaction_id
                && a.manifest_sha256 == pending.manifest_sha256
                && a.release_counter == pending.release_counter
                && a.slot_id == pending.target.slot_id
                && a.usrhash == pending.usrhash
                && a.version_id == pending.version_id
                && a.uki_entry_id == pending.uki_entry_id
                && uki_sha_ok
                && boot_binding
        }
        None => false,
    };
    if !assessment_ok {
        fails.push("assessment");
    }
    fails
}

pub fn reconcile(paths: &Paths, runner: &dyn CmdRunner) -> Result<ReconcileOutcome, String> {
    // Boot-time device-appearance race (found on VirtualBox AHCI in
    // U0-7A: reconcile service can run before dm/lsblk mappings for
    // the verity device settle, yielding "active mapping ambiguous").
    // sync_slots with persist=false is side-effect free on failure, so
    // retrying with a fresh state load is safe; only the ambiguous
    // transient is retried (other errors fail immediately).
    let (mut state, mut pending, sync) = {
        let mut last_err = String::new();
        let mut done = None;
        for attempt in 0..45 {
            let mut st = State::load(paths)?;
            let pend = match &st.pending {
                None => return Ok(ReconcileOutcome::NoPending),
                Some(p) => p.clone(),
            };
            match sync_slots(paths, runner, &mut st, false) {
                Ok(res) => {
                    done = Some((st, pend, res));
                    break;
                }
                Err(e) => {
                    last_err = e;
                    if !last_err.contains("ambiguous") || attempt == 44 {
                        break;
                    }
                    std::thread::sleep(std::time::Duration::from_secs(2));
                }
            }
        }
        match done {
            Some((st, pend, res)) => (st, pend, res),
            None => return Err(last_err),
        }
    };
    let (sys, _disk, _gpt, slots, active) = sync;
    let _ = slots;
    let running = &sys.active.usrhash;

    if *running == pending.usrhash {
        let counted_found = find_counted_file(paths, &pending.version_id);
        if counted_found.is_some() {
            if pending.phase == PHASE_ACTIVATED {
                if let Some(p) = state.pending.as_mut() {
                    // sync_slots may have reloaded pending from the same state; phase lives in state.pending
                    p.phase = PHASE_BOOTED.to_string();
                }
                state.save_atomic(paths)?;
            }
            return Ok(ReconcileOutcome::CandidateBooted);
        }
        // Interrupted activation (U0-6-R2): the candidate actually
        // booted (running == pending) and bless consumed the counted
        // file. Promote the durable intent activating -> activated
        // BEFORE evaluating acceptance; the full proof set below
        // (including a bound assessment) still gates any acceptance,
        // so promotion alone can never move the floor.
        if pending.phase == PHASE_ACTIVATING {
            if let Some(p) = state.pending.as_mut() {
                p.phase = PHASE_ACTIVATED.to_string();
            }
            state.save_atomic(paths)?;
            pending.phase = PHASE_ACTIVATED.to_string();
            println!("ACTIVATION_PROMOTED tx={}", pending.transaction_id);
        }
        // Counted file gone: require the full proof set before accepting.
        if pending.phase == PHASE_ACTIVATED || pending.phase == PHASE_BOOTED {
            let fails = acceptance_proofs(paths, runner, &sys, &active, &pending);
            if fails.is_empty() {
                let cand = SlotRecord {
                    slot_id: pending.target.slot_id.clone(),
                    version_id: pending.version_id.clone(),
                    usrhash: pending.usrhash.clone(),
                    uki_entry_id: pending.uki_entry_id.clone(),
                    release_counter: pending.release_counter,
                };
                state.accepted_counter = pending.release_counter;
                state.floor_record = Some(cand.clone());
                state.prev_good = Some(pending.prev_good.clone());
                if let Some(s) = state
                    .slots
                    .iter_mut()
                    .find(|s| s.slot_id == pending.target.slot_id)
                {
                    s.release = Some(cand);
                }
                let tx = pending.transaction_id.clone();
                state.pending = None;
                state.push_history(crate::state::HistoryEntry {
                    transaction_id: tx,
                    result: "accepted".to_string(),
                    version_id: pending.version_id.clone(),
                    release_counter: pending.release_counter,
                    detail: "strong bless proof: slot+partuuid+version+uncounted-sha+entry+bless"
                        .to_string(),
                });
                state.save_atomic(paths)?;
                Assessment::delete(paths);
                println!("ACCEPT_PROOF=slot+partuuid+version+uncounted-sha+entry+assessment+bless");
                return Ok(ReconcileOutcome::Accepted);
            }
            println!("ACCEPT_REJECTED proofs_failed={}", fails.join(","));
            return Ok(ReconcileOutcome::CandidateBootNotAccepted(fails.join(",")));
        }
        return Ok(ReconcileOutcome::AnomalousNoAction);
    }

    if *running == pending.prev_good.usrhash {
        match pending.phase.as_str() {
            PHASE_VERIFIED | PHASE_EVICTING | PHASE_EVICTED | PHASE_GPT_FINALIZED
            | PHASE_STAGING | PHASE_STAGED | PHASE_PUBLISHING => {
                // Not activated: leave resumable (explicit abort/stage only).
                Ok(ReconcileOutcome::PendingResumable)
            }
            _ => {
                if let Some((counted_name, tries_left)) =
                    find_counted_file(paths, &pending.version_id)
                {
                    if tries_left == 0 {
                        let counted_path = paths.esp_linux_dir.join(&counted_name);
                        std::fs::remove_file(&counted_path)
                            .map_err(|e| format!("remove exhausted counted UKI: {e}"))?;
                        crate::state::fsync_dir(&paths.esp_linux_dir)?;
                        runner.run(
                            "bootctl",
                            &["set-preferred", &pending.prev_good.uki_entry_id],
                        )?;
                        let tx = pending.transaction_id.clone();
                        state.pending = None;
                        state.push_history(crate::state::HistoryEntry {
                            transaction_id: tx,
                            result: "failed".to_string(),
                            version_id: pending.version_id.clone(),
                            release_counter: pending.release_counter,
                            detail: "candidate tries exhausted; fallback previous-good intact"
                                .to_string(),
                        });
                        Assessment::delete(paths);
                        state.save_atomic(paths)?;
                        Ok(ReconcileOutcome::FailedDeclared)
                    } else {
                        Ok(ReconcileOutcome::FallbackTriesRemaining)
                    }
                } else {
                    runner.run(
                        "bootctl",
                        &["set-preferred", &pending.prev_good.uki_entry_id],
                    )?;
                    let tx = pending.transaction_id.clone();
                    state.pending = None;
                    state.push_history(crate::state::HistoryEntry {
                        transaction_id: tx,
                        result: "failed".to_string(),
                        version_id: pending.version_id.clone(),
                        release_counter: pending.release_counter,
                        detail: "counted UKI vanished without bless while on previous-good"
                            .to_string(),
                    });
                    Assessment::delete(paths);
                    state.save_atomic(paths)?;
                    Ok(ReconcileOutcome::FailedDeclared)
                }
            }
        }
    } else {
        Ok(ReconcileOutcome::UnrelatedNoAction)
    }
}

pub fn rollback(paths: &Paths, runner: &dyn CmdRunner, reboot: bool) -> Result<(), String> {
    let mut state = State::load(paths)?;
    if state.pending.is_some() {
        return Err(
            "rollback refused while a transaction is pending (reconcile/abort it first)".into(),
        );
    }
    let (sys, _disk, _gpt, physical, active) = sync_slots(paths, runner, &mut state, false)?;
    let other = physical
        .iter()
        .find(|s| s.slot_id != active.slot_id)
        .ok_or("no other physical slot")?;
    let cand = state
        .slot(&other.slot_id)
        .and_then(|s| s.release.clone())
        .ok_or("other slot contains no installed release (rollback unavailable)")?;
    // Validate the candidate physically: GPT UUIDs + UKI ownership.
    if !record_matches_slot_uuids(&cand, other) {
        return Err(format!(
            "rollback candidate {} in slot {} does not match GPT UUIDs (stale/destroyed)",
            cand.version_id, other.slot_id
        ));
    }
    let uki_path = paths.esp_linux_dir.join(&cand.uki_entry_id);
    if !uki_path.exists() {
        return Err(format!(
            "rollback candidate UKI {} missing on ESP",
            cand.uki_entry_id
        ));
    }
    {
        let f = File::open(&uki_path).map_err(|e| format!("open rollback UKI: {e}"))?;
        let hashes: Vec<String> = uki::uki_cmdline(&f)?
            .iter()
            .filter_map(|t| t.strip_prefix("usrhash=").map(|s| s.to_string()))
            .collect();
        if hashes.len() != 1 || hashes[0] != cand.usrhash {
            return Err(format!(
                "rollback UKI {} cmdline usrhash {:?} != slot release {}",
                cand.uki_entry_id, hashes, cand.usrhash
            ));
        }
    }
    if cand.usrhash == sys.active.usrhash {
        return Err("already running the other slot's release".into());
    }
    let old_running = state
        .slot(&active.slot_id)
        .and_then(|s| s.release.clone())
        .ok_or("running slot has no recorded release")?;
    runner.run("bootctl", &["set-preferred", &cand.uki_entry_id])?;
    let got = system::read_efivar_string(paths, "LoaderEntryPreferred");
    if got.as_deref() != Some(cand.uki_entry_id.as_str()) {
        return Err(format!(
            "preferred readback {:?} != {}",
            got, cand.uki_entry_id
        ));
    }
    state.prev_good = Some(old_running.clone());
    state.push_history(crate::state::HistoryEntry {
        transaction_id: format!("rollback-{}", cand.release_counter),
        result: "rolled-back".to_string(),
        version_id: cand.version_id.clone(),
        release_counter: cand.release_counter,
        detail: format!(
            "explicit rollback from {} to {}",
            old_running.version_id, cand.version_id
        ),
    });
    // accepted_counter (floor) intentionally NOT lowered.
    state.save_atomic(paths)?;
    if reboot {
        runner.run("systemctl", &["reboot", "--no-block"])?;
        println!("REBOOT_REQUESTED=1");
    }
    Ok(())
}

/// Explicit abort of an unactivated pending transaction.
pub fn abort_transaction(paths: &Paths, runner: &dyn CmdRunner) -> Result<(), String> {
    let mut state = State::load(paths)?;
    let pending = match &state.pending {
        None => return Err("no pending transaction to abort".into()),
        Some(p) => p.clone(),
    };
    if matches!(pending.phase.as_str(), PHASE_ACTIVATED | PHASE_BOOTED) {
        return Err("cannot abort activated transaction (use rollback/reconcile)".into());
    }
    let (sys, _disk, _gpt, _physical, _active) = sync_slots(paths, runner, &mut state, false)?;
    // U0-6-R2: never abort-delete the currently running candidate.
    // If the interrupted activation actually booted the candidate,
    // abort paths are reconcile/promote or rollback-after-acceptance;
    // aborting here would delete the UKI of the running system.
    if sys.active.usrhash == pending.usrhash {
        return Err(
            "abort refused: pending candidate is currently running (use reconcile or rollback after acceptance)"
                .into(),
        );
    }
    // Remove counted UKI if published.
    if let Some((name, _left)) = find_counted_file(paths, &pending.version_id) {
        let p = paths.esp_linux_dir.join(&name);
        std::fs::remove_file(&p).map_err(|e| format!("remove counted UKI on abort: {e}"))?;
        crate::state::fsync_dir(&paths.esp_linux_dir)?;
    } else {
        let cp = paths.esp_linux_dir.join(&pending.counted_uki_name);
        if cp.exists() {
            std::fs::remove_file(&cp).map_err(|e| format!("remove counted UKI on abort: {e}"))?;
            crate::state::fsync_dir(&paths.esp_linux_dir)?;
        }
    }
    // Preferred must not point at the aborted candidate.
    let preferred = system::read_efivar_string(paths, "LoaderEntryPreferred").unwrap_or_default();
    if preferred == pending.uki_entry_id {
        runner.run(
            "bootctl",
            &["set-preferred", &pending.prev_good.uki_entry_id],
        )?;
    }
    // Slot content: if stage had completed, candidate bytes are present but
    // unaccepted and its UKI is gone -> slot release becomes none.
    if matches!(
        pending.phase.as_str(),
        PHASE_STAGED | PHASE_PUBLISHING | PHASE_PUBLISHED | PHASE_ACTIVATING
    ) {
        if let Some(s) = state
            .slots
            .iter_mut()
            .find(|s| s.slot_id == pending.target.slot_id)
        {
            s.release = None;
        }
    }
    let tx = pending.transaction_id.clone();
    state.pending = None;
    state.push_history(crate::state::HistoryEntry {
        transaction_id: tx,
        result: "aborted".to_string(),
        version_id: pending.version_id.clone(),
        release_counter: pending.release_counter,
        detail: format!("explicit abort at phase {}", pending.phase),
    });
    let _ = sys;
    Assessment::delete(paths);
    state.save_atomic(paths)?;
    Ok(())
}

fn counted_basename(countpath: &str) -> String {
    let norm = countpath.replace('\\', "/");
    Path::new(&norm)
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_default()
}

fn unit_result_success(runner: &dyn CmdRunner, unit: &str) -> bool {
    match runner.run("systemctl", &["show", unit, "-p", "Result"]) {
        Ok(out) => out.lines().any(|l| l.trim() == "Result=success"),
        Err(_) => false,
    }
}

/// Durable boot assessment (unit `ladentra-update-assess.service`, ordered
/// after both health units and before boot-complete.target, so a failed
/// assessment blocks bless). Writes assessment.json binding this boot's
/// successful health outcome to the pending transaction. Skips (exit Ok)
/// when no candidate is running; fails the unit when a candidate boot's
/// mandatory checks did not pass. Future U0-5 migration checks can be
/// added to the ordered pre-bless gate list without changing the proof
/// format: extend `checks` and add the corresponding unit before this one.
pub fn assess(paths: &Paths, runner: &dyn CmdRunner) -> Result<(), String> {
    let boot_id = crate::state::read_file_string(&paths.boot_id_file)
        .map_err(|e| format!("ASSESS_FAIL boot_id unreadable: {e}"))?
        .trim()
        .to_string();
    if boot_id.is_empty() {
        return Err("ASSESS_FAIL boot_id empty".to_string());
    }
    let state = State::load(paths)?;
    let pending = match &state.pending {
        None => {
            println!("ASSESS_SKIP reason=no-pending");
            return Ok(());
        }
        Some(p) => p.clone(),
    };
    if !matches!(
        pending.phase.as_str(),
        PHASE_ACTIVATING | PHASE_ACTIVATED | PHASE_BOOTED
    ) {
        println!("ASSESS_SKIP reason=phase-{}", pending.phase);
        return Ok(());
    }
    let sys = system::collect(paths, runner)?;
    if sys.boot_count_path.is_none() {
        // Ordinary boot: never touch a valid cross-boot assessment proof
        // left by the counted boot (bless -> accepted window).
        println!("ASSESS_SKIP reason=ordinary-boot");
        return Ok(());
    }
    if sys.active.usrhash != pending.usrhash {
        println!("ASSESS_SKIP reason=running-not-candidate");
        return Ok(());
    }
    // This is a counted candidate boot: any assessment not bound to this
    // boot ID is superseded by this boot's assessment attempt.
    if let Some(old) = Assessment::load(paths) {
        if old.boot_id != boot_id {
            Assessment::delete(paths);
        }
    }
    // Mandatory health gates must have succeeded in this boot.
    if !unit_result_success(runner, "ladentra-boot-health.service") {
        return Err("ASSESS_FAIL stock health not successful".to_string());
    }
    if !unit_result_success(runner, "ladentra-update-health.service") {
        return Err("ASSESS_FAIL update health not successful".to_string());
    }
    // Version consistency (same check as the health gate unit).
    health_check(paths, runner).map_err(|e| format!("ASSESS_FAIL {e}"))?;
    // Managed-state migration gate: the pending target schema must be
    // the schema actually present, with no migration in flight. This is
    // where a future U0-5 migration check plugs in as an additional
    // mandatory pre-bless gate recorded in the checks list.
    if pending.state_schema_target != 0 {
        let mpath = paths.managed_state_file();
        let mtext = crate::state::read_file_string(&mpath)
            .map_err(|e| format!("ASSESS_FAIL managed state unreadable: {e}"))?;
        let mv: serde_json::Value = serde_json::from_str(&mtext)
            .map_err(|e| format!("ASSESS_FAIL managed state parse: {e}"))?;
        let mschema = mv
            .get("schema")
            .and_then(|s| s.as_u64())
            .ok_or("ASSESS_FAIL managed state has no integer schema")?;
        // U0-5-R2 backward-compatible format: effective revision lives in
        // `format_rev` (legacy files: numeric schema). Previous-release
        // readers (original v1/v2) accept at most numeric schema 2, so
        // ANY numeric schema > 2 is unreadable after rollback - with or
        // without a format_rev extension field. The signed
        // rollback_compatible flag alone is not proof, and absence of
        // the extension field must not bypass this check (U0-6).
        if mschema > 2 {
            return Err(format!(
                "ASSESS_FAIL managed state numeric schema {mschema} > 2 (previous-release readers max 2; not rollback compatible)"
            ));
        }
        let has_format_rev = mv.get("format_rev").is_some();
        let effective = if has_format_rev {
            mv.get("format_rev")
                .and_then(|f| f.as_u64())
                .ok_or("ASSESS_FAIL managed state format_rev is not an integer")?
        } else {
            mschema
        };
        if effective != pending.state_schema_target {
            return Err(format!(
                "ASSESS_FAIL managed state format {effective} (schema {mschema}) != pending target {} (migration incomplete)",
                pending.state_schema_target
            ));
        }
        // Targets above the previous-release numeric ceiling are only
        // reachable through the additive format_rev extension with the
        // numeric schema kept readable (<= 2, checked above).
        if pending.state_schema_target > 2 && !has_format_rev {
            return Err(format!(
                "ASSESS_FAIL managed state target {} requires format_rev extension with numeric schema <= 2 (got numeric-only schema {mschema})",
                pending.state_schema_target
            ));
        }
        if paths.managed_journal_file().exists() {
            return Err("ASSESS_FAIL migration journal present (migration incomplete)".to_string());
        }
    }
    let (sys2, _disk, _gpt, _physical, active) =
        sync_slots(paths, runner, &mut state.clone(), false)?;
    let _ = sys2;
    if active.slot_id != pending.target.slot_id {
        return Err(format!(
            "ASSESS_FAIL active slot {} != pending target slot {}",
            active.slot_id, pending.target.slot_id
        ));
    }
    let uki_sha = pending
        .components
        .iter()
        .find(|c| c.name == "ladentra.efi")
        .map(|c| c.sha256.clone())
        .ok_or("ASSESS_FAIL pending lacks ladentra.efi component")?;
    let assessment = Assessment {
        schema: 1,
        transaction_id: pending.transaction_id.clone(),
        manifest_sha256: pending.manifest_sha256.clone(),
        release_counter: pending.release_counter,
        slot_id: pending.target.slot_id.clone(),
        usrhash: pending.usrhash.clone(),
        version_id: pending.version_id.clone(),
        uki_sha256: uki_sha,
        uki_entry_id: pending.uki_entry_id.clone(),
        boot_id: boot_id.clone(),
        checks: vec![
            "version-consistency".to_string(),
            "stock-health-success".to_string(),
            "update-health-success".to_string(),
            "managed-schema-match".to_string(),
        ],
    };
    assessment.save_atomic(paths)?;
    println!(
        "ASSESS_OK tx={} boot_id={} slot={}",
        assessment.transaction_id, assessment.boot_id, assessment.slot_id
    );
    Ok(())
}

pub fn health_check(paths: &Paths, runner: &dyn CmdRunner) -> Result<(), String> {
    let sys = system::collect(paths, runner)?;
    let countpath = match &sys.boot_count_path {
        None => {
            println!("HEALTH_CHECK_OK reason=ordinary-boot");
            return Ok(());
        }
        Some(c) => c.clone(),
    };
    let counted_name = counted_basename(&countpath);
    let state0 = State::load(paths)?;
    let mut candidates = vec![counted_name.clone()];
    if let Some(p) = &state0.pending {
        candidates.push(p.uki_entry_id.clone());
    }
    if let Some(cur) = &sys.current_entry {
        candidates.push(cur.clone());
    }
    let mut chosen: Option<(String, PathBuf)> = None;
    for cand in &candidates {
        let p = paths.esp_linux_dir.join(cand);
        if p.exists() {
            chosen = Some((cand.clone(), p));
            break;
        }
    }
    let (counted_name, counted_path) = chosen.ok_or_else(|| {
        format!("VERSION_MISMATCH counted UKI {counted_name} unreadable: not present on ESP")
    })?;
    let f = File::open(&counted_path)
        .map_err(|e| format!("VERSION_MISMATCH counted UKI {counted_name} unreadable: {e}"))?;
    let osrel = uki::uki_osrel(&f)?.ok_or("VERSION_MISMATCH counted UKI has no .osrel")?;
    let uki_version = osrel.get("VERSION_ID").cloned().unwrap_or_default();
    let usr_version = sys.running_version_id.clone().unwrap_or_default();
    if uki_version.is_empty() || uki_version != usr_version {
        return Err(format!(
            "VERSION_MISMATCH uki_osrel_version_id={uki_version} usr_os_release_version_id={usr_version}"
        ));
    }
    if let Some(p) = &state0.pending {
        if sys.active.usrhash != p.usrhash {
            return Err(format!(
                "VERSION_MISMATCH running usrhash {} != pending candidate {}",
                sys.active.usrhash, p.usrhash
            ));
        }
    }
    println!("HEALTH_CHECK_OK counted={counted_name} version_id={uki_version}");
    Ok(())
}

pub fn health_failure_reboot(paths: &Paths, runner: &dyn CmdRunner) -> Result<bool, String> {
    let state = State::load(paths)?;
    let pending = match &state.pending {
        None => {
            println!("HEALTH_REBOOT_NOOP reason=no-pending");
            return Ok(false);
        }
        Some(p) => p.clone(),
    };
    let cmdline = crate::state::read_file_string(&paths.proc_cmdline)?;
    let running_hash = cmdline
        .split_whitespace()
        .find_map(|t| t.strip_prefix("usrhash="))
        .unwrap_or("")
        .to_string();
    let countpath = system::read_efivar_string(paths, "LoaderBootCountPath").unwrap_or_default();
    let counted_base = format!("ladentra-{}+", pending.version_id);
    let counted_name = counted_basename(&countpath);
    if running_hash == pending.usrhash && counted_name.starts_with(&counted_base) {
        runner.run("systemctl", &["reboot", "--no-block"])?;
        println!("HEALTH_REBOOT_REQUESTED=1 counted={counted_name}");
        Ok(true)
    } else {
        println!("HEALTH_REBOOT_NOOP reason=not-pending-counted-boot");
        Ok(false)
    }
}

pub fn acquire_lock(paths: &Paths) -> Result<TxLock, String> {
    TxLock::acquire(paths)
}
