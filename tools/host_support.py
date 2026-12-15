"""Host-only parsers and compiler selection; uses the standard library."""
import gzip
import io
import lzma
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile

def existing_paths(values):
    seen=set()
    for value in values:
        if value:
            path=Path(value).expanduser().resolve()
            if path not in seen and path.is_dir():
                seen.add(path)
                yield path


def discover_tools():
    """Find installed SDK, host NDK r27c and JDK 17 without installing tools."""
    home=Path.home()
    sdk_candidates=[os.environ.get(name) for name in ("ANDROID_HOME","ANDROID_SDK_ROOT")]
    sdk_candidates += [home/"Android/Sdk",home/"Android/sdk",home/"Library/Android/sdk"]
    if os.environ.get("LOCALAPPDATA"):
        sdk_candidates.append(Path(os.environ["LOCALAPPDATA"])/"Android/Sdk")
    for name in ("adb","adb.exe","sdkmanager","sdkmanager.bat"):
        executable=shutil.which(name)
        if executable:
            sdk_candidates.extend(Path(executable).resolve().parents)
    sdks=list(existing_paths(sdk_candidates))
    sdk=next((path for path in sdks if
              (path/"platforms/android-35/android.jar").is_file() and
              (path/"build-tools/35.0.0/lib/d8.jar").is_file()),None)
    ndk_candidates=[os.environ.get(name) for name in ("ANDROID_NDK_HOME","ANDROID_NDK_ROOT")]
    ndk_candidates += [path/"ndk/27.2.12479018" for path in sdks]
    ndk_candidates += [home/"android-ndk-r27c",home/"ndk/android-ndk-r27c",
                       Path("/opt/android-ndk-r27c")]
    for name in ("clang","clang.exe","llvm-strip","llvm-strip.exe"):
        executable=shutil.which(name)
        if executable:
            ndk_candidates.extend(Path(executable).resolve().parents)
    ndk=None
    for path in existing_paths(ndk_candidates):
        try:
            clang_tools(path)
        except (OSError,ValueError):
            continue
        ndk=path
        break
    java_candidates=[os.environ.get("JAVA_HOME")]
    for name in ("javac","javac.exe"):
        executable=shutil.which(name)
        if executable:
            java_candidates.append(Path(executable).resolve().parent.parent)
    java_roots=[home/".jdks",home/".sdkman/candidates/java",Path("/usr/lib/jvm"),Path("/opt")]
    for name in ("ProgramFiles","ProgramFiles(x86)"):
        if os.environ.get(name):
            base=Path(os.environ[name])
            java_roots.extend(base/folder for folder in ("Java","Microsoft","Eclipse Adoptium","Amazon Corretto"))
    for folder in java_roots:
        if folder.is_dir():
            java_candidates.extend(sorted(folder.iterdir()))
    java_home=None
    for path in existing_paths(java_candidates):
        try:
            javac=java_tool(path,"javac")
            java=java_tool(path,"java")
            versions=[subprocess.check_output([str(tool),"-version"],text=True,
                      stderr=subprocess.STDOUT) for tool in (javac,java)]
        except (OSError,ValueError,subprocess.CalledProcessError):
            continue
        if re.search(r"\bjavac 17(?:[.\s]|$)",versions[0]) and re.search(r'\bversion "17[.\"]',versions[1]):
            java_home=path
            break
    missing=[]
    if not ndk:
        missing.append("Android NDK r27c (27.2.12479018) for this host")
    if not sdk:
        missing.append("Android SDK API 35 and build-tools 35.0.0")
    if not java_home:
        missing.append("JDK 17 (java and javac)")
    if missing:
        raise ValueError("Required installed tools not found: "+", ".join(missing))
    return ndk,sdk,java_home

def clang_tools(ndk, platform=sys.platform):
    if platform.startswith("win"):
        tag, suffix="windows-x86_64",".exe"
    elif platform.startswith("linux"):
        tag, suffix="linux-x86_64",""
    else:
        raise ValueError("host must be Windows or Linux x86-64")
    bin=ndk/"toolchains/llvm/prebuilt"/tag/"bin"
    cc,strip=bin/("clang"+suffix),bin/("llvm-strip"+suffix)
    if not cc.is_file() or not strip.is_file():
        raise ValueError(f"Android NDK r27c for {tag} required")
    if "27.2.12479018" not in (ndk/"source.properties").read_text():
        raise ValueError("Android NDK r27c (27.2.12479018) required")
    return [cc,"--target=aarch64-linux-android26"],strip

def java_tool(home,name,platform=sys.platform):
    if home:
        p=home/"bin"/(name+(".exe" if platform.startswith("win") else ""))
        if p.is_file():
            return p
        raise ValueError(f"cannot find {name} under JDK directory: {home}")
    p=shutil.which(name)
    if not p:
        raise ValueError("set JAVA_HOME to JDK 17 (both java and javac are needed)")
    return Path(p)

def deb_data(path):
    """Open the data archive of a pinned Debian .deb without dpkg or a shell."""
    with path.open("rb") as src:
        if src.read(8)!=b"!<arch>\n":
            raise ValueError(f"not a Debian ar archive: {path.name}")
        while hdr:=src.read(60):
            if len(hdr)!=60 or hdr[-2:]!=b"\x60\n":
                raise ValueError(f"invalid Debian ar header: {path.name}")
            size=int(hdr[48:58].strip())
            name=hdr[:16].decode("ascii").strip().rstrip("/")
            if name in ("data.tar","data.tar.xz","data.tar.gz"):
                block=src.read(size)
                if len(block)!=size:
                    raise ValueError("truncated Debian data archive")
                return tarfile.open(fileobj=io.BytesIO(block),mode="r:*")
            src.seek(size+(size&1),os.SEEK_CUR)
    raise ValueError(f"unsupported or missing Debian data archive: {path.name}")

def deb_member(tf,name):
    """Read a named regular member or in-archive alias. No archive extraction."""
    items={m.name.removeprefix("./"):m for m in tf}
    visited=set()
    while name in items and name not in visited:
        visited.add(name)
        m=items[name]
        if m.isfile():
            handle=tf.extractfile(m)
            if handle:
                return handle.read()
            break
        if m.issym() or m.islnk():
            link=m.linkname
            name=posixpath.normpath(link.lstrip("/") if link.startswith("/") or m.islnk()
                                   else posixpath.join(posixpath.dirname(name),link))
        else:
            break
    return None
