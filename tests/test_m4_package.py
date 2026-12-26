from contextlib import redirect_stdout
import hashlib
import io
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dev"))
import build_m4 as builder


class PackageTests(unittest.TestCase):
    def test_unsupported_build_hosts_refuse_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(builder.subprocess, "run") as run:
            for system, cpu in (("Darwin", "arm64"), ("Linux", "x86_64"), ("Linux", "unknown")):
                with patch.object(platform, "system", return_value=system), \
                        patch.object(platform, "machine", return_value=cpu), self.assertRaises(ValueError):
                    builder.build_kit(Path(tmp) / "test.tar.gz")
            self.assertFalse(list(Path(tmp).iterdir()))
            run.assert_not_called()

    def test_package_manifest_excludes_private_state_and_pc_installers(self):
        files = {str(name) for name in builder.package_files()}
        self.assertTrue({"LICENSE", "VERSION", "dev/m4", "dev/m4_report.py", "guest/bin/t3os-workspace"} <= files)
        for item in files:
            self.assertFalse(set(Path(item).parts) & {".local", ".git", "__pycache__", "sbin"})
            self.assertNotIn(Path(item).suffix, (".img", ".iso", ".log", ".deb", ".key", ".pem"))
            self.assertFalse(item.startswith(("stick/build", "stick/flash", "stick/install")))

    @unittest.skipUnless(platform.system() == "Linux" and platform.machine() == "aarch64" and
                         re.search(r"^commit=[0-9a-f]{40}$", (ROOT / "VERSION").read_text(), re.M),
                         "package reproducibility needs a Linux ARM64 source archive")
    def test_kit_repeats_exactly_and_contains_the_exported_commit(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            a, b = (Path(tmp) / name for name in ("a.tar.gz", "b.tar.gz"))
            builder.build_kit(a)
            builder.build_kit(b)
            self.assertEqual(hashlib.sha256(a.read_bytes()).digest(), hashlib.sha256(b.read_bytes()).digest())
            with tarfile.open(a) as kit:
                members = kit.getmembers()
                self.assertEqual(len(members), 9)
                expected = {"t3os-m4.deb", "SHA256SUMS", "VERSION", "LICENSE", "README.md", "check.py",
                            "m4_platform.py", "ubuntu_tools.py", "ubuntu-tools.lock"}
                self.assertEqual({m.name for m in members}, {"t3os-m4-test/" + name for name in expected})
                self.assertTrue(all(m.isreg() and not (m.uid or m.gid or m.uname or m.gname) for m in members))
                data = {Path(m.name).name: kit.extractfile(m).read() for m in members}
            deb = Path(tmp) / "t3os-m4.deb"
            deb.write_bytes(data[deb.name])
            self.assertEqual(data["SHA256SUMS"], (hashlib.sha256(data[deb.name]).hexdigest() + "  t3os-m4.deb\n").encode())
            self.assertEqual(data["VERSION"], (ROOT / "VERSION").read_bytes())
            self.assertEqual(data["check.py"], (ROOT / "dev/m4_report.py").read_bytes())
            self.check_deb(deb)

    def check_deb(self, deb):
        def archive(option):
            return tarfile.open(fileobj=io.BytesIO(subprocess.check_output(
                ["dpkg-deb", option, deb], timeout=30)))

        with archive("--ctrl-tarfile") as control:
            self.assertEqual([m.name for m in control if not m.isdir()], ["./control"])
            fields = control.extractfile("./control").read().decode()
            self.assertIn("Architecture: arm64\n", fields)
            self.assertIn("Package: t3os-m4\n", fields)

        expected = {"./usr/lib/t3os-m4/" + str(p): ROOT / p for p in builder.package_files()}
        expected["./usr/share/doc/t3os-m4/copyright"] = ROOT / "LICENSE"
        with archive("--fsys-tarfile") as files:
            links = []
            for member in files:
                self.assertFalse(member.mode & 0o6000)
                if member.isdir():
                    self.assertTrue(member.name in (".", "./usr") or member.name.startswith("./usr/"))
                elif member.issym():
                    links.append((member.name, member.linkname))
                else:
                    self.assertTrue(member.isreg())
                    self.assertEqual(files.extractfile(member).read(), expected.pop(member.name).read_bytes())
            self.assertEqual(links, [("./usr/bin/t3os-m4", "../lib/t3os-m4/dev/m4")])
            self.assertFalse(expected)


if __name__ == "__main__":
    unittest.main()
