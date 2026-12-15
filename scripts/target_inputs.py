"""Resolve build data from the current Android boot image or a matching vmlinux."""
import argparse
import ctypes
import zlib
import json
import mmap
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tarfile

MiB = 1 << 20
PARTS = (Path("/dev/block/by-name"), Path("/dev/block/bootdevice/by-name"))
FAMILY = re.compile(r"5\.10\.236-android12(?:[-+._][a-zA-Z0-9+._-]*)?\Z")
# Instruction pairs of the known upstream vDSO gateways, not search offsets.
PATTERNS = (
    ("NATIVE", 4, struct.pack("<II", 0xf27b053f, 0x54000300)),
    ("COMPAT_TIME", 2, struct.pack("<IH", 0x0f60f013, 0xd01d)),
    ("COMPAT_TIME64", 2, struct.pack("<IH", 0x0f60f010, 0xd024)),
)

def extract_boot_kernel(src, dst):
    with open(src, "rb") as handle:
        head = handle.read(4096)
        if len(head) < 44 or head[:8] != b"ANDROID!":
            raise ValueError("not an Android boot image")
        size = struct.unpack_from("<I", head, 8)[0]
        version = struct.unpack_from("<I", head, 40)[0]
        if version > 4:
            raise ValueError(f"unsupported boot header v{version}")
        page = 4096 if version >= 3 else struct.unpack_from("<I", head, 36)[0]
        if page not in (2048, 4096, 8192, 16384, 32768, 65536) or not 64 <= size <= 128 * MiB:
            raise ValueError("unexpected boot kernel size/alignment")
        handle.seek(page)
        with open(dst, "wb") as out:
            while size:
                data = handle.read(min(size, MiB))
                if not data:
                    raise ValueError("truncated boot kernel")
                out.write(data)
                size -= len(data)

def pattern_offset(data, sequence, align, exec_ranges):
    found = []
    for start, stop in exec_ranges:
        match = data.find(sequence, start, stop)
        while match >= 0:
            if match % align == 0:
                found.append(match)
            match = data.find(sequence, match + 1, stop)
    if len(set(found)) != 1:
        raise ValueError(f"vDSO instruction pair matches {len(set(found))} sites, expected one")
    return found[0]

def executable_ranges(data, machine):
    if data[:4] != b"\x7fELF" or data[5] != 1 or struct.unpack_from("<H", data, 18)[0] != machine:
        raise ValueError("wrong vDSO architecture")
    if data[4] == 2:
        phoff, phsize, phnum = struct.unpack_from("<Q", data, 32)[0], *struct.unpack_from("<HH", data, 54)
        fmt = "<IIQQQQQQ"
    elif data[4] == 1:
        phoff, phsize, phnum = struct.unpack_from("<I", data, 28)[0], *struct.unpack_from("<HH", data, 42)
        fmt = "<IIIIIIII"
    else:
        raise ValueError("wrong ELF class")
    if phsize != struct.calcsize(fmt) or not 1 <= phnum <= 32 or phoff + phsize * phnum > len(data):
        raise ValueError("invalid ELF program headers")
    result = []
    for i in range(phnum):
        p = struct.unpack_from(fmt, data, phoff + i * phsize)
        flags, off, size = (p[1], p[2], p[5]) if data[4] == 2 else (p[6], p[1], p[4])
        if p[0] == 1 and flags & 1:
            if off + size > len(data):
                raise ValueError("truncated vDSO executable range")
            result.append((off, off + size))
    return result

def get_segments(elf):
    for seg in elf.iter_segments():
        if seg["p_type"] == "PT_LOAD" and seg["p_filesz"]:
            yield int(seg["p_vaddr"]), int(seg["p_offset"]), int(seg["p_filesz"])

def va_read(handle, segments, address, size):
    if not 0 < size <= 128 * MiB:
        raise ValueError("bad virtual read size")
    for base, off, length in segments:
        if base <= address and address + size <= base + length:
            handle.seek(off + address - base)
            data = handle.read(size)
            if len(data) != size:
                raise ValueError("truncated ELF segment")
            return data
    raise ValueError("required data absent from ELF load segments")

def symbols_from_elf(elf):
    table = elf.get_section_by_name(".symtab")
    if table is None:
        raise ValueError("no kernel symbol table; vmlinux-to-elf or unstripped vmlinux required")
    strings = elf.get_section(table["sh_link"]).data()
    raw = table.data()
    symbols = {}
    for idx, info, other, section, address, size in struct.iter_unpack("<IBBHQQ", raw):
        if not idx or not address or not section or not strings.startswith(
            (b"__ksymtab_", b"__start___", b"__stop___", b"vdso_", b"vdso32_"), idx
        ):
            continue
        end = strings.find(b"\0", idx)
        if end < 0:
            raise ValueError("malformed ELF symbol string")
        name = strings[idx:end].decode("ascii")
        if name in symbols and symbols[name] != address:
            symbols[name] = None
        else:
            symbols[name] = address
    return {name: address for name, address in symbols.items() if address is not None}


def get_crc_map(symbols, handle, segments):
    result = {}
    for group in ("", "_gpl"):
        table = symbols["__start___ksymtab" + group]
        end = symbols["__stop___ksymtab" + group]
        crc = symbols["__start___kcrctab" + group]
        cend = symbols["__stop___kcrctab" + group]
        if end <= table or (end - table) % 12 or (end - table) // 3 != cend - crc:
            raise ValueError("kernel export encoding is not the supported 12-byte PREL32/4-byte CRC layout")
        raw = va_read(handle, segments, crc, cend-crc)
        syms = va_read(handle, segments, table, end-table)
        named = {v: k.removeprefix("__ksymtab_") for k,v in symbols.items() if k.startswith("__ksymtab_")}
        for i, (value,) in enumerate(struct.iter_unpack("<I", raw)):
            entry_addr = table + 12 * i
            name = named.get(entry_addr)
            if name is None:
                # struct kernel_symbol.name_offset is relative to the field, not the entry.
                addr = entry_addr + 4 + struct.unpack_from("<i", syms, 12 * i + 4)[0]
                name = va_read(handle, segments, addr, 128).split(b"\0", 1)[0].decode("ascii")
            if not re.fullmatch(r"[A-Za-z0-9_.$]+", name):
                raise ValueError("malformed kernel export name")
            if name in result and result[name] != value:
                raise ValueError(f"conflicting CRC for {name}")
            result[name] = value
    if len(result) < 500 or "module_layout" not in result:
        raise ValueError("incomplete kernel export data")
    return result

def live_vdso_check(offset):
    """Check our process mapping only, never /dev/mem or arbitrary kernel memory."""
    for line in Path("/proc/self/maps").read_text().splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[-1] != "[vdso]" or not fields[1].startswith("r"):
            continue
        first, last = (int(x, 16) for x in fields[0].split("-"))
        length = last-first
        if not 64 <= length <= 16*MiB:
            raise ValueError("unexpected size for the running process vDSO")
        data = ctypes.string_at(first, length)
        ranges = executable_ranges(data, 183)
        current = pattern_offset(data, PATTERNS[0][2], PATTERNS[0][1], ranges)
        if current != offset:
            raise ValueError("the running native vDSO does not match this boot image")
        return current
    return None

def validate_release(image, release):
    with image.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        if mm.find(b"Linux version "+release.encode("ascii")+b" ") < 0:
            raise ValueError("boot/ELF kernel release does not match the selected target")

def resolve(image, release, page_size, work, relative_crcs=False, *, require_vdso=True):
    from elftools.elf.elffile import ELFFile
    validate_release(image, release)
    with image.open("rb") as f:
        elf = ELFFile(f)
        if elf.elfclass != 64 or not elf.little_endian or elf["e_machine"] != "EM_AARCH64":
            raise ValueError("expected little-endian AArch64 vmlinux")
        symbols = symbols_from_elf(elf)
        segments = list(get_segments(elf))
        if relative_crcs:
            raise ValueError("target has CONFIG_MODULE_REL_CRCS; this backend is not implemented")
        crcs = get_crc_map(symbols, f, segments)
        offsets = {}
        if require_vdso:
            def vdso(base):
                start, stop = symbols[base+"_start"], symbols[base+"_end"]
                return va_read(f, segments, start, stop-start)
            native, compat = vdso("vdso"), vdso("vdso32")
            if page_size not in (4096, 16384, 65536) or any(
                not 0 < len(blob) <= MiB or len(blob) % page_size for blob in (native, compat)
            ):
                raise ValueError("vDSO regions are not reasonably-sized, page-aligned blobs")
            ranges = [executable_ranges(native, 183), executable_ranges(compat, 40)]
            for i, (name, align, pair) in enumerate(PATTERNS):
                offsets[name] = pattern_offset(native if i==0 else compat, pair, align, ranges[0 if i==0 else 1])

    (work/"target.symvers").write_text("".join(f"0x{c:08x}\t{n}\tvmlinux\tEXPORT_SYMBOL\t\n" for n,c in sorted(crcs.items())))
    gate = work/"vdso_gate_profile.h"
    if require_vdso:
        gate.write_text("".join(f"#define MIH_GATE_{k}_OFFSET 0x{v:x}\n" for k,v in offsets.items()) +
            f"#define MIH_GATE_NATIVE_IMAGE_SIZE {len(native)}\n"
            f"#define MIH_GATE_COMPAT_IMAGE_SIZE {len(compat)}\n")
    else:
        gate.unlink(missing_ok=True)
    return {"release": release, "exports": len(crcs), "vdso_offsets": offsets}

def unpack_headers(archive, output):
    if not hasattr(tarfile,"data_filter"):
        raise ValueError("Python with tarfile.data_filter (Python 3.12+) required")
    with tarfile.open(archive, "r:*") as tar:
        tar.extractall(output, filter="data")
    nested = output/"kernel-headers"
    if nested.is_dir() and not (output/"include").exists():
        for entry in nested.iterdir():
            entry.rename(output/entry.name)
        nested.rmdir()

def active_boot():
    suffix = subprocess.check_output(["/system/bin/getprop","ro.boot.slot_suffix"], text=True).strip()
    if not suffix:
        slot = subprocess.check_output(["/system/bin/getprop","ro.boot.slot"], text=True).strip()
        suffix = "_"+slot if slot in ("a","b") else ""
    if suffix not in ("","_a","_b"):
        raise ValueError("unrecognized Android boot slot")
    for folder in PARTS:
        path = folder / ("boot"+suffix)
        if path.exists():
            return path
    raise ValueError("active boot partition not visible; pass MIH_BOOT_IMAGE=/path/to/boot.img")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--headers", type=Path)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--boot", type=Path)
    g.add_argument("--vmlinux", type=Path)
    p.add_argument("--offline-release")
    p.add_argument("--page-size", type=int)
    p.add_argument("--metadata-only", action="store_true")
    p.add_argument("--exports-only", action="store_true", help="skip vDSO for a diagnostic module")
    a = p.parse_args()
    work = a.work
    work.mkdir(parents=True, exist_ok=True)
    release = a.offline_release or os.uname().release
    if not FAMILY.fullmatch(release):
        raise ValueError(f"expected 5.10.236-android12, found {release}")
    if not a.offline_release and os.uname().machine != "aarch64":
        raise ValueError("run the Android build on ARM64 Android")
    page_size = a.page_size or os.sysconf("SC_PAGE_SIZE")
    headers = work/"headers"
    if not a.metadata_only:
        kheaders = a.headers or Path("/sys/kernel/kheaders.tar.xz")
        headers.mkdir(exist_ok=True)
        unpack_headers(kheaders, headers)
        release_header = (headers/"include/generated/utsrelease.h").read_text()
        if f'UTS_RELEASE "{release}"' not in release_header:
            raise ValueError("kernel headers belong to a different kernel release")
    kh = headers/"include/generated/autoconf.h"
    config = kh.read_text() if kh.is_file() else ""
    image = a.vmlinux
    if not image:
        boot = a.boot or active_boot()
        unpacked = work/"Image"
        extract_boot_kernel(boot, unpacked)
        from vmlinux_to_elf.core.elf_symbolizer import ElfSymbolizer
        from vmlinux_to_elf.core.vmlinuz_decompressor import obtain_raw_kernel_from_file
        image = work/"vmlinux.elf"
        data = unpacked.read_bytes()
        if data[:2] == b"\x1f\x8b":
            decoder = zlib.decompressobj(31)
            raw = decoder.decompress(data, 128*MiB+1)
            if len(raw) > 128*MiB or not decoder.eof:
                raise ValueError("truncated gzip kernel or decompressed size exceeds limit")
            data = raw
        elif data[:4] in (b"\x02\x21\x4c\x18", b"\x04\x22\x4d\x18") and os.environ.get("MIH_EMBEDDED_LZ4"):
            decoded = work/"Image.raw"
            subprocess.run([os.environ["MIH_EMBEDDED_LZ4"], "-d", "-f",
                            str(unpacked), str(decoded)], check=True)
            if decoded.stat().st_size > 128*MiB:
                raise ValueError("decompressed kernel exceeds size bound")
            data = decoded.read_bytes()
        elif data[56:60] != b"ARM\x64":
            data = obtain_raw_kernel_from_file(data)
        ElfSymbolizer(data, str(image), elf_machine=183, bit_size=64)
    report = resolve(image, release, page_size, work,
                     "#define CONFIG_MODULE_REL_CRCS 1" in config, require_vdso=not a.exports_only)
    if not a.offline_release and not a.exports_only:
        report["live_native_vdso_offset"] = live_vdso_check(report["vdso_offsets"]["NATIVE"])
    (work/"target.json").write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(report, indent=2))

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, ImportError, struct.error) as e:
        sys.exit(f"cannot derive target build data: {e}")
