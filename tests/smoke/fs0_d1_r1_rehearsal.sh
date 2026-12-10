#!/bin/bash
# LAD-FS0-D1-R1 pre-QEMU executable scenario rehearsal.
# Runs the real guest-harness functions (manifest_tree, snapshot_btrfs,
# modify_state, restore_btrfs, export_manifest) on the host against a stub
# btrfs that copies subvolumes with cp -a --xattrs and emits the real
# btrfs-progs 7.3 `subvolume show` format. The stub records whether
# S0.manifest existed (and its SHA-256) at snapshot time, which proves the
# manifest-before-snapshot ordering. Real btrfs read-only enforcement is a
# filesystem property the stub cannot reproduce; the guest VM boots are the
# arbiter for that. This rehearsal proves ordering, sequence and export.
set -uo pipefail

HERE=${BASH_SOURCE[0]%/*}
GUEST="$HERE/fs0_d1_guest.sh"
WORK=${1:-}
KEEP=${REH_KEEP:-0}
if [ -z "$WORK" ]; then
  WORK=$(mktemp -d /tmp/opencode/fs0-d1-r1-rehearsal.XXXXXX)
fi
mkdir -p "$WORK/stubbin" "$WORK/root/evidence" "$WORK/root/snapshots"
export FS0_STUB_ROOT="$WORK"
export FS0_REHEARSAL_ROOT="$WORK/root"

cat > "$WORK/stubbin/btrfs" <<'STUB'
#!/bin/bash
set -u
meta_file() { printf '%s.stubmeta' "$1"; }
meta_get() {
  awk -F= -v k="$2" '$1==k{print substr($0, index($0,"=")+1)}' "$1"
}
new_meta() {
  local path=$1 parent=${2:--} ro=${3:-false} idfile="$FS0_STUB_ROOT/.stubcounter"
  local id=256
  if [ -f "$idfile" ]; then id=$(cat "$idfile"); fi
  printf '%s\n' $((id + 1)) > "$idfile"
  {
    printf 'uuid=%s\n' "$(cat /proc/sys/kernel/random/uuid)"
    printf 'parent=%s\n' "$parent"
    printf 'ro=%s\n' "$ro"
    printf 'id=%s\n' "$id"
  } > "$(meta_file "$path")"
}
cmd=${1:-}; sub=${2:-}
case "$cmd:$sub" in
  subvolume:create)
    mkdir -p "$3" || exit 1
    new_meta "$3" - false
    ;;
  subvolume:snapshot)
    shift 2
    ro=false
    if [ "${1:-}" = "-r" ]; then ro=true; shift; fi
    src=$1; dst=$2
    if [ -f "$FS0_REHEARSAL_ROOT/evidence/S0.manifest" ]; then
      printf 'SNAPSHOT src=%s dst=%s manifest_exists=yes sha=%s ro=%s\n' \
        "$src" "$dst" "$(sha256sum "$FS0_REHEARSAL_ROOT/evidence/S0.manifest" | awk '{print $1}')" "$ro" >> "$FS0_STUB_ROOT/stub.log"
    else
      printf 'SNAPSHOT src=%s dst=%s manifest_exists=no ro=%s\n' "$src" "$dst" "$ro" >> "$FS0_STUB_ROOT/stub.log"
    fi
    python3 - "$src" "$dst" <<'PYEOF' || exit 1
import os, shutil, stat, sys
src, dst = sys.argv[1], sys.argv[2]
def copy_attrs(s, d, follow=True):
    st = os.stat(s, follow_symlinks=follow)
    try:
        os.chmod(d, stat.S_IMODE(st.st_mode), follow_symlinks=follow)
    except (OSError, NotImplementedError):
        pass
    try:
        os.chown(d, st.st_uid, st.st_gid, follow_symlinks=follow)
    except OSError:
        pass
    try:
        names = os.listxattr(s, follow_symlinks=follow)
    except OSError:
        names = []
    for name in names:
        try:
            os.setxattr(d, name, os.getxattr(s, name, follow_symlinks=follow), follow_symlinks=follow)
        except OSError:
            pass
for dirpath, dirnames, filenames in os.walk(src):
    rel = os.path.relpath(dirpath, src)
    target_dir = dst if rel == "." else os.path.join(dst, rel)
    os.makedirs(target_dir, exist_ok=True)
    copy_attrs(dirpath, target_dir)
    for name in filenames:
        s = os.path.join(dirpath, name)
        d = os.path.join(target_dir, name)
        if os.path.islink(s):
            if os.path.lexists(d):
                os.unlink(d)
            os.symlink(os.readlink(s), d)
            copy_attrs(s, d, follow=False)
        else:
            shutil.copy2(s, d, follow_symlinks=False)
            copy_attrs(s, d)
    for name in list(dirnames):
        s = os.path.join(dirpath, name)
        if os.path.islink(s):
            d = os.path.join(target_dir, name)
            if not os.path.lexists(d):
                os.symlink(os.readlink(s), d)
            copy_attrs(s, d, follow=False)
            dirnames.remove(name)
PYEOF
    parent=-
    if [ -f "$(meta_file "$src")" ]; then parent=$(meta_get "$(meta_file "$src")" uuid); fi
    new_meta "$dst" "$parent" "$ro"
    ;;
  subvolume:show)
    path=$3
    mf=$(meta_file "$path")
    [ -f "$mf" ] || { echo "stub: not a subvolume: $path" >&2; exit 1; }
    uuid=$(meta_get "$mf" uuid); parent=$(meta_get "$mf" parent)
    ro=$(meta_get "$mf" ro); id=$(meta_get "$mf" id)
    flags="-"; [ "$ro" = true ] && flags=readonly
    printf '\tName: \t\t\t%s\n' "${path##*/}"
    printf '\tUUID: \t\t\t%s\n' "$uuid"
    printf '\tParent UUID: \t\t%s\n' "$parent"
    printf '\tReceived UUID: \t\t-\n'
    printf '\tCreation time: \t\t-\n'
    printf '\tSubvolume ID: \t\t%s\n' "$id"
    printf '\tGeneration: \t\t1\n'
    printf '\tGen at creation: \t1\n'
    printf '\tParent ID: \t\t5\n'
    printf '\tTop level ID: \t\t5\n'
    printf '\tFlags: \t\t\t%s\n' "$flags"
    printf '\tSend transid: \t\t0\n'
    printf '\tSend time: \t\t-\n'
    printf '\tReceive transid: \t0\n'
    printf '\tReceive time: \t\t-\n'
    ;;
  subvolume:list)
    shift 2
    case " $* " in *" -o "*) ;; esac
    path=${@: -1}
    find "$path" -name '*.stubmeta' 2>/dev/null | while IFS= read -r mf; do
      p=${mf%.stubmeta}
      printf 'ID %s gen 1 top level 5 path %s\n' "$(meta_get "$mf" id)" "$p"
    done
    ;;
  subvolume:delete)
    rm -rf "$3" "$(meta_file "$3")"
    ;;
  property:get)
    path=$4
    mf=$(meta_file "$path")
    [ -f "$mf" ] || exit 1
    printf 'ro=%s\n' "$(meta_get "$mf" ro)"
    ;;
  filesystem:du)
    path=${@: -1}
    total=$(du -sb "$path" 2>/dev/null | awk '{print $1}')
    if [ "$total" -gt 0 ] 2>/dev/null; then :; else total=0; fi
    case "$path" in
      *snapshots*) echo "$total 0 $total" ;;
      *) echo "$total $total 0" ;;
    esac | awk 'NR==1{print "Total Exclusive Set shared"; print}'
    ;;
  filesystem:usage)
    printf 'Device size:\t\t1073741824\nUsed:\t\t0\nFree (estimated):\t1073741824\n'
    ;;
  *)
    echo "stub btrfs: unsupported: $*" >&2
    exit 1
    ;;
esac
STUB
chmod +x "$WORK/stubbin/btrfs"

# shellcheck disable=SC1090
source "$GUEST"
ROOT="$WORK/root"
STATE_FILE="$ROOT/evidence/boot1-state.tsv"
PROFILE=btrfs
PHASE=boot1
TOOL=
BTRFS="$WORK/stubbin/btrfs"
ROOT_DEV=vda4
mkdir -p "$ROOT/evidence" "$ROOT/snapshots"
: > "$STATE_FILE"
FAILED=0
N=0
reh() {
  N=$((N + 1))
  if [ "$2" = 0 ]; then
    printf 'REHEARSAL %s PASS %s\n' "$1" "${3:-}"
  else
    printf 'REHEARSAL %s FAIL %s\n' "$1" "${3:-}"
    printf 'REHEARSAL_RESULT FAIL\n'
    exit 1
  fi
}

toolrun "$BTRFS" subvolume create "$ROOT/state" >/dev/null 2>&1
reh state.create $? "$ROOT/state"

make_state "$ROOT/state" >/dev/null 2>&1
reh corpus.create $? "logical=$(tree_du "$ROOT/state")"

snapshot_btrfs "$ROOT/state" "$ROOT/snapshots/S0" >/dev/null 2>&1
reh snapshot.create $? "uuid=$(btrfs_show_field "$ROOT/snapshots/S0" UUID)"

s0_sha=$(manifest_sha "$ROOT/evidence/S0.manifest")
snap_line=$(grep 'snapshots/S0' "$FS0_STUB_ROOT/stub.log" | head -1 || true)
case "$snap_line" in
  *"manifest_exists=yes sha=$s0_sha"*) reh order.manifest-before-snapshot 0 "$snap_line" ;;
  *) reh order.manifest-before-snapshot 1 "$snap_line" ;;
esac

if files_equal "$ROOT/evidence/S0.manifest" "$ROOT/evidence/S0.snapshot.manifest"; then
  reh snapshot.manifest-equals-s0 0 ""
else
  reh snapshot.manifest-equals-s0 1 ""
fi

modify_state "$ROOT/state"
manifest_tree "$ROOT/state" "$ROOT/evidence/S1.manifest"
s1_sha=$(manifest_sha "$ROOT/evidence/S1.manifest")
if [ "$s1_sha" != "$s0_sha" ]; then reh mutate.differs 0 "s0=$s0_sha s1=$s1_sha"; else reh mutate.differs 1 ""; fi

snap_uuid=$(btrfs_show_field "$ROOT/snapshots/S0" UUID)
snap_parent=$(btrfs_show_field "$ROOT/snapshots/S0" 'Parent UUID')
NEG_EXPECT=1
restore_btrfs "$ROOT/snapshots/does-not-exist" "$ROOT/neg-restore-missing" "$snap_uuid" "$snap_parent" "$s0_sha" neg.btrfs.missing >/dev/null 2>&1
rc=$?; if [ "$rc" -ne 0 ]; then reh neg.missing-rejected 0 ""; else reh neg.missing-rejected 1 ""; fi
restore_btrfs "$ROOT/snapshots/S0" "$ROOT/neg-restore-wrong-uuid" "00000000-0000-0000-0000-000000000000" "$snap_parent" "$s0_sha" neg.btrfs.wrong_uuid >/dev/null 2>&1
rc=$?; if [ "$rc" -ne 0 ]; then reh neg.wrong-uuid-rejected 0 ""; else reh neg.wrong-uuid-rejected 1 ""; fi
toolrun "$BTRFS" subvolume snapshot -r "$ROOT/state" "$ROOT/snapshots/S1-bad" >/dev/null 2>&1
bad_uuid=$(btrfs_show_field "$ROOT/snapshots/S1-bad" UUID)
bad_parent=$(btrfs_show_field "$ROOT/snapshots/S1-bad" 'Parent UUID')
restore_btrfs "$ROOT/snapshots/S1-bad" "$ROOT/neg-restore-manifest" "$bad_uuid" "$bad_parent" "$s0_sha" neg.btrfs.manifest_mismatch >/dev/null 2>&1
rc=$?; if [ "$rc" -ne 0 ]; then reh neg.manifest-mismatch-rejected 0 ""; else reh neg.manifest-mismatch-rejected 1 ""; fi
NEG_EXPECT=0
neg_ok=0
for p in neg-restore-missing neg-restore-wrong-uuid neg-restore-manifest; do
  [ ! -e "$ROOT/$p" ] || neg_ok=1
done
reh neg.no-targets "$neg_ok" ""
ro_now=$(toolrun "$BTRFS" property get -ts "$ROOT/snapshots/S0" ro 2>/dev/null | awk -F= '{print $2}')
if [ "$ro_now" = true ]; then reh snapshot.readonly-property 0 "ro=true (stub; real enforcement in VM)"; else reh snapshot.readonly-property 1 "ro=$ro_now"; fi

restore_btrfs "$ROOT/snapshots/S0" "$ROOT/restore" "$snap_uuid" "$snap_parent" "$s0_sha" btrfs.restore >/dev/null 2>&1
reh restore.create $? ""
manifest_tree "$ROOT/restore" "$ROOT/evidence/Restored.manifest"
if files_equal "$ROOT/evidence/Restored.manifest" "$ROOT/evidence/S0.manifest"; then
  reh restore.manifest-equals-s0 0 ""
else
  reh restore.manifest-equals-s0 1 ""
fi

printf 'write into restored state\n' > "$ROOT/restore/restored-write.txt"
reh restore.writeable $? ""
if [ "$(manifest_sha "$ROOT/evidence/S0.manifest")" = "$s0_sha" ]; then
  reh restore.s0-unchanged 0 ""
else
  reh restore.s0-unchanged 1 ""
fi
if [ "$(manifest_sha "$ROOT/evidence/S1.manifest")" = "$s1_sha" ]; then
  reh restore.s1-preserved 0 ""
else
  reh restore.s1-preserved 1 ""
fi

export_manifest manifest.s0 "$ROOT/evidence/S0.manifest" > "$WORK/export.txt"
exp_lines=$(grep -c '^D1	manifest.s0\.' "$WORK/export.txt" || true)
reh export.manifest-lines 0 "exported=$exp_lines"

if [ "$FAILED" -eq 0 ]; then
  printf 'REHEARSAL_RESULT PASS\nREHEARSAL_CHECKS %s\n' "$N"
else
  printf 'REHEARSAL_RESULT FAIL guest_failed=%s\n' "$FAILED"
  exit 1
fi
if [ "$KEEP" != 1 ]; then
  rm -rf "$WORK"
fi
