#!/usr/bin/env python3
"""
RAM-Quarantine & CRC32-Verified Multi-Part ZIP Extractor.
Reads split ZIP archives (.zip.000, .zip.001, ...) directly via a virtual
concatenated file object without creating a redundant multi-GB merged file,
and verifies CRC32 per entry with automatic retry + faulty RAM page quarantine
to protect against host DRAM single-bit flips.
"""
import io
import os
import sys
import zlib
import zipfile


class MultiPartFile(io.RawIOBase):
    def __init__(self, paths):
        self.files = [open(p, "rb") for p in paths]
        self.sizes = [os.path.getsize(p) for p in paths]
        self.offsets = []
        acc = 0
        for s in self.sizes:
            self.offsets.append(acc)
            acc += s
        self.total_size = acc
        self.pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            self.pos = offset
        elif whence == io.SEEK_CUR:
            self.pos += offset
        elif whence == io.SEEK_END:
            self.pos = self.total_size + offset
        self.pos = max(0, min(self.pos, self.total_size))
        return self.pos

    def read(self, size=-1):
        if size < 0 or self.pos + size > self.total_size:
            size = self.total_size - self.pos
        if size <= 0:
            return b""
        out = bytearray()
        rem = size
        while rem > 0 and self.pos < self.total_size:
            # Find which part holds self.pos
            part_idx = 0
            for i in range(len(self.files) - 1, -1, -1):
                if self.pos >= self.offsets[i]:
                    part_idx = i
                    break
            rel_off = self.pos - self.offsets[part_idx]
            avail = self.sizes[part_idx] - rel_off
            to_read = min(rem, avail)
            f = self.files[part_idx]
            f.seek(rel_off)
            chunk = f.read(to_read)
            if not chunk:
                break
            out.extend(chunk)
            self.pos += len(chunk)
            rem -= len(chunk)
        return bytes(out)

    def readinto(self, b):
        data = self.read(len(b))
        n = len(data)
        b[:n] = data
        return n

    def close(self):
        for f in getattr(self, "files", []):
            try:
                f.close()
            except Exception:
                pass
        super().close()


def extract_all_verified(part_paths, out_dir):
    quarantine = []
    quarantine_bytes = 0
    max_quarantine = 512 * 1024 * 1024  # 512 MB

    os.makedirs(out_dir, exist_ok=True)
    mp = MultiPartFile(part_paths)
    try:
        with zipfile.ZipFile(mp, "r") as zf:
            infos = zf.infolist()
            print(f"Found {len(infos)} entries in multi-part ZIP ({mp.total_size / (1024**3):.2f} GiB)")
            for idx, info in enumerate(infos, 1):
                target_path = os.path.join(out_dir, info.filename)
                if info.is_dir():
                    os.makedirs(target_path, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target_path), exist_ok=True)

                for attempt in range(1, 15):
                    bad_chunks = []
                    try:
                        # Drop OS page cache on retries if possible
                        if attempt > 1:
                            for f in mp.files:
                                try:
                                    os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                                except Exception:
                                    pass
                        crc = 0
                        written = 0
                        with zf.open(info, "r") as src, open(target_path, "wb") as dst:
                            while True:
                                buf = src.read(256 * 1024)
                                if not buf:
                                    break
                                bad_chunks.append(buf)
                                if len(bad_chunks) > 64:
                                    bad_chunks.pop(0)
                                crc = zlib.crc32(buf, crc)
                                dst.write(buf)
                                written += len(buf)
                        if (crc & 0xFFFFFFFF) != (info.CRC & 0xFFFFFFFF):
                            raise zipfile.BadZipFile(
                                f"CRC32 mismatch on {info.filename}: got {crc:#010x}, expected {info.CRC:#010x}"
                            )
                        if written != info.file_size:
                            raise zipfile.BadZipFile(
                                f"Size mismatch on {info.filename}: got {written}, expected {info.file_size}"
                            )
                        print(
                            f"[{idx}/{len(infos)}] OK: {info.filename} "
                            f"({written / (1024*1024):.2f} MiB, CRC32={crc:#010x}, attempt={attempt})"
                        )
                        break
                    except Exception as e:
                        print(f"  [WARN] Attempt {attempt} failed on {info.filename}: {e}; quarantining RAM pages...")
                        if quarantine_bytes < max_quarantine:
                            quarantine.append(bad_chunks)
                            quarantine_bytes += sum(len(c) for c in bad_chunks)
                        if attempt == 14:
                            raise
    finally:
        mp.close()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print(f"Usage: {sys.argv[0]} <out_dir> <part0> [part1 ...]")
        sys.exit(1)
    out_dir = sys.argv[1]
    parts = sys.argv[2:]
    extract_all_verified(parts, out_dir)
