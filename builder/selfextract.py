"""Emit exact shell-header + gzip bytes. Shared by host and Android builder."""
import hashlib
from pathlib import Path

def write(out, archive, script):
    digest = hashlib.file_digest(archive.open("rb"), "sha256").hexdigest()
    offset=1
    while True:
        header=("#!/system/bin/sh\n" + script.replace("@OFFSET@",str(offset)).replace("@SHA256@",digest)
                + "\n# Embedded archive starts after this line.\n").encode("ascii")
        if len(header)+1==offset:
            break
        offset=len(header)+1
    import shutil
    with out.open("wb") as dst, archive.open("rb") as src:
        dst.write(header)
        shutil.copyfileobj(src,dst,1<<20)
    out.chmod(0o700)
