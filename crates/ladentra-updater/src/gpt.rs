//! GPT reading/verification and staging-pair conversion.
//!
//! Reads primary and backup headers and entry arrays, verifies both
//! header CRCs and entry-array CRCs, requires primary == backup, checks
//! overlaps/duplicate UUIDs/bounds, and can convert a staging pair
//! (2A reservation types) to final DPS types with usrhash-derived UUIDs
//! (backup written first, then primary, each fsynced, then re-read and
//! verified, then the kernel partition table is asked to rescan).

use std::fs::{File, OpenOptions};
use std::os::unix::fs::FileExt;
use std::os::unix::io::AsRawFd;

pub const GPT_SIGNATURE: &[u8; 8] = b"EFI PART";
pub const TYPE_ESP: &str = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B";
pub const TYPE_USR_X86_64: &str = "8484680C-9521-48C6-9C11-B0720656F69E";
pub const TYPE_USR_VERITY_X86_64: &str = "77FF5F63-E7B6-4633-ACF4-1565B864C0E6";
pub const TYPE_ROOT_X86_64: &str = "4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709";
pub const TYPE_STAGING_USR_B: &str = "A89FD804-CEA2-5E20-A903-64AFC33D5510";
pub const TYPE_STAGING_VERITY_B: &str = "1BA9FB21-B9DE-5357-9004-1543549ECA0A";

const fn crc_table() -> [u32; 256] {
    let mut table = [0u32; 256];
    let mut i = 0;
    while i < 256 {
        let mut c = i as u32;
        let mut k = 0;
        while k < 8 {
            c = if c & 1 != 0 {
                0xEDB88320 ^ (c >> 1)
            } else {
                c >> 1
            };
            k += 1;
        }
        table[i] = c;
        i += 1;
    }
    table
}
static CRC_TABLE: [u32; 256] = crc_table();

pub fn crc32_ieee(data: &[u8]) -> u32 {
    let mut crc: u32 = 0xFFFF_FFFF;
    for &b in data {
        crc = CRC_TABLE[((crc ^ b as u32) & 0xFF) as usize] ^ (crc >> 8);
    }
    crc ^ 0xFFFF_FFFF
}

/// Canonical (uppercase) GUID string from GPT on-disk bytes (mixed endian).
pub fn guid_bytes_to_string(b: &[u8]) -> String {
    let d1 = u32::from_le_bytes([b[0], b[1], b[2], b[3]]);
    let d2 = u16::from_le_bytes([b[4], b[5]]);
    let d3 = u16::from_le_bytes([b[6], b[7]]);
    format!(
        "{:08X}-{:04X}-{:04X}-{:02X}{:02X}-{:02X}{:02X}{:02X}{:02X}{:02X}{:02X}",
        d1, d2, d3, b[8], b[9], b[10], b[11], b[12], b[13], b[14], b[15]
    )
}

pub fn guid_string_to_bytes(s: &str) -> Result<[u8; 16], String> {
    let hex: String = s.chars().filter(|c| *c != '-').collect();
    if hex.len() != 32 {
        return Err(format!("bad guid {s}"));
    }
    let mut raw = [0u8; 16];
    for i in 0..16 {
        raw[i] =
            u8::from_str_radix(&hex[2 * i..2 * i + 2], 16).map_err(|_| format!("bad guid {s}"))?;
    }
    let mut out = [0u8; 16];
    out[0..4].copy_from_slice(&raw[0..4].iter().rev().copied().collect::<Vec<_>>());
    out[4..6].copy_from_slice(&raw[4..6].iter().rev().copied().collect::<Vec<_>>());
    out[6..8].copy_from_slice(&raw[6..8].iter().rev().copied().collect::<Vec<_>>());
    out[8..16].copy_from_slice(&raw[8..16]);
    Ok(out)
}

/// usrhash halves -> canonical GUID strings (DPS derivation rule).
pub fn usrhash_guids(usrhash: &str) -> Result<(String, String), String> {
    if usrhash.len() != 64 || !usrhash.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("usrhash is not 64 hex chars".to_string());
    }
    let half = |h: &str| -> String {
        format!(
            "{}-{}-{}-{}-{}",
            &h[0..8].to_uppercase(),
            &h[8..12].to_uppercase(),
            &h[12..16].to_uppercase(),
            &h[16..20].to_uppercase(),
            &h[20..32].to_uppercase()
        )
    };
    Ok((half(&usrhash[0..32]), half(&usrhash[32..64])))
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GptEntry {
    pub index: usize,
    pub type_guid: String,
    pub uuid: String,
    pub first_lba: u64,
    pub last_lba: u64,
    pub name: String,
}

impl GptEntry {
    pub fn sectors(&self) -> u64 {
        self.last_lba - self.first_lba + 1
    }
}

#[derive(Debug, Clone)]
pub struct Gpt {
    pub sector_size: u64,
    pub disk_guid: String,
    pub alt_lba: u64,
    pub first_usable: u64,
    pub last_usable: u64,
    pub entries: Vec<GptEntry>,
    /// Raw entry-array bytes (num_entries * entry_size), primary copy.
    pub entries_bytes: Vec<u8>,
    pub num_entries: u32,
    pub entry_size: u32,
}

struct Header {
    bytes: Vec<u8>,
    header_size: u32,
    entries_lba: u64,
    num_entries: u32,
    entry_size: u32,
    entries_crc: u32,
    my_lba: u64,
    alt_lba: u64,
    first_usable: u64,
    last_usable: u64,
}

fn read_header_at(f: &File, sector: u64, ss: u64) -> Result<Header, String> {
    let mut buf = vec![0u8; ss as usize];
    f.read_exact_at(&mut buf, sector * ss)
        .map_err(|e| format!("read GPT header at lba {sector}: {e}"))?;
    if &buf[0..8] != GPT_SIGNATURE {
        return Err(format!("GPT signature missing at lba {sector}"));
    }
    let u32at =
        |off: usize| u32::from_le_bytes([buf[off], buf[off + 1], buf[off + 2], buf[off + 3]]);
    let u64at = |off: usize| u64::from_le_bytes(buf[off..off + 8].try_into().unwrap());
    let header_size = u32at(12);
    if header_size < 92 || header_size as usize > buf.len() {
        return Err(format!(
            "GPT header size {header_size} invalid at lba {sector}"
        ));
    }
    let stored_crc = u32at(16);
    let mut hdr = buf[..header_size as usize].to_vec();
    hdr[16..20].copy_from_slice(&[0, 0, 0, 0]);
    if crc32_ieee(&hdr) != stored_crc {
        return Err(format!("GPT header CRC mismatch at lba {sector}"));
    }
    let header = Header {
        bytes: Vec::new(),
        header_size,
        entries_lba: u64at(72),
        num_entries: u32at(80),
        entry_size: u32at(84),
        entries_crc: u32at(88),
        my_lba: u64at(24),
        alt_lba: u64at(32),
        first_usable: u64at(40),
        last_usable: u64at(48),
    };
    Ok(Header {
        bytes: buf,
        ..header
    })
}

fn read_entries_at(f: &File, hdr: &Header, ss: u64) -> Result<Vec<u8>, String> {
    let total = hdr.num_entries as u64 * hdr.entry_size as u64;
    if hdr.entry_size < 128 || total == 0 || total > 16 * 1024 * 1024 {
        return Err("GPT entry array size invalid".to_string());
    }
    let mut buf = vec![0u8; total as usize];
    f.read_exact_at(&mut buf, hdr.entries_lba * ss)
        .map_err(|e| format!("read GPT entries: {e}"))?;
    if crc32_ieee(&buf) != hdr.entries_crc {
        return Err("GPT entry array CRC mismatch".to_string());
    }
    Ok(buf)
}

/// Both GPT copies parsed independently (each CRC-verified), WITHOUT
/// the primary==backup equality requirement of `parse_gpt`. Used only
/// by the validated `gpt-reconcile` recovery path, which furthermore
/// requires the backup copy to match the durable pending transaction's
/// target exactly before any write.
#[derive(Debug, Clone)]
pub struct GptCopies {
    pub sector_size: u64,
    pub alt_lba: u64,
    pub entry_size: u32,
    pub num_entries: u32,
    pub first_usable: u64,
    pub last_usable: u64,
    pub primary_entries: Vec<u8>,
    pub backup_entries: Vec<u8>,
    pub primary_header_bytes: Vec<u8>,
    pub primary_entries_lba: u64,
}

pub fn parse_gpt_copies(f: &File, ss: u64) -> Result<GptCopies, String> {
    let primary = read_header_at(f, 1, ss)?;
    if primary.my_lba != 1 {
        return Err("primary GPT header my_lba != 1".to_string());
    }
    let alt = primary.alt_lba;
    if alt == 0 {
        return Err("GPT alt_lba is 0".to_string());
    }
    let backup = read_header_at(f, alt, ss)?;
    if backup.my_lba != alt || backup.alt_lba != 1 {
        return Err("backup GPT header LBA fields inconsistent".to_string());
    }
    if primary.num_entries != backup.num_entries || primary.entry_size != backup.entry_size {
        return Err("primary/backup GPT geometry mismatch".to_string());
    }
    if primary.first_usable != backup.first_usable || primary.last_usable != backup.last_usable {
        return Err("primary/backup GPT usable range mismatch".to_string());
    }
    let primary_entries = read_entries_at(f, &primary, ss)?;
    let backup_entries = read_entries_at(f, &backup, ss)?;
    Ok(GptCopies {
        sector_size: ss,
        alt_lba: alt,
        entry_size: primary.entry_size,
        num_entries: primary.num_entries,
        first_usable: primary.first_usable,
        last_usable: primary.last_usable,
        primary_entries,
        backup_entries,
        primary_header_bytes: primary.bytes.clone(),
        primary_entries_lba: primary.entries_lba,
    })
}

/// Write the primary GPT entries+header (fsynced), then strictly
/// re-verify the whole GPT (primary==backup enforced by parse_gpt).
pub fn write_primary_entries(
    disk: &std::path::Path,
    ss: u64,
    primary_header_bytes: &[u8],
    primary_entries_lba: u64,
    entries: &[u8],
) -> Result<(), String> {
    let f = OpenOptions::new()
        .read(true)
        .write(true)
        .open(disk)
        .map_err(|e| format!("open disk for GPT reconcile {}: {e}", disk.display()))?;
    f.write_all_at(entries, primary_entries_lba * ss)
        .map_err(|e| format!("write primary GPT entries: {e}"))?;
    f.sync_all()
        .map_err(|e| format!("fsync primary GPT entries: {e}"))?;
    let crc = crc32_ieee(entries);
    write_header_with_crc(&f, primary_header_bytes, 1, ss, crc)?;
    f.sync_all()
        .map_err(|e| format!("fsync primary GPT header: {e}"))?;
    parse_gpt(&f, ss)?;
    Ok(())
}

pub fn parse_gpt_file(path: &std::path::Path, sector_size: u64) -> Result<Gpt, String> {
    let f = File::open(path).map_err(|e| format!("open disk {}: {e}", path.display()))?;
    parse_gpt(&f, sector_size)
}

pub fn parse_gpt(f: &File, ss: u64) -> Result<Gpt, String> {
    let primary = read_header_at(f, 1, ss)?;
    if primary.my_lba != 1 {
        return Err("primary GPT header my_lba != 1".to_string());
    }
    let alt = primary.alt_lba;
    if alt == 0 {
        return Err("GPT alt_lba is 0".to_string());
    }
    let backup = read_header_at(f, alt, ss)?;
    if backup.my_lba != alt || backup.alt_lba != 1 {
        return Err("backup GPT header LBA fields inconsistent".to_string());
    }
    if primary.num_entries != backup.num_entries || primary.entry_size != backup.entry_size {
        return Err("primary/backup GPT geometry mismatch".to_string());
    }
    let p_entries = read_entries_at(f, &primary, ss)?;
    let b_entries = read_entries_at(f, &backup, ss)?;
    if p_entries != b_entries {
        return Err("primary/backup GPT entry arrays differ".to_string());
    }
    if primary.first_usable != backup.first_usable || primary.last_usable != backup.last_usable {
        return Err("primary/backup GPT usable range mismatch".to_string());
    }
    let mut entries = Vec::new();
    let es = primary.entry_size as usize;
    for i in 0..primary.num_entries as usize {
        let e = &p_entries[i * es..(i + 1) * es];
        if e[0..16].iter().all(|&b| b == 0) {
            continue;
        }
        let type_guid = guid_bytes_to_string(&e[0..16]);
        let uuid = guid_bytes_to_string(&e[16..32]);
        let first = u64::from_le_bytes(e[32..40].try_into().unwrap());
        let last = u64::from_le_bytes(e[40..48].try_into().unwrap());
        let mut name_units = Vec::new();
        for c in e[56..128].chunks_exact(2) {
            let v = u16::from_le_bytes([c[0], c[1]]);
            if v == 0 {
                break;
            }
            name_units.push(v);
        }
        let name = String::from_utf16_lossy(&name_units);
        entries.push(GptEntry {
            index: i,
            type_guid,
            uuid,
            first_lba: first,
            last_lba: last,
            name,
        });
    }
    // Overlap + duplicate UUID + bounds checks (fail closed).
    let mut sorted = entries.clone();
    sorted.sort_by_key(|e| e.first_lba);
    for w in sorted.windows(2) {
        if w[0].last_lba >= w[1].first_lba {
            return Err(format!(
                "GPT partitions overlap: {} and {}",
                w[0].name, w[1].name
            ));
        }
    }
    for i in 0..entries.len() {
        for j in i + 1..entries.len() {
            if entries[i].uuid == entries[j].uuid {
                return Err(format!("GPT duplicate partition UUID {}", entries[i].uuid));
            }
        }
        let e = &entries[i];
        if e.first_lba > e.last_lba
            || e.first_lba < primary.first_usable
            || e.last_lba > primary.last_usable
        {
            return Err(format!("GPT partition {} out of usable bounds", e.name));
        }
    }
    let disk_guid = guid_bytes_to_string(&primary.bytes[56..72]);
    Ok(Gpt {
        sector_size: ss,
        disk_guid,
        alt_lba: alt,
        first_usable: primary.first_usable,
        last_usable: primary.last_usable,
        entries,
        entries_bytes: p_entries,
        num_entries: primary.num_entries,
        entry_size: primary.entry_size,
    })
}

/// Patch type+UUID of two entries in a raw entry-array copy.
pub fn patch_entries(
    entries_bytes: &[u8],
    entry_size: u32,
    usr_index: usize,
    verity_index: usize,
    usr_type: &str,
    verity_type: &str,
    usr_uuid: &str,
    verity_uuid: &str,
) -> Result<Vec<u8>, String> {
    let mut out = entries_bytes.to_vec();
    let es = entry_size as usize;
    let patch = |out: &mut Vec<u8>, idx: usize, ty: &str, uu: &str| -> Result<(), String> {
        let base = idx * es;
        if base + 128 > out.len() {
            return Err("entry index out of range".to_string());
        }
        out[base..base + 16].copy_from_slice(&guid_string_to_bytes(ty)?);
        out[base + 16..base + 32].copy_from_slice(&guid_string_to_bytes(uu)?);
        Ok(())
    };
    patch(&mut out, usr_index, usr_type, usr_uuid)?;
    patch(&mut out, verity_index, verity_type, verity_uuid)?;
    Ok(out)
}

fn write_header_with_crc(
    f: &File,
    hdr_bytes: &[u8],
    at_lba: u64,
    ss: u64,
    entries_crc: u32,
) -> Result<(), String> {
    let mut hdr = hdr_bytes.to_vec();
    hdr[88..92].copy_from_slice(&entries_crc.to_le_bytes());
    hdr[16..20].copy_from_slice(&[0, 0, 0, 0]);
    let header_size = u32::from_le_bytes(hdr[12..16].try_into().unwrap()) as usize;
    let crc = crc32_ieee(&hdr[..header_size]);
    hdr[16..20].copy_from_slice(&crc.to_le_bytes());
    if hdr.len() < ss as usize {
        hdr.resize(ss as usize, 0);
    }
    f.write_all_at(&hdr[..ss as usize], at_lba * ss)
        .map_err(|e| format!("write GPT header at {at_lba}: {e}"))?;
    f.sync_all().map_err(|e| format!("fsync GPT header: {e}"))?;
    Ok(())
}

/// Convert the staging pair at (usr_index, verity_index) to final DPS
/// types/UUIDs. Writes backup first, then primary, fsyncing each step.
pub fn convert_staging_pair(
    disk: &std::path::Path,
    gpt: &Gpt,
    usr_index: usize,
    verity_index: usize,
    usr_uuid: &str,
    verity_uuid: &str,
) -> Result<(), String> {
    let patched = patch_entries(
        &gpt.entries_bytes,
        gpt.entry_size,
        usr_index,
        verity_index,
        TYPE_USR_X86_64,
        TYPE_USR_VERITY_X86_64,
        usr_uuid,
        verity_uuid,
    )?;
    let new_crc = crc32_ieee(&patched);
    let ss = gpt.sector_size;
    let f = OpenOptions::new()
        .read(true)
        .write(true)
        .open(disk)
        .map_err(|e| format!("open disk for GPT write {}: {e}", disk.display()))?;
    let primary = read_header_at(&f, 1, ss)?;
    let backup = read_header_at(&f, gpt.alt_lba, ss)?;
    // Backup first.
    f.write_all_at(&patched, backup.entries_lba * ss)
        .map_err(|e| format!("write backup GPT entries: {e}"))?;
    f.sync_all()
        .map_err(|e| format!("fsync backup GPT entries: {e}"))?;
    write_header_with_crc(&f, &backup.bytes, gpt.alt_lba, ss, new_crc)?;
    // Test-only deterministic crash point (U0-6-R): backup GPT is
    // durable, primary not yet written. Compiled out of release
    // builds (U0-7A); no effect when LAT_UPDATE_FAILPOINT is unset.
    #[cfg(debug_assertions)]
    if std::env::var("LAT_UPDATE_FAILPOINT").ok().as_deref() == Some("gpt-after-backup") {
        eprintln!("FAILPOINT gpt-after-backup: exiting 75 with backup durable, primary stale");
        std::process::exit(75);
    }
    // Then primary.
    f.write_all_at(&patched, primary.entries_lba * ss)
        .map_err(|e| format!("write primary GPT entries: {e}"))?;
    f.sync_all()
        .map_err(|e| format!("fsync primary GPT entries: {e}"))?;
    write_header_with_crc(&f, &primary.bytes, 1, ss, new_crc)?;
    // Kernel partition-table rescan is the caller's job (ops::rescan):
    // a whole-table BLKRRPART fails EBUSY on this image whenever the root
    // partition is mounted (verified in diag3: blockdev --rereadpt also
    // EBUSY, while per-partition `partx -u` succeeds). This function only
    // writes and re-verifies the on-disk GPT.
    // Re-read and verify from disk.
    let after = parse_gpt(&f, ss)?;
    for (idx, want_uuid, want_type) in [
        (usr_index, usr_uuid, TYPE_USR_X86_64),
        (verity_index, verity_uuid, TYPE_USR_VERITY_X86_64),
    ] {
        let e = after
            .entries
            .iter()
            .find(|e| e.index == idx)
            .ok_or_else(|| format!("entry {idx} missing after conversion"))?;
        if e.uuid != want_uuid || e.type_guid != want_type {
            return Err(format!(
                "GPT conversion verify failed for entry {idx}: {e:?}"
            ));
        }
    }
    Ok(())
}

pub fn detect_sector_size(f: &File) -> u64 {
    let mut v: libc::c_int = 512;
    const BLKSSZGET: libc::c_ulong = 0x8004_1268; // _IOR(0x12, 104, 4)
    let rc = unsafe { libc::ioctl(f.as_raw_fd(), BLKSSZGET, &mut v as *mut libc::c_int) };
    if rc == 0 && (v == 512 || v == 4096) {
        v as u64
    } else {
        512
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crc32_known() {
        assert_eq!(crc32_ieee(b"123456789"), 0xCBF43926);
    }

    #[test]
    fn guid_roundtrip_and_usrhash_halves() {
        let (a, b) =
            usrhash_guids("1baf601a28521bb9b28528adb548b9021aa663815a82f384a11f1202f7230865")
                .unwrap();
        assert_eq!(a, "1BAF601A-2852-1BB9-B285-28ADB548B902");
        assert_eq!(b, "1AA66381-5A82-F384-A11F-1202F7230865");
        for g in [a, b, TYPE_USR_X86_64.to_string()] {
            assert_eq!(guid_bytes_to_string(&guid_string_to_bytes(&g).unwrap()), g);
        }
    }
}
