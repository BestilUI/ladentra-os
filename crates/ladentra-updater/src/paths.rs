//! Filesystem layout used by the updater (production defaults, testable
//! overrides rooted at a temporary directory).

use std::path::PathBuf;

pub const EFI_GUID: &str = "4a67b082-0a4c-41cf-b6c7-440b29bb8c4f";
pub const LOCAL_STATE_SCHEMA: u64 = 3;

#[derive(Debug, Clone)]
pub struct Paths {
    pub state_dir: PathBuf,
    pub esp_linux_dir: PathBuf,
    pub loader_conf: PathBuf,
    pub efivars_dir: PathBuf,
    pub by_partuuid_dir: PathBuf,
    pub proc_cmdline: PathBuf,
    pub usr_os_release: PathBuf,
    pub machine_id_file: PathBuf,
    pub boot_id_file: PathBuf,
    pub keyring_dir: PathBuf,
    pub appstate_dir: PathBuf,
    /// State-gate service unit in the shared writable root (must be
    /// present in the running previous-good release before any
    /// journalled migration may be attempted; see ops preflight).
    pub gate_unit_file: PathBuf,
    pub gate_requires_link: PathBuf,
    /// Gate helper script executed by the gate unit (capability probe).
    pub gate_script_file: PathBuf,
    /// Explicit whole-disk path for GPT work (tests); derived in production.
    pub gpt_disk_override: Option<PathBuf>,
}

impl Paths {
    pub fn production() -> Self {
        Paths {
            state_dir: PathBuf::from("/var/lib/ladentra/update"),
            esp_linux_dir: PathBuf::from("/boot/EFI/Linux"),
            loader_conf: PathBuf::from("/boot/loader/loader.conf"),
            efivars_dir: PathBuf::from("/sys/firmware/efi/efivars"),
            by_partuuid_dir: PathBuf::from("/dev/disk/by-partuuid"),
            proc_cmdline: PathBuf::from("/proc/cmdline"),
            usr_os_release: PathBuf::from("/usr/lib/os-release"),
            machine_id_file: PathBuf::from("/etc/machine-id"),
            boot_id_file: PathBuf::from("/proc/sys/kernel/random/boot_id"),
            keyring_dir: PathBuf::from("/etc/ladentra/updater/keyring"),
            appstate_dir: PathBuf::from("/var/lib/ladentra/appstate"),
            gate_unit_file: PathBuf::from("/etc/systemd/system/ladentra-state-gate.service"),
            gate_requires_link: PathBuf::from(
                "/etc/systemd/system/boot-complete.target.requires/ladentra-state-gate.service",
            ),
            gate_script_file: PathBuf::from("/opt/ladentra/state-gate.sh"),
            gpt_disk_override: None,
        }
    }

    pub fn under(root: &std::path::Path) -> Self {
        Paths {
            state_dir: root.join("var/lib/ladentra/update"),
            esp_linux_dir: root.join("boot/EFI/Linux"),
            loader_conf: root.join("boot/loader/loader.conf"),
            efivars_dir: root.join("sys/firmware/efi/efivars"),
            by_partuuid_dir: root.join("dev/disk/by-partuuid"),
            proc_cmdline: root.join("proc/cmdline"),
            usr_os_release: root.join("usr/lib/os-release"),
            machine_id_file: root.join("etc/machine-id"),
            boot_id_file: root.join("proc/sys/kernel/random/boot_id"),
            keyring_dir: root.join("etc/ladentra/updater/keyring"),
            appstate_dir: root.join("var/lib/ladentra/appstate"),
            gate_unit_file: root.join("etc/systemd/system/ladentra-state-gate.service"),
            gate_requires_link: root.join(
                "etc/systemd/system/boot-complete.target.requires/ladentra-state-gate.service",
            ),
            gate_script_file: root.join("opt/ladentra/state-gate.sh"),
            gpt_disk_override: Some(root.join("dev/disk")),
        }
    }

    pub fn state_file(&self) -> PathBuf {
        self.state_dir.join("state.json")
    }

    pub fn lock_file(&self) -> PathBuf {
        self.state_dir.join("lock")
    }

    pub fn assessment_file(&self) -> PathBuf {
        self.state_dir.join("assessment.json")
    }

    /// Managed application state file whose schema compatibility is
    /// gated by install/boot assessment (see ladentra-state-tool).
    pub fn managed_state_file(&self) -> PathBuf {
        self.appstate_dir.join("state.json")
    }

    pub fn managed_journal_file(&self) -> PathBuf {
        let mut s = self.managed_state_file().as_os_str().to_os_string();
        s.push(".migration");
        PathBuf::from(s)
    }

    pub fn efivar_path(&self, name: &str) -> PathBuf {
        self.efivars_dir.join(format!("{name}-{EFI_GUID}"))
    }
}
