#!/usr/bin/env bash
# Build and run the Bash/Readline regression tests against a selected pair.
# Usage: run.sh READLINE_HEADER_DIR READLINE_LIB_DIR BASH_BIN [BASH_LIB_DIR]
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
INC=${1:?readline include dir}
LIB=${2:?readline lib dir}
BASH=${3:?bash binary}
BLIB=${4:-$LIB}

cc -O2 -o target_race target_race.c -I"$INC" -L"$LIB" -lreadline -lncurses
cc -O2 -shared -fPIC -o pselect_raise.so pselect_raise.c -ldl
cc -O2 -o callback_mask_test callback_mask_test.c -I"$INC" -L"$LIB" -lreadline -lncurses
cc -O2 -o callback_mask_blocked_test callback_mask_blocked_test.c -I"$INC" -L"$LIB" -lreadline -lncurses
cc -O2 -o callback_plain_test callback_plain_test.c -I"$INC" -L"$LIB" -lreadline -lncurses

export LD_LIBRARY_PATH="$LIB"
echo "== target check-to-pselect window"
python3 run_target_test.py "$LIB"
echo "== callback mask restoration"
./callback_mask_test </dev/null
echo "== callback pre-blocked signal preservation"
./callback_mask_blocked_test </dev/null
echo "== callback normal input"
python3 run_callback_pty.py "$LIB" 0
echo "== callback timeout"
python3 run_callback_pty.py "$LIB" 2
echo "== callback EOF"
./callback_plain_test 3 </dev/null
echo "== SIGINT trap"
python3 trap_signal_test.py "$BASH" "$BLIB" INT 10
echo "== Bash behavior"
python3 rl_behavior_test.py "$BASH" "$BLIB"
