#!/usr/bin/env python3
"""Inspect ARM64 AEE ELF core registers and saved frame-pointer chains."""
import argparse
import bisect
from pathlib import Path
import struct


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("core", type=Path)
    parser.add_argument("symbols", type=Path)
    args = parser.parse_args()
    data = args.core.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", data, 18)[0] != 183:
        raise ValueError("expected little-endian ELF64 AArch64 core")
    phoff = struct.unpack_from("<Q", data, 32)[0]
    phsize, phnum = struct.unpack_from("<HH", data, 54)
    loads, notes = [], []
    for i in range(phnum):
        kind, flags, offset, virtual, physical, size, memsize, align = struct.unpack_from(
            "<IIQQQQQQ", data, phoff + i * phsize)
        if offset + size > len(data):
            raise ValueError("truncated program segment")
        if kind == 1 and size:
            loads.append((virtual, size, offset))
        if kind == 4:
            pos = offset
            while pos + 12 <= offset + size:
                namesize, descsize, note_type = struct.unpack_from("<III", data, pos)
                if not namesize and not descsize:
                    break
                pos += 12
                name = data[pos:pos + namesize].rstrip(b"\0").decode("ascii", "replace")
                pos += (namesize + 3) & ~3
                desc = data[pos:pos + descsize]
                pos += (descsize + 3) & ~3
                if pos > offset + size:
                    raise ValueError("truncated ELF note")
                notes.append((name, note_type, desc))

    def memory(address, length):
        for base, size, offset in loads:
            if base <= address and address + length <= base + size:
                start = offset + address - base
                return data[start:start + length]
        return None

    symbols = []
    for line in args.symbols.read_text(encoding="ascii").splitlines():
        fields = line.split()
        if len(fields) >= 3 and "[" not in line:
            symbols.append((int(fields[0], 16), fields[2]))
    symbols.sort()
    banner = next(address for address, name in symbols if name == "linux_banner")
    banner_note = next(desc for name, kind, desc in notes if name == "_VERSION_BR")
    banner_actual = struct.unpack_from("<Q", banner_note)[0]
    delta = banner_actual - banner
    addresses = [address for address, name in symbols]

    def symbol(address):
        adjusted = address - delta
        index = bisect.bisect_right(addresses, adjusted) - 1
        if index < 0:
            return "outside kernel image"
        base, name = symbols[index]
        offset = adjusted - base
        return f"{name}+0x{offset:x}" if offset < 0x100000 else "outside kernel image"

    print(f"KASLR_DELTA={delta:#x} BANNER={banner_actual:016x}")
    saved_banner = memory(banner_actual, 128)
    print(f"SAVED_BANNER={saved_banner!r}")
    for name, kind, desc in notes:
        if kind != 1 or len(desc) != 392 or not name.startswith("core"):
            if kind == 0xfff and len(desc) == 32:
                print(f"NOTE {name} " + " ".join(f"{x:016x}" for x in struct.unpack("<4Q", desc)))
            continue
        regs = struct.unpack_from("<34Q", desc, 112)
        print(f"\nCPU {name} pid={struct.unpack_from('<i', desc, 32)[0]}")
        for i, value in enumerate(regs):
            label = f"x{i:02}" if i < 31 else ("sp", "pc", "pstate")[i - 31]
            print(f"{label:6} {value:016x} {symbol(value) if value >> 56 == 255 else ''}")
        frame = regs[29]
        visited = set()
        for depth in range(40):
            if frame in visited or frame & 15:
                break
            visited.add(frame)
            raw = memory(frame, 16)
            if raw is None:
                break
            previous, link = struct.unpack("<QQ", raw)
            print(f"FRAME {depth:02} {frame:016x} LR={link:016x} {symbol(link)}")
            if previous <= frame or previous - frame > 0x10000:
                break
            frame = previous


if __name__ == "__main__":
    main()
