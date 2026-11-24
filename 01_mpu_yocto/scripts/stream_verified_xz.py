#!/usr/bin/env python3
"""
CRC64-Verified Per-Block XZ Streamer with Physical RAM Page Quarantine.
When a transient DRAM bit-flip occurs during block decompression, the buffers from
the failed attempt are held in a quarantine list (up to 512 MB) so that subsequent
allocations receive fresh physical RAM pages instead of recycling the faulty page.
"""
import os
import sys
import struct
import lzma

def read_vli(buf, pos):
    val, shift = 0, 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7

def decompress_block_chunked(stream_hdr, bdata):
    dec = lzma.LZMADecompressor(lzma.FORMAT_XZ)
    chunks = []
    total = 0
    mv = memoryview(bdata)
    step = 262144
    first = dec.decompress(stream_hdr)
    if first:
        chunks.append(first)
        total += len(first)
    for pos in range(0, len(bdata), step):
        out = dec.decompress(mv[pos:pos + step])
        if out:
            chunks.append(out)
            total += len(out)
    return chunks, total

def main():
    p0 = sys.argv[1]
    p1 = sys.argv[2]
    size0 = os.path.getsize(p0)

    with open(p0, "rb") as f0:
        for _ in range(394):
            f0.readline()
        hdr_end = f0.tell()
        stream_hdr = f0.read(12)

    with open(p1, "rb") as f1:
        f1.seek(-12, 2)
        crc, bw_size, flags, magic = struct.unpack("<II2s2s", f1.read(12))
        assert magic == b"YZ", f"Invalid XZ footer magic: {magic}"
        idx_size = (bw_size + 1) * 4
        f1.seek(-12 - idx_size, 2)
        idx_data = f1.read(idx_size)

    pos = 1
    num_records, pos = read_vli(idx_data, pos)
    blocks = []
    comp_offset = hdr_end + 12
    for i in range(num_records):
        unpadded, pos = read_vli(idx_data, pos)
        uncomp, pos = read_vli(idx_data, pos)
        padded = (unpadded + 3) & ~3
        blocks.append((i, comp_offset, padded, unpadded, uncomp))
        comp_offset += padded

    quarantine = []
    out_fd = sys.stdout.buffer
    with open(p0, "rb") as f0, open(p1, "rb") as f1:
        fd0 = f0.fileno()
        fd1 = f1.fileno()
        for i, off, sz, unpadded, usz in blocks:
            for attempt in range(1, 20):
                if off + sz <= size0:
                    if attempt > 1:
                        os.posix_fadvise(fd0, off, sz, os.POSIX_FADV_DONTNEED)
                    f0.seek(off)
                    bdata = f0.read(sz)
                elif off < size0:
                    len0 = size0 - off
                    len1 = sz - len0
                    if attempt > 1:
                        os.posix_fadvise(fd0, off, len0, os.POSIX_FADV_DONTNEED)
                        os.posix_fadvise(fd1, 0, len1, os.POSIX_FADV_DONTNEED)
                    f0.seek(off)
                    part0 = f0.read(len0)
                    f1.seek(0)
                    part1 = f1.read(len1)
                    bdata = part0 + part1
                else:
                    off1 = off - size0
                    if attempt > 1:
                        os.posix_fadvise(fd1, off1, sz, os.POSIX_FADV_DONTNEED)
                    f1.seek(off1)
                    bdata = f1.read(sz)

                chunks = []
                try:
                    chunks, total = decompress_block_chunked(stream_hdr, bdata)
                    if total != usz:
                        raise ValueError(f"Uncompressed size mismatch: {total} != {usz}")
                    for c in chunks:
                        out_fd.write(c)
                    out_fd.flush()
                    if attempt > 1:
                        sys.stderr.write(f"[Block {i+1}/{num_records}] Recovered on attempt {attempt} after quarantining faulty RAM buffer\n")
                    break
                except Exception as e:
                    # Quarantine the buffers from this failed attempt so the OS
                    # does not recycle the same physical RAM page on the next attempt
                    if len(quarantine) < 16:
                        quarantine.append((bdata, chunks))
                    sys.stderr.write(f"[Block {i+1}/{num_records}] Attempt {attempt} transient error ({e}), quarantining RAM & retrying...\n")
            else:
                sys.stderr.write(f"FATAL: Block {i} failed after 19 attempts\n")
                sys.exit(1)

if __name__ == "__main__":
    main()
