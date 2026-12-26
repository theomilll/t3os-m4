import gzip
import lzma
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_boot as boot


K = "7.3.0-10-aurora"
IMAGE = f"boot/vmlinuz-{K}"
CONFIG = f"boot/config-{K}"
INITRD = f"boot/initrd.img-{K}"
MODULES = f"usr/lib/modules/{K}"
DTB = f"{MODULES}/dtb/apple/t8132-j773g.dtb"
NVME = f"{MODULES}/kernel/drivers/nvme/host/nvme-apple.ko"
SART = f"{MODULES}/kernel/drivers/soc/apple/apple-sart.ko"
BTRFS = f"{MODULES}/kernel/fs/btrfs/btrfs.ko"
CRYPT = f"{MODULES}/kernel/drivers/md/dm-crypt.ko"
STAGE1 = "esp/aurora/stage1.macho"
STAGE2 = "esp/m1n1/boot-j773g.bin"
CTXR = "esp/m1n1/boot-ctxr-j773g.bin"
EFI = "esp/EFI/BOOT/BOOTAA64.EFI"
AURA = "usr/lib/aurora-boot/aura.bin"
UBOOT = "usr/lib/aurora-boot/u-boot-nodtb.bin"
COMPATIBLE = b"apple,j773g\0apple,t8132\0apple,arm-platform\0"
OPTIONS = b"""CONFIG_LOCALVERSION="-10-aurora"
CONFIG_ARM64=y
CONFIG_ARCH_APPLE=y
CONFIG_ARM64_16K_PAGES=y
CONFIG_ARM64_USER4K_EXPERIMENTAL=y
# CONFIG_ARM64_4K_PAGES is not set
CONFIG_ARM64_CTXR_EXECMEM=y
CONFIG_APPLE_AIC=y
CONFIG_APPLE_DART=y
CONFIG_APPLE_MAILBOX=y
CONFIG_APPLE_RTKIT=y
CONFIG_APPLE_T8132_PLATFORM_HANDOFF=y
CONFIG_MODULES=y
CONFIG_EFI_STUB=y
CONFIG_IKCONFIG=y
CONFIG_BLK_DEV_INITRD=y
CONFIG_RD_GZIP=y
CONFIG_RD_XZ=y
CONFIG_RD_ZSTD=y
CONFIG_NVME_APPLE=m
CONFIG_NVME_CORE=y
CONFIG_APPLE_SART=m
CONFIG_BTRFS_FS=m
CONFIG_EXT4_FS=y
CONFIG_VFAT_FS=y
CONFIG_DM_CRYPT=m
CONFIG_DRM_APPLE=m
"""


def pad(data):
    return data + bytes(-len(data) % 4)


def efi():
    data = bytearray(2048)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    struct.pack_into("<4sHHIIIHH", data, 64, b"PE\0\0", 0xAA64, 1, 0, 0, 0, 240, 2)
    struct.pack_into("<H", data, 88, 0x20B)
    struct.pack_into("<I", data, 104, 512)
    struct.pack_into("<II", data, 144, 16384, 512)
    struct.pack_into("<H", data, 156, 10)
    struct.pack_into("<8sIIII12xI", data, 328, b".text", 1536, 512, 1536, 512, 0x60000020)
    return bytes(data)


def kernel(config=OPTIONS, release=K):
    data = bytearray(efi())
    struct.pack_into("<QQ", data, 16, 16384, 12)
    data[56:60] = b"ARM\x64"
    contents = f"Linux version {release} (fixture)\0".encode() + b"IKCFG_ST" + gzip.compress(config) + b"IKCFG_ED"
    data[512:512 + len(contents)] = contents
    return bytes(data)


def module(name, release=K):
    strings = b"\0.shstrtab\0.modinfo\0"
    info = f"name={name}\0vermagic={release} SMP aarch64\0".encode()
    data = bytearray(256)
    struct.pack_into("<16sHHIQQQIHHHHHH", data, 0, b"\x7fELF\x02\x01\x01", 1, 183, 1,
                     0, 0, 64, 0, 64, 0, 0, 64, 3, 1)
    struct.pack_into("<IIQQQQ", data, 128, 1, 3, 0, 0, 256, len(strings))
    struct.pack_into("<IIQQQQ", data, 192, 11, 1, 0, 0, 256 + len(strings), len(info))
    return bytes(data) + strings + info


def dtb(root=COMPATIBLE, duplicate=False):
    names = b"model\0compatible\0"
    prop = struct.pack(">III", 3, len(root), 6) + pad(root)
    child = struct.pack(">I4sIII", 1, b"soc", 3, len(COMPATIBLE), 6) + pad(COMPATIBLE)
    tree = struct.pack(">III", 1, 0, 4) + prop * (1 + duplicate) + child + struct.pack(">III", 2, 2, 9)
    return (struct.pack(">10I", 0xD00DFEED, 56 + len(tree) + len(names), 56, 56 + len(tree),
                        40, 17, 16, 0, len(names), len(tree)) + bytes(16) + tree + names)


def newc(entries):
    data = b""
    for ino, (path, mode, contents) in enumerate([*entries, ("TRAILER!!!", 0, b"")]):
        name = path.encode() + b"\0"
        fields = (ino, mode, 0, 0, 1, 0, len(contents), 0, 0, 0, 0, len(name), 0)
        header = "070701" + "".join(f"{field:08x}" for field in fields)
        data += pad(header.encode() + name) + pad(contents)
    return data


def init_files(modules):
    systemd = struct.pack("<16sHHI40x", b"\x7fELF\x02\x01\x01", 3, 183, 1)
    return [
        ("init", 0o120777, b"usr/lib/systemd/systemd"),
        ("usr/lib/systemd/systemd", 0o100755, systemd),
        ("etc/aurora/image-layout", 0o100644, b"format=1\n"),
        ("usr/lib/aurora/aurora-initrd-root", 0o100755, b"fixture"),
        ("usr/lib/systemd/system/aurora-initrd-root.service", 0o100644, b"[Unit]\n"),
        ("var/lib/dracut/hooks/pre-udev/10-load-aurora-firmware.sh", 0o100755, b"load"),
        ("var/lib/dracut/hooks/cleanup/99-install-aurora-firmware.sh", 0o100755, b"install"),
        *((name, 0o100644, content) for name, content in modules.items()),
    ]


def stage1(aura):
    page = 16384
    segments = [b"__TEXT", b"__PRELINK_TEXT", b"__TEXT_EXEC", b"__PRELINK_INFO", b"__DATA", b"__LINKEDIT"]
    data = bytearray(page * len(segments))
    commands = b""
    for i, name in enumerate(segments):
        commands += struct.pack("<II16sQQQQIIII", 0x19, 72, name, i * page, page, i * page, page, 5, 5, 0, 0)
    commands += struct.pack("<4I256xQ8x", 5, 288, 6, 68, 2 * page + 0x800)
    commands += struct.pack("<IIQQII24s", 0x80000035, 56, page, page, 32, 0, b"com.apple.kernel")
    struct.pack_into("<8I", data, 0, 0xFEEDFACF, 0x0100000C, 0xC0000002, 12, len(segments) + 2, len(commands), 0, 0)
    data[32:32 + len(commands)] = commands
    struct.pack_into("<4I", data, page, 0xFEEDFACF, 0x0100000C, 0xC0000002, 2)
    data[2 * page:2 * page + len(aura)] = aura
    return bytes(data)


def fixture():
    aura = bytes(0x808) + struct.pack("<8sIIQQ", b"AURALOAD", 1, 1, 16384, 0)
    uboot = b"U-Boot 2026.10 (fixture)\0"
    modules = {NVME: module("nvme_apple"), SART: module("apple_sart"),
               BTRFS: module("btrfs"), CRYPT: module("dm_crypt")}
    for name in sorted(boot.DISPLAY):
        modules[f"{MODULES}/kernel/drivers/fixture/{name}.ko"] = module(name.replace("-", "_"))
    payload = aura + dtb() + gzip.compress(uboot)
    return {
        "usr/lib/os-release": b'ID=ubuntu\nVERSION_ID="26.04"\n',
        CONFIG: OPTIONS, IMAGE: kernel(), INITRD: gzip.compress(newc(init_files(modules))),
        DTB: dtb(), f"{MODULES}/dtb-abi": b"1\n", **modules,
        f"{MODULES}/modules.dep": "".join(f"{path[len(MODULES) + 1:]}:\n" for path in modules).encode(),
        EFI: efi(), AURA: aura, UBOOT: uboot,
        STAGE1: stage1(aura), "esp/aurora/stage1.bin": aura.ljust(16384, b"\0"),
        STAGE2: payload, CTXR: payload,
    }


class BootTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "stage"
        self.files = fixture()
        for name, data in self.files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def rejected(self, name, data, error):
        path = self.root / name
        original = path.read_bytes()
        try:
            path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, error):
                boot.check_boot(self.root)
        finally:
            path.write_bytes(original)

    def modules(self):
        return {path: data for path, data in self.files.items() if path.endswith(".ko")}

    def test_api_and_cli_only_read_staged_copies(self):
        before = {p: p.stat().st_mtime_ns for p in self.root.rglob("*")}
        self.assertEqual(boot.check_boot(self.root), K)
        command = [sys.executable, "-B", boot.__file__]
        result = subprocess.run([*command, self.root], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(K, result.stdout)
        self.assertIn("unverified", result.stdout)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.root.rglob("*")})
        (self.root / INITRD).unlink()
        for args, code in (([self.root], 1), ([], 2)):
            result = subprocess.run([*command, *args], capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, code)
            self.assertFalse(result.stdout)
            self.assertNotIn("Traceback", result.stderr)

    def test_compressed_kernels_and_early_cpio(self):
        early = newc([("early_cpio", 0o100644, b"1")]) + bytes(16)
        archive = gzip.decompress(self.files[INITRD])
        methods = [gzip.compress, lzma.compress, bytes]
        if boot.zstd:
            methods.append(boot.zstd.compress)
        for compress in methods:
            with self.subTest(compress=compress):
                (self.root / IMAGE).write_bytes(compress(self.files[IMAGE]))
                (self.root / INITRD).write_bytes(early + compress(archive) + bytes(8))
                self.assertEqual(boot.check_boot(self.root), K)

    def test_mixed_or_unrecognized_releases(self):
        for data in (b"ID=debian\nVERSION_ID=26.04\n", b"ID=ubuntu\nVERSION_ID=24.04\n",
                     self.files["usr/lib/os-release"] + b"ID=ubuntu\n"):
            self.rejected("usr/lib/os-release", data, "Ubuntu 26.04")
        self.rejected(IMAGE, kernel(release="7.3.0-11-aurora"), "banner")
        second = f"Linux version {K} (duplicate)".encode()
        image = self.files[IMAGE] + second
        (self.root / IMAGE).write_bytes(image)
        self.assertEqual(boot.check_boot(self.root), K)
        self.rejected(IMAGE, self.files[IMAGE] + second.replace(b"-10-", b"-11-"), "banner")
        extra = self.root / "boot/initrd.img-7.3.0-11-aurora"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "Mixed"):
            boot.check_boot(self.root)
        extra.unlink()
        foreign = self.root / "usr/lib/modules/7.3.0-12-generic"
        foreign.mkdir()
        with self.assertRaisesRegex(ValueError, "exactly one"):
            boot.check_boot(self.root)
        foreign.rmdir()
        (self.root / MODULES).rename(foreign)
        with self.assertRaisesRegex(ValueError, "Aurora kernel"):
            boot.check_boot(self.root)

    def test_staged_kernel_update_checks_modules_without_claiming_boot(self):
        (self.root / INITRD).unlink()
        (self.root / STAGE1).unlink()
        self.assertEqual(boot.check_update(self.root), K)
        with self.assertRaises(ValueError):
            boot.check_boot(self.root)
        (self.root / NVME).write_bytes(module("nvme_apple", "other"))
        with self.assertRaisesRegex(ValueError, "vermagic"):
            boot.check_update(self.root)

    def test_image_header_and_efi_section_bounds(self):
        image = self.files[IMAGE]
        for offset, replacement, error in (
            (56, b"nope", "Image header"), (16, bytes(8), "Image size"),
            (24, b"\x0a", "16 KiB"), (24, b"\x0d", "16 KiB"), (24, b"\x0e", "16 KiB"),
            (32, b"\x01", "16 KiB"), (60, b"\xff" * 4, "EFI"),
            (68, b"\x64\x86", "EFI"), (104, bytes(4), "EFI"),
            (156, b"\x03", "EFI"), (348, b"\xff" * 4, "EFI"),
        ):
            with self.subTest(offset=offset, replacement=replacement):
                self.rejected(IMAGE, image[:offset] + replacement + image[offset + len(replacement):], error)
        self.rejected(IMAGE, image[:60], "Image header")
        self.rejected(IMAGE, image[:-1], "EFI")
        self.rejected(IMAGE, b"\x7fELF" + image[4:], "compression")

    def test_kernel_and_staged_config_must_agree(self):
        self.rejected(CONFIG, OPTIONS + b"CONFIG_EXTRA=y\n", "embedded config")
        self.rejected(IMAGE, self.files[IMAGE].replace(b"IKCFG_ED", b"BAD_NEWS"), "embedded config")
        for original, replacement, error in (
            (b"-10-aurora", b"-11-aurora", "LOCALVERSION"),
            (b"CONFIG_ARCH_APPLE=y", b"# CONFIG_ARCH_APPLE is not set", "ARCH_APPLE"),
            (b"ARM64_16K_PAGES=y", b"ARM64_16K_PAGES=n", "16K_PAGES"),
            (b"# CONFIG_ARM64_4K_PAGES is not set", b"CONFIG_ARM64_4K_PAGES=y", "Conflicting"),
            (b"CONFIG_NVME_APPLE=m", b"", "NVME_APPLE"),
            (b"RD_GZIP=y", b"RD_GZIP=n", "RD_GZIP"),
            (b"APPLE_MAILBOX=y", b"APPLE_MAILBOX=y\n# CONFIG_APPLE_MAILBOX is not set", "Duplicate"),
        ):
            with self.subTest(option=original):
                config = OPTIONS.replace(original, replacement)
                (self.root / CONFIG).write_bytes(config)
                self.rejected(IMAGE, kernel(config), error)

    def test_driver_can_be_built_in_or_a_matching_module(self):
        self.rejected(NVME, module("nvme_apple", "7.3.0-11-aurora"), "vermagic")
        self.rejected(NVME, self.files[NVME].replace(b"\xb7\0", b"\x3e\0"), "vermagic")
        self.rejected(NVME, self.files[NVME].replace(b".modinfo", b".ignored"), "vermagic")
        self.rejected(NVME, self.files[NVME][:-1], "vermagic")
        self.rejected(NVME, self.files[BTRFS], "Unexpected module name")
        self.rejected(f"{MODULES}/dtb-abi", b"2\n", "DT ABI")
        index = f"{MODULES}/modules.dep"
        remaining = self.files[index].split(b"\n", 1)[1]
        self.rejected(index, remaining, "modules.dep")
        config = OPTIONS.replace(b"NVME_APPLE=m", b"NVME_APPLE=y")
        (self.root / CONFIG).write_bytes(config)
        (self.root / IMAGE).write_bytes(kernel(config))
        (self.root / NVME).unlink()
        (self.root / index).write_bytes(remaining)
        modules = self.modules()
        del modules[NVME]
        (self.root / INITRD).write_bytes(newc(init_files(modules)))
        self.assertEqual(boot.check_boot(self.root), K)

    def test_module_index_cannot_select_unrelated_files(self):
        index = f"{MODULES}/modules.dep"
        for replacement in (b"/kernel", b"../kernel", b"kernel/../other", b"kernel//other"):
            self.rejected(index, self.files[index].replace(b"kernel/", replacement + b"/", 1), "Invalid module path")
        self.rejected(index, self.files[index] * 2, "Duplicate")
        self.rejected(index, self.files[index].replace(b"appledrm.ko", b"other.ko"), "appledrm")

    def test_initramfs_needs_transitive_module_dependencies(self):
        index = f"{MODULES}/modules.dep"
        dep = "kernel/lib/crc32.ko"
        new_index = self.files[index].replace(b":\n", f": {dep}\n".encode(), 1)
        self.rejected(index, new_index, "Missing dependency")
        self.rejected(index, new_index + f"{dep}: {dep}\n".encode(), "Cyclic")
        new_index += f"{dep}:\n".encode()
        self.rejected(index, new_index, "Missing initramfs entry")
        (self.root / index).write_bytes(new_index)
        name = f"{MODULES}/{dep}"
        (self.root / name).parent.mkdir()
        (self.root / name).write_bytes(module("crc32"))
        (self.root / INITRD).write_bytes(newc(init_files({**self.modules(), name: module("crc32")})))
        self.assertEqual(boot.check_boot(self.root), K)

    def test_only_root_compatible_selects_the_board(self):
        for value in (b"apple,j773g\0", b"apple,t8132\0", b"apple,j773gX\0apple,t8132\0",
                      b"apple,j773g\0apple,t8132", b"apple,j773g\0apple,t8132-pro\0", b"apple,j773s\0apple,t8132\0"):
            with self.subTest(value=value):
                self.rejected(DTB, dtb(value), "root compatible")
        self.rejected(DTB, dtb(duplicate=True), "Duplicate root")

    def test_invalid_dtb_header_tokens_and_offsets(self):
        tree = self.files[DTB]
        for offset in (0, 4, 8, 12, 16, 20, 24, 32, 36, 40, 56, 60, 68, 72, 76, len(tree) - 21):
            with self.subTest(offset=offset):
                self.rejected(DTB, tree[:offset] + b"\xff" * 4 + tree[offset + 4:], "device tree")
        self.rejected(DTB, tree[:-1], "device tree")
        self.rejected(DTB, tree[:-1] + b"x", "device tree")

    def test_initramfs_requires_aurora_files_and_matching_driver_contents(self):
        entries = init_files(self.modules())
        keys = "usr/lib/modules/keys"
        (self.root / INITRD).write_bytes(newc(entries + [(keys, 0o40755, b"")]))
        self.assertEqual(boot.check_boot(self.root), K)
        self.rejected(INITRD, newc(entries + [(keys, 0o100644, b"bad")]), "Wrong kernel")
        self.rejected(INITRD, newc(entries + [(keys + "/other", 0o100644, b"bad")]), "Wrong kernel")
        for i, (name, _, _) in enumerate(entries):
            with self.subTest(missing=name):
                self.rejected(INITRD, newc(entries[:i] + entries[i + 1:]), "Missing initramfs")
        self.rejected(INITRD, newc(entries + [entries[0]]), "duplicate")
        self.rejected(INITRD, newc(entries + [("bin/lsblk", 0o120777, b"busybox")]), "busybox")
        self.rejected(INITRD, newc([("init", 0o120777, b"outside")] + entries[1:]), "init link")
        self.rejected(INITRD, newc([("init", 0o100644, b"data")] + entries[1:]), "Non-executable")
        for arch in (62, 243):
            other = struct.pack("<16sHHI40x", b"\x7fELF\x02\x01\x01", 3, arch, 1)
            self.rejected(INITRD, newc(entries).replace(entries[1][2], other), "ARM64 executable")
        self.rejected(INITRD, newc(entries).replace(K.encode(), b"7.3.0-11-aurora"), "Wrong kernel release")
        self.rejected(INITRD, newc(entries).replace(b"name=nvme_apple", b"name=fake_apple"), "differs")

    def test_invalid_cpio_is_never_extracted(self):
        data = gzip.decompress(self.files[INITRD])
        for invalid in (data[:-4], data[:6], data[:6] + b"z" + data[7:], data + b"garbage",
                        data.replace(b"070701", b"070702"), data[:54] + b"ffffffff" + data[62:],
                        newc([("../outside", 0o100644, b"x")]) + data):
            with self.subTest(size=len(invalid)):
                self.rejected(INITRD, invalid, "cpio|format")
        self.assertFalse((self.root.parent / "outside").exists())

    def test_truncated_oversized_and_unsupported_streams(self):
        for compress in [gzip.compress, lzma.compress] + ([boot.zstd.compress] if boot.zstd else []):
            data = compress(self.files[IMAGE])
            self.rejected(IMAGE, data[:-1], "truncated")
            self.rejected(IMAGE, data + b"extra", "Unexpected data")
            with patch.object(boot, "IMAGE_LIMIT", len(data)):
                self.rejected(IMAGE, data, "Oversized")
        with patch.object(boot, "INITRD_LIMIT", len(self.files[INITRD])):
            with self.assertRaisesRegex(ValueError, "Oversized"):
                boot.check_boot(self.root)
        with patch.object(boot, "zstd", None):
            self.rejected(INITRD, b"\x28\xb5\x2f\xfd", "compression.zstd")
        self.rejected(INITRD, b"\x1f\x8b\x05" + bytes(16), "Invalid compressed")
        self.rejected(INITRD, b"not an archive", "Unsupported")

    def test_vendor_payload_matches_both_packages_and_device_tree(self):
        self.rejected("esp/aurora/stage1.bin", bytes(16384), "Stage 1 payloads differ")
        self.rejected(STAGE1, self.files[STAGE1][:40], "Mach-O")
        self.rejected(STAGE1, self.files[STAGE1].replace(b"AURALOAD", bytes(8)), "Stage 1 load header")
        self.rejected(STAGE1, self.files[STAGE1][:4] + b"\x07" + self.files[STAGE1][5:], "Mach-O")
        self.rejected(STAGE1, self.files[STAGE1].replace(b"com.apple.kernel", b"com.apple.XXXXXX"), "Mach-O")
        self.rejected(STAGE1, self.files[STAGE1].replace(b"__TEXT_EXEC", b"__BOOT_EXEC"), "Mach-O")
        self.rejected(STAGE1, self.files[STAGE1].replace(struct.pack("<Q", 0x8800), bytes(8)), "Mach-O")
        self.rejected(EFI, self.files[EFI][:68] + b"\x64\x86" + self.files[EFI][70:], "ARM64 EFI")
        self.rejected(AURA, self.files[AURA][:-4], "Stage 2 load header")
        self.rejected(STAGE2, self.files[STAGE2].replace(b"apple,j773g", b"apple,j773s"), "Board payload")
        self.rejected(STAGE2, self.files[STAGE2].replace(b"AURALOAD", bytes(8)), "Board payload")
        self.rejected(STAGE2, self.files[AURA] + self.files[DTB] + self.files[UBOOT], "gzip U-Boot")
        self.rejected(STAGE2, self.files[STAGE2][:-1], "truncated U-Boot")
        self.rejected(UBOOT, self.files[UBOOT] + b"other", "U-Boot")
        self.rejected(CTXR, self.files[CTXR][:-1], "CTXR")
        with patch.object(boot, "STAGE2_LIMIT", 16384):
            self.rejected(STAGE2, bytes(16385), "size limit")

    def test_missing_files_symlinks_and_special_files(self):
        for name in self.files:
            with self.subTest(missing=name):
                path = self.root / name
                path.unlink()
                with self.assertRaisesRegex(ValueError, "Cannot read"):
                    boot.check_boot(self.root)
                path.write_bytes(self.files[name])
        linked = self.root.parent / "outside"
        linked.write_bytes(self.files[CONFIG])
        config = self.root / CONFIG
        config.unlink()
        config.symlink_to(linked)
        with self.assertRaisesRegex(ValueError, "regular file"):
            boot.check_boot(self.root)
        config.unlink()
        os.mkfifo(config)
        with self.assertRaisesRegex(ValueError, "regular file"):
            boot.check_boot(self.root)
        config.unlink()
        config.write_bytes(self.files[CONFIG])
        (self.root / "esp").rename(self.root.parent / "esp")
        (self.root / "esp").symlink_to("../esp")
        with self.assertRaisesRegex(ValueError, "Cannot read"):
            boot.check_boot(self.root)
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "staged directory"):
            boot.check_boot(alias)


if __name__ == "__main__":
    unittest.main()
