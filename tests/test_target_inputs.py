import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

spec=importlib.util.spec_from_file_location("target_inputs",Path(__file__).parents[1]/"scripts"/"target_inputs.py")
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class TestDataInputs(unittest.TestCase):
    def test_relocated_patterns(self):
        for name, align, pair in m.PATTERNS:
            for start in (128, 1012, 1920):
                blob=bytes(start)+pair+bytes(50)
                self.assertEqual(m.pattern_offset(blob,pair,align,[(64,len(blob))]),start)
    def test_ambiguous_and_outside_code(self):
        _, align, pair=m.PATTERNS[0]
        blob=b"\0"*32+pair+b"\0"*24+pair
        with self.assertRaises(ValueError):
            m.pattern_offset(blob,pair,align,[(0,len(blob))])
        with self.assertRaises(ValueError):
            m.pattern_offset(blob,pair,align,[(0,16)])
        self.assertEqual(m.pattern_offset(blob,pair,align,[(0,50)]),32)
    def test_boot_and_truncation(self):
        with tempfile.TemporaryDirectory() as tmp:
            pp=Path(tmp)
            kernel=bytes(range(128))
            for version,page in ((1,2048),(3,4096),(4,4096)):
                hdr=bytearray(page)
                hdr[:8]=b"ANDROID!"
                struct.pack_into("<I",hdr,8,len(kernel))
                struct.pack_into("<II",hdr,36,page,version)
                (pp/"boot.img").write_bytes(hdr+kernel)
                m.extract_boot_kernel(pp/"boot.img",pp/"kernel")
                self.assertEqual((pp/"kernel").read_bytes(),kernel)
                (pp/"boot.img").write_bytes(hdr+kernel[:127])
                with self.assertRaises(ValueError):
                    m.extract_boot_kernel(pp/"boot.img",pp/"kernel")
    def test_build_version(self):
        self.assertTrue(m.FAMILY.fullmatch("5.10.236-android12-9-build-other"))
        self.assertFalse(m.FAMILY.fullmatch("5.10.236-android13-9-build-other"))
        self.assertFalse(m.FAMILY.fullmatch("5.10.252-android12-9-build-other"))
        self.assertFalse(m.FAMILY.fullmatch("5.10.236-android120"))

if __name__=="__main__":
    unittest.main()
