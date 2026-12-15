import io
import lzma
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"builder"))
from device_build import prepare_compiler

class PackedToolchainTests(unittest.TestCase):
    def test_expand_local_without_downloads(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            llvm=root/"llvm"
            llvm.mkdir()
            scratch=root/"scratch"
            scratch.mkdir()
            names=("clang-12","lld","libc++.so.1","libxml2.so.2.9.10")
            for name in names:
                (llvm/(name+".xz")).write_bytes(lzma.compress(name.encode()*100))
            with tarfile.open(llvm/"resource.tar.xz","w:xz") as tf:
                value=b"test include"
                info=tarfile.TarInfo("stddef.h")
                info.size=len(value)
                tf.addfile(info,io.BytesIO(value))
            tools=prepare_compiler(root,scratch)
            for name in names:
                self.assertEqual((tools/name).read_bytes(),name.encode()*100)
            self.assertEqual((tools/"ld.lld").resolve(),tools/"lld")
            self.assertEqual((tools/"resource/stddef.h").read_bytes(),value)

if __name__=="__main__":
    unittest.main()
