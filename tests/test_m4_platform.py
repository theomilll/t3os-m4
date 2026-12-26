import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

DEV = Path(__file__).resolve().parents[1] / "dev"
sys.path.insert(0, str(DEV))
import m4_platform as platform


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.machine = dict(
            machine="aarch64", arch="arm64", os_release={"ID": "ubuntu", "VERSION_ID": "26.04"},
            compatible=b"apple,j773g\0apple,t8132\0", kernel="7.3.0-10-aurora",
            config="CONFIG_ARCH_APPLE=y\nCONFIG_ARM64_16K_PAGES=y\nCONFIG_ARM64_USER4K_EXPERIMENTAL=y\n",
            pages=16384, command_line="rootflags=subvol=root")

    def test_native_and_compatibility_modes(self):
        platform.check_machine(**self.machine)
        platform.check_machine(**{**self.machine, "command_line": "user4k=on quiet", "pages": 4096})

    def test_unknown_platforms_and_ambiguous_page_modes_are_rejected(self):
        for override in ({"machine": "x86_64"}, {"machine": "unknown"}, {"arch": "amd64"},
                         {"compatible": b"apple,j773s\0apple,t6040\0"}, {"compatible": b"apple,j773g\0"},
                         {"compatible": b"apple,j773g\0apple,t8132"}, {"compatible": b"linux,dummy-virt\0"},
                         {"kernel": "7.3.0-10-generic"}, {"kernel": "../bad-aurora"}, {"config": ""},
                         {"os_release": {"ID": "fedora", "VERSION_ID": "45"}},
                         {"os_release": {"ID": "ubuntu", "VERSION_ID": "24.04"}},
                         {"pages": 4096}, {"pages": 4096, "command_line": "user4k=on user4k=off"},
                         {"pages": 4096, "command_line": "user4k=on",
                          "config": "CONFIG_ARCH_APPLE=y\nCONFIG_ARM64_16K_PAGES=y"}, {"pages": 65536}):
            with self.subTest(override=override), self.assertRaises(ValueError):
                platform.check_machine(**{**self.machine, **override})

    def test_dpkg_requires_matched_kernel_and_graphics(self):
        kernel = self.machine["kernel"]
        packages = dict.fromkeys([*platform.AURORA, *platform.GRAPHICS, "linux-image-" + kernel], "1")
        platform.check_base(packages, kernel)
        for wrong in ("aurora-userpages", "mesa-vulkan-drivers"):
            with self.assertRaises(ValueError):
                platform.check_base(dict(packages, **{wrong: "2"}), kernel)
        del packages["update-aura"]
        with self.assertRaises(ValueError):
            platform.check_base(packages, kernel)

    def test_installed_architecture_and_package_status(self):
        def row(name, arch, status):
            return f"Package: {name}\nArchitecture: {arch}\nStatus: {status}\nVersion: 1"

        status = "\n\n".join([row("kernel", "arm64", "install ok installed"),
                               row("data", "all", "install ok installed"),
                               row("other", "amd64", "install ok installed"),
                               row("stale", "arm64", "deinstall ok config-files")])
        self.assertEqual(platform.read_packages(status), {"kernel": "1", "data": "1"})

    def test_virtual_user_packages_are_distinct_from_platform_packages(self):
        provided = set()
        status = ("Package: pkgconf\nArchitecture: arm64\nStatus: install ok installed\nVersion: 1\n"
                  "Provides: pkg-config (= 1), example:arm64, linux-image-aurora\n")
        packages = platform.read_packages(status, provided)
        self.assertTrue({"example", "pkg-config"} <= provided)
        self.assertNotIn("linux-image-aurora", packages)

    def test_apt_forbids_boot_network_and_driver_changes(self):
        summary = "0 upgraded, 1 newly installed, 0 to remove and 1 not upgraded."
        for package in ("linux-image-generic", "linux-modules-extra", "linux-image-aurora", "update-aura",
                        "aurora-audio", "grub-efi-arm64", "mesa-vulkan-drivers", "libegl-mesa0:arm64",
                        "systemd", "openssh-server", "network-manager", "shim-signed", "lvm2", "snapd",
                        "aura", "uboot-aurora", "u-boot-tools", "parted", "wpasupplicant", "asahi-audio"):
            with self.subTest(package=package), self.assertRaises(ValueError):
                platform.validate_plan(f"Inst {package} (1 archive [arm64])\n" + summary)
        for bad in ("Remv x [1]", "Inst x (1 archive [amd64])", "Purg x", "unrecognized"):
            with self.assertRaises(ValueError):
                platform.validate_plan(bad + "\n" + summary)
        self.assertEqual(platform.validate_plan("Inst jq (1 abc [arm64])\n" + summary), ["jq"])

    def test_cli_plan_is_offline_and_never_requests_root(self):
        plan = json.loads(subprocess.check_output([sys.executable, "-B", DEV / "m4", "plan"], timeout=10))
        self.assertEqual(plan["board"], "apple,j773g")
        self.assertEqual(plan["hardware"], "not checked")
        self.assertEqual(len(plan["packages"]), len(set(plan["packages"])))
        self.assertTrue({"tmux", "jq", "openbox", "gir1.2-webkit-6.0"} <= set(plan["packages"]))
        self.assertFalse([p for p in plan["packages"] if platform.PROTECTED.search(p)])
        self.assertEqual(len(plan["tools"]), 10)
        with patch.object(platform.os, "geteuid", return_value=0), self.assertRaises(ValueError):
            platform.native_base()


if __name__ == "__main__":
    unittest.main()
