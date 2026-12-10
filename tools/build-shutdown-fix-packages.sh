#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# Build the locally patched bash and readline packages used by the Ladentra
# image.  The packages fix the interactive-shell SIGHUP/readline shutdown race.
#
# Readline is built first because bash must compile against the patched
# readline header (rl_pending_input is volatile sig_atomic_t).  Bash is then
# linked against a staged copy of that exact readline package.
set -euo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=${WORK:-"$root/build/package-work"}
out=${OUT:-"$root/build/packages-r6c"}
gnupg="$work/gnupg"
stage="$work/readline-stage"

mkdir -p "$work" "$out"
rm -rf "$gnupg" "$stage"
mkdir -m 700 "$gnupg"
export GNUPGHOME="$gnupg"
gpg --batch --import "$root/os/image/packages/keys/chet-ramey.asc" >/dev/null 2>&1

build_pkg() {
    local pkg=$1
    rm -rf "$work/$pkg"
    cp -a "$root/os/image/packages/$pkg" "$work/$pkg"

    echo "==> building $pkg in $work/$pkg"
    (
        cd "$work/$pkg"
        makepkg --force --nodeps --nocheck --noconfirm
    )

    local found=0 file
    for file in "$work/$pkg/$pkg"-*-x86_64.pkg.tar.zst; do
        [ -e "$file" ] || continue
        case "$(basename "$file")" in
            "$pkg-debug-"*) continue ;;
        esac
        cp -f "$file" "$out/"
        found=1
    done
    if [ "$found" -ne 1 ]; then
        echo "error: no $pkg package was produced" >&2
        exit 1
    fi
}

build_pkg readline

readline_pkg=$(find "$out" -maxdepth 1 -name 'readline-[0-9]*-x86_64.pkg.tar.zst' ! -name '*-debug-*' | sort | tail -1)
[ -n "$readline_pkg" ] || { echo "error: readline package missing" >&2; exit 1; }
mkdir -p "$stage"
bsdtar -xf "$readline_pkg" -C "$stage"

LADENTRA_READLINE_PREFIX="$stage" build_pkg bash

echo "==> packages in $out"
ls -l "$out"
