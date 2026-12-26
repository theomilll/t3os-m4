from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_abi as abi


NEEDS = """[Requesting program interpreter: /lib/ld-linux-aarch64.so.1]
(NEEDED) Shared library: [libc.so.6]
(NEEDED) Shared library: [local.so]
(RUNPATH) Library runpath: [$ORIGIN/../lib]
Version needs section '.gnu.version_r' contains 2 entries:
  Version: 1 File: libc.so.6 Cnt: 1
    Name: GLIBC_2.39 Flags: none
  Version: 1 File: local.so Cnt: 1
    Name: LOCAL_1 Flags: none
"""
PROVIDES = """(SONAME) Library soname: [local.so]
Version definition section '.gnu.version_d' contains 1 entry:
  Rev: 1 Flags: none Name: LOCAL_1
Version needs section '.gnu.version_r' contains 1 entry:
  File: libc.so.6
  Name: GLIBC_2.17
(NEEDED) Shared library: [libc.so.6]
"""


class LibraryTests(unittest.TestCase):
    def test_libraries_are_checked_against_their_own_versions(self):
        files = {Path("/app/bin/main"): NEEDS, Path("/app/lib/local.so"): PROVIDES}
        system, bundled = abi.resolve(files)
        self.assertEqual(bundled, {"local.so"})
        self.assertEqual(system, {"libc.so.6": {"GLIBC_2.39", "GLIBC_2.17"}, abi.LOADER: set()})
        files[Path("/app/lib/local.so")] = PROVIDES.replace("LOCAL_1", "LOCAL_2")
        with self.assertRaisesRegex(ValueError, "ABI versions"):
            abi.resolve(files)

    def test_needed_names_cannot_supply_definitions(self):
        with self.assertRaises(ValueError):
            abi.verify_versions("local.so", PROVIDES, {"GLIBC_2.17"})
        with patch.object(abi, "describe", return_value=PROVIDES):
            abi.verify_system({"local.so": {"LOCAL_1"}}, Path)
            with self.assertRaisesRegex(ValueError, "identity"):
                abi.verify_system({"other.so": {"LOCAL_1"}}, Path)

    def test_reverse_version_section_order_is_unambiguous(self):
        before, after = PROVIDES.split("Version needs section")
        info = "Version needs section" + after + before
        self.assertEqual(abi.requirements(info), {"libc.so.6": {"GLIBC_2.17"}})
        abi.verify_versions("local.so", info, {"LOCAL_1"})

    def test_reject_untrusted_search_paths_even_when_no_resolution_uses_them(self):
        for paths in ("(RPATH) no value", "(RUNPATH) [relative]", "(RUNPATH) [$ORIGIN:/tmp/other]"):
            with self.assertRaisesRegex(ValueError, "loader search"):
                abi.resolve({Path("/app/a"): paths})
        files = {Path("/app/bin/a"): NEEDS, Path("/app/lib/local.so"): PROVIDES.replace("[local.so]", "[wrong.so]")}
        with self.assertRaisesRegex(ValueError, "identity"):
            abi.resolve(files)

    def test_interpreter_links_must_lead_to_the_inspected_library(self):
        links = {"lib": "usr/lib", "usr/lib/" + abi.LOADER: "aarch64-linux-gnu/" + abi.LOADER}
        abi.verify_loader(links.get)
        for key in links:
            with self.assertRaisesRegex(ValueError, "loader"):
                abi.verify_loader(dict(links, **{key: "other"}).get)

    def test_unexpected_loader_path_and_version_file_stop_the_check(self):
        for text in (NEEDS.replace("/lib/ld-linux-aarch64.so.1", "/other"),
                     NEEDS.replace("$ORIGIN/../lib", "/other"), NEEDS.replace("[local.so]", "[../outside]"),
                     NEEDS.replace("File: libc.so.6", "File: unknown")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                abi.resolve({Path("/app/bin/main"): text})

    def test_musl_addon_requires_a_checked_glibc_sibling(self):
        addon = Path("/app/musl_arm64/koffi.node")
        twin = Path("/app/linux_arm64/koffi.node")
        components = {addon: "(NEEDED) Shared library: [libc.musl-aarch64.so.1]"}
        with self.assertRaisesRegex(ValueError, "glibc build"):
            abi.resolve(components)
        components[twin] = "(NEEDED) Shared library: [libc.so.6]"
        self.assertEqual(abi.resolve(components), ({"libc.so.6": set()}, set()))

    def test_all_system_library_packages_are_explicit_dependencies(self):
        self.assertFalse(set(abi.SYSTEM) - set(abi.m4_platform.dependencies()))


if __name__ == "__main__":
    unittest.main()
