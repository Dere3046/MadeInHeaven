#!/usr/bin/env python3
"""Read this device's AEE envelope, validating every extracted payload CRC."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import struct
import zipfile
import zlib


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dump", type=Path)
    parser.add_argument("libaed", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--entry", type=int, action="append", default=[])
    args = parser.parse_args()
    raw = args.dump.read_bytes()
    library = args.libaed.read_bytes()
    # Offsets and transforms checked in this device's two AEE ELF binaries.
    if hashlib.sha256(library).hexdigest() != (
        "860dc43711ca936d6a0025b561cbee9060a703a8d42ce08a2d72d9ebd0bd036d"
    ):
        raise ValueError("unrecognized libaedv.so; verify its implementation first")
    key = bytes.fromhex("baa72a51616f151738da4d5436353733")
    if len(raw) < 4352:
        raise ValueError("truncated AEE envelope")
    data = bytearray(raw)
    for start, size in ((0, 256), (len(data) - 4096, 4096)):
        for i in range(size):
            data[start + i] ^= key[i % len(key)]
    password = bytes((x + y) & 255 for x, y in zip(
        library[0x187fc:0x18804], library[0x6578:0x6580]))
    args.output.mkdir(parents=True, exist_ok=True)
    records = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if any(i < 0 or i >= len(entries) for i in args.entry):
            raise ValueError("entry index out of bounds")
        for index, info in enumerate(entries):
            record = dict(index=index, encoded_name=info.filename,
                          size=info.file_size, crc32=f"{info.CRC:08x}")
            if index in args.entry:
                offset = info.header_offset
                if data[offset:offset + 4] != b"PK\x03\x04":
                    raise ValueError("invalid local ZIP signature")
                name_len, extra_len = struct.unpack_from("<HH", data, offset + 26)
                begin = offset + 30 + name_len + extra_len
                end = begin + info.compress_size
                if end > len(data) or info.compress_type != zipfile.ZIP_DEFLATED:
                    raise ValueError("unsupported/truncated ZIP member")
                # AEE supplies zero CRC to minizip when writing the encryption
                # header, then fills the real CRC later. Check the actual full
                # payload instead of ZipExtFile's stale header check byte.
                encrypted = bytes(data[begin:end])
                decrypted = zipfile._ZipDecrypter(password)(encrypted)
                payload = zlib.decompress(decrypted[12:], -15)
                if len(payload) != info.file_size or zlib.crc32(payload) != info.CRC:
                    raise ValueError(f"length/CRC mismatch at entry {index}")
                target = args.output / f"entry-{index:02d}.bin"
                target.write_bytes(payload)
                record.update(file=target.name, sha256=hashlib.sha256(payload).hexdigest())
            records.append(record)
    manifest = dict(dump_sha256=hashlib.sha256(raw).hexdigest(), entries=records)
    (args.output / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=True) + "\n", encoding="ascii")
    for item in records:
        print(f"{item['index']:02d} {item['size']:9d} {item['encoded_name']} "
              f"{'CRC_OK' if 'file' in item else ''}")


if __name__ == "__main__":
    main()
