#!/usr/bin/env python3
"""Minimal read-only VDI range extractor for offline fsck checks.
Parses VDI header/blockmap, extracts a sector range to a sparse file.
Usage: vdi_extract.py DISK.vdi START_LBA SECTORS OUT
Multiple DISK.vdi args (top/current first, then parents) follow
differencing semantics: first allocated block wins."""
import pathlib, struct, sys

paths = [pathlib.Path(a) for a in sys.argv[1].split(",")]
start_lba = int(sys.argv[2]); sectors = int(sys.argv[3]); out = pathlib.Path(sys.argv[4])
f = open(paths[0], "rb")
hdr = f.read(512)
sig = hdr[0x40:0x44]
off_bmap, = struct.unpack_from("<I", hdr, 0x154)
off_data, = struct.unpack_from("<I", hdr, 0x158)
cb_block, = struct.unpack_from("<I", hdr, 0x178)
cb_extra, = struct.unpack_from("<I", hdr, 0x17C)
c_blocks, = struct.unpack_from("<I", hdr, 0x180)
print(f"sig={sig.hex()} off_bmap={off_bmap} off_data={off_data} cb_block={cb_block} extra={cb_extra} blocks={c_blocks}")
assert cb_block % 4096 == 0 and cb_extra == 0
f.seek(off_bmap)
bmap = struct.unpack(f"<{c_blocks}I", f.read(4 * c_blocks))
parents = []
for pp in paths[1:]:
    pf = open(pp, "rb")
    ph = pf.read(512)
    po_bmap, = struct.unpack_from("<I", ph, 0x154)
    po_data, = struct.unpack_from("<I", ph, 0x158)
    po_blocks, = struct.unpack_from("<I", ph, 0x180)
    pf.seek(po_bmap)
    pbmap = struct.unpack(f"<{po_blocks}I", pf.read(4 * po_blocks))
    parents.append((pf, po_data, pbmap))
    print(f"parent {pp} off_data={po_data} blocks={po_blocks}")
start_byte = start_lba * 512
end_byte = start_byte + sectors * 512
first_block = start_byte // cb_block
last_block = (end_byte - 1) // cb_block
written_nonzero = 0
with open(out, "wb", buffering=0) as fout:
    fout.truncate(sectors * 512)
    for b in range(first_block, last_block + 1):
        ent = bmap[b]
        if ent == 0xFFFFFFFF:
            data = None
            for (pf, po_data, pbmap) in parents:
                if b < len(pbmap) and pbmap[b] != 0xFFFFFFFF:
                    pf.seek(po_data + pbmap[b] * cb_block)
                    data = pf.read(cb_block)
                    break
            if data is None:
                continue
        else:
            blk_off = off_data + ent * cb_block
            f.seek(blk_off)
            data = f.read(cb_block)
        # overlap of this block with requested range
        blk_start = b * cb_block
        lo = max(start_byte, blk_start) - blk_start
        hi = min(end_byte, blk_start + cb_block) - blk_start
        chunk = data[lo:hi]
        if chunk.count(0) != len(chunk):
            fout.seek(blk_start + lo - start_byte)
            fout.write(chunk)
            written_nonzero += len(chunk)
print(f"extracted sectors={sectors} nonzero_bytes={written_nonzero} out={out}")
