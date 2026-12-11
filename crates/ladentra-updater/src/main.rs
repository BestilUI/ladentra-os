//! ladentra-update CLI.
//!
//! inspect / verify / plan   - read-only (signature, hashes, counter and
//!                             full no-mutation plan against live system)
//! install --bundle DIR      - verify + begin + stage + publish (no activation)
//! stage --bundle DIR        - resume pending transaction through stage+publish
//! activate --bundle DIR [--reboot]
//!                           - publish, loader default = previous-good,
//!                             Preferred = candidate, durable phase, optional reboot
//! reconcile                 - boot/invoked reconciliation of durable state
//! rollback [--reboot]       - explicit rollback to recorded previous-good
//! init                      - bootstrap-only initial state creation
//! health-check              - boot health version-consistency gate unit
//! health-failure-reboot     - scoped OnFailure reboot policy unit
//!
//! Exit codes: 0 ok, 1 internal/IO/state error, 2 rejected (fail-closed:
//! verification, plan, lock or pending conflicts). No secrets are printed.

use ladentra_updater::ops;
use ladentra_updater::paths::Paths;
use ladentra_updater::state;
use ladentra_updater::state::State;
use ladentra_updater::system;
use std::path::PathBuf;
use std::process::ExitCode;
use system::CmdRunner;

fn usage() -> ! {
    eprintln!(
        "usage: ladentra-update <inspect|verify|plan|install|stage|activate|reconcile|rollback|abort|init|status|health-check|health-failure-reboot|assess|gpt-reconcile> [--bundle DIR] [--reboot]"
    );
    std::process::exit(2);
}

fn get_opt(args: &[String], name: &str) -> Option<String> {
    args.windows(2).find(|w| w[0] == name).map(|w| w[1].clone())
}

fn print_plan(
    plan: &ops::Plan,
    bundle: &ladentra_update_verifier::VerifiedBundle,
    sys: &system::SystemInfo,
) {
    let m = bundle.manifest();
    println!("version_id={}", m.version_id);
    println!("release_counter={}", m.release_counter);
    println!("usrhash={}", m.usrhash);
    println!(
        "architecture={} rootfs={} environment={}",
        m.architecture,
        m.rootfs_profile.as_str(),
        m.environment_profile.as_str()
    );
    println!(
        "state_schema_target={}",
        m.state_compatibility.state_schema_target
    );
    println!("decision={:?}", plan.decision);
    println!(
        "active_usrhash={} active_usr_uuid={} active_verity_uuid={}",
        sys.active.usrhash, sys.active.usr_uuid, sys.active.verity_uuid
    );
    println!(
        "current_entry={}",
        sys.current_entry.clone().unwrap_or_default()
    );
    println!(
        "prev_good_entry={} prev_good_usrhash={}",
        plan.prev_good_current.uki_entry_id, plan.prev_good_current.usrhash
    );
    println!("target_slot={}", plan.target.slot_id);
    println!("active_slot={}", plan.active_slot.slot_id);
    println!(
        "target_usr_uuid={} target_verity_uuid={}",
        plan.target.usr_uuid, plan.target.verity_uuid
    );
    println!(
        "target_usr_lba={} target_verity_lba={} was_staging={}",
        plan.target.usr_first_lba, plan.target.verity_first_lba, plan.target.was_staging
    );
    println!("counted_uki={}", ops::counted_name_for(&m.version_id));
    for c in bundle.components() {
        println!(
            "component {} size={} sha256={}",
            c.name().as_str(),
            c.size_bytes(),
            state::hex_encode(c.sha256())
        );
    }
}

fn main() -> ExitCode {
    // Restore default SIGPIPE disposition (Rust ignores it): piping
    // output to `head`/`grep -q` must terminate quietly, not panic
    // with a broken-pipe panic (U0-6 minor defect).
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_DFL);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() {
        usage();
    }
    let cmd = args[0].as_str();
    let bundle_dir: Option<PathBuf> = get_opt(&args, "--bundle").map(PathBuf::from);
    let reboot = args.iter().any(|a| a == "--reboot");
    let paths = Paths::production();
    let runner = system::ProdRunner;
    let result: Result<(), (i32, String)> =
        run(cmd, &paths, &runner, bundle_dir.as_deref(), reboot);
    match result {
        Ok(()) => ExitCode::from(0),
        Err((code, msg)) => {
            eprintln!("error: {msg}");
            ExitCode::from(code as u8)
        }
    }
}

fn run(
    cmd: &str,
    paths: &Paths,
    runner: &dyn CmdRunner,
    bundle_dir: Option<&std::path::Path>,
    reboot: bool,
) -> Result<(), (i32, String)> {
    let rej = |e: String| (2i32, e);
    let man = |e: String| (1i32, e);
    match cmd {
        "status" => {
            let mut state = State::load(paths).map_err(man)?;
            println!("accepted_counter={}", state.accepted_counter);
            println!(
                "accepted_version={}",
                state
                    .floor_record
                    .as_ref()
                    .map(|a| a.version_id.clone())
                    .unwrap_or_default()
            );
            println!(
                "floor_version={}",
                state
                    .floor_record
                    .as_ref()
                    .map(|a| a.version_id.clone())
                    .unwrap_or_default()
            );
            println!(
                "prev_good_version={}",
                state
                    .prev_good
                    .as_ref()
                    .map(|p| p.version_id.clone())
                    .unwrap_or_default()
            );
            println!(
                "prev_good_entry={}",
                state
                    .prev_good
                    .as_ref()
                    .map(|p| p.uki_entry_id.clone())
                    .unwrap_or_default()
            );
            match &state.pending {
                None => println!("pending=none"),
                Some(p) => println!(
                    "pending={} phase={} version_id={} counter={} counted={} target_slot={}",
                    p.transaction_id,
                    p.phase,
                    p.version_id,
                    p.release_counter,
                    p.counted_uki_name,
                    p.target.slot_id
                ),
            }
            match state::Assessment::load(paths) {
                Some(a) => println!(
                    "assessment=present tx={} boot_id={} slot={} counter={}",
                    a.transaction_id, a.boot_id, a.slot_id, a.release_counter
                ),
                None => println!("assessment=absent"),
            }
            for h in &state.history {
                println!(
                    "history {} {} v{} counter={}",
                    h.transaction_id, h.result, h.version_id, h.release_counter
                );
            }
            match ops::sync_slots(paths, runner, &mut state, false) {
                Ok((sys, _disk, _gpt, physical, active)) => {
                    println!("running_usrhash={}", sys.active.usrhash);
                    println!(
                        "running_entry={}",
                        sys.current_entry.clone().unwrap_or_default()
                    );
                    println!(
                        "running_version={}",
                        sys.running_version_id.clone().unwrap_or_default()
                    );
                    println!("running_slot={}", active.slot_id);
                    println!("machine_id={}", sys.machine_id);
                    // Rollback availability = other slot still contains an
                    // intact release with its UKI present on the ESP.
                    let other = physical.iter().find(|s| s.slot_id != active.slot_id);
                    let (avail, entry) = match other {
                        Some(o) => {
                            let rel = state.slot(&o.slot_id).and_then(|s| s.release.clone());
                            match rel {
                                Some(r) => {
                                    let uki_ok = paths.esp_linux_dir.join(&r.uki_entry_id).exists();
                                    (
                                        uki_ok,
                                        if uki_ok {
                                            r.uki_entry_id.clone()
                                        } else {
                                            String::new()
                                        },
                                    )
                                }
                                None => (false, String::new()),
                            }
                        }
                        None => (false, String::new()),
                    };
                    println!("rollback_available={}", avail);
                    println!("rollback_entry={}", entry);
                    for s in &state.slots {
                        let rel = s.release.as_ref();
                        println!(
                            "slot_{}=first_lba={} verity_first_lba={} release_version={} release_usrhash={} release_counter={}",
                            s.slot_id,
                            s.usr_first_lba,
                            s.verity_first_lba,
                            rel.map(|r| r.version_id.clone()).unwrap_or_default(),
                            rel.map(|r| r.usrhash.clone()).unwrap_or_default(),
                            rel.map(|r| r.release_counter).unwrap_or(0),
                        );
                    }
                }
                Err(e) => println!("running_info=unavailable ({e})"),
            }
            Ok(())
        }
        "init" => {
            let _lock = ops::acquire_lock(paths).map_err(rej)?;
            let st = ops::init_state(paths, runner).map_err(man)?;
            println!(
                "INIT_OK slots={} prev_good_entry={}",
                st.slots.len(),
                st.prev_good.map(|p| p.uki_entry_id).unwrap_or_default()
            );
            Ok(())
        }
        "inspect" | "verify" | "plan" => {
            let dir = bundle_dir.ok_or((2, "--bundle required".to_string()))?;
            let state = State::load(paths).map_err(man)?;
            let sys = system::collect(paths, runner).map_err(man)?;
            let bundle = ops::verified_bundle(paths, runner, dir, &state, &sys).map_err(rej)?;
            if cmd == "inspect" {
                let m = bundle.manifest();
                println!("inspect_ok=1");
                println!(
                    "version_id={} release_counter={} usrhash={}",
                    m.version_id, m.release_counter, m.usrhash
                );
                println!(
                    "manifest_sha256={}",
                    state::hex_encode(bundle.manifest_sha256())
                );
                println!("decision={:?}", bundle.decision());
                return Ok(());
            }
            let mut state2 = state.clone();
            let (_sys2, _disk, _gpt, physical, active) =
                ops::sync_slots(paths, runner, &mut state2, false).map_err(man)?;
            let plan =
                ops::build_plan(paths, &sys, &physical, &active, &state2, &bundle).map_err(rej)?;
            if cmd == "verify" {
                println!("VERIFY_OK=1");
            } else {
                println!("PLAN_OK=1");
            }
            print_plan(&plan, &bundle, &sys);
            Ok(())
        }
        "install" => {
            let dir = bundle_dir.ok_or((2, "--bundle required".to_string()))?;
            let _lock = ops::acquire_lock(paths).map_err(rej)?;
            let mut state = State::load(paths).map_err(man)?;
            let (sys, _disk, _gpt, physical, active) =
                ops::sync_slots(paths, runner, &mut state, true).map_err(man)?;
            let bundle = ops::verified_bundle(paths, runner, dir, &state, &sys).map_err(rej)?;
            let plan =
                ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).map_err(rej)?;
            let mut pending =
                ops::begin_or_resume(paths, &mut state, &bundle, &plan).map_err(rej)?;
            println!(
                "transaction={} phase={}",
                pending.transaction_id, pending.phase
            );
            ops::stage_transaction(paths, runner, &mut state, &bundle, &sys).map_err(man)?;
            pending = state.pending.clone().unwrap();
            println!("staged phase={}", pending.phase);
            ops::publish_transaction(paths, &mut state, &bundle).map_err(man)?;
            let pending = state.pending.clone().unwrap();
            println!(
                "INSTALL_OK phase={} counted={}",
                pending.phase, pending.counted_uki_name
            );
            Ok(())
        }
        "stage" => {
            let dir = bundle_dir.ok_or((2, "--bundle required".to_string()))?;
            let _lock = ops::acquire_lock(paths).map_err(rej)?;
            let mut state = State::load(paths).map_err(man)?;
            if state.pending.is_none() {
                return Err((2, "no pending transaction to resume".to_string()));
            }
            let (sys, _disk, _gpt, physical, active) =
                ops::sync_slots(paths, runner, &mut state, true).map_err(man)?;
            let bundle = ops::verified_bundle(paths, runner, dir, &state, &sys).map_err(rej)?;
            let plan =
                ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).map_err(rej)?;
            let pending = ops::begin_or_resume(paths, &mut state, &bundle, &plan).map_err(rej)?;
            println!(
                "transaction={} phase={} (resume)",
                pending.transaction_id, pending.phase
            );
            ops::stage_transaction(paths, runner, &mut state, &bundle, &sys).map_err(man)?;
            ops::publish_transaction(paths, &mut state, &bundle).map_err(man)?;
            let pending = state.pending.clone().unwrap();
            println!(
                "STAGE_OK phase={} counted={}",
                pending.phase, pending.counted_uki_name
            );
            Ok(())
        }
        "activate" => {
            let dir = bundle_dir.ok_or((2, "--bundle required".to_string()))?;
            let _lock = ops::acquire_lock(paths).map_err(rej)?;
            let mut state = State::load(paths).map_err(man)?;
            if state.pending.is_none() {
                return Err((2, "no pending transaction to activate".to_string()));
            }
            let (sys, _disk, _gpt, physical, active) =
                ops::sync_slots(paths, runner, &mut state, true).map_err(man)?;
            let bundle = ops::verified_bundle(paths, runner, dir, &state, &sys).map_err(rej)?;
            let plan =
                ops::build_plan(paths, &sys, &physical, &active, &state, &bundle).map_err(rej)?;
            let _pending = ops::begin_or_resume(paths, &mut state, &bundle, &plan).map_err(rej)?;
            ops::activate_transaction(paths, runner, &mut state, &bundle, reboot).map_err(man)?;
            let pending = state.pending.clone().unwrap();
            println!(
                "ACTIVATE_OK phase={} preferred={}",
                pending.phase, pending.uki_entry_id
            );
            Ok(())
        }
        "reconcile" => {
            // Service-safe: handled outcomes exit 0; lock contention defers.
            match ops::acquire_lock(paths) {
                Ok(_lock) => {
                    let outcome = ops::reconcile(paths, runner).map_err(man)?;
                    println!("RECONCILE_OK outcome={}", outcome.as_str());
                }
                Err(e) => println!("RECONCILE_DEFERRED reason={e}"),
            }
            Ok(())
        }
        "abort" => {
            let _lock = ops::acquire_lock(paths).map_err(rej)?;
            ops::abort_transaction(paths, runner).map_err(rej)?;
            println!("ABORT_OK");
            Ok(())
        }
        "rollback" => {
            let _lock = ops::acquire_lock(paths).map_err(rej)?;
            ops::rollback(paths, runner, reboot).map_err(|e| {
                // Validation-style failures are rejections; IO stays 1 via prefix heuristic.
                if e.starts_with("rollback")
                    || e.starts_with("no ")
                    || e.starts_with("previous")
                    || e.starts_with("explicit")
                    || e.starts_with("already")
                    || e.starts_with("other slot")
                {
                    (2, e)
                } else {
                    (1, e)
                }
            })?;
            println!("ROLLBACK_OK");
            Ok(())
        }
        "gpt-reconcile" => {
            let _lock = ops::acquire_lock(paths).map_err(rej)?;
            ops::gpt_reconcile(paths, runner).map_err(man)
        }
        "assess" => ops::assess(paths, runner).map_err(|e| (1, e)),
        "health-check" => ops::health_check(paths, runner).map_err(|e| (1, e)),
        "health-failure-reboot" => {
            ops::health_failure_reboot(paths, runner).map_err(|e| (1, e))?;
            Ok(())
        }
        other => {
            eprintln!("unknown subcommand {other}");
            usage();
        }
    }
}
