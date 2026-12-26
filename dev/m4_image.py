import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.request
import uuid
import zipfile

import build_m4
import guest_artifacts
import m4_abi
import m4_apt
import m4_boot as boot
import m4_platform
import m4_release as release

MIB = 1024**2
GIB = 1024**3
EFI_CONFIG = "esp/EFI/BOOT/grub.cfg"
ROOT_FILES = ("usr/lib/os-release", "usr/lib/aurora-boot/aura.bin", "usr/lib/aurora-boot/u-boot-nodtb.bin",
              "var/lib/dpkg/status", "etc/apt/sources.list.d/ubuntu.sources", "etc/apt/sources.list.d/aurora.sources",
              "usr/share/keyrings/aurora-archive-keyring.gpg", "usr/share/keyrings/ubuntu-archive-keyring.gpg")


def reserve(directory, amount):
    if shutil.disk_usage(directory).free < 4 * GIB + 256 * MIB + amount:
        raise ValueError("Image audit would leave less than 4 GiB free")


def download_image(work, model):
    asset = model["payloadArtifact"]
    reserve(work, asset["sizeBytes"] + 5 * GIB)
    path = work / "ubuntu.zip"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), release.ReleaseOnly())
    with path.open("xb") as out:
        checkpoint = 64 * MIB
        for i, part in enumerate(asset["parts"]):
            name = f"{release.ARCHIVE}.part{i:02d}"
            if part["fileName"] != name or part["sourceURL"] != release.RELEASE + name:
                raise ValueError("Unexpected release part")
            remaining = part["sizeBytes"]
            digest = hashlib.sha256()
            with opener.open(release.RELEASE + name, timeout=45) as source:
                while block := source.read(min(MIB, remaining + 1)):
                    remaining -= len(block)
                    if remaining < 0:
                        raise ValueError("Image download exceeded its declared size")
                    out.write(block)
                    digest.update(block)
                    if out.tell() >= checkpoint:
                        reserve(work, 5 * GIB)
                        checkpoint = out.tell() + 64 * MIB
            if remaining or "sha256:" + digest.hexdigest() != part["sha256"]:
                raise ValueError("Downloaded image part differs from the signed release")
            print(f"Verified part {i + 1} of {len(asset['parts'])}", file=sys.stderr, flush=True)
    return path


def materialize(package, name, directory):
    size = package.getinfo(name).file_size
    reserve(directory, size)
    image = directory / name
    zero = bytes(65536)
    checkpoint = 64 * MIB
    with package.open(name) as source, image.open("xb") as out:
        while data := source.read(len(zero)):
            if data == zero:
                out.seek(len(zero), os.SEEK_CUR)
            else:
                out.write(data)
            if out.tell() >= checkpoint:
                reserve(directory, 0)
                checkpoint = out.tell() + 64 * MIB
        boot.require(out.tell() == size, "Truncated image member")
        out.truncate()
    return image


def save(directory, name, data):
    boot.require(data and ".." not in Path(name).parts and not name.startswith("/"), "Invalid staging input")
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as file:
        file.write(data)


def copy_root(tree, directory, name):
    node = tree.get(name)
    boot.require(node.is_file() and not node.is_symlink() and 0 < node.size <= 32 * MIB,
                 "Expected a regular file in the Aurora root image")
    reserve(directory, node.size)
    with node.open() as stream:
        data = stream.read(node.size)
    boot.require(len(data) == node.size, "Truncated root file")
    save(directory, name, data)


def apt_preferences(tree):
    def entries(folder):
        return {name: entry for name, entry in tree.get("etc/apt" + folder).iterdir() if name not in (".", "..")}

    apt = entries("")
    boot.require("sources.list" not in apt and set(entries("/sources.list.d")) == {"ubuntu.sources", "aurora.sources"},
                 "Review changed Ubuntu or Aurora sources")
    fragments = entries("/preferences.d")
    boot.require("aurora.pref" in fragments and len(fragments) <= 32, "Review Aurora package preferences")
    paths = []
    if "preferences" in apt:
        paths.append("etc/apt/preferences")
    for name, entry in sorted(fragments.items()):
        boot.require(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", name)
                     and Path(name).suffix in ("", ".pref") and entry.is_file() and 0 < entry.size <= 65536,
                     "Review unsupported APT preference fragment")
        paths.append("etc/apt/preferences.d/" + name)
    return paths


def check_grub(forward, menu, release_id, boot_id, root_id):
    marker = f"set aurora_marker=/grub/aurora-boot-{boot_id}"
    lines = [line.strip() for line in forward.splitlines()]
    boot.require(lines.count(marker) == 1 and "configfile ($root)/grub/grub.cfg" in lines,
                 "EFI loader does not select this boot filesystem")
    count = 0
    pending = False
    for line in menu.splitlines():
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if fields[0] in ("linux", "linuxefi"):
            flags = fields[2:]
            boot.require(not pending and fields[1:2] == ["/vmlinuz-" + release_id], "Wrong GRUB kernel")
            for key, value in (("root=", "UUID=" + root_id), ("rootflags=", "subvol=root"), ("user4k=", "on")):
                boot.require([flag for flag in flags if flag.startswith(key)] == [key + value],
                             f"Unexpected GRUB option {key}")
            pending = True
        elif fields[0] in ("initrd", "initrdefi"):
            boot.require(pending and fields[1:] == ["/initrd.img-" + release_id], "Wrong GRUB initrd")
            count += 1
            pending = False
        elif fields[0] in ("menuentry", "}"):
            boot.require(not pending, "Missing GRUB initrd")
    boot.require(count and not pending, "No complete GRUB boot entries")
    return count


def read_boot(image, directory):
    def debugfs(command):
        return subprocess.run(["/usr/sbin/debugfs", "-R", command, image], check=True,
                              timeout=30, capture_output=True, cwd=directory).stdout

    listing = {line.split("/")[5] for line in debugfs("ls -p /").decode().splitlines() if line.count("/") >= 6}
    versions = {name.removeprefix("vmlinuz-") for name in listing if name.startswith("vmlinuz-")}
    kernel, = versions
    boot.require(m4_platform.KERNEL.fullmatch(kernel) and len(kernel) <= 64, "Unexpected boot image kernel name")
    with image.open("rb") as stream:
        stream.seek(1024 + 104)
        identifier = str(uuid.UUID(bytes=stream.read(16)))
    marker = "aurora-boot-" + identifier
    boot.require(any(line.split("/")[5:6] == [marker] for line in debugfs("ls -p /grub").decode().splitlines()),
                 "Boot filesystem marker mismatch")
    (directory / "boot/grub").mkdir(parents=True)
    for name in ("vmlinuz-" + kernel, "config-" + kernel, "initrd.img-" + kernel, "grub/grub.cfg"):
        debugfs(f"dump /{name} boot/{name}")
        boot.require((directory / "boot" / name).is_file(), f"Missing boot file {name}")
    return kernel, identifier


def stage_library(tree, stage, name):
    path = m4_abi.LIBDIR / name
    node = tree.get(str(path))
    if node.is_symlink():
        target = node.link
        boot.require(re.fullmatch(re.escape(name) + r"(?:\.[0-9]+)+", target),
                     f"Unexpected library target for {name}")
        path = path.with_name(target)
    copy_root(tree, stage, str(path))
    return stage / path


def inspect(package, work, needs=None):
    from dissect.btrfs import Btrfs
    stage = work / "stage"
    for member in (release.STAGE1, release.MACHO, release.STAGE2, release.CONFINED,
                   "esp/EFI/BOOT/BOOTAA64.EFI", EFI_CONFIG):
        boot.require(package.getinfo(member).file_size <= 32 * MIB, "Unexpected ESP asset size")
        save(stage, member, package.read(member))
    boot_image = materialize(package, "boot.img", work)
    subprocess.run(["/usr/sbin/e2fsck", "-fn", boot_image], check=True, timeout=120,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    kernel, boot_id = read_boot(boot_image, stage)
    boot_image.unlink()
    root_image = materialize(package, "root.img", work)
    subprocess.run(["/usr/bin/btrfs", "check", "--readonly", "--check-data-csum", root_image], check=True,
                   timeout=180, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with root_image.open("rb") as data:
        fs = Btrfs(data)
        tree = fs.find_subvolume("root")
        boot.require(tree is not None, "Missing Ubuntu root subvolume")
        policies = apt_preferences(tree)
        for path in (*ROOT_FILES, *policies):
            copy_root(tree, stage, path)
        if needs:
            m4_abi.verify_loader(lambda name: tree.get(name).link)
            m4_abi.verify_system(needs, lambda name: stage_library(tree, stage, name))
        for name in ("dtb-abi", "dtb/apple/t8132-j773g.dtb", "modules.dep"):
            copy_root(tree, stage, f"usr/lib/modules/{kernel}/{name}")
        _, suffix = boot.kernel_release(stage)
        options = boot.check_kernel(stage, kernel, suffix)
        boot.require(options.get("ARM64_USER4K_EXPERIMENTAL") == "y", "Missing user4k support")
        modules = boot.check_modules(stage, kernel, options)
        for path in modules:
            copy_root(tree, stage, "usr/" + path)
        entries = check_grub((stage / EFI_CONFIG).read_text(), (stage / "boot/grub/grub.cfg").read_text(),
                             kernel, boot_id, str(fs.uuid))
    root_image.unlink()
    boot.check_boot(stage)
    packages = m4_platform.read_packages((stage / "var/lib/dpkg/status").read_text())
    m4_platform.check_base(packages, kernel)
    return {"kernel": kernel, "board": release.BOARD, "build": release.BUILD, "packages": len(packages),
            "kernel_page_bytes": 16384, "user4k": "requested", "early_modules": len(modules),
            "grub_entries": entries, "apt_preferences": len(policies),
            "filesystem_checksums": "passed", "boot_files": "passed",
            "native_boot": "untested"}


def main():
    parser = argparse.ArgumentParser(description="Check a pinned public Aurora ZIP in the disposable ARM64 VM.")
    parser.add_argument("--fetch", action="store_true", help="fetch only the catalog and metadata")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--download", action="store_true", help="download the reviewed ZIP in the VM for this audit")
    parser.add_argument("--simulate", action="store_true", help="query signed package indexes and simulate the T3 install")
    parser.add_argument("--update", action="store_true", help="also inspect the feed's prebuilt kernel without installing")
    parser.add_argument("--check-tools", action="store_true", help="compare verified runtime requirements with image libraries")
    parser.add_argument("payload", type=Path, nargs="?")
    args = parser.parse_args()
    if args.download == bool(args.payload):
        parser.error("Specify the ZIP file or --download")
    if args.update and not args.simulate:
        parser.error("--update requires --simulate")
    guest_artifacts.guard()
    subprocess.run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True, timeout=5)
    signal.signal(signal.SIGTERM, guest_artifacts.interrupted)
    signal.signal(signal.SIGHUP, guest_artifacts.interrupted)
    os.umask(0o077)
    needs = None
    if args.check_tools:
        store = guest_artifacts.ROOT
        needs, libraries = m4_abi.inspect(store, store.parent / "state")
    model, row = release.release_data(args)
    with tempfile.TemporaryDirectory(prefix=".audit-", dir=Path.home()) as tmp:
        work = Path(tmp)
        path = download_image(work, model) if args.download else args.payload
        with release.verified_zip(path, model, row) as package:
            report = inspect(package, work, needs)
            if args.check_tools:
                report["libraries"] = libraries
        if args.download:
            path.unlink()
        if args.simulate:
            reserve(work, GIB)
            deb = work / "t3os-m4.deb"
            build_m4.build(deb)
            report["simulation"] = m4_apt.simulate(work / "stage", work, deb, args.update)
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        sys.exit(f"Image audit failed: {exc}" if isinstance(exc, ValueError) else
                 f"Image audit failed ({type(exc).__name__})")
