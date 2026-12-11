//! Minimal PE/UKI section reader: extract `.osrel` and `.cmdline`
//! without loading the whole UKI into memory.

use std::fs::File;
use std::os::unix::fs::FileExt;

pub struct PeSection {
    pub name: String,
    pub offset: u64,
    pub size: u64,
}

pub fn sections(f: &File) -> Result<Vec<PeSection>, String> {
    let mut dos = [0u8; 64];
    f.read_exact_at(&mut dos, 0)
        .map_err(|e| format!("read DOS header: {e}"))?;
    if &dos[0..2] != b"MZ" {
        return Err("not a PE/UKI file (no MZ)".to_string());
    }
    let pe_off = u32::from_le_bytes(dos[0x3c..0x40].try_into().unwrap()) as u64;
    let mut sig = [0u8; 4];
    f.read_exact_at(&mut sig, pe_off)
        .map_err(|e| format!("read PE sig: {e}"))?;
    if &sig != b"PE\0\0" {
        return Err("PE signature missing".to_string());
    }
    let mut coff = [0u8; 20];
    f.read_exact_at(&mut coff, pe_off + 4)
        .map_err(|e| format!("read COFF: {e}"))?;
    let nsec = u16::from_le_bytes([coff[2], coff[3]]) as usize;
    let opt_size = u16::from_le_bytes([coff[16], coff[17]]) as u64;
    let table_off = pe_off + 4 + 20 + opt_size;
    let mut out = Vec::new();
    for i in 0..nsec {
        let mut sec = [0u8; 40];
        f.read_exact_at(&mut sec, table_off + (i as u64) * 40)
            .map_err(|e| format!("read section {i}: {e}"))?;
        let name = String::from_utf8_lossy(&sec[0..8])
            .trim_end_matches('\0')
            .to_string();
        let raw_size = u32::from_le_bytes(sec[16..20].try_into().unwrap()) as u64;
        let raw_ptr = u32::from_le_bytes(sec[20..24].try_into().unwrap()) as u64;
        out.push(PeSection {
            name,
            offset: raw_ptr,
            size: raw_size,
        });
    }
    Ok(out)
}

pub fn section_bytes(f: &File, name: &str) -> Result<Option<Vec<u8>>, String> {
    for s in sections(f)? {
        if s.name == name {
            if s.size > 1024 * 1024 {
                return Err(format!(
                    "section {name} unexpectedly large ({} bytes)",
                    s.size
                ));
            }
            let mut buf = vec![0u8; s.size as usize];
            f.read_exact_at(&mut buf, s.offset)
                .map_err(|e| format!("read section {name}: {e}"))?;
            return Ok(Some(buf));
        }
    }
    Ok(None)
}

/// `.osrel` section decoded as key=value text (trailing NULs stripped).
pub fn uki_osrel(f: &File) -> Result<Option<std::collections::BTreeMap<String, String>>, String> {
    match section_bytes(f, ".osrel")? {
        None => Ok(None),
        Some(bytes) => {
            let end = bytes.iter().position(|&b| b == 0).unwrap_or(bytes.len());
            let text = String::from_utf8_lossy(&bytes[..end]).to_string();
            Ok(Some(crate::system::parse_os_release_text(&text)))
        }
    }
}

/// `.cmdline` tokens (trailing NUL stripped).
pub fn uki_cmdline(f: &File) -> Result<Vec<String>, String> {
    match section_bytes(f, ".cmdline")? {
        None => Ok(Vec::new()),
        Some(bytes) => {
            let end = bytes.iter().position(|&b| b == 0).unwrap_or(bytes.len());
            let text = String::from_utf8_lossy(&bytes[..end]);
            Ok(text.split_whitespace().map(|s| s.to_string()).collect())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn synthetic_uki(osrel: &str, cmdline: &str) -> Vec<u8> {
        // Minimal PE: DOS(64) + PE sig + COFF(20) + opt(0) + 2 sections.
        let mut buf = vec![0u8; 64];
        buf[0..2].copy_from_slice(b"MZ");
        buf[0x3c..0x40].copy_from_slice(&64u32.to_le_bytes());
        buf.extend_from_slice(b"PE\0\0");
        let coff_off = buf.len();
        buf.extend_from_slice(&[0u8; 20]);
        buf[coff_off + 2..coff_off + 4].copy_from_slice(&2u16.to_le_bytes());
        let sec_off = buf.len();
        let data1_off = sec_off + 80;
        let data2_off = data1_off + 0x100;
        let mk = |buf: &mut Vec<u8>, idx: usize, name: &[u8], size: u32, ptr: u32| {
            let base = sec_off + idx * 40;
            buf[base..base + name.len()].copy_from_slice(name);
            buf[base + 16..base + 20].copy_from_slice(&size.to_le_bytes());
            buf[base + 20..base + 24].copy_from_slice(&ptr.to_le_bytes());
        };
        buf.resize(data2_off + 0x100, 0);
        mk(&mut buf, 0, b".osrel", osrel.len() as u32, data1_off as u32);
        mk(
            &mut buf,
            1,
            b".cmdline",
            cmdline.len() as u32,
            data2_off as u32,
        );
        buf[data1_off..data1_off + osrel.len()].copy_from_slice(osrel.as_bytes());
        buf[data2_off..data2_off + cmdline.len()].copy_from_slice(cmdline.as_bytes());
        buf
    }

    #[test]
    fn parse_synthetic_uki() {
        let bytes = synthetic_uki(
            "ID=ladentra\nVERSION_ID=\"0.2.0\"\n",
            "usrhash=abc123 console=tty0\0",
        );
        let path = std::env::temp_dir().join("u04-test-uki.efi");
        std::fs::File::create(&path)
            .unwrap()
            .write_all(&bytes)
            .unwrap();
        let f = File::open(&path).unwrap();
        let osrel = uki_osrel(&f).unwrap().unwrap();
        assert_eq!(osrel.get("VERSION_ID").map(|s| s.as_str()), Some("0.2.0"));
        assert_eq!(uki_cmdline(&f).unwrap()[0], "usrhash=abc123");
        let _ = std::fs::remove_file(&path);
    }
}
