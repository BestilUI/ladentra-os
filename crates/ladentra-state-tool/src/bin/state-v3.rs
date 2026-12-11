//! state-tool-v3: schema-3 writer/reader with journalled migration
//! from schema 1 or 2 and journal recovery (see lib.rs).

fn main() -> std::process::ExitCode {
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_DFL);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    match ladentra_state_tool::run(&ladentra_state_tool::V3, &args) {
        Ok(out) => {
            println!("{out}");
            std::process::ExitCode::from(0)
        }
        Err(e) => {
            eprintln!("error: {e}");
            std::process::ExitCode::from(2)
        }
    }
}
