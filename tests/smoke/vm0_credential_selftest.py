#!/usr/bin/env python3
"""Autonomous tests for vm0_credential (VM0-A-R2 regression, no VM)."""
import pathlib
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from vm0_credential import (generate_password, hash_password,
                            validate_hash_bytes, write_hash_file)

fails = []

def check(name, cond, detail=""):
    print(f"{'PASS' if cond else 'FAIL'} {name} {detail}")
    if not cond:
        fails.append(name)

def rejects(data: bytes) -> bool:
    try:
        validate_hash_bytes(data)
        return False
    except ValueError:
        return True

valid = hash_password("synthetic-test-password-not-for-use")
check("valid-format-accepted", validate_hash_bytes(valid) == valid)
check("reject-empty", rejects(b""))
check("reject-lf", rejects(valid + b"\n"))
check("reject-cr", rejects(valid + b"\r"))
check("reject-crlf", rejects(valid + b"\r\n"))
check("reject-nul", rejects(valid[:20] + b"\x00" + valid[20:]))
check("reject-garbage", rejects(b"not-a-hash"))
check("reject-wrong-algo", rejects(b"$5$rounds=5000$salt$" + b"a" * 43))
check("reject-truncated", rejects(valid[:-1]))
check("reject-leading-lf", rejects(b"\n" + valid))

with tempfile.TemporaryDirectory() as td:
    target = pathlib.Path(td) / "passwd.hashed-password.root"
    data = write_hash_file(target, "another-synthetic-password")
    raw = target.read_bytes()
    check("writer-roundtrip-exact", raw == data)
    check("writer-no-trailing-lf", not raw.endswith(b"\n") and b"\n" not in raw)
    check("writer-validates", validate_hash_bytes(raw) == raw)

pw1, pw2 = generate_password(), generate_password()
check("generate-length", len(pw1) == 20 and len(pw2) == 20)
check("generate-alphabet", not any(c in pw1 for c in "Il1O0"))
check("generate-unique", pw1 != pw2)

print("SELFTEST_RESULT", "PASS" if not fails else f"FAIL {fails}")
sys.exit(1 if fails else 0)
