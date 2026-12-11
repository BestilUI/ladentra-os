//! End-to-end fake-system test (schema v2): synthetic GPT disk, partition
//! files, ESP, efivars, fake runner. Flow: init on A -> install R1 into
//! staging B -> bless-window reconcile accept -> replay reject ->
//! rollback to A -> install R2 into reused A slot (R0 UKI evicted before
//! writes) -> accept -> rollback to R1 -> anti-replay rejects ->
//! fault transaction into A -> health mismatch -> reconcile failed.
//! Plus tamper, GPT corruption, lock and stream-mutation negatives.

use ladentra_updater::gpt::*;
use ladentra_updater::ops;
use ladentra_updater::paths::{Paths, EFI_GUID};
use ladentra_updater::state::{hex_encode, State};
use ladentra_updater::system::CmdRunner;
use sha2::{Digest, Sha256};
use std::cell::RefCell;
use std::collections::HashMap;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

const A_HASH: &str = concat!(
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
);
const B_HASH: &str = concat!(
    "cccccccccccccccccccccccccccccccc",
    "dddddddddddddddddddddddddddddddd"
);
const C_HASH: &str = concat!(
    "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
    "ffffffffffffffffffffffffffffffff"
);
const KEY_ID: &str = "u0-4-test-1";
const A_ENTRY: &str = "ladentra-7.3.7-arch1-1.efi";
const ESP_UUID: &str = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAA1";
const ROOT_UUID: &str = "BBBBBBBB-BBBB-4BBB-8BBB-BBBBBBBBBBB1";
const STAGE_U_UUID: &str = "CCCCCCCC-CCCC-4CCC-8CCC-CCCCCCCCCCC1";
const STAGE_V_UUID: &str = "DDDDDDDD-DDDD-4DDD-8DDD-DDDDDDDDDDD1";

struct TempDir(PathBuf);
impl TempDir {
    fn new(tag: &str) -> TempDir {
        let p = std::env::temp_dir().join(format!("u04r-fake-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&p);
        std::fs::create_dir_all(&p).unwrap();
        TempDir(p)
    }
    fn p(&self) -> &Path {
        &self.0
    }
}
impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[derive(Default)]
struct FakeRunner {
    responses: RefCell<HashMap<String, (i32, String)>>,
    efivars_dir: PathBuf,
    calls: RefCell<Vec<String>>,
}

impl FakeRunner {
    fn set(&self, prog: &str, args: &[&str], out: &str) {
        self.responses
            .borrow_mut()
            .insert(format!("{prog} {}", args.join(" ")), (0, out.to_string()));
    }
}

impl CmdRunner for FakeRunner {
    fn run(&self, prog: &str, args: &[&str]) -> Result<String, String> {
        let key = format!("{prog} {}", args.join(" "));
        self.calls.borrow_mut().push(key.clone());
        if prog == "partx" {
            return Ok(String::new());
        }
        if prog == "bootctl" && args.first() == Some(&"set-preferred") {
            let entry = args[1];
            let path = self
                .efivars_dir
                .join(format!("LoaderEntryPreferred-{EFI_GUID}"));
            let mut bytes = vec![7, 0, 0, 0];
            for u in entry.encode_utf16() {
                bytes.extend_from_slice(&u.to_le_bytes());
            }
            bytes.extend_from_slice(&[0, 0]);
            std::fs::write(&path, bytes).map_err(|e| e.to_string())?;
            return Ok(String::new());
        }
        match self.responses.borrow().get(&key) {
            Some((0, out)) => Ok(out.clone()),
            Some((code, out)) => Err(format!("{key} rc={code}: {out}")),
            None => Err(format!("fake runner: no canned response for {key}")),
        }
    }
}

fn synthetic_uki(osrel_lines: &[&str], cmdline: &str) -> Vec<u8> {
    let osrel = osrel_lines.join("\n") + "\n";
    let mut buf = vec![0u8; 64];
    buf[0..2].copy_from_slice(b"MZ");
    buf[0x3c..0x40].copy_from_slice(&64u32.to_le_bytes());
    buf.extend_from_slice(b"PE\0\0");
    let coff = buf.len();
    buf.extend_from_slice(&[0u8; 20]);
    buf[coff + 2..coff + 4].copy_from_slice(&2u16.to_le_bytes());
    let sec = buf.len();
    let d1 = sec + 80;
    let d2 = d1 + 0x100;
    buf.resize(d2 + 0x100, 0);
    let mk = |buf: &mut Vec<u8>, i: usize, name: &[u8], size: u32, ptr: u32| {
        let b = sec + i * 40;
        buf[b..b + name.len()].copy_from_slice(name);
        buf[b + 16..b + 20].copy_from_slice(&size.to_le_bytes());
        buf[b + 20..b + 24].copy_from_slice(&ptr.to_le_bytes());
    };
    mk(&mut buf, 0, b".osrel", osrel.len() as u32, d1 as u32);
    mk(&mut buf, 1, b".cmdline", cmdline.len() as u32, d2 as u32);
    buf[d1..d1 + osrel.len()].copy_from_slice(osrel.as_bytes());
    buf[d2..d2 + cmdline.len()].copy_from_slice(cmdline.as_bytes());
    buf
}

fn write_gpt_disk(path: &Path, entries: &[(String, String, u64, u64, &str)]) -> Vec<u8> {
    let ss = 512u64;
    let total_sectors = 40000u64;
    let num: u32 = 128;
    let esize: u32 = 128;
    let entries_bytes_len = (num * esize) as usize;
    let mut arr = vec![0u8; entries_bytes_len];
    for (i, (ty, uu, first, sectors, name)) in entries.iter().enumerate() {
        let b = i * 128;
        arr[b..b + 16].copy_from_slice(&guid_string_to_bytes(ty).unwrap());
        arr[b + 16..b + 32].copy_from_slice(&guid_string_to_bytes(uu).unwrap());
        arr[b + 32..b + 40].copy_from_slice(&first.to_le_bytes());
        arr[b + 40..b + 48].copy_from_slice(&(first + sectors - 1).to_le_bytes());
        for (j, u) in name.encode_utf16().enumerate() {
            arr[b + 56 + j * 2..b + 58 + j * 2].copy_from_slice(&u.to_le_bytes());
        }
    }
    let entries_crc = crc32_ieee(&arr);
    let alt = total_sectors - 1;
    let entries_sectors = entries_bytes_len as u64 / ss;
    let mk_header = |my: u64, alt_lba: u64, entries_lba: u64| -> Vec<u8> {
        let mut h = vec![0u8; ss as usize];
        h[0..8].copy_from_slice(b"EFI PART");
        h[12..16].copy_from_slice(&92u32.to_le_bytes());
        h[24..32].copy_from_slice(&my.to_le_bytes());
        h[32..40].copy_from_slice(&alt_lba.to_le_bytes());
        h[40..48].copy_from_slice(&2048u64.to_le_bytes());
        h[48..56].copy_from_slice(&(alt - entries_sectors - 1).to_le_bytes());
        h[56..72].copy_from_slice(&[7u8; 16]);
        h[72..80].copy_from_slice(&entries_lba.to_le_bytes());
        h[80..84].copy_from_slice(&num.to_le_bytes());
        h[84..88].copy_from_slice(&esize.to_le_bytes());
        h[88..92].copy_from_slice(&entries_crc.to_le_bytes());
        let mut with_crc = h.clone();
        with_crc[16..20].copy_from_slice(&[0, 0, 0, 0]);
        let c = crc32_ieee(&with_crc[..92]);
        h[16..20].copy_from_slice(&c.to_le_bytes());
        h
    };
    let mut disk = vec![0u8; (total_sectors * ss) as usize];
    disk[512..1024].copy_from_slice(&mk_header(1, alt, 2));
    disk[2 * ss as usize..2 * ss as usize + entries_bytes_len].copy_from_slice(&arr);
    let b_header_lba = alt - entries_sectors;
    disk[(b_header_lba * ss) as usize..(b_header_lba * ss) as usize + entries_bytes_len]
        .copy_from_slice(&arr);
    disk[(alt * ss) as usize..(alt * ss) as usize + ss as usize].copy_from_slice(&mk_header(
        alt,
        1,
        b_header_lba,
    ));
    std::fs::write(path, &disk).unwrap();
    arr
}

struct Fixture {
    _td: TempDir,
    paths: Paths,
    runner: FakeRunner,
    disk_path: PathBuf,
    part_files: HashMap<String, PathBuf>,
    // current GPT uuids per partition device name (for lsblk/dm fakes)
    slot_uuids: RefCell<HashMap<String, (String, String)>>, // device -> (usr_uuid, ver_uuid) by majmin key below
}

impl Fixture {
    fn runner(&self) -> FakeRunner2<'_> {
        FakeRunner2(&self.runner)
    }
    fn lsblk_string(&self) -> String {
        let (a_u, a_v) = usrhash_guids(A_HASH).unwrap();
        let (b_u, b_v) = usrhash_guids(B_HASH).unwrap();
        let (c_u, c_v) = usrhash_guids(C_HASH).unwrap();
        let m = self.slot_uuids.borrow();
        let (sa_u, sa_v) = m.get("a").cloned().unwrap_or((a_u.clone(), a_v.clone()));
        let (sb_u, sb_v) = m
            .get("b")
            .cloned()
            .unwrap_or((STAGE_U_UUID.into(), STAGE_V_UUID.into()));
        let _ = (c_u, c_v);
        format!(
            "NAME=\"vda1\" MAJ:MIN=\"254:1\" PARTUUID=\"{}\"\n\
             NAME=\"vda2\" MAJ:MIN=\"254:2\" PARTUUID=\"{}\"\n\
             NAME=\"vda3\" MAJ:MIN=\"254:3\" PARTUUID=\"{}\"\n\
             NAME=\"vda4\" MAJ:MIN=\"254:4\" PARTUUID=\"{}\"\n\
             NAME=\"vda5\" MAJ:MIN=\"254:5\" PARTUUID=\"{}\"\n\
             NAME=\"vda6\" MAJ:MIN=\"254:6\" PARTUUID=\"{}\"\n",
            ESP_UUID.to_lowercase(),
            sa_u.to_lowercase(),
            sa_v.to_lowercase(),
            ROOT_UUID.to_lowercase(),
            sb_u.to_lowercase(),
            sb_v.to_lowercase(),
        )
    }
    fn refresh_lsblk(&self) {
        let s = self.lsblk_string();
        self.runner
            .set("lsblk", &["-o", "NAME,MAJ:MIN,PARTUUID", "-n", "-P"], &s);
    }
    fn set_dm(&self, usrhash: &str, data_mm: &str, hash_mm: &str) {
        self.runner.set(
            "dmsetup",
            &["table", "usr"],
            &format!("0 999 verity 1 {data_mm} {hash_mm} 4096 4096 100 1 sha256 {usrhash} 00\n"),
        );
    }
    fn set_slot_uuids(&self, slot: &str, usrhash: &str) {
        let (u, v) = usrhash_guids(usrhash).unwrap();
        self.slot_uuids
            .borrow_mut()
            .insert(slot.to_string(), (u, v));
        self.refresh_lsblk();
    }
    fn set_running(
        &self,
        usrhash: &str,
        version: Option<&str>,
        entry: &str,
        countpath: Option<&str>,
    ) {
        std::fs::write(
            &self.paths.proc_cmdline,
            format!("usrhash={usrhash} console=tty0 rw\n"),
        )
        .unwrap();
        let osrel = match version {
            Some(v) => format!("ID=ladentra\nVERSION_ID=\"{v}\"\n"),
            None => "ID=ladentra\n".to_string(),
        };
        std::fs::write(&self.paths.usr_os_release, osrel).unwrap();
        let we = |name: &str, val: &str| {
            let mut b = vec![7u8, 0, 0, 0];
            for u in val.encode_utf16() {
                b.extend_from_slice(&u.to_le_bytes());
            }
            b.extend_from_slice(&[0, 0]);
            std::fs::write(self.paths.efivar_path(name), b).unwrap();
        };
        we("LoaderEntrySelected", entry);
        match countpath {
            Some(cp) => we("LoaderBootCountPath", cp),
            None => {
                let _ = std::fs::remove_file(self.paths.efivar_path("LoaderBootCountPath"));
            }
        }
    }
    fn set_boot_id(&self, id: &str) {
        std::fs::write(&self.paths.boot_id_file, format!("{id}\n")).unwrap();
    }
    fn link_candidate_devices(&self, usrhash: &str, slot: &str) {
        let (u, v) = usrhash_guids(usrhash).unwrap();
        let src_u = self
            .part_files
            .get(&format!("{}-U", slot))
            .cloned()
            .unwrap_or_else(|| {
                self.part_files[&self
                    .slot_uuids
                    .borrow()
                    .get(slot)
                    .map(|x| x.0.to_lowercase())
                    .unwrap_or_default()]
                    .clone()
            });
        let _ = src_u;
        // Resolve via stored part_files keyed by initial uuids:
        let key_u = self
            .slot_uuids
            .borrow()
            .get(slot)
            .map(|x| x.0.to_lowercase())
            .unwrap_or_default();
        let key_v = self
            .slot_uuids
            .borrow()
            .get(slot)
            .map(|x| x.1.to_lowercase())
            .unwrap_or_default();
        let pu = self.part_files.get(&key_u).cloned().unwrap_or_else(|| {
            if slot == "a" {
                self.part_files[&usrhash_guids(A_HASH).unwrap().0.to_lowercase()].clone()
            } else {
                self.part_files[&STAGE_U_UUID.to_lowercase()].clone()
            }
        });
        let pv = self.part_files.get(&key_v).cloned().unwrap_or_else(|| {
            if slot == "a" {
                self.part_files[&usrhash_guids(A_HASH).unwrap().1.to_lowercase()].clone()
            } else {
                self.part_files[&STAGE_V_UUID.to_lowercase()].clone()
            }
        });
        let lu = self.paths.by_partuuid_dir.join(u.to_lowercase());
        let lv = self.paths.by_partuuid_dir.join(v.to_lowercase());
        if !lu.exists() {
            #[cfg(unix)]
            std::os::unix::fs::symlink(&pu, &lu).unwrap();
        }
        if !lv.exists() {
            #[cfg(unix)]
            std::os::unix::fs::symlink(&pv, &lv).unwrap();
        }
    }
}

struct FakeRunner2<'a>(&'a FakeRunner);
impl CmdRunner for FakeRunner2<'_> {
    fn run(&self, prog: &str, args: &[&str]) -> Result<String, String> {
        if prog == "veritysetup" {
            self.0
                .calls
                .borrow_mut()
                .push(format!("{prog} {}", args.join(" ")));
            return Ok(String::new());
        }
        self.0.run(prog, args)
    }
}

fn setup(tag: &str) -> Fixture {
    let td = TempDir::new(tag);
    let root = td.p().to_path_buf();
    let mut paths = Paths::under(&root);
    let (a_u, a_v) = usrhash_guids(A_HASH).unwrap();
    let disk_path = root.join("disk.img");
    let layout: Vec<(String, String, u64, u64, &str)> = vec![
        (TYPE_ESP.into(), ESP_UUID.into(), 2048, 2048, "ladentra-esp"),
        (
            TYPE_USR_X86_64.into(),
            a_u.clone(),
            4096,
            4096,
            "ladentra-usr-a",
        ),
        (
            TYPE_USR_VERITY_X86_64.into(),
            a_v.clone(),
            8192,
            512,
            "ladentra-usr-a-verity",
        ),
        (
            TYPE_ROOT_X86_64.into(),
            ROOT_UUID.into(),
            8704,
            2048,
            "ladentra-root",
        ),
        (
            TYPE_STAGING_USR_B.into(),
            STAGE_U_UUID.into(),
            10752,
            4096,
            "ladentra-usr-b",
        ),
        (
            TYPE_STAGING_VERITY_B.into(),
            STAGE_V_UUID.into(),
            14848,
            512,
            "ladentra-usr-b-verity",
        ),
    ];
    write_gpt_disk(&disk_path, &layout);
    paths.gpt_disk_override = Some(disk_path.clone());
    let mut part_files = HashMap::new();
    std::fs::create_dir_all(&paths.by_partuuid_dir).unwrap();
    std::fs::create_dir_all(root.join("devices")).unwrap();
    for (i, (_t, uu, _f, sectors, _n)) in layout.iter().enumerate() {
        let pf = root.join("devices").join(format!("vda{}", i + 1));
        std::fs::write(&pf, vec![0u8; (sectors * 512) as usize]).unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink(&pf, paths.by_partuuid_dir.join(uu.to_lowercase())).unwrap();
        part_files.insert(uu.to_lowercase(), pf);
    }
    std::fs::create_dir_all(&paths.esp_linux_dir).unwrap();
    let a_uki = synthetic_uki(
        &["ID=ladentra", "PRETTY_NAME=\"Ladentra OS\""],
        &format!("usrhash={A_HASH} console=tty0"),
    );
    std::fs::write(paths.esp_linux_dir.join(A_ENTRY), &a_uki).unwrap();
    let loader_dir = paths.loader_conf.parent().unwrap().to_path_buf();
    std::fs::create_dir_all(&loader_dir).unwrap();
    std::fs::write(&paths.loader_conf, "#timeout 3\n#console-mode keep\n").unwrap();
    std::fs::create_dir_all(&paths.efivars_dir).unwrap();
    let write_efivar = |name: &str, val: &str| {
        let mut b = vec![7u8, 0, 0, 0];
        for u in val.encode_utf16() {
            b.extend_from_slice(&u.to_le_bytes());
        }
        b.extend_from_slice(&[0, 0]);
        std::fs::write(paths.efivar_path(name), b).unwrap();
    };
    write_efivar("LoaderEntrySelected", A_ENTRY);
    std::fs::create_dir_all(paths.proc_cmdline.parent().unwrap()).unwrap();
    std::fs::write(
        &paths.proc_cmdline,
        format!("usrhash={A_HASH} console=tty0 rw root=gpt-auto\n"),
    )
    .unwrap();
    std::fs::create_dir_all(paths.usr_os_release.parent().unwrap()).unwrap();
    std::fs::write(
        &paths.usr_os_release,
        "ID=ladentra\nPRETTY_NAME=\"Ladentra OS\"\n",
    )
    .unwrap();
    std::fs::create_dir_all(paths.machine_id_file.parent().unwrap()).unwrap();
    std::fs::write(&paths.machine_id_file, "a084771df92e4ecd8559869a809f3bd0\n").unwrap();
    std::fs::create_dir_all(paths.boot_id_file.parent().unwrap()).unwrap();
    std::fs::write(&paths.boot_id_file, "boot-0000\n").unwrap();
    std::fs::create_dir_all(paths.managed_state_file().parent().unwrap()).unwrap();
    std::fs::write(
        &paths.managed_state_file(),
        "{\"app\":\"u04r-demo\",\"records\":{\"demo\":{\"rev\":1,\"value\":1}},\"schema\":1}\n",
    )
    .unwrap();
    std::fs::create_dir_all(&paths.keyring_dir).unwrap();
    // U0-6-R: preflight requires the state-gate service from the
    // running release (shared writable root).
    std::fs::create_dir_all(paths.gate_unit_file.parent().unwrap()).unwrap();
    std::fs::write(
        &paths.gate_unit_file,
        "[Unit]\nDescription=fixture gate\nBefore=basic.target\n[Service]\nExecStart=/opt/ladentra/state-gate.sh\n[Install]\nRequiredBy=boot-complete.target\n",
    )
    .unwrap();
    std::fs::create_dir_all(paths.gate_script_file.parent().unwrap()).unwrap();
    std::fs::write(&paths.gate_script_file, "#!/bin/bash\nexit 0\n").unwrap();
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(
            &paths.gate_script_file,
            std::fs::Permissions::from_mode(0o755),
        )
        .unwrap();
    }
    std::fs::create_dir_all(paths.gate_requires_link.parent().unwrap()).unwrap();
    {
        use std::os::unix::fs::symlink;
        symlink(&paths.gate_unit_file, &paths.gate_requires_link).unwrap();
    }
    let signing = ed25519_dalek::SigningKey::from_bytes(&[42u8; 32]);
    let pub_hex = hex_encode(&signing.verifying_key().to_bytes());
    std::fs::write(
        paths.keyring_dir.join("test.pub"),
        format!("key_id={KEY_ID}\npublic_key_hex={pub_hex}\nrevoked=false\n"),
    )
    .unwrap();
    let runner = FakeRunner {
        efivars_dir: paths.efivars_dir.clone(),
        ..Default::default()
    };
    let fx = Fixture {
        _td: td,
        paths,
        runner,
        disk_path,
        part_files,
        slot_uuids: RefCell::new(HashMap::new()),
    };
    fx.slot_uuids
        .borrow_mut()
        .insert("a".into(), (a_u.clone(), a_v.clone()));
    fx.slot_uuids
        .borrow_mut()
        .insert("b".into(), (STAGE_U_UUID.into(), STAGE_V_UUID.into()));
    fx.refresh_lsblk();
    fx.set_dm(A_HASH, "254:2", "254:3");
    fx.runner
        .set("findmnt", &["-n", "-o", "FSTYPE", "/"], "ext4\n");
    fx.runner
        .set("findmnt", &["-n", "-o", "OPTIONS", "/"], "rw,relatime\n");
    fx.runner.set("uname", &["-m"], "x86_64\n");
    fx.runner.set(
        "systemctl",
        &["show", "systemd-bless-boot.service", "-p", "Result"],
        "Result=success\n",
    );
    fx.runner.set(
        "systemctl",
        &["show", "ladentra-boot-health.service", "-p", "Result"],
        "Result=success\n",
    );
    fx.runner.set(
        "systemctl",
        &["show", "ladentra-update-health.service", "-p", "Result"],
        "Result=success\n",
    );
    fx.runner.set("systemctl", &["reboot", "--no-block"], "");
    fx
}

fn make_bundle(
    dir: &Path,
    version: &str,
    counter: u64,
    usrhash: &str,
    uki: &[u8],
    usr: &[u8],
    ver: &[u8],
) {
    std::fs::create_dir_all(dir).unwrap();
    let sha = |b: &[u8]| hex_encode(&Sha256::digest(b));
    let manifest = serde_json::json!({
        "schema_version": 1,
        "version_id": version,
        "release_counter": counter,
        "architecture": "x86-64",
        "rootfs_profile": "ext4",
        "environment_profile": "console",
        "usrhash": usrhash,
        "signing_key_id": KEY_ID,
        "components": [
            {"name": "usr.erofs", "size_bytes": usr.len(), "sha256": sha(usr)},
            {"name": "usr-verity.raw", "size_bytes": ver.len(), "sha256": sha(ver)},
            {"name": "ladentra.efi", "size_bytes": uki.len(), "sha256": sha(uki)},
        ],
        "state_compatibility": {"state_schema_min_readable": 1, "state_schema_target": 3, "rollback_compatible_with_previous": true}
    });
    let mbytes = serde_json::to_vec(&manifest).unwrap();
    let signing = ed25519_dalek::SigningKey::from_bytes(&[42u8; 32]);
    use ed25519_dalek::Signer;
    let sig = signing.sign(&mbytes);
    std::fs::write(dir.join("manifest.json"), &mbytes).unwrap();
    std::fs::write(dir.join("manifest.sig"), sig.to_bytes()).unwrap();
    std::fs::write(dir.join("usr.erofs"), usr).unwrap();
    std::fs::write(dir.join("usr-verity.raw"), ver).unwrap();
    std::fs::write(dir.join("ladentra.efi"), uki).unwrap();
}

fn do_install_activate(
    fx: &Fixture,
    state: &mut State,
    bundle_dir: &Path,
    expect_stage_only: bool,
    label: &str,
) -> ladentra_updater::system::SystemInfo {
    let runner = fx.runner();
    let (sys, _d, _g, physical, active) = ops::sync_slots(&fx.paths, &runner, state, true).unwrap();
    let bundle = ops::verified_bundle(&fx.paths, &runner, bundle_dir, state, &sys).unwrap();
    let plan = ops::build_plan(&fx.paths, &sys, &physical, &active, state, &bundle).unwrap();
    ops::begin_or_resume(&fx.paths, state, &bundle, &plan).unwrap();
    ops::stage_transaction(&fx.paths, &runner, state, &bundle, &sys).unwrap();
    if expect_stage_only {
        return sys;
    }
    ops::publish_transaction(&fx.paths, state, &bundle).unwrap();
    // Mirror the CLI activate flow: re-verify + re-plan with the counted
    // UKI already published (regression for eviction-scan self-match).
    let bundle2 = ops::verified_bundle(&fx.paths, &runner, bundle_dir, state, &sys).unwrap();
    let plan2 = ops::build_plan(&fx.paths, &sys, &physical, &active, state, &bundle2).unwrap();
    ops::begin_or_resume(&fx.paths, state, &bundle2, &plan2).unwrap();
    ops::activate_transaction(&fx.paths, &runner, state, &bundle2, false).unwrap();
    let _ = label;
    sys
}

#[test]
fn full_sequential_lifecycle() {
    let fx = setup("full");
    let paths = &fx.paths;
    let runner = fx.runner();
    let usr_b: Vec<u8> = (0..100_000u32).map(|i| (i % 251) as u8).collect();
    let usr_c: Vec<u8> = (0..110_000u32).map(|i| (i % 241) as u8).collect();
    let ver_bytes: Vec<u8> = (0..5000u32).map(|i| (i % 239) as u8).collect();
    let uki_b = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.2.0\""],
        &format!("usrhash={B_HASH} console=tty0"),
    );
    let uki_c = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.3.0\""],
        &format!("usrhash={C_HASH} console=tty0"),
    );
    let uki_fault = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.3.0-fault\""],
        &format!("usrhash={C_HASH} console=tty0"),
    );
    let base = fx
        .paths
        .state_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf();
    let dir_b = base.join("bundle-b");
    let dir_c = base.join("bundle-c");
    let dir_f = base.join("bundle-fault");
    make_bundle(&dir_b, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    make_bundle(&dir_c, "0.3.0", 101, C_HASH, &uki_c, &usr_c, &ver_bytes);
    make_bundle(
        &dir_f,
        "0.3.0-fault",
        102,
        C_HASH,
        &uki_fault,
        &usr_c,
        &ver_bytes,
    );

    // init: A slot release recorded, B slot empty
    let _lock = ops::acquire_lock(paths).unwrap();
    assert!(ops::acquire_lock(paths).is_err(), "second lock must fail");
    let mut state = ops::init_state(paths, &runner).unwrap();
    assert_eq!(state.schema, 2);
    assert_eq!(state.prev_good, None);
    let slot_a = state.slot("a").unwrap();
    assert_eq!(slot_a.release.as_ref().unwrap().usrhash, A_HASH);
    assert!(state.slot("b").unwrap().release.is_none());
    drop(_lock);

    // --- R1 into B (staging conversion) ---
    fx.link_candidate_devices(B_HASH, "b");
    let _lock = ops::acquire_lock(paths).unwrap();
    let sys = do_install_activate(&fx, &mut state, &dir_b, false, "r1");
    let _ = sys;
    drop(_lock);
    // GPT B pair finalized to B usrhash UUIDs
    let (_s, _d, _g, physical, _a) = ops::sync_slots(paths, &runner, &mut state, false).unwrap();
    let slot_b = physical.iter().find(|s| s.slot_id == "b").unwrap();
    let (bu, bv) = usrhash_guids(B_HASH).unwrap();
    assert_eq!(
        (slot_b.usr_uuid.as_str(), slot_b.verity_uuid.as_str()),
        (bu.as_str(), bv.as_str())
    );
    assert_eq!(slot_b.usr_type, TYPE_USR_X86_64);
    fx.set_slot_uuids("b", B_HASH);

    // pending conflict: newer counter while pending -> verifier rejects
    {
        let st = State::load(paths).unwrap();
        let sys_now = ladentra_updater::system::collect(paths, &runner).unwrap();
        assert!(ops::verified_bundle(paths, &runner, &dir_c, &st, &sys_now).is_err());
    }

    // simulate blessed B boot (countpath efivar stale, backslash form)
    fx.set_dm(B_HASH, "254:5", "254:6");
    fx.set_running(
        B_HASH,
        Some("0.2.0"),
        "ladentra-0.2.0.efi",
        Some("\\EFI\\Linux\\ladentra-0.2.0+2-1.efi"),
    );
    std::fs::rename(
        paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi"),
        paths.esp_linux_dir.join("ladentra-0.2.0.efi"),
    )
    .unwrap();
    assert!(
        ops::health_check(paths, &runner).is_ok(),
        "post-bless health-check via uncounted fallback"
    );
    // Assessment gate: without durable assessment, reconcile must refuse
    // even though counted disappeared (bless) and bless unit succeeded.
    fx.set_boot_id("boot-b1");
    let out = ops::reconcile(paths, &runner).unwrap();
    assert!(
        matches!(out, ops::ReconcileOutcome::CandidateBootNotAccepted(_)),
        "no-assessment must not accept: {out:?}"
    );
    assert_eq!(State::load(paths).unwrap().accepted_counter, 0);
    // Negative (U0-5-R2 invariant): format_rev=3 with numeric schema=3
    // would be unreadable by previous-release readers -> assess must
    // refuse before bless, regardless of the signed flag.
    {
        let mp = paths.managed_state_file();
        let mut v: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&mp).unwrap()).unwrap();
        v["schema"] = serde_json::json!(3);
        v["format_rev"] = serde_json::json!(3);
        std::fs::write(&mp, serde_json::to_vec_pretty(&v).unwrap()).unwrap();
    }
    let bad = ops::assess(paths, &runner);
    assert!(
        bad.is_err(),
        "numeric schema 3 + format_rev must fail assess: {bad:?}"
    );
    assert!(
        !paths.assessment_file().exists(),
        "no assessment on invariant failure"
    );
    // Same legacy document WITHOUT the format_rev extension: absence of
    // the extension field must not bypass the numeric-schema check.
    {
        let mp = paths.managed_state_file();
        let mut v: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&mp).unwrap()).unwrap();
        v["schema"] = serde_json::json!(3);
        v.as_object_mut().unwrap().remove("format_rev");
        std::fs::write(&mp, serde_json::to_vec_pretty(&v).unwrap()).unwrap();
    }
    let bad2 = ops::assess(paths, &runner);
    assert!(
        bad2.is_err(),
        "numeric schema 3 without format_rev must fail assess: {bad2:?}"
    );
    assert!(
        !paths.assessment_file().exists(),
        "no assessment on schema3-no-format_rev failure"
    );
    // Simulate the candidate release's migration service having run:
    // backward-compatible format (U0-5-R2): numeric schema stays 2,
    // effective revision is format_rev=3, fields preserved.
    {
        let mp = paths.managed_state_file();
        let mut v: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(&mp).unwrap()).unwrap();
        v["schema"] = serde_json::json!(2);
        v["format_rev"] = serde_json::json!(3);
        v["migrated_from"] = serde_json::json!(1);
        std::fs::write(&mp, serde_json::to_vec_pretty(&v).unwrap()).unwrap();
    }
    ops::assess(paths, &runner).unwrap();
    // Stale/foreign boot binding must be rejected.
    {
        let ap = paths.assessment_file();
        let mut v: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&ap).unwrap()).unwrap();
        v["boot_id"] = serde_json::Value::String("stale-boot".into());
        std::fs::write(&ap, serde_json::to_vec(&v).unwrap()).unwrap();
    }
    let out = ops::reconcile(paths, &runner).unwrap();
    assert!(
        matches!(out, ops::ReconcileOutcome::CandidateBootNotAccepted(_)),
        "stale assessment must not accept"
    );
    // Restore binding, then corrupt uncounted UKI: sha proof must reject.
    {
        let ap = paths.assessment_file();
        let mut v: serde_json::Value =
            serde_json::from_slice(&std::fs::read(&ap).unwrap()).unwrap();
        v["boot_id"] = serde_json::Value::String("boot-b1".into());
        std::fs::write(&ap, serde_json::to_vec(&v).unwrap()).unwrap();
    }
    let uncounted_path = paths.esp_linux_dir.join("ladentra-0.2.0.efi");
    let good_uki_bytes = std::fs::read(&uncounted_path).unwrap();
    std::fs::write(&uncounted_path, b"forged-uki").unwrap();
    let out = ops::reconcile(paths, &runner).unwrap();
    assert!(
        matches!(out, ops::ReconcileOutcome::CandidateBootNotAccepted(_)),
        "substituted UKI must not accept"
    );
    std::fs::write(&uncounted_path, &good_uki_bytes).unwrap();
    let out = ops::reconcile(paths, &runner).unwrap();
    assert_eq!(out, ops::ReconcileOutcome::Accepted);
    assert!(
        !paths.assessment_file().exists(),
        "assessment consumed on accept"
    );
    let st = State::load(paths).unwrap();
    assert_eq!(st.accepted_counter, 100);
    assert_eq!(st.floor_record.as_ref().unwrap().usrhash, B_HASH);
    assert_eq!(st.prev_good.as_ref().unwrap().usrhash, A_HASH);
    assert!(st.pending.is_none());

    // replay rejected (still on B)
    let sys_b = ladentra_updater::system::collect(paths, &runner).unwrap();
    assert!(ops::verified_bundle(paths, &runner, &dir_b, &st, &sys_b).is_err());

    // --- R2 into reused A slot (evicts R0/A) ---
    fx.link_candidate_devices(C_HASH, "a");
    let _lock = ops::acquire_lock(paths).unwrap();
    let mut st = State::load(paths).unwrap();
    let sys_b = do_install_activate(&fx, &mut st, &dir_c, false, "r2");
    let _ = sys_b;
    drop(_lock);
    // R0 UKI evicted, B UKI intact, counted R2 present
    assert!(
        !paths.esp_linux_dir.join(A_ENTRY).exists(),
        "R0 UKI must be evicted"
    );
    assert!(
        paths.esp_linux_dir.join("ladentra-0.2.0.efi").exists(),
        "R1 UKI intact"
    );
    assert!(
        paths.esp_linux_dir.join("ladentra-0.3.0+3-0.efi").exists(),
        "R2 counted published"
    );
    // GPT A slot now C UUIDs at same LBAs
    let sys_now = ladentra_updater::system::collect(paths, &runner).unwrap();
    let (_d, g2) = ops::disk_and_gpt(paths, &sys_now).unwrap();
    let (cu, cv) = usrhash_guids(C_HASH).unwrap();
    let ea = g2.entries.iter().find(|e| e.index == 1).unwrap();
    assert_eq!((ea.uuid.as_str(), ea.first_lba), (cu.as_str(), 4096));
    fx.set_slot_uuids("a", C_HASH);

    // simulate blessed R2 boot
    fx.set_dm(C_HASH, "254:2", "254:3");
    fx.set_running(
        C_HASH,
        Some("0.3.0"),
        "ladentra-0.3.0.efi",
        Some("\\EFI\\Linux\\ladentra-0.3.0+2-1.efi"),
    );
    std::fs::rename(
        paths.esp_linux_dir.join("ladentra-0.3.0+3-0.efi"),
        paths.esp_linux_dir.join("ladentra-0.3.0.efi"),
    )
    .unwrap();
    fx.set_boot_id("boot-r2");
    ops::assess(paths, &runner).unwrap();
    let out = ops::reconcile(paths, &runner).unwrap();
    assert_eq!(out, ops::ReconcileOutcome::Accepted);
    let st = State::load(paths).unwrap();
    assert_eq!(st.accepted_counter, 101);
    assert_eq!(st.prev_good.as_ref().unwrap().usrhash, B_HASH);
    assert_eq!(
        st.slot("a").unwrap().release.as_ref().unwrap().usrhash,
        C_HASH
    );
    assert_eq!(
        st.slot("b").unwrap().release.as_ref().unwrap().usrhash,
        B_HASH
    );

    // anti-replay both directions after rollback point (still on R2 here)
    let sys_c = ladentra_updater::system::collect(paths, &runner).unwrap();
    assert!(
        ops::verified_bundle(paths, &runner, &dir_b, &st, &sys_c).is_err(),
        "R1 downgrade must reject"
    );
    assert!(
        ops::verified_bundle(paths, &runner, &dir_c, &st, &sys_c).is_err(),
        "R2 replay must reject"
    );

    // --- rollback R2 -> R1 ---
    let _lock = ops::acquire_lock(paths).unwrap();
    ops::rollback(paths, &runner, false).unwrap();
    drop(_lock);
    let st = State::load(paths).unwrap();
    assert_eq!(st.accepted_counter, 101, "floor not lowered by rollback");
    assert_eq!(
        st.prev_good.as_ref().unwrap().usrhash,
        C_HASH,
        "toggle: prev_good now R2"
    );

    // simulate R1 boot again; reconcile is a no-op (no pending)
    fx.set_dm(B_HASH, "254:5", "254:6");
    fx.set_running(B_HASH, Some("0.2.0"), "ladentra-0.2.0.efi", None);
    let out = ops::reconcile(paths, &runner).unwrap();
    assert_eq!(out, ops::ReconcileOutcome::NoPending);

    // --- fault transaction into A slot (evicts R2), health failure, fallback reconcile ---
    let _lock = ops::acquire_lock(paths).unwrap();
    let mut st = State::load(paths).unwrap();
    do_install_activate(&fx, &mut st, &dir_f, false, "fault");
    drop(_lock);
    assert!(
        !paths.esp_linux_dir.join("ladentra-0.3.0.efi").exists(),
        "R2 UKI evicted by fault install"
    );
    assert!(
        paths.esp_linux_dir.join("ladentra-0.2.0.efi").exists(),
        "R1 UKI intact"
    );
    assert!(
        paths
            .esp_linux_dir
            .join("ladentra-0.3.0-fault+3-0.efi")
            .exists(),
        "fault counted present"
    );

    // fault candidate boot: loader renamed counted to +0-3 (exhausted), running still fault usr (C) with usr VERSION_ID 0.3.0
    std::fs::rename(
        paths.esp_linux_dir.join("ladentra-0.3.0-fault+3-0.efi"),
        paths.esp_linux_dir.join("ladentra-0.3.0-fault+0-3.efi"),
    )
    .unwrap();
    fx.set_dm(C_HASH, "254:2", "254:3");
    fx.set_running(
        C_HASH,
        Some("0.3.0"),
        "ladentra-0.3.0-fault.efi",
        Some("\\EFI\\Linux\\ladentra-0.3.0-fault+0-3.efi"),
    );
    let hc = ops::health_check(paths, &runner);
    assert!(
        hc.is_err() && hc.unwrap_err().contains("VERSION_MISMATCH"),
        "fault health must mismatch"
    );
    assert!(
        ops::health_failure_reboot(paths, &runner).unwrap(),
        "scoped reboot policy must fire"
    );

    // fallback to R1 (B): reconcile declares failure
    fx.set_dm(B_HASH, "254:5", "254:6");
    fx.set_running(B_HASH, Some("0.2.0"), "ladentra-0.2.0.efi", None);
    let out = ops::reconcile(paths, &runner).unwrap();
    assert_eq!(out, ops::ReconcileOutcome::FailedDeclared);
    assert!(
        !paths
            .esp_linux_dir
            .join("ladentra-0.3.0-fault+0-3.efi")
            .exists(),
        "fault counted removed by reconcile"
    );
    let st = State::load(paths).unwrap();
    assert!(st.pending.is_none());
    assert_eq!(st.accepted_counter, 101);
    assert_eq!(st.history.last().unwrap().result, "failed");
    let pref = ladentra_updater::system::read_efivar_string(paths, "LoaderEntryPreferred")
        .unwrap_or_default();
    assert_eq!(pref, "ladentra-0.2.0.efi");
}

#[test]
fn stream_mutation_detected() {
    struct MutReader {
        inner: std::io::Cursor<Vec<u8>>,
        flipped: bool,
    }
    impl Read for MutReader {
        fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
            let n = self.inner.read(buf)?;
            if !self.flipped && n > 0 {
                buf[0] ^= 0xFF;
                self.flipped = true;
            }
            Ok(n)
        }
    }
    impl Seek for MutReader {
        fn seek(&mut self, pos: SeekFrom) -> std::io::Result<u64> {
            self.inner.seek(pos)
        }
    }
    let td = TempDir::new("mut");
    let src_data: Vec<u8> = (0..50_000u32).map(|i| (i % 241) as u8).collect();
    let expect = hex_encode(&Sha256::digest(&src_data));
    let dst = td.p().join("dev");
    std::fs::write(&dst, vec![0u8; 100_000]).unwrap();
    let mut mr = MutReader {
        inner: std::io::Cursor::new(src_data.clone()),
        flipped: false,
    };
    let err = ops::write_component_from(&mut mr, &dst, src_data.len() as u64, &expect).unwrap_err();
    assert!(err.contains("mutated"), "err={err}");
}

#[test]
fn gpt_tamper_detected() {
    let fx = setup("tamper");
    let sys = ladentra_updater::system::collect(&fx.paths, &fx.runner()).unwrap();
    let (_d, _g) = ops::disk_and_gpt(&fx.paths, &sys).unwrap();
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .open(&fx.disk_path)
        .unwrap();
    use std::os::unix::fs::FileExt;
    f.write_all_at(&[0xFF], 39967 * 512 + 100).unwrap();
    drop(f);
    assert!(ops::disk_and_gpt(&fx.paths, &sys).is_err());
}

#[test]
fn active_slot_write_refused_in_plan() {
    // Candidate equal to active usrhash must be rejected by plan.
    let fx = setup("active-refuse");
    let runner = fx.runner();
    let mut state = ops::init_state(&fx.paths, &runner).unwrap();
    let uki_a = synthetic_uki(
        &["ID=ladentra", "PRETTY_NAME=\"Ladentra OS\""],
        &format!("usrhash={A_HASH} console=tty0"),
    );
    let dir = fx
        .paths
        .state_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .join("bundle-dup");
    make_bundle(&dir, "9.9.9", 7, A_HASH, &uki_a, b"usrdata", b"verdata");
    let (sys, _d, _g, physical, active) =
        ops::sync_slots(&fx.paths, &runner, &mut state, false).unwrap();
    let bundle = ops::verified_bundle(&fx.paths, &runner, &dir, &state, &sys).unwrap();
    assert!(ops::build_plan(&fx.paths, &sys, &physical, &active, &state, &bundle).is_err());
}

fn resign(dir: &Path, seed: [u8; 32]) {
    use ed25519_dalek::Signer;
    let data = std::fs::read(dir.join("manifest.json")).unwrap();
    let sig = ed25519_dalek::SigningKey::from_bytes(&seed).sign(&data);
    std::fs::write(dir.join("manifest.sig"), sig.to_bytes()).unwrap();
}

fn mutate_manifest(dir: &Path, f: impl Fn(&mut serde_json::Value)) {
    let p = dir.join("manifest.json");
    let mut v: serde_json::Value = serde_json::from_slice(&std::fs::read(&p).unwrap()).unwrap();
    f(&mut v);
    std::fs::write(&p, serde_json::to_vec(&v).unwrap()).unwrap();
}

#[test]
fn negative_bundle_cases() {
    let fx = setup("negatives");
    let runner = fx.runner();
    let paths = &fx.paths;
    let usr_b: Vec<u8> = (0..10_000u32).map(|i| (i % 251) as u8).collect();
    let ver_bytes: Vec<u8> = (0..5000u32).map(|i| (i % 239) as u8).collect();
    let uki_b = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.2.0\""],
        &format!("usrhash={B_HASH} console=tty0"),
    );
    let root = fx
        .paths
        .state_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf();
    let mut state = ops::init_state(paths, &runner).unwrap();
    let sys = ladentra_updater::system::collect(paths, &runner).unwrap();

    // unsigned (zero signature)
    let d1 = root.join("neg-unsigned");
    make_bundle(&d1, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    std::fs::write(d1.join("manifest.sig"), [0u8; 64]).unwrap();
    assert!(
        ops::verified_bundle(paths, &runner, &d1, &state, &sys).is_err(),
        "unsigned must reject"
    );

    // untrusted key (signed by foreign seed)
    let d2 = root.join("neg-untrusted");
    make_bundle(&d2, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    resign(&d2, [7u8; 32]);
    assert!(
        ops::verified_bundle(paths, &runner, &d2, &state, &sys).is_err(),
        "untrusted key must reject"
    );

    // wrong profile (btrfs vs local ext4), correctly signed
    let d3 = root.join("neg-profile");
    make_bundle(&d3, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    mutate_manifest(&d3, |v| {
        v["rootfs_profile"] = serde_json::Value::String("btrfs".into())
    });
    resign(&d3, [42u8; 32]);
    assert!(
        ops::verified_bundle(paths, &runner, &d3, &state, &sys).is_err(),
        "profile mismatch must reject"
    );

    // incompatible state schema target=2, correctly signed
    let d4 = root.join("neg-schema");
    make_bundle(&d4, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    mutate_manifest(&d4, |v| {
        v["state_compatibility"]["state_schema_target"] = serde_json::json!(4)
    });
    resign(&d4, [42u8; 32]);
    assert!(
        ops::verified_bundle(paths, &runner, &d4, &state, &sys).is_err(),
        "schema mismatch must reject"
    );

    // UKI/manifest version mismatch: bundle verifies, plan must reject.
    let d5 = root.join("neg-uki-mismatch");
    make_bundle(&d5, "0.2.1", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    let bundle5 = ops::verified_bundle(paths, &runner, &d5, &state, &sys).unwrap();
    let (_s, _d, _g, physical, active) =
        ops::sync_slots(paths, &runner, &mut state, false).unwrap();
    let err = ops::build_plan(paths, &sys, &physical, &active, &state, &bundle5).unwrap_err();
    assert!(err.contains("osrel"), "uki mismatch err: {err}");

    // insufficient target partition size (3MiB component > 2MiB slot)
    let big_usr = vec![9u8; 3 * 1024 * 1024];
    let d6 = root.join("neg-size");
    make_bundle(&d6, "0.2.0", 100, B_HASH, &uki_b, &big_usr, &ver_bytes);
    let bundle6 = ops::verified_bundle(paths, &runner, &d6, &state, &sys).unwrap();
    let err = ops::build_plan(paths, &sys, &physical, &active, &state, &bundle6).unwrap_err();
    assert!(err.contains("do not fit"), "size err: {err}");
}

#[test]
fn abort_flow() {
    let fx = setup("abort");
    let runner = fx.runner();
    let paths = &fx.paths;
    let usr_b: Vec<u8> = (0..50_000u32).map(|i| (i % 251) as u8).collect();
    let ver_bytes: Vec<u8> = (0..5000u32).map(|i| (i % 239) as u8).collect();
    let uki_b = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.2.0\""],
        &format!("usrhash={B_HASH} console=tty0"),
    );
    let root = fx
        .paths
        .state_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf();
    let dir_b = root.join("bundle-abort");
    make_bundle(&dir_b, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    fx.link_candidate_devices(B_HASH, "b");
    let _lock = ops::acquire_lock(paths).unwrap();
    let mut state = ops::init_state(paths, &runner).unwrap();
    // stage only, then publish, then abort (not activated)
    let (sys, _d, _g, physical, active) =
        ops::sync_slots(paths, &runner, &mut state, true).unwrap();
    let bundle = ops::verified_bundle(paths, &runner, &dir_b, &state, &sys).unwrap();
    let plan = ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).unwrap();
    ops::begin_or_resume(paths, &mut state, &bundle, &plan).unwrap();
    ops::stage_transaction(paths, &runner, &mut state, &bundle, &sys).unwrap();
    ops::publish_transaction(paths, &mut state, &bundle).unwrap();
    assert!(paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi").exists());
    drop(_lock);
    let _lock = ops::acquire_lock(paths).unwrap();
    ops::abort_transaction(paths, &runner).unwrap();
    drop(_lock);
    assert!(
        !paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi").exists(),
        "abort removes counted UKI"
    );
    let st = State::load(paths).unwrap();
    assert!(st.pending.is_none());
    assert_eq!(st.accepted_counter, 0);
    assert_eq!(st.history.last().unwrap().result, "aborted");
    assert!(
        st.slot("b").unwrap().release.is_none(),
        "staged slot release cleared on abort"
    );
    // abort again must fail closed (no pending)
    assert!(ops::abort_transaction(paths, &runner).is_err());
}

#[test]
fn preflight_rejects_incompatible_managed_state() {
    // U0-6 preflight invariant: build_plan must reject candidates
    // BEFORE any pending/GPT/ESP mutation when the actual managed
    // state is not rollback-compatible - regardless of the signed
    // rollback_compatible flag (true in this bundle).
    let fx = setup("preflight");
    let runner = fx.runner();
    let paths = &fx.paths;
    let usr_b: Vec<u8> = (0..50_000u32).map(|i| (i % 251) as u8).collect();
    let ver_bytes: Vec<u8> = (0..5000u32).map(|i| (i % 239) as u8).collect();
    let uki_b = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.2.0\""],
        &format!("usrhash={B_HASH} console=tty0"),
    );
    let root = fx
        .paths
        .state_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf();
    let dir_b = root.join("bundle-preflight");
    make_bundle(&dir_b, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    fx.link_candidate_devices(B_HASH, "b");
    let mut state = ops::init_state(paths, &runner).unwrap();
    let (sys, _d, _g, physical, active) =
        ops::sync_slots(paths, &runner, &mut state, true).unwrap();
    let bundle = ops::verified_bundle(paths, &runner, &dir_b, &state, &sys).unwrap();
    let mp = paths.managed_state_file();
    let set_managed = |v: &serde_json::Value| {
        std::fs::write(&mp, serde_json::to_vec_pretty(v).unwrap()).unwrap();
    };
    // Positive control: schema 1 (fixture default, min_readable=1).
    assert!(ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_ok());
    // Legacy numeric schema=3 WITHOUT format_rev: reject.
    set_managed(
        &serde_json::json!({"app":"u04r-demo","records":{"demo":{"rev":1,"value":1}},"schema":3}),
    );
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject numeric schema 3 without format_rev"
    );
    // Legacy numeric schema=3 WITH format_rev: reject (previous
    // readers key on the numeric field).
    set_managed(
        &serde_json::json!({"app":"u04r-demo","format_rev":3,"records":{"demo":{"rev":1,"value":1}},"schema":3}),
    );
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject numeric schema 3 with format_rev"
    );
    // Non-integer format_rev extension: reject (no silent fallback).
    set_managed(
        &serde_json::json!({"app":"u04r-demo","format_rev":"3","records":{"demo":{"rev":1,"value":1}},"schema":2}),
    );
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject non-integer format_rev"
    );
    // Unresolved migration journal: reject before pending creation.
    set_managed(
        &serde_json::json!({"app":"u04r-demo","records":{"demo":{"rev":1,"value":1}},"schema":2}),
    );
    std::fs::write(paths.managed_journal_file(), "{\"phase\":\"prepared\"}\n").unwrap();
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject while migration journal present"
    );
    std::fs::remove_file(paths.managed_journal_file()).unwrap();
    // Positive control for the new rollback-compatible format:
    // numeric schema 2 + format_rev 3.
    set_managed(
        &serde_json::json!({"app":"u04r-demo","format_rev":3,"records":{"demo":{"rev":1,"value":1}},"schema":2}),
    );
    assert!(ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_ok());
    // U0-6-R: missing state-gate in the running release -> reject
    // before pending, even with a perfectly signed/compatible bundle.
    std::fs::remove_file(&paths.gate_requires_link).unwrap();
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject when gate requires-link is absent"
    );
    std::fs::remove_file(&paths.gate_unit_file).unwrap();
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject when gate unit is absent"
    );
    // Capability is more than presence: a unit without the real
    // ExecStart/graph, or a non-executable helper, is not a gate.
    std::fs::write(&paths.gate_unit_file, "[Unit]\nDescription=empty gate\n").unwrap();
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject gate unit without ExecStart/RequiredBy"
    );
    std::fs::write(
        &paths.gate_unit_file,
        "[Unit]\nDescription=fixture gate\nBefore=basic.target\n[Service]\nExecStart=/opt/ladentra/state-gate.sh\n[Install]\nRequiredBy=boot-complete.target\n",
    )
    .unwrap();
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(
            &paths.gate_script_file,
            std::fs::Permissions::from_mode(0o644),
        )
        .unwrap();
    }
    assert!(
        ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_err(),
        "preflight must reject non-executable gate script"
    );
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(
            &paths.gate_script_file,
            std::fs::Permissions::from_mode(0o755),
        )
        .unwrap();
    }
    {
        use std::os::unix::fs::symlink;
        symlink(&paths.gate_unit_file, &paths.gate_requires_link).unwrap();
    }
    assert!(ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).is_ok());
    // No pending/floor mutation resulted from any rejected plan.
    let st = State::load(paths).unwrap();
    assert!(st.pending.is_none());
    assert_eq!(st.accepted_counter, 0);
}

/// U0-6 crash-consistency phase matrix (host deterministic): for every
/// durable pending phase, reconcile on previous-good must reach the
/// documented safe state without touching the active slot, GPT, ESP
/// or the floor; staging/publishing resume must repair partial writes.
#[test]
fn phase_matrix_reconcile_and_resume() {
    let fx = setup("phases");
    let runner = fx.runner();
    let paths = &fx.paths;
    let usr_b: Vec<u8> = (0..50_000u32).map(|i| (i % 251) as u8).collect();
    let ver_bytes: Vec<u8> = (0..5000u32).map(|i| (i % 239) as u8).collect();
    let uki_b = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.2.0\""],
        &format!("usrhash={B_HASH} console=tty0"),
    );
    let root = fx
        .paths
        .state_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf();
    let dir_b = root.join("bundle-phases");
    make_bundle(&dir_b, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    fx.link_candidate_devices(B_HASH, "b");
    let mut state = ops::init_state(paths, &runner).unwrap();
    let sys = do_install_activate(&fx, &mut state, &dir_b, true, "phases-stage");
    let bundle = ops::verified_bundle(paths, &runner, &dir_b, &state, &sys).unwrap();
    ops::publish_transaction(paths, &mut state, &bundle).unwrap();
    assert_eq!(
        State::load(paths).unwrap().pending.unwrap().phase,
        "published"
    );
    let sha_file = |p: &Path| hex_encode(&Sha256::digest(&std::fs::read(p).unwrap()));
    let disk_hash = sha_file(&fx.disk_path);
    let esp_snapshot = |paths: &Paths| -> Vec<(String, String)> {
        let mut v: Vec<(String, String)> = std::fs::read_dir(&paths.esp_linux_dir)
            .unwrap()
            .flatten()
            .map(|e| {
                (
                    e.file_name().to_string_lossy().to_string(),
                    sha_file(&e.path()),
                )
            })
            .collect();
        v.sort();
        v
    };
    let esp_before = esp_snapshot(paths);
    let set_phase = |paths: &Paths, ph: &str| {
        let mut st = State::load(paths).unwrap();
        st.pending.as_mut().unwrap().phase = ph.to_string();
        st.save_atomic(paths).unwrap();
    };
    // Pre-activation phases on previous-good: resumable, zero mutation.
    for ph in [
        "verified",
        "evicting",
        "evicted",
        "gpt-finalized",
        "staging",
        "staged",
        "publishing",
    ] {
        set_phase(paths, ph);
        let out = ops::reconcile(paths, &runner).unwrap();
        assert_eq!(out, ops::ReconcileOutcome::PendingResumable, "phase {ph}");
        let st = State::load(paths).unwrap();
        assert_eq!(st.pending.as_ref().unwrap().phase, ph, "phase {ph}");
        assert_eq!(st.accepted_counter, 0, "floor must not move at {ph}");
        assert_eq!(sha_file(&fx.disk_path), disk_hash, "GPT changed at {ph}");
        assert_eq!(esp_snapshot(paths), esp_before, "ESP changed at {ph}");
    }
    // Published/activated/booted with counted tries remaining on
    // previous-good: no premature failure declaration, no mutation.
    for ph in ["published", "activated", "booted"] {
        set_phase(paths, ph);
        let out = ops::reconcile(paths, &runner).unwrap();
        assert_eq!(
            out,
            ops::ReconcileOutcome::FallbackTriesRemaining,
            "phase {ph}"
        );
        let st = State::load(paths).unwrap();
        assert!(st.pending.is_some(), "pending cleared at {ph}");
        assert_eq!(st.accepted_counter, 0);
        assert_eq!(sha_file(&fx.disk_path), disk_hash, "GPT changed at {ph}");
        assert_eq!(esp_snapshot(paths), esp_before, "ESP changed at {ph}");
    }
    // Activated but counted UKI vanished on previous-good: failed
    // declared, floor unchanged, Preferred restored to previous-good.
    set_phase(paths, "activated");
    std::fs::remove_file(paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi")).unwrap();
    let out = ops::reconcile(paths, &runner).unwrap();
    assert_eq!(out, ops::ReconcileOutcome::FailedDeclared);
    let st = State::load(paths).unwrap();
    assert!(st.pending.is_none());
    assert_eq!(st.accepted_counter, 0);
    assert_eq!(
        ladentra_updater::system::read_efivar_string(paths, "LoaderEntryPreferred").as_deref(),
        Some(A_ENTRY)
    );
    // Resume staging: corrupted partial write in the target partition
    // is fully rewritten by a repeated stage at phase=staging.
    fx.link_candidate_devices(B_HASH, "b");
    let mut state = State::load(paths).unwrap();
    let sys = do_install_activate(&fx, &mut state, &dir_b, true, "phases-restage");
    let b_usr_uuid = usrhash_guids(B_HASH).unwrap().0.to_lowercase();
    let target_dev = paths.by_partuuid_dir.join(&b_usr_uuid);
    {
        use std::io::{Seek, SeekFrom, Write};
        let mut f = std::fs::OpenOptions::new()
            .write(true)
            .open(&target_dev)
            .unwrap();
        f.seek(SeekFrom::Start(1024)).unwrap();
        f.write_all(&[0xAA; 64]).unwrap();
        f.sync_all().unwrap();
    }
    set_phase(paths, "staging");
    let mut state = State::load(paths).unwrap();
    let bundle = ops::verified_bundle(paths, &runner, &dir_b, &state, &sys).unwrap();
    ops::stage_transaction(paths, &runner, &mut state, &bundle, &sys).unwrap();
    let staged_bytes = std::fs::read(&target_dev).unwrap();
    assert_eq!(&staged_bytes[..usr_b.len()], &usr_b[..]);
    assert_eq!(State::load(paths).unwrap().pending.unwrap().phase, "staged");
    // Resume publishing: stale temp + wrong counted digest at
    // phase=publishing is replaced; at phase=published it is an error.
    std::fs::write(
        paths.esp_linux_dir.join(".ladentra-0.2.0.efi.tmp-999999"),
        b"stale-temp",
    )
    .unwrap();
    std::fs::write(
        paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi"),
        b"wrong-counted",
    )
    .unwrap();
    set_phase(paths, "publishing");
    let mut state = State::load(paths).unwrap();
    let bundle = ops::verified_bundle(paths, &runner, &dir_b, &state, &sys).unwrap();
    ops::publish_transaction(paths, &mut state, &bundle).unwrap();
    assert!(
        !paths
            .esp_linux_dir
            .join(".ladentra-0.2.0.efi.tmp-999999")
            .exists(),
        "stale temp cleaned on publish resume"
    );
    let counted_sha = sha_file(&paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi"));
    assert_eq!(counted_sha, hex_encode(&Sha256::digest(&uki_b)));
    std::fs::write(
        paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi"),
        b"tampered-after-publish",
    )
    .unwrap();
    set_phase(paths, "published");
    let mut state = State::load(paths).unwrap();
    let bundle = ops::verified_bundle(paths, &runner, &dir_b, &state, &sys).unwrap();
    assert!(
        ops::publish_transaction(paths, &mut state, &bundle).is_err(),
        "post-publish counted corruption must fail closed"
    );
}

#[test]
fn gpt_primary_torn_fail_closed() {
    // Torn primary GPT (backup intact): parse must fail closed and
    // leave the disk byte-identical (no silent repair/reconciliation).
    let fx = setup("gpt-primary");
    let sys = ladentra_updater::system::collect(&fx.paths, &fx.runner()).unwrap();
    let (_d, _g) = ops::disk_and_gpt(&fx.paths, &sys).unwrap();
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .open(&fx.disk_path)
        .unwrap();
    use std::os::unix::fs::FileExt;
    // Primary header is LBA1; flip a byte in its entries CRC field.
    f.write_all_at(&[0xFF], 512 + 88).unwrap();
    drop(f);
    let torn = std::fs::read(&fx.disk_path).unwrap();
    assert!(ops::disk_and_gpt(&fx.paths, &sys).is_err());
    assert_eq!(
        std::fs::read(&fx.disk_path).unwrap(),
        torn,
        "failed GPT parse must not modify the disk"
    );
}

/// U0-6-R2 activation intent: durable `activating` phase is written
/// before EFI policy mutation. If activation is interrupted after
/// Preferred but the candidate actually boots, assess (now accepting
/// `activating`) + bless + reconcile promote-and-accept exactly once;
/// without assessment there is no acceptance and abort refuses while
/// the candidate is running. On previous-good, `activating` never
/// promotes and never moves the floor.
#[test]
fn activation_intent_promote_and_guards() {
    let setup_tx = |tag: &str| -> (Fixture, PathBuf) {
        let fx = setup(tag);
        let runner = fx.runner();
        let paths = &fx.paths;
        let usr_b: Vec<u8> = (0..50_000u32).map(|i| (i % 251) as u8).collect();
        let ver_bytes: Vec<u8> = (0..5000u32).map(|i| (i % 239) as u8).collect();
        let uki_b = synthetic_uki(
            &["ID=ladentra", "VERSION_ID=\"0.2.0\""],
            &format!("usrhash={B_HASH} console=tty0"),
        );
        let root = fx
            .paths
            .state_dir
            .parent()
            .unwrap()
            .parent()
            .unwrap()
            .to_path_buf();
        let dir_b = root.join("bundle-actintent");
        make_bundle(&dir_b, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
        fx.link_candidate_devices(B_HASH, "b");
        let _lock = ops::acquire_lock(paths).unwrap();
        let mut state = ops::init_state(paths, &runner).unwrap();
        let (sys, _d, _g, physical, active) =
            ops::sync_slots(paths, &runner, &mut state, true).unwrap();
        let bundle = ops::verified_bundle(paths, &runner, &dir_b, &state, &sys).unwrap();
        let plan = ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).unwrap();
        ops::begin_or_resume(paths, &mut state, &bundle, &plan).unwrap();
        ops::stage_transaction(paths, &runner, &mut state, &bundle, &sys).unwrap();
        ops::publish_transaction(paths, &mut state, &bundle).unwrap();
        drop(_lock);
        // Durable activation intent (what activate_transaction now
        // persists before set-preferred).
        let mut st = State::load(paths).unwrap();
        st.pending.as_mut().unwrap().phase = "activating".to_string();
        st.save_atomic(paths).unwrap();
        fx.set_slot_uuids("b", B_HASH);
        (fx, dir_b)
    };
    let simulate_candidate_boot = |fx: &Fixture| {
        // candidate migration service output: schema2 + format_rev3
        let mp = fx.paths.managed_state_file();
        std::fs::write(
            &mp,
            "{\"app\":\"u04r-demo\",\"format_rev\":3,\"records\":{\"demo\":{\"priority\":0,\"rev\":1,\"value\":1}},\"schema\":2}\n",
        )
        .unwrap();
        fx.set_dm(B_HASH, "254:5", "254:6");
        fx.set_running(
            B_HASH,
            Some("0.2.0"),
            "ladentra-0.2.0.efi",
            Some("\\EFI\\Linux\\ladentra-0.2.0+2-1.efi"),
        );
        std::fs::rename(
            fx.paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi"),
            fx.paths.esp_linux_dir.join("ladentra-0.2.0+2-1.efi"),
        )
        .unwrap();
    };

    // --- Positive: promote + accept exactly once, idempotent ---
    {
        let (fx, _dir) = setup_tx("actintent");
        let runner = fx.runner();
        let paths = &fx.paths;
        // On previous-good, activating must not promote or accept.
        let out = ops::reconcile(paths, &runner).unwrap();
        assert_eq!(out, ops::ReconcileOutcome::FallbackTriesRemaining);
        let st = State::load(paths).unwrap();
        assert_eq!(st.pending.as_ref().unwrap().phase, "activating");
        assert_eq!(st.accepted_counter, 0);
        // Candidate actually boots (interrupted activation completed
        // by policy): assess accepts activating, bless renames.
        simulate_candidate_boot(&fx);
        fx.set_boot_id("boot-act1");
        ops::assess(paths, &runner).unwrap();
        assert!(
            paths.assessment_file().exists(),
            "assessment written in activating phase"
        );
        // Abort while running candidate must refuse.
        let _lock = ops::acquire_lock(paths).unwrap();
        assert!(
            ops::abort_transaction(paths, &runner).is_err(),
            "abort must refuse while candidate is running"
        );
        drop(_lock);
        assert!(State::load(paths).unwrap().pending.is_some());
        std::fs::rename(
            paths.esp_linux_dir.join("ladentra-0.2.0+2-1.efi"),
            paths.esp_linux_dir.join("ladentra-0.2.0.efi"),
        )
        .unwrap();
        let out = ops::reconcile(paths, &runner).unwrap();
        assert_eq!(out, ops::ReconcileOutcome::Accepted);
        let st = State::load(paths).unwrap();
        assert_eq!(st.accepted_counter, 100);
        assert!(st.pending.is_none());
        assert!(
            !paths.assessment_file().exists(),
            "assessment consumed on accept"
        );
        let out2 = ops::reconcile(paths, &runner).unwrap();
        assert_eq!(out2, ops::ReconcileOutcome::NoPending);
        assert_eq!(State::load(paths).unwrap().accepted_counter, 100);
    }

    // --- Negative: activating boot without assessment never accepts ---
    {
        let (fx, _dir) = setup_tx("actintent-neg");
        let runner = fx.runner();
        let paths = &fx.paths;
        simulate_candidate_boot(&fx);
        fx.set_boot_id("boot-act2");
        // No assess call: no durable assessment for this boot.
        std::fs::rename(
            paths.esp_linux_dir.join("ladentra-0.2.0+2-1.efi"),
            paths.esp_linux_dir.join("ladentra-0.2.0.efi"),
        )
        .unwrap();
        let out = ops::reconcile(paths, &runner).unwrap();
        assert!(
            matches!(out, ops::ReconcileOutcome::CandidateBootNotAccepted(_)),
            "no assessment must not accept: {out:?}"
        );
        let st = State::load(paths).unwrap();
        assert_eq!(
            st.accepted_counter, 0,
            "floor must not move without full proof"
        );
        assert!(st.pending.is_some());
        assert_eq!(
            st.pending.as_ref().unwrap().phase,
            "activated",
            "intent promoted durably even though proof failed"
        );
        let _lock = ops::acquire_lock(paths).unwrap();
        assert!(
            ops::abort_transaction(paths, &runner).is_err(),
            "abort must refuse (running candidate / activated)"
        );
        drop(_lock);
        assert_eq!(State::load(paths).unwrap().accepted_counter, 0);
    }
}

/// Flaky runner: fails lsblk calls with a transient ambiguous-mapping
/// error N times, then delegates. Simulates VirtualBox boot-time
/// device-appearance lag seen in U0-7A (reconcile service failed with
/// "active mapping ambiguous" while interactive reconcile succeeded).
struct FlakyRunner<'a> {
    inner: &'a FakeRunner2<'a>,
    lsblk_fails_left: std::cell::Cell<usize>,
}
impl CmdRunner for FlakyRunner<'_> {
    fn run(&self, prog: &str, args: &[&str]) -> Result<String, String> {
        if prog == "lsblk" && self.lsblk_fails_left.get() > 0 {
            self.lsblk_fails_left.set(self.lsblk_fails_left.get() - 1);
            return Err("active mapping ambiguous: simulated transient".to_string());
        }
        self.inner.run(prog, args)
    }
}

#[test]
fn reconcile_retries_ambiguous_mapping() {
    let fx = setup("rec-retry");
    let runner = fx.runner();
    let paths = &fx.paths;
    let usr_b: Vec<u8> = (0..50_000u32).map(|i| (i % 251) as u8).collect();
    let ver_bytes: Vec<u8> = (0..5000u32).map(|i| (i % 239) as u8).collect();
    let uki_b = synthetic_uki(
        &["ID=ladentra", "VERSION_ID=\"0.2.0\""],
        &format!("usrhash={B_HASH} console=tty0"),
    );
    let root = fx
        .paths
        .state_dir
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf();
    let dir_b = root.join("bundle-rec-retry");
    make_bundle(&dir_b, "0.2.0", 100, B_HASH, &uki_b, &usr_b, &ver_bytes);
    fx.link_candidate_devices(B_HASH, "b");
    let mut state = ops::init_state(paths, &runner).unwrap();
    let _lock = ops::acquire_lock(paths).unwrap();
    let _sys = do_install_activate(&fx, &mut state, &dir_b, false, "rec-retry");
    drop(_lock);
    fx.set_slot_uuids("b", B_HASH);
    fx.set_dm(B_HASH, "254:5", "254:6");
    fx.set_running(
        B_HASH,
        Some("0.2.0"),
        "ladentra-0.2.0.efi",
        Some("\\EFI\\Linux\\ladentra-0.2.0+2-1.efi"),
    );
    std::fs::rename(
        paths.esp_linux_dir.join("ladentra-0.2.0+3-0.efi"),
        paths.esp_linux_dir.join("ladentra-0.2.0+2-1.efi"),
    )
    .unwrap();
    std::fs::rename(
        paths.esp_linux_dir.join("ladentra-0.2.0+2-1.efi"),
        paths.esp_linux_dir.join("ladentra-0.2.0.efi"),
    )
    .unwrap();
    // No assessment: outcome must be a proof rejection, not an Err,
    // even though the first lsblk observations are ambiguous.
    let base_runner = fx.runner();
    let flaky = FlakyRunner {
        inner: &base_runner,
        lsblk_fails_left: std::cell::Cell::new(6),
    };
    let out = ops::reconcile(paths, &flaky).unwrap();
    assert!(
        matches!(out, ops::ReconcileOutcome::CandidateBootNotAccepted(_)),
        "transient ambiguity must be retried to a proof outcome: {out:?}"
    );
    assert_eq!(
        flaky.lsblk_fails_left.get(),
        0,
        "retry loop consumed the transient failures"
    );
    assert_eq!(State::load(paths).unwrap().accepted_counter, 0);
}
