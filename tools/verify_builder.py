"""Verify an emitted builder without running it on the host or loading a module."""
import argparse
import hashlib
import io
import lzma
from pathlib import Path
import re
import struct
import tarfile

def open_capsule(path):
    with path.open("rb") as f:
        header=f.read(8192)
        pointer=int(re.search(rb"tail -c \+([0-9]+)",header).group(1))
        digest=re.search(rb'\[ "\$\{got%% \*\}" = "([a-f0-9]{64})"',header).group(1)
        f.seek(pointer-1)
        assert hashlib.file_digest(f,"sha256").hexdigest().encode()==digest, "invalid capsule hash"
        f.seek(pointer-1)
        return tarfile.open(fileobj=io.BytesIO(f.read()),mode="r:gz")

def arch(data):
    assert data[:6]==b"\x7fELF\x02\x01"
    return struct.unpack_from("<H",data,18)[0]

def interp(data):
    phoff=struct.unpack_from("<Q",data,32)[0]
    sz,n=struct.unpack_from("<HH",data,54)
    for i in range(n):
        p=struct.unpack_from("<IIQQQQQQ",data,phoff+sz*i)
        if p[0]==3:
            return data[p[2]:p[2]+p[5]].rstrip(b"\0")
    return None

def main():
    p=argparse.ArgumentParser()
    p.add_argument("artifact",type=Path)
    p.add_argument("--extract",type=Path)
    a=p.parse_args()
    with open_capsule(a.artifact) as tf:
        names=tf.getnames()
        for name in ("bin/mih-python","bin/lz4","bin/loader-template","bin/qemu-x86_64"):
            data=tf.extractfile(name).read()
            assert arch(data)==183
            assert interp(data)==(None if name.endswith("qemu-x86_64") else b"/system/bin/linker64")
        with lzma.LZMAFile(tf.extractfile("llvm/clang-12.xz")) as clang_xz:
            clang=clang_xz.read(128)
        assert arch(clang)==62
        assert not any(n.endswith(".ko") or "/termux/" in n or "/elf_tests/" in n for n in names)
        assert all(n in names for n in (
            "builder/device_build.py","scripts/target_inputs.py","python/lib/libpython3.14.so",
            "llvm/resource.tar.xz","x86-runtime/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"))
        if a.extract:
            tf.extractall(a.extract,filter="data")
        print(f"{len(names)} members; archive and native executable headers verified")
if __name__=="__main__":
    main()
