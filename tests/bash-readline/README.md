# Bash/Readline shutdown regressions

These are the reproducible R6C regression tests, moved out of the ignored
`build/` diagnostics directory. They test the accepted Bash/Readline pair; do
not use them with a mismatched pair.

## Run

```
./run.sh READLINE_INCLUDE_DIR READLINE_LIB_DIR BASH_BINARY [BASH_LIB_DIR]
```

Example against the R6C packages extracted into a private directory:

```
./run.sh /path/to/r6c/usr/include /path/to/r6c/usr/lib /path/to/r6c/usr/bin/bash
```

The tests compile only small programs. They do not contain binaries or VM
images.

Covered:

- `target_race` + `pselect_raise` — deterministic check-to-pselect window
  (R6C expects `EXIT 0`; stock readline hangs);
- `callback_mask_test` — callback mask restoration (R6A leaks, R6C clears);
- `callback_mask_blocked_test` — pre-blocked SIGWINCH is preserved while
  SIGHUP is restored;
- `callback_plain_test` — callback input, EOF, timeout and handler lifecycle;
- `trap_signal_test.py` — SIGINT trap differential;
- `rl_behavior_test.py` — Ctrl+D, `ignoreeof`, Ctrl+C, job control,
  noninteractive Bash.

The random 3000-run PTY test from the investigation is intentionally not part
of the maintained suite. The deterministic tests cover the known windows.

R6C readline exports `_rl_pending_eof`, which the paired R6C bash references.
Bash and Readline must be updated together.
