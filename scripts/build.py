#!/usr/bin/env python3
"""Compile the target-specific module using only inputs collected for that kernel."""
import argparse
import pathlib
import re
import struct
import subprocess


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


def build_kernel(args):
    source = pathlib.Path(__file__).resolve().parent.parent
    output = args.build.resolve() / "kernel"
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
        raise RuntimeError("This time backend requires the listed ARM64 CFI/LTO/PAC kernel features")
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
    flags += ["-isystem", args.resource_dir]
    for include in includes:
        flags += ["-I", include]
    for directory in ("src/kernel", "src/ui", "src/audio"):
        flags += ["-I", source / directory]
    mode = args.mode
    if mode == "vdso":
        if config.get("CONFIG_KRETPROBES") != "1":
            raise RuntimeError("vDSO shadow mode requires CONFIG_KRETPROBES")
        if args.gate_profile is None:
            raise ValueError("vDSO mode requires --gate-profile")
        flags += ["-include", args.gate_profile]
        backend = "madeinheaven.c"
    else:
        backend = "diagnostic.c"
        if mode == "observe-clocks":
            if config.get("CONFIG_KPROBES") != "1":
                raise RuntimeError("Clock observation requires CONFIG_KPROBES")
            flags += ["-DMADEINHEAVEN_OBSERVE_CLOCKS=1"]
    cfi_flags = ["-flto", "-fsanitize=cfi", "-fvisibility=hidden", "-fno-sanitize-blacklist",
                 "-fsanitize-cfi-cross-dso", "-fno-sanitize-cfi-canonical-jump-tables"]
    if config.get("CONFIG_UBSAN_TRAP") != "1":
        cfi_flags += ["-ftrap-function=__ubsan_handle_cfi_check_fail_abort"]
    run([args.clang, *flags, *cfi_flags, "-c", source / "src/kernel" / backend,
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
    export_crcs = {}
    for line in args.symvers.read_text().splitlines():
        fields = line.split()
        if len(fields) < 4 or fields[2] != "vmlinux":
            continue
        crc, name = int(fields[0], 16), fields[1]
        if name in export_crcs and export_crcs[name] != crc:
            raise RuntimeError("Conflicting export CRCs: " + name)
        export_crcs[name] = crc
    print("Loaded target export CRCs:", len(export_crcs))
    missing = sorted(undefined - export_crcs.keys())
    if missing:
        raise RuntimeError("Imports missing from target kernel; no module produced: "
                           + ", ".join(missing))
    for name in sorted(undefined):
        version_records.append('{ 0x%x, "%s" },' % (export_crcs[name] & 0xffffffff, name))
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
    kernel = commands.add_parser("kernel", help="build from the current kernel's collected inputs")
    for arg in ("build","headers","symvers","resource-dir"):
        kernel.add_argument("--"+arg, type=pathlib.Path, required=True)
    for arg in ("clang","linker"):
        kernel.add_argument("--"+arg, required=True)
    kernel.add_argument("--gate-profile", type=pathlib.Path)
    mode = kernel.add_mutually_exclusive_group()
    mode.add_argument("--diagnostic", dest="mode", action="store_const", const="diagnostic")
    mode.add_argument("--observe-clocks", dest="mode", action="store_const", const="observe-clocks")
    kernel.set_defaults(mode="vdso")
    build_kernel(parser.parse_args())


if __name__ == "__main__":
    main()
