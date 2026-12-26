import argparse
import lzma
import os
import re
import stat
import struct
import sys
import zlib
from contextlib import contextmanager
from pathlib import Path

from m4_platform import KERNEL

try:
    from compression import zstd
except ImportError:
    zstd = None


MIB = 1024 * 1024
IMAGE_LIMIT = 256 * MIB
INITRD_LIMIT = 512 * MIB
STAGE2_LIMIT = 16 * MIB
DECODE_ERRORS = (zlib.error, lzma.LZMAError) + ((zstd.ZstdError,) if zstd else ())
DRIVERS = {
    "NVME_APPLE": "nvme-apple", "NVME_CORE": "nvme-core", "APPLE_SART": "apple-sart",
    "BTRFS_FS": "btrfs", "EXT4_FS": "ext4", "VFAT_FS": "vfat", "DM_CRYPT": "dm-crypt",
}
DISPLAY = {
    "appledrm", "mux-apple-display-crossbar", "i2c-pasemi-platform", "tps6598x", "sn201202x",
    "phy-apple-atc", "phy-apple-t6040-usb2", "atc-t6050-dp", "phy-apple-dptx",
}
STAGING = """Stage regular, non-secret copies from one Aurora Ubuntu image. K is the kernel release.
  usr/lib/os-release
  boot/vmlinuz-K, boot/config-K, boot/initrd.img-K
  usr/lib/modules/K/{modules.dep,dtb-abi,dtb/apple/t8132-j773g.dtb}
  usr/lib/modules/K/kernel/... (uncompressed storage and early display modules with dependencies)
  usr/lib/aurora-boot/{aura.bin,u-boot-nodtb.bin}
  esp/aurora/{stage1.bin,stage1.macho}, esp/EFI/BOOT/BOOTAA64.EFI
  esp/m1n1/{boot-j773g.bin,boot-ctxr-j773g.bin}
Use the original vendor files before personalization. Exclude keys and firmware.
Raw, gzip and XZ images are supported. Zstandard requires Python with compression.zstd.
These checks cannot verify signatures, firmware, boot selection or hardware support."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


@contextmanager
def folder(root, name):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        for part in Path(name).parts:
            require(part not in ("/", ".."), "Invalid staged path")
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read(root, name, limit):
    path = Path(name)
    try:
        with folder(root, path.parent) as parent:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit,
                    f"Expected a nonempty regular file within the size limit at {name}")
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                require(os.path.samestat(info, os.fstat(fd)), f"Staged file changed at {name}")
                data = stream.read(info.st_size + 1)
                require(len(data) == info.st_size, f"Staged file changed at {name}")
                return data
    except OSError as error:
        raise ValueError(f"Cannot read staged file {name}") from error


def kernel_release(root):
    with folder(root, "usr/lib/modules") as fd, os.scandir(fd) as entries:
        entry = next(entries, None)
        require(entry and entry.is_dir(follow_symlinks=False) and next(entries, None) is None,
                "Stage exactly one kernel release under usr/lib/modules")
        release = entry.name
    match = KERNEL.fullmatch(release)
    require(match and len(release) <= 64, "Expected an Aurora kernel release")
    with folder(root, "boot") as fd, os.scandir(fd) as entries:
        for entry in entries:
            for prefix in ("vmlinuz-", "initrd.img-", "config-"):
                if entry.name.startswith(prefix):
                    require(entry.name == prefix + release, "Mixed kernel releases in boot")
    return release, match[1]


def decompress(data, limit, label, padding=False):
    if data.startswith(b"\x1f\x8b"):
        decoder = zlib.decompressobj(31)
    elif data.startswith(b"\xfd7zXZ\x00"):
        decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=64 * MIB)
    elif data.startswith(b"\x28\xb5\x2f\xfd"):
        require(zstd, f"Zstandard {label} needs Python with compression.zstd")
        decoder = zstd.ZstdDecompressor(options={zstd.DecompressionParameter.window_log_max: 26})
    else:
        raise ValueError(f"Unsupported {label} compression")
    try:
        result = decoder.decompress(data, limit + 1)
    except DECODE_ERRORS as error:
        raise ValueError(f"Invalid compressed {label}") from error
    require(len(result) <= limit and decoder.eof, f"Oversized or truncated {label}")
    require(not decoder.unused_data or (padding and not decoder.unused_data.strip(b"\0")),
            f"Unexpected data after {label}")
    return result


def efi_image(data, label):
    error = f"Invalid ARM64 EFI application in {label}"
    require(len(data) >= 64 and data[:2] == b"MZ", error)
    offset, = struct.unpack_from("<I", data, 60)
    require(64 <= offset <= len(data) - 24, error)
    signature, machine, count, size, flags = struct.unpack_from("<4sHH12xHH", data, offset)
    optional = offset + 24
    table = optional + size
    require(signature == b"PE\0\0" and machine == 0xAA64 and flags & 2 and size >= 112
            and 0 < count <= 96 and table + 40 * count <= len(data), error)
    magic, entry, image_size, headers, subsystem = struct.unpack_from("<H14xI36xII4xH", data, optional)
    require(magic == 0x20B and subsystem == 10 and table + 40 * count <= headers <= len(data), error)
    executable = False
    for i in range(count):
        length, address, raw, start, flags = struct.unpack_from("<8xIIII12xI", data, table + 40 * i)
        require(address + length <= image_size and (not raw or headers <= start <= len(data) - raw), error)
        if flags & 0x20000000 and address <= entry < address + min(length, raw):
            executable = True
    require(executable, error)
    return image_size


def check_kernel(root, release, suffix):
    image = read(root, f"boot/vmlinuz-{release}", IMAGE_LIMIT)
    if not image.startswith(b"MZ"):
        image = decompress(image, IMAGE_LIMIT, "kernel")
    require(len(image) >= 64 and image[56:60] == b"ARM\x64", "Invalid ARM64 Linux Image header")
    size, flags = struct.unpack_from("<QQ", image, 16)
    require(flags in (4, 12) and image[32:56] == bytes(24), "Expected a little-endian 16 KiB Image")
    require(len(image) <= size == efi_image(image, "kernel"), "Invalid ARM64 Image size")
    banners = re.finditer(rb"Linux version ([0-9][!-~]{0,63}) \(", image)
    banner = next(banners, None)
    require(banner and banner[1] == release.encode() and all(m[1] == banner[1] for m in banners),
            "Kernel banner does not match the staged release")
    config = read(root, f"boot/config-{release}", MIB)
    start = image.find(b"IKCFG_ST\x1f\x8b\x08")
    end = image.find(b"IKCFG_ED", start + 8, start + 8 + MIB)
    require(0 < start < end and image.find(b"IKCFG_ST\x1f\x8b\x08", start + 8) < 0
            and decompress(image[start + 8:end], MIB, "kernel config") == config,
            "Kernel config differs from the embedded config or is missing")
    options = {}
    for line in config.decode().splitlines():
        if line.startswith("# CONFIG_") and line.endswith(" is not set"):
            line = line.removeprefix("# ").removesuffix(" is not set") + "=n"
        if line.startswith("CONFIG_"):
            key, _, value = line[7:].partition("=")
            require(key not in options and value, "Duplicate or malformed kernel config option")
            options[key] = value
    require(options.get("LOCALVERSION") == f'"{suffix}"', "Kernel CONFIG_LOCALVERSION mismatch")
    for key in ("ARM64", "ARM64_16K_PAGES", "ARCH_APPLE", "APPLE_AIC", "APPLE_DART",
                "APPLE_MAILBOX", "APPLE_RTKIT", "APPLE_T8132_PLATFORM_HANDOFF", "ARM64_CTXR_EXECMEM",
                "BLK_DEV_INITRD", "MODULES", "EFI_STUB", "IKCONFIG"):
        require(options.get(key) == "y", f"Expected CONFIG_{key}=y")
    for key in ("ARM64_4K_PAGES", "ARM64_64K_PAGES", "CPU_BIG_ENDIAN"):
        require(options.get(key, "n") == "n", f"Conflicting CONFIG_{key}")
    for key in DRIVERS:
        require(options.get(key) in ("m", "y"), f"Missing CONFIG_{key} driver")
    require(options.get("DRM_APPLE") == "m", "Expected CONFIG_DRM_APPLE=m for early display")
    return options


def check_dtb(data):
    error = "Invalid flattened device tree"
    require(len(data) >= 40, error)
    magic, total, tree, strings, reserved, version, compat, _, names_size, size = struct.unpack_from(">10I", data)
    end = tree + size
    require(magic == 0xD00DFEED and total == len(data) and (version, compat) == (17, 16)
            and 40 <= reserved <= tree - 16 and reserved % 8 == tree % 4 == size % 4 == 0
            and end <= strings < strings + names_size <= total, error)
    require(any(data[i:i + 16] == bytes(16) for i in range(reserved, tree - 15, 16)), error)
    names = data[strings:strings + names_size]
    cursor = tree
    depth = 0
    started = allow_property = False
    compatible = None
    while cursor + 4 <= end:
        token, = struct.unpack_from(">I", data, cursor)
        cursor += 4
        if token == 1:
            stop = data.find(b"\0", cursor, end)
            require((depth == 0 and not started and stop == cursor) or (depth > 0 and stop > cursor), error)
            started = allow_property = True
            depth += 1
            cursor = (stop + 4) & ~3
        elif token == 2:
            require(depth, error)
            depth -= 1
            allow_property = False
        elif token == 3:
            require(allow_property and cursor + 8 <= end, error)
            length, offset = struct.unpack_from(">II", data, cursor)
            cursor += 8
            stop = names.find(b"\0", offset, offset + 128)
            require(stop > offset and cursor + length <= end, error)
            if depth == 1 and names[offset:stop] == b"compatible":
                require(compatible is None, "Duplicate root compatible")
                compatible = data[cursor:cursor + length]
            cursor = (cursor + length + 3) & ~3
        elif token == 9:
            require(started and depth == 0 and cursor == end, error)
            require(compatible and compatible.startswith(b"apple,j773g\0apple,t8132\0")
                    and compatible.endswith(b"\0") and b"\0\0" not in compatible,
                    "Expected apple,j773g and apple,t8132 in the root compatible property")
            return
        else:
            require(token == 4, error)
    raise ValueError(error)


def check_aura(data, stage):
    error = f"Invalid Aura Stage {stage} load header"
    require(len(data) >= 0x828, error)
    magic, version, flags, footprint, run_base = struct.unpack_from("<8sIIQQ", data, 0x808)
    require(magic == b"AURALOAD" and version == 1 and flags & 1 and run_base == 0
            and 0x828 <= footprint <= STAGE2_LIMIT, error)


def check_stage1(data):
    error = "Expected an ARM64 Aura Stage 1 Mach-O fileset"
    require(len(data) >= 32, error)
    magic, cpu, _, kind, count, size = struct.unpack_from("<6I", data)
    end = 32 + size
    require((magic, cpu, kind) == (0xFEEDFACF, 0x0100000C, 12) and end <= len(data), error)
    cursor = 32
    segments = {}
    entry = member = None
    for _ in range(count):
        require(cursor + 8 <= end, error)
        command, length = struct.unpack_from("<II", data, cursor)
        require(length >= 8 and length % 8 == 0 and cursor + length <= end, error)
        if command == 0x19:
            require(length >= 72, error)
            name, address, size, start, span, prot = struct.unpack_from("<8x16sQQQQ4xI", data, cursor)
            name = name.rstrip(b"\0")
            require(name not in segments and size == span and start + span <= len(data), error)
            segments[name] = address, start, span, prot
        elif command == 5:
            require(entry is None and length >= 288 and struct.unpack_from("<II", data, cursor + 8) == (6, 68), error)
            entry, = struct.unpack_from("<Q", data, cursor + 272)
        elif command == 0x80000035:
            require(member is None and length >= 32, error)
            member, label = struct.unpack_from("<QI", data, cursor + 16)
            require(32 <= label < length and data[cursor + label:cursor + length].rstrip(b"\0") == b"com.apple.kernel",
                    error)
        cursor += length
    require(cursor == end and member is not None and end <= member <= len(data) - 32
            and struct.unpack_from("<II4xI", data, member) == (magic, cpu, 2), error)
    require({b"__TEXT", b"__PRELINK_INFO", b"__TEXT_EXEC", b"__LINKEDIT"} <= segments.keys()
            and b"__TEXT_BOOT_EXEC" not in segments, error)
    base = segments[b"__TEXT"][0]
    require(all(addr == base + offset for addr, offset, _, _ in segments.values()), error)
    address, start, span, prot = segments[b"__TEXT_EXEC"]
    require(entry == address + 0x800 and prot & 4 and start >= end and span <= STAGE2_LIMIT, error)
    raw = memoryview(data)[start:start + span]
    check_aura(raw, 1)
    return raw


def check_payload(root, dtb):
    first = check_stage1(read(root, "esp/aurora/stage1.macho", 32 * MIB))
    require(first == read(root, "esp/aurora/stage1.bin", STAGE2_LIMIT), "Stage 1 payloads differ")
    efi_image(read(root, "esp/EFI/BOOT/BOOTAA64.EFI", 32 * MIB), "BOOTAA64.EFI")
    aura = read(root, "usr/lib/aurora-boot/aura.bin", STAGE2_LIMIT)
    check_aura(aura, 2)
    payload = read(root, "esp/m1n1/boot-j773g.bin", STAGE2_LIMIT)
    require(payload.startswith(aura) and payload.startswith(dtb, len(aura)),
            "Board payload differs from the staged Aura or j773g device tree")
    trailer = payload[len(aura) + len(dtb):]
    require(trailer.startswith(b"\x1f\x8b\x08"), "Missing gzip U-Boot after the device tree")
    uboot = read(root, "usr/lib/aurora-boot/u-boot-nodtb.bin", 16 * MIB)
    require(decompress(trailer, len(uboot), "U-Boot") == uboot and re.search(rb"U-Boot [0-9]{4}\.[0-9]{2}", uboot),
            "Board payload does not contain the staged U-Boot build")
    require(read(root, "esp/m1n1/boot-ctxr-j773g.bin", STAGE2_LIMIT) == payload,
            "CTXR Stage 2 copy differs from the j773g payload")


def check_module(data, release, name):
    error = f"Expected an ARM64 kernel module with matching vermagic in {name}.ko"
    require(len(data) >= 64 and data[:7] == b"\x7fELF\x02\x01\x01", error)
    kind, arch, table, stride, count, names = struct.unpack_from("<16xHH20xQ10xHHH", data)
    require((kind, arch) == (1, 183) and stride == 64 and 0 < names < count
            and 64 <= table <= len(data) - count * stride, error)

    def section(index):
        offset, size = struct.unpack_from("<QQ", data, table + index * stride + 24)
        require(offset + size <= len(data), error)
        return data[offset:offset + size]

    strings = section(names)
    for i in range(count):
        offset, = struct.unpack_from("<I", data, table + i * stride)
        if strings.startswith(b".modinfo\0", offset):
            info = section(i)
            require(info.endswith(b"\0") and re.findall(rb"(?:^|\0)vermagic=([^ \0]+) ", info) == [release.encode()],
                    error)
            require(re.findall(rb"(?:^|\0)name=([^\0]+)", info) == [name.replace("-", "_").encode()],
                    f"Unexpected module name in {name}.ko")
            return
    raise ValueError(error)


def check_modules(root, release, options):
    base = f"usr/lib/modules/{release}"
    require(read(root, f"{base}/dtb-abi", 64).strip() == b"1", "Unsupported Aurora DT ABI")
    wanted = DISPLAY | {name for key, name in DRIVERS.items() if options[key] == "m"}
    dependencies = {}
    selected = set()
    for line in read(root, f"{base}/modules.dep", 8 * MIB).decode().splitlines():
        path, separator, deps = line.partition(":")
        require(separator and path not in dependencies, "Duplicate or malformed modules.dep record")
        dependencies[path] = deps.split()
        name = path.rsplit("/", 1)[-1].removesuffix(".ko")
        if name in DISPLAY or name in DRIVERS.values():
            require(name in wanted, f"Duplicate or built-in {name} in modules.dep")
            wanted.remove(name)
            selected.add(path)
    if wanted:
        raise ValueError(f"{min(wanted)}.ko missing from modules.dep")
    visiting = set()
    modules = set()

    def include(path):
        if path in modules:
            return
        require(len(path) <= 512 and re.fullmatch(r"kernel/(?:\w[\w.+-]*/)+[\w-]+\.ko", path, re.ASCII),
                "Invalid module path in modules.dep")
        require(path in dependencies, "Missing dependency in modules.dep")
        require(path not in visiting and len(visiting) < 64, "Cyclic or excessive module dependencies")
        visiting.add(path)
        for dependency in dependencies[path]:
            include(dependency)
        visiting.remove(path)
        modules.add(path)

    for path in selected:
        include(path)
    return {f"lib/modules/{release}/{path}": Path(path).stem for path in modules}


def cpio_entries(data, options):
    cursor = 0
    compressed = in_archive = False
    error = "Malformed or truncated initramfs cpio"
    while cursor < len(data):
        if not in_archive:
            cursor = re.compile(rb"\0*").match(data, cursor).end()
            if cursor == len(data):
                break
            if not data.startswith(b"07070", cursor):
                require(not compressed, error)
                method = {b"\x1f\x8b": "GZIP", b"\xfd7": "XZ", b"\x28\xb5": "ZSTD"}.get(data[cursor:cursor + 2])
                require(method, "Unsupported initramfs format")
                require(options.get(f"RD_{method}") == "y", f"Missing CONFIG_RD_{method}=y for initramfs")
                data = decompress(data[cursor:], INITRD_LIMIT - cursor, "initramfs", padding=True)
                compressed = True
                cursor = 0
                continue
        header = data[cursor:cursor + 110]
        require(cursor % 4 == 0 and re.fullmatch(rb"07070[12][0-9a-fA-F]{104}", header), error)
        fields = [int(header[i:i + 8], 16) for i in range(6, 110, 8)]
        mode, size, namesize, checksum = fields[1], fields[6], fields[11], fields[12]
        cursor += 110
        require(1 < namesize <= 4096 and cursor + namesize <= len(data), error)
        raw = data[cursor:cursor + namesize]
        require(raw.endswith(b"\0") and b"\0" not in raw.rstrip(b"\0"), error)
        name = os.fsdecode(raw.rstrip(b"\0")).removeprefix("./")
        require(name and not name.startswith("/") and ".." not in name.split("/"), error)
        start = (cursor + namesize + 3) & ~3
        cursor = (start + size + 3) & ~3
        require(cursor <= len(data), error)
        payload = memoryview(data)[start:start + size]
        require(checksum == (sum(payload) & 0xFFFFFFFF if header[:6] == b"070702" else 0), error)
        in_archive = name != "TRAILER!!!"
        if in_archive:
            yield name.removeprefix("usr/") if name.startswith("usr/lib/") else name, mode, payload
        else:
            require(size == 0, error)
    require(not in_archive, error)


def check_initrd(root, release, options, modules):
    data = read(root, f"boot/initrd.img-{release}", INITRD_LIMIT)
    required = {
        "init", "etc/aurora/image-layout", "lib/aurora/aurora-initrd-root",
        "lib/systemd/systemd", "lib/systemd/system/aurora-initrd-root.service",
        "var/lib/dracut/hooks/pre-udev/10-load-aurora-firmware.sh",
        "var/lib/dracut/hooks/cleanup/99-install-aurora-firmware.sh",
        *modules,
    }
    found = set()
    for name, mode, payload in cpio_entries(data, options):
        require(not stat.S_ISLNK(mode) or payload != b"busybox", "Unexpected busybox applet in initramfs")
        if name == "lib/modules/keys" and stat.S_ISDIR(mode) and not payload:
            continue
        if name.startswith("lib/modules/"):
            require(name.split("/", 3)[2] == release, "Wrong kernel release in initramfs")
        if name not in required:
            continue
        require(name not in found and payload, f"Empty or duplicate initramfs entry {name}")
        found.add(name)
        if name == "init" and stat.S_ISLNK(mode):
            require(len(payload) <= 256 and bytes(payload).lstrip(b"/") in
                    (b"usr/lib/systemd/systemd", b"lib/systemd/systemd"), "Unexpected initramfs init link")
            continue
        require(stat.S_ISREG(mode), f"Expected a regular file in initramfs at {name}")
        if name in ("init", "lib/systemd/systemd", "lib/aurora/aurora-initrd-root") or name.endswith(".sh"):
            require(mode & 0o111, f"Non-executable initramfs entry {name}")
        if name == "lib/systemd/systemd" or (name == "init" and payload[:2] != b"#!"):
            require(len(payload) >= 64 and payload[:7] == b"\x7fELF\x02\x01\x01"
                    and struct.unpack_from("<HHI", payload, 16) in ((2, 183, 1), (3, 183, 1)),
                    f"Expected an ARM64 executable at {name} in initramfs")
        if name in modules:
            staged = read(root, f"usr/{name}", 32 * MIB)
            check_module(staged, release, modules[name])
            require(payload == staged, f"Staged module differs from initramfs at {name}")
    if missing := required - found:
        raise ValueError(f"Missing initramfs entry {min(missing)}")


def staged_path(directory):
    require(not directory.is_symlink() and directory.is_dir(), "Expected a staged directory")
    root = directory.resolve()
    require(root != root.parent, "Refusing the filesystem root")
    return root


def kernel_files(root):
    try:
        release, suffix = kernel_release(root)
    except OSError as error:
        raise ValueError("Expected regular staging directories at usr/lib/modules and boot") from error
    options = check_kernel(root, release, suffix)
    dtb = read(root, f"usr/lib/modules/{release}/dtb/apple/t8132-j773g.dtb", 2 * MIB)
    check_dtb(dtb)
    modules = check_modules(root, release, options)
    return release, options, dtb, modules


def check_update(directory: Path) -> str:
    root = staged_path(directory)
    release, options, _, modules = kernel_files(root)
    require(options.get("ARM64_USER4K_EXPERIMENTAL") == "y", "Missing user4k support")
    for path, name in modules.items():
        check_module(read(root, "usr/" + path, 32 * MIB), release, name)
    return release


def check_boot(directory: Path) -> str:
    root = staged_path(directory)
    os_release = read(root, "usr/lib/os-release", 64 * 1024)
    for key, value in ((b"ID", b"ubuntu"), (b"VERSION_ID", b"26.04")):
        values = [line.split(b"=", 1)[1] for line in os_release.splitlines() if line.startswith(key + b"=")]
        require(values in ([value], [b'"' + value + b'"']), "Expected Ubuntu 26.04")
    release, options, dtb, modules = kernel_files(root)
    check_initrd(root, release, options, modules)
    check_payload(root, dtb)
    return release


def main():
    parser = argparse.ArgumentParser(description="Check staged Aurora Ubuntu 26.04 boot files for the M4 Mac mini.",
                                     formatter_class=argparse.RawDescriptionHelpFormatter, epilog=STAGING)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--kernel-only", action="store_true",
                        help="check the kernel package before generating an initramfs or Stage 2")
    args = parser.parse_args()
    try:
        release = check_update(args.directory) if args.kernel_only else check_boot(args.directory)
    except (ValueError, OSError) as error:
        print(f"Boot check failed: {error}", file=sys.stderr)
        return 1
    scope = "Kernel package" if args.kernel_only else "Static boot file"
    print(f"{scope} checks passed for {release} on j773g. Native boot remains unverified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
