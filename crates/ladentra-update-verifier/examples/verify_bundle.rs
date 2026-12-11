//! Minimal CLI driver over the verifier library (example, not a product
//! tool). Usage:
//!   verify_bundle <bundle-dir> <pubkey-hex-64> <key-id> [accepted-counter] [counter-floor]
//! Prints manifest digest, decision and component digests on success.
use std::path::Path;
use ladentra_update_verifier::{
    verify_bundle, CounterState, EnvironmentProfile, LocalProfile, RootfsProfile,
    TrustedKeyring,
};

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() < 4 {
        eprintln!("usage: verify_bundle <bundle-dir> <pubkey-hex-64> <key-id> [accepted] [floor]");
        std::process::exit(2);
    }
    let parse_hex = |s: &str| -> [u8; 32] {
        let v: Vec<u8> = (0..s.len() / 2)
            .map(|i| u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).expect("hex"))
            .collect();
        v.try_into().expect("32 bytes")
    };
    let accepted: u64 = args.get(4).map(|s| s.parse().unwrap()).unwrap_or(0);
    let floor: u64 = args.get(5).map(|s| s.parse().unwrap()).unwrap_or(0);
    let mut kr = TrustedKeyring::new(floor);
    kr.add_key(&args[3], parse_hex(&args[2]), false).unwrap();
    let local = LocalProfile {
        rootfs: RootfsProfile::Ext4,
        environment: EnvironmentProfile::Console,
    };
    let cs = CounterState { accepted, pending: None };
    match verify_bundle(Path::new(&args[1]), &kr, &local, 1, &cs) {
        Ok(b) => {
            println!("DECISION {:?}", b.decision());
            println!("MANIFEST_SHA256 {}", hex(b.manifest_sha256()));
            for c in b.components() {
                println!("COMPONENT {} {} {}", c.name().as_str(), c.size_bytes(), hex(c.sha256()));
            }
        }
        Err(e) => {
            println!("REJECTED {e}");
            std::process::exit(1);
        }
    }
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}
