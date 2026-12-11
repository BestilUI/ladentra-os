//! Discovery of the *actual* active mapping (cmdline usrhash, dm-verity
//! table, lsblk PARTUUIDs, EFI variables). Names like A/B are never
//! trusted; ambiguity fails closed.

use crate::gpt::usrhash_guids;
use crate::paths::Paths;
use crate::state::read_file_string;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

pub trait CmdRunner {
    /// Run a command; Ok(stdout) on exit 0, Err(stderr-ish) otherwise.
    fn run(&self, prog: &str, args: &[&str]) -> Result<String, String>;
}

pub struct ProdRunner;

impl CmdRunner for ProdRunner {
    fn run(&self, prog: &str, args: &[&str]) -> Result<String, String> {
        let out = std::process::Command::new(prog)
            .args(args)
            .output()
            .map_err(|e| format!("run {prog}: {e}"))?;
        let stdout = String::from_utf8_lossy(&out.stdout).to_string();
        if out.status.success() {
            Ok(stdout)
        } else {
            Err(format!(
                "{prog} {} failed ({}): {}",
                args.join(" "),
                out.status,
                String::from_utf8_lossy(&out.stderr).trim()
            ))
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ActivePair {
    pub usrhash: String,
    pub usr_uuid: String,
    pub verity_uuid: String,
    pub usr_device: String,
    pub verity_device: String,
}

#[derive(Debug, Clone)]
pub struct SystemInfo {
    pub active: ActivePair,
    pub machine_id: String,
    pub current_entry: Option<String>,
    pub boot_count_path: Option<String>,
    pub esp_entries: Vec<String>,
    pub esp_free_bytes: u64,
    pub rootfs_profile: String,
    pub arch: String,
    pub running_version_id: Option<String>,
    pub disk_device: Option<PathBuf>,
}

pub fn parse_os_release_text(text: &str) -> BTreeMap<String, String> {
    let mut map = BTreeMap::new();
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((k, v)) = line.split_once('=') {
            let mut val = v.trim().to_string();
            if val.len() >= 2 && val.starts_with('"') && val.ends_with('"') {
                val = val[1..val.len() - 1]
                    .replace("\\\"", "\"")
                    .replace("\\\\", "\\");
            }
            map.insert(k.trim().to_string(), val);
        }
    }
    map
}

pub fn read_efivar_string(paths: &Paths, name: &str) -> Option<String> {
    let data = std::fs::read(paths.efivar_path(name)).ok()?;
    if data.len() < 4 {
        return None;
    }
    let units: Vec<u16> = data[4..]
        .chunks_exact(2)
        .map(|c| u16::from_le_bytes([c[0], c[1]]))
        .take_while(|&u| u != 0)
        .collect();
    Some(String::from_utf16_lossy(&units))
}

fn parse_dm_table(out: &str) -> Result<(String, String, String), String> {
    // 0 <sectors> verity 1 <data> <hash> <db> <hb> <blocks> <off> sha256 <root> <salt>
    for line in out.lines() {
        let f: Vec<&str> = line.split_whitespace().collect();
        if f.len() >= 11 && f[2] == "verity" {
            if let Some(pos) = f.iter().position(|x| *x == "sha256") {
                if pos + 1 < f.len() {
                    return Ok((f[4].to_string(), f[5].to_string(), f[pos + 1].to_string()));
                }
            }
            return Err("dm table: sha256 root hash not found".to_string());
        }
    }
    Err("dm table usr: no verity target line".to_string())
}

fn parse_lsblk_pairs(out: &str) -> Vec<BTreeMap<String, String>> {
    let mut rows = Vec::new();
    for line in out.lines() {
        let mut row = BTreeMap::new();
        for part in line.split_whitespace() {
            if let Some((k, v)) = part.split_once('=') {
                row.insert(k.to_string(), v.trim_matches('"').to_string());
            }
        }
        if !row.is_empty() {
            rows.push(row);
        }
    }
    rows
}

fn parent_disk(dev: &Path) -> Option<PathBuf> {
    // /dev/vda2 -> /dev/vda ; /dev/nvme0n1p2 -> /dev/nvme0n1 ; /dev/mmcblk0p2 -> /dev/mmcblk0
    let name = dev.file_name()?.to_str()?;
    let stem = name.trim_end_matches(|c: char| c.is_ascii_digit());
    let stem = if stem.ends_with('p') && stem.len() >= 2 {
        &stem[..stem.len() - 1]
    } else {
        stem
    };
    if stem.is_empty() || stem == name {
        return None;
    }
    Some(dev.with_file_name(stem))
}

pub fn collect(paths: &Paths, runner: &dyn CmdRunner) -> Result<SystemInfo, String> {
    // cmdline usrhash (exactly one token)
    let cmdline = read_file_string(&paths.proc_cmdline)?;
    let mut hashes: Vec<&str> = cmdline
        .split_whitespace()
        .filter_map(|t| t.strip_prefix("usrhash="))
        .collect();
    if hashes.len() != 1 {
        return Err(format!(
            "cmdline usrhash tokens = {} (ambiguous)",
            hashes.len()
        ));
    }
    let usrhash = hashes.remove(0).to_string();
    let (want_usr_uuid, want_ver_uuid) = usrhash_guids(&usrhash)?;

    // dm-verity active mapping
    let table = runner.run("dmsetup", &["table", "usr"])?;
    let (data_dev, hash_dev, root_hash) = parse_dm_table(&table)?;
    if root_hash != usrhash {
        return Err(format!(
            "dm-verity root hash {root_hash} != cmdline usrhash {usrhash}"
        ));
    }

    // PARTUUID resolution by major:minor
    let lsblk = runner.run("lsblk", &["-o", "NAME,MAJ:MIN,PARTUUID", "-n", "-P"])?;
    let rows = parse_lsblk_pairs(&lsblk);
    let by_majmin = |mm: &str| -> Result<String, String> {
        rows.iter()
            .find(|r| r.get("MAJ:MIN").map(|s| s.as_str()) == Some(mm))
            .and_then(|r| r.get("PARTUUID").cloned())
            .ok_or_else(|| format!("lsblk: no PARTUUID for {mm}"))
    };
    let usr_uuid = by_majmin(&data_dev)?.to_uppercase();
    let verity_uuid = by_majmin(&hash_dev)?.to_uppercase();
    if usr_uuid != want_usr_uuid || verity_uuid != want_ver_uuid {
        return Err(format!(
            "active mapping ambiguous: cmdline usrhash {usrhash} implies {want_usr_uuid}/{want_ver_uuid}, dm/lsblk gives {usr_uuid}/{verity_uuid}"
        ));
    }

    let machine_id = read_file_string(&paths.machine_id_file)?.trim().to_string();

    let current_entry = read_efivar_string(paths, "LoaderEntrySelected")
        .filter(|s| !s.is_empty())
        .or_else(|| {
            runner
                .run("bootctl", &["status", "--no-pager"])
                .ok()
                .and_then(|o| {
                    o.lines().find_map(|l| {
                        l.trim()
                            .strip_prefix("Current Entry:")
                            .map(|v| v.trim().to_string())
                    })
                })
        });

    let boot_count_path =
        read_efivar_string(paths, "LoaderBootCountPath").filter(|s| !s.is_empty());

    let mut esp_entries = Vec::new();
    match std::fs::read_dir(&paths.esp_linux_dir) {
        Ok(rd) => {
            for e in rd.flatten() {
                esp_entries.push(e.file_name().to_string_lossy().to_string());
            }
        }
        Err(e) => {
            return Err(format!(
                "read ESP dir {}: {e}",
                paths.esp_linux_dir.display()
            ))
        }
    }
    esp_entries.sort();

    let esp_free_bytes = esp_free(paths)?;

    let fstype = runner
        .run("findmnt", &["-n", "-o", "FSTYPE", "/"])?
        .trim()
        .to_string();
    let rootfs_profile = match fstype.as_str() {
        "ext4" => "ext4".to_string(),
        "btrfs" => {
            let opts = runner
                .run("findmnt", &["-n", "-o", "OPTIONS", "/"])
                .unwrap_or_default();
            if opts.contains("compress=zstd") {
                "btrfs-zstd".to_string()
            } else {
                "btrfs".to_string()
            }
        }
        other => return Err(format!("unsupported rootfs type {other}")),
    };

    let machine = runner.run("uname", &["-m"])?.trim().to_string();
    let arch = match machine.as_str() {
        "x86_64" => "x86-64".to_string(),
        other => other.to_string(),
    };

    let running_version_id = read_file_string(&paths.usr_os_release)
        .ok()
        .and_then(|t| parse_os_release_text(&t).remove("VERSION_ID"));

    let disk_device = resolve_disk_for_uuid(paths, &usr_uuid.to_lowercase());

    Ok(SystemInfo {
        active: ActivePair {
            usrhash,
            usr_uuid,
            verity_uuid,
            usr_device: data_dev,
            verity_device: hash_dev,
        },
        machine_id,
        current_entry,
        boot_count_path,
        esp_entries,
        esp_free_bytes,
        rootfs_profile,
        arch,
        running_version_id,
        disk_device,
    })
}

fn esp_free(paths: &Paths) -> Result<u64, String> {
    let cpath = std::ffi::CString::new(paths.esp_linux_dir.to_string_lossy().as_bytes())
        .map_err(|_| "esp path contains NUL".to_string())?;
    let mut st: libc::statvfs = unsafe { std::mem::zeroed() };
    let rc = unsafe { libc::statvfs(cpath.as_ptr(), &mut st) };
    if rc != 0 {
        return Err(format!("statvfs {} failed", paths.esp_linux_dir.display()));
    }
    Ok(st.f_bavail * st.f_frsize)
}

pub fn resolve_disk_for_uuid(paths: &Paths, uuid_lower: &str) -> Option<PathBuf> {
    if let Some(d) = &paths.gpt_disk_override {
        return Some(d.clone());
    }
    let link = paths.by_partuuid_dir.join(uuid_lower);
    let canon = std::fs::canonicalize(&link).ok()?;
    parent_disk(&canon)
}

pub fn device_for_uuid(paths: &Paths, uuid_lower: &str) -> PathBuf {
    paths.by_partuuid_dir.join(uuid_lower)
}

/// A physical slot: stable GPT position identity (name suffix + LBAs),
/// independent of the usrhash/PARTUUID of the release currently in it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PhysicalSlot {
    pub slot_id: String,
    pub usr_index: usize,
    pub verity_index: usize,
    pub usr_first_lba: u64,
    pub verity_first_lba: u64,
    pub usr_sectors: u64,
    pub verity_sectors: u64,
    pub usr_uuid: String,
    pub verity_uuid: String,
    pub usr_type: String,
    pub verity_type: String,
    pub usr_name: String,
    pub verity_name: String,
}

fn slot_suffix(name: &str, verity: bool) -> Option<String> {
    let base = name.strip_prefix("ladentra-usr-")?;
    let suf = if verity {
        base.strip_suffix("-verity")?
    } else {
        base
    };
    if suf.is_empty() || suf.contains('-') || suf.contains('/') {
        return None;
    }
    Some(suf.to_string())
}

/// Discover exactly two physical slots from GPT entries. Pairing is by
/// name suffix and adjacency (verity immediately follows usr). Exactly
/// two slots are required; anything else is ambiguous and fails closed.
pub fn discover_slots(gpt: &crate::gpt::Gpt) -> Result<Vec<PhysicalSlot>, String> {
    use crate::gpt::*;
    let mut slots = Vec::new();
    for e in &gpt.entries {
        let is_usr_type = e.type_guid == TYPE_USR_X86_64 || e.type_guid == TYPE_STAGING_USR_B;
        if !is_usr_type {
            continue;
        }
        let Some(sid) = slot_suffix(&e.name, false) else {
            continue;
        };
        let vname = format!("ladentra-usr-{sid}-verity");
        let Some(v) = gpt.entries.iter().find(|x| x.name == vname) else {
            return Err(format!(
                "slot {sid}: usr partition without matching verity partition"
            ));
        };
        let v_is_verity_type =
            v.type_guid == TYPE_USR_VERITY_X86_64 || v.type_guid == TYPE_STAGING_VERITY_B;
        if !v_is_verity_type {
            return Err(format!(
                "slot {sid}: partner {} has unexpected type {}",
                v.name, v.type_guid
            ));
        }
        if v.first_lba != e.first_lba + e.sectors() {
            return Err(format!(
                "slot {sid}: verity partition is not adjacent to usr partition"
            ));
        }
        slots.push(PhysicalSlot {
            slot_id: sid,
            usr_index: e.index,
            verity_index: v.index,
            usr_first_lba: e.first_lba,
            verity_first_lba: v.first_lba,
            usr_sectors: e.sectors(),
            verity_sectors: v.sectors(),
            usr_uuid: e.uuid.clone(),
            verity_uuid: v.uuid.clone(),
            usr_type: e.type_guid.clone(),
            verity_type: v.type_guid.clone(),
            usr_name: e.name.clone(),
            verity_name: v.name.clone(),
        });
    }
    slots.sort_by_key(|s| s.usr_first_lba);
    if slots.len() != 2 {
        return Err(format!(
            "ambiguous GPT layout: expected exactly 2 physical usr/verity slots, found {}",
            slots.len()
        ));
    }
    if slots[0].slot_id == slots[1].slot_id {
        return Err("ambiguous GPT layout: duplicate slot id".to_string());
    }
    Ok(slots)
}

/// The slot whose *current* GPT UUIDs match the runtime-active pair.
pub fn active_slot<'a>(
    slots: &'a [PhysicalSlot],
    sys: &SystemInfo,
) -> Result<&'a PhysicalSlot, String> {
    let matches: Vec<&PhysicalSlot> = slots
        .iter()
        .filter(|s| s.usr_uuid == sys.active.usr_uuid && s.verity_uuid == sys.active.verity_uuid)
        .collect();
    match matches.len() {
        1 => Ok(matches[0]),
        0 => Err(format!(
            "runtime-active pair {}/{} not found in GPT slots (ambiguous mapping)",
            sys.active.usr_uuid, sys.active.verity_uuid
        )),
        _ => Err("runtime-active pair matches multiple slots (ambiguous)".to_string()),
    }
}

#[allow(dead_code)]
fn _unused(_: &Path) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn os_release_parse() {
        let m = parse_os_release_text(
            "ID=ladentra\nVERSION_ID=\"0.2.0\"\n# c\nPRETTY_NAME=\"Ladentra OS (Development)\"\n",
        );
        assert_eq!(m.get("VERSION_ID").map(|s| s.as_str()), Some("0.2.0"));
        assert_eq!(m.get("ID").map(|s| s.as_str()), Some("ladentra"));
    }

    #[test]
    fn dm_table_parse() {
        let (d, h, r) = parse_dm_table(
            "0 1416304 verity 1 254:2 254:3 4096 4096 177038 1 sha256 abcdef 860f08c6\n",
        )
        .unwrap();
        assert_eq!(
            (d.as_str(), h.as_str(), r.as_str()),
            ("254:2", "254:3", "abcdef")
        );
    }

    #[test]
    fn parent_disk_cases() {
        assert_eq!(
            parent_disk(Path::new("/dev/vda2")),
            Some(PathBuf::from("/dev/vda"))
        );
        assert_eq!(
            parent_disk(Path::new("/dev/nvme0n1p2")),
            Some(PathBuf::from("/dev/nvme0n1"))
        );
        assert_eq!(
            parent_disk(Path::new("/dev/mmcblk0p2")),
            Some(PathBuf::from("/dev/mmcblk0"))
        );
    }
}
