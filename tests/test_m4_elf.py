import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_elf

BASE = 0x400000
IDENT = b"\x7fELF\x02\x01\x01"


def segment(address=BASE, offset=0, filesz=256, memsz=256, align=4096, flags=5, kind=1):
    return struct.pack("<IIQQQQQQ", kind, flags, offset, address, 0, filesz, memsz, align)


def elf(*segments, ident=IDENT, kind=2, machine=183, version=1, entry=BASE + 192,
        phoff=64, ehsize=64, phentsize=56):
    header = struct.pack("<16sHHIQQQIHHHHHH", ident, kind, machine, version, entry, phoff,
                         0, 0, ehsize, phentsize, len(segments), 0, 0, 0)
    return (header.ljust(phoff, b"\0") + b"".join(segments)).ljust(512, b"\0")


class ElfTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name).resolve() / "tool"

    def reject(self, data, reason):
        self.path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, reason):
            m4_elf.check_elf(self.path)

    def test_only_reads_header_and_program_table(self):
        code = segment(filesz=384, memsz=384)
        data = segment(BASE + 0x4180, 384, filesz=128, memsz=0x3E80, flags=6)
        bss = segment(BASE + 0x8200, 512, filesz=0, flags=6)
        self.path.write_bytes(elf(code, data, bss, segment(kind=4), entry=BASE + 368, phoff=128))
        with patch.object(os, "pread", wraps=os.pread) as read:
            self.assertIsNone(m4_elf.check_elf(self.path))
        self.assertEqual([call.args[1:] for call in read.call_args_list], [(64, 0), (224, 128)])

    def test_native_addons_are_checked_with_the_main_executable(self):
        self.path.write_bytes(elf(segment()))
        assets = self.path.parent / "assets"
        assets.mkdir()
        (assets / "data").write_text("dummy")
        self.assertEqual(m4_elf.check_tree(self.path.parent), 1)
        addon = assets / "helper.node"
        addon.write_bytes(elf(segment(), machine=62))
        with self.assertRaisesRegex(ValueError, "AArch64"):
            m4_elf.check_tree(self.path.parent)

    def test_dynamic_objects_and_actual_layout_with_small_declared_alignment(self):
        for entry in (0, BASE + 192):
            for align in (0, 1, 4096, 16384, 65536):
                with self.subTest(entry=entry, align=align):
                    self.path.write_bytes(elf(segment(align=align), kind=3, entry=entry))
                    m4_elf.check_elf(self.path)
                    m4_elf.check_elf(self.path, 65536)

    def test_4k_congruence_does_not_establish_16k_congruence(self):
        data = segment(BASE + 0x5100, 256, flags=6)
        self.reject(elf(segment(), data), "offset and address disagree for 16384")
        m4_elf.check_elf(self.path, 4096)

    def test_permissions_can_conflict_only_on_larger_pages(self):
        data = segment(BASE + 4096, 4096, flags=6)
        self.reject(elf(segment(), data).ljust(4352, b"\0"), "shares a 16384-byte page")
        m4_elf.check_elf(self.path, 4096)

    def test_overlaps_include_zero_fill_and_out_of_order_loads_fail(self):
        self.reject(elf(segment(memsz=0x4001), segment(BASE + 0x4100, 256)), "shares")
        self.reject(elf(segment(BASE + 0x4000), segment()), "out of order")

    def test_foreign_or_invalid_headers(self):
        for fields in ({"ident": b"shell"}, {"ident": b"\x7fELF\x01\x01\x01"},
                       {"ident": b"\x7fELF\x02\x02\x01"}, {"ident": IDENT[:-1]},
                       {"machine": 62}, {"machine": 243}, {"kind": 1}, {"kind": 4}, {"version": 0}):
            with self.subTest(fields=fields):
                self.reject(elf(segment(), **fields), "AArch64")

    def test_table_bounds_and_truncation(self):
        for fields in ({"phoff": 56}, {"phoff": 65}, {"ehsize": 63}, {"phentsize": 55}):
            with self.subTest(fields=fields):
                self.reject(elf(segment(), **fields), "header")
        self.reject(elf(), "header table")
        self.reject(elf(segment(), *[segment(kind=4)] * 1170), "header table")
        data = elf(segment())
        self.reject(data[:63], "Truncated")
        self.reject(data[:119], "header table")
        self.reject(data[:255], "past the file")
        self.reject(elf(segment(), segment(offset=257, kind=4)), "past the file")
        self.reject(data[:32] + struct.pack("<Q", 2**64 - 8) + data[40:], "header table")

    def test_truncation_after_reading_the_header(self):
        read = os.pread

        def truncate_after_header(fd, length, offset):
            data = read(fd, length, offset)
            if offset == 0:
                os.truncate(self.path, size)
            return data

        for size, reason in ((119, "Truncated program header table"), (255, "File changed")):
            with self.subTest(size=size), patch.object(os, "pread", truncate_after_header):
                self.reject(elf(segment()), reason)

    def test_invalid_loads(self):
        for fields in ({"filesz": 0, "memsz": 0}, {"memsz": 255}, {"address": 2**64 - 256},
                       {"align": 3}, {"address": BASE + 0x4000, "align": 65536}):
            with self.subTest(fields=fields):
                self.reject(elf(segment(**fields)), "Invalid PT_LOAD")
        self.reject(elf(segment(offset=2**64 - 1)), "past the file")

    def test_missing_code_or_invalid_entry(self):
        for program in (segment(kind=4), segment(flags=6), segment(filesz=0)):
            with self.subTest(program=program):
                self.reject(elf(program, kind=3, entry=0), "executable PT_LOAD")
        for entry in (BASE + 193, BASE + 256, BASE - 4):
            with self.subTest(entry=entry):
                self.reject(elf(segment(memsz=512), entry=entry), "entry point")

    def test_page_size_must_be_valid(self):
        self.path.write_bytes(elf(segment()))
        for size in (0, -1, 8192, 16384.0):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "page size"):
                m4_elf.check_elf(self.path, size)

    def test_refuses_redirects_and_special_files(self):
        self.path.write_bytes(elf(segment()))
        directory = self.path.parent
        link = directory / "link"
        link.symlink_to(self.path)
        redirect = directory / "redirect"
        redirect.symlink_to(directory)
        fifo = directory / "fifo"
        os.mkfifo(fifo)
        for path in (link, redirect / "tool", directory, fifo, directory / "missing",
                     directory / ".." / directory.name / "tool"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                m4_elf.check_elf(path)

    def test_cli_checks_each_file_without_executing_it(self):
        self.path.write_bytes(elf(segment(), segment(BASE + 0x5100, 256, flags=6)))
        command = [sys.executable, "-B", m4_elf.__file__, self.path.name]
        result = subprocess.run([*command, "missing"], cwd=self.path.parent, capture_output=True,
                                text=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertIn("16384-byte pages", result.stderr)
        self.assertIn("missing", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        subprocess.run([*command, "--page-size", "4096"], cwd=self.path.parent, check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
