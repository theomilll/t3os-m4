import argparse
import base64
import hashlib
import json
import os
import platform
import pwd
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

LOCK = Path(__file__).with_name("guest-artifacts.json")
TOOLS = {"codex", "claude", "t3", "bun", "pnpm", "uv", "opencode", "ccusage", "fnm", "vp"}
HOME = Path("/home/tester")
ROOT = HOME / ".local/share/t3os-guest/tools"
MIB = 1024 ** 2
VERSION = r"\d+\.\d+\.\d+"
INTEGRITY = r"(?:sha256:[0-9a-f]{64}|sha512-[A-Za-z0-9+/]{85}[AQgw]==)"


def plan(arch, names=(), *, lock=None):
    if arch != "arm64":
        raise ValueError(f"Unsupported guest architecture: {arch}")
    pins = json.loads((lock or LOCK).read_text())
    if not isinstance(pins, dict) or set(pins) != TOOLS or not set(names) <= TOOLS:
        raise ValueError(f"Expected tools from: {', '.join(sorted(TOOLS))}")
    for name, pin in pins.items():
        strings = {"version", "url", "integrity", "entry"}
        if (not isinstance(pin, dict) or set(pin) != strings | {"bytes", "unpacked_limit"}
                or not all(isinstance(pin[key], str) for key in strings)
                or type(pin["bytes"]) is not int or type(pin["unpacked_limit"]) is not int):
            raise ValueError(f"Invalid lock fields for {name}")
        url = urlsplit(pin["url"])
        entry = Path(pin["entry"])
        if (url.scheme != "https" or url.netloc not in {"registry.npmjs.org", "github.com"}
                or url.query or url.fragment or not re.fullmatch(VERSION, pin["version"])
                or pin["version"] not in url.path or not re.search(r"linux-(arm64|aarch64)|aarch64-unknown-linux|/fnm-arm64\.zip$", url.path)
                or not re.fullmatch(INTEGRITY, pin["integrity"])
                or not 0 < pin["bytes"] <= 256 * MIB or not 0 < pin["unpacked_limit"] <= 1024 * MIB
                or entry.is_absolute() or ".." in entry.parts or entry.name != name):
            raise ValueError(f"Invalid ARM64 pin for {name}")
    return {name: pin for name, pin in pins.items() if not names or name in names}


def guard():
    if platform.system() != "Linux" or platform.machine() != "aarch64":
        raise ValueError("Expected native Linux arm64")
    release = platform.freedesktop_os_release()
    user = pwd.getpwuid(os.geteuid())
    if (release.get("ID") != "ubuntu" or release.get("VERSION_ID") != "26.04"
            or user.pw_name != "tester" or Path(user.pw_dir) != HOME or Path.home() != HOME
            or subprocess.check_output(["/usr/bin/dpkg", "--print-architecture"], timeout=5).strip() != b"arm64"):
        raise ValueError("Expected the Ubuntu 26.04 ARM64 tester guest")
    commands = ROOT / "bin"
    if commands.resolve() != commands or (commands.exists() and not commands.is_dir()):
        raise ValueError("Refusing symlinks or files in the guest tools path")


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme != "https" or url.netloc != "release-assets.githubusercontent.com":
            raise ValueError("Unexpected release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(pin, archive):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), ReleaseRedirect())
    digest = hashlib.sha512() if pin["integrity"].startswith("sha512-") else hashlib.sha256()
    remaining = pin["bytes"]
    with opener.open(pin["url"], timeout=25) as response, archive.open("xb") as out:
        while chunk := response.read(min(MIB, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Download exceeds pinned size")
            digest.update(chunk)
            out.write(chunk)
    actual = ("sha512-" + base64.b64encode(digest.digest()).decode() if digest.name == "sha512"
              else "sha256:" + digest.hexdigest())
    if remaining or actual != pin["integrity"]:
        raise ValueError("Download size or digest differs from lock")


def unpack(archive, files, limit):
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as package:
            if package.namelist() != ["fnm"] or not 0 < package.getinfo("fnm").file_size <= limit:
                raise ValueError("Unexpected fnm archive contents")
            files.mkdir(parents=True)
            with package.open("fnm") as source, (files / "fnm").open("xb") as dest:
                shutil.copyfileobj(source, dest, MIB)
        return
    with tarfile.open(archive, "r|gz") as tar:
        for count, member in enumerate(tar, 1):
            path = Path(member.name)
            if (count > 50000 or path.is_absolute() or ".." in path.parts
                    or not (member.isfile() or member.isdir() or member.islnk()) or not 0 <= member.size <= limit):
                raise ValueError(f"Unsafe or oversized archive member: {path}")
            output = files / path
            if member.isdir():
                output.mkdir(parents=True, exist_ok=True)
                continue
            output.parent.mkdir(parents=True, exist_ok=True)
            if member.islnk():
                target = Path(member.linkname)
                if (target.is_absolute() or ".." in target.parts or not (files / target).is_file()
                        or (files / target).stat().st_size > limit):
                    raise ValueError("Unsafe or oversized archive link")
                limit -= (files / target).stat().st_size
                source = (files / target).open("rb")
            else:
                limit -= member.size
                source = tar.extractfile(member)
            with source, output.open("xb") as dest:
                shutil.copyfileobj(source, dest, MIB)
            output.chmod(0o700 if member.mode & 0o111 else 0o600)


def receipt(files, pin):
    if files.is_symlink() or not files.is_dir():
        raise ValueError("Invalid tool directory")
    digest = hashlib.sha256()
    for path in sorted(files.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"Unexpected installed file: {path}")
        if path.is_file():
            digest.update(f"{path.relative_to(files)}\0{path.stat().st_mode}\0".encode())
            with path.open("rb") as file:
                digest.update(hashlib.file_digest(file, "sha256").digest())
    return f"{pin['version']} {pin['integrity']} {digest.hexdigest()}\n"


def t3_launcher(dest, pin):
    target = shlex.quote(str(dest / "files" / pin["entry"]))
    return f'#!/bin/sh\nexec {target} "$@"\n'


def verified_binaries(name, exe):
    binaries = [exe]
    if name == "codex":
        binaries.extend([exe.with_name("codex-code-mode-host"), exe.parents[1] / "codex-path/rg"])
    elif name == "uv":
        binaries.append(exe.with_name("uvx"))
    for binary in binaries:
        if not binary.is_file():
            raise FileNotFoundError(f"Missing executable for {binary.name}")
        with binary.open("rb") as file:
            header = file.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\xb7\x00":
            raise ValueError(f"Expected ARM64 ELF: {binary.name}")
    return binaries


def stage(name, pin, dest, *, storage=None, validate=None):
    required = (4096 + 256) * MIB + pin["bytes"] + pin["unpacked_limit"]
    if shutil.disk_usage(storage or HOME).free < required:
        raise ValueError(f"Insufficient space for {name} with 4 GiB free")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as work:
        archive = Path(work) / "archive"
        package = Path(work) / "tool"
        files = package / "files"
        download(pin, archive)
        unpack(archive, files, pin["unpacked_limit"])
        for binary in verified_binaries(name, files / pin["entry"]):
            binary.chmod(0o700)
        if name == "t3":
            with (files / "launch").open("x") as launcher:
                launcher.write(t3_launcher(dest, pin))
            (files / "launch").chmod(0o700)
        if validate:
            validate(files)
        (package / "receipt").write_text(receipt(files, pin))
        package.rename(dest)


def read_receipt(dest):
    record = dest / "receipt"
    if dest.is_symlink() or record.is_symlink() or not record.is_file():
        raise ValueError(f"Unexpected installation path for {dest.name}")
    value = record.read_text()
    if not re.fullmatch(rf"{VERSION} {INTEGRITY} [0-9a-f]{{64}}\n", value):
        raise ValueError(f"Invalid receipt for {dest.name}")
    return value


def tool_directory(name, pin, entry, root=None):
    root = root or ROOT
    digest = hashlib.sha256(json.dumps(pin, sort_keys=True).encode()).hexdigest()
    dest = root / f"{name}-{digest}"
    if dest.is_symlink() or dest.exists():
        return dest
    legacy = root / name
    command = root / "bin" / name
    if command.is_symlink():
        if not legacy.is_dir() or not command.resolve(strict=True).is_relative_to(legacy / "files"):
            raise ValueError(f"Unexpected link for {name}")
    elif command.exists():
        raise ValueError(f"Occupied command path for {name}")
    if not legacy.is_symlink() and not legacy.exists():
        return dest
    if not read_receipt(legacy).startswith(f"{pin['version']} {pin['integrity']} "):
        return dest
    if command.is_symlink() and command.readlink() != Path("..") / name / entry:
        raise ValueError(f"Unexpected link for {name}")
    return legacy


def check_tool(name, pin, install, *, root=None, validate=None):
    entry = Path("files") / ("launch" if name == "t3" else pin["entry"])
    dest = tool_directory(name, pin, entry, root)
    if not dest.is_symlink() and not dest.exists():
        if not install:
            raise ValueError(f"Missing installation for {name} at the selected pin")
        stage(name, pin, dest, storage=root, validate=validate)
    elif read_receipt(dest) != receipt(dest / "files", pin):
        raise ValueError(f"{name} differs from its verified installation")
    elif validate:
        validate(dest / "files")
    target = dest / entry
    if name == "t3" and (not target.is_file() or not os.access(target, os.X_OK)
                         or target.read_text() != t3_launcher(dest, pin)):
        raise ValueError("Unexpected t3 launcher target")
    for binary in verified_binaries(name, dest / "files" / pin["entry"]):
        if not os.access(binary, os.X_OK):
            raise ValueError(f"Missing executable for {binary.name}")
    return target


def link_tools(directory, targets, *, base=None):
    base = base or ROOT.parent
    reserved = {"tools", "current", "releases", "state", "work"}
    if (base not in directory.parents or directory.relative_to(base).parts[0] in reserved
            or directory.parent.resolve(strict=True) != directory.parent
            or directory.is_symlink() or directory.exists()):
        raise ValueError("Expected a new bin directory inside guest staging")
    parent = directory.parent.stat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
        raise ValueError("Expected a private guest staging directory")
    with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
        pending = Path(tmp) / "bin"
        pending.mkdir(mode=0o700)
        for name, target in targets.items():
            (pending / name).symlink_to(target)
        pending.rename(directory)


def interrupted(signum, frame):
    raise SystemExit(f"Guest artifact operation interrupted by signal {signum}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["plan", "install", "verify", "link"])
    parser.add_argument("arch")
    parser.add_argument("tools", nargs="*", help="tool subset, or one absolute staging bin directory for link")
    args = parser.parse_args()
    directory = None
    if args.action == "link":
        if len(args.tools) != 1 or not Path(args.tools[0]).is_absolute():
            parser.error("link requires one absolute bin directory")
        directory = Path(args.tools.pop())
    pins = plan(args.arch, args.tools)
    if args.action != "plan":
        guard()
        os.umask(0o077)
        signal.signal(signal.SIGALRM, interrupted)
        signal.signal(signal.SIGTERM, interrupted)
    targets = {}
    for name, pin in pins.items():
        spec = f"{name}:arm64={pin['version']}"
        if args.action == "plan":
            print(spec, pin["bytes"], pin["integrity"], pin["url"])
        else:
            print(args.action, spec, flush=True)
            signal.alarm(180)
            try:
                targets[name] = check_tool(name, pin, args.action == "install")
            finally:
                signal.alarm(0)
    if args.action == "verify" and "vp" in pins:
        import vite_native
        folder = ROOT.parent / "state/vite-plus" / pins["vp"]["version"]
        if folder.exists() or folder.is_symlink():
            vite_native.verify(folder)
    if directory is not None:
        targets["uvx"] = targets["uv"].with_name("uvx")
        targets["bunx"] = targets["bun"]
        link_tools(directory, targets)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, tarfile.TarError, zipfile.BadZipFile, EOFError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
