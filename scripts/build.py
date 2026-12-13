#!/usr/bin/env python3
"""Fetch the pinned build inputs and build the kernel module against them."""
import argparse
import hashlib
import lzma
import os
import pathlib
import re
import shutil
import struct
import subprocess
import tarfile
import time
import urllib.error
import urllib.request


def sections(path):
    data = path.read_bytes()
    header = struct.unpack_from("<16sHHIQQQIHHHHHH", data)
    offset, size, count, string_index = header[6], header[11], header[12], header[13]
    records = [struct.unpack_from("<IIQQQQIIQQ", data, offset + i * size) for i in range(count)]
    strings = records[string_index]
    names = data[strings[4]:strings[4] + strings[5]]
    result = {}
    for record in records:
        name = names[record[0]:].split(b"\0", 1)[0].decode()
        result[name] = (record, data[record[4]:record[4] + record[5]])
    return result


def run(command, **kwargs):
    subprocess.run([str(value) for value in command], check=True, **kwargs)


DEFAULT_DEPS_URL = "https://github.com/bszapp/MadeInHeaven/releases/download/deps-v1"


def checked(path, size, digest):
    if not path.is_file() or path.stat().st_size != size:
        return False
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest() == digest


def download(url, path):
    part = path.with_name(path.name + ".part")
    error = None
    for attempt in range(5):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "MadeInHeaven-build"})
            with urllib.request.urlopen(request, timeout=60) as response, \
                    part.open("wb") as handle:
                shutil.copyfileobj(response, handle, 1 << 20)
            part.replace(path)
            return
        except (urllib.error.URLError, OSError) as failure:
            error = failure
            part.unlink(missing_ok=True)
            if attempt < 4:
                time.sleep(3)
    raise RuntimeError("Could not fetch %s: %s" % (url, error))


def unpack_xz(archive, path):
    with lzma.open(archive, "rb") as source, path.open("wb") as target:
        shutil.copyfileobj(source, target, 1 << 20)


def unpack_tar(archive, directory):
    with tarfile.open(archive) as handle:
        if hasattr(tarfile, "data_filter"):
            handle.extractall(directory, filter="fully_trusted")
        else:
            handle.extractall(directory)


def fetch_deps(args):
    source = pathlib.Path(__file__).resolve().parent.parent
    build = (args.build or source / "build").resolve()
    cache = build / "deps/cache"
    cache.mkdir(parents=True, exist_ok=True)
    proxy = os.environ.get("MADEINHEAVEN_DEPS_PROXY")
    if proxy:
        for name in ("http_proxy", "https_proxy", "all_proxy"):
            os.environ.setdefault(name, proxy)
            os.environ.setdefault(name.upper(), proxy)
    base = (args.url or os.environ.get("MADEINHEAVEN_DEPS_URL")
            or DEFAULT_DEPS_URL).rstrip("/")
    entries = []
    for line in (source / "deps.txt").read_text().splitlines():
        fields = line.split()
        if len(fields) == 3 and not fields[0].startswith("#"):
            entries.append((fields[0], int(fields[1]), fields[2]))
    for name, size, digest in entries:
        path = cache / name
        if checked(path, size, digest):
            continue
        path.unlink(missing_ok=True)
        print("Fetching " + name, flush=True)
        download(base + "/" + name, path)
        if not checked(path, size, digest):
            path.unlink(missing_ok=True)
            raise RuntimeError("Checksum mismatch for %s from %s" % (name, base))
    headers = build / "deps/headers"
    if not headers.exists():
        headers.mkdir(parents=True)
        unpack_tar(cache / "kernel-headers.tar.xz", headers)
    resource = build / "deps/clang-resource"
    if not resource.exists():
        resource.mkdir(parents=True)
        unpack_tar(cache / "clang-resource.tar.xz", resource)
    kallsyms = build / "deps/kallsyms.txt"
    if not kallsyms.exists():
        unpack_xz(cache / "kernel-kallsyms.txt.xz", kallsyms)
    shutil.copyfile(cache / "kernel-export-crcs.bin", build / "deps/kernel-export-crcs.bin")
    toolchain = build / "deps/toolchain"
    toolchain.mkdir(parents=True, exist_ok=True)
    for name in ("clang-12", "lld", "libc++.so.1", "libxml2.so.2.9.10"):
        target = toolchain / name
        if not target.is_file():
            unpack_xz(cache / (name + ".xz"), target)
        target.chmod(0o755)
    linker = toolchain / "ld.lld"
    if linker.is_symlink() and linker.readlink() == pathlib.Path("lld"):
        return
    linker.unlink(missing_ok=True)
    linker.symlink_to("lld")


def export_tables(path):
    symbols = {}
    for line in path.read_text().splitlines():
        fields = line.split()
        if len(fields) == 3:
            symbols[fields[2]] = int(fields[0], 16)
    offsets = {}
    first = symbols["__start___kcrctab"]
    end = symbols["__stop___kcrctab_gpl"]
    if not first or end <= first:
        raise RuntimeError("Unredacted kernel export addresses are required")
    for suffix in ("", "_gpl"):
        start = symbols["__start___ksymtab" + suffix]
        stop = symbols["__stop___ksymtab" + suffix]
        crc = symbols["__start___kcrctab" + suffix]
        crc_stop = symbols["__stop___kcrctab" + suffix]
        if (stop - start) % 12 or (stop - start) // 12 * 4 != crc_stop - crc:
            raise RuntimeError("Unexpected PREL32 symbol/CRC table layout")
        for name, address in symbols.items():
            if name.startswith("__ksymtab_") and start <= address < stop:
                if (address - start) % 12:
                    raise RuntimeError("Unaligned symbol table entry: " + name)
                offsets[name[len("__ksymtab_"):]] = crc - first + (address - start) // 12 * 4
    return symbols, first, end, offsets


def build_kernel(args):
    source = pathlib.Path(__file__).resolve().parent.parent
    build = (args.build or source / "build").resolve()
    deps = build / "deps"
    toolchain = deps / "toolchain"
    args.clang = args.clang or str(toolchain / "clang-12")
    args.linker = args.linker or str(toolchain / "ld.lld")
    args.headers = args.headers or deps / "headers"
    args.symbols = args.symbols or deps / "kallsyms.txt"
    args.crc_table = args.crc_table or deps / "kernel-export-crcs.bin"
    args.resource_dir = args.resource_dir or deps / "clang-resource"
    args.out = args.out or build / "kernel"
    loader_path = str(toolchain) + (os.pathsep + os.environ["LD_LIBRARY_PATH"]
                                    if os.environ.get("LD_LIBRARY_PATH") else "")
    os.environ["LD_LIBRARY_PATH"] = loader_path
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=True)
    module_output = output / "madeinheaven.ko"
    module_output.unlink(missing_ok=True)
    headers = args.headers.resolve()
    config = dict(re.findall(r"^#define (CONFIG_\w+) (\S+)",
                             (headers / "include/generated/autoconf.h").read_text(),
                             re.MULTILINE))
    required = ("CONFIG_ARM64_MODULE_PLTS", "CONFIG_CFI_CLANG",
                "CONFIG_LTO_CLANG_FULL", "CONFIG_SHADOW_CALL_STACK",
                "CONFIG_ARM64_BTI_KERNEL", "CONFIG_ARM64_PTR_AUTH")
    if any(config.get(name) != "1" for name in required):
        raise RuntimeError("This diagnostic builder requires the pearl kernel configuration")
    includes = [headers / item for item in (
        "arch/arm64/include", "arch/arm64/include/generated", "include",
        "arch/arm64/include/uapi", "arch/arm64/include/generated/uapi", "include/uapi",
        "include/generated/uapi")]
    flags = ["--target=aarch64-linux-gnu", "-nostdinc", "-D__KERNEL__", "-DMODULE",
             "-include", headers / "include/linux/kconfig.h",
             "-include", headers / "include/linux/compiler_types.h",
             '-DKBUILD_MODNAME="madeinheaven"', '-DKBUILD_MODFILE="madeinheaven"',
             '-DKBUILD_BASENAME="madeinheaven"', '-D__KBUILD_MODNAME=kmod_madeinheaven',
             "-O2", "-g", "-std=gnu89", "-fno-strict-aliasing", "-fno-common",
             "-fno-pic", "-fno-PIE", "-fshort-wchar", "-mno-outline-atomics",
             "-fno-delete-null-pointer-checks", "-fno-strict-overflow",
             "-fno-asynchronous-unwind-tables", "-fno-unwind-tables",
             "-fno-omit-frame-pointer", "-fno-optimize-sibling-calls",
             "-mgeneral-regs-only", "-mbranch-protection=pac-ret+leaf+bti",
             "-ffixed-x18", "-fsanitize=shadow-call-stack",
             "-Wno-address-of-packed-member", "-Wno-gnu-variable-sized-type-not-at-end",
             "-Wno-unused-value", "-Wno-pointer-sign",
             "-Werror=implicit-function-declaration", "-Werror=return-type"]
    flags += ["-fstack-protector-strong" if config.get("CONFIG_STACKPROTECTOR_STRONG") == "1"
              else "-fno-stack-protector"]
    if config.get("CONFIG_STACKPROTECTOR_PER_TASK") == "1":
        offsets = (headers / "include/generated/asm-offsets.h").read_text()
        canary = re.search(r"^#define TSK_STACK_CANARY (\d+)", offsets, re.MULTILINE)
        if not canary:
            raise RuntimeError("No per-task stack canary offset in kernel headers")
        flags += ["-mstack-protector-guard=sysreg", "-mstack-protector-guard-reg=sp_el0",
                  "-mstack-protector-guard-offset=" + canary.group(1)]
    flags += ["-isystem", args.resource_dir or "/usr/lib/llvm-16/lib/clang/16/include"]
    for include in includes:
        flags += ["-I", include]
    for directory in ("src/kernel", "src/ui", "src/audio"):
        flags += ["-I", source / directory]
    if args.observe_clocks:
        if config.get("CONFIG_KPROBES") != "1":
            raise RuntimeError("Clock observation requires CONFIG_KPROBES")
        flags += ["-DMADEINHEAVEN_OBSERVE_CLOCKS=1"]
    if args.vdso_shadow:
        if config.get("CONFIG_KRETPROBES") != "1":
            raise RuntimeError("vDSO shadow mode requires CONFIG_KRETPROBES")
        flags += ["-DMADEINHEAVEN_VDSO_SHADOW=1"]
    if args.capture_crcs:
        if config.get("CONFIG_MODULE_REL_CRCS") == "1":
            raise RuntimeError("CRC capture requires absolute CRC entries")
        addresses, first, end, crc_offsets = export_tables(args.symbols)
        capture_header = output / "crc-capture.h"
        known = {"ktime_get": 0xb43f9365, "printk": 0xc5850110,
                 "misc_register": 0x6331d19e, "misc_deregister": 0xdcef2da4}
        checks = ["    if (*(const volatile unsigned int *)0x%xUL != 0x%xU) return -ELIBBAD;" %
                  (first + crc_offsets[name], value) for name, value in known.items()]
        capture_header.write_text('''#define MADEINHEAVEN_CAPTURE_CRCS 1
#define CM_CRC_START 0x%xUL
#define CM_CRC_SIZE %dUL
#define CM_KTIME_ADDR 0x%xUL
#define CM_KTIME_CFI_ADDR 0x%xUL
#define CM_VALIDATE_CRC_VALUES() do { \\
''' % (first, end - first, addresses["ktime_get"], addresses["ktime_get.cfi_jt"]) +
                                  " \\\n".join(checks) + " \\\n} while (0)\n", encoding="ascii")
        flags += ["-include", capture_header]
    cfi_flags = ["-flto", "-fsanitize=cfi", "-fvisibility=hidden", "-fno-sanitize-blacklist",
                 "-fsanitize-cfi-cross-dso", "-fno-sanitize-cfi-canonical-jump-tables"]
    if config.get("CONFIG_UBSAN_TRAP") != "1":
        cfi_flags += ["-ftrap-function=__ubsan_handle_cfi_check_fail_abort"]
    run([args.clang, *flags, *cfi_flags, "-c", source / "src/kernel/madeinheaven.c",
         "-o", output / "madeinheaven.bc"])
    module_source = output / "madeinheaven.mod.c"
    module_source.write_text('''#define INCLUDE_VERMAGIC
#include <linux/module.h>
#include <linux/vermagic.h>
#include <linux/build-salt.h>
BUILD_SALT;
MODULE_INFO(vermagic, VERMAGIC_STRING);
MODULE_INFO(name, "madeinheaven");
MODULE_INFO(depends, "");
extern int init_module(void);
extern void cleanup_module(void);
__visible __used struct module __this_module
__section(".gnu.linkonce.this_module") = {
    .name = "madeinheaven",
    .init = init_module,
    .exit = cleanup_module,
    .arch = MODULE_ARCH_INIT,
};
''', encoding="ascii")
    # Kbuild excludes CFI from the generated module descriptor.
    run([args.clang, *flags, "-c", module_source, "-o", output / "madeinheaven.mod.o"])
    run([args.linker, "-r", "--lto-O2", output / "madeinheaven.bc",
         "-o", output / "madeinheaven.unversioned.o"])
    symbols = set()
    for line in args.symbols.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 3:
            symbols.add(fields[2])
    undefined = {"module_layout"}
    defined = set()
    for object_name in ("madeinheaven.unversioned.o", "madeinheaven.mod.o"):
        sec = sections(output / object_name)
        string_data = sec[".strtab"][1]
        for record in struct.iter_unpack("<IBBHQQ", sec[".symtab"][1]):
            if not record[0]:
                continue
            name = string_data[record[0]:].split(b"\0", 1)[0].decode()
            if record[3] == 0:
                undefined.add(name)
            elif record[1] >> 4 in (1, 2):
                defined.add(name)
    undefined -= defined
    version_records = []
    if not args.crc_table:
        raise RuntimeError("--crc-table is required to version module imports")
    _, first, end, crc_offsets = export_tables(args.symbols)
    crc_data = args.crc_table.read_bytes()
    if len(crc_data) != end - first:
        raise RuntimeError("Captured CRC table size does not match symbol map")
    export_crcs = {}
    for name, offset in crc_offsets.items():
        export_crcs[name] = struct.unpack_from("<I", crc_data, offset)[0]
    print("Loaded live export CRCs:", len(export_crcs))
    missing = sorted(undefined - export_crcs.keys())
    if missing:
        raise RuntimeError("Imports missing from the CRC table; no module produced: "
                           + ", ".join(missing))
    for name in sorted(undefined):
        if "__ksymtab_" + name not in symbols:
            raise RuntimeError("Symbol is not exported by the captured kernel: " + name)
        crc = export_crcs[name]
        version_records.append('{ 0x%x, "%s" },' % (crc & 0xffffffff, name))
    version_source = output / "versions.c"
    version_source.write_text('''struct version { unsigned long crc; char name[56]; };
const struct version versions[] __attribute__((section("__versions"), used)) = {
''' + "\n".join(version_records) + "\n};\n", encoding="ascii")
    run([args.clang, "--target=aarch64-linux-gnu", "-c", version_source,
         "-o", output / "versions.o"])
    linker_script = output / "module.lds"
    run([args.clang, *flags, "-D__ASSEMBLY__", "-E", "-P", "-x", "assembler-with-cpp",
         source / "src/kernel/module.lds.S", "-o", linker_script])
    run([args.linker, "-r", "--build-id=sha1", "-T", linker_script,
         output / "madeinheaven.unversioned.o", output / "madeinheaven.mod.o",
         output / "versions.o", "-o", module_output])
    module_sections = sections(module_output)
    for name in (".note.Linux", ".note.gnu.build-id"):
        record = module_sections.get(name, (None, b""))[0]
        if record is None or record[1] != 7 or not record[2] & 2 or not record[5]:
            module_output.unlink()
            raise RuntimeError("Missing allocated SHT_NOTE section: " + name)
    print("Allocated module notes: .note.Linux, .note.gnu.build-id")
    print("Versioned imports:", ", ".join(sorted(undefined)))
    print("Diagnostic build only; this does not establish load safety.")
    print(module_output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    deps = commands.add_parser("deps", help="fetch and expand the pinned build inputs")
    deps.add_argument("--build", type=pathlib.Path)
    deps.add_argument("--url", help="base URL holding the pinned input files")
    kernel = commands.add_parser("kernel", help="build the kernel module")
    kernel.add_argument("--build", type=pathlib.Path)
    kernel.add_argument("--clang")
    kernel.add_argument("--linker")
    kernel.add_argument("--headers", type=pathlib.Path)
    kernel.add_argument("--symbols", type=pathlib.Path)
    kernel.add_argument("--out", type=pathlib.Path)
    kernel.add_argument("--crc-table", type=pathlib.Path)
    kernel.add_argument("--resource-dir", type=pathlib.Path,
                        help="clang builtin include directory (stddef.h, stdarg.h, ...)")
    mode = kernel.add_mutually_exclusive_group()
    mode.add_argument("--capture-crcs", action="store_true")
    mode.add_argument("--observe-clocks", action="store_true")
    mode.add_argument("--vdso-shadow", action="store_true")
    args = parser.parse_args()
    if args.command == "deps":
        fetch_deps(args)
    else:
        build_kernel(args)


if __name__ == "__main__":
    main()
