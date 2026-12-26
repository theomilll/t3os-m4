import hashlib
import json
import os
from pathlib import Path
import re
import stat

LOCK = Path(__file__).with_name("vite-native.json")


def plan(version):
    data = json.loads(LOCK.read_text())
    files = data["files"]
    if data["version"] != version or "bin/vp" not in files or len(files) < 2:
        raise ValueError("Vite+ native file pins do not match the selected release")
    for path, item in files.items():
        if (Path(path).is_absolute() or ".." in Path(path).parts or not 0 < item["size"] <= 128 * 2**20
                or not re.fullmatch("[0-9a-f]{64}", item["sha256"])):
            raise ValueError("Invalid Vite+ native file pin")
        if path != "bin/vp":
            name, tag = item["name"], item["version"]
            if (not re.fullmatch(r"(?:@[\w-]+/)?[\w-]+", name) or not re.fullmatch(r"\d+\.\d+\.\d+", tag)
                    or item["url"] != f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{tag}.tgz"
                    or not re.fullmatch(r"sha512-[A-Za-z0-9+/]{85}[AQgw]==", item["integrity"])):
                raise ValueError("Invalid Vite+ npm release pin")
    return files


def verify(directory):
    if (not directory.is_dir() or directory.resolve(strict=True) != directory
            or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077):
        raise ValueError("Missing or redirected private Vite+ installation. Check the tool setup.")
    expected = plan(directory.name)
    files = []
    for path in directory.rglob("*"):
        info = path.lstat()
        if info.st_uid != os.getuid():
            raise ValueError("Vite+ files must belong to this account")
        if stat.S_ISLNK(info.st_mode):
            if not path.resolve(strict=True).is_relative_to(directory):
                raise ValueError("Vite+ links must stay inside the selected release")
            continue
        if info.st_mode & 0o022:
            raise ValueError("Unexpected shared write access in Vite+")
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Unexpected file type in Vite+")
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                continue
            pin = expected.pop(str(path.relative_to(directory)), None)
            if not pin or pin["size"] != info.st_size:
                raise ValueError("Unexpected native file in Vite+")
            stream.seek(0)
            if hashlib.file_digest(stream, "sha256").hexdigest() != pin["sha256"]:
                raise ValueError("Vite+ native file digest changed")
        files.append(path)
    if expected:
        raise ValueError("Vite+ is missing a pinned native file")
    return files
