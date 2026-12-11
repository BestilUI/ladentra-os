//! state-tool-v1: schema-1 writer/reader. Reads schema 1 and 2,
//! preserves unknown fields and never downgrades schema on write.

fn main() -> std::process::ExitCode {
    unsafe {
        libc::signal(libc::SIGPIPE, libc::SIG_DFL);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    match ladentra_state_tool::run(&ladentra_state_tool::V1, &args) {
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
