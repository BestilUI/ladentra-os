//! Managed application-state file tool (U0-5 test contract).
//!
//! Managed file: JSON object at a fixed path, canonicalised through
//! `serde_json::Value` (BTreeMap: sorted keys, deterministic bytes).
//! Unknown top-level and per-record fields are always preserved on
//! rewrite by both readers/writers: that is the additive-compatibility
//! contract being proven.
//!
//! Schema history:
//! - v1: {"schema":1,"app":...,"records":{"<k>":{"value":<any>,"rev":<n>}}}
//! - v2: schema=2, top-level "migrated_from":1 (when migrated), each
//!   record gains "tags":[...] (default []) and "writer" on v2 writes.
//!   v1 readers/writers accept schema 2 and preserve v2-only fields;
//!   they never downgrade the schema value.
//!
//! Migration (v2 tool only) is journalled:
//!   prepared journal {from,to,pre_sha256,post_sha256,phase}
//!   -> write transformed state.tmp fsync -> rename -> fsync dir
//!   -> journal committed -> journal deleted.
//! Recovery at the start of any v2 write/migrate: if the state file
//! hash equals post_sha the rename already happened (finish commit);
//! if it equals pre_sha the transform is re-applied deterministically;
//! anything else is corruption and fails closed.
//!
//! Failpoint injection for tests: env LAT_STATE_FAILPOINT=after-journal
//! exits(75) after the prepared journal is durable.

use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::Write;
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Tool {
    pub version: &'static str,
    /// Highest schema written by this tool variant.
    pub own_schema: u64,
    /// Highest schema readable by this tool variant.
    pub max_readable_schema: u64,
    pub can_migrate: bool,
}

pub const V1: Tool = Tool {
    version: "v1",
    own_schema: 1,
    max_readable_schema: 3,
    can_migrate: false,
};
pub const V2: Tool = Tool {
    version: "v2",
    own_schema: 2,
    max_readable_schema: 3,
    can_migrate: true,
};
pub const V3: Tool = Tool {
    version: "v3",
    own_schema: 3,
    max_readable_schema: 3,
    can_migrate: true,
};

pub fn journal_path(state_path: &Path) -> PathBuf {
    let mut s = state_path.as_os_str().to_os_string();
    s.push(".migration");
    PathBuf::from(s)
}

pub fn lock_path(state_path: &Path) -> PathBuf {
    let mut s = state_path.as_os_str().to_os_string();
    s.push(".lock");
    PathBuf::from(s)
}

fn sha256_hex(data: &[u8]) -> String {
    hex(&Sha256::digest(data))
}

fn canonical(v: &Value) -> Vec<u8> {
    let mut out = serde_json::to_vec_pretty(v).unwrap();
    out.push(b'\n');
    out
}

fn fsync_dir(path: &Path) -> Result<(), String> {
    let f = File::open(path).map_err(|e| format!("open dir: {e}"))?;
    f.sync_all().map_err(|e| format!("fsync dir: {e}"))
}

fn write_atomic(
    path: &Path,
    bytes: &[u8],
    preserve_mode_from: Option<&Path>,
) -> Result<(), String> {
    let dir = path.parent().ok_or("state path has no parent")?;
    std::fs::create_dir_all(dir).map_err(|e| format!("create dir: {e}"))?;
    let tmp = dir.join(format!(
        ".{}.tmp.{}",
        path.file_name().unwrap().to_string_lossy(),
        std::process::id()
    ));
    {
        let mut f = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .open(&tmp)
            .map_err(|e| format!("open tmp: {e}"))?;
        f.write_all(bytes).map_err(|e| format!("write tmp: {e}"))?;
        f.sync_all().map_err(|e| format!("fsync tmp: {e}"))?;
    }
    if let Some(src) = preserve_mode_from {
        if let Ok(md) = std::fs::metadata(src) {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(
                &tmp,
                std::fs::Permissions::from_mode(md.permissions().mode() & 0o7777),
            );
        }
    }
    std::fs::rename(&tmp, path).map_err(|e| format!("rename state: {e}"))?;
    fsync_dir(dir)
}

struct LockGuard {
    file: File,
}

fn acquire_lock(state_path: &Path) -> Result<LockGuard, String> {
    if let Some(dir) = state_path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("create dir: {e}"))?;
    }
    let f = OpenOptions::new()
        .write(true)
        .create(true)
        .open(lock_path(state_path))
        .map_err(|e| format!("open lock: {e}"))?;
    for _ in 0..150 {
        let rc = unsafe { libc::flock(f.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc == 0 {
            return Ok(LockGuard { file: f });
        }
        std::thread::sleep(std::time::Duration::from_millis(100));
    }
    Err("state lock busy".to_string())
}

fn read_state_raw(path: &Path) -> Result<(Value, Vec<u8>), String> {
    let bytes = std::fs::read(path).map_err(|e| format!("read {}: {e}", path.display()))?;
    let v: Value = serde_json::from_slice(&bytes).map_err(|e| format!("state parse: {e}"))?;
    if !v.is_object() {
        return Err("state root is not an object".to_string());
    }
    Ok((v, bytes))
}

fn schema_of(v: &Value) -> Result<u64, String> {
    v.get("schema")
        .and_then(|s| s.as_u64())
        .ok_or_else(|| "state has no integer schema".to_string())
}

fn check_readable(tool: &Tool, v: &Value) -> Result<u64, String> {
    let s = schema_of(v)?;
    if s == 0 || s > tool.max_readable_schema {
        return Err(format!(
            "unknown state schema {s} for tool {}",
            tool.version
        ));
    }
    Ok(s)
}

/// Transform v1 -> v2 (pure, deterministic, idempotent on v2 input).
pub fn transform_v1_to_v2(v: &Value) -> Value {
    let mut out = v.clone();
    let obj = out.as_object_mut().unwrap();
    obj.insert("schema".into(), Value::from(2));
    obj.entry("migrated_from").or_insert_with(|| Value::from(1));
    if let Some(recs) = obj.get_mut("records").and_then(|r| r.as_object_mut()) {
        for rec in recs.values_mut() {
            if let Some(ro) = rec.as_object_mut() {
                ro.entry("tags").or_insert_with(|| Value::Array(Vec::new()));
            }
        }
    }
    out
}

/// Effective format revision: `format_rev` when present, else the legacy
/// numeric `schema` (pre-R2 files used schema=3 directly).
pub fn effective_format(v: &Value) -> u64 {
    v.get("format_rev")
        .and_then(|f| f.as_u64())
        .unwrap_or_else(|| v.get("schema").and_then(|s| s.as_u64()).unwrap_or(0))
}

/// Additive v2 -> v3 transform (U0-5-R2 backward-compatible format): the
/// numeric `schema` field stays at 2 so unmodified v1/v2 readers (max
/// readable schema 2) can still read and write the file; the format
/// revision is carried in the additive top-level `format_rev`:3 field,
/// which old writers preserve verbatim (whole-document clone). Per-record
/// "priority":0 is added. Legacy schema=3 documents keep schema=3 (never
/// downgraded) and likewise gain format_rev.
pub fn transform_v2_to_v3(v: &Value) -> Value {
    let mut out = v.clone();
    let obj = out.as_object_mut().unwrap();
    let schema = obj.get("schema").and_then(|s| s.as_u64()).unwrap_or(2);
    if schema < 2 {
        obj.insert("schema".into(), Value::from(2));
    }
    obj.insert("format_rev".into(), Value::from(3));
    if let Some(recs) = obj.get_mut("records").and_then(|r| r.as_object_mut()) {
        for rec in recs.values_mut() {
            if let Some(ro) = rec.as_object_mut() {
                ro.entry("priority").or_insert_with(|| Value::from(0));
            }
        }
    }
    out
}

pub fn transform_to(v: &Value, from: u64, to: u64) -> Value {
    match (from, to) {
        (1, 2) => transform_v1_to_v2(v),
        (2, 3) => transform_v2_to_v3(v),
        (1, 3) => transform_v2_to_v3(&transform_v1_to_v2(v)),
        _ => v.clone(),
    }
}

#[derive(Debug, serde::Deserialize, serde::Serialize)]
struct Journal {
    txid: String,
    from_schema: u64,
    to_schema: u64,
    pre_sha256: String,
    post_sha256: String,
    phase: String,
}

fn failpoint() -> Option<String> {
    #[cfg(debug_assertions)]
    {
        std::env::var("LAT_STATE_FAILPOINT")
            .ok()
            .filter(|s| !s.is_empty())
    }
    #[cfg(not(debug_assertions))]
    {
        // Shipped (release) builds contain no failpoint hooks (U0-7A).
        None
    }
}

/// v2 recovery: finish or re-apply a prepared migration journal.
/// Returns true if a recovery transition was performed.
fn recover(tool: &Tool, path: &Path) -> Result<bool, String> {
    if !tool.can_migrate {
        return Ok(false);
    }
    let jp = journal_path(path);
    if !jp.exists() {
        return Ok(false);
    }
    let jbytes = std::fs::read(&jp).map_err(|e| format!("read journal: {e}"))?;
    let j: Journal = serde_json::from_slice(&jbytes).map_err(|e| format!("journal parse: {e}"))?;
    if j.phase != "prepared" {
        // committed journal: just clean it up
        std::fs::remove_file(&jp).map_err(|e| format!("remove journal: {e}"))?;
        if let Some(dir) = path.parent() {
            fsync_dir(dir)?;
        }
        return Ok(true);
    }
    let (_v, raw) = read_state_raw(path)?;
    let cur = sha256_hex(&raw);
    if cur == j.post_sha256 {
        // rename already happened before the crash: finish commit.
        let done = Journal {
            phase: "committed".into(),
            ..j
        };
        write_atomic(&jp, &canonical(&serde_json::to_value(&done).unwrap()), None)?;
        std::fs::remove_file(&jp).map_err(|e| format!("remove journal: {e}"))?;
        if let Some(dir) = path.parent() {
            fsync_dir(dir)?;
        }
        return Ok(true);
    }
    if cur == j.pre_sha256 {
        // Not yet applied: failpoint gate sits at the same place as the
        // initial apply, so repeated fault injection never advances.
        if failpoint().as_deref() == Some("after-journal") {
            std::process::exit(75);
        }
        let v: Value = serde_json::from_slice(&raw).unwrap();
        let post = transform_to(&v, j.from_schema, j.to_schema);
        let post_bytes = canonical(&post);
        if sha256_hex(&post_bytes) != j.post_sha256 {
            return Err("migration recovery: recomputed post-image digest mismatch".to_string());
        }
        write_atomic(path, &post_bytes, Some(path))?;
        let done = Journal {
            phase: "committed".into(),
            ..j
        };
        write_atomic(&jp, &canonical(&serde_json::to_value(&done).unwrap()), None)?;
        std::fs::remove_file(&jp).map_err(|e| format!("remove journal: {e}"))?;
        if let Some(dir) = path.parent() {
            fsync_dir(dir)?;
        }
        return Ok(true);
    }
    Err(format!(
        "migration journal mismatch: state sha {cur} is neither pre {} nor post {}",
        j.pre_sha256, j.post_sha256
    ))
}

pub fn run(tool: &Tool, args: &[String]) -> Result<String, String> {
    if args.is_empty() {
        return Err(
            "usage: <init|read|write|verify|migrate> <state-file> [key] [json]".to_string(),
        );
    }
    let op = args[0].as_str();
    let path = PathBuf::from(args.get(1).ok_or("missing state file path")?);
    match op {
        "verify" => {
            let (v, _raw) = read_state_raw(&path)?;
            let s = check_readable(tool, &v)?;
            let journal = if journal_path(&path).exists() {
                "present"
            } else {
                "absent"
            };
            Ok(format!(
                "VERIFY_OK schema={s} journal={journal} tool={}",
                tool.version
            ))
        }
        "read" => {
            let key = args.get(2).ok_or("missing key")?;
            let (v, _raw) = read_state_raw(&path)?;
            check_readable(tool, &v)?;
            let rec = v
                .get("records")
                .and_then(|r| r.get(key))
                .cloned()
                .ok_or_else(|| format!("no such record {key}"))?;
            Ok(format!(
                "RECORD {key}={}",
                serde_json::to_string(&rec).unwrap()
            ))
        }
        "init" => {
            if path.exists() {
                return Err("state file already exists".to_string());
            }
            let _lock = acquire_lock(&path)?;
            let mut records = Map::new();
            records.insert("demo".into(), serde_json::json!({"value": 1, "rev": 1}));
            let mut obj = Map::new();
            obj.insert("schema".into(), Value::from(tool.own_schema));
            obj.insert("app".into(), Value::from("u04r-demo"));
            if tool.own_schema == 2 {
                obj.insert(
                    "demo2".into(),
                    Value::Object({
                        let mut m = Map::new();
                        m.insert("value".into(), serde_json::json!({"enabled": true}));
                        m.insert("rev".into(), Value::from(1));
                        m.insert("tags".into(), Value::Array(vec![Value::from("init")]));
                        m
                    }),
                );
                // demo2 is a top-level peer record flavour; keep it simple:
                // remove it again - v2 init only differs by schema+tags on demo.
                obj.remove("demo2");
                if let Some(demo) = records.get_mut("demo").and_then(|d| d.as_object_mut()) {
                    demo.insert("tags".into(), Value::Array(vec![Value::from("init")]));
                }
            }
            obj.insert("records".into(), Value::Object(records));
            write_atomic(&path, &canonical(&Value::Object(obj)), None)?;
            Ok(format!(
                "INIT_OK schema={} tool={}",
                tool.own_schema, tool.version
            ))
        }
        "write" => {
            let key = args.get(2).ok_or("missing key")?;
            let raw_json = args.get(3).ok_or("missing json value")?;
            let new_val: Value =
                serde_json::from_str(raw_json).map_err(|e| format!("bad json value: {e}"))?;
            let _lock = acquire_lock(&path)?;
            // Journal re-check INSIDE the lock (U0-6): a check before
            // acquiring the lock races a migrator that creates the
            // journal and dies while this writer waits for the lock;
            // the writer would then produce a divergent post-journal
            // state. Re-checking under the lock closes that window for
            // current tools: journal present at lock acquisition =>
            // refuse without touching the file.
            if !tool.can_migrate && journal_path(&path).exists() {
                return Err(
                    "migration journal present: writes refused until recovery (run state-tool-v3 recover-rollback)"
                        .to_string(),
                );
            }
            recover(tool, &path)?;
            let (mut v, _raw) = read_state_raw(&path)?;
            let schema = check_readable(tool, &v)?;
            let obj = v.as_object_mut().ok_or("state root not object")?;
            // Never downgrade schema on write.
            obj.insert("schema".into(), Value::from(schema));
            let recs = obj
                .entry("records")
                .or_insert_with(|| Value::Object(Map::new()))
                .as_object_mut()
                .ok_or("records is not an object")?;
            let rec = recs
                .entry(key.clone())
                .or_insert_with(|| serde_json::json!({"value": null, "rev": 0}));
            let ro = rec.as_object_mut().ok_or("record is not an object")?;
            let prev_rev = ro.get("rev").and_then(|r| r.as_u64()).unwrap_or(0);
            ro.insert("value".into(), new_val);
            ro.insert("rev".into(), Value::from(prev_rev + 1));
            if tool.version == "v2" {
                ro.entry("tags").or_insert_with(|| Value::Array(Vec::new()));
                ro.insert("writer".into(), Value::from("v2"));
            }
            // v1 writer deliberately does not touch unknown fields (tags/writer).
            write_atomic(&path, &canonical(&v), Some(&path))?;
            Ok(format!(
                "WRITE_OK key={key} rev={} schema={}",
                prev_rev + 1,
                schema
            ))
        }
        "migrate" => {
            if !tool.can_migrate {
                return Err(format!(
                    "migrate not supported by state tool {}",
                    tool.version
                ));
            }
            let _lock = acquire_lock(&path)?;
            recover(tool, &path)?;
            let (v, raw) = read_state_raw(&path)?;
            let schema = check_readable(tool, &v)?;
            let target = tool.own_schema;
            if effective_format(&v) >= target {
                return Ok(format!("MIGRATE_NOOP schema={schema}"));
            }
            let pre = sha256_hex(&raw);
            let post_v = transform_to(&v, schema, target);
            let post_bytes = canonical(&post_v);
            let post = sha256_hex(&post_bytes);
            let journal = Journal {
                txid: format!("mig-{pre}"),
                from_schema: schema,
                to_schema: target,
                pre_sha256: pre.clone(),
                post_sha256: post.clone(),
                phase: "prepared".to_string(),
            };
            let jp = journal_path(&path);
            write_atomic(
                &jp,
                &canonical(&serde_json::to_value(&journal).unwrap()),
                None,
            )?;
            if failpoint().as_deref() == Some("after-journal") {
                std::process::exit(75);
            }
            write_atomic(&path, &post_bytes, Some(&path))?;
            if failpoint().as_deref() == Some("renamed") {
                std::process::exit(75);
            }
            let done = Journal {
                phase: "committed".into(),
                ..journal
            };
            write_atomic(&jp, &canonical(&serde_json::to_value(&done).unwrap()), None)?;
            std::fs::remove_file(&jp).map_err(|e| format!("remove journal: {e}"))?;
            if let Some(dir) = path.parent() {
                fsync_dir(dir)?;
            }
            Ok(format!("MIGRATE_OK schema={target} pre={pre} post={post}"))
        }
        "recover-rollback" => {
            if !tool.can_migrate {
                return Err(format!(
                    "recover-rollback requires a migrating tool (current {})",
                    tool.version
                ));
            }
            let _lock = acquire_lock(&path)?;
            let jp = journal_path(&path);
            if !jp.exists() {
                return Ok("RECOVERY_NONE".to_string());
            }
            let jbytes = std::fs::read(&jp).map_err(|e| format!("read journal: {e}"))?;
            let j: Journal =
                serde_json::from_slice(&jbytes).map_err(|e| format!("journal parse: {e}"))?;
            if j.phase != "prepared" {
                std::fs::remove_file(&jp).map_err(|e| format!("remove journal: {e}"))?;
                if let Some(dir) = path.parent() {
                    fsync_dir(dir)?;
                }
                return Ok("RECOVERY_ALREADY_COMMITTED journal-cleaned".to_string());
            }
            let (_v, raw) = read_state_raw(&path)?;
            let cur = sha256_hex(&raw);
            if cur == j.pre_sha256 {
                std::fs::remove_file(&jp).map_err(|e| format!("remove journal: {e}"))?;
                if let Some(dir) = path.parent() {
                    fsync_dir(dir)?;
                }
                return Ok("RECOVERY_ROLLBACK_OK kept-pre-image".to_string());
            }
            if cur == j.post_sha256 {
                std::fs::remove_file(&jp).map_err(|e| format!("remove journal: {e}"))?;
                if let Some(dir) = path.parent() {
                    fsync_dir(dir)?;
                }
                return Ok("RECOVERY_ALREADY_APPLIED journal-cleaned".to_string());
            }
            Err(format!(
                "recovery refused: state sha {cur} is neither pre {} nor post {} (user writes since journal?)",
                j.pre_sha256, j.post_sha256
            ))
        }
        other => Err(format!("unknown op {other}")),
    }
}
