#!/usr/bin/env python3
"""VM0 provisioning credential writer (VM0-A-R1 root-cause fix).

systemd-sysusers reads the ``passwd.hashed-password.root`` credential
verbatim and passes it to glibc ``putspent()``.  A trailing LF (or any
CR/NUL) in the credential file makes ``putspent`` fail with EINVAL,
the whole sysusers write phase aborts (exit 1), and root stays locked.
The hash file must therefore contain exactly the sha512crypt bytes —
no trailing newline.
"""
import pathlib
import re
import secrets
import string
import subprocess

HASH_RE = re.compile(rb"\$6\$[./A-Za-z0-9]{1,16}\$[./A-Za-z0-9]{86}")


def validate_hash_bytes(data: bytes) -> bytes:
    if not data:
        raise ValueError("root password hash is empty")
    if b"\n" in data or b"\r" in data or b"\x00" in data:
        raise ValueError(
            "root password hash contains LF/CR/NUL byte; "
            "systemd-sysusers putspent would reject it (VM0-A-R1)")
    if not HASH_RE.fullmatch(data):
        raise ValueError("root password hash does not match sha512crypt format")
    return data


def hash_password(password: str) -> bytes:
    result = subprocess.run(
        ["openssl", "passwd", "-6", "-stdin"],
        input=(password + "\n").encode(), capture_output=True, timeout=60)
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError("openssl passwd failed")
    return validate_hash_bytes(result.stdout.strip())


def write_hash_file(path: pathlib.Path, password: str) -> bytes:
    """Write the hash EXACTLY (no trailing newline) and verify roundtrip."""
    data = validate_hash_bytes(hash_password(password))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    written = path.read_bytes()
    if written != data:
        raise RuntimeError("hash file roundtrip mismatch")
    validate_hash_bytes(written)
    return data


def generate_password(length: int = 20) -> str:
    alphabet = "".join(c for c in string.ascii_letters + string.digits
                       if c not in "Il1O0")
    return "".join(secrets.choice(alphabet) for _ in range(length))


def write_user_password_file(path: pathlib.Path, password: str,
                             note: str = "") -> None:
    """Human-readable local copy for the VM owner (never committed)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "Ladentra-VM0 local root password (VM0-A-R2 provisioning)\n"
        "Use this password at the Ladentra login prompt (tty1) in the VM.\n"
        "Keep this file private. It is not stored in the git repository.\n"
        + (note + "\n" if note else "")
        + "\n" + password + "\n")
